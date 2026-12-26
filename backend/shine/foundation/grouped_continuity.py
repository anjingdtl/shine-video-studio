"""三线共用的「分组接续」纯投影与边界意图规范化。

只读派生、不建组表、不写可写 ``group_id``：组号、组内序号、连续链长、是否组首、本镜读入与本镜
保存全部由各线原有边界字段与真实读入来源派生（七阶分镜、四阶镜头选项、MV 段修订各自仍是唯一
可编辑事实）。本模块只做纯计算，不查库、不改状态、不裁决生成模式（生成模式仍归 ``mode_policy``），
也不新增任何生产或整备门禁。仅依赖标准库，七阶、四阶（含 ``manual4`` 隔离约束）、MV 均可直接引用。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

BOUNDARY_UNCHANGED = "unchanged"
BOUNDARY_INDEPENDENT = "independent"
BOUNDARY_CONTINUE = "continue"
BOUNDARY_SAME_SCENE_CUT = "same_scene_cut"
BOUNDARY_INTERNAL_CUT = "internal_cut"
BOUNDARY_VIDEO_CONTEXT = "video_context"

BOUNDARY_INTENT_VALUES = frozenset(
    {
        BOUNDARY_UNCHANGED,
        BOUNDARY_INDEPENDENT,
        BOUNDARY_CONTINUE,
        BOUNDARY_SAME_SCENE_CUT,
        BOUNDARY_INTERNAL_CUT,
        BOUNDARY_VIDEO_CONTEXT,
    }
)

_INTENT_ALIASES = {
    "independent": BOUNDARY_INDEPENDENT,
    "independent_cut": BOUNDARY_INDEPENDENT,
    "clean_cut": BOUNDARY_INDEPENDENT,
    "cut": BOUNDARY_INDEPENDENT,
    "独立起拍": BOUNDARY_INDEPENDENT,
    "从本镜独立起拍": BOUNDARY_INDEPENDENT,
    "独立硬切": BOUNDARY_INDEPENDENT,
    "continue": BOUNDARY_CONTINUE,
    "continuation": BOUNDARY_CONTINUE,
    "last_frame": BOUNDARY_CONTINUE,
    "latent_hold": BOUNDARY_CONTINUE,
    "续接前镜": BOUNDARY_CONTINUE,
    "钉住续写": BOUNDARY_CONTINUE,
    "same_scene_cut": BOUNDARY_SAME_SCENE_CUT,
    "same_scene": BOUNDARY_SAME_SCENE_CUT,
    "同场切": BOUNDARY_SAME_SCENE_CUT,
    "保留同场参考": BOUNDARY_SAME_SCENE_CUT,
    "internal_cut": BOUNDARY_INTERNAL_CUT,
    "镜内切": BOUNDARY_INTERNAL_CUT,
    "video_context": BOUNDARY_VIDEO_CONTEXT,
    "unchanged": BOUNDARY_UNCHANGED,
    "keep": BOUNDARY_UNCHANGED,
}

PLACEMENT_REFERENCE = "reference"
PLACEMENT_GUIDE_FRAME_0 = "guide_frame_0"
PLACEMENT_REMOVE = "remove"

_PLACEMENT_ALIASES = {
    "reference": PLACEMENT_REFERENCE,
    "ref": PLACEMENT_REFERENCE,
    "guide_frame_0": PLACEMENT_GUIDE_FRAME_0,
    "guide": PLACEMENT_GUIDE_FRAME_0,
    "first_frame_guide": PLACEMENT_GUIDE_FRAME_0,
    "remove": PLACEMENT_REMOVE,
    "clear": PLACEMENT_REMOVE,
    "none": PLACEMENT_REMOVE,
}


def normalize_boundary_intent(value: str | None) -> str:
    """Normalize a user boundary intent into one canonical token.

    Raises ``ValueError`` for unknown values; callers translate into their own named HTTP error.
    """
    if value is None:
        return BOUNDARY_UNCHANGED
    key = str(value).strip().lower()
    if not key:
        return BOUNDARY_UNCHANGED
    mapped = _INTENT_ALIASES.get(key) or _INTENT_ALIASES.get(str(value).strip())
    if mapped is None:
        raise ValueError(f"unknown boundary intent: {value!r}")
    return mapped


def normalize_opening_placement(value: str | None) -> str | None:
    """Normalize opening image placement: ``reference`` / ``guide_frame_0`` / ``remove`` / ``None``."""
    if value is None:
        return None
    key = str(value).strip().lower()
    if not key:
        return None
    mapped = _PLACEMENT_ALIASES.get(key)
    if mapped is None:
        raise ValueError(f"unknown opening placement: {value!r}")
    return mapped


def canonical_sha256(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def boundary_revision_digest(items: Sequence[Mapping[str, Any]]) -> str:
    """Stable optimistic-concurrency token over the effective ordered boundaries."""
    return canonical_sha256(list(items))


def _special_source_summary(source_kind: str, uses_prev_still: bool, uses_prev_video: bool) -> str:
    if source_kind == "same_scene_anchor_and_tail" or (uses_prev_still and uses_prev_video):
        return "同场切 · 引用定场图与上镜尾段"
    if source_kind == "same_scene_anchor" or uses_prev_still:
        return "同场切 · 引用定场图"
    if source_kind == "video_context":
        return "视频上下文 · 引用上段视频"
    if source_kind == "internal_cut":
        return "镜内切参考 · 引用上镜画面"
    if uses_prev_video:
        return "显式参考 · 引用上段视频"
    return "保留特殊切法（非干净起拍）"


def derive_group_projection(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Derive group number / group index / chain length from a full ordered boundary list.

    Callers must pass the complete ordered episode (七阶/四阶) or complete timeline (MV), never a
    filtered page or subset, so group numbers stay stable across pagination, batches and retakes.

    Each input row supports:
    - ``shot_key``: stable shot/segment key; ``shot_code``: display code.
    - ``reads_tail``: whether this shot's boundary intends to read the immediate predecessor's tail.
    - ``has_source``: whether a valid source exists (default True); first row never reads a tail.
    - ``source_kind``: hint for non-tail boundaries (``same_scene_anchor`` / ``video_context`` / …).
    - ``uses_prev_still`` / ``uses_prev_video``: explicit upstream still/video reference inputs.
    - ``has_preroll``: technical pre-roll planned on a non-latent-hold boundary.
    - ``opening_note`` / ``tail_source_note``: optional display suffixes.
    - ``locked``: whether the row's boundary is user-locked.
    """
    eff_reads: list[bool] = []
    for idx, row in enumerate(rows):
        has_source = bool(row.get("has_source", True))
        eff_reads.append(bool(row.get("reads_tail")) and has_source and idx > 0)

    out: list[dict[str, Any]] = []
    group_no = 0
    group_index = 0
    chain_length = 0
    for idx, row in enumerate(rows):
        shot_key = str(row.get("shot_key") or "")
        shot_code = str(row.get("shot_code") or (idx + 1))
        reads_tail = eff_reads[idx]
        is_group_start = not reads_tail
        if is_group_start:
            group_no += 1
            group_index = 1
            chain_length = 1
        else:
            group_index += 1
            chain_length += 1

        uses_prev_still = bool(row.get("uses_prev_still"))
        uses_prev_video = bool(row.get("uses_prev_video"))
        has_preroll = bool(row.get("has_preroll"))
        raw_source_kind = str(row.get("source_kind") or "").strip()
        if reads_tail:
            source_kind = "latent_hold"
            source_summary = str(row.get("tail_source_note") or "读取钉住尾段")
        elif raw_source_kind and raw_source_kind not in {"none", "independent", "cut"}:
            source_kind = raw_source_kind
            source_summary = _special_source_summary(source_kind, uses_prev_still, uses_prev_video)
        elif uses_prev_still or uses_prev_video:
            source_kind = "upstream_reference"
            source_summary = _special_source_summary(source_kind, uses_prev_still, uses_prev_video)
        elif has_preroll:
            source_kind = "preroll"
            source_summary = "含技术预卷"
        else:
            source_kind = "none"
            source_summary = "独立原始参考"

        clean_independent = bool(
            is_group_start
            and source_kind == "none"
            and not uses_prev_still
            and not uses_prev_video
            and not has_preroll
        )
        if is_group_start:
            if clean_independent:
                base_label = f"第 {group_no} 组 · 独立起拍"
            else:
                kept = _special_source_summary(source_kind, uses_prev_still, uses_prev_video)
                base_label = f"第 {group_no} 组 · {kept}"
        else:
            prev_code = str(rows[idx - 1].get("shot_code") or (idx)) if idx > 0 else ""
            base_label = f"第 {group_no} 组 · 续接 {prev_code} · {source_summary}"
        opening_note = str(row.get("opening_note") or "").strip()
        input_summary = f"{base_label} · {opening_note}" if opening_note else base_label

        saves_tail = bool(eff_reads[idx + 1]) if idx + 1 < len(rows) else False
        out.append(
            {
                "shot_key": shot_key,
                "shot_code": shot_code,
                "group_no": group_no,
                "group_index": group_index,
                "chain_length": chain_length,
                "is_group_start": is_group_start,
                "reads_tail": reads_tail,
                "saves_tail": saves_tail,
                "clean_independent": clean_independent,
                "source_kind": source_kind,
                "source_summary": source_summary,
                "input_summary": input_summary,
                "locked": bool(row.get("locked", False)),
            }
        )
    return out


__all__ = [
    "BOUNDARY_CONTINUE",
    "BOUNDARY_INDEPENDENT",
    "BOUNDARY_INTENT_VALUES",
    "BOUNDARY_INTERNAL_CUT",
    "BOUNDARY_SAME_SCENE_CUT",
    "BOUNDARY_UNCHANGED",
    "BOUNDARY_VIDEO_CONTEXT",
    "PLACEMENT_GUIDE_FRAME_0",
    "PLACEMENT_REFERENCE",
    "PLACEMENT_REMOVE",
    "boundary_revision_digest",
    "canonical_sha256",
    "derive_group_projection",
    "normalize_boundary_intent",
    "normalize_opening_placement",
]
