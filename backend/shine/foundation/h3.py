"""Unified Public H3 Ref2VA production foundation shared across pipelines.

This facade owns the single authoritative Ref2VA graph compilation, reference
slot policy, ComfyUI execution, ``/history`` & ``/queue`` reconciliation, frame
continuity extraction, and deterministic technical QC wrapper.
"""

from __future__ import annotations

import hashlib
import logging
import math
import shutil
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypedDict

from shine.comfy.client import (
    ComfyError,
    ComfyPromptRejected,
    ComfySubmissionUncertain,
    ComfyUIClient,
    ComfyUnavailable,
    ComfyWorkflowError,
)
from shine.comfy.graph_compiler import (
    ACCELERATORS,
    AUDIO_REFERENCE_LIMIT,
    FL2VA_ACCELERATORS,
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    IMAGE_REFERENCE_LIMIT,
    INT8_VARIANT_ID,
    LMS_SECOND_PASS_RECIPE,
    MAX_STYLE_LORAS,
    STANDARD_SECOND_PASS_RECIPE,
    TAIL_LATENT_PREFIX,
    TOTAL_REFERENCE_LIMIT,
    VIDEO_REFERENCE_LIMIT,
    CompiledWorkflow,
    ContextWindowSpec,
    GraphCompileError,
    MotionLoraSpec,
    SecondPassSpec,
    StyleLoraSpec,
    compile_fl2va_workflow,
    compile_ref2va_workflow,
    is_low_vram_guard_variant,
    low_vram_attention_form_of_graph,
    ref2va_accelerator_ids,
    resolve_frozen_graph_execution_form,
    resolve_frozen_graph_form,
    validate_style_lora_trigger_word,
)
from shine.comfy.latent_tail import (
    TAIL_LATENT_CONTENT_TYPE,
    TAIL_LATENT_FRAMES,
    fetch_tail_latent,
    hold_render_frames,
    safe_name,
    tail_latent_upload_name,
    upload_reference,
    upload_tail_latent,
)
from shine.comfy.provider import (
    PreparedSubmission,
    find_output,
    prepare_workflow_submission,
    reconcile_submission,
    submit_prepared_prompt,
)
from shine.comfy.vram_guard import (
    DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD,
    H3TokenEstimate,
    LowVramAttentionDecision,
    align_h3_frame_count,
    comfy_history_error_code,
    decide_low_vram_attention,
    estimate_h3_attention_tokens,
    extract_comfy_history_error,
    format_comfy_history_error,
    is_cuda_oom_error,
    low_vram_threshold_from_env,
    nominal_frame_count,
)
from shine.comfy.workflow import apply_parameters, graph_hash
from shine.comfyops.loras import (
    StyleLoraError,
    apply_motion_lora_triggers,
    apply_style_lora_triggers,
    evaluate_style_lora_selection,
    extract_comfy_lora_names,
    has_specialized_motion_lora_intent,
    project_h3_motion_loras,
    resolve_h3_motion_loras,
    validate_motion_lora_preset,
    verify_frozen_motion_loras,
)
from shine.foundation.h3_audio import (
    canonical_h3_language,
    enforce_h3_render_audio_contract,
    ensure_h3_execution_prompt_contract,
    extract_comfy_prompt_texts,
    has_authorized_h3_speech,
    sanitize_h3_dialogue_text,
)
from shine.foundation.h3_references import (
    MAX_REFERENCE_DURATION_S,
    MIN_REFERENCE_DURATION_S,
    ReferenceDurationError,
    validate_reference_media_durations,
)
from shine.h3.mode_policy import (
    ALLOWED_GENERATION_MODES,
    ModePolicyError,
    ModeResolution,
    is_keyframe_mode,
    require_project_mode,
    resolve_shot_generation_mode,
)
from shine.h3.mode_policy import allows as allows_generation_mode
from shine.quality.technical import TechnicalExpectations, TechnicalQC
from shine.strategy import (  # the contract both lines reach via this facade
    GenerationStrategy,
    SecondPassConfig,
    ShotStrategyProjection,
    StyleLoraConfig,
    UpscaleConfig,
    project_strategy_for_shot_mode,
    render_backend_blockers,
    render_backends_options,
)

MAX_IMAGE_SLOTS = IMAGE_REFERENCE_LIMIT
MAX_AUDIO_SLOTS = AUDIO_REFERENCE_LIMIT
MAX_VIDEO_SLOTS = VIDEO_REFERENCE_LIMIT
MAX_TOTAL_SLOTS = TOTAL_REFERENCE_LIMIT

# Compatibility names for the final H3 reference contract, not source voice assets.
DEFAULT_AUDIO_DURATION_MIN_S = MIN_REFERENCE_DURATION_S
DEFAULT_AUDIO_DURATION_MAX_S = MAX_REFERENCE_DURATION_S

_logger = logging.getLogger(__name__)
_ACTIVE_UNET_FAMILY_LOCK = threading.Lock()
_ACTIVE_UNET_FAMILY_BY_ENDPOINT: dict[str, str] = {}


def unet_family_for_mode(generation_mode: str | None) -> Literal["ref2va", "fl2va"]:
    """Map an H3 generation mode to its resident UNet family (~19.5 GB each)."""
    return "fl2va" if is_keyframe_mode(generation_mode) else "ref2va"


def _client_endpoint_key(client: Any) -> str:
    raw = getattr(client, "base_url", None)
    if raw:
        return str(raw).strip().rstrip("/").lower()
    return f"obj:{id(client)}"


def active_renderer_unet_family(client: Any) -> str | None:
    key = _client_endpoint_key(client)
    with _ACTIVE_UNET_FAMILY_LOCK:
        return _ACTIVE_UNET_FAMILY_BY_ENDPOINT.get(key)


def record_renderer_unet_family(client: Any, generation_mode: str | None) -> str:
    family = unet_family_for_mode(generation_mode)
    key = _client_endpoint_key(client)
    with _ACTIVE_UNET_FAMILY_LOCK:
        _ACTIVE_UNET_FAMILY_BY_ENDPOINT[key] = family
    return family


def reset_renderer_unet_family(client_or_url: Any = None) -> None:
    """Clear tracked UNet family (e.g. when a managed ComfyUI renderer is released)."""
    with _ACTIVE_UNET_FAMILY_LOCK:
        if client_or_url is None:
            _ACTIVE_UNET_FAMILY_BY_ENDPOINT.clear()
        elif isinstance(client_or_url, str):
            _ACTIVE_UNET_FAMILY_BY_ENDPOINT.pop(client_or_url.strip().rstrip("/").lower(), None)
        else:
            _ACTIVE_UNET_FAMILY_BY_ENDPOINT.pop(_client_endpoint_key(client_or_url), None)


def prepare_renderer_unet_family(client: Any, generation_mode: str | None) -> bool:
    """Proactively unload the previous UNet before switching between Ref2VA and FL2VA.

    Ref2VA and FL2VA each weigh ~19.5 GB in INT8 ConvRot. On a 16 GB GPU,
    alternating them without unloading risks VRAM fragmentation OOM.  This
    in-memory guard (zero DB tables) calls ``client.free_models()`` once
    whenever the target UNet family differs from the last submitted family on
    the same ComfyUI endpoint.
    """
    target = unet_family_for_mode(generation_mode)
    key = _client_endpoint_key(client)
    with _ACTIVE_UNET_FAMILY_LOCK:
        previous = _ACTIVE_UNET_FAMILY_BY_ENDPOINT.get(key)
    if previous is None or previous == target:
        return False
    free_fn = getattr(client, "free_models", None)
    if not callable(free_fn):
        return False
    _logger.info(
        "Cross-mode H3 UNet switch (%s -> %s) on %s: releasing previous UNet VRAM before submit.",
        previous,
        target,
        key,
    )
    try:
        free_fn()
    except Exception as exc:  # noqa: BLE001 - best-effort pre-switch release; never silently downgrade mode
        _logger.warning("Cross-mode free_models failed on %s (%s -> %s): %s", key, previous, target, exc)
        return False
    with _ACTIVE_UNET_FAMILY_LOCK:
        _ACTIVE_UNET_FAMILY_BY_ENDPOINT.pop(key, None)
    return True


class H3ExecutionError(RuntimeError):
    """Domain error raised by the unified H3 foundation executor."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class H3ReferenceInput:
    family: str  # "image" | "audio" | "video" | "latent"
    path: Path
    filename: str
    content_type: str
    sha256: str
    role_label: str = ""
    duration_s: float | None = None
    #: Only for video references the operator explicitly kept the original sound
    #: for; every other video's embedded audio is never handed to H3.
    soundtrack: bool = False


@dataclass(frozen=True)
class H3ExecutionRequest:
    prompt_text: str
    prompt_sha256: str
    duration_s: float
    width: int
    height: int
    seed: int
    references: list[H3ReferenceInput] = field(default_factory=list)
    variant_id: str = "h3-ref2va-int8-convrot"
    accelerator_id: str = "pdd8"
    second_pass: SecondPassSpec | None = None
    extra_data: dict[str, Any] | None = None
    idempotency_key: str = ""
    recipe_sha256: str | None = None
    dialogue: list[dict[str, Any]] = field(default_factory=list)
    reference_manifest: list[dict[str, Any]] = field(default_factory=list)
    normalize_audio_prompt: bool = False
    project_language: str = "Chinese"
    ffmpeg_path: str = "ffmpeg"
    low_vram_attention_token_threshold: int = DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD
    force_low_vram_attention: bool | None = None
    retry_on_oom_with_low_vram: bool = True
    first_frame_guide_slot: int | None = None
    style_loras: tuple[StyleLoraSpec, ...] = ()
    motion_loras: tuple[MotionLoraSpec, ...] = ()
    generation_mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"] = "Ref2VA"
    last_frame_reference: H3ReferenceInput | None = None
    #: The previous shot's own final latent rows, kept as they were sampled.  The take puts them
    #: at the head of its timeline and samples only what follows them, so the join adds no
    #: generation to the chain.  ``duration_s`` already includes the held head.
    hold_latent: H3ReferenceInput | None = None
    #: The take writes its own final latent rows for whatever continues from it.
    tail_latent: bool = False
    tela_runtime: dict[str, Any] | None = None
    frozen_graph_sha256: str | None = None


@dataclass(frozen=True)
class H3ExecutionReceipt:
    status: str  # "completed" | "failed" | "timeout"
    prompt_id: str | None
    prompt_graph_sha256: str
    output_filename: str | None = None
    output_bytes: bytes | None = None
    output_sha256: str | None = None
    model_identity: dict[str, Any] | None = None
    error_code: str | None = None
    error: str | None = None
    error_details: dict[str, Any] | None = None
    low_vram_attention_used: bool | None = None
    oom_fallback_triggered: bool = False
    #: The take's own final latent rows as the renderer saved them (``None`` when none usable).
    tail_latent_bytes: bytes | None = None
    tail_latent_sha256: str | None = None


def verified_variants_catalog() -> list[dict[str, Any]]:
    """Return production variants with an audited dynamic graph recipe."""
    from shine.strategy import model_variant_options

    return [
        {
            "variant_id": row["variant_id"],
            "label": row["label"],
            "verified": True,
            "lora_supported": bool(row.get("lora_supported", False)),
            "accelerators": list(ref2va_accelerator_ids(row["variant_id"])),
        }
        for row in model_variant_options()
        if row["verified"]
    ]


def fl2va_machine_readiness_for_platform(
    platform_db,
    settings=None,
    *,
    accelerator_id: str | None = None,
) -> dict[str, Any]:
    """Read-only facade over the single FL2VA readiness verdict for isolated pipelines."""
    from shine.comfyops.setup_summary import fl2va_machine_readiness

    if platform_db is None:
        return {
            "available": False,
            "status": "UNVERIFIED",
            "downloaded_bytes": 0,
            "accelerators": {},
            "missing_nodes": [],
            "missing_weights": [],
            "blockers": [],
        }
    return fl2va_machine_readiness(platform_db, settings, accelerator_id=accelerator_id)


class ReferenceCounts(TypedDict):
    image_count: int
    audio_count: int
    video_count: int


def render_reference_counts(manifest: Iterable) -> ReferenceCounts:
    """H3 numbers subject and still-image references in one shared sequence."""
    counts = Counter(item.use_as.value for item in manifest)
    return {
        "image_count": counts["subject"] + counts["picture"],
        "audio_count": counts["audio"],
        "video_count": counts["video"],
    }


def request_tail_inputs(*, tail_latent: bool, hold_latent: bool, duration_s: float) -> dict[str, Any]:
    """The latent-tail arguments the graph of one request is compiled with.

    Keeping a tail and holding one are two separate things: a take writes its own final rows only
    when a later shot continues from it, and a take holds rows only when it continues from an
    earlier one.  A take that holds but is continued by nobody saves nothing, so it renders the
    graph without the save nodes.  The frame count is derived from the request's own length here
    and nowhere else, so the request builder, the Worker and the form resolvers compile one and
    the same graph.  A request that neither keeps nor holds compiles its original graph.
    """
    if not tail_latent and not hold_latent:
        return {}
    return {
        "tail_latent": bool(tail_latent),
        "hold_latent_frames": TAIL_LATENT_FRAMES if hold_latent else None,
        "render_frames": align_h3_frame_count(duration_s),
    }


def continuity_first_frame_guide_slot(manifest: Iterable, continuity_mode: str | None) -> int | None:
    """Return the 1-based image slot to wire into ``MiniMaxH3AddGuide(frame_idx=0)``.

    Only active for ``last_frame`` shots carrying a real continuity frame;
    returns ``None`` for ``cut`` or non-frame continuity modes.
    """
    if str(continuity_mode or "").strip().lower() != "last_frame":
        return None
    image_slot = 0
    for item in manifest or ():
        if isinstance(item, dict):
            raw_use = item.get("use_as")
            role = item.get("role") or item.get("role_label")
        else:
            raw_use = getattr(item, "use_as", None)
            role = getattr(item, "role", None) or getattr(item, "role_label", None)
        use_as = str(getattr(raw_use, "value", raw_use) or "").lower()
        if use_as in {"subject", "picture", "image"}:
            image_slot += 1
            if role in {"continuity_derivative", "last_frame_continuity"}:
                return image_slot
    return None


def manifest_bound_pictures(manifest: Iterable) -> list[tuple[int, Any, Any]]:
    """The shot's real bound pictures as ``(1-based image slot, manifest item, opening placement)``.

    Subject + picture in manifest order — the order of ``reference_image_k`` and the ``LoadImage``
    nodes — with continuity derivatives (media the Worker derives) left out. This is the one place
    that counts image slots; the guide resolver and the storyboard table both read it.
    """
    out: list[tuple[int, Any, Any]] = []
    slot = 0
    for item in manifest or ():
        raw_use = item.get("use_as") if isinstance(item, dict) else getattr(item, "use_as", None)
        use_as = str(getattr(raw_use, "value", raw_use) or "").lower()
        if use_as in {"subject", "picture", "image"}:
            slot += 1
            role = item.get("role") if isinstance(item, dict) else getattr(item, "role", None)
            if role == "continuity_derivative":
                continue
            placement = (
                item.get("opening_placement") if isinstance(item, dict)
                else getattr(item, "opening_placement", None)
            )
            out.append((slot, item, getattr(placement, "value", placement)))
    return out


def _manifest_image_items(manifest: Iterable) -> list[tuple[int, dict[str, Any]]]:
    """1-based real image slots (subject + picture in manifest order) with raw item metadata."""
    return [
        (
            slot,
            {
                "opening_placement": placement,
                "asset_id": (
                    item.get("asset_id") if isinstance(item, dict) else getattr(item, "asset_id", None)
                ),
            },
        )
        for slot, item, placement in manifest_bound_pictures(manifest)
    ]


def resolve_ref2va_first_frame_guide_slot(
    manifest: Iterable,
    continuity_mode: str | None = None,
    *,
    generation_mode: str = "Ref2VA",
    holds_tail: bool = False,
) -> int | None:
    """Single pure slot resolver for Ref2VA ``MiniMaxH3AddGuide(frame_idx=0)`` and Mie ``frame_pin``.

    Explicit ``opening_placement == "guide_frame_0"`` on a real bound image takes precedence
    (1-based position across subject+picture, the same order as ``reference_image_k`` and
    ``LoadImage`` nodes). Otherwise falls back to legacy ``continuity_first_frame_guide_slot``
    so historical manifests replay byte-identical graphs. Never active for FL2VA-family modes
    or while holding a previous tail latent.
    """
    if str(generation_mode or "Ref2VA") != "Ref2VA" or holds_tail:
        return None
    items = list(manifest or ())
    explicit = [slot for slot, meta in _manifest_image_items(items) if meta["opening_placement"] == "guide_frame_0"]
    if explicit:
        # Two pictures asking for the same frame is a named conflict (see the blockers below),
        # never a silent pick of whichever comes first.
        return int(explicit[0]) if len(explicit) == 1 else None
    return continuity_first_frame_guide_slot(items, continuity_mode)


def requested_guide_asset_ids(shot_spec: Any) -> list[str]:
    """Asset ids the person explicitly named as the frame-0 guide (``opening_placements``).

    Shared by the storyboard table, the request and package readiness so a guide whose picture
    went missing is answered the same way everywhere it is asked about.
    """
    placements = (
        getattr(shot_spec, "opening_placements", None)
        if not isinstance(shot_spec, Mapping)
        else shot_spec.get("opening_placements")
    ) if shot_spec is not None else None
    if not isinstance(placements, Mapping):
        return []
    return sorted(str(asset_id) for asset_id, place in placements.items() if place == "guide_frame_0")


def ref2va_guide_slot_blockers(
    manifest: Iterable,
    *,
    generation_mode: str = "Ref2VA",
    holds_tail: bool = False,
    accelerator_id: str | None = None,
    requested_guide_asset_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Named conflict items when explicit ``guide_frame_0`` intents cannot be honoured as chosen.

    Only fires when the user explicitly requested ``guide_frame_0``; ordinary reference usage
    never produces a blocker. Never silently drops the image, changes engine or switches model.
    """
    items = _manifest_image_items(manifest)
    explicit = [
        (slot, meta["asset_id"])
        for slot, meta in items
        if meta["opening_placement"] == "guide_frame_0"
    ]
    blockers: list[dict[str, Any]] = []
    requested = {str(asset_id) for asset_id in (requested_guide_asset_ids or ()) if asset_id}
    if requested and generation_mode == "Ref2VA":
        present = {str(meta["asset_id"]) for _slot, meta in items if meta["asset_id"] is not None}
        unbound = sorted(asset_id for asset_id in requested if asset_id not in present)
        if unbound:
            # The guide the person chose is no longer among this shot's pictures. Rendering on
            # without it would hand back an unguided take with no word about the dropped intent.
            blockers.append(
                {
                    "code": "OPENING_GUIDE_ASSET_UNBOUND",
                    "message": (
                        "指定为第 0 帧引导的图片已不在本镜的绑定图片里："
                        "请重新采纳这张图，或把它的用途改回普通参考。"
                    ),
                    "asset_ids": unbound,
                    "options": ["rebind_guide", "use_reference"],
                }
            )
    if not explicit:
        return blockers
    if holds_tail:
        blockers.append(
            {
                "code": "GUIDE_CONFLICTS_WITH_TAIL_HOLD",
                "message": "第 0 帧引导与钉住续写互斥：请将本镜边界改为独立起拍，或将该图改回普通参考。",
                "slots": [s for s, _ in explicit],
                "options": ["independent", "use_reference"],
            }
        )
    if generation_mode != "Ref2VA":
        blockers.append(
            {
                "code": "GUIDE_REQUIRES_REF2VA",
                "message": (
                    f"第 0 帧图片引导只在 Ref2VA 参考协议内生效（当前模式 {generation_mode}）；"
                    "首尾帧模式请使用原生首尾帧绑定，勿混用。"
                ),
                "slots": [s for s, _ in explicit],
                "options": ["switch_mode_ref2va", "use_native_keyframe"],
            }
        )
    if len(explicit) > 1:
        blockers.append(
            {
                "code": "OPENING_GUIDE_MULTIPLE_CANDIDATES",
                "message": (
                    "多张图片同时指定第 0 帧引导"
                    f"（图位 {', '.join(str(s) for s, _ in explicit)}），请只保留一张。"
                ),
                "slots": [s for s, _ in explicit],
                "options": ["keep_one_guide"],
            }
        )
    if str(accelerator_id or "") == "pika6":
        blockers.append(
            {
                "code": "PIKA_REF2VA_UNSUPPORTED",
                "message": (
                    "Pika 6步只开放普通图片参考及钉住续写，不支持额外指定图片首帧；"
                    "请改用普通参考或选择 PDD8 / native20。"
                ),
                "slots": [s for s, _ in explicit],
                "options": ["use_reference", "switch_accelerator_pdd8", "switch_accelerator_native20"],
            }
        )
    return blockers


def compile_h3_ref2va_graph(
    *,
    image_count: int,
    audio_count: int = 0,
    video_count: int = 0,
    video_soundtracks: Sequence[int] = (),
    first_frame_guide_slot: int | None = None,
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    low_vram_decision: LowVramAttentionDecision | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    _legacy_realism_lora: bool = False,
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
    context_window: ContextWindowSpec | None = None,
) -> CompiledWorkflow:
    """Compile the single Ref2VA definition for the frozen reference layout.

    ``tail_latent`` / ``hold_latent_frames`` are the latent-hold continuity a frozen request
    names; a request frozen before it existed names neither and compiles its original graph.
    """
    try:
        return compile_ref2va_workflow(
            variant_id=variant_id,
            accelerator_id=accelerator_id,
            second_pass=second_pass,
            image_count=image_count,
            audio_count=audio_count,
            video_count=video_count,
            video_soundtracks=video_soundtracks,
            first_frame_guide_slot=first_frame_guide_slot,
            object_info=object_info,
            low_vram_attention=low_vram_attention,
            low_vram_decision=low_vram_decision,
            style_loras=style_loras,
            motion_loras=motion_loras,
            _legacy_realism_lora=_legacy_realism_lora,
            tail_latent=tail_latent,
            hold_latent_frames=hold_latent_frames,
            render_frames=render_frames,
            context_window=context_window,
        )
    except GraphCompileError as exc:
        if exc.code == "REF2VA_IMAGE_REFERENCE_REQUIRED":
            raise H3ExecutionError(
                "PROJECT_REQUIRES_REF2VA",
                "Ref2VA 生产要求每个镜头至少绑定 1 张有效图片参考或 1 段有效视频参考。",
                {"image_count": image_count, "video_count": video_count},
            ) from exc
        raise


def compile_h3_fl2va_graph(
    *,
    generation_mode: str = "I2VA",
    variant_id: str = FL2VA_VARIANT_ID,
    accelerator_id: str = FL2VA_DEFAULT_ACCELERATOR_ID,
    second_pass: SecondPassSpec | None = None,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    low_vram_decision: LowVramAttentionDecision | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
) -> CompiledWorkflow:
    """Compile the single I2VA / FL2VA definition for the frozen shot need."""
    return compile_fl2va_workflow(
        generation_mode=generation_mode,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        second_pass=second_pass,
        object_info=object_info,
        low_vram_attention=low_vram_attention,
        low_vram_decision=low_vram_decision,
        style_loras=style_loras,
        motion_loras=motion_loras,
    )


def compile_h3_graph(
    *,
    generation_mode: str = "Ref2VA",
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    video_soundtracks: Sequence[int] = (),
    first_frame_guide_slot: int | None = None,
    variant_id: str | None = None,
    accelerator_id: str | None = None,
    second_pass: SecondPassSpec | None = None,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    low_vram_decision: LowVramAttentionDecision | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    _legacy_realism_lora: bool = False,
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
    context_window: ContextWindowSpec | None = None,
) -> CompiledWorkflow:
    """Single mode-aware graph compilation facade for both Ref2VA and I2VA/FL2VA."""
    mode = str(generation_mode or "Ref2VA").strip()
    if mode in {"I2VA", "FL2VA", "L2VA"}:
        return compile_h3_fl2va_graph(
            generation_mode=mode,
            variant_id=variant_id or FL2VA_VARIANT_ID,
            accelerator_id=accelerator_id or FL2VA_DEFAULT_ACCELERATOR_ID,
            second_pass=second_pass,
            object_info=object_info,
            low_vram_attention=low_vram_attention,
            low_vram_decision=low_vram_decision,
            style_loras=style_loras,
            motion_loras=motion_loras,
        )
    return compile_h3_ref2va_graph(
        image_count=image_count,
        audio_count=audio_count,
        video_count=video_count,
        video_soundtracks=video_soundtracks,
        first_frame_guide_slot=first_frame_guide_slot,
        variant_id=variant_id or INT8_VARIANT_ID,
        accelerator_id=accelerator_id or "pdd8",
        second_pass=second_pass,
        object_info=object_info,
        low_vram_attention=low_vram_attention,
        low_vram_decision=low_vram_decision,
        style_loras=style_loras,
        motion_loras=motion_loras,
        _legacy_realism_lora=_legacy_realism_lora,
        tail_latent=tail_latent,
        hold_latent_frames=hold_latent_frames,
        render_frames=render_frames,
        context_window=context_window,
    )


def extract_video_output(history_record: dict[str, Any]) -> tuple[str, str, str]:
    """Extract ``(filename, subfolder, file_type)`` from a ComfyUI history record."""
    output = find_output(history_record, ("videos", "gifs", "images"))
    if output is None:
        raise H3ExecutionError("COMFY_VIDEO_OUTPUT_MISSING", "ComfyUI 已完成执行但未返回视频输出。")
    return str(output["filename"]), str(output.get("subfolder") or ""), str(output.get("type") or "output")


def same_scene_cut_window(
    duration_s: float,
    role_slot: str = "scene_anchor",
    *,
    start_s: float | None = None,
    end_s: float | None = None,
) -> tuple[float, float]:
    """Compute and validate the bounded H3 video-reference window for ``same_scene_cut``.

    Single window adjudicator shared by ``media.continuity`` and ``manual4.worker``:
    - ``scene_anchor``: full clip when ``2.0 <= duration_s <= 5.0``, else ``[0.5, 4.5]`` (4.0s).
    - ``prev_tail``: minimal 2.0s H3 video window at the end of the preceding shot
      (full clip when ``2.0 <= duration_s <= 2.0``, else final 2.0s) to keep DiT
      video-reference token weight light while preserving latest posture & held props.
    H3 video references must strictly stay within ``[2.0, 15.0]`` seconds.
    """
    slot = (role_slot or "scene_anchor").strip().lower()
    if slot not in {"scene_anchor", "prev_tail"}:
        raise ValueError("CONTINUITY_ROLE_SLOT_UNSUPPORTED")
    if not math.isfinite(duration_s) or duration_s < 2.0:
        raise ValueError("CONTINUITY_REFERENCE_WINDOW_INVALID")
    if start_s is not None or end_s is not None:
        end = float(duration_s) if end_s is None else float(end_s)
        start = max(0.0, end - 15.0) if start_s is None else float(start_s)
    elif slot == "scene_anchor":
        if duration_s <= 5.0:
            start, end = 0.0, round(float(duration_s), 3)
        else:
            start, end = 0.5, min(round(float(duration_s), 3), 4.5)
    else:
        if duration_s <= 2.0:
            start, end = 0.0, round(float(duration_s), 3)
        else:
            end = round(float(duration_s), 3)
            start = round(max(0.0, end - 2.0), 3)
    if (
        not math.isfinite(start)
        or not math.isfinite(end)
        or start < 0.0
        or end > float(duration_s) + 0.001
        or not 2.0 <= (end - start) <= 15.0
    ):
        raise ValueError("CONTINUITY_REFERENCE_WINDOW_INVALID")
    return start, end


def same_scene_cut_anchor_timestamp(duration_s: float, *, timestamp_s: float | None = None) -> float:
    """Return the settled mid-clip timestamp (seconds) for extracting a still ``scene_anchor`` PNG."""
    if not math.isfinite(duration_s) or duration_s <= 0.0:
        raise ValueError("CONTINUITY_REFERENCE_WINDOW_INVALID")
    if timestamp_s is not None:
        t = float(timestamp_s)
        if not math.isfinite(t) or t < 0.0 or t > float(duration_s) + 0.001:
            raise ValueError("CONTINUITY_REFERENCE_WINDOW_INVALID")
        return round(min(t, max(0.0, float(duration_s) - 0.05)), 3)
    if duration_s <= 1.0:
        return round(float(duration_s) * 0.5, 3)
    return round(min(max(float(duration_s) * 0.5, 0.5), float(duration_s) - 0.5), 3)


def extract_continuity_still_frame(
    video_path: Path,
    out_png_path: Path,
    *,
    timestamp_s: float | None = None,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> tuple[Path, float]:
    """Extract a single crisp PNG keyframe from ``video_path`` for ``same_scene_cut`` ``scene_anchor``.

    Using a single still ``<Picture N>`` (``latent_t = 1``) instead of a 4.0s ``<Video 1>``
    eliminates H3 DiT shot-type collapse on drastic camera angle / scale cuts while preserving
    the live rendered set landmarks, practical lighting, color grade, and wardrobe.
    """
    from shine.media.probe import probe_file

    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg or not shutil.which(ffprobe_path):
        raise ValueError("CONTINUITY_MEDIA_TOOLS_UNAVAILABLE")
    info = probe_file(video_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    if info.tool != "ffprobe" or not info.duration_s or not math.isfinite(info.duration_s):
        raise ValueError("CONTINUITY_SOURCE_PROBE_FAILED")
    if not info.has_video:
        raise ValueError("CONTINUITY_SOURCE_VIDEO_MISSING")
    sample_t = same_scene_cut_anchor_timestamp(info.duration_s, timestamp_s=timestamp_s)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        str(sample_t),
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        str(out_png_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("CONTINUITY_EXTRACTION_FAILED") from exc
    if proc.returncode != 0 or not out_png_path.is_file() or out_png_path.stat().st_size == 0:
        raise ValueError("CONTINUITY_EXTRACTION_FAILED")
    return out_png_path, sample_t


def extract_continuity_video_segment(
    video_path: Path,
    out_mp4_path: Path,
    *,
    role_slot: str = "scene_anchor",
    start_s: float | None = None,
    end_s: float | None = None,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> tuple[Path, float, float, float]:
    """Extract a silent H.264/yuv420p continuity MP4 segment for ``same_scene_cut``."""
    from shine.media.probe import probe_file

    executable = shutil.which(ffmpeg_path)
    if not executable or not shutil.which(ffprobe_path):
        raise H3ExecutionError("FFMPEG_MISSING", "未检测到 FFmpeg/FFprobe，无法提取同场景视觉记忆片段。")
    info = probe_file(video_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    if info.tool != "ffprobe" or not info.duration_s or not math.isfinite(info.duration_s) or not info.has_video:
        raise H3ExecutionError("CONTINUITY_SOURCE_PROBE_FAILED", "无法解析同场景参考视频时长或视频轨。")
    try:
        start, end = same_scene_cut_window(
            info.duration_s,
            role_slot=role_slot,
            start_s=start_s,
            end_s=end_s,
        )
    except ValueError as exc:
        raise H3ExecutionError(str(exc), "同场景参考视频时长不满足 H3 2–15 秒约束。") from exc
    out_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        str(start),
        "-i",
        str(video_path),
        "-t",
        str(end - start),
        "-map",
        "0:v:0",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(out_mp4_path),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
    if res.returncode != 0 or not out_mp4_path.is_file() or out_mp4_path.stat().st_size == 0:
        stderr = res.stderr.decode("utf-8", errors="replace").strip()
        raise H3ExecutionError("CONTINUITY_EXTRACTION_FAILED", f"提取同场景视觉记忆视频失败：{stderr[:200]}")
    return out_mp4_path, start, end, round(end - start, 3)


def extract_first_frame_png(video_path: Path, out_png_path: Path, *, ffmpeg_path: str = "ffmpeg") -> Path:
    """Extract the first PNG frame (frame 0) from a completed shot video using FFmpeg."""
    executable = shutil.which(ffmpeg_path)
    if not executable:
        raise H3ExecutionError("FFMPEG_MISSING", "未检测到 FFmpeg，无法提取后一镜首帧。")
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        executable,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-vframes",
        "1",
        str(out_png_path),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
    if res.returncode != 0 or not out_png_path.is_file() or out_png_path.stat().st_size == 0:
        stderr = res.stderr.decode("utf-8", errors="replace").strip()
        raise H3ExecutionError("CONTINUITY_FRAME_FAILED", f"提取后一镜首帧失败：{stderr[:200]}")
    return out_png_path


def extract_last_frame_png(video_path: Path, out_png_path: Path, *, ffmpeg_path: str = "ffmpeg") -> Path:
    """Extract the tail PNG frame from a completed shot video using FFmpeg."""
    executable = shutil.which(ffmpeg_path)
    if not executable:
        raise H3ExecutionError("FFMPEG_MISSING", "未检测到 FFmpeg，无法提取上一镜尾帧。")
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        executable,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-sseof",
        "-0.08",
        "-i",
        str(video_path),
        "-vframes",
        "1",
        str(out_png_path),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
    if res.returncode != 0 or not out_png_path.is_file() or out_png_path.stat().st_size == 0:
        stderr = res.stderr.decode("utf-8", errors="replace").strip()
        raise H3ExecutionError("CONTINUITY_FRAME_FAILED", f"提取上一镜尾帧失败：{stderr[:200]}")
    return out_png_path


def evaluate_h3_technical_qc(
    video_path: Path,
    *,
    duration_s: float,
    expect_audio: bool,
    duration_tolerance_s: float = 1.0,
    ffprobe_path: str = "ffprobe",
    ffmpeg_path: str = "ffmpeg",
    expected_width: int | None = None,
    expected_height: int | None = None,
    expected_frames: int | None = None,
) -> dict[str, Any]:
    """Single deterministic TechnicalQC entrypoint for H3 renders."""
    qc = TechnicalQC(ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    result = qc.check(
        video_path,
        expectations=TechnicalExpectations(
            duration_s=duration_s,
            duration_tolerance_s=duration_tolerance_s,
            expect_audio=expect_audio,
            require_decodable=True,
            expected_width=expected_width,
            expected_height=expected_height,
            expected_frames=expected_frames,
        ),
    )
    return result.model_dump(mode="json")


class ComfyH3Executor:
    """Prepare a frozen prompt with the shared Ref2VA graph and ComfyUI submitter."""

    def execute(
        self,
        client: ComfyUIClient,
        request: H3ExecutionRequest,
        *,
        on_before_submit: Callable[[str, dict[str, Any]], None] | None = None,
        on_submitted: Callable[[str], None] | None = None,
        object_info: dict[str, Any] | None = None,
        poll_timeout_s: float = 900.0,
        poll_interval_s: float = 0.25,
        should_cancel: Callable[[], bool] | None = None,
        on_heartbeat: Callable[[], None] | None = None,
    ) -> H3ExecutionReceipt:
        from shine.tela.mie_graph import MIE_TELA_PROTOCOL, compile_mie_ref2va_graph

        mie = (request.tela_runtime or {}).get("protocol") == MIE_TELA_PROTOCOL
        actual_prompt_sha = hashlib.sha256(request.prompt_text.encode()).hexdigest()
        if actual_prompt_sha != request.prompt_sha256:
            raise H3ExecutionError(
                "PROMPT_HASH_MISMATCH",
                "提交前校验发现提示词文本哈希与冻结快照不一致。",
                {"expected": request.prompt_sha256, "actual": actual_prompt_sha},
            )

        mode = str(request.generation_mode or "Ref2VA").strip()
        is_fl2va = mode in {"I2VA", "FL2VA", "L2VA"}
        images = [r for r in request.references if r.family == "image"]
        audios = [] if is_fl2va else [r for r in request.references if r.family == "audio"]
        videos = [] if is_fl2va else [r for r in request.references if r.family == "video"]
        video_soundtracks = tuple(idx for idx, ref in enumerate(videos) if ref.soundtrack)
        if is_fl2va:
            if mode == "L2VA":
                # A take that only has to end on a given picture: no first frame exists, and no
                # reference picture may stand in for one.
                if request.last_frame_reference is None:
                    raise H3ExecutionError("FL2VA_FRAME_SLOT_MISSING", "尾帧模式缺少尾帧参考图。")
                images = [request.last_frame_reference]
            else:
                if request.last_frame_reference is not None:
                    if not images:
                        raise H3ExecutionError(
                            "FL2VA_FRAME_SLOT_MISSING",
                            f"{mode} 缺少首帧参考图。",
                        )
                    images = [images[0], request.last_frame_reference]
                expected_images = 2 if mode == "FL2VA" else 1
                if len(images) < expected_images:
                    raise H3ExecutionError(
                        "FL2VA_FRAME_SLOT_MISSING",
                        f"{mode} 需要 {expected_images} 张关键帧图（首帧{'与尾帧' if mode == 'FL2VA' else ''}），"
                        f"当前仅提供 {len(images)} 张。",
                    )
                images = images[:expected_images]

        # Read and verify all reference bytes BEFORE touching ComfyUI or transactions.
        loaded_refs: list[tuple[H3ReferenceInput, bytes]] = []
        measured_durations: list[tuple[str, str, float | None]] = []
        for ref in [*images, *audios, *videos]:
            if not ref.path.is_file():
                raise H3ExecutionError("REFERENCE_FILE_MISSING", f"参考素材文件缺失：{ref.filename}")
            raw = ref.path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != ref.sha256:
                raise H3ExecutionError(
                    "REFERENCE_SHA_MISMATCH",
                    f"参考素材校验和变化，拒绝执行：{ref.filename}",
                )
            loaded_refs.append((ref, raw))
            if ref.family in {"audio", "video"}:
                duration = ref.duration_s
                if duration is None:
                    # Historical M4 manifests omitted the measured duration.
                    # Read it from the already hash-verified bytes, not live asset
                    # metadata; do not rewrite the frozen snapshot or original file.
                    from shine.media.probe import parse_bytes

                    duration = parse_bytes(raw, ref.content_type).duration_s
                measured_durations.append((ref.filename, ref.family, duration))
                if ref.family == "video" and ref.soundtrack:
                    measured_durations.append((f"{ref.filename} soundtrack", "audio", duration))
        try:
            validate_reference_media_durations(measured_durations)
        except ReferenceDurationError as exc:
            raise H3ExecutionError(exc.code, str(exc)) from exc

        if object_info is None:
            object_info = client.object_info()
        if request.style_loras:
            available_loras = extract_comfy_lora_names(object_info) or []
            missing_loras = [spec.lora_name for spec in request.style_loras if spec.lora_name not in available_loras]
            if missing_loras:
                raise H3ExecutionError(
                    "LORA_NOT_VISIBLE_IN_COMFYUI",
                    f"ComfyUI 当前未扫描到风格 LoRA：{', '.join(missing_loras)}",
                    {"missing_loras": missing_loras},
                )
        # Keep historical graph sizing when an old frozen manifest omitted the
        # duration. The measured bytes above validate transport, not a rewrite
        # of its frozen graph inputs. New manifests carry their probed duration.
        video_ref_durations = [v.duration_s for v in videos if v.duration_s is not None and v.duration_s > 0]
        avg_video_ref_duration = (
            sum(video_ref_durations) / len(video_ref_durations) if video_ref_durations else 3.0
        )
        decision = decide_low_vram_attention(
            width=request.width,
            height=request.height,
            duration_s=request.duration_s,
            image_count=len(images),
            audio_count=len(audios) + len(video_soundtracks),
            video_count=len(videos),
            guide_frame_count=(
                len(images) if is_fl2va else (1 if request.first_frame_guide_slot is not None else 0)
            ),
            threshold=request.low_vram_attention_token_threshold,
            force_low_vram_attention=request.force_low_vram_attention,
            video_ref_duration_s=avg_video_ref_duration,
        )
        # Latent-hold continuity (Ref2VA only): the take keeps the previous shot's own final
        # latent rows at the head of its timeline and samples only what follows.  Its duration
        # already includes that held head, and it writes its own tail for the shot that follows.
        holds_tail = request.hold_latent is not None
        if holds_tail and is_fl2va:
            raise H3ExecutionError(
                "LATENT_HOLD_REQUIRES_REF2VA",
                "钉住续写只支持 Ref2VA：I2VA / FL2VA 没有可保留的上一镜潜变量。",
            )
        tail_inputs = request_tail_inputs(
            tail_latent=bool(request.tail_latent), hold_latent=holds_tail,
            duration_s=request.duration_s,
        )
        if mie:
            if (
                mode != "Ref2VA" or request.variant_id != INT8_VARIANT_ID
                or request.accelerator_id != "native20" or request.second_pass is not None
                or request.style_loras or request.motion_loras or video_soundtracks
            ):
                raise H3ExecutionError(
                    "TELA_MIE_RECIPE_UNSUPPORTED",
                    "Mie-Tela 当前使用 Ref2VA INT8 原生 20 步，不支持二采、额外 LoRA 或视频内音轨参考。",
                )
            try:
                compiled = compile_mie_ref2va_graph(
                    request.tela_runtime or {}, image_count=len(images),
                    audio_count=len(audios), video_count=len(videos),
                    render_frames=align_h3_frame_count(request.duration_s), hold_tail=holds_tail,
                    save_tail=bool(request.tail_latent), frame_pin=request.first_frame_guide_slot,
                    object_info=object_info,
                )
            except ComfyWorkflowError as exc:
                raise H3ExecutionError(str(exc.details.get("code") or "TELA_MIE_GRAPH_INVALID"),
                                       str(exc), exc.details) from exc
        else:
            compiled = compile_h3_graph(
                generation_mode=mode,
                image_count=len(images),
                audio_count=len(audios),
                video_count=len(videos),
                video_soundtracks=video_soundtracks,
                first_frame_guide_slot=None if is_fl2va else request.first_frame_guide_slot,
                variant_id=request.variant_id,
                accelerator_id=request.accelerator_id,
                second_pass=request.second_pass,
                object_info=object_info,
                low_vram_attention=decision.enabled,
                low_vram_decision=decision,
                style_loras=request.style_loras,
                motion_loras=request.motion_loras,
                **tail_inputs,
            )
        if request.frozen_graph_sha256 and request.frozen_graph_sha256 != compiled.graph_sha256:
            raise H3ExecutionError(
                "WORKFLOW_IDENTITY_CHANGED", "实际逐镜执行图与冻结计划不一致。",
                {"expected": request.frozen_graph_sha256, "actual": compiled.graph_sha256},
            )
        if request.recipe_sha256 and compiled.recipe_sha256 != request.recipe_sha256:
            raise H3ExecutionError(
                "WORKFLOW_IDENTITY_CHANGED", "逐镜执行图与冻结请求的配方哈希不一致。",
                {"expected": request.recipe_sha256, "actual": compiled.recipe_sha256},
            )
        validation = compiled.validated_against or {}
        if validation["missing_nodes"] or validation["missing_inputs"]:
            raise H3ExecutionError(
                "H3_WORKFLOW_NODES_UNAVAILABLE",
                f"本机 ComfyUI 缺少 H3 执行节点或输入：{validation}",
                {"validation": validation},
            )

        uploaded_names: dict[str, str] = {}
        img_idx = 0
        aud_idx = 0
        vid_idx = 0
        for ref, raw in loaded_refs:
            transfer = compiled.media_transfers.get(ref.family)
            if not isinstance(transfer, dict):
                raise H3ExecutionError("PENDING_WORKFLOW_MAPPING", f"缺少 {ref.family} 上传适配器配置。")
            remote_name = upload_reference(
                client, transfer, filename=ref.filename, raw=raw, content_type=ref.content_type,
            )
            if ref.family == "image":
                img_idx += 1
                uploaded_names[f"reference_image_{img_idx}"] = remote_name
            elif ref.family == "audio":
                aud_idx += 1
                uploaded_names[f"reference_audio_{aud_idx}"] = remote_name
            elif ref.family == "video":
                vid_idx += 1
                uploaded_names[f"reference_video_{vid_idx}"] = remote_name

        if "tail_latent_prefix" in compiled.parameter_map:
            # Each take writes its tail under its own name, so nothing overwrites another take's.
            uploaded_names["tail_latent_prefix"] = (
                f"{TAIL_LATENT_PREFIX}/{safe_name(request.idempotency_key or request.prompt_sha256[:16])}"
            )
        if request.hold_latent is not None:
            latent = request.hold_latent
            if not latent.path.is_file():
                raise H3ExecutionError(
                    "REFERENCE_FILE_MISSING", f"钉住续写的上一镜尾段潜变量缺失：{latent.filename}",
                )
            raw = latent.path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != latent.sha256:
                raise H3ExecutionError(
                    "REFERENCE_SHA_MISMATCH", f"钉住续写的上一镜尾段潜变量校验和变化：{latent.filename}",
                )
            transfer = compiled.media_transfers.get("latent")
            if not isinstance(transfer, dict):
                raise H3ExecutionError("PENDING_WORKFLOW_MAPPING", "缺少钉住续写尾段潜变量的上传适配器配置。")
            uploaded_names["hold_latent"] = upload_tail_latent(
                client, filename=latent.filename or tail_latent_upload_name(request.idempotency_key), raw=raw,
            )

        effective_prompt = request.prompt_text
        if request.normalize_audio_prompt:
            ref_dicts = request.reference_manifest or [
                {
                    "use_as": "subject" if r.family == "image" else r.family,
                    "role_label": r.role_label,
                    "entity_name": r.role_label,
                }
                for r in request.references
            ]
            effective_prompt = ensure_h3_execution_prompt_contract(
                request.prompt_text,
                references=ref_dicts,
                dialogue=request.dialogue,
                project_language=request.project_language,
            )

        current_compiled = compiled
        current_decision = decision
        current_idempotency_key = request.idempotency_key
        fallback_triggered = False
        history_rec: dict[str, Any] | None = None
        final_graph_sha = ""
        prompt_id = ""

        while True:
            try:
                prepared = prepare_workflow_submission(
                    current_compiled,
                    prompt=effective_prompt,
                    duration_s=float(request.duration_s),
                    seed=int(request.seed),
                    width=int(request.width),
                    height=int(request.height),
                    references=uploaded_names,
                )
            except ComfyWorkflowError as exc:
                raise H3ExecutionError("WORKFLOW_PARAMETER_ERROR", str(exc), details=exc.details) from exc

            if should_cancel is not None and should_cancel():
                return H3ExecutionReceipt("cancelled", None, prepared.prompt_graph_sha256,
                                          model_identity=current_compiled.model_identity)
            if on_before_submit is not None:
                on_before_submit(prepared.prompt_graph_sha256, prepared.prompt)

            if not mie:
                prepare_renderer_unet_family(client, mode)
            final_graph_sha = prepared.prompt_graph_sha256
            try:
                submission = submit_prepared_prompt(
                    client,
                    prepared,
                    idempotency_key=current_idempotency_key,
                    prompt_sha256=request.prompt_sha256,
                    extra_data=request.extra_data,
                    **({"render_provider": "tela"} if mie else {}),
                )
                prompt_id = submission.prompt_id
                if not mie:
                    record_renderer_unet_family(client, mode)
            except ComfySubmissionUncertain:
                # The owned renderer is still alive. Recover its ACK before releasing it.
                if not current_idempotency_key:
                    raise
                recovered_id, _, _ = reconcile_submission(
                    client, prompt_id=None, prompt_graph_sha256=final_graph_sha,
                    idempotency_key=current_idempotency_key,
                )
                if recovered_id is None:
                    raise
                prompt_id = recovered_id

            if on_submitted is not None:
                try:
                    on_submitted(prompt_id)
                except Exception as exc:
                    raise ComfySubmissionUncertain("ComfyUI 已回执，但未能持久化 prompt_id；需要对账。") from exc

            deadline = time.monotonic() + max(1.0, poll_timeout_s)
            interval = max(0.05, poll_interval_s)
            retry_with_low_vram = False
            cancelled = False
            last_hb = time.monotonic()
            while True:
                if on_heartbeat is not None and time.monotonic() - last_hb >= 5.0:
                    on_heartbeat()
                    last_hb = time.monotonic()
                if not cancelled and should_cancel is not None and should_cancel():
                    # Each managed Mie host belongs exclusively to this lease. Interrupt it
                    # once; its outer owner must still prove process exit before giving up GPU.
                    client.interrupt()
                    cancelled = True
                matched_id, state, rec = reconcile_submission(
                    client,
                    prompt_id=prompt_id,
                )
                if cancelled and state in {"failed", "completed", "completed_without_output"}:
                    return H3ExecutionReceipt("cancelled", matched_id or prompt_id, final_graph_sha,
                                              model_identity=current_compiled.model_identity)
                if state == "failed":
                    error_info = extract_comfy_history_error(rec)
                    error_text = format_comfy_history_error(error_info, fallback="ComfyUI 执行失败。")
                    if (
                        not mie
                        and not fallback_triggered
                        and request.retry_on_oom_with_low_vram
                        and not current_decision.enabled
                        and is_cuda_oom_error(error_info, error_text)
                    ):
                        fallback_triggered = True
                        current_decision = decide_low_vram_attention(
                            width=request.width,
                            height=request.height,
                            duration_s=request.duration_s,
                            image_count=len(images),
                            audio_count=len(audios) + len(video_soundtracks),
                            video_count=len(videos),
                            guide_frame_count=1 if request.first_frame_guide_slot is not None else 0,
                            threshold=request.low_vram_attention_token_threshold,
                            force_low_vram_attention=True,
                            video_ref_duration_s=avg_video_ref_duration,
                        )
                        current_compiled = compile_h3_graph(
                            generation_mode=mode,
                            image_count=len(images),
                            audio_count=len(audios),
                            video_count=len(videos),
                            video_soundtracks=video_soundtracks,
                            first_frame_guide_slot=None if is_fl2va else request.first_frame_guide_slot,
                            variant_id=request.variant_id,
                            accelerator_id=request.accelerator_id,
                            second_pass=request.second_pass,
                            object_info=object_info,
                            low_vram_attention=True,
                            low_vram_decision=current_decision,
                            style_loras=request.style_loras,
                            motion_loras=request.motion_loras,
                            **tail_inputs,
                        )
                        fb_validation = current_compiled.validated_against or {}
                        if fb_validation["missing_nodes"] or fb_validation["missing_inputs"]:
                            raise H3ExecutionError(
                                "H3_WORKFLOW_NODES_UNAVAILABLE",
                                f"本机 ComfyUI 缺少 H3 LowVRAM 兜底节点或输入：{fb_validation}",
                                {"validation": fb_validation},
                            )
                        current_idempotency_key = (
                            f"{request.idempotency_key}:oom-lowvram" if request.idempotency_key else ""
                        )
                        retry_with_low_vram = True
                        break
                    return H3ExecutionReceipt(
                        status="failed",
                        prompt_id=matched_id or prompt_id,
                        prompt_graph_sha256=final_graph_sha,
                        model_identity=current_compiled.model_identity,
                        error_code=comfy_history_error_code(error_info),
                        error=error_text,
                        error_details=error_info,
                        low_vram_attention_used=None if mie else current_decision.enabled,
                        oom_fallback_triggered=fallback_triggered,
                    )
                if state == "completed" and rec is not None:
                    history_rec = rec
                    break
                if state == "completed_without_output":
                    return H3ExecutionReceipt(
                        status="failed",
                        prompt_id=matched_id or prompt_id,
                        prompt_graph_sha256=final_graph_sha,
                        model_identity=current_compiled.model_identity,
                        error_code="COMFY_VIDEO_OUTPUT_MISSING",
                        error="ComfyUI 完成执行但未产生任何视频输出。",
                        low_vram_attention_used=None if mie else current_decision.enabled,
                        oom_fallback_triggered=fallback_triggered,
                    )
                if time.monotonic() >= deadline:
                    return H3ExecutionReceipt(
                        status="cancelled" if cancelled else "timeout",
                        prompt_id=prompt_id,
                        prompt_graph_sha256=final_graph_sha,
                        model_identity=current_compiled.model_identity,
                        error_code="COMFY_TIMEOUT",
                        error="ComfyUI 视频生成超时。",
                        low_vram_attention_used=None if mie else current_decision.enabled,
                        oom_fallback_triggered=fallback_triggered,
                    )
                time.sleep(interval)

            if not retry_with_low_vram:
                break

        filename, subfolder, file_type = extract_video_output(history_rec)
        out_bytes = client.view(filename, subfolder=subfolder, file_type=file_type)
        out_bytes = enforce_h3_render_audio_contract(
            out_bytes,
            prompt_text=effective_prompt,
            dialogue=request.dialogue,
            references=request.reference_manifest or request.references,
            ffmpeg_path=request.ffmpeg_path,
        )
        out_sha = hashlib.sha256(out_bytes).hexdigest()
        # A take whose renderer saved no usable tail is still a valid take: it just cannot be
        # continued from, and the continuation refuses by name.  So the fetch is allowed to
        # answer nothing here.
        # A terminal hold consumes its predecessor but does not request a SaveLatent output.
        fetched_tail = fetch_tail_latent(client, history_rec) if tail_inputs.get("tail_latent") else None
        tail_bytes, tail_sha = fetched_tail if fetched_tail else (None, None)
        return H3ExecutionReceipt(
            status="completed",
            prompt_id=prompt_id,
            prompt_graph_sha256=final_graph_sha,
            output_filename=filename,
            output_bytes=out_bytes,
            output_sha256=out_sha,
            model_identity=current_compiled.model_identity,
            low_vram_attention_used=None if mie else current_decision.enabled,
            oom_fallback_triggered=fallback_triggered,
            tail_latent_bytes=tail_bytes,
            tail_latent_sha256=tail_sha,
        )


def run_relayvsr_x2_upscale(
    client: ComfyUIClient,
    source_bytes: bytes,
    *,
    work_dir: Path,
    idempotency_key: str,
    on_before_submit: Callable[[dict[str, Any]], None],
    on_submitted: Callable[[str], None],
    object_info: dict[str, Any] | None = None,
    quality_preset: str = "balanced",
    release_h3: bool = True,
    video_only: bool = False,
    detail_override: float | None = None,
    seed: int = 0,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
    poll_timeout_s: float = 1800.0,
    poll_interval_s: float = 2.0,
    on_heartbeat: Callable[[], None] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run RelayVSR X2 upscale sequentially on the active renderer after freeing H3 models."""
    import tempfile

    from shine.comfyops import relayvsr

    if not video_only:
        live_object_info = client.object_info() if object_info is None else object_info
        readiness = relayvsr.relayvsr_readiness(object_info=live_object_info)
        if not readiness.get("available"):
            blockers = readiness.get("blockers") or [{"code": "RELAYVSR_UNAVAILABLE"}]
            detail = str(blockers[0].get("detail") or blockers[0].get("code") or "RelayVSR 在本机 ComfyUI 不可用。")
            raise H3ExecutionError(
                str(blockers[0].get("code") or "RELAYVSR_UNAVAILABLE"), detail, {"blockers": blockers}
            )

    if release_h3:
        try:
            client.free_models()
        except ComfyError as exc:
            raise H3ExecutionError(
                "RELAY_MODEL_RELEASE_FAILED",
                f"切换 RelayVSR 前释放 H3 显存失败：{exc}",
            ) from exc

    preset = str(quality_preset or "balanced").strip().lower()
    detail = {"fast": 0.65, "balanced": 1.0, "quality": 1.25}.get(preset, 1.0)
    if detail_override is not None:
        detail = detail_override
    source_sha = hashlib.sha256(source_bytes).hexdigest()

    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        source_path = Path(tmp) / "source-h3.mp4"
        source_path.write_bytes(source_bytes)
        source_info = _probe_relay_source(source_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
        fps = float(source_info.fps or 24.0)
        upload_name = f"shine-m4-relay-{source_sha[:12]}.mp4"
        transfer = relayvsr.VIDEO_TRANSFER
        uploaded = client.upload_file(
            upload_name, source_bytes, upload_path=transfer["upload_path"], field_name=transfer["field_name"],
            subfolder=transfer["subfolder"], content_type="video/mp4", style=transfer["style"],
        )
        source_name = str((uploaded or {}).get("name") or upload_name)
        graph = relayvsr.build_relayvsr_x2_graph()
        prompt = apply_parameters(
            graph,
            dict(relayvsr.RELAYVSR_PARAMETER_MAP),
            {
                "source_video": source_name,
                "seed": int(seed),
                "fps": fps,
                "detail": detail,
            },
        )
        graph_sha = graph_hash(prompt)
        intent = relayvsr.stage_intent_digest(source_sha256=source_sha, detail=detail, fps=fps)
        evidence = {
            "enabled": True,
            "stage": "relayvsr_x2",
            "engine": "relayvsr",
            "variant": "x2",
            "quality_preset": preset,
            "detail": detail,
            "source_sha256": source_sha,
            "intent_sha256": intent,
            "prompt_graph_sha256": graph_sha,
            "idempotency_key": idempotency_key,
            "is_mock": False,
        }
        on_before_submit(evidence)
        try:
            prompt_id = submit_prepared_prompt(
                client, PreparedSubmission(prompt, graph_sha, graph_hash(graph), 1),
                idempotency_key=idempotency_key, prompt_sha256=intent,
                extra_data={"shine": {"intent_sha256": intent, "engine": "relayvsr", "variant": "x2"}},
            ).prompt_id
        except ComfySubmissionUncertain:
            prompt_id, _, _ = reconcile_submission(
                client, prompt_id=None, prompt_graph_sha256=graph_sha, idempotency_key=idempotency_key,
            )
            if prompt_id is None:
                raise
        if not prompt_id:
            raise ComfySubmissionUncertain("RelayVSR 未返回有效 prompt_id。")
        try:
            on_submitted(prompt_id)
        except Exception as exc:
            raise ComfySubmissionUncertain("RelayVSR 已回执，未能保存 prompt_id，请核对队列。") from exc

        deadline = time.monotonic() + max(1.0, poll_timeout_s)
        interval = max(0.05, poll_interval_s)
        while True:
            _matched_id, state, rec = reconcile_submission(
                client,
                prompt_id=prompt_id,
                prompt_graph_sha256=graph_sha,
            )
            if state == "failed":
                error_info = extract_comfy_history_error(rec)
                raise H3ExecutionError(
                    comfy_history_error_code(error_info),
                    format_comfy_history_error(error_info, fallback="RelayVSR 2X 超分执行失败。"),
                    {"error_info": error_info, "prompt_id": prompt_id},
                )
            if state == "completed" and rec is not None:
                return _collect_relay_output(
                    client, rec, source_path, source_info,
                    evidence={**evidence, "prompt_id": prompt_id},video_only=video_only,
                    ffmpeg_path=ffmpeg_path, ffprobe_path=ffprobe_path,
                )
            if state == "completed_without_output":
                raise H3ExecutionError("RELAY_OUTPUT_EMPTY", "RelayVSR 执行完成但未产出超分视频。")
            if on_heartbeat is not None:
                on_heartbeat()
            if time.monotonic() >= deadline:
                raise ComfySubmissionUncertain(f"RelayVSR 超分轮询超时（prompt_id={prompt_id}），请核对队列。")
            time.sleep(interval)


def _probe_relay_source(source_path: Path, *, ffmpeg_path: str, ffprobe_path: str):
    from shine.media.probe import probe_file

    info = probe_file(source_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    if not info.has_video or not info.width or not info.height:
        raise H3ExecutionError("RELAY_SOURCE_NOT_A_VIDEO", "H3 原始视频无法解析宽高信息，禁止超分。")
    return info


def _collect_relay_output(
    client, record, source_path, source_info, *, evidence, ffmpeg_path, ffprobe_path, video_only=False,
):
    from shine.comfyops import relayvsr
    from shine.media.probe import probe_file

    filename, subfolder, file_type = extract_video_output(record)
    rendered = client.view(filename, subfolder=subfolder, file_type=file_type)
    if not rendered:
        raise H3ExecutionError("RELAY_OUTPUT_EMPTY", "RelayVSR 下载超分视频字节为空。")
    if video_only:
        return rendered, evidence
    raw_path = source_path.with_name("relay-raw.mp4")
    raw_path.write_bytes(rendered)
    muxed_path = source_path.with_name("relay-muxed.mp4")
    mux_errors = relayvsr.mux_source_audio(raw_path, source_path, muxed_path, ffmpeg=ffmpeg_path)
    if mux_errors:
        raise H3ExecutionError("RELAY_AUDIO_MUX_FAILED", f"RelayVSR 音频合流失败：{'; '.join(mux_errors[:3])}")
    output_info = probe_file(muxed_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    violations = relayvsr.verify_upscale_contract(
        source_width=source_info.width,
        source_height=source_info.height,
        source_duration_s=source_info.duration_s or 0.0,
        source_fps=float(source_info.fps or 24.0),
        output_width=output_info.width or 0,
        output_height=output_info.height or 0,
        output_duration_s=output_info.duration_s or 0.0,
        output_fps=output_info.fps or 0.0,
    )
    if violations:
        raise H3ExecutionError(
            violations[0], f"RelayVSR 2X 输出合同校验未通过：{'; '.join(violations)}", {"violations": violations},
        )
    return muxed_path.read_bytes(), {
        **evidence,
        "source_duration_s":source_info.duration_s,
        "source_fps":source_info.fps,
        "source_width": source_info.width,
        "source_height": source_info.height,
        "output_width": output_info.width,
        "output_height": output_info.height,
    }


def recover_relayvsr_x2_output(
    client: ComfyUIClient, record: dict[str, Any], source_bytes: bytes, *,
    evidence: dict[str, Any], work_dir: Path, ffmpeg_path: str, ffprobe_path: str,
) -> tuple[bytes, dict[str, Any]]:
    """Collect a proven RelayVSR result from history without submitting work."""
    import tempfile

    if hashlib.sha256(source_bytes).hexdigest() != evidence.get("source_sha256"):
        raise H3ExecutionError("RELAY_SOURCE_HASH_MISMATCH", "H3 原始视频与超分提交记录的校验值不符。")
    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        source_path = Path(tmp) / "source-h3.mp4"
        source_path.write_bytes(source_bytes)
        source_info = _probe_relay_source(source_path, ffmpeg_path=ffmpeg_path, ffprobe_path=ffprobe_path)
        return _collect_relay_output(
            client, record, source_path, source_info,
            evidence=evidence, ffmpeg_path=ffmpeg_path, ffprobe_path=ffprobe_path,
        )


__all__ = [
    "verify_frozen_motion_loras",
    "validate_motion_lora_preset",
    "resolve_h3_motion_loras",
    "has_specialized_motion_lora_intent",
    "project_h3_motion_loras",
    "apply_motion_lora_triggers",
    "MotionLoraSpec",
    "ACCELERATORS",
    "ALLOWED_GENERATION_MODES",
    "ComfyError",
    "ComfyPromptRejected",
    "ComfySubmissionUncertain",
    "ComfyUIClient",
    "ComfyUnavailable",
    "CompiledWorkflow",
    "ComfyH3Executor",
    "DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD",
    "FL2VA_ACCELERATORS",
    "FL2VA_DEFAULT_ACCELERATOR_ID",
    "FL2VA_VARIANT_ID",
    "GraphCompileError",
    "H3ExecutionError",
    "H3ExecutionReceipt",
    "H3ExecutionRequest",
    "H3ReferenceInput",
    "H3TokenEstimate",
    "LowVramAttentionDecision",
    "LMS_SECOND_PASS_RECIPE",
    "MAX_AUDIO_SLOTS",
    "MAX_IMAGE_SLOTS",
    "MAX_STYLE_LORAS",
    "MAX_TOTAL_SLOTS",
    "MAX_VIDEO_SLOTS",
    "ModePolicyError",
    "ModeResolution",
    "GenerationStrategy",
    "SecondPassConfig",
    "ShotStrategyProjection",
    "StyleLoraConfig",
    "UpscaleConfig",
    "project_strategy_for_shot_mode",
    "SecondPassSpec",
    "StyleLoraConfig",
    "StyleLoraError",
    "StyleLoraSpec",
    "STANDARD_SECOND_PASS_RECIPE",
    "TAIL_LATENT_CONTENT_TYPE",
    "TAIL_LATENT_FRAMES",
    "align_h3_frame_count",
    "nominal_frame_count",
    "frozen_h3_runtime",
    "h3_runtime_drift",
    "allows_generation_mode",
    "apply_parameters",
    "apply_style_lora_triggers",
    "canonical_h3_language",
    "compile_h3_fl2va_graph",
    "compile_h3_graph",
    "compile_h3_ref2va_graph",
    "comfy_history_error_code",
    "continuity_first_frame_guide_slot",
    "manifest_bound_pictures",
    "ref2va_guide_slot_blockers",
    "requested_guide_asset_ids",
    "resolve_ref2va_first_frame_guide_slot",
    "decide_low_vram_attention",
    "enforce_h3_render_audio_contract",
    "ensure_h3_execution_prompt_contract",
    "estimate_h3_attention_tokens",
    "evaluate_h3_technical_qc",
    "evaluate_style_lora_selection",
    "extract_comfy_history_error",
    "extract_comfy_lora_names",
    "extract_comfy_prompt_texts",
    "extract_continuity_video_segment",
    "extract_first_frame_png",
    "extract_last_frame_png",
    "extract_video_output",
    "fl2va_machine_readiness_for_platform",
    "format_comfy_history_error",
    "graph_hash",
    "has_authorized_h3_speech",
    "hold_render_frames",
    "is_cuda_oom_error",
    "is_low_vram_guard_variant",
    "low_vram_attention_form_of_graph",
    "low_vram_threshold_from_env",
    "prepare_renderer_unet_family",
    "request_tail_inputs",
    "reconcile_submission",
    "record_renderer_unet_family",
    "recover_relayvsr_x2_output",
    "require_project_mode",
    "reset_renderer_unet_family",
    "resolve_frozen_graph_execution_form",
    "resolve_frozen_graph_form",
    "resolve_shot_generation_mode",
    "run_relayvsr_x2_upscale",
    "same_scene_cut_window",
    "sanitize_h3_dialogue_text",
    "tail_latent_upload_name",
    "unet_family_for_mode",
    "validate_style_lora_trigger_word",
    "verified_variants_catalog",
    "managed_tela_server",
    "render_backend_blockers",
    "render_backends_options",
    "run_tela_h3_ref2va",
    "tela_machine_readiness",
    "preferred_frozen_h3_runtime",
    "MIE_TELA_PROTOCOL",
    "compile_mie_ref2va_graph",
    "ComfyWorkflowError",
    "assert_tela_instance_ownership",
    "TelaSubmissionUncertain",
    "validate_tela_h3_request",
]


# Tela native backend facade exports (placed after H3ExecutionError / H3ExecutionRequest definitions
# to avoid circular imports with shine.tela.executor).
from shine.tela.binding import (  # noqa: E402,F401
    frozen_h3_runtime,
    h3_runtime_drift,
    preferred_frozen_h3_runtime,
    tela_machine_readiness,
)
from shine.tela.client import TelaSubmissionUncertain  # noqa: E402,F401
from shine.tela.executor import run_tela_h3_ref2va, validate_tela_h3_request  # noqa: E402,F401
from shine.tela.managed_server import (  # noqa: E402,F401
    assert_instance_ownership as assert_tela_instance_ownership,
)
from shine.tela.managed_server import managed_tela_server  # noqa: E402,F401
from shine.tela.mie_graph import MIE_TELA_PROTOCOL, compile_mie_ref2va_graph  # noqa: E402,F401
