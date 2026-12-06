"""M1 of the physical-continuity round: the scene states its world, and the frame follows it.

Two armies that have not reached each other must not be pressed face to face
because a composition wanted both faces in one frame.  The board states the
world once (``scene_stage``), a shot states only what its beats change, and
the one verdict reads that: at a stated distance the true picture is a
foreground performer with the other side small and far behind, and the wrong
picture is the face-to-face set-up.  A board that states no world at all is
judged exactly as it was before these rules existed.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from shine.agents import continuity_engine as engine
from shine.agents import scene_director as director
from shine.agents.acting_director import (
    PreSpeechPlan,
    build_stage_b2_payload,
    stage_b2_performance_system_prompt,
)
from shine.agents.crew_salvage import parse_with_salvage
from shine.agents.scene_director import (
    SceneShotBoard,
    SceneSkeleton,
    landing_rows,
    scene_director_prompt,
    stage_a_skeleton_prompt,
    stage_b1_dp_blocking_prompt,
)
from shine.schemas import ContactStage, DistanceBand, ShotSpec, ShotWorld

pytestmark = pytest.mark.unit

SONG, JIN = "李嗣业", "安守忠"
TOKENS = {"{{C1}}": SONG, "{{C2}}": JIN}
CONTEXT = {"max_shot_seconds": 10.0, "continuity_predecessor": False, "character_tokens": TOKENS}
NEW_CODES = {"STAGING_COMPRESSES_DISTANCE", "FORMATION_DISTANCE_JUMP", "WORLD_FACT_UNRESOLVED"}


def _beat(text, characters):
    return {"beat_type": "action", "visible_action": text, "characters": list(characters), "spoken_lines": []}


def _scene(second="安守忠在金军阵前远远举刀。", third="李嗣业与安守忠隔着两阵遥遥对望。"):
    """Three beats: each commander at his own line, then the two facing each other."""
    return {"location": "香积寺外旷野", "beats": [
        _beat("宋金两军隔着原野遥遥对峙，李嗣业立于阵前。", [SONG]),
        _beat(second, [JIN]),
        _beat(third, [SONG, JIN]),
    ]}


def _stage(*, band="very_far", contact="unengaged", with_world=True):
    """The stated world of a valley with an army on each side of it."""
    stage = {
        "layout_summary": "A wide valley lies between a western ridge and an eastern plain.",
        "landmarks": ["the old watchtower", "the dry riverbed"],
        "actors": [
            {"character": SONG, "world_zone": "at the front of the Song ranks", "faces_target": JIN,
             "stance": "standing"},
            {"character": JIN, "world_zone": "at the front of the Jin ranks", "faces_target": SONG,
             "stance": "standing"},
        ],
        "extras_ecology": "Two armies stand on opposite sides of the valley.",
    }
    if not with_world:
        return stage
    stage.update({
        "scale": "A valley several hundred paces across lies between the two armies.",
        "regions": [
            {"id": "west_ridge", "description": "the western ridge, the Song side"},
            {"id": "east_plain", "description": "the eastern plain, the Jin side"},
        ],
        "formations": [
            {"id": "song_army", "label": "the Song army", "region_id": "west_ridge", "facing": "east_plain",
             "extent": "ranks a thousand deep", "contact": contact,
             "gaps": [{"target": "jin_army", "band": band, "note": "the valley between"}]},
            {"id": "jin_army", "label": "the Jin army", "region_id": "east_plain", "facing": "west_ridge",
             "extent": "ranks a thousand deep", "contact": contact,
             "gaps": [{"target": "song_army", "band": band}]},
        ],
    })
    for actor, region, formation in zip(stage["actors"], ("west_ridge", "east_plain"),
                                        ("song_army", "jin_army"), strict=True):
        actor.update(region_id=region, formation_id=formation)
    return stage


def _placement(name, zone, facing):
    return {"character": name, "zone": zone, "facing": facing, "posture": "standing", "props": []}


def _visual(placements):
    """Prose that names exactly the people placed: one performer is never written as two."""
    tokens = {name: token for token, name in TOKENS.items()}
    named = [tokens.get(p["character"], p["character"]) for p in placements]
    if len(named) == 1:
        return f"{named[0]} stands at the line, looking across the open valley."
    return f"{' and '.join(named)} face each other across the open valley."


def _shot(key, beats, placements, setup, *, scene_angle="front", shot_size="Wide shot", visual=None,
          motivation="match_on_action", formation_states=()):
    return {
        "id": key, "beat_ids": list(beats), "duration_s": 6.0,
        "visual_description": visual or _visual(placements),
        "asset_ids": [], "location": "香积寺外旷野", "dialogue": [],
        "camera": {
            "composition": "Both commanders small in a wide frame with the valley between them",
            "shot_size": shot_size, "angle": "High angle", "lens": "35mm anamorphic", "move": "static",
            "motive": "", "movement": "The camera holds still.", "lighting": "Overcast daylight",
            "camera_setup": setup, "scene_angle": scene_angle, "camera_height": "high_angle",
        },
        "ambience": "Wind over dry grass and distant armour", "music": "none",
        "blocking": {"axis": "valley_axis", "placements": list(placements)},
        "environment": {"depth": "Open ground between two distant lines of spears", "light": "Grey daylight",
                        "micro_motion": "Banners stirring"},
        "timeline": [{"start_s": 0.0, "end_s": 6.0, "action": "Both ranks hold their ground.",
                      "expression": "Jaw set.", "camera": "The camera holds still."}],
        "entry_state": "Two distant lines across a valley.", "exit_state": "Neither line has moved.",
        "transition_motivation": motivation, "handoff_cue": "", "internal_cuts": [],
        "formation_states": list(formation_states),
    }


WIDE_BOTH = (_placement(SONG, "left_fg", "facing_right"), _placement(JIN, "right_bg", "facing_left"))
FLANK_BOTH = (_placement(SONG, "left_mg", "facing_right"), _placement(JIN, "right_mg", "facing_left"))


def _board(stage, third, *, second=None, second_states=(), second_motivation="match_on_action"):
    """Song line, Jin line, then ``third``; the second shot may move a formation."""
    return {
        "scene_stage": stage,
        "shots": [
            _shot("S1", ["B1"], [_placement(SONG, "left_mg", "facing_right")], "establishing_wide",
                  scene_angle="front"),
            _shot("S2", ["B2"], [_placement(JIN, "right_mg", "facing_left")], "single_focus",
                  scene_angle="reverse", shot_size="Close-up", motivation=second_motivation,
                  formation_states=second_states),
            third,
        ],
    }


def _codes(verdict):
    return {item["code"] for item in verdict.refusals}


def _review(board, scene, **kwargs):
    return engine.review_scene_board(board, scene, {**CONTEXT, **kwargs.pop("context", {})}, **kwargs)


# --- A distant stand-off ----------------------------------------------------------


def test_two_distant_armies_in_one_wide_frame_are_the_true_picture():
    board = _board(_stage(), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    verdict = _review(board, _scene())
    assert verdict.accepted, verdict.refusals
    assert "STAGING_BACK_TO_OPPONENT" not in _codes(verdict)


def test_the_same_picture_without_a_stated_world_keeps_the_old_false_depth_rule():
    # With no stated distance the engine cannot know the opponent belongs far
    # behind a foreground performer who faces the lens, so it refuses as before.
    near = (_placement(SONG, "left_fg", "three_quarter_right"), _placement(JIN, "right_bg", "facing_left"))
    board = _board(_stage(with_world=False), _shot("S3", ["B3"], near, "establishing_wide", scene_angle="left"))
    verdict = _review(board, _scene())
    assert verdict.accepted, verdict.refusals
    assert "STAGING_BACK_TO_OPPONENT" in {w["code"] for w in verdict.warnings}

    # With the distance stated, that same staging is what the world looks like.
    board["scene_stage"] = _stage()
    verdict = _review(board, _scene())
    assert "STAGING_BACK_TO_OPPONENT" not in _codes(verdict)
    assert not _codes(verdict) & NEW_CODES


@pytest.mark.parametrize("setup", ["flank_axis_two_shot", "dynamic_orbit"])
def test_a_frame_that_presses_distant_sides_face_to_face_is_refused_by_name(setup):
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, setup, scene_angle="left"))
    for stage in ("skeleton", "full"):
        verdict = _review(board, _scene(), stage=stage)
        refusal = next(item for item in verdict.refusals if item["code"] == "STAGING_COMPRESSES_DISTANCE")
        assert refusal["shot_id"] == "S3"
        assert refusal["camera_setup"] == setup
        assert refusal["characters"] == [SONG, JIN]
    # The retry is told to keep the world and move the camera out instead.
    note = engine.repair_note("STAGING_COMPRESSES_DISTANCE", verdict.refusals)
    assert "shot S3" in note and "establishing_wide" in note and "Never pull two sides together" in note


@pytest.mark.parametrize("setup, zone, facing, angle", [
    ("single_focus", "center_fg", "facing_right", "front"),
    ("reverse_focus", "center_fg", "facing_left", "reverse"),
    ("ots_focus", "left_fg", "back_to_camera", "left"),
])
def test_a_distant_side_keeps_its_own_close_and_over_the_shoulder_coverage(setup, zone, facing, angle):
    """Faces are supplied by separate shots; nobody is moved to supply them."""
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, setup, scene_angle=angle, shot_size="Close-up"))
    board["shots"][2]["blocking"]["placements"][0].update(zone=zone, facing=facing)
    verdict = _review(board, _scene())
    assert not _codes(verdict) & NEW_CODES, verdict.refusals


def test_switching_between_wide_and_close_never_changes_the_stated_distance():
    """Shot scale moves the camera; the frozen world of every shot reads the same."""
    stage = _stage()
    board = _board(stage, _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    board["shots"][1]["camera"]["shot_size"] = "Extreme wide shot"
    rows, verdict = landing_rows(board, _scene(), {"max_shot_seconds": 10.0, "character_tokens": TOKENS})
    assert verdict.accepted, verdict.refusals
    for row in rows:
        song, jin = row["world"]["formations"]
        assert song["gaps"] == [{"target": "jin_army", "band": "very_far"}]
        assert jin["gaps"] == []


# --- Closing the distance, and contact ---------------------------------------------


def test_a_charge_beat_lets_a_shot_move_a_formation_and_what_follows_may_be_face_to_face():
    charge = {"formation_id": "song_army", "region_id": "east_plain", "contact": "engaged",
              "gaps": [{"target": "jin_army", "band": "adjacent"}]}
    scene = _scene(second="宋军全线冲锋，杀入金军阵前。", third="李嗣业与安守忠短兵相接。")
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot", scene_angle="left"),
                   second_states=[charge])
    verdict = _review(board, scene)
    assert verdict.accepted, verdict.refusals
    assert not _codes(verdict) & NEW_CODES


def test_a_distance_that_jumps_without_a_beat_is_refused_by_name():
    jump = {"formation_id": "song_army", "gaps": [{"target": "jin_army", "band": "adjacent"}],
            "contact": "engaged"}
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "establishing_wide", scene_angle="left"),
                   second_states=[jump])
    for stage in ("skeleton", "full"):
        verdict = _review(board, _scene(), stage=stage)
        refusals = [item for item in verdict.refusals if item["code"] == "FORMATION_DISTANCE_JUMP"]
        # The distance and the contact stage are two facts; each one is named.
        assert {(item["shot_id"], item["from"], item["to"]) for item in refusals} == {
            ("S2", "very_far", "adjacent"), ("S2", "unengaged", "engaged")}
        contact = next(item for item in refusals if item["from"] == "unengaged")
        assert contact["detail"] == "contact_stage_changed_without_a_beat"
    note = engine.repair_note("FORMATION_DISTANCE_JUMP", verdict.refusals)
    assert "shot S2" in note and "song_army to jin_army" in note and "very_far -> adjacent" in note


def test_contact_itself_needs_a_beat_that_brings_the_sides_together():
    engage = {"formation_id": "song_army", "contact": "engaged"}
    still = _board(_stage(band="close"), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"), second_states=[engage])
    assert "FORMATION_DISTANCE_JUMP" in _codes(_review(still, _scene()))
    clash = _scene(second="两军前锋相撞，短兵相接。")
    assert "FORMATION_DISTANCE_JUMP" not in _codes(_review(still, clash))


def test_an_ellipsis_in_the_story_may_find_the_world_rearranged():
    jump = {"formation_id": "song_army", "gaps": [{"target": "jin_army", "band": "adjacent"}]}
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"),
                   second_states=[jump], second_motivation="time_or_space_jump")
    assert _review(board, _scene()).accepted, _review(board, _scene()).refusals


def test_bodies_in_contact_keep_the_false_depth_rule_and_the_face_to_face_set_ups():
    board = _board(_stage(band="adjacent", contact="engaged"),
                   _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    board["shots"][2]["blocking"]["placements"][0]["facing"] = "three_quarter_right"
    assert "STAGING_BACK_TO_OPPONENT" in _codes(_review(board, _scene()))
    board["shots"][2]["blocking"] = {"axis": "valley_axis", "placements": list(FLANK_BOTH)}
    board["shots"][2]["camera"]["camera_setup"] = "flank_axis_two_shot"
    verdict = _review(board, _scene())
    assert not _codes(verdict) & NEW_CODES


def test_a_unknown_or_unstated_distance_is_never_read_as_a_fact():
    for band in ("unknown", None):
        stage = _stage(band=band)
        board = _board(stage, _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot", scene_angle="left"))
        assert not _codes(_review(board, _scene())) & NEW_CODES


# --- What must keep passing -------------------------------------------------------


def test_an_ordinary_indoor_conversation_states_a_room_and_directs_as_before():
    scene = {"location": "钟表铺", "beats": [
        _beat("老周把怀表贴近耳边。", ["老周"]),
        _beat("客人把硬币按在柜台上。", ["客人"]),
        _beat("两人隔着柜台对视。", ["老周", "客人"]),
    ]}
    stage = {
        "layout_summary": "A narrow shop with a long wooden counter down its middle.",
        "scale": "A small shop a few paces across.",
        "regions": [{"id": "shop_floor", "description": "the whole shop floor"}],
        "landmarks": ["the wooden counter"],
        "actors": [{"character": "老周", "world_zone": "behind the counter", "stance": "standing",
                    "region_id": "shop_floor"},
                   {"character": "客人", "world_zone": "in front of the counter", "stance": "standing",
                    "region_id": "shop_floor"}],
    }
    two = (_placement("老周", "left_fg", "facing_right"), _placement("客人", "right_fg", "facing_left"))
    board = {"scene_stage": stage, "shots": [
        _shot("S1", ["B1"], [_placement("老周", "left_mg", "facing_right")], "single_focus", scene_angle="front"),
        _shot("S2", ["B2"], [_placement("客人", "right_mg", "facing_left")], "reverse_focus", scene_angle="reverse"),
        _shot("S3", ["B3"], two, "flank_axis_two_shot", scene_angle="left"),
    ]}
    for shot in board["shots"]:
        shot["location"] = "钟表铺"
    verdict = _review(board, scene)
    assert not _codes(verdict) & NEW_CODES, verdict.refusals


def test_a_power_the_story_grants_may_cross_a_stated_distance_when_the_beat_says_so():
    leap = {"formation_id": "song_army", "region_id": "east_plain",
            "gaps": [{"target": "jin_army", "band": "adjacent"}]}
    scene = _scene(second="李嗣业御剑掠至金军阵前，落在安守忠身前。")
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot", scene_angle="left"),
                   second_states=[leap])
    verdict = _review(board, scene)
    assert not _codes(verdict) & NEW_CODES, verdict.refusals


def test_a_board_that_states_no_world_is_judged_exactly_as_before():
    bare = {"shots": _board(_stage(with_world=False), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide"))["shots"]}
    before = _review(bare, _scene())
    assert not _codes(before) & NEW_CODES
    assert engine.shot_world_snapshot(None, bare["shots"], 2) is None
    rows, _ = landing_rows(bare, _scene(), {"max_shot_seconds": 10.0, "character_tokens": TOKENS})
    assert all("world" not in row for row in rows)


def test_the_per_shot_duration_ceiling_still_applies_with_a_stated_world():
    board = _board(_stage(), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    board["shots"][2]["duration_s"] = 11.0
    board["shots"][2]["timeline"][0]["end_s"] = 11.0
    assert "SHOT_DURATION_OVER_LIMIT" in _codes(_review(board, _scene()))


# --- The world holds together ------------------------------------------------------


@pytest.mark.parametrize("path, field, reference, mutate", [
    ("scene_stage.actors[李嗣业]", "region_id", "north_hill",
     lambda stage: stage["actors"][0].update(region_id="north_hill")),
    ("scene_stage.formations[song_army]", "region_id", "north_hill",
     lambda stage: stage["formations"][0].update(region_id="north_hill")),
    ("scene_stage.formations[song_army].gaps", "target", "mongol_army",
     lambda stage: stage["formations"][0]["gaps"][0].update(target="mongol_army")),
])
def test_a_reference_to_something_the_stage_never_defined_is_refused(path, field, reference, mutate):
    stage = _stage()
    mutate(stage)
    board = _board(stage, _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    verdict = _review(board, _scene())
    refusal = next(item for item in verdict.refusals if item["code"] == "WORLD_FACT_UNRESOLVED")
    # The refusal names the field inside the stage, not a shot: nothing here is the shot's doing.
    assert (refusal["path"], refusal["field"], refusal["reference"], refusal["shot_id"]) == (
        path, field, reference, "")
    # ``where`` says which part of the answer: the board itself, or the shot that wrote it.
    note = engine.repair_note("WORLD_FACT_UNRESOLVED", verdict.refusals)
    assert f"the board: {path}, {field}={reference}" in note


def test_a_shot_may_not_name_a_formation_the_stage_never_defined():
    board = _board(_stage(), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"),
                   second_states=[{"formation_id": "mongol_army", "contact": "engaged"}])
    refusal = next(item for item in _review(board, _scene()).refusals
                   if item["code"] == "WORLD_FACT_UNRESOLVED")
    assert refusal["shot_id"] == "S2" and refusal["reference"] == "mongol_army"
    assert refusal["path"] == "shots[1].formation_states[mongol_army]"
    note = engine.repair_note("WORLD_FACT_UNRESOLVED", [refusal])
    assert "shot S2: shots[1].formation_states[mongol_army], formation_id=mongol_army" in note


def test_prose_that_brings_distant_sides_within_reach_is_reported_not_refused():
    board = _board(_stage(), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left",
                                   visual="{{C1}} stands beside {{C2}} at the riverbed."))
    verdict = _review(board, _scene())
    assert verdict.accepted, verdict.refusals
    assert {"code": "PROSE_CONTRADICTS_DISTANCE", "shot_id": "S3", "cue": "stands beside"} in verdict.warnings


def test_the_stated_world_is_reduced_once_from_the_stage_and_the_beats():
    charge = {"formation_id": "song_army", "region_id": "east_plain", "contact": "engaged",
              "gaps": [{"target": "jin_army", "band": "adjacent"}]}
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"), second_states=[charge])
    shots = board["shots"]

    def song(upto):
        return engine.formation_states_at(board["scene_stage"], shots, upto)["song_army"]

    assert song(0).region_id == "west_ridge" and song(0).contact is engine.ContactStage.UNENGAGED
    assert song(0).gap_to("jin_army") is engine.DistanceBand.VERY_FAR
    assert song(1).gap_to("jin_army") is engine.DistanceBand.VERY_FAR
    assert song(2).region_id == "east_plain" and song(2).contact is engine.ContactStage.ENGAGED
    assert song(2).gap_to("jin_army") is engine.DistanceBand.ADJACENT
    # The other army did not move. Its distance to the first army is the same
    # relation, already recorded once on the first army.
    jin = engine.formation_states_at(board["scene_stage"], shots, 3)["jin_army"]
    assert jin.region_id == "east_plain" and jin.gap_to("song_army") is engine.DistanceBand.UNKNOWN
    assert jin.gap_to("west_ridge") is engine.DistanceBand.UNKNOWN
    assert engine.actor_world_positions(board["scene_stage"])[SONG] == ("west_ridge", "song_army")


def test_a_distance_update_from_either_side_changes_the_same_world_fact():
    advance = {"formation_id": "jin_army", "gaps": [{"target": "song_army", "band": "adjacent"}]}
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"), second_states=[advance])
    snapshot = engine.shot_world_snapshot(board["scene_stage"], board["shots"], 2)
    assert snapshot["formations"][0]["gaps"] == [{"target": "jin_army", "band": "adjacent"}]
    assert snapshot["formations"][1]["gaps"] == []


def test_conflicting_reciprocal_distances_are_refused_in_the_existing_board_verdict():
    stage = _stage()
    stage["formations"][1]["gaps"][0]["band"] = "adjacent"
    board = _board(stage, _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"))
    verdict = _review(board, _scene())
    assert any(item["code"] == "FORMATION_DISTANCE_JUMP"
               and item.get("detail") == "conflicting_distances_for_same_pair" for item in verdict.refusals)


def test_the_prompt_language_check_reads_the_stated_world():
    board = _board(_stage(), _shot("S3", ["B3"], WIDE_BOTH, "establishing_wide", scene_angle="left"))
    fields = dict(engine.english_prose_fields(board))
    assert fields["scene_stage.scale"].startswith("A valley")
    assert fields["scene_stage.regions[0].description"] == "the western ridge, the Song side"
    assert fields["scene_stage.formations[0].label"] == "the Song army"
    assert fields["scene_stage.formations[0].gaps[0].note"] == "the valley between"


# --- The landing freezes the world a shot opens on ---------------------------------


def test_the_landing_freezes_the_world_each_shot_opens_on_and_nothing_else():
    charge = {"formation_id": "song_army", "gaps": [{"target": "jin_army", "band": "adjacent"}]}
    scene = _scene(second="宋军全线冲锋，杀入金军阵前。")
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot", scene_angle="left"),
                   second_states=[charge])
    board["shots"][2]["blocking"]["placements"] = list(FLANK_BOTH)
    rows, verdict = landing_rows(board, scene, {"max_shot_seconds": 10.0, "character_tokens": TOKENS})
    assert verdict.accepted, verdict.refusals

    # The charge happens inside S2: S2 opens far apart and S3 opens in contact.
    def song_gap(row):
        return next(f for f in row["world"]["formations"] if f["id"] == "song_army")["gaps"][0]["band"]

    assert [song_gap(row) for row in rows] == ["very_far", "very_far", "adjacent"]
    assert rows[0]["world"]["scale"] == "A valley several hundred paces across lies between the two armies."
    assert rows[0]["world"]["landmarks"] == ["the old watchtower", "the dry riverbed"]
    # A performer in the frozen world carries where the stage has them and how
    # they stand as the shot opens — nothing the stage did not state.
    assert rows[0]["world"]["actors"][1] == {
        "character": JIN, "region_id": "east_plain", "formation_id": "jin_army",
        "position": "at the front of the Jin ranks", "posture": "standing", "facing": SONG}
    # A band never stated is not invented into the frozen world.
    jin = next(f for f in rows[0]["world"]["formations"] if f["id"] == "jin_army")
    assert jin["contact"] == "unengaged" and jin["gaps"] == []

    spec = ShotSpec(story_beat=rows[2]["visual"], duration_target_s=rows[2]["duration_s"],
                    characters=rows[2]["cast"], camera=rows[2]["camera"], world=rows[2]["world"])
    frozen = json.loads(spec.model_dump_json())
    assert frozen["world"] == ShotWorld.model_validate(rows[2]["world"]).model_dump(mode="json")
    assert ShotSpec.model_validate(frozen) == spec
    # A shot frozen before the world existed keeps its byte-identical spec and hash.
    legacy = json.loads(ShotSpec(story_beat="x", duration_target_s=6).model_dump_json())
    assert "world" not in legacy


# --- The directing contracts and prompts -------------------------------------------


def test_the_stage_reuses_the_landed_world_contracts_and_a_shot_states_only_changes():
    skeleton = SceneSkeleton.model_validate({
        "scene_stage": _stage(),
        "shots": [
            {"id": "S1", "beat_ids": ["B1"], "duration_s": 6.0, "camera_setup": "establishing_wide",
             "scene_angle": "front", "transition_motivation": "establishing_reset",
             "framed_characters": [SONG]},
            {"id": "S2", "beat_ids": ["B2"], "duration_s": 6.0, "camera_setup": "single_focus",
             "scene_angle": "reverse", "transition_motivation": "match_on_action",
             "framed_characters": [JIN],
             "formation_states": [{"formation_id": "song_army", "contact": "engaged",
                                   "gaps": [{"target": "jin_army", "band": "adjacent"}]}]},
        ],
    })
    stub, framed = director.skeleton_to_board_stub(skeleton, _scene(), {"max_shot_seconds": 10.0})
    assert framed == [[SONG], [JIN]]
    assert stub["shots"][0]["formation_states"] == []
    assert stub["shots"][1]["formation_states"][0]["formation_id"] == "song_army"
    assert stub["scene_stage"]["formations"][0]["id"] == "song_army"
    # Stage A owns the field: B-1 and B-2 may not write it.
    assert "formation_states" in director.STAGE_A_OWNED_FIELDS
    assert not {"formation_states"} & director.B1_OWNED_FIELDS
    assert not {"formation_states"} & director.B2_OWNED_FIELDS

    # The stage's own type is the one the landed shot freezes.
    stage_regions = director.SceneStage.model_fields["regions"].annotation.__args__[0]
    assert stage_regions is ShotWorld.model_fields["regions"].annotation.__args__[0]

    # A finished board carries what Stage A wrote through to the landing.
    board = _board(_stage(), _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot", scene_angle="left"))
    board["shots"][1]["formation_states"] = [{"formation_id": "song_army", "contact": "engaged"}]
    board["shots"][1]["beat_ids"] = ["B2"]
    parsed = parse_with_salvage(board, SceneShotBoard)[0]
    change = parsed.shots[1].formation_states[0]
    assert change.formation_id == "song_army" and change.contact is ContactStage.ENGAGED
    # What the shot left out stays empty: the reduction reads it from the stage.
    assert change.region_id == "" and change.gaps == []


def test_the_directing_prompts_teach_the_world_before_the_frame():
    full = scene_director_prompt(max_shot_seconds=10, continuity_predecessor=False, translation_supplied=False,
                                 narration_allowed=False)
    architect = stage_a_skeleton_prompt(max_shot_seconds=10, continuity_predecessor=False)
    dp = stage_b1_dp_blocking_prompt()
    performance = stage_b2_performance_system_prompt()

    # The three statements the round exists for, in the one prompt that directs a whole scene.
    assert "SCALE IS A FACT OF THE WORLD, STATED ONCE HERE" in full
    assert "The world decides the frame" in full
    assert "STAGING_COMPRESSES_DISTANCE" in full
    # The old axioms keep their names and gain their limit: bodies in contact.
    assert "FACE-TO-FACE STAGING AXIOM (for bodies that are in contact or within reach of each other)" in full
    assert "EPIC SCALE & THREE-PLANE DEPTH" in full
    assert "never a way to stack two opposing armies into one frame" in full
    assert "Faces may be unreadable at that distance" in full
    assert "a local duel never means the whole armies stand cheek by cheek" in full

    # Stage A fixes the world and each shot's spatial duty.
    assert "THE WORLD DECIDES THE FRAME" in architect
    assert "FORMATION_DISTANCE_JUMP" in architect
    assert "never invent a measured distance" in architect
    # B-1 frames it and keeps it fixed; B-2 performs inside it, in positive wording
    # (the performance prompts are the model's own model for how an action is written).
    assert "THE WORLD DECIDES THE FRAME" in dp
    assert "you never move a formation, change a distance" in dp
    assert "THE WORLD DECIDES THE ACTION" in performance
    assert "keeping every stated distance as stated" in performance
    assert "at the stated distance" in performance


def test_a_b1_b2_payload_carries_the_reduced_world_and_null_states_no_scale():
    stage = _stage()
    shots = _board(stage, _shot("S3", ["B3"], FLANK_BOTH, "flank_axis_two_shot"))["shots"]
    world = {s["id"]: engine.shot_world_snapshot(stage, shots, index) for index, s in enumerate(shots)}
    plan = PreSpeechPlan(0.0, 0.0, 0.0, "silent_shot", [])
    payload = build_stage_b2_payload(
        [(shots[2], plan, [])], narrative_spine={}, halo_context={},
        token_map=TOKENS, world_by_shot=world,
    )
    assert payload["shots"][0]["world"]["formations"][0]["id"] == "song_army"
    assert payload["shots"][0]["world"]["formations"][0]["gaps"] == [{"target": "jin_army", "band": "very_far"}]
    assert payload["shots"][0]["world"]["formations"][1]["gaps"] == []

    # The calling signature is unchanged for a caller that states no world.
    assert "world" not in build_stage_b2_payload(
        [(shots[2], plan, [])], narrative_spine={}, halo_context={}, token_map={},
    )["shots"][0]
    bare = build_stage_b2_payload(
        [(shots[2], plan, [])], narrative_spine={}, halo_context={}, token_map={}, world_by_shot={"S3": None},
    )
    assert "world" in bare["shots"][0] and bare["shots"][0]["world"] is None


def test_salvage_folds_a_world_id_to_one_spelling_and_repoints_every_reference():
    raw = {
        "scene_stage": {
            "layout_summary": "A valley between two ridges.",
            "regions": [{"id": "Western Ridge"}, {"id": "east_plain"}],
            "formations": [{"id": "Song Army", "region_id": "western ridge",
                            "gaps": [{"target": "East Plain", "band": "very_far"}]}],
            "actors": [{"character": SONG, "world_zone": "at the front", "region": "WESTERN-RIDGE",
                        "formation": "song army"}],
        },
        "shots": [{"id": "S1", "beat_ids": ["B1"], "duration_s": 6.0, "camera_setup": "establishing_wide",
                   "scene_angle": "front", "transition_motivation": "establishing_reset", "framed_characters": [SONG],
                   "formation_states": [{"formation_id": "Song Army", "region_id": "Western Ridge",
                                         "gaps": [{"target": "East Plain", "band": "adjacent"}]}]}],
    }
    skeleton, notes = parse_with_salvage(raw, SceneSkeleton)
    stage = skeleton.scene_stage
    assert [region.id for region in stage.regions] == ["western_ridge", "east_plain"]
    assert stage.formations[0].id == "song_army" and stage.formations[0].region_id == "western_ridge"
    assert stage.formations[0].gaps[0].target == "east_plain"
    assert stage.actors[0].region_id == "western_ridge" and stage.actors[0].formation_id == "song_army"
    change = skeleton.shots[0].formation_states[0]
    assert change.formation_id == "song_army" and change.region_id == "western_ridge"
    assert change.gaps[0].target == "east_plain"
    assert any("id_folded_to_western_ridge" in note for note in notes)


def test_salvage_never_invents_a_region_the_model_did_not_define():
    raw = {
        "scene_stage": {
            "layout_summary": "A valley between two ridges.",
            "actors": [{"character": SONG, "world_zone": "at the front", "region_id": "the_moon"}],
        },
        "shots": [{"id": "S1", "beat_ids": ["B1"], "duration_s": 6.0, "camera_setup": "establishing_wide",
                   "scene_angle": "front", "transition_motivation": "establishing_reset", "framed_characters": [SONG]}],
    }
    skeleton, notes = parse_with_salvage(raw, SceneSkeleton)
    # The id is left as the model wrote it, for the one verdict to refuse by name.
    assert skeleton.scene_stage.actors[0].region_id == "the_moon"
    assert not any("id_folded_to_" in note for note in notes)


def test_salvage_reads_a_distance_written_with_a_space_and_never_guesses_one_from_prose():
    def skeleton(band):
        return parse_with_salvage({
            "scene_stage": {
                "layout_summary": "A valley between two ridges.",
                "regions": [{"id": "west_ridge"}, {"id": "east_plain"}],
                "formations": [
                    {"id": "song_army", "region_id": "west_ridge", "contact": "Not-Engaged",
                     "gaps": [{"target": "jin_army", "band": band}]},
                    {"id": "jin_army", "region_id": "east_plain"},
                ],
            },
            "shots": [{"id": "S1", "beat_ids": ["B1"], "duration_s": 6.0, "camera_setup": "establishing_wide",
                       "scene_angle": "front", "transition_motivation": "establishing_reset",
                       "framed_characters": [SONG]}],
        }, SceneSkeleton)

    # The same band under another spelling is that band.
    for band in ("Very Far", "very-far", "  VERY_FAR "):
        parsed, notes = skeleton(band)
        assert parsed.scene_stage.formations[0].gaps[0].band is DistanceBand.VERY_FAR, band
        assert parsed.scene_stage.formations[0].contact is ContactStage.UNENGAGED
        assert "$.scene_stage.formations[0].contact:spelled_as_unengaged" in notes

    # A distance the contract does not know is refused, not read as a near one.
    with pytest.raises(ValidationError):
        skeleton("far apart")
