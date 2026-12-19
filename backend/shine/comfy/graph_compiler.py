"""Per-shot dynamic ComfyUI graph compiler for the Ref2VA mode.

The compiler turns one shot's frozen need - the user's chosen model variant,
accelerator recipe, optional true second sampling pass, and the shot's actual
reference set - into a legal ComfyUI API workflow graph plus its parameter
map, media transfer declarations and identity hashes.  It composes audited
node recipes only: the blueprint segments are direct derivatives of the
machine-proven PDD8 graph (``scripts/build_h3_workflow_profiles.py``) and of
the repository's variant manifests.  It never invents node class names, never
substitutes a different checkpoint, and refuses video references until a live
``object_info`` proves the loader node contract (no guessing).

The result (:class:`CompiledWorkflow`) is duck-type compatible with a
registered ``WorkflowProfile`` so the existing provider ``prepare()`` chain,
submit-intent persistence, history reconciliation and graph-hash accounting
all work unchanged.
"""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from shine.comfy.latent_tail import (
    H3_HARD_MAX_FRAMES,
    LATENT_TRANSFER,
    TAIL_LATENT_FRAMES,
    TAIL_LATENT_ROWS,
    PinnedContinuationWindow,
)
from shine.comfy.vram_guard import (
    H3_FRAME_GRID,
    H3_FRAME_GRID_OFFSET,
    LowVramAttentionDecision,
)
from shine.comfy.workflow import (
    graph_hash,
    validate_against_object_info,
    validate_graph,
)

#: Hard bounds of the official MiniMax-H3 ReferenceToVideo autogrow groups,
#: mirrored from the pinned node contract (COMFY_AUTOGROW_V3).  The compiler
#: refuses anything beyond these before a graph is ever built.
IMAGE_REFERENCE_LIMIT = 9
AUDIO_REFERENCE_LIMIT = 3
VIDEO_REFERENCE_LIMIT = 3
TOTAL_REFERENCE_LIMIT = 12

MAX_STYLE_LORAS = 3
STYLE_LORA_STRENGTH_MIN = 0.0
STYLE_LORA_STRENGTH_MAX = 1.5
STYLE_LORA_TRIGGER_MAX_LENGTH = 160
STYLE_LORA_NODE_IDS = ("11", "111", "112")
MAX_MOTION_LORAS = 3
MOTION_LORA_STRENGTH_MIN = 0.0
MOTION_LORA_STRENGTH_MAX = 2.5
MOTION_LORA_TRIGGER_MAX_LENGTH = 512
MOTION_LORA_NODE_IDS = ("121", "122", "123")
FORBIDDEN_AUTO_MOTION_LORAS = frozenset({
    "camera_motion_h3_lora_v1_3000_pruned",
    "camera_motion_h3_lora_v1_3000_pruned.safetensors",
})
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_TIMESTAMP_INJECTION_RE = re.compile(r"\bAt\s+\d{2}:\d{2}\.\d{3}\b", flags=re.IGNORECASE)

WIDTH_DEFAULT = 1344
HEIGHT_DEFAULT = 768
FPS = 24.0
REF2VA_WORKFLOW_DEFINITION = "shine.ref2va.v1"
FL2VA_WORKFLOW_DEFINITION = "shine.fl2va.v1"
MV_WORKFLOW_DEFINITION = "shine.mv.ref2va.v1"
MV_AUDIO_LOCK_MODES = ("latent_mask", "add_guide", "none")
INT8_VARIANT_ID = "h3-ref2va-int8-convrot"
W6A8_VARIANT_ID = "ref2va-lowend-candidate"
FL2VA_VARIANT_ID = "h3-fl2va-int8-convrot"

# H3 renders on a 17k+5 frame grid at 24 fps: length must be 5 (mod 17).
LENGTH_EXPRESSION = "max(5, round(a * 24)) + (5 - (max(5, round(a * 24)) % 17)) % 17"

UNET_BASELINE = "Minimax-H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors"
FL2VA_UNET = "Minimax-H3\\minimax_h3_fl2va_pruned_int8_convrot.safetensors"
FL2VA_TURBO_8STEP_LORA = "MiniMax-H3\\minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
FL2VA_TURBO_4STEP_LORA = "MiniMax-H3\\minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"
FL2VA_DEFAULT_ACCELERATOR_ID = "fl2v-turbo-8step"
FL2VA_REQUIRED_NODES = frozenset({
    "MiniMaxH3ImageToVideo",
    "UNETLoader",
    "CLIPLoader",
    "VAELoader",
    "LoadImage",
    "MiniMaxH3SigmaShift",
    "MiniMaxChunkFeedForward",
    "BasicScheduler",
    "BasicGuider",
    "RandomNoise",
    "KSamplerSelect",
    "SamplerCustomAdvanced",
    "VAEDecode",
    "VAEDecodeAudio",
    "CreateVideo",
    "SaveVideo",
})
FL2VA_ACCELERATORS: dict[str, dict[str, Any]] = {
    "fl2v-turbo-8step": {
        "steps": 8,
        "lora_name": FL2VA_TURBO_8STEP_LORA,
        "lora_strength": 1.0,
        "cfg": 1.0,
        "label": "FL2V Turbo 8 步（默认）",
        "default_recommended": True,
    },
    "fl2v-turbo-4step": {
        "steps": 4,
        "lora_name": FL2VA_TURBO_4STEP_LORA,
        "lora_strength": 1.0,
        "cfg": 1.0,
        "label": "FL2V Turbo 4 步（768p 可选加速）",
        "default_recommended": False,
    },
    "native-50": {
        "steps": 50,
        "lora_name": None,
        "lora_strength": 0.0,
        "cfg": 3.0,
        "label": "原生 50 步采样（无加速 LoRA）",
        "default_recommended": False,
    },
}
CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
VIDEO_VAE = "MiniMax-H3(1)\\minimax_h3_video_vae_fp16.safetensors"
AUDIO_VAE = "MiniMax-H3(1)\\minimax_h3_audio_vae_fp32.safetensors"
W6A8_VIDEO_VAE = "MiniMax-H3(1)\\minimax_h3_video_vae_int8_convrot.safetensors"
#: Historical pre-v3 realism LoRA reference retained strictly for verifying
#: pre-upgrade frozen graphs during worker recovery; never mounted by default.
LEGACY_REALISM_LORA = "MiniMax-H3\\h3-realism-people-t2v-i2v-r2v.safetensors"
LEGACY_REALISM_LORA_STRENGTH = 0.65
PDD_FILE = "MiniMax-H3-Ref2VA-Acc-8Step.safetensors"
LATENT_UPSCALER = "minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors"
STANDARD_SECOND_PASS_RECIPE = "h3-tail-refine-v1"
LMS_SECOND_PASS_RECIPE = "h3-lms-sharpness-v1"
#: The strength an LMS pass applies when the caller names none.  One value for
#: the contract normalizer, the option matrix the UI reads and the compiler.
LMS_DEFAULT_STRENGTH = 0.8
LMS_REQUIRED_NODES = frozenset({
    "BasicScheduler", "CFGGuider", "CLIPTextEncode", "EmptyMiniMaxH3LatentAV",
    "GetImageSize", "LoraLoaderModelOnly", "MiniMaxH3AddGuide", "MiniMaxLowVRAMAttention",
    "ModelAttentionBackend", "VRAM_Debug",
})


PIKA_ACCELERATOR_ID = "pika6"


def pika_recipe_identity() -> dict[str, Any]:
    """The optional Pika recipe and exact model bytes come from one pinned catalog."""
    from pathlib import PureWindowsPath

    from shine.comfyops.capability import PIKA_CATALOG
    from shine.comfyops.deployment import load_deployment_catalog

    catalog = load_deployment_catalog(PIKA_CATALOG)
    return {
        "revision": catalog["catalog_version"],
        **catalog["dependency_policy"],
        "weights": {
            component["role"]: {
                "name": str(PureWindowsPath(*PureWindowsPath(item["relative_path"]).parts[1:])),
                "sha256": item["sha256"],
            }
            for component in catalog["components"]
            for item in component["files"]
        },
    }


def lms_recipe_identity() -> dict[str, Any]:
    """Read the pinned sampling parameters and filenames from the optional catalog."""
    from pathlib import PureWindowsPath

    from shine.comfyops.capability import LMS_CATALOG
    from shine.comfyops.deployment import load_deployment_catalog

    catalog = load_deployment_catalog(LMS_CATALOG)
    return {
        "revision": catalog["catalog_version"],
        "sampling": catalog["dependency_policy"],
        "weights": {
            component["role"]: {
                "component_id": component["component_id"],
                "revision": component["origin_revision"],
                "name": str(PureWindowsPath(*PureWindowsPath(item["relative_path"]).parts[1:])),
                "sha256": item["sha256"],
            }
            for component in catalog["components"]
            for item in component["files"]
        },
    }

IMAGE_TRANSFER = {
    "upload_path": "/upload/image",
    "field_name": "image",
    "subfolder": "shine",
    "style": "multipart",
}
AUDIO_TRANSFER = {
    "upload_path": "/upload/image",
    "field_name": "image",
    "subfolder": "shine",
    "style": "multipart",
    "required_node_classes": ["VHS_LoadAudioUpload"],
}
VIDEO_TRANSFER = {
    "upload_path": "/upload/image",
    "field_name": "image",
    "subfolder": "shine",
    "style": "multipart",
    "required_node_classes": ["VHS_LoadVideo"],
}
MV_TAIL_LATENT_ROWS = TAIL_LATENT_ROWS
MV_TAIL_LATENT_PREFIX = "shine/mv-tail"
TAIL_LATENT_PREFIX = "shine/h3-tail"
#: Placeholders the prepared submission replaces with the uploaded file's name; never submitted.
MV_HOLD_LATENT_NAME = "shine/mv-hold.latent"
TAIL_HOLD_LATENT_NAME = "shine/h3-tail-hold.latent"
#: The windows a take longer than one plain pass is sampled through (ComfyUI >= 0.44.0).  One
#: window is what a 16GB-class card renders in a single pass and the overlap is the node's own
#: default; both sit on the 17k+5 grid so windows start on a latent chunk.  The leading steps run
#: window by window, each keeping the whole overlap of the window before it: sampled jointly at
#: every step, neighbouring windows each read the same noise as their own framing and the blend
#: re-frames the shot where they meet (2026-12-10: a 24 s take jumped shot size at both window
#: boundaries).  MV, the seven-stage and the four-stage lines all use this one value.
CONTEXT_WINDOW_FRAMES = 226  # 17*13+5
CONTEXT_WINDOW_OVERLAP_FRAMES = TAIL_LATENT_FRAMES
CONTEXT_WINDOW_SEQUENTIAL_STEPS = 4
#: Node ids of the tail-latent nodes in each compiler.  The MV graph keeps the ids it was
#: verified with; the Ref2VA graph stays clear of the ids its second-pass stages use (54-66,
#: 70-86).
MV_TAIL_NODE_IDS = {
    "separate": "66", "cut": "67", "save": "68",
    "hold_separate": "69", "load": "70", "replace": "71",
    "keep": "60", "regen": "61", "batch": "62", "mask": "63", "set_mask": "64", "concat": "36",
}
REF2VA_TAIL_NODE_IDS = {
    "separate": "90", "cut": "91", "save": "92",
    "hold_separate": "93", "load": "94", "replace": "95",
    "keep": "96", "regen": "97", "batch": "98", "mask": "99", "set_mask": "89", "concat": "88",
}

#: Accelerator recipes the compiler can legally build today.  ``turbo4`` is a
#: declared-but-unverified recipe: it stays listed so the UI can name it, but
#: compilation refuses until a real acceptance records its exact nodes.
ACCELERATORS = {
    "pdd8": {
        "steps": 8,
        "requires_pdd": True,
    },
    "native20": {
        "steps": 20,
        "requires_pdd": False,
    },
    PIKA_ACCELERATOR_ID: {
        "steps": 6,
        "requires_pdd": False,
        "label": "Pika 6步（可选）",
    },
    "turbo4": {
        "steps": 4,
        "requires_pdd": None,  # unverified recipe - never compiled silently
    },
}

# In baseline order, the first recipe is the single-pass installation minimum.
# W6A8 has a pinned graph recipe, but remains a candidate at production admission.
VARIANT_ACCELERATORS = {
    INT8_VARIANT_ID: ("native20", "pdd8"),
    W6A8_VARIANT_ID: ("native20",),
}
BASELINE_ACCELERATOR_ID = VARIANT_ACCELERATORS[INT8_VARIANT_ID][0]


def ref2va_accelerator_ids(variant_id: str) -> tuple[str, ...]:
    """Production options, separate from the minimum H3 and historical MV contract."""
    audited = VARIANT_ACCELERATORS.get(variant_id, ())
    return (*audited, PIKA_ACCELERATOR_ID) if variant_id == INT8_VARIANT_ID else audited


class GraphCompileError(ValueError):
    """A named refusal: the requested combination cannot be compiled legally."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def validate_style_lora_trigger_word(value: str | None) -> str:
    """Validate and normalize an optional style LoRA trigger phrase.

    Trigger words are injected into the English H3 prompt before hashing, so
    they must remain printable ASCII without CJK, control characters, H3
    reference/dialogue tags, or timeline timestamp injections.
    """
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) > STYLE_LORA_TRIGGER_MAX_LENGTH:
        raise GraphCompileError(
            "STYLE_LORA_INVALID_TRIGGER",
            f"风格 LoRA 触发词长度不能超过 {STYLE_LORA_TRIGGER_MAX_LENGTH} 个字符。",
            {"length": len(cleaned), "limit": STYLE_LORA_TRIGGER_MAX_LENGTH},
        )
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in cleaned):
        raise GraphCompileError(
            "STYLE_LORA_INVALID_TRIGGER",
            "风格 LoRA 触发词仅允许英文可打印 ASCII 短语，禁止中文、非 ASCII 或控制字符。",
            {"trigger_word": cleaned},
        )
    if "<" in cleaned or ">" in cleaned:
        raise GraphCompileError(
            "STYLE_LORA_INVALID_TRIGGER",
            "风格 LoRA 触发词禁止包含 '<' 或 '>' 等 H3 保留标签字符。",
            {"trigger_word": cleaned},
        )
    if _TIMESTAMP_INJECTION_RE.search(cleaned):
        raise GraphCompileError(
            "STYLE_LORA_INVALID_TRIGGER",
            "风格 LoRA 触发词禁止包含时间轴标记 'At MM:SS.mmm'。",
            {"trigger_word": cleaned},
        )
    return cleaned


@dataclass(frozen=True)
class StyleLoraSpec:
    """Immutable compiled specification of one chained style LoRA."""

    lora_id: str
    lora_name: str
    sha256: str
    strength_model: float = 0.65
    trigger_word: str = ""

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "lora_id": self.lora_id,
            "lora_name": self.lora_name,
            "sha256": self.sha256,
            "strength_model": round(float(self.strength_model), 4),
            "trigger_word": self.trigger_word.strip(),
        }


def validate_style_lora_specs(
    style_loras: Sequence[StyleLoraSpec],
    *,
    variant_id: str,
) -> tuple[StyleLoraSpec, ...]:
    """Compiler-level last line of defense for style LoRA assembly."""
    specs = tuple(style_loras or ())
    if not specs:
        return ()
    if len(specs) > MAX_STYLE_LORAS:
        raise GraphCompileError(
            "STYLE_LORA_LIMIT_EXCEEDED",
            f"风格 LoRA 最多允许串联 {MAX_STYLE_LORAS} 个，当前选择了 {len(specs)} 个。",
            {"count": len(specs), "limit": MAX_STYLE_LORAS},
        )
    if variant_id not in {INT8_VARIANT_ID, FL2VA_VARIANT_ID}:
        raise GraphCompileError(
            "VARIANT_LORA_UNSUPPORTED",
            f"模型变体 {variant_id} 暂不支持挂载风格 LoRA（V1 仅在 INT8 主线启用）。",
            {"variant_id": variant_id},
        )
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    normalized: list[StyleLoraSpec] = []
    for item in specs:
        lora_id = str(item.lora_id or "").strip()
        lora_name = str(item.lora_name or "").strip()
        sha = str(item.sha256 or "").strip().lower()
        if not lora_id or not lora_name:
            raise GraphCompileError(
                "LORA_NOT_VISIBLE_IN_COMFYUI",
                "风格 LoRA 缺少有效标识或 ComfyUI 可见模型名。",
                {"lora_id": lora_id, "lora_name": lora_name},
            )
        if not _SHA256_RE.fullmatch(sha):
            raise GraphCompileError(
                "LORA_HASH_MISMATCH",
                f"风格 LoRA「{lora_id}」缺少有效的 SHA-256 摘要。",
                {"lora_id": lora_id},
            )
        if lora_id in seen_ids or sha in seen_hashes:
            raise GraphCompileError(
                "STYLE_LORA_DUPLICATE",
                f"风格 LoRA「{lora_id}」重复选择，同一套风格 LoRA 只允许挂载一次。",
                {"lora_id": lora_id, "sha256": sha},
            )
        try:
            strength = float(item.strength_model)
        except (TypeError, ValueError) as exc:
            raise GraphCompileError(
                "STYLE_LORA_STRENGTH_OUT_OF_RANGE",
                f"风格 LoRA「{lora_id}」权重格式无效。",
                {"lora_id": lora_id},
            ) from exc
        if (
            not math.isfinite(strength)
            or strength < STYLE_LORA_STRENGTH_MIN
            or strength > STYLE_LORA_STRENGTH_MAX
        ):
            raise GraphCompileError(
                "STYLE_LORA_STRENGTH_OUT_OF_RANGE",
                f"风格 LoRA 权重必须在 [{STYLE_LORA_STRENGTH_MIN}, {STYLE_LORA_STRENGTH_MAX}] 之间。",
                {"lora_id": lora_id, "strength_model": item.strength_model},
            )
        trigger = validate_style_lora_trigger_word(item.trigger_word)
        seen_ids.add(lora_id)
        seen_hashes.add(sha)
        normalized.append(
            StyleLoraSpec(
                lora_id=lora_id,
                lora_name=lora_name,
                sha256=sha,
                strength_model=round(strength, 4),
                trigger_word=trigger,
            )
        )
    return tuple(normalized)


@dataclass(frozen=True)
class MotionLoraSpec:
    """Immutable compiled specification of one specialized H3 camera/combat motion LoRA.

    Strictly orthogonal to 2.13.0 image-only director style convergence: only
    physical camera/combat enhancement LoRAs resolved from the managed catalog
    may populate this list, and generic Jojocodex LoRAs are permanently banned.
    """

    lora_id: str
    lora_name: str
    sha256: str
    strength_model: float = 1.0
    trigger_word: str = ""
    intent: str = ""

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "lora_id": self.lora_id,
            "lora_name": self.lora_name,
            "sha256": self.sha256,
            "strength_model": round(float(self.strength_model), 4),
            "trigger_word": self.trigger_word.strip(),
            **({"intent": self.intent} if self.intent else {}),
        }


def _is_forbidden_motion_lora_name(name: str) -> bool:
    raw = str(name or "").replace("\\", "/").strip()
    base = raw.rsplit("/", 1)[-1].casefold()
    stem = base[:-12] if base.endswith(".safetensors") else base
    return base in FORBIDDEN_AUTO_MOTION_LORAS or stem in FORBIDDEN_AUTO_MOTION_LORAS


def distinct_motion_loras(
    motion_loras: Sequence[MotionLoraSpec], style_loras: Sequence[StyleLoraSpec],
) -> tuple[MotionLoraSpec, ...]:
    """An explicit style selection owns its bytes (including renamed imports) and strength."""
    style_hashes = {item.sha256.strip().lower() for item in style_loras}
    return tuple(spec for spec in motion_loras if spec.sha256.strip().lower() not in style_hashes)


def validate_motion_lora_specs(
    motion_loras: Sequence[MotionLoraSpec],
    *,
    variant_id: str,
    style_loras: Sequence[StyleLoraSpec] = (),
) -> tuple[MotionLoraSpec, ...]:
    """Compiler-level last line of defense for specialized H3 motion/combat LoRAs."""
    specs = tuple(motion_loras or ())
    if not specs:
        return ()
    if len(specs) > MAX_MOTION_LORAS:
        raise GraphCompileError(
            "MOTION_LORA_LIMIT_EXCEEDED",
            f"专用运镜/搏斗 LoRA 最多允许串联 {MAX_MOTION_LORAS} 个，当前选择了 {len(specs)} 个。",
            {"count": len(specs), "limit": MAX_MOTION_LORAS},
        )
    if variant_id != INT8_VARIANT_ID:
        raise GraphCompileError(
            "VARIANT_LORA_UNSUPPORTED",
            f"模型变体 {variant_id} 暂不支持挂载专用运镜/搏斗 LoRA（仅在 INT8 主线启用）。",
            {"variant_id": variant_id},
        )
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    normalized: list[MotionLoraSpec] = []
    for item in specs:
        lora_id = str(item.lora_id or "").strip()
        lora_name = str(item.lora_name or "").strip()
        sha = str(item.sha256 or "").strip().lower()
        if _is_forbidden_motion_lora_name(lora_name) or _is_forbidden_motion_lora_name(lora_id):
            raise GraphCompileError(
                "MOTION_LORA_FORBIDDEN_GENERIC",
                f"禁止挂载通用运镜 LoRA「{lora_name or lora_id}」；仅允许专用运镜/搏斗 LoRA 或原生 H3。",
                {"lora_id": lora_id, "lora_name": lora_name},
            )
        if not lora_id or not lora_name:
            raise GraphCompileError(
                "LORA_NOT_VISIBLE_IN_COMFYUI",
                "专用运镜/搏斗 LoRA 缺少有效标识或 ComfyUI 可见模型名。",
                {"lora_id": lora_id, "lora_name": lora_name},
            )
        if not _SHA256_RE.fullmatch(sha):
            raise GraphCompileError(
                "LORA_HASH_MISMATCH",
                f"专用运镜/搏斗 LoRA「{lora_id}」缺少有效的 SHA-256 摘要。",
                {"lora_id": lora_id},
            )
        if lora_id in seen_ids or sha in seen_hashes:
            raise GraphCompileError(
                "MOTION_LORA_DUPLICATE",
                f"专用运镜/搏斗 LoRA「{lora_id}」重复选择，同一 LoRA 只允许挂载一次。",
                {"lora_id": lora_id, "sha256": sha},
            )
        try:
            strength = float(item.strength_model)
        except (TypeError, ValueError) as exc:
            raise GraphCompileError(
                "MOTION_LORA_STRENGTH_OUT_OF_RANGE",
                f"专用运镜/搏斗 LoRA「{lora_id}」权重格式无效。",
                {"lora_id": lora_id},
            ) from exc
        if (
            not math.isfinite(strength)
            or strength < MOTION_LORA_STRENGTH_MIN
            or strength > MOTION_LORA_STRENGTH_MAX
        ):
            raise GraphCompileError(
                "MOTION_LORA_STRENGTH_OUT_OF_RANGE",
                f"专用运镜/搏斗 LoRA 权重必须在 [{MOTION_LORA_STRENGTH_MIN}, {MOTION_LORA_STRENGTH_MAX}] 之间。",
                {"lora_id": lora_id, "strength_model": item.strength_model},
            )
        trigger = str(item.trigger_word or "").strip()
        if len(trigger) > MOTION_LORA_TRIGGER_MAX_LENGTH:
            trigger = trigger[:MOTION_LORA_TRIGGER_MAX_LENGTH].strip()
        if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in trigger) or "<" in trigger or ">" in trigger:
            raise GraphCompileError(
                "MOTION_LORA_INVALID_TRIGGER",
                "专用运镜/搏斗 LoRA 触发词仅允许英文可打印 ASCII 且不含 H3 标签符号。",
                {"lora_id": lora_id},
            )
        seen_ids.add(lora_id)
        seen_hashes.add(sha)
        normalized.append(
            MotionLoraSpec(
                lora_id=lora_id,
                lora_name=lora_name,
                sha256=sha,
                strength_model=round(strength, 4),
                trigger_word=trigger,
                intent=str(item.intent or "").strip(),
            )
        )
    return distinct_motion_loras(normalized, style_loras)


#: The one node that samples a whole take jointly through overlapping context windows
#: (ComfyUI >= 0.44.0).  A renderer without it is refused by name, never downgraded.
H3_CONTEXT_WINDOWS_NODE = "MiniMaxH3ContextWindows"
MV_CONTEXT_WINDOWS_NODE_ID = "58"
#: MiniMax-H3's frame grid (``17k + 5``): every window, overlap and carry must sit on it.
CONTEXT_WINDOW_MIN_FRAMES = 22
#: An overlap of this many frames or more leaves a window with nothing to generate.
CONTEXT_WINDOW_MIN_FREE_FRAMES = 17
CONTEXT_WINDOW_FUSE_METHODS = ("pyramid", "relative", "flat", "overlap-linear")


def validate_context_window_spec(spec: ContextWindowSpec | None) -> ContextWindowSpec | None:
    """Refuse a window the node would silently clamp, and normalize what is legal."""
    if spec is None:
        return None
    length = int(spec.context_length)
    overlap = int(spec.context_overlap)
    for name, value in (("context_length", length), ("context_overlap", overlap)):
        if value < H3_FRAME_GRID_OFFSET or (value - H3_FRAME_GRID_OFFSET) % H3_FRAME_GRID:
            raise GraphCompileError(
                "CONTEXT_WINDOW_GRID_INVALID",
                f"长镜头窗口参数 {name}={value} 帧不在 H3 的 17k+5 帧格上。",
                {"context_length": length, "context_overlap": overlap},
            )
    if length < CONTEXT_WINDOW_MIN_FRAMES or length - overlap < CONTEXT_WINDOW_MIN_FREE_FRAMES:
        raise GraphCompileError(
            "CONTEXT_WINDOW_INVALID",
            (
                f"长镜头窗口需满足：窗口不小于 {CONTEXT_WINDOW_MIN_FRAMES} 帧，"
                f"且重叠后至少留出 {CONTEXT_WINDOW_MIN_FREE_FRAMES} 帧给新内容（当前窗口 {length}、重叠 {overlap}）。"
            ),
            {"context_length": length, "context_overlap": overlap},
        )
    fuse_method = str(spec.fuse_method)
    if fuse_method not in CONTEXT_WINDOW_FUSE_METHODS:
        raise GraphCompileError(
            "CONTEXT_WINDOW_FUSE_UNKNOWN",
            f"未登记的长镜头窗口融合方式：{fuse_method}。",
            {"fuse_method": fuse_method, "allowed": list(CONTEXT_WINDOW_FUSE_METHODS)},
        )
    sequential_steps = int(spec.sequential_steps)
    if sequential_steps < 0:
        raise GraphCompileError(
            "CONTEXT_WINDOW_SEQUENTIAL_INVALID",
            f"长镜头窗口的逐窗续接步数不能为负（当前 {sequential_steps}）。",
            {"sequential_steps": sequential_steps},
        )
    carry = int(spec.carry_frames)
    if carry < H3_FRAME_GRID_OFFSET or (carry - H3_FRAME_GRID_OFFSET) % H3_FRAME_GRID or carry > overlap:
        raise GraphCompileError(
            "CONTEXT_WINDOW_CARRY_INVALID",
            (
                f"长镜头窗口的续接帧数须在 H3 的 17k+5 帧格上且不超过重叠帧数"
                f"（当前续接 {carry} 帧，重叠 {overlap} 帧）。"
            ),
            {"carry_frames": carry, "context_overlap": overlap},
        )
    return ContextWindowSpec(
        context_length=length, context_overlap=overlap,
        fuse_method=fuse_method, freenoise=bool(spec.freenoise),
        sequential_steps=sequential_steps, carry_frames=carry,
    )


@dataclass(frozen=True)
class ContextWindowSpec:
    """One take sampled as a whole through ``MiniMaxH3ContextWindows``.

    The whole clip shares one noise and one sampler pass: at every step each window
    is denoised and fused with its neighbours.  Nothing is ever re-rendered from a
    previous take's pixels, which is what made chained takes drift one generation per
    segment (2026-12-10: three same-prompt, same-seed takes went natural -> retouched
    -> waxy).  Per-step VRAM is bounded by the window, not by the clip.

    ``sequential_steps`` (ComfyUI >= 0.48.0) samples that many leading steps window
    by window instead, each window keeping the previous window's last
    ``carry_frames`` fixed, and only then finishes the whole clip jointly.  Sampled
    jointly at every step, neighbouring windows interpret the same noise as different
    framings and the blend re-frames the shot at each window boundary (2026-12-10: a
    24 s take jumped shot size at frames 187 and 374).  A value of 0 samples every
    step jointly.
    """

    context_length: int
    context_overlap: int
    fuse_method: str = "pyramid"
    freenoise: bool = True
    sequential_steps: int = 0
    carry_frames: int = H3_FRAME_GRID_OFFSET

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "context_length": int(self.context_length),
            "context_overlap": int(self.context_overlap),
            "fuse_method": self.fuse_method,
            "freenoise": bool(self.freenoise),
            "sequential_steps": int(self.sequential_steps),
            "carry_frames": int(self.carry_frames),
        }


def default_context_window() -> ContextWindowSpec:
    """The one window spec a take longer than one plain pass is sampled through."""
    return ContextWindowSpec(
        context_length=CONTEXT_WINDOW_FRAMES,
        context_overlap=CONTEXT_WINDOW_OVERLAP_FRAMES,
        sequential_steps=CONTEXT_WINDOW_SEQUENTIAL_STEPS,
        carry_frames=CONTEXT_WINDOW_OVERLAP_FRAMES,
    )


@dataclass(frozen=True)
class SecondPassSpec:
    """Parameters of the true second sampling stage.

    ``latent_scale=1.0`` keeps the first pass' latent geometry (a pure tail
    refine at the same resolution); a value above 1 grows the latent through
    the 3D upscaler before the second sampler refines it.  Either way the
    second stage is a real second sampler with its own scheduler and model
    patch - never a renamed step count.
    """

    recipe_id: str = STANDARD_SECOND_PASS_RECIPE
    denoise: float = 0.25
    latent_scale: float = 1.0
    nfe: str = "8"
    lms_strength: float | None = None

    def canonical_dict(self) -> dict[str, Any]:
        if self.recipe_id == LMS_SECOND_PASS_RECIPE:
            return {
                "recipe_id": self.recipe_id,
                "latent_scale": 1.0,
                "lms_strength": LMS_DEFAULT_STRENGTH if self.lms_strength is None else self.lms_strength,
                **lms_recipe_identity(),
            }
        return {
            "recipe_id": self.recipe_id,
            "denoise": self.denoise,
            "latent_scale": self.latent_scale,
            "nfe": self.nfe,
        }

    def recipe_hash(self) -> str:
        return graph_hash(self.canonical_dict())


@dataclass(frozen=True)
class CompiledWorkflow:
    """A per-shot compiled workflow, duck-type compatible with WorkflowProfile."""

    graph: dict[str, Any]
    parameter_map: dict[str, str]
    media_transfers: dict[str, Any]
    required_nodes: list[str]
    mode: str
    checkpoint_id: str | None
    variant_id: str
    accelerator_id: str
    second_pass: SecondPassSpec | None
    graph_sha256: str
    recipe_sha256: str
    model_identity: dict[str, Any]
    reference_counts: dict[str, int]
    validated_against: dict[str, Any] | None = field(default=None)
    style_loras: tuple[StyleLoraSpec, ...] = field(default=())
    compiler_version: str = field(default="")
    motion_loras: tuple[MotionLoraSpec, ...] = field(default=())

    def execution_identity(self) -> dict[str, Any]:
        """The frozen execution snapshot fields persisted with the attempt."""
        is_fl2va = self.mode in {"I2VA", "L2VA", "FL2VA"}
        payload: dict[str, Any] = {
            "definition": FL2VA_WORKFLOW_DEFINITION if is_fl2va else REF2VA_WORKFLOW_DEFINITION,
            "compiler": self.compiler_version or _recipe_version(self.variant_id),
            **({"generation_mode": self.mode} if is_fl2va else {}),
            "variant_id": self.variant_id,
            "accelerator_id": self.accelerator_id,
            "second_pass": (self.second_pass.recipe_hash() if self.second_pass else None),
            "style_loras": [spec.canonical_dict() for spec in self.style_loras],
            "reference_counts": dict(self.reference_counts),
            "recipe_sha256": self.recipe_sha256,
            "graph_sha256": self.graph_sha256,
        }
        if self.motion_loras:
            payload["motion_loras"] = [spec.canonical_dict() for spec in self.motion_loras]
        if self.second_pass and self.second_pass.recipe_id == LMS_SECOND_PASS_RECIPE:
            payload["second_pass_contract"] = self.second_pass.canonical_dict()
        return payload


def _recipe_version(variant_id: str, *, legacy_realism_lora: bool = False) -> str:
    # Historical recipe digests stay reproducible for frozen snapshots/plans.
    if variant_id == W6A8_VARIANT_ID:
        return "shine.graph_compiler.v2"
    if legacy_realism_lora:
        return "shine.graph_compiler.v1"
    return "shine.graph_compiler.v3"


def _candidate_weights() -> tuple[str, str]:
    """Read the W6A8 checkpoint and its audited source digest from the manifest."""
    from shine.comfyops.variants import load_variant_manifest

    try:
        manifest = load_variant_manifest(W6A8_VARIANT_ID)
    except (OSError, ValueError) as exc:
        raise GraphCompileError("VARIANT_RECIPE_UNVERIFIED", "候选模型清单无法读取。") from exc
    checkpoint = manifest.get("checkpoint_id")
    if not checkpoint:
        raise GraphCompileError("VARIANT_CHECKPOINT_UNDECLARED", "候选模型未声明 checkpoint。")
    digest = manifest.get("graph_sha256", {}).get("local-h3-ref2va-lowend-pdd-free-2img")
    if not digest:
        raise GraphCompileError("VARIANT_RECIPE_DRIFT", "候选模型清单缺少已审计的来源图哈希。")
    roles = {item["role"]: item["relative_path"].split("/")[-1] for item in manifest["files"]}
    for role, path in (("dit", checkpoint), ("text_encoder", CLIP), ("video_vae", W6A8_VIDEO_VAE)):
        if roles.get(role) != path.replace("\\", "/").split("/")[-1]:
            raise GraphCompileError("VARIANT_RECIPE_MISMATCH", "候选配方与变体清单不一致。", {"role": role})
    return checkpoint, digest


def _model_stack(
    unet: str,
    *,
    sage_attention: bool,
    lowend: bool,
    low_vram_attention: bool = True,
    style_loras: tuple[StyleLoraSpec, ...] = (),
    motion_loras: tuple[MotionLoraSpec, ...] = (),
    legacy_realism_lora: bool = False,
) -> tuple[dict[str, Any], list[Any]]:
    """Parameterize the shared model chain with the variant's audited patches."""
    nodes: dict[str, Any] = {
        "10": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
    }
    model_input_ref: list[Any] = ["10", 0]
    if not lowend:
        if legacy_realism_lora:
            nodes["11"] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {
                    "model": ["10", 0],
                    "lora_name": LEGACY_REALISM_LORA,
                    "strength_model": LEGACY_REALISM_LORA_STRENGTH,
                },
            }
            model_input_ref = ["11", 0]
        else:
            for idx, spec in enumerate(style_loras):
                node_id = STYLE_LORA_NODE_IDS[idx]
                nodes[node_id] = {
                    "class_type": "LoraLoaderModelOnly",
                    "inputs": {
                        "model": list(model_input_ref),
                        "lora_name": spec.lora_name,
                        "strength_model": round(float(spec.strength_model), 4),
                    },
                }
                model_input_ref = [node_id, 0]
            for idx, m_spec in enumerate(motion_loras):
                node_id = MOTION_LORA_NODE_IDS[idx]
                nodes[node_id] = {
                    "class_type": "LoraLoaderModelOnly",
                    "inputs": {
                        "model": list(model_input_ref),
                        "lora_name": m_spec.lora_name,
                        "strength_model": round(float(m_spec.strength_model), 4),
                    },
                }
                model_input_ref = [node_id, 0]

    nodes.update({
        "12": {
            "class_type": "MiniMaxH3SigmaShift",
            "inputs": {
                "model": list(model_input_ref),
                "shift_video": 12 if lowend else 12.0,
                "shift_audio": 3 if lowend else 3.0,
            },
        },
        "13": {
            "class_type": "MiniMaxChunkFeedForward",
            "inputs": {"model": ["12", 0], "chunks": 2, "seq_threshold": 4096},
        },
        "14": {
            "class_type": "MiniMaxH3MemoryEfficientSageAttentionPatch",
            "inputs": {"model": ["13", 0]},
        },
        "15": {
            "class_type": "MiniMaxLowVRAMAttention",
            "inputs": {"model": ["14", 0], "head_chunks": 4},
        },
        "16": {
            "class_type": "SolAttnPatch",
            "inputs": {
                "model": ["15", 0],
                "tau": 1.5,
                "start_percent": 0.2,
                "end_percent": 0.9,
                "min_tokens": 4096,
                "int8_qk": True,
                "sink_conditioning": "exact_kv_and_rows",
                "morton": False,
                "morton_curve": "2d_frame",
                "int8_pv": True,
                "verbose": False,
                "use_tma": False,
                "dense_blocks": "39-43",
            },
        },
    })
    if sage_attention:
        prev: list[Any] = ["14", 0]
    else:
        del nodes["14"]
        prev = ["13", 0]

    if low_vram_attention:
        nodes["15"]["inputs"]["model"] = list(prev)
        prev = ["15", 0]
    else:
        del nodes["15"]

    if lowend:
        del nodes["16"]
        if low_vram_attention:
            nodes["16"] = nodes.pop("15")
            model_out_ref: list[Any] = ["16", 0]
        else:
            model_out_ref = list(prev)
    else:
        nodes["16"]["inputs"]["model"] = list(prev)
        model_out_ref = ["16", 0]

    return nodes, model_out_ref


def _sampling_stack(
    accelerator_id: str,
    steps: int,
    model_out_ref: list[Any] | None = None,
) -> tuple[dict[str, Any], list, list]:
    """Return (nodes, guider_model_input, sampler_sigmas_input) for pass one."""
    out_ref = list(model_out_ref or ["16", 0])
    if accelerator_id == "pdd8":
        nodes = {
            "17": {
                "class_type": "BasicScheduler",
                "inputs": {"model": list(out_ref), "scheduler": "simple", "steps": 20, "denoise": 1.0},
            },
            "18": {"class_type": "ShineH3SamplingMode", "inputs": {"mode": "PDD 8 steps"}},
            "19": {
                "class_type": "MiniMaxH3PDDAccApply",
                "inputs": {
                    "model": list(out_ref),
                    "bypass_sigmas": ["17", 0],
                    "pdd_file": PDD_FILE,
                    "nfe": ["18", 0],
                    "lora_strength": 1.0,
                    "head_strength": 1.0,
                    "on_off_grid": "error",
                    "partition": "",
                    "enabled": ["18", 1],
                    "partition_check": "error",
                },
            },
        }
        return nodes, ["19", 0], ["19", 1]
    # native20: the model and sigmas come straight from the base chain.
    nodes = {
        "17": {
            "class_type": "BasicScheduler",
            "inputs": {"model": list(out_ref), "scheduler": "simple", "steps": steps, "denoise": 1.0},
        },
    }
    return nodes, list(out_ref), ["17", 0]


def _lms_second_pass_nodes(spec: SecondPassSpec) -> dict[str, Any]:
    """Translate the author's guide-only sampler into the per-shot graph.

    First-pass frames are already on the H3 lattice. Read their actual shape
    directly, which removes the author's input resize and time-grid snapping.
    The native AddGuide ABI returns conditioning only. Both the guide and the
    second sampler take the same empty AV latent from a separate node.
    """
    recipe = spec.canonical_dict()
    params = recipe["sampling"]
    weights = recipe["weights"]
    return {
        "70": {"class_type": "VRAM_Debug", "inputs": {
            "image_pass": ["54", 0], "model_pass": ["10", 0],
            "empty_cache": True, "gc_collect": True, "unload_all_models": True,
        }},
        "71": {"class_type": "GetImageSize", "inputs": {"image": ["70", 1]}},
        "72": {"class_type": "EmptyMiniMaxH3LatentAV", "inputs": {
            "width": ["71", 0], "height": ["71", 1], "length": ["71", 2],
        }},
        "73": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["20", 0], "text": params["caption"]}},
        "74": {"class_type": "MiniMaxH3AddGuide", "inputs": {
            "positive": ["73", 0], "latent": ["72", 0], "vae": ["21", 0],
            "image": ["70", 1], "frame_idx": params["guide_frame_index"],
        }},
        "75": {"class_type": "MiniMaxH3SigmaShift", "inputs": {
            "model": ["70", 2], "shift_video": params["shift_video"], "shift_audio": params["shift_audio"],
        }},
        "76": {"class_type": "ModelAttentionBackend", "inputs": {
            "model": ["75", 0], "attention": "comfy kitchen attention",
        }},
        # A full-length guide adds another video's worth of attention tokens.
        # Keep it chunked independently of the first pass's LowVRAM decision.
        "77": {"class_type": "MiniMaxLowVRAMAttention", "inputs": {"model": ["76", 0], "head_chunks": 4}},
        "78": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["77", 0], "lora_name": weights["h3_lms_accelerator"]["name"], "strength_model": 1.0,
        }},
        "79": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["78", 0], "lora_name": weights["h3_lms_sharpness"]["name"],
            "strength_model": recipe["lms_strength"],
        }},
        "80": {"class_type": "BasicScheduler", "inputs": {
            "model": ["79", 0], "scheduler": params["scheduler"], "steps": params["steps"],
            "denoise": params["denoise"],
        }},
        "81": {"class_type": "CFGGuider", "inputs": {
            "model": ["79", 0], "positive": ["74", 0], "negative": ["74", 0], "cfg": params["cfg"],
        }},
        "82": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["51", 0], "guider": ["81", 0], "sampler": ["86", 0], "sigmas": ["80", 0],
            "latent_image": ["72", 0],
        }},
        "83": {"class_type": "VAEDecode", "inputs": {"samples": ["82", 0], "vae": ["21", 0]}},
        "84": {"class_type": "CreateVideo", "inputs": {
            "images": ["83", 0], "audio": ["55", 0], "fps": FPS,
            "bit_depth": "auto", "color_space": "sRGB", "codec": "h264",
        }},
        "85": {"class_type": "SaveVideo", "inputs": {
            "video": ["84", 0], "filename_prefix": "shine/ref2va-dynamic-lms", "format": "mp4",
            "codec": {"codec": "h264"},
        }},
        "86": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": params["sampler"]}},
    }


def _resolve_latent_hold(
    hold_latent_frames: int | None,
    render_frames: int | None,
    *,
    first_frame_guide_slot: int | None,
) -> PinnedContinuationWindow | None:
    """Adapt the shared pinned-video contract to native ComfyUI errors."""
    if not hold_latent_frames:
        return None
    hold = int(hold_latent_frames)
    if render_frames is None or first_frame_guide_slot is not None:
        raise GraphCompileError(
            "LATENT_HOLD_INVALID",
            "钉住续写需要渲染窗口帧数，且不能再同时使用首帧引导槽位。",
            {"hold_latent_frames": hold, "render_frames": render_frames},
        )
    try:
        return PinnedContinuationWindow.resolve(held_frames=hold, window_frames=int(render_frames))
    except ValueError as exc:
        raise GraphCompileError(
            "LATENT_HOLD_INVALID",
            (
                f"钉住续写的保留帧数 {hold} 必须落在 H3 的 17k+5 帧格上，"
                f"并且短于渲染窗口的 {render_frames} 帧。"
            ),
            {"hold_latent_frames": hold, "render_frames": int(render_frames)},
        ) from exc


def _tail_save_nodes(ids: dict[str, str], sampler_ref: list[Any], prefix: str) -> dict[str, Any]:
    """Write the sampler's last ``TAIL_LATENT_ROWS`` video rows (``SaveLatent``).

    They are what the take that continues from this one holds, kept exactly as they were
    sampled.  The sampler's output is joint video+audio in every graph, so the video stream is
    split out before its last rows are cut.
    """
    return {
        ids["separate"]: {
            "class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": list(sampler_ref)},
        },
        ids["cut"]: {
            "class_type": "LatentCut",
            "inputs": {
                "samples": [ids["separate"], 0],
                "dim": "t",
                "index": -TAIL_LATENT_ROWS,
                "amount": TAIL_LATENT_ROWS,
            },
        },
        ids["save"]: {
            "class_type": "SaveLatent",
            "inputs": {"samples": [ids["cut"], 0], "filename_prefix": prefix},
        },
    }


def _latent_hold_nodes(
    ids: dict[str, str],
    *,
    empty_av_ref: list[Any],
    overlap: PinnedContinuationWindow,
    hold_name: str,
    audio_ref: list[Any],
) -> tuple[dict[str, Any], str]:
    """Put the upstream's saved tail at the head of this take's video latent and keep it.

    ``empty_av_ref`` is the take's own empty joint latent, which no frame can be replaced in;
    its video stream is split out, receives the held rows and carries noise mask 0 on them.
    Everything after them carries 1 and is sampled from noise.  ``audio_ref`` is the audio
    stream the take is given.  The returned name is the node whose output 0 feeds the sampler.
    """
    nodes = {
        ids["hold_separate"]: {
            "class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": list(empty_av_ref)},
        },
        ids["load"]: {"class_type": "LoadLatent", "inputs": {"latent": hold_name}},
        ids["replace"]: {
            "class_type": "ReplaceVideoLatentFrames",
            "inputs": {"destination": [ids["hold_separate"], 0], "source": [ids["load"], 0], "index": 0},
        },
        # The mask carries one value per latent frame and the sampler resizes it onto the
        # token grid.
        ids["keep"]: {
            "class_type": "EmptyImage", "inputs": {
                "width": 1, "height": 1, "batch_size": overlap.retained_rows, "color": overlap.keep_mask * 0xFFFFFF,
            },
        },
        ids["regen"]: {
            "class_type": "EmptyImage", "inputs": {
                "width": 1, "height": 1, "batch_size": overlap.total_rows - overlap.retained_rows,
                "color": overlap.sample_mask * 0xFFFFFF,
            },
        },
        ids["batch"]: {
            "class_type": "ImageBatch", "inputs": {"image1": [ids["keep"], 0], "image2": [ids["regen"], 0]},
        },
        ids["mask"]: {"class_type": "ImageToMask", "inputs": {"image": [ids["batch"], 0], "channel": "red"}},
        ids["set_mask"]: {
            "class_type": "SetLatentNoiseMask",
            "inputs": {"samples": [ids["replace"], 0], "mask": [ids["mask"], 0]},
        },
        ids["concat"]: {
            "class_type": "LTXVConcatAVLatent",
            "inputs": {"video_latent": [ids["set_mask"], 0], "audio_latent": list(audio_ref)},
        },
    }
    return nodes, ids["concat"]


def _context_window_nodes(node_id: str, model_ref: list[Any], window: ContextWindowSpec) -> dict[str, Any]:
    """Wrap the accelerated model in ``MiniMaxH3ContextWindows`` right before the guider.

    The whole take stays one sampling run; per-step VRAM is bounded by the window.  The sigmas
    keep coming from the accelerator's own output.
    """
    return {
        node_id: {
            "class_type": H3_CONTEXT_WINDOWS_NODE,
            "inputs": {
                "model": list(model_ref),
                "context_length": window.context_length,
                "context_overlap": window.context_overlap,
                "fuse_method": window.fuse_method,
                "freenoise": window.freenoise,
                "split_conds_to_windows": False,
                "sequential_steps": window.sequential_steps,
                "carry_frames": window.carry_frames,
            },
        }
    }


def _pika_ref2va_stack(
    checkpoint: str, recipe: dict[str, Any],
) -> tuple[dict[str, Any], list[Any], list[Any]]:
    """The official single adapter/sigma path, shared by short drama and MV."""
    return {
        "10": {"class_type": "UNETLoader", "inputs": {"unet_name": checkpoint, "weight_dtype": "default"}},
        "11": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["10", 0], "lora_name": recipe["weights"]["pika_adapter"]["name"],
            "strength_model": recipe["adapter_strength"],
        }},
        "17": {"class_type": "ManualSigmas", "inputs": {"sigmas": recipe["sigmas"]}},
    }, ["11", 0], ["17", 0]


def compile_ref2va_workflow(
    *,
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    image_count: int,
    audio_count: int = 0,
    video_count: int = 0,
    video_soundtracks: Sequence[int] = (),
    first_frame_guide_slot: int | None = None,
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
    """Compile one shot's Ref2VA execution graph from audited recipes.

    ``image_count`` counts every image reference (subjects and pictures
    share the ref_images group).  The generated ``parameter_map`` uses the
    positional ``reference_image_N`` / ``reference_audio_N`` form so the
    provider's existing slot resolver keeps working for any cast mix.

    ``tail_latent`` makes the take write its final ``TAIL_LATENT_ROWS`` video
    latent rows, which the shot that continues from it holds.  A take that
    continues (``hold_latent_frames`` with its window's ``render_frames``)
    keeps those rows from the renderer instead of re-drawing the previous
    shot's final frame, and always writes its own tail as well.  A window
    longer than one plain pass is sampled through ``context_window``.
    """
    if accelerator_id not in ACCELERATORS:
        raise GraphCompileError(
            "ACCELERATOR_UNKNOWN",
            "未登记的加速配方，不能编译执行图。",
            {"accelerator_id": accelerator_id, "known": sorted(ACCELERATORS)},
        )
    if ACCELERATORS[accelerator_id]["requires_pdd"] is None:
        raise GraphCompileError(
            "ACCELERATOR_UNVERIFIED",
            "这个加速配方还没有真机验收，不能用于生产编译。",
            {"accelerator_id": accelerator_id},
        )
    pika = accelerator_id == PIKA_ACCELERATOR_ID
    if pika and first_frame_guide_slot is not None:
        raise GraphCompileError(
            "PIKA_REF2VA_UNSUPPORTED", "Pika 6步目前只开放普通图片参考及钉住续写，不支持额外指定图片首帧。",
        )
    if pika and (audio_count or video_count):
        raise GraphCompileError(
            "PIKA_REF2VA_UNSUPPORTED", "Pika 6步暂不支持外部音频或视频参考；镜头内原生声音正常生成。",
        )
    if image_count < 1 and video_count < 1:
        raise GraphCompileError(
            "REF2VA_IMAGE_REFERENCE_REQUIRED",
            "Ref2VA 模式至少需要一张图片参考或一段视频参考；无视觉参考或纯音频参考不被官方模式允许。",
            {},
        )
    if image_count > IMAGE_REFERENCE_LIMIT:
        raise GraphCompileError(
            "IMAGE_REFERENCE_LIMIT_EXCEEDED",
            f"图片参考超过官方上限 {IMAGE_REFERENCE_LIMIT} 张。",
            {"image_count": image_count, "limit": IMAGE_REFERENCE_LIMIT},
        )
    if audio_count > AUDIO_REFERENCE_LIMIT:
        raise GraphCompileError(
            "AUDIO_REFERENCE_LIMIT_EXCEEDED",
            f"音频参考超过官方上限 {AUDIO_REFERENCE_LIMIT} 个。",
            {"audio_count": audio_count, "limit": AUDIO_REFERENCE_LIMIT},
        )
    if video_count > VIDEO_REFERENCE_LIMIT:
        raise GraphCompileError(
            "VIDEO_REFERENCE_LIMIT_EXCEEDED",
            f"视频参考超过官方上限 {VIDEO_REFERENCE_LIMIT} 个。",
            {"video_count": video_count, "limit": VIDEO_REFERENCE_LIMIT},
        )
    if image_count + audio_count + video_count > TOTAL_REFERENCE_LIMIT:
        raise GraphCompileError(
            "TOTAL_REFERENCE_LIMIT_EXCEEDED",
            f"参考素材总数超过官方上限 {TOTAL_REFERENCE_LIMIT}。",
            {"total": image_count + audio_count + video_count, "limit": TOTAL_REFERENCE_LIMIT},
        )
    soundtrack_slots = tuple(sorted({int(slot) for slot in video_soundtracks}))
    if any(slot < 0 or slot >= video_count for slot in soundtrack_slots):
        raise GraphCompileError(
            "VIDEO_SOUNDTRACK_SLOT_INVALID",
            "保留原声的视频槽位超出已声明的视频参考数量。",
            {"video_soundtracks": list(soundtrack_slots), "video_count": video_count},
        )
    guide_slot: int | None = None
    if first_frame_guide_slot is not None:
        guide_slot = int(first_frame_guide_slot)
        if guide_slot < 1 or guide_slot > image_count:
            raise GraphCompileError(
                "FIRST_FRAME_GUIDE_SLOT_INVALID",
                f"连续性首帧引导槽位 {guide_slot} 超出图片参考范围 1..{image_count}。",
                {"first_frame_guide_slot": guide_slot, "image_count": image_count},
            )
    lms = second_pass is not None and second_pass.recipe_id == LMS_SECOND_PASS_RECIPE
    if pika and (second_pass is not None or style_loras or motion_loras or _legacy_realism_lora):
        raise GraphCompileError(
            "PIKA_REF2VA_UNSUPPORTED", "Pika 6步自带唯一加速 LoRA，目前不支持叠加任何 LoRA 或二次采样。",
        )
    if lms:
        strength = LMS_DEFAULT_STRENGTH if second_pass.lms_strength is None else second_pass.lms_strength
        if not 0 < strength <= 1.0 or second_pass.latent_scale != 1.0:
            raise GraphCompileError("LMS_PARAMETERS_INVALID", "LMS 强度须在 (0, 1] 内，且保持首采分辨率。")
    elif second_pass is not None:
        if second_pass.recipe_id != STANDARD_SECOND_PASS_RECIPE:
            raise GraphCompileError("SECOND_PASS_RECIPE_UNKNOWN", "未登记的二采配方不能编译。")
        if not 0.0 < float(second_pass.denoise) <= 1.0:
            raise GraphCompileError(
                "SECOND_PASS_DENOISE_OUT_OF_RANGE",
                "二采 denoise 必须在 (0, 1] 区间。",
                {"denoise": second_pass.denoise},
            )
        if not 1.0 <= float(second_pass.latent_scale) <= 2.0:
            raise GraphCompileError(
                "SECOND_PASS_SCALE_OUT_OF_RANGE",
                "二采 latent 倍率必须在 [1.0, 2.0] 区间。",
                {"latent_scale": second_pass.latent_scale},
            )
    # A request frozen before tails were kept compiles exactly the graph it was frozen with.
    hold = _resolve_latent_hold(hold_latent_frames, render_frames, first_frame_guide_slot=first_frame_guide_slot)
    # Saving a tail and holding one are independent: a take nobody continues from saves nothing,
    # even when it holds the previous take's rows.
    saves_tail = bool(tail_latent)
    if context_window is None and render_frames is not None and int(render_frames) > H3_HARD_MAX_FRAMES:
        # One plain pass is bounded; a longer take is still one sampling run, only windowed.
        context_window = default_context_window()
    window = validate_context_window_spec(context_window)
    if pika and window is not None:
        raise GraphCompileError(
            "PIKA_REF2VA_UNSUPPORTED", "Pika 6步目前支持单次采样窗口，请缩短该镜或改选原配方。",
        )
    ids = REF2VA_TAIL_NODE_IDS

    variant = variant_id or INT8_VARIANT_ID
    if variant not in VARIANT_ACCELERATORS:
        raise GraphCompileError(
            "VARIANT_RECIPE_UNVERIFIED", "该模型变体尚无完整的已审核动态配方。",
            {"variant_id": variant_id},
        )
    candidate = variant == W6A8_VARIANT_ID
    if pika and variant != INT8_VARIANT_ID:
        raise GraphCompileError("PIKA_REF2VA_UNSUPPORTED", "Pika 6步使用正式 Ref2VA INT8 ConvRot 基底。")
    if candidate and (accelerator_id not in VARIANT_ACCELERATORS[variant] or second_pass is not None):
        raise GraphCompileError("VARIANT_RECIPE_UNVERIFIED", "该候选模型仅登记 native20 单采配方。")
    normalized_loras = validate_style_lora_specs(style_loras, variant_id=variant)
    normalized_motion_loras = validate_motion_lora_specs(
        motion_loras, variant_id=variant, style_loras=normalized_loras,
    )
    if _legacy_realism_lora and (candidate or normalized_loras or normalized_motion_loras):
        raise GraphCompileError(
            "VARIANT_LORA_UNSUPPORTED",
            "历史默认 LoRA 兼容路径仅适用于无自定义 LoRA 的 INT8 基线。",
            {"variant_id": variant},
        )
    checkpoint, candidate_digest = _candidate_weights() if candidate else (UNET_BASELINE, None)
    steps = int(ACCELERATORS[accelerator_id]["steps"])
    if low_vram_attention is not None:
        effective_low_vram = bool(low_vram_attention)
    elif low_vram_decision is not None:
        effective_low_vram = bool(low_vram_decision.enabled)
    else:
        effective_low_vram = True
    pika_recipe = pika_recipe_identity() if pika else None
    if pika_recipe is not None:
        # Official template: base + one adapter, no alternate model patch/sigma shift,
        # no PDD sampler or second pass. Native Ref2VA conditioning and continuity
        # still use exactly the same path as the unmodified choices below.
        effective_low_vram = False
        graph, guider_model_input, sampler_sigmas_input = _pika_ref2va_stack(checkpoint, pika_recipe)
    else:
        graph, model_out_ref = _model_stack(
            checkpoint,
            sage_attention=accelerator_id != "pdd8",
            lowend=candidate,
            low_vram_attention=effective_low_vram,
            style_loras=normalized_loras,
            motion_loras=normalized_motion_loras,
            legacy_realism_lora=_legacy_realism_lora,
        )
        sampling, guider_model_input, sampler_sigmas_input = _sampling_stack(
            accelerator_id,
            steps,
            model_out_ref=model_out_ref,
        )
        graph.update(sampling)
    if window is not None:
        graph.update(_context_window_nodes("87", guider_model_input, window))
        guider_model_input = ["87", 0]

    video_vae = (
        pika_recipe["weights"]["pika_video_vae"]["name"] if pika_recipe is not None
        else W6A8_VIDEO_VAE if candidate else VIDEO_VAE
    )
    # Loaders: text encoder, both VAEs, the frame-grid length expression and
    # one LoadImage per image reference starting at node 40.
    graph.update({
        "20": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "minimax", "device": "default"}},
        "21": {"class_type": "VAELoader", "inputs": {"vae_name": video_vae}},
        "22": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE}},
        "30": {
            "class_type": "ComfyMathExpression",
            "inputs": {"expression": LENGTH_EXPRESSION, "values.a": 7.0},
        },
    })
    parameter_map: dict[str, str] = {
        "positive_prompt": "31.inputs.prompt",
        "duration": "30.inputs.values.a",
        "seed": "51.inputs.noise_seed",
        "width": "31.inputs.width",
        "height": "31.inputs.height",
    }
    reference_inputs: dict[str, Any] = {}
    for index in range(image_count):
        node_id = str(40 + index)
        graph[node_id] = {
            "class_type": "LoadImage",
            "inputs": {"image": f"shine-reference-{index + 1}.png"},
        }
        reference_inputs[f"ref_images.ref_image_{index}"] = [node_id, 0]
        parameter_map[f"reference_image_{index + 1}"] = f"{node_id}.inputs.image"
    for index in range(audio_count):
        node_id = str(23 + index)
        graph[node_id] = {
            "class_type": "VHS_LoadAudioUpload",
            "inputs": {"audio": f"shine-audio-{index + 1}.wav", "start_time": 0.0, "duration": 0.0},
        }
        reference_inputs[f"ref_audios.ref_audio_{index}"] = [node_id, 0]
        parameter_map[f"reference_audio_{index + 1}"] = f"{node_id}.inputs.audio"
    for index in range(video_count):
        node_id = str(26 + index)
        # Visual frames only at 24 fps. ref_video_audio_N is wired ONLY for video
        # slots the operator explicitly kept the original sound for; every other
        # soundtrack stays unwired so it can never leak into the generated audio.
        graph[node_id] = {
            "class_type": "VHS_LoadVideo",
            "inputs": {
                "video": f"shine-video-{index + 1}.mp4",
                "force_rate": FPS,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": 0,
                "skip_first_frames": 0,
                "select_every_nth": 1,
                "format": "None",
            },
        }
        reference_inputs[f"ref_videos.ref_video_{index}"] = [node_id, 0]
        parameter_map[f"reference_video_{index + 1}"] = f"{node_id}.inputs.video"
        if index in soundtrack_slots:
            reference_inputs[f"ref_video_audios.ref_video_audio_{index}"] = [node_id, 2]

    graph["31"] = {
        "class_type": "MiniMaxH3ReferenceToVideo",
        "inputs": {
            "clip": ["20", 0],
            "vae": ["21", 0],
            "audio_vae": ["22", 0],
            **reference_inputs,
            "prompt": "",
            "width": WIDTH_DEFAULT,
            "height": HEIGHT_DEFAULT,
            "length": ["30", 1],
            "ref_image_size": "match",
        },
    }

    positive_cond_ref = ["31", 0]
    if guide_slot is not None:
        graph["32"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": ["31", 0],
                "vae": ["21", 0],
                "latent": ["31", 1],
                "image": [str(40 + guide_slot - 1), 0],
                "frame_idx": 0,
            },
        }
        positive_cond_ref = ["32", 0]

    sampler_latent_ref: list[Any] = ["31", 1]
    if saves_tail:
        graph.update(_tail_save_nodes(ids, ["53", 0], TAIL_LATENT_PREFIX))
        parameter_map["tail_latent_prefix"] = f"{ids['save']}.inputs.filename_prefix"
    if hold is not None:
        hold_nodes, concat_id = _latent_hold_nodes(
            ids,
            empty_av_ref=["31", 1],
            overlap=hold,
            hold_name=TAIL_HOLD_LATENT_NAME,
            # Nothing locks the audio: the take's own empty audio stream stays and is sampled.
            audio_ref=[ids["hold_separate"], 1],
        )
        graph.update(hold_nodes)
        sampler_latent_ref = [concat_id, 0]
        parameter_map["hold_latent"] = f"{ids['load']}.inputs.latent"

    graph.update({
        "50": {
            "class_type": "BasicGuider",
            "inputs": {"model": guider_model_input, "conditioning": list(positive_cond_ref)},
        },
        "51": {"class_type": "RandomNoise", "inputs": {"noise_seed": 77}},
        "52": {
            "class_type": "KSamplerSelect",
            "inputs": {"sampler_name": pika_recipe["sampler"] if pika_recipe is not None else "euler"},
        },
        "53": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["51", 0],
                "guider": ["50", 0],
                "sampler": ["52", 0],
                "sigmas": sampler_sigmas_input,
                "latent_image": list(sampler_latent_ref),
            },
        },
    })

    if lms:
        graph.update({
            "54": {"class_type": "VAEDecode", "inputs": {"samples": ["53", 0], "vae": ["21", 0]}},
            "55": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["53", 0], "vae": ["22", 0]}},
        })
        graph.update(_lms_second_pass_nodes(second_pass))
    elif second_pass is None:
        graph.update({
            "54": {"class_type": "VAEDecode", "inputs": {"samples": ["53", 0], "vae": ["21", 0]}},
            "55": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["53", 0], "vae": ["22", 0]}},
            "56": {
                "class_type": "CreateVideo",
                "inputs": {
                    "images": ["54", 0],
                    "fps": FPS,
                    "audio": ["55", 0],
                    "bit_depth": "auto",
                    "color_space": "sRGB",
                    "codec": "h264",
                },
            },
            "57": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["56", 0],
                    "filename_prefix": "shine/ref2va-dynamic",
                    "format": "mp4",
                    "codec": {"codec": "h264"},
                },
            },
        })
    else:
        # True second sampling stage: the first pass' latent is handed to a
        # second scheduler + model patch and refined through the audited 3D
        # refine handoff, then decoded and packed with the FIRST pass' audio
        # track (the refine stage must not re-synthesize audio).
        graph["55"] = {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["53", 0], "vae": ["22", 0]}}
        graph.update({
            "60": {
                "class_type": "VRAM_Debug",
                "inputs": {"empty_cache": True, "gc_collect": True, "unload_all_models": True},
            },
            "61": {
                "class_type": "MiniMaxH3PDDAccScheduler",
                "inputs": {"nfe": second_pass.nfe, "denoise": second_pass.denoise, "partition": ""},
            },
            "62": {
                "class_type": "MiniMaxH3PDDAccApply",
                "inputs": {
                    "model": list(model_out_ref),
                    "pdd_file": PDD_FILE,
                    "nfe": second_pass.nfe,
                    "lora_strength": 1.0,
                    "head_strength": 1.0,
                    "on_off_grid": "error",
                    "partition": "",
                    "enabled": True,
                    "partition_check": "error",
                },
            },
            "63": {
                "class_type": "MinimaxH3LatentUpscaler3DRefineHandoff",
                "inputs": {
                    "latent": ["60", 0],
                    "noise": ["51", 0],
                    "sampler": ["52", 0],
                    "sigmas": ["61", 0],
                    "model": ["62", 0],
                    "positive": list(positive_cond_ref),
                    "model_name": LATENT_UPSCALER,
                    "mode": "scale by multiplier",
                    "scale": float(second_pass.latent_scale),
                    "width": 864,
                    "height": 1536,
                    "megapixels": 1.3,
                    "align": 32,
                    "keep_proportion": True,
                    "lock_audio": True,
                    "cfg": 1.0,
                    "device": "cuda",
                    "precision": "bf16",
                    "offload_after_upscale": True,
                },
            },
            "64": {"class_type": "VAEDecode", "inputs": {"samples": ["63", 0], "vae": ["21", 0]}},
            "65": {
                "class_type": "CreateVideo",
                "inputs": {
                    "images": ["64", 0],
                    "fps": FPS,
                    "audio": ["55", 0],
                    "bit_depth": "auto",
                    "color_space": "sRGB",
                    "codec": "h264",
                },
            },
            "66": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["65", 0],
                    "filename_prefix": "shine/ref2va-dynamic-second-pass",
                    "format": "mp4",
                    "codec": {"codec": "h264"},
                },
            },
        })
        graph["60"]["inputs"]["any_input"] = ["53", 0]

    media_transfers: dict[str, Any] = {}
    if image_count:
        media_transfers["image"] = dict(IMAGE_TRANSFER)
    if audio_count:
        media_transfers["audio"] = dict(AUDIO_TRANSFER)
    if video_count:
        media_transfers["video"] = dict(VIDEO_TRANSFER)
    if hold is not None:
        media_transfers["latent"] = dict(LATENT_TRANSFER)

    # A graph that keeps a tail, holds one or is windowed is a newer recipe than the one a
    # request frozen before those existed names; the suffix keeps the two recipe hashes apart.
    tail_marks = [mark for mark, on in (
        ("tail", saves_tail), ("hold", hold is not None), ("window", window is not None),
    ) if on]
    compiler_version = (
        "shine.graph_compiler.pika-flex-ref2va.v1" if pika else "shine.graph_compiler.v4-lms" if lms
        else _recipe_version(
        variant, legacy_realism_lora=_legacy_realism_lora,
    )) + (f"+{'-'.join(tail_marks)}" if tail_marks else "")
    recipe_payload: dict[str, Any] = {
        "compiler": compiler_version,
        "variant_id": variant_id,
        "checkpoint_id": checkpoint,
        "accelerator_id": accelerator_id,
        "steps": steps,
        "second_pass": second_pass.recipe_hash() if second_pass else None,
        "image_count": image_count,
        "audio_count": audio_count,
    }
    if pika_recipe is not None:
        recipe_payload["pika_recipe"] = pika_recipe
    if not _legacy_realism_lora and not candidate:
        recipe_payload["style_loras"] = [
            {
                "lora_id": spec.lora_id,
                "sha256": spec.sha256,
                "strength_model": round(float(spec.strength_model), 4),
                "trigger_word": spec.trigger_word.strip(),
            }
            for spec in normalized_loras
        ]
        if normalized_motion_loras:
            recipe_payload["motion_loras"] = [
                {
                    "lora_id": spec.lora_id,
                    "sha256": spec.sha256,
                    "strength_model": round(float(spec.strength_model), 4),
                    "trigger_word": spec.trigger_word.strip(),
                    **({"intent": spec.intent} if spec.intent else {}),
                }
                for spec in normalized_motion_loras
            ]
    if video_count:
        recipe_payload["video_count"] = video_count
    if soundtrack_slots:
        recipe_payload["video_soundtracks"] = list(soundtrack_slots)
    if guide_slot is not None:
        recipe_payload["first_frame_guide_slot"] = guide_slot
    if candidate_digest:
        recipe_payload["variant_recipe_sha256"] = candidate_digest
    if saves_tail:
        recipe_payload["tail_latent"] = TAIL_LATENT_ROWS
    if hold is not None:
        recipe_payload["latent_hold"] = {
            "hold_frames": int(hold_latent_frames or 0), "render_frames": int(render_frames or 0),
        }
    if window is not None:
        recipe_payload["context_windows"] = window.canonical_dict()
    recipe_sha256 = graph_hash(recipe_payload)

    validate_graph(graph)
    required_nodes = sorted({node["class_type"] for node in graph.values()})
    validated_against = None
    if object_info is not None:
        validated_against = validate_against_object_info(graph, parameter_map, object_info)

    graph_version = (
        "dynamic-compiler-pika-flex-ref2va-v1" if pika else
        "dynamic-compiler-v4-lms" if lms else "dynamic-compiler-v2"
        if candidate
        else ("dynamic-compiler-v1" if _legacy_realism_lora else "dynamic-compiler-v3")
    )
    continuity_modes = ["soft_reference_continuity"]
    if guide_slot is not None:
        continuity_modes.append("first_frame_guide_continuity")
    if video_count:
        continuity_modes.append("video_reference_continuity")
    if hold is not None:
        continuity_modes.append("latent_hold")
    model_identity = {
        "model_family": "MiniMax-H3",
        "generation_mode": "Ref2VA",
        "variant_id": variant_id,
        "variant_verified": variant_id in (None, "", "h3-ref2va-int8-convrot"),
        "accelerator_id": accelerator_id,
        "second_pass": bool(second_pass),
        **({"second_pass_contract": second_pass.canonical_dict()} if lms else {}),
        **({"pika_recipe": pika_recipe} if pika_recipe is not None else {}),
        "graph_version": graph_version,
        "source": "per_shot_compiled_recipe",
        "continuity_modes": continuity_modes,
        **({"first_frame_guide_slot": guide_slot} if guide_slot is not None else {}),
        **({"tail_latent_rows": TAIL_LATENT_ROWS} if saves_tail else {}),
        **({
            "latent_hold": dict(recipe_payload["latent_hold"]),
            "pinned_continuation": hold.evidence(audio_policy="generate"),
        } if hold is not None else {}),
        **({"context_windows": window.canonical_dict()} if window is not None else {}),
        "reference_slots": sorted(k for k in parameter_map if k.startswith("reference_")),
        **({"video_soundtracks": list(soundtrack_slots)} if soundtrack_slots else {}),
        "media_transfer_families": sorted(media_transfers),
        "dynamic_autogrow": True,
        "recipe_sha256": recipe_sha256,
        "style_loras": [spec.canonical_dict() for spec in normalized_loras],
        **({"motion_loras": [spec.canonical_dict() for spec in normalized_motion_loras]}
           if normalized_motion_loras else {}),
        "low_vram_attention": effective_low_vram,
    }
    if low_vram_decision is not None:
        model_identity["low_vram_attention_reason"] = low_vram_decision.reason
        if low_vram_decision.estimate is not None:
            model_identity["estimated_attention_seq_len"] = low_vram_decision.estimate.total_tokens
    return CompiledWorkflow(
        graph=graph,
        parameter_map=parameter_map,
        media_transfers=media_transfers,
        required_nodes=required_nodes,
        mode="Ref2VA",
        checkpoint_id=checkpoint,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        second_pass=second_pass,
        graph_sha256=graph_hash(graph),
        recipe_sha256=recipe_sha256,
        model_identity=model_identity,
        reference_counts={"image": image_count, "audio": audio_count, "video": video_count},
        validated_against=validated_against,
        style_loras=normalized_loras,
        compiler_version=compiler_version,
        motion_loras=normalized_motion_loras,
    )


def compile_fl2va_workflow(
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
    """Compile one shot's I2VA (first frame) or FL2VA (first + last frame) graph.

    Shares Qwen3-VL 32B ``CLIPLoader``, H3 Video/Audio ``VAELoader``,
    ``MiniMaxChunkFeedForward`` / ``MiniMaxLowVRAMAttention``, audio decode,
    and ``CreateVideo``/``SaveVideo`` output with Ref2VA.  Replaces the main
    UNet with ``FL2VA_UNET``, mounts ``fl2v-turbo`` LoRA when selected, and
    encodes keyframes through native ``MiniMaxH3ImageToVideo``.
    """
    mode = str(generation_mode or "I2VA").strip()
    if mode not in {"I2VA", "FL2VA", "L2VA"}:
        raise GraphCompileError(
            "FL2VA_MODE_INVALID",
            f"compile_fl2va_workflow 仅支持 I2VA / FL2VA / L2VA，收到 {mode}。",
            {"generation_mode": mode},
        )
    variant = variant_id or FL2VA_VARIANT_ID
    if variant != FL2VA_VARIANT_ID:
        raise GraphCompileError(
            "MODEL_VARIANT_MODE_MISMATCH",
            f"{mode} 模式必须使用 {FL2VA_VARIANT_ID} 变体，不能使用 {variant}。",
            {"variant_id": variant, "expected": FL2VA_VARIANT_ID},
        )
    acc = FL2VA_ACCELERATORS.get(accelerator_id)
    if acc is None:
        raise GraphCompileError(
            "FL2VA_ACCELERATOR_UNSUPPORTED",
            f"未登记的 FL2VA 加速配方：{accelerator_id}。",
            {"accelerator_id": accelerator_id, "known": sorted(FL2VA_ACCELERATORS)},
        )
    if second_pass is not None:
        raise GraphCompileError(
            "SECOND_PASS_UNSUPPORTED_FOR_MODE",
            "第一期二次精修（标准尾段精修 / LMS）仅支持 Ref2VA 模式，I2VA / FL2VA 不支持二次精修。",
            {"generation_mode": mode, "recipe_id": second_pass.recipe_id},
        )
    normalized_loras = validate_style_lora_specs(style_loras, variant_id=variant)
    normalized_motion_loras = validate_motion_lora_specs(
        motion_loras, variant_id=INT8_VARIANT_ID, style_loras=normalized_loras,
    )

    if low_vram_attention is not None:
        effective_low_vram = bool(low_vram_attention)
    elif low_vram_decision is not None:
        effective_low_vram = bool(low_vram_decision.enabled)
    else:
        effective_low_vram = True

    steps = int(acc["steps"])
    lora_name = acc.get("lora_name")
    lora_strength = float(acc.get("lora_strength") or 1.0)
    cfg_val = float(acc.get("cfg") or 1.0)
    # The official FL2VA family takes zero, one or two keyframes: a first frame, a last frame, or
    # both.  A shot that must end on the next shot's first frame needs only the last one.
    has_first_frame = mode in {"I2VA", "FL2VA"}
    has_last_frame = mode in {"FL2VA", "L2VA"}
    image_count = int(has_first_frame) + int(has_last_frame)

    graph: dict[str, Any] = {
        "10": {"class_type": "UNETLoader", "inputs": {"unet_name": FL2VA_UNET, "weight_dtype": "default"}},
    }
    model_input_ref: list[Any] = ["10", 0]
    if lora_name:
        graph["10a"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": list(model_input_ref),
                "lora_name": lora_name,
                "strength_model": round(lora_strength, 4),
            },
        }
        model_input_ref = ["10a", 0]
    for idx, spec in enumerate(normalized_loras):
        node_id = STYLE_LORA_NODE_IDS[idx]
        graph[node_id] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": list(model_input_ref),
                "lora_name": spec.lora_name,
                "strength_model": round(float(spec.strength_model), 4),
            },
        }
        model_input_ref = [node_id, 0]
    for idx, m_spec in enumerate(normalized_motion_loras):
        node_id = MOTION_LORA_NODE_IDS[idx]
        graph[node_id] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": list(model_input_ref),
                "lora_name": m_spec.lora_name,
                "strength_model": round(float(m_spec.strength_model), 4),
            },
        }
        model_input_ref = [node_id, 0]

    graph["12"] = {
        "class_type": "MiniMaxH3SigmaShift",
        "inputs": {"model": list(model_input_ref), "shift_video": 12.0, "shift_audio": 3.0},
    }
    graph["13"] = {
        "class_type": "MiniMaxChunkFeedForward",
        "inputs": {"model": ["12", 0], "chunks": 2, "seq_threshold": 4096},
    }
    if effective_low_vram:
        graph["15"] = {
            "class_type": "MiniMaxLowVRAMAttention",
            "inputs": {"model": ["13", 0], "head_chunks": 4},
        }
        model_out_ref: list[Any] = ["15", 0]
    else:
        model_out_ref = ["13", 0]

    graph.update({
        "17": {
            "class_type": "BasicScheduler",
            "inputs": {"model": list(model_out_ref), "scheduler": "simple", "steps": steps, "denoise": 1.0},
        },
        "20": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "minimax", "device": "default"}},
        "21": {"class_type": "VAELoader", "inputs": {"vae_name": VIDEO_VAE}},
        "22": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE}},
        "30": {
            "class_type": "ComfyMathExpression",
            "inputs": {"expression": LENGTH_EXPRESSION, "values.a": 7.0},
        },
    })
    parameter_map: dict[str, str] = {
        "positive_prompt": "31.inputs.prompt",
        "duration": "30.inputs.values.a",
        "seed": "51.inputs.noise_seed",
        "width": "31.inputs.width",
        "height": "31.inputs.height",
    }
    encode_inputs: dict[str, Any] = {
        "clip": ["20", 0],
        "vae": ["21", 0],
        "prompt": "",
        "width": WIDTH_DEFAULT,
        "height": HEIGHT_DEFAULT,
        "length": ["30", 1],
    }
    slot = 0
    if has_first_frame:
        graph["40"] = {"class_type": "LoadImage", "inputs": {"image": "shine-first-frame.png"}}
        encode_inputs["first_frame"] = ["40", 0]
        slot += 1
        parameter_map["reference_image_1"] = "40.inputs.image"
    if has_last_frame:
        last_id = "41" if has_first_frame else "40"
        graph[last_id] = {"class_type": "LoadImage", "inputs": {"image": "shine-last-frame.png"}}
        encode_inputs["last_frame"] = [last_id, 0]
        slot += 1
        parameter_map[f"reference_image_{slot}"] = f"{last_id}.inputs.image"

    graph["31"] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": encode_inputs}

    if cfg_val > 1.0:
        graph["49"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": ["20", 0], "text": ""}}
        graph["50"] = {
            "class_type": "CFGGuider",
            "inputs": {
                "model": list(model_out_ref),
                "positive": ["31", 0],
                "negative": ["49", 0],
                "cfg": cfg_val,
            },
        }
    else:
        graph["50"] = {
            "class_type": "BasicGuider",
            "inputs": {"model": list(model_out_ref), "conditioning": ["31", 0]},
        }

    graph.update({
        "51": {"class_type": "RandomNoise", "inputs": {"noise_seed": 77}},
        "52": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "53": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["51", 0],
                "guider": ["50", 0],
                "sampler": ["52", 0],
                "sigmas": ["17", 0],
                "latent_image": ["31", 1],
            },
        },
        "54": {"class_type": "VAEDecode", "inputs": {"samples": ["53", 0], "vae": ["21", 0]}},
        "55": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["53", 0], "vae": ["22", 0]}},
        "56": {
            "class_type": "CreateVideo",
            "inputs": {
                "images": ["54", 0],
                "fps": FPS,
                "audio": ["55", 0],
                "bit_depth": "auto",
                "color_space": "sRGB",
                "codec": "h264",
            },
        },
        "57": {
            "class_type": "SaveVideo",
            "inputs": {
                "video": ["56", 0],
                "filename_prefix": "shine/fl2va-dynamic",
                "format": "mp4",
                "codec": {"codec": "h264"},
            },
        },
    })

    media_transfers: dict[str, Any] = {"image": dict(IMAGE_TRANSFER)}
    compiler_version = "shine.graph_compiler.fl2va.v1"
    recipe_payload: dict[str, Any] = {
        "compiler": compiler_version,
        "generation_mode": mode,
        "variant_id": variant,
        "checkpoint_id": FL2VA_UNET,
        "accelerator_id": accelerator_id,
        "steps": steps,
        "lora_name": lora_name,
        "has_last_frame": has_last_frame,
        "image_count": image_count,
        "style_loras": [spec.canonical_dict() for spec in normalized_loras],
    }
    if normalized_motion_loras:
        recipe_payload["motion_loras"] = [spec.canonical_dict() for spec in normalized_motion_loras]
    recipe_sha256 = graph_hash(recipe_payload)

    validate_graph(graph)
    required_nodes = sorted({node["class_type"] for node in graph.values()})
    validated_against = None
    if object_info is not None:
        validated_against = validate_against_object_info(graph, parameter_map, object_info)

    continuity_modes = ["hard_frame_anchor", "last_frame"]
    if has_last_frame:
        continuity_modes.append("first_last_frame_interpolation")
    model_identity = {
        "model_family": "MiniMax-H3",
        "generation_mode": mode,
        "variant_id": variant,
        "variant_verified": True,
        "accelerator_id": accelerator_id,
        "second_pass": False,
        "graph_version": "dynamic-compiler-fl2va-v1",
        "source": "per_shot_compiled_recipe",
        "continuity_modes": continuity_modes,
        "reference_slots": sorted(k for k in parameter_map if k.startswith("reference_")),
        "media_transfer_families": sorted(media_transfers),
        "dynamic_autogrow": False,
        "recipe_sha256": recipe_sha256,
        "style_loras": [spec.canonical_dict() for spec in normalized_loras],
        **({"motion_loras": [spec.canonical_dict() for spec in normalized_motion_loras]}
           if normalized_motion_loras else {}),
        "low_vram_attention": effective_low_vram,
    }
    if low_vram_decision is not None:
        model_identity["low_vram_attention_reason"] = low_vram_decision.reason
        if low_vram_decision.estimate is not None:
            model_identity["estimated_attention_seq_len"] = low_vram_decision.estimate.total_tokens
    return CompiledWorkflow(
        graph=graph,
        parameter_map=parameter_map,
        media_transfers=media_transfers,
        required_nodes=required_nodes,
        mode=mode,
        checkpoint_id=FL2VA_UNET,
        variant_id=variant,
        accelerator_id=accelerator_id,
        second_pass=None,
        graph_sha256=graph_hash(graph),
        recipe_sha256=recipe_sha256,
        model_identity=model_identity,
        reference_counts={"image": image_count, "audio": 0, "video": 0},
        validated_against=validated_against,
        style_loras=normalized_loras,
        compiler_version=compiler_version,
        motion_loras=normalized_motion_loras,
    )


def _resolver_tail(
    tail_latent: bool, hold_latent_frames: int | None, render_frames: int | None,
) -> dict[str, Any]:
    """The latent-tail arguments a frozen graph was compiled with; nothing for a graph without."""
    if not tail_latent and not hold_latent_frames:
        return {}
    return {
        "tail_latent": bool(tail_latent),
        "hold_latent_frames": hold_latent_frames,
        "render_frames": render_frames,
    }


def resolve_frozen_graph_execution_form(
    frozen_graph_sha256: str | None,
    *,
    generation_mode: str = "Ref2VA",
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    first_frame_guide_slot: int | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> tuple[bool, bool, int | None] | None:
    """Resolve ``(low_vram_attention, legacy_realism_lora, guide_slot)`` for a frozen hash."""
    if not frozen_graph_sha256:
        return None
    normalized_loras = tuple(style_loras or ())
    tail = _resolver_tail(tail_latent, hold_latent_frames, render_frames)
    if generation_mode in {"I2VA", "FL2VA", "L2VA"}:
        for form in (True, False):
            if (
                compile_fl2va_workflow(
                    generation_mode=generation_mode,
                    variant_id=variant_id,
                    accelerator_id=accelerator_id,
                    second_pass=second_pass,
                    low_vram_attention=form,
                    style_loras=normalized_loras,
                    motion_loras=motion_loras,
                ).graph_sha256
                == frozen_graph_sha256
            ):
                return (form, False, None)
        return None
    identity = {
        "variant_id": variant_id,
        "accelerator_id": accelerator_id,
        "second_pass": second_pass,
        "image_count": image_count,
        "audio_count": audio_count,
        "video_count": video_count,
        "style_loras": normalized_loras,
        "motion_loras": motion_loras,
    }
    guide_candidates = (first_frame_guide_slot, None) if first_frame_guide_slot is not None else (None,)
    for candidate_guide in guide_candidates:
        for form in (True, False):
            if (
                compile_ref2va_workflow(
                    low_vram_attention=form,
                    first_frame_guide_slot=candidate_guide,
                    **identity,
                    **tail,
                ).graph_sha256
                == frozen_graph_sha256
            ):
                return (form, False, candidate_guide)
    if not normalized_loras and not motion_loras and (variant_id or INT8_VARIANT_ID) != W6A8_VARIANT_ID:
        for candidate_guide in guide_candidates:
            for form in (True, False):
                if (
                    compile_ref2va_workflow(
                        low_vram_attention=form,
                        first_frame_guide_slot=candidate_guide,
                        _legacy_realism_lora=True,
                        **identity,
                        **tail,
                    ).graph_sha256
                    == frozen_graph_sha256
                ):
                    return (form, True, candidate_guide)
    return None


def resolve_frozen_graph_form(
    frozen_graph_sha256: str | None,
    *,
    generation_mode: str = "Ref2VA",
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    first_frame_guide_slot: int | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> tuple[bool, bool] | None:
    """Resolve ``(low_vram_attention, legacy_realism_lora)`` for a frozen graph hash."""
    resolved = resolve_frozen_graph_execution_form(
        frozen_graph_sha256,
        generation_mode=generation_mode,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        second_pass=second_pass,
        image_count=image_count,
        audio_count=audio_count,
        video_count=video_count,
        first_frame_guide_slot=first_frame_guide_slot,
        style_loras=style_loras,
        motion_loras=motion_loras,
        tail_latent=tail_latent,
        hold_latent_frames=hold_latent_frames,
        render_frames=render_frames,
    )
    return (resolved[0], resolved[1]) if resolved is not None else None


def low_vram_attention_form_of_graph(
    frozen_graph_sha256: str | None,
    *,
    generation_mode: str = "Ref2VA",
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    first_frame_guide_slot: int | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> bool | None:
    """Name which ``MiniMaxLowVRAMAttention`` form a frozen graph hash is."""
    resolved = resolve_frozen_graph_form(
        frozen_graph_sha256,
        generation_mode=generation_mode,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        second_pass=second_pass,
        image_count=image_count,
        audio_count=audio_count,
        video_count=video_count,
        first_frame_guide_slot=first_frame_guide_slot,
        style_loras=style_loras,
        motion_loras=motion_loras,
        tail_latent=tail_latent,
        hold_latent_frames=hold_latent_frames,
        render_frames=render_frames,
    )
    return resolved[0] if resolved is not None else None


def is_low_vram_guard_variant(
    actual_graph_sha256: str,
    *,
    expected_graph_sha256: str | None = None,
    generation_mode: str = "Ref2VA",
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    second_pass: SecondPassSpec | None = None,
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    first_frame_guide_slot: int | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> bool:
    """Verify ``actual_graph_sha256`` is the exact LowVRAM-enabled variant of this shot."""
    if not actual_graph_sha256:
        return False
    normalized_loras = tuple(style_loras or ())
    tail = _resolver_tail(tail_latent, hold_latent_frames, render_frames)
    if generation_mode in {"I2VA", "L2VA", "FL2VA"}:
        if expected_graph_sha256 is not None:
            resolved = resolve_frozen_graph_execution_form(
                expected_graph_sha256,
                generation_mode=generation_mode,
                variant_id=variant_id,
                accelerator_id=accelerator_id,
                second_pass=second_pass,
                style_loras=normalized_loras,
                motion_loras=motion_loras,
            )
            if resolved is None:
                return False
        guarded = compile_fl2va_workflow(
            generation_mode=generation_mode,
            variant_id=variant_id,
            accelerator_id=accelerator_id,
            second_pass=second_pass,
            low_vram_attention=True,
            style_loras=normalized_loras,
            motion_loras=motion_loras,
        )
        if actual_graph_sha256 != guarded.graph_sha256:
            return False
        if expected_graph_sha256 is not None:
            unguarded = compile_fl2va_workflow(
                generation_mode=generation_mode,
                variant_id=variant_id,
                accelerator_id=accelerator_id,
                second_pass=second_pass,
                low_vram_attention=False,
                style_loras=normalized_loras,
                motion_loras=motion_loras,
            )
            if unguarded.recipe_sha256 != guarded.recipe_sha256:
                return False
        return True
    legacy_mode = False
    effective_guide_slot = first_frame_guide_slot
    if expected_graph_sha256 is not None:
        resolved = resolve_frozen_graph_execution_form(
            expected_graph_sha256,
            variant_id=variant_id,
            accelerator_id=accelerator_id,
            second_pass=second_pass,
            image_count=image_count,
            audio_count=audio_count,
            video_count=video_count,
            first_frame_guide_slot=first_frame_guide_slot,
            style_loras=normalized_loras,
            motion_loras=motion_loras,
            tail_latent=tail_latent,
            hold_latent_frames=hold_latent_frames,
            render_frames=render_frames,
        )
        if resolved is None:
            return False
        legacy_mode = resolved[1]
        effective_guide_slot = resolved[2]
    guarded = compile_ref2va_workflow(
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        second_pass=second_pass,
        image_count=image_count,
        audio_count=audio_count,
        video_count=video_count,
        first_frame_guide_slot=effective_guide_slot,
        low_vram_attention=True,
        style_loras=normalized_loras,
        motion_loras=motion_loras,
        _legacy_realism_lora=legacy_mode,
        **tail,
    )
    if actual_graph_sha256 != guarded.graph_sha256:
        return False
    if expected_graph_sha256 is not None:
        unguarded = compile_ref2va_workflow(
            variant_id=variant_id,
            accelerator_id=accelerator_id,
            second_pass=second_pass,
            image_count=image_count,
            audio_count=audio_count,
            video_count=video_count,
            first_frame_guide_slot=effective_guide_slot,
            low_vram_attention=False,
            style_loras=normalized_loras,
            motion_loras=motion_loras,
            _legacy_realism_lora=legacy_mode,
            **tail,
        )
        if unguarded.recipe_sha256 != guarded.recipe_sha256:
            return False
    return True


def compile_mv_ref2va_workflow(
    *,
    image_count: int,
    video_count: int = 0,
    audio_lock_mode: str = "latent_mask",
    first_frame_guide_slot: int | None = None,
    variant_id: str = INT8_VARIANT_ID,
    accelerator_id: str = "pdd8",
    fps: float = FPS,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    low_vram_decision: LowVramAttentionDecision | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    context_window: ContextWindowSpec | None = None,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> CompiledWorkflow:
    """Compile the dedicated MV Ref2VA graph with native ComfyUI Audio Latent Lock.

    Audio lock modes (all built strictly from ComfyUI core + audited nodes, zero GPL copies):
    - ``latent_mask`` (primary): ``VHS_LoadAudioUpload`` -> ``VAEEncodeAudio`` ->
      ``SolidMask(0.0)`` + ``SetLatentNoiseMask`` -> ``LTXVConcatAVLatent`` ->
      ``SamplerCustomAdvanced``. Keeps ``audio_denoise_mask = 0`` so MiniMax-H3
      sees the clean encoded driving audio at timestep 1.0 across every denoising
      step with zero extra attention tokens.
    - ``add_guide`` (native guide fallback/comparison): injects the encoded driving
      audio via ``MiniMaxH3AddGuide(frame_idx=0)`` into ``minimax_keyframes``.
    - ``none``: pure visual Ref2VA (used for narrative/plate segments without driving audio).

    A ``context_window`` samples the whole segment as one take through overlapping
    windows (``MiniMaxH3ContextWindows``); without it the segment is one plain pass.

    Every take saves its final ``MV_TAIL_LATENT_ROWS`` video latent rows (``SaveLatent``).
    ``hold_latent_frames`` continues from the upstream take without re-rendering it: the
    upstream's saved rows are placed at the head of this take's video latent
    (``LoadLatent`` -> ``ReplaceVideoLatentFrames``) and carry noise mask 0 (keep), while
    everything after them carries 1 (regenerate).  They are the upstream's own latents, not a
    re-encoding of its pixels: a video -> VAE encode -> decode round trip of the same frames
    came back about 4 luma darker and put a step on every join (2026-12-11).

    Video output is strictly video-only (``CreateVideo`` omits ``audio`` and skips
    ``VAEDecodeAudio``); the MV post-processor also runs ``ffmpeg -an`` to guarantee
    H3 audio never enters candidates or deliveries.
    """
    lock_mode = str(audio_lock_mode or "latent_mask").strip().lower()
    if lock_mode not in MV_AUDIO_LOCK_MODES:
        raise GraphCompileError(
            "MV_AUDIO_LOCK_MODE_UNKNOWN",
            f"不支持的 MV 音频锁模式：{audio_lock_mode}。",
            {"audio_lock_mode": audio_lock_mode, "allowed": list(MV_AUDIO_LOCK_MODES)},
        )
    window = validate_context_window_spec(context_window)
    pinned_window = _resolve_latent_hold(
        hold_latent_frames, render_frames, first_frame_guide_slot=first_frame_guide_slot,
    )
    pika = accelerator_id == PIKA_ACCELERATOR_ID
    if pika and (
        variant_id not in (None, "", INT8_VARIANT_ID)
        or float(fps) != FPS
        or lock_mode != "latent_mask"
        or first_frame_guide_slot is not None
        or video_count
        or style_loras
        or motion_loras
        or window is not None
        or (render_frames is not None and int(render_frames) > H3_HARD_MAX_FRAMES)
    ):
        raise GraphCompileError(
            "MV_ACCELERATOR_UNSUPPORTED",
            "Pika 6步 MV 只支持 Ref2VA INT8、24fps、原生音频锁、普通图片参考、独立镜或钉住续写的单窗；"
            "不叠其他 LoRA、不接像素首帧或视频参考。",
            {"accelerator_id": accelerator_id},
        )
    if accelerator_id not in ACCELERATORS:
        raise GraphCompileError(
            "ACCELERATOR_UNKNOWN",
            "未登记的加速配方，不能编译 MV 执行图。",
            {"accelerator_id": accelerator_id, "known": sorted(ACCELERATORS)},
        )
    if ACCELERATORS[accelerator_id]["requires_pdd"] is None:
        raise GraphCompileError(
            "ACCELERATOR_UNVERIFIED",
            "该加速配方尚未真机验收，不能用于 MV 生产编译。",
            {"accelerator_id": accelerator_id},
        )
    if image_count < 1 and video_count < 1:
        raise GraphCompileError(
            "REF2VA_IMAGE_REFERENCE_REQUIRED",
            "MV Ref2VA 每一段都必须至少绑定 1 张真实图片参考或 1 段真实视频参考，禁止纯文本 T2VA。",
            {},
        )
    if image_count > IMAGE_REFERENCE_LIMIT:
        raise GraphCompileError(
            "IMAGE_REFERENCE_LIMIT_EXCEEDED",
            f"图片参考超过官方上限 {IMAGE_REFERENCE_LIMIT} 张。",
            {"image_count": image_count, "limit": IMAGE_REFERENCE_LIMIT},
        )
    if video_count > VIDEO_REFERENCE_LIMIT:
        raise GraphCompileError(
            "VIDEO_REFERENCE_LIMIT_EXCEEDED",
            f"视频参考超过官方上限 {VIDEO_REFERENCE_LIMIT} 个。",
            {"video_count": video_count, "limit": VIDEO_REFERENCE_LIMIT},
        )
    if image_count + video_count > TOTAL_REFERENCE_LIMIT:
        raise GraphCompileError(
            "TOTAL_REFERENCE_LIMIT_EXCEEDED",
            f"参考素材总数超过官方上限 {TOTAL_REFERENCE_LIMIT}。",
            {"total": image_count + video_count, "limit": TOTAL_REFERENCE_LIMIT},
        )
    guide_slot: int | None = None
    if first_frame_guide_slot is not None:
        guide_slot = int(first_frame_guide_slot)
        if guide_slot < 1 or guide_slot > image_count:
            raise GraphCompileError(
                "FIRST_FRAME_GUIDE_SLOT_INVALID",
                f"尾帧续接首帧引导槽位 {guide_slot} 超出图片参考范围 1..{image_count}。",
                {"first_frame_guide_slot": guide_slot, "image_count": image_count},
            )

    variant = variant_id or INT8_VARIANT_ID
    if variant not in VARIANT_ACCELERATORS:
        raise GraphCompileError(
            "VARIANT_RECIPE_UNVERIFIED",
            "该模型变体尚无完整的已审核动态配方。",
            {"variant_id": variant_id},
        )
    candidate = variant == W6A8_VARIANT_ID
    if candidate and accelerator_id not in VARIANT_ACCELERATORS[variant]:
        raise GraphCompileError("VARIANT_RECIPE_UNVERIFIED", "该候选模型仅登记 native20 单采配方。")

    normalized_loras = validate_style_lora_specs(style_loras, variant_id=variant)
    normalized_motion_loras = validate_motion_lora_specs(
        motion_loras, variant_id=variant, style_loras=normalized_loras,
    )
    checkpoint, candidate_digest = _candidate_weights() if candidate else (UNET_BASELINE, None)
    steps = int(ACCELERATORS[accelerator_id]["steps"])
    if low_vram_attention is not None:
        effective_low_vram = bool(low_vram_attention)
    elif low_vram_decision is not None:
        effective_low_vram = bool(low_vram_decision.enabled)
    else:
        effective_low_vram = True

    pika_recipe = pika_recipe_identity() if pika else None
    if pika_recipe is not None:
        effective_low_vram = False
        graph, guider_model_input, sampler_sigmas_input = _pika_ref2va_stack(checkpoint, pika_recipe)
    else:
        graph, model_out_ref = _model_stack(
            checkpoint,
            sage_attention=accelerator_id != "pdd8",
            lowend=candidate,
            low_vram_attention=effective_low_vram,
            style_loras=normalized_loras,
            motion_loras=normalized_motion_loras,
            legacy_realism_lora=False,
        )
        sampling, guider_model_input, sampler_sigmas_input = _sampling_stack(
            accelerator_id,
            steps,
            model_out_ref=model_out_ref,
        )
        graph.update(sampling)
    if window is not None:
        # The windows wrap the accelerated model right before the guider; the sigmas keep
        # coming from the accelerator's own output.
        graph.update(_context_window_nodes(MV_CONTEXT_WINDOWS_NODE_ID, guider_model_input, window))
        guider_model_input = [MV_CONTEXT_WINDOWS_NODE_ID, 0]

    graph.update({
        "20": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "minimax", "device": "default"}},
        "21": {"class_type": "VAELoader", "inputs": {
            "vae_name": pika_recipe["weights"]["pika_video_vae"]["name"] if pika_recipe is not None
            else W6A8_VIDEO_VAE if candidate else VIDEO_VAE,
        }},
        "22": {"class_type": "VAELoader", "inputs": {"vae_name": AUDIO_VAE}},
    })
    parameter_map: dict[str, str] = {
        "positive_prompt": "31.inputs.prompt",
        "frame_count": "31.inputs.length",
        "seed": "51.inputs.noise_seed",
        "width": "31.inputs.width",
        "height": "31.inputs.height",
        "fps": "56.inputs.fps",
    }

    reference_inputs: dict[str, Any] = {}
    for index in range(image_count):
        node_id = str(40 + index)
        graph[node_id] = {
            "class_type": "LoadImage",
            "inputs": {"image": f"shine-mv-ref-{index + 1}.png"},
        }
        reference_inputs[f"ref_images.ref_image_{index}"] = [node_id, 0]
        parameter_map[f"reference_image_{index + 1}"] = f"{node_id}.inputs.image"
    for index in range(video_count):
        node_id = str(26 + index)
        graph[node_id] = {
            "class_type": "VHS_LoadVideo",
            "inputs": {
                "video": f"shine-mv-video-{index + 1}.mp4",
                "force_rate": float(fps),
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": 0,
                "skip_first_frames": 0,
                "select_every_nth": 1,
                "format": "None",
            },
        }
        reference_inputs[f"ref_videos.ref_video_{index}"] = [node_id, 0]
        parameter_map[f"reference_video_{index + 1}"] = f"{node_id}.inputs.video"

    graph["31"] = {
        "class_type": "MiniMaxH3ReferenceToVideo",
        "inputs": {
            "clip": ["20", 0],
            "vae": ["21", 0],
            "audio_vae": ["22", 0],
            **reference_inputs,
            "prompt": "",
            "width": WIDTH_DEFAULT,
            "height": HEIGHT_DEFAULT,
            "length": 124,
            "ref_image_size": "match",
        },
    }

    positive_cond_ref: list[Any] = ["31", 0]
    sampler_latent_ref: list[Any] = ["31", 1]

    if guide_slot is not None:
        graph["32"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": list(positive_cond_ref),
                "vae": ["21", 0],
                "latent": ["31", 1],
                "image": [str(40 + guide_slot - 1), 0],
                "frame_idx": 0,
            },
        }
        positive_cond_ref = ["32", 0]

    if lock_mode in {"latent_mask", "add_guide"}:
        graph["29"] = {
            "class_type": "VHS_LoadAudioUpload",
            "inputs": {"audio": "shine-mv-driving.wav", "start_time": 0.0, "duration": 0.0},
        }
        parameter_map["driving_audio"] = "29.inputs.audio"
        if lock_mode == "latent_mask":
            graph["33"] = {
                "class_type": "VAEEncodeAudio",
                "inputs": {"audio": ["29", 0], "vae": ["22", 0]},
            }
            graph["34"] = {
                "class_type": "SolidMask",
                "inputs": {"value": 0.0, "width": 64, "height": 2},
            }
            graph["35"] = {
                "class_type": "SetLatentNoiseMask",
                "inputs": {"samples": ["33", 0], "mask": ["34", 0]},
            }
            graph["36"] = {
                "class_type": "LTXVConcatAVLatent",
                "inputs": {"video_latent": ["31", 1], "audio_latent": ["35", 0]},
            }
            sampler_latent_ref = ["36", 0]
        else:
            graph["33"] = {
                "class_type": "MiniMaxH3AddGuide",
                "inputs": {
                    "positive": list(positive_cond_ref),
                    "audio_vae": ["22", 0],
                    "latent": ["31", 1],
                    "audio": ["29", 0],
                    "frame_idx": 0,
                },
            }
            positive_cond_ref = ["33", 0]

    # Every take saves its own final latents, so the take that continues from it holds the real
    # ones.  Re-encoding its pixels instead (video -> VAE encode -> decode) came back about 4 luma
    # darker at every brightness level and put a step on every join (2026-12-11).
    # Node 31's latent is joint video+audio in every audio mode, and so is the sampler's output:
    # the video stream is split out before its last rows are cut and written.
    graph.update(_tail_save_nodes(MV_TAIL_NODE_IDS, ["53", 0], MV_TAIL_LATENT_PREFIX))
    parameter_map["tail_latent_prefix"] = "68.inputs.filename_prefix"

    hold: dict[str, int] | None = None
    if pinned_window is not None:
        # The upstream's real tail latents take the head of this take's video latent and carry
        # noise mask 0 (keep); everything after them carries 1 and is regenerated from noise.
        # Node 31's latent is joint video+audio (a nested tensor, in which no frame can be
        # replaced), so it is split first and the tail goes into its video stream.
        if lock_mode == "latent_mask":
            # The locked driving audio replaces the empty audio stream, as in a plain take.
            audio_ref: list[Any] = ["35", 0]
        else:
            # Nothing locks the audio: the take's own empty audio stream stays and is generated.
            audio_ref = ["69", 1]
        hold_nodes, concat_id = _latent_hold_nodes(
            MV_TAIL_NODE_IDS,
            empty_av_ref=["31", 1],
            overlap=pinned_window,
            hold_name=MV_HOLD_LATENT_NAME,
            audio_ref=audio_ref,
        )
        graph.update(hold_nodes)
        sampler_latent_ref = [concat_id, 0]
        parameter_map["hold_latent"] = "70.inputs.latent"
        hold = {"hold_frames": int(hold_latent_frames or 0), "render_frames": int(render_frames or 0)}

    graph.update({
        "50": {
            "class_type": "BasicGuider",
            "inputs": {"model": guider_model_input, "conditioning": list(positive_cond_ref)},
        },
        "51": {"class_type": "RandomNoise", "inputs": {"noise_seed": 77}},
        "52": {"class_type": "KSamplerSelect", "inputs": {
            "sampler_name": pika_recipe["sampler"] if pika_recipe is not None else "euler",
        }},
        "53": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["51", 0],
                "guider": ["50", 0],
                "sampler": ["52", 0],
                "sigmas": sampler_sigmas_input,
                "latent_image": list(sampler_latent_ref),
            },
        },
        "54": {"class_type": "VAEDecode", "inputs": {"samples": ["53", 0], "vae": ["21", 0]}},
        "56": {
            "class_type": "CreateVideo",
            "inputs": {
                "images": ["54", 0],
                "fps": float(fps),
                "bit_depth": "auto",
                "color_space": "sRGB",
                "codec": "h264",
            },
        },
        "57": {
            "class_type": "SaveVideo",
            "inputs": {
                "video": ["56", 0],
                "filename_prefix": "shine/mv-ref2va",
                "format": "mp4",
                "codec": {"codec": "h264"},
            },
        },
    })

    media_transfers: dict[str, Any] = {}
    if image_count:
        media_transfers["image"] = dict(IMAGE_TRANSFER)
    if video_count:
        media_transfers["video"] = dict(VIDEO_TRANSFER)
    if hold is not None:
        media_transfers["latent"] = dict(LATENT_TRANSFER)
    if lock_mode in {"latent_mask", "add_guide"}:
        media_transfers["audio"] = dict(AUDIO_TRANSFER)

    compiler_version = "shine.mv_graph_compiler.pika-flex-lock.v1" if pika else "shine.mv_graph_compiler.v2"
    recipe_payload: dict[str, Any] = {
        "definition": MV_WORKFLOW_DEFINITION,
        "compiler": compiler_version,
        "variant_id": variant,
        "checkpoint_id": checkpoint,
        "accelerator_id": accelerator_id,
        "steps": steps,
        "audio_lock_mode": lock_mode,
        "image_count": image_count,
        "video_count": video_count,
        "first_frame_guide_slot": guide_slot,
        "style_loras": [spec.canonical_dict() for spec in normalized_loras],
        "motion_loras": [spec.canonical_dict() for spec in normalized_motion_loras],
    }
    if window is not None:
        recipe_payload["context_windows"] = window.canonical_dict()
    if hold is not None:
        recipe_payload["latent_hold"] = hold
    if candidate_digest:
        recipe_payload["variant_recipe_sha256"] = candidate_digest
    if pika_recipe is not None:
        recipe_payload["pika_recipe"] = pika_recipe
    recipe_sha256 = graph_hash(recipe_payload)

    validate_graph(graph)
    required_nodes = sorted({node["class_type"] for node in graph.values()})
    validated_against = None
    if object_info is not None:
        validated_against = validate_against_object_info(graph, parameter_map, object_info)

    model_identity = {
        "model_family": "MiniMax-H3",
        "pipeline": "mv",
        "definition": MV_WORKFLOW_DEFINITION,
        "generation_mode": "Ref2VA",
        "audio_lock_mode": lock_mode,
        "variant_id": variant,
        "variant_verified": variant in (None, "", INT8_VARIANT_ID),
        "accelerator_id": accelerator_id,
        "graph_version": compiler_version,
        "first_frame_guide_slot": guide_slot,
        "reference_slots": sorted(k for k in parameter_map if k.startswith("reference_") or k == "driving_audio"),
        "media_transfer_families": sorted(media_transfers),
        "video_only_output": True,
        "recipe_sha256": recipe_sha256,
        "low_vram_attention": effective_low_vram,
        **({"pika_recipe": pika_recipe} if pika_recipe is not None else {}),
        **({"context_windows": window.canonical_dict()} if window is not None else {}),
        **({"latent_hold": dict(hold)} if hold is not None else {}),
        **({"pinned_continuation": pinned_window.evidence(
            audio_policy="locked_pcm" if lock_mode == "latent_mask" else "generate",
        )} if pinned_window is not None else {}),
    }
    return CompiledWorkflow(
        graph=graph,
        parameter_map=parameter_map,
        media_transfers=media_transfers,
        required_nodes=required_nodes,
        mode="Ref2VA",
        checkpoint_id=checkpoint,
        variant_id=variant,
        accelerator_id=accelerator_id,
        second_pass=None,
        graph_sha256=graph_hash(graph),
        recipe_sha256=recipe_sha256,
        model_identity=model_identity,
        reference_counts={
            "image": image_count,
            "audio": 1 if lock_mode in {"latent_mask", "add_guide"} else 0,
            "video": video_count,
        },
        validated_against=validated_against,
        style_loras=normalized_loras,
        compiler_version=compiler_version,
        motion_loras=normalized_motion_loras,
    )
