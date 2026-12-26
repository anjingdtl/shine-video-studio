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
MV_COMPILER_VERSION = "shine-h3-mv-compiler/1.3.0"
#: Next unused MV compiler revision used when a segment carries explicit adopted
#: vocal/role performance staging (leaving historical 1.3.0 behavior byte-identical).
MV_COMPILER_VERSION_PERFORMANCE = "shine-h3-mv-compiler/1.4.0"
# Exact opt-in motion-reference wording; ordinary and adopted-vocal rendering keep 1.3/1.4.
MV_COMPILER_VERSION_DANCE_REFERENCE = "shine-h3-mv-compiler/1.5.0"
# Opt-in composition/staging reference role (group opening ordinary picture); 1.3/1.4/1.5
# inputs keep their exact published bytes.
MV_COMPILER_VERSION_COMPOSITION = "shine-h3-mv-compiler/1.6.0"
MV_WORKFLOW_DEFINITION = "shine.mv.ref2va.v1"

MV_PERFORMANCE_MODES = ("singing", "dance", "narrative", "plate")
MV_AUDIO_LOCK_MODES = ("latent_mask", "add_guide", "none")
#: The four MV continuation strategies.  ``latent_hold`` is the default (server-decided),
#: ``internal_cut`` is an in-shot hard cut, ``video_context`` allows a new framing and
#: ``independent`` is a plain cut.  ``tail_context`` and ``last_frame`` are retired: they
#: re-rendered the previous take's pixels from fresh noise and every generation drifted
#: towards the model's idealised face (2026-12-10 measurement), so no MV production path
#: consumes them any more.
MV_CONTINUITY_MODES = ("latent_hold", "video_context", "internal_cut", "independent")
#: Names a historical work may still carry in its ledger.  They are never executable again;
#: they only identify a work that has to be restarted on the current engine.
MV_RETIRED_CONTINUITY_MODES = ("tail_context", "last_frame")
MV_RETIRED_CONTINUITY_MESSAGE = (
    "该MV作品使用的旧版接续策略已停止支持。请新建MV项目，使用新版钉住续写能力重新开始制作。"
)

__all__ = [
    "MV_AUDIO_LOCK_MODES",
    "MV_COMPILER_VERSION",
    "MV_COMPILER_VERSION_PERFORMANCE",
    "MV_COMPILER_VERSION_DANCE_REFERENCE",
    "MV_COMPILER_VERSION_COMPOSITION",
    "MV_CONTINUITY_MODES",
    "MV_PERFORMANCE_MODES",
    "MV_PIPELINE_KIND",
    "MV_RETIRED_CONTINUITY_MESSAGE",
    "MV_RETIRED_CONTINUITY_MODES",
    "MV_WORKFLOW_DEFINITION",
]
