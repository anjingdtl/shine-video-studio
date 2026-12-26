"""七阶 ``ContinuitySettings`` 的纯边界规范化（分组独立起拍 / 组内钉住续接 / 特殊切法）。

只处理 ``ShotSpec.continuity`` 边界契约，不查库、不改镜头时长（时长与预卷平移在
``director/contracts.py::apply_continuity_boundary_to_spec`` 一次完成）。所有返回都经
``ContinuitySettings.model_validate`` 校验，杜绝 ``cut`` 残留 ``pre_roll_s``、
``last_frame`` 残留 ``boundary_kind="independent"`` 或陈旧 ``previous_job_id`` 覆盖当前来源。
仅依赖 ``schemas`` 与 ``foundation.grouped_continuity``，无循环导入。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from shine.foundation.grouped_continuity import (
    BOUNDARY_CONTINUE,
    BOUNDARY_INDEPENDENT,
    BOUNDARY_SAME_SCENE_CUT,
    BOUNDARY_UNCHANGED,
    normalize_boundary_intent,
)
from shine.schemas import ContinuityMode, ContinuitySettings


def normalize_7stage_continuity(
    current: ContinuitySettings | Mapping[str, Any] | None,
    *,
    intent: str | None = None,
    boundary_kind: str | None = None,
    pre_roll_s: float | None = None,
    previous_shot_id: str | None = None,
    anchor_shot_id: str | None = None,
    carry_prev_tail: bool | None = None,
    blocking_anchor: str | None = None,
    notes: str | None = None,
    mode: str | ContinuityMode | None = None,
    default_internal_cut_preroll_s: float = 0.5,
) -> ContinuitySettings:
    """Normalize one shot's boundary fields to a schema-valid ``ContinuitySettings``.

    ``mode`` (optional) overrides the relation mode before the intent is applied; a mode
    other than ``last_frame`` can never keep a planned ``pre_roll_s``.

    - ``independent``: ``mode=cut``, ``boundary_kind="independent"``, planned ``pre_roll_s=None``
      and every upstream/anchor/next job link cleared. Original asset bindings, story
      ``internal_cuts``, user ``notes`` (unless explicitly replaced) and spatial ``blocking_anchor``
      prose are preserved; a downstream continuation still decides whether this take saves tail.
    - ``continue``: ``mode=last_frame`` with ``boundary_kind="continuous"`` (P=0) or an explicit
      ``internal_cut`` plan (P>0). ``previous_shot_id`` binds the caller-resolved current predecessor
      while ``previous_job_id`` is cleared so an old group job never overrides the current order.
    - ``same_scene_cut``: preserved as an explicit special cut with ``pre_roll_s=None``.
    """
    if isinstance(current, ContinuitySettings):
        cur = current
    else:
        cur = ContinuitySettings.model_validate(dict(current or {}))
    d = cur.model_dump()
    norm = normalize_boundary_intent(intent)
    kind_arg = str(boundary_kind).strip().lower() if boundary_kind else None
    if mode is not None:
        d["mode"] = ContinuityMode(mode).value
        if d["mode"] != ContinuityMode.LAST_FRAME.value:
            d["pre_roll_s"] = None
        if d["mode"] == ContinuityMode.CUT.value:
            d["boundary_kind"] = "independent"

    if norm == BOUNDARY_INDEPENDENT:
        d.update(
            {
                "mode": ContinuityMode.CUT,
                "boundary_kind": "independent",
                "pre_roll_s": None,
                "previous_shot_id": None,
                "previous_job_id": None,
                "anchor_shot_id": None,
                "anchor_job_id": None,
                "carry_prev_tail": False,
                "held_tail_frames": None,
                "next_shot_id": None,
                "next_job_id": None,
                "reference_start_s": None,
                "reference_end_s": None,
            }
        )
    elif norm == BOUNDARY_CONTINUE:
        kind = kind_arg if kind_arg in {"continuous", "internal_cut"} else "continuous"
        preroll: float | None = None
        if kind == "internal_cut":
            preroll = (
                float(pre_roll_s)
                if pre_roll_s is not None and float(pre_roll_s) > 0
                else float(default_internal_cut_preroll_s)
            )
        bound_prev = (
            (str(previous_shot_id).strip() or None) if previous_shot_id is not None else cur.previous_shot_id
        )
        d.update(
            {
                "mode": ContinuityMode.LAST_FRAME,
                "boundary_kind": kind,
                "pre_roll_s": preroll,
                "previous_shot_id": bound_prev,
                "previous_job_id": None,
                "anchor_shot_id": None,
                "anchor_job_id": None,
                "carry_prev_tail": False,
                "held_tail_frames": None,
                "next_shot_id": None,
                "next_job_id": None,
                "reference_start_s": None,
                "reference_end_s": None,
            }
        )
    elif norm == BOUNDARY_SAME_SCENE_CUT:
        d.update(
            {
                "mode": ContinuityMode.SAME_SCENE_CUT,
                "boundary_kind": None,
                "pre_roll_s": None,
                "held_tail_frames": None,
                "next_job_id": None,
                "previous_job_id": None,
            }
        )
        if anchor_shot_id is not None:
            d["anchor_shot_id"] = str(anchor_shot_id).strip() or None
        if carry_prev_tail is not None:
            d["carry_prev_tail"] = bool(carry_prev_tail)
        if previous_shot_id is not None:
            d["previous_shot_id"] = str(previous_shot_id).strip() or None
    elif norm == BOUNDARY_UNCHANGED:
        if previous_shot_id is not None:
            d["previous_shot_id"] = str(previous_shot_id).strip() or None
            d["previous_job_id"] = None
        if anchor_shot_id is not None:
            d["anchor_shot_id"] = str(anchor_shot_id).strip() or None
        if carry_prev_tail is not None:
            d["carry_prev_tail"] = bool(carry_prev_tail)
        if kind_arg in {"continuous", "internal_cut", "independent"}:
            d["boundary_kind"] = kind_arg
            if kind_arg != "internal_cut":
                d["pre_roll_s"] = None
            elif pre_roll_s is not None:
                d["pre_roll_s"] = float(pre_roll_s)
        if pre_roll_s is not None and (kind_arg in (None, "internal_cut")):
            d["pre_roll_s"] = float(pre_roll_s) if float(pre_roll_s) > 0 else None
        # Never persist an illegal residual pre_roll on non-last_frame specs.
        mode_val = getattr(d.get("mode"), "value", d.get("mode"))
        if mode_val != ContinuityMode.LAST_FRAME.value or not d.get("pre_roll_s"):
            d["pre_roll_s"] = None

    if blocking_anchor is not None:
        d["blocking_anchor"] = str(blocking_anchor).strip()[:240]
    if notes is not None:
        d["notes"] = str(notes).strip()[:500]
    return ContinuitySettings.model_validate(d)


def boundary_kind_of(continuity: ContinuitySettings) -> str:
    """The effective boundary kind of one planned relation.

    An edited row states its ``boundary_kind``; a row nobody edited leaves it empty and is read by
    its mode and pre-roll. Both spellings of one relation answer the same, here and in
    ``director.contracts.shot_boundary_kind``.
    """
    if continuity.boundary_kind is not None:
        return continuity.boundary_kind
    if continuity.mode == ContinuityMode.LAST_FRAME:
        return "internal_cut" if float(continuity.pre_roll_s or 0.0) > 0.0 else "continuous"
    return "independent" if continuity.mode == ContinuityMode.CUT else continuity.mode.value


def continuity_equivalent(a: ContinuitySettings, b: ContinuitySettings) -> bool:
    """Whether two planned relations describe the same boundary.

    Making an implicit kind explicit (``cut`` with no kind -> ``cut, independent``) is not a change
    to the shot: it must not bump the revision and retire takes that are still valid.
    """
    if a.model_dump(exclude={"boundary_kind"}) != b.model_dump(exclude={"boundary_kind"}):
        return False
    return boundary_kind_of(a) == boundary_kind_of(b)


__all__ = ["boundary_kind_of", "continuity_equivalent", "normalize_7stage_continuity"]
