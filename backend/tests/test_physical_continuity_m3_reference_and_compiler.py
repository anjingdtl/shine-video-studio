"""Physical continuity, M3: the reference a same-scene cut keeps, and compiler 2.20.0.

The plan's one ruling is that where a performer stands is a fact of the world
the shot froze, never of where the camera found them.  Two things read that
world and nothing else.

A same-scene cut keeps a populated anchor photograph only while everybody is
still where that photograph left them: a reverse angle that swaps screen left
and right moves nobody, and a performer who crosses the room inside one frame
zone has moved even though the frame zone reads the same.  A shot frozen
before any world was stated is still read the way it always was.

The prompt compiler (2.20.0) states that world's own scale and distances,
anchors every performance window to the reference label of whoever performs
it, and says who is in the picture after each in-shot cut.  A shot that froze
none of these facts compiles to exactly its 2.19.0 bytes, and every older
version replays byte-identically whatever the shot now carries.

Schema-level: ``pytestmark = pytest.mark.unit`` — each reference test builds
its own SQLite ledger under the round's ``--basetemp``.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from shine.db import Base, make_engine, make_session_factory
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2190_VERSIONS,
    LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
    LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
    LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
    LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION,
    LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.h3.spec_review import review_h3_prompt
from shine.media.continuity import (
    _blocking_changed_from_anchor,
    same_scene_cut_source_intents,
)
from shine.models import Project, Shot, StyleVersion
from shine.schemas import (
    BodyPosture,
    CharacterPlacement,
    ContactStage,
    ContinuityMode,
    ContinuitySettings,
    DialogueLine,
    DistanceBand,
    Facing,
    FormationGap,
    FrameZone,
    GenerationMode,
    InternalCut,
    PhysicalStateChange,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBlocking,
    ShotSpec,
    ShotWorld,
    StyleBible,
    TemporalBeat,
    WorldActor,
    WorldFormation,
    WorldRegion,
)

pytestmark = pytest.mark.unit

A, B = "Li Wei", "Shen Qing"
DOOR, TABLE = "door_side", "table_side"
AT_DOOR = "beside the lacquered door"
AT_TABLE = "behind the wooden desk"
FRONT = {"scene_angle": "front", "camera_height": "eye_level", "shot_size": "medium wide shot"}


def _style_en() -> StyleBible:
    return StyleBible(
        photography_language="Naturalistic 35mm live-action cinema with steady eye-level framing",
        color_palette="Warm tungsten practicals with cool rain-wet slate shadows",
        lighting_tone="Directional key from a tall window beside the wooden desk",
        lens_texture="35mm and 50mm anamorphic lenses with natural skin texture and gentle grain",
        shot_blocking="Balanced two-person desk staging anchored to fixed room landmarks",
        editing_rhythm="Measured dramatic pacing with clean hard cuts",
        sound_performance="Grounded room tone, subtle footsteps, no non-diegetic score",
        film_type="live_action",
    )


def _world(*, a_region: str = DOOR, a_position: str = AT_DOOR, a_posture: str = "standing",
           a_prop: str = "", b_region: str = TABLE, b_position: str = AT_TABLE,
           b_posture: str = "seated", b_prop: str = "held") -> ShotWorld:
    """Two performers in one study, each stated only as far as the arguments say."""
    return ShotWorld(
        scale="A nine-metre study; the door and the desk stand at opposite ends.",
        regions=[WorldRegion(id=DOOR, description="the lacquered south door"),
                 WorldRegion(id=TABLE, description="the wooden desk under the window")],
        actors=[
            WorldActor(character=A, region_id=a_region, position=a_position, posture=a_posture,
                       prop_state=a_prop),
            WorldActor(character=B, region_id=b_region, position=b_position, posture=b_posture,
                       prop_state=b_prop),
        ],
    )


def _placement(character: str, zone: FrameZone, facing: Facing, posture: str = "standing calmly") -> CharacterPlacement:
    return CharacterPlacement(character=character, zone=zone, facing=facing, posture=posture)


def _blocking(a_zone: FrameZone, b_zone: FrameZone) -> ShotBlocking:
    return ShotBlocking(
        axis="study-axis",
        placements=[
            _placement(A, a_zone, Facing.FACING_RIGHT),
            _placement(B, b_zone, Facing.FACING_LEFT, "seated calmly"),
        ],
    )


@pytest.fixture()
def study(tmp_path: Path):
    """A project whose anchor shot froze a world, with a saver for the shots under test."""
    eng = make_engine(f"sqlite:///{(tmp_path / 'reference.db').as_posix()}")
    Base.metadata.create_all(eng)
    session_factory = make_session_factory(eng)
    try:
        with session_factory.begin() as db:
            proj = Project(title="Physical continuity, M3 reference", language="English")
            db.add(proj)
            db.flush()
            sv = StyleVersion(
                project_id=proj.id, version=1, snapshot=_style_en().model_dump(mode="json"),
                sha256="d" * 64, approved_by="user",
            )
            db.add(sv)
            db.flush()
        yield session_factory, proj, sv
    finally:
        eng.dispose()


def _save(db, proj, sv, name: str, spec: ShotSpec) -> Shot:
    shot = Shot(project_id=proj.id, name=name, revision=1, spec=spec.model_dump(mode="json"))
    db.add(shot)
    db.flush()
    return shot


def _anchor_spec(sv, *, world: ShotWorld | None, blocking: ShotBlocking | None,
                 changes: list[PhysicalStateChange] | None = None) -> ShotSpec:
    return ShotSpec(
        style_version_id=sv.id,
        story_beat="Wide two-shot across the study.",
        characters=[A, B],
        duration_target_s=5.0,
        camera=dict(FRONT),
        blocking=ShotBlocking(axis="study-axis", placements=list(blocking.placements if blocking else []),
                              state_changes=list(changes or [])),
        world=world,
        continuity=ContinuitySettings(mode=ContinuityMode.CUT),
    )


def _cut_spec(sv, anchor_id: str, *, world: ShotWorld | None, blocking: ShotBlocking | None,
              carry_prev_tail: bool = False) -> ShotSpec:
    return ShotSpec(
        style_version_id=sv.id,
        story_beat="The same room, moments later.",
        characters=[A, B],
        duration_target_s=5.0,
        camera=dict(FRONT),
        blocking=blocking,
        world=world,
        continuity=ContinuitySettings(
            mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id=anchor_id,
            previous_shot_id=anchor_id, carry_prev_tail=carry_prev_tail,
        ),
    )


def _intents(db, proj, spec: ShotSpec) -> list[str]:
    return [intent.role_slot for intent in same_scene_cut_source_intents(db, proj.id, spec)]


# --- The world each shot froze decides, not where the frame found people -------------------


def test_reverse_angle_that_swaps_screen_sides_keeps_the_populated_anchor(study):
    """Screen left and right are the camera's; the two performers never moved."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        swapped = _cut_spec(
            sv, anchor.id, world=_world(), blocking=_blocking(FrameZone.RIGHT_MG, FrameZone.LEFT_MG),
        )
        assert _blocking_changed_from_anchor(swapped, anchor.spec) is False
        assert _intents(db, proj, swapped) == ["scene_anchor"]


def test_performer_who_crossed_the_room_inside_one_frame_zone_loses_the_anchor(study):
    """The frame zone reads the same, but the photograph shows her at the door."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        crossed = _cut_spec(
            sv, anchor.id,
            world=_world(a_region=TABLE, a_position=AT_TABLE),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(crossed, anchor.spec) is True
        assert _intents(db, proj, crossed) == []


def test_anchor_is_read_at_its_frozen_still_time(study):
    """He stood before the anchor was sampled, so the still and next opening agree."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(a_posture="seated"), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
            changes=[PhysicalStateChange(subject=A, start_s=0.5, end_s=1.5, posture=BodyPosture.STANDING)],
        ))
        still_standing = _cut_spec(
            sv, anchor.id, world=_world(a_posture="standing"),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(still_standing, anchor.spec) is False
        assert _intents(db, proj, still_standing) == ["scene_anchor"]

        # Seated again is a different state than the one the anchor settled on.
        seated_again = _cut_spec(
            sv, anchor.id, world=_world(a_posture="seated"),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(seated_again, anchor.spec) is True
        assert _intents(db, proj, seated_again) == []


def test_the_midpoint_anchor_cannot_show_a_change_that_happened_later(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        blocking = _blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG)
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(a_posture="seated"), blocking=blocking,
            changes=[PhysicalStateChange(subject=A, start_s=3.0, end_s=4.0, posture=BodyPosture.STANDING)],
        ))
        opening = _cut_spec(sv, anchor.id, world=_world(a_posture="standing"), blocking=blocking)
        assert _intents(db, proj, opening) == []
        seated = _cut_spec(sv, anchor.id, world=_world(a_posture="seated"), blocking=blocking)
        seated.continuity.reference_start_s = 3.5
        assert _intents(db, proj, seated) == []
        opening.continuity.reference_start_s = 4.5
        assert _intents(db, proj, opening) == ["scene_anchor"]


def test_posture_and_prop_state_are_world_facts_too(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        for moved in (
            _world(b_posture="standing"),
            _world(b_prop="planted_or_placed"),
            _world(b_position="beside the window, three paces from the desk"),
        ):
            assert _blocking_changed_from_anchor(
                _cut_spec(sv, anchor.id, world=moved, blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG)),
                anchor.spec,
            ) is True


def test_only_a_fact_both_shots_state_is_compared(study):
    """The anchor said nothing about her posture; the later shot saying it is not a move."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(b_posture="", b_prop=""),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        later = _cut_spec(
            sv, anchor.id, world=_world(b_posture="seated", b_prop="held"),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(later, anchor.spec) is False
        assert _intents(db, proj, later) == ["scene_anchor"]


def test_a_performer_only_one_shot_stated_cannot_have_moved(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(b_region="", b_position=""), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        later = _cut_spec(
            sv, anchor.id, world=_world(), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(later, anchor.spec) is False


# --- A shot that froze no world is read as it always was ---------------------------------


def test_shots_without_a_world_keep_the_frame_zone_reading(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=None, blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        same = _cut_spec(sv, anchor.id, world=None, blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG))
        assert _intents(db, proj, same) == ["scene_anchor"]

        swapped = _cut_spec(sv, anchor.id, world=None, blocking=_blocking(FrameZone.RIGHT_MG, FrameZone.LEFT_MG))
        assert _blocking_changed_from_anchor(swapped, anchor.spec) is True
        assert _intents(db, proj, swapped) == []


def test_a_world_on_one_side_only_falls_back_to_the_frame_zone_reading(study):
    """The anchor predates the world; the new shot's world cannot be compared with nothing."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=None, blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        for new_blocking, expected in (
            (_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG), ["scene_anchor"]),
            (_blocking(FrameZone.RIGHT_MG, FrameZone.LEFT_MG), []),
        ):
            later = _cut_spec(sv, anchor.id, world=_world(a_region=TABLE), blocking=new_blocking)
            assert _intents(db, proj, later) == expected


def test_an_anchor_world_without_performers_falls_back_to_the_frame_zone_reading(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=ShotWorld(scale="A nine-metre study."), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        swapped = _cut_spec(sv, anchor.id, world=_world(), blocking=_blocking(FrameZone.RIGHT_MG, FrameZone.LEFT_MG))
        assert _blocking_changed_from_anchor(swapped, anchor.spec) is True
        assert _intents(db, proj, swapped) == []


# --- The rest of the same-scene-cut ruling is untouched -----------------------------------


def test_carried_tail_still_answers_for_a_move_inside_the_same_frame(study):
    """A move is no reason for an empty plate when the prior take's tail shows the move.

    The same two sources the 2.18.0 ruling already gave a carried tail: the
    anchor photograph, then the take whose tail carries the performers onward.
    """
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(
            sv, world=_world(), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        ))
        crossed = _cut_spec(
            sv, anchor.id, world=_world(a_region=TABLE, a_position=AT_TABLE),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG), carry_prev_tail=True,
        )
        assert _intents(db, proj, crossed) == ["scene_anchor", "prev_tail"]


def test_a_stated_token_in_a_revised_anchor_is_resolved_by_its_own_tokens(study):
    """A user's revision may write ``{{C1}}``; the anchor still reduces to the named performer."""
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        anchor = _anchor_spec(
            sv, world=_world(a_posture="seated"), blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        anchor = anchor.model_copy(update={
            "character_tokens": {"{{C1}}": A},
            "blocking": ShotBlocking(
                axis="study-axis", placements=list(anchor.blocking.placements),
                state_changes=[PhysicalStateChange(subject="{{C1}}", start_s=0.5, end_s=1.5,
                                                   posture=BodyPosture.STANDING)],
            ),
        })
        anchor_shot = _save(db, proj, sv, "anchor", anchor)
        still_standing = _cut_spec(
            sv, anchor_shot.id, world=_world(a_posture="standing"),
            blocking=_blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG),
        )
        assert _blocking_changed_from_anchor(still_standing, anchor_shot.spec) is False


def test_the_opening_world_resolves_its_own_performer_tokens(study):
    session_factory, proj, sv = study
    with session_factory.begin() as db:
        blocking = _blocking(FrameZone.LEFT_MG, FrameZone.RIGHT_MG)
        anchor = _save(db, proj, sv, "anchor", _anchor_spec(sv, world=_world(), blocking=blocking))
        moved = _cut_spec(sv, anchor.id, world=_world(a_region=TABLE, a_position=AT_TABLE), blocking=blocking)
        moved.character_tokens = {"{{C7}}": A}
        moved.world.actors[0].character = "{{C7}}"
        assert _intents(db, proj, moved) == []


# --- Compiler 2.20.0: the world apart from the camera -----------------------------------

WOMAN, MAN = "Nie Xiaoqian", "Ning Caichen"
V219 = LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION
SOLO = (
    "<Subject 1> is the one referenced performer throughout this take. Whenever visible, including in the "
    "closing moments, <Subject 1> keeps the face, build, age and outfit from the same reference."
)
CAST_LINE = (
    "Cast order: <Subject 1> (first), <Subject 2> (second); "
    "each person keeps exactly their own reference identity."
)
BATTLE_SCALE = (
    "A river valley about two kilometres across; the two hosts stand on opposite banks, "
    "several hundred metres apart."
)
DISTANT_VANTAGE = (
    "These distances are facts of the scene: film them from a vantage far enough to hold them, "
    "with every body kept at its stated distance."
)


def _ref(label: str, use_as: ReferenceUse, asset_id: str, *, entity_id: str | None = None,
         role: str | None = None, asset_role: str | None = None) -> ReferenceManifestItem:
    return ReferenceManifestItem(
        label=label, asset_id=asset_id, sha256="a" * 64, storage_key=f"assets/{asset_id}",
        content_type="image/png", use_as=use_as, entity_id=entity_id, role=role, asset_role=asset_role,
    )


def _manifest(*, woman: bool = True, man: bool = True) -> list[ReferenceManifestItem]:
    """Two performers and the set, numbered in the order the request presents them."""
    refs: list[ReferenceManifestItem] = []
    if woman:
        refs.append(_ref("<Subject 1>", ReferenceUse.SUBJECT, "asset-w", entity_id=WOMAN, role="character"))
    if man:
        refs.append(_ref(f"<Subject {len(refs) + 1}>", ReferenceUse.SUBJECT, "asset-m",
                         entity_id=MAN, role="character"))
    refs.append(_ref(f"<Picture {len(refs) + 1}>", ReferenceUse.PICTURE, "asset-s",
                     role="scene_angle:front", asset_role="scene"))
    return refs


def _solo_block(posture: str = "standing at the window") -> ShotBlocking:
    return ShotBlocking(axis="group_1", placements=[
        CharacterPlacement(character=WOMAN, zone=FrameZone.CENTER_MG, facing=Facing.FACING_CAMERA, posture=posture),
    ])


def _duo_block() -> ShotBlocking:
    return ShotBlocking(axis="group_1", placements=[
        CharacterPlacement(character=WOMAN, zone=FrameZone.LEFT_MG, facing=Facing.FACING_RIGHT,
                           posture="seated at the wooden table"),
        CharacterPlacement(character=MAN, zone=FrameZone.RIGHT_MG, facing=Facing.FACING_LEFT, posture="standing"),
    ])


def _window(start: float, end: float, action: str, subjects: list[str] | None = None) -> TemporalBeat:
    return TemporalBeat(start_s=start, end_s=end, action=action, subjects=list(subjects or []))


def _shot(**overrides) -> ShotSpec:
    payload: dict = dict(
        story_beat="She waits by the window; he arrives.",
        duration_target_s=8.0,
        style_version_id="style-v1",
        characters=[WOMAN, MAN],
        camera={"shot_size": "medium_two_shot", "movement": "slow_push"},
        sound={"environment": "wind through the old paper window", "music_policy": "low_or_none"},
        blocking=_duo_block(),
    )
    payload.update(overrides)
    return ShotSpec(**payload)


def _solo_shot(windows: list[TemporalBeat], **overrides) -> ShotSpec:
    return _shot(characters=[WOMAN], blocking=_solo_block(), timeline=windows, **overrides)


def _battle_world() -> ShotWorld:
    """Two hosts on opposite banks of a valley, several hundred metres apart and not yet in contact."""
    return ShotWorld(
        scale=BATTLE_SCALE,
        landmarks=["the stone ford", "the eastern bluffs"],
        regions=[WorldRegion(id="western_bank", description="the grassy western bank"),
                 WorldRegion(id="eastern_bank", description="the far eastern bank")],
        formations=[
            WorldFormation(id="shield_wall", label="the defender shield wall", region_id="western_bank",
                           facing="east across the ford", extent="four ranks deep along the bank",
                           contact=ContactStage.UNENGAGED,
                           gaps=[FormationGap(target="raider_host", band=DistanceBand.VERY_FAR)]),
            WorldFormation(id="raider_host", label="the raider host", region_id="eastern_bank", facing="west",
                           contact=ContactStage.CLOSING,
                           gaps=[FormationGap(target="western_bank", band=DistanceBand.FAR),
                                 FormationGap(target="shield_wall", band=DistanceBand.UNKNOWN)]),
        ],
        actors=[WorldActor(character=WOMAN, region_id="western_bank",
                           position="on the upstream flank of the shield wall"),
                WorldActor(character=MAN, region_id="eastern_bank")],
    )


def _rich_shot() -> ShotSpec:
    """A shot carrying every fact 2.20.0 reads: a world, window performers and a sub-shot cast."""
    return _shot(
        world=_battle_world(),
        timeline=[
            _window(0, 4, "She waits on the bank with the shield wall behind her.", [WOMAN]),
            _window(4, 8, "He walks his horse along the far bank.", [MAN]),
        ],
        internal_cuts=[InternalCut(start_s=4.0, visual_description="A long view across the ford.", characters=[MAN])],
    )


def _without_new_facts(shot: ShotSpec) -> ShotSpec:
    """The same shot as a board would have frozen it before this round."""
    return shot.model_copy(update={
        "world": None,
        "timeline": [beat.model_copy(update={"subjects": []}) for beat in shot.timeline],
        "internal_cuts": [cut.model_copy(update={"characters": []}) for cut in shot.internal_cuts],
    })


def _compile(
    shot: ShotSpec,
    manifest: list[ReferenceManifestItem] | None = None,
    *,
    version: str = LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
    mode: GenerationMode = GenerationMode.REF2VA,
):
    return H3PromptCompiler().compile(
        spec=shot, style=_style_en(), manifest=_manifest() if manifest is None else manifest,
        project_language="English", mode_hint=mode, compiler_version=version,
    )


def _desc(shot: ShotSpec, **kwargs) -> str:
    return _compile(shot, **kwargs).sections["detailed_description"]


# --- Version and replay -----------------------------------------------------------------


def test_the_version_is_registered_and_219_becomes_a_released_version():
    assert LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION == "shine-h3-compiler/2.20.0"
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    assert V219 == "shine-h3-compiler/2.19.0"
    assert KNOWN_COMPILER_VERSIONS[-7:] == (
        V219,
        LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
        LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
        "shine-h3-compiler/2.22.0",
        "shine-h3-compiler/2.23.0",
        "shine-h3-compiler/2.24.0",
        COMPILER_VERSION,
    )
    assert LEGACY_2190_VERSIONS[-1] == V219
    assert LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION not in LEGACY_2190_VERSIONS
    for released in (LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
                     LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION, V219):
        assert released in LEGACY_2190_VERSIONS and released in KNOWN_COMPILER_VERSIONS


def test_compilation_stays_deterministic_and_labels_the_new_version():
    first, second = _compile(_rich_shot()), _compile(_rich_shot())
    assert (first.prompt, first.prompt_sha256, first.sections) == (
        second.prompt, second.prompt_sha256, second.sections,
    )
    assert first.compiler_version == "shine-h3-compiler/2.20.0"


@pytest.mark.parametrize("name", [
    "silent_duo", "dialogue_duo", "windows_without_performers", "legacy_cut_without_cast",
    "unbroken_solo_take", "world_without_distances",
])
def test_a_shot_without_the_new_facts_compiles_to_its_219_bytes(name):
    shot = {
        "silent_duo": _shot(),
        "dialogue_duo": _shot(dialogue=[DialogueLine(speaker_id=MAN, text="You came.", start_s=1.0, end_s=2.4)]),
        "windows_without_performers": _shot(character_tokens={"{{C1}}": WOMAN}, timeline=[
            _window(0, 3, "{{C1}} keeps her eyes on the ford."),
            _window(3, 8, "She folds the fan shut."),
        ]),
        "legacy_cut_without_cast": _shot(internal_cuts=[
            InternalCut(start_s=4.0, visual_description="A long view across the ford."),
        ]),
        # A single performer with windows that state nobody: nothing to anchor, nothing to add.
        "unbroken_solo_take": _solo_shot([
            _window(0, 4, "She waits at the window."), _window(4, 8, "She raises her gaze."),
        ]),
        "world_without_distances": _shot(world=ShotWorld(
            actors=[WorldActor(character=WOMAN, region_id="western_bank")],
        )),
    }[name]
    manifest = _manifest(man=False) if name == "unbroken_solo_take" else _manifest()
    assert _compile(shot, manifest).prompt == _compile(shot, manifest, version=V219).prompt


def test_older_versions_ignore_the_new_facts_and_keep_their_bytes():
    rich, bare = _rich_shot(), _without_new_facts(_rich_shot())
    for version in (V219, LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
                    LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION):
        released = _compile(rich, version=version)
        assert released.compiler_version == version
        assert released.prompt == _compile(bare, version=version).prompt
    released_text = _desc(rich, version=V219)
    for phrase in ("World scale:", "Fixed landmarks:", "Staging of", "the performer is", "a clean hard cut",
                   "the one referenced performer"):
        assert phrase not in released_text, phrase


def test_a_frozen_220_request_replays_byte_for_byte():
    compiled = _compile(_rich_shot())
    frozen = SimpleNamespace(
        compiler_version=compiled.compiler_version, shot_spec=_rich_shot(), style_snapshot=_style_en(),
        reference_manifest=_manifest(), generation_mode=GenerationMode.REF2VA, project_language="English",
        compiled_prompt=compiled.prompt, compiled_prompt_sections=compiled.sections,
        prompt_sha256=compiled.prompt_sha256, strategy=None,
    )
    replayed, variant = recompile_for_provenance(frozen)
    assert variant is None
    assert (replayed.prompt, replayed.prompt_sha256, replayed.sections) == (
        compiled.prompt, compiled.prompt_sha256, compiled.sections,
    )


def test_a_mode_other_than_ref2va_compiles_as_in_219():
    shot = _shot(characters=[], blocking=None, world=_battle_world())
    current, released = (_compile(shot, manifest=[], mode=GenerationMode.T2VA, version=version)
                         for version in (COMPILER_VERSION, V219))
    assert "World scale:" not in current.prompt
    assert current.prompt == released.prompt


# --- The world's own scale and distances ------------------------------------------------


def test_two_hosts_far_apart_are_filmed_at_their_stated_distance():
    desc = _desc(_shot(world=_battle_world(), camera={"shot_size": "Extreme wide shot"}))
    assert f"World scale: {BATTLE_SCALE}" in desc
    assert "Fixed landmarks: the stone ford; the eastern bluffs." in desc
    assert ("Staging of the defender shield wall: the grassy western bank, four ranks deep along the bank, "
            "facing east across the ford, very far from the raider host, not yet in contact.") in desc
    assert ("Staging of the raider host: the far eastern bank, facing west, far from the grassy western bank, "
            "closing the distance.") in desc
    assert DISTANT_VANTAGE in desc
    # Stated once, in the opening picture, right after the framing it constrains.
    assert desc.count("World scale:") == 1 and desc.count(DISTANT_VANTAGE) == 1
    assert desc.index("In frame:") < desc.index("World scale:")


def test_distant_formations_do_not_override_the_shots_close_framing():
    shot = _solo_shot(
        [_window(0, 8, "She looks past the river bank.", [WOMAN])],
        camera={"shot_size": "Close-up", "camera_setup": "single_focus"}, world=_battle_world(),
    )
    desc = _desc(shot, manifest=_manifest(man=False))
    assert "Close-up" in desc
    assert "through the last frame" in desc
    assert "off-screen space at its established distance" in desc
    assert "Staging of" not in desc
    assert "the raider host" not in desc
    assert DISTANT_VANTAGE not in desc


def test_bodies_in_contact_are_stated_without_a_distant_vantage():
    world = ShotWorld(
        scale="A nine-metre study.",
        regions=[WorldRegion(id="door", description="the great door"),
                 WorldRegion(id="table", description="the long table")],
        formations=[WorldFormation(
            id="guards", label="the guard line", region_id="door", extent="six men shoulder to shoulder",
            contact=ContactStage.ENGAGED,
            gaps=[FormationGap(target="table", band=DistanceBand.ADJACENT),
                  FormationGap(target="door", band=DistanceBand.MEDIUM)],
        )],
    )
    desc = _desc(_shot(world=world))
    # Each gap in the order the stage gave it.
    assert ("Staging of the guard line: the great door, six men shoulder to shoulder, within arm's reach of "
            "the long table, at medium range from the great door, in contact.") in desc
    assert DISTANT_VANTAGE not in desc


def test_a_stage_fact_that_is_not_english_or_cites_a_label_is_left_out():
    world = ShotWorld(
        scale="山谷宽约两公里。",
        landmarks=["the old well <Picture 9>"],
        formations=[WorldFormation(
            id="crowd", label="the market crowd <Subject 3>", extent="a hundred strong",
            gaps=[FormationGap(target="方井", band=DistanceBand.CLOSE)],
        )],
    )
    desc = _desc(_shot(world=world))
    assert "World scale:" not in desc
    assert "Fixed landmarks: the old well." in desc
    assert "Staging of the market crowd: a hundred strong." in desc
    for stray in ("<Picture 9>", "<Subject 3>", "方井"):
        assert stray not in desc, stray


def test_a_formation_without_anything_to_say_is_left_out():
    world = ShotWorld(formations=[WorldFormation(id="dust", gaps=[])])
    assert _compile(_shot(world=world)).prompt == _compile(_shot(world=world), version=V219).prompt


def test_a_placed_performer_is_also_said_to_stand_somewhere_in_the_world():
    world = ShotWorld(
        regions=[WorldRegion(id="door", description="the great door")],
        actors=[WorldActor(character=WOMAN, region_id="door", position="beside the lacquered door"),
                WorldActor(character=MAN, region_id="door")],
    )
    desc = _desc(_shot(world=world))
    assert "<Subject 1> is in the left midground," in desc
    assert ", seated at the wooden table, beside the lacquered door" in desc
    # With no position of their own, the fixed region they stand in says where.
    assert ", standing, in the great door." in desc
    released = _desc(_shot(world=world), version=V219)
    assert "beside the lacquered door" not in released and "in the great door" not in released


def test_a_world_position_the_posture_already_says_is_written_once():
    world = ShotWorld(actors=[WorldActor(character=WOMAN, position="beside the lacquered door")])
    shot = _shot(world=world, blocking=ShotBlocking(axis="group_1", placements=[
        CharacterPlacement(character=WOMAN, zone=FrameZone.LEFT_MG, facing=Facing.FACING_RIGHT,
                           posture="standing beside the lacquered door"),
        CharacterPlacement(character=MAN, zone=FrameZone.RIGHT_MG, facing=Facing.FACING_LEFT, posture="standing"),
    ]))
    assert _desc(shot).count("beside the lacquered door") == 1


def test_a_performer_the_shot_keeps_off_screen_is_not_put_in_frame():
    world = ShotWorld(
        regions=[WorldRegion(id="courtyard", description="the rain-filled courtyard")],
        actors=[WorldActor(character=MAN, region_id="courtyard", position="out in the rain-filled courtyard")],
    )
    shot = _shot(
        world=world,
        blocking=_solo_block(),
        timeline=[_window(0, 8, "She waits at the window, listening to the rain.", [WOMAN])],
    )
    desc = _desc(shot)
    in_frame = desc[desc.index("In frame:"):].split(". ")[0]
    assert in_frame.startswith("In frame: <Subject 1> is in the center midground,")
    assert "<Subject 2>" not in in_frame
    # Where the man waits is a fact of the world; it is the next shot's to show.
    assert "courtyard" not in desc


# --- Who performs each window -----------------------------------------------------------


def test_a_window_whose_words_use_a_pronoun_is_anchored_to_its_performer():
    shot = _shot(character_tokens={"{{C1}}": WOMAN}, timeline=[
        _window(0, 3, "{{C1}} keeps her eyes on the ford.", [WOMAN]),
        _window(3, 6, "She lowers her gaze and sets the fan down.", [WOMAN]),
        _window(6, 8, "He steps in from the rain.", [MAN]),
    ])
    desc = _desc(shot)
    assert "From 0.0s to 3.0s, <Subject 1> keeps her eyes on the ford." in desc
    assert "From 3.0s to 6.0s, the performer is <Subject 1>: She lowers her gaze and sets the fan down." in desc
    assert "From 6.0s to 8.0s, the performer is <Subject 2>: He steps in from the rain." in desc


def test_a_window_is_left_as_written_when_it_stages_nobody_or_already_names_everyone():
    shot = _shot(character_tokens={"{{C1}}": WOMAN, "{{C2}}": MAN}, timeline=[
        _window(0, 2, "Rain crawls down the paper window."),
        _window(2, 4, "{{C1}} and {{C2}} lock eyes across the table.", [WOMAN, MAN]),
        _window(4, 6, "{{C1}} looks up at him.", [WOMAN, MAN]),
        _window(6, 8, "The lamp gutters.", ["{{C1}}"]),
    ])
    desc = _desc(shot)
    assert "From 0.0s to 2.0s, Rain crawls down the paper window." in desc
    assert "From 2.0s to 4.0s, <Subject 1> and <Subject 2> lock eyes across the table." in desc
    assert "From 4.0s to 6.0s, the performers are <Subject 1> and <Subject 2>: <Subject 1> looks up at him." in desc
    # A token in the performer list resolves through the same token map as every other label.
    assert "From 6.0s to 8.0s, the performer is <Subject 1>: The lamp gutters." in desc


def test_a_performer_without_a_reference_label_is_left_to_the_words_alone():
    narrator = "旁白"
    shot = _shot(
        characters=[WOMAN, narrator], blocking=_solo_block(),
        timeline=[_window(0, 8, "She waits at the window.", [narrator])],
    )
    desc = _desc(shot, manifest=_manifest(man=False))
    assert "From 0.0s to 8.0s, She waits at the window." in desc
    assert "the performer is" not in desc
    assert SOLO not in desc


# --- One performer, one unbroken take ---------------------------------------------------


def test_one_performer_in_an_unbroken_take_stays_that_performer_to_the_last_window():
    desc = _desc(_solo_shot([
        _window(0, 2, "She stands at the window.", [WOMAN]),
        _window(2, 4, "Her hand closes on the folded fan.", [WOMAN]),
        _window(4, 6, "She turns her head toward the door.", [WOMAN]),
        _window(6, 8, "She raises her gaze, the fan in hand.", [WOMAN]),
    ]), manifest=_manifest(man=False))
    assert desc.count(SOLO) == 1
    assert desc.index(SOLO) < desc.index("From 0.0s")
    assert "From 6.0s to 8.0s, the performer is <Subject 1>: She raises her gaze, the fan in hand." in desc
    assert "[Shot 2]" not in desc
    assert "Cast order:" not in desc


def test_a_solo_performer_can_leave_the_frame_to_an_environment_window():
    shot = _solo_shot([
        _window(0, 5, "She walks out past the window.", [WOMAN]),
        _window(5, 8, "Rain crawls down the paper window in the empty room."),
    ])
    desc = _desc(shot, manifest=_manifest(man=False))
    assert SOLO in desc
    assert "From 5.0s to 8.0s, Rain crawls down the paper window in the empty room." in desc
    assert "every window" not in desc


def test_the_solo_sentence_yields_to_a_cast_list_or_to_the_cast_of_each_cut():
    duo = _shot(timeline=[_window(0, 8, "She waits at the window as he comes in.", [WOMAN, MAN])])
    assert CAST_LINE in _desc(duo) and SOLO not in _desc(duo)

    cut = _solo_shot(
        [_window(0, 4, "She waits at the window.", [WOMAN]), _window(4, 8, "Her eyes go to the door.", [WOMAN])],
        internal_cuts=[InternalCut(start_s=4.0, visual_description="A closer view of her face.", characters=[WOMAN])],
    )
    desc = _desc(cut, manifest=_manifest(man=False))
    assert SOLO not in desc
    assert ("[Shot 2] At 00:04.000, a clean hard cut: this picture shows only <Subject 1> from the cast. "
            "A closer view of her face.") in desc


# --- Who is in each picture after an in-shot cut ----------------------------------------


def test_a_woman_to_man_cut_says_who_is_in_each_picture():
    shot = _shot(
        blocking=_solo_block(),
        internal_cuts=[
            InternalCut(start_s=4.0, visual_description="A tighter view from the doorway.", characters=[MAN]),
        ],
        timeline=[_window(0, 4, "She waits at the window, the fan folded in her hand.", [WOMAN]),
                  _window(4, 8, "He steps in from the rain and stops.", [MAN])],
    )
    opening, later = _desc(shot).splitlines()
    assert opening.startswith("[Shot 1] ")
    assert "In frame: <Subject 1> is in the center midground" in opening
    assert ("From 0.0s to 4.0s, the performer is <Subject 1>: She waits at the window, the fan folded in her hand."
            in opening)
    # The opening picture names the man once, in the cast list; only the cut brings him into a picture.
    assert CAST_LINE in opening
    assert opening.replace(CAST_LINE, "").count("<Subject 2>") == 0
    assert later == (
        "[Shot 2] At 00:04.000, a clean hard cut: this picture shows only <Subject 2> from the cast. "
        "A tighter view from the doorway. From 4.0s to 8.0s, the performer is <Subject 2>: "
        "He steps in from the rain and stops."
    )


def test_every_internal_cut_states_its_own_cast():
    shot = _shot(internal_cuts=[
        InternalCut(start_s=3.0, visual_description="The doorway.", characters=[MAN]),
        InternalCut(start_s=6.0, visual_description="The two of them at the table.", characters=[WOMAN, MAN]),
    ])
    lines = _desc(shot).splitlines()
    assert len(lines) == 3
    assert lines[1] == (
        "[Shot 2] At 00:03.000, a clean hard cut: this picture shows only <Subject 2> from the cast. The doorway."
    )
    assert lines[2] == (
        "[Shot 3] At 00:06.000, a clean hard cut: this picture shows only <Subject 1> and <Subject 2> from the cast. "
        "The two of them at the table."
    )


# --- Nothing else about the prompt moves ------------------------------------------------


def test_speech_and_the_silence_contract_are_untouched():
    spoken = _rich_shot().model_copy(update={
        "dialogue": [DialogueLine(speaker_id=MAN, text="You came.", start_s=1.0, end_s=2.4)],
    })
    new, old = _compile(spoken), _compile(spoken, version=V219)
    line = r"At 00:01\.000, <Subject 2> \(S1\) says: <d>\[English\] You came\.</d>"
    assert re.search(line, new.prompt) and re.search(line, old.prompt)
    assert new.prompt.count("<d>") == old.prompt.count("<d>") == 1
    for section in ("subject_definitions", "summary", "retention_analysis", "overall_soundscape",
                    "non_diegetic_music"):
        assert new.sections[section] == old.sections[section], section

    silent_new, silent_old = _compile(_rich_shot()), _compile(_rich_shot(), version=V219)
    assert silent_new.prompt.count("<d>") == 0
    assert silent_new.sections["overall_soundscape"] == silent_old.sections["overall_soundscape"]
    assert "Performers act with closed mouths" in silent_new.sections["detailed_description"]


def test_the_new_sentences_raise_no_new_advisory_finding():
    shot = _rich_shot()

    def rules(compiled) -> set[str]:
        # Every label the request defines: its references and the picture slots they are presented in.
        defined = {ref.label for ref in _manifest()} | {f"<Picture {n}>" for n in range(1, 4)}
        return {finding["rule_id"] for finding in review_h3_prompt(
            compiled.prompt, compiled.sections, mode=compiled.mode.value, dialogue=shot.dialogue,
            duration_s=shot.duration_target_s, defined_labels=defined,
        )}

    new, old = rules(_compile(shot)), rules(_compile(shot, version=V219))
    assert old == set(), old
    assert new == old


def test_the_added_text_stays_short():
    shot = _rich_shot()
    added = len(_compile(shot).prompt) - len(_compile(_without_new_facts(shot)).prompt)
    assert 0 < added < 1500, added
