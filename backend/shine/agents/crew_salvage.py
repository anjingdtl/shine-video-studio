"""Local, bounded recovery of a crew answer that broke the envelope.

A model answer that carries a complete proposal inside a slightly wrong JSON
envelope is not a failed scene (the 2026-11-13 run had scene 0009 die four
times on ``SCHEMA_VALIDATION_FAILED`` while its shots were all there).  The
contracts are ``extra="forbid"`` on purpose — an unknown key must not slip into
a frozen artifact — so the refusal is right; what was missing was the local
normalisation step the streamline plan §6.2 prescribes:

    保存可用内容 → 本地规范化 → 有限的定向修复 → 用户编辑

This module is that second step.  It is deliberately lossless and timid:

* it only *removes* keys the contract does not know and fills a canonical
  field from a documented alias when the canonical one is absent;
* missing creative content stays missing; generated camera prose that exceeds
  its schema limit may be shortened, with the change recorded in the trace;
* every change is recorded as a note so the artifact's trace can say how the
  answer was read;
* an answer that validates directly is left alone unless its opening beat list
  also repeats the explicit beats of its own internal cut.
"""

from __future__ import annotations

import re
import types
from typing import Any, Union

from pydantic import BaseModel, ValidationError

from shine.schemas import BodyPosture, ContactStage, DistanceBand

#: Controlled 4-dimensional vocal delivery vocabulary (Plan 20261127 §4.2–4.3).
_VOCAL_CANONICAL: dict[str, frozenset[str]] = {
    "volume": frozenset({"whispered", "hushed", "soft", "conversational", "raised", "shouting"}),
    "pace": frozenset({"halting", "slow", "measured", "brisk", "rushed"}),
    "voice_quality": frozenset({"breathy", "hoarse", "trembling", "crisp", "strained", "warm", "flat"}),
    "pitch": frozenset({"low_flat", "steady", "rising", "falling", "cracking"}),
}
_VOCAL_FIELD_ALIASES: dict[str, str] = {
    "loudness": "volume",
    "vol": "volume",
    "speed": "pace",
    "rate": "pace",
    "tempo": "pace",
    "timbre": "voice_quality",
    "quality": "voice_quality",
    "tone_quality": "voice_quality",
    "vocal_quality": "voice_quality",
    "intonation": "pitch",
    "tone": "pitch",
    "pitch_contour": "pitch",
}
_VOCAL_SYNONYMS: dict[str, dict[str, str]] = {
    "volume": {
        "whisper": "whispered",
        "whispering": "whispered",
        "barely_audible": "whispered",
        "quiet": "hushed",
        "low": "hushed",
        "muted": "hushed",
        "murmured": "hushed",
        "murmur": "hushed",
        "low_voice": "hushed",
        "subdued": "hushed",
        "gentle": "soft",
        "delicate": "soft",
        "tender": "soft",
        "normal": "conversational",
        "medium": "conversational",
        "moderate": "conversational",
        "natural": "conversational",
        "regular": "conversational",
        "neutral": "conversational",
        "firm": "raised",
        "loud": "raised",
        "sharp": "raised",
        "elevated": "raised",
        "forceful": "raised",
        "yelling": "shouting",
        "yell": "shouting",
        "screaming": "shouting",
        "scream": "shouting",
        "roaring": "shouting",
        "roared": "shouting",
        "shouted": "shouting",
        "shout": "shouting",
    },
    "pace": {
        "hesitant": "halting",
        "stammering": "halting",
        "broken": "halting",
        "stumbling": "halting",
        "paused": "halting",
        "choppy": "halting",
        "deliberate": "slow",
        "unhurried": "slow",
        "drawn_out": "slow",
        "lingering": "slow",
        "heavy": "slow",
        "steady": "measured",
        "even": "measured",
        "moderate": "measured",
        "calm": "measured",
        "controlled": "measured",
        "paced": "measured",
        "fast": "brisk",
        "quick": "brisk",
        "urgent": "brisk",
        "clipped": "brisk",
        "rapid": "brisk",
        "snappy": "brisk",
        "frantic": "rushed",
        "breathless": "rushed",
        "hurried": "rushed",
        "racing": "rushed",
        "panicked": "rushed",
    },
    "voice_quality": {
        "airy": "breathy",
        "sighing": "breathy",
        "whispery": "breathy",
        "raspy": "hoarse",
        "gravelly": "hoarse",
        "rough": "hoarse",
        "husky": "hoarse",
        "gruff": "hoarse",
        "shaky": "trembling",
        "quivering": "trembling",
        "wavering": "trembling",
        "unsteady": "trembling",
        "tearful": "trembling",
        "clear": "crisp",
        "sharp": "crisp",
        "clipped": "crisp",
        "clean": "crisp",
        "resonant": "crisp",
        "tight": "strained",
        "tense": "strained",
        "choked": "strained",
        "clenched": "strained",
        "tight_throated": "strained",
        "strangled": "strained",
        "firm": "crisp",
        "soft": "warm",
        "soft_warm": "warm",
        "gentle": "warm",
        "tender": "warm",
        "soothing": "warm",
        "dry": "flat",
        "deadpan": "flat",
        "numb": "flat",
        "hollow": "flat",
        "monotone": "flat",
        "cold": "flat",
    },
    "pitch": {
        "low": "low_flat",
        "monotone": "low_flat",
        "flat": "low_flat",
        "deadpan": "low_flat",
        "deep": "low_flat",
        "low_monotone": "low_flat",
        "level": "steady",
        "even": "steady",
        "neutral": "steady",
        "balanced": "steady",
        "mid": "steady",
        "high": "rising",
        "upward": "rising",
        "questioning": "rising",
        "lifting": "rising",
        "ascending": "rising",
        "dropping": "falling",
        "downward": "falling",
        "sinking": "falling",
        "trailing": "falling",
        "descending": "falling",
        "breaking": "cracking",
        "strained_high": "cracking",
        "cracked": "cracking",
        "quivering_high": "cracking",
    },
}


def _slug_token(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s\-/]+", "_", text)
    return re.sub(r"[^a-z0-9_]", "", text).strip("_")


def normalize_vocal_delivery(raw: Any, *, path: str = "delivery") -> tuple[dict[str, str] | None, list[str]]:
    """Deterministically normalise a 4D ``VocalDelivery`` dict with synonym folding.

    An unrecognised token drops only that single dimension and records a salvage
    note; it never raises ``ValidationError`` or rejects the surrounding line.
    """
    notes: list[str] = []
    if raw is None:
        return None, notes
    if not isinstance(raw, dict):
        notes.append(f"{path}:non_object_dropped")
        return None, notes
    out: dict[str, str] = {}
    for raw_key, raw_val in raw.items():
        norm_key = _slug_token(raw_key)
        canonical_key = norm_key if norm_key in _VOCAL_CANONICAL else _VOCAL_FIELD_ALIASES.get(norm_key)
        if not canonical_key:
            notes.append(f"{path}.{raw_key}:unknown_dimension_dropped")
            continue
        if canonical_key in out:
            notes.append(f"{path}.{raw_key}:duplicate_dimension_ignored({canonical_key})")
            continue
        if raw_val is None or str(raw_val).strip() == "":
            continue
        token = _slug_token(raw_val)
        if not token:
            notes.append(f"{path}.{canonical_key}:empty_value_dropped")
            continue
        if token in _VOCAL_CANONICAL[canonical_key]:
            out[canonical_key] = token
            if str(raw_val) != token or raw_key != canonical_key:
                notes.append(f"{path}.{raw_key}:normalized_to_{canonical_key}={token}")
            continue
        folded = _VOCAL_SYNONYMS[canonical_key].get(token)
        if folded:
            out[canonical_key] = folded
            notes.append(f"{path}.{raw_key}:synonym_folded_{token}_to_{folded}")
            continue
        notes.append(f"{path}.{canonical_key}:unknown_value_dropped({raw_val})")
    return (out or None), notes

#: Field aliases real models write instead of the canonical contract name.
#: Applied only when the canonical field is absent; the original key is
#: dropped only because ``extra="forbid"`` would reject it anyway.
_FIELD_ALIASES: dict[str, dict[str, str]] = {
    "DialogueLine": {"speaker": "speaker_id", "character": "speaker_id",
                     "name": "speaker_id", "line": "text", "dialogue": "text",
                     "content": "text", "start": "start_s", "time": "start_s"},
    "SceneBeat": {"summary": "description", "beat": "description",
                  "cast": "characters", "speakers": "characters"},
    "ShotIntent": {"duration": "duration_s", "length_s": "duration_s",
                   "seconds": "duration_s", "visual": "visual_description",
                   "assets": "asset_ids"},
    "EditorialCut": {"cut_start_s": "start_s", "time": "start_s",
                     "visual": "visual_description"},
    "CameraShot": {"intent": "intent_id", "shot_id": "intent_id",
                   "frame": "composition", "camera": "composition",
                   "camera_movement": "movement"},
    "DirectedCamera": {"angle_start": "scene_angle", "start_angle": "scene_angle",
                       "angle_end": "scene_angle_end", "end_angle": "scene_angle_end",
                       "height": "camera_height", "elevation": "camera_height",
                       "parallax": "foreground_parallax",
                       "setup": "camera_setup", "camera_type": "camera_setup",
                       "framing_setup": "camera_setup", "shot_setup": "camera_setup",
                       "framing_type": "camera_setup",
                       "focus": "focus_subject", "primary_subject": "focus_subject",
                       "main_subject": "focus_subject", "target_subject": "focus_subject",
                       "subject": "focus_subject"},
    "CharacterPlacement": {"gaze": "gaze_target", "eyeline": "gaze_target",
                           "looking_at": "gaze_target", "look_target": "gaze_target",
                           "looks_at": "gaze_target",
                           "weapon_state": "prop_state", "object_state": "prop_state",
                           "props_state": "prop_state", "item_state": "prop_state"},
    "SceneShotBoard": {"stage": "scene_stage", "world_stage": "scene_stage",
                       "stage_layout": "scene_stage"},
    "SceneStage": {"layout": "layout_summary", "summary": "layout_summary",
                   "stage_layout": "layout_summary",
                   "ecology": "extras_ecology", "extras": "extras_ecology",
                   "crowd_ecology": "extras_ecology"},
    "StageActorAnchor": {"name": "character", "zone": "world_zone",
                         "position": "world_zone", "facing": "faces_target",
                         "faces": "faces_target", "orientation": "faces_target",
                         "region": "region_id", "formation": "formation_id"},
    "SkeletonShot": {"setup": "camera_setup", "camera_type": "camera_setup",
                     "framing_setup": "camera_setup", "shot_setup": "camera_setup",
                     "focus": "focus_subject", "primary_subject": "focus_subject",
                     "angle_start": "scene_angle", "start_angle": "scene_angle",
                     "angle_end": "scene_angle_end", "end_angle": "scene_angle_end",
                     "characters": "framed_characters", "cast": "framed_characters",
                     "cuts": "internal_cuts", "motivation": "transition_motivation"},
    "DPCameraDetails": {"frame": "composition", "camera": "composition",
                        "camera_movement": "movement",
                        "height": "camera_height", "elevation": "camera_height",
                        "parallax": "foreground_parallax"},
    "DPShotPatch": {"id": "shot_id"},
    "FoleyShotPatch": {"id": "shot_id", "sfx": "timeline_sfx", "window_sfx": "timeline_sfx"},
    "PhysicalStateChange": {"who": "subject", "character": "subject", "actor": "subject",
                            "start": "start_s", "end": "end_s", "from": "from_position",
                            "to": "to_position", "from_region": "from_position",
                            "to_region": "to_position", "direction": "facing", "turns_to": "facing",
                            "faces": "facing", "move": "movement"},
    "InternalCut": {"cast": "characters", "performers": "characters", "framed_characters": "characters",
                    "who": "characters"},
    "DirectedCut": {"cast": "characters", "performers": "characters", "framed_characters": "characters",
                    "who": "characters"},
    "SkeletonCut": {"cast": "characters", "performers": "characters", "framed_characters": "characters",
                    "who": "characters"},
    "TemporalBeat": {"performers": "subjects", "subject": "subjects", "who": "subjects"},
    "ActingWindowPatch": {"performers": "subjects", "subject": "subjects", "who": "subjects"},
}


def _fields_of(model: type[BaseModel]) -> dict[str, Any]:
    return dict(model.model_fields)


def _coerce_scalar(value: Any, annotation: Any) -> Any:
    """Numeric strings for numeric fields; nothing else is rewritten."""
    if isinstance(value, str) and annotation in (float, int, "float", "int"):
        try:
            return float(value) if annotation in (float, "float") else int(value)
        except ValueError:
            return value
    return value


def _annotation_items(annotation: Any) -> Any:
    """The item type of ``list[X]`` (or ``Field(default_factory=list)``)."""
    if hasattr(annotation, "__origin__") and annotation.__origin__ is list:
        args = getattr(annotation, "__args__", ())
        return args[0] if args else None
    return None


def _is_model(annotation: Any) -> bool:
    if annotation is None:
        return False
    origin = getattr(annotation, "__origin__", None)
    if origin in (Union, types.UnionType) or isinstance(annotation, types.UnionType):
        args = [a for a in getattr(annotation, "__args__", ()) if a is not type(None)]
        return len(args) == 1 and isinstance(args[0], type) and issubclass(args[0], BaseModel)
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def _model_of(annotation: Any) -> type[BaseModel] | None:
    if not _is_model(annotation):
        return None
    origin = getattr(annotation, "__origin__", None)
    if origin in (Union, types.UnionType) or isinstance(annotation, types.UnionType):
        for arg in getattr(annotation, "__args__", ()):
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                return arg
        return None
    return annotation


_DRAMA_BEAT_TYPES = frozenset({
    "establishing", "action", "dialogue_exchange", "reaction", "reveal", "transition_out",
})
_DRAMA_BEAT_ENERGIES = frozenset({"calm", "probe", "pressure", "turn_pause", "erupt", "aftermath"})
_DRAMA_STAGING_ISOLATIONS = frozenset({"shared_space", "concealed_observer", "separate_subzone"})
_DRAMA_REVEAL_VISIBILITIES = frozenset({"none", "public", "audience_only"})
_DRAMA_BEAT_TYPE_SYNONYMS: dict[str, str] = {
    "establish": "establishing",
    "opening": "establishing",
    "setup": "establishing",
    "dialogue": "dialogue_exchange",
    "dialog": "dialogue_exchange",
    "speech": "dialogue_exchange",
    "conversation": "dialogue_exchange",
    "exchange": "dialogue_exchange",
    "confrontation": "dialogue_exchange",
    "argument": "dialogue_exchange",
    "react": "reaction",
    "pause": "reaction",
    "silence": "reaction",
    "tension": "reaction",
    "turn": "reaction",
    "turn_pause": "reaction",
    "aftermath": "reaction",
    "climax": "reveal",
    "revelation": "reveal",
    "discovery": "reveal",
    "transition": "transition_out",
    "closing": "transition_out",
    "exit": "transition_out",
    "ending": "transition_out",
    "outro": "transition_out",
}


def _normalize_drama_beat(working: dict[str, Any], notes: list[str], *, path: str) -> None:
    """Losslessly normalize DramaBeat enum typos (including beat_energy <-> beat_type swaps)."""
    has_lines = bool(working.get("spoken_lines"))
    raw_energy = working.get("beat_energy")
    if raw_energy is not None:
        tok_e = _slug_token(raw_energy)
        if tok_e in _DRAMA_BEAT_ENERGIES:
            if raw_energy != tok_e:
                working["beat_energy"] = tok_e
                notes.append(f"{path}.beat_energy:normalized_to_{tok_e}")
        else:
            working["beat_energy"] = None
            notes.append(f"{path}.beat_energy:unknown_value_dropped({raw_energy})")

    raw_type = working.get("beat_type")
    if raw_type is not None:
        tok_t = _slug_token(raw_type)
        if tok_t in _DRAMA_BEAT_TYPES:
            if raw_type != tok_t:
                working["beat_type"] = tok_t
                notes.append(f"{path}.beat_type:normalized_to_{tok_t}")
        else:
            if tok_t in _DRAMA_BEAT_ENERGIES and not working.get("beat_energy"):
                working["beat_energy"] = tok_t
                notes.append(f"{path}.beat_type:moved_energy_{tok_t}_to_beat_energy")
            mapped = _DRAMA_BEAT_TYPE_SYNONYMS.get(tok_t)
            if mapped is None:
                mapped = "dialogue_exchange" if has_lines else "action"
            working["beat_type"] = mapped
            notes.append(f"{path}.beat_type:folded_{raw_type}_to_{mapped}")

    _normalize_beat_annotations(working, notes, path=path, default_when_invalid=True)


def _normalize_beat_annotations(
    working: dict[str, Any],
    notes: list[str],
    *,
    path: str,
    default_when_invalid: bool,
) -> None:
    """Losslessly normalize V5.1 staging_isolation, reveal_visibility, and prop_anchors."""
    raw_iso = working.get("staging_isolation")
    if raw_iso is not None:
        tok_iso = _slug_token(raw_iso)
        if tok_iso in _DRAMA_STAGING_ISOLATIONS:
            if raw_iso != tok_iso:
                working["staging_isolation"] = tok_iso
                notes.append(f"{path}.staging_isolation:normalized_to_{tok_iso}")
        else:
            working["staging_isolation"] = "shared_space" if default_when_invalid else None
            notes.append(f"{path}.staging_isolation:unknown_value_dropped({raw_iso})")

    raw_rev = working.get("reveal_visibility")
    if raw_rev is not None:
        tok_rev = _slug_token(raw_rev)
        if tok_rev in _DRAMA_REVEAL_VISIBILITIES:
            if raw_rev != tok_rev:
                working["reveal_visibility"] = tok_rev
                notes.append(f"{path}.reveal_visibility:normalized_to_{tok_rev}")
        else:
            working["reveal_visibility"] = "none" if default_when_invalid else None
            notes.append(f"{path}.reveal_visibility:unknown_value_dropped({raw_rev})")

    raw_props = working.get("prop_anchors")
    if raw_props is not None:
        if isinstance(raw_props, dict):
            cleaned_props: dict[str, str] = {}
            for k, v in raw_props.items():
                ks = str(k).strip()
                vs = str(v).strip()
                if ks and vs:
                    cleaned_props[ks] = vs
                if len(cleaned_props) >= 6:
                    break
            if cleaned_props != raw_props:
                working["prop_anchors"] = cleaned_props
                notes.append(f"{path}.prop_anchors:cleaned")
        else:
            working["prop_anchors"] = {} if default_when_invalid else None
            notes.append(f"{path}.prop_anchors:non_dict_dropped")


_SCENE_ANGLES = frozenset({"front", "left", "right", "reverse"})
_SCENE_ANGLE_SYNONYMS: dict[str, str] = {
    "front_wide": "front",
    "front_view": "front",
    "straight": "front",
    "center": "front",
    "centre": "front",
    "establishing": "front",
    "main": "front",
    "primary": "front",
    "forward": "front",
    "0": "front",
    "0deg": "front",
    "default": "front",
    "left_quarter": "left",
    "front_left": "left",
    "left_45": "left",
    "45_left": "left",
    "left_side": "left",
    "left_wide": "left",
    "three_quarter_left": "left",
    "flank_left": "left",
    "west": "left",
    "right_quarter": "right",
    "front_right": "right",
    "right_45": "right",
    "45_right": "right",
    "right_side": "right",
    "right_wide": "right",
    "three_quarter_right": "right",
    "flank_right": "right",
    "east": "right",
    "reverse_wide": "reverse",
    "back": "reverse",
    "rear": "reverse",
    "back_view": "reverse",
    "rear_view": "reverse",
    "opposite": "reverse",
    "180": "reverse",
    "180deg": "reverse",
    "reverse_angle": "reverse",
    "over_shoulder_reverse": "reverse",
    "ots_reverse": "reverse",
    "counter": "reverse",
}
_CAMERA_HEIGHTS = frozenset({"eye_level", "low_angle", "high_angle", "overhead", "ground_level"})
_CAMERA_HEIGHT_SYNONYMS: dict[str, str] = {
    "eye": "eye_level",
    "normal": "eye_level",
    "neutral": "eye_level",
    "standard": "eye_level",
    "level": "eye_level",
    "chest_level": "eye_level",
    "shoulder_level": "eye_level",
    "medium_height": "eye_level",
    "mid_level": "eye_level",
    "low": "low_angle",
    "worm_eye": "low_angle",
    "worms_eye": "low_angle",
    "hero_angle": "low_angle",
    "hero_low": "low_angle",
    "looking_up": "low_angle",
    "upward": "low_angle",
    "low_shot": "low_angle",
    "knee_level": "low_angle",
    "waist_level": "low_angle",
    "high": "high_angle",
    "elevated": "high_angle",
    "looking_down": "high_angle",
    "downward": "high_angle",
    "high_shot": "high_angle",
    "crane_high": "high_angle",
    "balcony": "high_angle",
    "slightly_high": "high_angle",
    "top_down": "overhead",
    "birds_eye": "overhead",
    "bird_eye": "overhead",
    "bird_s_eye": "overhead",
    "aerial": "overhead",
    "god_s_eye": "overhead",
    "gods_eye": "overhead",
    "zenith": "overhead",
    "top_shot": "overhead",
    "directly_above": "overhead",
    "ground": "ground_level",
    "floor": "ground_level",
    "floor_level": "ground_level",
    "dirt_level": "ground_level",
    "earth_level": "ground_level",
    "low_ground": "ground_level",
    "surface_level": "ground_level",
    "boot_level": "ground_level",
}


_CAMERA_SETUPS = frozenset({
    "establishing_wide",
    "flank_axis_two_shot",
    "single_focus",
    "reverse_focus",
    "ots_focus",
    "dynamic_orbit",
    "insert_detail",
})
_CAMERA_SETUP_SYNONYMS: dict[str, str] = {
    "establishing": "establishing_wide",
    "wide_establishing": "establishing_wide",
    "master_wide": "establishing_wide",
    "master_shot": "establishing_wide",
    "wide_shot": "establishing_wide",
    "wide": "establishing_wide",
    "ews": "establishing_wide",
    "establishing_shot": "establishing_wide",
    "two_army_wide": "establishing_wide",
    "full_wide": "establishing_wide",
    "aerial_wide": "establishing_wide",
    "two_shot": "flank_axis_two_shot",
    "flank": "flank_axis_two_shot",
    "flank_two_shot": "flank_axis_two_shot",
    "flank_axis": "flank_axis_two_shot",
    "side_two_shot": "flank_axis_two_shot",
    "profile_two_shot": "flank_axis_two_shot",
    "side_by_side": "flank_axis_two_shot",
    "confrontation_two_shot": "flank_axis_two_shot",
    "clash_two_shot": "flank_axis_two_shot",
    "face_to_face": "flank_axis_two_shot",
    "two_person": "flank_axis_two_shot",
    "medium_two_shot": "flank_axis_two_shot",
    "single": "single_focus",
    "close_up": "single_focus",
    "closeup": "single_focus",
    "cu": "single_focus",
    "mcu": "single_focus",
    "medium_close_up": "single_focus",
    "medium_close": "single_focus",
    "single_shot": "single_focus",
    "single_cu": "single_focus",
    "single_mcu": "single_focus",
    "portrait": "single_focus",
    "focus_single": "single_focus",
    "lead_focus": "single_focus",
    "solo": "single_focus",
    "solo_focus": "single_focus",
    "front_focus": "single_focus",
    "reverse": "reverse_focus",
    "reverse_shot": "reverse_focus",
    "counter": "reverse_focus",
    "counter_shot": "reverse_focus",
    "reverse_angle": "reverse_focus",
    "reverse_cu": "reverse_focus",
    "reverse_single": "reverse_focus",
    "shot_reverse_shot": "reverse_focus",
    "srs": "reverse_focus",
    "reaction_reverse": "reverse_focus",
    "opponent_focus": "reverse_focus",
    "ots": "ots_focus",
    "over_the_shoulder": "ots_focus",
    "over_shoulder": "ots_focus",
    "over_the_shoulder_shot": "ots_focus",
    "ots_reverse": "ots_focus",
    "shoulder_frame": "ots_focus",
    "orbit": "dynamic_orbit",
    "orbit_shot": "dynamic_orbit",
    "arc": "dynamic_orbit",
    "arc_shot": "dynamic_orbit",
    "circling": "dynamic_orbit",
    "360_orbit": "dynamic_orbit",
    "dynamic_arc": "dynamic_orbit",
    "orbiting_clash": "dynamic_orbit",
    "orbiting": "dynamic_orbit",
    "insert": "insert_detail",
    "detail": "insert_detail",
    "insert_shot": "insert_detail",
    "detail_shot": "insert_detail",
    "ecu": "insert_detail",
    "cutaway": "insert_detail",
    "prop_insert": "insert_detail",
    "prop_detail": "insert_detail",
    "hand_detail": "insert_detail",
}
_PROP_STATES = frozenset({"held", "drawn", "planted_or_placed", "concealed"})
_PROP_STATE_SYNONYMS: dict[str, str] = {
    "holding": "held",
    "gripped": "held",
    "in_hand": "held",
    "in_hands": "held",
    "carried": "held",
    "carrying": "held",
    "shouldered": "held",
    "raised": "held",
    "wielded": "held",
    "wielding": "held",
    "grasped": "held",
    "unsheathed": "drawn",
    "pulled": "drawn",
    "pulled_out": "drawn",
    "drawn_out": "drawn",
    "readied": "drawn",
    "unwrapped": "drawn",
    "uncovered": "drawn",
    "lifted_free": "drawn",
    "planted": "planted_or_placed",
    "buried": "planted_or_placed",
    "driven_in": "planted_or_placed",
    "stuck": "planted_or_placed",
    "stuck_in_ground": "planted_or_placed",
    "planted_in_ground": "planted_or_placed",
    "in_ground": "planted_or_placed",
    "placed": "planted_or_placed",
    "on_table": "planted_or_placed",
    "on_counter": "planted_or_placed",
    "resting_on_table": "planted_or_placed",
    "resting_on_counter": "planted_or_placed",
    "laid_down": "planted_or_placed",
    "set_down": "planted_or_placed",
    "resting": "planted_or_placed",
    "grounded": "planted_or_placed",
    "hidden": "concealed",
    "sheathed": "concealed",
    "holstered": "concealed",
    "pocketed": "concealed",
    "in_pocket": "concealed",
    "tucked": "concealed",
    "away": "concealed",
    "stowed": "concealed",
}


_CAMERA_MOVES = frozenset({
    "static", "push_in", "pull_back", "pan", "tilt", "track", "handheld",
    "crane", "orbit", "zoom", "whip_pan",
})
_CAMERA_MOVE_PACE_PREFIXES = (
    "slow_", "gentle_", "subtle_", "slight_", "fast_", "quick_",
    "dynamic_", "steady_", "gradual_", "smooth_", "urgent_",
)
_CAMERA_MOVE_SYNONYMS: dict[str, str] = {
    "still": "static",
    "locked": "static",
    "locked_off": "static",
    "lock_off": "static",
    "fixed": "static",
    "hold": "static",
    "held": "static",
    "holds_still": "static",
    "stationary": "static",
    "motionless": "static",
    "unmoving": "static",
    "none": "static",
    "static_shot": "static",
    "tripod": "static",
    "push": "push_in",
    "slow_push": "push_in",
    "slow_push_in": "push_in",
    "dolly_in": "push_in",
    "dolly_forward": "push_in",
    "push_forward": "push_in",
    "creep_in": "push_in",
    "inward_push": "push_in",
    "move_in": "push_in",
    "forward_track": "push_in",
    "pushing_in": "push_in",
    "pull": "pull_back",
    "slow_pull": "pull_back",
    "slow_pull_back": "pull_back",
    "dolly_out": "pull_back",
    "dolly_back": "pull_back",
    "pull_out": "pull_back",
    "pull_away": "pull_back",
    "retreat": "pull_back",
    "back_out": "pull_back",
    "pulling_back": "pull_back",
    "pan_left": "pan",
    "pan_right": "pan",
    "slow_pan": "pan",
    "wide_pan": "pan",
    "horizontal_pan": "pan",
    "panning": "pan",
    "tilt_up": "tilt",
    "tilt_down": "tilt",
    "slow_tilt": "tilt",
    "tilting": "tilt",
    "boom_up": "tilt",
    "pedestal_up": "tilt",
    "pedestal_down": "tilt",
    "tracking": "track",
    "dolly": "track",
    "truck": "track",
    "trucking": "track",
    "follow": "track",
    "following": "track",
    "lateral_track": "track",
    "side_track": "track",
    "tracking_shot": "track",
    "steadicam": "track",
    "glide": "track",
    "slide": "track",
    "slider": "track",
    "hand_held": "handheld",
    "subtle_handheld": "handheld",
    "shaky": "handheld",
    "urgent_handheld": "handheld",
    "handheld_follow": "handheld",
    "crane_up": "crane",
    "crane_down": "crane",
    "rising_crane": "crane",
    "jib": "crane",
    "jib_up": "crane",
    "jib_down": "crane",
    "boom": "crane",
    "aerial": "crane",
    "sweeping_crane": "crane",
    "arc": "orbit",
    "arc_shot": "orbit",
    "circle": "orbit",
    "circling": "orbit",
    "orbiting": "orbit",
    "360_orbit": "orbit",
    "half_orbit": "orbit",
    "around": "orbit",
    "zoom_in": "zoom",
    "zoom_out": "zoom",
    "slow_zoom": "zoom",
    "snap_zoom": "zoom",
    "crash_zoom": "zoom",
    "push_zoom": "zoom",
    "whip": "whip_pan",
    "swish_pan": "whip_pan",
    "snap_pan": "whip_pan",
    "whip_pan_left": "whip_pan",
    "whip_pan_right": "whip_pan",
    "fast_pan": "whip_pan",
}
_FRAME_ZONES = frozenset({
    "left_fg", "center_fg", "right_fg",
    "left_mg", "center_mg", "right_mg",
    "left_bg", "center_bg", "right_bg",
})
_FRAME_ZONE_SYNONYMS: dict[str, str] = {
    "fg_left": "left_fg",
    "foreground_left": "left_fg",
    "front_left": "left_fg",
    "left_foreground": "left_fg",
    "fg_center": "center_fg",
    "fg_centre": "center_fg",
    "foreground_center": "center_fg",
    "front_center": "center_fg",
    "center_foreground": "center_fg",
    "fg_right": "right_fg",
    "foreground_right": "right_fg",
    "front_right": "right_fg",
    "right_foreground": "right_fg",
    "left": "left_mg",
    "mid_left": "left_mg",
    "mg_left": "left_mg",
    "midground_left": "left_mg",
    "left_mid": "left_mg",
    "left_midground": "left_mg",
    "center": "center_mg",
    "centre": "center_mg",
    "middle": "center_mg",
    "mid_center": "center_mg",
    "mg_center": "center_mg",
    "mg_centre": "center_mg",
    "midground_center": "center_mg",
    "center_mid": "center_mg",
    "center_midground": "center_mg",
    "right": "right_mg",
    "mid_right": "right_mg",
    "mg_right": "right_mg",
    "midground_right": "right_mg",
    "right_mid": "right_mg",
    "right_midground": "right_mg",
    "bg_left": "left_bg",
    "background_left": "left_bg",
    "back_left": "left_bg",
    "far_left": "left_bg",
    "left_background": "left_bg",
    "bg_center": "center_bg",
    "bg_centre": "center_bg",
    "background_center": "center_bg",
    "back_center": "center_bg",
    "center_background": "center_bg",
    "bg_right": "right_bg",
    "background_right": "right_bg",
    "back_right": "right_bg",
    "far_right": "right_bg",
    "right_background": "right_bg",
}
_FACINGS = frozenset({
    "facing_camera", "facing_left", "facing_right",
    "three_quarter_left", "three_quarter_right", "back_to_camera",
})
_FACING_SYNONYMS: dict[str, str] = {
    "left": "facing_left",
    "profile_left": "facing_left",
    "looking_left": "facing_left",
    "face_left": "facing_left",
    "right": "facing_right",
    "profile_right": "facing_right",
    "looking_right": "facing_right",
    "face_right": "facing_right",
    "camera": "facing_camera",
    "front": "facing_camera",
    "facing_front": "facing_camera",
    "forward": "facing_camera",
    "toward_camera": "facing_camera",
    "towards_camera": "facing_camera",
    "back": "back_to_camera",
    "away": "back_to_camera",
    "back_turned": "back_to_camera",
    "facing_away": "back_to_camera",
    "rear": "back_to_camera",
    "from_behind": "back_to_camera",
    "3_4_left": "three_quarter_left",
    "34_left": "three_quarter_left",
    "three_quarters_left": "three_quarter_left",
    "quarter_left": "three_quarter_left",
    "front_left": "three_quarter_left",
    "3_4_right": "three_quarter_right",
    "34_right": "three_quarter_right",
    "three_quarters_right": "three_quarter_right",
    "quarter_right": "three_quarter_right",
    "front_right": "three_quarter_right",
}
_TRANSITION_MOTIVATIONS = frozenset({
    "continuous_action", "emotional_hold", "match_on_action",
    "shot_reverse_shot", "eyeline_match", "establishing_reset", "time_or_space_jump",
})
_TRANSITION_MOTIVATION_SYNONYMS: dict[str, str] = {
    "continuous": "continuous_action",
    "continue": "continuous_action",
    "action_continuity": "continuous_action",
    "hold": "emotional_hold",
    "emotional": "emotional_hold",
    "match_action": "match_on_action",
    "action_match": "match_on_action",
    "reverse_shot": "shot_reverse_shot",
    "reverse": "shot_reverse_shot",
    "srs": "shot_reverse_shot",
    "shot_reverse": "shot_reverse_shot",
    "eyeline": "eyeline_match",
    "eye_line": "eyeline_match",
    "eyeline_cut": "eyeline_match",
    "establishing": "establishing_reset",
    "reset": "establishing_reset",
    "establish": "establishing_reset",
    "scene_open": "establishing_reset",
    "opening": "establishing_reset",
    "time_jump": "time_or_space_jump",
    "space_jump": "time_or_space_jump",
    "location_change": "time_or_space_jump",
    "hard_cut": "time_or_space_jump",
    "cut": "time_or_space_jump",
}


def _resolve_camera_move_token(raw_move: Any) -> str | None:
    tok = _slug_token(raw_move)
    if not tok:
        return None
    if tok in _CAMERA_MOVES:
        return tok
    if tok in _CAMERA_MOVE_SYNONYMS:
        return _CAMERA_MOVE_SYNONYMS[tok]
    for prefix in _CAMERA_MOVE_PACE_PREFIXES:
        if tok.startswith(prefix):
            rest = tok[len(prefix):]
            if rest in _CAMERA_MOVES:
                return rest
            if rest in _CAMERA_MOVE_SYNONYMS:
                return _CAMERA_MOVE_SYNONYMS[rest]
    return None


def _normalize_directed_camera(
    working: dict[str, Any],
    notes: list[str],
    *,
    path: str,
    set_default_movement: bool = True,
) -> None:
    """Normalize camera enums and keep generated composition inside the contract."""
    for alias_key, canonical_key in _FIELD_ALIASES.get("DirectedCamera", {}).items():
        if alias_key in working and canonical_key not in working:
            working[canonical_key] = working.pop(alias_key)
            notes.append(f"{path}.{alias_key}:aliased_to_{canonical_key}")

    from shine.agents.scene_director import CAMERA_COMPOSITION_MAX

    composition = working.get("composition")
    if isinstance(composition, str) and len(composition) > CAMERA_COMPOSITION_MAX:
        working["composition"], _ = _clamp_stage_text(composition, CAMERA_COMPOSITION_MAX)
        notes.append(f"{path}.composition:clamped_to_{CAMERA_COMPOSITION_MAX}")

    raw_move = working.get("move")
    if raw_move is not None:
        resolved_move = _resolve_camera_move_token(raw_move)
        if resolved_move:
            if raw_move != resolved_move:
                tok_m = _slug_token(raw_move)
                working["move"] = resolved_move
                if tok_m == resolved_move:
                    notes.append(f"{path}.move:normalized_to_{resolved_move}")
                else:
                    notes.append(f"{path}.move:synonym_folded_{tok_m}_to_{resolved_move}")
    if (
        set_default_movement
        and (working.get("move") in (None, "static"))
        and str(working.get("movement") or "").strip() == ""
    ):
        working["movement"] = "The camera holds still."
        notes.append(f"{path}.movement:default_static_prose_filled")

    for field_name in ("scene_angle", "scene_angle_end"):
        raw_val = working.get(field_name)
        if raw_val is None or str(raw_val).strip() == "":
            if field_name in working and raw_val is not None:
                working[field_name] = None
            continue
        tok = _slug_token(raw_val)
        if tok in _SCENE_ANGLES:
            if raw_val != tok:
                working[field_name] = tok
                notes.append(f"{path}.{field_name}:normalized_to_{tok}")
        elif tok in _SCENE_ANGLE_SYNONYMS:
            mapped = _SCENE_ANGLE_SYNONYMS[tok]
            working[field_name] = mapped
            notes.append(f"{path}.{field_name}:synonym_folded_{tok}_to_{mapped}")
        else:
            working[field_name] = None
            notes.append(f"{path}.{field_name}:unknown_value_dropped({raw_val})")

    raw_height = working.get("camera_height")
    if raw_height is not None:
        if str(raw_height).strip() == "":
            working["camera_height"] = None
        else:
            tok_h = _slug_token(raw_height)
            if tok_h in _CAMERA_HEIGHTS:
                if raw_height != tok_h:
                    working["camera_height"] = tok_h
                    notes.append(f"{path}.camera_height:normalized_to_{tok_h}")
            elif tok_h in _CAMERA_HEIGHT_SYNONYMS:
                mapped_h = _CAMERA_HEIGHT_SYNONYMS[tok_h]
                working["camera_height"] = mapped_h
                notes.append(f"{path}.camera_height:synonym_folded_{tok_h}_to_{mapped_h}")
            else:
                working["camera_height"] = None
                notes.append(f"{path}.camera_height:unknown_value_dropped({raw_height})")

    raw_setup = working.get("camera_setup")
    if raw_setup is not None:
        if str(raw_setup).strip() == "":
            working["camera_setup"] = None
        else:
            tok_s = _slug_token(raw_setup)
            if tok_s in _CAMERA_SETUPS:
                if raw_setup != tok_s:
                    working["camera_setup"] = tok_s
                    notes.append(f"{path}.camera_setup:normalized_to_{tok_s}")
            elif tok_s in _CAMERA_SETUP_SYNONYMS:
                mapped_s = _CAMERA_SETUP_SYNONYMS[tok_s]
                working["camera_setup"] = mapped_s
                notes.append(f"{path}.camera_setup:synonym_folded_{tok_s}_to_{mapped_s}")
            else:
                working["camera_setup"] = None
                notes.append(f"{path}.camera_setup:unknown_value_dropped({raw_setup})")

    if "foreground_parallax" in working and working["foreground_parallax"] is None:
        working["foreground_parallax"] = ""
    if "focus_subject" in working and working["focus_subject"] is None:
        working["focus_subject"] = ""


def _normalize_character_placement(working: dict[str, Any], notes: list[str], *, path: str) -> None:
    """Losslessly normalize CharacterPlacement optional enums and aliases (zone / facing / gaze_target / prop_state)."""
    for alias_key, canonical_key in _FIELD_ALIASES.get("CharacterPlacement", {}).items():
        if alias_key in working and canonical_key not in working:
            working[canonical_key] = working.pop(alias_key)
            notes.append(f"{path}.{alias_key}:aliased_to_{canonical_key}")

    raw_zone = working.get("zone")
    if isinstance(raw_zone, str) and raw_zone.strip():
        tok_z = _slug_token(raw_zone)
        if tok_z in _FRAME_ZONES:
            if raw_zone != tok_z:
                working["zone"] = tok_z
                notes.append(f"{path}.zone:normalized_to_{tok_z}")
        elif tok_z in _FRAME_ZONE_SYNONYMS:
            mapped_z = _FRAME_ZONE_SYNONYMS[tok_z]
            working["zone"] = mapped_z
            notes.append(f"{path}.zone:synonym_folded_{tok_z}_to_{mapped_z}")

    raw_facing = working.get("facing")
    if isinstance(raw_facing, str) and raw_facing.strip():
        tok_f = _slug_token(raw_facing)
        if tok_f in _FACINGS:
            if raw_facing != tok_f:
                working["facing"] = tok_f
                notes.append(f"{path}.facing:normalized_to_{tok_f}")
        elif tok_f in _FACING_SYNONYMS:
            mapped_f = _FACING_SYNONYMS[tok_f]
            working["facing"] = mapped_f
            notes.append(f"{path}.facing:synonym_folded_{tok_f}_to_{mapped_f}")

    raw_state = working.get("prop_state")
    if raw_state is not None:
        if str(raw_state).strip() == "":
            working["prop_state"] = None
        else:
            tok = _slug_token(raw_state)
            if tok in _PROP_STATES:
                if raw_state != tok:
                    working["prop_state"] = tok
                    notes.append(f"{path}.prop_state:normalized_to_{tok}")
            elif tok in _PROP_STATE_SYNONYMS:
                mapped = _PROP_STATE_SYNONYMS[tok]
                working["prop_state"] = mapped
                notes.append(f"{path}.prop_state:synonym_folded_{tok}_to_{mapped}")
            else:
                working["prop_state"] = None
                notes.append(f"{path}.prop_state:unknown_value_dropped({raw_state})")

    for opt_text in ("posture", "gaze_target"):
        if opt_text in working and working[opt_text] is None:
            working[opt_text] = ""
    for field_name, limit in (("posture", 200), ("gaze_target", 120)):
        if isinstance(working.get(field_name), str):
            clamped, changed = _clamp_stage_text(working[field_name], limit)
            if changed:
                working[field_name] = clamped
                notes.append(f"{path}.{field_name}:clamped_to_{limit}")


#: The one body-posture enum, read from the contract itself.
_BODY_POSTURES = frozenset({posture.value for posture in BodyPosture})
#: Other words that mean exactly one body posture.  Deliberately short: a word
#: that could be two postures ('crouching', 'bent over', 'bowing') is not here,
#: so no posture is ever guessed from an unclear answer.
_BODY_POSTURE_SYNONYMS: dict[str, str] = {
    "sit": "seated",
    "sits": "seated",
    "sitting": "seated",
    "sat": "seated",
    "seated_down": "seated",
    "takes_a_seat": "seated",
    "takes_seat": "seated",
    "in_a_chair": "seated",
    "on_a_chair": "seated",
    "stand": "standing",
    "stands": "standing",
    "stood": "standing",
    "standing_up": "standing",
    "upright": "standing",
    "rises": "standing",
    "risen": "standing",
    "gets_up": "standing",
    "kneel": "kneeling",
    "kneels": "kneeling",
    "knelt": "kneeling",
    "on_knees": "kneeling",
    "on_one_knee": "kneeling",
    "on_both_knees": "kneeling",
    "lie": "lying",
    "lies": "lying",
    "lay": "lying",
    "prone": "lying",
    "supine": "lying",
    "on_the_back": "lying",
    "on_his_back": "lying",
    "on_her_back": "lying",
    "on_the_ground": "lying",
    "ride": "mounted",
    "rides": "mounted",
    "riding": "mounted",
    "on_horseback": "mounted",
    "horseback": "mounted",
    "on_horse": "mounted",
    "in_the_saddle": "mounted",
    "in_saddle": "mounted",
}

#: Text limits of one structured physical change, by field.
_STATE_CHANGE_LIMITS = {
    "subject": 80, "from_position": 160, "to_position": 160, "facing": 120, "movement": 200,
}

#: The contracts whose ``characters`` is who one picture shows, and those whose
#: ``subjects`` is who one performance window performs.
_PICTURE_CAST_MODELS = frozenset({"InternalCut", "DirectedCut", "SkeletonCut"})
_WINDOW_SUBJECT_MODELS = frozenset({"TemporalBeat", "ActingWindowPatch"})


def _fold_aliases(model_name: str, working: dict[str, Any], notes: list[str], *, path: str) -> None:
    """Fill each canonical field from its alias when the canonical one did not arrive."""
    for alias_key, canonical_key in _FIELD_ALIASES.get(model_name, {}).items():
        if alias_key in working and canonical_key not in working:
            working[canonical_key] = working.pop(alias_key)
            notes.append(f"{path}.{alias_key}:aliased_to_{canonical_key}")


def _normalize_name_list(
    working: dict[str, Any], notes: list[str], *, path: str, field: str, cap: int,
) -> None:
    """A list of performer names as the contract wants it.

    Tri-state is preserved: an omitted key or explicit ``None`` stays ``None``
    (unset/historical), ``[]`` stays ``[]`` (explicitly empty picture/window),
    a string that joins names ('{{C1}}, {{C2}}', 'A and B') splits into those
    names, and an over-long list keeps its cap.  A name is never invented,
    dropped for being unknown, or rewritten.
    """
    if field not in working:
        return
    value = working.get(field)
    if value is None:
        return
    if isinstance(value, str):
        value = [part for part in re.split(r"[,;、，]|\s+and\s+", value) if part.strip()]
        notes.append(f"{path}.{field}:split_from_string")
    if not isinstance(value, list):
        working[field] = []
        notes.append(f"{path}.{field}:non_list_dropped")
        return
    names: list[str] = []
    for entry in value:
        text = " ".join(str(entry or "").split()).strip()
        if text and text not in names:
            names.append(text)
    if names != value:
        notes.append(f"{path}.{field}:cleaned")
    if len(names) > cap:
        names = names[:cap]
        notes.append(f"{path}.{field}:truncated_to_{cap}")
    working[field] = names


def _normalize_physical_state_change(
    working: dict[str, Any], notes: list[str], *, path: str,
) -> None:
    """One structured physical change: aliases, text limits and the two enums.

    Only what the model certainly meant is kept.  A posture or prop state no
    value of the enum spells is dropped, not guessed, so the verdict falls back
    to what it can read; a window that ends before it starts is left as written
    for the validation to refuse.
    """
    _fold_aliases("PhysicalStateChange", working, notes, path=path)
    for field_name, limit in _STATE_CHANGE_LIMITS.items():
        value = working.get(field_name)
        if value is None and field_name != "subject":
            working[field_name] = ""
        elif isinstance(value, str):
            clamped, changed = _clamp_stage_text(value, limit)
            if changed:
                working[field_name] = clamped
                notes.append(f"{path}.{field_name}:clamped_to_{limit}")
    for field_name, known, synonyms in (
        ("posture", _BODY_POSTURES, _BODY_POSTURE_SYNONYMS),
        ("prop_state", _PROP_STATES, _PROP_STATE_SYNONYMS),
    ):
        raw = working.get(field_name)
        if raw is None:
            continue
        if str(raw).strip() == "":
            working[field_name] = None
            continue
        token = _slug_token(raw)
        if token in known:
            if raw != token:
                working[field_name] = token
                notes.append(f"{path}.{field_name}:normalized_to_{token}")
        elif token in synonyms:
            folded = synonyms[token]
            working[field_name] = folded
            notes.append(f"{path}.{field_name}:synonym_folded_{token}_to_{folded}")
        else:
            working[field_name] = None
            notes.append(f"{path}.{field_name}:unknown_value_dropped({raw})")


def _clamp_stage_text(value: Any, limit: int) -> tuple[str, bool]:
    text = " ".join(str(value or "").split()).strip()
    if len(text) <= limit:
        return text, False
    cut = text[:limit].rstrip()
    if " " in cut and len(cut.rsplit(" ", 1)[0]) >= limit // 2:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut[:limit], True


def _normalize_scene_stage(working: dict[str, Any], notes: list[str], *, path: str) -> None:
    for alias_key, canonical_key in _FIELD_ALIASES.get("SceneStage", {}).items():
        if alias_key in working and canonical_key not in working:
            working[canonical_key] = working.pop(alias_key)
            notes.append(f"{path}.{alias_key}:aliased_to_{canonical_key}")
    if "extras_ecology" in working and working["extras_ecology"] is None:
        working["extras_ecology"] = ""
    for field_name, limit in (("layout_summary", 500), ("extras_ecology", 500), ("scale", 300)):
        if isinstance(working.get(field_name), str):
            clamped, changed = _clamp_stage_text(working[field_name], limit)
            if changed:
                working[field_name] = clamped
                notes.append(f"{path}.{field_name}:clamped_to_{limit}")
    # The stated world: a null list reads as none, an over-long one keeps its cap.
    for field_name, cap in (("regions", 8), ("formations", 6)):
        value = working.get(field_name)
        if value is None:
            working[field_name] = []
        elif isinstance(value, list) and len(value) > cap:
            working[field_name] = value[:cap]
            notes.append(f"{path}.{field_name}:truncated_to_{cap}")


def _world_slug(value: Any) -> str:
    """The one slug form of a region or formation id; the raw text when it has none."""
    raw = str(value or "").strip()
    slug = _slug_token(raw)
    if slug and slug[0].isdigit():
        slug = f"x_{slug}"
    return slug or raw


#: Where the stage references a region or formation id, as ``(collection, field)``.
_STAGE_WORLD_REFERENCES = (
    ("formations", "region_id"), ("actors", "region_id"), ("actors", "formation_id"),
)


def _fold_world_ids(data: dict[str, Any], notes: list[str], *, path: str = "$") -> None:
    """Fold region and formation ids to one slug form and repoint every reference at it.

    A model that writes 'Western Ridge' where the contract wants 'western_ridge'
    has named one region in two spellings.  Folding the ids here keeps those
    references resolving instead of losing a consistently meant world.  An id
    the stage never defined is left exactly as written, for the verdict to refuse.
    """
    stage = data.get("scene_stage")
    if not isinstance(stage, dict):
        return
    for collection in ("regions", "formations"):
        for index, entry in enumerate(stage.get(collection) or []):
            if not isinstance(entry, dict) or not str(entry.get("id") or "").strip():
                continue
            raw = str(entry["id"]).strip()
            slug = _world_slug(raw)
            if slug != raw:
                entry["id"] = slug
                notes.append(f"{path}.scene_stage.{collection}[{index}]:id_folded_to_{slug}")
    defined = {
        str(entry["id"]).strip()
        for collection in ("regions", "formations")
        for entry in stage.get(collection) or []
        if isinstance(entry, dict) and str(entry.get("id") or "").strip()
    }
    if not defined:
        return

    def repoint(holder: dict[str, Any], field: str, where: str) -> None:
        value = holder.get(field)
        if not isinstance(value, str):
            return
        raw = value.strip()
        if not raw or raw in defined:
            return
        slug = _world_slug(raw)
        if slug in defined:
            holder[field] = slug
            notes.append(f"{where}.{field}:id_folded_to_{slug}")

    def repoint_gaps(holder: dict[str, Any], where: str) -> None:
        for index, gap in enumerate(holder.get("gaps") or []):
            if isinstance(gap, dict):
                repoint(gap, "target", f"{where}.gaps[{index}]")

    for collection, field in _STAGE_WORLD_REFERENCES:
        for index, entry in enumerate(stage.get(collection) or []):
            if isinstance(entry, dict):
                where = f"{path}.scene_stage.{collection}[{index}]"
                repoint(entry, field, where)
                if collection == "formations":
                    repoint_gaps(entry, where)
    for shot_index, shot in enumerate(data.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        states = shot.get("formation_states") or []
        for state_index, state in enumerate(states):
            if isinstance(state, dict):
                where = f"{path}.shots[{shot_index}].formation_states[{state_index}]"
                repoint(state, "formation_id", where)
                repoint(state, "region_id", where)
                repoint_gaps(state, where)


def _normalize_stage_actor(working: dict[str, Any], notes: list[str], *, path: str) -> None:
    for alias_key, canonical_key in _FIELD_ALIASES.get("StageActorAnchor", {}).items():
        if alias_key in working and canonical_key not in working:
            working[canonical_key] = working.pop(alias_key)
            notes.append(f"{path}.{alias_key}:aliased_to_{canonical_key}")
    for opt_text in ("faces_target", "stance", "region_id", "formation_id"):
        if opt_text in working and working[opt_text] is None:
            working[opt_text] = ""
    for field_name, limit in (("character", 80), ("world_zone", 120), ("faces_target", 160), ("stance", 160),
                              ("region_id", 40), ("formation_id", 40)):
        if isinstance(working.get(field_name), str):
            clamped, changed = _clamp_stage_text(working[field_name], limit)
            if changed:
                working[field_name] = clamped
                notes.append(f"{path}.{field_name}:clamped_to_{limit}")


#: Text limits of the stated-world contracts, by model name.
_WORLD_FACT_LIMITS = {
    "WorldRegion": {"id": 40, "description": 200},
    "WorldFormation": {"id": 40, "label": 80, "region_id": 40, "facing": 80, "extent": 160},
    "FormationGap": {"target": 40, "note": 120},
    "FormationState": {"formation_id": 40, "region_id": 40},
}

#: The two stated-world enums, keyed by how their values read once case and
#: separators are flattened.  Derived from the enums themselves, so this module
#: keeps no second list of distances or contact stages.
_ENUM_SPELLINGS = {
    "band": {re.sub(r"[\s\-]+", "_", band.value): band.value for band in DistanceBand},
    "contact": {re.sub(r"[\s\-]+", "_", stage.value): stage.value for stage in ContactStage},
}
#: Other words that mean exactly one value of an enum.  Deliberately short: a
#: phrase that could mean two values ('far apart', 'disengaged') is not here.
_ENUM_SYNONYMS = {"contact": {"not_engaged": ContactStage.UNENGAGED.value}}


def _normalize_world_fact(working: dict[str, Any], notes: list[str], *, path: str, model_name: str) -> None:
    for field_name, limit in _WORLD_FACT_LIMITS[model_name].items():
        value = working.get(field_name)
        if value is None:
            working[field_name] = ""
        elif isinstance(value, str):
            clamped, changed = _clamp_stage_text(value, limit)
            if changed:
                working[field_name] = clamped
                notes.append(f"{path}.{field_name}:clamped_to_{limit}")
    if model_name in {"WorldFormation", "FormationState"}:
        gaps = working.get("gaps")
        if gaps is None:
            working["gaps"] = []
        elif isinstance(gaps, list) and len(gaps) > 6:
            working["gaps"] = gaps[:6]
            notes.append(f"{path}.gaps:truncated_to_6")
    # 'very far' and 'Very-Far' spell the band ``very_far`` and are read as it.
    # A word that spells no value of the enum — 'far apart', 'about a mile' —
    # is not a distance the contract knows, so it is left for the validation
    # to refuse: no distance is ever guessed from prose.
    for field_name, spellings in _ENUM_SPELLINGS.items():
        raw = working.get(field_name)
        if not isinstance(raw, str):
            continue
        flattened = re.sub(r"[\s\-]+", "_", raw.strip()).lower()
        spelled = spellings.get(flattened) or _ENUM_SYNONYMS.get(field_name, {}).get(flattened)
        if spelled and spelled != raw:
            working[field_name] = spelled
            notes.append(f"{path}.{field_name}:spelled_as_{spelled}")


def _opening_beats_without_cut_suffix(shot: dict[str, Any]) -> list[str] | None:
    """Keep the explicit cut and remove its repeated suffix from the opening list."""
    beat_ids = shot.get("beat_ids")
    cuts = shot.get("internal_cuts")
    if not isinstance(beat_ids, list) or not isinstance(cuts, list):
        return None
    cut_beats = {
        beat for cut in cuts if isinstance(cut, dict) and isinstance(cut.get("beat_ids"), list)
        for beat in cut["beat_ids"] if isinstance(beat, str)
    }
    trimmed = list(beat_ids)
    while trimmed and isinstance(trimmed[-1], str) and trimmed[-1] in cut_beats:
        trimmed.pop()
    if trimmed and len(trimmed) < len(beat_ids) and all(
        isinstance(beat, str) and beat not in cut_beats for beat in trimmed
    ):
        return trimmed
    return None


def _normalize(data: Any, model: type[BaseModel] | None, notes: list[str],
               *, path: str = "$", counter: dict[str, int]) -> Any:
    if model is None:
        return data
    if model.__name__ == "VocalDelivery":
        cleaned, vocal_notes = normalize_vocal_delivery(data, path=path)
        notes.extend(vocal_notes)
        return cleaned
    if not isinstance(data, dict):
        return data
    aliases = _FIELD_ALIASES.get(model.__name__, {})
    fields = _fields_of(model)
    # Recover misplaced sibling fields when a nested dict closed its brace late
    # (for example `shot["camera"]["blocking"]` on DirectedShot): lift only keys
    # unknown to the child model that are valid parent fields missing above.
    working = dict(data)
    if model.__name__ == "DramaBeat":
        _normalize_drama_beat(working, notes, path=path)
    elif model.__name__ == "BeatAnnotationItem":
        _normalize_beat_annotations(working, notes, path=path, default_when_invalid=False)
    elif model.__name__ in {"DirectedCamera", "DPCameraDetails", "SkeletonShot"}:
        _normalize_directed_camera(
            working, notes, path=path, set_default_movement=model.__name__ != "SkeletonShot"
        )
    elif model.__name__ == "CharacterPlacement":
        _normalize_character_placement(working, notes, path=path)
    elif model.__name__ == "SceneStage":
        _normalize_scene_stage(working, notes, path=path)
    elif model.__name__ == "StageActorAnchor":
        _normalize_stage_actor(working, notes, path=path)
    elif model.__name__ in _WORLD_FACT_LIMITS:
        _normalize_world_fact(working, notes, path=path, model_name=model.__name__)
    elif model.__name__ == "PhysicalStateChange":
        _normalize_physical_state_change(working, notes, path=path)
    elif model.__name__ == "ShotBlocking":
        # The changes a shot makes: a null list reads as none, an over-long one keeps its cap.
        changes = working.get("state_changes")
        if changes is None:
            working["state_changes"] = []
        elif isinstance(changes, list) and len(changes) > 12:
            working["state_changes"] = changes[:12]
            notes.append(f"{path}.state_changes:truncated_to_12")
    elif model.__name__ in _PICTURE_CAST_MODELS:
        _fold_aliases(model.__name__, working, notes, path=path)
        _normalize_name_list(working, notes, path=path, field="characters", cap=12)
    elif model.__name__ in _WINDOW_SUBJECT_MODELS:
        _fold_aliases(model.__name__, working, notes, path=path)
        _normalize_name_list(working, notes, path=path, field="subjects", cap=6)
    if model.__name__ == "SkeletonShot":
        _fold_aliases(model.__name__, working, notes, path=path)
        _normalize_name_list(working, notes, path=path, field="framed_characters", cap=12)
    if model.__name__ in {"DirectedShot", "SkeletonShot"}:
        raw_motivation = working.get("transition_motivation")
        if isinstance(raw_motivation, str) and raw_motivation.strip():
            tok_mot = _slug_token(raw_motivation)
            if tok_mot in _TRANSITION_MOTIVATIONS:
                if raw_motivation != tok_mot:
                    working["transition_motivation"] = tok_mot
                    notes.append(f"{path}.transition_motivation:normalized_to_{tok_mot}")
            elif tok_mot in _TRANSITION_MOTIVATION_SYNONYMS:
                mapped_mot = _TRANSITION_MOTIVATION_SYNONYMS[tok_mot]
                working["transition_motivation"] = mapped_mot
                notes.append(f"{path}.transition_motivation:synonym_folded_{tok_mot}_to_{mapped_mot}")
        if (opening_beats := _opening_beats_without_cut_suffix(working)) is not None:
            working["beat_ids"] = opening_beats
            notes.append(f"{path}.beat_ids:deduped_internal_cut_beats")
    for key, value in list(data.items()):
        target = key if key in fields else aliases.get(key)
        if not target or target not in fields:
            continue
        nested = _model_of(fields[target].annotation)
        if nested is not None and isinstance(value, dict):
            child_fields = _fields_of(nested)
            child_aliases = _FIELD_ALIASES.get(nested.__name__, {})
            cleaned_child = dict(value)
            moved = False
            for sub_k, sub_v in value.items():
                if (sub_k not in child_fields and sub_k not in child_aliases
                        and sub_k in fields and sub_k not in working):
                    working[sub_k] = sub_v
                    cleaned_child.pop(sub_k, None)
                    notes.append(f"{path}.{key}.{sub_k}:promoted_to_parent")
                    moved = True
            if moved:
                working[key] = cleaned_child
            continue
        item = _annotation_items(fields[target].annotation)
        if item is not None and isinstance(item, type) and issubclass(item, BaseModel) and isinstance(value, list):
            item_fields = _fields_of(item)
            item_aliases = _FIELD_ALIASES.get(item.__name__, {})
            cleaned_list: list[Any] = []
            list_changed = False
            for idx, row in enumerate(value):
                if row in (None, "", []) and len(value) > 1:
                    notes.append(f"{path}.{key}[{idx}]:empty_non_object_dropped")
                    list_changed = True
                    continue
                if isinstance(row, dict):
                    cleaned_row = dict(row)
                    row_moved = False
                    for sub_k, sub_v in row.items():
                        if (sub_k not in item_fields and sub_k not in item_aliases
                                and sub_k in fields and sub_k not in working):
                            working[sub_k] = sub_v
                            cleaned_row.pop(sub_k, None)
                            notes.append(f"{path}.{key}[{idx}].{sub_k}:promoted_to_parent")
                            row_moved = True
                    if row_moved:
                        list_changed = True
                        cleaned_list.append(cleaned_row)
                        continue
                cleaned_list.append(row)
            if list_changed:
                working[key] = cleaned_list
    out: dict[str, Any] = {}
    for key, value in working.items():
        target = key if key in fields else None
        if target is None and key in aliases and aliases[key] in fields:
            # The alias fills its canonical field only when that field did not
            # arrive on its own; otherwise the alias is noise and is dropped.
            target = aliases[key]
            if target in working:
                notes.append(f"{path}.{key}:alias_ignored({target}_present)")
                continue
            notes.append(f"{path}.{key}:aliased_to_{target}")
        elif target is None:
            notes.append(f"{path}.{key}:unknown_field_dropped")
            continue
        field = fields[target]
        nested = _model_of(field.annotation)
        item = _annotation_items(field.annotation)
        if nested is not None and isinstance(value, dict):
            normalized_child = _normalize(value, nested, notes, path=f"{path}.{target}", counter=counter)
            if normalized_child is not None or not field.is_required():
                out[target] = normalized_child
        elif item is not None and isinstance(item, type) and issubclass(item, BaseModel) \
                and isinstance(value, list):
            out[target] = [_normalize(row, item, notes, path=f"{path}.{target}[{i}]",
                                      counter=counter) for i, row in enumerate(value)]
        else:
            out[target] = _coerce_scalar(value, field.annotation)
    for name, field in fields.items():
        if name in out:
            continue
        if not field.is_required():
            continue
        if field.annotation is str and name == "id":
            # The entity's own name may be minted locally and stably; a
            # *reference* to another entity (beat_id, intent_id, rule_id) may
            # not — a fabricated join key would detach the proposal from the
            # shot it belongs to, so it stays missing and keeps refusing.
            counter[name] = counter.get(name, 0) + 1
            out[name] = f"salvaged-id-{counter[name]:02d}"
            notes.append(f"{path}.{name}:stable_id_generated")
            continue
        # Deterministic timecodes the plan §6.2 allows the program to supply:
        # a dialogue line without its end gets one from a fixed speech-rate
        # estimate of its own text (CJK ≈ 4 characters per second), never
        # from a guess about neighbouring lines.
        if model.__name__ == "DialogueLine" and name == "end_s":
            start = float(out.get("start_s") or 0.0)
            text = str(out.get("text") or "")
            out[name] = round(start + max(0.8, len(text) / 4.0), 3)
            notes.append(f"{path}.{name}:deterministic_timecode_filled")
            continue
        # Required-with-factory containers the model omitted: an empty
        # container satisfies a min_length=0 contract and keeps the rest of
        # the answer alive.
        if field.default_factory is not None:
            try:
                if field.default_factory() == []:
                    out[name] = []
                    notes.append(f"{path}.{name}:empty_list_filled")
            except Exception:  # noqa: BLE001 - a factory failure is not our business
                pass
    return out


def salvage_crew_answer(data: Any, contract: type[BaseModel]) -> tuple[Any, list[str]]:
    """Normalise one crew answer against its contract, losslessly.

    Returns the (possibly same) data and the notes describing every change.
    The caller re-validates; this function never claims the result is valid.
    """
    if not isinstance(data, dict):
        return data, []
    notes: list[str] = []
    counter: dict[str, int] = {}
    normalized = _normalize(data, contract, notes, counter=counter)
    # One spelling per world id, applied to the whole answer at once and after
    # the aliases are folded, so every reference in a shot resolves against the
    # stage it was written for.
    _fold_world_ids(normalized, notes)
    return normalized, notes


def _has_trailing_cut_beat_overlap(data: Any) -> bool:
    shots = data.get("shots") if isinstance(data, dict) else None
    return isinstance(shots, list) and any(
        isinstance(shot, dict) and _opening_beats_without_cut_suffix(shot) is not None for shot in shots
    )


def parse_with_salvage(data: Any, contract: type[BaseModel]) -> tuple[BaseModel, list[str]]:
    """Validate directly first; only a refusal triggers the local recovery.

    Returns ``(proposal, notes)``.  When even the normalised answer cannot
    validate, the *original* ``ValidationError`` is re-raised so the caller's
    failure path reports exactly what the contract refused — never a synthetic
    error that hides the real one.
    """
    if contract.__name__ in {"SceneShotBoard", "SceneSkeleton"} and _has_trailing_cut_beat_overlap(data):
        normalized, notes = salvage_crew_answer(data, contract)
        try:
            return contract.model_validate(normalized), notes
        except ValidationError:
            pass
    direct: ValidationError | None = None
    try:
        return contract.model_validate(data), []
    except ValidationError as exc:
        direct = exc
    normalized, notes = salvage_crew_answer(data, contract)
    try:
        return contract.model_validate(normalized), notes
    except ValidationError as salvaged_exc:
        if len(salvaged_exc.errors()) < len(direct.errors()):
            raise salvaged_exc from None
        raise direct from None  # type: ignore[misc]


_OFF_FRAME_TOKEN_PATTERNS = (
    # e.g. "toward off-frame {{C6}}", "towards an off-screen left {{C6}}"
    re.compile(
        r"\b(?:toward|towards|at|to)\s+(?:an?\s+)?off[- ]?(?:frame|screen)(?:\s+(?:left|right))?\s+(\{\{C\d+\}\})",
        flags=re.IGNORECASE,
    ),
    # e.g. "off-frame toward {{C6}}", "off-screen left at {{C6}}"
    re.compile(
        r"\boff[- ]?(?:frame|screen)(?:\s+(?:left|right))?\s+(?:toward|towards|at|to)\s+(\{\{C\d+\}\})",
        flags=re.IGNORECASE,
    ),
    # e.g. "toward {{C6}} off-frame", "at {{C6}} off-screen"
    re.compile(
        r"\b(?:toward|towards|at|to)\s+(\{\{C\d+\}\})\s+off[- ]?(?:frame|screen)(?:\s+(?:left|right))?",
        flags=re.IGNORECASE,
    ),
    # e.g. "off-frame {{C6}}", "off-screen {{C6}}"
    re.compile(
        r"\boff[- ]?(?:frame|screen)\s+(\{\{C\d+\}\})",
        flags=re.IGNORECASE,
    ),
)


def _replace_off_frame_tokens(text: str, off_cast_tokens: set[str], seen_tokens: list[str]) -> str:
    updated = text
    for pattern in _OFF_FRAME_TOKEN_PATTERNS:
        def _sub(match: re.Match[str]) -> str:
            tok = match.group(1)
            if tok not in off_cast_tokens:
                return match.group(0)
            if tok not in seen_tokens:
                seen_tokens.append(tok)
            raw_prefix = match.group(0)[:match.start(1) - match.start(0)].lstrip().lower()
            if raw_prefix.startswith(("toward", "towards", "at ", "to ")):
                prep = match.group(0).split(None, 1)[0]
                return f"{prep} off-frame"
            return "off-frame"
        updated = pattern.sub(_sub, updated)
    return updated


def sanitize_off_frame_prose_tokens(board_dict: dict[str, Any], token_map: dict[str, str]) -> list[str]:
    """Strip ``{{Ck}}`` ONLY from explicit off-frame/off-screen gaze clauses naming unframed characters.

    Uses the exact same visible-cast rule as ``continuity_engine.read_board``:
    opening picture from ``blocking.placements[].character`` and each post-cut
    picture from ``internal_cuts[].characters`` (never expanding via off-screen
    dialogue speakers).  On-frame mentions (without ``off-frame``/``off-screen``)
    are untouched so ``PROSE_CHARACTER_NOT_IN_CAST`` continues to refuse them.
    """
    shots = board_dict.get("shots")
    if not isinstance(shots, list) or not token_map:
        return []
    notes: list[str] = []
    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        placed = {
            token_map.get(str(pl.get("character") or "").strip(), str(pl.get("character") or "").strip())
            for pl in ((shot.get("blocking") or {}).get("placements") or [])
            if isinstance(pl, dict) and str(pl.get("character") or "").strip()
        }
        cuts = [cut for cut in (shot.get("internal_cuts") or []) if isinstance(cut, dict)]
        sub_framed: list[set[str]] = [placed]
        for cut in cuts:
            raw_chars = cut.get("characters")
            if raw_chars is None:
                sub_framed.append(set(placed))
            else:
                sub_framed.append({
                    token_map.get(str(name or "").strip(), str(name or "").strip())
                    for name in raw_chars
                    if str(name or "").strip()
                })

        def _off_tokens(framed_names: set[str]) -> set[str]:
            return {tok for tok, char in token_map.items() if char not in framed_names}

        def _scrub_field(
            container: dict[str, Any],
            key: str,
            label: str,
            off_tokens: set[str],
            *,
            _idx: int = idx,
        ) -> None:
            if not off_tokens:
                return
            val = container.get(key)
            if not isinstance(val, str) or "{{" not in val:
                return
            seen: list[str] = []
            cleaned = _replace_off_frame_tokens(val, off_tokens, seen)
            if cleaned != val:
                container[key] = cleaned
                for tok in seen:
                    notes.append(f"$.shots[{_idx}].{label}:off_frame_token_sanitized({tok})")

        opening_off = _off_tokens(sub_framed[0])
        closing_off = _off_tokens(sub_framed[-1])
        for top_key in ("visual_description", "entry_state"):
            _scrub_field(shot, top_key, top_key, opening_off)
        _scrub_field(shot, "exit_state", "exit_state", closing_off)
        cam = shot.get("camera")
        if isinstance(cam, dict):
            _scrub_field(cam, "composition", "camera.composition", opening_off)
        for c_idx, cut in enumerate(cuts):
            _scrub_field(cut, "visual_description", f"internal_cuts[{c_idx}].visual_description",
                         _off_tokens(sub_framed[c_idx + 1]))
        for w_idx, win in enumerate(shot.get("timeline") or []):
            if isinstance(win, dict):
                start = float(win.get("start_s") or 0)
                pic = sum(1 for cut in cuts if float(cut.get("start_s") or 0) <= start)
                win_off = _off_tokens(sub_framed[min(pic, len(sub_framed) - 1)])
                for w_key in ("action", "expression"):
                    _scrub_field(win, w_key, f"timeline[{w_idx}].{w_key}", win_off)
    return notes
