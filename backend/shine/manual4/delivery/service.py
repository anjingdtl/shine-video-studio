"""Manual4 Stage 4 episode delivery assembly, versioning & human acceptance."""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.foundation.delivery_format import (
    DEFAULT_DELIVERY_FORMAT,
    delivery_content_type_for_path,
    delivery_format_from_path,
    delivery_format_options,
    get_delivery_format_spec,
)
from shine.foundation.h3 import LMS_SECOND_PASS_RECIPE, SecondPassConfig
from shine.manual4.delivery.assembler import (
    INCLUDE_SUBTITLES_DEFAULT,
    SUBTITLE_FONT_SIZE_DEFAULT,
    M4ClipSpec,
    assemble_m4_episode_reel,
    build_episode_srt,
    clamp_m4_subtitle_font_size,
)
from shine.manual4.delivery.technical_qc import M4TechnicalExpectations, run_m4_technical_qc
from shine.manual4.production.service import _job_elapsed_seconds, evaluate_shot_retake_eligibility
from shine.manual4.status.readiness import current_passed_jobs_by_shot, evaluate_m4_readiness
from shine.manual4.storage.files import safe_m4_path, sha256_file, store_m4_bytes
from shine.manual4.storage.models import (
    M4_ACTIVE_RUN_STATUSES,
    M4AuditEvent,
    M4Delivery,
    M4DeliveryAcceptance,
    M4EpisodePlan,
    M4ExecutionSnapshot,
    M4Job,
    M4JobAttempt,
    M4ManualPromptRevision,
    M4ProductionRun,
    M4Project,
    M4Shot,
    M4StoryboardRevision,
    m4_utcnow,
)


def _fresh_passed_jobs_by_shot(
    m4_db: Session,
    project_id: str,
    shots: list[M4Shot],
) -> tuple[dict[str, list[M4Job]], dict[str, M4ManualPromptRevision]]:
    """Select only current-revision, non-stale passed jobs preferring real renders over mock."""
    shot_ids = [s.id for s in shots]
    if not shot_ids:
        return {}, {}
    frozen_by_shot: dict[str, M4ManualPromptRevision] = {}
    for pr in m4_db.scalars(
        select(M4ManualPromptRevision)
        .where(
            M4ManualPromptRevision.shot_id.in_(shot_ids),
            M4ManualPromptRevision.status == "FROZEN",
        )
        .order_by(M4ManualPromptRevision.revision.desc())
    ).all():
        frozen_by_shot.setdefault(pr.shot_id, pr)

    jobs = m4_db.scalars(
        select(M4Job)
        .where(
            M4Job.project_id == project_id,
            M4Job.shot_id.in_(shot_ids),
            M4Job.status == "PASSED",
        )
        .order_by(M4Job.created_at.desc())
    ).all()
    grouped = current_passed_jobs_by_shot(shots, frozen_by_shot, jobs)

    for sid, jobs in grouped.items():
        grouped[sid] = sorted(
            jobs,
            key=lambda j: (1 if j.provider != "mock" else 0, j.created_at),
            reverse=True,
        )
    return grouped, frozen_by_shot

ACCEPTANCE_DECISIONS = {"accepted", "rejected"}


def _canonical_sha(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _serialize_acceptance(row: M4DeliveryAcceptance | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "delivery_id": row.delivery_id,
        "decision": row.decision,
        "watched": bool(row.watched),
        "evidence": row.evidence,
        "delivery_sha256": row.delivery_sha256,
        "actor": row.actor,
        "request_id": row.request_id,
        "created_at": row.created_at,
    }


def _delivery_shot_coverage(
    edl_json: list[dict[str, Any]] | None,
    episode_shot_ids: set[str] | None,
) -> tuple[list[str], bool]:
    edl = [item for item in (edl_json or []) if isinstance(item, dict)]
    codes = [str(item.get("shot_code") or "").strip() for item in edl if str(item.get("shot_code") or "").strip()]
    if not episode_shot_ids:
        return codes, False
    included_ids = {str(item.get("shot_id") or "").strip() for item in edl if str(item.get("shot_id") or "").strip()}
    return codes, not episode_shot_ids.issubset(included_ids)


def _serialize_delivery(
    row: M4Delivery,
    acceptance: M4DeliveryAcceptance | None = None,
    *,
    episode_shot_ids: set[str] | None = None,
) -> dict[str, Any]:
    elapsed_seconds = (
        max(0, round((row.updated_at - row.created_at).total_seconds()))
        if row.status == "DELIVERED" and row.created_at and row.updated_at
        else None
    )
    included_codes, is_partial = _delivery_shot_coverage(row.edl_json, episode_shot_ids)
    file_ext = Path(row.storage_path).suffix.lower() if row.storage_path else ".mkv"
    return {
        "id": row.id,
        "project_id": row.project_id,
        "run_id": row.run_id,
        "episode_id": row.episode_id,
        "version": row.version,
        "status": row.status,
        "shots_digest": row.shots_digest,
        "edl_json": row.edl_json,
        "included_shot_codes": included_codes,
        "is_partial": is_partial,
        "sha256": row.sha256,
        "byte_size": row.byte_size,
        "duration_s": row.duration_s,
        "width": row.width,
        "height": row.height,
        "fps": row.fps,
        "delivery_format": delivery_format_from_path(row.storage_path),
        "file_extension": file_ext,
        "content_type": delivery_content_type_for_path(row.storage_path) if row.storage_path else "video/x-matroska",
        "elapsed_seconds": elapsed_seconds,
        "is_mock": bool(row.is_mock),
        "has_subtitles": bool((row.subtitle_srt or "").strip()),
        "error_code": row.error_code,
        "error_detail": row.error_detail,
        "media_url": f"/api/v1/manual4/projects/{row.project_id}/deliveries/{row.id}/media" if row.sha256 else None,
        "subtitle_url": (
            f"/api/v1/manual4/projects/{row.project_id}/deliveries/{row.id}/subtitles.srt"
            if (row.subtitle_srt or "").strip()
            else None
        ),
        "acceptance": _serialize_acceptance(acceptance),
        "created_at": row.created_at,
    }


def _sanitize_run_config(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep only M4SnapshotConfigBody-compatible fields from an execution snapshot."""
    if not isinstance(raw, dict):
        return None
    sp_raw = raw.get("second_pass")
    second_pass: dict[str, Any] | None = None
    if isinstance(sp_raw, dict) and sp_raw.get("enabled") and sp_raw.get("recipe_id") == LMS_SECOND_PASS_RECIPE:
        second_pass = SecondPassConfig.model_validate(sp_raw).model_dump(mode="json")
    elif isinstance(sp_raw, dict) and sp_raw.get("enabled"):
        second_pass = {
            "enabled": True,
            "denoise": float(sp_raw.get("denoise", 0.25)),
            "latent_scale": float(sp_raw.get("latent_scale", 1.0)),
            "nfe": str(sp_raw.get("nfe", "8")),
        }
    loras_out: list[dict[str, Any]] = []
    for item in raw.get("style_loras") or []:
        if not isinstance(item, dict):
            continue
        lora_id = str(item.get("lora_id") or "").strip()
        sha256 = str(item.get("sha256") or "").strip().lower()
        if not lora_id or len(sha256) != 64:
            continue
        loras_out.append(
            {
                "lora_id": lora_id,
                "lora_name": str(item.get("lora_name") or ""),
                "sha256": sha256,
                "strength_model": float(item.get("strength_model", 0.65)),
                "trigger_word": str(item.get("trigger_word") or ""),
            }
        )
    up_raw = raw.get("upscale")
    upscale: dict[str, Any] | None = None
    if isinstance(up_raw, dict) and up_raw.get("enabled"):
        upscale = {
            "enabled": True,
            "engine": str(up_raw.get("engine") or "relayvsr"),
            "variant": str(up_raw.get("variant") or "x2"),
            "quality_preset": str(up_raw.get("quality_preset") or "balanced"),
        }
    return {
        "variant_id": str(raw.get("variant_id") or "h3-ref2va-int8-convrot"),
        "accelerator_id": str(raw.get("accelerator_id") or "native20"),
        "resolution_scale": float(raw.get("resolution_scale", 0.5)),
        "second_pass": second_pass,
        **({"upscale": upscale} if upscale is not None else {}),
        "seed": int(raw.get("seed", 77)),
        "provider": str(raw.get("provider") or "comfyui"),
        "style_loras": loras_out,
    }


def _job_media_url(job: M4Job) -> str | None:
    if not job.output_storage_path:
        return None
    return f"/api/v1/manual4/projects/{job.project_id}/jobs/{job.id}/media"


def get_delivery_state(m4_db: Session, project: M4Project) -> dict[str, Any]:
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    deliveries = m4_db.scalars(
        select(M4Delivery)
        .where(M4Delivery.project_id == project.id)
        .order_by(M4Delivery.version.desc(), M4Delivery.created_at.desc())
    ).all()
    acc_by_deliv: dict[str, M4DeliveryAcceptance] = {}
    if deliveries:
        for acc in m4_db.scalars(
            select(M4DeliveryAcceptance)
            .where(M4DeliveryAcceptance.delivery_id.in_([d.id for d in deliveries]))
            .order_by(M4DeliveryAcceptance.created_at.asc(), M4DeliveryAcceptance.id.asc())
        ).all():
            acc_by_deliv[acc.delivery_id] = acc

    active_run = m4_db.scalar(
        select(M4ProductionRun)
        .where(
            M4ProductionRun.project_id == project.id,
            M4ProductionRun.status.in_(M4_ACTIVE_RUN_STATUSES),
        )
        .order_by(M4ProductionRun.created_at.desc())
        .limit(1)
    )

    episodes_data: list[dict[str, Any]] = []
    ep_shot_ids_map: dict[str, set[str]] = {}
    if confirmed is not None:
        episodes = m4_db.scalars(
            select(M4EpisodePlan)
            .where(M4EpisodePlan.storyboard_revision_id == confirmed.id)
            .order_by(M4EpisodePlan.episode_no)
        ).all()
        shots = m4_db.scalars(
            select(M4Shot)
            .where(M4Shot.storyboard_revision_id == confirmed.id)
            .order_by(M4Shot.episode_id, M4Shot.shot_no)
        ).all()
        passed_jobs_by_shot, frozen_by_shot = _fresh_passed_jobs_by_shot(m4_db, project.id, shots)
        shot_ids = [s.id for s in shots]
        latest_job_by_shot: dict[str, M4Job] = {}
        invalidated_by_shot: dict[str, M4ManualPromptRevision] = {}
        if shot_ids:
            for job in m4_db.scalars(
                select(M4Job)
                .where(M4Job.project_id == project.id, M4Job.shot_id.in_(shot_ids))
                .order_by(M4Job.created_at.desc(), M4Job.ordinal.desc())
            ).all():
                latest_job_by_shot.setdefault(job.shot_id, job)
            for pr in m4_db.scalars(
                select(M4ManualPromptRevision)
                .where(
                    M4ManualPromptRevision.shot_id.in_(shot_ids),
                    M4ManualPromptRevision.status == "INVALIDATED",
                )
                .order_by(M4ManualPromptRevision.revision.desc())
            ).all():
                invalidated_by_shot.setdefault(pr.shot_id, pr)

        tracked_job_ids = list(
            {
                *(j.id for jobs in passed_jobs_by_shot.values() for j in jobs),
                *(j.id for j in latest_job_by_shot.values()),
            }
        )
        attempts_by_job: dict[str, list[M4JobAttempt]] = {}
        if tracked_job_ids:
            for att in m4_db.scalars(
                select(M4JobAttempt)
                .where(M4JobAttempt.job_id.in_(tracked_job_ids))
                .order_by(M4JobAttempt.attempt_no.asc())
            ).all():
                attempts_by_job.setdefault(att.job_id, []).append(att)

        run_ids = list(
            {
                *(j.run_id for jobs in passed_jobs_by_shot.values() for j in jobs if j.run_id),
                *(j.run_id for j in latest_job_by_shot.values() if j.run_id),
            }
        )
        run_config_by_run_id: dict[str, dict[str, Any]] = {}
        if run_ids:
            runs_by_id = {
                r.id: r
                for r in m4_db.scalars(
                    select(M4ProductionRun).where(M4ProductionRun.id.in_(run_ids))
                ).all()
            }
            snap_ids = [r.execution_snapshot_id for r in runs_by_id.values() if r.execution_snapshot_id]
            snaps_by_id = (
                {
                    sn.id: sn
                    for sn in m4_db.scalars(
                        select(M4ExecutionSnapshot).where(M4ExecutionSnapshot.id.in_(snap_ids))
                    ).all()
                }
                if snap_ids
                else {}
            )
            for rid, run_row in runs_by_id.items():
                snap = snaps_by_id.get(run_row.execution_snapshot_id)
                sanitized = _sanitize_run_config(snap.config_json if snap else None)
                if sanitized is not None:
                    run_config_by_run_id[rid] = sanitized

        for ep in episodes:
            ep_shots = [s for s in shots if s.episode_id == ep.id]
            ep_shot_ids = {s.id for s in ep_shots}
            ep_shot_ids_map[ep.id] = ep_shot_ids
            ep_deliveries = [
                _serialize_delivery(d, acc_by_deliv.get(d.id), episode_shot_ids=ep_shot_ids)
                for d in deliveries
                if d.episode_id == ep.id
            ]
            shot_options: list[dict[str, Any]] = []
            for s in ep_shots:
                lj = latest_job_by_shot.get(s.id)
                prompt_row = frozen_by_shot.get(s.id) or invalidated_by_shot.get(s.id)
                can_retake, retake_blocker = evaluate_shot_retake_eligibility(
                    m4_db,
                    s,
                    active_run=active_run,
                    latest_job=lj,
                    prompt_row=prompt_row,
                )
                shot_options.append(
                    {
                        "shot_id": s.id,
                        "shot_code": s.shot_code,
                        "target_seconds": s.target_seconds,
                        "summary": s.summary,
                        "can_retake": can_retake,
                        "retake_blocker": retake_blocker,
                        "latest_job": (
                            {
                                "id": lj.id,
                                "status": lj.status,
                                "provider": lj.provider,
                                "elapsed_seconds": _job_elapsed_seconds(lj, attempts_by_job.get(lj.id)),
                                "failure_code": lj.failure_code,
                                "failure_detail": lj.failure_detail,
                                "media_url": _job_media_url(lj),
                                "created_at": lj.created_at,
                            }
                            if lj is not None
                            else None
                        ),
                        "passed_jobs": [
                            {
                                "id": j.id,
                                "output_sha256": j.output_sha256,
                                "measured_duration_s": j.measured_duration_s,
                                "measured_width": j.measured_width,
                                "measured_height": j.measured_height,
                                "measured_fps": j.measured_fps,
                                "elapsed_seconds": _job_elapsed_seconds(j, attempts_by_job.get(j.id)),
                                "provider": j.provider,
                                "media_url": _job_media_url(j),
                                "run_config": run_config_by_run_id.get(j.run_id),
                                "created_at": j.created_at,
                            }
                            for j in passed_jobs_by_shot.get(s.id, [])
                        ],
                    }
                )
            passed_shots_count = sum(1 for so in shot_options if len(so["passed_jobs"]) > 0)
            episodes_data.append(
                {
                    "id": ep.id,
                    "episode_no": ep.episode_no,
                    "episode_code": ep.episode_code,
                    "title": ep.title,
                    "ready_to_assemble": bool(shot_options) and passed_shots_count == len(shot_options),
                    "passed_shots_count": passed_shots_count,
                    "can_assemble_selected": passed_shots_count > 0,
                    "shots": shot_options,
                    "deliveries": ep_deliveries,
                }
            )

    verdict = evaluate_m4_readiness(m4_db, project)
    return {
        "confirmed_revision": {"id": confirmed.id, "revision": confirmed.revision} if confirmed else None,
        "has_active_run": active_run is not None,
        "assembly_defaults": {
            "include_subtitles": INCLUDE_SUBTITLES_DEFAULT,
            "burn_subtitles": False,
            "subtitle_font_size": SUBTITLE_FONT_SIZE_DEFAULT,
            "delivery_format": DEFAULT_DELIVERY_FORMAT,
            "delivery_format_options": delivery_format_options(),
        },
        "episodes": episodes_data,
        "deliveries": [
            _serialize_delivery(d, acc_by_deliv.get(d.id), episode_shot_ids=ep_shot_ids_map.get(d.episode_id))
            for d in deliveries
        ],
        "readiness": verdict.model_dump(),
    }


def _resolve_episode_assembly_shots(
    ep_shots: list[M4Shot],
    shot_ids: list[str] | None,
) -> list[M4Shot]:
    """Single adjudicator for which episode shots (and in what order) enter FFmpeg assembly."""
    if shot_ids is None:
        return list(ep_shots)
    cleaned = [str(sid or "").strip() for sid in shot_ids if str(sid or "").strip()]
    if not cleaned:
        raise HTTPException(
            422,
            {
                "code": "M4_DELIVERY_EMPTY_SHOT_SELECTION",
                "message": "请至少勾选 1 个已完成镜次进行组合合成。",
            },
        )
    by_id = {sh.id: sh for sh in ep_shots}
    seen: set[str] = set()
    selected: list[M4Shot] = []
    for sid in cleaned:
        if sid in seen:
            raise HTTPException(
                422,
                {
                    "code": "M4_DELIVERY_INVALID_SHOT_SELECTION",
                    "message": "所选组合镜次包含重复镜头，请调整后再合成。",
                },
            )
        sh = by_id.get(sid)
        if sh is None:
            raise HTTPException(
                422,
                {
                    "code": "M4_DELIVERY_INVALID_SHOT_SELECTION",
                    "message": "所选镜次不属于当前分集或当前已确认分镜版本。",
                },
            )
        seen.add(sid)
        selected.append(sh)
    return selected


def assemble_episode_delivery(
    m4_db: Session,
    m4_root: Path,
    project: M4Project,
    episode_id: str,
    *,
    actor: str,
    shot_ids: list[str] | None = None,
    job_overrides: dict[str, str] | None = None,
    include_subtitles: bool = INCLUDE_SUBTITLES_DEFAULT,
    burn_subtitles: bool = False,
    subtitle_font_size: int = SUBTITLE_FONT_SIZE_DEFAULT,
    delivery_format: str = DEFAULT_DELIVERY_FORMAT,
    assembler_stub: Any = None,
) -> dict[str, Any]:
    try:
        fmt_spec = get_delivery_format_spec(delivery_format)
    except ValueError as exc:
        raise HTTPException(
            422,
            {"code": "M4_DELIVERY_FORMAT_INVALID", "message": f"不支持的成片封装格式：{delivery_format}"},
        ) from exc
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(409, {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先在①确认分镜计划。"})

    ep = m4_db.get(M4EpisodePlan, episode_id)
    if ep is None or ep.project_id != project.id or ep.storyboard_revision_id != confirmed.id:
        raise HTTPException(404, {"code": "M4_EPISODE_NOT_FOUND", "message": "未找到目标分集。"})

    all_ep_shots = list(
        m4_db.scalars(
            select(M4Shot).where(M4Shot.episode_id == ep.id).order_by(M4Shot.shot_no.asc())
        ).all()
    )
    if not all_ep_shots:
        raise HTTPException(409, {"code": "M4_EPISODE_EMPTY", "message": "分集内没有任何镜头。"})
    ep_shot_ids = {s.id for s in all_ep_shots}
    shots = _resolve_episode_assembly_shots(all_ep_shots, shot_ids)

    overrides = dict(job_overrides or {})
    clips_with_dialogue: list[tuple[M4ClipSpec, list[dict[str, Any]], M4Job]] = []
    overlap_trimmed_by_clip: list[bool] = []
    prev_chosen_job: M4Job | None = None
    fresh_by_shot, frozen_by_shot = _fresh_passed_jobs_by_shot(m4_db, project.id, shots)
    for sh in shots:
        chosen: M4Job | None = None
        if sh.id in overrides:
            chosen = m4_db.get(M4Job, overrides[sh.id])
            frozen = frozen_by_shot.get(sh.id)
            if (
                chosen is None
                or chosen.shot_id != sh.id
                or chosen.status != "PASSED"
                or chosen.shot_revision != sh.revision
                or frozen is None
                or chosen.prompt_sha256 != frozen.prompt_sha256
                or chosen.reference_manifest_sha256 != frozen.reference_manifest_sha256
            ):
                raise HTTPException(
                    409,
                    {
                        "code": "M4_OVERRIDE_JOB_NOT_PASSED",
                        "message": f"镜头 {sh.shot_code} 指定的替代任务未通过或已过期。",
                    },
                )
        else:
            cands = fresh_by_shot.get(sh.id, [])
            chosen = cands[0] if cands else None
        if chosen is None or not chosen.output_storage_path:
            raise HTTPException(
                409,
                {
                    "code": "M4_DELIVERY_MISSING_PASSED_SHOT",
                    "shot_code": sh.shot_code,
                    "message": f"镜头 {sh.shot_code} 尚无通过质检的视频产物，不能合成成片。",
                },
            )
        dur = float(chosen.measured_duration_s or sh.target_seconds)
        # A take that continues the previous shot opens with that shot's real tail (kept as
        # latents so the join adds no generation); it was already shown, so it is cut here --
        # but only when the immediately preceding clip in this EDL is that exact source job.
        # An independent group start (or a reordered/subset placement without its source right
        # before it) never has its opening overlap trimmed away.
        hold_overlap = int(chosen.hold_overlap_frames or 0)
        overlap_trimmed = bool(
            hold_overlap > 0
            and prev_chosen_job is not None
            and chosen.previous_job_id == prev_chosen_job.id
        )
        clip = M4ClipSpec(
            job_id=chosen.id,
            shot_id=sh.id,
            shot_code=sh.shot_code,
            storage_path=chosen.output_storage_path,
            expected_sha256=chosen.output_sha256,
            in_s=(float(hold_overlap) / 24.0) if overlap_trimmed else 0.0,
            out_s=dur,
            target_width=int(chosen.measured_width or 1344),
            target_height=int(chosen.measured_height or 768),
        )
        clips_with_dialogue.append((clip, list(sh.dialogue or []), chosen))
        overlap_trimmed_by_clip.append(overlap_trimmed)
        prev_chosen_job = chosen

    font_size = clamp_m4_subtitle_font_size(subtitle_font_size)
    srt_text = build_episode_srt([(c, d) for c, d, _j in clips_with_dialogue]) if include_subtitles else ""
    effective_burn = bool(burn_subtitles and srt_text.strip())
    edl = [
        {
            "ordinal": idx,
            "shot_id": c.shot_id,
            "shot_code": c.shot_code,
            "job_id": c.job_id,
            "sha256": c.expected_sha256,
            "in_s": c.in_s,
            "out_s": c.out_s,
            "overlap_trimmed": overlap_trimmed_by_clip[idx],
        }
        for idx, (c, _d, _j) in enumerate(clips_with_dialogue)
    ]
    shots_digest = _canonical_sha(
        {
            "edl": edl,
            "delivery_format": fmt_spec.format_id,
            "burn_subtitles": effective_burn,
            "subtitle_font_size": font_size if effective_burn else None,
            "srt": srt_text,
        }
    )
    is_mock = any(j.provider == "mock" for _c, _d, j in clips_with_dialogue)

    existing_same = m4_db.scalar(
        select(M4Delivery)
        .where(
            M4Delivery.project_id == project.id,
            M4Delivery.episode_id == ep.id,
            M4Delivery.shots_digest == shots_digest,
            M4Delivery.status == "DELIVERED",
        )
        .order_by(M4Delivery.version.desc())
        .limit(1)
    )
    if existing_same is not None and existing_same.storage_path and existing_same.sha256:
        cached_file = safe_m4_path(m4_root, existing_same.storage_path)
        if cached_file.is_file() and sha256_file(cached_file) == existing_same.sha256:
            latest_acc = m4_db.scalar(
                select(M4DeliveryAcceptance)
                .where(M4DeliveryAcceptance.delivery_id == existing_same.id)
                .order_by(M4DeliveryAcceptance.created_at.desc(), M4DeliveryAcceptance.id.desc())
                .limit(1)
            )
            return _serialize_delivery(existing_same, latest_acc, episode_shot_ids=ep_shot_ids)

    latest_ver = m4_db.scalar(
        select(M4Delivery.version)
        .where(M4Delivery.project_id == project.id, M4Delivery.episode_id == ep.id)
        .order_by(M4Delivery.version.desc())
        .limit(1)
    )
    next_ver = int(latest_ver or 0) + 1
    out_filename = f"{ep.episode_code}_v{next_ver}{fmt_spec.extension}"

    assembly_started_at = m4_utcnow()
    if assembler_stub is not None:
        stub_kwargs: dict[str, Any] = {
            "episode_code": ep.episode_code,
            "clips": [c for c, _d, _j in clips_with_dialogue],
            "subtitle_srt": srt_text,
        }
        sig = inspect.signature(assembler_stub)
        if "burn_subtitles" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            stub_kwargs["burn_subtitles"] = effective_burn
        if "subtitle_font_size" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            stub_kwargs["subtitle_font_size"] = font_size
        if "delivery_format" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            stub_kwargs["delivery_format"] = fmt_spec.format_id
        stub_res = assembler_stub(**stub_kwargs)
        raw_bytes = stub_res["bytes"] if isinstance(stub_res, dict) else bytes(stub_res)
        rel_path, digest, _abs = store_m4_bytes(m4_root, project.id, "deliveries", out_filename, raw_bytes)
        out_meta = {
            "storage_path": rel_path,
            "sha256": digest,
            "byte_size": len(raw_bytes),
            "duration_s": round(sum(c.duration_s for c, _d, _j in clips_with_dialogue), 3),
            "width": clips_with_dialogue[0][0].target_width,
            "height": clips_with_dialogue[0][0].target_height,
            "fps": 24.0,
        }
        is_mock = bool(stub_res.get("is_mock", True)) if isinstance(stub_res, dict) else True
    else:
        out_meta = assemble_m4_episode_reel(
            m4_root,
            project.id,
            [c for c, _d, _j in clips_with_dialogue],
            out_filename=out_filename,
            delivery_format=fmt_spec.format_id,
            subtitle_srt=srt_text,
            burn_subtitles=effective_burn,
            subtitle_font_size=font_size,
        )
        deliv_qc = run_m4_technical_qc(
            safe_m4_path(m4_root, out_meta["storage_path"]),
            expectations=M4TechnicalExpectations(
                duration_s=float(out_meta["duration_s"]),
                duration_tolerance_s=2.0,
                expect_audio=False,
                expected_fps=24.0,
                require_decodable=True,
            ),
        )
        if deliv_qc["result"] == "failed":
            raise HTTPException(
                409,
                {
                    "code": "M4_DELIVERY_QC_FAILED",
                    "message": "合轨成片未通过技术质检（请检查时长或音视频编码流）。",
                    "qc": deliv_qc,
                },
            )

    for entry, count in zip(edl, out_meta.get("segment_frames", []), strict=False):
        entry["rendered_frames"] = count
        entry["burn_subtitles"] = effective_burn
        entry["subtitle_font_size"] = font_size

    delivery = M4Delivery(
        project_id=project.id,
        run_id=clips_with_dialogue[-1][2].run_id,
        episode_id=ep.id,
        version=next_ver,
        idempotency_key=f"m4deliv:{project.id}:{ep.id}:v{next_ver}",
        edl_json=edl,
        shots_digest=shots_digest,
        status="DELIVERED",
        storage_path=out_meta["storage_path"],
        sha256=out_meta["sha256"],
        byte_size=out_meta["byte_size"],
        duration_s=out_meta["duration_s"],
        width=out_meta["width"],
        height=out_meta["height"],
        fps=out_meta["fps"],
        is_mock=is_mock,
        subtitle_srt=srt_text,
        created_at=assembly_started_at,
        updated_at=m4_utcnow(),
    )
    m4_db.add(delivery)
    m4_db.flush()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="delivery",
            episode_id=ep.id,
            event_type="M4_DELIVERY_ASSEMBLED",
            entity_type="m4_delivery",
            entity_id=delivery.id,
            payload={
                "episode_code": ep.episode_code,
                "version": next_ver,
                "sha256": out_meta["sha256"],
                "delivery_format": fmt_spec.format_id,
                "is_mock": is_mock,
                "include_subtitles": bool(include_subtitles),
                "has_subtitles": bool(srt_text.strip()),
                "burn_subtitles": effective_burn,
                "subtitle_font_size": font_size if effective_burn else None,
            },
        )
    )
    return _serialize_delivery(delivery, episode_shot_ids=ep_shot_ids)


def record_delivery_acceptance(
    m4_db: Session,
    m4_root: Path,
    project: M4Project,
    delivery_id: str,
    *,
    actor: str,
    decision: str,
    watched: bool,
    evidence: str,
    expected_sha256: str,
    request_id: str,
) -> dict[str, Any]:
    dec = (decision or "").strip().lower()
    if dec not in ACCEPTANCE_DECISIONS:
        raise HTTPException(422, {"code": "M4_ACCEPTANCE_DECISION_INVALID", "message": "仅支持 accepted 或 rejected。"})

    delivery = m4_db.get(M4Delivery, delivery_id)
    if delivery is None or delivery.project_id != project.id:
        raise HTTPException(404, {"code": "M4_DELIVERY_NOT_FOUND", "message": "成片交付版本不存在。"})
    if delivery.status != "DELIVERED" or not delivery.storage_path or not delivery.sha256:
        raise HTTPException(409, {"code": "M4_DELIVERY_NOT_READY", "message": "成片尚未合成成功，无法验收。"})
    if delivery.is_mock:
        raise HTTPException(
            409,
            {"code": "M4_MOCK_DELIVERY_NOT_ACCEPTABLE", "message": "Mock 演示合成件不允许记为正式人工验收通过。"},
        )
    if expected_sha256 != delivery.sha256:
        raise HTTPException(
            409,
            {"code": "M4_DELIVERY_VERSION_CHANGED", "message": "成片文件校验哈希已变化，请刷新观看后再验收。"},
        )
    abs_file = safe_m4_path(m4_root, delivery.storage_path)
    if not abs_file.is_file() or sha256_file(abs_file) != delivery.sha256:
        raise HTTPException(
            409,
            {"code": "M4_DELIVERY_FILE_CORRUPTED", "message": "成片磁盘文件缺失或哈希与台账不符，禁止验收。"},
        )
    if m4_db.scalar(select(M4DeliveryAcceptance.id).where(M4DeliveryAcceptance.request_id == request_id)):
        raise HTTPException(409, {"code": "M4_ACCEPTANCE_REQUEST_REPLAYED", "message": "重复的验收请求 ID。"})
    if dec == "accepted" and not watched:
        raise HTTPException(
            422,
            {"code": "M4_ACCEPTANCE_REQUIRES_WATCHED", "message": "请勾选「已完整观看成片」后再确认通过验收。"},
        )
    if dec == "rejected" and not (evidence or "").strip():
        raise HTTPException(422, {"code": "M4_REJECTION_REQUIRES_REASON", "message": "驳回验收必须填写具体原因。"})

    acc = M4DeliveryAcceptance(
        project_id=project.id,
        delivery_id=delivery.id,
        decision=dec,
        watched=bool(watched),
        evidence=(evidence or "").strip(),
        delivery_sha256=delivery.sha256,
        actor=actor,
        request_id=request_id,
    )
    m4_db.add(acc)
    m4_db.flush()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="delivery",
            episode_id=delivery.episode_id,
            event_type=f"M4_DELIVERY_{dec.upper()}",
            entity_type="m4_delivery",
            entity_id=delivery.id,
            payload={"version": delivery.version, "sha256": delivery.sha256, "watched": bool(watched)},
        )
    )
    return _serialize_acceptance(acc)
