"""Branch of MV timeline suggestion/adoption for opt-in dance. No production or analysis queue."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from shine.comfyops.loras import MV_DANCE_PRESETS
from shine.models import Asset, AuditEvent
from shine.mv.dance import (
    DANCE_PLAN_KEY,
    DANCE_RULE_VERSION,
    MOVES,
    DanceChoices,
    DancePlan,
    Move,
    accent_samples,
    dance_visual_prompt,
    make_dance_plan,
    strip_dance_visual_prompt,
)
from shine.mv.models import MVMusicAnalysis, MVMusicMaster, MVSegment, MVTimelineRevision
from shine.mv.timeline import MVTimelineError, count_decoded_video_frames, trim_and_strip_h3_video
from shine.services import add_audit


def _error(code: str, message: str, **details: Any) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message, **details})


_DANCE_PRESET = Literal["none", "inherit", "mv_dance_v1_groove", "mv_dance_v1_beat", "mv_dance_v1_combo"]


class DanceChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    segment_key: Annotated[str, Field(min_length=1, max_length=80)]
    plan: DancePlan | None
    preset: _DANCE_PRESET = "none"


class DanceAdoption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_master_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    expected_revision_no: Annotated[int, Field(ge=1)]
    changes: list[DanceChange] = Field(default_factory=list)
    undo_revision_id: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    source_analysis_id: Annotated[str, Field(min_length=1, max_length=40)] | None = None


def _segments(db, timeline_id: str) -> list[MVSegment]:
    return list(db.scalars(select(MVSegment).where(
        MVSegment.timeline_revision_id == timeline_id,
    ).order_by(MVSegment.ordinal)))


def _plain_prompt(seg: MVSegment, sample_rate: int) -> str:
    return strip_dance_visual_prompt(
        seg.prompt_text or "", (seg.performance_plan_json or {}).get(DANCE_PLAN_KEY), sample_rate,
    )


def _llm_moves(db, settings, scenes, choices, llm_profile_id) -> dict[str, Move]:
    # Deliberate explicit selection: never reach out to a default/unknown external provider
    # solely because the ordinary music suggestion already had a model.
    from shine.platform_projects import (
        complete_platform_llm_json,
        resolve_default_local_llm_connection,
        resolve_platform_llm_connection,
    )

    conn = (
        resolve_platform_llm_connection(db, settings, llm_profile_id, remote_consent=False)
        if llm_profile_id else resolve_default_local_llm_connection(db, settings)
    )
    if conn is None:
        return {}
    envelope = {
        "style": choices.style, "intensity": choices.intensity,
        "formation": choices.formation, "movements": MOVES, "scenes": scenes,
    }
    answer = complete_platform_llm_json(
        conn,
        'Plan grounded dance. Return JSON {"segments": [{"key": "<given key>", "move": "<given movement>"}]}. '
        "Keep entrance/exit readable and restrained during singing. Use only supplied keys and movements.",
        json.dumps(envelope, ensure_ascii=False),
    )
    if not isinstance(answer, dict) or not isinstance(answer.get("segments"), list):
        return {}
    choices_by_key: dict[str, Move] = {}
    allowed = {scene["key"] for scene in scenes}
    for row in answer["segments"]:
        if not isinstance(row, dict):
            return {}
        key, move = row.get("key"), row.get("move")
        if not isinstance(key, str) or key not in allowed or key in choices_by_key or move not in MOVES:
            return {}
        choices_by_key[key] = move
    return choices_by_key if choices_by_key.keys() == allowed else {}


def propose_mv_dance(
    db, settings, mv_proj, master: MVMusicMaster, *, choices: DanceChoices,
    keys: list[str] | None, use_llm: bool, llm_profile_id: str | None,
) -> dict[str, Any]:
    tl = db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
    if tl is None or tl.master_id != master.id:
        raise _error("MV_TIMELINE_REQUIRED", "先完成普通自动排片，再选择需要编舞的片段。")
    segs = _segments(db, tl.id)
    target = set(keys) if keys is not None else {s.segment_key for s in segs}
    if (not target or (keys is not None and len(target) != len(keys))
            or not target <= {s.segment_key for s in segs}):
        raise _error("MV_DANCE_SEGMENTS_INVALID", "请从当前时间轴选择有效且不重复的片段。")
    _verify_video_asset(db, mv_proj.project_id, choices.video_asset_id)
    analysis = db.scalar(select(MVMusicAnalysis).where(
        MVMusicAnalysis.master_id == master.id,
        MVMusicAnalysis.project_id == mv_proj.project_id,
        MVMusicAnalysis.analyzer_name == "ffmpeg_energy_v1",
    ).order_by(MVMusicAnalysis.created_at.desc()).limit(1))
    beats = analysis.candidate_beats_json or [] if analysis else []
    # The energy analyser folds estimated BPM into a range; don't blindly extrapolate
    # quarter notes from a potentially half/double-tempo numeric result.
    hints = {s.segment_key: accent_samples(beats, s.start_sample, s.end_sample, master.sample_rate) for s in segs}
    editable = [s for s in segs if s.segment_key in target and not s.locked_by_user and s.performance_mode != "plate"]
    editable_keys = {s.segment_key for s in editable}
    scene_desc = [{
        "key": s.segment_key, "ordinal": s.ordinal, "singing": s.performance_mode == "singing",
        "duration_s": round((s.end_sample - s.start_sample) / master.sample_rate, 2),
        "continuity_mode": s.continuity_mode,
        "accent_offsets_s": [round((p - s.start_sample) / master.sample_rate, 2) for p in hints[s.segment_key]],
    } for s in editable]
    llm: dict[str, Move] = {}
    if use_llm and scene_desc:
        try:
            llm = _llm_moves(db, settings, scene_desc, choices, llm_profile_id)
        except Exception:  # noqa: BLE001 - advisory model errors fall back to versioned local choreography
            pass
    known, preview = {}, []
    for s in segs:
        if s.segment_key not in editable_keys:
            known[s.segment_key] = (s.performance_plan_json or {}).get(DANCE_PLAN_KEY)
            continue
        predecessor = known.get(s.continuity_source_segment_key) if s.continuity_mode == "latent_hold" else None
        segment_choices = (
            choices.model_copy(update={
                "video_start_ms": choices.video_start_ms + len(preview) * choices.video_length_ms,
            })
            if choices.video_asset_id else choices
        )
        plan = make_dance_plan(
            start=s.start_sample, end=s.end_sample, ordinal=s.ordinal, predecessor=predecessor,
            choices=segment_choices, accents=hints[s.segment_key], move=llm.get(s.segment_key),
        )
        known[s.segment_key] = plan.canonical()
        baseline = _plain_prompt(s, master.sample_rate)
        preview.append({
            "segment_key": s.segment_key, "ordinal": s.ordinal, "plan": plan.canonical(),
            "prompt_before": s.prompt_text,
            "prompt_after": dance_visual_prompt(baseline, known[s.segment_key], master.sample_rate),
            "prior_motion": (s.lora_selection_json or {}).get("motion_lora_preset")
            or (mv_proj.lora_selection_json or {}).get("motion_lora_preset"),
            "singing_preserved": s.performance_mode == "singing",
            "continuity_mode": s.continuity_mode, "candidate_present": bool(s.active_candidate_job_id),
        })
    return {
        "master_id": master.id, "total_frames": tl.total_frames, "llm_used": bool(llm),
        "source": "llm" if llm else "local_rules", "segments": [],
        DANCE_PLAN_KEY: {
            "expected_revision_no": tl.revision_no, "expected_master_sha256": master.sha256,
            "source_analysis_id": analysis.id if analysis else None,
            "skipped": sorted(target - editable_keys),
            "rows": preview,
        },
    }


def _verify_video_asset(db, pid: str, asset_id: str | None) -> Asset | None:
    if not asset_id:
        return None
    asset = db.get(Asset, asset_id)
    if asset is None or asset.project_id != pid or asset.kind != "video" or not asset.approved:
        raise _error("MV_DANCE_REFERENCE_INVALID", "请选择当前 MV 已导入的参考视频。")
    return asset


def _payload(seg: MVSegment) -> dict[str, Any]:
    # Stored (not projected) values. The original save path carries existing lock provenance.
    return {
        "segment_key": seg.segment_key, "start_sample": seg.start_sample, "end_sample": seg.end_sample,
        "prompt_text": seg.prompt_text, "performance_mode": seg.performance_mode,
        "audio_lock_mode": seg.audio_lock_mode, "continuity_mode": seg.continuity_mode,
        "continuity_source_segment_key": seg.continuity_source_segment_key,
        "reference_bindings": list(seg.reference_bindings_json or []),
        "performance_plan": dict(seg.performance_plan_json or {}) or None,
        "lora_selection": dict(seg.lora_selection_json or {}) or None,
        "seed": seg.seed, "locked_by_user": seg.locked_by_user,
    }


def _dance_fields(payload: dict) -> dict[str, Any]:
    return {
        "prompt_text": payload["prompt_text"],
        DANCE_PLAN_KEY: (payload["performance_plan"] or {}).get(DANCE_PLAN_KEY),
        "motion": (payload["lora_selection"] or {}).get("motion_lora_preset"),
        "video": [v for v in payload["reference_bindings"] if v.get("role") == "dance_motion"],
    }


def _merge_fields(payload: dict, fields: dict) -> None:
    if "prompt_text" in fields:
        payload["prompt_text"] = fields["prompt_text"]
    if DANCE_PLAN_KEY in fields:
        perf = dict(payload["performance_plan"] or {})
        if fields[DANCE_PLAN_KEY] is None:
            perf.pop(DANCE_PLAN_KEY, None)
        else:
            perf[DANCE_PLAN_KEY] = fields[DANCE_PLAN_KEY]
        payload["performance_plan"] = perf or None
    if "motion" in fields:
        loras = dict(payload["lora_selection"] or {})
        if fields["motion"] is None:
            loras.pop("motion_lora_preset", None)
        else:
            loras["motion_lora_preset"] = fields["motion"]
        payload["lora_selection"] = loras or None
    if "video" in fields:
        payload["reference_bindings"] = [
            *[v for v in payload["reference_bindings"] if v.get("role") != "dance_motion"], *fields["video"],
        ]


def adopt_mv_dance(db, pid: str, request: DanceAdoption) -> dict[str, Any]:
    from shine.mv.service import _begin_mv_write, require_mv_project, save_timeline_segments

    _begin_mv_write(db)
    _, mv_proj = require_mv_project(db, pid)
    master = db.get(MVMusicMaster, mv_proj.current_master_id)
    current = db.get(MVTimelineRevision, mv_proj.current_timeline_revision_id)
    if master is None or current is None or master.sha256 != request.expected_master_sha256:
        raise _error("MV_MASTER_SHA_MISMATCH", "母带已更新，请重新预览舞蹈建议。")
    if current.revision_no != request.expected_revision_no:
        raise _error("MV_TIMELINE_REVISION_CONFLICT", "排片已更新，请重新预览舞蹈建议。")
    segs = _segments(db, current.id)
    changes = {row.segment_key: row for row in request.changes}
    if len(changes) != len(request.changes) or (bool(changes) == bool(request.undo_revision_id)):
        raise _error("MV_DANCE_SEGMENTS_INVALID", "一次操作请选择要采用的片段，或单独撤销已采用版本。")
    by_key = {s.segment_key: s for s in segs}
    if not changes.keys() <= by_key.keys():
        raise _error("MV_DANCE_SEGMENTS_INVALID", "舞蹈片段不在当前已保存的排片。")
    analysis_id = request.source_analysis_id
    if analysis_id:
        analysis = db.get(MVMusicAnalysis, analysis_id)
        if analysis is None or analysis.project_id != pid or analysis.master_id != master.id:
            raise _error("MV_ANALYSIS_OUTDATED", "节拍建议不属于当前母带，请重新预览。")
    undo: dict[str, tuple[dict, dict]] = {}
    preserved = []
    if request.undo_revision_id:
        event = db.scalar(select(AuditEvent).where(
            AuditEvent.project_id == pid, AuditEvent.entity_id == request.undo_revision_id,
            AuditEvent.event_type == "MV_DANCE_ADOPTED",
        ))
        adopted = db.get(MVTimelineRevision, request.undo_revision_id) if event else None
        parent = db.get(MVTimelineRevision, event.payload.get("parent_revision_id", "")) if event else None
        if adopted is None or parent is None or current.master_id != parent.master_id:
            raise _error("MV_DANCE_UNDO_INVALID", "撤销版本不属于本作品的当前母带。")
        before = {s.segment_key: _dance_fields(_payload(s)) for s in _segments(db, parent.id)}
        after = {s.segment_key: _dance_fields(_payload(s)) for s in _segments(db, adopted.id)}
        undo = {k: (before[k], after[k]) for k in event.payload["changed_keys"] if k in before and k in after}
    payloads, changed = [], []
    adopted_plans = {s.segment_key: (s.performance_plan_json or {}).get(DANCE_PLAN_KEY) for s in segs}
    for s in segs:
        payload = _payload(s)
        payloads.append(payload)
        key = s.segment_key
        if key not in changes and key not in undo:
            continue
        if s.locked_by_user or s.performance_mode == "plate":
            preserved.append(key)
            continue
        base = _dance_fields(payload)
        if key in undo:
            before, after = undo[key]
            fields = {k: value for k, value in before.items() if base[k] == after[k]}
            if any(base[k] != after[k] for k in before):
                preserved.append(key)
            # Don't restore an old motion binding alone while a newer range was retained.
            if ("video" in fields) != (DANCE_PLAN_KEY in fields):
                fields.pop(DANCE_PLAN_KEY, None)
                fields.pop("video", None)
        else:
            choice = changes[key]
            plan = choice.plan
            fields = {"motion": None if choice.preset == "inherit" else choice.preset}
            if plan is not None:
                if (plan.input_start, plan.input_end) != (s.start_sample, s.end_sample) or (
                    sorted(set(plan.accent_samples)) != plan.accent_samples
                    or any(not s.start_sample <= i < s.end_sample for i in plan.accent_samples)
                ):
                    raise _error("MV_DANCE_STALE_PLAN", "段落边界或节拍已变化，请重新预览。", segment_key=key)
                previous = (
                    adopted_plans.get(s.continuity_source_segment_key)
                    if s.continuity_mode == "latent_hold" else None
                )
                # A preview may have included an earlier row which the operator
                # unchecked. Never take that unadopted pose as a continuation fact.
                plan = plan.model_copy(update={"entry_support": (previous or {}).get("exit_support", "neutral")})
                video = _verify_video_asset(db, pid, plan.video_asset_id)
                fields[DANCE_PLAN_KEY] = plan.canonical()
                fields["video"] = [{
                    "source": "asset", "asset_id": video.id, "role": "dance_motion", "name": "Dance movement only",
                }] if video else []
            else:
                if choice.preset in MV_DANCE_PRESETS:
                    raise _error("MV_DANCE_PLAN_REQUIRED", "启用舞蹈模型前，请先为本段采用编舞。", segment_key=key)
                fields.update({DANCE_PLAN_KEY: None, "video": []})
            fields["prompt_text"] = dance_visual_prompt(
                _plain_prompt(s, master.sample_rate), fields[DANCE_PLAN_KEY], master.sample_rate,
            )
        _merge_fields(payload, fields)
        adopted_plans[key] = (payload["performance_plan"] or {}).get(DANCE_PLAN_KEY)
        if base != _dance_fields(payload):
            changed.append(key)
    if not changed:
        return {"timeline_revision_id": current.id, "revision_no": current.revision_no,
                "changed_segment_keys": [], "preserved_segment_keys": preserved, "reused": True}
    result = save_timeline_segments(
        db, pid, expected_revision_no=current.revision_no, expected_master_sha256=master.sha256,
        segments_in=payloads, source_kind="dance_undo" if undo else "dance_adopted",
    )
    add_audit(db, "local-user", "MV_DANCE_UNDONE" if undo else "MV_DANCE_ADOPTED", "mv_timeline_revision",
              result["timeline_revision_id"], {
                  "parent_revision_id": current.id, "changed_keys": changed, "version": DANCE_RULE_VERSION,
                  "source_analysis_id": analysis_id, "undo_revision_id": request.undo_revision_id,
              }, project_id=pid)
    return {**result, "changed_segment_keys": changed, "preserved_segment_keys": preserved}


def freeze_dance_motion_reference(settings, project_id, seg_key, dance, refs, stage_dir):
    """Freeze an authorized per-segment, video-only derivative in the existing run staging area."""
    from shine.mv.service import _canonical_sha, _safe_filename
    from shine.mv.timeline import _sha256_file

    match = [ref for ref in refs if ref["role"] == "dance_motion"]
    has_performer = any(
        ref["family"] == "image" and ref["role"] in {"subject", "character", "singer", "performer", "lead"}
        for ref in refs
    )
    if len(match) != 1 or not has_performer or (
        match[0]["family"] != "video" or match[0]["asset_id"] != dance["video_asset_id"]
    ):
        raise _error("MV_DANCE_REFERENCE_INVALID", "跟舞需要指定动作视频和当前出镜者参考图。", segment_key=seg_key)
    source = match[0]
    path = Path(source["path"])
    try:
        if not path.is_relative_to((Path(settings.data_dir) / "mv" / project_id / "references").resolve()):
            raise _error("MV_DANCE_REFERENCE_INVALID", "动作视频不在当前 MV 的素材目录。", segment_key=seg_key)
        if _sha256_file(path) != source["sha256"]:
            raise _error("MV_DANCE_REFERENCE_CHANGED", "参考视频已变化，请重新导入。", segment_key=seg_key)
        _, _, _, fps = count_decoded_video_frames(path, ffprobe_path=settings.ffprobe_path)
        if not fps or float(fps) <= 0:
            raise _error(
                "MV_DANCE_REFERENCE_FPS_UNKNOWN", "无法确认动作视频帧率，请重新导入常规视频。", segment_key=seg_key,
            )
        # Trim by the source frame clock, preserving its original motion speed. The
        # ordinary video-reference node resamples to the graph FPS after this crop.
        from fractions import Fraction

        rate = Fraction(str(fps)).limit_denominator(1001)
        first = round(dance["video_start_ms"] * rate / 1000)
        frames = round(dance["video_length_ms"] * rate / 1000)
        identity = {
            "asset_id": source["asset_id"], "source_sha256": source["sha256"],
            "start_frame": first, "frames": frames, "fps": f"{rate.numerator}/{rate.denominator}",
        }
        name = f"motion-{_safe_filename(seg_key)}-{_canonical_sha(identity)[:12]}.mp4"
        out = stage_dir / name
        proof = trim_and_strip_h3_video(
            path, out, trim_start_frame=first, target_frames=frames, fps_num=rate.numerator,
            fps_den=rate.denominator, ffmpeg_path=settings.ffmpeg_path, ffprobe_path=settings.ffprobe_path,
        )
    except (MVTimelineError, OSError) as exc:
        raise _error("MV_DANCE_REFERENCE_TRIM_FAILED", f"无法截取静音动作参考：{exc}", segment_key=seg_key) from exc
    replacement = {
        **source, "path": str(out), "filename": name, "sha256": proof["sha256"], "content_type": "video/mp4",
        "name": "Movement timing only", "motion_reference": {**identity, "audio_stripped": True},
    }
    return [
        replacement if ref is source else ref for ref in refs
        if ref is source or ref["family"] != "video" or ref["asset_id"] != source["asset_id"]
    ]
