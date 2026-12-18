"""The project's single video-generation mode policy and router.

2026-12-06 user-authorized revision:
- Pure text-only ``T2VA`` and unintegrated ``L2VA`` remain strictly forbidden.
- ``Ref2VA`` is the primary multi-reference production mode.
- Controlled ``I2VA`` (single first frame) and ``FL2VA`` (first + last frame)
  are allowed for:
  1. pure empty-environment shots (single scene plate, zero visible cast),
  2. explicit user first-frame (``I2VA``) or first+last-frame (``FL2VA``) binding.

2026-12-11 user-authorized revision: a shot that continues the previous one no longer
takes that shot's final frame as a picture to re-draw.  It is ``Ref2VA`` and holds the
previous shot's own final latent rows (latent hold), so the join adds no generation to
the chain; re-drawing the frame made every shot in a chain one step towards the model's
idealised face (measured 2026-12-10 on MV).  ``uses_continuity_first_frame`` therefore
stays ``False``; the field is kept so contracts frozen earlier still read.

Both the 7-stage pipeline (``services.make_render_request``, ``director/package``)
and the 4-stage pipeline (via ``shine.foundation.h3``) call this one module so
mode admission, automatic routing, and blocker reporting can never disagree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from shine.schemas import GenerationMode

REQUIRED_GENERATION_MODE = GenerationMode.REF2VA
KEYFRAME_GENERATION_MODES: frozenset[GenerationMode] = frozenset({
    GenerationMode.I2VA,
    GenerationMode.L2VA,
    GenerationMode.FL2VA,
})
ALLOWED_GENERATION_MODES: frozenset[GenerationMode] = frozenset({
    GenerationMode.REF2VA,
    *KEYFRAME_GENERATION_MODES,
})


def is_keyframe_mode(mode: GenerationMode | str | None) -> bool:
    """True when ``mode`` belongs to the single-UNet FL2VA keyframe family (I2VA / L2VA / FL2VA)."""
    if mode is None:
        return False
    raw = mode.value if isinstance(mode, GenerationMode) else str(mode).strip()
    return raw in {"I2VA", "L2VA", "FL2VA"}
MODE_POLICY_ID = "shine-ref2va-fl2va/3.1"
#: Continuity modes whose shot continues the previous one and opens on that take's held tail.
HELD_TAIL_MODES = frozenset({"last_frame", "hard_frame_anchor"})

MODE_POLICY_MESSAGE = (
    "本项目禁止无参考纯文本 T2VA：每一镜都必须有真实参考素材，"
    "主链走 Ref2VA，受控空镜与显式首帧 / 尾帧 / 首尾帧绑定可走 I2VA / L2VA / FL2VA。"
)


class ModePolicyError(ValueError):
    """A request whose generation mode this project does not allow."""

    code = "PROJECT_REQUIRES_REF2VA"

    def __init__(self, actual: GenerationMode | str):
        self.actual = str(getattr(actual, "value", actual))
        super().__init__(f"{MODE_POLICY_MESSAGE}（本次推断为 {self.actual}）")


def require_project_mode(mode: GenerationMode | str) -> None:
    """Refuse any generation mode outside Ref2VA / I2VA / L2VA / FL2VA."""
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
    #: The shot continues the previous one by holding its own final latent rows (``Ref2VA``).
    holds_tail_latent: bool = False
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
            "holds_tail_latent": self.holds_tail_latent,
            "blocked_code": self.blocked_code,
            "blocked_message": self.blocked_message,
        }


def _clean_names(names: Sequence[str] | None) -> list[str]:
    if not names:
        return []
    return [str(name).strip() for name in names if str(name or "").strip()]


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
       first/last frame slot reports ``FL2VA_FRAME_SLOT_MISSING``.  A shot that
       continues the previous one cannot be overridden to I2VA/FL2VA: the
       continuation is the held tail of a ``Ref2VA`` take.
    2. Automatic routing only enters ``I2VA``/``FL2VA`` when ``fl2va_ready`` is True:
       - ``same_scene_cut`` always stays ``Ref2VA``.
       - Tail-frame continuity (``last_frame`` / ``hard_frame_anchor`` with a real
         preceding source) is always ``Ref2VA`` holding that source's final latent
         rows, whatever else the shot references.
       - Pure empty-environment shot (zero visible subjects, no ``<Audio>``/``<Video>``,
         single scene plate) -> ``I2VA``.
       - Explicit ``FrameRole.FIRST`` + ``FrameRole.LAST`` with no ``<Subject>``/
         ``<Audio>``/``<Video>`` -> ``FL2VA``.
       - Everything else -> ``Ref2VA``.
    """
    norm_continuity = str(continuity_mode or "").strip().lower()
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
                reason=(
                    "用户手动指定 Ref2VA；镜间接拍仍钉住上一镜原始尾段。"
                    if norm_continuity in HELD_TAIL_MODES and has_continuity_source
                    else "用户手动指定 Ref2VA 多参考模式。"
                ),
                holds_tail_latent=norm_continuity in HELD_TAIL_MODES and has_continuity_source,
            )
        # The previous shot's final frame is never a first-frame picture: a shot that continues
        # it holds its latents in Ref2VA.  An explicit I2VA/FL2VA override on such a shot would
        # silently drop the continuation, so it is refused by name.
        uses_continuity_first = False
        uses_continuity_last = False
        if norm_continuity in HELD_TAIL_MODES and has_continuity_source:
            return ModeResolution(
                mode=actual,
                source="explicit",
                reason_code="EXPLICIT_KEYFRAME_MODE_CONFLICTS_WITH_CONTINUITY",
                reason="本镜与上一镜接拍，接拍只由钉住续写（Ref2VA）执行。",
                blocked_code="LATENT_HOLD_REQUIRES_REF2VA",
                blocked_message=(
                    f"已手动指定 {actual.value} 模式，但本镜与上一镜接拍：接拍由钉住续写执行，只支持 Ref2VA。"
                    "请把生片模式改回自动或 Ref2VA，或把本镜与上一镜的关系改为硬切。"
                ),
            )
        if actual in {GenerationMode.FL2VA, GenerationMode.L2VA}:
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
        elif actual == GenerationMode.L2VA and not has_last:
            blocked_code = "FL2VA_FRAME_SLOT_MISSING"
            if norm_tail_continuity == "next_first_frame" and next_shot_code:
                blocked_message = (
                    f"已手动指定尾帧模式，但后一镜 {next_shot_code} "
                    "尚未产出匹配当前版本的通过成片（请先完成其出片或改用手动尾帧图）。"
                )
            else:
                blocked_message = "已手动指定尾帧模式，但该镜缺少尾帧图片（或后一镜首帧）。"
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
        if actual in {GenerationMode.FL2VA, GenerationMode.L2VA} and uses_continuity_last:
            target_desc = f"后一镜 {next_shot_code} 首帧" if next_shot_code else "后一镜首帧"
            source_desc = "手动指定接续" if norm_tail_continuity == "next_first_frame" else "自动接续"
            reason = f"用户手动指定 {actual.value} 模式（尾帧{source_desc}{target_desc}）。"
        return ModeResolution(
            mode=actual,
            source="explicit",
            reason_code=f"USER_SELECTED_{actual.value}",
            reason=reason,
            ignores_audio_references=ignores_audio,
            ignores_subject_references=ignores_subjects,
            warning=warning,
            first_frame_asset_id=(
                None if (uses_continuity_first or actual == GenerationMode.L2VA) else first_frame_asset_id
            ),
            last_frame_asset_id=(
                None
                if uses_continuity_last
                else (last_frame_asset_id if actual in {GenerationMode.FL2VA, GenerationMode.L2VA} else None)
            ),
            uses_continuity_last_frame=uses_continuity_last,
            blocked_code=blocked_code,
            blocked_message=blocked_message,
        )

    if norm_continuity in HELD_TAIL_MODES and has_continuity_source:
        # One rule for every shot that continues the previous one: hold that shot's own final
        # latent rows and sample only what follows.  It does not depend on the FL2VA option
        # pack, and it keeps every subject, scene and voice reference the shot binds.  Pinning
        # the previous shot's final frame as a picture instead re-drew it, which is what made a
        # chain drift one generation per shot.
        pins_tail = norm_tail_continuity == "next_first_frame"
        warning = None
        if last_frame_bound and not pins_tail:
            warning = (
                "本镜与上一镜接拍，由钉住续写（Ref2VA）执行：已绑定的尾帧图只作参考图，"
                "不做像素级锚定。"
            )
        return ModeResolution(
            mode=GenerationMode.REF2VA,
            source="auto",
            reason_code="AUTO_CONTINUITY_LATENT_HOLD",
            reason=(
                "尾帧续镜由钉住续写执行：保留上一镜采样得到的末尾潜变量，只续写其后的画面"
                "（Ref2VA，完整保留主体、场景与音色参考）。"
            ),
            warning=warning,
            last_frame_asset_id=None if pins_tail else (last_frame_asset_id if last_frame_bound else None),
            holds_tail_latent=True,
            blocked_code="TAIL_FRAME_ANCHOR_UNSUPPORTED_WITH_LATENT_HOLD" if pins_tail else None,
            blocked_message=(
                "本镜与上一镜接拍，由钉住续写（Ref2VA）执行，不能再把本镜尾帧锚定到后一镜首帧。"
                "请把「尾帧」改为 off 或 auto，或把本镜与上一镜的关系改为硬切。"
                if pins_tail
                else None
            ),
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
    "HELD_TAIL_MODES",
    "KEYFRAME_GENERATION_MODES",
    "MODE_POLICY_ID",
    "MODE_POLICY_MESSAGE",
    "ModePolicyError",
    "ModeResolution",
    "REQUIRED_GENERATION_MODE",
    "allows",
    "is_keyframe_mode",
    "require_project_mode",
    "resolve_shot_generation_mode",
]
