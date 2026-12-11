"""Manual4 H3 Ref2VA adapter delegating to the unified ``shine.foundation.h3`` engine."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from shine.foundation.h3 import (
    ACCELERATORS,
    FL2VA_ACCELERATORS,
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    MAX_AUDIO_SLOTS,
    MAX_IMAGE_SLOTS,
    MAX_STYLE_LORAS,
    MAX_TOTAL_SLOTS,
    MAX_VIDEO_SLOTS,
    CompiledWorkflow,
    GenerationStrategy,
    GraphCompileError,
    H3ExecutionError,
    ModePolicyError,
    ModeResolution,
    MotionLoraSpec,
    SecondPassSpec,
    ShotStrategyProjection,
    StyleLoraConfig,
    StyleLoraError,
    StyleLoraSpec,
    UpscaleConfig,
    apply_motion_lora_triggers,
    apply_style_lora_triggers,
    compile_h3_graph,
    compile_h3_ref2va_graph,
    evaluate_style_lora_selection,
    extract_continuity_still_frame,
    extract_continuity_video_segment,
    extract_first_frame_png,
    extract_last_frame_png,
    extract_video_output,
    fl2va_machine_readiness_for_platform,
    has_specialized_motion_lora_intent,
    project_h3_motion_loras,
    project_strategy_for_shot_mode,
    resolve_h3_motion_loras,
    resolve_shot_generation_mode,
    same_scene_cut_anchor_timestamp,
    same_scene_cut_window,
    validate_motion_lora_preset,
    verified_variants_catalog,
    verify_frozen_motion_loras,
)


@dataclass
class M4GraphCompileError(Exception):
    code: str
    message: str
    details: dict[str, Any] | None = None

    def __str__(self) -> str:
        return self.message


M4SecondPassSpec = SecondPassSpec
M4CompiledWorkflow = CompiledWorkflow

IMAGE_REFERENCE_LIMIT = MAX_IMAGE_SLOTS
AUDIO_REFERENCE_LIMIT = MAX_AUDIO_SLOTS
VIDEO_REFERENCE_LIMIT = MAX_VIDEO_SLOTS
TOTAL_REFERENCE_LIMIT = MAX_TOTAL_SLOTS


def compile_m4_h3_workflow(
    *,
    generation_mode: str = "Ref2VA",
    variant_id: str | None = None,
    accelerator_id: str | None = None,
    second_pass: M4SecondPassSpec | None = None,
    aspect_ratio: str = "16:9",
    resolution_scale: float = 1.0,
    image_count: int = 1,
    audio_count: int = 0,
    video_count: int = 0,
    video_soundtracks: Sequence[int] = (),
    first_frame_guide_slot: int | None = None,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
    tail_latent: bool = False,
    hold_latent_frames: int | None = None,
    render_frames: int | None = None,
) -> CompiledWorkflow:
    """Single mode-aware graph compiler adapter for Manual4 (Ref2VA / I2VA / FL2VA)."""
    _ = (aspect_ratio, resolution_scale)
    try:
        return compile_h3_graph(
            generation_mode=generation_mode,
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
            style_loras=style_loras,
            motion_loras=motion_loras,
            tail_latent=tail_latent,
            hold_latent_frames=hold_latent_frames,
            render_frames=render_frames,
        )
    except (GraphCompileError, H3ExecutionError) as exc:
        code_map = {
            "ACCELERATOR_UNKNOWN": "M4_ACCELERATOR_UNKNOWN",
            "ACCELERATOR_UNVERIFIED": "M4_ACCELERATOR_UNVERIFIED",
        }
        raise M4GraphCompileError(code_map.get(exc.code, exc.code), str(exc), getattr(exc, "details", None)) from exc


def compile_m4_ref2va_workflow(
    *,
    variant_id: str = "h3-ref2va-int8-convrot",
    accelerator_id: str = "pdd8",
    second_pass: M4SecondPassSpec | None = None,
    aspect_ratio: str = "16:9",
    resolution_scale: float = 1.0,
    image_count: int,
    audio_count: int = 0,
    video_count: int = 0,
    video_soundtracks: Sequence[int] = (),
    first_frame_guide_slot: int | None = None,
    object_info: dict[str, Any] | None = None,
    low_vram_attention: bool | None = None,
    style_loras: Sequence[StyleLoraSpec] = (),
    motion_loras: Sequence[MotionLoraSpec] = (),
) -> CompiledWorkflow:
    _ = (aspect_ratio, resolution_scale)
    try:
        return compile_h3_ref2va_graph(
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
            style_loras=style_loras,
            motion_loras=motion_loras,
        )
    except (GraphCompileError, H3ExecutionError) as exc:
        code_map = {
            "ACCELERATOR_UNKNOWN": "M4_ACCELERATOR_UNKNOWN",
            "ACCELERATOR_UNVERIFIED": "M4_ACCELERATOR_UNVERIFIED",
        }
        raise M4GraphCompileError(code_map.get(exc.code, exc.code), str(exc), getattr(exc, "details", None)) from exc


__all__ = [
    "verify_frozen_motion_loras",
    "validate_motion_lora_preset",
    "resolve_h3_motion_loras",
    "has_specialized_motion_lora_intent",
    "project_h3_motion_loras",
    "apply_motion_lora_triggers",
    "MotionLoraSpec",
    "ACCELERATORS",
    "AUDIO_REFERENCE_LIMIT",
    "FL2VA_ACCELERATORS",
    "FL2VA_DEFAULT_ACCELERATOR_ID",
    "FL2VA_VARIANT_ID",
    "GenerationStrategy",
    "IMAGE_REFERENCE_LIMIT",
    "M4CompiledWorkflow",
    "M4GraphCompileError",
    "M4SecondPassSpec",
    "MAX_STYLE_LORAS",
    "ModePolicyError",
    "ModeResolution",
    "ShotStrategyProjection",
    "StyleLoraConfig",
    "StyleLoraError",
    "StyleLoraSpec",
    "TOTAL_REFERENCE_LIMIT",
    "UpscaleConfig",
    "VIDEO_REFERENCE_LIMIT",
    "apply_style_lora_triggers",
    "compile_m4_h3_workflow",
    "compile_m4_ref2va_workflow",
    "evaluate_style_lora_selection",
    "extract_continuity_still_frame",
    "extract_continuity_video_segment",
    "extract_first_frame_png",
    "extract_last_frame_png",
    "extract_video_output",
    "fl2va_machine_readiness_for_platform",
    "project_strategy_for_shot_mode",
    "resolve_shot_generation_mode",
    "same_scene_cut_anchor_timestamp",
    "same_scene_cut_window",
    "verified_variants_catalog",
]
