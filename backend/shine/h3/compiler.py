from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from shine.asset_identity import character_reference_matches
from shine.foundation.h3_audio import (
    DIEGETIC_SOUNDSCAPE_CONTRACT,
    H3Dialogue,
    read_h3_dialogue,
    sanitize_foley_sfx_text,
    sanitize_h3_camera_and_motion_text,
    sanitize_h3_dialogue_text,
    sanitize_non_vocal_style_text,
    sanitize_positive_performance_text,
    strip_h3_markdown_formatting,
)
from shine.foundation.h3_references import (
    ReferenceDurationError,
    validate_reference_media_durations,
    video_reference_purpose,
)
from shine.h3.film_type import empty_shot_film_type_sentence, film_type_sentence
from shine.h3.narrator import is_narrator_speaker, narrator_sentence
from shine.h3.spoken_language import (
    DEFAULT_SPOKEN_LANGUAGE,
    canonical_spoken_language,
)
from shine.schemas import (
    CompiledPrompt,
    ContactStage,
    ContinuityMode,
    DialogueLine,
    DistanceBand,
    Facing,
    FrameRole,
    FrameZone,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotSpec,
    StyleBible,
    TemporalBeat,
)

# Pinned official skill material from MiniMax-AI/MiniMax-H3 commit
# d21241f0a4b3acbb34c97dae47fa417b7065e438 (skills/h3-prompt-writing).
LEGACY_AUDIO_COMPILER_VERSION = "shine-h3-compiler/1.2.1"
LEGACY_STYLE_COMPILER_VERSION = "shine-h3-compiler/1.2.2"
LEGACY_SOUND_COMPILER_VERSION = "shine-h3-compiler/1.2.3"
# 1.3.0 rewrites the audio contracts as positive sound descriptions.  The older
# fixed sentences enumerated forbidden vocal acts ("narration, voice-over,
# whispering, mumbling, singing, humming..."); a video model reads those as
# concepts to render, not as prohibitions, and the enumeration primed exactly
# the unscripted foreign-language narration it tried to forbid.  The new
# sentences state what the soundtrack contains and anchor every voice to the
# project language instead.  Historical versions stay byte-identical so stored
# requests remain verifiable.
#
# Version-drift reconciliation (2026-11-21, plan R6b): the silent-shot ambience
# sanitizer, the silent language-world anchor and the subject appearance wording
# were added to 1.3.0 *without* a version bump, so the ledger holds two different
# byte variants both pinned as ``1.3.0``.  ``1.3.0`` keeps the current (anchored)
# bytes; ``1.3.0-original`` is a replay-only identity that reproduces the exact
# pre-anchoring bytes.  The single provenance verifier falls back to it for stored
# ``1.3.0`` requests whose bytes predate the anchor.  Neither historical variant is
# ever rewritten.  New prompt behaviour never lands in a released version
# again: it goes into the next one, so a stored request always replays.
LEGACY_ANCHORED_COMPILER_VERSION = "shine-h3-compiler/1.3.0"
LEGACY_PRE_ANCHOR_COMPILER_VERSION = "shine-h3-compiler/1.3.0-original"
# 1.4.0 is the native in-shot timeline: each internal cut becomes its own
# "[Shot N] At MM:SS.mmm" block, the summary names the real use of every
# reference, and the camera is written as prose.
LEGACY_TIMELINE_COMPILER_VERSION = "shine-h3-compiler/1.4.0"
# The same drift happened again under 1.4.0: commit 40042d2 (2026-11-22) added
# the dialogue sanitizer, the silent-shot style sanitizer and the silent-shot
# environment sanitizer to 1.4.0 *without* a version bump.  Requests frozen
# before it (16 real 1.4.0 requests in the ledger, 6 of them touched by the
# sanitizers) no longer replayed.  As with 1.3.0, ``1.4.0`` keeps the current
# (sanitizing) bytes and ``1.4.0-original`` is a replay-only identity that
# reproduces the pre-sanitizing bytes; neither is ever rewritten.
LEGACY_PRE_SANITIZE_COMPILER_VERSION = "shine-h3-compiler/1.4.0-original"
# 2.0.0 is the thin shell over a rich timeline: the reference sections bind
# each label in one sentence, the frozen-style header and the other meta
# instructions are gone, the second-by-second performance is prose, and every
# spoken line sits inside the [Shot N] block that performs it.
LEGACY_THIN_SHELL_COMPILER_VERSION = "shine-h3-compiler/2.0.0"
# 2.1.0 anchors every character reference token (``{{Ck}}``) inside shot prose
# directly to its request-local ``<Subject n>`` label, strengthens explicit
# outfit/hairstyle preservation, and distinguishes scene, prop and continuity
# ``<Picture k>`` roles so H3 never confuses an environment plate with a prop or
# preceding final frame.
LEGACY_ANCHORED_TOKENS_COMPILER_VERSION = "shine-h3-compiler/2.1.0"
# 2.2.0 scopes the project-wide locked story facts to what this shot can show.
# 2.1.0 emitted every one of them into every shot, so a solo shot of one
# character also carried the other character's appearance bio, the props the
# shot never uses and the plan's own structure note ("two scenes, split into 8
# shots"), and H3 rendered that off-screen cast into frame.  The scoping lands
# here, in the next version: 2.1.0 keeps its released bytes, so every stored
# 2.1.0 request still replays through the single provenance verifier.
LEGACY_SCOPED_FACTS_COMPILER_VERSION = "shine-h3-compiler/2.2.0"
# 2.3.0 puts soft last_frame opening continuity at the top of [Shot 1] (anchoring
# 0.0s posture and held props before the new beat so actions do not repeat) and
# tightens per-shot story-fact scoping for appearance-only off-cast bios and
# English ``and``-joined prop inventories.  All pre-2.3.0 versions keep their
# exact released bytes.
LEGACY_HANDOFF_V23_COMPILER_VERSION = "shine-h3-compiler/2.3.0"
# 2.4.0 aligns last_frame shots with physical MiniMaxH3AddGuide(frame_idx=0):
# downgrades the empty scene plate to architectural/spatial geometry only so it
# never overrides the preceding final frame's lighting, exposure, or color
# temperature, and instructs strict forward motion without rewinding.  CUT shots
# remain byte-identical to 2.3.0, and <=2.3.0 historical requests keep their bytes.
LEGACY_CONTINUITY_COLOR_V24_COMPILER_VERSION = "shine-h3-compiler/2.4.0"
# 2.5.0 introduces acting-driven compilation (Plan 20261127): fronts static set
# environment (Space/Light/Air) and scoped story facts before performance,
# interleaves timeline windows with timed dialogue in chronological order inside
# each [Shot N] block so pre-speech micro-expression ramps sit immediately before
# their spoken line, and renders controlled 4D vocal delivery cues outside <d>.
# All <=2.4.0 historical versions stay byte-identical for exact provenance replay.
LEGACY_ACTING_V25_COMPILER_VERSION = "shine-h3-compiler/2.5.0"
# 2.6.0 fixes three real-render continuity/repetition defects found in 2.5.0
# sample verification while keeping <=2.5.0 byte-identical for provenance replay:
# (1) resolves {{Ck}} tokens inside blocking.placements[].posture/props so raw
#     tokens never leak into "In frame:",
# (2) avoids duplicating the full-shot story_beat spoiler before a populated
#     second-by-second timeline (preventing H3 from executing one-shot prop
#     actions twice, e.g. placing a second key over the first), and
# (3) reinforces spatial landmark-side and continuous visible-motion anchoring
#     on last_frame joins so performers and hidden props never teleport.
LEGACY_CONTINUITY_CLEAN_V26_COMPILER_VERSION = "shine-h3-compiler/2.6.0"
# 2.7.0 supports 4-view scene-sheet single/dual camera-angle routing
# (``scene_angle_opening:*`` + ``scene_angle_ending:*`` architectural/terrain
# anchors for cross-direction camera moves) and weaves structured cinematic
# camera height and foreground parallax into natural English prose without
# leaking internal enum keys. All <=2.6.0 historical versions stay
# byte-identical for exact provenance replay.
LEGACY_SCENE_ANGLE_V27_COMPILER_VERSION = "shine-h3-compiler/2.7.0"
# 2.8.0 tightens narrative continuity in rendered Ref2VA prompts: preserves
# described background ensembles/armies/crowds against empty scene plates so
# pull-back wide shots never evaporate secondary figures, and instructs clean
# final-syllable speech completion with a closed-mouth beat before the cut.
LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION = "shine-h3-compiler/2.8.0"
# 2.9.0 (plan 20261128, cinematic immersion): (1) a dialogue-free shot asks for a
# full diegetic soundscape (window ``sfx`` summarized with the ambience) instead
# of repeating that it is non-vocal four times; (2) each timeline window weaves
# its ``world_reaction`` behind the action and its ``sfx`` in front of the
# camera, so one window carries picture, set and sound together; (3) the model's
# own music is off by default (``non_diegetic_music`` is ``N/A`` unless
# ``sound.music_opt_in`` is ``"true"``); (4) the last_frame opening sentence is
# one dense anchor.  The soundscape head sentence is the contract the post-render
# audio boundary reads: a 2.9.0 dialogue-free render keeps H3's own track.  All
# <=2.8.0 historical versions stay byte-identical for exact provenance replay.
LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION = "shine-h3-compiler/2.9.0"
# 2.10.0 (plan 20261129, world stage + camera-first directing): (1) flips
# opening word order to camera-first (deterministic ``camera_setup`` vantage +
# camera prose before ``In frame:`` actor world positions and ``gaze_target``),
# eliminating lens-baiting ``turned three-quarter toward screen-right`` and
# shielding internal ``camera_setup`` / ``focus_subject`` keys; (2) renders props
# by structured ``prop_state`` (``planted_or_placed`` opens gripping the already-
# planted/placed prop from 0.0s instead of ``holding``; ``concealed`` omits
# 0.0s held prop); (3) adds concise closed-mouth silent-listener isolation beside
# single-speaker lines in multi-subject shots.  All <=2.9.0 historical versions
# stay byte-identical for exact provenance replay.
LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION = "shine-h3-compiler/2.10.0"
# 2.11.0: clean performance windows and describe closed lips at the end of
# spoken lines. Existing versions keep their exact prompt bytes.
LEGACY_ACTING_V211_COMPILER_VERSION = "shine-h3-compiler/2.11.0"
# 2.12.0: anchor non-held prop <Picture k> references to explicit physical
# support surfaces in subject_definitions and [Shot 1] to prevent mid-air
# floating props.  All <=2.11.0 historical versions stay byte-identical.
LEGACY_GROUNDING_V212_COMPILER_VERSION = "shine-h3-compiler/2.12.0"
# 2.13.0: director style converges to image generation only; skip emitting
# legacy ``camera["director_style"]`` prose in ``_camera_narrative()`` while
# keeping all <=2.12.0 historical versions byte-identical.
LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION = "shine-h3-compiler/2.13.0"
# 2.14.0: H3 antipitfall guardrails — positive camera/motion sanitization,
# flush-base + contact-shadow non-held prop grounding, descriptive environment
# formatting, solo lateral-track exclusivity anchor, and final ``**`` stripping.
# All <=2.13.0 historical versions stay byte-identical for provenance replay.
LEGACY_ANTIPITFALL_V214_COMPILER_VERSION = "shine-h3-compiler/2.14.0"
# 2.15.0: preserve the reference shaft and visible face when holding a long prop.
LEGACY_HELD_SHAFT_V215_COMPILER_VERSION = "shine-h3-compiler/2.15.0"
# 2.16.0: preserve the whole shaft and attached head when the prop is resting on a surface.
LEGACY_GROUNDED_SHAFT_V216_COMPILER_VERSION = "shine-h3-compiler/2.16.0"
# 2.17.0: use one subject identity per bound performer and close lips during off-screen speech.
LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION = "shine-h3-compiler/2.17.0"
# 2.18.0: same-scene cut with a compatible photographed anchor or the opening set plate.
LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION = "shine-h3-compiler/2.18.0"
# 2.19.0: stage and edit Ref2VA shots from ShotSpec rather than global style prose.
LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION = "shine-h3-compiler/2.19.0"
# 2.20.0: physical continuity — the world's own distances, who performs each window,
# and who is in the picture after each in-shot cut, all read off what the shot froze.
LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION = "shine-h3-compiler/2.20.0"
# 2.21.0: director expression & spatial convergence — Subject defines identity only
# ("whenever visible", never forcing every-frame presence), off-screen speakers stay
# sound-only, empty frames stay character-free, FormationGap.note adds non-redundant
# qualitative terrain context, and close/MCU framing stays protected from distant armies.
LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION = "shine-h3-compiler/2.21.0"
# 2.22.0: controlled I2VA / FL2VA prompt convergence — zero dangling <Subject>/<Audio>/
# <Video> labels in I2VA/FL2VA prose, empty-environment I2VA first-frame crowd-free lock,
# and pixel-locked tail-frame continuity phrasing. Ref2VA stays byte-identical to 2.21.0,
# and all 29 historical versions (1.2.1..2.21.0) replay byte-for-byte unchanged.
LEGACY_FL2VA_V222_COMPILER_VERSION = "shine-h3-compiler/2.22.0"
# 2.23.0: RTX 5080 real-machine A/B fix for unpopulated I2VA / FL2VA empty-environment shots —
# omit performer acting prose, global Blocking/Editing rhythm/Color palette/Lighting overrides,
# human-performer film-type wording, FL2VA "and posture", and action-impact Foley in empty
# I2VA/FL2VA scenes so locked empty plates stay free of hallucinated people or light sources.
# Ref2VA stays byte-identical to 2.21.0/2.22.0, and all 30 historical versions (1.2.1..2.22.0)
# replay byte-for-byte unchanged.
LEGACY_FL2VA_EMPTY_CLEAN_V223_COMPILER_VERSION = "shine-h3-compiler/2.23.0"
# Historical compatibility / exact provenance replay only (rolled back from
# formal production after real A/B video reference regression). Never use as
# default or in formal automatic production.
NATIVE_MULTIMODAL_COMPILER_VERSION = "shine-h3-compiler/2.24.0"
# 2.25.0 (7-stage continuous visual context + internal narrative CUT):
# For ``last_frame`` segments with ``boundary_kind == "internal_cut"`` and
# ``pre_roll_s > 0``, [Shot 1] holds the preceding final frame briefly from
# 0.00s to P with no spoken dialogue and no new story action, and [Shot 2]
# opens at P with a clean hard cut to the new framing/scene/cast (shifting any
# subsequent story internal cuts to [Shot 3]+). Continuous ``last_frame``,
# independent ``cut``, ``same_scene_cut``, I2VA/FL2VA, and all historical
# versions (1.2.1..2.24.0) stay byte-identical for exact provenance replay.
INTERNAL_CUT_V225_COMPILER_VERSION = "shine-h3-compiler/2.25.0"
# Developer candidate, never selected by ordinary production. Keep the
# released-version registry separate until blind review supports promotion.
DIALOGUE_V226_COMPILER_VERSION = "shine-h3-compiler/2.26.0"
COMPILER_VERSION = INTERNAL_CUT_V225_COMPILER_VERSION
KNOWN_COMPILER_VERSIONS = (
    LEGACY_AUDIO_COMPILER_VERSION,
    LEGACY_STYLE_COMPILER_VERSION,
    LEGACY_SOUND_COMPILER_VERSION,
    LEGACY_ANCHORED_COMPILER_VERSION,
    LEGACY_PRE_ANCHOR_COMPILER_VERSION,
    LEGACY_TIMELINE_COMPILER_VERSION,
    LEGACY_PRE_SANITIZE_COMPILER_VERSION,
    LEGACY_THIN_SHELL_COMPILER_VERSION,
    LEGACY_ANCHORED_TOKENS_COMPILER_VERSION,
    LEGACY_SCOPED_FACTS_COMPILER_VERSION,
    LEGACY_HANDOFF_V23_COMPILER_VERSION,
    LEGACY_CONTINUITY_COLOR_V24_COMPILER_VERSION,
    LEGACY_ACTING_V25_COMPILER_VERSION,
    LEGACY_CONTINUITY_CLEAN_V26_COMPILER_VERSION,
    LEGACY_SCENE_ANGLE_V27_COMPILER_VERSION,
    LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION,
    LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
    LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION,
    LEGACY_ACTING_V211_COMPILER_VERSION,
    LEGACY_GROUNDING_V212_COMPILER_VERSION,
    LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
    LEGACY_HELD_SHAFT_V215_COMPILER_VERSION,
    LEGACY_GROUNDED_SHAFT_V216_COMPILER_VERSION,
    LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
    LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
    LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION,
    LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
    LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
    LEGACY_FL2VA_V222_COMPILER_VERSION,
    LEGACY_FL2VA_EMPTY_CLEAN_V223_COMPILER_VERSION,
    NATIVE_MULTIMODAL_COMPILER_VERSION,
    INTERNAL_CUT_V225_COMPILER_VERSION,
)
#: Versions that keep the pre-1.4.0 summary/retention/camera/shot-text behaviour.
LEGACY_SEMANTIC_VERSIONS = (
    LEGACY_AUDIO_COMPILER_VERSION,
    LEGACY_STYLE_COMPILER_VERSION,
    LEGACY_SOUND_COMPILER_VERSION,
    LEGACY_ANCHORED_COMPILER_VERSION,
    LEGACY_PRE_ANCHOR_COMPILER_VERSION,
)
#: Versions that keep the pre-2.0.0 shell (style-bible header, legal-form
#: reference sections, all spoken lines inside the [Shot 1] block).
LEGACY_SHELL_VERSIONS = (
    *LEGACY_SEMANTIC_VERSIONS,
    LEGACY_TIMELINE_COMPILER_VERSION,
    LEGACY_PRE_SANITIZE_COMPILER_VERSION,
)
#: Versions that keep the pre-2.1.0 prose/picture-role behaviour.
LEGACY_200_VERSIONS = (
    *LEGACY_SHELL_VERSIONS,
    LEGACY_THIN_SHELL_COMPILER_VERSION,
)
#: Versions that keep the pre-2.2.0 behaviour of emitting every locked story fact
#: into every shot.
LEGACY_210_VERSIONS = (
    *LEGACY_200_VERSIONS,
    LEGACY_ANCHORED_TOKENS_COMPILER_VERSION,
)
#: Versions that keep the 2.2.0 and earlier continuity-footer and scoping bytes.
LEGACY_220_VERSIONS = (
    *LEGACY_210_VERSIONS,
    LEGACY_SCOPED_FACTS_COMPILER_VERSION,
)
#: Versions that keep the 2.3.0 soft scene-lighting & continuity wording.
LEGACY_230_VERSIONS = (
    *LEGACY_220_VERSIONS,
    LEGACY_HANDOFF_V23_COMPILER_VERSION,
)
#: Versions that keep the 2.4.0 layout (timeline before environment before dialogue,
#: no 4D vocal delivery phrase).
LEGACY_240_VERSIONS = (
    *LEGACY_230_VERSIONS,
    LEGACY_CONTINUITY_COLOR_V24_COMPILER_VERSION,
)
#: Versions that keep the 2.5.0 behaviour (pre-timeline story_beat spoiler,
#: unresolved blocking posture tokens, pre-2.6.0 last_frame wording).
LEGACY_250_VERSIONS = (
    *LEGACY_240_VERSIONS,
    LEGACY_ACTING_V25_COMPILER_VERSION,
)
#: Versions that keep the 2.6.0 behaviour (single scene plate wording,
#: pre-2.7.0 camera height/parallax prose).
LEGACY_260_VERSIONS = (
    *LEGACY_250_VERSIONS,
    LEGACY_CONTINUITY_CLEAN_V26_COMPILER_VERSION,
)
#: Versions that keep the 2.7.0 behaviour (pre-2.8.0 speech completion and
#: empty-scene-plate background ensemble wording).
LEGACY_270_VERSIONS = (
    *LEGACY_260_VERSIONS,
    LEGACY_SCENE_ANGLE_V27_COMPILER_VERSION,
)
#: Versions that keep the 2.8.0 behaviour (music from a cue, the repeated
#: non-vocal contract on dialogue-free shots, five-key timeline windows, the long
#: last_frame opening sentence).
LEGACY_280_VERSIONS = (
    *LEGACY_270_VERSIONS,
    LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION,
)
#: Versions that keep the 2.9.0 behaviour (actor-first ``In frame:`` before camera,
#: ``turned three-quarter toward screen-right``, unconditional ``holding`` for props,
#: no closed-mouth silent-listener clause beside single-speaker lines).
LEGACY_290_VERSIONS = (
    *LEGACY_280_VERSIONS,
    LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
)
LEGACY_2100_VERSIONS = (
    *LEGACY_290_VERSIONS,
    LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION,
)
LEGACY_2110_VERSIONS = (
    *LEGACY_2100_VERSIONS,
    LEGACY_ACTING_V211_COMPILER_VERSION,
)
LEGACY_2120_VERSIONS = (
    *LEGACY_2110_VERSIONS,
    LEGACY_GROUNDING_V212_COMPILER_VERSION,
)
LEGACY_2130_VERSIONS = (
    *LEGACY_2120_VERSIONS,
    LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
)
LEGACY_2140_VERSIONS = (
    *LEGACY_2130_VERSIONS,
    LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
)
LEGACY_2150_VERSIONS = (
    *LEGACY_2140_VERSIONS,
    LEGACY_HELD_SHAFT_V215_COMPILER_VERSION,
)
LEGACY_2160_VERSIONS = (
    *LEGACY_2150_VERSIONS,
    LEGACY_GROUNDED_SHAFT_V216_COMPILER_VERSION,
)
LEGACY_2170_VERSIONS = (
    *LEGACY_2160_VERSIONS,
    LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
)
LEGACY_2180_VERSIONS = (
    *LEGACY_2170_VERSIONS,
    LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
)
#: Versions that keep the pre-2.20.0 shot text: no world distances, no window
#: performers, no sub-shot cast, and every one of them replays byte-identically.
LEGACY_2190_VERSIONS = (
    *LEGACY_2180_VERSIONS,
    LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION,
)
#: Versions that keep the pre-2.21.0 wording (every-frame subject retention,
#: legacy off-screen speaker handling, and 2.20.0 world/camera prose).
LEGACY_2200_VERSIONS = (
    *LEGACY_2190_VERSIONS,
    LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
)
#: Versions that keep the pre-2.22.0 I2VA/FL2VA wording (all 29 historical versions).
LEGACY_2210_VERSIONS = (
    *LEGACY_2200_VERSIONS,
    LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
)
#: Versions that keep the 2.22.0 and earlier I2VA/FL2VA wording (all 30 historical versions).
LEGACY_2220_VERSIONS = (
    *LEGACY_2210_VERSIONS,
    LEGACY_FL2VA_V222_COMPILER_VERSION,
)
#: Versions predating 2.25.0 internal-cut pre-roll compilation.
LEGACY_2240_VERSIONS = (
    *LEGACY_2220_VERSIONS,
    LEGACY_FL2VA_EMPTY_CLEAN_V223_COMPILER_VERSION,
    NATIVE_MULTIMODAL_COMPILER_VERSION,
)
RULE_VERSION = "h3-prompt-writing@d21241f0a4b3"
SKILL_SHA256 = "a7000443588ca3f145e3b3fd8900f14e0325dc460bd811268fac89a9dc8e56d0"
BASE_RULE_SHA256 = "2cfebc096a6e08370f288d468d90b60f7f9bcb938f94bf090816e910e48e75fc"
REF_RULE_SHA256 = "1e574f356716ad55612247ffb7bbccbcdb484ad96599d63c7dca1af186b1fab7"

MAX_IMAGES = 9
MAX_VIDEOS = 3
MAX_AUDIOS = 3
MAX_TOTAL = 12
MAX_MEDIA_DURATION_S = 15.0

BASE_SECTION_ORDER = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
REF_SECTION_ORDER = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
LABEL_PATTERN = re.compile(r"<(Subject|Picture|Video|Audio) (\d+)>")
SUBJECT_ALIAS_PATTERN = re.compile(r"<d>.*?</d>|<Subject \d+>", re.I | re.S)
CHARACTER_TOKEN_PATTERN = re.compile(r"\{\{C\d+\}\}")


class PromptCompilationError(ValueError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        self.code = code
        self.details = details or {}
        super().__init__(message)


@dataclass
class AlignInstruction:
    mode: GenerationMode
    duration_s: float
    last_shot: int = 1


@dataclass
class _Context:
    spec: ShotSpec
    style: StyleBible
    manifest: list[ReferenceManifestItem]
    label_to_asset: dict[str, str]
    asset_roles: dict[str, str]
    speaker_labels: dict[str, str]
    speaker_order: list[str]
    project_language: str = "Chinese"
    legacy_audio: bool = False
    legacy_style: bool = False
    legacy_sound: bool = False
    #: Replay-only: the pre-anchoring 1.3.0 bytes (no silent ambience sanitizer,
    #: no silent language-world anchor, original subject appearance wording).
    pre_anchor: bool = False
    #: Keeps the pre-1.4.0 summary/retention/camera/shot-text behaviour.
    legacy_semantics: bool = False
    #: Replay-only: the pre-sanitizing 1.4.0 bytes (dialogue text, the silent
    #: shot's style dimensions and its environment are emitted unsanitized).
    pre_sanitize: bool = False
    #: 2.0.0+: thin reference shell, performance timeline, dialogue inside the
    #: [Shot N] block that speaks it.
    thin_shell: bool = False
    #: 2.1.0+: resolve ``{{Ck}}`` tokens into ``<Subject n>``, state explicit
    #: outfit/hairstyle retention, and distinguish scene/prop/continuity pictures.
    anchored_v21: bool = False
    #: 2.2.0+: locked story facts are scoped to the shot's visible cast and props.
    scoped_facts: bool = False
    #: 2.3.0+: opening last_frame continuity sits at top of [Shot 1] and fact scoping
    #: catches appearance-only off-cast bios and English ``and``-joined props.
    handoff_v23: bool = False
    #: 2.4.0+: on last_frame shots, downgrade scene plate to architecture-only
    #: and anchor color/exposure/forward-time progression on continuity_derivative.
    continuity_color_v24: bool = False
    #: 2.5.0+: static environment fronted, timeline/dialogue interleaved chronologically,
    #: and controlled 4D vocal delivery phrases rendered before <d> tags.
    acting_v25: bool = False
    #: 2.6.0+: resolve {{Ck}} tokens inside blocking posture/props, omit redundant
    #: pre-timeline story_beat spoiler when timeline is populated, and anchor
    #: landmark-side & visible prop motion on last_frame joins.
    continuity_clean_v26: bool = False
    #: 2.7.0+: support scene_angle_opening:* / scene_angle_ending:* spatial anchors
    #: and natural English camera_height / foreground_parallax prose.
    scene_angle_v27: bool = False
    #: 2.8.0+: preserve described background crowds/formations against empty scene
    #: plates and enforce clean final-syllable speech completion before the cut.
    narrative_continuity_v28: bool = False
    #: 2.9.0+: diegetic soundscape on dialogue-free shots, world reaction and sfx
    #: woven into each timeline window, self-generated music off, dense last_frame
    #: opening sentence.
    immersion_foley_v29: bool = False
    #: 2.10.0+: camera-first word order, deterministic camera_setup vantage,
    #: gaze_target anchoring without lens-baiting three-quarter wording, prop_state
    #: handling, and closed-mouth silent-listener isolation on dialogue lines.
    camera_world_v210: bool = False
    #: 2.11.0+: clean positive performance windows and line-end mouth closure.
    acting_v211: bool = False
    #: 2.12.0+: anchor non-held prop <Picture k> references to physical support surfaces.
    grounding_v212: bool = False
    #: 2.13.0+: director style is image-only; omit legacy camera["director_style"] prose.
    director_style_image_only_v213: bool = False
    #: 2.14.0+: antipitfall guardrails (positive camera wording, contact-shadow prop grounding,
    #: descriptive environment normalization, solo lateral-track exclusivity, ``**`` stripping).
    antipitfall_v214: bool = False
    held_shaft_v215: bool = False
    grounded_shaft_v216: bool = False
    subject_aliases: dict[str, str] = field(default_factory=dict)
    voiceover_lips_v217: bool = False
    same_scene_cut_v218: bool = False
    shot_scoped_staging_v219: bool = False
    #: 2.20.0+: state the world's own scale and distances, name the performer of
    #: every window by their real label, and say who is in each picture after an
    #: in-shot cut.  A shot that froze none of that compiles as it did in 2.19.0.
    physical_continuity_v220: bool = False
    #: 2.21.0+: Subject defines identity when visible (not every frame), off-screen
    #: speakers stay sound-only, empty frames stay character-free, non-redundant
    #: FormationGap.note enters world sentences, and soft camera suggestions stay lean.
    director_convergence_v221: bool = False
    #: 2.22.0+: I2VA/FL2VA-specific empty-environment lock, tail-frame continuation
    #: phrasing, and strict prohibition of dangling <Subject>/<Audio>/<Video> tags.
    fl2va_v222: bool = False
    #: 2.23.0+: clean unpopulated I2VA/FL2VA empty-environment shots (no performer acting
    #: prose, no global color/lighting/blocking overrides, pure atmospheric soundscape).
    fl2va_empty_clean_v223: bool = False
    native_multimodal_v224: bool = False
    internal_cut_preroll_v225: bool = False
    native_dialogue: list[H3Dialogue] | None = None
    warnings: list[str] = field(default_factory=list)


def _language_tag(text: str, project_language: str) -> str:
    if project_language:
        return project_language
    if re.search(r"[\u4e00-\u9fff]", text):
        return "Chinese"
    return "English"


def _clause(text: str) -> str:
    """One prose clause as a sentence: no doubled full stop when the value has one."""
    stripped = str(text or "").strip().rstrip(".")
    return stripped + "." if stripped else ""


def _prose_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .;").casefold()


def _unique_prose(parts: list[str]) -> list[str]:
    """Remove exact repeated prose only; never score or paraphrase director facts."""
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        key = _prose_key(part)
        if key and key not in seen:
            seen.add(key)
            result.append(part)
    return result


def _style_sentences(
    style: StyleBible,
    style_version_id: str,
    include_sound: bool = True,
    *,
    legacy_sound: bool = False,
    legacy_semantics: bool = False,
    pre_sanitize: bool = False,
    thin_shell: bool = False,
    immersion_foley: bool = False,
    shot_scoped_staging: bool = False,
    empty_scene_plate: bool = False,
    native_multimodal: bool = False,
    local_camera: dict[str, str] | None = None,
) -> str:
    if include_sound:
        sound_clause = f"Performance and sound: {style.sound_performance}."
    elif legacy_sound:
        sound_clause = "Performance and sound: no spoken dialogue in this shot."
    else:
        sound_clause = (
            "Performance and sound: this shot is performed without dialogue; "
            "its soundtrack is entirely non-vocal."
        )
    unsanitized_style = include_sound or legacy_semantics or pre_sanitize
    blocking = (
        style.shot_blocking
        if unsanitized_style
        else (sanitize_non_vocal_style_text(style.shot_blocking) or style.shot_blocking)
    )
    rhythm = (
        style.editing_rhythm
        if unsanitized_style
        else (sanitize_non_vocal_style_text(style.editing_rhythm) or style.editing_rhythm)
    )
    film_clause = (
        empty_shot_film_type_sentence(style.film_type)
        if empty_scene_plate
        else film_type_sentence(style.film_type)
    )
    film_prefix = f"{film_clause} " if film_clause else ""
    if native_multimodal:
        # The frozen style remains in the request. Its global camera preferences
        # guide shot planning; the actual shot's camera owns movement/framing.
        camera = local_camera or {}
        parts = [film_clause]
        if not any(camera.get(key) for key in ("composition", "shot_size", "movement", "move", "camera_setup")):
            parts.append(_clause(style.photography_language))
        if not empty_scene_plate:
            parts.append(_clause(style.color_palette))
            if not camera.get("lighting"):
                parts.append(_clause(style.lighting_tone))
        parts.append(_clause(style.lens_texture))
        return " ".join(_unique_prose(parts))
    if thin_shell:
        # The request pins the full frozen style. Starting with 2.19, blocking
        # and pacing guide the storyboard, whose shot-level choices carry the
        # actual cast, landmarks, placements and cut times into Ref2VA.
        if include_sound:
            sound_clause = f"Performance and sound: {_clause(style.sound_performance)}"
        elif immersion_foley:
            # 2.9.0: a dialogue-free shot states its sound once, in
            # ``overall_soundscape``, instead of repeating here that it is non-vocal.
            sound_clause = ""
        if empty_scene_plate:
            # 2.23.0: locked empty I2VA/FL2VA plates own their exact palette and lighting;
            # global project palette/lighting prose (e.g. warm torch/candlelight) must not
            # override the locked first/last frame or summon light sources into a dark plate.
            return (
                f"{film_prefix}Photography language: {_clause(style.photography_language)} "
                f"Lens and texture: {_clause(style.lens_texture)}"
                f"{(' ' + sound_clause) if sound_clause else ''}"
            )
        blocking_clause = "" if shot_scoped_staging else f"Blocking: {_clause(blocking)} "
        rhythm_clause = "" if shot_scoped_staging else f"Editing rhythm: {_clause(rhythm)} "
        return (
            f"{film_prefix}Photography language: {_clause(style.photography_language)} "
            f"{blocking_clause}Color palette: {_clause(style.color_palette)} "
            f"Lighting and tone: {_clause(style.lighting_tone)} Lens and texture: {_clause(style.lens_texture)} "
            f"{rhythm_clause}{sound_clause}"
        )
    return (
        "Visual style constraints from the frozen Style Bible "
        f"(version {style_version_id}). {film_prefix}Photography language: {style.photography_language}. "
        f"Blocking: {blocking}. Color palette: {style.color_palette}. "
        f"Lighting and tone: {style.lighting_tone}. Lens and texture: {style.lens_texture}. "
        f"Editing rhythm: {rhythm}. {sound_clause}"
    )


def _prompt_style(spec: ShotSpec, style: StyleBible, *, legacy_style: bool = False) -> StyleBible:
    # The translated draft is part of the shot revision; the original frozen
    # style and its hash remain authoritative and unchanged.  The film type is
    # a project-wide contract, so a per-shot English style that predates it
    # still inherits the frozen selection.
    prompt_style = spec.prompt_style
    if prompt_style is None:
        return style
    if not legacy_style and prompt_style.film_type != style.film_type:
        return prompt_style.model_copy(update={"film_type": style.film_type})
    if legacy_style and prompt_style.film_type is None and style.film_type is not None:
        return prompt_style.model_copy(update={"film_type": style.film_type})
    return prompt_style


def _format_timestamp(seconds: float) -> str:
    minutes = int(seconds // 60)
    remainder = seconds - minutes * 60
    return f"{minutes:02d}:{remainder:06.3f}"


def apply_motion_context_offset(
    timestamp_s: float,
    *,
    segment_index: int,
    overlap_frames: int = 22,
    fps: float = 24.0,
    motion_context_enabled: bool = False,
) -> float:
    """Shift a shot timestamp by the motion-context frame overlap for continuation segments.

    Segment 0 (first segment) returns the timestamp unchanged (0.0s offset).
    Segments >= 1 add ``overlap_frames / fps`` (default ``22 / 24 ≈ 0.917s``)
    when explicitly enabled, bounded by ``MAX_MEDIA_DURATION_S`` (15.0s).
    """
    ts = float(timestamp_s)
    if ts < 0.0:
        raise ValueError("timestamp_s must be non-negative")
    if segment_index < 0:
        raise ValueError("segment_index must be non-negative")
    if overlap_frames < 0:
        raise ValueError("overlap_frames must be non-negative")
    if fps <= 0.0:
        raise ValueError("fps must be positive")
    if not motion_context_enabled or segment_index == 0:
        shifted = round(ts, 3)
    else:
        shifted = round(ts + (float(overlap_frames) / float(fps)), 3)
    if shifted > MAX_MEDIA_DURATION_S + 1e-9:
        raise PromptCompilationError(
            "H3_MOTION_CONTEXT_TIMING",
            f"Shifted motion-context timestamp {shifted:.3f}s exceeds {MAX_MEDIA_DURATION_S:.1f}s limit",
            {"timestamp_s": ts, "shifted_s": shifted, "segment_index": segment_index},
        )
    return shifted


def validate_reference_manifest(manifest: list[ReferenceManifestItem]) -> None:
    """Public entry to the request-local reference limits.

    A hand-written prompt skips compilation but not the transport contract: the
    renderer still has hard slot caps, and exceeding them must be named before a
    job exists rather than failing inside the submitted graph.
    """
    _validate_manifest(manifest)


def _count_references(manifest: list[ReferenceManifestItem]) -> dict[str, int]:
    counts = {"image": 0, "video": 0, "audio": 0}
    for item in manifest:
        if item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}:
            counts["image"] += 1
        elif item.use_as == ReferenceUse.VIDEO:
            counts["video"] += 1
        else:
            counts["audio"] += 1
    return counts


def validate_reference_capacity(
    manifest: list[ReferenceManifestItem], pending: tuple[ReferenceUse, ...] = (),
) -> None:
    """The same Ref2VA limits apply to real files and slots reserved for continuity."""
    counts = _count_references(manifest)
    counts["total"] = len(manifest)
    reserved = {
        "image": pending.count(ReferenceUse.PICTURE),
        "video": pending.count(ReferenceUse.VIDEO),
        "audio": pending.count(ReferenceUse.AUDIO),
        "total": len(pending),
    }
    for family, limit in (("total", MAX_TOTAL), ("image", MAX_IMAGES),
                          ("video", MAX_VIDEOS), ("audio", MAX_AUDIOS)):
        extra = reserved[family]
        actual = counts[family] + extra
        if actual > limit:
            label = "reference files" if family == "total" else f"{family} references"
            raise PromptCompilationError(
                "H3_REFERENCE_LIMIT", f"Ref2VA accepts at most {limit} {label}",
                {"family": family, "actual": actual, "limit": limit, "reserved": extra},
            )


def _validate_manifest(manifest: list[ReferenceManifestItem]) -> None:
    validate_reference_capacity(manifest)
    labels = [item.label for item in manifest]
    if len(set(labels)) != len(labels):
        raise PromptCompilationError("H3_DUPLICATE_LABEL", "Each reference label must be unique within a request")
    for item in manifest:
        expected_family = {
            ReferenceUse.SUBJECT: "Subject",
            ReferenceUse.PICTURE: "Picture",
            ReferenceUse.VIDEO: "Video",
            ReferenceUse.AUDIO: "Audio",
        }[item.use_as]
        if not item.label.startswith(f"<{expected_family} "):
            raise PromptCompilationError(
                "H3_LABEL_MISMATCH",
                f"Reference label {item.label} does not match its declared use_as={item.use_as.value}",
            )
        if item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE} and not item.content_type.startswith("image/"):
            raise PromptCompilationError("H3_REFERENCE_TYPE", f"{item.label} must be an image")
        if item.use_as == ReferenceUse.VIDEO and not item.content_type.startswith("video/"):
            raise PromptCompilationError("H3_REFERENCE_TYPE", f"{item.label} must be a video")
        if item.use_as == ReferenceUse.AUDIO and not item.content_type.startswith("audio/"):
            raise PromptCompilationError("H3_REFERENCE_TYPE", f"{item.label} must be audio")
    try:
        validate_reference_media_durations((item.label, item.use_as.value, item.duration_s) for item in manifest)
    except ReferenceDurationError as exc:
        raise PromptCompilationError(exc.code, str(exc)) from exc


def _infer_mode(manifest: list[ReferenceManifestItem], hint: GenerationMode | None) -> GenerationMode:
    pictures = [item for item in manifest if item.use_as == ReferenceUse.PICTURE]
    other = [item for item in manifest if item.use_as != ReferenceUse.PICTURE]
    if hint:
        _check_mode_hint(hint, manifest)
        return hint
    if not manifest:
        return GenerationMode.T2VA
    if other:
        return GenerationMode.REF2VA
    if len(pictures) > 3:
        return GenerationMode.REF2VA
    roles = {item.frame_role for item in pictures}
    if len(pictures) == 1:
        if FrameRole.LAST in roles:
            return GenerationMode.L2VA
        return GenerationMode.I2VA
    if len(pictures) == 2:
        if {FrameRole.FIRST, FrameRole.LAST}.issubset(roles):
            return GenerationMode.FL2VA
        return GenerationMode.REF2VA
    return GenerationMode.REF2VA


def _check_mode_hint(mode: GenerationMode, manifest: list[ReferenceManifestItem]) -> None:
    pictures = [item for item in manifest if item.use_as == ReferenceUse.PICTURE]
    others = [item for item in manifest if item.use_as != ReferenceUse.PICTURE]
    if mode == GenerationMode.T2VA and manifest:
        raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "T2VA cannot carry reference files")
    if mode == GenerationMode.I2VA and (len(pictures) != 1 or others):
        raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "I2VA requires exactly one first-frame picture")
    if mode == GenerationMode.L2VA and (len(pictures) != 1 or others):
        raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "L2VA requires exactly one last-frame picture")
    if mode == GenerationMode.FL2VA and (len(pictures) != 2 or others):
        raise PromptCompilationError(
            "H3_MODE_REFERENCE_MISMATCH", "FL2VA requires exactly a first-frame and a last-frame picture"
        )
    if mode == GenerationMode.REF2VA and not manifest:
        raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "Ref2VA requires at least one reference file")


def _check_frame_roles(mode: GenerationMode, pictures: list[ReferenceManifestItem]) -> None:
    """Each generation mode has its own frame-role contract."""
    roles = {item.frame_role for item in pictures if item.frame_role}
    if mode == GenerationMode.I2VA and FrameRole.LAST in roles:
        raise PromptCompilationError(
            "H3_FRAME_ROLE_MISMATCH", "I2VA cannot use a last-frame picture"
        )
    if mode == GenerationMode.L2VA and FrameRole.FIRST in roles:
        raise PromptCompilationError(
            "H3_FRAME_ROLE_MISMATCH", "L2VA cannot use a first-frame picture"
        )
    if mode == GenerationMode.FL2VA:
        if not {FrameRole.FIRST, FrameRole.LAST}.issubset(roles):
            raise PromptCompilationError(
                "H3_FRAME_ROLE_MISMATCH",
                "FL2VA requires one first-frame picture and one last-frame picture",
            )


def _speakers_of(line: DialogueLine) -> list[str]:
    """The people a line names; a chorus line names several in one field."""
    from shine.asset_identity import split_character_names

    return split_character_names(line.speaker_id) or [line.speaker_id]


def _speaker_mapping(spec: ShotSpec) -> tuple[dict[str, str], list[str]]:
    order: list[str] = []
    for line in sorted(spec.dialogue, key=lambda item: item.start_s):
        for speaker in _speakers_of(line):
            if speaker not in order:
                order.append(speaker)
    return {speaker: f"S{index + 1}" for index, speaker in enumerate(order)}, order


def _subject_aliases(manifest: list[ReferenceManifestItem]) -> dict[str, str]:
    primary_by_entity: dict[str, str] = {}
    aliases: dict[str, str] = {}
    for item in manifest:
        if item.use_as == ReferenceUse.SUBJECT and item.entity_id and item.entity_id.strip():
            primary = primary_by_entity.setdefault(item.entity_id, item.label)
            if primary != item.label:
                aliases[item.label] = primary
    return aliases


def _subjects(ctx: _Context) -> list[ReferenceManifestItem]:
    return [
        item for item in ctx.manifest
        if item.use_as == ReferenceUse.SUBJECT and item.label not in ctx.subject_aliases
    ]


def _fl2va_visual_subject_name(character: str, ctx: _Context) -> str:
    """Natural visual reference for a character in I2VA/FL2VA (never emits <Subject N>)."""
    raw = str(character or "").strip()
    if raw and all(0x20 <= ord(ch) <= 0x7E for ch in raw) and "<" not in raw and ">" not in raw:
        return raw
    for pl in _blocking_placements(ctx.spec.blocking):
        pl_char = str(_placement_attr(pl, "character", "") or "").strip()
        if pl_char and (pl_char == raw or character_reference_matches(raw, pl_char)):
            zone = _zone_phrase(_placement_attr(pl, "zone", None))
            if zone:
                return f"the figure positioned at {zone} in <Picture 1>"
    return "the figure shown in <Picture 1>"


def _label_for_character(character: str, ctx: _Context) -> str | None:
    if ctx.fl2va_v222:
        return None
    images = [item for item in ctx.manifest if item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}]
    if ctx.legacy_style:
        return next((item.label for item in images if item.asset_id == character or item.role == character
                     or character_reference_matches(character, item.entity_id)), None)
    subjects = [item for item in images if item.use_as == ReferenceUse.SUBJECT]
    pool = subjects or images
    matches = ([item for item in pool if item.asset_id == character]
               or [item for item in pool if item.role == character]
               or [item for item in pool if item.entity_id == character]
               or [item for item in pool if character_reference_matches(character, item.entity_id)])
    labels = {ctx.subject_aliases.get(item.label, item.label) for item in matches}
    return next(iter(labels)) if len(labels) == 1 else None


def _visible_characters_at(ctx: _Context, seconds: float) -> set[str]:
    """Characters visible on screen at ``seconds`` in 2.21.0+ (never expanded by off-screen speakers)."""
    if ctx.native_multimodal_v224:
        from shine.asset_identity import shot_visible_characters

        return set(shot_visible_characters(ctx.spec, seconds))
    from shine.asset_identity import split_character_names

    spec = ctx.spec
    tokens = spec.character_tokens or {}
    cuts = list(spec.internal_cuts)
    block_idx = sum(1 for cut in cuts if cut.start_s <= seconds)

    def _norm(raw: str) -> str:
        text = str(raw or "").strip()
        return tokens.get(text, text) if text else ""

    if spec.blocking is not None:
        opening = {
            _norm(str(_placement_attr(pl, "character", "") or ""))
            for pl in _blocking_placements(spec.blocking)
            if str(_placement_attr(pl, "character", "") or "").strip()
        }
    else:
        opening = {
            _norm(name)
            for entry in (spec.characters or ())
            for name in split_character_names(entry)
            if name and not is_narrator_speaker(name)
        }
    opening_end = cuts[0].start_s if cuts else float("inf")
    for beat in spec.timeline:
        if beat.start_s < opening_end and beat.subjects:
            opening |= {_norm(s) for s in beat.subjects if str(s or "").strip()}
    opening.discard("")
    if block_idx == 0:
        return opening
    cut = cuts[block_idx - 1]
    if cut.characters is not None:
        return {_norm(c) for c in cut.characters if str(c or "").strip()} - {""}
    # Legacy cut with omitted characters inherits opening visible cast + its window subjects.
    inherited = set(opening)
    cut_start = cut.start_s
    cut_end = cuts[block_idx].start_s if block_idx < len(cuts) else float("inf")
    for beat in spec.timeline:
        if cut_start <= beat.start_s < cut_end and beat.subjects:
            inherited |= {_norm(s) for s in beat.subjects if str(s or "").strip()}
    inherited.discard("")
    return inherited


def _shot_visible_characters(ctx: _Context) -> set[str]:
    """Union of visible characters across every sub-shot of the shot (2.21.0+)."""
    visible = set(_visible_characters_at(ctx, 0.0))
    for cut in ctx.spec.internal_cuts:
        visible |= _visible_characters_at(ctx, cut.start_s)
    return visible


def _shot_explicitly_empty(ctx: _Context) -> bool:
    """True only when the shot explicitly declared an empty cast (not a legacy minimal spec)."""
    if _shot_visible_characters(ctx):
        return False
    spec = ctx.spec
    if ctx.native_multimodal_v224 and not spec.characters:
        return True
    if spec.blocking is not None and len(_blocking_placements(spec.blocking)) == 0:
        return True
    if spec.timeline and all(beat.subjects is not None and len(beat.subjects) == 0 for beat in spec.timeline):
        return True
    return False


def _character_in_set(character: str, names: set[str]) -> bool:
    return any(
        character == item or character_reference_matches(character, item)
        for item in names
    )


def _validate_dialogue(ctx: _Context, mode: GenerationMode) -> None:
    dialogue: list[DialogueLine] = sorted(ctx.spec.dialogue, key=lambda item: item.start_s)
    previous_end = -1.0
    for line in dialogue:
        if line.end_s > ctx.spec.duration_target_s:
            raise PromptCompilationError("H3_DIALOGUE_TIMING", "Dialogue exceeds the target shot duration")
        if line.start_s < previous_end - 0.001:
            raise PromptCompilationError("H3_DIALOGUE_OVERLAP", "Dialogue lines must not overlap")
        previous_end = max(previous_end, line.end_s)
    if ctx.spec.duration_target_s > 15 or ctx.spec.duration_target_s < 4:
        raise PromptCompilationError("H3_DURATION", "H3 supports 4 to 15 second clips")
    if len(ctx.speaker_order) and mode == GenerationMode.REF2VA:
        visible_shot_cast = _shot_visible_characters(ctx) if ctx.director_convergence_v221 else None
        for speaker in ctx.speaker_order:
            # A narrator talks over the picture and is never visible in it, so
            # it owns no face to keep consistent.  In 2.21.0+, an off-screen
            # character speaker who is not in the shot's visible cast likewise
            # belongs to sound only and does not require a Subject portrait.
            if is_narrator_speaker(speaker):
                continue
            if visible_shot_cast is not None and not _character_in_set(speaker, visible_shot_cast):
                continue
            if not _label_for_character(speaker, ctx):
                raise PromptCompilationError(
                    "H3_SPEAKER_REFERENCE_MISSING",
                    f"Speaker {speaker} has no bound subject or picture reference",
                )
    # Every person the shot says it shows needs a reference of their own.
    # Without this check a shot silently renders a character from the text
    # alone: the model then invents a face or borrows another subject's, which
    # is exactly the identity drift this pipeline must not hide.
    if mode == GenerationMode.REF2VA and any(
        item.use_as == ReferenceUse.SUBJECT for item in ctx.manifest
    ):
        from shine.asset_identity import split_character_names

        characters = (ctx.spec.characters if ctx.legacy_style else list(dict.fromkeys(
            name for entry in ctx.spec.characters for name in split_character_names(entry)
        )))
        if ctx.native_multimodal_v224:
            characters = [name for name in characters if _character_in_set(name, _shot_visible_characters(ctx))]
        used: set[str] = set()
        for character in characters:
            if is_narrator_speaker(character):
                continue
            label = _label_for_character(character, ctx)
            if not label or (not ctx.legacy_style and label in used):
                raise PromptCompilationError(
                    "H3_CHARACTER_REFERENCE_MISSING",
                    f"Character {character} appears in this shot but has no bound subject reference",
                    {"character": character, "characters": ctx.spec.characters},
                )
            used.add(label)


_PITCH_PHRASE = {
    "low_flat": "a low, flat pitch",
    "steady": "a steady pitch",
    "rising": "a rising pitch",
    "falling": "a falling pitch",
    "cracking": "a cracking pitch",
}


def _delivery_modifier(line: DialogueLine) -> str:
    """Compile non-empty 4D vocal delivery cues into an English clause outside ``<d>``."""
    delivery = line.delivery
    if delivery is None or delivery.is_empty():
        return ""
    adjs = [value for value in (delivery.volume, delivery.pace, delivery.voice_quality) if value]
    pitch_phrase = _PITCH_PHRASE.get(delivery.pitch or "")
    if adjs and pitch_phrase:
        return f"in a {', '.join(adjs)} voice with {pitch_phrase}"
    if adjs:
        return f"in a {', '.join(adjs)} voice"
    if pitch_phrase:
        return f"with {pitch_phrase}"
    return ""


def _native_line(ctx: _Context, line: DialogueLine, *, final: bool) -> tuple[H3Dialogue, list[float]]:
    """Project one frozen line into story blocks without changing its source clock."""
    spoken = sanitize_h3_dialogue_text(line.text) or line.text
    cuts = [cut.start_s for cut in ctx.spec.internal_cuts if line.start_s < cut.start_s < line.end_s]
    offsets = line.cut_text_offsets or []
    starts = [line.start_s]
    parts = (spoken,)
    if offsets:
        bounds = [0, *offsets, len(spoken)]
        if len(offsets) == len(cuts) and all(
            0 <= a < b <= len(spoken) and spoken[a:b].strip() for a, b in zip(bounds, bounds[1:], strict=False)
        ):
            starts.extend(cuts)
            parts = tuple(spoken[a:b] for a, b in zip(bounds, bounds[1:], strict=False))
        else:
            ctx.warnings.append(
                f"At {_format_timestamp(line.start_s)}: ignored uncertain dialogue cut offsets; "
                "kept the entire spoken line."
            )
    cutoff = bool(line.truncated_at_video_end and final and line.end_s == ctx.spec.duration_target_s)
    if line.truncated_at_video_end and not cutoff:
        ctx.warnings.append(
            f"At {_format_timestamp(line.start_s)}: ignored truncation away from the end of the video."
        )
    speaker = ",".join(ctx.speaker_labels[name] for name in _speakers_of(line))
    return H3Dialogue(speaker, ctx.project_language, parts, cutoff), starts


def _dialogue_sentence(
    ctx: _Context, line: DialogueLine, *, native: H3Dialogue | None = None,
    part_index: int = 0, part_start: float | None = None,
) -> str:
    start_s = line.start_s if part_start is None else part_start
    language = _language_tag(line.text, ctx.project_language)
    speakers = _speakers_of(line)
    visible_here = _visible_characters_at(ctx, start_s) if ctx.director_convergence_v221 else None
    all_narrator = all(is_narrator_speaker(speaker) for speaker in speakers)
    offscreen_character = (
        ctx.director_convergence_v221
        and not all_narrator
        and visible_here is not None
        and all(
            is_narrator_speaker(sp) or not _character_in_set(sp, visible_here)
            for sp in speakers
        )
    )
    if offscreen_character:
        labels: list[str] = []
        subject = "An off-screen voice"
    else:
        labels = [
            label for label in (
                _label_for_character(speaker, ctx)
                for speaker in speakers
                if visible_here is None or _character_in_set(speaker, visible_here)
            ) if label
        ]
        if labels:
            subject = ", ".join(labels)
        elif all_narrator:
            subject = "The off-screen narrator"
        else:
            subject = "The speaker"
    if native is not None:
        modifier = _delivery_modifier(line)
        delivery = f", {modifier}," if modifier else ""
        voiceover = all_narrator or offscreen_character
        if labels and len(labels) < len(speakers):
            subject += " and an off-screen voice"
        verb = "says in an off-screen voiceover" if voiceover else (
            "say together" if len(speakers) > 1 else "says"
        )
        sentence = (
            f"At {_format_timestamp(start_s)}, {subject} ({native.speaker}){delivery} {verb}: "
            f"<d>[{native.language}] {native.marked_part(part_index)}</d>"
        )
        if voiceover and visible_here:
            sentence += " while the visible performers continue their actions with lips naturally closed."
        if part_index:
            sentence += " The voice continues seamlessly across the cut."
        return sentence
    speaker = ", ".join(ctx.speaker_labels[name] for name in speakers)
    if ctx.native_multimodal_v224:
        voices = [item.label for item in ctx.manifest if item.use_as == ReferenceUse.AUDIO
                  and item.asset_role not in {"sfx", "music", "dialogue"}
                  and any(character_reference_matches(sp, item.entity_id) for sp in speakers)]
        if voices:
            speaker += "; voice timbre from " + ", ".join(voices)
    spoken_line = (
        line.text if (ctx.legacy_semantics or ctx.pre_sanitize)
        else (sanitize_h3_dialogue_text(line.text) or line.text)
    )
    if ctx.acting_v25:
        modifier = _delivery_modifier(line)
        if modifier:
            sentence = (
                f"At {_format_timestamp(line.start_s)}, {subject} ({speaker}), {modifier}, speaks: "
                f"<d>[{language}] {spoken_line}</d>"
            )
        else:
            sentence = (
                f"At {_format_timestamp(line.start_s)}, {subject} ({speaker}) says: "
                f"<d>[{language}] {spoken_line}</d>"
            )
    else:
        sentence = (
            f"At {_format_timestamp(line.start_s)}, {subject} ({speaker}) says: "
            f"<d>[{language}] {spoken_line}</d>"
        )
    if ctx.camera_world_v210 and not offscreen_character:
        visible_count = (
            len(visible_here) if (ctx.director_convergence_v221 and visible_here is not None)
            else len(_subjects(ctx))
        )
        if visible_count >= 2 and len(labels) == 1:
            sentence += f" while the silent performer keeps mouth firmly closed and gaze fixed on {labels[0]}"
    if ctx.acting_v211:
        if offscreen_character:
            if visible_here:
                sentence += ". The visible performers keep their lips closed while the off-screen voice speaks."
        else:
            visible_voices = sum(not is_narrator_speaker(name) for name in speakers)
            if visible_voices:
                lips = "the speaker's lips" if visible_voices == 1 else "the speakers' lips"
                sentence += f". At the end of the line, {lips} close."
    if ctx.voiceover_lips_v217 and all_narrator:
        if not ctx.director_convergence_v221 or (visible_here is not None and len(visible_here) > 0):
            sentence += ". The visible performers continue the pictured action while keeping lips closed."
    return sentence


def _camera_sentence(spec: ShotSpec, *, antipitfall_v214: bool = False) -> str:
    camera = spec.camera or {}
    if not camera:
        return ""
    preferred = ("shot_size", "movement", "angle", "axis_rule", "lens")
    parts = [f"{key.replace('_', ' ')}: {camera[key]}" for key in preferred if camera.get(key)]
    parts.extend(f"{key.replace('_', ' ')}: {value}" for key, value in camera.items() if key not in preferred)
    if not parts:
        return ""
    sentence = "Camera: " + "; ".join(parts) + "."
    return sanitize_h3_camera_and_motion_text(sentence) if antipitfall_v214 else sentence


_CAMERA_INTERNAL_KEYS = frozenset({
    "move",
    "motive",
    "scene_angle",
    "scene_angle_end",
    "camera_height",
    "foreground_parallax",
})
_CAMERA_INTERNAL_KEYS_V210 = _CAMERA_INTERNAL_KEYS | frozenset({
    "camera_setup",
    "focus_subject",
})
_CAMERA_HEIGHT_PROSE: dict[str, tuple[str, tuple[str, ...]]] = {
    "eye_level": ("The camera sits at eye level", ("eye level", "eye-level")),
    "low_angle": ("The camera shoots from a low angle looking upward", ("low angle", "low-angle")),
    "high_angle": ("The camera shoots from an elevated high angle looking down", ("high angle", "high-angle")),
    "overhead": ("The camera shoots from an overhead bird's-eye angle", ("overhead", "bird's-eye", "top-down")),
    "ground_level": ("The camera sits close to ground level", ("ground level", "ground-level", "floor level")),
}


def _resolve_world_target_text(text: str, ctx: _Context | None) -> str:
    """Resolve ``{{Ck}}`` tokens or character names in gaze/focus fields without emitting unresolved labels or CJK."""
    raw = str(text or "").strip().rstrip(".")
    if not raw:
        return ""
    if ctx is None:
        return "" if re.search(r"[\u3400-\u9fff]", raw) else raw
    tokens = ctx.spec.character_tokens or {}
    has_off_frame = "off-frame" in raw.lower() or "off frame" in raw.lower()
    fallback_off = "the opposing counterpart" if has_off_frame else "the opposing counterpart off-frame"
    if "{{" in raw:
        def _replace_tok(match: re.Match[str]) -> str:
            tok = match.group(0)
            char_name = tokens.get(tok)
            if char_name:
                lbl = _label_for_character(char_name, ctx)
                if lbl:
                    return lbl
                return fallback_off
            return "the target off-frame"

        raw = CHARACTER_TOKEN_PATTERN.sub(_replace_tok, raw)
    known_chars = list(dict.fromkeys([
        *(c for c in (ctx.spec.characters or []) if isinstance(c, str) and c.strip()),
        *(str(v).strip() for v in tokens.values() if str(v).strip()),
        *(
            str(item.entity_id or item.role or "").strip()
            for item in ctx.manifest
            if item.use_as == ReferenceUse.SUBJECT and str(item.entity_id or item.role or "").strip()
        ),
    ]))
    for char_name in sorted(known_chars, key=len, reverse=True):
        lbl = _label_for_character(char_name, ctx)
        replacement = lbl or fallback_off
        if char_name == raw:
            raw = replacement
            break
        if char_name in raw:
            if char_name.isascii():
                raw = re.sub(rf"(?<!\w){re.escape(char_name)}(?!\w)", replacement, raw)
            else:
                raw = raw.replace(char_name, replacement)
    if re.search(r"[\u3400-\u9fff]", raw):
        return fallback_off
    return raw.strip()


def _blocking_placements(blocking: Any) -> list[Any]:
    if blocking is None:
        return []
    if isinstance(blocking, dict):
        return list(blocking.get("placements") or [])
    return list(getattr(blocking, "placements", None) or [])


def _placement_attr(pl: Any, name: str, default: Any = "") -> Any:
    if isinstance(pl, dict):
        val = pl.get(name, default)
    else:
        val = getattr(pl, name, default)
    return default if val is None else val


def _camera_setup_sentence(spec: ShotSpec, ctx: _Context | None) -> str:
    """Deterministic camera-first vantage sentence for 2.10.0 from ``camera_setup``."""
    camera = spec.camera or {}
    setup = str(camera.get("camera_setup") or "").strip().lower()
    if not setup:
        return ""
    subjects = (
        [item.label for item in _subjects(ctx)]
        if ctx is not None
        else []
    )
    focus_raw = str(camera.get("focus_subject") or "").strip()
    placements = _blocking_placements(spec.blocking)

    if setup == "flank_axis_two_shot":
        if len(subjects) >= 2:
            left_lbl, right_lbl = subjects[0], subjects[1]
            if len(placements) >= 2 and ctx is not None:
                placed_with_side: list[tuple[int, str]] = []
                for pl in placements:
                    char_name = str(_placement_attr(pl, "character", "") or "")
                    lbl = _label_for_character(char_name, ctx)
                    if lbl:
                        raw_zone = _placement_attr(pl, "zone", "")
                        zone_str = raw_zone.value if hasattr(raw_zone, "value") else str(raw_zone)
                        side_part = zone_str.partition("_")[0]
                        rank = {"left": -1, "center": 0, "right": 1}.get(side_part, 0)
                        placed_with_side.append((rank, lbl))
                if len(placed_with_side) >= 2:
                    placed_with_side.sort(key=lambda pair: pair[0])
                    if placed_with_side[0][1] != placed_with_side[-1][1]:
                        left_lbl, right_lbl = placed_with_side[0][1], placed_with_side[-1][1]
            return (
                f"Camera positioned on the flank of the confrontation axis, framing {left_lbl} (left) "
                f"and {right_lbl} (right) on the same depth plane directly face-to-face"
            )
        return (
            "Camera positioned on the flank of the confrontation axis, framing the two performers "
            "on the same depth plane directly face-to-face"
        )

    if setup in {"single_focus", "reverse_focus"}:
        focal_resolved = _resolve_world_target_text(focus_raw, ctx)
        match_lbl = re.search(r"<Subject \d+>", focal_resolved or "")
        focal_lbl = match_lbl.group(0) if match_lbl else (subjects[0] if subjects else "the focal performer")
        gaze_raw = ""
        for pl in placements:
            char_name = str(_placement_attr(pl, "character", "") or "")
            pl_lbl = _label_for_character(char_name, ctx) if ctx is not None else None
            cand_gaze = str(_placement_attr(pl, "gaze_target", "") or "").strip()
            if (pl_lbl == focal_lbl or not gaze_raw) and cand_gaze:
                gaze_raw = cand_gaze
                if pl_lbl == focal_lbl:
                    break
        gaze_resolved = _resolve_world_target_text(gaze_raw, ctx) if gaze_raw else ""
        if ctx is not None and ctx.director_convergence_v221:
            camera_action = "Camera opens on" if _same_scene_cut_scene_plate(ctx) else "Camera frames"
            if not gaze_resolved:
                return f"{camera_action} {focal_lbl}"
            if gaze_resolved.lower().startswith(("off-frame", "off frame")):
                look_clause = gaze_resolved
            elif "off-frame" in gaze_resolved.lower():
                cleaned_target = re.sub(r"\s*off-frame\b", "", gaze_resolved, flags=re.IGNORECASE).strip()
                look_clause = f"off-frame toward {cleaned_target}" if cleaned_target else "off-frame"
            elif re.fullmatch(r"<Subject \d+>", gaze_resolved):
                look_clause = f"toward {gaze_resolved}"
            else:
                look_clause = f"off-frame toward {gaze_resolved}"
            return f"{camera_action} {focal_lbl}, capturing them looking {look_clause} without turning to the lens"
        if not gaze_resolved:
            look_clause = "off-frame toward the opposing counterpart"
        elif gaze_resolved.lower().startswith(("off-frame", "off frame")):
            look_clause = gaze_resolved
        elif "off-frame" in gaze_resolved.lower():
            cleaned_target = re.sub(r"\s*off-frame\b", "", gaze_resolved, flags=re.IGNORECASE).strip()
            look_clause = f"off-frame toward {cleaned_target or 'the opposing counterpart'}"
        elif re.fullmatch(r"<Subject \d+>", gaze_resolved):
            look_clause = f"toward {gaze_resolved}"
        else:
            look_clause = f"off-frame toward {gaze_resolved}"
        camera_action = "Camera opens on" if ctx is not None and _same_scene_cut_scene_plate(ctx) else (
            "Camera cuts to a tight angle on"
        )
        return f"{camera_action} {focal_lbl}, capturing them as they look {look_clause} without turning to the lens"

    if setup == "dynamic_orbit":
        if len(subjects) >= 2:
            return (
                f"Camera orbits dynamically around the center of the clash between {subjects[0]} "
                f"and {subjects[1]} while both remain locked face-to-face"
            )
        focal = subjects[0] if subjects else "the clash"
        return (
            f"Camera orbits dynamically around {focal} while gaze remains locked on the "
            "opposing counterpart without turning to the lens"
        )

    if setup == "ots_focus":
        focal_target = (
            _resolve_world_target_text(focus_raw, ctx)
            if focus_raw
            else (subjects[-1] if len(subjects) >= 2 else (subjects[0] if subjects else "the focal speaker"))
        )
        return (
            f"Camera frames an over-the-shoulder angle focused on {focal_target} while performers "
            "maintain eyelines toward each other"
        )

    if setup == "establishing_wide":
        if ctx is not None and ctx.director_convergence_v221 and not _visible_characters_at(ctx, 0.0):
            return (
                "Camera takes a wide establishing vantage across the setting, grounding spatial landmarks and "
                "scale with no characters in frame"
            )
        return (
            "Camera takes a wide establishing vantage across the set, grounding spatial positions and "
            "scale while performers orient toward their counterparts"
        )

    if setup == "insert_detail":
        detail_target = _resolve_world_target_text(focus_raw, ctx) if focus_raw else "the key story object"
        return (
            f"Camera isolates a tight detail framing on {detail_target}, keeping hands and object motion "
            "physically grounded"
        )

    return ""


_DEFAULT_MOVE_PROSE_V221 = {
    "static": "The camera holds still",
    "push_in": "The camera pushes in smoothly",
    "pull_back": "The camera pulls back smoothly",
    "pan": "The camera pans smoothly",
    "tilt": "The camera tilts smoothly",
    "track": "The camera tracks smoothly",
    "handheld": "The camera moves with subtle handheld presence",
    "crane": "The camera glides on a crane move",
    "orbit": "The camera orbits around the focal area",
    "zoom": "The lens zooms smoothly",
    "whip_pan": "The camera executes a brisk whip pan",
}


def _camera_narrative(
    spec: ShotSpec,
    *,
    scene_angle_v27: bool = False,
    camera_world_v210: bool = False,
    director_style_image_only_v213: bool = False,
    antipitfall_v214: bool = False,
    ctx: _Context | None = None,
) -> str:
    """Natural camera prose for 1.4.0+ (plan P0-D.4 / R3; 2.7.0 height & parallax; 2.10.0 setup).

    The cinematographer's fields are already English prose; the compiler weaves
    them into flowing sentences instead of the mechanical ``Camera: key: value``
    enumeration.  A static camera is stated as holding still rather than left
    ambiguous, and movement is described with its type/amplitude/speed as written.
    Internal enum keys (``move``, ``scene_angle``, ``scene_angle_end``,
    ``camera_height``, ``camera_setup``, ``focus_subject``) are never emitted
    verbatim into the prompt.
    """
    camera = spec.camera or {}
    if not camera:
        return ""
    v221 = ctx is not None and ctx.director_convergence_v221
    skip_axis_rule = v221 and len(_visible_characters_at(ctx, 0.0)) < 2
    order = ("composition", "shot_size", "movement", "angle", "axis_rule", "lens", "lighting")
    prose: list[str] = []
    if camera_world_v210:
        setup_sentence = _camera_setup_sentence(spec, ctx)
        if setup_sentence:
            prose.append(setup_sentence)
    for key in order:
        if key == "axis_rule" and skip_axis_rule:
            continue
        value = str(camera.get(key) or "").strip().rstrip(".")
        if key == "movement" and not value and v221:
            move_key = str(camera.get("move") or "").strip().lower()
            value = _DEFAULT_MOVE_PROSE_V221.get(move_key, "")
        if value:
            prose.append(value)
    if scene_angle_v27:
        joined_lower = " ".join(prose).lower()
        raw_height = str(camera.get("camera_height") or "").strip().lower()
        if raw_height in _CAMERA_HEIGHT_PROSE:
            height_sentence, hints = _CAMERA_HEIGHT_PROSE[raw_height]
            if not any(hint in joined_lower for hint in hints):
                prose.append(height_sentence)
        fg_parallax = str(camera.get("foreground_parallax") or "").strip().rstrip(".")
        if fg_parallax:
            fg_lower = fg_parallax.lower()
            if fg_lower.startswith(("foreground ", "passing ", "through ", "past ", "with ")):
                prose.append(fg_parallax[0].upper() + fg_parallax[1:])
            else:
                prose.append(f"Foreground parallax moves past {fg_parallax}")
    ignored = _CAMERA_INTERNAL_KEYS_V210 if camera_world_v210 else _CAMERA_INTERNAL_KEYS
    for key, value in camera.items():
        if key in order or key == "director_style" or key in ignored:
            continue
        text = str(value or "").strip().rstrip(".")
        if text:
            prose.append(text)
    if not director_style_image_only_v213:
        style = str(camera.get("director_style") or "").strip().rstrip(".")
        if style:
            # The frozen director-style constraint keeps its label so the shot states
            # which style rules bind it; the camera prose itself stays natural.
            prose.append(f"Director style: {style}")
    if not prose:
        return ""
    if ctx is not None and ctx.native_multimodal_v224:
        prose = _unique_prose(prose)
    result = ". ".join(prose) + "."
    return sanitize_h3_camera_and_motion_text(result) if antipitfall_v214 else result


def _shot_text(ctx: _Context) -> str:
    parts: list[str] = ["[Shot 1] " + _style_sentences(
        _prompt_style(ctx.spec, ctx.style, legacy_style=ctx.legacy_style), ctx.spec.style_version_id,
        include_sound=bool(ctx.spec.dialogue), legacy_sound=ctx.legacy_sound,
        legacy_semantics=ctx.legacy_semantics, pre_sanitize=ctx.pre_sanitize,
    )]
    cast = _cast_order(ctx)
    if cast:
        parts.append(cast)
    if not ctx.legacy_audio:
        if ctx.spec.dialogue:
            parts.append(
                "Perform speech only for the timed dialogue blocks below. Between those lines, "
                "use silent reactions and non-vocal scene sounds."
                if ctx.legacy_sound else
                "Deliver only the timed dialogue blocks below, exactly as written; between those "
                "lines the performers react silently and the scene sound stays non-vocal."
            )
        else:
            parts.append(
                "Show reactions through gaze, gestures and movement with no speaking or mouthing words. "
                "Use only non-vocal scene sounds."
                if ctx.legacy_sound else
                "Performers act with closed mouths, expressing reactions through gaze, gestures and "
                "movement; the soundtrack stays non-vocal."
            )
    parts.append(ctx.spec.story_beat.strip())
    camera = _camera_sentence(ctx.spec) if ctx.legacy_semantics else _camera_narrative(ctx.spec)
    if camera:
        parts.append(camera)
    environment = ctx.spec.sound.get("environment")
    if environment and not ctx.spec.dialogue and not ctx.legacy_semantics and not ctx.pre_sanitize:
        environment = non_vocal_ambience_text(environment)
    if environment:
        parts.append(f"The scene is set in {environment}.")
    facts = ctx.spec.locked_story_facts
    if any(re.search(r"[\u3400-\u9fff]", fact) for fact in facts):
        translated = ctx.spec.prompt_story_facts
        if (len(translated) != len(facts) or any(not value.strip() or re.search(r"[\u3400-\u9fff]", value)
                                                  for value in translated)):
            raise PromptCompilationError("H3_LOCKED_FACT_TRANSLATION_REQUIRED",
                                         "Chinese locked facts require corresponding English prompt translations")
        facts = translated
    if facts:
        continuity_notes = " ".join(f"{fact.strip().rstrip('.')}." for fact in facts)
        lead = (
            "Story continuity facts below are background context only; they are not dialogue and must "
            "never be spoken, narrated or performed as voice-over: "
            if ctx.legacy_sound else
            "Story continuity facts below are silent background context for the picture only; they "
            "inform the visuals and are never heard as audio: "
        )
        parts.append(lead + continuity_notes)
    if any(is_narrator_speaker(speaker) for speaker in ctx.speaker_order):
        parts.append(narrator_sentence())
    for line in sorted(ctx.spec.dialogue, key=lambda item: item.start_s):
        parts.append(_dialogue_sentence(ctx, line))
    parts.extend(_continuity_sentences(ctx))
    base = " ".join(part.strip() for part in parts if part.strip())
    # Plan P0-C: the official native in-shot timeline.  Each internal cut becomes
    # its own [Shot N] At MM:SS.mmm block instead of a flattened "hard cut"
    # sentence, so H3 reads the cut structure directly.  Legacy versions keep the
    # historical single-block bytes untouched.
    if not ctx.legacy_semantics and ctx.spec.internal_cuts:
        blocks = [base]
        for index, cut in enumerate(ctx.spec.internal_cuts, start=2):
            blocks.append(
                f"[Shot {index}] At {_format_timestamp(cut.start_s)}, {cut.visual_description.strip()}"
            )
        return "\n".join(blocks)
    return base


def _continuity_mode(continuity: Any) -> tuple[ContinuityMode | None, str | None]:
    if isinstance(continuity, dict):
        raw_mode = continuity.get("mode")
        prev_id = continuity.get("previous_shot_id")
    else:
        raw_mode = getattr(continuity, "mode", None)
        prev_id = getattr(continuity, "previous_shot_id", None)
    try:
        mode = raw_mode if isinstance(raw_mode, ContinuityMode) else ContinuityMode(str(raw_mode))
    except ValueError:
        mode = None
    return mode, (str(prev_id) if prev_id else None)


def _has_last_frame_continuity(ctx: _Context) -> bool:
    mode, prev_shot_id = _continuity_mode(ctx.spec.continuity)
    if mode != ContinuityMode.LAST_FRAME:
        return False
    return bool(prev_shot_id) or any(ref.role == "continuity_derivative" for ref in ctx.manifest)


def _internal_cut_preroll_s(ctx: _Context) -> float:
    """Return planned pre-roll P (>0) iff 2.25.0+ Ref2VA internal_cut boundary is active."""
    if not ctx.internal_cut_preroll_v225:
        return 0.0
    mode, _ = _continuity_mode(ctx.spec.continuity)
    if mode != ContinuityMode.LAST_FRAME:
        return 0.0
    if getattr(ctx.spec.continuity, "boundary_kind", None) != "internal_cut":
        return 0.0
    pre = float(getattr(ctx.spec.continuity, "pre_roll_s", 0.0) or 0.0)
    return round(pre, 3) if pre > 0.0 else 0.0


def _same_scene_cut_refs(
    ctx: _Context,
) -> tuple[ReferenceManifestItem | None, ReferenceManifestItem | None]:
    """Return ``(scene_anchor_ref, prev_tail_video)`` for a ``same_scene_cut`` shot.

    ``scene_anchor_ref`` is normally the settled still PNG keyframe (``<Picture N>``)
    extracted from the establishing anchor shot, or a legacy ``<Video 1>`` when replaying
    a video-anchor manifest; ``prev_tail_video`` is the optional short ``<Video N>``
    attached when ``carry_prev_tail=True``.
    """
    mode, _ = _continuity_mode(ctx.spec.continuity)
    if not ctx.same_scene_cut_v218 or mode != ContinuityMode.SAME_SCENE_CUT:
        return None, None
    pictures = [
        ref for ref in ctx.manifest
        if ref.use_as == ReferenceUse.PICTURE and ref.role == "continuity_derivative"
    ]
    videos = [
        ref for ref in ctx.manifest
        if ref.use_as == ReferenceUse.VIDEO and ref.role == "continuity_derivative"
    ]
    if pictures:
        anchor_ref = pictures[0]
        prev_tail_video = videos[0] if videos else None
        return anchor_ref, prev_tail_video
    anchor_ref = videos[0] if len(videos) >= 1 else None
    prev_tail_video = videos[1] if len(videos) >= 2 else None
    return anchor_ref, prev_tail_video


def _same_scene_cut_videos(
    ctx: _Context,
) -> tuple[ReferenceManifestItem | None, ReferenceManifestItem | None]:
    """Backwards-compatible alias for ``_same_scene_cut_refs``."""
    return _same_scene_cut_refs(ctx)


def _same_scene_cut_scene_plate(ctx: _Context) -> ReferenceManifestItem | None:
    if not ctx.same_scene_cut_v218 or _continuity_mode(ctx.spec.continuity)[0] != ContinuityMode.SAME_SCENE_CUT:
        return None
    if _same_scene_cut_refs(ctx)[0] is not None:
        return None
    return next((
        ref for ref in ctx.manifest
        if ref.use_as == ReferenceUse.PICTURE and ref.asset_role == "scene"
    ), None)


def _continuity_sentences(ctx: _Context) -> list[str]:
    """How the shot joins the one before it, from the derivative it was given.

    Every pre-2.3.0 version keeps its historical wording; 2.3.0+ places
    soft ``last_frame`` opening continuity at the top of ``[Shot 1]`` and
    anchors 0.0s posture and held props so actions from the previous shot
    are not reset or repeated; 2.4.0+ additionally locks white balance,
    exposure, color grading, and strict forward motion without rewinding;
    2.18.0+ places the new shot's own camera framing first at 0.0s and adds
    purely positive ``same_scene_cut`` spatial/lighting/wardrobe consistency
    and optional 180-degree ``blocking_anchor`` lock after it.
    """
    mode, prev_shot_id = _continuity_mode(ctx.spec.continuity)
    if ctx.same_scene_cut_v218 and mode == ContinuityMode.SAME_SCENE_CUT:
        anchor_ref, prev_tail_video = _same_scene_cut_refs(ctx)
        sentences: list[str] = []
        if anchor_ref is not None:
            sentences.append(
                f"Maintain the exact room landmarks, practical lighting temperature, color grade, "
                f"wardrobe, and 180-degree spatial layout established in {anchor_ref.label} while "
                "holding this shot's new camera framing and shot scale cleanly from 0.0s."
            )
            if prev_tail_video is not None:
                sentences.append(
                    f"Carry forward the updated performer positions, posture state, and held props "
                    f"from {prev_tail_video.label} into this shot's framing."
                )
        elif scene_plate := _same_scene_cut_scene_plate(ctx):
            sentences.append(
                f"Keep the room landmarks and practical lighting from {scene_plate.label} visible "
                "from this camera direction while holding the new framing from 0.0s."
            )
        blocking_anchor = str(getattr(ctx.spec.continuity, "blocking_anchor", "") or "").strip()
        if blocking_anchor:
            resolved_anchor = _resolve_character_tokens(blocking_anchor, ctx).rstrip(".")
            if resolved_anchor:
                sentences.append(f"Spatial axis lock: {resolved_anchor}.")
        return sentences
    continuation = next((ref for ref in ctx.manifest if ref.role == "continuity_derivative"), None)
    if continuation:
        if mode == ContinuityMode.LAST_FRAME:
            if ctx.immersion_foley_v29:
                return [
                    f"At 0.0s, continue directly from {continuation.label} (the preceding shot's final frame): "
                    "the same color grading, exposure, framing, posture, gaze and held props, with each performer "
                    "on the same side of fixed set landmarks; time moves strictly forward with no rewind, replayed "
                    "motion, reset lighting or prop appearing without a visible continuous motion."
                ]
            if ctx.continuity_clean_v26:
                return [
                    f"At 0.0s, continue directly from {continuation.label} (the preceding shot's final frame) "
                    "with identical color grading, white balance, exposure, shadow depth, framing, character "
                    "posture, gaze direction, and held prop placement; advance strictly forward in time from "
                    f"the final instant of {continuation.label} without rewinding, replaying earlier motion, or "
                    "resetting the lighting; keep each performer on the same physical side of fixed set "
                    "landmarks and never materialize an unseen prop without a visible continuous motion."
                ]
            if ctx.continuity_color_v24:
                return [
                    f"At 0.0s, continue directly from {continuation.label} (the preceding shot's final frame) "
                    "with identical color grading, white balance, exposure, shadow depth, framing, character "
                    "posture, gaze direction, and held prop placement; advance strictly forward in time from "
                    f"the final instant of {continuation.label} without rewinding, replaying earlier motion, or "
                    "resetting the lighting."
                ]
            if ctx.handoff_v23:
                return [
                    f"At 0.0s, open seamlessly from the closing framing, character positions, posture, "
                    f"gaze direction, and held prop placement of {continuation.label} (the preceding shot's "
                    "final frame) as a soft visual reference; do not reset or repeat the preceding "
                    "shot's ending motion, and proceed directly with the new action below."
                ]
            return [f"Use {continuation.label}, the preceding shot's final frame, as a soft visual reference "
                    "for the opening composition."]
        if mode == ContinuityMode.HARD_FRAME_ANCHOR:
            return [f"Use {continuation.label}, the preceding shot's final frame, as the opening frame."]
        if mode == ContinuityMode.VIDEO_REFERENCE:
            return [f"Continue the motion and framing in {continuation.label}, the source shot's video."]
        if mode == ContinuityMode.AUDIO_REFERENCE:
            return [
                f"Continue the sound bed in {continuation.label}, the source shot's audio."
                if ctx.legacy_audio else
                f"Use {continuation.label} for non-vocal ambience only."
            ]
        return []
    if mode == ContinuityMode.LAST_FRAME and prev_shot_id:
        if ctx.immersion_foley_v29:
            return [
                f"At 0.0s, continue directly from the approved final frame of shot {prev_shot_id}: "
                "the same color grading, exposure, framing, posture, gaze and held props, with each performer "
                "on the same side of fixed set landmarks; time moves strictly forward with no rewind, replayed "
                "motion, reset lighting or prop appearing without a visible continuous motion."
            ]
        if ctx.continuity_clean_v26:
            return [
                "At 0.0s, continue directly from the approved final frame of shot "
                f"{prev_shot_id} with identical color grading, white balance, exposure, shadow depth, "
                "framing, posture, gaze direction, and held prop placement; advance strictly forward in "
                "time without rewinding, replaying earlier motion, or resetting the lighting; keep each "
                "performer on the same physical side of fixed set landmarks and never materialize an "
                "unseen prop without a visible continuous motion."
            ]
        if ctx.continuity_color_v24:
            return [
                "At 0.0s, continue directly from the approved final frame of shot "
                f"{prev_shot_id} with identical color grading, white balance, exposure, shadow depth, "
                "framing, posture, gaze direction, and held prop placement; advance strictly forward in "
                "time without rewinding, replaying earlier motion, or resetting the lighting."
            ]
        if ctx.handoff_v23:
            return [
                f"At 0.0s, the opening framing, posture, gaze direction, and held prop placement continue "
                f"seamlessly from the approved final frame of shot {prev_shot_id} without "
                "resetting or repeating the ending motion."
            ]
        return [
            f"The opening composition continues seamlessly from the approved final frame of shot "
            f"{prev_shot_id}."
        ]
    if mode == ContinuityMode.VIDEO_REFERENCE and prev_shot_id:
        return [
            f"The shot continues the motion and framing of the approved video from shot "
            f"{prev_shot_id}."
        ]
    if mode == ContinuityMode.AUDIO_REFERENCE and prev_shot_id:
        return [
            "The audio bed continues uninterrupted from the previous approved shot."
            if ctx.legacy_audio else
            "Only non-vocal ambience continues from the previous approved shot."
        ]
    return []


def _performance_sentence(ctx: _Context) -> str:
    """The positive performance contract of the shot (never a list of forbidden acts)."""
    if ctx.legacy_audio:
        return ""
    if ctx.native_multimodal_v224:
        if _shot_explicitly_empty(ctx):
            return "The setting stays unpopulated as its environment moves naturally."
        if ctx.spec.dialogue:
            return "Perform the timed dialogue and silent reactions below."
        return "Visible performers keep their lips closed and react through gaze and movement."
    if ctx.director_convergence_v221 and _shot_explicitly_empty(ctx):
        if ctx.spec.dialogue:
            return (
                "Deliver only the timed off-screen dialogue blocks below, exactly as written; "
                "the pictured setting stays empty of characters while ambient world motion continues naturally."
            )
        return (
            "The pictured setting contains no characters; environmental motion, light, and physical "
            "details unfold naturally with full weight and non-vocal sound."
        )
    if ctx.spec.dialogue:
        if ctx.native_dialogue is not None:
            # The soundscape owns fidelity and language. Do not interrupt
            # a continuing line or force a listener to hold still before speaking.
            return "Listeners react naturally in silence." if len(_shot_visible_characters(ctx)) > 1 else ""
        if ctx.legacy_sound:
            return (
                "Perform speech only for the timed dialogue blocks below. Between those lines, "
                "use silent reactions and non-vocal scene sounds."
            )
        if ctx.narrative_continuity_v28:
            return (
                "Deliver only the timed dialogue blocks below, exactly as written, finishing every final "
                "syllable cleanly before the shot ends with a calm closed-mouth beat afterward; between "
                "those lines the performers react silently and the scene sound stays non-vocal."
            )
        return (
            "Deliver only the timed dialogue blocks below, exactly as written; between those "
            "lines the performers react silently and the scene sound stays non-vocal."
        )
    if ctx.immersion_foley_v29:
        # 2.9.0: the picture is stated positively, and the single voice contract of a
        # dialogue-free shot lives in ``overall_soundscape``.
        return (
            "Performers act with closed mouths, expressing reactions through gaze, gestures and "
            "movement; every physical action lands with its full weight and speed, and the world "
            "around the performers keeps moving in step with it."
        )
    return (
        "Show reactions through gaze, gestures and movement with no speaking or mouthing words. "
        "Use only non-vocal scene sounds."
        if ctx.legacy_sound else
        "Performers act with closed mouths, expressing reactions through gaze, gestures and "
        "movement; the soundtrack stays non-vocal."
    )


_FACING_PHRASE = {
    Facing.FACING_CAMERA: "facing the camera",
    Facing.FACING_LEFT: "facing screen-left",
    Facing.FACING_RIGHT: "facing screen-right",
    Facing.THREE_QUARTER_LEFT: "turned three-quarter toward screen-left",
    Facing.THREE_QUARTER_RIGHT: "turned three-quarter toward screen-right",
    Facing.BACK_TO_CAMERA: "back to the camera",
}
_FACING_PHRASE_V210 = {
    Facing.FACING_CAMERA: "oriented forward",
    Facing.FACING_LEFT: "facing screen-left",
    Facing.FACING_RIGHT: "facing screen-right",
    Facing.THREE_QUARTER_LEFT: "angled toward screen-left",
    Facing.THREE_QUARTER_RIGHT: "angled toward screen-right",
    Facing.BACK_TO_CAMERA: "back to the camera",
}
_POSTURE_PLANTED_OR_PLACED_RE = re.compile(
    r"(?:\b(?:planted|buried|jammed|wedged|driven|stuck)\b[^.;\n]{0,24}\b(?:ground|earth|dirt|soil|dust|mud|floor)\b|"
    r"\b(?:already[- ]planted|already[- ]placed)\b|"
    r"\b(?:planted|placed|resting|laid|set)\s+(?:on|upon|into|in)\s+(?:the\s+)?"
    r"(?:table|counter|desk|velvet|tray|ground|earth|floor)\b)",
    flags=re.IGNORECASE,
)
_DEPTH_PLANE = {"fg": "foreground", "mg": "midground", "bg": "background"}


def _zone_phrase(zone: FrameZone | str) -> str:
    raw = zone.value if hasattr(zone, "value") else str(zone)
    side, _, plane = raw.partition("_")
    return f"{side} {_DEPTH_PLANE.get(plane, plane)}"


# --- The world apart from the camera (2.20.0) -------------------------------------------

_NON_LATIN_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_EMBEDDED_LABEL_RE = re.compile(r"<[^<>\n]{1,40}>")
_DISTANCE_PHRASE = {
    DistanceBand.ADJACENT: "within arm's reach of",
    DistanceBand.CLOSE: "close to",
    DistanceBand.MEDIUM: "at medium range from",
    DistanceBand.FAR: "far from",
    DistanceBand.VERY_FAR: "very far from",
}
_CONTACT_PHRASE = {
    ContactStage.UNENGAGED: "not yet in contact",
    ContactStage.CLOSING: "closing the distance",
    ContactStage.ENGAGED: "in contact",
    ContactStage.SEPARATED: "separated after contact",
}


def _world_text(text: object, ctx: _Context) -> str:
    """A world fact as English prompt prose: resolved and trimmed, or nothing.

    The stage is written in English.  A line that came back in another script is
    left out rather than put before the model, and a reference label found
    inside a stage fact is dropped, so no stage description can ever cite a
    picture the request does not have.
    """
    raw = _EMBEDDED_LABEL_RE.sub("", str(text or "")).strip().strip("\"'“”‘’").strip()
    if not raw or _NON_LATIN_RE.search(raw):
        return ""
    return _resolve_character_tokens(raw, ctx).rstrip(".;,").strip()


def _id_words(identifier: str) -> str:
    """A stable stage id read as the words it was coined from."""
    return str(identifier or "").strip().replace("_", " ").strip()


_REDUNDANT_GAP_NOTE_RE = re.compile(
    r"^(?:very\s+)?(?:far|distant|close|near|nearby|adjacent|medium|medium\s+range|apart|far\s+apart|very\s+far\s+apart)$",
    flags=re.IGNORECASE,
)


def _qualitative_gap_note(note: object, band_phrase: str, ctx: _Context) -> str:
    """Optional non-redundant qualitative terrain/spacing note from ``FormationGap.note`` (2.21.0+)."""
    cleaned = _world_text(note, ctx)
    if not cleaned:
        return ""
    lowered = cleaned.lower().strip()
    if _REDUNDANT_GAP_NOTE_RE.fullmatch(lowered) or lowered in band_phrase.lower():
        return ""
    return cleaned


def _world_sentences(ctx: _Context) -> list[str]:
    """The scene's own scale, landmarks and bodies of people, as the shot froze them.

    2.20.0 reads what the board stated about the world apart from any camera:
    how large the space is and how far one body of people stands from another.
    2.21.0 additionally protects medium-close framing from off-screen distant
    armies and weaves non-redundant ``FormationGap.note`` clauses into distances.
    """
    world = ctx.spec.world
    if not ctx.physical_continuity_v220 or world is None:
        return []
    from shine.media.continuity import shot_framing_scale

    camera = ctx.spec.camera
    framing = shot_framing_scale(camera)
    distant = any(gap.band in {DistanceBand.FAR, DistanceBand.VERY_FAR}
                  for formation in world.formations for gap in formation.gaps)
    tight_scales = {"close", "medium close", "medium"} if ctx.director_convergence_v221 else {"close", "medium"}
    if distant and framing in tight_scales:
        # Naming an off-screen formation's appearance gives the renderer a
        # second composition to produce. The visible actor's position still
        # comes through the placement line; the gap stays outside this frame.
        if ctx.native_multimodal_v224:
            kept = []
            if scale := _world_text(world.scale, ctx):
                kept.append(f"World scale: {scale}.")
            gaps = []
            for formation in world.formations:
                for gap in formation.gaps:
                    if gap.band not in {DistanceBand.FAR, DistanceBand.VERY_FAR}:
                        continue
                    phrase = _DISTANCE_PHRASE[gap.band] + " the visible side"
                    if note := _qualitative_gap_note(gap.note, phrase, ctx):
                        phrase += f" ({note})"
                    gaps.append(phrase)
            kept.append("The opposition stays off-screen, " + "; ".join(_unique_prose(gaps)) + ".")
            kept.append("Hold the stated framing; camera distance leaves this world separation unchanged.")
            return kept
        return ["Hold the stated framing on the visible subject through the last frame. "
                "The distant opposition stays in off-screen space at its established distance."]
    sentences: list[str] = []
    if scale := _world_text(world.scale, ctx):
        sentences.append(f"World scale: {scale}.")
    landmarks = [item for item in (_world_text(mark, ctx) for mark in world.landmarks) if item]
    if landmarks:
        sentences.append("Fixed landmarks: " + "; ".join(landmarks) + ".")
    formations = {formation.id: formation for formation in world.formations}
    regions = {region.id: region for region in world.regions}

    def named(key: str) -> str:
        """A formation or region as prose: its own label or description, else its id as words.

        A key that names neither is read as plain words only while it is
        English; anything else has no honest name here and is left out.
        """
        if formation := formations.get(key):
            return _world_text(formation.label, ctx) or _id_words(key)
        region = regions.get(key)
        if region is not None:
            return _world_text(region.description, ctx) or _id_words(key)
        words = _id_words(key)
        return words if words and not _NON_LATIN_RE.search(words) else ""

    named_distant = False
    for formation in world.formations:
        region = regions.get(formation.region_id)
        parts = [
            (_world_text(region.description, ctx) if region is not None else "")
            or _id_words(formation.region_id),
            _world_text(formation.extent, ctx),
        ]
        if facing := _world_text(formation.facing, ctx):
            parts.append(f"facing {facing}")
        for gap in formation.gaps:
            if gap.band not in _DISTANCE_PHRASE:
                continue
            if not (target := named(gap.target)):
                continue
            named_distant = named_distant or gap.band in {DistanceBand.FAR, DistanceBand.VERY_FAR}
            gap_clause = f"{_DISTANCE_PHRASE[gap.band]} {target}"
            if ctx.director_convergence_v221:
                extra_note = _qualitative_gap_note(gap.note, _DISTANCE_PHRASE[gap.band], ctx)
                if extra_note:
                    gap_clause += f" ({extra_note})"
            parts.append(gap_clause)
        if formation.contact is not None:
            parts.append(_CONTACT_PHRASE.get(formation.contact, ""))
        if body := ", ".join(part for part in parts if part):
            sentences.append(f"Staging of {named(formation.id)}: {body}.")
    if named_distant:
        if framing == "wide" or (framing is None and camera.get("camera_setup") == "establishing_wide"):
            sentences.append(
                "These distances are facts of the scene: film them from a vantage far enough to hold them, "
                "with every body kept at its stated distance."
            )
        else:
            sentences.append("Keep the stated separation through this framing, including beyond the frame edges.")
    return sentences


def _performer_world_position(character: str, ctx: _Context) -> str:
    """Where the performer stands in the world, by landmark, as the shot froze it.

    Where in the frame is the director's and where in the world is the board's;
    2.20.0 says both for a placed performer, the frame first.
    """
    world = ctx.spec.world
    if not ctx.physical_continuity_v220 or world is None:
        return ""
    tokens = ctx.spec.character_tokens or {}
    name = tokens.get(character, character)
    actor = next(
        (item for item in world.actors if tokens.get(item.character, item.character) == name), None,
    )
    if actor is None:
        return ""
    if position := _world_text(actor.position, ctx):
        return position
    region = next((item for item in world.regions if item.id == actor.region_id), None)
    if region is None:
        return ""
    described = _world_text(region.description, ctx)
    return f"in {described}" if described else ""


def _sub_shot_performers(characters: list[str], ctx: _Context) -> str:
    """Who is in the picture after an in-shot cut, by their own reference labels.

    Only the performers the cut itself lists, so a later picture never repeats
    the people of an earlier one.  Empty when the cut lists none, and whenever a
    listed performer has no label of their own: such a picture is described as
    written rather than attributed to somebody's guess.
    """
    if not ctx.physical_continuity_v220 or not characters:
        return ""
    tokens = ctx.spec.character_tokens or {}
    labels: list[str] = []
    for raw in characters:
        label = _label_for_character(tokens.get(str(raw), str(raw)), ctx)
        if not label:
            return ""
        if label not in labels:
            labels.append(label)
    return f"only {_join_labels(labels)} from the cast" if labels else ""


def _solo_performer_sentence(ctx: _Context) -> str:
    """One referenced performer, one uninterrupted take: the closing window is still that person.

    The sentence a single-performer shot never had, because the cast-order line
    that carries it needs two people.  It is written once per shot, and only for
    a shot that states who performs its windows — a shot frozen without that
    fact compiles exactly as it did.  Not at all when an in-shot cut changes
    who is in the picture: each cut then states its own cast instead.
    """
    if not ctx.physical_continuity_v220 or ctx.spec.internal_cuts:
        return ""
    subjects = _subjects(ctx)
    if len(subjects) != 1:
        return ""
    label = subjects[0].label
    tokens = ctx.spec.character_tokens
    performers = {tokens.get(name, name) for beat in ctx.spec.timeline for name in (beat.subjects or ())}
    if {_label_for_character(name, ctx) for name in performers} != {label}:
        return ""
    return (
        f"{label} is the one referenced performer throughout this take. Whenever visible, including in the "
        f"closing moments, {label} keeps the face, build, age and outfit from the same reference."
    )


def _placement_sentence(ctx: _Context) -> str:
    """Where every placed performer stands, anchored in the shot's first action sentence."""
    raw_placements = _blocking_placements(ctx.spec.blocking)
    if not raw_placements:
        if ctx.director_convergence_v221 and ctx.spec.blocking is not None and not _visible_characters_at(ctx, 0.0):
            return "In frame: no characters appear in the opening picture."
        return ""
    placements: list[str] = []
    facing_map = _FACING_PHRASE_V210 if ctx.camera_world_v210 else _FACING_PHRASE
    for placement in raw_placements:
        char_name = str(_placement_attr(placement, "character", "") or "")
        label = _label_for_character(char_name, ctx)
        if not label:
            continue
        raw_zone = _placement_attr(placement, "zone", "")
        raw_facing = _placement_attr(placement, "facing", "")
        facing_enum = raw_facing if isinstance(raw_facing, Facing) else Facing(str(raw_facing))
        phrase = f"{label} is in the {_zone_phrase(raw_zone)}, {facing_map[facing_enum]}"
        posture_text = ""
        raw_posture = str(_placement_attr(placement, "posture", "") or "")
        if raw_posture.strip():
            posture_text = raw_posture.strip().rstrip(".")
            if ctx.continuity_clean_v26:
                posture_text = _resolve_character_tokens(posture_text, ctx)
            phrase += f", {posture_text}"
        where = _performer_world_position(char_name, ctx)
        if where and where.lower() not in phrase.lower():
            phrase += f", {where}"
        if ctx.camera_world_v210:
            raw_gaze = str(_placement_attr(placement, "gaze_target", "") or "").strip()
            if raw_gaze:
                gaze_resolved = _resolve_world_target_text(raw_gaze, ctx).rstrip(".")
                if gaze_resolved:
                    phrase += f", gaze fixed on {gaze_resolved}"
        raw_props = list(_placement_attr(placement, "props", ()) or ())
        if raw_props:
            prop_items = [str(prop).strip().rstrip(".") for prop in raw_props]
            if ctx.continuity_clean_v26:
                prop_items = [_resolve_character_tokens(prop, ctx) for prop in prop_items]
            if ctx.camera_world_v210:
                prop_state = _placement_attr(placement, "prop_state", None)
                is_planted = prop_state == "planted_or_placed" or (
                    prop_state is None and bool(_POSTURE_PLANTED_OR_PLACED_RE.search(posture_text))
                )
                if prop_state == "concealed":
                    pass
                elif is_planted:
                    phrase += f", with hands gripping the already-planted/placed {', '.join(prop_items)} from 0.0s"
                elif prop_state == "drawn":
                    phrase += f", gripping the drawn {', '.join(prop_items)}"
                else:
                    phrase += ", holding " + ", ".join(prop_items)
            else:
                phrase += ", holding " + ", ".join(prop_items)
        placements.append(phrase)
    if not placements:
        return ""
    return "In frame: " + "; ".join(placements) + "."


def _timeline_sentence(beats, *, ctx: _Context | None = None) -> str:
    """The performance as second-by-second prose: action, then the face, then the camera.

    2.9.0 weaves a window's ``world_reaction`` in behind its action and its ``sfx``
    in front of its camera, so the same seconds carry the performer, the set and
    the sound together.  A window without either key reads exactly as before.
    """
    windows: list[str] = []
    acting_v211 = ctx is not None and ctx.acting_v211
    for beat in beats:
        action = beat.action.strip()
        expression = beat.expression.strip()
        if acting_v211:
            action = sanitize_positive_performance_text(action)
            expression = sanitize_positive_performance_text(expression)
        clauses = [action.rstrip(".")] if action or not acting_v211 else []
        sfx = ""
        if ctx is not None and ctx.immersion_foley_v29:
            world = _resolve_character_tokens(
                sanitize_foley_sfx_text(getattr(beat, "world_reaction", "")), ctx
            ).rstrip(".")
            sfx = _resolve_character_tokens(sanitize_foley_sfx_text(getattr(beat, "sfx", "")), ctx).rstrip(".")
            if world:
                clauses.append(world)
        if expression:
            clauses.append(expression.rstrip("."))
        sentences = ["; ".join(clauses)] if clauses else []
        if sfx:
            sentences.append(f"Sound: {sfx}")
        if camera := beat.camera.strip():
            cleaned_cam = (
                sanitize_h3_camera_and_motion_text(camera)
                if ctx is not None and ctx.antipitfall_v214
                else camera
            )
            repeated_camera = (
                ctx is not None and ctx.native_multimodal_v224
                and _prose_key(cleaned_cam) == _prose_key(str(ctx.spec.camera.get("movement") or ""))
            )
            if not repeated_camera:
                sentences.append(cleaned_cam.rstrip("."))
        if sentences:
            body = ". ".join(sentences)
            # A pinned 39-frame prefix ends at 1.625 s. Preserve the same
            # model-clock precision as its CUT, never shift a frozen window.
            precision = 3 if ctx and ctx.native_dialogue is not None and ctx.spec.continuity.held_tail_frames else 1
            opening = f"From {beat.start_s:.{precision}f}s to {beat.end_s:.{precision}f}s, "
            if ctx is not None and ctx.physical_continuity_v220:
                performers = _window_performers(beat, _resolve_character_tokens(body, ctx), ctx)
                if performers:
                    opening += (
                        f"the performer{'s are' if len(performers) > 1 else ' is'} "
                        f"{_join_labels(performers)}: "
                    )
            windows.append(f"{opening}{body}.")
    return " ".join(windows)


def _join_labels(labels: list[str]) -> str:
    if len(labels) < 2:
        return labels[0]
    return f"{', '.join(labels[:-1])} and {labels[-1]}"


def _window_performers(beat: TemporalBeat, resolved_body: str, ctx: _Context) -> list[str]:
    """The reference labels of who performs a window, when its words have not named them.

    Read off the window's own ``subjects`` and resolved through the same token
    map and manifest every other label comes from: a label is never guessed from
    a pronoun, a gender or a name.  Empty for a window that stages nobody, for
    one whose words already carry every performer's label, and whenever any
    performer has no label of their own — such a window is left exactly as
    written rather than anchored to somebody's guess.
    """
    tokens = ctx.spec.character_tokens or {}
    labels: list[str] = []
    for raw in getattr(beat, "subjects", None) or []:
        label = _label_for_character(tokens.get(str(raw), str(raw)), ctx)
        if not label:
            return []
        if label not in labels:
            labels.append(label)
    if not labels or all(label in resolved_body for label in labels):
        return []
    return labels


_ENV_LIST_BULLET_RE = re.compile(r"(?:^|\n)\s*(?:[-*•]+|\d+[.)])\s+")
_LATERAL_TRACK_RE = re.compile(
    r"\b(?:lateral[_ ]track(?:ing)?|truck(?:ing)?|side[- ]?track(?:ing)?|lateral\s+dolly)\b",
    flags=re.IGNORECASE,
)


def _normalize_descriptive_environment_text(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if _ENV_LIST_BULLET_RE.search(raw):
        parts = [
            re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s*", "", chunk).strip(" ;,.")
            for chunk in re.split(r"[\n;]+", raw)
            if chunk.strip()
        ]
        raw = ", ".join(part for part in parts if part)
    return sanitize_h3_camera_and_motion_text(raw)


def _solo_lateral_track_anchor(ctx: _Context) -> str:
    if not ctx.antipitfall_v214:
        return ""
    if ctx.native_multimodal_v224 and ctx.spec.internal_cuts:
        return ""
    subjects = [item.label for item in _subjects(ctx)]
    if len(subjects) != 1:
        return ""
    camera = ctx.spec.camera or {}
    cam_chunks = [
        str(camera.get(key) or "")
        for key in ("move", "movement", "camera_setup", "composition")
    ]
    cam_chunks.extend(str(beat.camera or "") for beat in (ctx.spec.timeline or ()))
    if not _LATERAL_TRACK_RE.search(" ".join(cam_chunks)):
        return ""
    return f"Only {subjects[0]} appears in frame throughout."


def _environment_sentences(ctx: _Context) -> list[str]:
    environment = ctx.spec.environment
    if environment is None:
        return []
    sentences = []
    for label, text in (
        ("Space", environment.depth), ("Light", environment.light), ("Air", environment.micro_motion),
    ):
        if text.strip():
            body = _normalize_descriptive_environment_text(text) if ctx.antipitfall_v214 else text
            sentences.append(f"{label}: {_clause(body)}")
    return sentences


def _resolve_character_tokens(text: str, ctx: _Context) -> str:
    """Resolve stable ``{{Ck}}`` character placeholders into request-local ``<Subject n>`` labels.

    Only active from 2.1.0 onward so 2.0.0 requests replay byte-identically.
    Never leaks raw ``{{Ck}}`` syntax into the compiled H3 prompt.
    """
    if not text or not ctx.anchored_v21 or "{{" not in text:
        return text
    tokens = ctx.spec.character_tokens or {}

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        character = tokens.get(token)
        if character:
            if ctx.fl2va_v222:
                return _fl2va_visual_subject_name(character, ctx)
            label = _label_for_character(character, ctx)
            if label:
                return label
        note = f"Character placeholder {token} had no matching bound reference and fell back to generic wording."
        if note not in ctx.warnings:
            ctx.warnings.append(note)
        return "the performer"

    return CHARACTER_TOKEN_PATTERN.sub(replace, text)


_FACT_NON_PERSON_PREFIXES = frozenset({
    "道具", "关键道具", "物品", "场景", "核心场景", "世界观", "背景", "风格", "规则",
    "时间", "地点", "人物", "角色", "说明", "提示", "注意",
    "prop", "props", "scene", "scenes", "world", "setting", "style", "rule", "note",
})
_WORLD_FACT_PREFIXES = frozenset({
    "时代", "年代", "基调", "气氛", "氛围", "世界观", "背景", "风格",
    "时间", "地点", "场景", "天气", "光影", "色调", "配色", "主题", "环境",
    "era", "period", "tone", "mood", "atmosphere", "world", "setting",
    "background", "style", "time", "location", "place", "weather",
    "lighting", "palette", "theme", "environment",
})
_META_STRUCTURE_FACT_RE = re.compile(
    r"(?:全片共\s*[0-9一二三四五六七八九十两]+\s*[场集]|拆分为\s*\d+\s*个?镜头|总计\s*\d+\s*个?镜头)"
)
_PERSON_BIO_START_RE = re.compile(
    r"^\s*(?:大约|约|年约)?\s*[0-9０-９一二三四五六七八九十两]{1,4}\s*(?:岁|余年|多岁|来岁)"
    r"|^\s*[^，,。.；;：:]{0,10}?(?:男性|女性|男孩|女孩|男人|女人|男子|女子|少年|少女|老者|老妇|老人|中年|青年|孩童)"
)
_PERSON_BIO_EN_RE = re.compile(r"\b\d{1,3}\s*[-–]?\s*years?\s*[-–]?\s*old\b", re.IGNORECASE)
_PERSON_APPEARANCE_ZH_RE = re.compile(
    r"(?:法袍|长袍|长裙|短裙|斗篷|披风|铠甲|盔甲|甲胄|胸针|皮靴|靴子|兜帽|"
    r"长编发|发辫|剑疤|银发|银白发|红发|黑发|金发|眼眸|双眼|双眸|"
    r"手持|手提|手握|腰佩|背负|身穿|穿着|披着|戴着|"
    r"骑士|牧师|法师|守望者|刺客|女巫)"
)
_PERSON_APPEARANCE_EN_RE = re.compile(
    r"\b(?:robe|cloak|gown|tunic|armor|armour|brooch|boots|hood|braid|hair|eyes|scar|"
    r"holding|carrying|wearing|wielding|staff|wand|sword|lantern|dagger|shield|bow|spear|"
    r"knight|priest|mage|wizard|watcher)\b",
    re.IGNORECASE,
)


def _looks_like_person_bio(zh_fact: str, en_fact: str, *, include_appearance: bool = False) -> bool:
    """Whether one labelled fact is a person's appearance bio rather than a world note."""
    body = re.sub(r"^\s*[^：:]{1,20}\s*[：:]\s*", "", zh_fact)
    en_body = re.sub(r"^\s*[^:]{1,30}\s*:\s*", "", en_fact)
    if _PERSON_BIO_START_RE.search(body) or _PERSON_BIO_EN_RE.search(en_fact):
        return True
    if include_appearance:
        return bool(_PERSON_APPEARANCE_ZH_RE.search(body) or _PERSON_APPEARANCE_EN_RE.search(en_body))
    return False


def _split_top_level(text: str, seps: str) -> list[str]:
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch in "（(":
            depth += 1
            buf.append(ch)
        elif ch in "）)":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch in seps:
            part = "".join(buf).strip()
            if part:
                items.append(part)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _split_prop_items_en(text: str) -> list[str]:
    """Split English prop inventories on top-level commas/semicolons and top-level ``and`` / ``&``."""
    raw_chunks = _split_top_level(text, ",;")
    items: list[str] = []
    for chunk in raw_chunks:
        cleaned = re.sub(r"^\s*(?:and|&)\s+", "", chunk.strip(), flags=re.IGNORECASE)
        if not cleaned:
            continue
        buf: list[str] = []
        depth = 0
        i = 0
        while i < len(cleaned):
            ch = cleaned[i]
            if ch in "（(":
                depth += 1
                buf.append(ch)
                i += 1
            elif ch in "）)":
                depth = max(0, depth - 1)
                buf.append(ch)
                i += 1
            elif depth == 0:
                m = re.match(r"^\s+(?:and|&)\s+", cleaned[i:], flags=re.IGNORECASE)
                if m:
                    part = "".join(buf).strip()
                    if part:
                        items.append(part)
                    buf = []
                    i += len(m.group(0))
                    continue
                buf.append(ch)
                i += 1
            else:
                buf.append(ch)
                i += 1
        tail = "".join(buf).strip()
        if tail:
            items.append(tail)
    return items


def _scoped_story_facts(ctx: _Context, zh_facts: list[str], en_facts: list[str]) -> list[str]:
    """Keep only background facts relevant to this shot's visible cast, props and world.

    A project locks cast bios and prop inventories globally; emitting an off-cast
    character's appearance bio (e.g. Morrigan's silver braid and velvet cloak) inside
    a solo shot of Adrian causes H3 to render that off-screen character into frame.
    Every version before 2.2.0 emits the facts unchanged, and 2.2.0 keeps its
    exact pre-2.3.0 scoping bytes, so stored requests of every released version
    replay byte-exactly.
    """
    if not ctx.scoped_facts:
        return list(en_facts)
    cast_names = {
        name.strip()
        for name in (ctx.spec.characters or [])
        if isinstance(name, str) and name.strip()
    }
    if ctx.native_multimodal_v224:
        cast_names = _shot_visible_characters(ctx)
    for ref in ctx.manifest:
        if ref.use_as == ReferenceUse.SUBJECT and not ctx.native_multimodal_v224:
            for candidate in (ref.entity_id, ref.role):
                if isinstance(candidate, str) and candidate.strip():
                    cast_names.add(candidate.strip())
    off_cast_names = {
        str(name).strip()
        for name in (ctx.spec.character_tokens or {}).values()
        if isinstance(name, str) and name.strip()
        and not any(character_reference_matches(name.strip(), c) for c in cast_names)
    }
    shot_props: set[str] = set()
    for ref in ctx.manifest:
        if ref.use_as == ReferenceUse.PICTURE and ref.asset_role == "prop":
            for candidate in (ref.entity_id, ref.role):
                if isinstance(candidate, str) and candidate.strip():
                    shot_props.add(candidate.strip())
    for pl in _blocking_placements(ctx.spec.blocking):
        for prop in _placement_attr(pl, "props", ()) or ():
            if isinstance(prop, str) and prop.strip():
                shot_props.add(prop.strip())
    story_norm = re.sub(r"[\s_-]+", " ", (ctx.spec.story_beat or "").lower())
    props_norm = {re.sub(r"[\s_-]+", " ", p.lower()).strip() for p in shot_props if p.strip()}

    def _en_prop_matches(e_item: str) -> bool:
        e_name = re.sub(r"（[^）]*）|\([^)]*\)", "", e_item).strip()
        e_norm = re.sub(r"[\s_-]+", " ", e_name.lower()).strip()
        return bool(
            e_norm
            and (
                e_norm in props_norm
                or any(e_norm in p or p in e_norm for p in props_norm if len(p) >= 3)
                or re.search(r"(?<!\w)" + re.escape(e_norm) + r"(?!\w)", story_norm) is not None
            )
        )

    kept: list[str] = []
    paired_zh = zh_facts if len(zh_facts) == len(en_facts) else en_facts
    for zh_raw, en_raw in zip(paired_zh, en_facts, strict=True):
        zh_fact = str(zh_raw or "").strip()
        en_fact = str(en_raw or "").strip()
        if not en_fact:
            continue
        if _META_STRUCTURE_FACT_RE.search(zh_fact):
            continue
        # Off-cast character bio filtering.
        zh_prefix_m = re.match(r"^\s*([^：:\s]{1,20})\s*[：:]", zh_fact)
        zh_prefix = zh_prefix_m.group(1).strip() if zh_prefix_m else ""
        en_prefix_m = re.match(r"^\s*([A-Za-z][A-Za-z0-9' -]{0,24})\s*:", en_fact)
        en_prefix = en_prefix_m.group(1).strip() if en_prefix_m else ""
        if off_cast_names:
            mentions_off = any(off in zh_fact for off in off_cast_names)
            mentions_in = any(c in zh_fact for c in cast_names)
            if (zh_prefix and any(character_reference_matches(zh_prefix, off) for off in off_cast_names)) or (
                mentions_off and not mentions_in
            ):
                continue
        if zh_prefix and cast_names and zh_prefix.lower() not in _FACT_NON_PERSON_PREFIXES:
            is_world_prefix = ctx.handoff_v23 and zh_prefix.lower() in _WORLD_FACT_PREFIXES
            if (
                not is_world_prefix
                and not any(character_reference_matches(zh_prefix, c) for c in cast_names)
                and zh_prefix not in (ctx.spec.story_beat or "")
                and _looks_like_person_bio(zh_fact, en_fact, include_appearance=ctx.handoff_v23)
            ):
                # A bio of somebody this shot's scene never tokenised. A labelled world
                # fact (Era: …, Tone: …) stays untouched.
                continue
        elif (
            ctx.handoff_v23
            and en_prefix
            and cast_names
            and en_prefix.lower() not in _FACT_NON_PERSON_PREFIXES
            and en_prefix.lower() not in _WORLD_FACT_PREFIXES
            and not any(character_reference_matches(en_prefix, c) for c in cast_names)
            and en_prefix.lower() not in story_norm
            and _looks_like_person_bio(zh_fact, en_fact, include_appearance=True)
        ):
            continue

        # Prop inventory fact filtering (e.g. "Props: rune sword (...), brass lantern (...)").
        is_prop_fact = bool(
            re.match(r"^\s*(?:道具|关键道具|物品)\s*[：:]", zh_fact)
            or re.match(r"^\s*Props?\s*:", en_fact, flags=re.IGNORECASE)
        )
        if is_prop_fact:
            en_head_m = re.match(r"^\s*(Props?\s*:)\s*(.*)$", en_fact, flags=re.IGNORECASE)
            zh_head_m = re.match(r"^\s*[^：:]+[：:]\s*(.*)$", zh_fact)
            en_prefix_head = en_head_m.group(1) if en_head_m else "Props:"
            en_body = (en_head_m.group(2) if en_head_m else en_fact).strip().rstrip(".")
            zh_body = (zh_head_m.group(1) if zh_head_m else zh_fact).strip().rstrip("。")
            en_items = _split_prop_items_en(en_body) if ctx.handoff_v23 else _split_top_level(en_body, ",;")
            zh_items = _split_top_level(zh_body, "、，,;；")
            if len(en_items) == len(zh_items) and len(en_items) >= 1:
                selected_en: list[str] = []
                for z_item, e_item in zip(zh_items, en_items, strict=True):
                    z_name = re.sub(r"（[^）]*）|\([^)]*\)", "", z_item).strip()
                    matched = (z_name and z_name in shot_props) or _en_prop_matches(e_item)
                    if matched:
                        selected_en.append(e_item.strip().rstrip("."))
                if not selected_en:
                    continue
                kept.append(f"{en_prefix_head} {', '.join(selected_en)}.")
                continue
            if ctx.handoff_v23 and en_items:
                selected_en = [e_item.strip().rstrip(".") for e_item in en_items if _en_prop_matches(e_item)]
                if not selected_en:
                    continue
                kept.append(f"{en_prefix_head} {', '.join(selected_en)}.")
                continue
        kept.append(en_fact)
    return kept


def _is_clean_empty_fl2va_shot(ctx: _Context) -> bool:
    """True for 2.23.0+ unpopulated I2VA/FL2VA empty-environment shots (not continuity handoffs)."""
    if not ctx.fl2va_empty_clean_v223 or ctx.spec.dialogue:
        return False
    pictures = [item for item in ctx.manifest if item.use_as == ReferenceUse.PICTURE]
    has_cont_first = (
        any(item.role == "continuity_derivative" for item in pictures)
        or _continuity_mode(ctx.spec.continuity)[0] in {ContinuityMode.LAST_FRAME, ContinuityMode.HARD_FRAME_ANCHOR}
    )
    if has_cont_first:
        return False
    return _shot_explicitly_empty(ctx) or not _shot_visible_characters(ctx)


def _shot_text_thin(ctx: _Context) -> str:
    """The 2.0.0+ shot text: one shell, a rich timeline, every line in its own block.

    A shot with internal cuts is one ``[Shot N]`` block per sub-shot.  A spoken
    line belongs to the sub-shot that performs it, so each block carries the
    lines and performance windows that start inside it; up to 1.4.0 every line
    sat in the ``[Shot 1]`` block whatever its timestamp said.
    """
    spec = ctx.spec
    cuts = list(spec.internal_cuts)
    preroll_s = _internal_cut_preroll_s(ctx)
    has_preroll = preroll_s > 0.0
    main_idx = 1 if has_preroll else 0
    blocks: list[list[str]] = [[] for _ in range(len(cuts) + 1 + main_idx)]
    if has_preroll:
        cont_ref = next((ref for ref in ctx.manifest if ref.role == "continuity_derivative"), None)
        precision = 3 if ctx.native_dialogue is not None and spec.continuity.held_tail_frames else 2
        if cont_ref is not None:
            blocks[0].append(
                f"[Shot 1] From 0.00s to {preroll_s:.{precision}f}s, open directly on {cont_ref.label} "
                "(the preceding shot's final frame), holding its exact framing, lighting, color grading, "
                "and existing motion briefly with no spoken dialogue and no new story action."
            )
        else:
            blocks[0].append(
                f"[Shot 1] From 0.00s to {preroll_s:.{precision}f}s, briefly hold the preceding shot's closing "
                "visual frame with its existing motion and lighting, with no spoken dialogue and no new story action."
            )
    for index, cut in enumerate(cuts, start=1):
        # Every later picture opens on a clean cut and names its own cast, so the
        # model never carries the previous picture's people across the cut.
        shot_no = index + 1 + main_idx
        opening = f"[Shot {shot_no}] At {_format_timestamp(cut.start_s)}, "
        if ctx.director_convergence_v221 and cut.characters is not None and len(cut.characters) == 0:
            opening += "a clean hard cut to an empty frame with no characters visible. "
        elif framed := _sub_shot_performers(list(cut.characters or ()), ctx):
            opening += f"a clean hard cut: this picture shows {framed}. "
        blocks[index + main_idx].append(
            opening + _resolve_character_tokens(cut.visual_description.strip(), ctx)
        )

    def block_of(seconds: float) -> int:
        # The sub-shot that performs a moment: the last cut at or before it.
        return main_idx + sum(1 for cut in cuts if cut.start_s <= seconds)

    empty_env_v223 = _is_clean_empty_fl2va_shot(ctx)
    style_prose = _style_sentences(
        _prompt_style(spec, ctx.style, legacy_style=ctx.legacy_style), spec.style_version_id,
        include_sound=bool(spec.dialogue), legacy_sound=ctx.legacy_sound,
        legacy_semantics=ctx.legacy_semantics, pre_sanitize=ctx.pre_sanitize, thin_shell=True,
        immersion_foley=ctx.immersion_foley_v29,
        shot_scoped_staging=ctx.shot_scoped_staging_v219 or ctx.fl2va_empty_clean_v223,
        empty_scene_plate=empty_env_v223,
        native_multimodal=ctx.native_multimodal_v224,
        local_camera=spec.camera,
    )
    if has_preroll:
        if _shot_explicitly_empty(ctx) or not _shot_visible_characters(ctx):
            blocks[main_idx].append(
                f"[Shot 2] At {_format_timestamp(preroll_s)}, a clean hard cut to an empty frame "
                f"with no characters visible. {style_prose}"
            )
        else:
            blocks[main_idx].append(
                f"[Shot 2] At {_format_timestamp(preroll_s)}, a clean hard cut to a new camera angle "
                f"and shot composition. {style_prose}"
            )
    else:
        blocks[0].append("[Shot 1] " + style_prose)
    if ctx.fl2va_v222:
        pictures = [item for item in ctx.manifest if item.use_as == ReferenceUse.PICTURE]
        is_fl2va_dual = len(pictures) == 2 and {
            item.frame_role for item in pictures
        } >= {FrameRole.FIRST, FrameRole.LAST}
        has_cont_first = (
            any(item.role == "continuity_derivative" for item in pictures)
            or _continuity_mode(spec.continuity)[0] in {ContinuityMode.LAST_FRAME, ContinuityMode.HARD_FRAME_ANCHOR}
        )
        is_empty_env = _shot_explicitly_empty(ctx) or not _shot_visible_characters(ctx)
        if has_cont_first:
            blocks[0].append(
                "At 0.00s, continue directly from the exact composition, lighting, exposure, color grading, "
                "performer posture, gaze, and held props locked in <Picture 1> with no jump cut, pose reset, "
                "or lighting shift; advance strictly forward into the new motion."
            )
        elif is_empty_env and not is_fl2va_dual:
            if empty_env_v223:
                blocks[0].append(
                    "At 0.00s, preserve the exact framing, architecture, color temperature, and lighting of "
                    "<Picture 1> across the entire shot; animate only the subtle camera motion and natural "
                    "atmospheric movement such as drifting mist, wind, or shifting shadows."
                )
            else:
                blocks[0].append(
                    "At 0.00s, preserve the exact framing, architecture, lighting, and completely unpopulated "
                    "environment of <Picture 1>; keep the frame entirely empty of people, passersby, or background "
                    "figures, animating only the camera motion and natural environmental movement such as wind, "
                    "drifting clouds, shifting light, or dust."
                )
        if is_fl2va_dual:
            if empty_env_v223:
                blocks[0].append(
                    "Transition smoothly and continuously from the locked opening frame of <Picture 1> at 0.00s "
                    "to the closing composition of <Picture 2> at the final frame with physically coherent "
                    "camera and environmental motion throughout."
                )
            else:
                blocks[0].append(
                    "Transition smoothly and continuously from the locked opening frame of <Picture 1> at 0.00s "
                    "to the closing composition and posture of <Picture 2> at the final frame with physically "
                    "coherent motion throughout."
                )
    cast = _cast_order(ctx)
    if cast:
        blocks[main_idx].append(cast)
    elif solo_performer := _solo_performer_sentence(ctx):
        blocks[main_idx].append(solo_performer)
    if not empty_env_v223:
        blocks[main_idx].append(_performance_sentence(ctx))
    mode, _ = _continuity_mode(spec.continuity)
    # A soft continuation carries the prior pose, while a cut with an empty
    # set plate opens with the requested camera and placement.
    # An internal_cut pre-roll shot already anchored frame 0 in [Shot 1] and
    # hard-cut cleanly into [Shot 2], so never emit contradictory continuous
    # framing prose into [Shot 2].
    top_continuity = ctx.handoff_v23 and mode == ContinuityMode.LAST_FRAME and not has_preroll
    if top_continuity and not ctx.fl2va_v222:
        blocks[main_idx].extend(_continuity_sentences(ctx))
    include_story_beat = not (ctx.continuity_clean_v26 and bool(spec.timeline))
    camera_prose = _resolve_character_tokens(
        _camera_narrative(
            spec,
            scene_angle_v27=ctx.scene_angle_v27,
            camera_world_v210=ctx.camera_world_v210,
            director_style_image_only_v213=ctx.director_style_image_only_v213,
            antipitfall_v214=ctx.antipitfall_v214,
            ctx=ctx,
        ),
        ctx,
    )
    solo_anchor = _solo_lateral_track_anchor(ctx)
    if solo_anchor and solo_anchor.lower() not in camera_prose.lower():
        camera_prose = f"{camera_prose} {solo_anchor}".strip() if camera_prose else solo_anchor
    placement_prose = _placement_sentence(ctx)
    entry_prose = (
        f"It opens on {_clause(_resolve_character_tokens(spec.entry_state, ctx))}"
        if spec.entry_state.strip()
        else ""
    )
    beat_prose = _resolve_character_tokens(spec.story_beat.strip(), ctx) if include_story_beat else ""
    ordered_opening = (
        (camera_prose, placement_prose, entry_prose, beat_prose)
        if ctx.camera_world_v210
        else (placement_prose, entry_prose, beat_prose, camera_prose)
    )
    if not has_preroll and camera_prose and _same_scene_cut_scene_plate(ctx) is not None:
        blocks[0][:1] = [
            "[Shot 1] The first rendered frame is already in this camera setup.",
            camera_prose, placement_prose, entry_prose, *_continuity_sentences(ctx), style_prose,
        ]
        ordered_opening = (beat_prose,)
        top_continuity = True
    for sentence in ordered_opening:
        if sentence:
            blocks[main_idx].append(sentence)
    # The world's own scale and distances follow the framing they constrain.
    blocks[main_idx].extend(_world_sentences(ctx))
    if ctx.grounding_v212:
        grounded_props = [
            (item.label, _non_held_prop_support_phrase(ctx, item))
            for item in ctx.manifest
            if (
                item.use_as == ReferenceUse.PICTURE
                and item.asset_role == "prop"
                and not item.frame_role
                and item.role != "continuity_derivative"
                and not _prop_is_handheld_in_shot(ctx.spec, item)
            )
        ]
        if grounded_props:
            blocks[main_idx].append(
                "Prop grounding: "
                + "; ".join(f"{label} is {support}" for label, support in grounded_props)
                + "."
            )
    environment = spec.sound.get("environment")
    if environment and not spec.dialogue:
        environment = non_vocal_ambience_text(environment)
    facts = spec.locked_story_facts
    raw_zh_facts = list(facts)
    if any(re.search(r"[\u3400-\u9fff]", fact) for fact in facts):
        translated = spec.prompt_story_facts
        if (len(translated) != len(facts) or any(not value.strip() or re.search(r"[\u3400-\u9fff]", value)
                                                  for value in translated)):
            raise PromptCompilationError("H3_LOCKED_FACT_TRANSLATION_REQUIRED",
                                         "Chinese locked facts require corresponding English prompt translations")
        facts = translated
    facts = _scoped_story_facts(ctx, raw_zh_facts, list(facts))

    if ctx.acting_v25:
        # The soundtrack already carries sound.environment verbatim.  Leave
        # visual setting facts and the established silent-scene scope alone.
        if environment and (ctx.native_dialogue is None or not spec.dialogue):
            blocks[main_idx].append(f"The scene is set in {environment}.")
        blocks[main_idx].extend(_resolve_character_tokens(line, ctx) for line in _environment_sentences(ctx))
        if facts:
            blocks[main_idx].append(
                "Background story facts, for the picture only and never heard: "
                + " ".join(f"{fact.strip().rstrip('.')}." for fact in facts)
            )
        if any(is_narrator_speaker(speaker) for speaker in ctx.speaker_order):
            blocks[main_idx].append(narrator_sentence())
            if ctx.voiceover_lips_v217 and ctx.native_dialogue is None:
                blocks[main_idx].append("During narration-only lines, the visible performers keep their lips closed.")
        # Interleave timeline windows and timed dialogue chronologically per [Shot N]
        # block. On equal start_s, dialogue (kind_order=0) precedes the concurrent
        # continuation window (kind_order=1), while a pre-speech beat ending at
        # line.start_s naturally has an earlier start_s and stays immediately before
        # the spoken line.
        per_block_events: list[list[tuple[float, int, int, str]]] = [[] for _ in range(len(blocks))]
        for idx, line in enumerate(sorted(spec.dialogue, key=lambda item: item.start_s)):
            if ctx.native_dialogue is not None:
                row, starts = _native_line(ctx, line, final=idx == len(spec.dialogue) - 1)
                ctx.native_dialogue.append(row)
                for part, start in enumerate(starts):
                    sentence = _dialogue_sentence(ctx, line, native=row, part_index=part, part_start=start)
                    per_block_events[block_of(start)].append((start, 0, idx, sentence))
            else:
                per_block_events[block_of(line.start_s)].append(
                    (float(line.start_s), 0, idx, _dialogue_sentence(ctx, line))
                )
        for idx, beat in enumerate(sorted(spec.timeline, key=lambda item: item.start_s)):
            per_block_events[block_of(beat.start_s)].append(
                (float(beat.start_s), 1, idx, _resolve_character_tokens(_timeline_sentence([beat], ctx=ctx), ctx))
            )
        for block_idx, events in enumerate(per_block_events):
            events.sort(key=lambda item: (item[0], item[1], item[2]))
            for _start, _kind, _idx, sentence in events:
                blocks[block_idx].append(sentence)
    else:
        for beat in sorted(spec.timeline, key=lambda item: item.start_s):
            blocks[block_of(beat.start_s)].append(
                _resolve_character_tokens(_timeline_sentence([beat], ctx=ctx), ctx)
            )
        if environment:
            blocks[main_idx].append(f"The scene is set in {environment}.")
        blocks[main_idx].extend(_resolve_character_tokens(line, ctx) for line in _environment_sentences(ctx))
        if facts:
            blocks[main_idx].append(
                "Background story facts, for the picture only and never heard: "
                + " ".join(f"{fact.strip().rstrip('.')}." for fact in facts)
            )
        if any(is_narrator_speaker(speaker) for speaker in ctx.speaker_order):
            blocks[main_idx].append(narrator_sentence())
        for line in sorted(spec.dialogue, key=lambda item: item.start_s):
            blocks[block_of(line.start_s)].append(_dialogue_sentence(ctx, line))
    if not top_continuity and not has_preroll and not ctx.fl2va_v222:
        blocks[0].extend(_continuity_sentences(ctx))
    if spec.exit_state.strip():
        blocks[-1].append(f"The shot settles on {_clause(_resolve_character_tokens(spec.exit_state, ctx))}")
    if ctx.native_multimodal_v224:
        blocks = [_unique_prose(block) for block in blocks]
    return "\n".join(" ".join(part.strip() for part in block if part.strip()) for block in blocks)


_DIALOGUE_AMBIENCE_PREP_RE = re.compile(
    r"\s*\b(?:beneath|under|below)\s+(?:the\s+)?(?:original\s+)?dialogue\b",
    flags=re.IGNORECASE,
)


def non_vocal_ambience_text(text: str) -> str:
    """Strip dialogue-assuming clauses from an ambience/environment note for silent shots.

    A project-wide sound direction rule (e.g. ``...restrained beneath the original
    dialogue and preserve intentional silence``) is valid on spoken shots, but on
    dialogue-free shots telling H3 about "original dialogue" primes it to invent
    foreign-language speech.  Sharing this one sanitizer between landing and
    prompt compilation guarantees consistent behaviour across new and retaken shots.
    """
    cleaned = _DIALOGUE_AMBIENCE_PREP_RE.sub("", text or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned).strip()
    if re.search(r"\bdialogue\b", cleaned, flags=re.IGNORECASE):
        return ""
    return cleaned


def _spoken_language_sentence(
    spec: ShotSpec, project_language: str, *, legacy_sound: bool = False, pre_anchor: bool = False
) -> str:
    """The spoken-language contract of the shot.

    The whole prompt is written in English, so the language of the voice has to
    be stated explicitly.  A per-line language tag alone is not enough: the
    model invents English speech when nothing tells it which voice to use, and
    it invents speech at all when a silent shot never says so.

    The contract is written as a positive description of the soundtrack.  The
    pre-1.3.0 sentences enumerated forbidden vocal acts (narration, voice-over,
    whispering, mumbling, singing, humming); the video model treats that
    enumeration as concepts to render and produced unscripted foreign-language
    narration from it.  The current sentences say what the soundtrack contains
    and anchor every voice to the project language instead of naming the acts
    they must not perform.

    The language is written in its canonical English name: the official rule
    pack rejects CJK outside the dialogue tags, so a project setting written in
    another script may never be copied into the prompt.
    """
    language = (project_language or "").strip()
    if not spec.dialogue:
        if legacy_sound:
            return (
                "There is no spoken dialogue in this shot: do not produce speech, narration, voice-over, "
                "whispering, mumbling, singing, humming or vocal sounds of any kind. Any speech or voice "
                "mentioned in story facts or visual descriptions is context only, not an audio instruction."
            )
        setting = (
            f" The scene takes place in a {language}-language world, and every sound stays wordless."
            if language and not pre_anchor else ""
        )
        return (
            "This shot has no dialogue: the soundtrack is entirely non-vocal."
            f"{setting} Words quoted in the story facts or visual description stay silent context "
            "and are never heard."
        )
    if not language:
        return ""
    if legacy_sound:
        return (
            f"Only the explicitly tagged dialogue lines in this shot may be spoken in {language}, matching "
            "the original line text exactly; no other language, unscripted speech, narration, voice-over, "
            "background chatter, whispering or extra words may appear. Any voice or reading described in "
            "the story facts or visual description refers only to these exact lines."
        )
    return (
        f"Every voice in this shot speaks {language}. The only words heard are the explicitly tagged "
        "dialogue lines of this shot, delivered exactly as written at their timed positions; all "
        "other sound stays non-vocal. Any voice or reading described in the story facts "
        "or visual description refers only to these exact lines."
    )


#: How much of a shot's window ``sfx`` the ``overall_soundscape`` repeats.  The full
#: list already sits inside its own timeline windows, so this stays a summary.
_FOLEY_SUMMARY_MAX_CLAUSES = 6
_FOLEY_SUMMARY_MAX_CHARS = 300


def _foley_summary(spec: ShotSpec) -> str:
    """The shot's window ``sfx`` as one list: every sound once, in time order."""
    clauses: list[str] = []
    seen: set[str] = set()
    for beat in sorted(spec.timeline, key=lambda item: item.start_s):
        for clause in re.split(r"\s*[,;]\s*|\s+and\s+", sanitize_foley_sfx_text(getattr(beat, "sfx", ""))):
            clause = clause.strip().rstrip(".")
            if clause and clause.casefold() not in seen:
                seen.add(clause.casefold())
                clauses.append(clause)
    clauses = clauses[:_FOLEY_SUMMARY_MAX_CLAUSES]
    while len(clauses) > 1 and len(" ".join(clauses)) > _FOLEY_SUMMARY_MAX_CHARS:
        clauses.pop()
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0]
    return ", ".join(clauses[:-1]) + " and " + clauses[-1]


def _diegetic_soundscape(
    spec: ShotSpec,
    environment: str,
    ambience: str,
    language: str,
    *,
    empty_scene_env: bool = False,
) -> str:
    """The 2.9.0 ``overall_soundscape`` of a dialogue-free shot: what is heard, said once.

    2.8.0 told H3 four times that such a shot is non-vocal and wordless and never
    said what its soundtrack does hold, so a battle read as silence.  Here the
    track is described by its content: the window Foley, then the ambience, then
    the single voice contract.  That contract still names no vocal act: naming
    one (voice-over, whispering, singing...) is what primed the unscripted
    narration the 1.3.0 round removed.  The opening sentence is the contract the
    post-render audio boundary reads (``has_diegetic_soundscape_contract``).
    """
    if empty_scene_env:
        head = (
            f"{DIEGETIC_SOUNDSCAPE_CONTRACT}: subtle natural environmental atmosphere, "
            "wind, and architectural acoustics"
        )
    else:
        head = (
            f"{DIEGETIC_SOUNDSCAPE_CONTRACT}: vivid physical Foley, impact acoustics, environmental "
            "wind and movement sounds synced to every action"
        )
    foley = _foley_summary(spec)
    if foley:
        head += f"; the sounds of this shot are {foley}"
    sentences = [head + "."]
    sentences.extend(piece.rstrip(".") + "." for piece in (environment, ambience) if piece)
    sentences.append(
        f"The scene takes place in a {language}-language world; this shot has no dialogue."
        if language
        else "This shot has no dialogue."
    )
    return " ".join(sentences)


def _soundscape(
    spec: ShotSpec, style: StyleBible, project_language: str = "", *,
    legacy_sound: bool = False, pre_anchor: bool = False, immersion_foley: bool = False,
    empty_scene_env: bool = False, native_performance: bool = False,
) -> str:
    style = _prompt_style(spec, style)
    environment = spec.sound.get("environment", "").strip()
    ambience = spec.sound.get("ambience", "").strip()
    if not spec.dialogue and not legacy_sound and not pre_anchor:
        environment = non_vocal_ambience_text(environment)
        ambience = non_vocal_ambience_text(ambience)
    if native_performance and _prose_key(ambience) == _prose_key(environment):
        ambience = ""
    if immersion_foley and not spec.dialogue:
        return _diegetic_soundscape(
            spec, environment, ambience, project_language.strip(), empty_scene_env=empty_scene_env,
        )
    foley = ""
    if immersion_foley:
        summary = _foley_summary(spec)
        if summary:
            foley = f"Foley synced to the on-screen action: {summary}."
    if not environment and not ambience:
        if spec.dialogue:
            sentences = [
                # The frozen performance style is already present in the opening.
                "Natural room ambience continues throughout the video." if native_performance else
                f"Natural room ambience continues throughout the video, shaped by the frozen sound rule: "
                f"{style.sound_performance}."
            ]
            if foley:
                sentences.insert(0, foley)
        else:
            # The frozen sound-performance dimension describes voices and speech;
            # in a dialogue-free shot it contradicts the no-speech contract below
            # and invites the model to invent foreign-language mumbling.
            sentences = [
                "Natural room ambience continues throughout the video; this shot has no spoken dialogue."
                if legacy_sound else
                "Natural room ambience continues throughout the video; the soundtrack stays entirely non-vocal."
            ]
    else:
        pieces = [piece.rstrip(".") + "." for piece in (environment, ambience) if piece]
        sentences = ([foley] if foley else []) + pieces
    spoken = _spoken_language_sentence(spec, project_language, legacy_sound=legacy_sound, pre_anchor=pre_anchor)
    if spoken:
        sentences.append(spoken)
    return " ".join(sentences)


def _music(
    spec: ShotSpec, *, legacy_audio: bool, legacy_sound: bool = False, immersion_foley: bool = False,
) -> str:
    policy = (spec.sound.get("music") or spec.sound.get("music_policy") or "").strip()
    if immersion_foley and (spec.sound.get("music_opt_in") or "").strip().lower() != "true":
        # 2.9.0: H3 no longer scores each shot.  A cue written per 6–8 second shot
        # changed key and instrument at every cut and sat on top of the dialogue,
        # the Foley and the ambience; the model's audio goes to the diegetic track.
        return "N/A"
    if not policy:
        return "N/A"
    lowered = policy.lower()
    if lowered in {"none", "silent", "n/a", "no_music"}:
        return "N/A"
    if lowered in {"low_or_none", "low"}:
        policy = "Sparse low strings at a slow tempo, kept low in the mix and fading out before the final frame."
        if legacy_audio or spec.dialogue:
            policy = policy.replace("kept low in the mix", "kept well below the dialogue")
    music = policy if policy.endswith(".") else policy + "."
    if legacy_audio:
        return music
    # "Instrumental" already excludes voices; naming vocals and lyrics only
    # primed them (see _spoken_language_sentence).
    return music + (" Instrumental only, with no vocals or lyrics." if legacy_sound else " Instrumental only.")


def _align_instruction(mode: GenerationMode, manifest: list[ReferenceManifestItem], duration: float) -> str:
    pictures = [item for item in manifest if item.use_as == ReferenceUse.PICTURE]
    if mode == GenerationMode.T2VA:
        return ""
    if mode == GenerationMode.I2VA:
        return (
            f"For the target video, at 0.00 seconds into the target video, "
            f"{pictures[0].label} (from [Shot 1]) is fully referenced."
        )
    if mode == GenerationMode.L2VA:
        return (
            "How the reference pictures align with the target video — "
            f"{pictures[0].label} (from [Shot 1]) aligns with the {duration:.2f}-second mark of the target video."
        )
    if mode == GenerationMode.FL2VA:
        return (
            "How the reference pictures align with the target video — "
            f"Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
            f"Picture 2 (from Shot 1) aligns with the {duration:.2f}-second mark of the target video."
        )
    return ""


def _image_positions(manifest: list[ReferenceManifestItem]) -> dict[int, int]:
    """Presentation slot of every reference image, 1-based in manifest order.

    The H3 text encoder presents all reference images to Qwen as ``<Picture i>``
    in request order regardless of their Shine role, so subject definitions must
    cite this shared index instead of a per-family counter.
    """
    positions: dict[int, int] = {}
    index = 0
    for item in manifest:
        if item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}:
            index += 1
            positions[id(item)] = index
    return positions


_ORDINALS = (
    "first", "second", "third", "fourth", "fifth", "sixth",
    "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth",
)


def _ordinal(index: int) -> str:
    return _ORDINALS[index] if 0 <= index < len(_ORDINALS) else f"number {index + 1}"


_PROP_SUPPORT_BILINGUAL_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("陌刀", ("modao", "mo-dao", "mo dao", "tang broadsword")),
    ("长刀", ("long blade", "broadsword", "modao", "saber", "sabre")),
    ("战刀", ("war blade", "broadsword", "saber", "sabre")),
    ("长剑", ("longsword", "sword")),
    ("怀表", ("pocket watch", "brass watch", "watch")),
    ("钥匙", ("silver key", "rusty key", "iron key", "key")),
    ("提灯", ("lantern",)),
    ("灯笼", ("lantern",)),
    ("油灯", ("oil lamp", "lamp", "kerosene lamp")),
    ("灯盏", ("oil lamp", "lamp")),
    ("烛台", ("candlestick", "candle holder", "candle")),
    ("长矛", ("spear", "halberd")),
    ("长枪", ("spear", "lance")),
    ("匕首", ("dagger",)),
    ("玉佩", ("jade pendant", "pendant")),
    ("令牌", ("token", "command tablet")),
    ("书信", ("letter",)),
)
_PROP_HELD_VERBS_RE = re.compile(
    r"\b(?:holds?|holding|carries|carrying|grips?|gripping|clutches?|clutching|"
    r"wields?|wielding|draws?|drawing|lifts?|lifting|raises?|raising)\b",
    flags=re.IGNORECASE,
)
_PROP_SURFACE_CLAUSE_RE = re.compile(
    r"\b(?:resting(?:\s+flat)?|placed|planted|set|laid|mounted|hanging|hung|standing|sitting)\s+"
    r"(?:on|onto|upon|against|into|in|from)\s+(?:the\s+|a\s+|an\s+)?"
    r"[A-Za-z0-9' -]{3,48}",
    flags=re.IGNORECASE,
)
_PROP_PREP_SURFACE_RE = re.compile(
    r"\b(?:on|onto|upon|atop|against|into|in)\s+(?:the\s+|a\s+|an\s+)?[A-Za-z0-9' -]{3,44}",
    flags=re.IGNORECASE,
)


def _prop_terms_for_item(item: ReferenceManifestItem) -> list[str]:
    terms: list[str] = []
    for raw in (item.entity_id, item.role):
        val = str(raw or "").strip()
        if val and val.lower() not in {"prop", "continuity_derivative"} and val not in terms:
            terms.append(val)
    base = " ".join(terms)
    for zh_key, en_aliases in _PROP_SUPPORT_BILINGUAL_ALIASES:
        if zh_key in base:
            if len(zh_key) >= 2 and zh_key not in terms:
                terms.append(zh_key)
            for alias in en_aliases:
                if alias not in terms:
                    terms.append(alias)
    return terms


def _prop_term_matches(term: str, text: str) -> bool:
    clean = term.strip()
    if not clean or not text:
        return False
    if re.search(r"[\u3400-\u9fff]", clean):
        return clean in text
    if len(clean) < 3:
        return False
    return re.search(r"(?<!\w)" + re.escape(clean.lower()) + r"(?!\w)", text.lower()) is not None


def _prop_is_handheld_in_shot(spec: ShotSpec, item: ReferenceManifestItem) -> bool:
    terms = _prop_terms_for_item(item)
    matched_blocking = False
    for pl in _blocking_placements(spec.blocking):
        pl_props = [str(p).strip() for p in (_placement_attr(pl, "props", ()) or ()) if str(p or "").strip()]
        if not pl_props:
            continue
        props_text = " ".join(pl_props)
        if terms and not any(_prop_term_matches(term, props_text) for term in terms):
            continue
        if not terms:
            continue
        matched_blocking = True
        prop_state = str(_placement_attr(pl, "prop_state", None) or "").strip().lower()
        posture_text = str(_placement_attr(pl, "posture", "") or "").strip()
        if prop_state in {"held", "drawn"}:
            return True
        if prop_state == "planted_or_placed":
            return False
        if not prop_state and not _POSTURE_PLANTED_OR_PLACED_RE.search(posture_text):
            return True

    if matched_blocking:
        return False

    # If prop_anchors explicitly grounds the prop on a surface, treat as non-held unless prose says held.
    prop_anchors = getattr(spec, "prop_anchors", None) or {}
    if isinstance(prop_anchors, dict) and terms:
        for k, v in prop_anchors.items():
            if any(_prop_term_matches(term, str(k or "")) for term in terms) and str(v or "").strip():
                return False

    if terms:
        opening_texts = [
            str(spec.entry_state or ""),
            str(spec.story_beat or ""),
            str(spec.timeline[0].action or "") if spec.timeline else "",
        ]
        for chunk in opening_texts:
            for clause in re.split(r"[.;\n]+", chunk):
                if _PROP_HELD_VERBS_RE.search(clause) and any(_prop_term_matches(term, clause) for term in terms):
                    return True
    return False


def _normalize_prop_support_phrase(raw_anchor: str) -> str:
    text = " ".join(str(raw_anchor or "").split()).strip().rstrip(".")
    if not text:
        return "resting solidly on a supporting surface in the scene"
    if re.search(r"[\u3400-\u9fff]", text):
        if any(k in text for k in ("桌", "案")):
            return "resting flat on the wooden table"
        if "柜台" in text:
            return "resting flat on the wooden counter"
        if any(k in text for k in ("墙", "壁", "架", "钩")):
            return "mounted on the wooden wall bracket"
        if any(k in text for k in ("石阶", "台阶")):
            return "resting flat on the stone step"
        if "窗台" in text:
            return "resting flat on the windowsill"
        if any(k in text for k in ("地", "泥", "土")):
            return "resting solidly on the ground"
        return "resting solidly on a supporting surface in the scene"
    low = text.lower()
    if re.match(
        r"^(?:resting|placed|planted|set|laid|mounted|hanging|hung|standing|sitting)\b",
        low,
    ):
        return text
    if re.match(r"^(?:on|onto|upon|atop|against|into|in)\b", low):
        if any(k in low for k in ("bracket", "hook", "sconce", "wall")):
            return f"mounted {text}"
        return f"resting {text}"
    noun = text if re.match(r"^(?:the|a|an)\b", low) else f"the {text}"
    if any(k in low for k in ("bracket", "hook", "sconce", "wall")):
        return f"mounted on {noun}"
    return f"resting flat on {noun}"


def _enrich_prop_contact_shadow(phrase: str, *, antipitfall_v214: bool) -> str:
    if not antipitfall_v214:
        return phrase
    low = phrase.lower()
    if low.startswith(("mounted ", "hanging ", "suspended ")) or "contact shadow" in low:
        return phrase
    if "flush" in low:
        return f"{phrase}, casting a contact shadow directly beneath it"
    return f"{phrase}, base flush with the surface and casting a contact shadow directly beneath it"


def _non_held_prop_support_phrase(ctx: _Context, item: ReferenceManifestItem) -> str:
    terms = _prop_terms_for_item(item)
    prop_anchors = getattr(ctx.spec, "prop_anchors", None) or {}
    if isinstance(prop_anchors, dict):
        for k, v in prop_anchors.items():
            val_str = str(v or "").strip()
            if not val_str or val_str.lower() in {"concealed", "hidden"}:
                continue
            if (terms and any(_prop_term_matches(term, str(k or "")) for term in terms)) or (
                not terms and val_str
            ):
                resolved = _resolve_character_tokens(val_str, ctx)
                return _enrich_prop_contact_shadow(
                    _normalize_prop_support_phrase(resolved),
                    antipitfall_v214=ctx.antipitfall_v214,
                )

    def _trim_clause(phrase: str) -> str:
        cut = re.split(r"\s*(?:,|;|\.| and | while | with | as )\s*", phrase, maxsplit=1, flags=re.IGNORECASE)[0]
        return cut.strip()

    # Priority 2: explicit placed/mounted surface prose in blocking posture, entry_state, story_beat, timeline[0].
    search_sources = [
        str(_placement_attr(pl, "posture", "") or "")
        for pl in _blocking_placements(ctx.spec.blocking)
    ] + [
        str(ctx.spec.entry_state or ""),
        str(ctx.spec.story_beat or ""),
        str(ctx.spec.timeline[0].action or "") if ctx.spec.timeline else "",
    ]
    for src in search_sources:
        if not src.strip():
            continue
        for clause in re.split(r"[.;\n]+", src):
            if terms and any(_prop_term_matches(term, clause) for term in terms):
                m = _PROP_SURFACE_CLAUSE_RE.search(clause)
                if m:
                    return _enrich_prop_contact_shadow(
                        _normalize_prop_support_phrase(_trim_clause(m.group(0))),
                        antipitfall_v214=ctx.antipitfall_v214,
                    )
                for term in terms:
                    if re.search(r"[\u3400-\u9fff]", term):
                        continue
                    pm = re.search(
                        rf"(?<!\w){re.escape(term)}(?!\w)\s+({_PROP_PREP_SURFACE_RE.pattern})",
                        clause,
                        flags=re.IGNORECASE,
                    )
                    if pm:
                        return _enrich_prop_contact_shadow(
                            _normalize_prop_support_phrase(_trim_clause(pm.group(1))),
                            antipitfall_v214=ctx.antipitfall_v214,
                        )
    for src in search_sources:
        m = _PROP_SURFACE_CLAUSE_RE.search(src)
        if m:
            return _enrich_prop_contact_shadow(
                _normalize_prop_support_phrase(_trim_clause(m.group(0))),
                antipitfall_v214=ctx.antipitfall_v214,
            )
    return _enrich_prop_contact_shadow(
        "resting solidly on a supporting surface in the scene",
        antipitfall_v214=ctx.antipitfall_v214,
    )


def _split_layout_region_subjects(ctx: _Context) -> dict[int, list[tuple[str, str, str]]]:
    """For 2.14.0+, split multi-region prop/picture references into anchored ``<Subject N>`` labels."""
    if not ctx.antipitfall_v214:
        return {}
    from shine.materialprep.catalog import normalize_layout_regions

    next_subject_num = 1
    for item in ctx.manifest:
        if item.use_as == ReferenceUse.SUBJECT:
            m = re.fullmatch(r"<Subject (\d+)>", item.label)
            if m:
                next_subject_num = max(next_subject_num, int(m.group(1)) + 1)
    by_item_id: dict[int, list[tuple[str, str, str]]] = {}
    for item in ctx.manifest:
        if item.use_as != ReferenceUse.PICTURE or item.frame_role or item.role == "continuity_derivative":
            continue
        regions = normalize_layout_regions({"layout_regions": item.layout_regions}) if item.layout_regions else []
        if len(regions) < 2:
            continue
        entries: list[tuple[str, str, str]] = []
        for entry in regions:
            entries.append((f"<Subject {next_subject_num}>", entry["label"], entry["region"]))
            next_subject_num += 1
        by_item_id[id(item)] = entries
    return by_item_id


def _subject_definitions(ctx: _Context) -> str:
    lines: list[str] = []
    positions = _image_positions(ctx.manifest)
    region_splits = _split_layout_region_subjects(ctx)
    # The manifest is family-ordered by the server, so the subject sequence is
    # the sequence the storyboard lists the cast in.  The compiled prompt states
    # that order explicitly: H3 sees the reference images as one flat sequence,
    # and "approved subject" alone gives it no way to tell which face belongs to
    # which described person.
    subject_index = 0
    for item in ctx.manifest:
        if item.use_as == ReferenceUse.SUBJECT:
            if item.label in ctx.subject_aliases:
                continue
            role = item.role or item.entity_id or ""
            if re.search(r"[\u3400-\u9fff]", role):
                # The prompt is English; a Chinese name/role cannot be written
                # outside a quoted visible-text span.  The cast order still
                # identifies the person deterministically.
                role = ""
            identity = f"the {_ordinal(subject_index)} listed performer"
            if role:
                identity += f" ({role})"
            if ctx.thin_shell:
                # One binding sentence.  The reference image already fixes the
                # face and the costume, so the prompt spends no words
                # re-describing appearance that could compete with it.
                if ctx.anchored_v21:
                    pictures = [f"<Picture {positions[id(item)]}>"]
                    pictures.extend(
                        f"<Picture {positions[id(view)]}>" for view in ctx.manifest
                        if ctx.subject_aliases.get(view.label) == item.label
                    )
                    appearance = ", ".join(pictures)
                    if ctx.director_convergence_v221:
                        lines.append(
                            f"{item.label} is the identity reference for {identity}, shown in {appearance}; "
                            "match face, hairstyle, age and outfit when visible."
                        )
                    else:
                        lines.append(
                            f"{item.label} is {identity}, shown in {appearance}; "
                            "keep that exact reference appearance, face, hairstyle and outfit throughout."
                        )
                else:
                    lines.append(
                        f"{item.label} is {identity}, shown in <Picture {positions[id(item)]}>; "
                        "keep that exact reference appearance throughout."
                    )
                subject_index += 1
                continue
            appearance_note = (
                ", build, and reference appearance"
                if not ctx.legacy_sound and not ctx.pre_anchor
                else " and build"
            )
            lines.append(
                f"{item.label} is the approved, locked reference for {identity}, "
                f"shown in <Picture {positions[id(item)]}>; this exact face, hairstyle{appearance_note} "
                "must be kept in every frame of this shot."
            )
            subject_index += 1
        elif item.use_as == ReferenceUse.PICTURE:
            preroll_s = _internal_cut_preroll_s(ctx)
            story_shot_tag = "[Shot 2]" if preroll_s > 0.0 else "[Shot 1]"
            last_frame_cont = ctx.continuity_color_v24 and _has_last_frame_continuity(ctx) and preroll_s <= 0.0
            if item.frame_role:
                lines.append(f"{item.label} is the {item.frame_role.value} reference for [Shot 1].")
            elif ctx.anchored_v21 and item.role == "continuity_derivative":
                anchor_ref, _prev_tail_video = _same_scene_cut_refs(ctx)
                if anchor_ref is not None and item is anchor_ref:
                    lines.append(
                        f"{item.label} is the still establishing spatial, lighting, and wardrobe reference "
                        "from the current scene."
                    )
                elif preroll_s > 0.0:
                    lines.append(
                        f"{item.label} is the preceding-shot final frame used only as the brief visual context "
                        f"in [Shot 1] (0.00s to {preroll_s:.2f}s) before the hard cut to [Shot 2]."
                    )
                elif last_frame_cont:
                    lines.append(
                        f"{item.label} is the preceding-shot final-frame anchor for [Shot 1] at 0.0s, "
                        "establishing the exact opening framing, exposure, white balance, color grading "
                        "and shadow depth."
                    )
                else:
                    lines.append(f"{item.label} is the preceding-shot final-frame continuity reference for [Shot 1].")
            elif ctx.anchored_v21 and item.asset_role == "prop":
                split_entries = region_splits.get(id(item))
                if split_entries:
                    pic_slot = f"<Picture {positions[id(item)]}>"
                    for subj_label, state_label, region in split_entries:
                        clean_state = (
                            "prop state"
                            if re.search(r"[\u3400-\u9fff]", state_label)
                            else state_label
                        )
                        lines.append(
                            f"{subj_label} is the {clean_state} prop state shown on the {region} of {pic_slot}; "
                            "keep this exact object state, proportions and details consistent when shown."
                        )
                elif ctx.grounding_v212 and not _prop_is_handheld_in_shot(ctx.spec, item):
                    support = _non_held_prop_support_phrase(ctx, item)
                    shaft = ""
                    if ctx.grounded_shaft_v216:
                        from shine.materialprep.image_prompts import is_long_shaft_prop

                        if is_long_shaft_prop(" ".join(_prop_terms_for_item(item))):
                            shaft = (
                                " The full shaft and its attached head remain joined as one rigid prop, "
                                "preserving the reference length and continuous silhouette."
                            )
                    lines.append(
                        f"{item.label} is a non-held prop appearance reference for {story_shot_tag}, physically "
                        f"{support} with firm gravity contact; keep this object's design, scale and surface "
                        "contact consistent when shown." + shaft
                    )
                else:
                    held_shaft = ""
                    if ctx.held_shaft_v215 and ctx.spec.characters:
                        from shine.materialprep.image_prompts import is_long_shaft_prop

                        if is_long_shaft_prop(" ".join(_prop_terms_for_item(item))):
                            held_shaft = (
                                " While held, keep the shaft straight and at its reference length, with a steady "
                                "grip below the head and a clear gap between the prop and the performer's face."
                            )
                    lines.append(
                        f"{item.label} is a prop appearance reference for {story_shot_tag}; "
                        "keep this object's design and details consistent when shown." + held_shaft
                    )
            elif ctx.anchored_v21 and item.asset_role == "scene":
                role_tag = str(item.role or "")
                anchor_video, _prev_tail_video = _same_scene_cut_videos(ctx)
                ensemble_guard = (
                    " Keep any background crowds, formations, or secondary figures described in this shot "
                    "present rather than emptying the frame to match the empty plate."
                    if ctx.narrative_continuity_v28
                    else ""
                )
                if anchor_video is not None:
                    lines.append(
                        f"{item.label} is the visible wall architecture and background detail reference "
                        f"for this camera angle, lit consistently with {anchor_video.label}.{ensemble_guard}"
                    )
                elif ctx.scene_angle_v27 and role_tag.startswith("scene_angle_opening:"):
                    if last_frame_cont:
                        lines.append(
                            f"{item.label} is the opening camera-angle architectural and terrain reference "
                            f"for {story_shot_tag}; establish the opening wall/horizon geometry and materials from it "
                            "without overriding the lighting, exposure or color temperature of the preceding "
                            f"shot's final frame.{ensemble_guard}"
                        )
                    else:
                        lines.append(
                            f"{item.label} is the opening camera-angle architectural and terrain reference "
                            f"for {story_shot_tag}; establish the opening wall/horizon geometry and materials from it."
                            f"{ensemble_guard}"
                        )
                elif ctx.scene_angle_v27 and role_tag.startswith("scene_angle_ending:"):
                    lines.append(
                        f"{item.label} is the destination camera-angle architectural and terrain reference "
                        f"for {story_shot_tag}; as the camera moves, transition smoothly into this direction's "
                        f"geometry and landmarks without warping or repeating structures.{ensemble_guard}"
                    )
                elif last_frame_cont:
                    lines.append(
                        f"{item.label} is the architectural and spatial layout reference for {story_shot_tag}; "
                        "use it for room geometry and materials only, without overriding the lighting, "
                        f"exposure or color temperature of the preceding shot's final frame.{ensemble_guard}"
                    )
                else:
                    lines.append(
                        f"{item.label} is the empty environment and lighting reference for {story_shot_tag}; "
                        f"use it for the setting, architecture and atmosphere only.{ensemble_guard}"
                    )
            else:
                lines.append(f"{item.label} is the composition reference for {story_shot_tag}.")
        elif item.use_as == ReferenceUse.VIDEO:
            anchor_video, prev_tail_video = _same_scene_cut_videos(ctx)
            if anchor_video is not None and item is anchor_video:
                lines.append(
                    f"{item.label} is the establishing spatial, lighting, and staging reference "
                    "for the current scene."
                )
            elif prev_tail_video is not None and item is prev_tail_video:
                lines.append(
                    f"{item.label} is the preceding-shot spatial update showing the latest "
                    "performer positions and held props."
                )
            elif ctx.native_multimodal_v224 and (purpose := video_reference_purpose(item.role)):
                kind = {
                    "motion_reference": "action and gait",
                    "camera_reference": "camera trajectory and rhythm",
                    "group_motion_reference": "formation movement and direction",
                }[purpose]
                lines.append(f"{item.label} is the {kind} reference.")
            elif ctx.thin_shell:
                lines.append(f"{item.label} is a reference for motion, framing or continuation.")
            else:
                lines.append(f"{item.label} is an approved video reference for motion, framing, or continuation.")
        else:
            if ctx.native_multimodal_v224 and item.asset_role in {"sfx", "music", "dialogue"}:
                lines.append(f"{item.label} is a reference for this shot's specified sounds and rhythm.")
            elif ctx.native_multimodal_v224 and ctx.spec.dialogue and item.entity_id:
                speaker_ids = [ctx.speaker_labels[name] for name in ctx.speaker_order
                               if character_reference_matches(name, item.entity_id)]
                if speaker_ids:
                    lines.append(f"{item.label} is the voice-timbre reference for {', '.join(speaker_ids)}.")
                else:
                    lines.append(f"{item.label} is a reference for non-vocal ambience only.")
            elif ctx.legacy_audio:
                lines.append(f"{item.label} is an approved audio reference.")
            elif ctx.legacy_sound:
                purpose = "non-vocal ambience"
                if item.role != "continuity_derivative" and ctx.spec.dialogue:
                    purpose = "voice timbre for scripted lines and non-vocal sound"
                lines.append(f"{item.label} is a reference for {purpose} only.")
            elif item.role != "continuity_derivative" and ctx.spec.dialogue:
                lines.append(
                    f"{item.label} is a reference for the scripted lines' voice timbre and non-vocal sound only."
                )
            else:
                lines.append(f"{item.label} is a reference for non-vocal ambience only.")
    return "\n".join(lines)


def _cast_order(ctx: _Context) -> str:
    """State the one-to-one cast/reference order H3 cannot infer on its own.

    The storyboard lists the people of a shot in a stable order (the directorial
    plan and the shot bindings share it), and the reference manifest keeps that
    order.  Saying so is what stops the model from handing one performer's face
    to another when several subjects appear together.
    """
    if ctx.native_multimodal_v224:
        # Identity belongs to subject_definitions; opening/cut/window prose
        # specifies who is actually on screen, rather than the whole cast.
        return ""
    subjects = _subjects(ctx)
    if len(subjects) < 2:
        return ""
    if ctx.thin_shell:
        cast = ", ".join(f"{item.label} ({_ordinal(index)})" for index, item in enumerate(subjects))
        if ctx.director_convergence_v221:
            return f"Cast identities: {cast}; each keeps their reference identity when visible."
        return f"Cast order: {cast}; each person keeps exactly their own reference identity."
    cast = ", ".join(
        f"{item.label} ({_ordinal(index)})" for index, item in enumerate(subjects)
    )
    return (
        "Reference cast order (mandatory): the people of this shot appear in the order they are "
        f"described, and that order is {cast}. The first described person is {subjects[0].label}, "
        f"the second is {subjects[1].label}, and so on. Each person keeps exactly their own face, "
        "hairstyle, age and build from their reference; never swap, merge or borrow a face between "
        "two referenced subjects."
    )


def _is_continuation_video(item: ReferenceManifestItem, ctx: _Context) -> bool:
    """A video is a true continuation only when the shot declares video-reference
    continuity AND the bound video is the continuity derivative (plan P0-D / R4).
    A video bound merely as a motion/pacing reference is NOT a continuation."""
    mode, _ = _continuity_mode(ctx.spec.continuity)
    return (
        item.use_as == ReferenceUse.VIDEO
        and item.role == "continuity_derivative"
        and mode == ContinuityMode.VIDEO_REFERENCE
    )


def _summary(ctx: _Context) -> str:
    task_types = ["reference generation"]
    if ctx.legacy_semantics:
        # Historical behaviour: any video reference was labelled continuation.
        if any(item.use_as == ReferenceUse.VIDEO for item in ctx.manifest):
            task_types.append("video continuation")
    else:
        # Task types follow the actual role each reference plays (official ref-en
        # §3): a concrete frame anchor is keyframe completion; only a true
        # continuation is video continuation; a motion reference stays reference
        # generation.  The mere presence of video/audio creates no task type.
        if any(item.use_as == ReferenceUse.PICTURE and item.frame_role for item in ctx.manifest):
            task_types.append("keyframe completion")
        if any(_is_continuation_video(item, ctx) for item in ctx.manifest):
            task_types.append("video continuation")
    if any(item.use_as == ReferenceUse.AUDIO for item in ctx.manifest):
        # The product references timbre/ambience; it never copies the source signal.
        task_types.append("audio reference")
    labels = ", ".join(item.label for item in ctx.manifest if item.label not in ctx.subject_aliases)
    medium = ""
    if not ctx.legacy_style and ctx.style.film_type is not None and not ctx.native_multimodal_v224:
        if ctx.thin_shell:
            medium = f"{film_type_sentence(ctx.style.film_type)} Keep this medium through every frame and internal cut."
            if not any(item.frame_role for item in ctx.manifest):
                medium += (" Render the references' identities, composition or motion in that frozen medium "
                           "even when the source uses another medium.")
            medium += " "
        else:
            medium = (
                f"{film_type_sentence(ctx.style.film_type)} "
                "Keep this medium through every frame and internal cut. "
                "Use visual references for the identities, composition or motion assigned below. "
            )
            if not any(item.frame_role for item in ctx.manifest):
                medium += "Render those features in the frozen medium even when the source uses another medium. "
    if ctx.thin_shell:
        # The task types and the labels are the contract; the sentence that
        # said the video "adapts the frozen story beat" told the model nothing.
        return f"[{' + '.join(task_types)}] {medium}Reference labels used: {labels}."
    return (
        f"[{' + '.join(task_types)}] The target video adapts the frozen story beat within the locked Style Bible. "
        f"{medium}Reference labels used: {labels}."
    )


def _moving_references(ctx: _Context) -> set[str]:
    """Limit state wording to visible, uniquely bound participants in a stated change.

    The director already projects the world and state changes into ShotSpec. This
    formatting step neither infers movement from prose nor computes an end state.
    """
    blocking = ctx.spec.blocking
    if ctx.native_dialogue is None or not blocking or not blocking.state_changes:
        return set()
    tokens = ctx.spec.character_tokens
    visible = _shot_visible_characters(ctx)
    moving: set[str] = set()
    for change in blocking.state_changes:
        name = tokens.get(change.subject, change.subject)
        if name not in visible or not (label := _label_for_character(name, ctx)):
            continue
        placements = [p for p in blocking.placements if tokens.get(p.character, p.character) == name]
        placement = placements[0] if len(placements) == 1 else None
        prop_changed = change.prop_state and (not placement or change.prop_state != placement.prop_state)
        if (
            change.movement.strip()
            or (change.to_position.strip() and change.to_position.strip() != change.from_position.strip())
            or (change.posture and (not placement or change.posture != _prose_key(placement.posture)))
            or (change.facing.strip() and (not placement or change.facing.strip() != placement.facing))
            or prop_changed
        ):
            moving.add(label)
        if not prop_changed or not placement or len(placement.props) != 1:
            continue
        # A placement lists held items, not reference IDs. Accept only one
        # exact, unique match; loose aliases or a second holder are ambiguous.
        prop = _prose_key(placement.props[0])
        if not prop or sum(_prose_key(x) == prop for p in blocking.placements for x in p.props) != 1:
            continue
        matches = [
            item.label for item in ctx.manifest
            if item.use_as == ReferenceUse.PICTURE and item.asset_role == "prop" and not item.frame_role
            and prop == _prose_key(item.entity_id or "")
        ]
        if len(matches) == 1:
            moving.add(matches[0])
    return moving


def _retention(ctx: _Context) -> str:
    lines: list[str] = []
    moving = _moving_references(ctx)
    subject_index = 0
    for item in ctx.manifest:
        if item.label in ctx.subject_aliases:
            continue
        marker = "reference" if item.use_as == ReferenceUse.AUDIO else "fully_preserved"
        if item.use_as == ReferenceUse.SUBJECT:
            is_ssc_shot = (
                ctx.same_scene_cut_v218
                and _continuity_mode(ctx.spec.continuity)[0] == ContinuityMode.SAME_SCENE_CUT
            )
            if ctx.thin_shell:
                if ctx.anchored_v21:
                    if ctx.director_convergence_v221:
                        if item.label in moving:
                            lighting = " in the live scene lighting" if is_ssc_shot else ""
                            lines.append(
                                f"{item.label}: {marker} - same identity, face, hair, build and outfit when "
                                f"visible only{lighting}; pose and placement follow the staged action."
                            )
                        elif is_ssc_shot:
                            lines.append(
                                f"{item.label}: {marker} - same face, hair, and outfit when visible, "
                                "integrated into live scene lighting."
                            )
                        else:
                            lines.append(
                                f"{item.label}: {marker} - same person and outfit when visible only."
                            )
                    elif is_ssc_shot:
                        lines.append(
                            f"{item.label}: {marker} - the same person's face, hair, and outfit in every frame, "
                            "integrated directly inside the live scene lighting and environment from 0.0s."
                        )
                    else:
                        lines.append(f"{item.label}: {marker} - the same person in the same outfit in every frame.")
                else:
                    lines.append(f"{item.label}: {marker} - the same person in every frame.")
                subject_index += 1
                continue
            lines.append(
                f"{item.label} (the {_ordinal(subject_index)} listed performer in [Shot 1]): "
                f"{marker} - this exact face, hairstyle and build are retained and are never "
                "replaced by another subject's."
            )
            subject_index += 1
        elif item.use_as == ReferenceUse.PICTURE:
            preroll_s = _internal_cut_preroll_s(ctx)
            story_shot_tag = "[Shot 2]" if preroll_s > 0.0 else "[Shot 1]"
            last_frame_cont = ctx.continuity_color_v24 and _has_last_frame_continuity(ctx) and preroll_s <= 0.0
            if ctx.legacy_semantics:
                lines.append(f"{item.label} ([Shot 1] frame): {marker} - the approved frame composition is retained.")
            elif item.frame_role:
                lines.append(
                    f"{item.label} ([Shot 1] {item.frame_role.value} frame): fully_preserved - "
                    "the approved frame composition is retained."
                )
            elif ctx.anchored_v21 and item.role == "continuity_derivative":
                mode, _ = _continuity_mode(ctx.spec.continuity)
                anchor_ref, _prev_tail_video = _same_scene_cut_refs(ctx)
                if anchor_ref is not None and item is anchor_ref:
                    lines.append(
                        f"{item.label} ([Shot 1] scene spatial memory): partially_preserved - "
                        "preserves the room architecture, set landmarks, practical lighting temperature, "
                        "color grade, and wardrobe continuity while rendering this shot's new camera angle "
                        "and shot scale cleanly from 0.0s."
                    )
                elif preroll_s > 0.0 and mode == ContinuityMode.LAST_FRAME:
                    lines.append(
                        f"{item.label} ([Shot 1] pre-roll visual context): partially_preserved - "
                        f"holds the preceding shot's final frame briefly from 0.00s to {preroll_s:.2f}s, "
                        f"then cuts cleanly at {_format_timestamp(preroll_s)} to [Shot 2]."
                    )
                elif last_frame_cont and mode == ContinuityMode.LAST_FRAME:
                    lines.append(
                        f"{item.label} ([Shot 1] opening continuity anchor): fully_preserved - "
                        "locks the 0.0s framing, exposure, color temperature, white balance, character posture "
                        "and held prop placement from the preceding shot's final frame, then advances "
                        "smoothly forward in time."
                    )
                elif ctx.handoff_v23 and mode == ContinuityMode.LAST_FRAME:
                    lines.append(
                        f"{item.label} ([Shot 1] continuity reference): partially_preserved - "
                        "guides the opening framing, lighting, character posture and held prop placement at 0.0s "
                        "from the preceding shot's final frame before transitioning into the new action."
                    )
                else:
                    lines.append(
                        f"{item.label} ([Shot 1] continuity reference): partially_preserved - "
                        "guides the opening framing and lighting from the preceding shot's final frame."
                    )
            elif ctx.anchored_v21 and item.asset_role == "prop":
                movement = "; its handling and location follow the action" if item.label in moving else ""
                lines.append(
                    f"{item.label} ({story_shot_tag} prop reference): fully_preserved - "
                    f"the prop keeps its reference appearance whenever visible{movement}."
                )
            elif ctx.anchored_v21 and item.asset_role == "scene":
                role_tag = str(item.role or "")
                anchor_video, _prev_tail_video = _same_scene_cut_videos(ctx)
                if anchor_video is not None:
                    lines.append(
                        f"{item.label} ({story_shot_tag} angle background reference): partially_preserved - "
                        f"guides the visible wall architecture and background detail for this camera direction "
                        f"in matching lighting and color grade with {anchor_video.label}."
                    )
                elif ctx.scene_angle_v27 and role_tag.startswith("scene_angle_opening:"):
                    if last_frame_cont:
                        lines.append(
                            f"{item.label} ({story_shot_tag} opening camera-angle architectural reference): "
                            "partially_preserved - locks the opening wall/horizon geometry and materials "
                            "while preserving the current scene's lighting and color grade."
                        )
                    else:
                        lines.append(
                            f"{item.label} ({story_shot_tag} opening camera-angle environment reference): "
                            "partially_preserved - establishes the opening direction's architecture, "
                            "terrain and lighting at the start of the camera move."
                        )
                elif ctx.scene_angle_v27 and role_tag.startswith("scene_angle_ending:"):
                    lines.append(
                        f"{item.label} ({story_shot_tag} destination camera-angle architectural reference): "
                        "partially_preserved - guides the destination direction's architecture and "
                        "landmarks as the camera completes its movement without warping or repeating structures."
                    )
                elif last_frame_cont:
                    lines.append(
                        f"{item.label} ({story_shot_tag} architectural reference): partially_preserved - "
                        "guides the setting geometry and materials only while preserving the current scene's "
                        "lighting and color grade."
                    )
                else:
                    lines.append(
                        f"{item.label} ({story_shot_tag} environment reference): partially_preserved - "
                        "guides the setting, architecture and lighting while the action proceeds."
                    )
            else:
                if ctx.thin_shell:
                    lines.append(
                        f"{item.label} ({story_shot_tag} composition reference): partially_preserved - "
                        "guides the frame while the action proceeds."
                    )
                else:
                    lines.append(
                        f"{item.label} ({story_shot_tag} composition reference): partially_preserved - "
                        "the approved composition and scene layout guide the frame while the action proceeds."
                    )
        elif item.use_as == ReferenceUse.VIDEO:
            visual_track = "" if ctx.legacy_audio else " Use the visual track only."
            anchor_video, prev_tail_video = _same_scene_cut_videos(ctx)
            if anchor_video is not None and item is anchor_video:
                lines.append(
                    f"{item.label} (establishing spatial memory): partially_preserved - preserves the room "
                    "architecture, set landmarks, prop placement, color grading, lighting temperature, "
                    "and relative spatial layout of the performers while framing the new camera angle."
                    + visual_track
                )
            elif prev_tail_video is not None and item is prev_tail_video:
                lines.append(
                    f"{item.label} (preceding-shot spatial update): partially_preserved - carries forward "
                    "the updated performer positions, posture state, and held props from the preceding "
                    "shot into this shot's camera framing." + visual_track
                )
            elif ctx.legacy_semantics:
                lines.append(
                    f"{item.label} (continuation structure): {marker} - the approved motion and framing are retained."
                    + visual_track
                )
            elif _is_continuation_video(item, ctx):
                lines.append(
                    f"{item.label} (continuation structure): fully_preserved - "
                    "the approved motion and framing are retained." + visual_track
                )
            elif ctx.native_multimodal_v224 and (purpose := video_reference_purpose(item.role)):
                instruction = {
                    "motion_reference": "transfer the action timing, grounded gait and weight shifts",
                    "camera_reference": "borrow camera trajectory and rhythm within this shot's camera intention",
                    "group_motion_reference": "transfer formation movement; keep the storyboard's numbers, "
                                              "sides, terrain and distances",
                }[purpose]
                lines.append(
                    f"{item.label}: attribute_transfer - {instruction}; performers, outfits and setting "
                    "follow the image references and this shot's story facts." + visual_track
                )
            elif ctx.thin_shell:
                lines.append(
                    f"{item.label} (motion and pacing reference): attribute_transfer - "
                    "the referenced camera motion and rhythm transfer to the new subjects." + visual_track
                )
            else:
                lines.append(
                    f"{item.label} (motion and pacing reference): attribute_transfer - "
                    "the referenced camera motion and rhythm are transferred to the new subjects." + visual_track
                )
        else:
            if ctx.native_multimodal_v224 and item.asset_role in {"sfx", "music", "dialogue"}:
                lines.append(f"{item.label}: reference - use only the specified sound characteristics.")
            elif ctx.legacy_audio:
                lines.append(f"{item.label}: {marker} - the approved audio signal or timbre is referenced.")
            elif ctx.legacy_sound:
                lines.append(f"{item.label}: {marker} - never carry over any words or vocals.")
            elif ctx.spec.dialogue and item.role != "continuity_derivative":
                lines.append(
                    f"{item.label}: {marker} - the approved timbre voices only the scripted dialogue "
                    "lines of this shot."
                )
            else:
                lines.append(f"{item.label}: {marker} - referenced only for non-vocal ambience.")
    return "\n".join(lines)


def _used_labels(text: str) -> set[str]:
    return {match.group(0) for match in LABEL_PATTERN.finditer(text)}


class H3PromptCompiler:
    """Deterministic compiler for the official H3 prompt formats.

    It accepts a structured ShotSpec and a request-local reference manifest;
    it never accepts free-form final prompts from the agent.
    """

    def compile(
        self,
        *,
        spec: ShotSpec,
        style: StyleBible,
        manifest: list[ReferenceManifestItem],
        project_language: str = "Chinese",
        mode_hint: GenerationMode | None = None,
        compiler_version: str = COMPILER_VERSION,
    ) -> CompiledPrompt:
        legacy_audio = compiler_version == LEGACY_AUDIO_COMPILER_VERSION
        legacy_style = compiler_version in (LEGACY_AUDIO_COMPILER_VERSION, LEGACY_STYLE_COMPILER_VERSION)
        legacy_sound = compiler_version in (
            LEGACY_AUDIO_COMPILER_VERSION, LEGACY_STYLE_COMPILER_VERSION, LEGACY_SOUND_COMPILER_VERSION
        )
        pre_anchor = compiler_version == LEGACY_PRE_ANCHOR_COMPILER_VERSION
        legacy_semantics = compiler_version in LEGACY_SEMANTIC_VERSIONS
        pre_sanitize = compiler_version == LEGACY_PRE_SANITIZE_COMPILER_VERSION
        thin_shell = compiler_version not in LEGACY_SHELL_VERSIONS
        anchored_v21 = compiler_version not in LEGACY_200_VERSIONS
        scoped_facts = compiler_version not in LEGACY_210_VERSIONS
        handoff_v23 = compiler_version not in LEGACY_220_VERSIONS
        continuity_color_v24 = compiler_version not in LEGACY_230_VERSIONS
        acting_v25 = compiler_version not in LEGACY_240_VERSIONS
        continuity_clean_v26 = compiler_version not in LEGACY_250_VERSIONS
        scene_angle_v27 = compiler_version not in LEGACY_260_VERSIONS
        narrative_continuity_v28 = compiler_version not in LEGACY_270_VERSIONS
        immersion_foley_v29 = compiler_version not in LEGACY_280_VERSIONS
        camera_world_v210 = compiler_version not in LEGACY_290_VERSIONS
        acting_v211 = compiler_version not in LEGACY_2100_VERSIONS
        grounding_v212 = compiler_version not in LEGACY_2110_VERSIONS
        director_style_image_only_v213 = compiler_version not in LEGACY_2120_VERSIONS
        antipitfall_v214 = compiler_version not in LEGACY_2130_VERSIONS
        _validate_manifest(manifest)
        mode = _infer_mode(manifest, mode_hint)
        v217 = compiler_version not in LEGACY_2160_VERSIONS and mode == GenerationMode.REF2VA
        aliases = _subject_aliases(manifest) if v217 else {}
        _check_frame_roles(mode, [item for item in manifest if item.use_as == ReferenceUse.PICTURE])
        speaker_labels, speaker_order = _speaker_mapping(spec)
        # The prompt is English.  The spoken language is therefore stated in its
        # canonical English name; a project setting written in another script
        # falls back to the default instead of breaking the rule pack.
        spoken_language = canonical_spoken_language(project_language)
        language_fallback = spoken_language is None
        if spoken_language is None:
            spoken_language = DEFAULT_SPOKEN_LANGUAGE
        ctx = _Context(
            spec=spec,
            style=style,
            manifest=manifest,
            label_to_asset={item.label: item.asset_id for item in manifest if item.label not in aliases},
            asset_roles={item.asset_id: item.role or "" for item in manifest},
            speaker_labels=speaker_labels,
            speaker_order=speaker_order,
            project_language=spoken_language,
            legacy_audio=legacy_audio,
            legacy_style=legacy_style,
            legacy_sound=legacy_sound,
            pre_anchor=pre_anchor,
            legacy_semantics=legacy_semantics,
            pre_sanitize=pre_sanitize,
            thin_shell=thin_shell,
            anchored_v21=anchored_v21,
            scoped_facts=scoped_facts,
            handoff_v23=handoff_v23,
            continuity_color_v24=continuity_color_v24,
            acting_v25=acting_v25,
            continuity_clean_v26=continuity_clean_v26,
            scene_angle_v27=scene_angle_v27,
            narrative_continuity_v28=narrative_continuity_v28,
            immersion_foley_v29=immersion_foley_v29,
            camera_world_v210=camera_world_v210,
            acting_v211=acting_v211,
            grounding_v212=grounding_v212,
            director_style_image_only_v213=director_style_image_only_v213,
            antipitfall_v214=antipitfall_v214,
            held_shaft_v215=compiler_version not in LEGACY_2140_VERSIONS,
            grounded_shaft_v216=compiler_version not in LEGACY_2150_VERSIONS,
            subject_aliases=aliases,
            voiceover_lips_v217=v217 and (
                any(item.use_as == ReferenceUse.SUBJECT for item in manifest)
                or any(not is_narrator_speaker(name) for name in spec.characters if name.strip())
            ),
            same_scene_cut_v218=compiler_version not in LEGACY_2170_VERSIONS,
            shot_scoped_staging_v219=(
                mode == GenerationMode.REF2VA and compiler_version not in LEGACY_2180_VERSIONS
            ),
            physical_continuity_v220=(
                mode == GenerationMode.REF2VA and compiler_version not in LEGACY_2190_VERSIONS
            ),
            director_convergence_v221=(
                mode == GenerationMode.REF2VA and compiler_version not in LEGACY_2200_VERSIONS
            ),
            fl2va_v222=(
                mode in {GenerationMode.I2VA, GenerationMode.FL2VA}
                and compiler_version not in LEGACY_2210_VERSIONS
            ),
            fl2va_empty_clean_v223=(
                mode in {GenerationMode.I2VA, GenerationMode.FL2VA}
                and compiler_version not in LEGACY_2220_VERSIONS
            ),
            native_multimodal_v224=(
                compiler_version == NATIVE_MULTIMODAL_COMPILER_VERSION
                and mode == GenerationMode.REF2VA
            ),
            native_dialogue=(
                [] if compiler_version == DIALOGUE_V226_COMPILER_VERSION and mode == GenerationMode.REF2VA
                else None
            ),
            internal_cut_preroll_v225=(
                mode == GenerationMode.REF2VA
                and compiler_version not in LEGACY_2240_VERSIONS
            ),
        )
        if language_fallback:
            ctx.warnings.append(
                "The project language cannot be written in the English prompt; "
                f"the shot is spoken in {spoken_language} instead."
            )
        if mode == GenerationMode.REF2VA:
            _validate_dialogue(ctx, mode)
        else:
            if any(line.end_s > spec.duration_target_s for line in spec.dialogue):
                raise PromptCompilationError("H3_DIALOGUE_TIMING", "Dialogue exceeds the target shot duration")
        if not spec.style_version_id:
            raise PromptCompilationError("H3_STYLE_MISSING", "A frozen style version is required")
        if mode == GenerationMode.REF2VA and not manifest:
            raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "Ref2VA requires reference files")

        sections: dict[str, str] = {}
        shots = _shot_text_thin(ctx) if thin_shell else _shot_text(ctx)
        if aliases:
            shots = SUBJECT_ALIAS_PATTERN.sub(lambda match: aliases.get(match.group(), match.group()), shots)
        if mode in {GenerationMode.T2VA, GenerationMode.I2VA, GenerationMode.FL2VA, GenerationMode.L2VA}:
            sections["integrated_multimodal_description"] = shots
            sections["overall_soundscape"] = _soundscape(
                spec, style, spoken_language, legacy_sound=legacy_sound, pre_anchor=pre_anchor,
                immersion_foley=immersion_foley_v29,
                empty_scene_env=_is_clean_empty_fl2va_shot(ctx),
            )
            sections["non_diegetic_music"] = _music(
                spec, legacy_audio=legacy_audio, legacy_sound=legacy_sound, immersion_foley=immersion_foley_v29,
            )
            if antipitfall_v214:
                for key in list(sections):
                    sections[key] = strip_h3_markdown_formatting(sections[key])
            instruction = _align_instruction(mode, manifest, spec.duration_target_s)
            body = "\n".join(f"{name}: {sections[name]}" for name in BASE_SECTION_ORDER)
            prompt = f"{instruction}\n\n{body}" if instruction else body
            section_order = BASE_SECTION_ORDER
        else:
            sections["subject_definitions"] = _subject_definitions(ctx)
            sections["summary"] = _summary(ctx)
            sections["retention_analysis"] = _retention(ctx)
            sections["detailed_description"] = shots
            sections["overall_soundscape"] = _soundscape(
                spec, style, spoken_language, legacy_sound=legacy_sound, pre_anchor=pre_anchor,
                immersion_foley=immersion_foley_v29,
                empty_scene_env=ctx.native_multimodal_v224 and _shot_explicitly_empty(ctx),
                native_performance=ctx.native_dialogue is not None and not _shot_explicitly_empty(ctx),
            )
            sections["non_diegetic_music"] = _music(
                spec, legacy_audio=legacy_audio, legacy_sound=legacy_sound, immersion_foley=immersion_foley_v29,
            )
            if antipitfall_v214:
                for key in list(sections):
                    sections[key] = strip_h3_markdown_formatting(sections[key])
            prompt = "\n\n".join(f"{name}:\n{sections[name]}" for name in REF_SECTION_ORDER)
            section_order = REF_SECTION_ORDER

        if ctx.native_dialogue is not None:
            if read_h3_dialogue(prompt, strict=True) != ctx.native_dialogue:
                raise PromptCompilationError("H3_DIALOGUE_TAGS", "Dialogue differs from the frozen logical lines")
        elif not legacy_audio and re.findall(r"</?d\s*>", prompt, flags=re.I) != ["<d>", "</d>"] * len(spec.dialogue):
            raise PromptCompilationError("H3_DIALOGUE_TAGS", "Only structured dialogue may emit dialogue tags")

        defined = {item.label for item in manifest}
        if antipitfall_v214:
            for entries in _split_layout_region_subjects(ctx).values():
                for subj_label, _state_label, _region in entries:
                    defined.add(subj_label)
        # Every reference image is presented to the model as <Picture i> in
        # request order, so subject definitions may cite presentation slots
        # that have no standalone manifest label of their own.
        image_count = len(_image_positions(manifest))
        defined |= {f"<Picture {index}>" for index in range(1, image_count + 1)}
        unresolved = _used_labels(prompt) - defined
        if unresolved:
            raise PromptCompilationError(
                "H3_UNRESOLVED_LABEL",
                "The compiled prompt references labels that are not defined by this request",
                {"labels": sorted(unresolved)},
            )
        if ctx.fl2va_v222:
            dangling = sorted(set(re.findall(r"<(?:Subject|Audio|Video)\s+\d+>", prompt)))
            if dangling:
                raise PromptCompilationError(
                    "H3_FL2VA_FORBIDDEN_TAG",
                    "I2VA/FL2VA prompts must not contain <Subject>, <Audio>, or <Video> labels",
                    {"labels": dangling},
                )
        for name in section_order:
            if not sections.get(name):
                raise PromptCompilationError("H3_SECTION_MISSING", f"Official section {name} is empty")
        if spoken_language and any(
            _language_tag(line.text, "") != spoken_language for line in spec.dialogue
        ):
            ctx.warnings.append(
                "A dialogue line is written in another language than the project language; "
                "the line is tagged with the project language and the prompt asks for that voice."
            )

        prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        return CompiledPrompt(
            mode=mode,
            compiler_version=(
                compiler_version if compiler_version in (*KNOWN_COMPILER_VERSIONS, DIALOGUE_V226_COMPILER_VERSION)
                else COMPILER_VERSION
            ),
            rule_version=RULE_VERSION,
            skill_sha256=SKILL_SHA256,
            base_rule_sha256=BASE_RULE_SHA256,
            ref_rule_sha256=REF_RULE_SHA256,
            sections=sections,
            prompt=prompt,
            prompt_sha256=prompt_sha256,
            labels=dict(ctx.label_to_asset),
            warnings=ctx.warnings,
        )

    def compile_mv(
        self,
        *,
        director_prompt: str,
        references: list[dict[str, Any]],
        performance_mode: str = "singing",
        audio_lock_mode: str = "latent_mask",
        duration_s: float = 8.0,
        director_intent: str = "",
        continuity_mode: str = "independent",
        pre_roll_s: float = 0.0,
        song_language: str = "Chinese",
        performance_projection: dict[str, Any] | None = None,
        use_dance_motion_ref: bool = False,
        style_loras: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
        motion_loras: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    ) -> CompiledPrompt:
        """Compile an MV Ref2VA prompt under the single H3PromptCompiler authority.

        Strictly isolated from drama dialogue/silence contracts:
        - ``singing`` describes natural vocal performance synchronized with the
          locked input song track; never forces closed lips, never converts
          lyrics into ``<d>`` dialogue tags, never asks H3 to compose a new song.
        - ``dance`` / ``narrative`` / ``plate`` describe natural rhythm movement,
          dramatic performance, or pure environment visuals without forcing singing.
        - Preserves the user's natural director prompt verbatim while binding
          official ``<Picture i>`` / ``<Video k>`` reference slots deterministically.
        - When ``performance_projection`` supplies explicit adopted role staging,
          compiles under ``MV_COMPILER_VERSION_PERFORMANCE`` (1.4.0) with explicit
          per-character singing/listening/off-screen clauses mapped to request-local
          ``<Picture N>`` labels and physical render-window coordinates.
        """
        from shine.mv import (
            MV_COMPILER_VERSION,
            MV_COMPILER_VERSION_COMPOSITION,
            MV_COMPILER_VERSION_DANCE_REFERENCE,
            MV_COMPILER_VERSION_PERFORMANCE,
            MV_PERFORMANCE_MODES,
        )

        perf = str(performance_mode or "singing").strip().lower()
        if perf not in MV_PERFORMANCE_MODES:
            raise PromptCompilationError("MV_PERFORMANCE_MODE_INVALID", f"不支持的 MV 表演模式：{performance_mode}")
        if not references:
            raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "MV Ref2VA 需要至少一个视觉参考素材。")

        img_idx = 0
        vid_idx = 0
        subject_lines: list[str] = []
        defined_labels: set[str] = set()
        label_map: dict[str, str] = {}
        ref_identity_to_label: dict[str, str] = {}
        singer_label: str | None = None
        continuity_label: str | None = None
        has_composition_ref = False

        for item in references:
            family = str(item.get("family") or "image").strip().lower()
            role = str(item.get("role") or "subject").strip().lower()
            name = str(item.get("name") or item.get("role_label") or "").strip()
            asset_id = str(item.get("asset_id") or item.get("id") or "")
            lib_ver_id = str(item.get("library_version_id") or "")
            entity_id = str(item.get("entity_id") or "")
            if family == "image":
                img_idx += 1
                label = f"<Picture {img_idx}>"
                defined_labels.add(label)
                label_map[label] = asset_id or label
                if asset_id:
                    ref_identity_to_label[f"asset:{asset_id}"] = label
                    ref_identity_to_label[asset_id] = label
                if lib_ver_id:
                    ref_identity_to_label[f"library:{lib_ver_id}"] = label
                    ref_identity_to_label[lib_ver_id] = label
                if entity_id:
                    ref_identity_to_label[f"entity:{entity_id}"] = label
                if role in {"continuity", "continuity_derivative"}:
                    continuity_label = label
                    subject_lines.append(
                        f"{label} is the exact opening frame inherited from the previous MV segment; "
                        "continue seamlessly forward from this framing, lighting, posture, and wardrobe."
                    )
                elif role in {"scene", "location", "environment", "plate"}:
                    desc = name or "the music video setting"
                    subject_lines.append(
                        f"{label} defines the environment, architecture, and lighting mood for {desc}; it is an "
                        "environment reference only and is never shown as a frame of this segment."
                    )
                elif role == "composition":
                    has_composition_ref = True
                    desc = name or "the opening scene layout"
                    subject_lines.append(
                        f"{label} is a composition and staging reference for {desc}: use its camera framing, "
                        "subject placement, spatial relations, and light direction as composition guidance "
                        "while preserving performer facial identity, hairstyle, skin tone, and outfit from "
                        "their own character references; it is an ordinary picture reference, not a pixel-locked frame."
                    )
                elif role in {"outfit", "prop", "costume"}:
                    desc = name or "the featured outfit/prop"
                    subject_lines.append(f"{label} defines {desc}, preserved consistently on screen.")
                else:
                    if singer_label is None:
                        singer_label = label
                    desc = name or "the lead performer"
                    subject_lines.append(
                        f"{label} is {desc}; preserve facial identity, hairstyle, skin tone, and outfit consistently."
                    )
            elif family == "video":
                vid_idx += 1
                label = f"<Video {vid_idx}>"
                defined_labels.add(label)
                label_map[label] = asset_id or label
                if use_dance_motion_ref and role == "dance_motion":
                    subject_lines.append(
                        f"{label} is a silent choreography guide. Follow its weight shifts, "
                        "orientation, footfalls and movement order only. Preserve the depicted "
                        "performer, costume, set and camera established by the image references."
                    )
                    continue
                desc = name or "motion and staging reference"
                subject_lines.append(
                    f"{label} is the previous segment's clip, used only as a continuity reference for lighting, "
                    f"staging, and motion rhythm ({desc}); its frames are never reproduced and this segment "
                    "opens on its own described framing."
                )

        if img_idx == 0 and vid_idx == 0:
            raise PromptCompilationError("H3_MODE_REFERENCE_MISMATCH", "MV Ref2VA 需要至少一张参考图或一段参考视频。")

        user_prose = strip_h3_markdown_formatting(str(director_prompt or "").strip())
        intent_prose = strip_h3_markdown_formatting(str(director_intent or "").strip())
        if not user_prose:
            if perf == "singing":
                who = singer_label or "<Picture 1>"
                user_prose = (
                    f"{who} sings expressively to the camera in sync with the locked song track, "
                    "natural breath, subtle head and shoulder movement, expressive hand gestures, "
                    "smooth cinematic camera push-in."
                )
            elif perf == "dance":
                who = singer_label or "<Picture 1>"
                user_prose = (
                    f"{who} performs expressive dance choreography following the musical rhythm, "
                    "fluid body movement, dynamic cinematic tracking camera."
                )
            elif perf == "plate":
                user_prose = (
                    "Atmospheric empty-stage scenic shot matching the music mood, subtle light shift "
                    "and slow cinematic camera drift, no unreferenced performers."
                )
            else:
                who = singer_label or "<Picture 1>"
                user_prose = (
                    f"{who} delivers an evocative narrative music-video moment with natural expression "
                    "and smooth cinematic camera movement."
                )

        # Ensure primary subject reference is explicitly anchored if user omitted tags
        used_in_prose = _used_labels(user_prose)
        unresolved = used_in_prose - defined_labels
        if unresolved:
            raise PromptCompilationError(
                "H3_UNRESOLVED_LABEL",
                f"MV 提示词引用了未绑定的素材标签：{', '.join(sorted(unresolved))}",
                {"labels": sorted(unresolved)},
            )

        anchor_prefix = ""
        if not used_in_prose and singer_label and perf != "plate":
            anchor_prefix = f"Featuring {singer_label}: "
        elif not used_in_prose and defined_labels:
            anchor_prefix = f"Using {sorted(defined_labels)[0]}: "

        pre_s = round(max(0.0, float(pre_roll_s or 0.0)), 3)
        use_internal_cut = continuity_mode == "internal_cut" and pre_s > 0.0

        continuity_clause = ""
        if continuity_mode == "latent_hold":
            # The upstream's final moments arrive as kept latents, not as a picture to re-draw, so
            # no label names them: the clause only asks for the same seamless forward motion.
            continuity_clause = (
                "The opening continues directly from the previous MV segment's final moments, carried over "
                "intact; continue forward smoothly without resetting posture, holding that moment's exact "
                "composition, framing, lighting, and color grading; "
                "no new camera angle, no re-framing, and no pose reset at 00:00.000. "
            )

        # The segment's own shot description leads; the project-wide direction follows it, so the
        # model reads the first frame it has to produce before any global stage description.
        intent_clause = (
            f" Overall visual direction for the whole music video: {intent_prose}." if intent_prose else ""
        )
        # Deterministic first frame.  Without it the model sometimes opens on one of the bound
        # reference pictures (measured: a near-copy of the scene plate) and only then cuts to the
        # framing the segment actually describes.
        first_frame_clause = ""
        if perf != "plate":
            if continuity_mode == "latent_hold":
                # The opening is the previous segment's final moment carried over as kept latents,
                # so it is already pinned; only the reference-sheet look has to be ruled out.
                first_frame_clause = (
                    "The first frame at 00:00.000 is the previous segment's final moment carried over intact "
                    "and the shot continues forward from it; never show a reference picture, a character "
                    "sheet, its panels, a split screen, or a collage in any frame, and keep this segment one "
                    "continuous take with no cut inside it. "
                )
            else:
                first_frame_clause = (
                    "The first frame at 00:00.000 is already the framing described below with the performers in "
                    "frame; never open on a reference picture, an empty stage plate, an establishing wide shot, "
                    "a title, a split screen, or a collage, and keep this segment one continuous take with no cut "
                    "inside it. "
                )
        def _resolve_target_label(target: dict[str, Any] | None) -> str | None:
            if not isinstance(target, dict):
                return None
            for candidate_key in (
                f"library:{target.get('library_version_id')}" if target.get("library_version_id") else "",
                f"asset:{target.get('asset_id')}" if target.get("asset_id") else "",
                f"entity:{target.get('entity_id')}" if target.get("entity_id") else "",
                str(target.get("library_version_id") or ""),
                str(target.get("asset_id") or ""),
            ):
                if candidate_key and candidate_key in ref_identity_to_label:
                    return ref_identity_to_label[candidate_key]
            return None

        active_perf_contract = bool(
            isinstance(performance_projection, dict)
            and performance_projection.get("has_adopted_contract")
        )
        effective_compiler_version = (
            MV_COMPILER_VERSION_PERFORMANCE if active_perf_contract else MV_COMPILER_VERSION
        )

        def _mode_texts() -> tuple[str, str, str]:
            """The shot's own performance clause, soundscape and music line (the published 1.3.0 wording)."""
            if perf == "singing":
                return (
                    f"The performer sings naturally in {canonical_spoken_language(song_language)} "
                    "with mouth movement, phrasing, breath, and emotional cadence synchronized to the locked "
                    "input audio.",
                    "Synchronized vocal singing performance locked directly to the input music track; "
                    "natural lip movement matching the singing phrases and closed or relaxed lips "
                    "during instrumental pauses.",
                    (
                        "Locked input song soundtrack governs rhythm, phrasing, and vocal timing throughout the clip."
                        if audio_lock_mode in {"latent_mask", "add_guide"}
                        else "Music-driven performance rhythm matching the segment mood."
                    ),
                )
            if perf == "dance":
                return (
                    "Natural rhythmic dance movement aligned to the musical beat; "
                    "natural closed or relaxed expression without scripted dialogue.",
                    "Locked music rhythm driving natural choreography and body motion.",
                    (
                        "Locked input song soundtrack governs dance tempo and transitions."
                        if audio_lock_mode in {"latent_mask", "add_guide"}
                        else "Upbeat rhythmic music video performance."
                    ),
                )
            if perf == "plate":
                return (
                    "Pure atmospheric environment and lighting motion; no singing or dialogue.",
                    "Quiet atmospheric environment matching the musical mood.",
                    "N/A",
                )
            return (
                "Natural cinematic acting and expression aligned with the song emotion, "
                "without singing unless directed.",
                "Natural cinematic narrative performance aligned with the music atmosphere.",
                (
                    "Locked input song soundtrack guides emotional pacing."
                    if audio_lock_mode in {"latent_mask", "add_guide"}
                    else "N/A"
                ),
            )

        base_clause, base_soundscape, base_music_section = _mode_texts()
        perf_clause, soundscape, music_section = base_clause, base_soundscape, base_music_section

        if active_perf_contract and isinstance(performance_projection, dict):
            phrase_clauses: list[str] = []
            assigned_clauses: list[str] = []
            held_guard_s = float(performance_projection.get("held_preroll_end_s") or 0.0)
            if continuity_mode == "latent_hold" and held_guard_s > 0.0:
                phrase_clauses.append(
                    f"The held latent opening from 0.00s to {held_guard_s:.2f}s keeps the upstream performer "
                    "state intact with no singer switch inside the held region."
                )
            for phrase in performance_projection.get("phrases") or []:
                l_start = float(phrase.get("local_start_s", 0.0))
                l_end = float(phrase.get("local_end_s", duration_s))
                v_role = str(phrase.get("vocal_role") or "lead").strip().lower()
                on_screen_labels = [
                    lbl
                    for lbl in (_resolve_target_label(t) for t in (phrase.get("on_screen_singers") or []))
                    if lbl
                ]
                listener_labels = [
                    lbl
                    for lbl in (_resolve_target_label(t) for t in (phrase.get("listeners") or []))
                    if lbl and lbl not in on_screen_labels
                ]
                off_screen_count = int(phrase.get("off_screen_singer_count") or 0)
                time_tag = f"From {l_start:.2f}s to {l_end:.2f}s"
                if v_role == "instrumental":
                    pic_lbls = [lbl for lbl in defined_labels if lbl.startswith("<Picture")]
                    all_lbls = sorted(set(listener_labels or pic_lbls))
                    if all_lbls and perf != "plate":
                        phrase_clauses.append(
                            f"{time_tag}, instrumental passage with no vocals; "
                            f"{', '.join(all_lbls)} keep lips closed and do not sing."
                        )
                    else:
                        phrase_clauses.append(f"{time_tag}, instrumental passage with no singing.")
                elif on_screen_labels:
                    singers_str = " and ".join(on_screen_labels)
                    role_desc = (
                        "sing together in unison/harmony"
                        if (len(on_screen_labels) > 1 or v_role in {"harmony", "unison", "overlap"})
                        else ("deliver a brief vocal ad-lib" if v_role == "adlib" else "sings naturally")
                    )
                    part = (
                        f"{time_tag}, {singers_str} {role_desc} in {canonical_spoken_language(song_language)} "
                        "synchronized to the locked input audio"
                    )
                    if listener_labels:
                        part += (
                            f", while {', '.join(listener_labels)} listen silently "
                            "with closed lips and do not lip-sync"
                        )
                    if off_screen_count > 0:
                        part += " (an additional off-screen voice is present in the soundtrack)"
                    phrase_clauses.append(part + ".")
                    assigned_clauses.append(part + ".")
                elif off_screen_count > 0:
                    if listener_labels:
                        phrase_clauses.append(
                            f"{time_tag}, an off-screen vocalist sings on the soundtrack; "
                            f"{', '.join(listener_labels)} remain non-singing with closed lips."
                        )
                    else:
                        phrase_clauses.append(
                            f"{time_tag}, an off-screen vocalist sings on the soundtrack; "
                            "no on-screen performer lip-syncs."
                        )
            if perf == "singing":
                # The adopted roles are the whole performance of a singing shot, in time order.
                if phrase_clauses:
                    perf_clause = " ".join(phrase_clauses)
                    soundscape = (
                        "Synchronized vocal performance locked directly to the input music track with explicit "
                        "per-performer vocal roles; non-singing performers keep closed lips."
                    )
                    music_section = (
                        "Locked input song soundtrack governs rhythm, phrasing, and assigned vocal timing "
                        "throughout the clip."
                        if audio_lock_mode in {"latent_mask", "add_guide"}
                        else "Music-driven performance rhythm matching the segment mood."
                    )
                else:
                    active_perf_contract = False
                    effective_compiler_version = MV_COMPILER_VERSION
            elif assigned_clauses:
                # A narrative or dance shot keeps its own wording: only the intervals the plan
                # casts explicitly are lip-synced, and nothing turns the shot into a singing one.
                perf_clause = (
                    f"{base_clause} Inside this shot, {' '.join(assigned_clauses)} "
                    "Outside those intervals no on-screen performer lip-syncs, and every voice on the "
                    "soundtrack is off-screen."
                )
                soundscape = (
                    f"{base_soundscape} Only the explicitly cast performer lip-syncs, and only inside the "
                    "cast intervals."
                )
            else:
                active_perf_contract = False
                effective_compiler_version = MV_COMPILER_VERSION

        if use_internal_cut:
            hold_ref = (
                f"open directly on {continuity_label} (the preceding segment's final frame)"
                if continuity_label
                else "briefly hold the preceding segment's closing visual frame"
            )
            shot1_block = (
                f"[Shot 1] From 0.00s to {pre_s:.2f}s, {hold_ref}, holding its exact framing, lighting, "
                "color grading, and existing motion briefly with no new vocal phrasing or sudden movement."
            )
            cut_ts = _format_timestamp(pre_s)
            if perf == "plate":
                cut_intro = (
                    f"[Shot 2] At {cut_ts}, a clean hard cut to an empty atmospheric frame "
                    "with no characters visible."
                )
            else:
                cut_intro = f"[Shot 2] At {cut_ts}, a clean hard cut to a new camera angle and shot composition."
            cleaned_prose = re.sub(
                r"^\[Shot\s+1\]\s*(?:At\s+\d{2}:\d{2}\.\d{3}:?\s*)?",
                "",
                user_prose,
                flags=re.IGNORECASE,
            )
            detailed = (
                f"{shot1_block}\n"
                f"{cut_intro} {first_frame_clause}{anchor_prefix}{cleaned_prose} {perf_clause}{intent_clause}"
            ).strip()
        elif re.search(r"\[Shot\s+1\]", user_prose, flags=re.IGNORECASE):
            detailed = f"{continuity_clause}{first_frame_clause}{user_prose}\n{perf_clause}{intent_clause}".strip()
        else:
            detailed = (
                f"[Shot 1] At 00:00.000: {continuity_clause}{first_frame_clause}"
                f"{anchor_prefix}{user_prose} {perf_clause}{intent_clause}"
            ).strip()

        if style_loras or motion_loras:
            # Freeze triggers once in the visual section. Do not append to music or rewrite source prose.
            from shine.comfyops.loras import apply_motion_lora_triggers, apply_style_lora_triggers

            detailed = apply_motion_lora_triggers(apply_style_lora_triggers(detailed, style_loras), motion_loras)

        summary_text = (
            f"A {duration_s:.2f}s music video segment ({perf} mode, audio lock: {audio_lock_mode}) "
            f"using {', '.join(sorted(defined_labels))}."
        )
        retention_text = (
            "Preserve exact performer facial identity, hair, wardrobe, and environment continuity from all bound "
            "references throughout the entire segment."
        )

        sections = {
            "subject_definitions": "\n".join(subject_lines),
            "summary": summary_text,
            "retention_analysis": retention_text,
            "detailed_description": detailed,
            "overall_soundscape": soundscape,
            "non_diegetic_music": music_section,
        }
        prompt = "\n\n".join(f"{name}:\n{sections[name]}" for name in REF_SECTION_ORDER)
        prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        return CompiledPrompt(
            mode=GenerationMode.REF2VA,
            compiler_version=(
                MV_COMPILER_VERSION_COMPOSITION
                if has_composition_ref
                else (MV_COMPILER_VERSION_DANCE_REFERENCE if use_dance_motion_ref else effective_compiler_version)
            ),
            rule_version=RULE_VERSION,
            skill_sha256=SKILL_SHA256,
            base_rule_sha256=BASE_RULE_SHA256,
            ref_rule_sha256=REF_RULE_SHA256,
            sections=sections,
            prompt=prompt,
            prompt_sha256=prompt_sha256,
            labels=label_map,
            warnings=[],
        )
