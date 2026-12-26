from __future__ import annotations

import logging
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from shine.comfy.graph_compiler import MAX_MOTION_LORAS, MotionLoraSpec


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProject(APIModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    language: str = Field(default="Chinese", min_length=2, max_length=32)


class ProjectSettings(APIModel):
    language: str | None = Field(default=None, min_length=2, max_length=32)
    allow_remote_review: bool | None = None
    auto_repair_enabled: bool | None = None
    quality_policy: dict[str, Any] | None = None


class QualityPolicyUpdate(APIModel):
    """Per-project quality gate configuration.

    The policy may relax non-critical thresholds per shot priority, but hard
    rules (identity, master asset, key dialogue) are never relaxed.

    Local small-model image/style/audio reviews are always advisory. Their
    availability or findings never stop H3 production or delivery. The legacy
    ``advisory_model_reviews`` field remains accepted for old project records.
    """

    require_semantic_review: bool = True
    require_audio_review: bool = True
    require_style_review: bool = True
    min_confidence: float = Field(default=0.7, ge=0, le=1)
    accept_mock_review: bool = False
    allow_unverified_technical: bool = False
    advisory_model_reviews: bool = True
    priority_thresholds: dict[str, float] = Field(default_factory=dict)
    hard_rules: list[str] = Field(default_factory=list, max_length=64)


class AssetMetadataUpdate(APIModel):
    role: str | None = Field(default=None, max_length=32)
    entity_id: str | None = Field(default=None, max_length=80)
    tags: list[str] | None = Field(default=None, max_length=40)


class FilmType(StrEnum):
    LIVE_ACTION = "live_action"
    ANIMATION = "animation"


#: The seven artistic dimensions the semantic reviewer assesses.  ``film_type``
#: is a deterministic prompt contract, not a VLM judgement, so it deliberately
#: stays outside this list while remaining part of the frozen Style Bible.
STYLE_BIBLE_FIELDS = (
    "photography_language",
    "shot_blocking",
    "color_palette",
    "lighting_tone",
    "lens_texture",
    "editing_rhythm",
    "sound_performance",
)

#: The per-shot ceiling a NEW storyboard book starts from.  It is only the first
#: value of the person's own ``StyleBible.max_shot_seconds`` setting, which stays
#: the one fact the crew prompt, the editorial grouping and the landed-plan
#: verdict all read; nothing else caps a shot.  A style frozen without the
#: setting keeps H3's own 15-second ceiling exactly as before.
DEFAULT_MAX_SHOT_SECONDS = 10.0

#: The longest timeline one take is generated on: the 15 seconds a shot may plan, plus its
#: technical head (at most 3 seconds of pre-roll and the previous take's held tail).
H3_MODEL_TIMELINE_MAX_S = 20.0


class StyleBible(APIModel):
    # Omit unset settings to keep the canonical hash of older snapshots.
    model_config = ConfigDict(extra="forbid")

    photography_language: str = Field(min_length=1, max_length=2000)
    shot_blocking: str = Field(min_length=1, max_length=2000)
    color_palette: str = Field(min_length=1, max_length=2000)
    lighting_tone: str = Field(min_length=1, max_length=2000)
    lens_texture: str = Field(min_length=1, max_length=2000)
    editing_rhythm: str = Field(min_length=1, max_length=2000)
    sound_performance: str = Field(min_length=1, max_length=2000)
    film_type: FilmType | None = Field(
        default=None,
        description="Live-action or animation. The server writes the fixed English H3 clause; this is not free text.",
    )
    dialogue_ratio_percent: int | None = Field(
        default=None, strict=True, ge=0, le=100,
        description="Target percentage of storyboard beats with dialogue. A positive value allows script adaptation.",
    )
    narration_level: Literal["none", "low", "high"] | None = Field(
        default=None,
        description="How much off-screen narration the storyboard may use. Guidance for the crew, "
                    "not a render gate; the narrator speaks without a picture reference.",
    )
    max_shot_seconds: float | None = Field(
        default=None, ge=4, le=15,
        description="Upper bound on one render shot's duration. The crew and the editorial "
                    "segmentation both read this same cap; H3's hard floor stays 4 seconds, so "
                    "the configurable window is 4-15. Unset means H3's full 15-second ceiling.",
    )

    @model_serializer(mode="wrap")
    def _omit_unset_settings(self, handler):
        # Pydantic does not apply ``exclude_none`` from model_config to
        # model_dump in this version, and nested ShotSpec serialization must
        # keep the pre-film-type hash shape too.  A wrap serializer covers both.
        data = handler(self)
        if isinstance(data, dict):
            return {key: value for key, value in data.items() if value is not None}
        return data


class StyleFreezeRequest(APIModel):
    grant_id: str | None = None
    snapshot: str | None = None
    approval_note: str = Field(default="", max_length=1000)
    # Required for authenticated approvals; optional for the legacy, unprotected API.
    expected_style: StyleBible | None = None


VolumeLevel = Literal["whispered", "hushed", "soft", "conversational", "raised", "shouting"]
SpeechPace = Literal["halting", "slow", "measured", "brisk", "rushed"]
VoiceQuality = Literal["breathy", "hoarse", "trembling", "crisp", "strained", "warm", "flat"]
PitchContour = Literal["low_flat", "steady", "rising", "falling", "cracking"]


class VocalDelivery(APIModel):
    """Four-dimensional controlled acoustic delivery cues compiled before ``<d>`` dialogue."""

    volume: VolumeLevel | None = None
    pace: SpeechPace | None = None
    voice_quality: VoiceQuality | None = None
    pitch: PitchContour | None = None

    def is_empty(self) -> bool:
        return not any((self.volume, self.pace, self.voice_quality, self.pitch))

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            return {key: value for key, value in data.items() if value is not None}
        return data


class DialogueLine(APIModel):
    speaker_id: str = Field(
        min_length=1,
        max_length=80,
        description="Human-readable character name/entity ID, not a UUID for an asset file.",
    )
    text: str = Field(min_length=1, max_length=1000)
    start_s: float = Field(
        ge=0,
        description=(
            "Seconds from the start of the containing beat or shot. "
            "Reset to zero for each beat; never use cumulative episode time."
        ),
    )
    end_s: float = Field(
        gt=0,
        description="Seconds from the start of the containing beat or shot; must fit inside the planned shot duration.",
    )
    delivery: VocalDelivery | None = None
    cut_text_offsets: list[int] | None = Field(
        default=None,
        description="Only explicit source boundaries: Unicode indices in sanitized text, in story-cut order. "
                    "Omit if unspecified; never estimate from timing.",
    )
    truncated_at_video_end: bool | None = Field(
        default=None,
        description="Only explicit speech interrupted by the video ending, not punctuation or a pause.",
    )

    @field_validator("cut_text_offsets", mode="before")
    @classmethod
    def _explicit_offsets(cls, value):
        # Optional direction is not a production requirement. Avoid Pydantic's
        # coercion of 1.0, '1' or True into an invented Unicode boundary.
        if value is None or (isinstance(value, list) and all(type(n) is int for n in value)):
            return value
        logging.getLogger(__name__).warning("Ignored malformed dialogue cut offsets; preserving the whole line")
        return None

    @field_validator("truncated_at_video_end", mode="before")
    @classmethod
    def _explicit_truncation(cls, value):
        if value is None or isinstance(value, bool):
            return value
        logging.getLogger(__name__).warning("Ignored non-boolean truncation; preserving the whole line")
        return None

    @model_serializer(mode="wrap")
    def _omit_empty_delivery(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if self.delivery is None or self.delivery.is_empty() or not data.get("delivery"):
                data.pop("delivery", None)
            if not self.cut_text_offsets:
                data.pop("cut_text_offsets", None)
            if not self.truncated_at_video_end:
                data.pop("truncated_at_video_end", None)
        return data

    @model_validator(mode="after")
    def ordered_times(self) -> DialogueLine:
        if self.end_s <= self.start_s:
            raise ValueError("dialogue end_s must be after start_s")
        return self


class ContinuityMode(StrEnum):
    CUT = "cut"
    SAME_SCENE_CUT = "same_scene_cut"
    LAST_FRAME = "last_frame"
    HARD_FRAME_ANCHOR = "hard_frame_anchor"
    VIDEO_REFERENCE = "video_reference"
    AUDIO_REFERENCE = "audio_reference"


class ContinuitySettings(APIModel):
    mode: ContinuityMode = Field(
        default=ContinuityMode.CUT,
        description="Relation to the preceding shot. CUT starts an independent shot, not an internal edit. "
                    "same_scene_cut carries establishing spatial memory without locking frame 0. "
                    "last_frame is SOFT_REFERENCE_CONTINUITY, never a guaranteed first-frame anchor",
    )
    previous_shot_id: str | None = None
    previous_job_id: str | None = None
    next_shot_id: str | None = None
    next_job_id: str | None = None
    anchor_shot_id: str | None = None
    anchor_job_id: str | None = None
    carry_prev_tail: bool = False
    blocking_anchor: str = Field(default="", max_length=240)
    boundary_kind: Literal["continuous", "internal_cut", "independent"] | None = None
    pre_roll_s: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    #: Frames of the previous shot's real tail this shot opens with (latent hold): kept as the
    #: latents it was sampled with, rendered as context and cut at delivery like a pre-roll.
    #: Only a frozen request names them; a shot's own plan never does.
    held_tail_frames: int | None = Field(default=None, ge=0, le=64)
    reference_start_s: float | None = Field(default=None, ge=0)
    reference_end_s: float | None = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=500)

    @field_validator("mode", mode="before")
    @classmethod
    def normalize_continuity_requirement(cls, value):
        if not isinstance(value, str):
            return value
        return {
            "SAME_SCENE_CUT_CONTINUITY": "same_scene_cut",
            "SOFT_REFERENCE_CONTINUITY": "last_frame",
            "HARD_FRAME_ANCHOR_CONTINUITY": "hard_frame_anchor",
            "VIDEO_REFERENCE_CONTINUITY": "video_reference",
        }.get(value, value)

    @model_serializer(mode="wrap")
    def _omit_default_same_scene_fields(self, handler):
        # Preserve byte-identical historical ShotSpec hashes when new fields stay at defaults.
        data = handler(self)
        if isinstance(data, dict):
            if self.next_shot_id is None:
                data.pop("next_shot_id", None)
            if self.next_job_id is None:
                data.pop("next_job_id", None)
            if self.anchor_shot_id is None:
                data.pop("anchor_shot_id", None)
            if self.anchor_job_id is None:
                data.pop("anchor_job_id", None)
            if not self.carry_prev_tail:
                data.pop("carry_prev_tail", None)
            if not (self.blocking_anchor or "").strip():
                data.pop("blocking_anchor", None)
            if self.boundary_kind is None:
                data.pop("boundary_kind", None)
            if self.pre_roll_s is None:
                data.pop("pre_roll_s", None)
            if self.held_tail_frames is None:
                data.pop("held_tail_frames", None)
        return data

    @model_validator(mode="after")
    def ordered_reference(self) -> ContinuitySettings:
        if self.reference_start_s is not None and self.reference_end_s is not None:
            if self.reference_end_s <= self.reference_start_s:
                raise ValueError("continuity reference end_s must be after start_s")
        if self.pre_roll_s is not None and self.pre_roll_s > 0:
            if self.mode != ContinuityMode.LAST_FRAME:
                raise ValueError("continuity pre_roll_s requires last_frame mode")
            # An unbroken continuation has a pre-roll only when it opens on a held tail.
            if self.boundary_kind not in (None, "internal_cut") and not (
                self.boundary_kind == "continuous" and self.held_tail_frames
            ):
                raise ValueError("continuity pre_roll_s is only valid for internal_cut boundaries")
        return self


class RequestedAsset(APIModel):
    """A material the person explicitly asked this shot to use.

    It is not an approved asset yet, which is why it cannot live in
    ``required_asset_ids``: that field promises a real, locked master.  A
    requested asset is a requirement the material stage must satisfy.
    """

    family: Literal["character", "scene", "prop"]
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=600)
    carrier: Literal["object", "paper", "screen"] | None = None


class InternalCut(APIModel):
    """One in-shot cut frozen into the execution snapshot (plan P0-C).

    ``start_s`` is measured from the render segment's start; the visual prose
    belongs to the internal shot that begins at that offset.  ``ShotIntent.cuts``
    remains the authoritative upstream; this is the frozen landing of it, never a
    second independently editable copy.  An empty list is omitted from
    serialization so old shot specs keep byte-identical hashes.
    """
    start_s: float = Field(gt=0, lt=15, allow_inf_nan=False)
    beat_id: str = Field(default="", max_length=80)
    visual_description: str = Field(min_length=1, max_length=1000)
    #: Who is in the picture after the cut: this sub-shot's own visible
    #: performers.  Three states are preserved:
    #: - ``None``: unset / historical cut (inherits opening visible cast).
    #: - ``[]``: explicitly empty picture after the cut (no characters visible).
    #: - non-empty list: only these performers are visible after the cut.
    characters: list[str] | None = Field(default=None, max_length=12)

    @model_serializer(mode="wrap")
    def _omit_empty_cast(self, handler):
        # Keep historical ShotSpec bytes and hashes byte-identical when unset (None),
        # while preserving an explicit empty picture ([]).
        data = handler(self)
        if isinstance(data, dict) and self.characters is None:
            data.pop("characters", None)
        return data


class DistanceBand(StrEnum):
    """How far apart two things stand in the story world.

    A band, never a number read back off the picture: the camera changing
    lens or angle changes what the frame shows, not this.  ``unknown`` is an
    honest answer and is never a reason to refuse a board.
    """

    UNKNOWN = "unknown"
    ADJACENT = "adjacent"
    CLOSE = "close"
    MEDIUM = "medium"
    FAR = "far"
    VERY_FAR = "very_far"


class ContactStage(StrEnum):
    """Whether two opposing bodies have reached each other, as the drama has it now."""

    UNENGAGED = "unengaged"
    CLOSING = "closing"
    ENGAGED = "engaged"
    SEPARATED = "separated"


#: Bands on opposite sides of these pairs cannot both be true of one pair of
#: bodies at one moment unless something moved or time was skipped.
_INCOMPATIBLE_BANDS = (
    (DistanceBand.ADJACENT, DistanceBand.FAR),
    (DistanceBand.ADJACENT, DistanceBand.VERY_FAR),
    (DistanceBand.CLOSE, DistanceBand.VERY_FAR),
)


def distance_bands_conflict(before: DistanceBand, after: DistanceBand) -> bool:
    """True only when two stated bands of the same pair are provably incompatible."""
    if before == after or DistanceBand.UNKNOWN in (before, after):
        return False
    return any({before, after} == set(pair) for pair in _INCOMPATIBLE_BANDS)


class FormationGap(APIModel):
    """One formation's distance to another formation or to a fixed region."""

    target: str = Field(min_length=1, max_length=40)
    band: DistanceBand = DistanceBand.UNKNOWN
    note: str = Field(default="", max_length=120)

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if self.band == DistanceBand.UNKNOWN:
                data.pop("band", None)
            if not (self.note or "").strip():
                data.pop("note", None)
        return data


class WorldRegion(APIModel):
    """A fixed area of the scene's world, named once and reused by every shot."""

    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    description: str = Field(default="", max_length=200)

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict) and not (self.description or "").strip():
            data.pop("description", None)
        return data


class WorldFormation(APIModel):
    """A body of people that is not one character: an army, a crowd, a guard line.

    A formation is never written as a character reference; it is staged by
    where it stands and how far it is from what it faces.
    """

    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    label: str = Field(default="", max_length=80)
    region_id: str = Field(default="", max_length=40)
    facing: str = Field(default="", max_length=80)
    extent: str = Field(default="", max_length=160)
    contact: ContactStage | None = None
    gaps: list[FormationGap] = Field(default_factory=list, max_length=6)

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("label", "region_id", "facing", "extent", "gaps"):
                if not data.get(optional):
                    data.pop(optional, None)
            if self.contact is None:
                data.pop("contact", None)
        return data


class WorldActor(APIModel):
    """One named performer's place and state in the world, apart from any camera.

    A derived view: the board's opening facts about the performer, reduced
    through every change the shots before this one made.  It is frozen with the
    shot so the compiler and the next shot read one state — including for a
    performer this shot keeps off-screen, who is still somewhere and still in
    some posture.  Every field beyond the name is omitted while unknown.
    """

    character: str = Field(min_length=1, max_length=80)
    #: A fixed region of the scene's world, by id.
    region_id: str = Field(default="", max_length=40)
    #: The formation the performer stands with, by id.
    formation_id: str = Field(default="", max_length=40)
    #: Where the performer stands relative to a landmark, in English.
    position: str = Field(default="", max_length=240)
    #: A ``BodyPosture`` value.
    posture: str = Field(default="", max_length=40)
    #: Whom or what the performer's body is turned to.
    facing: str = Field(default="", max_length=120)
    #: A ``PropState`` value.
    prop_state: str = Field(default="", max_length=40)

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("region_id", "formation_id", "position", "posture", "facing", "prop_state"):
                if not (data.get(optional) or "").strip():
                    data.pop(optional, None)
        return data


class ShotWorld(APIModel):
    """The scene's world as this shot finds it, frozen with the shot.

    A derived view of the board's one ``scene_stage`` at this shot's moment:
    the fixed regions, the formations and the distances between them.  The
    camera is nowhere in it.  A shot frozen before this carried none, and
    keeps its byte-identical spec and hash.
    """

    scale: str = Field(default="", max_length=300)
    landmarks: list[str] = Field(default_factory=list, max_length=6)
    regions: list[WorldRegion] = Field(default_factory=list, max_length=8)
    formations: list[WorldFormation] = Field(default_factory=list, max_length=6)
    actors: list[WorldActor] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def _unique_ids(self) -> ShotWorld:
        region_ids = [region.id for region in self.regions]
        formation_ids = [formation.id for formation in self.formations]
        if len(set(region_ids)) != len(region_ids) or len(set(formation_ids)) != len(formation_ids):
            raise ValueError("world region and formation ids must be unique")
        return self


class FrameZone(StrEnum):
    """Where a performer stands in the frame: horizontal side by depth plane."""

    LEFT_FG = "left_fg"
    CENTER_FG = "center_fg"
    RIGHT_FG = "right_fg"
    LEFT_MG = "left_mg"
    CENTER_MG = "center_mg"
    RIGHT_MG = "right_mg"
    LEFT_BG = "left_bg"
    CENTER_BG = "center_bg"
    RIGHT_BG = "right_bg"


class Facing(StrEnum):
    """Which way a performer faces, in screen terms (the 180-degree axis)."""

    FACING_CAMERA = "facing_camera"
    FACING_LEFT = "facing_left"
    FACING_RIGHT = "facing_right"
    THREE_QUARTER_LEFT = "three_quarter_left"
    THREE_QUARTER_RIGHT = "three_quarter_right"
    BACK_TO_CAMERA = "back_to_camera"


class BodyPosture(StrEnum):
    """How a performer's body relates to the ground and what supports it.

    The five the verdict has always read a posture by.  A category, never a
    description: where the body is in the world does not depend on the camera.
    """

    STANDING = "standing"
    SEATED = "seated"
    KNEELING = "kneeling"
    LYING = "lying"
    MOUNTED = "mounted"


#: Where a performer's core prop physically is.
PropState = Literal["held", "drawn", "planted_or_placed", "concealed"]


class TransitionMotivation(StrEnum):
    """Why a shot joins the one before it the way it does (V4 plan, Layer 3).

    The continuity engine decides the boundary from this dramatic reason; the
    reason is frozen with the shot so a retake or a review reads the same fact.
    """

    CONTINUOUS_ACTION = "continuous_action"
    EMOTIONAL_HOLD = "emotional_hold"
    MATCH_ON_ACTION = "match_on_action"
    SHOT_REVERSE_SHOT = "shot_reverse_shot"
    EYELINE_MATCH = "eyeline_match"
    ESTABLISHING_RESET = "establishing_reset"
    TIME_OR_SPACE_JUMP = "time_or_space_jump"


class CharacterPlacement(APIModel):
    """One performer's place in the frame at the start of the shot."""

    character: str = Field(min_length=1, max_length=80)
    zone: FrameZone
    facing: Facing
    posture: str = Field(
        default="",
        max_length=200,
        description="English 0.0s static opening posture only (no Chinese).",
    )
    props: list[str] = Field(
        default_factory=list,
        max_length=6,
        description=(
            "Short English names of 0.0s already-held props ONLY (e.g. 'iron key', 'cloth bundle'; "
            "NEVER Chinese)."
        ),
    )
    gaze_target: str = Field(
        default="",
        max_length=120,
        description="Who or what the performer looks at in the story world (never the camera lens).",
    )
    prop_state: PropState | None = Field(
        default=None,
        description="Physical state of the performer's core prop at 0.0s.",
    )

    @model_serializer(mode="wrap")
    def _omit_empty_world_fields(self, handler):
        # Keep historical ShotSpec bytes and hashes byte-identical when new fields are unset.
        data = handler(self)
        if isinstance(data, dict):
            if not (data.get("gaze_target") or "").strip():
                data.pop("gaze_target", None)
            if data.get("prop_state") is None:
                data.pop("prop_state", None)
        return data


class PhysicalStateChange(APIModel):
    """What one shot changes about one performer, in the seconds it changes it.

    Only the changed fields are written.  Everything the shot leaves alone is
    inherited from the scene's opening facts and the shots before it, so a shot
    never repeats a whole ledger of who is where.  A position is a stated region
    id or a place relative to a landmark — never a place in the frame, because
    the camera may cut to the other side without moving anyone.
    """

    subject: str = Field(
        min_length=1,
        max_length=80,
        description="The performer who changes: their canonical name or {{Ck}} token. A crowd is never a "
                    "subject; a crowd is a formation.",
    )
    start_s: float = Field(ge=0, allow_inf_nan=False, description="Seconds from the start of this segment.")
    end_s: float = Field(gt=0, allow_inf_nan=False)
    from_position: str = Field(
        default="",
        max_length=160,
        description="Where the performer starts: a scene_stage.regions[] id, or a place relative to a landmark.",
    )
    to_position: str = Field(
        default="",
        max_length=160,
        description="Where the performer ends: a scene_stage.regions[] id, or a place relative to a landmark.",
    )
    posture: BodyPosture | None = Field(default=None, description="The posture the performer ends in.")
    facing: str = Field(
        default="",
        max_length=120,
        description="Whom or what the performer's body is turned to at the end, in the story world.",
    )
    prop_state: PropState | None = Field(default=None, description="Where the performer's core prop ends.")
    movement: str = Field(default="", max_length=200, description="The move itself, in one English phrase.")

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("from_position", "to_position", "facing", "movement"):
                if not (data.get(optional) or "").strip():
                    data.pop(optional, None)
            for optional in ("posture", "prop_state"):
                if data.get(optional) is None:
                    data.pop(optional, None)
        return data

    @model_validator(mode="after")
    def ordered_times(self) -> PhysicalStateChange:
        if self.end_s <= self.start_s:
            raise ValueError("a physical state change must end after it starts")
        return self


class ShotBlocking(APIModel):
    """The spatial blocking of one shot: the axis and every placement on it."""

    axis: str = Field(
        default="",
        max_length=200,
        description=(
            "Short constant spatial-group ID (e.g. 'group_1'). Reuse the EXACT same string across "
            "consecutive shots in the same arrangement; ONLY change it on time_or_space_jump, "
            "establishing_reset, or match_on_action."
        ),
    )
    placements: list[CharacterPlacement] = Field(default_factory=list, max_length=12)
    #: What the shot changes about performers, in structure.  ``placements`` says
    #: who is in the frame at 0.0s; this says who sits, stands, crosses the room
    #: or puts a weapon down while the shot runs, whether or not they are in the
    #: frame at the time.  Empty on a shot that changes nobody, and omitted then
    #: so every older spec keeps its byte-identical hash.
    state_changes: list[PhysicalStateChange] = Field(default_factory=list, max_length=12)

    @model_serializer(mode="wrap")
    def _omit_empty_state_changes(self, handler):
        data = handler(self)
        if isinstance(data, dict) and not self.state_changes:
            data.pop("state_changes", None)
        return data


class ShotEnvironment(APIModel):
    """The physical set of one shot: depth, practical light, moving air."""

    depth: str = Field(default="", max_length=600)
    light: str = Field(default="", max_length=600)
    micro_motion: str = Field(default="", max_length=600)


class TemporalBeat(APIModel):
    """One window of the shot's performance: what the body does and the face shows.

    ``start_s``/``end_s`` are measured from the render segment's start.  The
    compiler weaves the windows into second-by-second prose; a window never
    carries a spoken line, because speech is frozen in ``ShotSpec.dialogue``.
    """

    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    action: str = Field(min_length=1, max_length=600)
    expression: str = Field(default="", max_length=400)
    camera: str = Field(default="", max_length=400)
    # Immersion fields (compiler 2.9.0).  Both are optional and omitted while
    # empty, so a window frozen before them keeps its byte-identical spec and hash.
    #: How the wider set answers this window's action in the same seconds.
    world_reaction: str = Field(
        default="",
        max_length=300,
        description="Synchronized background crowd, animals, weather, dust, or set reaction in this window.",
    )
    #: The physical sound of this window, anchored to its own action.
    sfx: str = Field(
        default="",
        max_length=300,
        description="Time-anchored physical Foley and diegetic environmental sound effects (strictly non-vocal).",
    )
    #: Who performs this window's action: their canonical names.  Three states
    #: are preserved:
    #: - ``None``: unset / historical window.
    #: - ``[]``: explicitly no character performs in this window (environment/crowd/prop).
    #: - non-empty list: only these performers act in this window.
    subjects: list[str] | None = Field(default=None, max_length=6)

    @model_serializer(mode="wrap")
    def _omit_empty_immersion_keys(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("world_reaction", "sfx"):
                if not data.get(optional):
                    data.pop(optional, None)
            if self.subjects is None:
                data.pop("subjects", None)
        return data


class ShotSpec(APIModel):
    schema_version: Literal["1.0"] = "1.0"
    story_beat: str = Field(min_length=1, max_length=2000)
    duration_target_s: float = Field(ge=4, le=H3_MODEL_TIMELINE_MAX_S)
    shot_priority: Literal["A", "B", "C"] = "B"
    style_version_id: str = Field(default="", max_length=36)
    director_style_resolution_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    director_style_technique_ids: list[str] = Field(default_factory=list, max_length=40)
    camera: dict[str, str] = Field(default_factory=dict)
    characters: list[str] = Field(default_factory=list, max_length=20)
    required_asset_ids: list[str] = Field(default_factory=list, max_length=12)
    #: User-selected references must survive automatic scope pruning. This is
    #: intent provenance on the existing shot contract, not another binding
    #: ledger or production state. Omitted on historical specs.
    explicit_reference_asset_ids: list[str] = Field(default_factory=list, max_length=12)
    dialogue: list[DialogueLine] = Field(default_factory=list, max_length=30)
    sound: dict[str, str] = Field(default_factory=dict)
    continuity: ContinuitySettings = Field(default_factory=ContinuitySettings)
    locked_story_facts: list[str] = Field(default_factory=list, max_length=30)
    prompt_story_facts: list[str] = Field(default_factory=list, max_length=30)
    prompt_style: StyleBible | None = None
    requested_assets: list[RequestedAsset] = Field(default_factory=list, max_length=12)
    internal_cuts: list[InternalCut] = Field(default_factory=list, max_length=19)
    # V4 rich-timeline fields.  Every one is optional and omitted while empty,
    # so a shot that predates them keeps its byte-identical spec and hash.
    #: The registered location this shot is staged in (binding key, never prose).
    location_id: str | None = Field(default=None, max_length=80)
    transition_motivation: TransitionMotivation | None = None
    blocking: ShotBlocking | None = None
    environment: ShotEnvironment | None = None
    timeline: list[TemporalBeat] = Field(default_factory=list, max_length=8)
    #: The picture the shot opens on and settles on, as English prose.
    entry_state: str = Field(default="", max_length=600)
    exit_state: str = Field(default="", max_length=600)
    #: Stable character placeholder map (e.g. {"{{C1}}": "林晚"}) resolved into
    #: request-local <Subject n> labels by H3PromptCompiler.
    character_tokens: dict[str, str] = Field(default_factory=dict)
    #: Optional per-prop physical surface anchors carried from beat prop_anchors.
    prop_anchors: dict[str, str] = Field(default_factory=dict)
    #: The scene's world as this shot finds it: fixed regions, formations, the
    #: distances between them, and where every named performer stands — the ones
    #: off-screen included.  Absent on a shot that states none.
    world: ShotWorld | None = None
    #: Optional per-shot generation mode override (None / "auto" -> mode_policy router).
    generation_mode_override: Literal["auto", "Ref2VA", "I2VA", "L2VA", "FL2VA"] | None = None
    motion_lora_preset: str = Field(default="auto", max_length=80)
    #: Optional FL2VA tail-frame continuity bridge to the succeeding shot's frame 0.
    tail_continuity_mode: Literal["auto", "next_first_frame", "off"] | None = None
    #: Optional per-asset opening placement intent: "reference" (ordinary Ref2VA reference,
    #: the default) or "guide_frame_0" (also anchor at frame 0 via MiniMaxH3AddGuide on Ref2VA).
    #: Keyed by asset_id, never UI picture index. Omitted while empty so historical specs and
    #: their hashes stay byte-identical.
    opening_placements: dict[str, Literal["reference", "guide_frame_0"]] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def _omit_empty_optional_lists(self, handler):
        # Old shots must keep byte-identical specs: every hash and request
        # fingerprint is computed over this snapshot, and a new empty list would
        # change all of them without changing a single creative fact.
        data = handler(self)
        if isinstance(data, dict):
            if not data.get("requested_assets"):
                data.pop("requested_assets", None)
            if not data.get("explicit_reference_asset_ids"):
                data.pop("explicit_reference_asset_ids", None)
            if not data.get("internal_cuts"):
                data.pop("internal_cuts", None)
            for optional in ("location_id", "transition_motivation", "blocking", "environment"):
                if not data.get(optional):
                    data.pop(optional, None)
            if not data.get("timeline"):
                data.pop("timeline", None)
            for prose in ("entry_state", "exit_state"):
                if not (data.get(prose) or "").strip():
                    data.pop(prose, None)
            if not data.get("character_tokens"):
                data.pop("character_tokens", None)
            if not data.get("prop_anchors"):
                data.pop("prop_anchors", None)
            if data.get("world") is None:
                data.pop("world", None)
            if data.get("generation_mode_override") in (None, "", "auto"):
                data.pop("generation_mode_override", None)
            if data.get("motion_lora_preset") == "auto":
                data.pop("motion_lora_preset", None)
            if data.get("tail_continuity_mode") in (None, "", "auto"):
                data.pop("tail_continuity_mode", None)
            if not data.get("opening_placements"):
                data.pop("opening_placements", None)
        return data

    @model_validator(mode="after")
    def dialogue_fits_duration(self) -> ShotSpec:
        from shine.comfyops.loras import validate_motion_lora_preset

        validate_motion_lora_preset(self.motion_lora_preset)
        # A shot plans at most H3's 15 seconds.  The previous take's held tail ahead of the plan is
        # that take's own rows, not more shot: only a request that names one may run past it.
        if self.duration_target_s > 15.0 + 1e-6 and not self.continuity.held_tail_frames:
            raise ValueError("duration_target_s must be at most 15 seconds")
        if any(line.end_s > self.duration_target_s for line in self.dialogue):
            raise ValueError("dialogue must fit inside the target shot duration")
        pre_roll_s = float(self.continuity.pre_roll_s or 0.0)
        if pre_roll_s > 0.0:
            if self.duration_target_s - pre_roll_s < 1.5 - 1e-6:
                raise ValueError("effective story duration after pre_roll_s is too short")
            if any(line.start_s < pre_roll_s - 1e-6 for line in self.dialogue):
                raise ValueError("dialogue must not start inside the technical pre_roll_s window")
            if any(cut.start_s <= pre_roll_s + 1e-6 for cut in self.internal_cuts):
                raise ValueError("story internal cuts must occur after pre_roll_s")
            if any(beat.start_s < pre_roll_s - 1e-6 for beat in self.timeline):
                raise ValueError("timeline windows must not start inside the technical pre_roll_s window")
        # In-shot cuts strictly increase and stay inside the segment (plan P0-C).
        previous = 0.0
        for cut in self.internal_cuts:
            if cut.start_s <= previous or cut.start_s >= self.duration_target_s:
                raise ValueError("internal cut times must increase inside the target shot duration")
            previous = cut.start_s
        # Performance windows lie inside the segment and never overlap: two
        # windows at the same moment would tell H3 two different actions.
        previous = 0.0
        for beat in self.timeline:
            outside = beat.end_s > self.duration_target_s + 1e-9 or beat.start_s >= beat.end_s
            if beat.start_s < previous - 1e-9 or outside:
                raise ValueError("timeline windows must increase inside the target shot duration")
            previous = beat.end_s
        if self.blocking is not None and any(
            placement.character not in self.characters for placement in self.blocking.placements
        ):
            raise ValueError("every placed character must be listed in characters")
        # Everyone a sub-shot frames after a cut, and everyone a window names as
        # its performer, is one of the shot's own visible characters: nobody is
        # given a face in the picture who has no reference in the shot.
        # Off-screen dialogue speakers belong to sound only and need not be in
        # ``characters`` (which holds the shot's visible cast).
        named = {name for cut in self.internal_cuts for name in (cut.characters or ())}
        named |= {name for beat in self.timeline for name in (beat.subjects or ())}
        unresolved = {name for name in named if self.character_tokens.get(name, name) not in self.characters}
        if unresolved:
            raise ValueError("every sub-shot performer must be listed in characters")
        return self


class ReferenceUse(StrEnum):
    SUBJECT = "subject"
    PICTURE = "picture"
    VIDEO = "video"
    AUDIO = "audio"


class FrameRole(StrEnum):
    FIRST = "first_frame"
    LAST = "last_frame"
    KEYFRAME = "keyframe"


class AssetReference(APIModel):
    asset_id: str
    use_as: ReferenceUse
    role: str | None = Field(default=None, max_length=64)
    frame_role: FrameRole | None = None


class ShotBindingInput(APIModel):
    asset_id: str
    use_as: ReferenceUse
    role: str | None = Field(default=None, max_length=64)
    frame_role: FrameRole | None = None
    ordinal: int = Field(default=0, ge=0, le=11)


class ReplaceBindings(APIModel):
    bindings: list[ShotBindingInput] = Field(default_factory=list, max_length=12)


class CreateShot(APIModel):
    name: str = Field(min_length=1, max_length=160)
    spec: ShotSpec
    bindings: list[ShotBindingInput] = Field(default_factory=list, max_length=12)


class ShotContinuityInput(APIModel):
    """The boundary this shot has with the shot before it.

    `cut` starts an independent shot.  `last_frame` continues the previous take
    from its closing frame.  The declaration belongs to the cut, not to a take:
    changing it never rewrites a shot that already passed, it decides what the
    next shot is given when it starts.
    """

    mode: Literal["cut", "last_frame"]
    previous_shot_id: str | None = Field(default=None, max_length=36)
    """The earlier shot this one continues.

    Normally the shot right before it in story order, which is what the switch
    means.  Naming it explicitly is how a cut that starts mid-scene - a rerun
    of the last five shots after the first one passed - still continues the
    take that really exists.
    """
    reference_start_s: float | None = Field(default=None, ge=0)
    reference_end_s: float | None = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=500)


class ShotContinuityBulkInput(APIModel):
    """Apply one boundary decision to a whole selected range of shots."""

    shot_ids: list[str] = Field(min_length=1, max_length=200)
    mode: Literal["cut", "last_frame"]
    # The first shot of a range has no predecessor inside it: it keeps whatever
    # boundary it already had unless the caller insists.
    skip_first: bool = True


class MockScenario(StrEnum):
    SUCCESS = "success"
    DELAY = "delay"
    FAIL = "fail"
    UNCERTAIN = "uncertain"
    DUPLICATE = "duplicate"


class RenderProvider(StrEnum):
    MOCK = "mock"
    COMFYUI = "comfyui"
    TELA = "tela"


REAL_RENDER_PROVIDERS: frozenset[str] = frozenset({RenderProvider.COMFYUI.value, RenderProvider.TELA.value})


def is_real_render_provider(provider: RenderProvider | str | None) -> bool:
    if isinstance(provider, RenderProvider):
        return provider.value in REAL_RENDER_PROVIDERS
    return str(provider or "").strip().lower() in REAL_RENDER_PROVIDERS


class GenerationMode(StrEnum):
    T2VA = "T2VA"
    I2VA = "I2VA"
    FL2VA = "FL2VA"
    L2VA = "L2VA"
    REF2VA = "Ref2VA"


class BasicReviewResolution(APIModel):
    """Expected output size for self-review; does not change the workflow graph."""

    width: int = Field(strict=True, ge=2, le=8192)
    height: int = Field(strict=True, ge=2, le=8192)


class OutputSpec(APIModel):
    """The video the user asked this run to produce.

    The values follow the pinned H3 acceptance facts: 24 fps, a width and a
    height that are multiples of 32, and a clip between 4 and 15 seconds.  They
    only reach the renderer when the chosen workflow profile maps the
    ``width``/``height`` logical parameters; an unmapped profile is reported as
    a blocker instead of silently rendering at its own size.  A run may set only
    the clip length and keep the profile's frame.
    """

    width: int | None = Field(default=None, strict=True, ge=256, le=2048)
    height: int | None = Field(default=None, strict=True, ge=256, le=2048)
    fps: Literal[24] = 24
    clip_seconds: float | None = Field(default=None, ge=4, le=15)

    @field_validator("width", "height")
    @classmethod
    def multiple_of_32(cls, value: int | None) -> int | None:
        if value is not None and value % 32:
            raise ValueError("H3 resolution must be a multiple of 32")
        return value

    @model_validator(mode="after")
    def size_is_complete(self):
        if (self.width is None) != (self.height is None):
            raise ValueError("An output size needs both a width and a height")
        return self


class CreateJob(APIModel):
    shot_id: str
    references: list[AssetReference] | None = Field(default=None, max_length=12)
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    mock_scenario: MockScenario = MockScenario.SUCCESS
    provider: RenderProvider = RenderProvider.MOCK
    generation_mode: GenerationMode | None = None
    workflow_profile_id: str | None = None
    #: The frozen per-shot dynamic-compilation strategy (model variant,
    #: accelerator, optional second pass / upscale).  Present for jobs of the
    #: dynamic per-shot round; ``workflow_profile_id`` stays the legacy path
    #: and remains authoritative when this is ``None``.
    strategy: dict | None = None
    self_review_scope: Literal["full", "basic"] = "full"
    basic_review_resolution: BasicReviewResolution | None = None
    output: OutputSpec | None = None
    #: Stable client identity of this submission.  A double click, a retried
    #: POST or a second browser tab that repeats the same request replays the
    #: same receipt instead of queueing a second render.  A different request
    #: under the same key is a 409, never a silent substitution.
    request_key: str | None = Field(default=None, min_length=1, max_length=120)
    # Repair policy of the contract that owns this job.  ``None`` keeps the
    # project default; a frozen director package sets both explicitly so the
    # jobs of its run never inherit a later project-level change.
    max_semantic_retries: int | None = Field(default=None, ge=0, le=20)
    auto_repair: bool | None = None

    @model_validator(mode="after")
    def basic_scope_needs_resolution(self):
        if self.self_review_scope == "basic" and self.basic_review_resolution is None:
            raise ValueError("Basic self-review requires explicit expected output dimensions")
        return self


class TerminologyTerm(APIModel):
    """One proper noun of the script and the spellings it may be heard as."""

    canonical: str = Field(min_length=1, max_length=64)
    aliases: list[str] = Field(default_factory=list, max_length=16)


class TerminologyBody(APIModel):
    """A new revision of the script's terminology.

    The table is handed to the ASR model before it transcribes, so a proper
    name is read with the characters the script uses.  It is a hint and never
    a rewrite of a transcript.
    """

    terms: list[TerminologyTerm] = Field(default_factory=list, max_length=200)
    notes: str = Field(default="", max_length=2000)
    created_by: str = Field(default="", max_length=64)
    source: Literal["human", "seed"] = "human"


class CreateProductionSeries(APIModel):
    """One ordered, unattended real-H3 production run for a project.

    The shots are produced in the given order behind a single managed
    renderer.  A shot that declares a continuity relation consumes the real,
    passed job of the shot before it, so the relation is never faked.
    """

    shot_ids: list[str] = Field(min_length=1, max_length=16)
    mock_scenario: MockScenario = MockScenario.SUCCESS
    provider: RenderProvider = RenderProvider.COMFYUI
    generation_mode: GenerationMode | None = None
    workflow_profile_id: str | None = None
    #: The frozen dynamic-compilation strategy of this series; per-shot jobs
    #: compile their own graph from it.  Mutually exclusive with a profile.
    strategy: dict | None = None
    self_review_scope: Literal["full", "basic"] = "full"
    basic_review_resolution: BasicReviewResolution | None = None
    edit_intent_artifact_id: str | None = None
    """The frozen EditIntentPlan artifact that the automatic delivery inherits."""
    output: OutputSpec | None = None
    """The output size and clip length of this run; refused when the profile cannot honour it."""
    bindings: dict[str, list[ShotBindingInput]] | None = None
    fill_missing_character_bindings: bool = False
    expected_shot_revisions: dict[str, int] | None = None
    request_key: str | None = Field(default=None, min_length=1, max_length=120)
    """The identity of this start request.

    A retried start - a lost response, a second tab, a refresh - replays the
    same series instead of starting a second shoot of the same shots.
    """
    """The shot revisions the workbench showed when the person pressed start.

    The server compares them before it writes anything: a batch that was
    prepared against a different revision of a shot is refused instead of
    quietly shooting what the tab happens to hold now.
    """
    """An all-or-nothing binding plan, keyed by shot id.

    The one-click entry sends the references it intends to use together with
    the start request.  The server applies them in the same transaction that
    creates the series: a refused profile, an unapproved asset or one bad shot
    leaves no half-written bindings behind (J08).
    """

    @model_validator(mode="after")
    def binding_plan_matches_shots(self):
        if self.bindings is None:
            return self
        unknown = set(self.bindings) - set(self.shot_ids)
        if unknown:
            raise ValueError("A binding plan may only name shots of this series: "
                             + ",".join(sorted(unknown))[:200])
        return self

    @model_validator(mode="after")
    def basic_scope_needs_resolution(self):
        if self.self_review_scope == "basic" and self.basic_review_resolution is None:
            raise ValueError("Basic self-review requires explicit expected output dimensions")
        return self

    @model_validator(mode="after")
    def shots_are_distinct(self):
        if len(set(self.shot_ids)) != len(self.shot_ids):
            raise ValueError("A production series cannot repeat a shot")
        return self


class HardFailure(APIModel):
    code: str = Field(min_length=1, max_length=80)
    evidence: str = Field(min_length=1, max_length=1000)
    evidence_time_s: float | None = Field(default=None, ge=0)


class QCReportData(APIModel):
    result: Literal["passed", "failed", "needs_review"]
    hard_failures: list[HardFailure] = Field(default_factory=list)
    soft_scores: dict[str, float] = Field(default_factory=dict)
    review_confidence: float = Field(ge=0, le=1)
    human_review_required: bool = False
    is_mock: bool


class RepairAction(StrEnum):
    REBUILD_REFERENCE_BINDINGS = "rebuild_reference_bindings"
    REVISE_SHOT_INTENT = "revise_shot_intent"
    ADJUST_PROMPT_STRATEGY = "adjust_prompt_strategy"
    ADJUST_WORKFLOW_PARAMETERS = "adjust_workflow_parameters"
    RERENDER_AFTER_TRANSIENT = "rerender_after_transient"
    WAIT_FOR_HUMAN = "wait_for_human"


class RepairPlan(APIModel):
    action: RepairAction
    root_cause: str = Field(min_length=1, max_length=500)
    changes: list[str] = Field(default_factory=list, max_length=20)
    max_additional_attempts: int = Field(default=2, ge=0, le=2)
    human_review_required: bool = False
    error_category: str | None = Field(default=None, max_length=32)


class ReferenceManifestItem(APIModel):
    label: str
    asset_id: str
    sha256: str
    storage_key: str
    content_type: str
    use_as: ReferenceUse
    role: str | None = None
    frame_role: FrameRole | None = None
    ordinal: int = 0
    duration_s: float | None = None
    entity_id: str | None = None
    asset_role: str | None = None
    layout_regions: list[dict[str, str]] | None = None
    opening_placement: Literal["reference", "guide_frame_0"] | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_asset_role(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if data.get("asset_role") is None:
                data.pop("asset_role", None)
            if data.get("layout_regions") is None:
                data.pop("layout_regions", None)
            if data.get("opening_placement") is None:
                data.pop("opening_placement", None)
        return data


class CompiledPrompt(APIModel):
    mode: GenerationMode
    compiler_version: str
    rule_version: str
    skill_sha256: str
    base_rule_sha256: str
    ref_rule_sha256: str
    sections: dict[str, str]
    prompt: str
    prompt_sha256: str
    labels: dict[str, str]
    warnings: list[str] = Field(default_factory=list)


class RenderRequest(APIModel):
    project_language: str = "Chinese"
    style_input_assessment_id: str | None = None
    style_input_assessment_sha256: str | None = None
    rulepack_id: str | None = None
    rulepack_hash: str | None = None
    idempotency_key: str
    shot_id: str
    shot_revision: int
    style_version_id: str
    style_hash: str
    model_checkpoint_id: str = Field(default="MiniMax-H3-Base", max_length=160)
    provider: Literal["mock", "comfyui", "tela"] = "mock"
    generation_mode: GenerationMode = GenerationMode.T2VA
    reference_manifest: list[ReferenceManifestItem] = Field(default_factory=list, max_length=12)
    shot_spec: ShotSpec
    style_snapshot: StyleBible
    compiled_prompt: str | None = None
    compiled_prompt_sections: dict[str, str] = Field(default_factory=dict)
    prompt_sha256: str | None = None
    prompt_skill_hash: str | None = None
    compiler_version: str | None = None
    rule_version: str | None = None
    #: The prompt text was written and frozen by a person, not compiled.
    manual_prompt: bool = False
    manual_prompt_revision_id: str | None = Field(default=None, max_length=36)
    manual_prompt_warnings: list[str] = Field(default_factory=list, max_length=40)
    workflow_profile_hash: str | None = None
    #: Frozen dynamic-compilation strategy when this request renders a
    #: per-shot compiled graph instead of a registered static profile.
    strategy: dict | None = None
    #: Frozen per-shot mode resolution and excluded optional features (optional for legacy requests).
    mode_resolution: dict | None = None
    excluded_features: list[dict] = Field(default_factory=list, max_length=16)
    motion_loras: list[MotionLoraSpec] = Field(default_factory=list, max_length=MAX_MOTION_LORAS)
    seed: int | None = Field(default=None, ge=0)
    expected_duration_s: float = Field(ge=4, le=H3_MODEL_TIMELINE_MAX_S)
    output_width: int | None = Field(default=None, ge=256, le=2048)
    output_height: int | None = Field(default=None, ge=256, le=2048)
    self_review_scope: Literal["full", "basic"] = "full"
    basic_review_resolution: BasicReviewResolution | None = None
    #: The take writes its own final latent rows for the shot that continues from it.
    tail_latent: bool = False
    #: The shot continues the previous one by holding that take's own final latent rows
    #: (``artifact_id`` of its ``latent_tail`` derivative, ``source_job_id``, ``sha256``,
    #: ``frames``).  ``expected_duration_s`` and ``shot_spec`` already include the held head.
    hold_latent: dict | None = None
    #: The frame count this take must really decode to (H3's 17k+5 grid).
    expected_frames: int | None = None
    #: The frozen Tela runtime identity: program, version, weights and effective parameters.
    tela_runtime: dict | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_motion_loras(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if not self.motion_loras:
                data.pop("motion_loras", None)
            if not self.tail_latent:
                data.pop("tail_latent", None)
            if self.hold_latent is None:
                data.pop("hold_latent", None)
            if self.mode_resolution is None:
                data.pop("mode_resolution", None)
            if not self.excluded_features:
                data.pop("excluded_features", None)
            if self.expected_frames is None:
                data.pop("expected_frames", None)
            if self.tela_runtime is None:
                data.pop("tela_runtime", None)
        return data

    @field_validator("output_width", "output_height")
    @classmethod
    def output_multiple_of_32(cls, value: int | None) -> int | None:
        if value is not None and value % 32:
            raise ValueError("H3 resolution must be a multiple of 32")
        return value

    @model_validator(mode="after")
    def output_dimensions_come_together(self) -> RenderRequest:
        if (self.output_width is None) != (self.output_height is None):
            raise ValueError("An output size needs both a width and a height")
        return self

    @field_validator("compiled_prompt")
    @classmethod
    def reject_unreviewed_prompt(cls, value: str | None) -> str | None:
        if value and len(value) > 30000:
            raise ValueError("compiled prompt exceeds the maximum length")
        return value

    @model_validator(mode="after")
    def require_style(self) -> RenderRequest:
        if not self.style_version_id:
            raise ValueError("render requests require a frozen style version")
        if self.self_review_scope == "basic" and self.basic_review_resolution is None:
            raise ValueError("Basic self-review requires explicit expected output dimensions")
        return self


# ---------------------------------------------------------------------------
# Audit, workers, and system status
# ---------------------------------------------------------------------------


class AuditEventItem(APIModel):
    id: str
    project_id: str | None
    actor: str
    event_type: str
    entity_type: str
    entity_id: str
    #: The readable name of the thing this row is about.  It is a name, not
    #: an id: eight characters of an id tell the reader nothing.
    entity_label: str | None = None
    payload: dict[str, Any]
    created_at: datetime


class AuditPage(APIModel):
    items: list[AuditEventItem]
    total: int
    limit: int
    offset: int


class WorkerStatus(APIModel):
    worker_id: str
    online: bool
    version: str
    pid: int | None
    status: str
    current_job_id: str | None
    current_phase: str | None
    last_heartbeat_at: datetime
    last_error: str | None
    processed_count: int


class ProductionModeFocus(APIModel):
    """The work an unreconciled lease belongs to, so the badge can lead there."""

    project_id: str
    run_id: str | None


class ProductionModeStatus(APIModel):
    """The one authoritative demo/real production state the UI shows.

    ``renderer_online`` is a liveness probe only: the managed renderer is
    idle-stopped between shots by design, so it never decides the mode.
    """

    mode: str
    label: str
    detail: str
    action: str | None
    code: str | None
    render_provider: str
    runtime_status: str
    renderer_online: bool
    worker_online: bool
    running_jobs: int
    series_active: int
    focus: ProductionModeFocus | None = None


class SystemStatus(APIModel):
    api_online: bool = True
    data_dir: str
    supervisor_port: int | None
    #: Which code the serving processes run (git commit+dirty digest or package
    #: build). The launcher records the same fact; the topbar displays it so a
    #: stale stack is visible, not silent.
    source_identity: dict[str, Any] | None = None
    worker_online: bool
    mock_provider_available: bool
    h3_connected: bool
    render_mode: str
    pending_jobs: int
    running_jobs: int
    failed_jobs: int
    blocked_jobs: int
    workers: list[WorkerStatus]
    last_error: str | None
    production_mode: ProductionModeStatus


class ArtifactItem(APIModel):
    id: str
    job_id: str | None
    artifact_kind: str
    sha256: str
    byte_size: int
    content_type: str
    is_mock: bool
    created_at: datetime


# ---------------------------------------------------------------------------
# LLM gateway
# ---------------------------------------------------------------------------


class ProviderKind(StrEnum):
    OPENAI_COMPATIBLE = "openai_compatible"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    MOCK = "mock"


class TextGenerationOptions(APIModel):
    max_completion_tokens: int | None = Field(default=None, ge=1, le=524288, strict=True)
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


class ProviderProfileCreate(APIModel):
    name: str = Field(min_length=1, max_length=80)
    kind: ProviderKind
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=160)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout_s: float = Field(default=180, ge=1, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    temperature: float = Field(default=0.2, ge=0, le=2)
    enabled: bool = True
    generation_options: TextGenerationOptions = Field(default_factory=TextGenerationOptions)

    @model_validator(mode="after")
    def validate_endpoint(self) -> ProviderProfileCreate:
        if self.generation_options.model_dump(exclude_none=True) and self.kind != ProviderKind.OPENAI_COMPATIBLE:
            raise ValueError("Generation options currently require an OpenAI-compatible provider")
        if self.kind in {ProviderKind.OPENAI_COMPATIBLE, ProviderKind.ANTHROPIC, ProviderKind.OLLAMA}:
            if not self.base_url.startswith(("http://", "https://")):
                raise ValueError("base_url must start with http:// or https://")
            if not self.model:
                raise ValueError("model is required for remote providers")
        return self


class ProviderKeyUpdate(APIModel):
    api_key: str = Field(min_length=1, max_length=4096)


class ProviderProfileUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: ProviderKind | None = None
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=160)
    timeout_s: float | None = Field(default=None, ge=1, le=600)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    temperature: float | None = Field(default=None, ge=0, le=2)
    enabled: bool | None = None
    generation_options: TextGenerationOptions | None = None


class ProviderProfileDuplicate(APIModel):
    """A model derived from an existing provider profile.

    `copy_credential` is an explicit server-side action.  The credential is
    never accepted from or returned to the browser during duplication.
    """

    name: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=160)
    copy_credential: bool = False
    generation_options: TextGenerationOptions | None = None


class ProviderProfilePublic(APIModel):
    id: str
    name: str
    kind: ProviderKind
    base_url: str
    model: str
    has_api_key: bool
    # not_set | stored | missing | unreadable - never the key itself.
    secret_status: str = "not_set"
    capabilities: dict[str, Any]
    generation_options: TextGenerationOptions = Field(default_factory=TextGenerationOptions)
    timeout_s: float
    max_retries: int
    temperature: float
    enabled: bool
    created_at: datetime
    updated_at: datetime


class ProviderTestResult(APIModel):
    """The evidence of one provider check.

    The connection fields and the generation fields are separate facts: a
    reachable provider with a listed model is not a generation acceptance.
    """

    ok: bool
    level: str = "connection"
    reachable: bool | None = None
    auth_ok: bool | None = None
    catalog_ok: bool | None = None
    model_listed: bool | None = None
    generation_ok: bool | None = None
    structured_output_ok: bool | None = None
    model: str | None = None
    latency_ms: int | None = None
    error_code: str | None = None
    message: str = ""
    capabilities: dict[str, Any] = Field(default_factory=dict)
    checked_config_sha256: str | None = None
    checked_at: datetime | None = None


class AgentRole(StrEnum):
    SCRIPTWRITER = "scriptwriter"
    DIRECTOR = "director"
    CINEMATOGRAPHER = "cinematographer"
    EDITOR = "editor"
    CONTINUITY_SUPERVISOR = "continuity_supervisor"
    SOUND_DIRECTOR = "sound_director"
    PRODUCER = "producer"
    COMFYOPS = "comfyops"
    SCRIPT_PLANNER = "script_planner"
    SHOT_PLANNER = "shot_planner"
    REPAIR_PLANNER = "repair_planner"
    QC_REVIEWER = "qc_reviewer"
    SUPPORT_AGENT = "support_agent"
    VLM_REVIEWER = "vlm_reviewer"
    ASR_REVIEWER = "asr_reviewer"
    FOUR_STAGE_BIBLE = "four_stage_bible_run"
    FOUR_STAGE_SCENE_SCRIPT = "four_stage_scene_script_run"


class AgentRouteUpdate(APIModel):
    role: AgentRole
    provider_profile_id: str


class AgentRoutePublic(APIModel):
    role: str
    provider_profile_id: str
    profile_name: str


class AgentRouteBulkUpdate(APIModel):
    """Bind a set of text roles to one provider profile in a single commit."""

    provider_profile_id: str = Field(min_length=1)
    roles: list[AgentRole] = Field(min_length=1, max_length=32)


class AgentRouteAssignment(APIModel):
    """One text-role target. A null profile explicitly removes the route."""

    role: AgentRole
    provider_profile_id: str | None = Field(default=None, min_length=1)


class AgentRoutePreviewRequest(APIModel):
    updates: list[AgentRouteAssignment] = Field(min_length=1, max_length=32)


class AgentRouteBatchUpdate(AgentRoutePreviewRequest):
    expected_revision: str = Field(min_length=64, max_length=64)


# ---------------------------------------------------------------------------
# Script and agent planning
# ---------------------------------------------------------------------------


class ScriptBeat(APIModel):
    summary: str = Field(min_length=1, max_length=1000)
    characters: list[str] = Field(default_factory=list, max_length=20)


class ScriptScene(APIModel):
    name: str = Field(min_length=1, max_length=160)
    location: str = Field(default="", max_length=300)
    beats: list[ScriptBeat] = Field(default_factory=list, max_length=30)


class ScriptEpisode(APIModel):
    name: str = Field(min_length=1, max_length=160)
    scenes: list[ScriptScene] = Field(default_factory=list, max_length=30)


class ScriptPlan(APIModel):
    schema_version: Literal["1.0"] = "1.0"
    title: str = Field(default="", max_length=200)
    episodes: list[ScriptEpisode] = Field(default_factory=list, max_length=50)


class AgentPlanRequest(APIModel):
    text: str | None = Field(default=None, max_length=200000)
    document_id: str | None = None
    max_shots: int = Field(default=6, ge=1, le=24)
    apply: bool = False


class ShotProposal(APIModel):
    name: str = Field(min_length=1, max_length=160)
    spec: ShotSpec


class AgentPlanResult(APIModel):
    planner: str
    provider_profile_id: str | None = None
    model: str | None = None
    plan: ScriptPlan
    shots: list[ShotProposal]
    warnings: list[str] = Field(default_factory=list)
    applied_shot_ids: list[str] = Field(default_factory=list)


class AgentShotRequest(APIModel):
    brief: str = Field(min_length=1, max_length=4000)
    max_shots: int = Field(default=1, ge=1, le=24)
    apply: bool = False


class ShotProposalList(APIModel):
    shots: list[ShotProposal] = Field(default_factory=list, max_length=24)


# ---------------------------------------------------------------------------
# ComfyUI profiles
# ---------------------------------------------------------------------------


class ComfyConnectionConfig(APIModel):
    base_url: str = Field(default="http://127.0.0.1:8188", max_length=500)
    timeout_s: float = Field(default=10, ge=1, le=120)

    @field_validator("base_url")
    @classmethod
    def loopback_only(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value


class WorkflowProfileCreate(APIModel):
    name: str = Field(min_length=1, max_length=120)
    mode: GenerationMode
    graph: dict[str, Any]
    parameter_map: dict[str, str] = Field(default_factory=dict)
    media_transfers: dict[str, Any] | None = None
    required_nodes: list[str] = Field(default_factory=list, max_length=100)
    checkpoint_id: str = Field(default="MiniMax-H3-Base", max_length=160)
    project_id: str | None = None


class WorkflowProfilePublic(APIModel):
    id: str
    project_id: str | None
    name: str
    mode: GenerationMode
    graph_sha256: str
    parameter_map: dict[str, str]
    media_transfers: dict[str, Any] | None = None
    required_nodes: list[str]
    checkpoint_id: str
    model_identity: dict[str, Any] = Field(default_factory=dict)
    validated_against: dict[str, Any] | None
    created_at: datetime


class ComfyTestResult(APIModel):
    ok: bool
    message: str = ""
    system_stats: dict[str, Any] = Field(default_factory=dict)
    node_count: int = 0
    missing_nodes: list[str] = Field(default_factory=list)
    h3_nodes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Quality control
# ---------------------------------------------------------------------------


class TechnicalCheck(APIModel):
    name: str
    status: Literal["pass", "warning", "fail", "unavailable", "skipped"]
    detail: str = ""
    measured: float | int | str | None = None


class TechnicalQCResult(APIModel):
    result: Literal["passed", "failed", "needs_review"]
    checks: list[TechnicalCheck]
    tool: str
    artifact_sha256: str
    byte_size: int
    duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    has_audio: bool | None = None


class SemanticFinding(APIModel):
    code: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=40)
    severity: Literal["hard", "soft", "uncertain"]
    confidence: float = Field(ge=0, le=1)
    message: str = Field(default="", max_length=1000)
    evidence_time_s: float | None = Field(default=None, ge=0)
    subject: str | None = Field(default=None, max_length=80)


class StyleInputCheck(APIModel):
    field: Literal["photography_language", "shot_blocking", "color_palette", "lighting_tone",
                   "lens_texture", "editing_rhythm", "sound_performance"]
    status: Literal["consistent", "conflict", "uncertain"]
    detail: str = Field(min_length=1, max_length=240)


class SemanticReviewResult(APIModel):
    reviewer: str
    model: str | None = None
    is_mock: bool
    input_sha256: str
    # Optional only for immutable historical records and injected fixtures.
    # Current VLM wire responses must explicitly declare this field.
    verdict: Literal["passed", "failed", "needs_review"] | None = None
    findings: list[SemanticFinding] = Field(default_factory=list)
    # Historical records remain readable. New media-review responses must cover
    # every frozen input criterion explicitly; the wire adapter enforces this.
    style_input_checks: list[StyleInputCheck] | None = None
    overall_confidence: float = Field(ge=0, le=1)
    raw_summary: str = Field(default="", max_length=2000)


class FusedQCResult(APIModel):
    result: Literal["passed", "failed", "needs_review"]
    technical: TechnicalQCResult | None = None
    semantic: list[SemanticReviewResult] = Field(default_factory=list)
    hard_failures: list[HardFailure] = Field(default_factory=list)
    soft_scores: dict[str, float] = Field(default_factory=dict)
    review_confidence: float = Field(ge=0, le=1)
    human_review_required: bool = False
    is_mock: bool
    coverage: dict[str, str] = Field(default_factory=dict)
    #: The advisory state of the local small-model self-review.  These reviews
    #: run one round, are reported for the human review that follows, and never
    #: block the autonomous film generation.
    advisory_reviews: dict[str, str] = Field(default_factory=dict)


class RepairSuggestionRequest(APIModel):
    job_id: str
    qc_report_id: str | None = None
