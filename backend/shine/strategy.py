"""The user-facing production strategy contract of the dynamic per-shot round.

The user chooses a *strategy* - quantized Ref2VA model, acceleration recipe,
optional true second sampling, optional RelayVSR X2 - and never a workflow,
a slot count or a node.  The strategy is a small, typed, ``extra="forbid"``
contract that freezes into the director package manifest (it therefore takes
part in ``manifest_sha256`` and the run's idempotency) and travels with every
series and job.  Each shot's workflow is compiled per shot from this strategy
plus the shot's own reference manifest (``shine.comfy.graph_compiler``).

Availability is derived from evidence, never hard-coded: model variants come
from the audited variant manifests, accelerators from the compiler's recipe
table, and the upscale backend from the RelayVSR capability record.  A
candidate variant or an unverified recipe is named and blocked - never
silently swapped for another quantization.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from shine.comfy.graph_compiler import (
    ACCELERATORS,
    BASELINE_ACCELERATOR_ID,
    FL2VA_ACCELERATORS,
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    INT8_VARIANT_ID,
    LATENT_UPSCALER,
    LMS_DEFAULT_STRENGTH,
    LMS_SECOND_PASS_RECIPE,
    MAX_STYLE_LORAS,
    PDD_FILE,
    PIKA_ACCELERATOR_ID,
    STANDARD_SECOND_PASS_RECIPE,
    STYLE_LORA_STRENGTH_MAX,
    STYLE_LORA_STRENGTH_MIN,
    STYLE_LORA_TRIGGER_MAX_LENGTH,
    VARIANT_ACCELERATORS,
    GraphCompileError,
    SecondPassSpec,
    StyleLoraSpec,
    validate_style_lora_trigger_word,
)
from shine.comfy.workflow import graph_hash as _dict_hash
from shine.comfyops.capability import CAPABILITY_H3_PIKA


class SecondPassConfig(BaseModel):
    """True second sampling: a second scheduler + refine stage after pass one."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    recipe_id: str = Field(default=STANDARD_SECOND_PASS_RECIPE, max_length=64)
    denoise: float = Field(default=0.25, gt=0.0, le=1.0)
    latent_scale: float = Field(default=1.0, ge=1.0, le=2.0)
    lms_strength: float | None = Field(default=None, gt=0.0, le=1.0)
    nfe: str | None = None  # legacy Manual4 standard-refine scheduler option

    @model_validator(mode="after")
    def _validate_recipe(self) -> SecondPassConfig:
        if self.enabled and self.recipe_id not in {STANDARD_SECOND_PASS_RECIPE, LMS_SECOND_PASS_RECIPE}:
            raise ValueError("SECOND_PASS_RECIPE_UNKNOWN: 请选择已登记的二采配方。")
        if self.enabled and self.recipe_id == LMS_SECOND_PASS_RECIPE:
            if self.latent_scale != 1.0:
                raise ValueError("LMS_SCALE_MUST_BE_ONE: LMS 保持首采分辨率，请将倍率设为 1.0。")
            self.lms_strength = LMS_DEFAULT_STRENGTH if self.lms_strength is None else self.lms_strength
            self.denoise = 0.25  # historical standard default, unused by the LMS sampler
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        payload = handler(self)
        if not self.enabled or self.recipe_id != LMS_SECOND_PASS_RECIPE:
            payload.pop("lms_strength", None)
        if self.nfe is None or (self.enabled and self.recipe_id == LMS_SECOND_PASS_RECIPE):
            payload.pop("nfe", None)
        return payload

    def to_spec(self) -> SecondPassSpec | None:
        if not self.enabled:
            return None
        return SecondPassSpec(
            recipe_id=self.recipe_id,
            denoise=self.denoise,
            latent_scale=self.latent_scale,
            nfe="8" if self.recipe_id == LMS_SECOND_PASS_RECIPE or self.nfe is None else self.nfe,
            lms_strength=self.lms_strength if self.recipe_id == LMS_SECOND_PASS_RECIPE else None,
        )


class UpscaleConfig(BaseModel):
    """Post-production upscale stage; RelayVSR X2 runs after H3 completes."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    engine: Literal["relayvsr"] = "relayvsr"
    variant: Literal["x2"] = "x2"
    quality_preset: Literal["balanced", "quality", "fast"] = "balanced"


class StyleLoraConfig(BaseModel):
    """One selected style LoRA entry in a frozen GenerationStrategy."""

    model_config = ConfigDict(extra="forbid")
    lora_id: str = Field(min_length=1, max_length=64)
    lora_name: str = Field(default="", max_length=512)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    strength_model: float = Field(default=0.65, ge=STYLE_LORA_STRENGTH_MIN, le=STYLE_LORA_STRENGTH_MAX)
    trigger_word: str = Field(default="", max_length=STYLE_LORA_TRIGGER_MAX_LENGTH)

    @field_validator("sha256", mode="before")
    @classmethod
    def _normalize_sha256(cls, value: object) -> str:
        return str(value or "").strip().lower()

    @field_validator("trigger_word")
    @classmethod
    def _check_trigger_word(cls, value: str) -> str:
        try:
            return validate_style_lora_trigger_word(value)
        except GraphCompileError as exc:
            raise ValueError(exc.message) from exc

    def canonical_dict(self) -> dict:
        return {
            "lora_id": self.lora_id,
            "lora_name": self.lora_name,
            "sha256": self.sha256,
            "strength_model": round(float(self.strength_model), 4),
            "trigger_word": self.trigger_word.strip(),
        }

    def to_spec(self) -> StyleLoraSpec:
        return StyleLoraSpec(
            lora_id=self.lora_id,
            lora_name=self.lora_name,
            sha256=self.sha256,
            strength_model=round(float(self.strength_model), 4),
            trigger_word=self.trigger_word.strip(),
        )


class GenerationStrategy(BaseModel):
    """Everything the user picks before one-click shooting."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = "1"
    generation_mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"] = "Ref2VA"
    model_variant_id: str = Field(default="h3-ref2va-int8-convrot", max_length=64)
    # Schema 1 also reads partial strategies persisted by older series.
    accelerator_id: str = Field(default="pdd8", max_length=32)
    fl2va_accelerator_id: str | None = Field(default=None, max_length=32)
    second_pass: SecondPassConfig = Field(default_factory=SecondPassConfig)
    upscale: UpscaleConfig = Field(default_factory=UpscaleConfig)
    style_loras: list[StyleLoraConfig] = Field(default_factory=list, max_length=MAX_STYLE_LORAS)

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        payload = handler(self)
        if self.fl2va_accelerator_id is None:
            payload.pop("fl2va_accelerator_id", None)
        return payload

    @model_validator(mode="after")
    def _check_unique_loras(self) -> GenerationStrategy:
        seen_ids: set[str] = set()
        seen_hashes: set[str] = set()
        for item in self.style_loras:
            if item.lora_id in seen_ids or item.sha256 in seen_hashes:
                raise ValueError(f"STYLE_LORA_DUPLICATE: duplicate lora {item.lora_id}")
            seen_ids.add(item.lora_id)
            seen_hashes.add(item.sha256)
        if self.fl2va_accelerator_id is not None and self.fl2va_accelerator_id not in FL2VA_ACCELERATORS:
            raise ValueError(
                f"FL2VA_ACCELERATOR_UNSUPPORTED: unsupported fl2va accelerator {self.fl2va_accelerator_id}"
            )
        return self

    def effective_fl2va_accelerator_id(self) -> str:
        if self.generation_mode in {"I2VA", "L2VA", "FL2VA"} and self.accelerator_id in FL2VA_ACCELERATORS:
            return self.accelerator_id
        return self.fl2va_accelerator_id or FL2VA_DEFAULT_ACCELERATOR_ID

    def for_shot_mode(self, mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"]) -> GenerationStrategy:
        """Project a project/series-level strategy onto one concrete shot mode."""
        if mode not in {"Ref2VA", "I2VA", "L2VA", "FL2VA"}:
            raise ValueError(f"STRATEGY_MODE_UNSUPPORTED: unsupported shot mode {mode}")
        if mode == "Ref2VA":
            if self.generation_mode == "Ref2VA":
                return self
            return self.model_copy(update={
                "generation_mode": "Ref2VA",
                "model_variant_id": INT8_VARIANT_ID,
                "accelerator_id": BASELINE_ACCELERATOR_ID,
            })
        return self.model_copy(update={
            "generation_mode": mode,
            "model_variant_id": FL2VA_VARIANT_ID,
            # Keep the unsupported opt-in recipe so the existing strategy/graph
            # errors can show the incompatible shot instead of silently using Turbo.
            "accelerator_id": (
                PIKA_ACCELERATOR_ID if self.accelerator_id == PIKA_ACCELERATOR_ID
                else self.effective_fl2va_accelerator_id()
            ),
            "second_pass": SecondPassConfig(enabled=False),
        })

    def project_for_mode(
        self,
        mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"],
        *,
        has_motion_lora_intent: bool = False,
    ) -> ShotStrategyProjection:
        """Project this template strategy onto a pre-resolved shot mode with explicit exclusions."""
        return project_strategy_for_shot_mode(
            self,
            mode,
            has_motion_lora_intent=has_motion_lora_intent,
        )

    def strategy_sha256(self) -> str:
        payload = self.model_dump()
        if not self.style_loras:
            # Preserve byte-identical historical hashes for pre-LoRA frozen strategies.
            payload.pop("style_loras", None)
        else:
            payload["style_loras"] = [item.canonical_dict() for item in self.style_loras]
        if self.second_pass.enabled and self.second_pass.recipe_id == LMS_SECOND_PASS_RECIPE:
            payload["second_pass"] = self.second_pass.to_spec().canonical_dict()
        return _dict_hash(payload)

    def second_pass_spec(self) -> SecondPassSpec | None:
        return self.second_pass.to_spec()

    def style_lora_specs(self) -> tuple[StyleLoraSpec, ...]:
        return tuple(item.to_spec() for item in self.style_loras)


DEFAULT_STRATEGY = GenerationStrategy(accelerator_id=BASELINE_ACCELERATOR_ID)


@dataclass(frozen=True)
class ShotStrategyProjection:
    """Deterministic mapping from a project strategy template + resolved shot mode.

    This projection never decides *which* mode a shot should use; that authority
    belongs exclusively to ``shine.h3.mode_policy.resolve_shot_generation_mode``.
    """

    mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"]
    effective_strategy: GenerationStrategy
    effective_strategy_sha256: str
    variant_id: str
    accelerator_id: str
    excluded_features: tuple[dict[str, object], ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "variant_id": self.variant_id,
            "accelerator_id": self.accelerator_id,
            "effective_strategy": self.effective_strategy.model_dump(mode="json"),
            "effective_strategy_sha256": self.effective_strategy_sha256,
            "excluded_features": [dict(item) for item in self.excluded_features],
            "warnings": list(self.warnings),
        }


def project_strategy_for_shot_mode(
    strategy: GenerationStrategy,
    mode: Literal["Ref2VA", "I2VA", "L2VA", "FL2VA"],
    *,
    has_motion_lora_intent: bool = False,
) -> ShotStrategyProjection:
    """Single pure projection from a base ``GenerationStrategy`` and resolved mode.

    Rules:
    - Never re-decides the shot mode.
    - ``Ref2VA`` keeps the user's Ref2VA variant, accelerator, second_pass,
      upscale, and style_loras verbatim (preserving byte-identical hashes).
    - ``I2VA`` / ``FL2VA`` maps to ``FL2VA_VARIANT_ID`` and the effective FL2VA
      accelerator, preserves cross-mode ``upscale``, and keeps explicit
      ``style_loras`` so target-variant validation blocks unsupported LoRAs by
      name instead of dropping them silently.
    - ``second_pass`` (standard refine / LMS) and specialized motion LoRAs are
      Ref2VA-only in phase 1: on ``I2VA`` / ``FL2VA`` shots they are disabled
      per shot with explicit ``excluded_features`` and warnings rather than
      blocking the whole batch or pretending they ran.
    """
    if mode not in {"Ref2VA", "I2VA", "L2VA", "FL2VA"}:
        raise ValueError(f"STRATEGY_MODE_UNSUPPORTED: unsupported shot mode {mode}")

    effective = strategy.for_shot_mode(mode)
    excluded: list[dict[str, object]] = []
    warnings: list[str] = []

    if mode in {"I2VA", "L2VA", "FL2VA"}:
        if strategy.second_pass.enabled:
            recipe_id = strategy.second_pass.recipe_id
            if recipe_id == LMS_SECOND_PASS_RECIPE:
                reason = (
                    f"LMS 二次精修仅支持 Ref2VA 模式，本镜使用 {mode}（FL2VA 权重），"
                    "本次未应用 LMS 二次精修。"
                )
            else:
                reason = (
                    f"二次精修仅支持 Ref2VA 模式，本镜使用 {mode}（FL2VA 权重），"
                    "本次未应用二次精修。"
                )
            excluded.append({
                "feature": "second_pass",
                "code": "SECOND_PASS_UNSUPPORTED_FOR_MODE",
                "recipe_id": recipe_id,
                "reason": reason,
            })
            warnings.append(reason)
        if has_motion_lora_intent:
            reason = (
                f"专属运动 LoRA 仅支持 Ref2VA 模式，本镜使用 {mode}（FL2VA 权重），"
                "本次未挂载运动 LoRA。"
            )
            excluded.append({
                "feature": "motion_loras",
                "code": "MOTION_LORA_UNSUPPORTED_FOR_MODE",
                "reason": reason,
            })
            warnings.append(reason)

    if mode == "Ref2VA" and effective.model_variant_id != INT8_VARIANT_ID and has_motion_lora_intent:
        reason = "专属运动 LoRA 仅支持 Ref2VA + INT8，本镜使用非 INT8 变体，本次回退原生 H3。"
        excluded.append({"feature": "motion_loras", "code": "MOTION_LORA_UNSUPPORTED_FOR_VARIANT", "reason": reason})
        warnings.append(reason)

    return ShotStrategyProjection(
        mode=mode,
        effective_strategy=effective,
        effective_strategy_sha256=effective.strategy_sha256(),
        variant_id=effective.model_variant_id,
        accelerator_id=effective.accelerator_id,
        excluded_features=tuple(excluded),
        warnings=tuple(warnings),
    )


def parse_strategy(payload: dict | None) -> GenerationStrategy | None:
    """Parse an optional strategy payload; ``None`` stays ``None``.

    An invalid payload raises ``ValueError`` with the pydantic message so API
    boundaries can surface a 422 instead of guessing a default strategy.
    """
    if payload is None:
        return None
    if isinstance(payload, GenerationStrategy):
        return payload
    return GenerationStrategy.model_validate(payload)


def model_variant_options() -> list[dict]:
    """Available model variants derived from the audited variant manifests."""
    from shine.comfyops.variants import list_variant_manifests

    options: list[dict] = []
    for manifest in list_variant_manifests():
        variant_id = str(manifest.get("variant_id") or "")
        if not variant_id:
            continue
        acceptance = str(manifest.get("acceptance_status") or "UNKNOWN")
        options.append({
            "variant_id": variant_id,
            "label": str(manifest.get("display_name") or variant_id),
            "acceptance_status": acceptance,
            "verified": acceptance in ("SUPPORTED", "EXPERIMENTAL") and variant_id in VARIANT_ACCELERATORS,
            "lora_supported": variant_id == INT8_VARIANT_ID,
            "tier": manifest.get("tier"),
            "default_recommended": bool(manifest.get("default_recommended")),
        })
    return options


_OPTIONAL_CAPABILITY_LABELS: dict[str, str] = {
    "pdd": "PDD 8步加速",
    "second_pass": "二次采样精修",
    "video_reference": "视频参考加载 (VHS_LoadVideo)",
    "audio_reference": "音频参考加载 (VHS_LoadAudioUpload)",
    "relayvsr": "RelayVSR 2X 超分",
    "h3_fl2va": "H3 FL2VA（首帧 / 首尾帧）",
    CAPABILITY_H3_PIKA: ACCELERATORS[PIKA_ACCELERATOR_ID]["label"],
}

_OPTIONAL_CAPABILITY_CODES: dict[str, str] = {
    "pdd": "PDD_BACKEND_UNAVAILABLE",
    CAPABILITY_H3_PIKA: "PIKA_BACKEND_UNAVAILABLE",
    "second_pass": "SECOND_PASS_BACKEND_UNAVAILABLE",
    "video_reference": "VIDEO_REFERENCE_BACKEND_UNAVAILABLE",
    "audio_reference": "AUDIO_REFERENCE_BACKEND_UNAVAILABLE",
}


def _optional_capability_blockers(db, settings, capability: str) -> list[dict]:
    """Check one optional capability against sealed live evidence.

    Supported capabilities: ``pdd``, ``second_pass``, ``video_reference``,
    ``audio_reference``.  When sealed live ``object_info`` evidence exists
    (from ``validate_services``), both the recorded node/weight probe and
    current on-disk weights are checked so missing optional dependencies are
    named explicitly without silent fallback.  Before live validation runs
    (e.g. unconfigured machines or offline unit tests), recipe-verified
    options stay selectable.
    """
    if capability == CAPABILITY_H3_PIKA:
        from shine.comfyops.setup_summary import capability_report, resolve_installation

        if db is None:
            return [{"code": "PIKA_BACKEND_UNAVAILABLE", "detail": "请在基础配置整备 Pika 6步可选配方。"}]
        report = capability_report(
            db, settings, capability, installation=resolve_installation(db, settings)["selected"], project_id=None,
        )
        if report.get("state") in {"READY", "VERIFIED_RENDER"}:
            return []
        detail = (report.get("next_step") or {}).get("reason") or report.get("summary")
        return [{"code": "PIKA_BACKEND_UNAVAILABLE", "capability": capability,
                 "detail": detail, "message": detail, "causes": report.get("advisories") or []}]
    if db is None:
        return []
    from pathlib import Path

    from shine.comfyops.existing_installation import declared_model_family_roots, model_family_directories
    from shine.comfyops.setup_summary import resolve_installation, sealed_optional_capabilities

    code = _OPTIONAL_CAPABILITY_CODES.get(capability, f"{capability.upper()}_BACKEND_UNAVAILABLE")
    sealed = sealed_optional_capabilities(db, settings)
    if sealed is None:
        return []
    live = sealed.get(capability)
    if isinstance(live, dict) and live.get("available") is False:
        missing_nodes = list(live.get("missing_nodes") or [])
        missing_weights = list(live.get("missing_weights") or [])
        return [{
            "code": code,
            "missing_nodes": missing_nodes,
            "missing_weights": missing_weights,
            "detail": (
                f"本机运行环境缺少 {capability} 依赖："
                + ("、".join(missing_nodes + missing_weights) or "未就绪")
            ),
        }]
    if capability in {"video_reference", "audio_reference"}:
        # Reference loaders depend on live ComfyUI custom nodes (VHS_LoadVideo /
        # VHS_LoadAudioUpload), never PDD or latent-upscaler model files.
        return []

    installation = resolve_installation(db, settings)["selected"]
    root_value = (installation or {}).get("root") if isinstance(installation, dict) else None
    if not root_value or (installation or {}).get("is_mock"):
        return []
    root = Path(str(root_value))
    models_root = root / "models"
    if not models_root.is_dir():
        return []
    declared = declared_model_family_roots(root)

    def _has_weight(family: str, filename: str) -> bool:
        leaf = filename.replace("\\", "/").split("/")[-1]
        dirs = model_family_directories(models_root, family, declared)
        return any((directory / leaf).is_file() for directory in dirs)

    missing_weights: list[str] = []
    if not _has_weight("pdd_acc", PDD_FILE):
        missing_weights.append(PDD_FILE)
    if capability == "second_pass" and not _has_weight("latent_upscale_models", LATENT_UPSCALER):
        missing_weights.append(LATENT_UPSCALER)
    if missing_weights:
        return [{
            "code": code,
            "missing_nodes": [],
            "missing_weights": missing_weights,
            "detail": f"本机缺少可选权重：{', '.join(missing_weights)}",
        }]
    return []


def shot_reference_capability_blockers(
    db, settings=None, *, audio_count: int = 0, video_count: int = 0,
) -> list[dict]:
    """Per-shot optional loader closure: check only what *this* shot actually binds.

    A shot binding only image references never triggers a check or blocker for
    missing ``VHS_LoadVideo`` / ``VHS_LoadAudioUpload``; only a shot that binds
    video (``video_count > 0``) or audio (``audio_count > 0``) checks and blocks
    by name on that shot.
    """
    blockers: list[dict] = []
    if video_count > 0:
        video_causes = _optional_capability_blockers(db, settings, "video_reference")
        if video_causes:
            blockers.append({
                "code": "VIDEO_REFERENCE_BACKEND_UNAVAILABLE",
                "capability": "video_reference",
                "message": "当前镜头绑定了视频参考，但本机 ComfyUI 未就绪 VHS_LoadVideo 视频参考节点。",
                "causes": video_causes,
            })
    if audio_count > 0:
        audio_causes = _optional_capability_blockers(db, settings, "audio_reference")
        if audio_causes:
            blockers.append({
                "code": "AUDIO_REFERENCE_BACKEND_UNAVAILABLE",
                "capability": "audio_reference",
                "message": "当前镜头绑定了参考音频，但本机 ComfyUI 未就绪 VHS_LoadAudioUpload 音频参考节点。",
                "causes": audio_causes,
            })
    return blockers


def optional_capabilities_overview(db=None, settings=None) -> dict[str, dict]:
    """Single machine-wide projection of optional Ref2VA capabilities.

    Read by setup_summary, environment_snapshot, 7-stage, and 4-stage so every
    surface renders the exact same verdict and never confuses an unconfigured
    optional extension with a baseline H3 shooting blocker.
    """
    sealed = None
    if db is not None:
        from shine.comfyops.setup_summary import sealed_optional_capabilities

        sealed = sealed_optional_capabilities(db, settings)
    overview: dict[str, dict] = {}
    for key in ("pdd", "second_pass", "video_reference", "audio_reference", CAPABILITY_H3_PIKA):
        blockers = _optional_capability_blockers(db, settings, key)
        if sealed is None:
            status = "UNVERIFIED"
            available = False
        elif blockers:
            status = "OPTIONAL_UNCONFIGURED"
            available = False
        else:
            status = "READY"
            available = True
        overview[key] = {
            "key": key,
            "label": _OPTIONAL_CAPABILITY_LABELS[key],
            "optional": True,
            "available": available,
            "status": status,
            "blockers": blockers,
            "impact": "仅在启用该可选能力或镜头绑定对应参考时校验，不阻塞基础 1 图 H3 拍摄。",
        }
    if db is not None:
        from shine.comfyops.setup_summary import relayvsr_machine_readiness

        relay = relayvsr_machine_readiness(db, settings)
        relay_ok = relay.get("available") is True
        overview["relayvsr"] = {
            "key": "relayvsr",
            "label": _OPTIONAL_CAPABILITY_LABELS["relayvsr"],
            "optional": True,
            "available": relay_ok,
            "status": "READY" if relay_ok else "OPTIONAL_UNCONFIGURED",
            "blockers": list(relay.get("blockers") or []),
            "impact": "仅在开启 RelayVSR 2X 超分时校验，不阻塞基础 1 图 H3 拍摄。",
        }
    else:
        overview["relayvsr"] = {
            "key": "relayvsr",
            "label": _OPTIONAL_CAPABILITY_LABELS["relayvsr"],
            "optional": True,
            "available": False,
            "status": "UNVERIFIED",
            "blockers": [],
            "impact": "仅在开启 RelayVSR 2X 超分时校验，不阻塞基础 1 图 H3 拍摄。",
        }
    if db is not None:
        from shine.comfyops.setup_summary import fl2va_machine_readiness

        fl2va = fl2va_machine_readiness(db, settings)
        fl2va_ok = fl2va.get("available") is True
        overview["h3_fl2va"] = {
            "key": "h3_fl2va",
            "label": _OPTIONAL_CAPABILITY_LABELS["h3_fl2va"],
            "optional": True,
            "available": fl2va_ok,
            "status": "READY" if fl2va_ok else "OPTIONAL_UNCONFIGURED",
            "blockers": list(fl2va.get("blockers") or []),
            "impact": "仅在使用 I2VA / FL2VA 首尾帧模式时校验，不阻塞默认 Ref2VA 拍摄。",
        }
    else:
        overview["h3_fl2va"] = {
            "key": "h3_fl2va",
            "label": _OPTIONAL_CAPABILITY_LABELS["h3_fl2va"],
            "optional": True,
            "available": False,
            "status": "UNVERIFIED",
            "blockers": [],
            "impact": "仅在使用 I2VA / FL2VA 首尾帧模式时校验，不阻塞默认 Ref2VA 拍摄。",
        }
    return overview


def accelerator_options(db=None, settings=None) -> list[dict]:
    """Available acceleration recipes derived from the compiler's table."""
    rows: list[dict] = []
    for accelerator_id, spec in ACCELERATORS.items():
        recipe_verified = spec["requires_pdd"] is not None
        optional = (
            CAPABILITY_H3_PIKA if accelerator_id == PIKA_ACCELERATOR_ID else ("pdd" if spec["requires_pdd"] else None)
        )
        blockers = _optional_capability_blockers(db, settings, optional) if optional else []
        verified = recipe_verified and not blockers
        unverified_reason = (
            None if verified
            else (blockers[0]["code"] if blockers else "ACCELERATOR_UNVERIFIED")
        )
        rows.append({
            "accelerator_id": accelerator_id,
            "steps": int(spec["steps"] or 0),
            "verified": verified,
            "unverified_reason": unverified_reason,
            "blockers": blockers,
            **({
                "label": spec["label"],
                "providers": ["comfyui"],
                "variant_ids": [INT8_VARIANT_ID],
                "note": "仅用于短剧 Ref2VA 的普通图片参考和钉住续写；不要叠加 LoRA 或二次精修。",
            } if accelerator_id == PIKA_ACCELERATOR_ID else {}),
        })
    return rows


def upscale_options(db, settings=None) -> list[dict]:
    """Available upscale backends; RelayVSR readiness is evidence-derived.

    Reads the same machine verdict as the setup capability card — never a
    bare no-evidence call, which would report BLOCKED on a prepared machine.
    """
    if db is None:
        return [{
            "engine": "relayvsr",
            "variant": "x2",
            "enabled": False,
            "status": "UNVERIFIED",
            "blockers": [],
        }]
    from shine.comfyops.setup_summary import relayvsr_machine_readiness

    readiness = relayvsr_machine_readiness(db, settings)
    return [{
        "engine": "relayvsr",
        "variant": "x2",
        "enabled": readiness.get("available") is True,
        "status": readiness.get("status") or "UNKNOWN",
        "blockers": readiness.get("blockers") or [],
    }]


def fl2va_options(db=None, settings=None) -> dict:
    """Single FL2VA variant & accelerator matrix derived from live/local setup facts."""
    readiness = None
    if db is not None:
        from shine.comfyops.setup_summary import fl2va_machine_readiness

        readiness = fl2va_machine_readiness(db, settings)
    acc_state_map = (readiness or {}).get("accelerators") or {}
    accelerators: list[dict] = []
    for acc_id, spec in FL2VA_ACCELERATORS.items():
        state = acc_state_map.get(acc_id) if isinstance(acc_state_map, dict) else None
        if readiness is None:
            available = True
            blockers: list[dict] = []
        else:
            available = bool((state or {}).get("available"))
            missing_weights = list((state or {}).get("missing_weights") or [])
            missing_nodes = sorted(set(
                list(readiness.get("missing_nodes") or []) + list((state or {}).get("missing_nodes") or [])
            ))
            blockers = []
            if missing_nodes:
                blockers.append({
                    "code": "FL2VA_NODES_UNAVAILABLE",
                    "missing_nodes": missing_nodes,
                    "detail": f"缺少节点：{'、'.join(missing_nodes)}",
                })
            if missing_weights:
                blockers.append({
                    "code": "FL2VA_WEIGHTS_MISSING",
                    "missing_weights": missing_weights,
                    "detail": f"缺少权重：{'、'.join(missing_weights)}",
                })
        accelerators.append({
            "accelerator_id": acc_id,
            "label": spec["label"],
            "steps": int(spec["steps"]),
            "lora_name": spec.get("lora_name"),
            "default_recommended": bool(spec.get("default_recommended")),
            "verified": available,
            "available": available,
            "unverified_reason": (
                None if available else (blockers[0]["code"] if blockers else "FL2VA_BACKEND_UNAVAILABLE")
            ),
            "blockers": blockers,
        })
    fl2va_ready = bool(readiness.get("available")) if readiness is not None else False
    return {
        "available": fl2va_ready,
        "status": (readiness.get("status") if readiness is not None else "UNVERIFIED"),
        "variant_id": FL2VA_VARIANT_ID,
        "default_accelerator_id": FL2VA_DEFAULT_ACCELERATOR_ID,
        "generation_modes": ["I2VA", "L2VA", "FL2VA"],
        "model_variants": [{
            "variant_id": FL2VA_VARIANT_ID,
            "label": "FL2VA INT8 ConvRot（单首帧 / 尾帧 / 首尾帧）",
            "generation_modes": ["I2VA", "L2VA", "FL2VA"],
            "verified": True,
            "available": fl2va_ready,
            "default_recommended": True,
        }],
        "accelerators": accelerators,
        "second_pass_supported": False,
        "upscale_supported": True,
        "blockers": list((readiness or {}).get("blockers") or []),
    }


def render_backends_options(db=None, settings=None) -> list[dict]:
    """Unified execution backend matrix shared by 4-stage, 7-stage, and setup projections."""
    tela_state = None
    if db is not None:
        from shine.tela.binding import tela_machine_readiness

        tela_state = tela_machine_readiness(db, settings)
    tela_ref = ((tela_state or {}).get("capabilities") or {}).get("ref2va_independent") or {}
    tela_avail = bool(tela_ref.get("available"))
    caps = (tela_state or {}).get("capabilities") or {}
    continuation = caps.get("continuity") or {}
    mv = caps.get("mv") or {}
    return [
        {
            "provider": "comfyui",
            "label": "ComfyUI（默认）",
            "default": True,
            "available": True,
            "status": "AVAILABLE",
            "supported_modes": ["Ref2VA", "I2VA", "L2VA", "FL2VA"],
            "supported_accelerators": list(ACCELERATORS.keys()),
            "supports_continuity": True,
            "supports_second_pass": True,
            "supports_upscale_in_production": True,
            "supports_loras": True,
            "blockers": [],
        },
        {
            "provider": "tela",
            "label": "Tela（原生推理）",
            "default": False,
            "bound": bool((tela_state or {}).get("bound")),
            "available": tela_avail,
            "status": tela_ref.get("status") or "UNBOUND",
            "version": ((tela_state or {}).get("binary") or {}).get("version"),
            "supported_modes": ["Ref2VA"],
            "supported_accelerators": ["native20"],
            "supports_continuity": bool(continuation.get("available")),
            "supports_mv": bool(mv.get("available")),
            "continuity_blockers": list(continuation.get("blockers") or []),
            "supports_second_pass": False,
            "supports_upscale_in_production": False,
            "supports_loras": False,
            "blockers": list(tela_ref.get("blockers") or []),
            "limitations": [
                "Ref2VA INT8 · 原生 20 步 Euler；接拍使用已整备的 Mie-Tela 原始尾段。",
                "PDD8、二采、制片期超分、LoRA 与 I2VA/L2VA/FL2VA 请用 ComfyUI。",
            ],
        },
    ]


def render_backend_blockers(
    provider: str,
    strategy: GenerationStrategy,
    db=None,
    settings=None,
    *,
    shots_needing_continuity: list[str] | None = None,
    shots_needing_frame_guide: list[str] | None = None,
    shots_needing_tail_save: list[str] | None = None,
    shots_non_ref2va: list[str] | None = None,
    shots_with_motion_loras: list[str] | None = None,
    frozen_tela_runtime: dict | None = None,
) -> list[dict]:
    """Single adjudication point for execution-backend compatibility across 4-stage & 7-stage.

    Shot requirements (mode, continuity reads, tail-latent writes, LoRAs) are
    always computed BEFORE calling this function — never stripped to fit a backend.
    """
    norm = str(provider or "comfyui").strip().lower()
    if norm != "tela":
        return []
    blockers: list[dict] = []
    # Offline simulation and mock never execute, so the machine's Tela state
    # must not decide whether a simulated plan may be built.
    offline = bool(settings is not None and getattr(settings, "offline_simulation", False))
    continuation: dict = {}
    if db is not None and not offline:
        from shine.tela.binding import tela_machine_readiness
        from shine.tela.mie_graph import MIE_TELA_PROTOCOL

        tela = tela_machine_readiness(db, settings)
        caps = tela.get("capabilities") or {}
        continuation = caps.get("continuity") or {}
        frozen_mie = (frozen_tela_runtime or {}).get("protocol") == MIE_TELA_PROTOCOL
        # A structural package read with no machine settings checks its own
        # pinned protocol. Dispatch and the owned host prove live capability.
        if settings is None and frozen_mie:
            continuation = {"available": True}
        ref_cap = (continuation if frozen_mie else caps.get("ref2va_independent")) or {}
        if not ref_cap.get("available"):
            causes = list(ref_cap.get("blockers") or tela.get("blockers") or [])
            msg = (
                str(causes[0].get("detail"))
                if causes and isinstance(causes[0], dict) and causes[0].get("detail")
                else "本机 Tela 独立 Ref2VA 能力未就绪，请在基础配置核对绑定与复用权重。"
            )
            blockers.append({
                "code": "TELA_BACKEND_UNAVAILABLE",
                "provider": "tela",
                "message": msg,
                "causes": causes,
            })
    old_http = bool(frozen_tela_runtime and frozen_tela_runtime.get("protocol") == "tela-http-v1")
    if not continuation.get("available") or old_http:
        for affected, purpose in (
            (shots_needing_tail_save, "保存供后续接拍的原始尾段"),
            (shots_needing_continuity, "从已确认镜头接拍"),
            (shots_needing_frame_guide, "应用手动绑定的实际首帧"),
        ):
            if not affected:
                continue
            causes = continuation.get("blockers") or []
            detail = (
                "此冻结任务仍使用早期独立 Tela HTTP；重新排片才可使用 Mie-Tela。"
                if old_http else
                (causes[0].get("detail") if causes else "本机未整备 Mie-Tela 接续。")
            )
            blockers.append({
                "code": "TELA_CONTINUITY_UNSUPPORTED", "provider": "tela",
                "shots": list(affected), "message": f"镜头 {'、'.join(affected)} 需要{purpose}。{detail}",
                "causes": causes,
            })
    if shots_non_ref2va:
        joined = "、".join(shots_non_ref2va)
        blockers.append({
            "code": "TELA_MODE_UNSUPPORTED",
            "provider": "tela",
            "shots": list(shots_non_ref2va),
            "message": (
                f"镜头 {joined} 使用非 Ref2VA 模式（I2VA/L2VA/FL2VA），"
                "当前 Tela 采用 Ref2VA，请选择 ComfyUI 执行关键帧模式。"
            ),
        })
    if strategy.model_variant_id != INT8_VARIANT_ID:
        blockers.append({
            "code": "TELA_VARIANT_UNSUPPORTED",
            "provider": "tela",
            "variant_id": strategy.model_variant_id,
            "message": f"Tela 首期仅复用 {INT8_VARIANT_ID} 基线权重，不支持 {strategy.model_variant_id}。",
        })
    if strategy.accelerator_id != "native20":
        blockers.append({
            "code": "TELA_ACCELERATOR_UNSUPPORTED",
            "provider": "tela",
            "accelerator_id": strategy.accelerator_id,
            "message": (
                f"Tela 当前仅开放基础配方 native20（20 步 Euler），不支持 {strategy.accelerator_id}。"
                "请切换至 native20，或改选 ComfyUI 执行 PDD8。"
            ),
        })
    if strategy.second_pass.enabled:
        blockers.append({
            "code": "TELA_SECOND_PASS_UNSUPPORTED",
            "provider": "tela",
            "message": "Tela 当前不支持二次采样精修（标准二采 / LMS），请关闭二采或改选 ComfyUI。",
        })
    if strategy.upscale.enabled:
        blockers.append({
            "code": "TELA_IN_PRODUCTION_UPSCALE_UNSUPPORTED",
            "provider": "tela",
            "message": "Tela 不支持制片期单镜超分；如需 Tela 超分，请关闭制片期超分并在验收后高清化面板选用 Tela。",
        })
    if strategy.style_loras:
        blockers.append({
            "code": "TELA_LORA_UNSUPPORTED",
            "provider": "tela",
            "message": "Tela 首期基础配方暂未开放风格 LoRA，请清除风格 LoRA 或改选 ComfyUI。",
        })
    if shots_with_motion_loras:
        joined = "、".join(shots_with_motion_loras)
        blockers.append({
            "code": "TELA_LORA_UNSUPPORTED",
            "provider": "tela",
            "shots": list(shots_with_motion_loras),
            "message": f"镜头 {joined} 配置了动作 LoRA，Tela 首期基础配方暂未开放动作 LoRA，请改选 ComfyUI。",
        })
    return blockers


def strategy_options(db, settings=None) -> dict:
    """The full option matrix the director UI renders."""
    sp_blockers = _optional_capability_blockers(db, settings, "second_pass")
    vid_blockers = _optional_capability_blockers(db, settings, "video_reference")
    aud_blockers = _optional_capability_blockers(db, settings, "audio_reference")
    lms_blockers = second_pass_blockers(LMS_SECOND_PASS_RECIPE, INT8_VARIANT_ID, db, settings)
    return {
        "model_variants": model_variant_options(),
        "accelerators": accelerator_options(db, settings),
        "render_backends": render_backends_options(db, settings),
        "fl2va": fl2va_options(db, settings),
        "second_pass": {
            "supported": not sp_blockers,
            "recipes": [STANDARD_SECOND_PASS_RECIPE, LMS_SECOND_PASS_RECIPE],
            "generation_modes": ["Ref2VA"],
            "blockers": sp_blockers,
            "recipe_options": {
                STANDARD_SECOND_PASS_RECIPE: {
                    "supported": not sp_blockers, "blockers": sp_blockers,
                    "variant_ids": [INT8_VARIANT_ID],
                    "generation_modes": ["Ref2VA"],
                },
                LMS_SECOND_PASS_RECIPE: {
                    "supported": not lms_blockers, "blockers": lms_blockers,
                    "variant_ids": [INT8_VARIANT_ID],
                    "generation_modes": ["Ref2VA"],
                    "experimental": True,
                    "lms_strength": {"min_exclusive": 0.0, "max": 1.0, "default": LMS_DEFAULT_STRENGTH},
                },
            },
        },
        "reference_loaders": {
            "video_reference": {"supported": not vid_blockers, "blockers": vid_blockers},
            "audio_reference": {"supported": not aud_blockers, "blockers": aud_blockers},
        },
        "upscale": upscale_options(db, settings),
        "optional_capabilities": optional_capabilities_overview(db, settings),
    }


def second_pass_blockers(recipe_id: str, variant_id: str, db, settings=None) -> list[dict]:
    """Project the selected second-pass recipe through the existing setup facts."""
    if variant_id != INT8_VARIANT_ID:
        return [{"code": "VARIANT_RECIPE_UNVERIFIED", "variant_id": variant_id,
                 "message": "该模型变体尚未验证所选的二采配方。"}]
    if recipe_id == STANDARD_SECOND_PASS_RECIPE:
        return _optional_capability_blockers(db, settings, "second_pass")

    from shine.comfyops.capability import CAPABILITY_H3_LMS
    from shine.comfyops.setup_summary import capability_report, resolve_installation

    if db is not None:
        report = capability_report(db, settings, CAPABILITY_H3_LMS, project_id=None,
                                   installation=resolve_installation(db, settings)["selected"])
        if report["state"] in {"READY", "VERIFIED_RENDER"}:
            return []
        step = report.get("next_step") or {}
        return [{"code": "LMS_BACKEND_UNAVAILABLE", "capability": CAPABILITY_H3_LMS,
                 "message": step.get("reason") or report["summary"], "state": report["state"],
                 "causes": report.get("advisories") or []}]
    return [{"code": "LMS_BACKEND_UNAVAILABLE", "capability": CAPABILITY_H3_LMS,
             "message": "请在基础配置核验 H3 LMS 细节精修。"}]


def strategy_blockers(strategy: GenerationStrategy, db, settings=None) -> list[dict]:
    """Named blockers that make this strategy not shootable as-is.

    A blocked strategy is refused at package build and job creation; it never
    falls back to another variant, accelerator or backend.
    """
    blockers: list[dict] = []
    if strategy.generation_mode in {"I2VA", "L2VA", "FL2VA"}:
        if strategy.model_variant_id != FL2VA_VARIANT_ID:
            blockers.append({
                "code": "MODEL_VARIANT_MODE_MISMATCH",
                "generation_mode": strategy.generation_mode,
                "variant_id": strategy.model_variant_id,
                "expected_variant_id": FL2VA_VARIANT_ID,
                "message": f"{strategy.generation_mode} 模式必须使用 {FL2VA_VARIANT_ID} 变体，不能与 Ref2VA 变体混用。",
            })
        if strategy.accelerator_id not in FL2VA_ACCELERATORS:
            blockers.append({
                "code": "FL2VA_ACCELERATOR_UNSUPPORTED",
                "generation_mode": strategy.generation_mode,
                "accelerator_id": strategy.accelerator_id,
                "supported": list(FL2VA_ACCELERATORS),
                "message": (
                    f"{strategy.generation_mode} 模式不支持加速配方 {strategy.accelerator_id}，"
                    f"可选：{', '.join(FL2VA_ACCELERATORS)}。"
                ),
            })
        else:
            from shine.comfyops.setup_summary import fl2va_machine_readiness

            readiness = fl2va_machine_readiness(db, settings, accelerator_id=strategy.accelerator_id)
            if readiness.get("available") is not True:
                blockers.append({
                    "code": "STRATEGY_BLOCKED",
                    "reason_code": "FL2VA_BACKEND_UNAVAILABLE",
                    "generation_mode": strategy.generation_mode,
                    "accelerator_id": strategy.accelerator_id,
                    "missing_nodes": list(readiness.get("missing_nodes") or []),
                    "missing_weights": list(readiness.get("missing_weights") or []),
                    "causes": list(readiness.get("blockers") or []),
                    "message": (
                        f"已选定 {strategy.generation_mode} 模式，但本机缺少 FL2VA 依赖："
                        + ("、".join(
                            list(readiness.get("missing_nodes") or [])
                            + list(readiness.get("missing_weights") or [])
                        ) or "未就绪")
                        + "。请在基础配置核对 H3 FL2VA 可选能力包。"
                    ),
                })
        if strategy.second_pass.enabled:
            blockers.append({
                "code": "SECOND_PASS_UNSUPPORTED_FOR_MODE",
                "generation_mode": strategy.generation_mode,
                "recipe_id": strategy.second_pass.recipe_id,
                "message": (
                    "第一期二次精修（标准尾段精修 / LMS）仅支持 Ref2VA 模式，"
                    "I2VA / FL2VA 暂不支持开启二次精修。"
                ),
            })
    else:
        for option in model_variant_options():
            if option["variant_id"] == strategy.model_variant_id:
                if not option["verified"]:
                    blockers.append({
                        "code": "MODEL_VARIANT_NOT_ACCEPTED",
                        "variant_id": strategy.model_variant_id,
                        "acceptance_status": option["acceptance_status"],
                    })
                break
        else:
            blockers.append({
                "code": "MODEL_VARIANT_UNKNOWN",
                "variant_id": strategy.model_variant_id,
            })
        spec = ACCELERATORS.get(strategy.accelerator_id)
        if spec is None:
            blockers.append({
                "code": "ACCELERATOR_UNKNOWN",
                "accelerator_id": strategy.accelerator_id,
            })
        elif spec["requires_pdd"] is None:
            blockers.append({
                "code": "ACCELERATOR_UNVERIFIED",
                "accelerator_id": strategy.accelerator_id,
            })
        elif strategy.accelerator_id == PIKA_ACCELERATOR_ID:
            if (strategy.model_variant_id != INT8_VARIANT_ID or strategy.second_pass.enabled
                    or strategy.style_loras or strategy.upscale.enabled):
                blockers.append({
                    "code": "PIKA_REF2VA_UNSUPPORTED",
                    "message": "Pika 6步只支持 Ref2VA INT8 单采；请关闭二采、制片期超分和额外 LoRA，或换回原配方。",
                })
            if db is not None:
                blockers.extend(_optional_capability_blockers(db, settings, CAPABILITY_H3_PIKA))
        elif spec["requires_pdd"]:
            blockers.extend(_optional_capability_blockers(db, settings, "pdd"))
        if strategy.second_pass.enabled and strategy.accelerator_id != PIKA_ACCELERATOR_ID:
            blockers.extend(
                second_pass_blockers(strategy.second_pass.recipe_id, strategy.model_variant_id, db, settings)
            )
    if strategy.upscale.enabled:
        from shine.comfyops.setup_summary import relayvsr_machine_readiness

        readiness = relayvsr_machine_readiness(db, settings)
        if readiness.get("available") is not True:
            blockers.append({
                "code": "UPSCALE_BACKEND_UNAVAILABLE",
                "engine": strategy.upscale.engine,
                "detail": readiness.get("blockers") or readiness.get("status"),
            })
    if strategy.style_loras:
        from shine.comfyops.loras import StyleLoraError, evaluate_style_lora_selection

        try:
            evaluate_style_lora_selection(
                db,
                settings,
                strategy.style_loras,
                variant_id=strategy.model_variant_id,
            )
        except StyleLoraError as exc:
            blockers.append({
                "code": exc.code,
                "message": exc.message,
                "detail": exc.message,
                "details": exc.details,
            })
    return blockers


def strategy_summary(strategy: GenerationStrategy) -> dict:
    """A compact, human-facing description of the strategy."""
    return {
        "schema_version": strategy.schema_version,
        **({"generation_mode": strategy.generation_mode} if strategy.generation_mode != "Ref2VA" else {}),
        "model_variant_id": strategy.model_variant_id,
        "accelerator_id": strategy.accelerator_id,
        **({"fl2va_accelerator_id": strategy.fl2va_accelerator_id} if strategy.fl2va_accelerator_id else {}),
        "second_pass_enabled": strategy.second_pass.enabled,
        **({"second_pass_recipe_id": strategy.second_pass.recipe_id,
            "lms_strength": strategy.second_pass.lms_strength}
           if strategy.second_pass.enabled and strategy.second_pass.recipe_id == LMS_SECOND_PASS_RECIPE else {}),
        "upscale_enabled": strategy.upscale.enabled,
        "style_loras": [item.canonical_dict() for item in strategy.style_loras],
        "strategy_sha256": strategy.strategy_sha256(),
    }
