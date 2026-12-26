"""七阶分镜的「分组接续」批量入口：建议、预览、应用。

唯一写入口仍是 ``streamline.revise_director_shot``（单镜修订的执行者）；本模块只做三件事：
把一批边界意图翻译成逐镜修订、在同一事务里原子执行、用SAVEPOINT 给出与正式写入同源的预览。
不建组表、不写组号：组号/组内序号/链长一律由 ``episode_shot_table`` 从边界事实派生。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from shine.foundation.grouped_continuity import (
    BOUNDARY_CONTINUE,
    BOUNDARY_INDEPENDENT,
    BOUNDARY_INTERNAL_CUT,
    BOUNDARY_SAME_SCENE_CUT,
    BOUNDARY_UNCHANGED,
    canonical_sha256,
    derive_group_projection,
    normalize_boundary_intent,
)

AUDIT_EVENT_TYPE = "SHOT_BOUNDARY_BATCH_APPLIED"

#: Boundaries that keep a shot's own special relation to its predecessor. A group
#: suggestion never rewrites them; only the person decides to drop a special cut.
_PRESERVED_MODES = {"same_scene_cut", "video_reference", "audio_reference", "hard_frame_anchor"}

_CHANGE_FIELDS = (
    "shot_id", "boundary", "pre_roll_s", "anchor_shot_id", "carry_prev_tail",
    "reason", "opening_placements",
)


def _changes_payload(changes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for change in changes:
        raw = dict(change or {})
        item: dict[str, Any] = {}
        for key in _CHANGE_FIELDS:
            if key in raw and raw[key] is not None:
                item[key] = raw[key]
        if "reason" not in item:
            item["reason"] = ""
        out.append(item)
    return out


def _revise_kwargs(change: Mapping[str, Any]) -> dict[str, Any]:
    """Translate one boundary intent into the arguments of the single-row executor."""
    boundary = normalize_boundary_intent(change.get("boundary"))
    kwargs: dict[str, Any] = {}
    if boundary == BOUNDARY_INDEPENDENT:
        kwargs["continuity_mode"] = "cut"
    elif boundary == BOUNDARY_CONTINUE:
        kwargs["continuity_mode"] = "last_frame"
        kwargs["continuity_boundary_kind"] = "continuous"
    elif boundary == BOUNDARY_INTERNAL_CUT:
        kwargs["continuity_mode"] = "last_frame"
        kwargs["continuity_boundary_kind"] = "internal_cut"
        if change.get("pre_roll_s") is not None:
            kwargs["pre_roll_s"] = float(change["pre_roll_s"])
    elif boundary == BOUNDARY_SAME_SCENE_CUT:
        kwargs["continuity_mode"] = "same_scene_cut"
        if change.get("anchor_shot_id") is not None:
            kwargs["anchor_shot_id"] = str(change["anchor_shot_id"])
        if change.get("carry_prev_tail") is not None:
            kwargs["carry_prev_tail"] = bool(change["carry_prev_tail"])
    if change.get("opening_placements"):
        kwargs["opening_placements"] = dict(change["opening_placements"])
    return kwargs


#: A first-frame guide that can never be honoured whatever the strategy. Whether the engine
#: supports the guide (Pika 6, an old Tela route) is the request's own strategy verdict, not a
#: reason to refuse an edit.
_GUIDE_EDIT_CONFLICTS = {
    "GUIDE_CONFLICTS_WITH_TAIL_HOLD",
    "GUIDE_REQUIRES_REF2VA",
    "OPENING_GUIDE_MULTIPLE_CANDIDATES",
}

#: Conflicts that mean "look at the rows again", not "you cannot ask for this".
_STATE_CONFLICT_CODES = {"BOUNDARY_IDEMPOTENCY_KEY_REUSED"}


def _guide_conflict(result: Mapping[str, Any]) -> dict[str, Any] | None:
    for blocker in result.get("opening_guide_blockers") or []:
        if blocker.get("code") in _GUIDE_EDIT_CONFLICTS:
            return {
                "code": str(blocker["code"]),
                "message": str(blocker.get("message") or "第 0 帧引导与当前边界不能同时生效。"),
                "options": list(blocker.get("options") or []),
                "slots": list(blocker.get("slots") or []),
            }
    return None


def _conflict(
    shot_id: str | None, position: int | None, code: str, message: str, **extra: Any,
) -> dict[str, Any]:
    return {"shot_id": shot_id, "position": position, "code": code, "message": message, **extra}


def _http_conflict(shot_id: str, position: int, exc: HTTPException) -> dict[str, Any]:
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    return _conflict(
        shot_id,
        position,
        str(detail.get("code") or f"HTTP_{exc.status_code}"),
        str(detail.get("message") or detail.get("detail") or exc.detail or "镜头边界未通过校验"),
        status_code=exc.status_code,
        **{k: v for k, v in detail.items() if k not in {"code", "message", "detail"}},
    )


def _item_head(shot_id: str, row: Mapping[str, Any], boundary: str, change: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "position": row["position"],
        "name": row.get("name") or "",
        "boundary": boundary,
        "reason": str(change.get("reason") or ""),
    }


def _row_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """The boundary facts of one table row, before or after, that a person compares."""
    group = dict(row.get("continuity_group") or {})
    return {
        "continuity_mode": row["continuity_mode"],
        "boundary_kind": row["continuity_boundary_kind"],
        "pre_roll_s": row["pre_roll_s"],
        "previous_shot_id": row.get("previous_shot_id"),
        "duration_target_s": row["duration_target_s"],
        "editorial_seconds": row["editorial_seconds"],
        "opening_placements": dict(row.get("opening_placements") or {}),
        "opening_guide_slot": row.get("opening_guide_slot"),
        "opening_guide_blockers": list(row.get("opening_guide_blockers") or []),
        "group_no": group.get("group_no"),
        "chain_length": group.get("chain_length"),
        "reads_tail": group.get("reads_tail"),
        "saves_tail": group.get("saves_tail"),
        "input_summary": group.get("input_summary"),
        "source_kind": group.get("source_kind"),
    }


def _execute_boundary_batch(
    db: Any,
    project_id: str,
    episode_id: str,
    *,
    actor: str,
    changes: Sequence[Mapping[str, Any]],
    base_revision: str | None,
    check_base_revision: bool,
) -> dict[str, Any]:
    """Run the exact write conversion. The caller owns the transaction (and any SAVEPOINT)."""
    from shine.director.streamline import episode_shot_table, revise_director_shot

    before = episode_shot_table(db, project_id, episode_id)
    if check_base_revision and base_revision is not None and before["boundary_revision"] != base_revision:
        raise HTTPException(409, {
            "code": "STORYBOARD_BOUNDARY_REVISION_CONFLICT",
            "message": "分镜边界在执行期间已被修改，整批已回滚，请刷新后重试。",
            "base_revision": base_revision,
            "current_base_revision": before["boundary_revision"],
        })
    rows = before["shots"]
    by_id = {str(r["shot_id"]): r for r in rows}

    conflicts: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for change in changes:
        shot_id = str(change.get("shot_id") or "").strip()
        row = by_id.get(shot_id)
        if not shot_id or row is None:
            conflicts.append(_conflict(shot_id or None, None, "SHOT_NOT_IN_EPISODE", "这一镜不在当前分集里。"))
            continue
        if shot_id in seen:
            conflicts.append(_conflict(shot_id, row["position"], "BOUNDARY_DUPLICATE_TARGET",
                                       "同一镜头在这一批里出现了两次，请合并为一项。"))
            continue
        seen.add(shot_id)
        try:
            kwargs = _revise_kwargs(change)
        except ValueError as exc:
            conflicts.append(_conflict(shot_id, row["position"], "BOUNDARY_INTENT_INVALID", str(exc)))
            continue
        boundary = normalize_boundary_intent(change.get("boundary"))
        if boundary in {BOUNDARY_CONTINUE, BOUNDARY_INTERNAL_CUT, BOUNDARY_SAME_SCENE_CUT} and row["position"] <= 1:
            conflicts.append(_conflict(shot_id, row["position"], "CONTINUATION_NO_PREVIOUS_SHOT",
                                       "这是本集第一镜，前面没有可承接的成片；组首只能独立起拍。"))
            continue
        if not kwargs:
            # Nothing asked of this row (an explicit "unchanged"): never bump its revision.
            items.append({
                **_item_head(shot_id, row, boundary, change),
                "changed": False, "revision": row["revision"], "invalidated_job_ids": [],
                "before": _row_view(row), "after": _row_view(row),
                "prompt_frozen_before": (row.get("prompt") or {}).get("status") == "frozen",
            })
            continue

        db.flush()  # everything before this row is already in the transaction
        try:
            with db.begin_nested():
                result = revise_director_shot(
                    db, project_id, shot_id, expected_revision=row["revision"], actor=actor, **kwargs,
                )
                guide_conflict = _guide_conflict(result)
                if guide_conflict is not None:
                    raise HTTPException(422, guide_conflict)
        except HTTPException as exc:
            # This row's SAVEPOINT is rolled back; earlier rows stay as they were written.
            db.expire_all()
            conflicts.append(_http_conflict(shot_id, row["position"], exc))
            continue

        items.append({
            **_item_head(shot_id, row, boundary, change),
            "changed": bool(result.get("changed")),
            "revision": result.get("revision", row["revision"]),
            "invalidated_job_ids": list(result.get("invalidated_job_ids") or []),
            "before": _row_view(row),
            "prompt_frozen_before": (row.get("prompt") or {}).get("status") == "frozen",
        })

    after = episode_shot_table(db, project_id, episode_id)
    after_by_id = {str(r["shot_id"]): r for r in after["shots"]}
    changed_items = [it for it in items if it["changed"]]
    needs_refreeze = False
    for it in items:
        new_row = after_by_id.get(it["shot_id"])
        if "after" not in it:
            it["after"] = _row_view(new_row) if new_row else it["before"]
        if not it["changed"]:
            it["prompt_status_after"] = (new_row.get("prompt") or {}).get("status") if new_row else None
            continue
        it["prompt_status_after"] = (new_row.get("prompt") or {}).get("status") if new_row else None
        if it["prompt_frozen_before"] and it["prompt_status_after"] != "frozen":
            needs_refreeze = True
    invalidated = sorted({jid for it in changed_items for jid in it["invalidated_job_ids"]})
    return {
        "ok": not conflicts,
        "episode_id": episode_id,
        "base_revision": before["boundary_revision"],
        "current_base_revision": after["boundary_revision"],
        "applied_count": len(changed_items),
        "unchanged_count": sum(1 for it in items if not it["changed"]),
        "needs_refreeze": needs_refreeze or bool(invalidated),
        "invalidated_job_ids": invalidated,
        # A boundary change never schedules image work: an opening picture is the person's own choice.
        "image_jobs_to_create": 0,
        "conflicts": conflicts,
        "items": items,
        "groups_after": [
            {"shot_id": r["shot_id"], "position": r["position"], **dict(r["continuity_group"])}
            for r in after["shots"]
        ],
        "table_after": after,
    }


def _public(result: dict[str, Any]) -> dict[str, Any]:
    out = dict(result)
    out["groups_after"] = list(out.get("groups_after") or [])
    return out


def suggest_7stage_boundary_grouping(
    db: Any, project_id: str, episode_id: str, *, group_size: int = 2,
) -> dict[str, Any]:
    """Propose an even grouping of one episode's tail-reading shots.

    Shots are counted by their position in the episode (the first shot holds position 0), and every
    ``group_size`` positions the next one is proposed to start a new group from its own references,
    so groups come out as {1..N}, {N+1..2N}, … — the same rule as the four-stage suggestion. Special
    cuts (same-scene anchor, video/audio reference, hard frame anchor) and rows with a noted
    relation are left alone and still hold a position: a proposal never drops a relation the person
    chose on purpose. Nothing is written.
    """
    from shine.director.streamline import episode_shot_table

    table = episode_shot_table(db, project_id, episode_id)
    size = max(1, int(group_size or 2))
    proposals: list[dict[str, Any]] = []
    projected: list[dict[str, Any]] = []
    for row in table["shots"]:
        mode = str(row["continuity_mode"] or "cut")
        kind = str(row["continuity_boundary_kind"] or "")
        reads_tail = mode in {"last_frame", "hard_frame_anchor"} and row["position"] > 1
        proposal: dict[str, Any] = {
            "shot_id": row["shot_id"],
            "position": row["position"],
            "name": row.get("name") or "",
            "current_mode": mode,
            "current_boundary_kind": kind,
            "boundary": BOUNDARY_UNCHANGED,
            "reason": "",
        }
        if row["position"] <= 1:
            proposal["reason"] = "本集第一镜，保持独立起拍"
        elif mode in _PRESERVED_MODES:
            proposal["reason"] = "保留已选定的特殊切法"
        elif str(row.get("continuity_note") or "").strip():
            proposal["reason"] = "保留已注明理由的衔接"
        elif (row["position"] - 1) % size == 0:
            proposal["boundary"] = BOUNDARY_INDEPENDENT
            proposal["reason"] = f"每 {size} 镜一组：从本镜独立起拍，断开累积续写"
        else:
            proposal["boundary"] = BOUNDARY_INTERNAL_CUT if kind == "internal_cut" else BOUNDARY_CONTINUE
            proposal["reason"] = "组内续接前镜尾段"
        proposals.append(proposal)
        projected.append({
            "shot_key": row["shot_id"],
            "shot_code": str(row["position"]),
            "reads_tail": (
                proposal["boundary"] in {BOUNDARY_CONTINUE, BOUNDARY_INTERNAL_CUT}
                or (proposal["boundary"] == BOUNDARY_UNCHANGED and reads_tail)
            ),
            "has_source": row["position"] > 1,
            "uses_prev_still": mode == "same_scene_cut",
            "uses_prev_video": mode == "video_reference",
        })
    groups_preview = derive_group_projection(projected)
    return {
        "episode_id": episode_id,
        "base_revision": table["boundary_revision"],
        "group_size": size,
        "proposals": proposals,
        "groups_preview": [
            {"shot_id": g["shot_key"], "position": int(g["shot_code"]), **{k: g[k] for k in (
                "group_no", "group_index", "chain_length", "is_group_start", "reads_tail", "saves_tail",
                "source_kind", "source_summary", "input_summary",
            )}}
            for g in groups_preview
        ],
    }


def preview_7stage_boundary_changes(
    db: Any,
    project_id: str,
    episode_id: str,
    *,
    changes: Sequence[Mapping[str, Any]],
    base_revision: str | None = None,
) -> dict[str, Any]:
    """Run the exact write conversion inside a SAVEPOINT and roll it back for an exact preview."""
    payload = _changes_payload(changes)
    with db.begin_nested() as nested:
        result = _execute_boundary_batch(
            db, project_id, episode_id, actor="preview", changes=payload,
            base_revision=base_revision, check_base_revision=False,
        )
        before_token = result["base_revision"]
        nested.rollback()
    # Expire cached ORM attributes so later reads reflect the rolled-back DB state.
    db.expire_all()
    result["base_revision_stale"] = base_revision is not None and base_revision != before_token
    result["current_base_revision"] = before_token
    result["applied"] = False
    result["already_applied"] = result["applied_count"] == 0 and not result["conflicts"]
    return _public(result)


def _replayed_result(db: Any, project_id: str, episode_id: str, idem: str, req_digest: str) -> dict[str, Any] | None:
    from shine.models import AuditEvent

    recent = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.project_id == project_id,
            AuditEvent.event_type == AUDIT_EVENT_TYPE,
            AuditEvent.entity_id == episode_id,
        )
        .order_by(AuditEvent.created_at.desc())
        .limit(50)
    ).all()
    for event in recent:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if payload.get("idempotency_key") != idem:
            continue
        if payload.get("request_digest") != req_digest:
            raise HTTPException(409, {
                "code": "BOUNDARY_IDEMPOTENCY_KEY_REUSED",
                "message": "同一 idempotency_key 已用于不同的边界变更请求，请更换幂等键。",
            })
        prior = dict(payload.get("result") or {})
        # The replay answers from the live storyboard: the stored copy carries the verdicts,
        # never a second snapshot of the rows.
        from shine.director.streamline import episode_shot_table

        table = episode_shot_table(db, project_id, episode_id)
        prior["table_after"] = table
        prior["groups_after"] = [
            {"shot_id": r["shot_id"], "position": r["position"], **dict(r["continuity_group"])}
            for r in table["shots"]
        ]
        prior["idempotent_replay"] = True
        prior["applied"] = False
        return _public(prior)
    return None


def _stored_result(result: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in result.items() if k != "table_after"}


def apply_7stage_boundary_changes(
    db: Any,
    project_id: str,
    episode_id: str,
    *,
    actor: str,
    changes: Sequence[Mapping[str, Any]],
    base_revision: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Atomically apply a batch of boundary changes in the caller's transaction.

    Nothing is written when any row conflicts: the batch is first run inside a rolled-back
    SAVEPOINT, then for real. Does not commit on failure.
    """
    from shine.services import add_audit

    payload = _changes_payload(changes)
    idem = (idempotency_key or "").strip() or None
    req_digest = canonical_sha256({"changes": payload, "idempotency_key": idem})
    if idem:
        replayed = _replayed_result(db, project_id, episode_id, idem, req_digest)
        if replayed is not None:
            return replayed

    with db.begin_nested() as nested:
        planned = _execute_boundary_batch(
            db, project_id, episode_id, actor=actor, changes=payload,
            base_revision=base_revision, check_base_revision=False,
        )
        nested.rollback()
    db.expire_all()

    if planned["conflicts"]:
        first_code = str(planned["conflicts"][0].get("code") or "BOUNDARY_INVALID")
        # 409 only when the draft itself is out of date (another edit moved the rows, or a key was
        # reused). A row that cannot be asked for at all is a 422, whatever its code is called.
        stale_draft = first_code in _STATE_CONFLICT_CODES or first_code.endswith(
            ("_REVISION_CONFLICT", "_CONCURRENT_CHANGE", "_REVISION_CHANGED"),
        )
        raise HTTPException(
            409 if stale_draft else 422,
            {
                "code": first_code,
                "message": f"批量边界变更包含 {len(planned['conflicts'])} 项冲突，未写入任何修改。",
                "conflicts": planned["conflicts"],
                "base_revision": base_revision,
                "current_base_revision": planned["base_revision"],
            },
        )

    if base_revision is not None and base_revision != planned["base_revision"]:
        if planned["applied_count"] == 0:
            # Already at the requested end state (a second click): idempotent no-op.
            return {
                **_public(planned),
                "applied": False,
                "already_applied": True,
                "idempotent_replay": False,
                "current_base_revision": planned["base_revision"],
            }
        raise HTTPException(409, {
            "code": "STORYBOARD_BOUNDARY_REVISION_CONFLICT",
            "message": "分镜边界在编辑期间已被修改，请查看最新分组后重试。",
            "base_revision": base_revision,
            "current_base_revision": planned["base_revision"],
            "conflicts": planned["items"],
        })

    executed = _execute_boundary_batch(
        db, project_id, episode_id, actor=actor, changes=payload,
        base_revision=planned["base_revision"], check_base_revision=True,
    )
    if executed["conflicts"]:
        raise HTTPException(409, {
            "code": "STORYBOARD_BOUNDARY_CONCURRENT_CHANGE",
            "message": "执行期间分镜边界发生变化，整批已回滚，请重试。",
            "conflicts": executed["conflicts"],
            "current_base_revision": planned["base_revision"],
        })
    executed["applied"] = executed["applied_count"] > 0
    executed["already_applied"] = executed["applied_count"] == 0
    executed["idempotent_replay"] = False
    add_audit(
        db, actor, AUDIT_EVENT_TYPE, "episode", episode_id,
        {
            "idempotency_key": idem,
            "request_digest": req_digest,
            "base_revision_before": planned["base_revision"],
            "base_revision_after": executed["current_base_revision"],
            "applied_count": executed["applied_count"],
            "changes": [
                {k: it.get(k) for k in ("shot_id", "boundary", "reason", "opening_placements") if it.get(k) is not None}
                for it in payload
            ],
            "result": _stored_result(executed),
        },
        project_id=project_id,
    )
    db.flush()
    return _public(executed)


__all__ = [
    "AUDIT_EVENT_TYPE",
    "apply_7stage_boundary_changes",
    "preview_7stage_boundary_changes",
    "suggest_7stage_boundary_grouping",
]
