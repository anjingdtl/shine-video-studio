"""Shine MV Studio V1.0 — independent music-driven H3 video production pipeline.

Single-source-of-truth invariants:
- Master audio decoded sample coordinates are the sole authoritative timeline.
- ``H3PromptCompiler.compile_mv`` is the sole MV prompt compiler.
- ``compile_mv_ref2va_workflow`` is the sole MV ComfyUI graph compiler.
- Execution runs on Shine's shared SQLite ledger, ResourceScheduler GPU lease,
  and resident Worker — never a second database or competing GPU scheduler.
"""

from __future__ import annotations

MV_PIPELINE_KIND = "mv"
MV_COMPILER_VERSION = "shine-h3-mv-compiler/1.2.0"
MV_WORKFLOW_DEFINITION = "shine.mv.ref2va.v1"

MV_PERFORMANCE_MODES = ("singing", "dance", "narrative", "plate")
MV_AUDIO_LOCK_MODES = ("latent_mask", "add_guide", "none")
MV_CONTINUITY_MODES = ("latent_hold", "tail_context", "video_context", "internal_cut", "independent")

__all__ = [
    "MV_AUDIO_LOCK_MODES",
    "MV_COMPILER_VERSION",
    "MV_CONTINUITY_MODES",
    "MV_PERFORMANCE_MODES",
    "MV_PIPELINE_KIND",
    "MV_WORKFLOW_DEFINITION",
]
