"""M1 convergence tests: visible cast, off-screen speakers, and tri-state empty semantics.

Verifies the ten M1 invariants across Stage A, B1, B2, Stage C, continuity_engine,
salvage, landing_rows, and ShotSpec JSON serialization — using the single existing
SceneStage / ShotSpec / continuity_engine pipeline with zero parallel state.
"""

from __future__ import annotations

import json

from shine.agents import acting_director as acting
from shine.agents import continuity_engine as engine
from shine.agents import scene_director as director
from shine.agents.crew_salvage import parse_with_salvage, sanitize_off_frame_prose_tokens
from shine.schemas import InternalCut, ShotSpec, TemporalBeat

GEN_A = "岳飞"
GEN_B = "金兀术"
AIDE = "副将"
C1, C2, C3 = "{{C1}}", "{{C2}}", "{{C3}}"
TOKENS = {C1: GEN_A, C2: GEN_B, C3: AIDE}
PLACE = "朱仙镇军帐"
CTX = {"max_shot_seconds": 10.0, "character_tokens": TOKENS}
CHUNK_CTX = {
    "max_shot_seconds": 10.0,
    "production_context": {
        "character_tokens": [
            {"token": C1, "character": GEN_A},
            {"token": C2, "character": GEN_B},
            {"token": C3, "character": AIDE},
        ]
    },
}


def _scene_two_speakers_one_visible():
    return {
        "location": PLACE,
        "beats": [
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "岳飞紧盯沙盘，副将自帐外禀报军情。",
                "characters": [GEN_A, AIDE],
                "spoken_lines": [
                    {"speaker": AIDE, "text": "禀报元帅，金兵前锋已至十里外。"},
                    {"speaker": GEN_A, "text": "传令各营，按兵不动。"},
                ],
                "beat_energy": "pressure",
            }
        ],
    }


def _scene_cut_to_empty():
    return {
        "location": PLACE,
        "beats": [
            {
                "beat_type": "action",
                "visible_action": "岳飞立于帐前发令。",
                "characters": [GEN_A],
                "spoken_lines": [{"speaker": GEN_A, "text": "鸣鼓。"}],
                "beat_energy": "calm",
            },
            {
                "beat_type": "action",
                "visible_action": "空旷的荒原上风沙卷地，无人踪影。",
                "characters": [GEN_A],
                "spoken_lines": [{"speaker": GEN_A, "text": "等他们过河。"}],
                "beat_energy": "calm",
            },
        ],
    }


def _shot_dict(
    *,
    shot_id: str = "S1",
    beat_ids: list[str] | None = None,
    placements: list[dict] | None = None,
    dialogue: list[dict] | None = None,
    visual: str = f"{C1} studies the sand table in tight close-up.",
    cuts: list[dict] | None = None,
    timeline: list[dict] | None = None,
    focus: str = C1,
    duration: float = 8.0,
) -> dict:
    return {
        "id": shot_id,
        "beat_ids": beat_ids if beat_ids is not None else ["B1"],
        "duration_s": duration,
        "visual_description": visual,
        "asset_ids": [],
        "location": PLACE,
        "dialogue": dialogue if dialogue is not None else [],
        "camera": {
            "composition": "Close-up framing on the sand table.",
            "shot_size": "CU",
            "angle": "Eye level",
            "lens": "85mm",
            "move": "static",
            "motive": "",
            "movement": "The camera holds still.",
            "lighting": "Dim oil lamp.",
            "camera_setup": "single_focus",
            "focus_subject": focus,
            "scene_angle": "front",
        },
        "ambience": "Wind rattling canvas.",
        "music": "none",
        "blocking": {
            "axis": "group_1",
            "placements": placements if placements is not None else [],
        },
        "environment": {
            "depth": "Tent wall behind the sand table.",
            "light": "Oil lamp overhead.",
            "micro_motion": "Lamp flame flickers.",
        },
        "timeline": timeline if timeline is not None else [
            {
                "start_s": 0.0,
                "end_s": duration,
                "action": visual,
                "expression": "Steady eyes.",
                "camera": "The camera holds still.",
                "subjects": [C1] if placements else [],
            }
        ],
        "entry_state": visual,
        "exit_state": (
            str(cuts[-1].get("visual_description") or visual)
            if cuts
            else visual
        ),
        "transition_motivation": "establishing_reset",
        "handoff_cue": "",
        "internal_cuts": cuts if cuts is not None else [],
    }


def test_tristate_serialization_preserves_none_vs_empty_vs_nonempty():
    # InternalCut: None omitted, [] kept, [A] kept.
    cut_legacy = InternalCut.model_validate({"start_s": 3.0, "beat_id": "B2", "visual_description": "Wind on sand."})
    assert cut_legacy.characters is None
    assert "characters" not in cut_legacy.model_dump(mode="json")

    cut_empty = InternalCut.model_validate({
        "start_s": 3.0, "beat_id": "B2", "visual_description": "Empty plain.", "characters": [],
    })
    assert cut_empty.characters == []
    assert cut_empty.model_dump(mode="json")["characters"] == []

    cut_named = InternalCut.model_validate({
        "start_s": 3.0, "beat_id": "B2", "visual_description": "General enters.", "characters": [GEN_A],
    })
    assert cut_named.characters == [GEN_A]
    assert cut_named.model_dump(mode="json")["characters"] == [GEN_A]

    # TemporalBeat: None omitted, [] kept, [A] kept.
    win_legacy = TemporalBeat.model_validate({"start_s": 0.0, "end_s": 4.0, "action": "Wind blows."})
    assert win_legacy.subjects is None
    assert "subjects" not in win_legacy.model_dump(mode="json")

    win_empty = TemporalBeat.model_validate({"start_s": 0.0, "end_s": 4.0, "action": "Wind blows.", "subjects": []})
    assert win_empty.subjects == []
    assert win_empty.model_dump(mode="json")["subjects"] == []

    win_named = TemporalBeat.model_validate({
        "start_s": 0.0, "end_s": 4.0, "action": "General nods.", "subjects": [GEN_A],
    })
    assert win_named.subjects == [GEN_A]
    assert win_named.model_dump(mode="json")["subjects"] == [GEN_A]


def test_salvage_and_acting_director_preserve_explicit_empty_subjects_and_tristate():
    # parse_with_salvage keeps None as None and [] as [] on SkeletonShot/SkeletonCut/TemporalBeat.
    raw_sk = {
        "scene_stage": {"layout_summary": "A wide battlefield.", "actors": []},
        "shots": [
            {
                "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
                "camera_setup": "establishing_wide", "scene_angle": "front",
                "transition_motivation": "establishing_reset",
                "framed_characters": [],
                "internal_cuts": [{"start_s": 2.5, "beat_ids": ["B2"], "characters": []}],
            },
            {
                "id": "S2", "beat_ids": ["B3"], "duration_s": 5.0,
                "camera_setup": "single_focus", "scene_angle": "reverse",
                "transition_motivation": "match_on_action",
            },
        ],
    }
    sk, _ = parse_with_salvage(raw_sk, director.SceneSkeleton)
    assert sk.shots[0].framed_characters == []
    assert sk.shots[0].internal_cuts[0].characters == []
    assert sk.shots[1].framed_characters is None

    # Acting Director salvage & apply_shot_patch preserve explicit subjects=[] vs omitted subjects=None.
    patch, err, _ = acting._salvage_one_shot_patch(
        {
            "shot_id": "S1",
            "windows": [
                {"start_s": 0.0, "end_s": 2.5, "action": "Dust swirls over the empty plain.",
                 "expression": "Still air.", "subjects": []},
                {"start_s": 2.5, "end_s": 5.0, "action": "Banners snap in wind.",
                 "expression": "Cold gust."},
            ],
            "deliveries": [],
        },
        idx=0,
    )
    assert err is None and patch is not None
    assert patch.windows[0].subjects == []
    assert patch.windows[1].subjects is None

    base_shot = _shot_dict(duration=5.0, placements=[], visual="Dust swirls over the empty plain.")
    plan = acting.PreSpeechPlan(
        target_pause_s=0.0,
        applied_pause_s=0.0,
        shift_s=0.0,
        exempt_reason="no_dialogue",
        adjusted_dialogue=[],
        window_slots=[{"start_s": 0.0, "end_s": 2.5}, {"start_s": 2.5, "end_s": 5.0}],
    )
    applied = acting.apply_shot_patch(base_shot, patch, plan, token_map=TOKENS)
    assert applied["timeline"][0]["subjects"] == []
    assert "subjects" not in applied["timeline"][1]


def test_offscreen_speaker_excluded_from_visible_cast_and_visual_tokens():
    scene = _scene_two_speakers_one_visible()
    # Only GEN_A is on frame; AIDE speaks off-screen.
    shot = _shot_dict(
        placements=[{
            "character": GEN_A, "zone": "center_fg", "facing": "facing_camera",
            "posture": "standing over the sand table", "props": [], "gaze_target": "sand table",
        }],
        dialogue=[
            {"speaker_id": AIDE, "text": "禀报元帅，金兵前锋已至十里外。", "start_s": 0.4, "end_s": 3.0},
            {"speaker_id": GEN_A, "text": "传令各营，按兵不动。", "start_s": 3.6, "end_s": 5.8},
        ],
        visual=f"{C1} stands alone over the sand table, listening to a report from outside the tent.",
        timeline=[{
            "start_s": 0.0, "end_s": 8.0,
            "action": f"{C1} rests a gloved hand on the sand table edge.",
            "expression": "Eyes narrow slightly.",
            "camera": "The camera holds still.",
            "subjects": [C1],
        }],
    )
    verdict = engine.review_scene_board({"shots": [shot]}, scene, CTX)
    assert verdict.accepted, verdict.refusals
    view = verdict.views[0]
    assert view.beat_cast == [GEN_A, AIDE]
    assert view.cast == [GEN_A]
    assert view.visible_subjects == [GEN_A]
    assert view.offscreen_speakers == [AIDE]
    assert view.sub_shots[0].visible_subjects == [GEN_A]

    # Acting director token allowlist must NOT contain off-screen speaker AIDE (C3).
    assert acting._allowed_tokens_for_shot(shot, TOKENS) == {C1: GEN_A}

    # Writing the off-screen speaker's token {{C3}} into visual prose MUST be refused.
    bad_shot = {**shot, "visual_description": f"{C1} listens as {C3} shouts from outside the tent."}
    bad_verdict = engine.review_scene_board({"shots": [bad_shot]}, scene, CTX)
    assert any(
        r["code"] == "PROSE_CHARACTER_NOT_IN_CAST" and r["token"] == C3
        for r in bad_verdict.refusals
    ), bad_verdict.refusals

    # Landing produces a valid ShotSpec with characters=[GEN_A] while preserving AIDE's dialogue line!
    rows, landed_verdict = director.landing_rows({"shots": [shot]}, scene, CTX)
    assert landed_verdict.accepted
    assert rows[0]["cast"] == [GEN_A]
    spec = ShotSpec.model_validate({
        "story_beat": rows[0]["visual"],
        "duration_target_s": rows[0]["duration_s"],
        "characters": rows[0]["cast"],
        "dialogue": rows[0]["dialogue"],
        "camera": rows[0]["camera"],
        "blocking": rows[0]["blocking"],
        "timeline": rows[0]["timeline"],
        "character_tokens": TOKENS,
    })
    assert spec.characters == [GEN_A]
    assert [line.speaker_id for line in spec.dialogue] == [AIDE, GEN_A]


def test_explicit_empty_internal_cut_does_not_fallback_and_blocks_performers():
    scene = _scene_cut_to_empty()
    shot = _shot_dict(
        beat_ids=["B1"],
        placements=[{
            "character": GEN_A, "zone": "center_fg", "facing": "facing_camera",
            "posture": "standing before the command tent", "props": [], "gaze_target": "distant plain",
        }],
        dialogue=[
            {"speaker_id": GEN_A, "text": "鸣鼓。", "start_s": 0.5, "end_s": 1.6},
            {"speaker_id": GEN_A, "text": "等他们过河。", "start_s": 4.6, "end_s": 6.4},
        ],
        visual=f"{C1} stands before the command tent.",
        cuts=[{
            "start_s": 4.0,
            "beat_ids": ["B2"],
            "visual_description": "Wide empty plain swept by dust, no person in view.",
            "camera": "The camera holds still.",
            "characters": [],
        }],
        timeline=[
            {
                "start_s": 0.0, "end_s": 4.0,
                "action": f"{C1} lifts one hand.",
                "expression": "Jaw set.",
                "camera": "The camera holds still.",
                "subjects": [C1],
            },
            {
                "start_s": 4.0, "end_s": 8.0,
                "action": "Dust curls across the empty plain.",
                "expression": "Still air.",
                "camera": "The camera holds still.",
                "subjects": [],
            },
        ],
        duration=8.0,
    )
    verdict = engine.review_scene_board({"shots": [shot]}, scene, CTX)
    assert verdict.accepted, verdict.refusals
    view = verdict.views[0]
    assert view.sub_shots[0].visible_subjects == [GEN_A]
    assert view.sub_shots[1].declared == []
    assert view.sub_shots[1].visible_subjects == []

    # B2 payload sub_shot_casts[1] must have empty allowed_tokens even though GEN_A speaks at 4.6s!
    plan = acting.compute_pre_speech_budget(shot, acting.shot_beat_energies(shot, scene))
    b2_payload = acting.build_stage_b2_payload(
        [(shot, plan, [])], narrative_spine={}, halo_context={}, token_map=TOKENS,
    )
    sub_casts = b2_payload["shots"][0]["sub_shot_casts"]
    assert sub_casts[0]["allowed_tokens"] == {C1: GEN_A}
    assert sub_casts[1]["allowed_tokens"] == {}

    # A window inside the empty post-cut picture that names GEN_A MUST trigger WINDOW_SUBJECT_NOT_VISIBLE.
    bad_win = {
        **shot,
        "timeline": [
            shot["timeline"][0],
            {**shot["timeline"][1], "subjects": [C1]},
        ],
    }
    bad_v = engine.review_scene_board({"shots": [bad_win]}, scene, CTX)
    assert any(r["code"] == "WINDOW_SUBJECT_NOT_VISIBLE" and r["character"] == GEN_A for r in bad_v.refusals)

    # Landing & ShotSpec preserve explicit characters=[] and subjects=[].
    rows, _ = director.landing_rows({"shots": [shot]}, scene, CTX)
    assert rows[0]["internal_cuts"][0]["characters"] == []
    assert rows[0]["timeline"][1]["subjects"] == []
    spec = ShotSpec.model_validate({
        "story_beat": rows[0]["visual"],
        "duration_target_s": rows[0]["duration_s"],
        "characters": rows[0]["cast"],
        "dialogue": rows[0]["dialogue"],
        "camera": rows[0]["camera"],
        "blocking": rows[0]["blocking"],
        "internal_cuts": rows[0]["internal_cuts"],
        "timeline": rows[0]["timeline"],
        "character_tokens": TOKENS,
    })
    dumped = spec.model_dump(mode="json")
    assert dumped["internal_cuts"][0]["characters"] == []
    assert dumped["timeline"][1]["subjects"] == []


def test_empty_shot_with_offscreen_dialogue_keeps_empty_cast():
    scene = {
        "location": PLACE,
        "beats": [{
            "beat_type": "action",
            "visible_action": "空旷沙场只有风沙，画外传来号令。",
            "characters": [GEN_A],
            "spoken_lines": [{"speaker": GEN_A, "text": "全军待命。"}],
            "beat_energy": "calm",
        }],
    }
    shot = _shot_dict(
        placements=[],
        dialogue=[{"speaker_id": GEN_A, "text": "全军待命。", "start_s": 1.0, "end_s": 2.6}],
        visual="Empty windswept plain under overcast sky.",
        focus="",
        timeline=[{
            "start_s": 0.0, "end_s": 5.0,
            "action": "Dust drifts across empty ground.",
            "expression": "Still terrain.",
            "camera": "The camera holds still.",
            "subjects": [],
        }],
        duration=5.0,
    )
    verdict = engine.review_scene_board({"shots": [shot]}, scene, CTX)
    assert verdict.accepted, verdict.refusals
    assert verdict.views[0].cast == []
    assert verdict.views[0].offscreen_speakers == [GEN_A]
    assert acting._allowed_tokens_for_shot(shot, TOKENS) == {}


def test_skeleton_to_board_stub_does_not_overwrite_focus_and_refuses_omitted_visibility():
    scene = _scene_two_speakers_one_visible()
    # 1. Single-speaker shot where director sets focus_subject to silent watcher GEN_A is NOT overwritten.
    scene_one_speaker = {
        "location": PLACE,
        "beats": [{
            "beat_type": "dialogue_exchange",
            "visible_action": "岳飞听副将禀报。",
            "characters": [GEN_A, AIDE],
            "spoken_lines": [{"speaker": AIDE, "text": "报。"}],
        }],
    }
    sk_focus = director.SceneSkeleton.model_validate({
        "scene_stage": {"layout_summary": "Command tent.", "actors": []},
        "shots": [{
            "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
            "camera_setup": "single_focus", "focus_subject": GEN_A,
            "scene_angle": "front", "transition_motivation": "establishing_reset",
            "framed_characters": [GEN_A],
        }],
    })
    stub, framed = director.skeleton_to_board_stub(sk_focus, scene_one_speaker, CHUNK_CTX)
    assert framed == [[GEN_A]]
    assert stub["shots"][0]["camera"]["focus_subject"] == GEN_A

    # 2. Newly generated skeleton omitting framed_characters or internal_cuts[].characters is refused.
    sk_missing = director.SceneSkeleton.model_validate({
        "scene_stage": {"layout_summary": "Command tent.", "actors": []},
        "shots": [{
            "id": "S1", "beat_ids": ["B1"], "duration_s": 8.0,
            "camera_setup": "establishing_wide", "scene_angle": "front",
            "transition_motivation": "establishing_reset",
            "internal_cuts": [{"start_s": 4.0, "beat_ids": ["B2"]}],
        }],
    })
    stub_missing, framed_missing = director.skeleton_to_board_stub(sk_missing, _scene_cut_to_empty(), CHUNK_CTX)
    assert framed_missing == [None]
    v_missing = engine.review_scene_board(stub_missing, _scene_cut_to_empty(), CHUNK_CTX, stage="skeleton")
    missing_fields = [r["field"] for r in v_missing.refusals if r["code"] == "MISSING_VISIBLE_CAST"]
    assert "framed_characters" in missing_fields
    assert "internal_cuts[].characters" in missing_fields

    # 3. Explicit framed_characters=[] passes Stage A skeleton gate without fallback.
    sk_empty = director.SceneSkeleton.model_validate({
        "scene_stage": {"layout_summary": "Empty plain.", "actors": []},
        "shots": [{
            "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
            "camera_setup": "establishing_wide", "scene_angle": "front",
            "transition_motivation": "establishing_reset",
            "framed_characters": [],
        }],
    })
    stub_empty, framed_empty = director.skeleton_to_board_stub(sk_empty, scene, CHUNK_CTX)
    assert framed_empty == [[]]
    assert stub_empty["shots"][0]["blocking"]["placements"] == []
    v_empty = engine.review_scene_board(stub_empty, scene, CHUNK_CTX, stage="skeleton")
    assert not any(r["code"] == "MISSING_VISIBLE_CAST" for r in v_empty.refusals)


def test_legacy_json_without_characters_or_subjects_keeps_compat_and_byte_identity():
    legacy_spec = {
        "story_beat": "岳飞立于帐中。",
        "duration_target_s": 6.0,
        "characters": [GEN_A],
        "dialogue": [],
        "camera": {"composition": "Medium shot.", "movement": "The camera holds still.",
                   "axis_rule": "never cross the line"},
        "internal_cuts": [{"start_s": 3.0, "beat_id": "B2", "visual_description": "He turns."}],
        "blocking": {"axis": "group_1", "placements": [
            {"character": GEN_A, "zone": "center_mg", "facing": "facing_camera", "posture": "standing", "props": []},
        ]},
        "timeline": [
            {"start_s": 0.0, "end_s": 3.0, "action": "He stands.", "expression": "Calm.",
             "camera": "The camera holds still."},
            {"start_s": 3.0, "end_s": 6.0, "action": "He turns.", "expression": "Alert.",
             "camera": "The camera holds still."},
        ],
    }
    parsed = ShotSpec.model_validate(legacy_spec)
    assert parsed.internal_cuts[0].characters is None
    assert all(b.subjects is None for b in parsed.timeline)
    dumped = parsed.model_dump(mode="json")
    for key, value in legacy_spec.items():
        assert json.dumps(dumped.get(key), sort_keys=True, ensure_ascii=False) == json.dumps(
            value, sort_keys=True, ensure_ascii=False
        ), key
    assert "characters" not in dumped["internal_cuts"][0]
    assert all("subjects" not in b for b in dumped["timeline"])

    # Legacy cut missing "characters" inherits opening visible cast (NOT off-screen speakers!).
    scene = _scene_cut_to_empty()
    legacy_cut_shot = _shot_dict(
        beat_ids=["B1"],
        placements=[{
            "character": GEN_A, "zone": "center_fg", "facing": "facing_camera",
            "posture": "standing", "props": [],
        }],
        dialogue=[
            {"speaker_id": GEN_A, "text": "鸣鼓。", "start_s": 0.5, "end_s": 1.6},
            {"speaker_id": GEN_A, "text": "等他们过河。", "start_s": 4.6, "end_s": 6.4},
        ],
        cuts=[{
            "start_s": 4.0, "beat_ids": ["B2"],
            "visual_description": f"{C1} looks out across the plain.",
            "camera": "The camera holds still.",
        }],
        timeline=[
            {"start_s": 0.0, "end_s": 4.0, "action": f"{C1} raises a hand.", "expression": "Steady.",
             "camera": "The camera holds still."},
            {"start_s": 4.0, "end_s": 8.0, "action": f"{C1} looks out.", "expression": "Steady.",
             "camera": "The camera holds still."},
        ],
    )
    views, refusals = engine.read_board({"shots": [legacy_cut_shot]}, scene, token_map=TOKENS)
    assert not refusals
    assert views[0].sub_shots[1].declared is None
    assert views[0].sub_shots[1].visible_subjects == [GEN_A]


def test_sanitize_off_frame_prose_tokens_strips_offscreen_speaker_gaze_token():
    board = {
        "shots": [
            _shot_dict(
                placements=[{
                    "character": GEN_A, "zone": "center_fg", "facing": "facing_camera",
                    "posture": "standing", "props": [],
                }],
                dialogue=[{"speaker_id": AIDE, "text": "禀报元帅。", "start_s": 0.5, "end_s": 1.8}],
                visual=f"{C1} glances off-frame toward {C3} while listening.",
            )
        ]
    }
    notes = sanitize_off_frame_prose_tokens(board, TOKENS)
    assert any(C3 in n for n in notes), notes
    assert C3 not in board["shots"][0]["visual_description"]
