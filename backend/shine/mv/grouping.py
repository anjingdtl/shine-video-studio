"""MV 分组接续边界提议、预览与原子应用。

复用既有单一写入口 ``save_timeline_segments``（含乐观锁 ``expected_revision_no``、母带哈希校验、
``_create_timeline_revision`` 边界规范化与 ``_refresh_continuity_stale``），不建第二套时间轴写库逻辑：
- 分段起止采样点、歌词字词、表演计划、歌手分工与母带主时钟一律不改；MV 只在既有分段之间选择组首。
- ``locked_by_user=True`` 的段保持原值并列入 ``locked_items``；现有 ``video_context`` / ``internal_cut``
  在自动建议中作为保留项如实列出，不冒充干净独立起拍。
- 第一期开场图仅支持普通参考：新绑定的构图图使用 ``role="composition"``（不影响 ``singer_label`` 与
  歌手分工）；已绑定图片保持其原 ``role`` 不动；MV 本轮不新增视觉第 0 帧引导。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.asset_center.models import LibraryAsset, LibraryVersion
from shine.foundation.grouped_continuity import (
    BOUNDARY_CONTINUE,
    BOUNDARY_INDEPENDENT,
    BOUNDARY_UNCHANGED,
    PLACEMENT_GUIDE_FRAME_0,
    PLACEMENT_REFERENCE,
    PLACEMENT_REMOVE,
    canonical_sha256,
    derive_group_projection,
    normalize_boundary_intent,
    normalize_opening_placement,
)
from shine.models import Asset, AuditEvent
from shine.mv.models import MVMusicMaster, MVSegment, MVTimelineRevision
from shine.mv.service import (
    _director_plan,
    get_mv_workspace_overview,
    require_mv_project,
    save_timeline_segments,
)
from shine.mv.timeline import mv_pre_roll_s

AUDIT_EVENT_TYPE = "MV_BOUNDARY_BATCH_APPLIED"
_SPECIAL_PRESERVED = {"video_context", "internal_cut"}


def _load_context(db: Session, project_id: str):
    _project_row, mv_proj = require_mv_project(db, project_id)
    master = db.get(MVMusicMaster, mv_proj.current_master_id) if mv_proj.current_master_id else None
    tl_id = mv_proj.current_timeline_revision_id
    tl = db.get(MVTimelineRevision, tl_id) if tl_id else None
    segs = (
        list(
            db.scalars(
                select(MVSegment)
                .where(MVSegment.timeline_revision_id == tl.id)
                .order_by(MVSegment.ordinal)
            ).all()
        )
        if tl is not None
        else []
    )
    return mv_proj, master, tl, segs


def _seg_to_input(seg: MVSegment) -> dict[str, Any]:
    return {
        "segment_key": seg.segment_key,
        "start_sample": int(seg.start_sample),
        "end_sample": int(seg.end_sample),
        "performance_mode": seg.performance_mode,
        "audio_lock_mode": seg.audio_lock_mode,
        "continuity_mode": seg.continuity_mode,
        "continuity_source_segment_key": seg.continuity_source_segment_key,
        "prompt_text": seg.prompt_text or "",
        "reference_bindings": [dict(r) for r in (seg.reference_bindings_json or []) if isinstance(r, dict)],
        "performance_plan": _director_plan(seg),
        "lora_selection": dict(seg.lora_selection_json or {}) if seg.lora_selection_json else None,
        "seed": seg.seed,
        "locked_by_user": bool(seg.locked_by_user),
    }


def _group_projection_from_dicts(rows_in: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    proj_rows = []
    for idx, r in enumerate(rows_in):
        mode = r["continuity_mode"]
        proj_rows.append(
            {
                "shot_key": r["segment_key"],
                "shot_code": f"{idx + 1:02d}",
                "reads_tail": mode == "latent_hold",
                "has_source": idx > 0,
                "uses_prev_still": mode == "internal_cut",
                "uses_prev_video": mode == "video_context",
                "source_kind": (
                    "video_context" if mode == "video_context"
                    else "internal_cut" if mode == "internal_cut"
                    else ""
                ),
                "locked": bool(r.get("locked_by_user")),
            }
        )
    return {g["shot_key"]: g for g in derive_group_projection(proj_rows)}


def _binding_matches_asset(
    binding: dict[str, Any], *, source: str, asset_id: str, library_version_id: str | None,
) -> bool:
    b_source = str(binding.get("source") or "asset").strip().lower()
    if source == "library":
        return b_source == "library" and str(binding.get("library_version_id") or "") == library_version_id
    return b_source != "library" and str(binding.get("asset_id") or "") == asset_id


def _map_boundary_changes(
    db: Session,
    segs: list[MVSegment],
    *,
    changes: list[dict[str, Any]],
) -> dict[str, Any]:
    before_inputs = [_seg_to_input(s) for s in segs]
    after_inputs = [dict(r, reference_bindings=[dict(b) for b in r["reference_bindings"]]) for r in before_inputs]
    by_key_index = {r["segment_key"]: idx for idx, r in enumerate(after_inputs)}

    before_groups = _group_projection_from_dicts(before_inputs)
    conflicts: list[dict[str, Any]] = []
    locked_items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for item in changes:
        key = str(item.get("segment_key") or item.get("shot_id") or "").strip()
        if not key or key not in by_key_index:
            conflicts.append(
                {
                    "code": "MV_SEGMENT_NOT_FOUND",
                    "segment_key": key or None,
                    "message": f"当前时间轴中不存在片段 {key or '（未指定）'}。",
                }
            )
            continue
        idx = by_key_index[key]
        seg = segs[idx]
        target = after_inputs[idx]
        try:
            intent = normalize_boundary_intent(item.get("boundary"))
        except ValueError:
            conflicts.append(
                {
                    "code": "MV_CONTINUITY_MODE_INVALID",
                    "segment_key": key,
                    "message": f"片段 {key} 的边界意图无效：{item.get('boundary')!r}。",
                }
            )
            continue

        raw_mode = str(item.get("boundary") or "").strip().lower()
        direct_mode = (
            "latent_hold" if intent == BOUNDARY_CONTINUE
            else "independent" if intent == BOUNDARY_INDEPENDENT
            else intent if intent in _SPECIAL_PRESERVED
            else "latent_hold" if raw_mode == "latent_hold"
            else "independent" if raw_mode == "independent"
            else None
        )
        if intent == BOUNDARY_UNCHANGED and direct_mode is None:
            direct_mode = target["continuity_mode"]

        proposed_bindings = [dict(b) for b in target["reference_bindings"]]
        proposed_cm = direct_mode if direct_mode is not None else target["continuity_mode"]
        proposed_src = target["continuity_source_segment_key"]

        if proposed_cm == "independent":
            proposed_src = None
        elif proposed_cm == "latent_hold":
            if idx == 0:
                if intent == BOUNDARY_CONTINUE:
                    conflicts.append(
                        {
                            "code": "MV_FIRST_SEGMENT_CANNOT_CONTINUE",
                            "segment_key": key,
                            "message": "全曲首段没有可续接的前段，不能设为钉住续接（可独立起拍）。",
                            "options": ["independent"],
                        }
                    )
                    continue
                proposed_cm = "independent"
                proposed_src = None
            else:
                proposed_src = after_inputs[idx - 1]["segment_key"]
        else:
            # video_context / internal_cut: keep existing prior key if still valid, else neighbour.
            prior_keys = {r["segment_key"] for r in after_inputs[:idx]}
            if proposed_src not in prior_keys:
                proposed_src = after_inputs[idx - 1]["segment_key"] if idx > 0 else None

        opening = item.get("opening")
        placement = None
        opening_info = None
        if opening is not None:
            try:
                placement = normalize_opening_placement(opening.get("placement"))
            except ValueError:
                conflicts.append(
                    {
                        "code": "MV_OPENING_PLACEMENT_INVALID",
                        "segment_key": key,
                        "message": f"片段 {key} 的开场图用途无效：{opening.get('placement')!r}。",
                    }
                )
                continue
            if placement == PLACEMENT_GUIDE_FRAME_0:
                conflicts.append(
                    {
                        "code": "MV_OPENING_GUIDE_UNSUPPORTED",
                        "segment_key": key,
                        "message": (
                            f"片段 {key} 属于 MV：第一期支持独立起拍加普通图片参考，不新增第 0 帧视觉引导；"
                            "请改用普通参考（placement=reference）。"
                        ),
                        "options": ["reference"],
                    }
                )
                continue
            ver_id = str(opening.get("asset_version_id") or "").strip() or None
            if placement in {PLACEMENT_REFERENCE, PLACEMENT_REMOVE}:
                source_hint = str(opening.get("source") or "").strip().lower()
                asset = None
                lib_ver = None
                if ver_id and source_hint != "library":
                    asset = db.get(Asset, ver_id)
                    if asset is not None and asset.project_id != segs[0].project_id:
                        asset = None
                if ver_id and (source_hint == "library" or (asset is None and placement != PLACEMENT_REMOVE)):
                    lib_ver = db.get(LibraryVersion, ver_id)
                if placement == PLACEMENT_REFERENCE:
                    if asset is None and lib_ver is None:
                        conflicts.append(
                            {
                                "code": "MV_OPENING_ASSET_NOT_FOUND",
                                "segment_key": key,
                                "message": f"片段 {key} 指定的开场图素材不存在或不属于当前项目：{ver_id}。",
                            }
                        )
                        continue
                    if asset is not None:
                        is_av = (
                            str(asset.kind).lower() == "video"
                            or str(asset.content_type).startswith(("video/", "audio/"))
                        )
                        if is_av:
                            conflicts.append(
                                {
                                    "code": "MV_OPENING_ASSET_NOT_IMAGE",
                                    "segment_key": key,
                                    "message": f"开场图必须是图片素材（{asset.filename} 不是图片）。",
                                }
                            )
                            continue
                        src_kind = "asset"
                        name = str(asset.role or asset.filename or "")
                        asset_id = asset.id
                        lib_version_id = None
                    else:
                        ct = str(lib_ver.content_type or "")
                        lib_asset = db.get(LibraryAsset, lib_ver.library_asset_id)
                        category = str(lib_asset.category or "") if lib_asset else ""
                        if ct.startswith(("video/", "audio/")) or category in {"video", "audio", "reference_video"}:
                            conflicts.append(
                                {
                                    "code": "MV_OPENING_ASSET_NOT_IMAGE",
                                    "segment_key": key,
                                    "message": f"素材中心版本 {lib_ver.filename} 不是图片。",
                                }
                            )
                            continue
                        src_kind = "library"
                        name = str(lib_asset.title if lib_asset else lib_ver.filename)
                        asset_id = None
                        lib_version_id = lib_ver.id

                    # Already bound under any role -> keep its existing role and position untouched
                    # (every MV Ref2VA image binding is already an ordinary reference).
                    already = next(
                        (
                            b for b in proposed_bindings
                            if _binding_matches_asset(
                                b, source=src_kind, asset_id=asset_id or "", library_version_id=lib_version_id
                            )
                        ),
                        None,
                    )
                    if already is not None:
                        opening_info = {
                            "placement": "reference",
                            "already_bound": True,
                            "existing_role": already.get("role"),
                        }
                    else:
                        new_binding = (
                            {"source": "asset", "asset_id": asset_id, "role": "composition", "name": name}
                            if src_kind == "asset"
                            else {
                                "source": "library", "library_version_id": lib_version_id,
                                "role": "composition", "name": name,
                            }
                        )
                        proposed_bindings.append(new_binding)
                        opening_info = {
                            "placement": "reference",
                            "already_bound": False,
                            "role": "composition",
                        }
                elif placement == PLACEMENT_REMOVE:
                    if ver_id:
                        # Remove only composition references; never strip singer/dancer/character bindings.
                        kept = []
                        removed_any = False
                        for b in proposed_bindings:
                            matches = _binding_matches_asset(
                                b,
                                source=(
                                    "library"
                                    if source_hint == "library" or b.get("source") == "library"
                                    else "asset"
                                ),
                                asset_id=ver_id,
                                library_version_id=ver_id,
                            )
                            if matches and b.get("role") == "composition":
                                removed_any = True
                                continue
                            if matches and b.get("role") != "composition":
                                opening_info = {
                                    "placement": "remove",
                                    "skipped_protected_role": b.get("role"),
                                }
                            kept.append(b)
                        proposed_bindings = kept
                        opening_info = opening_info or {"placement": "remove", "removed": removed_any}
                    else:
                        proposed_bindings = [b for b in proposed_bindings if b.get("role") != "composition"]
                        opening_info = {"placement": "remove_all_composition"}

        target["continuity_mode"] = proposed_cm
        target["continuity_source_segment_key"] = proposed_src
        target["reference_bindings"] = proposed_bindings
        if key in seen_keys:
            conflicts.append(
                {
                    "code": "MV_BOUNDARY_DUPLICATE_TARGET",
                    "segment_key": key,
                    "message": f"片段 {key} 在同一批量命令中被重复指定。",
                }
            )
        seen_keys.add(key)

        if seg.locked_by_user:
            # Locked segments always keep their original values.
            original = before_inputs[idx]
            target.update(
                {
                    "continuity_mode": original["continuity_mode"],
                    "continuity_source_segment_key": original["continuity_source_segment_key"],
                    "reference_bindings": [dict(b) for b in original["reference_bindings"]],
                }
            )
            locked_items.append(
                {
                    "segment_key": key,
                    "reason": "segment_locked_by_user",
                    "skipped_locked": True,
                    "preserved_continuity_mode": seg.continuity_mode,
                }
            )

    after_groups = _group_projection_from_dicts(after_inputs)
    items_out: list[dict[str, Any]] = []
    for idx, s in enumerate(segs):
        key = s.segment_key
        b = before_inputs[idx]
        a = after_inputs[idx]
        touched = key in seen_keys
        # Never mark untouched segments as changed.
        changed = (
            b["continuity_mode"] != a["continuity_mode"]
            or b["continuity_source_segment_key"] != a["continuity_source_segment_key"]
            or b["reference_bindings"] != a["reference_bindings"]
        )
        if not touched:
            changed = False
        cm = a["continuity_mode"]
        pre_s = mv_pre_roll_s(cm) if idx > 0 else 0.0
        pre_frames_est = int(round(pre_s * 24.0)) if pre_s > 0 else 0
        items_out.append(
            {
                "segment_key": key,
                "ordinal": int(s.ordinal),
                "touched": touched,
                "changed": bool(changed and touched),
                "skipped_locked": bool(
                    s.locked_by_user and any(lk["segment_key"] == key for lk in locked_items)
                ),
                "before": {
                    "continuity_mode": b["continuity_mode"],
                    "continuity_source_segment_key": b["continuity_source_segment_key"],
                    "group": before_groups.get(key),
                    "reference_count": len(b["reference_bindings"]),
                },
                "after": {
                    "continuity_mode": cm,
                    "continuity_source_segment_key": a["continuity_source_segment_key"],
                    "group": after_groups.get(key),
                    "reference_count": len(a["reference_bindings"]),
                },
                "timing": {
                    "start_sample": a["start_sample"],
                    "end_sample": a["end_sample"],
                    "start_sample_unchanged": a["start_sample"] == b["start_sample"],
                    "end_sample_unchanged": a["end_sample"] == b["end_sample"],
                    "target_frames": int(s.target_frames),
                    "pre_roll_frames_nominal": pre_frames_est,
                    "hold_pre_roll_note": (
                        "latent_hold 实际预卷按 mv_hold_pre_roll_frames(上游 pad) 计算（0/7/16 -> 39/32/23）"
                        if cm == "latent_hold" and idx > 0
                        else "独立起拍无预卷"
                    ),
                },
            }
        )

    # Master clock invariant: start/end samples never move.
    for b, a in zip(before_inputs, after_inputs, strict=True):
        assert (b["start_sample"], b["end_sample"]) == (a["start_sample"], a["end_sample"]), "MV master clock moved"

    return {
        "segments_in": after_inputs,
        "items": items_out,
        "conflicts": conflicts,
        "locked_items": locked_items,
        "groups_after": [after_groups[k] for k in by_key_index],
        "image_jobs_to_create": 0,
        "audio_timeline_unchanged": True,
    }


def preview_mv_boundary_changes(
    db: Session,
    project_id: str,
    *,
    changes: list[dict[str, Any]],
    expected_revision_no: int | None = None,
) -> dict[str, Any]:
    mv_proj, master, tl, segs = _load_context(db, project_id)
    if tl is None:
        raise HTTPException(409, {"code": "MV_TIMELINE_MISSING", "message": "当前作品尚未建立时间轴。"})
    mapped = _map_boundary_changes(db, segs, changes=changes)
    cur_rev_no = int(tl.revision_no)
    stale = expected_revision_no is not None and int(expected_revision_no) != cur_rev_no
    return {
        **{k: v for k, v in mapped.items() if k != "segments_in"},
        "ok": not mapped["conflicts"] and not stale,
        "revision_no": cur_rev_no,
        "expected_revision_no": expected_revision_no,
        "revision_stale": stale,
        "applied_count": sum(1 for it in mapped["items"] if it["changed"]),
        "applied": False,
        "master_sha256": master.sha256 if master else None,
    }


def apply_mv_boundary_changes(
    db: Session,
    settings: Any,
    project_id: str,
    *,
    actor: str,
    changes: list[dict[str, Any]],
    expected_revision_no: int | None = None,
    expected_master_sha256: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Atomically apply MV boundary changes via ``save_timeline_segments`` (single writer)."""
    mv_proj, master, tl, segs = _load_context(db, project_id)
    if tl is None or master is None:
        raise HTTPException(409, {"code": "MV_TIMELINE_MISSING", "message": "当前作品尚未建立母带与时间轴。"})
    idem = (idempotency_key or "").strip() or None
    req_digest = canonical_sha256({"changes": changes, "expected_master_sha256": expected_master_sha256})
    if idem:
        recent = db.scalars(
            select(AuditEvent)
            .where(AuditEvent.project_id == project_id, AuditEvent.event_type == AUDIT_EVENT_TYPE)
            .order_by(AuditEvent.created_at.desc())
            .limit(50)
        ).all()
        for ev in recent:
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            if payload.get("idempotency_key") == idem:
                if payload.get("request_digest") != req_digest:
                    raise HTTPException(
                        409,
                        {
                            "code": "MV_BOUNDARY_IDEMPOTENCY_KEY_REUSED",
                            "message": "同一 idempotency_key 已用于不同的边界变更请求，请更换幂等键。",
                        },
                    )
                prior = dict(payload.get("result") or {})
                prior["idempotent_replay"] = True
                prior["overview"] = get_mv_workspace_overview(db, project_id, settings=settings)
                return prior

    cur_rev_no = int(tl.revision_no)
    mapped = _map_boundary_changes(db, segs, changes=changes)
    if mapped["conflicts"]:
        first_code = str(mapped["conflicts"][0].get("code") or "MV_BOUNDARY_INVALID")
        raise HTTPException(
            422,
            {
                "code": first_code,
                "message": f"MV 边界变更包含 {len(mapped['conflicts'])} 项冲突，未写入任何修改。",
                "conflicts": mapped["conflicts"],
                "current_revision_no": cur_rev_no,
            },
        )

    applied_count = sum(1 for it in mapped["items"] if it["changed"])
    if expected_revision_no is not None and int(expected_revision_no) != cur_rev_no:
        if applied_count == 0:
            return {
                **{k: v for k, v in mapped.items() if k != "segments_in"},
                "applied": False,
                "already_applied": True,
                "idempotent_replay": False,
                "applied_count": 0,
                "revision_no": cur_rev_no,
                "overview": get_mv_workspace_overview(db, project_id, settings=settings),
            }
        raise HTTPException(
            409,
            {
                "code": "MV_TIMELINE_REVISION_CONFLICT",
                "message": (
                    f"时间轴版本已更新（当前 v{cur_rev_no}，请求基于 v{expected_revision_no}），"
                    "本地草稿已保留在响应中。"
                ),
                "current_revision_no": cur_rev_no,
                "conflicts": [],
                "items": mapped["items"],
            },
        )

    result: dict[str, Any] = {}
    if applied_count > 0:
        result = save_timeline_segments(
            db,
            project_id,
            expected_revision_no=cur_rev_no,
            expected_master_sha256=expected_master_sha256 or master.sha256,
            segments_in=mapped["segments_in"],
            source_kind="grouped_continuity_boundary",
        )
        db.flush()

    new_tl = db.get(MVTimelineRevision, result["timeline_revision_id"]) if result else tl
    new_rev_no = int(new_tl.revision_no) if new_tl is not None else cur_rev_no
    out = {
        **{k: v for k, v in mapped.items() if k != "segments_in"},
        "timeline_revision_id": (result or {}).get("timeline_revision_id", tl.id),
        "revision_no": new_rev_no,
        "applied": applied_count > 0,
        "already_applied": applied_count == 0,
        "applied_count": applied_count,
        "idempotent_replay": False,
    }
    db.add(
        AuditEvent(
            project_id=project_id,
            actor=str(actor or "local-user")[:32],
            event_type=AUDIT_EVENT_TYPE,
            entity_type="mv_project",
            entity_id=project_id,
            payload={
                "idempotency_key": idem,
                "request_digest": req_digest,
                "revision_no_before": cur_rev_no,
                "revision_no_after": new_rev_no,
                "applied_count": applied_count,
                "result": {k: v for k, v in out.items() if k != "overview"},
            },
        )
    )
    db.flush()
    out["overview"] = get_mv_workspace_overview(db, project_id, settings=settings)
    return out


def suggest_mv_boundary_grouping(
    db: Session,
    project_id: str,
    *,
    segment_keys: list[str] | None = None,
    group_size: int = 2,
    base_preview: bool = True,
) -> dict[str, Any]:
    """Propose independent vs continuation boundaries among existing MV segments only.

    Never changes segment count, sample spans, lyrics or singer assignments. Locked segments and
    existing special ``video_context`` / ``internal_cut`` segments are reported as preserved.
    """
    size = int(group_size or 0)
    if size < 2:
        raise HTTPException(422, {"code": "MV_GROUP_SIZE_INVALID", "message": "分组大小至少为 2 段。"})
    mv_proj, master, tl, segs = _load_context(db, project_id)
    if tl is None or master is None or not segs:
        raise HTTPException(409, {"code": "MV_TIMELINE_MISSING", "message": "请先导入母带并建立 MV 时间轴。"})
    _ = mv_proj
    selected = set(segment_keys or [])
    in_scope = [True] * len(segs) if not selected else [s.segment_key in selected for s in segs]
    scope_indices = {i: pos for pos, i in enumerate(i for i, ok in enumerate(in_scope) if ok)}

    # Candidate musical / performance cues from already stored facts (no LLM call, no re-timing).
    phrase_starts: list[int] = []
    mp = tl.music_performance_json if isinstance(tl.music_performance_json, dict) else {}
    sr = float(master.sample_rate or 44100)
    for ph in mp.get("phrases") or []:
        if not isinstance(ph, dict):
            continue
        if ph.get("start_sample") is not None:
            phrase_starts.append(int(ph["start_sample"]))
        elif ph.get("start_s") is not None:
            phrase_starts.append(int(round(float(ph["start_s"]) * sr)))
    phrase_index_by_sample = {smp: idx for idx, smp in enumerate(sorted(set(phrase_starts)))}
    tol_samples = int(sr / 24.0 * 2.5)

    changes: list[dict[str, Any]] = []
    preserved_items: list[dict[str, Any]] = []
    locked_items: list[dict[str, Any]] = []
    reasons: list[dict[str, str]] = []

    for i, s in enumerate(segs):
        if not in_scope[i]:
            continue
        if s.locked_by_user:
            locked_items.append(
                {
                    "segment_key": s.segment_key,
                    "reason": "手工锁定段保持原边界与来源",
                    "continuity_mode": s.continuity_mode,
                }
            )
            continue
        if s.continuity_mode in _SPECIAL_PRESERVED:
            preserved_items.append(
                {
                    "segment_key": s.segment_key,
                    "continuity_mode": s.continuity_mode,
                    "reason": "保留现有特殊切法（如实标注其参考输入，不改名为干净独立起拍）",
                }
            )
            continue
        if i == 0:
            changes.append(
                {
                    "segment_key": s.segment_key,
                    "boundary": BOUNDARY_INDEPENDENT,
                    "reason": "全曲首段从独立起拍开始",
                }
            )
            reasons.append({"segment_key": s.segment_key, "reason": "全曲首段"})
            continue

        cue_reason = None
        prev_perf = segs[i - 1].performance_mode
        cur_perf = s.performance_mode
        if prev_perf != cur_perf:
            cue_reason = f"表演方式切换（{prev_perf} → {cur_perf}）"
        else:
            # Check if segment start coincides with a phrase boundary at a group-size multiple.
            near_phrase = None
            for ps in phrase_starts:
                if abs(int(s.start_sample) - int(ps)) <= tol_samples:
                    near_phrase = phrase_index_by_sample.get(int(ps))
                    break
            if near_phrase is not None and near_phrase > 0 and near_phrase % size == 0:
                cue_reason = f"唱词乐句段落落点（第 {near_phrase + 1} 句起，每 {size} 句分组）"

        # Also honour group cadence inside the scope even without lyric phrase metadata.
        position_in_scope = scope_indices[i]
        if cue_reason is None and position_in_scope > 0 and position_in_scope % size == 0:
            cue_reason = f"按连续表演每组 {size} 段断开一次钉住链"

        if cue_reason is not None and position_in_scope > 0:
            changes.append(
                {
                    "segment_key": s.segment_key,
                    "boundary": BOUNDARY_INDEPENDENT,
                    "reason": cue_reason,
                }
            )
            reasons.append({"segment_key": s.segment_key, "reason": cue_reason})
        elif position_in_scope == 0:
            # The first segment of an explicit selection keeps the boundary it already has: a
            # selection that starts mid-song is neither welded onto a segment outside it nor cut
            # off from one. It is reported under "kept as is" so the rehearsal shows why this one
            # does not move.
            keeps_link = s.continuity_mode == "latent_hold"
            changes.append(
                {
                    "segment_key": s.segment_key,
                    "boundary": BOUNDARY_CONTINUE if keeps_link else BOUNDARY_UNCHANGED,
                    "reason": "选区第一段保持当前边界",
                }
            )
            preserved_items.append(
                {
                    "segment_key": s.segment_key,
                    "continuity_mode": s.continuity_mode,
                    "reason": "选区第一段保持当前边界，不随这次分组改动",
                }
            )
        else:
            # Inside a group the segment continues the one before it, whether or not an earlier
            # grouping left it as a group start: "every N segments" is the result asked for now,
            # and only ever breaking (never re-joining) would leave each segment on its own.
            changes.append(
                {
                    "segment_key": s.segment_key,
                    "boundary": BOUNDARY_CONTINUE,
                    "reason": "延续组内钉住续接",
                }
            )

    result: dict[str, Any] = {
        "changes": changes,
        "reasons": reasons,
        "preserved_items": preserved_items,
        "locked_items": locked_items,
        "group_size": size,
        "scope_count": len(scope_indices),
    }
    if base_preview:
        pv = preview_mv_boundary_changes(db, project_id, changes=changes, expected_revision_no=int(tl.revision_no))
        result["preview"] = pv
    return result
