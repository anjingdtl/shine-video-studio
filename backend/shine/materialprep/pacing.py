"""Film profiles: the one place that says what kind of film this is.

The switch the workbench shows next to the outline is a *film profile*, not a
rhythm dial: a drama, an art-house piece, a documentary and a commercial do not
merely cut faster or slower, they are written, gated and directed differently.
The profile is chosen once, travels as ``StoryOutline.payload_json["pacing"]``
(the only ledger fact, unchanged wire key) and is read by every stage that has
to judge or brief a scene.

One fact, one verdict, one executor:

* **one fact** - the confirmed outline's ``pacing``; nothing downstream keeps a
  second copy, and nothing downstream invents a profile of its own;
* **one verdict** - the numbers a profile carries are the numbers the literary
  gate, the scene director and the acting director read, so an upstream choice
  can never be contradicted by a hard-coded downstream threshold;
* **one executor** - :func:`resolve_film_profile` is the only way a profile is
  obtained, including the historical ``compact`` / ``balanced`` / ``relaxed``
  values that older projects still carry.

The prompt compiler is deliberately not touched: it compiles physics and
references the same way for every profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Pacing = Literal["narrative_drama", "art_house", "documentary", "commercial"]

PACING_DEFAULT: Pacing = "narrative_drama"

#: The profile id every default and every unknown value resolves to.
FILM_PROFILE_DEFAULT_ID = PACING_DEFAULT

#: Historical wire values.  An older project still carries them; they keep
#: opening, recomputing and exporting without an error, mapped onto the profile
#: that means the same thing to a viewer.
LEGACY_PACING_ALIASES: dict[str, Pacing] = {
    "compact": "narrative_drama",
    "balanced": "narrative_drama",
    "relaxed": "art_house",
}


@dataclass(frozen=True)
class FilmProfileSpec:
    """One film type: what it is called, how it is written, how it is gated."""

    id: str
    label: str
    summary: str
    #: Appended to the outline merge prompt (English duty text; the narrative
    #: itself stays in the script's language).
    outline_instruction: str
    #: Narration policy a stage falls back to when the frozen style says nothing.
    default_narration_level: str
    #: The share of spoken characters a ``low`` narration scene may spend on the
    #: narrator before the literary gate refuses it.
    max_low_narration_ratio: float
    #: Dialogue share a stage falls back to when the frozen style says nothing.
    default_dialogue_ratio: int
    #: The shortest average dialogue line the gate accepts; ``0`` allows a scene
    #: carried by narration or pictures alone.
    min_avg_dialogue_chars: float
    #: Natural spoken characters per second for an untagged beat.
    speech_chars_per_second: float
    #: The longest one line may last inside a shot that also shows the action.
    max_line_seconds: float
    #: The action a beat shows around its speech.
    beat_action_seconds: float
    #: Whether a scene joining a previous one must state how it bridges.
    require_entry_bridge: bool
    #: Whether consecutive static short-line beats are refused as a pingpong.
    check_static_pingpong: bool
    #: Whether an unacknowledged secret marker is reported by the literary QA.
    check_secret_markers: bool
    #: What the scene director is told about rhythm and camera for this profile.
    scene_rhythm_instruction: str
    #: How far the acting director stretches the pre-speech pause.
    acting_pause_multiplier: float


FILM_PROFILES: dict[str, FilmProfileSpec] = {
    "narrative_drama": FilmProfileSpec(
        id="narrative_drama",
        label="剧情 / 类型片",
        summary="冲突与因果推进的剧情片、武侠、奇幻、科幻、悬疑；默认节奏。",
        outline_instruction=(
            "FILM PROFILE=narrative_drama (剧情/类型片): write a dramatic narrative driven by conflict and "
            "cause-effect. Advance the plot while keeping character and atmosphere beats; a moderate story-line "
            "beat count and a timeline that records both turns and notable quiet moments."
        ),
        default_narration_level="low",
        max_low_narration_ratio=0.35,
        default_dialogue_ratio=60,
        min_avg_dialogue_chars=6.0,
        speech_chars_per_second=4.2,
        max_line_seconds=6.5,
        beat_action_seconds=2.0,
        require_entry_bridge=True,
        check_static_pingpong=True,
        check_secret_markers=True,
        scene_rhythm_instruction=(
            "SHORT-DRAMA CONTRAST: let tension decide a shot's length instead of a row of "
            "even-length stationary shots — punchy exchanges and physical inserts short, "
            "emotional turns and aftermath longer — and inside a longer shot use internal_cuts "
            "for 2–3s high-energy insert beats (hooves shattering loess, a shield wall locking, "
            "a blade breaking earth). "
        ),
        acting_pause_multiplier=1.0,
    ),
    "art_house": FilmProfileSpec(
        id="art_house",
        label="文艺 / 抒情片",
        summary="长镜头、慢推拉、静默呼吸与情绪留白，适合文艺慢片。",
        outline_instruction=(
            "FILM PROFILE=art_house (文艺/抒情片): write a slow, lyrical narrative. Linger on atmosphere, "
            "character interiority and small gestures; expand the story line with breathing beats and a finer "
            "timeline that records quiet moments, suited to long takes and slow cutting."
        ),
        default_narration_level="low",
        max_low_narration_ratio=0.45,
        default_dialogue_ratio=30,
        min_avg_dialogue_chars=3.0,
        speech_chars_per_second=3.4,
        max_line_seconds=8.0,
        beat_action_seconds=3.2,
        require_entry_bridge=True,
        check_static_pingpong=False,
        check_secret_markers=False,
        scene_rhythm_instruction=(
            "ART-HOUSE RHYTHM: let duration and stillness carry the scene instead of a row of even-length "
            "shots — favour long takes, slow push-ins and pull-backs, held silent beats and empty frames that "
            "breathe; cut only where a feeling turns, never to keep a plot moving, and leave real silence "
            "between lines. "
        ),
        acting_pause_multiplier=1.5,
    ),
    "documentary": FilmProfileSpec(
        id="documentary",
        label="纪录 / 纪实片",
        summary="旁白主导，访谈机位与纪实 B-roll 空镜结构。",
        outline_instruction=(
            "FILM PROFILE=documentary (纪录/纪实片): write a fact-led narrative. Keep one factual through-line, "
            "mark where an interview or an observational scene carries a viewpoint, and order the story line by "
            "what is known, when it became known and what shows it; keep the timeline explicit and chronological."
        ),
        default_narration_level="high",
        max_low_narration_ratio=0.90,
        default_dialogue_ratio=20,
        min_avg_dialogue_chars=0.0,
        speech_chars_per_second=4.0,
        max_line_seconds=9.0,
        beat_action_seconds=2.5,
        require_entry_bridge=False,
        check_static_pingpong=False,
        check_secret_markers=False,
        scene_rhythm_instruction=(
            "DOCUMENTARY RHYTHM: build the scene from interview framing and observational B-roll — sit with a "
            "speaking subject in a stable medium or close frame, cut away to documentary B-roll and empty "
            "establishing shots that carry the narration, and keep the camera lightly handheld under natural "
            "light instead of staging a dramatic arc. "
        ),
        acting_pause_multiplier=0.9,
    ),
    "commercial": FilmProfileSpec(
        id="commercial",
        label="广告 / 宣传片",
        summary="3–5 秒钩子、微距质感、产品英雄光与快节奏剪辑。",
        outline_instruction=(
            "FILM PROFILE=commercial (广告/宣传片): write a selling narrative. Open with a 3–5 second hook, "
            "state the core selling points in order of importance and close on the product or brand image; keep "
            "the story line to the fewest beats that still carry every locked fact."
        ),
        default_narration_level="high",
        max_low_narration_ratio=0.85,
        default_dialogue_ratio=20,
        min_avg_dialogue_chars=0.0,
        speech_chars_per_second=5.0,
        max_line_seconds=5.0,
        beat_action_seconds=1.2,
        require_entry_bridge=False,
        check_static_pingpong=False,
        check_secret_markers=False,
        scene_rhythm_instruction=(
            "COMMERCIAL RHYTHM: open on a 3–5 second hook and then cut on the beat — macro texture inserts, "
            "product hero light and clean graphic compositions, one selling point per shot, with the closing "
            "shot holding the product or brand image. "
        ),
        acting_pause_multiplier=0.6,
    ),
}

#: The ids the workbench offers, in the order the selector shows them.
FILM_PROFILE_IDS: tuple[str, ...] = tuple(FILM_PROFILES)

#: Everything the request boundary still accepts: the four profiles plus the
#: historical values, which are mapped instead of refused.
PACING_WIRE_VALUES: tuple[str, ...] = (*FILM_PROFILE_IDS, *LEGACY_PACING_ALIASES)


def resolve_film_profile(value: str | FilmProfileSpec | None) -> FilmProfileSpec:
    """The one way a stage obtains its profile.

    An unknown or missing value is the default profile, so a project written
    before this switch existed keeps working without a migration.
    """
    if isinstance(value, FilmProfileSpec):
        return value
    if isinstance(value, str):
        key = value.strip()
        if key in FILM_PROFILES:
            return FILM_PROFILES[key]
        alias = LEGACY_PACING_ALIASES.get(key)
        if alias is not None:
            return FILM_PROFILES[alias]
    return FILM_PROFILES[FILM_PROFILE_DEFAULT_ID]


# --- Compatibility exports --------------------------------------------------------
#
# The historical three-value API stays available and now resolves through the
# single profile table, so every existing caller keeps working.

#: Ordered for the UI selector: ``label`` is what the person reads.
PACING_PROFILES: dict[str, dict[str, str]] = {
    spec.id: {"label": spec.label, "summary": spec.summary, "instruction": spec.outline_instruction}
    for spec in FILM_PROFILES.values()
}


def normalize_pacing(value: str | None) -> Pacing:
    """The canonical profile id for anything a caller or a ledger may hold."""
    return resolve_film_profile(value).id  # type: ignore[return-value]


def pacing_label(value: str | None) -> str:
    return resolve_film_profile(value).label


def pacing_instruction(value: str | None) -> str:
    return resolve_film_profile(value).outline_instruction
