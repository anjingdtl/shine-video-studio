"""Manual4 分组接续边界的批量预览与原子应用。

唯一转换执行口复用既有的 ``update_shot_render_options``（边界选项规范化与提示词失效）和
``put_shot_bindings``（素材绑定、槽位上限与 manifest 摘要），不在旁边另写一套写入逻辑：
- 预览与正式应用调用同一个 ``_execute_boundary_batch``；预览在外层 SAVEPOINT 内执行后回滚，
  因此预览看到的前后差异、镜次版本、manifest 摘要、重冻项与正式落库逐项一致。
- 批量在单个事务内要么全部写入，要么带着全部冲突项一起回滚；单项先用内层 SAVEPOINT 隔离，
  使某一项失败不会留下半项状态，同时不影响收集其余镜头的冲突供一次展示。
- 边界令牌 ``base_revision`` 做乐观并发；重复提交相同内容是无写操作，支持显式 ``idempotency_key``。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.foundation.grouped_continuity import (
    BOUNDARY_CONTINUE,
    BOUNDARY_INDEPENDENT,
    BOUNDARY_SAME_SCENE_CUT,
    PLACEMENT_GUIDE_FRAME_0,
    PLACEMENT_REFERENCE,
    PLACEMENT_REMOVE,
    canonical_sha256,
    derive_group_projection,
    normalize_boundary_intent,
    normalize_opening_placement,
)
from shine.manual4.materials.service import _use_as_for_asset, put_shot_bindings
from shine.manual4.production.service import (
    _m4_shot_mode_settings,
    m4_boundary_revision,
    resolve_m4_opening_guide,
)
from shine.manual4.prompts.service import (
    build_shot_reference_manifest,
    manifest_digest,
    update_shot_render_options,
    validate_frozen_prompt_for_shot,
)
from shine.manual4.storage.models import (
    M4AssetVersion,
    M4AuditEvent,
    M4EpisodePlan,
    M4ManualPromptRevision,
    M4Project,
    M4Shot,
    M4StoryboardRevision,
)

AUDIT_EVENT_TYPE = "M4_BOUNDARY_BATCH_APPLIED"


def _load_confirmed_shots(
    m4_db: Session, project: M4Project
) -> tuple[M4StoryboardRevision | None, list[M4Shot], dict[str, M4Shot | None], set[str]]:
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(409, {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先确认①人工分镜计划。"})
    ep_rows = m4_db.scalars(select(M4EpisodePlan).where(M4EpisodePlan.project_id == project.id)).all()
    ep_order = {ep.id: int(ep.episode_no) for ep in ep_rows}
    shots = list(
        m4_db.scalars(
            select(M4Shot).where(M4Shot.storyboard_revision_id == confirmed.id)
        ).all()
    )
    shots.sort(key=lambda s: (ep_order.get(s.episode_id, 0), int(s.shot_no), s.id))
    prev_by_id: dict[str, M4Shot | None] = {}
    ep_first_ids: set[str] = set()
    last_in_ep: dict[str, M4Shot] = {}
    for s in shots:
        prev = last_in_ep.get(s.episode_id)
        prev_by_id[s.id] = prev
        if prev is None:
            ep_first_ids.add(s.id)
        last_in_ep[s.episode_id] = s
    return confirmed, shots, prev_by_id, ep_first_ids


def _default_role_label(asset: M4AssetVersion) -> str:
    base = str(asset.entity_name or "").strip()
    variant = str(asset.variant_name or "").strip()
    return f"{base}（{variant}）" if variant else base


def _real_binding_dicts(manifest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "asset_version_id": m["asset_version_id"],
            "use_as": m["use_as"],
            "role_label": m.get("role_label") or "",
        }
        for m in manifest
        if not m.get("is_continuity_slot") and m.get("use_as")
    ]


def _shot_state_dict(shot: M4Shot, *, prev: M4Shot | None, manifest: list[dict[str, Any]]) -> dict[str, Any]:
    override, roles, _tail_cm = _m4_shot_mode_settings(shot)
    holds_tail = shot.continuity_mode == "last_frame" and prev is not None and override in (None, "Ref2VA")
    guide = resolve_m4_opening_guide(
        manifest, roles, mode="Ref2VA" if holds_tail else (override or "Ref2VA"), holds_tail=holds_tail,
    )
    return {
        "shot_id": shot.id,
        "shot_code": shot.shot_code,
        "shot_revision": shot.revision,
        "continuity_mode": shot.continuity_mode,
        "anchor_shot_id": shot.anchor_shot_id,
        "carry_prev_tail": bool(shot.carry_prev_tail),
        "frame_roles": dict(roles),
        "manifest_sha256": manifest_digest(manifest),
        "bound_asset_version_ids": [
            m["asset_version_id"] for m in manifest if not m.get("is_continuity_slot")
        ],
        "guide_slot": guide["slot"],
        "guide_placement": guide["requested_placement"] if guide["first_frame_candidates"] else "reference",
        "latent_hold_frames": 39 if holds_tail else 0,
        "target_seconds": float(shot.target_seconds),
    }


def _group_inputs_for_shots(
    ep_shots: list[M4Shot], prev_by_id: dict[str, M4Shot | None]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for s in ep_shots:
        prev = prev_by_id.get(s.id)
        # Re-read source_span/frame_roles freshly for group preview suffix.
        roles = s.source_span.get("frame_roles") if isinstance(s.source_span, dict) else {}
        roles = roles if isinstance(roles, dict) else {}
        has_guide = (
            s.continuity_mode != "last_frame"
            and sum(1 for v in roles.values() if v == "first_frame") == 1
        )
        rows.append(
            {
                "shot_key": s.id,
                "shot_code": s.shot_code,
                "reads_tail": s.continuity_mode == "last_frame",
                "has_source": prev is not None,
                "uses_prev_still": s.continuity_mode == "same_scene_cut",
                "uses_prev_video": bool(s.continuity_mode == "same_scene_cut" and s.carry_prev_tail),
                "source_kind": (
                    "same_scene_anchor_and_tail"
                    if s.continuity_mode == "same_scene_cut" and s.carry_prev_tail
                    else "same_scene_anchor" if s.continuity_mode == "same_scene_cut" else ""
                ),
                "opening_note": "引导第 0 帧" if has_guide else "",
            }
        )
    return derive_group_projection(rows)


def _execute_boundary_batch(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    changes: list[dict[str, Any]],
    base_revision: str | None,
    check_base_revision: bool,
) -> dict[str, Any]:
    confirmed, all_shots, prev_by_id, ep_first_ids = _load_confirmed_shots(m4_db, project)
    before_token = m4_boundary_revision(all_shots)
    shots_by_id = {s.id: s for s in all_shots}
    shots_by_code = {s.shot_code: s for s in all_shots}

    by_ep_before: dict[str, list[M4Shot]] = {}
    for s in all_shots:
        by_ep_before.setdefault(s.episode_id, []).append(s)
    group_before_by_id: dict[str, dict[str, Any]] = {}
    for ep_rows in by_ep_before.values():
        for g in _group_inputs_for_shots(ep_rows, prev_by_id):
            group_before_by_id[g["shot_key"]] = g

    # Resolve targets and detect duplicate targets before touching anything.
    resolved_items: list[tuple[int, dict[str, Any], M4Shot]] = []
    conflicts: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    for pos, item in enumerate(changes):
        raw_id = str(item.get("shot_id") or "").strip()
        raw_code = str(item.get("shot_code") or "").strip()
        shot = shots_by_id.get(raw_id) if raw_id else None
        if shot is None and raw_code:
            shot = shots_by_code.get(raw_code)
        if shot is None:
            conflicts.append(
                {
                    "code": "M4_SHOT_NOT_FOUND",
                    "shot_id": raw_id or None,
                    "shot_code": raw_code or None,
                    "message": f"当前确认分镜中找不到镜头 {raw_code or raw_id or '（未指定）'}。",
                }
            )
            continue
        if shot.id in seen_targets:
            conflicts.append(
                {
                    "code": "M4_BOUNDARY_DUPLICATE_TARGET",
                    "shot_id": shot.id,
                    "shot_code": shot.shot_code,
                    "message": f"镜头 {shot.shot_code} 在同一批量命令中被重复指定，请合并后再提交。",
                }
            )
            continue
        seen_targets.add(shot.id)
        resolved_items.append((pos, item, shot))

    # Sort into full storyboard order so results and audit are deterministic.
    shot_order_index = {s.id: idx for idx, s in enumerate(all_shots)}
    resolved_items.sort(key=lambda t: shot_order_index[t[2].id])

    # Pre-validate intents and physical constraints that do not require writes.
    runnable: list[tuple[dict[str, Any], M4Shot]] = []
    for _pos, item, shot in resolved_items:
        try:
            intent = normalize_boundary_intent(item.get("boundary"))
        except ValueError:
            conflicts.append(
                {
                    "code": "M4_CONTINUITY_MODE_INVALID",
                    "shot_id": shot.id,
                    "shot_code": shot.shot_code,
                    "message": f"镜头 {shot.shot_code} 的边界意图无效：{item.get('boundary')!r}。",
                }
            )
            continue
        if intent in {"internal_cut", "video_context"}:
            conflicts.append(
                {
                    "code": "M4_CONTINUITY_MODE_INVALID",
                    "shot_id": shot.id,
                    "shot_code": shot.shot_code,
                    "message": (
                        f"镜头 {shot.shot_code} 的边界类型 {intent} 不属于四阶外部边界；"
                        "四阶请选独立起拍、续接前镜或同场参考切。"
                    ),
                }
            )
            continue
        if intent == BOUNDARY_CONTINUE:
            if shot.id in ep_first_ids or prev_by_id.get(shot.id) is None:
                conflicts.append(
                    {
                        "code": "M4_FIRST_SHOT_CANNOT_CONTINUE",
                        "shot_id": shot.id,
                        "shot_code": shot.shot_code,
                        "message": f"镜头 {shot.shot_code} 是本集首镜，没有可续接的前镜，不能凭空续接。",
                        "options": ["independent"],
                    }
                )
                continue
            override, _roles, _tail = _m4_shot_mode_settings(shot)
            if override in {"I2VA", "L2VA", "FL2VA"}:
                conflicts.append(
                    {
                        "code": "LATENT_HOLD_REQUIRES_REF2VA",
                        "shot_id": shot.id,
                        "shot_code": shot.shot_code,
                        "message": (
                            f"镜头 {shot.shot_code} 已显式指定 {override}，与钉住续写互斥；"
                            "请先切回 auto/Ref2VA 或改为独立起拍。"
                        ),
                        "options": ["switch_mode_auto", "independent"],
                    }
                )
                continue
        if intent == BOUNDARY_SAME_SCENE_CUT and shot.id in ep_first_ids:
            conflicts.append(
                {
                    "code": "M4_ANCHOR_SHOT_INVALID",
                    "shot_id": shot.id,
                    "shot_code": shot.shot_code,
                    "message": f"镜头 {shot.shot_code} 是本集首镜，同场参考切需要至少一个前序定场镜。",
                    "options": ["independent"],
                }
            )
            continue

        opening = item.get("opening")
        placement = None
        ver_id = None
        if opening is not None:
            try:
                placement = normalize_opening_placement(opening.get("placement"))
            except ValueError:
                conflicts.append(
                    {
                        "code": "M4_OPENING_PLACEMENT_INVALID",
                        "shot_id": shot.id,
                        "shot_code": shot.shot_code,
                        "message": f"镜头 {shot.shot_code} 的开场图用途无效：{opening.get('placement')!r}。",
                    }
                )
                continue
            ver_id = str(opening.get("asset_version_id") or "").strip() or None
            effective_cm_preview = (
                "cut" if intent == BOUNDARY_INDEPENDENT
                else "last_frame" if intent == BOUNDARY_CONTINUE
                else "same_scene_cut" if intent == BOUNDARY_SAME_SCENE_CUT
                else shot.continuity_mode
            )
            will_hold_tail = effective_cm_preview == "last_frame" and prev_by_id.get(shot.id) is not None
            if placement == PLACEMENT_GUIDE_FRAME_0 and will_hold_tail:
                conflicts.append(
                    {
                        "code": "M4_GUIDE_CONFLICTS_WITH_TAIL_HOLD",
                        "shot_id": shot.id,
                        "shot_code": shot.shot_code,
                        "message": (
                            f"镜头 {shot.shot_code} 续接前镜时钉住尾段与第 0 帧引导互斥；"
                            "请把边界改为独立起拍后使用第 0 帧引导，或将开场图用途改为普通参考（reference）。"
                        ),
                        "options": ["independent_with_guide", "continue_with_reference"],
                    }
                )
                continue
            if placement in {PLACEMENT_REFERENCE, PLACEMENT_GUIDE_FRAME_0}:
                if not ver_id:
                    conflicts.append(
                        {
                            "code": "M4_OPENING_ASSET_REQUIRED",
                            "shot_id": shot.id,
                            "shot_code": shot.shot_code,
                            "message": f"镜头 {shot.shot_code} 指定了开场图用途但未提供 asset_version_id。",
                        }
                    )
                    continue
                asset = m4_db.get(M4AssetVersion, ver_id)
                if asset is None or asset.project_id != project.id or asset.status != "promoted":
                    conflicts.append(
                        {
                            "code": "M4_OPENING_ASSET_NOT_PROMOTED",
                            "shot_id": shot.id,
                            "shot_code": shot.shot_code,
                            "message": (
                                f"镜头 {shot.shot_code} 的开场图必须是本项目已晋升（promoted）的素材版本，"
                                "候选或跨项目素材不可绑定。"
                            ),
                        }
                    )
                    continue
                if _use_as_for_asset(asset) != "image" or str(asset.rights_status or "").upper() == "REVOKED":
                    conflicts.append(
                        {
                            "code": "M4_OPENING_ASSET_NOT_IMAGE",
                            "shot_id": shot.id,
                            "shot_code": shot.shot_code,
                            "message": (
                                f"镜头 {shot.shot_code} 的开场图必须是可用的图片素材版本"
                                f"（当前为 {asset.content_type}）。"
                            ),
                        }
                    )
                    continue
        runnable.append(
            (
                {
                    **item,
                    "_intent": intent,
                    "_placement": placement,
                    "_ver_id": ver_id,
                },
                shot,
            )
        )

    results: list[dict[str, Any]] = []
    for item, shot in runnable:
        intent = item["_intent"]
        placement = item["_placement"]
        ver_id = item["_ver_id"]
        before_manifest = build_shot_reference_manifest(m4_db, shot)
        before = _shot_state_dict(shot, prev=prev_by_id.get(shot.id), manifest=before_manifest)
        before["group"] = group_before_by_id.get(shot.id)
        before["prompt_valid"] = bool(validate_frozen_prompt_for_shot(
            m4_db,
            shot,
            m4_db.scalar(
                select(M4ManualPromptRevision)
                .where(
                    M4ManualPromptRevision.shot_id == shot.id,
                    M4ManualPromptRevision.status.in_(["FROZEN", "INVALIDATED"]),
                )
                .order_by(M4ManualPromptRevision.revision.desc())
                .limit(1)
            ),
        )[0])
        item_errors: list[dict[str, Any]] = []

        # Per-item SAVEPOINT so a failed item never leaves half-applied state behind.
        try:
            with m4_db.begin_nested():
                target_cm = (
                    "cut" if intent == BOUNDARY_INDEPENDENT
                    else "last_frame" if intent == BOUNDARY_CONTINUE
                    else "same_scene_cut" if intent == BOUNDARY_SAME_SCENE_CUT
                    else shot.continuity_mode
                )
                target_anchor = shot.anchor_shot_id
                target_carry = bool(shot.carry_prev_tail)
                if target_cm != "same_scene_cut":
                    target_anchor = None
                    target_carry = False
                elif intent == BOUNDARY_SAME_SCENE_CUT:
                    if item.get("anchor_shot_id") is not None:
                        target_anchor = str(item.get("anchor_shot_id") or "").strip() or None
                    if item.get("carry_prev_tail") is not None:
                        target_carry = bool(item.get("carry_prev_tail"))

                boundary_fields_changed = (
                    target_cm != shot.continuity_mode
                    or target_anchor != shot.anchor_shot_id
                    or target_carry != bool(shot.carry_prev_tail)
                )
                keep_anchor = target_cm == "same_scene_cut"
                if boundary_fields_changed:
                    update_shot_render_options(
                        m4_db,
                        project,
                        shot.id,
                        actor=actor,
                        continuity_mode=target_cm,
                        anchor_shot_id=(target_anchor or "") if keep_anchor else None,
                        carry_prev_tail=target_carry if keep_anchor else False,
                    )
                    m4_db.flush()

                # Resolve opening roles against post-boundary roles.
                _ov, current_roles, _t = _m4_shot_mode_settings(shot)
                next_roles = dict(current_roles)
                if placement is not None:
                    if placement == PLACEMENT_REMOVE:
                        if ver_id:
                            if next_roles.get(ver_id) == "first_frame":
                                next_roles.pop(ver_id, None)
                        else:
                            next_roles = {k: v for k, v in next_roles.items() if v != "first_frame"}
                    elif placement == PLACEMENT_REFERENCE:
                        next_roles.pop(ver_id, None)
                    elif placement == PLACEMENT_GUIDE_FRAME_0:
                        next_roles = {
                            k: v for k, v in next_roles.items()
                            if not (v == "first_frame" and k != ver_id)
                        }
                        next_roles[ver_id] = "first_frame"
                    if next_roles != current_roles:
                        update_shot_render_options(
                            m4_db,
                            project,
                            shot.id,
                            actor=actor,
                            frame_roles=next_roles,
                        )
                        m4_db.flush()

                if placement in {PLACEMENT_REFERENCE, PLACEMENT_GUIDE_FRAME_0} and ver_id:
                    cur_manifest = build_shot_reference_manifest(m4_db, shot)
                    bindings = _real_binding_dicts(cur_manifest)
                    bound_ids = {b["asset_version_id"] for b in bindings}
                    if ver_id not in bound_ids:
                        asset = m4_db.get(M4AssetVersion, ver_id)
                        bindings.append(
                            {
                                "asset_version_id": ver_id,
                                "use_as": "image",
                                "role_label": _default_role_label(asset) if asset else "",
                            }
                        )
                        put_shot_bindings(
                            m4_db,
                            project,
                            shot.id,
                            actor=actor,
                            bindings=bindings,
                        )
                        m4_db.flush()
                m4_db.flush()
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            item_errors.append(
                {
                    "code": detail.get("code") or "M4_BOUNDARY_ITEM_REJECTED",
                    "shot_id": shot.id,
                    "shot_code": shot.shot_code,
                    "message": detail.get("message") or str(exc.detail),
                    "detail": detail,
                }
            )

        m4_db.expire(shot)
        after_manifest = build_shot_reference_manifest(m4_db, shot)
        after = _shot_state_dict(shot, prev=prev_by_id.get(shot.id), manifest=after_manifest)
        frozen_after = m4_db.scalar(
            select(M4ManualPromptRevision)
            .where(M4ManualPromptRevision.shot_id == shot.id, M4ManualPromptRevision.status == "FROZEN")
            .order_by(M4ManualPromptRevision.revision.desc())
            .limit(1)
        )
        after_valid, after_reason = validate_frozen_prompt_for_shot(
            m4_db,
            shot,
            m4_db.scalar(
                select(M4ManualPromptRevision)
                .where(
                    M4ManualPromptRevision.shot_id == shot.id,
                    M4ManualPromptRevision.status.in_(["FROZEN", "INVALIDATED"]),
                )
                .order_by(M4ManualPromptRevision.revision.desc())
                .limit(1)
            ),
        )
        changed = (
            before["continuity_mode"] != after["continuity_mode"]
            or before["anchor_shot_id"] != after["anchor_shot_id"]
            or before["carry_prev_tail"] != after["carry_prev_tail"]
            or before["frame_roles"] != after["frame_roles"]
            or before["manifest_sha256"] != after["manifest_sha256"]
        )
        needs_refreeze = after_reason is not None and not after_valid
        after["group"] = None
        results.append(
            {
                "shot_id": shot.id,
                "shot_code": shot.shot_code,
                "before": before,
                "after": after,
                "changed": changed,
                "needs_refreeze": needs_refreeze,
                "refreeze_reason": after_reason,
                "has_frozen_prompt": frozen_after is not None,
                "reason": str(item.get("reason") or ""),
                "errors": item_errors,
            }
        )

    for r in results:
        conflicts.extend(r.pop("errors"))

    # After group projection over the post-change ORM state, still inside preview savepoint if preview.
    _c2, after_shots, after_prev, _ef = _load_confirmed_shots(m4_db, project)
    by_ep_after: dict[str, list[M4Shot]] = {}
    for s in after_shots:
        by_ep_after.setdefault(s.episode_id, []).append(s)
    group_after_by_id: dict[str, dict[str, Any]] = {}
    for ep_rows in by_ep_after.values():
        for g in _group_inputs_for_shots(ep_rows, after_prev):
            group_after_by_id[g["shot_key"]] = g
    for r in results:
        r["after"]["group"] = group_after_by_id.get(r["shot_id"])
        r["before"]["group"] = group_before_by_id.get(r["shot_id"])

    all_groups_after: list[dict[str, Any]] = []
    for ep_rows in by_ep_after.values():
        all_groups_after.extend(_group_inputs_for_shots(ep_rows, after_prev))

    return {
        "ok": not conflicts,
        "base_revision": before_token,
        "changes_count": len(changes),
        "applied_count": sum(1 for r in results if r["changed"]),
        "needs_refreeze": [
            {"shot_id": r["shot_id"], "shot_code": r["shot_code"], "reason": r["refreeze_reason"]}
            for r in results
            if r["needs_refreeze"]
        ],
        "image_jobs_to_create": 0,
        "locked_items": [
            {"shot_id": s.id, "shot_code": s.shot_code, "reason": "episode_first_shot"}
            for s in all_shots
            if s.id in ep_first_ids
        ],
        "conflicts": conflicts,
        "items": results,
        "groups_after": all_groups_after,
        "storyboard_revision_id": confirmed.id,
    }


def suggest_m4_boundary_grouping(
    m4_db: Session,
    project: M4Project,
    *,
    episode_id: str | None = None,
    shot_ids: list[str] | None = None,
    group_size: int = 2,
) -> dict[str, Any]:
    """按连续表演分组给出边界意向：纯读，不写任何状态。

    这里只回答「哪些镜该起新组、哪些镜留在组内」；精确的前后对照、冲突与重冻项仍由
    ``preview_m4_boundary_changes`` 用同一套转换给出，不在这里另写一份校验或派生。
    每隔 ``group_size`` 镜起新组；集首天然是组首；用户显式选定的同场参考切与首尾帧模式不替换。
    """
    size = max(1, min(int(group_size or 2), 12))
    _confirmed, all_shots, prev_by_id, _ep_first_ids = _load_confirmed_shots(m4_db, project)
    wanted = {s.strip() for s in (shot_ids or []) if s and s.strip()}
    sequence = [
        s
        for s in all_shots
        if (not wanted or s.id in wanted) and (not episode_id or s.episode_id == episode_id)
    ]
    # 整集/整部分组时每集重新起算；显式圈选的一组镜头从圈选的第一个镜头起算。
    proposals: list[dict[str, Any]] = []
    position = 0
    for shot in sequence:
        if prev_by_id.get(shot.id) is None:
            position = 0
        override, roles, _tail = _m4_shot_mode_settings(shot)
        is_episode_first = prev_by_id.get(shot.id) is None
        if override in {"I2VA", "L2VA", "FL2VA"}:
            boundary = "unchanged"
            reason = f"已显式指定 {override}，不参与钉住续写分组。"
        elif shot.continuity_mode == "same_scene_cut":
            boundary = "unchanged"
            reason = "已是同场参考切，保持你选定的方案。"
        elif position == 0 and not is_episode_first and shot.continuity_mode == "last_frame":
            boundary = "unchanged"
            reason = "选区首镜保留与选区外前镜的续接。"
        elif position % size == 0:
            boundary = BOUNDARY_INDEPENDENT
            reason = (
                "本集首镜，天然是新组首：从本镜独立起拍，不读前镜尾段。"
                if is_episode_first
                else "本镜起新组：从本镜独立起拍，不读前镜尾段。"
            )
        else:
            boundary = BOUNDARY_CONTINUE
            reason = "组内续接前镜（钉住续写）。"
            if sum(1 for v in roles.values() if v == "first_frame") >= 1:
                reason += "本镜已标记的首帧图将只作为普通参考。"
        proposals.append(
            {
                "shot_id": shot.id,
                "shot_code": shot.shot_code,
                "boundary": boundary,
                "current_mode": shot.continuity_mode,
                "mode_override": override,
                "is_episode_first": is_episode_first,
                "reason": reason,
            }
        )
        position += 1
    return {
        "base_revision": m4_boundary_revision(all_shots),
        "group_size": size,
        "episode_id": episode_id,
        "proposals": proposals,
    }


def preview_m4_boundary_changes(
    m4_db: Session,
    project: M4Project,
    *,
    changes: list[dict[str, Any]],
    base_revision: str | None = None,
) -> dict[str, Any]:
    """Run the exact write conversion inside a SAVEPOINT and roll it back for an exact preview."""
    before_token = None
    with m4_db.begin_nested() as nested:
        result = _execute_boundary_batch(
            m4_db,
            project,
            actor="preview",
            changes=changes,
            base_revision=base_revision,
            check_base_revision=False,
        )
        before_token = result["base_revision"]
        nested.rollback()
    # Expire cached ORM attributes so subsequent reads reflect the rolled-back DB state.
    m4_db.expire_all()
    stale = base_revision is not None and base_revision != before_token
    result["base_revision_stale"] = stale
    result["current_base_revision"] = before_token
    result["applied"] = False
    return result


def apply_m4_boundary_changes(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    changes: list[dict[str, Any]],
    base_revision: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Atomically apply a batch of boundary changes in the caller's transaction.

    Does not commit on failure: rolls back and raises with the full conflict list.
    """
    idem = (idempotency_key or "").strip() or None
    req_digest = canonical_sha256({"changes": changes, "idempotency_key": idem})
    if idem:
        recent = m4_db.scalars(
            select(M4AuditEvent)
            .where(M4AuditEvent.project_id == project.id, M4AuditEvent.event_type == AUDIT_EVENT_TYPE)
            .order_by(M4AuditEvent.created_at.desc())
            .limit(50)
        ).all()
        for ev in recent:
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            if payload.get("idempotency_key") == idem:
                if payload.get("request_digest") != req_digest:
                    raise HTTPException(
                        409,
                        {
                            "code": "M4_BOUNDARY_IDEMPOTENCY_KEY_REUSED",
                            "message": "同一 idempotency_key 已用于不同的边界变更请求，请更换幂等键。",
                        },
                    )
                prior = dict(payload.get("result") or {})
                prior["idempotent_replay"] = True
                return prior

    _c, current_shots, _prev, _ef = _load_confirmed_shots(m4_db, project)
    current_token = m4_boundary_revision(current_shots)

    # Preview first via the exact same conversion in a rolled-back SAVEPOINT.
    with m4_db.begin_nested() as nested:
        planned = _execute_boundary_batch(
            m4_db,
            project,
            actor=actor,
            changes=changes,
            base_revision=base_revision,
            check_base_revision=False,
        )
        nested.rollback()
    m4_db.expire_all()

    if planned["conflicts"]:
        m4_db.rollback()
        first_code = str(planned["conflicts"][0].get("code") or "M4_BOUNDARY_INVALID")
        raise HTTPException(
            422 if "CONFLICT" not in first_code and "REUSED" not in first_code else 409,
            {
                "code": first_code,
                "message": f"批量边界变更包含 {len(planned['conflicts'])} 项冲突，未写入任何修改。",
                "conflicts": planned["conflicts"],
                "base_revision": current_token,
                "current_base_revision": current_token,
            },
        )

    if base_revision is not None and base_revision != current_token:
        if int(planned.get("applied_count") or 0) == 0:
            # Already at the requested end state (e.g. double click): idempotent no-op.
            return {
                **planned,
                "applied": False,
                "already_applied": True,
                "idempotent_replay": False,
                "current_base_revision": current_token,
            }
        m4_db.rollback()
        raise HTTPException(
            409,
            {
                "code": "M4_BOUNDARY_REVISION_CONFLICT",
                "message": "镜头边界在编辑期间已被修改，请查看最新对照后重试（本地未提交的草稿已保留返回）。",
                "base_revision": base_revision,
                "current_base_revision": current_token,
                "conflicts": planned["items"],
            },
        )

    executed = _execute_boundary_batch(
        m4_db,
        project,
        actor=actor,
        changes=changes,
        base_revision=current_token,
        check_base_revision=True,
    )
    if executed["conflicts"]:
        m4_db.rollback()
        raise HTTPException(
            409,
            {
                "code": "M4_BOUNDARY_CONCURRENT_CHANGE",
                "message": "执行期间边界发生变化，整批已回滚，请重试。",
                "conflicts": executed["conflicts"],
                "current_base_revision": m4_boundary_revision(_load_confirmed_shots(m4_db, project)[1]),
            },
        )
    executed["applied"] = executed["applied_count"] > 0
    executed["already_applied"] = executed["applied_count"] == 0
    executed["idempotent_replay"] = False
    executed["current_base_revision"] = m4_boundary_revision(_load_confirmed_shots(m4_db, project)[1])

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type=AUDIT_EVENT_TYPE,
            entity_type="m4_project",
            entity_id=project.id,
            payload={
                "idempotency_key": idem,
                "request_digest": req_digest,
                "base_revision_before": current_token,
                "base_revision_after": executed["current_base_revision"],
                "applied_count": executed["applied_count"],
                "changes": [
                    {
                        "shot_id": it.get("shot_id") or it.get("shot_code"),
                        "boundary": it.get("boundary"),
                        "reason": it.get("reason") or "",
                        "placement": (it.get("opening") or {}).get("placement") if it.get("opening") else None,
                    }
                    for it in changes
                ],
                "result": executed,
            },
        )
    )
    m4_db.flush()
    return executed
