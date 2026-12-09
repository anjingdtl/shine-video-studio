"""The project's single video-generation mode policy and router.

2026-12-06 user-authorized revision:
- Pure text-only ``T2VA`` and unintegrated ``L2VA`` remain strictly forbidden.
- ``Ref2VA`` is the primary multi-reference production mode.
- Controlled ``I2VA`` (single first frame) and ``FL2VA`` (first + last frame)
  are allowed for:
  1. pure empty-environment shots (single scene plate, zero visible cast),
  2. safe tail-frame continuity shots (previous ``last_frame`` / ``hard_frame_anchor``
     with no ``<Audio>`` voice reference and no new entering cast beyond frame 0),
  3. explicit user first-frame (``I2VA``) or first+last-frame (``FL2VA``) binding.

Both the 7-stage pipeline (``services.make_render_request``, ``director/package``)
and the 4-stage pipeline (via ``shine.foundation.h3``) call this one module so
mode admission, automatic routing, and blocker reporting can never disagree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from shine.asset_identity import character_reference_matches
from shine.schemas import GenerationMode

REQUIRED_GENERATION_MODE = GenerationMode.REF2VA
ALLOWED_GENERATION_MODES: frozenset[GenerationMode] = frozenset({
    GenerationMode.REF2VA,
    GenerationMode.I2VA,
    GenerationMode.FL2VA,
})
MODE_POLICY_ID = "shine-ref2va-fl2va/2.0"

MODE_POLICY_MESSAGE = (
    "本项目禁止无参考纯文本 T2VA 及未接入的 L2VA 模式：每一镜都必须有真实参考素材，"
    "主链走 Ref2VA，受控空镜/尾帧续镜与显式首尾帧绑定可走 I2VA / FL2VA。"
)


class ModePolicyError(ValueError):
    """A request whose generation mode this project does not allow."""

    code = "PROJECT_REQUIRES_REF2VA"

    def __init__(self, actual: GenerationMode | str):
        self.actual = str(getattr(actual, "value", actual))
        super().__init__(f"{MODE_POLICY_MESSAGE}（本次推断为 {self.actual}）")


def require_project_mode(mode: GenerationMode | str) -> None:
    """Refuse any generation mode outside Ref2VA / I2VA / FL2VA."""
    actual = mode if isinstance(mode, GenerationMode) else GenerationMode(str(mode))
    if actual not in ALLOWED_GENERATION_MODES:
        raise ModePolicyError(actual)


def allows(mode: GenerationMode | str) -> bool:
    actual = mode if isinstance(mode, GenerationMode) else GenerationMode(str(mode))
    return actual in ALLOWED_GENERATION_MODES


@dataclass(frozen=True)
class ModeResolution:
    """Single authoritative mode verdict for one shot across 7-stage and 4-stage."""

    mode: GenerationMode
    source: Literal["explicit", "auto"]
    reason_code: str
    reason: str
    ignores_audio_references: bool = False
    ignores_subject_references: bool = False
    warning: str | None = None
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    uses_continuity_first_frame: bool = False
    uses_continuity_last_frame: bool = False
    blocked_code: str | None = None
    blocked_message: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "source": self.source,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "ignores_audio_references": self.ignores_audio_references,
            "ignores_subject_references": self.ignores_subject_references,
            "warning": self.warning,
            "first_frame_asset_id": self.first_frame_asset_id,
            "last_frame_asset_id": self.last_frame_asset_id,
            "uses_continuity_first_frame": self.uses_continuity_first_frame,
            "uses_continuity_last_frame": self.uses_continuity_last_frame,
            "blocked_code": self.blocked_code,
            "blocked_message": self.blocked_message,
        }


def _clean_names(names: Sequence[str] | None) -> list[str]:
    if not names:
        return []
    return [str(name).strip() for name in names if str(name or "").strip()]


def _has_new_entering_cast(
    visible_subjects: Sequence[str] | None,
    previous_visible_subjects: Sequence[str] | None,
) -> bool:
    """Conservative cast subset check: returns True unless every visible subject was in frame 0."""
    current = _clean_names(visible_subjects)
    if not current:
        return False
    if previous_visible_subjects is None:
        return True
    previous = _clean_names(previous_visible_subjects)
    if not previous:
        return True
    for person in current:
        if not any(person == prev or character_reference_matches(person, prev) for prev in previous):
            return True
    return False


def resolve_shot_generation_mode(
    *,
    explicit_mode: GenerationMode | str | None = None,
    fl2va_ready: bool = False,
    visible_subjects: Sequence[str] | None = None,
    explicitly_empty: bool = False,
    has_audio_reference: bool = False,
    has_video_reference: bool = False,
    subject_count: int = 0,
    picture_count: int = 0,
    scene_picture_count: int = 0,
    first_frame_bound: bool = False,
    last_frame_bound: bool = False,
    continuity_mode: str | None = None,
    continuity_boundary_kind: str | None = None,
    has_continuity_source: bool = False,
    tail_continuity_mode: str | None = None,
    has_next_first_frame_source: bool = False,
    next_shot_code: str | None = None,
    previous_visible_subjects: Sequence[str] | None = None,
    first_frame_asset_id: str | None = None,
    last_frame_asset_id: str | None = None,
) -> ModeResolution:
    """Resolve one shot's legal generation mode (Ref2VA / I2VA / FL2VA).

    Rules (single source of truth for 7-stage & 4-stage):
    1. Explicit non-auto override is honoured strictly; never silently downgraded.
       Missing local FL2VA installation reports ``STRATEGY_BLOCKED``; missing
       first/last frame slot reports ``FL2VA_FRAME_SLOT_MISSING``.
    2. Automatic routing only enters ``I2VA``/``FL2VA`` when ``fl2va_ready`` is True:
       - ``same_scene_cut`` always stays ``Ref2VA``.
       - Pure empty-environment shot (zero visible subjects, no ``<Audio>``/``<Video>``,
         single scene plate) -> ``I2VA``.
       - Tail-frame continuity (``last_frame`` / ``hard_frame_anchor`` with real
         preceding source, no ``<Audio>``/``<Video>``, no new entering cast beyond
         the first frame) -> ``FL2VA`` if ``FrameRole.LAST`` is bound, else ``I2VA``.
       - Explicit ``FrameRole.FIRST`` + ``FrameRole.LAST`` with no ``<Subject>``/
         ``<Audio>``/``<Video>`` -> ``FL2VA``.
       - Everything else -> ``Ref2VA``.
    """
    norm_continuity = str(continuity_mode or "").strip().lower()
    norm_boundary_kind = str(continuity_boundary_kind or "").strip().lower()
    norm_tail_continuity = str(tail_continuity_mode or "auto").strip().lower()
    if norm_tail_continuity not in {"auto", "next_first_frame", "off"}:
        norm_tail_continuity = "auto"
    raw_explicit = (
        None
        if explicit_mode is None
        else (
            explicit_mode.value
            if isinstance(explicit_mode, GenerationMode)
            else str(explicit_mode).strip()
        )
    )
    if raw_explicit and raw_explicit.lower() != "auto":
        actual = GenerationMode(raw_explicit)
        require_project_mode(actual)
        if actual == GenerationMode.REF2VA:
            return ModeResolution(
                mode=GenerationMode.REF2VA,
                source="explicit",
                reason_code="USER_SELECTED_REF2VA",
                reason="用户手动指定 Ref2VA 多参考模式。",
            )
        uses_continuity_first = (
            norm_continuity in {"last_frame", "hard_frame_anchor"}
            and has_continuity_source
            and not first_frame_bound
        )
        uses_continuity_last = False
        if actual == GenerationMode.FL2VA:
            if norm_tail_continuity == "next_first_frame":
                uses_continuity_last = bool(has_next_first_frame_source)
            elif norm_tail_continuity == "auto":
                uses_continuity_last = bool(has_next_first_frame_source and not last_frame_bound)
        has_first = first_frame_bound or uses_continuity_first or scene_picture_count >= 1 or picture_count >= 1
        has_last = (
            uses_continuity_last
            if norm_tail_continuity == "next_first_frame"
            else (last_frame_bound or uses_continuity_last)
        )
        ignores_audio = bool(has_audio_reference)
        ignores_subjects = bool(subject_count > 0 or has_video_reference)
        ignored_parts: list[str] = []
        if ignores_audio:
            ignored_parts.append("音色/音频参考")
        if subject_count > 0:
            ignored_parts.append("人物主体参考")
        if has_video_reference:
            ignored_parts.append("视频参考")
        warning = (
            f"已强制切换为 {actual.value}：MiniMaxH3ImageToVideo 原生节点仅支持首帧/尾帧输入，"
            f"本次生成将忽略已绑定的{'、'.join(ignored_parts)}。"
            if ignored_parts
            else None
        )
        blocked_code: str | None = None
        blocked_message: str | None = None
        if not fl2va_ready:
            blocked_code = "STRATEGY_BLOCKED"
            blocked_message = (
                f"已手动指定 {actual.value} 模式，但本机 H3 FL2VA 权重或节点未就绪；"
                "请在基础配置核对 H3 FL2VA 可选能力包，系统不会静默降级。"
            )
        elif actual == GenerationMode.I2VA and not has_first:
            blocked_code = "FL2VA_FRAME_SLOT_MISSING"
            blocked_message = "已手动指定 I2VA 单首帧模式，但该镜缺少可用首帧图片（或上一镜尾帧）。"
        elif actual == GenerationMode.FL2VA and (not has_first or not has_last):
            blocked_code = "FL2VA_FRAME_SLOT_MISSING"
            if not has_first and not has_last:
                blocked_message = "已手动指定 FL2VA 首尾帧模式，但该镜缺少首帧与尾帧绑定。"
            elif not has_first:
                blocked_message = "已手动指定 FL2VA 首尾帧模式，但该镜缺少首帧绑定。"
            elif norm_tail_continuity == "next_first_frame":
                if next_shot_code:
                    blocked_message = (
                        f"已指定尾帧接续后一镜 {next_shot_code} 首帧，但 {next_shot_code} "
                        "尚未产出匹配当前版本的通过成片（请先完成其出片或改用手动尾帧图）。"
                    )
                else:
                    blocked_message = "已指定尾帧接续后一镜首帧，但本镜为本集最后一镜，无后一镜可提取首帧。"
            else:
                hint = (
                    f"（后一镜 {next_shot_code} 暂无可用通过成片，请先完成其出片或手动绑定尾帧图）"
                    if (norm_tail_continuity == "auto" and next_shot_code)
                    else ""
                )
                blocked_message = f"已手动指定 FL2VA 首尾帧模式，但该镜缺少尾帧（FrameRole.LAST）绑定{hint}。"
        reason = f"用户手动指定 {actual.value} 模式。"
        if actual == GenerationMode.FL2VA and uses_continuity_last:
            target_desc = f"后一镜 {next_shot_code} 首帧" if next_shot_code else "后一镜首帧"
            source_desc = "手动指定接续" if norm_tail_continuity == "next_first_frame" else "自动接续"
            reason = f"用户手动指定 FL2VA 模式（尾帧{source_desc}{target_desc}）。"
        return ModeResolution(
            mode=actual,
            source="explicit",
            reason_code=f"USER_SELECTED_{actual.value}",
            reason=reason,
            ignores_audio_references=ignores_audio,
            ignores_subject_references=ignores_subjects,
            warning=warning,
            first_frame_asset_id=None if uses_continuity_first else first_frame_asset_id,
            last_frame_asset_id=(
                None
                if uses_continuity_last
                else (last_frame_asset_id if actual == GenerationMode.FL2VA else None)
            ),
            uses_continuity_first_frame=uses_continuity_first,
            uses_continuity_last_frame=uses_continuity_last,
            blocked_code=blocked_code,
            blocked_message=blocked_message,
        )

    if not fl2va_ready:
        return ModeResolution(
            mode=GenerationMode.REF2VA,
            source="auto",
            reason_code="FL2VA_NOT_READY_KEEP_REF2VA",
            reason="本机未就绪 H3 FL2VA 可选能力包，自动保持 Ref2VA 模式。",
        )

    if norm_continuity == "same_scene_cut":
        return ModeResolution(
            mode=GenerationMode.REF2VA,
            source="auto",
            reason_code="AUTO_SAME_SCENE_CUT_REF2VA",
            reason="同场景切机位（same_scene_cut）第 0 帧非前镜尾帧，自动保持 Ref2VA 模式。",
        )

    if norm_continuity == "last_frame" and norm_boundary_kind == "internal_cut":
        return ModeResolution(
            mode=GenerationMode.REF2VA,
            source="auto",
            reason_code="AUTO_INTERNAL_CUT_CONTINUITY_REF2VA",
            reason=(
                "镜内切镜尾帧接续（last_frame + internal_cut）默认使用 Ref2VA + 首帧 Guide，"
                "完整保留主体、场景与音色参考。"
            ),
        )

    # In automatic mode, next-shot first-frame continuity activates only when the operator
    # explicitly selects ``tail_continuity_mode='next_first_frame'`` so untouched shots keep
    # their existing Ref2VA / I2VA behavior.
    uses_continuity_last_auto = bool(
        norm_tail_continuity == "next_first_frame" and has_next_first_frame_source
    )
    target_next_desc = f"后一镜 {next_shot_code} 首帧" if next_shot_code else "后一镜首帧"

    is_empty_cast = bool(explicitly_empty) or (
        visible_subjects is not None and len(_clean_names(visible_subjects)) == 0
    )
    if (
        is_empty_cast
        and not has_audio_reference
        and not has_video_reference
        and subject_count == 0
        and scene_picture_count == 1
        and picture_count == 1
        and norm_continuity not in {"last_frame", "hard_frame_anchor"}
    ):
        if uses_continuity_last_auto:
            return ModeResolution(
                mode=GenerationMode.FL2VA,
                source="auto",
                reason_code="AUTO_EMPTY_SCENE_FL2VA",
                reason=f"纯环境空镜并指定接续{target_next_desc}，自动切入首尾帧 FL2VA。",
                first_frame_asset_id=first_frame_asset_id,
                uses_continuity_last_frame=True,
            )
        if not last_frame_bound:
            return ModeResolution(
                mode=GenerationMode.I2VA,
                source="auto",
                reason_code="AUTO_EMPTY_SCENE_I2VA",
                reason="纯环境空镜（无人物、无音色参考、单张场景底图），自动切入单首帧 I2VA 锁图防脑补人物。",
                first_frame_asset_id=first_frame_asset_id,
            )

    if norm_continuity in {"last_frame", "hard_frame_anchor"} and has_continuity_source:
        if has_audio_reference:
            return ModeResolution(
                mode=GenerationMode.REF2VA,
                source="auto",
                reason_code="AUTO_CONTINUITY_KEEP_REF2VA_AUDIO",
                reason="尾帧续镜包含音色/音频参考（<Audio>），自动留在 Ref2VA 以保留音色一致性。",
            )
        if has_video_reference:
            return ModeResolution(
                mode=GenerationMode.REF2VA,
                source="auto",
                reason_code="AUTO_CONTINUITY_KEEP_REF2VA_VIDEO",
                reason="镜头包含视频参考（<Video>），自动留在 Ref2VA 模式。",
            )
        if _has_new_entering_cast(visible_subjects, previous_visible_subjects):
            return ModeResolution(
                mode=GenerationMode.REF2VA,
                source="auto",
                reason_code="AUTO_CONTINUITY_KEEP_REF2VA_NEW_CAST",
                reason="尾帧续镜存在首帧之外的新入画角色（或前镜人物未知），自动留在 Ref2VA 以保持角色一致。",
            )
        if uses_continuity_last_auto:
            return ModeResolution(
                mode=GenerationMode.FL2VA,
                source="auto",
                reason_code="AUTO_CONTINUITY_FL2VA",
                reason=f"安全尾帧续镜且指定尾帧接续{target_next_desc}，自动切入首尾帧 FL2VA。",
                uses_continuity_first_frame=True,
                uses_continuity_last_frame=True,
            )
        if last_frame_bound:
            return ModeResolution(
                mode=GenerationMode.FL2VA,
                source="auto",
                reason_code="AUTO_CONTINUITY_FL2VA",
                reason="安全尾帧续镜且同时绑定尾帧目标图（无音色参考、无新入画角色），自动切入首尾帧 FL2VA。",
                last_frame_asset_id=last_frame_asset_id,
                uses_continuity_first_frame=True,
            )
        return ModeResolution(
            mode=GenerationMode.I2VA,
            source="auto",
            reason_code="AUTO_CONTINUITY_I2VA",
            reason="安全尾帧续镜（无音色参考、无首帧外新入画角色），自动切入单首帧 I2VA 实现像素级第 0 帧衔接。",
            uses_continuity_first_frame=True,
        )

    if (
        first_frame_bound
        and (last_frame_bound or uses_continuity_last_auto)
        and subject_count == 0
        and not has_audio_reference
        and not has_video_reference
    ):
        return ModeResolution(
            mode=GenerationMode.FL2VA,
            source="auto",
            reason_code="AUTO_EXPLICIT_FIRST_LAST_FL2VA",
            reason=(
                f"已绑定首帧并指定尾帧接续{target_next_desc}，自动切入首尾帧 FL2VA。"
                if uses_continuity_last_auto
                else "已显式绑定首帧与尾帧图片且无额外主体/音色/视频参考，自动切入首尾帧 FL2VA。"
            ),
            first_frame_asset_id=first_frame_asset_id,
            last_frame_asset_id=None if uses_continuity_last_auto else last_frame_asset_id,
            uses_continuity_last_frame=uses_continuity_last_auto,
        )

    return ModeResolution(
        mode=GenerationMode.REF2VA,
        source="auto",
        reason_code="AUTO_DEFAULT_REF2VA",
        reason="默认使用 Ref2VA 多参考模式。",
    )


__all__ = [
    "ALLOWED_GENERATION_MODES",
    "MODE_POLICY_ID",
    "MODE_POLICY_MESSAGE",
    "ModePolicyError",
    "ModeResolution",
    "REQUIRED_GENERATION_MODE",
    "allows",
    "require_project_mode",
    "resolve_shot_generation_mode",
]
