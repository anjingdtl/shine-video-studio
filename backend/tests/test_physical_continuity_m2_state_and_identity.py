"""M2 of the physical-continuity round: who is where, and who is in each picture.

A performer the frame drops does not stop existing.  The stage states where
everyone starts, a shot states only what it changes (``blocking.state_changes``),
and the one reduction in the engine says where everyone is at any moment — so
the shot that brings a performer back finds them seated, dismounted or
empty-handed exactly as the shots before left them.

Who is in a picture is stated too: the opening picture by its placements, a
picture after an internal cut by the cut's own ``characters``, and every
performance window by its ``subjects``.  The same verdict reads all of it per
picture, so a woman who is alone in a shot stays one woman to its last second,
a lawful cut from her to a man is read as two pictures, and nobody turns into
somebody else at a cut.

A record frozen before these fields existed round-trips unchanged: every new
field is optional, is omitted when empty, and adds no key.  A cut that carries
no cast leaves its later picture the whole shot's cast, as every picture was
read before.
"""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from shine.agents import acting_director as acting
from shine.agents import continuity_engine as engine
from shine.agents import scene_director as director
from shine.agents.acting_director import build_stage_b2_payload, stage_b2_performance_system_prompt
from shine.agents.crew_salvage import parse_with_salvage
from shine.agents.scene_director import (
    DPBlockingGroupPatch,
    SceneShotBoard,
    SceneSkeleton,
    scene_director_prompt,
    skeleton_to_board_stub,
    stage_a_skeleton_prompt,
    stage_b1_dp_blocking_prompt,
)
from shine.schemas import ShotSpec, ShotWorld

pytestmark = pytest.mark.unit

NING, YAN, XIAO = "宁采臣", "燕赤霞", "聂小倩"
C1, C2, C3 = "{{C1}}", "{{C2}}", "{{C3}}"
TOKENS = {C1: NING, C2: YAN, C3: XIAO}
PLACE = "兰若寺茶房"
SEATED = "seated at the wooden table"
CTX = {"max_shot_seconds": 10.0, "continuity_predecessor": False, "character_tokens": TOKENS}
NEW_CODES = {"SUBSHOT_CAST_NOT_IN_CAST", "WINDOW_SUBJECT_NOT_VISIBLE", "PHYSICAL_STATE_INVALID"}


def _line(speaker, text):
    return {"speaker": speaker, "text": text}


def _beat(kind, action, characters, lines=(), *, energy=None):
    beat = {"beat_type": kind, "visible_action": action, "characters": list(characters),
            "spoken_lines": list(lines)}
    if energy:
        beat["beat_energy"] = energy
    return beat


def _two_person_scene():
    """Two men talk across a table; each beat names who may stand in its shot."""
    return {"location": PLACE, "beats": [
        _beat("dialogue_exchange", "宁采臣与燕赤霞围坐木桌前对谈。", [NING, YAN], [_line(NING, "此地不宜久留。")]),
        _beat("dialogue_exchange", "燕赤霞低声回应。", [NING, YAN], [_line(YAN, "且看天亮前如何。")]),
        _beat("action", "两人一同望向门口。", [NING, YAN]),
    ]}


def _four_beat_scene():
    scene = _two_person_scene()
    scene["beats"].append(_beat("reaction", "宁采臣神色一紧。", [NING, YAN]))
    return scene


def _silent_scene(last="两人并肩立于阶前。", middle="宁采臣独自望向窗外。"):
    """The same two men and nobody speaking: a board for props, posts and horses."""
    return {"location": PLACE, "beats": [
        _beat("action", "宁采臣与燕赤霞在室中相候。", [NING, YAN]),
        _beat("action", middle, [NING]),
        _beat("action", last, [NING, YAN]),
    ]}


def _three_person_scene():
    """A woman alone in the doorway, a man at the table: the cast of every identity case."""
    return {"location": PLACE, "beats": [
        _beat("action", "聂小倩独立门前，望着桌边的灯火。", [XIAO], [_line(XIAO, "灯还亮着。")]),
        _beat("dialogue_exchange", "宁采臣在桌边应声。", [NING], [_line(NING, "是谁在外？")]),
        _beat("action", "聂小倩与宁采臣隔门相望。", [XIAO, NING]),
        _beat("action", "聂小倩与宁采臣同处一室。", [XIAO, NING]),
    ]}


def _stage(*, ning=SEATED, yan=SEATED, xiao=None, regions=(), crowd="", layout=None):
    """The stage's opening facts; ``regions`` gives the world fixed areas to move between."""
    actors = [
        {"character": NING, "world_zone": "at the near side of the wooden table", "faces_target": YAN,
         "stance": ning},
        {"character": YAN, "world_zone": "at the far side of the wooden table", "faces_target": NING,
         "stance": yan},
    ]
    if xiao is not None:
        actors.append({"character": XIAO, "world_zone": "in the doorway", "faces_target": NING, "stance": xiao})
    row = {"layout_summary": layout or
           "A chamber centred on a long wooden table; the door stands in the south wall.",
           "actors": actors, "extras_ecology": crowd}
    if regions:
        row["regions"] = [{"id": name, "description": desc} for name, desc in regions]
        for actor in actors[:2]:
            actor["region_id"] = regions[0][0]
    return row


TABLE_AND_DOOR = (("table_side", "the floor around the wooden table"), ("doorway", "the south doorway"))


def _placement(who, zone, facing, *, posture=SEATED, gaze=None, prop_state=None, props=()):
    row = {"character": who, "zone": zone, "facing": facing, "posture": posture, "props": list(props)}
    if gaze:
        row["gaze_target"] = gaze
    if prop_state:
        row["prop_state"] = prop_state
    return row


def _at_table(**overrides):
    """The two-shot: Ning on the left, Yan on the right, both seated; ``ning=``/``yan=`` override."""
    return [
        _placement(NING, gaze=C2, **{"zone": "left_mg", "facing": "facing_right", **overrides.get("ning", {})}),
        _placement(YAN, gaze=C1, **{"zone": "right_mg", "facing": "facing_left", **overrides.get("yan", {})}),
    ]


def _yan_alone_placement(**overrides):
    return [_placement(YAN, "center_fg", "three_quarter_left", gaze=C1, **overrides)]


def _window(start, end, action, *, subjects=(), expression="Steady eyes."):
    row = {"start_s": start, "end_s": end, "action": action, "expression": expression,
           "camera": "The camera holds still."}
    if subjects:
        row["subjects"] = list(subjects)
    return row


def _shot(key, beats, *, placements=None, visual=None, dialogue=(), windows=None, duration=5.0,
          motivation="shot_reverse_shot", scene_angle="front", setup="single_focus", focus=C1,
          entry=None, exit_=None, changes=(), cuts=(), size="MS", composition=None, angle="Eye level",
          location=PLACE):
    """One shot of the chamber.  What is left out is the calm two-shot at the table."""
    placements = _at_table() if placements is None else placements
    visual = visual or f"{C1} and {C2} sit across the wooden table."
    entry = entry or f"{C1} is {SEATED}."
    exit_ = exit_ or f"{C1} remains {SEATED}."
    if windows is None:
        windows = [_window(0.0, duration, f"{C1} holds steady at the wooden table.",
                           subjects=[C1] if len(placements) == 1 else [C1, C2])]
    blocking = {"axis": "group_1", "placements": list(placements)}
    if changes:
        blocking["state_changes"] = list(changes)
    return {
        "id": key, "beat_ids": list(beats), "duration_s": duration, "visual_description": visual,
        "asset_ids": [], "location": location, "dialogue": list(dialogue),
        "camera": {
            "composition": composition or "Medium shot across the wooden table.", "shot_size": size,
            "angle": angle, "lens": "50mm", "move": "static", "motive": "",
            "movement": "The camera holds still.", "lighting": "Warm oil lamp glow",
            "camera_setup": setup, "focus_subject": focus, "scene_angle": scene_angle,
        },
        "ambience": "Steady rain outside.", "music": "none", "blocking": blocking,
        "environment": {"depth": "Wooden table in midground, dark walls behind.", "light": "Warm oil lamp glow",
                        "micro_motion": "Lamp flame flickers gently."},
        "timeline": list(windows),
        "entry_state": entry, "exit_state": exit_, "transition_motivation": motivation,
        "handoff_cue": "cut across the table", "internal_cuts": list(cuts), "formation_states": [],
    }


def _change(who, posture=None, *, start=0.0, end=1.0, to=None, from_=None, prop_state=None, movement=None):
    """One structured change; only the fields it states are written."""
    row = {"subject": who, "start_s": start, "end_s": end}
    if from_:
        row["from_position"] = from_
    if to:
        row["to_position"] = to
    if posture:
        row["posture"] = posture
    if prop_state:
        row["prop_state"] = prop_state
    if movement:
        row["movement"] = movement
    return row


def _opening(key="S1", *, changes=(), ning_state=None, ning_props=None, exit_=None):
    """Shot 1: both men at the table, Ning speaking."""
    held = {"prop_state": ning_state, "props": ning_props or []} if (ning_state or ning_props) else {}
    return _shot(key, ["B1"], placements=_at_table(ning=held), dialogue=[
        {"speaker_id": NING, "text": "此地不宜久留。", "start_s": 0.8, "end_s": 2.8}],
        windows=[_window(0.0, 5.0, f"{C1} speaks without leaving the wooden table.", subjects=[C1, C2])],
        motivation="establishing_reset", changes=changes, exit_=exit_,
    )


def _close_on_yan(key="S2", *, changes=(), action=None, exit_=None, prop_state=None):
    """Shot 2: Yan alone answers; Ning is off-screen the whole time."""
    return _shot(
        key, ["B2"], placements=_yan_alone_placement(**({"prop_state": prop_state} if prop_state else {})),
        visual=f"{C2} answers across the empty near side of the table.",
        dialogue=[{"speaker_id": YAN, "text": "且看天亮前如何。", "start_s": 0.8, "end_s": 2.8}],
        windows=[_window(0.0, 5.0, action or f"{C2} keeps {SEATED}.", subjects=[C2])],
        motivation="shot_reverse_shot", scene_angle="reverse", setup="reverse_focus", focus=C2,
        entry=f"{C2} is {SEATED}.", exit_=exit_ or f"{C2} stays {SEATED}.", changes=changes,
    )


def _wide_again(key="S3", beat="B3", *, ning_posture=SEATED, ning_props=None, ning_state=None,
                yan_posture=SEATED, yan_state=None, angle="left", setup="single_focus", changes=(),
                motivation="eyeline_match", **extra):
    """The two-shot again, and Ning is back in the picture as he is written."""
    placements = _at_table(
        ning={"posture": ning_posture, "props": ning_props or [],
              **({"prop_state": ning_state} if ning_state else {})},
        yan={"posture": yan_posture, **({"prop_state": yan_state} if yan_state else {})},
    )
    return _shot(
        key, [beat], placements=placements, motivation=motivation, scene_angle=angle, setup=setup,
        size="MS", windows=[_window(0.0, 5.0, f"{C1} and {C2} look toward the door.",
                                    subjects=[C1, C2])],
        entry=f"{C1} is {ning_posture}.", exit_=f"{C1} stays {ning_posture}.", changes=changes, **extra,
    )


def _codes(verdict):
    return {item["code"] for item in verdict.refusals}


def _refusals(verdict, code):
    return [item for item in verdict.refusals if item["code"] == code]


def _review(shots, scene=None, *, stage=None, **context):
    board = {"shots": shots}
    if stage is not None:
        board["scene_stage"] = stage
    return engine.review_scene_board(board, scene or _two_person_scene(), {**CTX, **context})


def _landed(row, token_map=None):
    """A landing row as the shot ledger freezes it, the way ``apply_camera`` writes it."""
    return ShotSpec(
        story_beat=row["visual"], duration_target_s=row["duration_s"], characters=list(row["cast"]),
        dialogue=list(row["dialogue"]), camera=dict(row["camera"]), sound={}, internal_cuts=list(row["internal_cuts"]),
        location_id=row["location"] or None, transition_motivation=row["motivation"] or None,
        blocking=row["blocking"], environment=row["environment"], timeline=list(row["timeline"]),
        entry_state=row["entry_state"], exit_state=row["exit_state"],
        **({"world": row["world"]} if row.get("world") else {}),
        **({"character_tokens": token_map} if token_map else {}),
    )


# --- The reduction: where everyone is ------------------------------------------------


def _ning_at(board, upto, *, stage=None, previous=None):
    return engine.actor_states_at(stage or _stage(), board, upto, previous=previous, token_map=TOKENS)[NING]


def test_a_performer_the_frame_dropped_is_still_where_the_shots_left_them():
    board = [_opening(), _close_on_yan(), _wide_again()]
    # Before anything: the stage's own fact, and nobody's change has touched it.
    assert _ning_at(board, 0).posture == "seated"
    assert _ning_at(board, 0).posture_stated_in == engine.STATED_IN_STAGE
    # Shot 2 never shows him and nothing says he moved: he is where shot 1 left him.
    settled = _ning_at(board, 2)
    assert settled.posture == "seated" and settled.posture_stated_in == engine.STATED_IN_STAGE
    assert settled.position == "at the near side of the wooden table" and settled.facing == YAN


def test_a_structured_change_moves_a_performer_and_the_next_shot_finds_them_there():
    stage = _stage(regions=TABLE_AND_DOOR)
    board = [_opening(), _close_on_yan(changes=[
        _change(NING, "standing", from_="table_side", to="doorway", end=3.0, movement="rises and walks to the door"),
    ]), _wide_again()]
    assert _ning_at(board, 1, stage=stage).region_id == "table_side"
    moved = _ning_at(board, 2, stage=stage)
    assert (moved.posture, moved.position, moved.region_id) == ("standing", "doorway", "doorway")
    assert moved.posture_stated_in == 1          # shot 2's change, off-screen or not
    assert _ning_at(board, 3, stage=stage) == moved   # shot 3 states no change of its own


def test_a_position_no_region_declares_moves_the_performer_and_leaves_their_region_alone():
    board = [_opening(), _close_on_yan(changes=[_change(NING, to="beside the south window")])]
    moved = _ning_at(board, 2)
    assert moved.position == "beside the south window" and moved.region_id == ""
    assert moved.posture == "seated"             # a change writes only the fields it states


def test_nothing_is_read_from_prose():
    told = _close_on_yan(action=f"{C2} watches {C1} rise, lay down his fan and leave the table.")
    ning = _ning_at([_opening(), told, _wide_again()], 2)
    assert ning.posture == "seated" and ning.position == "at the near side of the wooden table"


def test_a_jump_in_time_forgets_how_bodies_stood_and_keeps_where_they_belong():
    stage = _stage(regions=TABLE_AND_DOOR)
    moved = _opening(changes=[_change(NING, "standing", from_="table_side", to="doorway")])
    jumped = {**_close_on_yan("S2"), "transition_motivation": "time_or_space_jump"}
    ning = _ning_at([moved, jumped], 2, stage=stage)
    # The world may be rearranged across a jump; only where he belongs survives it.
    assert (ning.region_id, ning.posture, ning.position) == ("doorway", "", "")
    assert ning.posture_stated_in == engine.STATED_IN_STAGE


def test_a_change_of_place_is_a_jump():
    stage = _stage(regions=TABLE_AND_DOOR)
    moved = _opening(changes=[_change(NING, "standing", from_="table_side", to="doorway")])
    elsewhere = {**_close_on_yan("S2"), "location": "兰若寺外院"}
    ning = _ning_at([moved, elsewhere], 2, stage=stage)
    assert (ning.region_id, ning.posture) == ("doorway", "")


def test_the_shot_before_the_board_is_where_its_world_and_changes_left_everyone():
    previous = {
        "id": "P1", "location": PLACE,
        "world": {"actors": [
            {"character": NING, "position": "at the near side of the wooden table", "posture": "seated",
             "facing": YAN, "prop_state": "held"},
            {"character": YAN, "position": "at the far side of the wooden table", "posture": "seated"},
        ]},
        "blocking": {"axis": "group_1", "placements": [], "state_changes": [
            _change(NING, "standing", to="the south doorway", end=2.0),
        ]},
    }
    settled = engine.previous_actor_states(previous)
    assert (settled[NING].posture, settled[NING].position, settled[NING].prop_state) == (
        "standing", "the south doorway", "held",
    )
    assert settled[NING].posture_stated_in == engine.STATED_IN_PREVIOUS
    assert settled[NING].prop_stated_in == engine.STATED_IN_STAGE
    assert settled[YAN].prop_state == "" and settled[YAN].prop_stated_in == engine.STATED_IN_STAGE
    # The board's first shot opens on that, not on the stage's older 'seated'.
    opening = _ning_at([_wide_again("S1", "B3")], 0, previous=previous)
    assert opening.posture == "standing" and opening.position == "the south doorway"


def test_a_shot_frozen_before_it_carried_a_world_answers_nothing():
    previous = {"id": "P1", "location": PLACE, "blocking": {"axis": "group_1", "placements": [
        _placement(NING, "left_mg", "facing_right", posture="standing beside the wooden table"),
    ]}}
    assert engine.previous_actor_states(previous) == {}
    assert engine.previous_actor_states({"id": "P1", "world": None}) == {}
    assert engine.previous_actor_states(None) == {}
    # With nothing carried, the board's first shot opens on the stage as it always did.
    assert _ning_at([_wide_again("S1", "B3")], 0, previous=previous).posture == "seated"


def test_the_landing_snapshot_carries_every_stated_performer_with_their_state():
    board = [_opening(), _close_on_yan(changes=[_change(NING, "standing")]), _wide_again()]
    third = engine.shot_world_snapshot(_stage(regions=TABLE_AND_DOOR), board, 2, token_map=TOKENS)
    actors = {actor["character"]: actor for actor in third["actors"]}
    assert actors[NING] == {"character": NING, "region_id": "table_side",
                            "position": "at the near side of the wooden table",
                            "posture": "standing", "facing": YAN}
    assert actors[YAN] == {"character": YAN, "region_id": "table_side",
                           "position": "at the far side of the wooden table",
                           "posture": "seated", "facing": NING}
    assert "prop_state" not in actors[NING]     # a fact nobody stated is omitted, never written empty
    # A board that states no world still lands exactly as it did before.
    assert engine.shot_world_snapshot(_stage(), board, 2, token_map=TOKENS) is None


def test_a_placements_opening_declaration_supplies_only_what_nobody_stated():
    bare = {**_stage(), "actors": [{"character": NING, "stance": SEATED}, {"character": YAN}]}
    board = [_opening(), _close_on_yan(), _wide_again()]
    # The stage said nothing about Yan: the first placement that does supplies it.
    first = engine.actor_states_at(bare, board, 1, token_map=TOKENS)[YAN]
    assert first.posture == "seated" and first.posture_stated_in == engine.STATED_IN_STAGE
    # A supply, not a fact: a shot's own change still has the later word.
    board[1]["blocking"]["state_changes"] = [_change(YAN, "standing")]
    assert engine.actor_states_at(bare, board, 2, token_map=TOKENS)[YAN].posture == "standing"
    # A stage fact is never displaced by what a placement merely repeats differently.
    stated = engine.actor_states_at(
        _stage(), [_wide_again("S1", "B3", yan_posture="standing beside the wooden table")], 1, token_map=TOKENS,
    )[YAN]
    assert stated.posture == "seated"


# --- A performer the frame dropped, brought back as the shots left them ---------------


STANDING = "standing beside the wooden table"
FAN = ["iron fan"]


def _prop_conflicts(verdict):
    return [(item["shot_id"], item.get("character"), item["detail"])
            for item in _refusals(verdict, "CROSS_SHOT_PROP_STATE_CONFLICT")]


def _posture_conflicts(verdict):
    return [(item["shot_id"], item["character"], item["previous_state"], item["opening_state"])
            for item in _refusals(verdict, "CROSS_SHOT_MOUNT_CONFLICT")]


def test_the_calm_board_passes_and_is_the_baseline_for_every_case_below():
    verdict = _review([_opening(), _close_on_yan(), _wide_again()])
    assert verdict.accepted, verdict.refusals
    assert [view.cast for view in verdict.views] == [[NING, YAN], [YAN], [NING, YAN]]


def test_a_man_who_stood_while_off_screen_is_found_on_his_feet_when_he_returns():
    rose = _close_on_yan(changes=[_change(NING, "standing", end=2.0)])
    back = _wide_again(ning_posture=STANDING)
    assert _review([_opening(), rose, back]).accepted

    # Without the change nobody said he stood: he is still seated, and standing is a jump.
    jumped = _review([_opening(), _close_on_yan(), back])
    assert not jumped.accepted
    assert _posture_conflicts(jumped) == [("S3", NING, "seated", "standing")]


def test_a_man_who_sat_while_off_screen_is_not_found_still_on_his_feet():
    opening = _opening(changes=[_change(NING, "standing", end=2.0)])
    opening["exit_state"] = f"{C1} stands beside the wooden table."
    sat = _close_on_yan(changes=[_change(NING, "seated", end=2.0)])
    assert _review([opening, sat, _wide_again()]).accepted        # back on the chair

    # Nobody said he sat: he is still on his feet, and seated is the jump.
    still_up = _wide_again(ning_posture=STANDING)
    assert _review([opening, _close_on_yan(), still_up]).accepted
    jumped = _review([opening, _close_on_yan(), _wide_again()])
    assert _posture_conflicts(jumped) == [("S3", NING, "standing", "seated")]


def test_a_fan_laid_down_off_screen_is_not_back_in_its_owner_s_hand():
    opening = _opening(ning_state="held", ning_props=FAN)
    laid = _close_on_yan(changes=[_change(NING, prop_state="planted_or_placed", end=2.0)])
    empty_handed = _wide_again(ning_props=[])
    assert _review([opening, laid, empty_handed]).accepted

    # The next shot may not simply find it in his hand again.
    in_hand = _wide_again(ning_state="held", ning_props=FAN)
    verdict = _review([opening, laid, in_hand])
    assert _prop_conflicts(verdict) == [("S3", NING, "planted_to_held_without_pull")]

    # Picking it up where the shot opens is the pickup itself; no prose has to spell it.
    picks_up = _wide_again(ning_state="held", ning_props=FAN, changes=[
        _change(NING, prop_state="held", start=0.0, end=1.0),
    ])
    assert _review([opening, laid, picks_up]).accepted

    # Where nobody said the fan moved, nothing is invented and nothing is refused.
    assert _review([opening, _close_on_yan(), in_hand]).accepted


def test_a_fan_picked_up_off_screen_is_in_its_owner_s_hand_when_he_returns():
    laid_down = _opening(ning_state="held", ning_props=FAN, changes=[
        _change(NING, prop_state="planted_or_placed", start=3.0, end=4.5),
    ])
    laid_down["exit_state"] = f"{C1} lays the iron fan flat on the wooden table."
    in_hand = _wide_again(ning_state="held", ning_props=FAN)
    off_screen = _close_on_yan(changes=[_change(NING, prop_state="held", start=0.0, end=2.0)])
    assert _review([laid_down, off_screen, in_hand]).accepted

    # Nobody said he took it up again: the fan is where he laid it.
    verdict = _review([laid_down, _close_on_yan(), in_hand])
    assert _prop_conflicts(verdict) == [("S3", NING, "planted_to_held_without_pull")]


def test_a_board_that_states_its_changes_only_in_prose_keeps_the_rule_it_always_had():
    """Nothing is refused that no structured fact proves: the old rule reads the shot before only."""
    prose_only = _opening(ning_state="held", ning_props=FAN)
    prose_only["exit_state"] = f"{C1} lays the iron fan flat on the wooden table."
    in_hand = _wide_again(ning_state="held", ning_props=FAN)
    assert _review([prose_only, _close_on_yan(), in_hand]).accepted
    # Next to the shot that laid it down, though, the old rule still holds.
    beside = _wide_again("S2", "B2", ning_state="held", ning_props=FAN, angle="reverse",
                         setup="reverse_focus", focus=C2, dialogue=[
                             {"speaker_id": YAN, "text": "且看天亮前如何。", "start_s": 0.8, "end_s": 2.8}])
    assert _prop_conflicts(_review([prose_only, beside], _two_person_scene())) == [
        ("S2", NING, "planted_to_held_without_pull"),
    ]


def _handover_board(*, off_screen_pickup):
    """Ning lays the watch down; Yan, off-screen, may take it; Yan holds it in the end."""
    first = _shot("S1", ["B1"], motivation="establishing_reset", scene_angle="front",
                  exit_="{{C1}} lays the watch flat on the wooden table.")
    first["blocking"]["placements"][0].update(prop_state="held", props=["silver pocket watch"])
    alone = _shot("S2", ["B2"], placements=[_placement(NING, "center_fg", "three_quarter_right", gaze=C2)],
                  visual=f"{C1} looks out of the window.", scene_angle="reverse", setup="reverse_focus",
                  entry=f"{C1} is {SEATED}.",
                  # The shot's own last words still see the watch on the table.
                  exit_="The silver watch rests on the wooden table.",
                  windows=[_window(0.0, 5.0, f"{C1} looks out of the window.", subjects=[C1])],
                  changes=[_change(YAN, prop_state="held", start=0.0, end=2.0)] if off_screen_pickup else [])
    last = _wide_again("S3", "B3", angle="left", yan_state="held")
    last["blocking"]["placements"][1]["props"] = ["silver pocket watch"]
    return [first, alone, last]


def test_a_watch_taken_off_screen_is_in_the_taker_s_hand_once_it_is_stated():
    """A shot-level 'on the table' used to refuse the hand that took it while out of frame."""
    stated = _review(_handover_board(off_screen_pickup=True), _silent_scene())
    assert stated.accepted, stated.refusals
    # With the taking unstated, the watch is still on the table as far as the board knows.
    silent = _review(_handover_board(off_screen_pickup=False), _silent_scene())
    assert _prop_conflicts(silent) == [("S3", YAN, "planted_to_held_without_pull")]



COURTYARD = "兰若寺外院"
MOUNTED = "mounted on a black warhorse"


def _courtyard_shots(*, first, last, change=()):
    """Ning on foot throughout; Yan is written ``first`` in shot 1 and ``last`` in shot 3.

    Shot 2 shows Ning alone, so whatever happens to Yan happens off-screen.
    """
    def pair(yan_posture):
        return [_placement(NING, "left_mg", "facing_right", posture=STANDING, gaze=C2),
                _placement(YAN, "right_mg", "facing_left", posture=yan_posture, gaze=C1)]

    def two(key, beat, *, posture, angle, **extra):
        return _shot(
            key, [beat], placements=pair(posture), scene_angle=angle,
            visual=f"{C1} and {C2} wait in the courtyard.", location=COURTYARD,
            entry=f"{C1} is {STANDING}.", exit_=f"{C1} stays {STANDING}.",
            windows=[_window(0.0, 5.0, f"{C1} and {C2} hold still in the courtyard.", subjects=[C1, C2])],
            **extra,
        )

    alone = _shot(
        "S2", ["B2"], scene_angle="reverse", setup="reverse_focus", location=COURTYARD,
        placements=[_placement(NING, "center_fg", "three_quarter_right", posture=STANDING, gaze=C2)],
        visual=f"{C1} stands alone in the courtyard.",
        entry=f"{C1} is {STANDING}.", exit_=f"{C1} stays {STANDING}.",
        windows=[_window(0.0, 5.0, f"{C1} holds still in the courtyard.", subjects=[C1])],
        changes=change,
    )
    return [
        two("S1", "B1", posture=first, angle="front", motivation="establishing_reset"),
        alone,
        two("S3", "B3", posture=last, angle="left", motivation="eyeline_match"),
    ]


def _courtyard_review(shots, *, yan_start):
    scene = _silent_scene(middle="宁采臣独自望向院门。")
    scene["location"] = COURTYARD
    stage = _stage(ning=STANDING, yan=yan_start,
                   layout="A walled courtyard; a flight of steps leads up to the hall.")
    return engine.review_scene_board({"scene_stage": stage, "shots": shots}, scene, CTX)


def test_a_rider_who_dismounted_off_screen_is_on_foot_when_he_returns():
    off_screen = [_change(YAN, "standing", end=3.0, movement="swings out of the saddle")]
    stated = _courtyard_shots(first=MOUNTED, last=STANDING, change=off_screen)
    assert _courtyard_review(stated, yan_start=MOUNTED).accepted

    # Nobody said he got down: a rider on foot in the next shot is a jump.
    silent = _courtyard_shots(first=MOUNTED, last=STANDING)
    verdict = _courtyard_review(silent, yan_start=MOUNTED)
    assert _posture_conflicts(verdict) == [("S3", YAN, "mounted", "standing")]


def test_a_man_who_mounted_off_screen_is_in_the_saddle_when_he_returns():
    off_screen = [_change(YAN, "mounted", end=3.0, movement="swings into the saddle")]
    stated = _courtyard_shots(first=STANDING, last=MOUNTED, change=off_screen)
    assert _courtyard_review(stated, yan_start=STANDING).accepted

    silent = _courtyard_shots(first=STANDING, last=MOUNTED)
    verdict = _courtyard_review(silent, yan_start=STANDING)
    assert _posture_conflicts(verdict) == [("S3", YAN, "standing", "mounted")]


# --- Which word is later: prose or a structured change --------------------------------


def _previous(*, world_actors=(), changes=(), exit_="", posture=None, prop_state=None):
    """The shot before the board, as the landing freezes one."""
    placement = _placement(NING, "left_mg", "facing_right", posture=posture or SEATED, gaze=C2)
    if prop_state:
        placement.update(prop_state=prop_state, props=FAN)
    return {
        "id": "P1", "location": PLACE, "exit_state": exit_, "timeline": [],
        "world": {"actors": list(world_actors)}, "blocking": {"axis": "group_1", "placements": [placement],
                                                             "state_changes": list(changes)},
    }


def _previous_ning(**state):
    return {"character": NING, "position": "at the near side of the wooden table", **state}


def test_what_the_shot_before_merely_placed_yields_to_what_its_prose_said():
    """The world a shot opens on is not how it ended: its own last words are."""
    laid = _previous(world_actors=[_previous_ning(posture="seated", prop_state="held")],
                     exit_="{{C1}} lays the iron fan flat on the wooden table.")
    in_hand = _wide_again("S1", "B1", ning_state="held", ning_props=FAN, angle="front",
                          motivation="establishing_reset")
    single = _silent_scene() | {"beats": [_silent_scene()["beats"][0]]}
    verdict = _review([in_hand], single, stage=_stage(), previous_shot=laid, continuity_predecessor=True)
    assert _prop_conflicts(verdict) == [("S1", NING, "planted_to_held_without_pull")]

    # Where that shot said nothing about the fan, where it opened is all that is known.
    quiet = _previous(world_actors=[_previous_ning(posture="seated", prop_state="held")])
    assert _review([in_hand], single, stage=_stage(), previous_shot=quiet,
                   continuity_predecessor=True).accepted


def test_what_the_shot_before_changed_in_structure_outranks_what_its_prose_implied():
    stood = _previous(world_actors=[_previous_ning(posture="seated")],
                      changes=[_change(NING, "standing", end=2.0)],
                      exit_="{{C1}} remains seated at the wooden table.")
    on_foot = _wide_again("S1", "B1", ning_posture=STANDING, angle="front", motivation="establishing_reset")
    single = _silent_scene() | {"beats": [_silent_scene()["beats"][0]]}
    assert _review([on_foot], single, stage=_stage(), previous_shot=stood,
                   continuity_predecessor=True).accepted

    # Its prose alone never put him on his feet: a seated man is how the next shot finds him.
    seated = _wide_again("S1", "B1", angle="front", motivation="establishing_reset")
    verdict = _review([seated], single, stage=_stage(), previous_shot=stood, continuity_predecessor=True)
    assert _posture_conflicts(verdict) == [("S1", NING, "standing", "seated")]


def test_prose_read_since_an_older_change_decides():
    """A change is the later word only until a shot says otherwise in prose."""
    rose = _opening(changes=[_change(NING, "standing", end=3.0)])
    rose["exit_state"] = f"{C1} stands beside the wooden table."
    sits_down = _shot("S2", ["B2"], dialogue=[
        {"speaker_id": YAN, "text": "且看天亮前如何。", "start_s": 0.8, "end_s": 2.8}],
        windows=[_window(0.0, 5.0, f"{C1} sits down back at the wooden table while {C2} answers.",
                         subjects=[C1, C2])],
        scene_angle="reverse", setup="reverse_focus", focus=C2,
        exit_=f"{C1} is {SEATED}.")
    sits_down["blocking"]["placements"][0]["posture"] = STANDING
    sits_down["entry_state"] = f"{C1} stands beside the wooden table."
    seated = _wide_again()
    assert _review([rose, sits_down, seated]).accepted

    # The stage's 'seated' and shot 1's 'standing' are both older than shot 2's prose.
    still_up = _wide_again(ning_posture=STANDING)
    verdict = _review([rose, sits_down, still_up])
    assert _posture_conflicts(verdict) == [("S3", NING, "seated", "standing")]


def test_a_performer_may_be_written_as_a_token_or_as_a_name():
    """The reduction speaks in cast names; a shot may write a performer either way."""
    by_name = [_opening(), _close_on_yan(changes=[_change(NING, "standing", end=2.0)]),
               _wide_again(ning_posture=STANDING)]
    assert _review(by_name).accepted

    by_token = copy.deepcopy(by_name)
    by_token[1]["blocking"]["state_changes"][0]["subject"] = C1
    for shot in by_token:
        for placement in shot["blocking"]["placements"]:
            placement["character"] = {NING: C1, YAN: C2}[placement["character"]]
    stated = _review(by_token)
    assert stated.accepted, stated.refusals
    # However the shot spelled them, the cast is read as the cast list spells them.
    assert [(view.cast, [sub.cast for sub in view.sub_shots]) for view in stated.views] == [
        ([NING, YAN], [[NING, YAN]]), ([YAN], [[YAN]]), ([NING, YAN], [[NING, YAN]]),
    ]

    # However written, a jump is still a jump, and the refusal keeps the shot's spelling.
    silent = copy.deepcopy(by_token)
    silent[1]["blocking"]["state_changes"] = []
    jumped = _review(silent)
    assert not jumped.accepted
    assert [(item["shot_id"], item["character"]) for item in _refusals(jumped, "CROSS_SHOT_MOUNT_CONFLICT")] == [
        ("S3", C1),
    ]


# --- A structured change is held to what the shots before put down --------------------


def _state_invalid(verdict):
    refused = _refusals(verdict, "PHYSICAL_STATE_INVALID")
    return [(item["shot_id"], item["character"], item["detail"]) for item in refused]


def test_a_change_must_start_from_where_the_shots_before_put_the_performer():
    stage = _stage(regions=TABLE_AND_DOOR)
    to_door = _change(NING, "standing", from_="table_side", to="doorway", end=2.0)
    left = _close_on_yan(changes=[to_door])
    honest = _wide_again(changes=[_change(NING, from_="doorway", to="table_side", end=2.0,
                                           posture="seated")])
    assert _review([_opening(), left, honest], stage=stage).accepted

    teleport = _wide_again(ning_posture=STANDING, changes=[
        _change(NING, from_="table_side", to="table_side", end=2.0),
    ])
    verdict = _review([_opening(), left, teleport], stage=stage)
    assert _state_invalid(verdict) == [("S3", NING, "from_position_conflict")]
    refusal = _refusals(verdict, "PHYSICAL_STATE_INVALID")[0]
    assert refusal["position"] == "doorway" and refusal["claimed"] == "table_side"

    # A start no region declares is a place by a landmark, and is never held against one.
    loose = _wide_again(ning_posture=STANDING, changes=[
        _change(NING, from_="somewhere across the room", to="beside the south window", end=2.0),
    ])
    assert not _state_invalid(_review([_opening(), left, loose], stage=stage))


def test_a_change_names_a_stated_performer_and_keeps_inside_its_own_shot():
    verdict = _review([_opening(), _close_on_yan(changes=[_change("路人", "standing")]), _wide_again()])
    assert _state_invalid(verdict) == [("S2", "路人", "subject_not_in_cast")]

    late = _change(NING, "standing", start=4.0, end=7.0)
    verdict = _review([_opening(), _close_on_yan(changes=[late]), _wide_again(ning_posture=STANDING)])
    assert _state_invalid(verdict) == [("S2", NING, "window_outside_shot")]
    assert verdict.refusals[0]["end_s"] == 7.0 and verdict.refusals[0]["duration_s"] == 5.0


def test_after_a_jump_in_time_nothing_is_held_against_where_the_performer_was():
    stage = _stage(regions=TABLE_AND_DOOR)
    scene = _four_beat_scene()
    to_door = _change(NING, "standing", from_="table_side", to="doorway", end=2.0)
    later = _shot("S2", ["B2", "B3", "B4"], duration=6.0, motivation="time_or_space_jump", scene_angle="reverse",
                  setup="reverse_focus", focus=C2,
                  dialogue=[{"speaker_id": YAN, "text": "且看天亮前如何。", "start_s": 0.8, "end_s": 2.8}],
                  windows=[_window(0.0, 6.0, f"{C1} and {C2} face the open door.", subjects=[C1, C2])],
                  changes=[_change(NING, from_="table_side", to="table_side", posture="seated", start=3.0, end=5.0)])
    verdict = _review([_opening(changes=[to_door]), later], scene, stage=stage)
    assert verdict.accepted, verdict.refusals
    assert not _codes(verdict) & NEW_CODES


def _duo_scene():
    """Both men in every beat and nobody speaking."""
    return {"location": PLACE, "beats": [
        _beat("action", "宁采臣与燕赤霞围坐木桌前。", [NING, YAN]),
        _beat("action", "两人对望。", [NING, YAN]),
        _beat("action", "两人一同望向门口。", [NING, YAN]),
    ]}


def test_a_board_that_states_no_stage_knows_only_whom_a_shot_has_placed():
    """Without a stage list a performer is met where a shot places them — and nobody else is known."""
    first = _shot("S1", ["B1"], changes=[_change(NING, "standing", end=2.0)], motivation="establishing_reset")
    first["exit_state"] = f"{C1} stands beside the wooden table."
    on_foot = [_wide_again("S2", "B2", ning_posture=STANDING, angle="reverse"),
               _wide_again("S3", "B3", ning_posture=STANDING, angle="left")]
    assert _review([first, *on_foot], _duo_scene()).accepted

    # Nobody said he sat again: the reduction, built from placements alone, still holds him to it.
    sat = copy.deepcopy(on_foot)
    sat[1]["blocking"]["placements"][0]["posture"] = SEATED
    sat[1]["entry_state"] = f"{C1} is {SEATED}."
    sat[1]["exit_state"] = f"{C1} stays {SEATED}."
    verdict = _review([first, *sat], _duo_scene())
    assert _posture_conflicts(verdict) == [("S3", NING, "standing", "seated")]

    # A change for someone no shot ever placed is refused exactly as on a staged board.
    stranger = copy.deepcopy(first)
    stranger["blocking"]["state_changes"][0]["subject"] = "路人"
    assert _state_invalid(_review([stranger, *on_foot], _duo_scene())) == [("S1", "路人", "subject_not_in_cast")]


# --- Who is in each picture -----------------------------------------------------------


CUT_AT = 4.0
IN_THE_DOORWAY = "standing in the doorway"


def _door_scene(*, beats_cast=None, off_screen_line=False, action="聂小倩独立门前，望着桌边的灯火。",
                answer=True):
    """A woman alone in the doorway speaks; with ``answer``, a man at the table answers."""
    first = _beat("action", action, beats_cast or [XIAO], [_line(XIAO, "灯还亮着。")], energy="calm")
    if not answer:
        return {"location": PLACE, "beats": [first]}
    second = [_line(NING, "是谁在外？")]
    if off_screen_line:
        second.append(_line(XIAO, "我在门外。"))
    return {"location": PLACE, "beats": [
        first,
        _beat("dialogue_exchange", "宁采臣在桌边应声。", [NING, XIAO] if off_screen_line else [NING], second,
              energy="probe"),
    ]}


def _woman_alone(**overrides):
    """The woman's placement in a one-woman picture; any field may be overridden."""
    return _placement(XIAO, gaze=C1, **{
        "zone": "center_fg", "facing": "facing_camera", "posture": IN_THE_DOORWAY, **overrides,
    })


def _cut_shot(*, cut_cast=(C1,), first_visual=None, cut_visual=None, first_subjects=(C3,), cut_subjects=(C1,),
              first_action=None, cut_action=None, duration=8.0, exit_=None, off_screen_line=False):
    """One segment, two pictures: the woman in the doorway, then whoever the cut shows."""
    lines = [
        {"speaker_id": XIAO, "text": "灯还亮着。", "start_s": 0.8, "end_s": 2.2},
        {"speaker_id": NING, "text": "是谁在外？", "start_s": 4.4 if not off_screen_line else 6.0,
         "end_s": 6.0 if not off_screen_line else 7.2},
    ]
    if off_screen_line:
        lines.append({"speaker_id": XIAO, "text": "我在门外。", "start_s": 7.4, "end_s": 8.4})
    cut = {"start_s": CUT_AT, "beat_ids": ["B2"],
           "visual_description": cut_visual or f"{C1} looks up from the wooden table."}
    if cut_cast:
        cut["characters"] = list(cut_cast)
    return _shot(
        "S1", ["B1"], placements=[_woman_alone()], duration=duration, setup="single_focus", focus=C3,
        scene_angle="front", motivation="establishing_reset",
        visual=first_visual or f"{C3} stands alone in the doorway, looking toward the table.",
        composition="Medium shot of the south doorway.",
        dialogue=lines,
        windows=[
            _window(0.0, CUT_AT, first_action or f"{C3} holds still in the doorway.", subjects=first_subjects),
            _window(CUT_AT, duration, cut_action or f"{C1} looks up from the wooden table.", subjects=cut_subjects),
        ],
        entry=f"{C3} stands in the doorway.", exit_=exit_ or f"{C1} stays at the wooden table.", cuts=[cut],
    )


def _solo_shot(scene, *, windows, visual=None, placements=None, entry=None, exit_=None, duration=8.0):
    """One woman, no cut: as many windows as the case needs."""
    dialogue = [{"speaker_id": line["speaker"], "text": line["text"], "start_s": 0.8, "end_s": 2.2}
                for beat in scene["beats"] for line in beat["spoken_lines"]]
    return _shot(
        "S1", ["B1"], placements=[_woman_alone()] if placements is None else placements, duration=duration,
        setup="single_focus", focus=C3, scene_angle="front", motivation="establishing_reset",
        visual=visual or f"{C3} stands alone in the doorway, looking toward the table.",
        composition="Medium shot of the south doorway.",
        dialogue=dialogue if placements is None or placements else [],
        windows=windows,
        entry=entry or f"{C3} stands in the doorway.", exit_=exit_ or f"{C3} stays in the doorway.",
    )


FOUR_WINDOWS = (
    _window(0.0, 2.0, f"{C3} lifts her eyes toward the lamplight.", subjects=(C3,)),
    _window(2.0, 4.0, f"{C3} speaks from the doorway.", subjects=(C3,)),
    _window(4.0, 6.0, f"{C3} waits, one hand on the door frame.", subjects=(C3,)),
    _window(6.0, 8.0, f"{C3} lowers her gaze.", subjects=(C3,)),
)


def _cast_refusals(verdict, code):
    return [(item["shot_id"], item.get("character"), item.get("detail"), item.get("start_s"))
            for item in _refusals(verdict, code)]


def test_a_lawful_cut_from_a_woman_to_a_man_is_two_pictures():
    verdict = _review([_cut_shot()], _door_scene())
    assert verdict.accepted, verdict.refusals
    view = verdict.views[0]
    assert view.cast == [XIAO, NING]
    assert [(sub.start_s, sub.cast) for sub in view.sub_shots] == [
        (0.0, [XIAO]), (CUT_AT, [NING]),
    ]
    # The same cut is read the same way at Stage A, before any prose exists.
    skeleton = {"shots": [{**_cut_shot(), "visual_description": "", "timeline": [], "internal_cuts": [
        {"start_s": CUT_AT, "beat_ids": ["B2"], "characters": [NING]},
    ], "blocking": {"axis": "group_1", "placements": [_woman_alone()]}}]}
    assert engine.review_scene_board(skeleton, _door_scene(), CTX, stage="skeleton").accepted

    # …and lands with both facts: who the shot needs, and who the later picture shows.
    rows, _ = director.landing_rows({"shots": [_cut_shot()]}, _door_scene(), CTX)
    spec = _landed(rows[0], TOKENS)
    assert spec.characters == [XIAO, NING]
    assert [(cut.start_s, list(cut.characters)) for cut in spec.internal_cuts] == [(CUT_AT, [NING])]
    assert [list(beat.subjects) for beat in spec.timeline] == [[XIAO], [NING]]


def test_nobody_is_painted_before_the_cut_that_brings_them_in():
    early = _cut_shot(first_visual=f"{C3} stands in the doorway while {C1} watches from the table.")
    verdict = _review([early], _door_scene())
    assert _cast_refusals(verdict, "PROSE_CHARACTER_NOT_IN_CAST") == [("S1", NING, None, None)]


def test_nobody_is_painted_after_the_cut_that_takes_them_out():
    late = _cut_shot(cut_visual=f"{C1} looks up from the wooden table at {C3} in the doorway.")
    verdict = _review([late], _door_scene())
    assert _cast_refusals(verdict, "PROSE_CHARACTER_NOT_IN_CAST") == [("S1", XIAO, None, CUT_AT)]


def test_a_picture_or_a_window_may_not_show_somebody_the_shots_beats_never_show():
    stranger = _review([_cut_shot(cut_cast=(C2,), cut_visual=f"{C2} looks up from the wooden table.")],
                       _door_scene())
    assert _cast_refusals(stranger, "SUBSHOT_CAST_NOT_IN_CAST") == [("S1", YAN, "sub_shot_cast", CUT_AT)]

    performing = _review([_cut_shot(cut_subjects=(C1, C2))], _door_scene())
    assert _cast_refusals(performing, "SUBSHOT_CAST_NOT_IN_CAST") == [("S1", YAN, "window_performer", CUT_AT)]


def test_a_window_after_the_cut_may_not_perform_somebody_the_cut_left_out():
    stayed = _cut_shot(cut_subjects=(C1, C3))
    verdict = _review([stayed], _door_scene())
    assert _cast_refusals(verdict, "WINDOW_SUBJECT_NOT_VISIBLE") == [("S1", XIAO, None, CUT_AT)]
    # The repair is told who to keep in which picture.
    note = engine.repair_note("WINDOW_SUBJECT_NOT_VISIBLE", verdict.refusals)
    assert note is not None and "S1" in note


def test_a_cut_that_carries_no_cast_leaves_the_later_picture_the_whole_shot():
    """A legacy cut written before it carried its own cast inherits the opening visible scope,
    without expanding via off-screen dialogue speakers."""
    old = _cut_shot(cut_cast=(), first_subjects=(), cut_subjects=(),
                    cut_visual=f"{C3} pauses in the doorway as an off-screen voice answers.",
                    cut_action=f"{C3} pauses in the doorway.",
                    exit_=f"{C3} stays in the doorway.")
    verdict = _review([old], _door_scene())
    assert verdict.accepted, verdict.refusals
    assert [sub.cast for sub in verdict.views[0].sub_shots] == [[XIAO], [XIAO]]
    assert verdict.views[0].offscreen_speakers == [NING]
    rows, _ = director.landing_rows({"shots": [old]}, _door_scene(), CTX)
    assert "characters" not in _landed(rows[0]).internal_cuts[0].model_dump(mode="json")

    # The opening picture is still only who stands in it: he is not painted before his line.
    early = _cut_shot(cut_cast=(), first_subjects=(), cut_subjects=(),
                      first_visual=f"{C3} stands in the doorway while {C1} watches from the table.",
                      cut_visual=f"{C3} pauses in the doorway.",
                      cut_action=f"{C3} pauses in the doorway.",
                      exit_=f"{C3} stays in the doorway.")
    assert _cast_refusals(_review([early], _door_scene()), "PROSE_CHARACTER_NOT_IN_CAST") == [
        ("S1", NING, None, None),
    ]


def test_a_woman_alone_in_a_shot_stays_one_woman_across_every_window():
    scene = _door_scene(answer=False)
    verdict = _review([_solo_shot(scene, windows=FOUR_WINDOWS)], scene)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == [XIAO]

    # Another performer is not painted into her last second, whoever writes the action…
    drift = list(FOUR_WINDOWS)
    drift[3] = _window(6.0, 8.0, f"{C3} lowers her gaze as {C1} rises from the table.", subjects=(C3,))
    verdict = _review([_solo_shot(scene, windows=drift)], scene)
    assert _cast_refusals(verdict, "PROSE_CHARACTER_NOT_IN_CAST") == [("S1", NING, None, None)]

    # …and is not performed by a window the shot's beats never show.
    drift[3] = _window(6.0, 8.0, f"{C3} lowers her gaze.", subjects=(C3, C1))
    verdict = _review([_solo_shot(scene, windows=drift)], scene)
    assert _cast_refusals(verdict, "SUBSHOT_CAST_NOT_IN_CAST") == [("S1", NING, "window_performer", 6.0)]


def test_someone_may_walk_into_a_shot_through_a_window_that_names_them():
    scene = _door_scene(beats_cast=[XIAO, NING], action="聂小倩独立门前，宁采臣自屋内走出。", answer=False)
    enters = list(FOUR_WINDOWS)
    enters[2] = _window(4.0, 6.0, f"{C1} comes out of the inner room and stops behind {C3}.", subjects=(C3, C1))
    verdict = _review([_solo_shot(scene, windows=enters)], scene)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == [XIAO, NING]


def test_two_performers_may_share_every_picture_and_window():
    scene = _door_scene(beats_cast=[XIAO, NING], action="聂小倩立在门前，宁采臣坐在桌边。", answer=False)
    both = [_woman_alone(zone="right_mg", facing="facing_left"), _placement(NING, "left_mg", "facing_right", gaze=C3)]
    windows = [_window(0.0, 4.0, f"{C1} looks up toward {C3}.", subjects=(C1, C3)),
               _window(4.0, 8.0, f"{C3} waits in the doorway.", subjects=(C3, C1))]
    verdict = _review([_solo_shot(scene, windows=windows, placements=both,
                                  visual=f"{C1} at the table and {C3} in the doorway.",
                                  entry=f"{C1} is {SEATED}; {C3} is in the doorway.",
                                  exit_=f"{C1} stays at the table; {C3} stays in the doorway.")], scene)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == [XIAO, NING]


def test_a_crowd_the_stage_states_excuses_the_words_man_and_woman():
    scene = _door_scene(action="聂小倩独立门前，门外香客拥挤。", answer=False)
    told = f"{C3} stands still while a man in the crowd calls out to a woman beside her."
    crowded = _review([_solo_shot(scene, windows=FOUR_WINDOWS, visual=told)], scene,
                      stage=_stage(xiao=IN_THE_DOORWAY, crowd="A crowd of pilgrims presses at the gate."))
    assert crowded.accepted, crowded.refusals
    assert [(w["code"], w["excuse"]) for w in crowded.warnings
            if w["code"] == "SINGLE_CAST_GENERIC_PERSON_WORDS"] == [("SINGLE_CAST_GENERIC_PERSON_WORDS", "crowd")]

    quiet = _review([_solo_shot(scene, windows=FOUR_WINDOWS, visual=told)], scene,
                    stage=_stage(xiao=IN_THE_DOORWAY))
    assert [(r["code"], r["cue"]) for r in quiet.refusals if r["code"] == "SINGLE_CAST_MULTI_PERSON_PROSE"] == [
        ("SINGLE_CAST_MULTI_PERSON_PROSE", "man+woman"),
    ]


def test_a_voice_from_off_screen_is_a_voice_and_never_a_performer():
    scene = _door_scene(off_screen_line=True)
    heard = _cut_shot(off_screen_line=True, duration=9.0,
                      cut_visual=f"{C1} looks up as an off-screen voice calls again from beyond the door.")
    verdict = _review([heard], scene)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == [XIAO, NING]

    # Painting the off-screen speaker's token {{C3}} into visual prose is refused.
    leaked = _cut_shot(off_screen_line=True, duration=9.0,
                       cut_visual=f"{C1} looks up as {C3} calls again from beyond the door.")
    assert _cast_refusals(_review([leaked], scene), "PROSE_CHARACTER_NOT_IN_CAST") == [("S1", XIAO, None, CUT_AT)]

    # The same voice written as the window's performer puts her in a picture she is not in.
    performed = _cut_shot(off_screen_line=True, duration=9.0, cut_subjects=(C1, C3),
                          cut_visual=f"{C1} looks up as an off-screen voice calls again from beyond the door.")
    verdict = _review([performed], scene)
    assert _cast_refusals(verdict, "WINDOW_SUBJECT_NOT_VISIBLE") == [("S1", XIAO, None, CUT_AT)]


def test_an_empty_room_is_a_shot_nobody_is_in():
    scene = {"location": PLACE, "beats": [_beat("action", "雨打窗棂，茶房空无一人。", [])]}
    empty = _shot("S1", ["B1"], placements=[], duration=5.0, setup="establishing_wide", focus="",
                  visual="Rain streaks the dark window of the empty chamber.",
                  entry="Rain on the window; nobody in the room.", exit_="The room stays empty.",
                  windows=[_window(0.0, 5.0, "Rain streaks the dark window.")],
                  size="Wide shot", composition="Wide shot of the empty chamber.")
    verdict = _review([empty], scene)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == []


def test_a_change_of_face_the_story_itself_states_is_not_a_second_person():
    changed = _door_scene(action="白狐变成女子聂小倩。", answer=False)
    told = f"{C3} turns from a man into a woman as the light flares."
    stated = _review([_solo_shot(changed, windows=FOUR_WINDOWS, visual=told)], changed,
                     stage=_stage(xiao=IN_THE_DOORWAY))
    assert stated.accepted, stated.refusals
    assert [(w["code"], w["excuse"]) for w in stated.warnings
            if w["code"] == "SINGLE_CAST_GENERIC_PERSON_WORDS"] == [
        ("SINGLE_CAST_GENERIC_PERSON_WORDS", "transformation"),
    ]

    # Where the story never says it, the same words are two people in a one-woman shot.
    unchanged = _review([_solo_shot(_door_scene(answer=False), windows=FOUR_WINDOWS, visual=told)],
                        _door_scene(answer=False),
                        stage=_stage(xiao=IN_THE_DOORWAY))
    assert [r["cue"] for r in unchanged.refusals if r["code"] == "SINGLE_CAST_MULTI_PERSON_PROSE"] == ["man+woman"]


# --- Both pipelines, through their own entry points -----------------------------------

CHUNK_CTX = {"max_shot_seconds": 10.0, "production_context": {"character_tokens": [
    {"token": C1, "character": NING}, {"token": C2, "character": YAN}, {"token": C3, "character": XIAO},
]}}


def _door_skeleton():
    """Stage A's answer for the doorway scene: one segment, a cut from the woman to the man."""
    return SceneSkeleton.model_validate({
        "scene_stage": {
            "layout_summary": "A chamber centred on a long wooden table; the south door stands open.",
            "actors": [
                {"character": XIAO, "world_zone": "in the south doorway", "faces_target": NING,
                 "stance": "standing in the doorway"},
                {"character": NING, "world_zone": "at the near side of the wooden table", "faces_target": XIAO,
                 "stance": SEATED},
            ],
        },
        "shots": [{
            "id": "S1", "beat_ids": ["B1"], "duration_s": 8.0, "camera_setup": "single_focus",
            "focus_subject": C3, "scene_angle": "front", "transition_motivation": "establishing_reset",
            "framed_characters": [XIAO],
            "internal_cuts": [{"start_s": CUT_AT, "beat_ids": ["B2"], "characters": [C1]}],
        }],
    })


def _door_stub():
    """The board stub the chunked pipeline hands Stage B, built the way the pipeline builds it."""
    scene = _door_scene()
    skeleton = _door_skeleton()
    stub, _ = skeleton_to_board_stub(skeleton, scene, CHUNK_CTX)
    assert len(stub["shots"]) == 1
    return scene, stub


def _door_b1():
    """B-1 frames the doorway, and states that the man off-screen gets to his feet."""
    return {
        "shot_id": "S1",
        "camera": {"composition": "Medium shot of the south doorway.", "shot_size": "MS", "angle": "Eye level",
                   "lens": "50mm", "move": "static", "motive": "", "movement": "The camera holds still.",
                   "lighting": "Warm oil lamp glow"},
        "blocking": {"axis": "group_1", "placements": [
            {"character": XIAO, "zone": "center_fg", "facing": "facing_camera", "posture": "standing in the doorway",
             "props": [], "gaze_target": C1},
        ], "state_changes": [
            {"subject": C1, "start_s": 0.0, "end_s": 2.0, "posture": "standing",
             "movement": "rises from the wooden table"},
        ]},
        "environment": {"depth": "The doorway in the foreground, the table deep in the room.",
                        "light": "Warm oil lamp glow", "micro_motion": "Lamp flame flickers gently."},
        "entry_state": f"{C3} stands in the doorway.",
        "exit_state": f"{C1} stands beside the wooden table.",
    }


def _door_b2(windows=None):
    """B-2 paints the two pictures and performs each of them by its own performer."""
    return {
        "shot_id": "S1",
        "visual_description": f"{C3} stands alone in the doorway, looking toward the table.",
        "cut_visual_description": f"{C1} stands beside the wooden table and looks up.",
        "windows": windows or [
            {"start_s": 0.0, "end_s": CUT_AT, "action": f"{C3} holds still in the doorway.",
             "expression": "Steady eyes.", "subjects": [C3]},
            {"start_s": CUT_AT, "end_s": 8.0, "action": f"{C1} looks up from the wooden table.",
             "expression": "Alert.", "subjects": [C1]},
        ],
        "deliveries": [
            {"line_index": 0, "delivery": {"volume": "soft", "pace": "measured", "voice_quality": "warm",
                                            "pitch": "steady"}},
            {"line_index": 1, "delivery": {"volume": "conversational", "pace": "measured", "voice_quality": "crisp",
                                            "pitch": "steady"}},
        ],
        "exit_acting_state": "quiet attention",
    }


DOOR_B3 = [{"shot_id": "S1", "ambience": "Rain on the roof tiles.", "timeline_sfx": ["", ""]}]


def test_the_chunked_pipeline_carries_every_fact_from_its_stage_to_the_frozen_shot():
    scene, stub = _door_stub()
    assert stub["shots"][0]["internal_cuts"][0]["characters"] == [NING]    # Stage A's fact, as the cast list spells it

    merged, notes = director.merge_chunked_shotboard(stub, [_door_b1()], [_door_b2()], DOOR_B3, scene, CHUNK_CTX)
    shot = merged["shots"][0]
    assert not [n for n in notes if "unauthorized" in n], notes
    assert shot["blocking"]["state_changes"][0]["subject"] == NING          # B-1's fact survives the merge
    assert shot["internal_cuts"][0]["characters"] == [NING]
    # B-2's performers stay in the picture they belong to, however the server re-cut the windows.
    before = [w for w in shot["timeline"] if float(w["start_s"]) < CUT_AT]
    after = [w for w in shot["timeline"] if float(w["start_s"]) >= CUT_AT]
    assert before and after
    assert {name for w in before for name in w.get("subjects", [])} == {XIAO}
    assert {name for w in after for name in w.get("subjects", [])} == {NING}
    assert all(C1 not in str(w.get("action") or "") for w in before)

    rows, verdict = director.landing_rows(
        merged, scene, {"max_shot_seconds": 10.0, "character_tokens": TOKENS},
    )
    assert verdict.accepted, verdict.refusals
    spec = _landed(rows[0], TOKENS)
    assert spec.characters == [XIAO, NING]
    assert [(cut.start_s, list(cut.characters)) for cut in spec.internal_cuts] == [(CUT_AT, [NING])]
    assert [(beat.start_s, list(beat.subjects)) for beat in spec.timeline] == [
        (float(w["start_s"]), list(w["subjects"])) for w in shot["timeline"]
    ]
    assert [(change.subject, change.posture) for change in spec.blocking.state_changes] == [(NING, "standing")]


def test_a_patch_with_another_number_of_windows_is_read_by_time_not_by_its_last_window():
    """The server re-cuts windows around the lines; a patch may still write one per picture.

    Those extra slots used to take the patch's last window — the picture after
    the cut — and play it before the cut as well.
    """
    scene, stub = _door_stub()
    merged, _ = director.merge_chunked_shotboard(stub, [_door_b1()], [_door_b2()], DOOR_B3, scene, CHUNK_CTX)
    slots = [(float(w["start_s"]), float(w["end_s"])) for w in merged["shots"][0]["timeline"]]
    assert len(slots) > 2                       # the server cut more slots than the patch wrote windows
    assert any(start < CUT_AT < end for start, end in slots) is False   # …but never across the cut
    assert sum(1 for start, _end in slots if start < CUT_AT) > 1        # …and more than one before it

    # One window per slot is still read slot by slot, exactly as before.
    per_slot = [
        {"start_s": start, "end_s": end, "action": f"{C3 if start < CUT_AT else C1} holds still.",
         "expression": "Steady.", "subjects": [C3 if start < CUT_AT else C1]}
        for start, end in slots
    ]
    merged, _ = director.merge_chunked_shotboard(stub, [_door_b1()], [_door_b2(per_slot)], DOOR_B3, scene, CHUNK_CTX)
    landed = merged["shots"][0]["timeline"]
    assert [(w["start_s"], list(w["subjects"]), w["action"]) for w in landed] == [
        (w["start_s"], [XIAO if w["start_s"] < CUT_AT else NING], w["action"]) for w in per_slot
    ]

    # A patch whose windows lie nowhere near the slots keeps the old reading.
    stray = [{"start_s": 90.0, "end_s": 91.0, "action": "a", "expression": "e", "subjects": [C3]},
             {"start_s": 92.0, "end_s": 93.0, "action": "b", "expression": "e", "subjects": [C1]}]
    merged, _ = director.merge_chunked_shotboard(stub, [_door_b1()], [_door_b2(stray)], DOOR_B3, scene, CHUNK_CTX)
    actions = [w["action"] for w in merged["shots"][0]["timeline"]]
    assert actions[0] == "a" and set(actions[1:]) == {"b"}


def test_stage_c_keeps_each_fact_with_the_stage_that_owns_it():
    scene, stub = _door_stub()
    overreach_b1 = {**_door_b1(), "visual_description": "B-1 must not paint the picture.",
                    "timeline": [{"start_s": 0.0, "end_s": 1.0, "action": "a", "expression": "e", "camera": "c",
                                  "subjects": [YAN]}]}
    overreach_b2 = {**_door_b2(), "blocking": {"axis": "group_1", "placements": [], "state_changes": [
        {"subject": C3, "start_s": 0.0, "end_s": 1.0, "posture": "seated"},
    ]}, "internal_cuts": [{"start_s": CUT_AT, "beat_ids": ["B2"], "characters": [YAN],
                           "visual_description": "B-2 rewrote the cut."}]}
    merged, notes = director.merge_chunked_shotboard(stub, [overreach_b1], [overreach_b2], DOOR_B3, scene, CHUNK_CTX)
    shot = merged["shots"][0]
    assert {n for n in notes if "unauthorized_field_ignored" in n} == {
        "S1:B1:unauthorized_field_ignored:visual_description", "S1:B1:unauthorized_field_ignored:timeline",
        "S1:B2:unauthorized_field_ignored:blocking", "S1:B2:unauthorized_field_ignored:internal_cuts",
    }
    assert shot["visual_description"] == f"{C3} stands alone in the doorway, looking toward the table."
    assert shot["internal_cuts"][0]["characters"] == [NING]
    assert shot["internal_cuts"][0]["visual_description"] == f"{C1} stands beside the wooden table and looks up."
    assert [(c["subject"], c["posture"]) for c in shot["blocking"]["state_changes"]] == [(NING, "standing")]
    assert {name for w in shot["timeline"] for name in w.get("subjects", [])} == {XIAO, NING}

    # Under strict ownership the same answer is refused instead of trimmed.
    with pytest.raises(ValueError, match="PATCH_FIELD_OWNERSHIP_VIOLATION"):
        director.merge_chunked_shotboard(
            stub, [overreach_b1], [overreach_b2], DOOR_B3, scene, CHUNK_CTX, strict_ownership=True,
        )


def test_the_seam_signature_knows_when_a_repair_moved_someone():
    """Ripple repair is triggered by a change in what a shot hands the next one."""
    scene, stub = _door_stub()
    quiet, _ = director.merge_chunked_shotboard(stub, [_door_b1()], [_door_b2()], DOOR_B3, scene, CHUNK_CTX)
    moved = copy.deepcopy(_door_b1())
    moved["blocking"]["state_changes"].append(
        {"subject": C1, "start_s": 2.0, "end_s": 4.0, "to_position": "the south doorway"},
    )
    louder, _ = director.merge_chunked_shotboard(stub, [moved], [_door_b2()], DOOR_B3, scene, CHUNK_CTX)
    before = director.shot_seam_signature(quiet["shots"][0])
    after = director.shot_seam_signature(louder["shots"][0])
    assert before["state_changes"] != after["state_changes"]
    assert {key: before[key] for key in before if key != "state_changes"} == {
        key: after[key] for key in after if key != "state_changes"
    }


def test_the_single_pass_board_reads_the_same_facts_through_its_own_entry():
    """The one-call board: the same contract, the same verdict, the same landing."""
    board = SceneShotBoard.model_validate({
        "scene_stage": {"layout_summary": "A chamber centred on a long wooden table; the south door stands open.",
                        "actors": [{"character": XIAO, "world_zone": "in the south doorway", "faces_target": NING,
                                    "stance": "standing in the doorway"}]},
        "shots": [_cut_shot()],
    })
    verdict = engine.review_scene_board(board.model_dump(mode="json"), _door_scene(), CTX)
    assert verdict.accepted, verdict.refusals
    rows, landing = director.landing_rows(board.model_dump(mode="json"), _door_scene(), CTX)
    assert landing.accepted, landing.refusals
    spec = _landed(rows[0], TOKENS)
    assert [(cut.start_s, list(cut.characters)) for cut in spec.internal_cuts] == [(CUT_AT, [NING])]
    assert [tuple(beat.subjects) for beat in spec.timeline] == [(XIAO,), (NING,)]


def test_a_record_frozen_before_these_fields_existed_round_trips_unchanged():
    """Every new field is optional and omitted when empty: an old record never gains a key."""
    old_spec = {
        "story_beat": "宁采臣在桌边抬头。", "duration_target_s": 5.0, "characters": [NING],
        "dialogue": [], "camera": {"composition": "Medium shot.", "movement": "The camera holds still.",
                                   "axis_rule": "never cross the line"},
        "internal_cuts": [{"start_s": 3.0, "beat_id": "B2", "visual_description": "He looks up."}],
        "blocking": {"axis": "group_1", "placements": [
            {"character": NING, "zone": "left_mg", "facing": "facing_right", "posture": SEATED, "props": []},
        ]},
        "timeline": [{"start_s": 0.0, "end_s": 3.0, "action": "He reads.", "expression": "Calm.",
                      "camera": "The camera holds still."},
                     {"start_s": 3.0, "end_s": 5.0, "action": "He looks up.", "expression": "Alert.",
                      "camera": "The camera holds still."}],
    }
    again = ShotSpec.model_validate(old_spec).model_dump(mode="json")
    for key, value in old_spec.items():
        assert json.dumps(again.get(key), sort_keys=True, ensure_ascii=False) == json.dumps(
            value, sort_keys=True, ensure_ascii=False,
        ), key
    assert "world" not in again                    # a shot frozen before any world was stated carries none
    assert "characters" not in again["internal_cuts"][0]
    assert "state_changes" not in again["blocking"]
    assert all("subjects" not in beat for beat in again["timeline"])

    # A world the landing writes today round-trips too, performer states included.
    stated = engine.shot_world_snapshot(
        _stage(regions=TABLE_AND_DOOR),
        [_opening(), _close_on_yan(changes=[_change(NING, "standing", to="doorway")]), _wide_again()], 2,
        token_map=TOKENS,
    )
    with_world = ShotSpec.model_validate({**old_spec, "world": stated}).model_dump(mode="json")["world"]
    assert with_world == ShotWorld.model_validate(stated).model_dump(mode="json")
    assert with_world["actors"][0] == {
        "character": NING, "region_id": "doorway", "position": "doorway", "posture": "standing", "facing": YAN,
    }

    old_board = {"shots": [{
        "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
        "visual_description": f"{C1} reads at the wooden table.", "asset_ids": [], "location": PLACE,
        "dialogue": [{"speaker_id": NING, "text": "灯还亮着。", "start_s": 0.8, "end_s": 2.2}],
        "camera": {"composition": "Medium shot.", "shot_size": "MS", "move": "static",
                   "movement": "The camera holds still.", "camera_setup": "single_focus", "focus_subject": C1,
                   "scene_angle": "front"},
        "ambience": "Rain.", "music": "none",
        "blocking": {"axis": "group_1", "placements": [
            {"character": NING, "zone": "left_mg", "facing": "facing_right", "posture": SEATED, "props": []},
        ]},
        "environment": {"depth": "d", "light": "l", "micro_motion": "m"},
        "timeline": [{"start_s": 0.0, "end_s": 5.0, "action": f"{C1} reads on.", "expression": "Calm.",
                      "camera": "The camera holds still."}],
        "entry_state": f"{C1} is {SEATED}.", "exit_state": f"{C1} stays {SEATED}.",
        "transition_motivation": "establishing_reset", "handoff_cue": "", "internal_cuts": [],
    }]}
    board = SceneShotBoard.model_validate(old_board).model_dump(mode="json")
    frozen = board["shots"][0]
    assert "state_changes" not in frozen["blocking"] and all("subjects" not in b for b in frozen["timeline"])
    one_woman = {"location": PLACE, "beats": [
        _beat("action", "宁采臣在桌边读书。", [NING], [_line(NING, "灯还亮着。")]),
    ]}
    assert engine.review_scene_board(board, one_woman, CTX).accepted


# --- What Stage B-2 is told, and what salvage keeps -----------------------------------


def _door_plan(shot, scene):
    return acting.compute_pre_speech_budget(shot, acting.shot_beat_energies(shot, scene))


def test_the_b2_payload_tells_each_picture_which_tokens_it_may_name():
    scene = _door_scene()
    shot = _cut_shot()
    payload = build_stage_b2_payload(
        [(shot, _door_plan(shot, scene), [])], narrative_spine={}, halo_context={}, token_map=TOKENS,
    )
    row = payload["shots"][0]
    assert row["has_internal_cut"] is True and row["cut_start_s"] == CUT_AT and row["cut_beat_ids"] == ["B2"]
    # Every slot is told which picture plays it, and every picture who may be named in it.
    assert {slot["sub_shot"] for slot in row["window_slots"]} == {1, 2}
    assert all((slot["sub_shot"] == 1) == (float(slot["start_s"]) < CUT_AT) for slot in row["window_slots"])
    first, second = row["sub_shot_casts"]
    assert (first["sub_shot"], first["start_s"], first["end_s"]) == (1, 0.0, CUT_AT)
    assert (second["sub_shot"], second["start_s"], second["end_s"]) == (2, CUT_AT, 8.0)
    assert set(first["allowed_tokens"]) == {C3}             # she speaks before the cut; he does not
    assert set(second["allowed_tokens"]) == {C1}
    # The shot as a whole may still name both, as its cast list does.
    assert set(row["allowed_tokens"]) == {C1, C3}

    # Without a cut there is one picture and no sub-shot table.
    plain = build_stage_b2_payload(
        [(_solo_shot(scene, windows=FOUR_WINDOWS), _door_plan(_solo_shot(scene, windows=FOUR_WINDOWS), scene), [])],
        narrative_spine={}, halo_context={}, token_map=TOKENS,
    )["shots"][0]
    assert "sub_shot_casts" not in plain and {slot["sub_shot"] for slot in plain["window_slots"]} == {1}

    # A performer spelled by name is read the same as one spelled by token.
    by_name = copy.deepcopy(shot)
    by_name["internal_cuts"][0]["characters"] = [NING]
    for placement in by_name["blocking"]["placements"]:
        placement["character"] = XIAO
    named = build_stage_b2_payload(
        [(by_name, _door_plan(by_name, scene), [])], narrative_spine={}, halo_context={}, token_map=TOKENS,
    )["shots"][0]["sub_shot_casts"]
    assert [set(picture["allowed_tokens"]) for picture in named] == [{C3}, {C1}]


def test_the_prompts_tell_each_stage_what_it_owns():
    architect = stage_a_skeleton_prompt(max_shot_seconds=10.0, continuity_predecessor=False)
    assert "internal_cuts[].characters MUST be explicitly provided" in architect
    assert "ONLY who is in the picture AFTER that cut" in architect

    dp = stage_b1_dp_blocking_prompt()
    assert "blocking (axis, placements[], state_changes[])" in dp
    assert "3b. WHO MOVES, AND WHO IS OFF-FRAME" in dp
    assert "records ONLY what this shot changes" in dp
    assert "never a screen zone" in dp
    assert "for a performer the" in dp and "frame does not show" in dp

    performance = stage_b2_performance_system_prompt()
    assert "6. WHO IS IN EACH PICTURE" in performance
    assert "subjects" in performance and "sub_shot_casts[0]" in performance and "sub_shot_casts[1]" in performance

    # The one-call board is told the same contract, so it is judged by the same verdict.
    single = scene_director_prompt(max_shot_seconds=10.0, continuity_predecessor=False,
                                   translation_supplied=False, narration_allowed=False)
    assert "Who moves, and who is in each picture" in single
    assert "blocking.state_changes[]" in single and "internal_cuts[].characters" in single
    assert "a window of the place alone leaves it empty as []" in single


def _with_blocking(blocking):
    return {"shots": [{**_door_b1(), "blocking": blocking}]}


ONE_PLACEMENT = [{"character": XIAO, "zone": "center_fg", "facing": "facing_camera",
                  "posture": IN_THE_DOORWAY, "props": []}]


def test_salvage_reads_a_change_written_the_way_a_model_might_write_it():
    patch, notes = parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT,
                                                     "state_changes": [
        {"who": C1, "start": "0", "end": 2.5, "from": "table_side", "to": "the south doorway",
                         "posture": "Standing", "prop_state": "on_table", "move": "rises and walks"},
    ]}), DPBlockingGroupPatch)
    change = patch.shots[0].blocking.state_changes[0]
    assert (change.subject, change.start_s, change.end_s) == (C1, 0.0, 2.5)
    assert (change.from_position, change.to_position, change.movement) == (
        "table_side", "the south doorway", "rises and walks",
    )
    assert (change.posture, change.prop_state) == ("standing", "planted_or_placed")
    for note in ("aliased_to_subject", "aliased_to_start_s", "aliased_to_from_position", "aliased_to_movement",
                 "normalized_to_standing", "synonym_folded_on_table_to_planted_or_placed"):
        assert any(note in n for n in notes), note


def test_salvage_drops_what_no_value_of_the_enums_spells_and_never_guesses():
    patch, notes = parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT,
                                                     "state_changes": [
        {"subject": C1, "start_s": 0.0, "end_s": 1.0, "posture": "crouching", "prop_state": ""},
    ]}), DPBlockingGroupPatch)
    change = patch.shots[0].blocking.state_changes[0]
    assert change.posture is None and change.prop_state is None
    assert any("unknown_value_dropped(crouching)" in n for n in notes)

    # A window that ends before it starts is not reordered: the validation refuses it.
    with pytest.raises(ValidationError):
        parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT, "state_changes": [
            {"subject": C1, "start_s": 3.0, "end_s": 1.0},
        ]}), DPBlockingGroupPatch)


def test_salvage_clamps_over_long_text_and_keeps_a_lists_cap():
    long = "x" * 400
    patch, notes = parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT,
                                                     "state_changes": [
        {"subject": C1, "start_s": 0.0, "end_s": 1.0, "to_position": long, "facing": long,
                         "movement": long},
    ]}), DPBlockingGroupPatch)
    change = patch.shots[0].blocking.state_changes[0]
    assert (len(change.to_position), len(change.facing), len(change.movement)) == (160, 120, 200)
    assert sorted(n.rsplit("_", 1)[-1] for n in notes if "clamped_to_" in n) == ["120", "160", "200"]

    many = [{"subject": C1, "start_s": 0.0, "end_s": 0.5} for _ in range(14)]
    patch, notes = parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT,
                                                     "state_changes": None}), DPBlockingGroupPatch)
    assert patch.shots[0].blocking.state_changes == []
    patch, notes = parse_with_salvage(_with_blocking({"axis": "group_1", "placements": ONE_PLACEMENT,
                                                     "state_changes": many}), DPBlockingGroupPatch)
    assert len(patch.shots[0].blocking.state_changes) == 12
    assert any(n.endswith("state_changes:truncated_to_12") for n in notes)


def test_salvage_reads_performer_lists_written_as_null_strings_or_too_long():
    board = SceneShotBoard.model_validate({"shots": [_cut_shot()]}).model_dump(mode="json")
    shot = board["shots"][0]
    shot["internal_cuts"][0]["characters"] = None
    shot["timeline"][0]["subjects"] = f"{C3} and {C1}"
    shot["timeline"][1]["subjects"] = [f"路人{index}" for index in range(9)]
    patched, notes = parse_with_salvage(board, SceneShotBoard)
    landed = patched.shots[0]
    assert landed.internal_cuts[0].characters is None
    assert [list(beat.subjects) for beat in landed.timeline] == [
        [C3, C1], [f"路人{index}" for index in range(6)],
    ]
    assert any(n.endswith("subjects:split_from_string") for n in notes)
    assert any(n.endswith("subjects:truncated_to_6") for n in notes)

    # Nobody's name is dropped for being unknown: the verdict, not the salvage, judges it.
    strange = SceneShotBoard.model_validate({"shots": [_cut_shot()]}).model_dump(mode="json")
    strange["shots"][0]["internal_cuts"][0]["characters"] = "路人"
    patched, _ = parse_with_salvage(strange, SceneShotBoard)
    assert patched.shots[0].internal_cuts[0].characters == ["路人"]
    refusal = engine.review_scene_board(patched.model_dump(mode="json"), _door_scene(), CTX)
    assert _cast_refusals(refusal, "SUBSHOT_CAST_NOT_IN_CAST") == [("S1", "路人", "sub_shot_cast", CUT_AT)]
