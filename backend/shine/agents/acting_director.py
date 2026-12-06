"""Acting director pass (Plan 20261127, Phase 2 — Scheme B).

Elevates a continuity-approved ``SceneShotBoard`` (or a single ``ShotSpec``)
with anatomical micro-expression performance ramps, adaptive pre-speech pauses,
four-dimensional controlled vocal delivery cues, and cross-group emotional
carry-over across multi-shot dramatic exchanges.  Since compiler 2.9.0 each
window also carries how the wider set answers the action (``world_reaction``)
and the physical sound of that action (``sfx``); the pass is the one place
those two are written after the scene director, and the single Foley sanitizer
(``sanitize_foley_sfx_text``) cleans them on the way in.

Architectural guarantees (``AGENTS.md`` three principles):
* **One truth**: writes patches back into the same ``SceneShotBoard`` /
  ``ShotSpec`` (``timeline`` + ``dialogue[].delivery`` + safe pre-speech timing)
  and never creates a parallel acting ledger or second prompt copy.
* **One verdict**: reuses :mod:`shine.agents.continuity_engine`
  (``detect_bare_emotion_words`` and ``review_scene_board``); never adds a
  parallel blocking gate.
* **Non-blocking**: parses per shot with ``crew_salvage.normalize_vocal_delivery``,
  retries a broken or bare-emotion shot at most once individually, and falls
  back cleanly to the original ``scene_director`` shot with an
  ``ACTING_POLISH_FALLBACK`` warning if the retry still fails.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field, ValidationError, model_serializer

from shine.agents import continuity_engine as engine
from shine.agents.crew_salvage import normalize_vocal_delivery
from shine.foundation.h3_audio import sanitize_foley_sfx_text
from shine.materialprep.pacing import resolve_film_profile
from shine.schemas import APIModel, VocalDelivery

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_CHAR_TOKEN_RE = re.compile(r"\{\{C\d+\}\}")
_WIDE_SHOT_RE = re.compile(
    r"\b(?:ews|ws|ls|els|fs|wide|long|extreme[\s_-]*wide|extreme[\s_-]*long|establishing|full[\s_-]*shot)\b",
    flags=re.IGNORECASE,
)
_CLOSE_SHOT_RE = re.compile(
    r"\b(?:ecu|xcu|cu|mcu|close|close[\s_-]*up|medium[\s_-]*close|tight|choker|portrait)\b",
    flags=re.IGNORECASE,
)
_INTENSE_ENERGIES = frozenset({"turn_pause", "erupt", "aftermath"})
_BREAK_MOTIVATIONS = frozenset({"time_or_space_jump", "establishing_reset"})
_MIN_PRE_SPEECH_WINDOW_S = 0.25
_SAFETY_TAIL_S = 0.15
_SHOT_END_TAIL_S = 0.70


# ---------------------------------------------------------------------------
# Minimal incremental ActingPatch contracts (LLM never echoes dialogue text
# or structural camera/blocking/asset fields)
# ---------------------------------------------------------------------------


class ActingWindowPatch(APIModel):
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    action: str = Field(min_length=1, max_length=400)
    expression: str = Field(min_length=1, max_length=400)
    camera_beat: str = Field(default="", max_length=200)
    # 2.9.0: how the wider set answers this window, and the physical sound of its
    # action.  Optional: a window with nothing physical to see or hear leaves both
    # empty, and a shot the pass cannot polish keeps what the scene director wrote.
    world_reaction: str = Field(default="", max_length=300)
    sfx: str = Field(default="", max_length=300)
    #: Who performs this window's action: the shot's own ``{{Ck}}`` tokens.
    #: Tri-state: ``None`` = unset/historical, ``[]`` = explicitly no character
    #: performs (weather, crowd, empty room), non-empty = performers.
    subjects: list[str] | None = Field(default=None, max_length=6)

    @model_serializer(mode="wrap")
    def _omit_unset_subjects(self, handler):
        data = handler(self)
        if isinstance(data, dict) and self.subjects is None:
            data.pop("subjects", None)
        return data


class ActingDialoguePatch(APIModel):
    line_index: int = Field(ge=0)
    delivery: VocalDelivery


class ActingShotPatch(APIModel):
    shot_id: str = Field(min_length=1, max_length=80)
    windows: list[ActingWindowPatch] = Field(min_length=1, max_length=6)
    deliveries: list[ActingDialoguePatch] = Field(default_factory=list, max_length=30)
    exit_acting_state: str = Field(default="", max_length=200)


class ActingGroupPatch(APIModel):
    shots: list[ActingShotPatch] = Field(min_length=1, max_length=8)


class PerformanceShotPatch(ActingShotPatch):
    """Stage B-2 narrow patch: owns visual_description, cut_visual_description, timeline, and vocal delivery."""

    visual_description: str = Field(min_length=1, max_length=2000)
    cut_visual_description: str = Field(default="", max_length=800)


class PerformanceGroupPatch(APIModel):
    """Stage B-2 chunk patch (2-3 shots per group)."""

    shots: list[PerformanceShotPatch] = Field(min_length=1, max_length=6)


@dataclass
class PreSpeechPlan:
    """Server-owned deterministic pre-speech pause & timeline window plan."""

    target_pause_s: float
    applied_pause_s: float
    shift_s: float
    exempt_reason: str | None
    adjusted_dialogue: list[dict[str, Any]]
    window_slots: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 1. Zero-token deterministic performance segment grouper (2–4 shots/group)
# ---------------------------------------------------------------------------


def _beat_energy_lookup(scene: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(scene, dict):
        return {}
    out: dict[str, str] = {}
    for pos, beat in enumerate(scene.get("beats") or [], start=1):
        if isinstance(beat, dict):
            energy = str(beat.get("beat_energy") or "").strip().lower()
            if energy:
                out[f"B{pos}"] = energy
    return out


def shot_beat_energies(shot: dict[str, Any], scene: dict[str, Any] | None) -> list[str]:
    lookup = _beat_energy_lookup(scene)
    if not lookup:
        return []
    ids: list[str] = [str(bid) for bid in (shot.get("beat_ids") or [])]
    for cut in shot.get("internal_cuts") or []:
        if isinstance(cut, dict):
            ids.extend(str(bid) for bid in (cut.get("beat_ids") or []))
    return [lookup[bid] for bid in ids if bid in lookup]


def _shot_axis(shot: dict[str, Any]) -> str:
    blocking = shot.get("blocking")
    if isinstance(blocking, dict):
        return str(blocking.get("axis") or "").strip()
    return ""


def _split_long_run(
    run: list[int],
    shots: list[dict[str, Any]],
    scene: dict[str, Any] | None,
    *,
    max_group_size: int = 4,
) -> list[list[int]]:
    """Split a contiguous same-setup run > ``max_group_size`` into 2–4 shot groups.

    Prefers splitting at ``beat_energy`` step transitions (e.g. ``pressure ->
    turn_pause`` or ``erupt -> aftermath``) while avoiding orphan 1-shot tails.
    """
    n = len(run)
    if n <= max_group_size:
        return [list(run)]
    energies_per_pos = [shot_beat_energies(shots[idx], scene) for idx in run]
    primary = [vals[0] if vals else "" for vals in energies_per_pos]

    groups: list[list[int]] = []
    start = 0
    while start < n:
        remaining = n - start
        if remaining <= max_group_size:
            groups.append(run[start:])
            break
        # Legal split sizes keep every group in [2, max_group_size] and avoid a 1-shot tail.
        valid_sizes = [
            size
            for size in range(2, min(max_group_size, remaining) + 1)
            if (remaining - size) == 0 or (remaining - size) >= 2
        ]
        if not valid_sizes:
            valid_sizes = [min(max_group_size, remaining)]
        # Prefer a beat_energy step boundary (especially into turn_pause / erupt / aftermath).
        chosen: int | None = None
        best_score = -1
        for size in valid_sizes:
            next_pos = start + size
            if next_pos >= n:
                continue
            prev_e = primary[next_pos - 1]
            next_e = primary[next_pos]
            score = 0
            if prev_e and next_e and prev_e != next_e:
                score = 2 if next_e in _INTENSE_ENERGIES else 1
            if score > best_score:
                best_score = score
                chosen = size
        if best_score <= 0 or chosen is None:
            # Balanced default (e.g. 5 -> 3+2, 6 -> 3+3, 7 -> 4+3, 8 -> 4+4, 9 -> 3+3+3).
            if remaining == 5:
                chosen = 3
            elif remaining == 6:
                chosen = 3
            elif remaining == 9:
                chosen = 3
            else:
                chosen = max(valid_sizes)
        groups.append(run[start : start + chosen])
        start += chosen
    return groups


def group_performance_segments(
    shots: list[dict[str, Any]],
    scene: dict[str, Any] | None = None,
    *,
    max_group_size: int = 4,
) -> list[list[int]]:
    """Group a scene's shots into continuous 2–4 shot acting performance segments.

    Breaks on ``time_or_space_jump`` / ``establishing_reset``, ``location``
    changes, or ``blocking.axis`` changes; subdivides longer same-setup runs at
    ``beat_energy`` transitions so every group stays <= ``max_group_size``.
    A standalone single-shot scene returns ``[[0]]``.
    """
    if not shots:
        return []
    runs: list[list[int]] = []
    current: list[int] = [0]
    for idx in range(1, len(shots)):
        prev = shots[idx - 1]
        cur = shots[idx]
        motivation = str(cur.get("transition_motivation") or "").strip().lower()
        prev_loc = str(prev.get("location") or prev.get("location_id") or "").strip()
        cur_loc = str(cur.get("location") or cur.get("location_id") or "").strip()
        prev_axis = _shot_axis(prev)
        cur_axis = _shot_axis(cur)
        hard_break = (
            motivation in _BREAK_MOTIVATIONS
            or (bool(prev_loc) and bool(cur_loc) and prev_loc != cur_loc)
            or (bool(prev_axis) and bool(cur_axis) and prev_axis != cur_axis)
        )
        if hard_break:
            runs.append(current)
            current = [idx]
        else:
            current.append(idx)
    runs.append(current)

    groups: list[list[int]] = []
    for run in runs:
        groups.extend(_split_long_run(run, shots, scene, max_group_size=max_group_size))
    return groups


# ---------------------------------------------------------------------------
# 2. Zero-token pre-speech pause budget & safe dialogue time-shift calculator
# ---------------------------------------------------------------------------


def _first_cut_start(shot: dict[str, Any], duration_s: float) -> float:
    cuts = [
        float(c["start_s"])
        for c in (shot.get("internal_cuts") or [])
        if isinstance(c, dict) and c.get("start_s") is not None
    ]
    valid = sorted(t for t in cuts if 0.0 < t < duration_s)
    return valid[0] if valid else duration_s


def _build_window_slots(
    duration_s: float,
    sub_end: float,
    applied_pause_s: float,
    opening_lines: list[dict[str, Any]],
    existing_timeline: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Construct strictly non-overlapping ``[0.0, duration_s]`` slots for the LLM."""
    slots: list[dict[str, Any]] = []
    if opening_lines and applied_pause_s >= _MIN_PRE_SPEECH_WINDOW_S:
        pause_end = round(applied_pause_s, 3)
        slots.append({"start_s": 0.0, "end_s": pause_end, "role": "pre_speech"})
        last_line_end = max(float(line["end_s"]) for line in opening_lines)
        delivery_end = round(min(sub_end, max(pause_end + 0.5, last_line_end + 0.3)), 3)
        if sub_end - delivery_end >= 0.6:
            slots.append({"start_s": pause_end, "end_s": delivery_end, "role": "delivery"})
            slots.append({"start_s": delivery_end, "end_s": round(sub_end, 3), "role": "aftermath"})
        else:
            slots.append({"start_s": pause_end, "end_s": round(sub_end, 3), "role": "delivery"})
        if sub_end < duration_s - 0.05:
            slots.append({"start_s": round(sub_end, 3), "end_s": round(duration_s, 3), "role": "post_cut"})
        return slots

    # Preserve existing valid timeline boundaries when no pre-speech ramp is inserted.
    cleaned: list[dict[str, Any]] = []
    prev_end = 0.0
    for idx, win in enumerate(existing_timeline or []):
        if not isinstance(win, dict):
            continue
        s = round(max(prev_end, float(win.get("start_s") or 0.0)), 3)
        e = round(min(duration_s, float(win.get("end_s") or 0.0)), 3)
        if e > s + 0.05:
            role = "delivery" if opening_lines and idx == 0 else "action"
            slot = {"start_s": s, "end_s": e, "role": role}
            # 2.9.0: a window that keeps its boundaries keeps the world reaction and
            # the sound the scene director already wrote for it, so the acting pass
            # refines them instead of dropping them when it rebuilds the timeline.
            for key in ("world_reaction", "sfx"):
                if str(win.get(key) or "").strip():
                    slot[key] = str(win[key]).strip()[:300]
            cleaned.append(slot)
            prev_end = e
    if cleaned:
        return cleaned[:6]

    # Fallback: clean 2-window split.
    if sub_end < duration_s - 0.05:
        return [
            {"start_s": 0.0, "end_s": round(sub_end, 3), "role": "action"},
            {"start_s": round(sub_end, 3), "end_s": round(duration_s, 3), "role": "post_cut"},
        ]
    mid = round(duration_s * 0.45, 3)
    return [
        {"start_s": 0.0, "end_s": mid, "role": "action"},
        {"start_s": mid, "end_s": round(duration_s, 3), "role": "aftermath"},
    ]


def compute_pre_speech_budget(
    shot: dict[str, Any],
    beat_energies: list[str] | None = None,
    *,
    film_profile: str | None = None,
) -> PreSpeechPlan:
    """Deterministically compute adaptive pre-speech pause and safe dialogue shift.

    Never lets the LLM perform timecode arithmetic and never produces a shift
    that violates ``sub_shot.end_s - 0.15`` or collides with ``internal_cuts``.
    The film profile only scales how much silence the shot aims for; every
    safety boundary below stays the same for every profile.
    """
    profile = resolve_film_profile(film_profile)
    duration_s = float(shot.get("duration_s") or shot.get("duration_target_s") or 6.0)
    sub_end = _first_cut_start(shot, duration_s)
    raw_dialogue = [dict(line) for line in (shot.get("dialogue") or []) if isinstance(line, dict)]
    existing_timeline = [dict(w) for w in (shot.get("timeline") or []) if isinstance(w, dict)]
    energies = {str(e).strip().lower() for e in (beat_energies or []) if str(e).strip()}

    if not raw_dialogue:
        slots = _build_window_slots(duration_s, sub_end, 0.0, [], existing_timeline)
        return PreSpeechPlan(0.0, 0.0, 0.0, "silent_shot", [], slots)

    motivation = str(shot.get("transition_motivation") or "").strip().lower()
    camera = shot.get("camera") or {}
    shot_size_text = " ".join(
        str(camera.get(k) or "") for k in ("shot_size", "composition")
    ).strip()

    opening_indices = [
        idx for idx, line in enumerate(raw_dialogue) if float(line.get("start_s") or 0.0) < sub_end - 1e-6
    ]
    if not opening_indices:
        slots = _build_window_slots(duration_s, sub_end, 0.0, [], existing_timeline)
        return PreSpeechPlan(0.0, 0.0, 0.0, "post_cut_only_dialogue", raw_dialogue, slots)

    if motivation == "continuous_action":
        slots = _build_window_slots(
            duration_s, sub_end, 0.0, [raw_dialogue[i] for i in opening_indices], existing_timeline
        )
        return PreSpeechPlan(0.0, 0.0, 0.0, "continuous_action", raw_dialogue, slots)

    if _WIDE_SHOT_RE.search(shot_size_text) and not _CLOSE_SHOT_RE.search(shot_size_text):
        slots = _build_window_slots(
            duration_s, sub_end, 0.0, [raw_dialogue[i] for i in opening_indices], existing_timeline
        )
        return PreSpeechPlan(0.0, 0.0, 0.0, "wide_shot", raw_dialogue, slots)

    is_close_or_intense = bool(_CLOSE_SHOT_RE.search(shot_size_text) or (energies & _INTENSE_ENERGIES))
    target_pause_s = round((1.0 if is_close_or_intense else 0.4) * profile.acting_pause_multiplier, 3)

    opening_lines = [raw_dialogue[i] for i in opening_indices]
    first_start = min(float(line["start_s"]) for line in opening_lines)
    last_end = max(float(line["end_s"]) for line in opening_lines)

    if first_start >= target_pause_s - 1e-6:
        applied_pause_s = round(first_start, 3)
        slots = _build_window_slots(duration_s, sub_end, applied_pause_s, opening_lines, existing_timeline)
        return PreSpeechPlan(target_pause_s, applied_pause_s, 0.0, None, raw_dialogue, slots)

    needed = target_pause_s - first_start
    tail_guard = _SHOT_END_TAIL_S if sub_end >= duration_s - 1e-6 else _SAFETY_TAIL_S
    available_headroom = max(0.0, (sub_end - tail_guard) - last_end)
    shift_s = round(min(needed, available_headroom), 3)

    adjusted = [dict(line) for line in raw_dialogue]
    if shift_s > 0.01:
        for idx in opening_indices:
            adjusted[idx]["start_s"] = round(float(adjusted[idx]["start_s"]) + shift_s, 3)
            adjusted[idx]["end_s"] = round(float(adjusted[idx]["end_s"]) + shift_s, 3)
    else:
        shift_s = 0.0

    adjusted_opening = [adjusted[i] for i in opening_indices]
    applied_pause_s = round(min(float(line["start_s"]) for line in adjusted_opening), 3)
    exempt_reason = "no_headroom" if applied_pause_s < _MIN_PRE_SPEECH_WINDOW_S else None
    slots = _build_window_slots(duration_s, sub_end, applied_pause_s, adjusted_opening, existing_timeline)
    return PreSpeechPlan(
        target_pause_s=target_pause_s,
        applied_pause_s=applied_pause_s if exempt_reason is None else 0.0,
        shift_s=shift_s,
        exempt_reason=exempt_reason,
        adjusted_dialogue=adjusted,
        window_slots=slots,
    )


# ---------------------------------------------------------------------------
# 3. Acting Director prompt & compact payload builder
# ---------------------------------------------------------------------------

_POSITIVE_PERFORMANCE_DIRECTION = (
    "POSITIVE, TIMED PHYSICAL PERFORMANCE: Write only visible physical actions and present facial states. "
    "At the start of an emotional rise, ground window_slots[0] in a calm physical baseline: "
    "initially dry-eyed, smooth brow, relaxed jaw, steady breath. Build one physical step per later window, "
    "from a slight eyelid or brow movement to stronger jaw, breath or tear changes where the arc calls for them. "
    "Describe only the physical state and action happening in the current time window. Anchor each facial "
    "change during speech to the exact start_s and end_s of its specific indexed line: brow, eyelids, nostrils, "
    "chin or throat move as that line is spoken. At a silent turn_pause beat or in the gap between lines, "
    "write 'pauses with lips pressed closed' at the pause time within the supplied window. Follow the final "
    "syllable with a closed-mouth breath, a swallow or a steady gaze. Use positive, filmable phrasing such as "
    "'lips stay firmly closed' and 'holds gaze steady'."
)


def acting_director_system_prompt() -> str:
    """Compact system prompt for anatomical facial acting + 4D vocal delivery."""
    return (
        "You are Shine's acting director for MiniMax-H3 Ref2VA film production. "
        "You receive a continuous 2-4 shot performance group with server-computed window_slots and "
        "indexed dialogue_lines. Return only a compact ActingGroupPatch JSON object. "
        "Reference spoken lines by line_index and leave all source fields as supplied.\n"
        "HARD RULES:\n"
        "1. ANATOMICAL FACIAL DISSECTION ONLY: Express emotion through concrete observable facial anatomy "
        "and breath progression across: upper face (inner/outer brows, forehead "
        "furrow), eyes (upper/lower eyelids, pupil/gaze shift, blink/unbroken stare), mid-face (nostrils, "
        "cheekbones), lower face (lip line, mouth corners, jaw clench, chin, throat swallow, inhale/exhale).\n"
        f"2. {_POSITIVE_PERFORMANCE_DIRECTION}\n"
        "3. CONTROLLED 4D VOCAL DELIVERY: For every line in dialogue_lines, emit an entry in deliveries "
        "keyed ONLY by line_index with controlled English values:\n"
        "   - volume: whispered | hushed | soft | conversational | raised | shouting\n"
        "   - pace: halting | slow | measured | brisk | rushed\n"
        "   - voice_quality: breathy | hoarse | trembling | crisp | strained | warm | flat\n"
        "   - pitch: low_flat | steady | rising | falling | cracking\n"
        "   Vary vocal delivery across beats to match emotional shifts.\n"
        "4. CROSS-GROUP EMOTIONAL CARRY-OVER: Honour previous_group_carry_over_state at the opening of "
        "shot 1 of this group, build a coherent emotional arc across all shots in this group, and record "
        "the ending facial tension + vocal register in exit_acting_state (<=180 chars) on each shot.\n"
        "5. STRICT LANGUAGE & CAST SAFETY: Every action, expression and exit_acting_state MUST be pure "
        "English. Refer to characters only by the exact {{Ck}} tokens in that shot's allowed_tokens.\n"
        "6. EXACT WINDOW COUNT: Emit one window entry per server window_slot in exact order, copying "
        "start_s and end_s verbatim. Keep each action/expression crisp (15-45 words). In every window that "
        "performs, subjects lists the exact {{Ck}} tokens that perform its action (a window that stages nobody "
        "lists none), and the action names nobody else.\n"
        "7. SINGLE-EXECUTION ACTION & SPATIAL CONTINUITY: Perform each discrete gesture once in one window "
        "and advance forward in later windows (reaction, stillness, gaze hold). Preserve each character's side "
        "of fixed set landmarks and reveal a concealed prop through a visible reach and draw.\n"
        "8. OPTIONAL CAMERA-BEAT SYNC: When a shot has a dynamic camera_move, you may set "
        "an optional pure-English camera_beat (<=180 chars) on each window to synchronize camera acceleration, "
        "push/track/pan, settle/hold, or pull-back with pre_speech / delivery / aftermath windows (e.g. slow "
        "push-in through pre_speech -> settle and hold steady on eyes during delivery -> gentle breathing hold "
        "or slow pull-back on aftermath). Leave camera_beat empty on static shots.\n"
        "9. PHYSICAL STATE & CLEAN SPEECH COMPLETION: Preserve entry_state/exit_state weapon orientation "
        "(blade-up vs planted blade-down), mount/foot posture, or background armies/crowd presence; preserve every "
        "discrete prop-state transition between entry_state and exit_state (such as pulling a planted blade out of "
        "the earth or picking up a placed object); when a shot "
        "has dialogue, finish speaking cleanly before the final aftermath window with lips closed in the closing "
        "breath before the cut.\n"
        "10. WORLD REACTION & ACTION FOLEY (compiler 2.9.0): For every window whose action, weather, animals or a "
        "background ensemble can be seen or heard, write world_reaction (<= 14 words, pure English, only "
        "allowed_tokens) and sfx (<= 12 words, pure English). world_reaction is how the wider set answers this "
        "window's action in the same seconds: formations locking shields or surging, horses stamping, rearing or "
        "galloping, banners snapping, dust and smoke rolling, firelight flares. sfx is the physical sound of this "
        "window's own action and setting: impacts, steel, leather, hooves, wind, drums, rain, physical breath. "
        "Anchor each sound to the action of its own window. Leave both fields empty in still, quiet windows "
        "and keep each cue short.\n"
        "11. CAMERA-ADAPTIVE PERFORMANCE DENSITY (compiler 2.10.0): Honor each shot's camera_setup, focus_subject, "
        "gaze_targets, and scene_stage orientation:\n"
        "   - For single_focus / reverse_focus / ots_focus (tight focal shots): use the available pre-speech "
        "window for fine anatomy (brows, eyelids, nostrils, jaw, swallow), then expressive 4D vocal delivery. "
        "Keep eyes on gaze_targets, including off-frame story counterparts.\n"
        "   - For flank_axis_two_shot / dynamic_orbit / establishing_wide (two-person flank clash, orbit, or wide): "
        "preserve the performers' profiles and face-to-face orientation. Focus on side-profile jaw clench, "
        "neck/shoulder strain, eyelines locked "
        "onto gaze_targets, sweeping orbit/track camera_beat across both leads, plus synced world_reaction and sfx. "
        "Face-to-face and a shared depth plane hold only where the scene_stage says the sides are in contact: when "
        "scene_stage.formations[] states a far or very_far gap with contact unengaged or closing, the performers "
        "face a small distant mass across open ground, with the far side kept at its stated distance in every "
        "window until a beat moves it."
    )


def _subshot_visible_names(shot: dict[str, Any], token_map: dict[str, str]) -> list[set[str]]:
    """Visible character names per sub-shot (never expanded by off-screen speakers)."""
    blocking = shot.get("blocking")
    has_blocking = isinstance(blocking, dict) and blocking.get("placements") is not None
    if has_blocking:
        placed = {
            engine._declared_name(pl.get("character"), token_map) or str(pl.get("character") or "").strip()
            for pl in (blocking.get("placements") or [])
            if isinstance(pl, dict) and str(pl.get("character") or "").strip()
        } - {""}
    elif shot.get("framed_characters") is not None:
        placed = {
            engine._declared_name(name, token_map) or str(name or "").strip()
            for name in (shot.get("framed_characters") or [])
            if str(name or "").strip()
        } - {""}
    else:
        # Pure legacy ShotSpec without blocking/framed_characters falls back to characters.
        placed = {
            engine._declared_name(c, token_map) or str(c or "").strip()
            for c in (shot.get("characters") or [])
            if str(c or "").strip()
        } - {""}
    scopes: list[set[str]] = [placed]
    for cut in shot.get("internal_cuts") or []:
        if not isinstance(cut, dict):
            continue
        raw_chars = cut.get("characters")
        if raw_chars is None:
            # Legacy cut without characters inherits opening visible scope.
            scopes.append(set(placed))
        else:
            scopes.append({
                engine._declared_name(name, token_map) or str(name or "").strip()
                for name in raw_chars
                if str(name or "").strip()
            } - {""})
    return scopes


def _allowed_tokens_for_shot(shot: dict[str, Any], token_map: dict[str, str]) -> dict[str, str]:
    """The tokens this shot's visual prose may name: ONLY visible characters across its pictures.

    Off-screen dialogue speakers belong to sound only and are NEVER added here.
    A performer who appears only after an internal cut is among the shot's union
    so the later picture may name them; each picture is validated against its own
    sub-shot scope.
    """
    if not token_map:
        return {}
    visible: set[str] = set()
    for scope in _subshot_visible_names(shot, token_map):
        visible |= scope
    return {tok: name for tok, name in token_map.items() if name in visible}


def _compact_scene_stage(scene_stage: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(scene_stage, dict) or not scene_stage:
        return None
    summary: dict[str, Any] = {}
    if str(scene_stage.get("layout_summary") or "").strip():
        summary["layout_summary"] = str(scene_stage["layout_summary"]).strip()[:240]
    actors = []
    for a in (scene_stage.get("actors") or []):
        if not isinstance(a, dict) or not str(a.get("character") or "").strip():
            continue
        faces_target = str(a.get("faces_target") or "").strip()
        actors.append({
            "character": str(a.get("character") or "").strip(),
            "world_zone": str(a.get("world_zone") or "").strip(),
            **({"faces_target": faces_target} if faces_target else {}),
            **({"region_id": str(a["region_id"])} if a.get("region_id") else {}),
            **({"formation_id": str(a["formation_id"])} if a.get("formation_id") else {}),
        })
    if actors:
        summary["actors"] = actors
    if str(scene_stage.get("extras_ecology") or "").strip():
        summary["extras_ecology"] = str(scene_stage["extras_ecology"]).strip()[:240]
    # The stated world (scale, regions, formations and their gaps) is one fact of
    # the stage: the acting pass reads the same distances every other role does.
    if str(scene_stage.get("scale") or "").strip():
        summary["scale"] = str(scene_stage["scale"]).strip()[:240]
    for key in ("regions", "formations", "landmarks"):
        value = scene_stage.get(key)
        if isinstance(value, list) and value:
            summary[key] = copy.deepcopy(value)[:8]
    return summary or None


def build_acting_group_payload(
    group_shots: list[tuple[dict[str, Any], PreSpeechPlan, list[str]]],
    *,
    token_map: dict[str, str],
    carry_over_state: str = "",
    retry_feedback: str = "",
    scene_stage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for shot, plan, energies in group_shots:
        camera = shot.get("camera") or {}
        allowed = _allowed_tokens_for_shot(shot, token_map)
        placements = [
            pl for pl in ((shot.get("blocking") or {}).get("placements") or [])
            if isinstance(pl, dict) and str(pl.get("character") or "").strip()
        ]
        gaze_targets = {
            str(pl["character"]).strip(): str(pl.get("gaze_target") or "").strip()
            for pl in placements
            if str(pl.get("gaze_target") or "").strip()
        }
        prop_states = {
            str(pl["character"]).strip(): str(pl.get("prop_state") or "").strip()
            for pl in placements
            if str(pl.get("prop_state") or "").strip()
        }
        rows.append({
            "shot_id": str(shot.get("id") or "S1"),
            "duration_s": float(shot.get("duration_s") or shot.get("duration_target_s") or 6.0),
            "shot_size": str(camera.get("shot_size") or ""),
            "camera_setup": str(camera.get("camera_setup") or ""),
            "focus_subject": str(camera.get("focus_subject") or ""),
            "camera_move": str(camera.get("move") or "static"),
            "camera_movement": str(camera.get("movement") or "")[:160],
            "gaze_targets": gaze_targets,
            **({"prop_states": prop_states} if prop_states else {}),
            "visual_summary": str(shot.get("visual_description") or shot.get("story_beat") or "")[:300],
            "entry_state": str(shot.get("entry_state") or "")[:200],
            "exit_state": str(shot.get("exit_state") or "")[:200],
            # 2.9.0: what there is to hear and what fills the frame behind the
            # performers, so world_reaction and sfx are written from the shot's
            # own set rather than invented.
            "ambience": str(shot.get("ambience") or "")[:200],
            "set_depth": str((shot.get("environment") or {}).get("depth") or "")[:200],
            "micro_motion": str((shot.get("environment") or {}).get("micro_motion") or "")[:160],
            "beat_energies": list(energies),
            "allowed_tokens": allowed,
            "window_slots": list(plan.window_slots),
            "dialogue_lines": [
                {
                    "line_index": idx,
                    "speaker_id": str(line.get("speaker_id") or ""),
                    "start_s": float(line.get("start_s") or 0.0),
                    "end_s": float(line.get("end_s") or 0.0),
                    "text": str(line.get("text") or ""),
                }
                for idx, line in enumerate(plan.adjusted_dialogue)
            ],
        })
    compact_stage = _compact_scene_stage(scene_stage)
    payload: dict[str, Any] = {
        **({"scene_stage": compact_stage} if compact_stage is not None else {}),
        "previous_group_carry_over_state": carry_over_state,
        "shots": rows,
    }
    if retry_feedback:
        payload["retry_feedback"] = retry_feedback
    return payload


# ---------------------------------------------------------------------------
# 4. Tolerant per-shot JSON salvage, validation, and safe merging
# ---------------------------------------------------------------------------


def _extract_json_payload(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        snippet = re.sub(r",\s*([}\]])", r"\1", text[start : end + 1])
        try:
            parsed = json.loads(snippet)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _subject_names(raw: Any) -> list[str]:
    """A window's performers as the model wrote them: a list, or one string its items were joined into."""
    if isinstance(raw, str):
        raw = re.split(r"[,，、;；]|\s+and\s+", raw)
    if not isinstance(raw, list):
        return []
    return [name for name in (str(entry or "").strip() for entry in raw) if name][:6]


def _salvage_one_shot_patch(raw_item: Any, *, idx: int) -> tuple[ActingShotPatch | None, str | None, list[str]]:
    notes: list[str] = []
    if not isinstance(raw_item, dict):
        return None, "shot_patch_not_object", notes
    shot_id = str(raw_item.get("shot_id") or raw_item.get("id") or "").strip()
    if not shot_id:
        return None, "missing_shot_id", notes

    raw_windows = raw_item.get("windows") or raw_item.get("timeline") or []
    if not isinstance(raw_windows, list) or not raw_windows:
        return None, "missing_windows", notes

    clean_windows: list[dict[str, Any]] = []
    for w_idx, w in enumerate(raw_windows[:6]):
        if not isinstance(w, dict):
            notes.append(f"{shot_id}.windows[{w_idx}]:non_object_dropped")
            continue
        try:
            s = float(w.get("start_s", w.get("start", 0.0)))
            e = float(w.get("end_s", w.get("end", 0.0)))
        except (TypeError, ValueError):
            notes.append(f"{shot_id}.windows[{w_idx}]:invalid_timecode")
            continue
        action = str(w.get("action") or "").strip()[:400]
        expression = str(w.get("expression") or "").strip()[:400]
        camera_beat = str(w.get("camera_beat") or "").strip()[:200]
        if not action or not expression or e <= s:
            notes.append(f"{shot_id}.windows[{w_idx}]:incomplete_window_dropped")
            continue
        clean_window: dict[str, Any] = {
            "start_s": s,
            "end_s": e,
            "action": action,
            "expression": expression,
            **({"camera_beat": camera_beat} if camera_beat else {}),
        }
        # 2.9.0: optional per-window world reaction and sound; absent means absent.
        for key in ("world_reaction", "sfx"):
            optional = str(w.get(key) or "").strip()[:300]
            if optional:
                clean_window[key] = optional
        # Who performs the window, preserving tri-state:
        # - key absent or None -> omit (subjects=None, legacy/unset)
        # - explicit [] -> preserve [] (empty window, no performer)
        # - non-empty -> normalized list of names/tokens
        if "subjects" in w and w.get("subjects") is not None:
            clean_window["subjects"] = _subject_names(w.get("subjects"))
        clean_windows.append(clean_window)

    if not clean_windows:
        return None, "no_valid_windows", notes

    clean_deliveries: list[dict[str, Any]] = []
    raw_deliveries = raw_item.get("deliveries") or []
    if isinstance(raw_deliveries, list):
        for d_idx, d in enumerate(raw_deliveries):
            if not isinstance(d, dict):
                notes.append(f"{shot_id}.deliveries[{d_idx}]:non_object_dropped")
                continue
            raw_li = d.get("line_index", d.get("index"))
            try:
                li = int(raw_li)
            except (TypeError, ValueError):
                notes.append(f"{shot_id}.deliveries[{d_idx}]:invalid_line_index")
                continue
            if li < 0:
                continue
            raw_del = d.get("delivery") if "delivery" in d else {
                k: v for k, v in d.items() if k not in {"line_index", "index"}
            }
            norm_del, d_notes = normalize_vocal_delivery(raw_del, path=f"{shot_id}.deliveries[{d_idx}]")
            notes.extend(d_notes)
            if norm_del:
                clean_deliveries.append({"line_index": li, "delivery": norm_del})

    exit_state = str(raw_item.get("exit_acting_state") or "").strip()[:200]
    try:
        patch = ActingShotPatch.model_validate({
            "shot_id": shot_id,
            "windows": clean_windows,
            "deliveries": clean_deliveries,
            "exit_acting_state": exit_state,
        })
        return patch, None, notes
    except ValidationError as exc:
        return None, f"schema_invalid:{exc.error_count()}", notes


def parse_acting_group_patch(
    raw: Any,
    expected_shot_ids: list[str],
) -> tuple[dict[str, ActingShotPatch], dict[str, str], list[str]]:
    """Parse an ``ActingGroupPatch`` per shot so one bad shot never ruins its group."""
    notes: list[str] = []
    payload = _extract_json_payload(raw)
    if payload is None:
        return {}, {sid: "invalid_json" for sid in expected_shot_ids}, ["group:invalid_json"]

    raw_shots = payload.get("shots")
    if not isinstance(raw_shots, list):
        if "shot_id" in payload and "windows" in payload:
            raw_shots = [payload]
        else:
            return {}, {sid: "missing_shots_list" for sid in expected_shot_ids}, ["group:missing_shots_list"]

    valid: dict[str, ActingShotPatch] = {}
    errors: dict[str, str] = {}
    expected_set = set(expected_shot_ids)
    for idx, item in enumerate(raw_shots):
        patch, err, item_notes = _salvage_one_shot_patch(item, idx=idx)
        notes.extend(item_notes)
        if patch is not None and patch.shot_id in expected_set:
            valid[patch.shot_id] = patch
        elif isinstance(item, dict):
            sid = str(item.get("shot_id") or item.get("id") or "").strip()
            if sid in expected_set and err:
                errors[sid] = err
    for sid in expected_shot_ids:
        if sid not in valid and sid not in errors:
            errors[sid] = "missing_in_response"
    return valid, errors, notes


def validate_shot_patch(
    patch: ActingShotPatch,
    shot: dict[str, Any],
    *,
    token_map: dict[str, str],
) -> str | None:
    """Validate language, cast token safety, and bare abstract emotion words."""
    allowed_tokens = set(_allowed_tokens_for_shot(shot, token_map))
    for w_idx, win in enumerate(patch.windows):
        for field_name, text in (("action", win.action), ("expression", win.expression)):
            if _CJK_RE.search(text):
                return f"cjk_in_{field_name}_window_{w_idx}"
            if token_map:
                used = set(_CHAR_TOKEN_RE.findall(text))
                disallowed = sorted(used - allowed_tokens)
                if disallowed:
                    return f"off_cast_token:{','.join(disallowed)}"
        bare = engine.detect_bare_emotion_words(win.expression)
        if bare:
            return f"bare_emotion_words:{','.join(bare)}"
    if patch.exit_acting_state and _CJK_RE.search(patch.exit_acting_state):
        return "cjk_in_exit_acting_state"
    return None


def _derive_carry_over(patch: ActingShotPatch) -> str:
    if patch.exit_acting_state.strip():
        return patch.exit_acting_state.strip()[:200]
    parts: list[str] = []
    if patch.windows:
        parts.append(patch.windows[-1].expression[:120])
    if patch.deliveries:
        last_d = patch.deliveries[-1].delivery.model_dump(mode="json")
        if last_d:
            parts.append("vocal=" + "-".join(str(v) for v in last_d.values()))
    return "; ".join(parts)[:200]


def _valid_camera_beat(
    text: str,
    *,
    allowed_tokens: set[str],
    has_token_map: bool,
) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    if _CJK_RE.search(cleaned):
        return False
    if has_token_map:
        used = set(_CHAR_TOKEN_RE.findall(cleaned))
        if used - allowed_tokens:
            return False
    return True


def _usable_window_text(
    *candidates: str, allowed_tokens: set[str], has_token_map: bool
) -> str:
    """The first usable version of a window's world reaction or sound, cleaned.

    Usable is pure English, names only cast tokens the shot may show, and still
    says something once vocal cues are removed.  An unusable patch value falls
    back to what the scene director wrote for the same window; when neither is
    usable the window simply carries none, and the shot is still polished.
    """
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text or _CJK_RE.search(text):
            continue
        if has_token_map and set(_CHAR_TOKEN_RE.findall(text)) - allowed_tokens:
            continue
        cleaned = sanitize_foley_sfx_text(text)[:300]
        if cleaned:
            return cleaned
    return ""


def _window_for_slot(
    windows: list[ActingWindowPatch], slots: list[dict[str, Any]], idx: int,
) -> ActingWindowPatch:
    """The patch window that plays in server slot ``idx``.

    One window per slot is the contract, and then each slot takes its own.  A
    patch that wrote another number of windows is still read by time: a slot
    takes the window that covers most of it.  Otherwise the window after an
    internal cut would be copied into every slot the count left unfilled —
    including the ones before the cut — and a picture would perform somebody
    it does not show.
    """
    if len(windows) == len(slots):
        return windows[idx]
    start, end = float(slots[idx]["start_s"]), float(slots[idx]["end_s"])

    def overlap(window: ActingWindowPatch) -> float:
        return max(0.0, min(end, float(window.end_s)) - max(start, float(window.start_s)))

    covers = [overlap(window) for window in windows]
    best = max(range(len(windows)), key=lambda i: (covers[i], -i))
    if covers[best] <= 0:
        # Nothing the patch wrote plays anywhere near this slot: the old reading.
        return windows[idx] if idx < len(windows) else windows[-1]
    return windows[best]


def apply_shot_patch(
    shot: dict[str, Any],
    patch: ActingShotPatch,
    plan: PreSpeechPlan,
    *,
    token_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Merge a validated ``ActingShotPatch`` + server ``PreSpeechPlan`` onto one shot."""
    updated = copy.deepcopy(shot)
    existing_timeline = [w for w in (shot.get("timeline") or []) if isinstance(w, dict)]
    default_camera = str((shot.get("camera") or {}).get("movement") or "The camera holds still.").strip()
    allowed_tokens = set(_allowed_tokens_for_shot(shot, token_map or {}))
    has_token_map = bool(token_map)

    # Bind windows strictly to the server-computed window_slots so LLM timecode drift
    # can never violate ShotSpec's non-overlapping timeline validator.
    merged_timeline: list[dict[str, Any]] = []
    slots = plan.window_slots
    for idx, slot in enumerate(slots):
        patch_win = _window_for_slot(list(patch.windows), slots, idx)
        fallback_cam = (
            str(existing_timeline[idx].get("camera") or "").strip()
            if idx < len(existing_timeline)
            else default_camera
        ) or default_camera
        candidate_cam = str(patch_win.camera_beat or "").strip()
        cam_text = (
            candidate_cam
            if _valid_camera_beat(candidate_cam, allowed_tokens=allowed_tokens, has_token_map=has_token_map)
            else fallback_cam
        )
        merged_window: dict[str, Any] = {
            "start_s": float(slot["start_s"]),
            "end_s": float(slot["end_s"]),
            "action": patch_win.action.strip(),
            "expression": patch_win.expression.strip(),
            "camera": cam_text,
        }
        # Who performs the window, preserving tri-state:
        # None = unset (omit); [] = explicitly no character performs (keep []);
        # non-empty = resolved canonical names.
        if patch_win.subjects is not None:
            merged_window["subjects"] = [
                name for name in (
                    str((token_map or {}).get(entry, entry)).strip() for entry in patch_win.subjects
                ) if name
            ]
        # 2.9.0: the patch's own world reaction and sound win when they are usable;
        # otherwise the window keeps what the scene director wrote for it.
        for key, written in (("world_reaction", patch_win.world_reaction), ("sfx", patch_win.sfx)):
            text = _usable_window_text(
                written, str(slot.get(key) or ""), allowed_tokens=allowed_tokens, has_token_map=has_token_map
            )
            if text:
                merged_window[key] = text
        merged_timeline.append(merged_window)
    updated["timeline"] = merged_timeline

    # Apply server-shifted dialogue timestamps + attach normalized VocalDelivery by line_index.
    delivery_by_index: dict[int, VocalDelivery] = {
        entry.line_index: entry.delivery
        for entry in patch.deliveries
        if not entry.delivery.is_empty()
    }
    merged_dialogue: list[dict[str, Any]] = []
    for idx, line in enumerate(plan.adjusted_dialogue):
        row = dict(line)
        delivery = delivery_by_index.get(idx)
        if delivery is not None:
            dumped = delivery.model_dump(mode="json")
            if dumped:
                row["delivery"] = dumped
        merged_dialogue.append(row)
    updated["dialogue"] = merged_dialogue
    return updated


# ---------------------------------------------------------------------------
# 5. Main non-blocking orchestration entrypoints
# ---------------------------------------------------------------------------


LLMCaller = Callable[[str, dict[str, Any], str], Any]


def polish_scene_board_acting(
    board: dict[str, Any],
    scene: dict[str, Any],
    context: dict[str, Any],
    *,
    call_llm: LLMCaller,
    max_group_size: int = 4,
    film_profile: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Run Scheme B acting polish across a continuity-approved ``SceneShotBoard``.

    * Groups shots into 2–4 shot performance segments via ``group_performance_segments``.
    * Computes deterministic pre-speech budgets via ``compute_pre_speech_budget``.
    * Calls ``call_llm(system_prompt, user_payload, label)`` once per group, carrying
      ``carry_over_state`` forward across groups.
    * Retries any broken / timed-out / bare-emotion shot at most once individually.
    * Verifies merged shots against ``continuity_engine.review_scene_board`` and rolls
      back any individual shot that would cause a refusal, logging
      ``ACTING_POLISH_FALLBACK`` without ever blocking the scene.
    """
    polished = copy.deepcopy(board)
    shots = polished.get("shots") or []
    if not shots:
        return polished, [], {"groups": 0, "polished_shots": 0, "fallback_shots": 0}

    token_map = engine._character_token_map(
        context.get("character_tokens"),
        board.get("character_tokens"),
    )
    scene_stage = board.get("scene_stage") if isinstance(board.get("scene_stage"), dict) else None
    groups = group_performance_segments(shots, scene, max_group_size=max_group_size)
    system_prompt = acting_director_system_prompt()
    warnings: list[dict[str, Any]] = []
    salvage_notes_all: list[str] = []
    polished_ids: list[str] = []
    fallback_ids: list[str] = []
    carry_over = ""

    for g_idx, group_indices in enumerate(groups):
        group_entries: list[tuple[int, dict[str, Any], PreSpeechPlan, list[str]]] = []
        for s_idx in group_indices:
            shot = shots[s_idx]
            energies = shot_beat_energies(shot, scene)
            plan = compute_pre_speech_budget(shot, energies, film_profile=film_profile)
            group_entries.append((s_idx, shot, plan, energies))

        expected_ids = [str(item[1].get("id") or f"S{item[0] + 1}") for item in group_entries]
        user_payload = build_acting_group_payload(
            [(s, p, e) for _i, s, p, e in group_entries],
            token_map=token_map,
            carry_over_state=carry_over,
            scene_stage=scene_stage,
        )

        raw_answer: Any = None
        group_call_error: str | None = None
        try:
            raw_answer = call_llm(system_prompt, user_payload, f"acting_group_{g_idx + 1}")
        except Exception as exc:  # noqa: BLE001 - non-blocking by design
            group_call_error = f"{type(exc).__name__}:{str(exc)[:120]}"

        if group_call_error is not None:
            parsed_patches: dict[str, ActingShotPatch] = {}
            parse_errors: dict[str, str] = {sid: group_call_error for sid in expected_ids}
        else:
            parsed_patches, parse_errors, g_notes = parse_acting_group_patch(raw_answer, expected_ids)
            salvage_notes_all.extend(g_notes)

        accepted_group_patches: dict[str, ActingShotPatch] = {}
        for s_idx, shot, plan, energies in group_entries:
            sid = str(shot.get("id") or f"S{s_idx + 1}")
            patch = parsed_patches.get(sid)
            issue = parse_errors.get(sid)
            if patch is not None and issue is None:
                issue = validate_shot_patch(patch, shot, token_map=token_map)
                if issue is not None:
                    patch = None

            # At most ONE targeted single-shot retry for broken/bare-emotion/timed-out shot.
            if patch is None:
                feedback = (
                    f"Previous attempt for shot {sid} failed ({issue}). "
                    "Return valid ActingGroupPatch JSON for ONLY this 1 shot with concrete facial "
                    "anatomy (brow/eyelid/gaze/nostril/lip/jaw/breath), zero bare emotion words, "
                    "zero Chinese in action/expression, and exact allowed_tokens."
                )
                retry_payload = build_acting_group_payload(
                    [(shot, plan, energies)],
                    token_map=token_map,
                    carry_over_state=carry_over,
                    retry_feedback=feedback,
                    scene_stage=scene_stage,
                )
                retry_issue = issue or "unknown_error"
                try:
                    retry_raw = call_llm(system_prompt, retry_payload, f"acting_retry_{sid}")
                    r_patches, r_errors, r_notes = parse_acting_group_patch(retry_raw, [sid])
                    salvage_notes_all.extend(r_notes)
                    candidate = r_patches.get(sid)
                    if candidate is not None:
                        val_err = validate_shot_patch(candidate, shot, token_map=token_map)
                        if val_err is None:
                            patch = candidate
                        else:
                            retry_issue = val_err
                    else:
                        retry_issue = r_errors.get(sid) or retry_issue
                except Exception as exc:  # noqa: BLE001 - non-blocking fallback
                    retry_issue = f"{type(exc).__name__}:{str(exc)[:120]}"

                if patch is None:
                    fallback_ids.append(sid)
                    warnings.append({
                        "code": "ACTING_POLISH_FALLBACK",
                        "shot_id": sid,
                        "reason": retry_issue,
                    })
                    continue

            # Apply patch to a candidate copy and verify zero continuity_engine regressions.
            candidate_shot = apply_shot_patch(shot, patch, plan, token_map=token_map)
            prev_shot_backup = polished["shots"][s_idx]
            polished["shots"][s_idx] = candidate_shot
            verdict = engine.review_scene_board(polished, scene, context)
            if not verdict.accepted:
                polished["shots"][s_idx] = prev_shot_backup
                fallback_ids.append(sid)
                warnings.append({
                    "code": "ACTING_POLISH_FALLBACK",
                    "shot_id": sid,
                    "reason": f"continuity_guard:{verdict.first_code()}",
                })
                continue

            accepted_group_patches[sid] = patch
            polished_ids.append(sid)

        # Carry forward the final accepted shot's acting state into the next group.
        for s_idx, shot, _plan, _energies in reversed(group_entries):
            sid = str(shot.get("id") or f"S{s_idx + 1}")
            if sid in accepted_group_patches:
                carry_over = _derive_carry_over(accepted_group_patches[sid])
                break

    meta = {
        "groups": len(groups),
        "group_sizes": [len(g) for g in groups],
        "polished_shots": len(polished_ids),
        "polished_shot_ids": polished_ids,
        "fallback_shots": len(fallback_ids),
        "fallback_shot_ids": fallback_ids,
        "salvage_notes_count": len(salvage_notes_all),
    }
    return polished, warnings, meta


# ---------------------------------------------------------------------------
# 6. Stage B-2 Chunked Performance & Visual Timeline (Phase 2)
# ---------------------------------------------------------------------------


def stage_b2_performance_system_prompt() -> str:
    """Stage B-2 prompt: visual_description + timeline + 4D vocal delivery only (strict field ownership)."""
    return (
        "You are Shine's Performance & Timeline Director (Stage B-2) for MiniMax-H3 Ref2VA film production. "
        "You receive read-only narrative_spine, 1-shot halo_context (prev_shot/next_shot), and target shots[] with "
        "server-computed window_slots and indexed dialogue_lines.\n"
        "Return only compact PerformanceGroupPatch JSON.\n"
        "STRICT FIELD OWNERSHIP: write only visual_description, cut_visual_description "
        "(when has_internal_cut=true), windows[] (action, expression, camera_beat, world_reaction, subjects), "
        "deliveries[] (line_index + 4D delivery), and exit_acting_state.\n"
        "HARD RULES:\n"
        "1. PURE ENGLISH & FRAMED CAST SAFETY: write every field in English. Refer to framed characters by the "
        "exact {{Ck}} tokens in each shot's allowed_tokens and use 'looks off-frame' for unseen counterparts. "
        "Honor beat staging_isolation, reveal_visibility, and prop_anchors.\n"
        f"2. {_POSITIVE_PERFORMANCE_DIRECTION}\n"
        "3. WINDOW TIMES & 4D VOCAL DELIVERY: copy the supplied window_slots in order with their exact times. "
        "For every line in dialogue_lines emit deliveries[] by line_index using {volume: whispered|hushed|soft|"
        "conversational|raised|shouting, pace: halting|slow|measured|brisk|rushed, voice_quality: breathy|hoarse|"
        "trembling|crisp|strained|warm|flat, pitch: low_flat|steady|rising|falling|cracking}.\n"
        "4. SINGLE-EXECUTION ACTION & CAMERA-ADAPTIVE DENSITY: perform each discrete prop/movement gesture once in "
        "one window; keep eyes on gaze_targets; in flank_axis_two_shot/dynamic_orbit preserve profile and face-to-face "
        "orientation; sync world_reaction (<=14 words, pure English, allowed_tokens only) with set "
        "ecology.\n"
        "5. THE WORLD DECIDES THE ACTION: shots[].world is where the sides stand when the shot opens; describe "
        "actions and world_reaction that fit it, keeping every stated distance as stated. When the shot's "
        "performers are on sides that are far apart and not engaged, they face toward a small distant mass across "
        "open ground, with the open ground held between them, and world_reaction describes each side's own ranks; "
        "a performer crosses that ground only when the shot's beats move them. Faces may be unreadable at that "
        "distance: keep them so, at the stated distance.\n"
        "6. WHO IS IN EACH PICTURE: a shot with an internal cut is two pictures. visual_description paints the "
        "opening picture and names only the tokens of sub_shot_casts[0]; cut_visual_description paints the picture "
        "after the cut and names only the tokens of sub_shot_casts[1]. Off-screen dialogue speakers may appear in "
        "dialogue_lines while staying strictly sound-only: omit them from visual {{Ck}} tokens and from body "
        "actions/expressions in visual_description, cut_visual_description, and windows[] unless present in that "
        "picture's allowed_tokens. "
        "A performer who appears only after the cut is named there by their own token, exactly as the cast list "
        "spells it. In every window, ALWAYS output subjects explicitly: list the tokens that perform its action, "
        "or [] when no character performs in that window (environment, weather, landscape, crowd). Each picture "
        "holds only the performers named for it, and a cut changes the camera while each performer keeps their own "
        "identity.\n"
    )


def _tokens_of(names: set[str], token_map: dict[str, str]) -> dict[str, str]:
    """The ``{{Ck}}`` tokens of some performers, in the cast list's order."""
    return {token: name for token, name in token_map.items() if name in names}


def build_stage_b2_payload(
    chunk_entries: list[tuple[dict[str, Any], PreSpeechPlan, list[str]]],
    *,
    narrative_spine: dict[str, Any],
    halo_context: dict[str, Any],
    token_map: dict[str, str],
    beat_details_by_shot: dict[str, list[dict[str, Any]]] | None = None,
    retry_feedback: str = "",
    world_by_shot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build Stage B-2 chunk payload mounting read-only Narrative Spine + 1-shot Halo Context."""
    base = build_acting_group_payload(
        chunk_entries,
        token_map=token_map,
        carry_over_state="",
        retry_feedback="",
        scene_stage=None,
    )
    enriched_shots: list[dict[str, Any]] = []
    for (shot, _plan, _energies), row in zip(chunk_entries, base["shots"], strict=True):
        cam = shot.get("camera") if isinstance(shot.get("camera"), dict) else {}
        cuts = [cut for cut in shot.get("internal_cuts") or [] if isinstance(cut, dict)]
        row["scene_angle"] = cam.get("scene_angle")
        row["beat_ids"] = list(shot.get("beat_ids") or [])
        row["has_internal_cut"] = bool(cuts)
        duration = float(row["duration_s"])
        cut_start = float(cuts[0].get("start_s") or 0.0) if cuts else None
        if cuts:
            row["cut_start_s"] = cut_start
            row["cut_beat_ids"] = list(cuts[0].get("beat_ids") or [])
        # Which picture of the segment each window plays in.
        def picture_of(seconds: float, *, cut_at: float | None = cut_start) -> int:
            return 1 + (1 if cut_at is not None and cut_at <= seconds else 0)

        row["window_slots"] = [
            {**slot, "sub_shot": picture_of(float(slot.get("start_s") or 0))} for slot in row["window_slots"]
        ]
        if cuts:
            # Who each picture may name — strictly visual visible scope, NEVER
            # expanded by off-screen dialogue speakers.
            scopes = _subshot_visible_names(shot, token_map)
            opening_visible = scopes[0]
            after_cut_visible = scopes[1] if len(scopes) > 1 else set()
            row["sub_shot_casts"] = [
                {
                    "sub_shot": 1, "start_s": 0.0, "end_s": cut_start,
                    "allowed_tokens": _tokens_of(opening_visible, token_map),
                },
                {
                    "sub_shot": 2, "start_s": cut_start, "end_s": duration,
                    "allowed_tokens": _tokens_of(after_cut_visible, token_map),
                },
            ]
        if beat_details_by_shot and row["shot_id"] in beat_details_by_shot:
            row["beat_details"] = beat_details_by_shot[row["shot_id"]]
        if world_by_shot is not None:
            # ``None`` is itself the fact: the scene states no scale.
            row["world"] = world_by_shot.get(row["shot_id"])
        enriched_shots.append(row)
    payload: dict[str, Any] = {
        "narrative_spine": narrative_spine,
        "halo_context": halo_context,
        "shots": enriched_shots,
    }
    if retry_feedback:
        payload["retry_feedback"] = retry_feedback
    return payload


def parse_performance_group_patch(
    raw: Any,
    expected_shot_ids: list[str],
) -> tuple[dict[str, PerformanceShotPatch], dict[str, str], list[str]]:
    """Parse ``PerformanceGroupPatch`` per shot with tolerant salvage."""
    notes: list[str] = []
    payload = _extract_json_payload(raw)
    if payload is None:
        return {}, {sid: "invalid_json" for sid in expected_shot_ids}, ["b2_group:invalid_json"]

    raw_shots = payload.get("shots")
    if not isinstance(raw_shots, list):
        if "shot_id" in payload and ("windows" in payload or "timeline" in payload):
            raw_shots = [payload]
        else:
            return {}, {sid: "missing_shots_list" for sid in expected_shot_ids}, ["b2_group:missing_shots_list"]

    valid: dict[str, PerformanceShotPatch] = {}
    errors: dict[str, str] = {}
    expected_set = set(expected_shot_ids)
    for idx, item in enumerate(raw_shots):
        base_patch, err, item_notes = _salvage_one_shot_patch(item, idx=idx)
        notes.extend(item_notes)
        if base_patch is None:
            if isinstance(item, dict):
                sid = str(item.get("shot_id") or item.get("id") or "").strip()
                if sid in expected_set and err:
                    errors[sid] = err
            continue
        vis = str(
            item.get("visual_description") or item.get("visual") or ""
        ).strip()[:2000]
        if not vis:
            if base_patch.shot_id in expected_set:
                errors[base_patch.shot_id] = "missing_visual_description"
            continue
        cut_vis = str(
            item.get("cut_visual_description") or item.get("cut_visual") or ""
        ).strip()[:800]
        # Stage B-2 never owns sfx; drop any leaked window.sfx silently.
        clean_windows = [
            win.model_copy(update={"sfx": ""}) if win.sfx else win
            for win in base_patch.windows
        ]
        try:
            perf_patch = PerformanceShotPatch.model_validate({
                "shot_id": base_patch.shot_id,
                "visual_description": vis,
                "cut_visual_description": cut_vis,
                "windows": [w.model_dump(mode="json") for w in clean_windows],
                "deliveries": [d.model_dump(mode="json") for d in base_patch.deliveries],
                "exit_acting_state": base_patch.exit_acting_state,
            })
        except ValidationError as exc:
            if base_patch.shot_id in expected_set:
                errors[base_patch.shot_id] = f"schema_invalid:{exc.error_count()}"
            continue
        if perf_patch.shot_id in expected_set:
            valid[perf_patch.shot_id] = perf_patch
    for sid in expected_shot_ids:
        if sid not in valid and sid not in errors:
            errors[sid] = "missing_in_response"
    return valid, errors, notes


def validate_performance_shot_patch(
    patch: PerformanceShotPatch,
    shot: dict[str, Any],
    *,
    token_map: dict[str, str],
) -> str | None:
    """Validate B-2 visual_description, cut_visual_description, timeline, and per-picture allowed_tokens."""
    base_err = validate_shot_patch(patch, shot, token_map=token_map)
    if base_err is not None:
        return base_err
    scopes = _subshot_visible_names(shot, token_map)
    opening_tokens = set(_tokens_of(scopes[0], token_map)) if token_map else set()
    if _CJK_RE.search(patch.visual_description):
        return "cjk_in_visual_description"
    if token_map:
        used = set(_CHAR_TOKEN_RE.findall(patch.visual_description))
        disallowed = sorted(used - opening_tokens)
        if disallowed:
            return f"off_cast_token_visual:{','.join(disallowed)}"
    if shot.get("internal_cuts"):
        cut_vis = patch.cut_visual_description.strip()
        if not cut_vis:
            return "missing_cut_visual_description"
        if _CJK_RE.search(cut_vis):
            return "cjk_in_cut_visual_description"
        if token_map:
            cut_tokens = set(_tokens_of(scopes[1], token_map)) if len(scopes) > 1 else set()
            used_c = set(_CHAR_TOKEN_RE.findall(cut_vis))
            disallowed_c = sorted(used_c - cut_tokens)
            if disallowed_c:
                return f"off_cast_token_cut_visual:{','.join(disallowed_c)}"
    return None


def apply_performance_shot_patch(
    shot: dict[str, Any],
    patch: PerformanceShotPatch,
    plan: PreSpeechPlan,
    *,
    token_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Apply ONLY Stage B-2 owned fields onto one shot while preserving existing B-3 ``sfx``."""
    prev_sfx = [
        str(w.get("sfx") or "").strip()
        for w in (shot.get("timeline") or [])
        if isinstance(w, dict)
    ]
    # Ensure B-2 never overwrites or injects sfx via apply_shot_patch.
    b2_clean_patch = patch.model_copy(
        update={"windows": [w.model_copy(update={"sfx": ""}) for w in patch.windows]}
    )
    updated = apply_shot_patch(shot, b2_clean_patch, plan, token_map=token_map)
    for idx, sfx_text in enumerate(prev_sfx):
        if idx < len(updated.get("timeline") or []) and sfx_text:
            updated["timeline"][idx]["sfx"] = sfx_text
    updated["visual_description"] = patch.visual_description.strip()
    if updated.get("internal_cuts") and patch.cut_visual_description.strip():
        updated["internal_cuts"][0]["visual_description"] = patch.cut_visual_description.strip()
    return updated


def polish_single_shot_spec(
    spec_dict: dict[str, Any],
    *,
    shot_id: str,
    call_llm: LLMCaller,
    previous_exit_state: str = "",
    beat_energies: list[str] | None = None,
    film_profile: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Repolish one landed ``ShotSpec`` dict via the same non-blocking Acting Pass."""
    working = copy.deepcopy(spec_dict)
    working_with_id = {**working, "id": shot_id, "duration_s": float(working.get("duration_target_s") or 6.0)}
    plan = compute_pre_speech_budget(working_with_id, beat_energies, film_profile=film_profile)
    token_map = dict(working.get("character_tokens") or {})
    system_prompt = acting_director_system_prompt()
    payload = build_acting_group_payload(
        [(working_with_id, plan, list(beat_energies or []))],
        token_map=token_map,
        carry_over_state=previous_exit_state,
    )

    warnings: list[dict[str, Any]] = []
    patch: ActingShotPatch | None = None
    last_issue = "unknown_error"
    for attempt in range(2):
        call_payload = payload if attempt == 0 else build_acting_group_payload(
            [(working_with_id, plan, list(beat_energies or []))],
            token_map=token_map,
            carry_over_state=previous_exit_state,
            retry_feedback=(
                f"Previous attempt failed ({last_issue}). Output valid ActingGroupPatch JSON for "
                f"shot {shot_id} with concrete facial anatomy, zero bare emotion words, and pure English."
            ),
        )
        try:
            raw = call_llm(system_prompt, call_payload, f"acting_repolish_{shot_id}_{attempt + 1}")
        except Exception as exc:  # noqa: BLE001
            last_issue = f"{type(exc).__name__}:{str(exc)[:120]}"
            continue
        patches, errors, _notes = parse_acting_group_patch(raw, [shot_id])
        candidate = patches.get(shot_id)
        if candidate is None:
            last_issue = errors.get(shot_id) or "missing_in_response"
            continue
        val_err = validate_shot_patch(candidate, working_with_id, token_map=token_map)
        if val_err is not None:
            last_issue = val_err
            continue
        patch = candidate
        break

    if patch is None:
        warnings.append({"code": "ACTING_POLISH_FALLBACK", "shot_id": shot_id, "reason": last_issue})
        return working, warnings, {"polished": False, "fallback": True, "reason": last_issue}

    merged = apply_shot_patch(working_with_id, patch, plan, token_map=token_map)
    merged.pop("id", None)
    merged.pop("duration_s", None)
    return merged, warnings, {
        "polished": True,
        "fallback": False,
        "applied_pause_s": plan.applied_pause_s,
        "shift_s": plan.shift_s,
        "exit_acting_state": _derive_carry_over(patch),
    }
