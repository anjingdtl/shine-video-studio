"""Single authoritative Style LoRA registry, importer, discovery, and adjudicator.

Three Principles alignment (一套事实、一个裁决、一个执行者):
- One Fact: ``style_lora_assets`` persists immutable file/metadata identity
  only (``id/display_name/filename/storage_path/sha256/file_size_bytes/
  default_strength/trigger_word/origin``). Live ComfyUI visibility and runtime
  ``status`` are projected dynamically from disk + ``/object_info/LoraLoaderModelOnly``
  and never cached in SQLite.
- One Managed Storage Root: user-imported LoRAs are stored atomically under
  ``<comfyops_dir>/models/loras/shine_user/`` and exposed to both managed and
  adopted ComfyUI instances via ``<comfyops_dir>/setup/shine-style-loras.yaml``.
- One Adjudicator: ``evaluate_style_lora_selection()`` is the single gate
  shared by 7-stage package readiness/start, 4-stage snapshot/run, strategy
  validation, and Worker pre-submit verification.
- One Executor: ``import_style_lora()`` is the single import path for both
  multipart uploads and local-path imports.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO, Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from shine.comfy.graph_compiler import (
    FORBIDDEN_AUTO_MOTION_LORAS,
    INT8_VARIANT_ID,
    MAX_STYLE_LORAS,
    MOTION_LORA_TRIGGER_MAX_LENGTH,
    STYLE_LORA_STRENGTH_MAX,
    STYLE_LORA_STRENGTH_MIN,
    GraphCompileError,
    MotionLoraSpec,
    StyleLoraSpec,
    distinct_motion_loras,
    validate_style_lora_trigger_word,
)
from shine.comfyops.models import StyleLoraAsset
from shine.models import utcnow

REALISM_LORA_ID = "h3-realism-people"
REALISM_LORA_DISPLAY_NAME = "电影化写实 LoRA (H3 Realism)"
REALISM_LORA_FILENAME = "h3-realism-people-t2v-i2v-r2v.safetensors"
REALISM_LORA_SUBDIR = "MiniMax-H3"
H3_LORA_BASE = "minimax_h3"
IMAGE_LORA_BASE = "qwen_image_21"
KREA_IMAGE_LORA_BASE = "krea2"
IMAGE_LORA_BASES = frozenset({IMAGE_LORA_BASE, KREA_IMAGE_LORA_BASE})
StyleLoraBase = Literal["minimax_h3", "qwen_image_21", "krea2"]
TriggerPosition = Literal["prefix", "suffix"]

MAX_SAFETENSORS_HEADER_BYTES = 32 * 1024 * 1024  # 32 MiB anti-DoS cap
_COPY_CHUNK_BYTES = 1024 * 1024
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

#: Stat-keyed SHA-256 cache for on-disk LoRA integrity checks.
#: Keyed by ``(resolved_path, mtime_ns, size)`` so any modification or tampering
#: on disk invalidates the entry immediately and re-hashes the file.
_LORA_HASH_CACHE: dict[tuple[str, int, int], str] = {}

# Not in the generic prompt/shot preset catalog. Only the trusted MV-segment context may use these.
MV_DANCE_PRESETS: dict[str, tuple[tuple[str, float], ...]] = {
    "mv_dance_v1_groove": (("groove", 0.85),),
    "mv_dance_v1_beat": (("beat", 0.80),),
    "mv_dance_v1_combo": (("groove", 0.85), ("beat", 0.80)),
}


class StyleLoraError(ValueError):
    """Domain error raised by the single Style LoRA executor/adjudicator."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 409,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details = details or {}


@dataclass(frozen=True)
class ImageStyleLoraSpec(StyleLoraSpec):
    """Frozen image prompt metadata, without changing the H3 contract or hashes."""

    negative_trigger_word: str = ""
    trigger_position: str = "suffix"

    def canonical_dict(self) -> dict[str, Any]:
        return {
            **super().canonical_dict(),
            "negative_trigger_word": self.negative_trigger_word,
            "trigger_position": self.trigger_position,
        }


@lru_cache(maxsize=1)
def image_lora_presets() -> dict[str, Any]:
    from shine.comfyops.deployment import REPO_ROOT

    return json.loads((REPO_ROOT / "config" / "image_lora_presets.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def h3_motion_lora_presets() -> dict[str, Any]:
    """Single source of truth for specialized H3 camera/combat motion LoRA routing."""
    from shine.comfyops.deployment import REPO_ROOT

    return json.loads((REPO_ROOT / "config" / "h3_motion_lora_presets.json").read_text(encoding="utf-8"))


def _read_safetensors_metadata(path: Path) -> dict[str, Any]:
    try:
        file_size = path.stat().st_size
        if file_size < 10:
            return {}
        with path.open("rb") as stream:
            len_bytes = stream.read(8)
            if len(len_bytes) != 8:
                return {}
            (header_len,) = struct.unpack("<Q", len_bytes)
            if header_len < 2 or header_len > MAX_SAFETENSORS_HEADER_BYTES or 8 + header_len > file_size:
                return {}
            header = json.loads(stream.read(header_len).decode("utf-8"))
        meta = header.get("__metadata__") if isinstance(header, dict) else None
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError, struct.error):
        return {}


def extract_safetensors_trigger_caption(path: Path) -> str:
    """Read the full trigger caption from safetensors ``__metadata__.ss_tag_frequency``."""
    meta = _read_safetensors_metadata(path)
    raw_freq = meta.get("ss_tag_frequency")
    if not raw_freq:
        return ""
    if isinstance(raw_freq, str):
        try:
            freq_obj = json.loads(raw_freq)
        except json.JSONDecodeError:
            freq_obj = None
    elif isinstance(raw_freq, Mapping):
        freq_obj = raw_freq
    else:
        freq_obj = None
    if not isinstance(freq_obj, Mapping):
        return ""

    scored: list[tuple[int, str]] = []

    def _collect(node: Mapping[str, Any]) -> None:
        for key, val in node.items():
            if isinstance(val, Mapping):
                _collect(val)
            elif isinstance(val, int | float) and not isinstance(val, bool):
                cleaned = " ".join(str(key).split()).strip()
                if cleaned:
                    scored.append((int(val), cleaned))

    _collect(freq_obj)
    if not scored:
        return ""
    scored.sort(key=lambda item: (-item[0], -len(item[1]), item[1]))
    caption = scored[0][1]
    caption = "".join(ch for ch in caption if 0x20 <= ord(ch) <= 0x7E and ch not in "<>")
    caption = " ".join(caption.split()).strip()
    return caption[:MOTION_LORA_TRIGGER_MAX_LENGTH].strip()


def _motion_lora_search_roots(
    db: Session | None,
    settings: Any | None,
    search_roots: Sequence[Path | str] | None = None,
) -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(candidate: Path | str | None) -> None:
        if candidate is None:
            return
        try:
            resolved = Path(candidate).resolve()
        except OSError:
            return
        key = str(resolved).casefold()
        if key not in seen and resolved.is_dir():
            seen.add(key)
            roots.append(resolved)

    if search_roots is not None:
        for item in search_roots:
            _add(item)
        return roots

    for root in _known_lora_roots(db, settings, include_probe_roots=False):
        _add(root)
    return roots


def _find_specialized_motion_lora_file(
    stem: str,
    roots: Sequence[Path],
    forbidden_names: set[str],
) -> tuple[Path, str] | None:
    target_filename = f"{stem}.safetensors".casefold()
    if stem.casefold() in forbidden_names or target_filename in forbidden_names:
        return None
    for root in roots:
        try:
            for candidate in sorted(root.rglob("*.safetensors")):
                if not candidate.is_file() or candidate.is_symlink():
                    continue
                if candidate.name.casefold() != target_filename:
                    continue
                if candidate.name.casefold() in forbidden_names or candidate.stem.casefold() in forbidden_names:
                    return None
                rel = str(candidate.relative_to(root))
                return candidate, rel
        except OSError:
            continue
    return None


def _motion_lora_file(name: str, roots: Sequence[Path]) -> Path | None:
    relative = Path(name)
    if not relative.parts or relative.anchor or ".." in relative.parts:
        return None
    matches = set()
    for root in roots:
        candidate = root / relative
        try:
            if candidate.resolve() == candidate and candidate.is_file():
                matches.add(candidate)
        except OSError:
            continue
    return next(iter(matches)) if len(matches) == 1 else None


def _motion_preset_key(motion_intent: str | Mapping[str, str] | None, explicit_preset: str) -> str:
    """One decision for strategy projection and freeze. Never classify free-form prompts or lyrics."""
    catalog = h3_motion_lora_presets()
    if explicit_preset == "none" or catalog.get("policy") != "specialized_only_fallback_native":
        return ""
    presets = catalog.get("presets") or {}
    if explicit_preset != "auto":
        return explicit_preset if presets.get(explicit_preset, {}).get("loras") else ""
    values = (
        [motion_intent.get(key) for key in ("motion_intent", "move", "movement", "camera_setup")]
        if isinstance(motion_intent, Mapping) else [motion_intent]
    )
    for value in values:
        key = str(value or "").strip().lower()
        preset = presets.get(key)
        if preset and preset.get("loras") and not preset.get("explicit_only"):
            return key
    return ""


def has_specialized_motion_lora_intent(
    motion_intent: str | Mapping[str, str] | None,
    *, explicit_preset: str = "auto",
) -> bool:
    """Return True when ``motion_intent`` matches a configured specialized H3 motion LoRA preset."""
    return bool(_motion_preset_key(motion_intent, explicit_preset))


def resolve_h3_motion_loras(
    motion_intent: str | Mapping[str, str] | None,
    *,
    settings: Any | None = None,
    db: Session | None = None,
    search_roots: Sequence[Path | str] | None = None,
    variant_id: str = INT8_VARIANT_ID,
    explicit_preset: str = "auto",
    generation_mode: str = "Ref2VA",
    object_info: dict[str, Any] | None = None,
) -> tuple[MotionLoraSpec, ...]:
    """Resolve specialized H3 camera/combat motion LoRAs for an explicit shot intent.

    Policy (specialized > native fallback > banned generic Jojocodex):
    - Ordinary shots with no specialized intent mount 0 motion LoRAs.
    - ``camera_motion_h3_lora_v1_3000_pruned`` is never auto-mounted.
    - Strictly independent from 2.13.0 image-only director style convergence.
    - Missing/uninstalled safetensors silently fall back to native H3 (empty tuple),
      never raising or blocking production.
    """
    if variant_id != INT8_VARIANT_ID or generation_mode != "Ref2VA":
        return ()
    intent = _motion_preset_key(motion_intent, explicit_preset)
    if not intent:
        return ()
    catalog = h3_motion_lora_presets()
    entries = catalog["presets"][intent]["loras"]

    forbidden = {str(n).casefold() for n in (catalog.get("forbidden_auto_loras") or ())} | {
        n.casefold() for n in FORBIDDEN_AUTO_MOTION_LORAS
    }
    roots = _motion_lora_search_roots(db, settings, search_roots=search_roots)
    if not roots:
        return ()

    resolved_specs: list[MotionLoraSpec] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        stem = str(entry.get("stem") or "").strip()
        if not stem:
            continue
        found = _find_specialized_motion_lora_file(stem, roots, forbidden)
        if found is None or _motion_lora_file(found[1], roots) != found[0]:
            if entry.get("required", True):
                return ()
            continue
        path, rel_name = found
        if object_info is not None and rel_name not in (extract_comfy_lora_names(object_info) or ()):
            if entry.get("required", True):
                return ()
            continue
        try:
            digest_sha = _validated_lora_sha256(path)
        except (StyleLoraError, OSError):
            if entry.get("required", True):
                return ()
            continue
        trigger_word = ""
        if str(entry.get("trigger_source") or "").strip().lower() == "safetensors_ss_tag_frequency":
            trigger_word = extract_safetensors_trigger_caption(path)
        resolved_specs.append(
            MotionLoraSpec(
                lora_id=str(entry.get("lora_id") or stem),
                lora_name=rel_name,
                sha256=digest_sha,
                strength_model=round(float(entry.get("strength_model", 1.0)), 4),
                trigger_word=trigger_word,
                intent=intent,
            )
        )
    return tuple(resolved_specs)


def _validated_lora_sha256(path: Path) -> str:
    """Reuse validated bytes across read projections; changed stat invalidates the existing digest cache."""
    stat = path.stat()
    key = (f"validated:{path.resolve()}", stat.st_mtime_ns, stat.st_size)
    digest = _LORA_HASH_CACHE.get(key)
    if digest is None:
        digest, _size = _validate_safetensors_and_hash(path)
        if len(_LORA_HASH_CACHE) >= 256:
            _LORA_HASH_CACHE.clear()
        _LORA_HASH_CACHE[key] = digest
    return digest


def validate_motion_lora_preset(value: str) -> str:
    if value not in {"auto", "none", *h3_motion_lora_presets().get("presets", {})}:
        raise ValueError("MOTION_LORA_PRESET_UNKNOWN")
    return value


def project_h3_motion_loras(
    motion_intent: str | Mapping[str, str] | None, *, explicit_preset: str = "auto",
    generation_mode: str = "Ref2VA", variant_id: str = INT8_VARIANT_ID,
    db: Session | None = None, settings: Any = None, object_info: dict[str, Any] | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    mv_segment: bool = False,
) -> dict[str, Any]:
    """Resolve exactly one motion choice. Explicit MV Dance never silently falls back."""
    if mv_segment and explicit_preset in MV_DANCE_PRESETS:
        specs = resolve_mv_dance_loras(settings, explicit_preset)
        selected = distinct_motion_loras(specs, style_loras)
        return {
            "preset": explicit_preset, "resolved_preset": explicit_preset,
            "motion_loras": [spec.canonical_dict() for spec in selected],
            "style_deduplicated_ids": [spec.lora_id for spec in specs if spec not in selected],
            "fallback_reason": "同一权重只按已选风格强度加载一次。" if len(specs) != len(selected) else None,
        }
    specs = resolve_h3_motion_loras(
        motion_intent, explicit_preset=explicit_preset, generation_mode=generation_mode,
        variant_id=variant_id, db=db, settings=settings, object_info=object_info,
    )
    intended = has_specialized_motion_lora_intent(motion_intent, explicit_preset=explicit_preset)
    selected = distinct_motion_loras(specs, style_loras)
    reason = None
    if len(selected) < len(specs):
        reason = "与风格 LoRA 重复的权重只按风格强度加载一次。"
    elif intended and not specs:
        if generation_mode != "Ref2VA":
            reason = f"本镜使用 {generation_mode}，Motion LoRA 仅用于 Ref2VA + INT8，已回退原生 H3。"
        elif variant_id != INT8_VARIANT_ID:
            reason = "本镜使用非 INT8 变体，Motion LoRA 未挂载，已回退原生 H3。"
        else:
            reason = "所需 Motion LoRA 缺失、不可读或暂未被 ComfyUI 发现，已回退原生 H3。"
    return {
        "preset": explicit_preset,
        "resolved_preset": selected[0].intent if selected else None,
        "motion_loras": [spec.canonical_dict() for spec in selected],
        "fallback_reason": reason,
    }


def _mv_dance_packages(base: Path) -> dict[str, Path]:
    from shine.comfyops.deployment import MV_DANCE_COMPONENTS

    return {cid: base / "isolated-packages" / cid for cid in MV_DANCE_COMPONENTS}


def _mv_dance_catalog_entry(kind: str) -> tuple[str, dict]:
    from shine.comfyops.deployment import MV_DANCE_CATALOGS, load_deployment_catalog

    row = load_deployment_catalog(MV_DANCE_CATALOGS[f"mv_dance_{kind}"])["components"][0]
    return row["component_id"], row["files"][0]


def resolve_mv_dance_loras(settings: Any, preset: str) -> tuple[MotionLoraSpec, ...]:
    """Use the same installed bytes exposed to the existing Comfy motion loader."""
    base = _comfyops_dir(settings)
    roots = _mv_dance_packages(base) if base is not None else {}
    specs = []
    for kind, strength in MV_DANCE_PRESETS[preset]:
        cid, item = _mv_dance_catalog_entry(kind)
        filename = item["relative_path"]
        root = roots.get(cid)
        path = _motion_lora_file(filename, [root]) if root is not None else None
        if path is None:
            raise StyleLoraError(
                "MV_DANCE_MODEL_MISSING", "所选舞蹈模型未就绪。请在舞蹈导演整备该件，或保留当前配方仅编舞。",
                http_status=409, details={"component_id": cid, "capability": f"mv_dance_{kind}"},
            )
        if path.stat().st_size != item["size"] or _validated_lora_sha256(path) != item["sha256"]:
            raise StyleLoraError(
                "LORA_HASH_MISMATCH", "受管舞蹈模型与固定来源不符；请通过原整备重新核验。",
                details={"component_id": cid},
            )
        specs.append(MotionLoraSpec(cid, filename, item["sha256"], strength, intent=preset))
    return tuple(specs)


def list_h3_motion_lora_presets(
    db: Session, settings: Any, *, object_info: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Project the presets from the routing catalog and installed bytes; never write a ledger."""
    from shine.comfyops.deployment import H3_MOTION_LORA_CATALOG, load_deployment_catalog

    managed_stems = {
        Path(item["relative_path"]).stem
        for row in load_deployment_catalog(H3_MOTION_LORA_CATALOG)["components"] for item in row["files"]
    }
    rows = []
    for preset_id, preset in h3_motion_lora_presets()["presets"].items():
        projection = project_h3_motion_loras(
            None, explicit_preset=preset_id, db=db, settings=settings, object_info=object_info,
        )
        resolved_ids = {item["lora_id"] for item in projection["motion_loras"]}
        rows.append({
            "id": preset_id, "display_name": preset["display_name"],
            "description": preset.get("description", ""), "explicit_only": bool(preset.get("explicit_only")),
            "status": "READY" if projection["motion_loras"] else "NATIVE_FALLBACK",
            "visibility_checked": object_info is not None,
            "loras": [
                {**entry, "download_managed": entry["stem"] in managed_stems,
                 "ready": entry["lora_id"] in resolved_ids}
                for entry in preset["loras"]
            ],
            **projection,
        })
    return rows


def apply_motion_lora_triggers(prompt: str, specs: Sequence[MotionLoraSpec | Mapping[str, Any]]) -> str:
    """Attach frozen captions to the visual section without rewriting source text or audio."""
    triggers = dict.fromkeys(
        str(spec.get("trigger_word") or "") if isinstance(spec, Mapping) else spec.trigger_word
        for spec in specs
    )
    caption = ", ".join(trigger for trigger in triggers if trigger)
    if not caption:
        return prompt
    visual, separator, audio = prompt.rpartition("\n\noverall_soundscape:\n")
    if not separator:
        if prompt.rstrip().endswith(caption):
            return prompt
        marker = re.search(r"(?m)^overall_soundscape:", prompt)
        if marker:
            return f"{prompt[:marker.start()].rstrip()}\n{caption}\n\n{prompt[marker.start():]}"
        return f"{prompt.rstrip()}\n{caption}"
    if visual.endswith("\n" + caption):
        return prompt
    return f"{visual}\n{caption}{separator}{audio}"


def verify_frozen_motion_loras(
    db: Session, settings: Any, specs: Sequence[MotionLoraSpec], *, object_info: dict[str, Any],
) -> None:
    """Verify the frozen choice against the selected installation without rerouting it."""
    roots = _motion_lora_search_roots(db, settings)
    base = _comfyops_dir(settings)
    dance_roots = _mv_dance_packages(base) if base is not None else {}
    visible = set(extract_comfy_lora_names(object_info) or ())
    for spec in specs:
        selected_roots = [dance_roots[spec.lora_id]] if spec.lora_id in dance_roots else roots
        path = _motion_lora_file(spec.lora_name, selected_roots)
        if path is None or spec.lora_name not in visible:
            raise StyleLoraError(
                "LORA_NOT_VISIBLE_IN_COMFYUI", "冻结的专用 Motion LoRA 已无法从本机受管渲染器读取。",
                details={"lora_id": spec.lora_id},
            )
        sha, _size = _validate_safetensors_and_hash(path)
        if sha != spec.sha256:
            raise StyleLoraError(
                "LORA_HASH_MISMATCH", "冻结的专用 Motion LoRA 文件内容已变化。",
                details={"lora_id": spec.lora_id},
            )


def _image_lora_components() -> list[dict]:
    from shine.comfyops.deployment import CHARACTER_SHEET_CATALOG, IMAGE_LORA_CATALOG, load_deployment_catalog

    components: list[dict] = []
    seen: set[str] = set()
    for catalog_name in (IMAGE_LORA_CATALOG, CHARACTER_SHEET_CATALOG):
        for row in load_deployment_catalog(catalog_name)["components"]:
            cid = str(row.get("component_id") or "")
            if cid and cid not in seen:
                seen.add(cid)
                components.append(row)
    return components


def _image_package_lora_roots(base: Path) -> list[Path]:
    from shine.comfyops.deployment import ALL_IMAGE_LORA_COMPONENTS

    return [base / "isolated-packages" / cid for cid in ALL_IMAGE_LORA_COMPONENTS]


def _motion_package_lora_roots(base: Path) -> list[Path]:
    return list(dict.fromkeys(
        base / "isolated-packages" / entry["lora_id"]
        for preset in h3_motion_lora_presets()["presets"].values() for entry in preset["loras"]
    ))


def _comfyops_dir(settings: Any) -> Path | None:
    if settings is None:
        return None
    raw = getattr(settings, "comfyops_dir", None)
    if raw is not None:
        return Path(raw).resolve()
    data_dir = getattr(settings, "data_dir", None)
    if data_dir is not None:
        from shine.comfyops.storage import storage_root

        return storage_root(Path(data_dir)).resolve()
    return None


def managed_loras_root(settings: Any) -> Path:
    base = _comfyops_dir(settings)
    if base is None:
        raise StyleLoraError(
            "MANAGED_INSTANCE_NOT_CONFIGURED",
            "未配置受管模型目录，无法管理风格 LoRA。",
            http_status=409,
        )
    return (base / "models" / "loras").resolve()


def managed_user_loras_dir(settings: Any) -> Path:
    return (managed_loras_root(settings) / "shine_user").resolve()


def style_lora_extra_paths_file(settings: Any) -> Path | None:
    base = _comfyops_dir(settings)
    if base is None:
        return None
    return (base / "setup" / "shine-style-loras.yaml").resolve()


def ensure_style_lora_extra_paths_config(settings: Any) -> Path | None:
    """Expose ``<comfyops_dir>/models/loras`` to both managed and adopted ComfyUI."""
    cfg_path = style_lora_extra_paths_file(settings)
    if cfg_path is None:
        return None
    loras_root = managed_loras_root(settings)
    user_dir = managed_user_loras_dir(settings)
    user_dir.mkdir(parents=True, exist_ok=True)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    from shine.comfyops.installer import durable_json

    roots = list(dict.fromkeys([
        loras_root, *_image_package_lora_roots(cfg_path.parents[1]),
        *_motion_package_lora_roots(cfg_path.parents[1]),
        *(root for root in _mv_dance_packages(cfg_path.parents[1]).values() if root.is_dir()),
    ]))
    payload = {"shine_style_loras": {"loras": "\n".join(map(str, roots))}}
    try:
        if json.loads(cfg_path.read_text(encoding="utf-8")) == payload:
            return cfg_path
    except (OSError, ValueError):
        pass
    durable_json(cfg_path, payload)
    return cfg_path


def _validate_safetensors_and_hash(path: Path) -> tuple[str, int]:
    """Validate `.safetensors` extension, header structure, and stream-hash bytes."""
    if path.suffix.lower() != ".safetensors":
        raise StyleLoraError(
            "LORA_INVALID_EXTENSION",
            f"仅支持 .safetensors 格式的风格 LoRA 文件（收到 {path.suffix or '无后缀'}）。",
            http_status=422,
            details={"filename": path.name},
        )
    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise StyleLoraError(
            "LORA_FILE_MISSING",
            f"无法读取 LoRA 文件：{path.name}",
            http_status=409,
            details={"filename": path.name},
        ) from exc

    if file_size < 10:
        raise StyleLoraError(
            "LORA_CORRUPT_HEADER",
            f"LoRA 文件「{path.name}」过小，不是合法的 safetensors 文件。",
            http_status=422,
            details={"filename": path.name, "size": file_size},
        )

    hasher = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            len_bytes = stream.read(8)
            if len(len_bytes) != 8:
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」缺少 safetensors 文件头长度。",
                    http_status=422,
                )
            hasher.update(len_bytes)
            (header_len,) = struct.unpack("<Q", len_bytes)
            if header_len < 2 or header_len > MAX_SAFETENSORS_HEADER_BYTES or 8 + header_len > file_size:
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」safetensors 文件头长度非法（{header_len} 字节）。",
                    http_status=422,
                    details={"header_length": header_len, "file_size": file_size},
                )
            header_raw = stream.read(header_len)
            if len(header_raw) != header_len:
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」safetensors 文件头截断。",
                    http_status=422,
                )
            hasher.update(header_raw)
            try:
                header = json.loads(header_raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」safetensors JSON 头无法解析。",
                    http_status=422,
                ) from exc
            if not isinstance(header, dict):
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」safetensors 头格式不是对象。",
                    http_status=422,
                )
            data_bytes = file_size - 8 - header_len
            tensor_entries = 0
            for key, meta in header.items():
                if key == "__metadata__":
                    if not isinstance(meta, dict):
                        raise StyleLoraError(
                            "LORA_CORRUPT_HEADER",
                            f"LoRA 文件「{path.name}」__metadata__ 格式非法。",
                            http_status=422,
                        )
                    continue
                if not isinstance(meta, dict):
                    raise StyleLoraError(
                        "LORA_CORRUPT_HEADER",
                        f"LoRA 文件「{path.name}」张量头条目格式非法。",
                        http_status=422,
                    )
                offsets = meta.get("data_offsets")
                if (
                    "dtype" not in meta
                    or not isinstance(meta.get("shape"), list)
                    or not isinstance(offsets, list)
                    or len(offsets) != 2
                    or not all(isinstance(v, int) and not isinstance(v, bool) for v in offsets)
                    or offsets[0] < 0
                    or offsets[1] < offsets[0]
                    or offsets[1] > data_bytes
                ):
                    raise StyleLoraError(
                        "LORA_CORRUPT_HEADER",
                        f"LoRA 文件「{path.name}」张量偏移或结构校验失败。",
                        http_status=422,
                        details={"tensor": str(key)[:80]},
                    )
                tensor_entries += 1
            if tensor_entries == 0:
                raise StyleLoraError(
                    "LORA_CORRUPT_HEADER",
                    f"LoRA 文件「{path.name}」不包含任何模型权重张量。",
                    http_status=422,
                )
            while True:
                chunk = stream.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
    except StyleLoraError:
        raise
    except OSError as exc:
        raise StyleLoraError(
            "LORA_CORRUPT_HEADER",
            f"读取 LoRA 文件「{path.name}」失败：{exc}",
            http_status=422,
        ) from exc

    return hasher.hexdigest(), int(file_size)


def _cached_file_sha256(path: Path) -> str:
    stat = path.stat()
    resolved = str(path.resolve())
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    # A previous header validation also read the entire file; never hash the same bytes twice.
    hit = _LORA_HASH_CACHE.get(key) or _LORA_HASH_CACHE.get((f"validated:{resolved}", *key[1:]))
    if hit is not None:
        return hit
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if len(_LORA_HASH_CACHE) >= 256:
        _LORA_HASH_CACHE.clear()
    _LORA_HASH_CACHE[key] = digest
    return digest


def _validate_strength(value: float | int) -> float:
    try:
        strength = float(value)
    except (TypeError, ValueError) as exc:
        raise StyleLoraError(
            "STYLE_LORA_STRENGTH_OUT_OF_RANGE",
            "风格 LoRA 权重必须是数字。",
            http_status=422,
        ) from exc
    if (
        not math.isfinite(strength)
        or strength < STYLE_LORA_STRENGTH_MIN
        or strength > STYLE_LORA_STRENGTH_MAX
    ):
        raise StyleLoraError(
            "STYLE_LORA_STRENGTH_OUT_OF_RANGE",
            f"风格 LoRA 权重必须在 [{STYLE_LORA_STRENGTH_MIN}, {STYLE_LORA_STRENGTH_MAX}] 之间。",
            http_status=422,
            details={"strength": value},
        )
    return round(strength, 4)


def _validate_trigger(value: str | None, base_model: StyleLoraBase = H3_LORA_BASE) -> str:
    if base_model in IMAGE_LORA_BASES:
        raw = str(value or "")
        if len(raw) > 500 or (raw and not raw.isprintable()):
            raise StyleLoraError(
                "STYLE_LORA_TRIGGER_INVALID", "生图 LoRA 触发词须为 500 字符以内的可打印文本。",
                http_status=422,
            )
        return raw.strip()
    try:
        return validate_style_lora_trigger_word(value)
    except GraphCompileError as exc:
        raise StyleLoraError(
            exc.code,
            exc.message,
            http_status=422,
            details=exc.details,
        ) from exc


def _validate_base_model(asset: StyleLoraAsset, base_model: StyleLoraBase) -> None:
    if asset.base_model != base_model:
        raise StyleLoraError(
            "LORA_BASE_MODEL_MISMATCH", f"风格 LoRA「{asset.display_name}」不适用于 {base_model}。",
            details={"lora_id": asset.id, "expected": base_model, "actual": asset.base_model},
        )


def _sanitize_lora_filename(filename: str) -> str:
    base = Path(str(filename or "").replace("\\", "/")).name
    stem = Path(base).stem
    safe_stem = _SAFE_FILENAME_RE.sub("_", stem).strip("._-") or "style_lora"
    return f"{safe_stem[:120]}.safetensors"


def _known_lora_roots(
    db: Session | None, settings: Any | None, base_model: StyleLoraBase = H3_LORA_BASE,
    *, include_probe_roots: bool = True,
) -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(candidate: Path | None) -> None:
        if candidate is None:
            return
        try:
            resolved = candidate.resolve()
        except OSError:
            return
        key = str(resolved).casefold()
        if key not in seen and resolved.is_dir():
            seen.add(key)
            roots.append(resolved)

    base = _comfyops_dir(settings)
    if base is not None:
        _add(base / "models" / "loras")
        if base_model == IMAGE_LORA_BASE:
            for path in _image_package_lora_roots(base):
                _add(path)
        elif base_model == H3_LORA_BASE:
            _add(base / "isolated-packages" / "minimax-h3-lora")
            for path in _motion_package_lora_roots(base):
                _add(path)

    if db is not None:
        try:
            from shine.comfyops.existing_installation import declared_model_family_roots, model_family_directories
            from shine.comfyops.setup_summary import resolve_installation

            sel = resolve_installation(db, settings).get("selected") or {}
            root_val = sel.get("root")
            if root_val and not sel.get("is_mock"):
                inst_root = Path(str(root_val))
                models_dir = inst_root / "models"
                declared = declared_model_family_roots(inst_root)
                for directory in model_family_directories(models_dir, "loras", declared):
                    _add(directory)
        except Exception:  # noqa: BLE001 - best-effort root discovery
            pass

    if include_probe_roots:
        for probe_root in getattr(settings, "comfy_probe_roots", ()) or ():
            _add(Path(str(probe_root)) / "models" / "loras")

    return roots


def _find_realism_lora_on_disk(db: Session | None, settings: Any | None) -> Path | None:
    target_lower = REALISM_LORA_FILENAME.lower()
    for root in _known_lora_roots(db, settings):
        direct = root / REALISM_LORA_SUBDIR / REALISM_LORA_FILENAME
        if direct.is_file() and direct.resolve() == direct:
            return direct
        # Also handle case variations (e.g. Minimax-H3 vs MiniMax-H3) or flat package layout.
        for child in root.iterdir():
            if child.is_dir() and child.name.lower() == REALISM_LORA_SUBDIR.lower():
                candidate = child / REALISM_LORA_FILENAME
                if candidate.is_file() and candidate.resolve() == candidate:
                    return candidate
            elif child.is_file() and child.name.lower() == target_lower and child.resolve() == child:
                return child
    return None


def _insert_discovered_lora_idempotent(
    db: Session,
    values: Mapping[str, Any],
    *,
    sha256: str,
    fallback_id: str,
) -> StyleLoraAsset | None:
    """Insert a discovered LoRA row idempotently under SQLite id/sha256 unique constraints."""
    db.execute(sqlite_insert(StyleLoraAsset).values(**values).on_conflict_do_nothing())
    return (
        db.scalar(select(StyleLoraAsset).where(StyleLoraAsset.sha256 == sha256))
        or db.get(StyleLoraAsset, fallback_id)
    )


def sync_discovered_loras(
    db: Session, settings: Any | None, *, base_model: StyleLoraBase = H3_LORA_BASE,
) -> list[StyleLoraAsset]:
    """Register built-in LoRAs idempotently using the same content-keyed ledger."""
    if base_model == IMAGE_LORA_BASE:
        return _sync_image_package_loras(db, settings)
    if base_model == KREA_IMAGE_LORA_BASE:
        return []  # Krea LoRAs must be registered explicitly with their base model.
    found = _find_realism_lora_on_disk(db, settings)
    if found is None:
        return []
    try:
        sha256, size_bytes = _validated_lora_sha256(found), found.stat().st_size
    except (StyleLoraError, OSError):
        return []

    existing = db.scalar(select(StyleLoraAsset).where(StyleLoraAsset.sha256 == sha256))
    if existing is not None:
        return [existing]

    by_id = db.get(StyleLoraAsset, REALISM_LORA_ID)
    if by_id is not None:
        return [by_id]

    row = _insert_discovered_lora_idempotent(
        db,
        {
            "id": REALISM_LORA_ID,
            "display_name": REALISM_LORA_DISPLAY_NAME,
            "filename": found.name,
            "storage_path": str(found.resolve()),
            "sha256": sha256,
            "file_size_bytes": size_bytes,
            "default_strength": 0.65,
            "trigger_word": "",
            "origin": "discovered",
        },
        sha256=sha256,
        fallback_id=REALISM_LORA_ID,
    )
    return [row] if row is not None else []


def _sync_image_package_loras(db: Session, settings: Any | None) -> list[StyleLoraAsset]:
    from shine.comfyops.verification_receipts import directory_files, file_digest, load_receipt

    base = _comfyops_dir(settings)
    if base is None:
        return []
    package_root = base / "isolated-packages"
    user_root = managed_user_loras_dir(settings)
    user_paths = sorted(user_root.glob("*.safetensors"))
    rows = []
    for component in _image_lora_components():
        component_id = component["component_id"]
        pinned, = component["files"]
        sha256, size = pinned["sha256"], pinned["size"]
        row = db.scalar(select(StyleLoraAsset).where(StyleLoraAsset.sha256 == sha256))
        if row is not None:
            rows.append(row)
            if row.origin != "discovered" or Path(row.storage_path).is_file():
                continue
        package_path = package_root / component_id / pinned["relative_path"]
        receipt = load_receipt(db, variant_id=None, component_id=component_id) or {}
        recorded = ({entry["relative_path"]: entry for entry in receipt["files"]}
                    if receipt.get("directory") == str(package_path.parent) else {})
        for path in (package_path, *user_paths):
            if path == package_path:
                proof = directory_files(path.parent, component, recorded=recorded, cache_dir=package_root / ".cache")
            else:
                proof = file_digest(path, sha256, size, cache_dir=package_root / ".cache")
            if not proof["verified"]:
                continue
            if row is None:
                row = _insert_discovered_lora_idempotent(
                    db,
                    {
                        "id": component_id,
                        "base_model": IMAGE_LORA_BASE,
                        "filename": path.name,
                        "storage_path": str(path.resolve()),
                        "sha256": sha256,
                        "file_size_bytes": size,
                        "origin": "discovered",
                        **image_lora_presets()["loras"][component_id],
                    },
                    sha256=sha256,
                    fallback_id=component_id,
                )
                if row is not None:
                    rows.append(row)
            else:
                row.storage_path = str(path.resolve())
                row.filename = path.name
            break
    if rows:
        ensure_style_lora_extra_paths_config(settings)
        db.flush()
    return rows


def import_style_lora(
    db: Session,
    settings: Any,
    *,
    local_path: str | Path | None = None,
    upload_filename: str | None = None,
    upload_stream: BinaryIO | None = None,
    display_name: str | None = None,
    default_strength: float = 0.65,
    trigger_word: str = "",
    base_model: StyleLoraBase = H3_LORA_BASE,
    negative_trigger_word: str = "",
    trigger_position: TriggerPosition = "suffix",
    actor: str = "local-user",
) -> tuple[StyleLoraAsset, bool]:
    """Single import executor for both multipart file uploads and local-path imports."""
    strength = _validate_strength(default_strength)
    trigger = _validate_trigger(trigger_word, base_model)
    negative = _validate_trigger(negative_trigger_word, base_model)

    if local_path is not None and upload_stream is not None:
        raise StyleLoraError(
            "LORA_IMPORT_AMBIGUOUS",
            "请仅选择一种导入方式（上传文件或本地路径）。",
            http_status=422,
        )
    if local_path is None and upload_stream is None:
        raise StyleLoraError(
            "LORA_IMPORT_INPUT_REQUIRED",
            "请提供 .safetensors 文件或本地文件路径。",
            http_status=422,
        )

    user_dir = managed_user_loras_dir(settings)
    user_dir.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    source_name = ""

    try:
        if local_path is not None:
            src = Path(str(local_path).strip())
            if not src.is_absolute() or (os.name == "nt" and str(src).startswith("\\\\")):
                raise StyleLoraError(
                    "LORA_FILE_MISSING",
                    "请提供本机绝对路径（不支持相对路径或网络 UNC 路径）。",
                    http_status=422,
                )
            if src.suffix.lower() != ".safetensors":
                raise StyleLoraError(
                    "LORA_INVALID_EXTENSION",
                    f"仅支持 .safetensors 格式的风格 LoRA 文件（收到 {src.suffix or '无后缀'}）。",
                    http_status=422,
                )
            if not src.is_file() or src.is_symlink():
                raise StyleLoraError(
                    "LORA_FILE_MISSING",
                    f"找不到指定的 LoRA 文件：{src}",
                    http_status=409,
                )
            source_name = src.name
            sha256, size_bytes = _validate_safetensors_and_hash(src)
        else:
            raw_name = Path(str(upload_filename or "style_lora.safetensors").replace("\\", "/")).name
            if Path(raw_name).suffix.lower() != ".safetensors":
                raise StyleLoraError(
                    "LORA_INVALID_EXTENSION",
                    f"仅支持 .safetensors 格式的风格 LoRA 文件（收到 {Path(raw_name).suffix or '无后缀'}）。",
                    http_status=422,
                )
            source_name = raw_name
            fd, tmp_name = tempfile.mkstemp(dir=user_dir, prefix=".tmp_lora_", suffix=".safetensors")
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as dst:
                while True:
                    chunk = upload_stream.read(_COPY_CHUNK_BYTES)  # type: ignore[union-attr]
                    if not chunk:
                        break
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            sha256, size_bytes = _validate_safetensors_and_hash(tmp_path)

        existing = db.scalar(select(StyleLoraAsset).where(StyleLoraAsset.sha256 == sha256))
        if existing is not None:
            _validate_base_model(existing, base_model)
            existing_path = Path(existing.storage_path)
            if existing_path.is_file() and _cached_file_sha256(existing_path) == sha256:
                ensure_style_lora_extra_paths_config(settings)
                return existing, True
            # Repopulate missing managed file atomically if previous file disappeared.
            if existing.origin == "imported" or base_model == IMAGE_LORA_BASE:
                target = existing_path if existing_path.parent.resolve() == user_dir else (
                    user_dir / _sanitize_lora_filename(existing.filename)
                )
                if local_path is not None:
                    _atomic_copy_file(Path(str(local_path).strip()), target)
                elif tmp_path is not None:
                    os.replace(tmp_path, target)
                    tmp_path = None
                existing.storage_path = str(target.resolve())
                existing.file_size_bytes = size_bytes
                existing.updated_at = utcnow()
                db.flush()
                ensure_style_lora_extra_paths_config(settings)
                return existing, True

        safe_name = _sanitize_lora_filename(source_name)
        target_path = (user_dir / safe_name).resolve()
        if target_path.exists():
            stem = target_path.stem
            target_path = (user_dir / f"{stem}_{sha256[:8]}.safetensors").resolve()

        if local_path is not None:
            _atomic_copy_file(Path(str(local_path).strip()), target_path)
        elif tmp_path is not None:
            os.replace(tmp_path, target_path)
            tmp_path = None

        ensure_style_lora_extra_paths_config(settings)
        if base_model == IMAGE_LORA_BASE:
            base_dir = _comfyops_dir(settings)
            if base_dir is not None:
                from shine.comfyops.verification_receipts import write_cache_sidecar

                write_cache_sidecar(
                    target_path,
                    sha256,
                    size_bytes,
                    cache_dir=base_dir / "isolated-packages" / ".cache",
                )
        clean_display = str(display_name or "").strip()[:160] or Path(source_name).stem[:160] or target_path.stem
        row = StyleLoraAsset(
            id=f"lora_{uuid4().hex[:12]}",
            display_name=clean_display,
            filename=source_name[:255],
            storage_path=str(target_path),
            sha256=sha256,
            file_size_bytes=size_bytes,
            default_strength=strength,
            trigger_word=trigger,
            base_model=base_model,
            negative_trigger_word=negative,
            trigger_position=trigger_position,
            origin="imported",
        )
        db.add(row)
        db.flush()

        from shine.services import add_audit

        add_audit(
            db,
            actor,
            "STYLE_LORA_IMPORTED",
            "style_lora",
            row.id,
            {
                "lora_id": row.id,
                "filename": row.filename,
                "sha256": row.sha256,
                "file_size_bytes": row.file_size_bytes,
                "origin": row.origin,
                "base_model": row.base_model,
            },
        )
        return row, False
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dst.parent, prefix=".tmp_lora_", suffix=".safetensors")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            while True:
                chunk = inp.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_path, dst)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def extract_comfy_lora_names(object_info: dict[str, Any] | None) -> list[str] | None:
    """Extract the live ``LoraLoaderModelOnly.lora_name`` enum list from ComfyUI ``object_info``."""
    if not isinstance(object_info, dict):
        return None
    node = object_info.get("LoraLoaderModelOnly")
    if not isinstance(node, dict):
        return None
    input_spec = node.get("input") or {}
    entry = (input_spec.get("required") or {}).get("lora_name") or (input_spec.get("optional") or {}).get("lora_name")
    if not isinstance(entry, list) or not entry:
        return None
    first = entry[0]
    if isinstance(first, list):
        return [str(item) for item in first if isinstance(item, str)]
    if first == "COMBO" and len(entry) > 1 and isinstance(entry[1], dict):
        options = entry[1].get("options")
        if isinstance(options, list):
            return [str(item) for item in options if isinstance(item, str)]
    return None


def probe_live_lora_object_info(
    db: Session | None, settings: Any | None, *, base_model: StyleLoraBase = H3_LORA_BASE,
) -> tuple[dict[str, Any] | None, bool]:
    """Read-only live probe of ``/object_info/LoraLoaderModelOnly`` without starting ComfyUI."""
    if settings is None:
        return None, False
    urls: list[str] = []

    def _add_url(raw: str | None) -> None:
        if not raw:
            return
        cleaned = str(raw).strip().rstrip("/")
        if cleaned and cleaned not in urls:
            urls.append(cleaned)

    if base_model in IMAGE_LORA_BASES:
        from shine.materialprep.runtime import load_config

        _add_url(load_config(settings).base_url)
    elif db is not None:
        try:
            from shine.comfyops.runtime_configuration import ACTIVE_KEY, resolve_runtime
            from shine.models import AppSetting

            if db.get(AppSetting, ACTIVE_KEY) is not None:
                resolved_settings = resolve_runtime(db, settings)
                _add_url(getattr(resolved_settings, "comfyui_base_url", None))
        except Exception:  # noqa: BLE001 - offline/unconfigured is not an error here
            pass

    if base_model == H3_LORA_BASE and getattr(settings, "render_provider", "mock") == "comfyui":
        _add_url(getattr(settings, "comfyui_base_url", None))

    if not urls:
        return None, False

    from shine.comfy.client import ComfyError, ComfyUIClient
    from shine.http_env import is_local_endpoint

    allow_remote = bool(getattr(settings, "allow_remote_comfyui", False))
    for base_url in urls:
        if not allow_remote and not is_local_endpoint(base_url):
            continue
        client = ComfyUIClient(base_url, timeout_s=1.2, max_retries=0)
        try:
            info = client.object_info_node("LoraLoaderModelOnly", timeout_s=1.2, max_retries=0)
            if isinstance(info, dict) and "LoraLoaderModelOnly" in info:
                return info, True
        except (ComfyError, ValueError):
            continue
    return None, False


def _canonical_relative_lora_name(storage_path: Path, lora_roots: list[Path]) -> str:
    try:
        resolved = storage_path.resolve()
    except OSError:
        resolved = storage_path
    for root in lora_roots:
        try:
            rel = resolved.relative_to(root.resolve())
            return str(rel)
        except ValueError:
            continue
    return storage_path.name


def _match_comfy_lora_name(
    asset: StyleLoraAsset,
    available_names: list[str],
    lora_roots: list[Path],
) -> str | None:
    if not available_names:
        return None
    norm_to_exact: dict[str, str] = {}
    for candidate in available_names:
        norm = candidate.replace("\\", "/").lstrip("/").casefold()
        norm_to_exact.setdefault(norm, candidate)

    rel = _canonical_relative_lora_name(Path(asset.storage_path), lora_roots)
    rel_norm = rel.replace("\\", "/").lstrip("/").casefold()
    if rel_norm in norm_to_exact:
        return norm_to_exact[rel_norm]

    suffix = f"/{rel_norm}"
    suffix_matches = [exact for norm, exact in norm_to_exact.items() if norm.endswith(suffix)]
    if len(suffix_matches) == 1:
        return suffix_matches[0]

    file_norm = Path(asset.storage_path).name.casefold()
    basename_matches = [
        exact
        for norm, exact in norm_to_exact.items()
        if norm == file_norm or norm.endswith(f"/{file_norm}")
    ]
    if len(basename_matches) == 1:
        return basename_matches[0]
    return None


def project_style_lora_asset(
    asset: StyleLoraAsset,
    *,
    available_names: list[str] | None,
    comfy_reachable: bool,
    lora_roots: list[Path],
) -> dict[str, Any]:
    """Compute live runtime projection (status + comfy_lora_name) without caching to SQLite."""
    disk_path = Path(asset.storage_path)
    comfy_name: str | None = None
    if not disk_path.is_file():
        status = "MISSING_FILE"
    else:
        try:
            actual_sha = _cached_file_sha256(disk_path)
        except OSError:
            actual_sha = ""
        if actual_sha != asset.sha256:
            status = "HASH_MISMATCH"
        elif comfy_reachable and available_names is not None:
            matched = _match_comfy_lora_name(asset, available_names, lora_roots)
            if matched is not None:
                status = "READY"
                comfy_name = matched
            else:
                status = "NEEDS_COMFY_REFRESH"
        else:
            status = "COMFY_UNREACHABLE"
            comfy_name = _canonical_relative_lora_name(disk_path, lora_roots)

    return {
        "id": asset.id,
        "display_name": asset.display_name,
        "filename": asset.filename,
        "storage_path": asset.storage_path,
        "sha256": asset.sha256,
        "file_size_bytes": int(asset.file_size_bytes),
        "default_strength": float(asset.default_strength),
        "base_model": asset.base_model,
        "trigger_word": asset.trigger_word or "",
        "negative_trigger_word": asset.negative_trigger_word or "",
        "trigger_position": asset.trigger_position,
        "origin": asset.origin,
        "usage_hint": (
            "真人电影或真人 MV 可选。作者提示词为 r34l1sm，可在挂载后手填。"
            "先与原生画面对比脸型、肤色和白衣；动画、演唱特写建议先不挂载。"
            if asset.id == REALISM_LORA_ID and asset.origin == "discovered" else None
        ),
        "comfy_lora_name": comfy_name,
        "status": status,
        "created_at": asset.created_at.isoformat() + "Z",
        "updated_at": asset.updated_at.isoformat() + "Z",
    }


def list_style_loras(
    db: Session,
    settings: Any | None,
    *,
    base_model: StyleLoraBase = H3_LORA_BASE,
    object_info: dict[str, Any] | None = None,
    probe_comfy: bool = True,
) -> dict[str, Any]:
    """Read one base model's ledger and project live ComfyUI visibility."""
    sync_discovered_loras(db, settings, base_model=base_model)
    lora_roots = _known_lora_roots(db, settings, base_model)
    if object_info is not None:
        comfy_reachable = True
        available_names = extract_comfy_lora_names(object_info)
    elif probe_comfy:
        live_info, comfy_reachable = probe_live_lora_object_info(db, settings, base_model=base_model)
        available_names = extract_comfy_lora_names(live_info) if live_info is not None else None
    else:
        comfy_reachable = False
        available_names = None

    rows = db.scalars(
        select(StyleLoraAsset).where(StyleLoraAsset.base_model == base_model)
        .order_by(StyleLoraAsset.origin.asc(), StyleLoraAsset.created_at.asc())
    ).all()
    items = [
        project_style_lora_asset(
            row,
            available_names=available_names,
            comfy_reachable=comfy_reachable,
            lora_roots=lora_roots,
        )
        for row in rows
    ]
    result = {
        "items": items,
        "comfy_reachable": comfy_reachable,
        "max_style_loras": MAX_STYLE_LORAS,
    }
    if base_model == IMAGE_LORA_BASE:
        by_hash = {row["sha256"]: row for row in items}
        component_assets = {
            component["component_id"]: by_hash.get(component["files"][0]["sha256"])
            for component in _image_lora_components()
        }

        def project_slot(slot: dict) -> dict:
            asset = component_assets[slot["component_id"]]
            return {**slot, "lora_id": asset["id"] if asset else None,
                    "status": asset["status"] if asset else "MISSING_FILE"}

        result["presets"] = [
            {**preset, **{key: [project_slot(slot) for slot in preset[key]]
                          for key in ("loras", "optional_loras")}}
            for preset in image_lora_presets()["presets"]
        ]
    return result


def freeze_image_lora_style(
    db: Session, settings: Any, selection: Sequence[Any] | None, preset_id: str | None,
) -> dict[str, Any]:
    """Resolve recipe defaults and freeze exactly the style this request will execute."""
    if not selection and not preset_id:
        return {}
    config = image_lora_presets()
    preset = next((row for row in config["presets"] if row["id"] == preset_id), None)
    if preset_id and preset is None:
        raise StyleLoraError("IMAGE_STYLE_PRESET_UNKNOWN", "找不到所选生图风格配方。", http_status=422)
    if preset is not None and not selection:
        components = {row["component_id"]: row for row in _image_lora_components()}
        selection = []
        for slot in preset["loras"]:
            component_id = slot["component_id"]
            sha = components[component_id]["files"][0]["sha256"]
            asset = db.scalar(select(StyleLoraAsset).where(StyleLoraAsset.sha256 == sha))
            selection.append({"lora_id": asset.id if asset else component_id, "sha256": sha,
                              "strength_model": slot["strength_model"]})
    specs = evaluate_style_lora_selection(db, settings, selection, base_model=IMAGE_LORA_BASE)
    return {
        "style_loras": [spec.canonical_dict() for spec in specs],
        "style_sampling": dict(preset["sampling"] if preset else config["custom_sampling"]),
        **({"style_preset": preset_id, "style_preset_snapshot": {
            key: preset[key] for key in ("id", "display_name", "positive_prompt", "negative_prompt")
        }} if preset else {}),
    }


def image_style_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {key: payload[key] for key in ("style_loras", "style_sampling", "style_preset", "style_preset_snapshot")
            if key in payload}


def resolve_live_image_loras(
    factory, settings, payload: Mapping[str, Any], *, object_info: dict, base_model: StyleLoraBase = IMAGE_LORA_BASE,
) -> tuple:
    """Before submit, resolve live ComfyUI names from the one frozen selection."""
    with factory() as db:
        return evaluate_style_lora_selection(
            db, settings, payload.get("style_loras"), base_model=base_model,
            object_info=object_info, frozen_image_metadata=True,
        )


def _extract_entry_fields(item: Any) -> tuple[str, str, str, float, str]:
    if isinstance(item, StyleLoraSpec):
        return (
            item.lora_id,
            item.lora_name,
            item.sha256,
            item.strength_model,
            item.trigger_word,
        )
    if isinstance(item, Mapping):
        return (
            str(item.get("lora_id") or "").strip(),
            str(item.get("lora_name") or "").strip(),
            str(item.get("sha256") or "").strip().lower(),
            item.get("strength_model", 0.65),
            str(item.get("trigger_word") or ""),
        )
    return (
        str(getattr(item, "lora_id", "") or "").strip(),
        str(getattr(item, "lora_name", "") or "").strip(),
        str(getattr(item, "sha256", "") or "").strip().lower(),
        getattr(item, "strength_model", 0.65),
        str(getattr(item, "trigger_word", "") or ""),
    )


def evaluate_style_lora_selection(
    db: Session | None,
    settings: Any | None,
    selection: Sequence[Any] | None,
    *,
    base_model: StyleLoraBase = H3_LORA_BASE,
    variant_id: str = INT8_VARIANT_ID,
    object_info: dict[str, Any] | None = None,
    frozen_image_metadata: bool = False,
) -> tuple[StyleLoraSpec, ...]:
    """Single authoritative adjudicator for style LoRA assembly across all gates.

    Called by strategy validation, 7-stage package readiness/start, 4-stage
    snapshot/run, and Worker pre-submit verification.  Returns an empty tuple
    with zero overhead or blockers when ``selection`` is empty.
    """
    entries = list(selection or ())
    if not entries:
        return ()
    if len(entries) > MAX_STYLE_LORAS:
        raise StyleLoraError(
            "STYLE_LORA_LIMIT_EXCEEDED",
            f"风格 LoRA 最多允许串联 {MAX_STYLE_LORAS} 个，当前选择了 {len(entries)} 个。",
            http_status=422,
            details={"count": len(entries), "limit": MAX_STYLE_LORAS},
        )
    if base_model == H3_LORA_BASE and (variant_id or INT8_VARIANT_ID) != INT8_VARIANT_ID:
        raise StyleLoraError(
            "VARIANT_LORA_UNSUPPORTED",
            f"模型变体 {variant_id} 暂不支持挂载风格 LoRA（V1 仅在 INT8 主线启用）。",
            http_status=409,
            details={"variant_id": variant_id},
        )

    # A typed H3 spec has already been selected and frozen. Do not rediscover
    # defaults or write the registry during GPU replay. The ledger, actual
    # file digest and currently visible alias are still checked below.
    frozen_h3 = base_model == H3_LORA_BASE and all(
        isinstance(item, StyleLoraSpec) and item.sha256 for item in entries
    )
    if db is not None and not frozen_h3 and not (base_model in IMAGE_LORA_BASES and frozen_image_metadata):
        sync_discovered_loras(db, settings, base_model=base_model)
    lora_roots = _known_lora_roots(db, settings, base_model)
    available_names = extract_comfy_lora_names(object_info) if object_info is not None else None

    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    resolved_specs: list[StyleLoraSpec] = []

    for item in entries:
        lora_id, _req_name, req_sha, raw_strength, raw_trigger = _extract_entry_fields(item)
        if not lora_id:
            raise StyleLoraError(
                "LORA_FILE_MISSING",
                "风格 LoRA 缺少 lora_id。",
                http_status=422,
            )
        if lora_id in seen_ids or (req_sha and req_sha in seen_hashes):
            raise StyleLoraError(
                "STYLE_LORA_DUPLICATE",
                f"风格 LoRA「{lora_id}」重复选择，同一套风格 LoRA 只允许挂载一次。",
                http_status=422,
                details={"lora_id": lora_id, "sha256": req_sha},
            )
        strength = _validate_strength(raw_strength) if base_model == H3_LORA_BASE else None

        if db is None:
            raise StyleLoraError(
                "LORA_FILE_MISSING",
                f"缺少风格 LoRA 数据库台账，无法校验「{lora_id}」。",
                http_status=409,
                details={"lora_id": lora_id},
            )
        asset = db.get(StyleLoraAsset, lora_id)
        if asset is None:
            raise StyleLoraError(
                "LORA_FILE_MISSING",
                f"风格 LoRA「{lora_id}」不存在或已从资产台账删除。",
                http_status=409,
                details={"lora_id": lora_id},
            )
        _validate_base_model(asset, base_model)
        if strength is None:
            strength = _validate_strength(asset.default_strength if raw_strength is None else raw_strength)
        if asset.sha256 in seen_hashes:
            raise StyleLoraError(
                "STYLE_LORA_DUPLICATE",
                f"风格 LoRA「{asset.display_name}」内容哈希重复。",
                http_status=422,
                details={"lora_id": lora_id, "sha256": asset.sha256},
            )
        if req_sha and (not _SHA256_RE.fullmatch(req_sha) or req_sha != asset.sha256):
            raise StyleLoraError(
                "LORA_HASH_MISMATCH",
                f"风格 LoRA「{asset.display_name}」冻结哈希与台账不一致。",
                http_status=409,
                details={"lora_id": lora_id, "expected": req_sha, "actual": asset.sha256},
            )
        disk_path = Path(asset.storage_path)
        if not disk_path.is_file():
            raise StyleLoraError(
                "LORA_FILE_MISSING",
                f"风格 LoRA 文件缺失：{asset.filename}",
                http_status=409,
                details={"lora_id": lora_id, "filename": asset.filename},
            )
        try:
            actual_disk_sha = _cached_file_sha256(disk_path)
        except OSError as exc:
            raise StyleLoraError(
                "LORA_FILE_MISSING",
                f"无法读取风格 LoRA 文件：{asset.filename}",
                http_status=409,
                details={"lora_id": lora_id, "filename": asset.filename},
            ) from exc
        if actual_disk_sha != asset.sha256 or (req_sha and actual_disk_sha != req_sha):
            raise StyleLoraError(
                "LORA_HASH_MISMATCH",
                f"风格 LoRA「{asset.display_name}」磁盘文件校验和已变化，拒绝执行。",
                http_status=409,
                details={"lora_id": lora_id, "expected": asset.sha256, "actual": actual_disk_sha},
            )

        if object_info is not None:
            matched_name = _match_comfy_lora_name(asset, available_names or [], lora_roots)
            if not matched_name:
                raise StyleLoraError(
                    "LORA_NOT_VISIBLE_IN_COMFYUI",
                    (
                        f"ComfyUI 当前未扫描到风格 LoRA「{asset.display_name}」"
                        f"（{asset.filename}），请刷新节点列表或重启受管实例。"
                    ),
                    http_status=409,
                    details={"lora_id": lora_id, "filename": asset.filename},
                )
            comfy_lora_name = matched_name
        else:
            comfy_lora_name = _canonical_relative_lora_name(disk_path, lora_roots)

        seen_ids.add(lora_id)
        seen_hashes.add(asset.sha256)
        identity = dict(lora_id=asset.id, lora_name=comfy_lora_name, sha256=asset.sha256, strength_model=strength)
        if base_model in IMAGE_LORA_BASES:
            metadata = item if frozen_image_metadata else asset
            if isinstance(metadata, Mapping):
                word = metadata.get("trigger_word", "")
                negative = metadata.get("negative_trigger_word", "")
                position = metadata.get("trigger_position", "suffix")
            else:
                word = metadata.trigger_word
                negative = metadata.negative_trigger_word
                position = metadata.trigger_position
            resolved_specs.append(ImageStyleLoraSpec(
                **identity, trigger_word=_validate_trigger(word, base_model),
                negative_trigger_word=_validate_trigger(negative, base_model), trigger_position=position,
            ))
        else:
            resolved_specs.append(StyleLoraSpec(**identity, trigger_word=_validate_trigger(raw_trigger)))

    return tuple(resolved_specs)


def update_style_lora(
    db: Session,
    settings: Any | None,
    lora_id: str,
    *,
    display_name: str | None = None,
    default_strength: float | None = None,
    trigger_word: str | None = None,
    negative_trigger_word: str | None = None,
    trigger_position: TriggerPosition | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    sync_discovered_loras(db, settings)
    asset = db.get(StyleLoraAsset, lora_id)
    if asset is None:
        raise StyleLoraError("LORA_FILE_MISSING", f"风格 LoRA「{lora_id}」不存在。", http_status=404)
    if display_name is not None:
        cleaned = str(display_name).strip()[:160]
        if not cleaned:
            raise StyleLoraError("LORA_INVALID_DISPLAY_NAME", "展示名称不能为空。", http_status=422)
        asset.display_name = cleaned
    if default_strength is not None:
        asset.default_strength = _validate_strength(default_strength)
    if trigger_word is not None:
        asset.trigger_word = _validate_trigger(trigger_word, asset.base_model)
    if negative_trigger_word is not None:
        asset.negative_trigger_word = _validate_trigger(negative_trigger_word, asset.base_model)
    if trigger_position is not None:
        asset.trigger_position = trigger_position
    asset.updated_at = utcnow()
    db.flush()

    from shine.services import add_audit

    add_audit(
        db,
        actor,
        "STYLE_LORA_UPDATED",
        "style_lora",
        asset.id,
        {
            "lora_id": asset.id,
            "display_name": asset.display_name,
            "default_strength": asset.default_strength,
            "trigger_word": asset.trigger_word,
            "base_model": asset.base_model,
            "negative_trigger_word": asset.negative_trigger_word,
            "trigger_position": asset.trigger_position,
        },
    )

    live_info, comfy_reachable = probe_live_lora_object_info(db, settings, base_model=asset.base_model)
    available_names = extract_comfy_lora_names(live_info) if live_info is not None else None
    return project_style_lora_asset(
        asset,
        available_names=available_names,
        comfy_reachable=comfy_reachable,
        lora_roots=_known_lora_roots(db, settings, asset.base_model),
    )


def _strategy_references_lora(strategy: Any, lora_id: str, sha256: str) -> bool:
    if not isinstance(strategy, dict):
        return False
    for row in strategy.get("style_loras") or []:
        if not isinstance(row, dict):
            continue
        if row.get("lora_id") == lora_id or row.get("sha256") == sha256:
            return True
    for field in ("character_sheet_lora", "scene_sheet_lora"):
        sheet = strategy.get(field)
        if not isinstance(sheet, dict):
            continue
        for row in sheet.get("style_loras") or []:
            if isinstance(row, dict) and (row.get("lora_id") == lora_id or row.get("sha256") == sha256):
                return True
        if sheet.get("lora_id") == lora_id or sheet.get("sha256") == sha256:
            return True
    return False


def _ensure_lora_not_in_use(
    db: Session,
    asset: StyleLoraAsset,
    *,
    m4_session_factory: Any = None,
) -> None:
    from shine.director.models import DirectorPackageVersion
    from shine.models import Job
    from shine.production.models import ProductionRun

    if asset.base_model in IMAGE_LORA_BASES:
        from shine.asset_center.models import LibraryRenderTask
        from shine.materialprep.models import MaterialItem, MaterialRun
        from shine.materialprep.states import ITEM_TERMINAL, RUN_TERMINAL

        tasks = db.scalars(select(LibraryRenderTask).where(
            LibraryRenderTask.kind == "image",
            LibraryRenderTask.status.in_(["QUEUED", "RUNNING", "UNKNOWN", "RECONCILE_REQUIRED", "RECONCILING"]),
        ))
        items = db.scalars(select(MaterialItem).join(MaterialRun, MaterialItem.run_id == MaterialRun.id).where(
            MaterialItem.status.not_in(ITEM_TERMINAL), MaterialRun.status.not_in(RUN_TERMINAL),
        ))
        for row in (*tasks, *items):
            if _strategy_references_lora(row.payload, asset.id, asset.sha256):
                raise StyleLoraError(
                    "LORA_IN_USE", f"风格 LoRA「{asset.display_name}」正被生图任务 {row.id[:8]} 引用，无法删除。",
                    details={"lora_id": asset.id, "task_id": row.id},
                )
        return

    from shine.mv.models import MV_ACTIVE_RUN_STATUSES, MVProductionRun, MVRenderJob

    for mv_job in db.scalars(
        select(MVRenderJob).join(MVProductionRun, MVRenderJob.run_id == MVProductionRun.id).where(
            MVProductionRun.status.in_((*MV_ACTIVE_RUN_STATUSES, "PAUSED", "NEEDS_REVIEW")),
        )
    ):
        frozen = (mv_job.production_facts_json or {}).get("frozen_loras")
        if _strategy_references_lora(frozen, asset.id, asset.sha256):
            raise StyleLoraError(
                "LORA_IN_USE", f"风格 LoRA「{asset.display_name}」正被 MV 批次 {mv_job.run_id[:8]} 引用，无法删除。",
                details={"lora_id": asset.id, "run_id": mv_job.run_id},
            )

    active_runs = db.scalars(
        select(ProductionRun).where(
            ProductionRun.status.in_(["DRAFT", "QUEUED", "RUNNING", "PAUSED", "NEEDS_REVIEW"])
        )
    ).all()
    for run in active_runs:
        pkg = db.get(DirectorPackageVersion, run.package_id) if run.package_id else None
        strategy = ((pkg.manifest or {}).get("binding") or {}).get("strategy") if pkg else None
        if _strategy_references_lora(strategy, asset.id, asset.sha256):
            raise StyleLoraError(
                "LORA_IN_USE",
                f"风格 LoRA「{asset.display_name}」正被运行中生产批次 {run.id[:8]} 引用，无法删除。",
                http_status=409,
                details={"lora_id": asset.id, "run_id": run.id},
            )

    active_jobs = db.scalars(
        select(Job).where(
            Job.status.in_(["QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING"]),
            Job.stale.is_(False),
        )
    ).all()
    for job in active_jobs:
        strategy = (job.request or {}).get("strategy")
        if _strategy_references_lora(strategy, asset.id, asset.sha256):
            raise StyleLoraError(
                "LORA_IN_USE",
                f"风格 LoRA「{asset.display_name}」正被在途镜头任务 {job.id[:8]} 引用，无法删除。",
                http_status=409,
                details={"lora_id": asset.id, "job_id": job.id},
            )

    if m4_session_factory is not None:
        try:
            from shine.manual4.storage.models import M4_ACTIVE_RUN_STATUSES, M4ExecutionSnapshot, M4ProductionRun

            with m4_session_factory() as m4_db:
                m4_runs = m4_db.scalars(
                    select(M4ProductionRun).where(
                        M4ProductionRun.status.in_(
                            (*M4_ACTIVE_RUN_STATUSES, "PAUSED", "NEEDS_REVIEW")
                        )
                    )
                ).all()
                for m4_run in m4_runs:
                    snap = (
                        m4_db.get(M4ExecutionSnapshot, m4_run.execution_snapshot_id)
                        if m4_run.execution_snapshot_id
                        else None
                    )
                    cfg = (snap.config_json or {}) if snap else {}
                    if _strategy_references_lora(cfg, asset.id, asset.sha256):
                        raise StyleLoraError(
                            "LORA_IN_USE",
                            f"风格 LoRA「{asset.display_name}」正被四阶排片批次 {m4_run.id[:8]} 引用，无法删除。",
                            http_status=409,
                            details={"lora_id": asset.id, "run_id": m4_run.id},
                        )
        except StyleLoraError:
            raise
        except Exception:  # noqa: BLE001 - degraded manual4 DB must not crash delete
            pass


def delete_style_lora(
    db: Session,
    settings: Any | None,
    lora_id: str,
    *,
    m4_session_factory: Any = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    asset = db.get(StyleLoraAsset, lora_id)
    if asset is None:
        raise StyleLoraError("LORA_FILE_MISSING", f"风格 LoRA「{lora_id}」不存在。", http_status=404)

    _ensure_lora_not_in_use(db, asset, m4_session_factory=m4_session_factory)

    file_deleted = False
    if asset.origin == "imported" and settings is not None:
        user_dir = managed_user_loras_dir(settings)
        candidate = Path(asset.storage_path)
        try:
            resolved = candidate.resolve()
            if resolved.is_file() and resolved.is_relative_to(user_dir):
                resolved.unlink()
                file_deleted = True
        except OSError:
            pass

    deleted_id = asset.id
    deleted_origin = asset.origin
    db.delete(asset)
    db.flush()

    from shine.services import add_audit

    add_audit(
        db,
        actor,
        "STYLE_LORA_DELETED",
        "style_lora",
        deleted_id,
        {"lora_id": deleted_id, "origin": deleted_origin, "file_deleted": file_deleted},
    )
    return {"deleted": True, "lora_id": deleted_id, "origin": deleted_origin, "file_deleted": file_deleted}


def apply_style_lora_triggers(
    prompt_text: str,
    style_loras: Iterable[StyleLoraSpec | Any],
) -> str:
    """Single trigger-word injector executed prior to freezing prompt & prompt_sha256."""
    base = str(prompt_text or "")
    triggers: list[str] = []
    seen: set[str] = set()
    for item in style_loras or ():
        raw = item.get("trigger_word") if isinstance(item, Mapping) else getattr(item, "trigger_word", "")
        cleaned = _validate_trigger(raw)
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            triggers.append(cleaned)
    if not triggers:
        return base
    suffix = f"Style LoRA triggers: {', '.join(triggers)}."
    if not base.strip():
        return suffix
    return f"{base.rstrip()}\n\n{suffix}"
