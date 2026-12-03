"""The one continuity verdict of a storyboard (V4).

Before V4 the continuity of a storyboard was the opinion of one more model
call: it read the plan's prose and reported what it believed contradicted.
Prose cannot be checked, so its findings were arbitrated by another call and
repaired by four more.  A storyboard that states its facts can be checked:
which beat a shot covers, who stands where and which way they face, when every
line is spoken and why the camera moves.

This module is that check.  It calls no model, opens no database and writes
nothing: every function reads a shot board and the drama scene it was shot
from as plain dicts, and returns what is refused, what is only reported and
what the server decides.

What it refuses, each by name so the retry is told what to repair:

* a spoken line that is not the scene's own word for word, said by its own
  speaker, in order and exactly once — nothing is invented, dropped or
  reordered, so there is no hallucinated line and no narration the scene
  never wrote;
* a line that does not fit the sub-shot that performs it, overlaps another,
  or is too fast to say at a natural pace;
* a drama beat no shot covers, or two shots cover;
* a performer placed in a shot whose beats never show them;
* a shot staged somewhere other than the scene's one place;
* an internal cut outside its window, or more than one in a segment;
* a camera move without a motive, prose that disagrees with the move, or a
  crane / orbit / zoom crammed into a two-beat segment;
* the 180-degree axis: a left-right order flipped, or a performer facing away
  from the person the axis puts on their other side.

What it decides: the boundary of every shot.  The director states only the
dramatic reason (``transition_motivation``); the mode — ``cut`` or
``last_frame`` — follows from that reason and from whether an earlier shot of
the same episode exists.  A scene's or an episode's first shot therefore can
never inherit another place's last frame.

What it only reports: a prop that appears from nowhere in a continued take, a
shot so full of speech that nobody breathes, a silent shot with a physical
action nobody wrote a sound for, and an army described without its scale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Literal

from shine.asset_identity import split_character_names
from shine.h3.narrator import is_narrator_speaker
from shine.literary.drama import spoken_seconds

#: Each sub-shot of a segment gets at least this long: a cut that leaves less
#: gives the renderer no readable image on either side of it.
MIN_SUB_SHOT_SECONDS = 2.0
#: A line may be delivered a little faster than its natural pace, not much.
FASTEST_SPEECH_RATIO = 0.75
#: Above this share of a shot taken by speech, the shot has no room to breathe.
WALL_TO_WALL_SPEECH = 0.85
#: Minimum silent breathing tail after a shot's final spoken line so H3 never cuts mid-syllable.
MIN_DIALOGUE_END_TAIL_S = 0.5

#: The dramatic reasons a shot continues the take of the shot before it.
CONTINUE_MOTIVATIONS = frozenset({"continuous_action", "emotional_hold"})
#: The only reasons a shot may start on a new spatial arrangement.
BREAK_MOTIVATIONS = frozenset({"time_or_space_jump", "establishing_reset", "match_on_action"})

CAMERA_MOVES = (
    "static", "push_in", "pull_back", "pan", "tilt", "track", "handheld",
    "crane", "orbit", "zoom", "whip_pan",
)
#: Moves too large to sit inside a segment that is already two shots.
BIG_MOVES_IN_CUT_SEGMENT = frozenset({"crane", "orbit", "zoom", "whip_pan"})
#: The word a shot's movement prose must contain for the move it declares.
_MOVE_WORDS = {
    "static": (
        "static", "still", "locked", "fixed", "held", "holds", "hold",
        "steady", "immobile", "stationary", "motionless", "unmoving",
        "no movement", "no motion", "does not move", "doesn't move",
    ),
    "push_in": ("push",), "pull_back": ("pull",), "pan": ("pan",), "tilt": ("tilt",),
    "track": ("track", "dolly", "trucking", "following"),
    "handheld": ("handheld", "hand-held"), "crane": ("crane", "jib"),
    "orbit": ("orbit", "arc", "circl"), "zoom": ("zoom",), "whip_pan": ("whip",),
}
_SIDE = {"left": -1, "center": 0, "right": 1}
_DEPTH_RANK = {"fg": 0, "mg": 1, "bg": 2}
_FRONT_FACINGS = frozenset({"facing_camera", "three_quarter_left", "three_quarter_right"})
_CONFRONTATION_PROSE_RE = re.compile(
    r"\b(?:confront\w*|stand[- ]?off|face[- ]to[- ]face|facing\s+off|face\s+off|"
    r"face\s+each\s+other|oppos(?:e|ing)\s+(?:force|army|ranks|rider|warrior|foe|rival|side|line)|"
    r"rival\w*|adversar\w*|charg(?:e|es|ing)|"
    r"clash\w*|collid\w*|duel\w*|parry\w*|block(?:s|ing)?\s+(?:the\s+)?(?:strike|blow|blade|sword|attack|charge|thrust)|"
    r"lock(?:s|ing|ed)?\s+blades?|"
    r"blade[- ]to[- ]blade|melee|skirmish|square\s+off|deadlock|"
    r"rush(?:es|ing)?\s+toward|gallop\w*\s+toward|surge\w*\s+forward|"
    r"advanc\w*\s+toward|intercept\w*|lung\w*|interrogat\w*|quarrel\w*)\b"
    r"|(?:对峙|对视|对望|对撞|冲锋|迎战|迎敌|交锋|厮杀|格挡|相抵|相击|逼近|质问|逼问|争执|剑拔弩张)",
    flags=re.IGNORECASE,
)
#: The way a performer faces when they look away from the person the axis puts
#: on their other side.
_FACING_LEFT = frozenset({"facing_left", "three_quarter_left"})
_FACING_RIGHT = frozenset({"facing_right", "three_quarter_right"})

_CHAR_TOKEN_RE = re.compile(r"\{\{C\d+\}\}")
_MULTI_PERSON_PHRASE_RE = re.compile(
    r"\b(?:two[- ]shot|both figures|both characters|both performers|two people|the pair|opposite each other)\b",
    flags=re.IGNORECASE,
)
_EXPLICIT_MAN_RE = re.compile(
    r"\b(?:the|a)\s+(?:seated\s+|standing\s+|entering\s+|incoming\s+|lone\s+|young\s+|older\s+)?man\b",
    flags=re.IGNORECASE,
)
_EXPLICIT_WOMAN_RE = re.compile(
    r"\b(?:the|a)\s+(?:seated\s+|standing\s+|entering\s+|incoming\s+|lone\s+|young\s+|older\s+)?woman\b",
    flags=re.IGNORECASE,
)


def normalised_dialogue(text: str) -> str:
    """Typography-insensitive form of a line: whitespace and ellipsis/dash
    variants carry no content, so a faithful copy must not fail on them."""
    text = re.sub(r"\s+", "", text or "")
    text = text.replace("……", "…").replace("...", "…")
    text = text.replace("——", "—").replace("--", "—")
    return text


def beat_id(position: int) -> str:
    """The id of a scene's beat: its 1-based place in the scene script."""
    return f"B{position}"


@dataclass
class BoardVerdict:
    """What a shot board is refused for, what is only reported, and what follows.

    ``refusals`` are the gate: any one of them sends the board back to the
    director.  ``warnings`` never block and are stored with the board.
    ``cast`` and ``boundaries`` are what the server decides rather than the
    model: the people of every shot (read from its beats) and how each shot
    joins the one before it.
    """

    refusals: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    cast: dict[str, list[str]] = field(default_factory=dict)
    boundaries: list[dict[str, str]] = field(default_factory=list)
    #: The shots exactly as the verdict judged them, boundaries decided, so a
    #: landing reads the same views instead of reading the board again.
    views: list[ShotView] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return not self.refusals

    def first_code(self) -> str | None:
        return self.refusals[0]["code"] if self.refusals else None


# --- Reading the board ----------------------------------------------------------


def scene_beats(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """The scene's beats with the ids the board refers to, their people and lines."""
    beats = []
    for position, beat in enumerate(scene.get("beats") or [], start=1):
        if not isinstance(beat, dict):
            continue
        beats.append({
            "id": beat_id(position),
            "characters": [name for entry in beat.get("characters") or []
                           for name in split_character_names(str(entry)) if name],
            "lines": [{"speaker": str(line.get("speaker") or "").strip(),
                       "text": str(line.get("text") or "")}
                      for line in beat.get("spoken_lines") or []
                      if isinstance(line, dict) and str(line.get("text") or "").strip()],
            "visible_action": str(beat.get("visible_action") or beat.get("description") or "").strip(),
            "beat_energy": beat.get("beat_energy"),
            **({"prop_anchors": dict(beat["prop_anchors"])}
               if isinstance(beat.get("prop_anchors"), dict) and beat["prop_anchors"]
               else {}),
        })
    return beats


@dataclass
class SubShot:
    """One picture of a render segment: the opening, or what an internal cut shows."""

    start_s: float
    end_s: float
    beat_ids: list[str]
    visual: str


@dataclass
class ShotView:
    """One shot as the engine reads it: what the director wrote and where it sits."""

    index: int
    id: str
    duration_s: float
    sub_shots: list[SubShot]
    cast: list[str]
    lines: list[dict[str, Any]]
    mode: str = "cut"
    motivation: str = ""
    beat_cast: list[str] = field(default_factory=list)
    anchor_shot_id: str | None = None
    carry_prev_tail: bool = False
    blocking_anchor: str = ""

    @property
    def beat_ids(self) -> list[str]:
        return [beat for sub in self.sub_shots for beat in sub.beat_ids]


def read_board(board: dict[str, Any], scene: dict[str, Any]) -> tuple[list[ShotView], list[dict[str, Any]]]:
    """Normalise a board against its scene, or say why it cannot be read.

    Reading never judges timing or staging; it only pairs each beat id with the
    scene's beat and distinguishes two cast facts:
    * ``beat_cast``: everyone present in the scene beats covered by this shot
      (the legal whitelist for placements and dialogue);
    * ``cast``: who actually appears in THIS shot's frame (``blocking.placements``)
      or speaks a non-narrator line in it, ordered canonically by ``beat_cast``.
      A single-character close-up in a two-person dialogue scene must carry only
      that one framed performer so downstream Subject bindings never pull an
      off-camera character into the frame.
    """
    beats = {beat["id"]: beat for beat in scene_beats(scene)}
    views: list[ShotView] = []
    refusals: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, shot in enumerate(board.get("shots") or []):
        shot_id = str(shot.get("id") or "")
        if shot_id in seen:
            refusals.append({"code": "DUPLICATE_SHOT_ID", "shot_id": shot_id})
        seen.add(shot_id)
        duration = float(shot.get("duration_s") or 0)
        opening = [str(beat) for beat in shot.get("beat_ids") or []]
        if not opening:
            refusals.append({"code": "SHOT_WITHOUT_BEAT", "shot_id": shot_id})
        sub_shots = [SubShot(0.0, duration, opening, str(shot.get("visual_description") or ""))]
        unknown = [beat for beat in opening if beat not in beats]
        for cut in shot.get("internal_cuts") or []:
            cut_beats = [str(beat) for beat in cut.get("beat_ids") or []]
            if not cut_beats:
                refusals.append({"code": "CUT_WITHOUT_BEAT", "shot_id": shot_id})
            unknown += [beat for beat in cut_beats if beat not in beats]
            sub_shots.append(SubShot(float(cut.get("start_s") or 0), duration, cut_beats,
                                     str(cut.get("visual_description") or "")))
        # Every sub-shot ends where the next one begins.
        for position in range(len(sub_shots) - 1):
            sub_shots[position].end_s = sub_shots[position + 1].start_s
        if unknown:
            refusals.append({"code": "UNKNOWN_BEAT", "shot_id": shot_id, "beat_ids": sorted(set(unknown))})
        covered = [beat for sub in sub_shots for beat in sub.beat_ids if beat in beats]
        beat_cast = list(dict.fromkeys(
            [name for beat in covered for name in beats[beat]["characters"]]
            + [line["speaker"] for beat in covered for line in beats[beat]["lines"] if line["speaker"]]))
        lines = sorted(({**line, "shot_id": shot_id} for line in shot.get("dialogue") or [] if isinstance(line, dict)),
                       key=lambda line: float(line.get("start_s") or 0))
        placed = list(dict.fromkeys(
            str(placement.get("character") or "").strip()
            for placement in (shot.get("blocking") or {}).get("placements") or []
            if isinstance(placement, dict) and str(placement.get("character") or "").strip()
        ))
        shot_speakers = list(dict.fromkeys(
            name for line in lines for name in split_character_names(str(line.get("speaker_id") or ""))
            if name and not is_narrator_speaker(name)
        ))
        framed_set = set(placed) | set(shot_speakers)
        if framed_set:
            cast = [name for name in beat_cast if name in framed_set]
            for name in placed + shot_speakers:
                if name not in cast:
                    cast.append(name)
        else:
            cast = []
        views.append(ShotView(index, shot_id, duration, sub_shots, cast, lines, beat_cast=beat_cast))
    return views, refusals


def english_prose_fields(board: dict[str, Any]) -> list[tuple[str, str]]:
    """Every board field the H3 prompt is compiled from, as ``(field, text)``.

    The one list the verdict reads, so a field can never be prompt prose to
    the compiler and be skipped by the language check.
    """
    fields: list[tuple[str, str]] = []
    scene_stage = board.get("scene_stage")
    if isinstance(scene_stage, dict):
        fields.append(("scene_stage.layout_summary", str(scene_stage.get("layout_summary") or "")))
        if str(scene_stage.get("extras_ecology") or "").strip():
            fields.append(("scene_stage.extras_ecology", str(scene_stage.get("extras_ecology") or "")))
    for index, shot in enumerate(board.get("shots") or []):
        root = f"shots[{index}]"
        camera = shot.get("camera") or {}
        blocking = shot.get("blocking") or {}
        environment = shot.get("environment") or {}
        fields += [(f"{root}.visual_description", str(shot.get("visual_description") or "")),
                   (f"{root}.camera.composition", str(camera.get("composition") or "")),
                   (f"{root}.camera.movement", str(camera.get("movement") or "")),
                   (f"{root}.camera.lighting", str(camera.get("lighting") or "")),
                   (f"{root}.ambience", str(shot.get("ambience") or "")),
                   (f"{root}.music", str(shot.get("music") or "")),
                   (f"{root}.entry_state", str(shot.get("entry_state") or "")),
                   (f"{root}.exit_state", str(shot.get("exit_state") or ""))]
        fields += [(f"{root}.internal_cuts[{cut_index}].visual_description",
                    str((cut or {}).get("visual_description") or ""))
                   for cut_index, cut in enumerate(shot.get("internal_cuts") or [])]
        fields += [(f"{root}.timeline[{window_index}].{key}", str((window or {}).get(key) or ""))
                   for window_index, window in enumerate(shot.get("timeline") or [])
                   for key in ("action", "expression", "camera", "world_reaction", "sfx")]
        for place_index, placement in enumerate(blocking.get("placements") or []):
            fields.append((f"{root}.blocking.placements[{place_index}].posture",
                           str((placement or {}).get("posture") or "")))
            fields += [(f"{root}.blocking.placements[{place_index}].props", str(prop))
                       for prop in (placement or {}).get("props") or []]
        fields += [(f"{root}.environment.{key}", str(environment.get(key) or ""))
                   for key in ("depth", "light", "micro_motion")]
    return fields


# --- The verdict ----------------------------------------------------------------


def review_scene_board(
    board: dict[str, Any],
    scene: dict[str, Any],
    context: dict[str, Any],
    *,
    stage: Literal["full", "skeleton"] = "full",
) -> BoardVerdict:
    """The zero-token verdict on one shot board (full or Stage A skeleton).

    ``context`` carries the facts that are not in the board: the frozen
    per-shot ceiling (``max_shot_seconds``) and whether an earlier shot of the
    same episode exists (``continuity_predecessor``).  Everything the verdict
    needs about the story it reads from the scene itself.
    When ``stage == "skeleton"``, prose/blocking/timeline/lighting/foley checks
    are skipped so Stage A can lock structure, beats, dialogue timing, and
    reverse-angle coverage before Stage B fan-out.
    """
    if stage not in {"full", "skeleton"}:
        raise ValueError(f"Unsupported review_scene_board stage: {stage!r}")
    verdict = BoardVerdict()
    views, unreadable = read_board(board, scene)
    verdict.refusals += unreadable
    verdict.views = views
    if unreadable or not views:
        if not unreadable:
            verdict.refusals.append({"code": "BOARD_WITHOUT_SHOTS"})
        return verdict
    shots = board["shots"]
    beats = {beat["id"]: beat for beat in scene_beats(scene)}
    registered_locations = _location_names(context.get("registered_locations"))
    token_map = _character_token_map(context.get("character_tokens"), board.get("character_tokens"))
    for view in views:
        verdict.cast[view.id] = list(view.cast)
        _judge_segment(verdict, view, shots[view.index], context.get("max_shot_seconds"),
                       str(scene.get("location") or "").strip(),
                       registered_locations=registered_locations)
        _judge_cast(verdict, view, shots[view.index])
        if stage == "full":
            _judge_prose_cast(verdict, view, shots[view.index], token_map)
            _judge_camera(verdict, view, shots[view.index])
        else:
            cam = shots[view.index].get("camera") or {}
            move = str(cam.get("move") or "static")
            if len(view.sub_shots) > 1 and move in BIG_MOVES_IN_CUT_SEGMENT:
                verdict.refusals.append({"code": "CAMERA_MOVE_IN_CUT_SEGMENT", "shot_id": view.id, "move": move})
        _judge_speaker_focus(verdict, view, shots[view.index], token_map)
        _judge_confrontation_staging(verdict, view, shots[view.index], beats)
    _judge_coverage(verdict, views, beats)
    _judge_dialogue(verdict, views, beats)
    _judge_reverse_angle_coverage(verdict, views, shots, beats, token_map)
    _decide_boundaries(verdict, views, shots, bool(context.get("continuity_predecessor")), board=board)
    if stage == "skeleton":
        return verdict
    _judge_continuation_openings(verdict, views, shots, previous_shot=context.get("previous_shot"))
    _judge_cross_shot_physical_state(
        verdict,
        views,
        shots,
        previous_shot=context.get("previous_shot"),
        scene_stage=board.get("scene_stage") if isinstance(board.get("scene_stage"), dict) else None,
        scene_location=str(scene.get("location") or "").strip(),
        token_map=token_map,
    )
    _judge_axis(verdict, views, shots, previous_blocking=context.get("previous_blocking"), token_map=token_map)
    _report_props(verdict, views, shots)
    _report_bare_emotions(verdict, views, shots)
    _report_process_postures(verdict, views, shots)
    _report_camera_rhythm(verdict, views, shots)
    _report_parallax_hygiene(verdict, views, shots)
    _report_immersion_foley(verdict, views, shots)
    return verdict


def _location_names(raw: Any) -> set[str]:
    names: set[str] = set()
    for item in raw or ():
        name = item.get("name") if isinstance(item, dict) else item
        text = str(name or "").strip()
        if text:
            names.add(text)
    return names


def _judge_segment(verdict: BoardVerdict, view: ShotView, shot: dict[str, Any],
                   cap: float | None, place: str,
                   *, registered_locations: set[str] | None = None) -> None:
    if cap is not None and view.duration_s > float(cap) + 1e-6:
        verdict.refusals.append({"code": "SHOT_DURATION_OVER_LIMIT", "shot_id": view.id,
                                 "duration_s": view.duration_s, "max_shot_seconds": float(cap)})
    location = str(shot.get("location") or "").strip()
    allowed = ({place} if place else set()) | set(registered_locations or ())
    if place and location not in allowed:
        # A scene stays in its own place unless switching cleanly between
        # places explicitly registered in SeriesArchitecture.
        verdict.refusals.append({"code": "SHOT_LOCATION_CONFLICT", "shot_id": view.id,
                                 "location": location, "scene_location": place})
    cuts = shot.get("internal_cuts") or []
    if len(cuts) > 1:
        verdict.refusals.append({"code": "INTERNAL_CUT_COUNT", "shot_id": view.id, "count": len(cuts)})
    starts = [sub.start_s for sub in view.sub_shots[1:]]
    if starts != sorted(set(starts)) or any(not 0.0 < start < view.duration_s for start in starts):
        verdict.refusals.append({"code": "EDITORIAL_TIMING_CONFLICT", "shot_id": view.id,
                                 "cut_starts_s": starts, "duration_s": view.duration_s})
        return
    for sub in view.sub_shots:
        if sub.end_s - sub.start_s < MIN_SUB_SHOT_SECONDS - 1e-9:
            verdict.refusals.append({"code": "INTERNAL_CUT_WINDOW", "shot_id": view.id,
                                     "sub_shot_seconds": round(sub.end_s - sub.start_s, 2),
                                     "min_sub_shot_seconds": MIN_SUB_SHOT_SECONDS})


def _character_token_map(context_tokens: Any, board_tokens: Any) -> dict[str, str]:
    """Normalise character placeholder mappings (``{{C1}} -> 角色名``) from context or board."""
    mapping: dict[str, str] = {}
    for source in (board_tokens, context_tokens):
        if isinstance(source, dict):
            for token, name in source.items():
                t, n = str(token or "").strip(), str(name or "").strip()
                if t and n:
                    mapping[t] = n
        elif isinstance(source, list):
            for entry in source:
                if isinstance(entry, dict):
                    t = str(entry.get("token") or "").strip()
                    n = str(entry.get("character") or "").strip()
                    if t and n:
                        mapping[t] = n
    return mapping


def _shot_visual_prose(shot: dict[str, Any]) -> str:
    camera = shot.get("camera") or {}
    chunks = [
        str(shot.get("visual_description") or ""),
        str(camera.get("composition") or ""),
        str(shot.get("entry_state") or ""),
        str(shot.get("exit_state") or ""),
    ]
    for cut in shot.get("internal_cuts") or []:
        if isinstance(cut, dict):
            chunks.append(str(cut.get("visual_description") or ""))
    for beat in shot.get("timeline") or []:
        if isinstance(beat, dict):
            chunks.append(str(beat.get("action") or ""))
            chunks.append(str(beat.get("expression") or ""))
    return " ".join(part for part in chunks if part.strip())


def _judge_cast(verdict: BoardVerdict, view: ShotView, shot: dict[str, Any]) -> None:
    allowed = view.beat_cast or view.cast
    for placement in (shot.get("blocking") or {}).get("placements") or []:
        name = str(placement.get("character") or "").strip()
        if name and name not in allowed:
            # Somebody stands in the picture whom none of the shot's beats show.
            verdict.refusals.append({"code": "PLACEMENT_NOT_IN_CAST", "shot_id": view.id, "character": name})


def _judge_prose_cast(
    verdict: BoardVerdict,
    view: ShotView,
    shot: dict[str, Any],
    token_map: dict[str, str],
) -> None:
    """Verify that shot visual prose never depicts off-cast characters.

    One verdict for both tokenised prose (``{{C1}}``) and untokenised fallback:
    a single-cast shot whose prose stages two people (e.g. an entering man and a
    seated woman when only one subject is bound) is refused before landing.
    """
    prose = _shot_visual_prose(shot)
    if not prose:
        return
    used_tokens = list(dict.fromkeys(_CHAR_TOKEN_RE.findall(prose)))
    for token in used_tokens:
        character = token_map.get(token)
        if not character or character not in view.cast:
            verdict.refusals.append({
                "code": "PROSE_CHARACTER_NOT_IN_CAST",
                "shot_id": view.id,
                "token": token,
                "character": character or token,
            })
    visible_cast = [name for name in view.cast if not is_narrator_speaker(name)]
    if len(visible_cast) == 1:
        multi_phrase = _MULTI_PERSON_PHRASE_RE.search(prose)
        has_both_genders = bool(_EXPLICIT_MAN_RE.search(prose) and _EXPLICIT_WOMAN_RE.search(prose))
        if multi_phrase or has_both_genders:
            verdict.refusals.append({
                "code": "SINGLE_CAST_MULTI_PERSON_PROSE",
                "shot_id": view.id,
                "cast": visible_cast,
                "cue": multi_phrase.group(0) if multi_phrase else "man+woman",
            })
    if re.search(r"\binward\b", prose, flags=re.IGNORECASE) and re.search(r"\boutward\b", prose, flags=re.IGNORECASE):
        verdict.warnings.append({
            "code": "SHOT_DIRECTION_CONTRADICTION",
            "shot_id": view.id,
            "detail": "inward_and_outward",
        })


def _resolve_tokens_in_text(text: str, token_map: dict[str, str]) -> str:
    if not text or not token_map or "{{" not in text:
        return text
    return _CHAR_TOKEN_RE.sub(lambda m: token_map.get(m.group(0), m.group(0)), text)


def _text_matches_character(text: str, character: str, token_map: dict[str, str]) -> bool:
    """True if ``text`` names or resolves to ``character``."""
    from shine.asset_identity import character_reference_matches

    char = (character or "").strip()
    if not char or not (text or "").strip():
        return False
    resolved = _resolve_tokens_in_text(text, token_map).strip()
    if not resolved:
        return False
    if resolved.casefold() == char.casefold() or character_reference_matches(char, resolved):
        return True
    if char.isascii():
        return re.search(rf"(?<!\w){re.escape(char.casefold())}(?!\w)", resolved.casefold()) is not None
    return char in resolved


def _placement_depth_rank(zone: Any) -> int:
    raw = str(zone or "").strip().lower()
    _, _, plane = raw.partition("_")
    return _DEPTH_RANK.get(plane, 1)


def _judge_speaker_focus(
    verdict: BoardVerdict,
    view: ShotView,
    shot: dict[str, Any],
    token_map: dict[str, str],
) -> None:
    """Axiom 1: in a single-speaker shot, never suppress the speaker behind a silent fg listener
    or point ``camera.focus_subject`` at a non-speaker."""
    speakers = list(dict.fromkeys(
        name
        for line in view.lines
        for name in split_character_names(str(line.get("speaker_id") or ""))
        if name and not is_narrator_speaker(name)
    ))
    if len(speakers) != 1:
        return
    speaker = speakers[0]
    cam = shot.get("camera") or {}
    focus_raw = str(cam.get("focus_subject") or "").strip()
    if focus_raw and not _text_matches_character(focus_raw, speaker, token_map):
        other_chars = [
            name
            for name in dict.fromkeys(list(view.beat_cast) + list(token_map.values()))
            if name and not is_narrator_speaker(name) and not _text_matches_character(name, speaker, token_map)
        ]
        targets_silent_char = any(
            _text_matches_character(focus_raw, other, token_map)
            for other in other_chars
        )
        if targets_silent_char:
            verdict.refusals.append({
                "code": "SPEAKER_NOT_PRIMARY_FOCUS",
                "shot_id": view.id,
                "detail": "focus_subject_not_speaker",
                "speaker": speaker,
                "focus_subject": focus_raw[:80],
            })
            return
        if str(cam.get("camera_setup") or "").strip().lower() != "insert_detail":
            verdict.warnings.append({
                "code": "SPEAKER_FOCUS_ON_PROP",
                "shot_id": view.id,
                "speaker": speaker,
                "focus_subject": focus_raw[:80],
            })

    placements = [
        p for p in ((shot.get("blocking") or {}).get("placements") or [])
        if isinstance(p, dict) and str(p.get("character") or "").strip()
    ]
    if len(placements) < 2:
        return
    speaker_ranks = [
        _placement_depth_rank(p.get("zone"))
        for p in placements
        if _text_matches_character(str(p.get("character") or ""), speaker, token_map)
    ]
    silent_placements = [
        (str(p.get("character") or "").strip(), _placement_depth_rank(p.get("zone")))
        for p in placements
        if not _text_matches_character(str(p.get("character") or ""), speaker, token_map)
    ]
    if not speaker_ranks or not silent_placements:
        return
    min_speaker_rank = min(speaker_ranks)
    closer_silent = [name for name, rank in silent_placements if rank < min_speaker_rank]
    if closer_silent:
        verdict.refusals.append({
            "code": "SPEAKER_NOT_PRIMARY_FOCUS",
            "shot_id": view.id,
            "detail": "silent_listener_closer_than_speaker",
            "speaker": speaker,
            "closer_listeners": closer_silent,
            "focus_subject": focus_raw[:80] if focus_raw else speaker,
        })


def _judge_confrontation_staging(
    verdict: BoardVerdict,
    view: ShotView,
    shot: dict[str, Any],
    beats: dict[str, Any],
) -> None:
    """Axiom 3: forbid false-depth confrontations where fg faces lens/three-quarter while opponent is in mg/bg."""
    placements = [
        p for p in ((shot.get("blocking") or {}).get("placements") or [])
        if isinstance(p, dict) and str(p.get("character") or "").strip()
    ]
    if len(placements) < 2:
        return
    fg = [p for p in placements if _placement_depth_rank(p.get("zone")) == 0]
    deeper = [p for p in placements if _placement_depth_rank(p.get("zone")) >= 1]
    if not fg or not deeper:
        return

    cam = shot.get("camera") or {}
    setup = str(cam.get("camera_setup") or "").strip().lower()
    if setup == "ots_focus" or all(str(p.get("facing") or "").strip().lower() == "back_to_camera" for p in fg):
        return

    front_fg = [p for p in fg if str(p.get("facing") or "").strip().lower() in _FRONT_FACINGS]
    if not front_fg:
        return

    beat_prose = " ".join(
        str((beats.get(bid) or {}).get("visible_action") or "")
        for bid in view.beat_ids
    )
    shot_prose = " ".join((
        _shot_visual_prose(shot),
        str(shot.get("handoff_cue") or ""),
        beat_prose,
    ))
    is_confrontation = setup in {"flank_axis_two_shot", "dynamic_orbit"} or bool(
        _CONFRONTATION_PROSE_RE.search(shot_prose)
    )
    if not is_confrontation:
        return

    verdict.refusals.append({
        "code": "STAGING_BACK_TO_OPPONENT",
        "shot_id": view.id,
        "fg_chars": [str(p.get("character") or "").strip() for p in (front_fg or fg)],
        "bg_chars": [str(p.get("character") or "").strip() for p in deeper],
    })


def _shot_focuses_on(
    shot: dict[str, Any],
    view: ShotView,
    target_char: str,
    all_cast: list[str],
    token_map: dict[str, str],
) -> bool:
    cam = shot.get("camera") or {}
    focus_raw = str(cam.get("focus_subject") or "").strip()
    if focus_raw:
        if not _text_matches_character(focus_raw, target_char, token_map):
            return False
        return not any(
            other != target_char and _text_matches_character(focus_raw, other, token_map)
            for other in all_cast
        )
    placed = [
        str(p.get("character") or "").strip()
        for p in ((shot.get("blocking") or {}).get("placements") or [])
        if isinstance(p, dict) and str(p.get("character") or "").strip()
    ]
    if len(placed) == 1:
        return _text_matches_character(placed[0], target_char, token_map)
    if not placed and len(view.cast) == 1:
        return _text_matches_character(view.cast[0], target_char, token_map)
    return False


def _judge_reverse_angle_coverage(
    verdict: BoardVerdict,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    beats: dict[str, Any],
    token_map: dict[str, str],
) -> None:
    """Axiom 2: 3+ shot scenes with 2+ confronting/speaking leads cannot stay locked on 1 scene_angle
    (or leave all scene_angle fields unset) or leave a speaking rival with 0 focal shots."""
    if len(views) < 3:
        return

    speakers_by_shot = [
        [name for line in view.lines for name in split_character_names(str(line.get("speaker_id") or ""))
         if name and not is_narrator_speaker(name)]
        for view in views
    ]
    speaker_turns = [name for speakers in speakers_by_shot for name in speakers]
    speaking_chars = list(dict.fromkeys(speaker_turns))
    all_cast = list(dict.fromkeys(
        [name for view in views for name in view.cast if not is_narrator_speaker(name)]
        + [
            name
            for beat in beats.values()
            for name in beat.get("characters") or []
            if name and not is_narrator_speaker(name)
        ]
    ))
    if len(all_cast) < 2:
        return
    multi_interaction = (
        len(speaking_chars) >= 2
        or any(
            len([c for c in view.cast if not is_narrator_speaker(c)]) >= 2
            or str(shots[view.index].get("transition_motivation") or "") in {"shot_reverse_shot", "eyeline_match"}
            or (
                len([c for c in view.beat_cast if not is_narrator_speaker(c)]) >= 2
                and str((shots[view.index].get("camera") or {}).get("camera_setup") or "")
                in {"flank_axis_two_shot", "ots_focus", "dynamic_orbit", "establishing_wide"}
            )
            for view in views
        )
    )
    if not multi_interaction:
        return

    explicit_angles: set[str] = set()
    for view in views:
        cam = shots[view.index].get("camera") or {}
        for key in ("scene_angle", "scene_angle_end"):
            val = str(cam.get(key) or "").strip().lower()
            if val:
                explicit_angles.add(val)

    single_angle_stuck = len(explicit_angles) <= 1
    missing_focus: list[str] = []
    if len(speaking_chars) >= 2:
        speaker_shot_counts: dict[str, int] = {sp: 0 for sp in speaking_chars}
        for speakers in speakers_by_shot:
            for sp in set(speakers):
                speaker_shot_counts[sp] += 1
        if len(speaking_chars) >= 3 and not single_angle_stuck:
            required_speakers = [sp for sp in speaking_chars if speaker_shot_counts.get(sp, 0) >= 2]
            if not required_speakers:
                required_speakers = sorted(
                    speaking_chars,
                    key=lambda sp: speaker_shot_counts.get(sp, 0),
                    reverse=True,
                )[:2]
        else:
            required_speakers = speaking_chars
        missing_focus = [
            sp for sp in required_speakers
            if not any(_shot_focuses_on(shots[v.index], v, sp, all_cast, token_map) for v in views)
        ]

    # A single handoff can lead into a solo climax. A reply and another
    # speaker change are an exchange, even with silent shots between turns.
    if single_angle_stuck and sum(left != right for left, right in pairwise(speaker_turns)) < 2:
        scene_duration = sum(view.duration_s for view in views)
        single_angle_stuck = not any(
            len(set(speakers)) == 1
            and len(view.sub_shots) == 1
            and view.duration_s >= 8.0
            and (len(speaking_chars) <= 1 or view.duration_s >= 0.75 * scene_duration)
            and (shots[view.index].get("camera") or {}).get("camera_setup") == "single_focus"
            and any(beats[bid].get("beat_energy") == "erupt" for bid in view.beat_ids)
            for view, speakers in zip(views, speakers_by_shot, strict=True)
        )

    if single_angle_stuck or missing_focus:
        verdict.refusals.append({
            "code": "MISSING_REVERSE_ANGLE_COVERAGE",
            "shot_id": views[-1].id,
            "angles": sorted(explicit_angles) if explicit_angles else ["unset"],
            "missing_focus": missing_focus,
            "detail": (
                "single_scene_angle_and_missing_focus"
                if (single_angle_stuck and missing_focus)
                else "single_scene_angle_only"
                if single_angle_stuck
                else "speaking_opponent_without_focus_shot"
            ),
        })


def _judge_camera(verdict: BoardVerdict, view: ShotView, shot: dict[str, Any]) -> None:
    camera = shot.get("camera") or {}
    move = str(camera.get("move") or "static")
    prose = str(camera.get("movement") or "").lower()
    if move != "static" and not str(camera.get("motive") or "").strip():
        verdict.refusals.append({"code": "CAMERA_MOVE_WITHOUT_MOTIVE", "shot_id": view.id, "move": move})
    if not any(word in prose for word in _MOVE_WORDS.get(move, ())):
        verdict.refusals.append({"code": "CAMERA_PROSE_MISMATCH", "shot_id": view.id, "move": move})
    if len(view.sub_shots) > 1 and move in BIG_MOVES_IN_CUT_SEGMENT:
        verdict.refusals.append({"code": "CAMERA_MOVE_IN_CUT_SEGMENT", "shot_id": view.id, "move": move})


def _judge_coverage(verdict: BoardVerdict, views: list[ShotView], beats: dict[str, Any]) -> None:
    covered = [beat for view in views for beat in view.beat_ids]
    expected = list(beats)
    missing = [beat for beat in expected if beat not in covered]
    if missing:
        verdict.refusals.append({"code": "BEAT_NOT_COVERED", "beat_ids": missing})
        return
    repeated = [beat for beat in expected if covered.count(beat) > 1]
    if repeated:
        verdict.refusals.append({"code": "BEAT_COVERED_TWICE", "beat_ids": repeated})
        return
    if covered != expected:
        first = next(index for index, pair in enumerate(zip(covered, expected, strict=True)) if pair[0] != pair[1])
        verdict.refusals.append({"code": "BEAT_OUT_OF_ORDER", "beat_ids": covered[first:first + 2],
                                 "expected": expected[first:first + 2]})


def _judge_dialogue(verdict: BoardVerdict, views: list[ShotView], beats: dict[str, Any]) -> None:
    scene_lines = {normalised_dialogue(line["text"]) for beat in beats.values() for line in beat["lines"]}
    for view in views:
        expected = [(beat, line) for sub in view.sub_shots for beat in sub.beat_ids for line in beats[beat]["lines"]]
        if len(view.lines) > len(expected):
            verdict.refusals.append({
                "code": "DIALOGUE_NOT_IN_SCENE", "shot_id": view.id,
                "offending_line": str(view.lines[len(expected)].get("text") or "")[:200]})
        elif len(view.lines) < len(expected):
            verdict.refusals.append({"code": "DIALOGUE_DROPPED", "shot_id": view.id,
                                     "missing_lines": [line["text"] for _, line in expected[len(view.lines):]][:5]})
        previous_end, spoken = 0.0, 0.0
        for index, (line, (beat, want)) in enumerate(zip(view.lines, expected, strict=False)):
            got = normalised_dialogue(str(line.get("text") or ""))
            if got != normalised_dialogue(want["text"]):
                # A line the scene does speak, but not here, is out of order;
                # a line the scene never speaks was invented.
                known = got in scene_lines
                verdict.refusals.append({
                    "code": "DIALOGUE_OUT_OF_ORDER" if known else "DIALOGUE_NOT_IN_SCENE",
                    "shot_id": view.id, "line": index,
                    "offending_line": str(line.get("text") or "")[:200],
                    **({} if known else {"expected_line": want["text"][:200]})})
                continue
            speaker = str(line.get("speaker_id") or "").strip()
            if speaker and speaker != want["speaker"]:
                verdict.refusals.append({"code": "DIALOGUE_SPEAKER_CHANGED", "shot_id": view.id, "line": index,
                                         "speaker": speaker, "scene_speaker": want["speaker"]})
            start, end = float(line.get("start_s") or 0), float(line.get("end_s") or 0)
            if end <= start:
                continue  # the contract's own validator names this before the engine runs
            window = next(sub for sub in view.sub_shots if beat in sub.beat_ids)
            if start < window.start_s - 1e-6 or end > window.end_s + 1e-6:
                verdict.refusals.append({"code": "DIALOGUE_OUTSIDE_SUB_SHOT", "shot_id": view.id, "line": index,
                                         "start_s": start, "end_s": end,
                                         "sub_shot": [round(window.start_s, 3), round(window.end_s, 3)]})
            if start < previous_end - 1e-6:
                verdict.refusals.append({"code": "DIALOGUE_OVERLAP", "shot_id": view.id, "line": index})
            previous_end = max(previous_end, end)
            pace = spoken_seconds(want["text"], beat_energy=beats[beat].get("beat_energy"))
            if end - start < pace * FASTEST_SPEECH_RATIO - 1e-6:
                verdict.refusals.append({"code": "DIALOGUE_TOO_FAST_TO_SPEAK", "shot_id": view.id, "line": index,
                                         "characters": len(re.sub(r"\s", "", want["text"])),
                                         "needs_seconds": round(pace * FASTEST_SPEECH_RATIO, 2),
                                         "given_seconds": round(end - start, 2)})
            spoken += end - start
        if view.lines and view.duration_s:
            last_end = max(float(line.get("end_s") or 0) for line in view.lines)
            if last_end <= view.duration_s + 1e-6 and view.duration_s - last_end < MIN_DIALOGUE_END_TAIL_S - 1e-6:
                verdict.refusals.append({
                    "code": "DIALOGUE_TAIL_TOO_SHORT",
                    "shot_id": view.id,
                    "line": len(view.lines) - 1,
                    "end_s": round(last_end, 2),
                    "duration_s": round(view.duration_s, 2),
                    "tail_seconds": round(max(0.0, view.duration_s - last_end), 2),
                    "min_tail_seconds": MIN_DIALOGUE_END_TAIL_S,
                })
        if view.duration_s and spoken > view.duration_s * WALL_TO_WALL_SPEECH:
            verdict.warnings.append({"code": "DIALOGUE_WALL_TO_WALL", "shot_id": view.id,
                                     "spoken_seconds": round(spoken, 2), "duration_s": view.duration_s})


_CLOSE_SCALE_RE = re.compile(
    r"\b(?:extreme[\s_-]*close|ecu|xcu|close[\s_-]*up|closeup|cu|close[\s_-]*two[\s_-]*shot|"
    r"medium[\s_-]*close[\s_-]*up|medium[\s_-]*close|mcu|tight|choker|insert|detail)\b",
    flags=re.IGNORECASE,
)
_WIDE_SCALE_RE = re.compile(
    r"\b(?:extreme[\s_-]*wide|ews|extreme[\s_-]*long|els|wide[\s_-]*shot|wide|ws|long[\s_-]*shot|ls|"
    r"establishing|full[\s_-]*shot|fs)\b",
    flags=re.IGNORECASE,
)
_MEDIUM_SCALE_RE = re.compile(
    r"\b(?:medium[\s_-]*two[\s_-]*shot|medium[\s_-]*shot|medium|ms|two[\s_-]*shot|cowboy)\b",
    flags=re.IGNORECASE,
)
_PROCESS_POSTURE_RE = re.compile(
    r"\b(?:then\s+[a-z]+|withdraws?\b|removes?\b|pushes?\b|slides?\b|enters?\b|"
    r"steps?\s+(?:to|into|toward)\b|walks?\s+(?:to|into|toward)\b)",
    flags=re.IGNORECASE,
)


def _shot_scale_tier(shot: dict[str, Any]) -> str | None:
    """Classify explicit ``camera.shot_size`` into ``close | medium | wide`` (or ``None`` if unset)."""
    size = str((shot.get("camera") or {}).get("shot_size") or "").strip()
    if not size:
        return None
    if _CLOSE_SCALE_RE.search(size):
        return "close"
    if _WIDE_SCALE_RE.search(size):
        return "wide"
    if _MEDIUM_SCALE_RE.search(size):
        return "medium"
    return None


def _is_static_camera(shot: dict[str, Any]) -> bool:
    move = str((shot.get("camera") or {}).get("move") or "static").strip().lower()
    return move in {"", "static"}


def _placed_sides(shot: dict[str, Any]) -> tuple[tuple[str, int], ...]:
    return tuple(sorted((name, side) for name, side, _ in _placed(shot)))


_EXTREME_CLOSE_RE = re.compile(
    r"\b(?:extreme\s+close[- ]?up|ecu|macro|insert(?:\s+detail)?|detail\s+shot)\b",
    flags=re.IGNORECASE,
)
_BLOCKING_SIDE_RE = re.compile(
    r"([A-Za-z0-9_{}][A-Za-z0-9_{} \-]{0,36}?)\s+(?:on|at)\s+(?:the\s+)?screen[- ]?(left|right)\b",
    flags=re.IGNORECASE,
)


def _is_extreme_closeup_or_insert(shot: dict[str, Any]) -> bool:
    cam = shot.get("camera") or {}
    if str(cam.get("camera_setup") or "").strip().lower() == "insert_detail":
        return True
    size = str(cam.get("shot_size") or "").strip()
    if size and _EXTREME_CLOSE_RE.search(size):
        return True
    return False


def _declared_establishing_anchor_id(board: dict[str, Any] | None) -> str | None:
    if not isinstance(board, dict):
        return None
    for candidate in (
        board.get("establishing_anchor_shot_id"),
        (board.get("spatial_layout") or {}).get("establishing_anchor_shot_id")
        if isinstance(board.get("spatial_layout"), dict)
        else None,
        (board.get("scene_stage") or {}).get("establishing_anchor_shot_id")
        if isinstance(board.get("scene_stage"), dict)
        else None,
    ):
        text = str(candidate or "").strip()
        if text:
            return text
    return None


def _pick_establishing_anchor(
    board: dict[str, Any] | None,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    verdict: BoardVerdict,
) -> str | None:
    """Validate explicit establishing anchor (refusing extreme close-ups) or infer a fallback."""
    by_id = {v.id: shots[v.index] for v in views}
    explicit = _declared_establishing_anchor_id(board)
    if explicit:
        target = by_id.get(explicit)
        if target is None:
            verdict.refusals.append({
                "code": "ESTABLISHING_ANCHOR_UNKNOWN",
                "shot_id": explicit,
            })
            return None
        if _is_extreme_closeup_or_insert(target):
            verdict.refusals.append({
                "code": "ESTABLISHING_ANCHOR_TOO_TIGHT",
                "shot_id": explicit,
                "shot_size": str((target.get("camera") or {}).get("shot_size") or ""),
                "camera_setup": str((target.get("camera") or {}).get("camera_setup") or ""),
            })
            return None
        return explicit

    # Infer establishing anchor for same_scene_cut shots: prefer medium/wide in first 1-2 shots.
    for view in views[:2]:
        shot = shots[view.index]
        if not _is_extreme_closeup_or_insert(shot) and _shot_scale_tier(shot) in {"wide", "medium"}:
            return view.id
    for view in views:
        shot = shots[view.index]
        if not _is_extreme_closeup_or_insert(shot):
            return view.id
    return views[0].id if views else None


def _blocking_anchor_sides(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for raw_subj, side in _BLOCKING_SIDE_RE.findall(text or ""):
        subj = " ".join(raw_subj.strip().split()).lower()
        # Strip leading conjunctions/punctuation from clause splits.
        subj = re.sub(r"^(?:and|while|with|,|;|\.)\s+", "", subj).strip()
        if subj:
            found[subj] = side.lower()
    return found


def _decide_boundaries(
    verdict: BoardVerdict,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    has_predecessor: bool,
    *,
    board: dict[str, Any] | None = None,
) -> None:
    """The mode of every boundary, from the director's stated reason."""
    anchor_id = _pick_establishing_anchor(board, views, shots, verdict)
    board_has_spatial_anchor = bool(
        _declared_establishing_anchor_id(board)
        or (isinstance(board, dict) and isinstance(board.get("spatial_layout"), dict))
    )
    anchor_index = next((v.index for v in views if v.id == anchor_id), 0)
    anchor_loc = str(shots[anchor_index].get("location") or "").strip() if shots else ""

    consecutive_last_frame = 0
    same_scene_cut_candidates = 0
    same_scene_all_cut_count = 0
    prev_same_scene_view: ShotView | None = None

    for view in views:
        cur_shot = shots[view.index]
        motivation = str(cur_shot.get("transition_motivation") or "")
        explicit_mode = str(
            cur_shot.get("continuity_mode")
            or ((cur_shot.get("continuity") or {}).get("mode") if isinstance(cur_shot.get("continuity"), dict) else "")
            or ""
        ).strip().lower()
        carry_prev_tail = bool(
            cur_shot.get("carry_prev_tail")
            or (
                (cur_shot.get("continuity") or {}).get("carry_prev_tail")
                if isinstance(cur_shot.get("continuity"), dict)
                else False
            )
        )
        blocking_anchor = str(
            cur_shot.get("blocking_anchor")
            or (
                (cur_shot.get("continuity") or {}).get("blocking_anchor")
                if isinstance(cur_shot.get("continuity"), dict)
                else ""
            )
            or ""
        ).strip()
        continues = motivation in CONTINUE_MOTIVATIONS
        if explicit_mode == "same_scene_cut":
            continues = False
        cur_loc = str(cur_shot.get("location") or "").strip()
        if view.index > 0:
            prev_shot = shots[view.index - 1]
            prev_loc = str(prev_shot.get("location") or "").strip()
            prev_scale = _shot_scale_tier(prev_shot)
            cur_scale = _shot_scale_tier(cur_shot)
            static_cam = _is_static_camera(cur_shot)
            if continues:
                if prev_loc and cur_loc and prev_loc != cur_loc:
                    # Never carry a final frame across two distinct physical places.
                    verdict.warnings.append({
                        "code": "CONTINUATION_IGNORED_ON_LOCATION_CHANGE",
                        "shot_id": view.id,
                        "from": prev_loc,
                        "to": cur_loc,
                    })
                    continues = False
                elif prev_scale and cur_scale and prev_scale != cur_scale and static_cam:
                    # A physically anchored last_frame on a static camera cannot jump across
                    # framing scales (e.g. MCU -> medium two-shot or close -> medium counter).
                    verdict.warnings.append({
                        "code": "CONTINUATION_IGNORED_ON_SCALE_CHANGE",
                        "shot_id": view.id,
                        "from_scale": prev_scale,
                        "to_scale": cur_scale,
                    })
                    continues = False
                else:
                    prev_cast = set(views[view.index - 1].cast)
                    added_cast = sorted(set(view.cast) - prev_cast)
                    if added_cast and prev_scale == "close" and static_cam:
                        # A tight close-up's static last frame has no spatial room for an
                        # off-frame performer to walk in naturally without spatial distortion.
                        verdict.warnings.append({
                            "code": "CONTINUATION_IGNORED_ON_CAST_ENTRY",
                            "shot_id": view.id,
                            "added_characters": added_cast,
                        })
                        continues = False
            elif motivation == "shot_reverse_shot" and explicit_mode != "same_scene_cut":
                # Guard against pseudo shot-reverse-shot jump cuts: two consecutive static
                # two-shots at the exact same location, axis, scale, and left-right blocking
                # carry no editorial reverse-angle change and cause Ref2VA spatial teleports.
                prev_axis = str((prev_shot.get("blocking") or {}).get("axis") or "").strip()
                cur_axis = str((cur_shot.get("blocking") or {}).get("axis") or "").strip()
                prev_sides = _placed_sides(prev_shot)
                cur_sides = _placed_sides(cur_shot)
                same_location = (not prev_loc or not cur_loc or prev_loc == cur_loc)
                same_axis = bool(prev_axis and cur_axis and prev_axis == cur_axis)
                same_multi_blocking = len(cur_sides) >= 2 and prev_sides == cur_sides
                same_explicit_scale = bool(prev_scale and cur_scale and prev_scale == cur_scale)
                no_new_held_props = not (_props(cur_shot) - _props(prev_shot))
                if (
                    same_location
                    and same_axis
                    and same_multi_blocking
                    and same_explicit_scale
                    and static_cam
                    and no_new_held_props
                    and consecutive_last_frame < 2
                    and not check_continuation_opening(prev_shot, cur_shot, mode="last_frame", shot_id=view.id)
                ):
                    continues = True
                    verdict.warnings.append({
                        "code": "SAME_FRAMING_CUT_PROMOTED_TO_LAST_FRAME",
                        "shot_id": view.id,
                        "scale": cur_scale,
                    })
        if view.index == 0 and continues and not has_predecessor:
            # Nothing of an earlier episode or unit exists to continue: the
            # shot opens on a cut, and the board records that it does.
            verdict.warnings.append({"code": "CONTINUATION_IGNORED_WITHOUT_PREDECESSOR", "shot_id": view.id})
            continues = False

        wants_same_scene = False
        if not continues:
            same_place_as_anchor = not anchor_loc or not cur_loc or cur_loc == anchor_loc
            after_anchor = view.index > anchor_index
            if explicit_mode == "same_scene_cut":
                if not after_anchor and not has_predecessor:
                    verdict.warnings.append({
                        "code": "SAME_SCENE_CUT_IGNORED_ON_ANCHOR_OR_OPENING",
                        "shot_id": view.id,
                    })
                elif not same_place_as_anchor:
                    verdict.warnings.append({
                        "code": "SAME_SCENE_CUT_IGNORED_ON_LOCATION_CHANGE",
                        "shot_id": view.id,
                        "from": anchor_loc,
                        "to": cur_loc,
                    })
                else:
                    wants_same_scene = True
            elif (
                board_has_spatial_anchor
                and explicit_mode != "cut"
                and after_anchor
                and same_place_as_anchor
                and motivation not in {"time_or_space_jump", "establishing_reset"}
            ):
                wants_same_scene = True

        if continues:
            mode = "last_frame"
        elif wants_same_scene:
            mode = "same_scene_cut"
        else:
            mode = "cut"

        view.mode, view.motivation = mode, motivation
        view.blocking_anchor = blocking_anchor
        if mode == "same_scene_cut":
            view.anchor_shot_id = anchor_id if view.index > anchor_index else None
            view.carry_prev_tail = carry_prev_tail
            entry: dict[str, Any] = {
                "shot_id": view.id,
                "mode": mode,
                "motivation": motivation,
            }
            if view.anchor_shot_id:
                entry["anchor_shot_id"] = view.anchor_shot_id
            if view.carry_prev_tail:
                entry["carry_prev_tail"] = True
            verdict.boundaries.append(entry)
            if (
                prev_same_scene_view is not None
                and not view.carry_prev_tail
                and prev_same_scene_view.blocking_anchor
                and view.blocking_anchor
            ):
                prev_map = _blocking_anchor_sides(prev_same_scene_view.blocking_anchor)
                cur_map = _blocking_anchor_sides(view.blocking_anchor)
                flipped = [
                    subj for subj in prev_map
                    if subj in cur_map and prev_map[subj] != cur_map[subj]
                ]
                if flipped:
                    verdict.warnings.append({
                        "code": "SAME_SCENE_BLOCKING_AXIS_FLIP",
                        "shot_id": view.id,
                        "previous_shot_id": prev_same_scene_view.id,
                        "subjects": sorted(flipped),
                    })
            prev_same_scene_view = view
        else:
            verdict.boundaries.append({"shot_id": view.id, "mode": mode, "motivation": motivation})
            if view.index > 0 and motivation not in {"time_or_space_jump", "establishing_reset"}:
                prev_loc = str(shots[view.index - 1].get("location") or "").strip()
                if not prev_loc or not cur_loc or prev_loc == cur_loc:
                    same_scene_cut_candidates += 1
                    if mode == "cut":
                        same_scene_all_cut_count += 1

        if view.mode == "last_frame":
            consecutive_last_frame += 1
            if consecutive_last_frame >= 3:
                verdict.warnings.append({
                    "code": "CONTINUATION_CHAIN_LONG",
                    "shot_id": view.id,
                    "consecutive_last_frame": consecutive_last_frame,
                })
        else:
            consecutive_last_frame = 0

    if same_scene_cut_candidates >= 3 and same_scene_all_cut_count == same_scene_cut_candidates:
        verdict.warnings.append({
            "code": "SAME_SCENE_ALL_CUT_WARNING",
            "count": same_scene_all_cut_count,
            "recommended_anchor_shot_id": anchor_id,
        })


def _placed(shot: dict[str, Any]) -> list[tuple[str, int, str]]:
    rows = []
    for placement in (shot.get("blocking") or {}).get("placements") or []:
        name = str(placement.get("character") or "").strip()
        if name:
            side = _SIDE.get(str(placement.get("zone") or "").partition("_")[0], 0)
            rows.append((name, side, str(placement.get("facing") or "")))
    return rows


_GENERIC_OFF_FRAME_RE = re.compile(
    r"off[- ]?(?:frame|screen)(?:\s+(?:left|right))?",
    flags=re.IGNORECASE,
)


def _is_explicit_non_partner_gaze(gaze: str, other: str, token_map: dict[str, str]) -> bool:
    """True when ``gaze_target`` explicitly names a non-partner story target (e.g. a door, lock, or path).

    Empty gaze or generic ``off-frame`` preserves strict partner-facing 180-degree checks.
    """
    cleaned = gaze.strip()
    if not cleaned or _GENERIC_OFF_FRAME_RE.fullmatch(cleaned):
        return False
    return not _text_matches_character(cleaned, other, token_map)


def _judge_axis(
    verdict: BoardVerdict,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    *,
    previous_blocking: dict[str, Any] | None = None,
    token_map: dict[str, str] | None = None,
) -> None:
    """The 180-degree rule, read from where the board puts people.

    The first two performers a group shows together fix which of them stands
    on which side; every later pair shown together adds its own order.  In
    every later shot of the group two performers may not swap sides, and a
    performer may not look away from the person they were last shown with
    unless ``gaze_target`` explicitly names a non-partner story-world target
    (such as a door or prop they turn away to act upon).
    A new arrangement needs a new group, and a group may only begin at a
    boundary that can carry people to new places.  When ``previous_blocking``
    is supplied from the episode's prior landed shot, the opening shot of the
    board inherits that axis and left-right order unless it explicitly opens
    on a spatial-break cut.  A shot with three or more performers is a triangle
    this rule does not model: order is still checked in it, facing is not.
    """
    label: str | None = None
    order: set[tuple[str, str]] = set()
    partner: dict[str, str] = {}
    resolved_tokens = token_map or {}
    if isinstance(previous_blocking, dict):
        prev_axis = str(previous_blocking.get("axis") or "").strip()
        if prev_axis:
            label = prev_axis
        prev_rows = _placed({"blocking": previous_blocking})
        if len(prev_rows) == 2:
            (first, first_side, _), (second, second_side, _) = prev_rows
            if first != second and first_side != second_side:
                order.add((first, second) if first_side < second_side else (second, first))
            partner[first], partner[second] = second, first
    for view in views:
        shot = shots[view.index]
        axis = str((shot.get("blocking") or {}).get("axis") or "").strip()
        if view.index == 0 and isinstance(previous_blocking, dict) and view.motivation in BREAK_MOTIVATIONS:
            order, partner = set(), {}
        elif label is not None and axis != label:
            if view.motivation not in BREAK_MOTIVATIONS:
                verdict.refusals.append({"code": "AXIS_CHANGED_WITHOUT_BREAK", "shot_id": view.id,
                                         "motivation": view.motivation})
                continue
            order, partner = set(), {}
        label = axis
        rows = _placed(shot)
        if len(rows) == 2:
            (first, first_side, _), (second, second_side, _) = rows
            if first != second and first_side != second_side:
                order.add((first, second) if first_side < second_side else (second, first))
            partner[first], partner[second] = second, first
        sides = {name: side for name, side, _ in rows}
        facings = {name: facing for name, _, facing in rows}
        gaze_targets = {
            str(pl.get("character") or "").strip(): str(pl.get("gaze_target") or "").strip()
            for pl in (shot.get("blocking") or {}).get("placements") or []
            if isinstance(pl, dict) and str(pl.get("character") or "").strip()
        }
        for left, right in order:
            if left in sides and right in sides and sides[left] > sides[right]:
                verdict.refusals.append({"code": "AXIS_ORDER_FLIPPED", "shot_id": view.id,
                                         "left": left, "right": right})
        if len(rows) > 2:
            continue
        for name, facing in facings.items():
            other = partner.get(name)
            if other is None or other == name:
                continue
            if _is_explicit_non_partner_gaze(gaze_targets.get(name, ""), other, resolved_tokens):
                continue
            away = (_FACING_LEFT if (name, other) in order
                    else _FACING_RIGHT if (other, name) in order else None)
            if away and facing in away:
                verdict.refusals.append({"code": "AXIS_FACING_REVERSED", "shot_id": view.id,
                                         "character": name, "faces": facing, "toward": other})


def _report_props(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    for view in views[1:]:
        held = _props(shots[view.index])
        if view.mode == "last_frame" and held - _props(shots[view.index - 1]):
            # One take cannot cut to a prop nobody picked up; the picture may
            # still show it being taken, so this is reported, not refused.
            for prop in sorted(held - _props(shots[view.index - 1])):
                verdict.warnings.append({"code": "PROP_FROM_NOWHERE", "shot_id": view.id, "prop": prop})


def _props(shot: dict[str, Any]) -> set[str]:
    return {str(prop).strip() for placement in (shot.get("blocking") or {}).get("placements") or []
            for prop in placement.get("props") or [] if str(prop).strip()}


_BARE_EMOTION_RE = re.compile(
    r"\b(?:angry|furious|enraged|sad|sorrowful|depressed|shocked|stunned|surprised|"
    r"fearful|scared|terrified|afraid|happy|joyful|delighted|nervous|anxious|worried|"
    r"upset|frustrated|disappointed|jealous|guilty|ashamed|confused|relieved|heartbroken)\b",
    flags=re.IGNORECASE,
)
_FACIAL_ANATOMY_RE = re.compile(
    r"\b(?:brow|brows|eyebrow|eyebrows|forehead|eyelid|eyelids|lid|lids|eye|eyes|"
    r"pupil|pupils|iris|gaze|blink|blinks|blinking|squint|squints|squinting|"
    r"nostril|nostrils|nose|cheek|cheeks|cheekbone|cheekbones|lip|lips|mouth|"
    r"corner|corners|jaw|jawline|chin|throat|neck|breath|breathe|breathing|"
    r"inhale|inhales|inhaling|exhale|exhales|exhaling|swallow|swallows|swallowing|"
    r"tear|tears|lash|lashes|temple|temples|clench|clenches|clenching|tighten|tightens|"
    r"tightening|twitch|twitches|flinch|flinches|tremble|trembles|trembling|frown|frowns|"
    r"wrinkle|wrinkles|furrow|furrows|part|parts|parting)\b",
    flags=re.IGNORECASE,
)


def detect_bare_emotion_words(expression: str) -> list[str]:
    """Return bare abstract emotion words when ``expression`` lacks observable facial anatomy.

    Part of the single continuity verdict (never a second gate): concrete
    anatomical descriptions (brow/eyelid/gaze/nostril/lip/jaw/throat/breath)
    always pass cleanly even if they also mention an emotional colour.
    """
    text = str(expression or "").strip()
    if not text:
        return []
    if _FACIAL_ANATOMY_RE.search(text):
        return []
    matches = _BARE_EMOTION_RE.findall(text)
    return list(dict.fromkeys(word.lower() for word in matches))


def _report_bare_emotions(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    for view in views:
        shot = shots[view.index]
        for idx, window in enumerate(shot.get("timeline") or []):
            if not isinstance(window, dict):
                continue
            words = detect_bare_emotion_words(str(window.get("expression") or ""))
            if words:
                verdict.warnings.append({
                    "code": "BARE_EMOTION_WORD",
                    "shot_id": view.id,
                    "window": idx,
                    "words": words,
                })


def _report_process_postures(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    """Warn when 0.0s opening blocking.posture leaks multi-step process actions."""
    for view in views:
        shot = shots[view.index]
        for idx, pl in enumerate((shot.get("blocking") or {}).get("placements") or []):
            if not isinstance(pl, dict):
                continue
            posture = str(pl.get("posture") or "").strip()
            match = _PROCESS_POSTURE_RE.search(posture)
            if match:
                verdict.warnings.append({
                    "code": "BLOCKING_POSTURE_PROCESS_ACTION",
                    "shot_id": view.id,
                    "placement": idx,
                    "cue": match.group(0),
                })


_HIGH_AMPLITUDE_CAMERA_MOVES = frozenset({"orbit", "whip_pan", "crane"})


def _report_camera_rhythm(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    """Lightweight non-blocking pacing warnings for camera movement rhythm."""
    if not views:
        return
    moves = [
        (view.id, str((shots[view.index].get("camera") or {}).get("move") or "static").strip().lower())
        for view in views
    ]

    if len(moves) >= 5:
        static_run: list[str] = []
        for sid, move in moves:
            if move == "static":
                static_run.append(sid)
            else:
                if len(static_run) >= 4:
                    verdict.warnings.append({
                        "code": "STATIC_CAMERA_MONOTONY",
                        "shot_ids": list(static_run),
                        "run_length": len(static_run),
                    })
                static_run = []
        if len(static_run) >= 4:
            verdict.warnings.append({
                "code": "STATIC_CAMERA_MONOTONY",
                "shot_ids": list(static_run),
                "run_length": len(static_run),
            })

    big_run: list[tuple[str, str]] = []
    for sid, move in moves:
        if move in _HIGH_AMPLITUDE_CAMERA_MOVES:
            big_run.append((sid, move))
        else:
            if len(big_run) >= 3:
                verdict.warnings.append({
                    "code": "EXCESSIVE_CAMERA_MOTION",
                    "shot_ids": [item[0] for item in big_run],
                    "moves": [item[1] for item in big_run],
                    "run_length": len(big_run),
                })
            big_run = []
    if len(big_run) >= 3:
        verdict.warnings.append({
            "code": "EXCESSIVE_CAMERA_MOTION",
            "shot_ids": [item[0] for item in big_run],
            "moves": [item[1] for item in big_run],
            "run_length": len(big_run),
        })


_PARALLAX_CONTAMINATION_RE = re.compile(
    r"\b(?:horse|horseback|steed|charger|mane|saddle|reins|modao|broadsword|longsword|sword|blade|"
    r"halberd|spear|shaft|hilt|pommel|shield|shields|helmet|armor|armour|shoulder|arm|gauntlet)\b",
    flags=re.IGNORECASE,
)


def _report_parallax_hygiene(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    """Warn when foreground_parallax contains mounts, character weapons, or character shields/limbs."""
    for view in views:
        fg = str((shots[view.index].get("camera") or {}).get("foreground_parallax") or "").strip()
        if not fg:
            continue
        match = _PARALLAX_CONTAMINATION_RE.search(fg)
        if match:
            verdict.warnings.append({
                "code": "FOREGROUND_PARALLAX_CONTAMINATION",
                "shot_id": view.id,
                "cue": match.group(0).lower(),
                "foreground_parallax": fg[:160],
            })


#: A physical action whose contact, impact or motion the audience must hear.
_ACTION_FOLEY_CUE_RE = re.compile(
    r"\b(?:draw(?:s|ing)?|slam(?:s|ming)?|strik(?:e|es|ing)|charg(?:e|es|ing)|gallop\w*|clash(?:es|ing)?|"
    r"thrust\w*|whip\w*|unsheath\w*|smash\w*|collid\w*|slash\w*|stab\w*|punch\w*|kick\w*|stomp\w*|"
    r"crash\w*|shatter\w*|pound\w*)\b",
    flags=re.IGNORECASE,
)
#: A body of fighters named in a shot's set, and the words that say how big it is.
_EPIC_ENSEMBLE_RE = re.compile(r"\b(?:soldiers?|cavalry|arm(?:y|ies)|troops?)\b", flags=re.IGNORECASE)
_EPIC_SCALE_RE = re.compile(
    r"\b(?:thousands?|ranks?|sea of|horizon|massed|stretch(?:es|ing)?|endless|dense)\b",
    flags=re.IGNORECASE,
)


def _report_immersion_foley(verdict: BoardVerdict, views: list[ShotView], shots: list[dict[str, Any]]) -> None:
    """Lightweight non-blocking warnings for sound and scale (H3PromptCompiler 2.9.0).

    A dialogue-free shot whose timeline shows a physical action but carries no
    ``sfx`` on any window renders with nothing to hear but the ambience.  A set
    that names an army without saying how vast it is renders as a handful of
    people.  Both are the director's to answer on the next pass; neither refuses
    the board.
    """
    for view in views:
        shot = shots[view.index]
        windows = [window for window in (shot.get("timeline") or []) if isinstance(window, dict)]
        action_text = " ".join(
            [str(window.get("action") or "") for window in windows]
            + [str((cut or {}).get("visual_description") or "") for cut in (shot.get("internal_cuts") or [])]
        )
        cue = _ACTION_FOLEY_CUE_RE.search(action_text)
        if not view.lines and cue and not any(str(window.get("sfx") or "").strip() for window in windows):
            verdict.warnings.append({
                "code": "MISSING_ACTION_FOLEY",
                "shot_id": view.id,
                "cue": cue.group(0).lower(),
            })
        depth = str(((shot.get("environment") or {}).get("depth")) or "")
        ensemble = _EPIC_ENSEMBLE_RE.search(depth)
        if ensemble and not _EPIC_SCALE_RE.search(depth):
            verdict.warnings.append({
                "code": "EPIC_SCALE_UNDERSTATED",
                "shot_id": view.id,
                "cue": ensemble.group(0).lower(),
            })


_BLADE_SUBJECT_RE = (
    r"(?:rune\s+sword|longsword|broadsword|modao|saber|sabre|halberd|spear|polearm|glaive|axe|dagger|"
    r"sword|blade|weapon|陌刀|长刀|大刀|战刀|长矛|符文长剑|长剑|剑尖|剑身|刀尖|刀身|刀刃|剑|刀)"
)
_BLADE_STATIC_RAISED_RE = re.compile(
    rf"(?:{_BLADE_SUBJECT_RE}[^.;\n]{{0,40}}\b(?:raised|lifted|held\s+high|angled\s+up|pointed\s+up|upward|upright|shouldered|overhead|elevated)\b|"
    rf"\b(?:holds?|holding|resting|rests?)\b[^.;\n]{{0,30}}{_BLADE_SUBJECT_RE}[^.;\n]{{0,30}}\b(?:high|up|raised|upward|upright|over\s+(?:his|her)\s+shoulder|across\s+(?:his|her)\s+shoulder)\b|"
    r"(?:剑已抬起|剑已举起|已举剑|举剑|抬剑|剑身斜指上方|剑尖朝上|刀口向上|刀刃向上|刀尖朝上|扛在肩上|高举))",
    flags=re.IGNORECASE,
)
_BLADE_TRANSITION_RAISE_RE = re.compile(
    rf"(?:\b(?:raises?|lifts?|elevates?|hefts?|swings?\s+up|hoists?)\b[^.;\n]{{0,32}}{_BLADE_SUBJECT_RE}|(?:抬起|举起|拔起|抡起|扬起)[^，。;\n]{{0,12}}{_BLADE_SUBJECT_RE}|举剑|抬剑|举刀|扬刀)",
    flags=re.IGNORECASE,
)
_BLADE_STATIC_LOWERED_RE = re.compile(
    rf"(?:{_BLADE_SUBJECT_RE}[^.;\n]{{0,40}}\b(?:lowered|dipped|dropped|sheathed|holstered|downward|at\s+(?:his|her)\s+side|resting)\b|"
    r"(?:剑已压低|剑尖压低|剑尖已垂|垂剑|已收剑|剑归鞘))",
    flags=re.IGNORECASE,
)
_BLADE_TRANSITION_LOWER_RE = re.compile(
    rf"(?:\b(?:dips?|lowers?|drops?|sheathes?)\b[^.;\n]{{0,32}}{_BLADE_SUBJECT_RE}|(?:压低|垂下|放下|收起)[^，。;\n]{{0,12}}{_BLADE_SUBJECT_RE}|压低剑尖)",
    flags=re.IGNORECASE,
)
_GROUND_WORDS = r"ground|earth|dirt|soil|dust|loess|sand|clay|turf|slope|mud|floor|stone|rock"
_GROUND_NOUN_RE = rf"(?:{_GROUND_WORDS})"
_BLADE_PLANTED_RE = re.compile(
    rf"(?:{_BLADE_SUBJECT_RE}[^.;\n]{{0,48}}\b(?:planted|thrust|driven|stabbed|plunged|buried|wedged|stuck)\b[^.;\n]{{0,24}}\b{_GROUND_NOUN_RE}\b|"
    rf"\b(?:plants?|planting|thrusts?|thrusting|drives?|driving|stabs?|stabbing|plunges?|plunging|buries?|burying)\b[^.;\n]{{0,36}}{_BLADE_SUBJECT_RE}[^.;\n]{{0,28}}\b(?:into|in)\s+(?:the\s+)?{_GROUND_NOUN_RE}\b|"
    rf"{_BLADE_SUBJECT_RE}[^.;\n]{{0,32}}\b(?:blade\s+down|tip\s+down|pointed\s+down)\b[^.;\n]{{0,24}}\b{_GROUND_NOUN_RE}\b|"
    r"(?:插进|插入|贯入|倒插|插在|扎入)[^，。;\n]{0,12}(?:地面|泥土|黄土|土里|土中|地下))",
    flags=re.IGNORECASE,
)
_PULL_VERB_RE = (
    r"(?:pulls?|pulled|pulling|yanks?|yanked|yanking|wrenches?|wrenched|wrenching|"
    r"draws?|drew|drawing|lifts?|lifted|lifting|heaves?|heaved|heaving|"
    r"rips?|ripped|ripping|frees?|freed|freeing|tears?|tore|tearing|extracts?|extracted|extracting)"
)
_BLADE_PULL_FROM_GROUND_RE = re.compile(
    rf"(?:\b{_PULL_VERB_RE}\b[^.;\n]{{0,44}}{_BLADE_SUBJECT_RE}?[^.;\n]{{0,28}}\b(?:out\s+of|from)\s+(?:the\s+)?(?:(?:packed|yellow|dry|churned)\s+)?{_GROUND_NOUN_RE}\b|"
    rf"\b{_PULL_VERB_RE}\b[^.;\n]{{0,36}}{_BLADE_SUBJECT_RE}[^.;\n]{{0,20}}\bfree\b|"
    r"(?:拔出|抽出|起出)[^，。;\n]{0,12}(?:地面|泥土|黄土|土里|土中|地下)|从(?:地上|地面|泥土|黄土|土里|土中)拔出)",
    flags=re.IGNORECASE,
)
_MOUNTED_RE = re.compile(
    r"\b(?:mounted\s+on|mounted\b|astride\s+(?:a|the|his|her)?\s*(?:black\s+|war)?(?:horse|steed|charger)|"
    r"on\s+horseback|in\s+the\s+saddle|riding\s+(?:a|the|his|her)?\s*(?:black\s+|war)?(?:horse|steed|charger))\b|"
    r"(?:骑马|骑在马上|跨上战马|马背上|马上)",
    flags=re.IGNORECASE,
)
_ON_FOOT_RE = re.compile(
    r"\b(?:on\s+foot|standing\s+(?:on\s+the\s+ground|in\s+the\s+dust|firmly\s+on\s+the\s+earth|astride\s+the\s+earth)|"
    r"boots?\s+planted\s+(?:in|on)\s+(?:the\s+)?(?:dust|dirt|earth|ground)|strides?\s+forward\s+on\s+foot|"
    r"stands?\s+(?:grounded|on\s+foot))\b|(?:徒步|步战|立于阵前|双脚踩在)",
    flags=re.IGNORECASE,
)
_STANDING_RE = re.compile(
    rf"(?:{_ON_FOOT_RE.pattern}|"
    r"\b(?:standing|stands|stood|on\s+(?:his|her|their)\s+feet|walking|walks|pacing|paces|striding|strides)\b|"
    r"(?:站着|站在|站立|立于|屹立|伫立|站姿))",
    flags=re.IGNORECASE,
)
_SEATED_RE = re.compile(
    r"\b(?:seated|sitting|sits|sat|"
    r"perched\s+on\s+(?:a|the|his|her)?\s*(?:chair|bench|stool|seat|couch|sofa|bed|step|ledge)|"
    r"slumped\s+(?:in|on)\s+(?:a|the)?\s*(?:chair|bench|seat|couch|sofa))\b|"
    r"(?:坐着|坐在|端坐|正坐|落座|入座|盘坐|盘腿坐|席地而坐|坐姿)",
    flags=re.IGNORECASE,
)
_KNEELING_RE = re.compile(
    r"\b(?:kneeling|kneels|knelt|on\s+(?:one|both|his|her|their)\s+knees?|genuflecting)\b|"
    r"(?:跪着|跪在|单膝跪|双膝跪|跪地|跪姿)",
    flags=re.IGNORECASE,
)
_LYING_RE = re.compile(
    r"\b(?:(?:lying|lies)\s+(?:down|flat|prone|supine|still|motionless|on|across|in)|"
    r"laid\s+out|prostrate|sprawled\s+(?:on|across)|stretched\s+out\s+on|bedridden)\b|"
    r"(?:躺着|躺在|平躺|仰卧|俯卧|卧床|倒卧)",
    flags=re.IGNORECASE,
)
_MOUNT_TRANSITION_RE = re.compile(
    r"\b(?:mounts?\s+(?:a|the|his|her)?\s*(?:black\s+|war)?(?:horse|steed|charger|saddle)|"
    r"dismounts?|leaps?\s+(?:onto|from|off)\s+(?:the\s+)?(?:horse|steed|saddle)|"
    r"swings?\s+(?:into|out\s+of)\s+(?:the\s+)?saddle|drops?\s+(?:from|off)\s+(?:the\s+)?(?:horse|saddle))\b|"
    r"(?:翻身上马|跨上马背|下马|翻身下马|跃下马背)",
    flags=re.IGNORECASE,
)
_POSTURE_TO_STANDING_RE = re.compile(
    r"\b(?:stands?\s+up|stood\s+up|standing\s+up|rises?|rose|rising|gets?\s+up|got\s+up|getting\s+up|"
    r"pushes?\s+(?:up|back)\s+from\s+(?:the\s+|a\s+)?(?:chair|table|bench|seat|stool|ground|floor)|"
    r"(?:climbs?|springs?|leaps?|scrambles?)\s+to\s+(?:his|her|their)\s+feet|"
    r"lifts?\s+(?:himself|herself|themselves)\s+up|straightens?\s+up\s+from)\b|"
    r"(?:起身|站起|站起身|站了起来|霍然起身|猛然站起|扶桌起身|推椅起身|起立)",
    flags=re.IGNORECASE,
)
_POSTURE_TO_SEATED_RE = re.compile(
    r"\b(?:sits?\s+down|sat\s+down|sitting\s+down|takes?\s+a\s+seat|took\s+a\s+seat|taking\s+a\s+seat|"
    r"(?:settles?|drops?|sinks?|lowers?\s+(?:himself|herself|themselves))\s+(?:down\s+|back\s+)?"
    r"(?:into|onto|on|at)\s+(?:the\s+|a\s+)?(?:chair|bench|stool|seat|couch|sofa|table)|"
    r"pulls?\s+out\s+(?:a|the)\s+chair\s+and\s+sits)\b|"
    r"(?:坐下|坐了下来|落座|入座|坐回|坐上|坐到)",
    flags=re.IGNORECASE,
)
_POSTURE_TO_KNEELING_RE = re.compile(
    r"\b(?:kneels?\s+down|knelt\s+down|"
    r"(?:drops?|falls?|sinks?|goes?\s+down)\s+(?:to|on)\s+(?:one|both|his|her|their)\s+knees?)\b|"
    r"(?:跪下|跪倒|单膝跪地|双膝跪地|扑通跪下)",
    flags=re.IGNORECASE,
)
_POSTURE_TO_LYING_RE = re.compile(
    r"\b(?:lies?\s+down|lay\s+down|lying\s+down|"
    r"collapses?\s+(?:onto|to)\s+(?:the\s+)?(?:floor|ground|bed|cot)|"
    r"falls?\s+(?:flat|back|onto\s+(?:the\s+)?(?:bed|floor|ground))|"
    r"slumps?\s+to\s+(?:the\s+)?(?:floor|ground)|stretches?\s+out\s+on)\b|"
    r"(?:躺下|倒地|卧倒|瘫倒|躺倒)",
    flags=re.IGNORECASE,
)
_LIGHT_EXTINGUISHED_RE = re.compile(
    r"(?:\b(?:light|sunlight|dusk|glow|sunset)\s+(?:has\s+|is\s+)?(?:gone|faded|vanished|died|withdrawn)\b"
    r"|\b(?:falls?|sinks?|darkens?)\s+(?:into|to)\s+(?:full|deep|complete|blue-grey|cool)?\s*(?:dark|darkness|shadow)\b"
    r"|\b(?:fully\s+(?:dark|shadowed)|completely\s+dark|corridor\s+dimmed|room\s+darkened)\b)",
    flags=re.IGNORECASE,
)
_LIGHT_REAPPEAR_RE = re.compile(
    r"(?:\b(?:sliver|ray|beam|shaft|edge|glow)\b[^.;\n]{0,36}\b(?:creeps?|slides?|touches?|reaches?|widens?|returns?|strikes?|illuminates?)\b"
    r"|\b(?:light|dusk|sunlight)\b[^.;\n]{0,24}\b(?:creeps?|slides?|widens?|returns?|brightens?|illuminates?|touches?)\b"
    r"|\bwidens\s+across\b)",
    flags=re.IGNORECASE,
)
_NEW_PRACTICAL_LIGHT_RE = re.compile(
    r"\b(?:turns?\s+on|switches?\s+on|flips?\s+on|ignites?|strikes?\s+(?:a\s+)?match|opens?\s+(?:the\s+)?door|"
    r"raises?\s+(?:a|the)\s+(?:lantern|lamp|candle|torch|flashlight))\b",
    flags=re.IGNORECASE,
)


def _blade_pole(text: str, *, allow_transitions: bool = False) -> str | None:
    """Extract canonical sword/blade vertical pole from prose when unambiguous."""
    if not text:
        return None
    raised = bool(
        _BLADE_STATIC_RAISED_RE.search(text)
        or (allow_transitions and _BLADE_TRANSITION_RAISE_RE.search(text))
    )
    lowered = bool(
        _BLADE_STATIC_LOWERED_RE.search(text)
        or (allow_transitions and _BLADE_TRANSITION_LOWER_RE.search(text))
    )
    if raised and not lowered:
        return "raised"
    if lowered and not raised:
        return "lowered"
    return None


def _blocking_posture_text(shot: dict[str, Any]) -> str:
    placements = (shot.get("blocking") or {}).get("placements") or []
    return " ".join(
        str(pl.get("posture") or "")
        for pl in placements
        if isinstance(pl, dict) and str(pl.get("posture") or "").strip()
    )


def _closing_blade_pole(shot: dict[str, Any] | None) -> str | None:
    if not isinstance(shot, dict):
        return None
    pole = _blade_pole(str(shot.get("exit_state") or ""), allow_transitions=True)
    if pole:
        return pole
    timeline = [w for w in (shot.get("timeline") or []) if isinstance(w, dict)]
    if timeline:
        last_w = sorted(timeline, key=lambda w: float(w.get("start_s") or 0.0))[-1]
        pole = _blade_pole(str(last_w.get("action") or ""), allow_transitions=True)
        if pole:
            return pole
    return _blade_pole(_blocking_posture_text(shot), allow_transitions=False)


def _opening_blade_pole(shot: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return ``(entry_pole, blocking_pole)`` for a shot's start state."""
    entry_pole = _blade_pole(str(shot.get("entry_state") or ""), allow_transitions=False)
    blocking_pole = _blade_pole(_blocking_posture_text(shot), allow_transitions=False)
    return entry_pole, blocking_pole


def check_continuation_opening(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    *,
    mode: str,
    shot_id: str = "",
) -> list[dict[str, Any]]:
    """Single verdict checking opening-state continuity on ``last_frame`` joins.

    A ``cut`` shot starts fresh and is never blocked here.  A ``last_frame``
    shot carries the preceding shot's closing pose as its 0.0s anchor: its
    ``entry_state`` and opening ``blocking`` must match that closing pose
    rather than reverting to the opposite pole or anticipating
    ``timeline[0]``'s transition (which causes H3 to reset and repeat the
    predecessor's motion).
    """
    if str(mode or "").lower() != "last_frame":
        return []
    sid = shot_id or str(current.get("id") or "")
    entry_pole, blocking_pole = _opening_blade_pole(current)
    prev_pole = _closing_blade_pole(previous)

    if prev_pole:
        for source_name, open_pole in (("entry_state", entry_pole), ("blocking", blocking_pole)):
            if open_pole and open_pole != prev_pole:
                return [{
                    "code": "CONTINUATION_OPENING_CONFLICT",
                    "shot_id": sid,
                    "detail": f"{source_name}_reverses_predecessor",
                    "previous_state": prev_pole,
                    "opening_state": open_pole,
                }]

    timeline = sorted(
        (w for w in (current.get("timeline") or []) if isinstance(w, dict)),
        key=lambda w: float(w.get("start_s") or 0.0),
    )
    if timeline:
        first_action = str(timeline[0].get("action") or "")
        if entry_pole == "lowered" and _BLADE_TRANSITION_LOWER_RE.search(first_action):
            return [{
                "code": "CONTINUATION_OPENING_CONFLICT",
                "shot_id": sid,
                "detail": "entry_state_anticipates_lower_transition",
                "opening_state": entry_pole,
                "first_action": first_action[:120],
            }]
        if entry_pole == "raised" and _BLADE_TRANSITION_RAISE_RE.search(first_action):
            return [{
                "code": "CONTINUATION_OPENING_CONFLICT",
                "shot_id": sid,
                "detail": "entry_state_anticipates_raise_transition",
                "opening_state": entry_pole,
                "first_action": first_action[:120],
            }]

    if isinstance(previous, dict):
        prev_exit = str(previous.get("exit_state") or "")
        if _LIGHT_EXTINGUISHED_RE.search(prev_exit):
            first_action = str(timeline[0].get("action") or "") if timeline else ""
            vis = str(current.get("visual_description") or current.get("visual") or "")
            opening_text = f"{first_action} {vis}".strip()
            if _LIGHT_REAPPEAR_RE.search(opening_text) and not _NEW_PRACTICAL_LIGHT_RE.search(opening_text):
                return [{
                    "code": "CONTINUATION_OPENING_CONFLICT",
                    "shot_id": sid,
                    "detail": "lighting_rewinds_predecessor",
                    "previous_state": prev_exit[:120],
                    "opening_state": (first_action or vis)[:120],
                }]
    return []


def _judge_continuation_openings(
    verdict: BoardVerdict,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    *,
    previous_shot: dict[str, Any] | None = None,
) -> None:
    for view in views:
        if view.mode != "last_frame":
            continue
        prev = shots[view.index - 1] if view.index > 0 else previous_shot
        verdict.refusals.extend(
            check_continuation_opening(prev, shots[view.index], mode=view.mode, shot_id=view.id)
        )


_PROP_SURFACES = (
    rf"table|counter|desk|velvet|tray|bedding|quilt|mattress|bed|step|steps|stairs|"
    rf"threshold|sill|bench|mat|pillow|{_GROUND_WORDS}"
)
_PROP_PLACED_RE = re.compile(
    rf"(?:\b(?:places?|sets?|lays?|rests?|puts?|leaves?)\b[^.;\n]{{0,36}}\b(?:on|onto|upon|across)\s+(?:the\s+)?"
    rf"(?:stone\s+|wooden\s+)?(?:{_PROP_SURFACES})\b|"
    rf"\b(?:planted|placed|resting|laid|set)\b[^.;\n]{{0,24}}\b(?:on|onto|upon|in|into)\s+(?:the\s+)?"
    rf"(?:stone\s+|wooden\s+)?(?:{_PROP_SURFACES})\b|"
    r"(?:放在|搁在|置于|摆在)[^，。;\n]{0,12}(?:柜台|桌|绒布|被褥|石阶|台阶|地面))",
    flags=re.IGNORECASE,
)
_PROP_PICKUP_RE = re.compile(
    rf"(?:\b(?:picks?\s+up|picked\s+up|picking\s+up|retrieves?|retrieved|retrieving|"
    rf"scoops?\s+up|scooped\s+up|gathers?\s+up|snatches?\s+up)\b|"
    rf"\b(?:pulls?|pulled|pulling|yanks?|yanked|wrenches?|wrenched|wrenching|"
    rf"draws?|drew|lifts?|lifted|lifting|takes?|took|taking|grabs?|grabbed|grabbing|"
    rf"grasps?|grasped|grasping|clutches?|clutched|clutching|snatches?|snatched|"
    rf"raises?|raised|raising)\b[^.;\n]{{0,40}}\b(?:out\s+of|from|off)\s+(?:the\s+)?"
    rf"(?:(?:packed|yellow|dry|churned|stone|wooden|cold)\s+)?(?:{_PROP_SURFACES})\b|"
    rf"\b(?:picks?\s+up|picked\s+up|retrieves?|grabs?|grabbed|grasps?|grasped|"
    rf"clutches?|clutched|snatches?|snatched)\s+(?:the\s+|a\s+|an\s+|her\s+|his\s+)?"
    rf"(?:[a-z]+\s+){{0,2}}(?:ingot|gold|silver|coin|watch|key|letter|blade|sword|modao|"
    rf"dagger|lantern|cup|prop|scroll|book|pendant|jade|bowl|box|bundle|parcel|seal|token|"
    rf"amulet|fan|umbrella|weapon|spear|knife)\b|"
    rf"\bcloses?\s+(?:her|his|their)\s+(?:fingers?|hand|palm)\s+(?:around|over|on)\b|"
    rf"\b(?:holds?|holding|clutches?|clutching|grips?|gripping)\s+(?:the\s+|a\s+)?"
    rf"(?:[a-z]+\s+){{0,2}}(?:ingot|gold|coin|watch|key|letter|scroll|pendant|jade|bundle|box)"
    rf"\s+(?:in\s+(?:her|his|their)\s+(?:hand|palm|fingers?)|tightly)\b|"
    r"(?:拿起|拾起|拾取|抓起|拿回|取回|握入掌中|拔出|抽出))",
    flags=re.IGNORECASE,
)
_PROP_DRAW_RE = re.compile(
    r"(?:\b(?:draws?|unsheathes?|withdraws?|pulls?\s+out|takes?\s+out|produces?|reveals?|"
    r"fetches?|retrieves?|extracts?|brings?\s+out|slips?\s+out)\b|"
    r"(?:拔出|抽出|掏出|取出|拿出))",
    flags=re.IGNORECASE,
)


def _closing_weapon_state(shot: dict[str, Any] | None) -> str | None:
    """Classify a shot's closing weapon state into ``planted | raised | None``."""
    if not isinstance(shot, dict):
        return None
    exit_text = str(shot.get("exit_state") or "")
    if _BLADE_PLANTED_RE.search(exit_text) and not _BLADE_PULL_FROM_GROUND_RE.search(exit_text):
        return "planted"
    timeline = sorted(
        (w for w in (shot.get("timeline") or []) if isinstance(w, dict)),
        key=lambda w: float(w.get("start_s") or 0.0),
    )
    planted = bool(_BLADE_PLANTED_RE.search(_blocking_posture_text(shot)))
    for w in timeline:
        act = str(w.get("action") or "")
        if _BLADE_PLANTED_RE.search(act):
            planted = True
        if _BLADE_PULL_FROM_GROUND_RE.search(act):
            planted = False
    if planted and not _BLADE_PULL_FROM_GROUND_RE.search(exit_text):
        return "planted"
    if _closing_blade_pole(shot) == "raised":
        return "raised"
    return None


def _closing_prop_state_map(shot: dict[str, Any] | None) -> dict[str, str]:
    """Single source for closing prop state per character, preferring structured ``prop_state``."""
    if not isinstance(shot, dict):
        return {}
    placements = [
        p for p in ((shot.get("blocking") or {}).get("placements") or [])
        if isinstance(p, dict) and str(p.get("character") or "").strip()
    ]
    timeline = sorted(
        (w for w in (shot.get("timeline") or []) if isinstance(w, dict)),
        key=lambda w: float(w.get("start_s") or 0.0),
    )
    exit_text = str(shot.get("exit_state") or "")
    out: dict[str, str] = {}
    for p in placements:
        raw_state = str(p.get("prop_state") or "").strip().lower()
        if not raw_state:
            continue
        char = str(p.get("character") or "").strip()
        if raw_state == "planted_or_placed":
            st = "planted_or_placed"
            for w in timeline:
                act = str(w.get("action") or "")
                if _BLADE_PULL_FROM_GROUND_RE.search(act) or _PROP_PICKUP_RE.search(act):
                    st = "held"
                if _BLADE_PLANTED_RE.search(act) or _PROP_PLACED_RE.search(act):
                    st = "planted_or_placed"
            if (_BLADE_PULL_FROM_GROUND_RE.search(exit_text) or _PROP_PICKUP_RE.search(exit_text)) and not (
                _BLADE_PLANTED_RE.search(exit_text) or _PROP_PLACED_RE.search(exit_text)
            ):
                st = "held"
            elif _BLADE_PLANTED_RE.search(exit_text) or _PROP_PLACED_RE.search(exit_text):
                st = "planted_or_placed"
            out[char] = st
        elif raw_state in {"held", "drawn"}:
            st = "held"
            for w in timeline:
                act = str(w.get("action") or "")
                if _BLADE_PLANTED_RE.search(act) or _PROP_PLACED_RE.search(act):
                    st = "planted_or_placed"
                if _BLADE_PULL_FROM_GROUND_RE.search(act) or _PROP_PICKUP_RE.search(act):
                    st = "held"
            if (_BLADE_PLANTED_RE.search(exit_text) or _PROP_PLACED_RE.search(exit_text)) and not (
                _BLADE_PULL_FROM_GROUND_RE.search(exit_text) or _PROP_PICKUP_RE.search(exit_text)
            ):
                st = "planted_or_placed"
            out[char] = st
        elif raw_state == "concealed":
            st = "concealed"
            for w in timeline:
                act = str(w.get("action") or "")
                if _PROP_DRAW_RE.search(act) or _PROP_PICKUP_RE.search(act):
                    st = "held"
                if _BLADE_PLANTED_RE.search(act) or _PROP_PLACED_RE.search(act):
                    st = "planted_or_placed"
            if (
                (_BLADE_PLANTED_RE.search(exit_text) or _PROP_PLACED_RE.search(exit_text))
                and not _PROP_PICKUP_RE.search(exit_text)
            ):
                st = "planted_or_placed"
            elif _PROP_DRAW_RE.search(exit_text) or _PROP_PICKUP_RE.search(exit_text):
                st = "held"
            out[char] = st

    if out:
        return out

    # Smooth fallback to text regex when structured prop_state is absent.
    weapon_state = _closing_weapon_state(shot)
    if weapon_state == "planted":
        return {"__shot__": "planted_or_placed"}
    if weapon_state == "raised":
        return {"__shot__": "held"}
    if _PROP_PLACED_RE.search(exit_text) and not _PROP_PICKUP_RE.search(exit_text):
        return {"__shot__": "planted_or_placed"}
    return {}


_POSTURE_TRANSITION_BY_TARGET: dict[str, re.Pattern[str]] = {
    "standing": _POSTURE_TO_STANDING_RE,
    "seated": _POSTURE_TO_SEATED_RE,
    "kneeling": _POSTURE_TO_KNEELING_RE,
    "lying": _POSTURE_TO_LYING_RE,
}


def _body_posture_state_from_text(text: str) -> str | None:
    """Classify unambiguous physical posture into ``mounted | seated | standing | kneeling | lying``."""
    if not text:
        return None
    mounted = bool(_MOUNTED_RE.search(text))
    kneeling = bool(_KNEELING_RE.search(text))
    lying = bool(_LYING_RE.search(text))
    # "sits mounted on horseback" is mounted, not seated.
    seated = bool(_SEATED_RE.search(text)) and not mounted
    standing = bool(_STANDING_RE.search(text))
    states = [
        name
        for name, hit in (
            ("mounted", mounted),
            ("seated", seated),
            ("standing", standing),
            ("kneeling", kneeling),
            ("lying", lying),
        )
        if hit
    ]
    return states[0] if len(states) == 1 else None


def _character_posture_states(shot: dict[str, Any], *, phase: str) -> dict[str, str]:
    """Extract unambiguous per-character body posture at shot opening or closing."""
    out: dict[str, str] = {}
    placements = [
        pl for pl in ((shot.get("blocking") or {}).get("placements") or [])
        if isinstance(pl, dict) and str(pl.get("character") or "").strip()
    ]
    for pl in placements:
        name = str(pl.get("character") or "").strip()
        state = _body_posture_state_from_text(str(pl.get("posture") or ""))
        if state:
            out[name] = state
    if len(placements) == 1:
        only_name = str(placements[0].get("character") or "").strip()
        state_text = str(shot.get("entry_state" if phase == "open" else "exit_state") or "")
        extra = _body_posture_state_from_text(state_text)
        if extra and (phase == "close" or only_name not in out):
            out[only_name] = extra
    return out


def _clause_attributes_other_character(
    text: str,
    char_name: str,
    all_chars: set[str],
    token_map: dict[str, str] | None,
) -> bool:
    """Return True when ``text`` explicitly names another cast member without naming ``char_name``."""
    if len(all_chars) <= 1:
        return False
    tmap = token_map or {}
    if _text_matches_character(text, char_name, tmap):
        return False
    return any(
        other != char_name and _text_matches_character(text, other, tmap)
        for other in all_chars
    )


def _text_has_posture_transition_for_char(
    text: str,
    pattern: re.Pattern[str],
    *,
    char_name: str,
    all_chars: set[str],
    token_map: dict[str, str] | None,
) -> bool:
    if not text or not pattern.search(text):
        return False
    for clause in re.split(r"[.;\n]+", text):
        if not pattern.search(clause):
            continue
        if not _clause_attributes_other_character(clause, char_name, all_chars, token_map):
            return True
    return False


def _has_posture_transition(
    prev: dict[str, Any] | None,
    cur: dict[str, Any],
    prev_state: str,
    cur_state: str,
    *,
    char_name: str,
    token_map: dict[str, str] | None = None,
) -> bool:
    """Check whether prev tail or cur opening stages an explicit transition into ``cur_state``."""
    if "mounted" in {prev_state, cur_state}:
        pattern = _MOUNT_TRANSITION_RE
    else:
        pattern = _POSTURE_TRANSITION_BY_TARGET.get(cur_state)
    if pattern is None:
        return False

    cur_placements = [
        pl for pl in ((cur.get("blocking") or {}).get("placements") or [])
        if isinstance(pl, dict) and str(pl.get("character") or "").strip()
    ]
    prev_placements = [
        pl for pl in (((prev or {}).get("blocking") or {}).get("placements") or [])
        if isinstance(pl, dict) and str(pl.get("character") or "").strip()
    ]
    all_chars = {
        str(pl.get("character") or "").strip()
        for pl in (*prev_placements, *cur_placements)
        if str(pl.get("character") or "").strip()
    }
    if char_name:
        all_chars.add(char_name)

    if isinstance(prev, dict):
        # Scan prev timeline chronologically + exit_state so an earlier reverse move
        # (e.g. sitting down in S1) cannot excuse standing up without a verb in S2.
        prev_timeline = sorted(
            (w for w in (prev.get("timeline") or []) if isinstance(w, dict)),
            key=lambda w: float(w.get("start_s") or 0.0),
        )
        prev_tail_chunks = [str(w.get("action") or "") for w in prev_timeline]
        prev_tail_chunks.append(str(prev.get("exit_state") or ""))
        if not prev_timeline:
            prev_tail_chunks.append(str(prev.get("visual_description") or ""))
        reverse_pattern = (
            _MOUNT_TRANSITION_RE if "mounted" in {prev_state, cur_state}
            else _POSTURE_TRANSITION_BY_TARGET.get(prev_state)
        )
        net_transitioned = False
        for chunk in prev_tail_chunks:
            if _text_has_posture_transition_for_char(
                chunk, pattern, char_name=char_name, all_chars=all_chars, token_map=token_map
            ):
                net_transitioned = True
            elif reverse_pattern is not None and _text_has_posture_transition_for_char(
                chunk, reverse_pattern, char_name=char_name, all_chars=all_chars, token_map=token_map
            ):
                net_transitioned = False
        if net_transitioned:
            return True

    cur_timeline = sorted(
        (w for w in (cur.get("timeline") or []) if isinstance(w, dict)),
        key=lambda w: float(w.get("start_s") or 0.0),
    )
    char_posture = next(
        (str(pl.get("posture") or "") for pl in cur_placements if str(pl.get("character") or "").strip() == char_name),
        "",
    )
    cur_opening_chunks = [
        str(cur.get("entry_state") or ""),
        str(cur_timeline[0].get("action") or "") if cur_timeline else "",
        char_posture,
    ]
    if not cur_timeline:
        cur_opening_chunks.append(str(cur.get("visual_description") or ""))
    return any(
        _text_has_posture_transition_for_char(
            chunk, pattern, char_name=char_name, all_chars=all_chars, token_map=token_map
        )
        for chunk in cur_opening_chunks
    )


def _judge_cross_shot_physical_state(
    verdict: BoardVerdict,
    views: list[ShotView],
    shots: list[dict[str, Any]],
    *,
    previous_shot: dict[str, Any] | None = None,
    scene_stage: dict[str, Any] | None = None,
    scene_location: str = "",
    token_map: dict[str, str] | None = None,
) -> None:
    """Enforce causal cross-shot physical state across BOTH cuts and last_frame joins.

    Skips ``time_or_space_jump`` and explicit location changes.  Prefers
    structured ``blocking.placements[].prop_state`` and smoothly falls back to
    prose regex when ``prop_state`` is absent, unifying prop/weapon continuity
    and body posture continuity under one rule:
    1. Prop ``planted_or_placed`` at shot N close -> cannot jump to ``held``/``drawn``
       or raised blade at shot N+1 without a visible pull-out / pick-up action;
    2. Prop ``concealed`` at shot N close -> cannot jump to ``held`` at shot N+1
       without a visible draw / reveal action;
    3. Weapon already ``held``/raised (not planted) -> first action pulls it out of the ground;
    4. Same character flips unambiguously between body postures
       (``mounted | seated | standing | kneeling | lying``) across adjacent shots
       (including hard ``cut`` joins) without an explicit transition verb in the
       previous shot's tail or current shot's opening.
    """
    stage_postures: dict[str, str] = {}
    if isinstance(scene_stage, dict):
        for actor in scene_stage.get("actors") or []:
            if not isinstance(actor, dict):
                continue
            cname = str(actor.get("character") or "").strip()
            st = _body_posture_state_from_text(str(actor.get("stance") or ""))
            if cname and st:
                stage_postures[cname] = st
    last_postures: dict[str, str] = (
        _character_posture_states(previous_shot, phase="close")
        if isinstance(previous_shot, dict)
        else dict(stage_postures)
    )
    last_loc = (
        str(previous_shot.get("location") or previous_shot.get("location_id") or "").strip()
        if isinstance(previous_shot, dict)
        else str(scene_location or "").strip()
    )

    for view in views:
        cur = shots[view.index]
        prev = shots[view.index - 1] if view.index > 0 else previous_shot
        cur_loc = str(cur.get("location") or cur.get("location_id") or "").strip()
        prev_loc = (
            str(prev.get("location") or prev.get("location_id") or "").strip()
            if isinstance(prev, dict)
            else last_loc
        )
        location_changed = bool(prev_loc and cur_loc and prev_loc != cur_loc)
        if view.motivation == "time_or_space_jump" or location_changed:
            last_postures = _character_posture_states(cur, phase="close")
            last_loc = cur_loc or prev_loc
            continue

        # 1. Unified cross-shot prop state continuity (structured prop_state first, regex fallback).
        if isinstance(prev, dict):
            prev_states = _closing_prop_state_map(prev)
            entry_text = str(cur.get("entry_state") or "")
            blocking_text = _blocking_posture_text(cur)
            timeline = sorted(
                (w for w in (cur.get("timeline") or []) if isinstance(w, dict)),
                key=lambda w: float(w.get("start_s") or 0.0),
            )
            first_action = str(timeline[0].get("action") or "") if timeline else ""
            cur_placements = [
                p for p in ((cur.get("blocking") or {}).get("placements") or [])
                if isinstance(p, dict) and str(p.get("character") or "").strip()
            ]
            cur_structured = {
                str(p.get("character") or "").strip(): str(p.get("prop_state") or "").strip().lower()
                for p in cur_placements
                if str(p.get("prop_state") or "").strip()
            }
            entry_pole, blocking_pole = _opening_blade_pole(cur)
            has_pull_or_pickup = bool(
                _BLADE_PULL_FROM_GROUND_RE.search(entry_text)
                or _BLADE_PULL_FROM_GROUND_RE.search(first_action)
                or _PROP_PICKUP_RE.search(entry_text)
                or _PROP_PICKUP_RE.search(first_action)
            )
            has_draw = bool(
                has_pull_or_pickup
                or _PROP_DRAW_RE.search(entry_text)
                or _PROP_DRAW_RE.search(first_action)
            )
            cur_opens_planted_text = bool(
                _BLADE_PLANTED_RE.search(entry_text)
                or _BLADE_PLANTED_RE.search(blocking_text)
                or _PROP_PLACED_RE.search(entry_text)
                or _PROP_PLACED_RE.search(blocking_text)
                or _BLADE_PULL_FROM_GROUND_RE.search(entry_text)
                or _BLADE_PULL_FROM_GROUND_RE.search(first_action)
            )

            # Pair previous closing prop state with current opening prop state.
            # Per-character matching avoids cross-contaminating two characters' different weapons;
            # ``__shot__`` applies when previous shot used regex fallback or shared single-shot prop.
            pairs: list[tuple[str | None, str, str | None]] = []
            if cur_structured:
                for char_name, cur_st in cur_structured.items():
                    if char_name in prev_states:
                        pairs.append((char_name, prev_states[char_name], cur_st))
                    elif "__shot__" in prev_states:
                        pairs.append((char_name, prev_states["__shot__"], cur_st))
                    elif prev_states and (_props(prev) & _props(cur)):
                        # Shared prop passed across characters (e.g. watch left on table by A, picked up by B).
                        shared_prev = next(
                            (st for st in prev_states.values() if st == "planted_or_placed"),
                            next(iter(prev_states.values())),
                        )
                        pairs.append((char_name, shared_prev, cur_st))
            elif prev_states:
                # Current shot has no structured prop_state -> check against shot-level fallback.
                for p_char, p_st in prev_states.items():
                    if p_char == "__shot__" or any(
                        str(pl.get("character") or "").strip() == p_char for pl in cur_placements
                    ) or len(prev_states) == 1:
                        pairs.append((None if p_char == "__shot__" else p_char, p_st, None))

            prop_conflict_emitted = False
            for char_name, prev_st, cur_st in pairs:
                if prop_conflict_emitted:
                    break
                if prev_st == "planted_or_placed":
                    if cur_st == "held":
                        if has_pull_or_pickup and entry_pole != "raised" and blocking_pole != "raised":
                            continue
                        verdict.refusals.append({
                            "code": "CROSS_SHOT_PROP_STATE_CONFLICT",
                            "shot_id": view.id,
                            **({"character": char_name} if char_name else {}),
                            "detail": (
                                "planted_to_raised_without_pull"
                                if (entry_pole == "raised" or blocking_pole == "raised")
                                else "planted_to_held_without_pull"
                            ),
                            "previous_state": "planted_or_placed",
                            "opening_state": "held",
                        })
                        prop_conflict_emitted = True
                    elif cur_st == "drawn":
                        if (entry_pole == "raised" or blocking_pole == "raised") or not has_pull_or_pickup:
                            verdict.refusals.append({
                                "code": "CROSS_SHOT_PROP_STATE_CONFLICT",
                                "shot_id": view.id,
                                **({"character": char_name} if char_name else {}),
                                "detail": "planted_to_drawn_without_pull",
                                "previous_state": "planted_or_placed",
                                "opening_state": "drawn",
                            })
                            prop_conflict_emitted = True
                    elif cur_st is None:
                        if not cur_opens_planted_text and (entry_pole == "raised" or blocking_pole == "raised"):
                            verdict.refusals.append({
                                "code": "CROSS_SHOT_PROP_STATE_CONFLICT",
                                "shot_id": view.id,
                                **({"character": char_name} if char_name else {}),
                                "detail": "planted_to_raised_without_pull",
                                "previous_state": "planted_in_ground",
                                "opening_state": "raised_blade_up",
                            })
                            prop_conflict_emitted = True
                elif prev_st == "concealed":
                    if cur_st == "held" and not has_draw:
                        verdict.refusals.append({
                            "code": "CROSS_SHOT_PROP_STATE_CONFLICT",
                            "shot_id": view.id,
                            **({"character": char_name} if char_name else {}),
                            "detail": "concealed_to_held_without_draw",
                            "previous_state": "concealed",
                            "opening_state": "held",
                        })
                        prop_conflict_emitted = True
                elif prev_st == "held":
                    cur_plants_first = bool(
                        cur_st == "planted_or_placed"
                        or _BLADE_PLANTED_RE.search(entry_text)
                        or _BLADE_PLANTED_RE.search(blocking_text)
                        or _BLADE_PLANTED_RE.search(first_action)
                    )
                    if not cur_plants_first and _BLADE_PULL_FROM_GROUND_RE.search(first_action):
                        verdict.refusals.append({
                            "code": "CROSS_SHOT_PROP_STATE_CONFLICT",
                            "shot_id": view.id,
                            **({"character": char_name} if char_name else {}),
                            "detail": "pull_from_ground_when_not_planted",
                            "previous_state": "raised_blade_up",
                            "opening_state": "pull_from_ground",
                        })
                        prop_conflict_emitted = True

        # 2. Cross-shot per-character body posture continuity (mounted/seated/standing/kneeling/lying).
        cur_open_postures = _character_posture_states(cur, phase="open")
        for char_name, cur_state in cur_open_postures.items():
            prev_state = last_postures.get(char_name)
            if prev_state and prev_state != cur_state:
                if not _has_posture_transition(
                    prev, cur, prev_state, cur_state, char_name=char_name, token_map=token_map
                ):
                    verdict.refusals.append({
                        "code": "CROSS_SHOT_MOUNT_CONFLICT",
                        "shot_id": view.id,
                        "character": char_name,
                        "detail": f"{prev_state}_to_{cur_state}_without_transition",
                        "previous_state": prev_state,
                        "opening_state": cur_state,
                    })

        cur_close_postures = _character_posture_states(cur, phase="close")
        # If a multi-character shot staged an explicit posture transition in its timeline/exit_state,
        # carry the transitioned target posture forward for the next shot even if placement posture
        # only recorded the 0.0s opening pose.
        for char_name, open_st in cur_open_postures.items():
            if cur_close_postures.get(char_name) == open_st:
                for target_st in ("standing", "seated", "kneeling", "lying", "mounted"):
                    if target_st != open_st and _has_posture_transition(
                        cur, {}, open_st, target_st, char_name=char_name, token_map=token_map
                    ):
                        cur_close_postures[char_name] = target_st
                        break
        last_postures.update(cur_close_postures)
        if cur_loc:
            last_loc = cur_loc


# --- What a refusal says ---------------------------------------------------------

#: One plain sentence per refusal, for the person who sees a blocked scene.
REFUSAL_LABELS = {
    "BOARD_WITHOUT_SHOTS": "镜头板里没有任何镜头",
    "DUPLICATE_SHOT_ID": "镜头板里有两个镜头用了同一个编号",
    "SHOT_WITHOUT_BEAT": "有镜头没有说明拍的是哪个动作拍",
    "UNKNOWN_BEAT": "镜头引用了这一场里不存在的动作拍",
    "CUT_WITHOUT_BEAT": "镜内切没有说明切到哪个动作拍",
    "BEAT_NOT_COVERED": "有戏剧动作拍没有被任何镜头拍到",
    "BEAT_COVERED_TWICE": "同一个动作拍被两个镜头重复拍到",
    "BEAT_OUT_OF_ORDER": "镜头顺序和这一场戏的顺序不一致",
    "DIALOGUE_NOT_IN_SCENE": "镜头里有台词不是这一场戏写出来的",
    "DIALOGUE_DROPPED": "这一场戏的台词被漏掉了",
    "DIALOGUE_OUT_OF_ORDER": "台词顺序和这一场戏不一致",
    "DIALOGUE_SPEAKER_CHANGED": "台词的说话人被换了",
    "DIALOGUE_OUTSIDE_SUB_SHOT": "有台词落在了不属于它的画面之外",
    "DIALOGUE_OVERLAP": "两句台词在时间上重叠",
    "DIALOGUE_TOO_FAST_TO_SPEAK": "台词分到的时间按正常语速说不完",
    "DIALOGUE_TAIL_TOO_SHORT": "最后一句台词紧贴镜头结尾，容易话未说完就被硬切",
    "PLACEMENT_NOT_IN_CAST": "镜头里站了这场戏里没有的人",
    "PROSE_CHARACTER_NOT_IN_CAST": "画面正文描写了不在本镜出场人物列表中的角色",
    "SINGLE_CAST_MULTI_PERSON_PROSE": "单人镜头的画面正文描写了多名角色同框，会导致角色乱入",
    "SHOT_LOCATION_CONFLICT": "镜头拍的不是已登记的场景地点",
    "INTERNAL_CUT_COUNT": "一个渲染段里有不止一次镜内切",
    "INTERNAL_CUT_WINDOW": "镜内切离镜头开头或结尾太近，两边都看不清",
    "CAMERA_MOVE_WITHOUT_MOTIVE": "运镜没有说明理由",
    "CAMERA_PROSE_MISMATCH": "运镜的文字描述和声明的机位运动对不上",
    "CAMERA_MOVE_IN_CUT_SEGMENT": "带镜内切的镜头里用了过大的运镜",
    "SPEAKER_NOT_PRIMARY_FOCUS": "单方说话的镜头里沉默角色占了更近前景，或摄影机主焦点没对准说话人，容易导致口型串脸",
    "MISSING_REVERSE_ANGLE_COVERAGE": "多人对峙或交替对话的场景全程停在单一机位视角，或主要对手全程没有焦点反打镜头",
    "STAGING_BACK_TO_OPPONENT": "双人正面交锋或对峙镜头把前景角色摆成背对中后景对手看镜头，违背面对面空间关系",
    "AXIS_ORDER_FLIPPED": "人物的左右站位跨过了 180° 轴线",
    "AXIS_FACING_REVERSED": "人物的视线背离了对话对象，轴线错位",
    "AXIS_CHANGED_WITHOUT_BREAK": "人物站位在没有转场理由的地方变了",
    "CONTINUATION_OPENING_CONFLICT": "接拍镜头的起手姿态与上一镜末帧或首个动作自相矛盾，会导致动作重置重复",
    "CROSS_SHOT_PROP_STATE_CONFLICT": "相邻镜头间的武器/道具物理朝向或插地状态发生矛盾跳变",
    "CROSS_SHOT_MOUNT_CONFLICT": "同一角色在相邻镜头间无过渡地发生骑乘或站/坐/跪/躺姿态突变",
    "EXCLUDED_REFERENCE_USED": "镜头把风格图或末帧图当成了参考图",
    "ESTABLISHING_ANCHOR_UNKNOWN": "指定的定场锚点镜头编号不在本场分镜中",
    "ESTABLISHING_ANCHOR_TOO_TIGHT": "定场空间锚点不能是局部大特写或空镜细节，请改为本场前 1–2 镜的中全景或全景",
}


def refusal_label(code: str | None) -> str | None:
    """The refusal's one sentence for a person, or ``None`` for a code this engine does not refuse."""
    return REFUSAL_LABELS.get(code or "")


def refusal_codes() -> tuple[str, ...]:
    """Every code this engine refuses by, for the one place that records refusal reasons."""
    return tuple(REFUSAL_LABELS)


#: The same refusals as one instruction each, for the director's next answer.
#: The braces are filled from the verdict's own details.
_REPAIRS = {
    "BOARD_WITHOUT_SHOTS": "The previous answer had no shots. Direct the whole scene as at least one shot.",
    "DUPLICATE_SHOT_ID": "The previous answer used one shot id twice ({where}). Give every shot its own id.",
    "SHOT_WITHOUT_BEAT": "The previous answer has a shot with no beat_ids ({where}). Every shot names the scene "
                         "beats it opens on.",
    "CUT_WITHOUT_BEAT": "The previous answer has an internal cut with no beat_ids ({where}). A cut always moves to "
                        "a later beat and names it.",
    "UNKNOWN_BEAT": "The previous answer named beats the scene does not have ({beat_ids}). Beat i of the scene's "
                    "beats is B i: copy the ids from inputs, invent none.",
    "BEAT_NOT_COVERED": "The previous answer left scene beats without any shot ({beat_ids}). Every beat appears "
                        "exactly once, in order, as a shot's opening beat_ids or inside a cut.",
    "BEAT_COVERED_TWICE": "The previous answer shot these beats more than once ({beat_ids}). Each beat belongs to "
                          "exactly one shot.",
    "BEAT_OUT_OF_ORDER": "The previous answer shot the beats out of the scene's order (got {beat_ids}; the scene "
                         "has {expected}). Shoot the beats in the order the scene lists them.",
    "DIALOGUE_NOT_IN_SCENE": "The previous answer has a spoken line the scene does not say ({where}). Copy every "
                             "line character-for-character from the scene's own spoken_lines with its speaker, and "
                             "write no line the scene does not contain.",
    "DIALOGUE_DROPPED": "The previous answer left out spoken lines ({where}): {missing_lines}. Every line of a "
                        "shot's beats is in that shot's dialogue, changed in no way.",
    "DIALOGUE_OUT_OF_ORDER": "The previous answer speaks the lines out of the scene's order ({where}). Keep each "
                             "line in the shot that performs its beat and in the scene's order.",
    "DIALOGUE_SPEAKER_CHANGED": "The previous answer gave a line to another speaker ({where}). Each line is said "
                                "by the speaker the scene names.",
    "DIALOGUE_OUTSIDE_SUB_SHOT": "The previous answer placed a line outside the picture that performs its beat "
                                 "({where}). A line's start_s and end_s, counted from the start of this shot, lie "
                                 "inside the sub-shot that covers its beat.",
    "DIALOGUE_OVERLAP": "The previous answer let two lines overlap in time ({where}). Two lines of one shot never "
                        "overlap.",
    "DIALOGUE_TOO_FAST_TO_SPEAK": "The previous answer gave a line too little time ({where}). A line of "
                                  "{characters} characters needs at least {needs_seconds} seconds: give it that "
                                  "long plus a little air, and lengthen the shot if it must.",
    "DIALOGUE_TAIL_TOO_SHORT": "The previous answer ended spoken dialogue too close to the shot cut ({where}: "
                               "end_s={end_s}, duration_s={duration_s}). Leave at least {min_tail_seconds} s of "
                               "post-speech breathing tail before the shot ends so the speaker is never cut off "
                               "mid-sentence (lengthen duration_s or start the line earlier).",
    "PLACEMENT_NOT_IN_CAST": "The previous answer placed someone the shot's beats do not show ({where}): "
                             "{character}. blocking places only the people its beats name.",
    "PROSE_CHARACTER_NOT_IN_CAST": "The previous answer referenced an off-cast character token in visual prose "
                                   "({where}): {token} ({character}). Only depict characters placed in "
                                   "blocking.placements (and listed in that shot's beats[].characters); if this shot "
                                   "frames only one character, describe off-screen gaze as 'looks off-frame across the "
                                   "counter' instead of naming the unseen character.",
    "SINGLE_CAST_MULTI_PERSON_PROSE": "The previous answer staged multiple people inside a single-character shot "
                                      "({where}, cue={cue}). A shot with only one cast member must depict ONLY "
                                      "that one character; omit any second person or include the beat that shows both.",
    "SHOT_LOCATION_CONFLICT": "The previous answer staged a shot at an unregistered location ({where}): "
                              "{location}. Keep each shot at the scene's own location, or another exact name "
                              "from production_context.registered_locations when stepping across spaces.",
    "INTERNAL_CUT_COUNT": "The previous answer put more than one internal cut in a shot ({where}). A render "
                          "segment carries at most one cut.",
    "INTERNAL_CUT_WINDOW": "The previous answer cut too close to the start or the end of a shot ({where}): "
                           "{sub_shot_seconds} s on one side of the cut. Leave at least {min_sub_shot_seconds} s "
                           "on each side.",
    "CAMERA_MOVE_WITHOUT_MOTIVE": "The previous answer moved the camera without saying why ({where}). "
                                  "camera.motive states the reason in one clause, or camera.move stays static.",
    "CAMERA_PROSE_MISMATCH": "The previous answer's camera.movement does not match its camera.move ({where}): "
                             "move is {move}. Name that move in the prose, or write 'The camera holds still.' "
                             "for static.",
    "CAMERA_MOVE_IN_CUT_SEGMENT": "The previous answer used a {move} in a shot that has an internal cut "
                                  "({where}). Such a shot keeps the camera static or small.",
    "SPEAKER_NOT_PRIMARY_FOCUS": "The previous answer failed speaker visual focus ({where}: speaker={speaker}, "
                                 "focus={focus_subject}). In a shot where only one character speaks, NEVER place "
                                 "a silent listener in a closer depth plane (fg) than the speaker (mg/bg), and set "
                                 "camera.focus_subject to {speaker} (or cut to single_focus/reverse_focus framing "
                                 "only {speaker}).",
    "MISSING_REVERSE_ANGLE_COVERAGE": "The previous answer stayed locked on a single camera angle or left a speaking "
                                      "opponent without any focal shot ({where}: angles={angles}, "
                                      "missing_focus={missing_focus}). In a 4+ shot scene with 2+ confronting or "
                                      "speaking characters, alternate camera.scene_angle across shots (use reverse/"
                                      "left/right, never 100% front) and give every speaking character at least one "
                                      "single_focus or reverse_focus shot.",
    "STAGING_BACK_TO_OPPONENT": "The previous answer staged a false depth confrontation with a foreground performer "
                                "facing the camera/three-quarter while their opponent is behind them in "
                                "midground/background ({where}: fg={fg_chars}, back={bg_chars}). Unless using "
                                "ots_focus with the foreground performer back_to_camera, place confronting "
                                "opponents on the same depth plane face-to-face (camera_setup=flank_axis_two_shot) "
                                "or use camera_setup=dynamic_orbit.",
    "AXIS_ORDER_FLIPPED": "The previous answer swapped the sides of two performers ({where}): {left} stands left "
                          "of {right} in this scene. Keep the same left-right order in every shot of the "
                          "arrangement.",
    "AXIS_FACING_REVERSED": "The previous answer turned a performer away from the person they face ({where}): "
                            "{character} faces {faces} but {toward} is on their other side. The performer on "
                            "the left faces right, the one on the right faces left.",
    "AXIS_CHANGED_WITHOUT_BREAK": "The previous answer changed blocking.axis at a boundary that cannot carry "
                                  "people to new places ({where}). Keep the label, or change it only at a "
                                  "time_or_space_jump, establishing_reset or match_on_action cut.",
    "CONTINUATION_OPENING_CONFLICT": "The previous answer contradicted the preceding final frame at shot entry "
                                     "({where}: previous={previous_state}, opening={opening_state}). For a "
                                     "continuous_action/emotional_hold shot, entry_state and opening blocking "
                                     "must start directly from the previous shot's closing posture and held "
                                     "props without anticipating timeline[0]'s transition or resetting it.",
    "CROSS_SHOT_PROP_STATE_CONFLICT": "The previous answer broke cross-shot weapon/prop physical continuity "
                                      "({where}: previous={previous_state}, opening={opening_state}). Keep "
                                      "blocking.placements[].prop_state causal across shots: if a prop or blade "
                                      "was planted_or_placed at the end of the previous shot, the next shot must "
                                      "open with prop_state=planted_or_placed until visibly pulled out or picked up "
                                      "(never jump directly to held, and never pull an already-raised blade out of "
                                      "the ground).",
    "CROSS_SHOT_MOUNT_CONFLICT": "The previous answer teleported {character} between physical body postures "
                                 "({where}: previous={previous_state}, opening={opening_state}). Keep body posture "
                                 "(mounted, seated, standing, kneeling, lying) and shared physical support consistent "
                                 "across consecutive shots (including hard cuts) unless an explicit transition action "
                                 "(such as stands up, rises, sits down, takes a seat, mounts, dismounts, kneels, "
                                 "or lies down) is staged in the closing beat of the previous shot or opening of "
                                 "this shot.",
    "EXCLUDED_REFERENCE_USED": "The previous answer listed a style or last-frame image in asset_ids. Those are "
                               "never shot references: list only character, place and prop masters.",
    "ESTABLISHING_ANCHOR_UNKNOWN": (
        "The previous answer set establishing_anchor_shot_id to an unknown shot id ({where}). "
        "Pick an existing medium or wide shot from the first 1-2 shots of this scene."
    ),
    "ESTABLISHING_ANCHOR_TOO_TIGHT": "The previous answer picked an extreme close-up or detail insert as "
                                     "establishing_anchor_shot_id ({where}). Pick a medium or wide shot from "
                                     "the first 1-2 shots that clearly shows the fixed landmarks and staging.",
}


class _Detail(dict):
    """A detail the verdict did not record reads as a question mark, never as a crash."""

    def __missing__(self, key: str) -> str:
        return "?"


def repair_note(code: str, refusals: list[dict[str, Any]]) -> str | None:
    """The one instruction a retry may add, in the verdict's own words.

    A refusal without a named reason repeats itself.  The note says what the
    engine refused and where — which shot, which line, who stands where — and
    carries no answer text beyond the line the engine itself names.
    """
    template = _REPAIRS.get(code)
    if template is None:
        return None
    details = [item for item in refusals if item.get("code") == code]
    first = details[0] if details else {}

    def where(item: dict[str, Any]) -> str:
        if not item.get("shot_id"):
            return "the board"
        return (f"shot {item['shot_id']}, line {item['line'] + 1}" if isinstance(item.get("line"), int)
                else f"shot {item['shot_id']}")

    values = _Detail(first)
    values.update(
        where="; ".join(where(item) for item in details[:5]) or "the board",
        sub_shot_seconds=first.get("sub_shot_seconds", "?"),
        min_sub_shot_seconds=first.get("min_sub_shot_seconds", MIN_SUB_SHOT_SECONDS),
        characters=first.get("characters", "?"), needs_seconds=first.get("needs_seconds", "?"))
    return " " + template.format_map(values)


def repair_notes_for_refusals(refusals: list[dict[str, Any]]) -> str | None:
    """Combine targeted repair instructions for every distinct refusal code in one verdict."""
    codes = list(dict.fromkeys(
        str(item.get("code") or "").strip()
        for item in refusals
        if isinstance(item, dict) and str(item.get("code") or "").strip()
    ))
    notes = [note for code in codes if (note := repair_note(code, refusals))]
    return "".join(notes) if notes else None
