"""M1 unit & integration tests: continuous visual context + internal-cut boundaries & timing."""

from __future__ import annotations

import json

import pytest

from shine.agents import continuity_engine as engine
from shine.agents import scene_director
from shine.agents.editorial_timing import editorial_timing_preview
from shine.director.contracts import (
    CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
    CONTINUITY_POLICY_LEGACY,
    DEFAULT_INTERNAL_CUT_PREROLL_S,
    episode_video_seconds,
    generation_seconds,
    planned_seconds,
    retime_shot_spec_preroll,
    shot_boundary_kind,
    shot_pre_roll_seconds,
)
from shine.schemas import ShotSpec


def _shot(
    sid: str,
    beat_ids: list[str],
    *,
    duration_s: float = 6.0,
    location: str = "钟表铺",
    motivation: str = "shot_reverse_shot",
    continuity_mode: str | None = None,
    handoff_cue: str = "reverse angle on speaker",
    shot_size: str = "MCU",
    cast: list[str] | None = None,
    dialogue: list[dict] | None = None,
    internal_cuts: list[dict] | None = None,
    state_changes: list[dict] | None = None,
) -> dict:
    names = cast if cast is not None else ["老周"]
    side_map = {"老周": ("left_fg", "facing_right"), "林晚": ("right_fg", "facing_left")}
    placements = [
        {
            "character": name,
            "zone": side_map.get(name, ("left_fg" if idx % 2 == 0 else "right_fg", "facing_right"))[0],
            "facing": side_map.get(name, ("left_fg", "facing_right" if idx % 2 == 0 else "facing_left"))[1],
            "posture": "standing behind the wooden counter",
            "props": [],
        }
        for idx, name in enumerate(names)
    ]
    row: dict = {
        "id": sid,
        "beat_ids": beat_ids,
        "duration_s": duration_s,
        "visual_description": "The performer holds steady under the warm lamp.",
        "asset_ids": [],
        "location": location,
        "dialogue": dialogue or [],
        "camera": {
            "composition": "Balanced framing across the wooden counter.",
            "shot_size": shot_size,
            "angle": "eye-level",
            "lens": "50mm",
            "move": "static",
            "motive": "",
            "movement": "The camera holds still.",
            "lighting": "Warm desk lamp key.",
            "scene_angle": "front",
        },
        "ambience": "Rain pattering steadily on the window.",
        "music": "none",
        "blocking": {
            "axis": "group_1",
            "placements": placements,
            **({"state_changes": state_changes} if state_changes else {}),
        },
        "environment": {
            "depth": "Wooden counter foreground, clock shelves behind.",
            "light": "Warm amber lamp key.",
            "micro_motion": "Dust drifting in the lamp beam.",
        },
        "timeline": [
            {
                "start_s": 0.0,
                "end_s": duration_s,
                "action": "Performer holds steady and listens.",
                "expression": "Calm eyes.",
                "camera": "The camera holds still.",
                "subjects": list(names),
            }
        ],
        "entry_state": "Performer stands behind the counter.",
        "exit_state": "Performer holds gaze across the counter.",
        "transition_motivation": motivation,
        "handoff_cue": handoff_cue,
        "internal_cuts": internal_cuts or [],
    }
    if continuity_mode is not None:
        row["continuity_mode"] = continuity_mode
    return row


def _scene(n_beats: int, *, location: str = "钟表铺", dialogue_by_beat: dict[int, list[dict]] | None = None) -> dict:
    beats = []
    for i in range(1, n_beats + 1):
        lines = (dialogue_by_beat or {}).get(i, [])
        chars = list(dict.fromkeys(["老周", "林晚", *(ln["speaker"] for ln in lines)]))
        beats.append({
            "beat_type": "dialogue" if lines else "action",
            "visible_action": f"第 {i} 拍动作。",
            "characters": chars,
            "spoken_lines": lines,
        })
    return {"location": location, "beats": beats}


def test_new_policy_boundary_classification_opening_continuous_internal_cut_and_reset():
    scene = _scene(5)
    board = {
        "schema_version": "1.0",
        "shots": [
            # S1: opening shot -> independent cut, P=0
            _shot("S1", ["B1"], duration_s=6.0, motivation="establishing_reset", shot_size="WS", cast=["老周", "林晚"]),
            # S2: continuous action same scale -> continuous last_frame, P=0
            _shot("S2", ["B2"], duration_s=6.0, motivation="continuous_action", shot_size="WS", cast=["老周", "林晚"]),
            # S3: reverse angle -> default last_frame + internal_cut, P=0.5, cast not inflated
            _shot("S3", ["B3"], duration_s=5.5, motivation="shot_reverse_shot", shot_size="MCU", cast=["林晚"]),
            # S4: scene/location change without explicit reset -> still default last_frame + internal_cut
            _shot(
                "S4", ["B4"], duration_s=5.5, location="雨巷",
                motivation="time_or_space_jump", shot_size="WS", cast=["老周"],
            ),
            # S5: explicit reset (continuity_mode='cut' + reset motivation/cue) -> independent cut, P=0
            _shot(
                "S5", ["B5"], duration_s=6.0, location="雨巷", motivation="time_or_space_jump",
                continuity_mode="cut", handoff_cue="flashback memory reset", shot_size="WS", cast=["老周"],
            ),
        ],
    }
    ctx = {
        "max_shot_seconds": 10.0,
        "continuity_predecessor": False,
        "registered_locations": ["钟表铺", "雨巷"],
        "board_continuity_policy": CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
        "internal_cut_preroll_s": DEFAULT_INTERNAL_CUT_PREROLL_S,
    }
    rows, verdict = scene_director.landing_rows(board, scene, ctx)
    assert verdict.accepted, verdict.refusals

    assert [(r["id"], r["mode"], r["boundary_kind"], r.get("pre_roll_s", 0.0)) for r in rows] == [
        ("S1", "cut", "independent", 0.0),
        ("S2", "last_frame", "continuous", 0.0),
        ("S3", "last_frame", "internal_cut", 0.5),
        ("S4", "last_frame", "internal_cut", 0.5),
        ("S5", "cut", "independent", 0.0),
    ]
    # S3 cast is ONLY its post-cut visible cast, never polluted by S2's 老周.
    assert rows[2]["cast"] == ["林晚"]
    # Physical generation durations: S3 = 5.5 + 0.5 = 6.0, S4 = 5.5 + 0.5 = 6.0
    assert [r["duration_s"] for r in rows] == [6.0, 6.0, 6.0, 6.0, 6.0]


def test_cross_unit_predecessor_inherits_and_cross_episode_resets():
    scene = _scene(2)
    board = {
        "schema_version": "1.0",
        "shots": [
            _shot("S1", ["B1"], duration_s=5.5, motivation="shot_reverse_shot", cast=["老周"]),
            _shot("S2", ["B2"], duration_s=5.5, motivation="eyeline_match", cast=["林晚"]),
        ],
    }
    # Cross-unit inside same episode: S1 inherits predecessor via internal_cut!
    rows_pred, v_pred = scene_director.landing_rows(
        board,
        scene,
        {
            "max_shot_seconds": 10.0,
            "continuity_predecessor": True,
            "board_continuity_policy": CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
        },
    )
    assert v_pred.accepted, v_pred.refusals
    assert rows_pred[0]["mode"] == "last_frame"
    assert rows_pred[0]["boundary_kind"] == "internal_cut"
    assert rows_pred[0]["pre_roll_s"] == 0.5

    # Cross-episode (no predecessor): S1 resets cleanly to cut/independent!
    rows_ep2, v_ep2 = scene_director.landing_rows(
        board,
        scene,
        {
            "max_shot_seconds": 10.0,
            "continuity_predecessor": False,
            "board_continuity_policy": CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
        },
    )
    assert v_ep2.accepted, v_ep2.refusals
    assert rows_ep2[0]["mode"] == "cut"
    assert rows_ep2[0]["boundary_kind"] == "independent"
    assert rows_ep2[1]["mode"] == "last_frame"
    assert rows_ep2[1]["boundary_kind"] == "internal_cut"


def test_single_coordinate_shift_for_dialogue_timeline_internal_cuts_and_state_changes():
    scene = _scene(
        3,
        dialogue_by_beat={
            2: [{"speaker": "老周", "text": "表修好了。"}],
            3: [{"speaker": "林晚", "text": "多谢周师傅。"}],
        },
    )
    board = {
        "schema_version": "1.0",
        "shots": [
            _shot("S1", ["B1"], duration_s=5.0, motivation="establishing_reset", cast=["老周"]),
            _shot(
                "S2",
                ["B2"],
                duration_s=7.0,
                motivation="shot_reverse_shot",
                cast=["老周"],
                dialogue=[
                    {"speaker_id": "老周", "text": "表修好了。", "start_s": 0.4, "end_s": 2.0},
                    {"speaker_id": "林晚", "text": "多谢周师傅。", "start_s": 4.0, "end_s": 5.8},
                ],
                internal_cuts=[
                    {
                        "start_s": 3.5,
                        "beat_ids": ["B3"],
                        "visual_description": "Close-up on the second speaker nodding.",
                        "camera": "The camera holds still.",
                        "characters": ["林晚"],
                    }
                ],
                state_changes=[
                    {
                        "subject": "老周",
                        "start_s": 0.5,
                        "end_s": 2.5,
                        "movement": "places watch on counter",
                    }
                ],
            ),
        ],
    }
    ctx = {
        "max_shot_seconds": 8.0,
        "continuity_predecessor": False,
        "board_continuity_policy": CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
        "internal_cut_preroll_s": 0.5,
    }
    rows, verdict = scene_director.landing_rows(board, scene, ctx)
    assert verdict.accepted, verdict.refusals
    s2 = rows[1]
    assert s2["pre_roll_s"] == 0.5
    assert s2["duration_s"] == 7.5  # G = 7.0 + 0.5 <= 8.0
    # Dialogue shifted exactly once by +0.5s; [0, 0.5) has no speech.
    assert [(d["start_s"], d["end_s"]) for d in s2["dialogue"]] == [(0.9, 2.5), (4.5, 6.3)]
    # Story internal cut shifted once by +0.5s.
    assert s2["internal_cuts"][0]["start_s"] == 4.0
    # Timeline shifted once by +0.5s.
    assert (s2["timeline"][0]["start_s"], s2["timeline"][0]["end_s"]) == (0.5, 7.5)
    # State changes shifted once by +0.5s.
    assert (s2["blocking"]["state_changes"][0]["start_s"], s2["blocking"]["state_changes"][0]["end_s"]) == (1.0, 3.0)

    # Validate landed ShotSpec & duration projections (E vs G).
    spec = ShotSpec.model_validate({
        "story_beat": s2["visual"],
        "duration_target_s": s2["duration_s"],
        "characters": s2["cast"],
        "dialogue": s2["dialogue"],
        "internal_cuts": s2["internal_cuts"],
        "timeline": s2["timeline"],
        "blocking": s2["blocking"],
        "continuity": {
            "mode": "last_frame",
            "previous_shot_id": "shot-1",
            "boundary_kind": "internal_cut",
            "pre_roll_s": 0.5,
        },
    })
    assert generation_seconds(spec) == 7.5
    assert shot_pre_roll_seconds(spec) == 0.5
    assert planned_seconds(spec) == 7.0
    assert shot_boundary_kind(spec) == "internal_cut"
    assert episode_video_seconds([spec], target_seconds=60.0) == 7.0

    # Retiming back to cut (P=0) restores exact story-time coordinates!
    reset_spec = retime_shot_spec_preroll(
        spec, target_pre_roll_s=0.0, max_shot_seconds=8.0, boundary_kind="independent", mode="cut"
    )
    assert reset_spec.duration_target_s == 7.0
    assert [(d.start_s, d.end_s) for d in reset_spec.dialogue] == [(0.4, 2.0), (4.0, 5.8)]
    assert reset_spec.internal_cuts[0].start_s == 3.5
    assert reset_spec.continuity.pre_roll_s is None


@pytest.mark.parametrize("cap_s", [5.0, 8.0, 10.0])
def test_preroll_never_sneaks_past_user_max_shot_seconds(cap_s: float):
    scene = _scene(2)
    board = {
        "schema_version": "1.0",
        "shots": [
            _shot("S1", ["B1"], duration_s=cap_s, motivation="establishing_reset", cast=["老周"]),
            # Story duration equals cap_s -> G = cap_s + 0.5 > cap_s -> MUST refuse!
            _shot("S2", ["B2"], duration_s=cap_s, motivation="shot_reverse_shot", cast=["林晚"]),
        ],
    }
    verdict = engine.review_scene_board(
        board,
        scene,
        {
            "max_shot_seconds": cap_s,
            "continuity_predecessor": False,
            "board_continuity_policy": CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT,
            "internal_cut_preroll_s": 0.5,
        },
    )
    assert not verdict.accepted
    over = [r for r in verdict.refusals if r["code"] == "SHOT_DURATION_OVER_LIMIT"]
    assert len(over) == 1
    assert over[0]["shot_id"] == "S2"
    assert over[0]["duration_s"] == round(cap_s + 0.5, 3)


def test_editorial_timing_rebalances_20s_table_under_10s_cap_with_preroll():
    # Plan §5.2 example: 20s effective across 10 x 2.0s editorial shots with 10s cap & 0.5s pre-roll.
    lines = ["| # | 切点 | 时长 |", "|---|---|---|"]
    t = 0.0
    for i in range(1, 11):
        lines.append(f"| {i} | {t:.1f} | 2.0s |")
        t += 2.0
    brief = "\n".join(lines)
    timing = editorial_timing_preview(brief, max_segment_s=10.0, pre_roll_s=0.5)
    assert timing is not None
    assert timing["total_s"] == 20.0
    segs = timing["segments"]
    assert len(segs) == 3
    # Every segment's physical generation duration stays inside [4.0, 10.0] and effective sum == 20.0!
    assert sum(s["effective_duration_s"] for s in segs) == 20.0
    for idx, seg in enumerate(segs):
        expected_pr = 0.0 if idx == 0 else 0.5
        assert seg["pre_roll_s"] == expected_pr
        assert 4.0 <= seg["generation_duration_s"] <= 10.0


def test_legacy_board_and_legacy_shotspec_remain_byte_identical():
    # Legacy ShotSpec without boundary_kind / pre_roll_s omits both keys completely.
    legacy = ShotSpec.model_validate({
        "story_beat": "A lantern swings in the wind.",
        "duration_target_s": 6.0,
        "continuity": {"mode": "last_frame", "previous_shot_id": "shot-1"},
    })
    dumped = legacy.model_dump(mode="json")
    assert "boundary_kind" not in dumped["continuity"]
    assert "pre_roll_s" not in dumped["continuity"]
    assert planned_seconds(legacy) == 6.0
    assert generation_seconds(legacy) == 6.0
    assert shot_pre_roll_seconds(legacy) == 0.0
    assert shot_boundary_kind(legacy) == "continuous"

    # Legacy board without continuity_policy still routes through legacy verdict.
    scene = _scene(2)
    board = {
        "schema_version": "1.0",
        "shots": [
            _shot("S1", ["B1"], duration_s=6.0, motivation="establishing_reset", cast=["老周"]),
            _shot("S2", ["B2"], duration_s=6.0, motivation="shot_reverse_shot", cast=["林晚"]),
        ],
    }
    verdict = engine.review_scene_board(board, scene, {"max_shot_seconds": 10.0, "continuity_predecessor": False})
    assert engine.resolve_board_continuity_policy(board, {}) == CONTINUITY_POLICY_LEGACY
    assert verdict.accepted
    assert [b["mode"] for b in verdict.boundaries] == ["cut", "cut"]
    assert json.loads(json.dumps(dumped)) == dumped


def test_shotspec_rejects_dialogue_inside_preroll_window():
    with pytest.raises(ValueError, match="pre_roll_s"):
        ShotSpec.model_validate({
            "story_beat": "Speaker answers after cut.",
            "duration_target_s": 6.5,
            "dialogue": [{"speaker_id": "老周", "text": "你好", "start_s": 0.2, "end_s": 1.5}],
            "continuity": {
                "mode": "last_frame",
                "previous_shot_id": "shot-1",
                "boundary_kind": "internal_cut",
                "pre_roll_s": 0.5,
            },
        })
