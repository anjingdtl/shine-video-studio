"""Phase 1 tests: CharacterPlacement world/prop fields, crew_salvage aliases/synonyms,
the four universal continuity axioms, and H3PromptCompiler 2.10.0 with byte-exact
<= 2.9.0 historical replay.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from shine.agents import continuity_engine as engine
from shine.agents.crew_salvage import parse_with_salvage
from shine.agents.scene_director import DirectedCamera, SceneShotBoard, landing_rows
from shine.h3.compiler import (
    COMPILER_VERSION,
    LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
    SKILL_SHA256,
    H3PromptCompiler,
)
from shine.h3.rulebook import PACK_ID, H3RulebookRegistry, RulePack, builtin_manifest, digest
from shine.h3.spec_review import review_h3_prompt
from shine.schemas import (
    CharacterPlacement,
    DialogueLine,
    Facing,
    FrameZone,
    GenerationMode,
    ShotSpec,
    StyleBible,
)
from tests.test_h3_compiler_v29_immersion import (
    REPLAY_BASELINE,
    REPLAY_VERSIONS,
    SPEC_SNAPSHOT_SHA256,
    STYLE,
    modao,
    replay_cases,
    scene_front,
    subject_an,
    subject_li,
)

pytestmark = pytest.mark.unit


def _rulebook_violations(compiled, spec: ShotSpec, manifest, style: StyleBible = STYLE) -> list[str]:
    pack = RulePack(id=PACK_ID, manifest=builtin_manifest(), sha256=digest(builtin_manifest()))
    req = SimpleNamespace(
        compiler_version=compiled.compiler_version,
        shot_spec=spec,
        style_snapshot=style,
        reference_manifest=manifest,
        generation_mode=compiled.mode,
        project_language="Chinese",
        compiled_prompt=compiled.prompt,
        prompt_sha256=compiled.prompt_sha256,
        compiled_prompt_sections=compiled.sections,
        manual_prompt=False,
        rulepack_id=PACK_ID,
        rulepack_hash=pack.sha256,
        rule_version=compiled.rule_version,
        prompt_skill_hash=SKILL_SHA256,
        style_version_id=spec.style_version_id,
        style_hash=digest(style.model_dump(mode="json")),
        expected_duration_s=spec.duration_target_s,
    )
    report = H3RulebookRegistry().validate(req, pack)
    return [] if report.passed else [str(v) for v in report.violations]


def _review(compiled, spec: ShotSpec) -> list[dict]:
    labels = set(compiled.labels)
    labels |= {f"<Picture {i}>" for i in range(1, len(labels) + 2)}
    return review_h3_prompt(
        compiled.prompt,
        compiled.sections,
        mode=compiled.mode.value,
        dialogue=spec.dialogue,
        duration_s=spec.duration_target_s,
        defined_labels=labels,
    )


# --- 1. Zero-drift serialization & <= 2.9.0 byte-identical replay ----------------


def test_character_placement_world_fields_omit_when_empty_and_replay_290():
    plain = CharacterPlacement(
        character="李嗣业",
        zone=FrameZone.CENTER_FG,
        facing=Facing.FACING_CAMERA,
        posture="standing",
        props=["modao"],
    )
    dumped = plain.model_dump(mode="json")
    assert list(dumped) == ["character", "zone", "facing", "posture", "props"]
    assert "gaze_target" not in dumped and "prop_state" not in dumped

    # Stored pre-2.10 ShotSpec bytes and hash stay 100% identical.
    stored_slam = replay_cases()["silent_vanguard_slam"]["spec"]
    stored_bytes = json.dumps(stored_slam.model_dump(mode="json"), ensure_ascii=False).encode()
    assert hashlib.sha256(stored_bytes).hexdigest() == SPEC_SNAPSHOT_SHA256

    # Populated fields round-trip cleanly.
    rich = CharacterPlacement(
        character="李嗣业",
        zone=FrameZone.LEFT_MG,
        facing=Facing.THREE_QUARTER_RIGHT,
        posture="standing on foot",
        props=["modao"],
        gaze_target="{{C2}}",
        prop_state="planted_or_placed",
    )
    rich_dump = rich.model_dump(mode="json")
    assert rich_dump["gaze_target"] == "{{C2}}"
    assert rich_dump["prop_state"] == "planted_or_placed"
    assert CharacterPlacement.model_validate(rich_dump).model_dump(mode="json") == rich_dump

    # Every released version <= 2.9.0 replays byte-identically and ignores new 2.10 fields.
    assert LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION in REPLAY_VERSIONS
    assert COMPILER_VERSION == "shine-h3-compiler/2.21.0"
    for name, case in replay_cases().items():
        for ver in REPLAY_VERSIONS:
            compiled = H3PromptCompiler().compile(
                spec=case["spec"],
                style=case.get("style", STYLE),
                manifest=case["manifest"],
                project_language="Chinese",
                mode_hint=case["mode"],
                compiler_version=ver,
            )
            assert compiled.prompt_sha256 == REPLAY_BASELINE[name][ver], (name, ver)

    slam_payload = stored_slam.model_dump(mode="json")
    slam_payload["blocking"]["placements"][0]["gaze_target"] = "{{C2}}"
    slam_payload["blocking"]["placements"][0]["prop_state"] = "planted_or_placed"
    slam_v210_spec = ShotSpec.model_validate(slam_payload)
    c29 = H3PromptCompiler().compile(
        spec=slam_v210_spec,
        style=STYLE,
        manifest=replay_cases()["silent_vanguard_slam"]["manifest"],
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
    )
    assert c29.prompt_sha256 == REPLAY_BASELINE["silent_vanguard_slam"][LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION]


# --- 2. crew_salvage synonym folding & soft degradation --------------------------


def test_crew_salvage_normalizes_camera_setup_prop_state_and_scene_stage_aliases():
    cam, notes = parse_with_salvage(
        {
            "composition": "Dynamic clash around the two commanders.",
            "move": "orbit",
            "motive": "follow the blade lock",
            "movement": "Camera orbits around both leads.",
            "setup": "orbit",
            "focus": "{{C1}}, {{C2}}",
        },
        DirectedCamera,
    )
    assert cam.camera_setup == "dynamic_orbit"
    assert cam.focus_subject == "{{C1}}, {{C2}}"
    assert any("camera_setup" in n or "setup" in n for n in notes)

    for raw_setup, expected in (
        ("two_shot", "flank_axis_two_shot"),
        ("flank", "flank_axis_two_shot"),
        ("close_up", "single_focus"),
        ("single", "single_focus"),
        ("counter_shot", "reverse_focus"),
        ("ots", "ots_focus"),
        ("master_wide", "establishing_wide"),
        ("detail", "insert_detail"),
    ):
        parsed_cam, _ = parse_with_salvage(
            {"composition": "Frame", "movement": "The camera holds still.", "camera_setup": raw_setup},
            DirectedCamera,
        )
        assert parsed_cam.camera_setup == expected

    # Unknown camera_setup degrades to None without ValidationError.
    unknown_cam, u_notes = parse_with_salvage(
        {"composition": "Frame", "movement": "The camera holds still.", "camera_setup": "quantum_helicopter"},
        DirectedCamera,
    )
    assert unknown_cam.camera_setup is None
    assert any("unknown_value_dropped" in n for n in u_notes)

    for raw_state, expected_state in (
        ("planted", "planted_or_placed"),
        ("buried", "planted_or_placed"),
        ("on_table", "planted_or_placed"),
        ("unsheathed", "drawn"),
        ("sheathed", "concealed"),
        ("in_hand", "held"),
    ):
        pl, _ = parse_with_salvage(
            {
                "character": "李嗣业",
                "zone": "left_mg",
                "facing": "facing_right",
                "gaze": "{{C2}}",
                "weapon_state": raw_state,
            },
            CharacterPlacement,
        )
        assert pl.gaze_target == "{{C2}}"
        assert pl.prop_state == expected_state

    unknown_pl, pl_notes = parse_with_salvage(
        {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right", "prop_state": "hovering_in_void"},
        CharacterPlacement,
    )
    assert unknown_pl.prop_state is None
    assert any("unknown_value_dropped" in n for n in pl_notes)

    # Full SceneShotBoard stage aliases normalize cleanly.
    board, _ = parse_with_salvage(
        {
            "stage": {
                "layout": "Counter separates shopkeeper and guest.",
                "actors": [{"name": "老周", "zone": "behind_counter", "faces": "客人", "stance": None}],
                "ecology": None,
            },
            "shots": [
                {
                    "id": "S1",
                    "beat_ids": ["B1"],
                    "duration_s": 5.0,
                    "visual_description": "{{C1}} stands behind the counter.",
                    "location": "钟表铺",
                    "camera": {"composition": "Medium close.", "movement": "The camera holds still."},
                    "blocking": {
                        "axis": "counter",
                        "placements": [
                            {"character": "老周", "zone": "left_mg", "facing": "facing_right",
                             "posture": "standing", "props": [], "gaze": None, "prop_state": None}
                        ],
                    },
                    "environment": {"depth": "Counter.", "light": "Warm lamp.", "micro_motion": "Dust."},
                    "timeline": [
                        {"start_s": 0.0, "end_s": 5.0, "action": "{{C1}} pauses.", "expression": "Eyes steady."}
                    ],
                    "entry_state": "{{C1}} stands behind counter.",
                    "exit_state": "{{C1}} looks forward.",
                    "transition_motivation": "establishing_reset",
                }
            ],
        },
        SceneShotBoard,
    )
    assert board.scene_stage is not None
    assert board.scene_stage.actors[0].character == "老周"
    assert board.scene_stage.extras_ecology == ""


# --- 3. H3PromptCompiler 2.10.0 camera-first, gaze, prop_state, closed-mouth ----


def test_compiler_210_camera_first_eliminates_lens_bait_and_shields_internal_keys():
    spec = ShotSpec(
        story_beat="{{C1}} and {{C2}} lock eyes across the vanguard.",
        duration_target_s=6.0,
        style_version_id="style-v1",
        characters=["李嗣业", "安守忠"],
        character_tokens={"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
        camera={
            "composition": "Side-flank medium two-shot across open loess.",
            "shot_size": "MS",
            "movement": "Slow push in toward the confrontation.",
            "move": "push_in",
            "camera_setup": "flank_axis_two_shot",
            "focus_subject": "{{C1}}, {{C2}}",
            "scene_angle": "left",
            "camera_height": "low_angle",
        },
        blocking={
            "axis": "battle",
            "placements": [
                {
                    "character": "李嗣业",
                    "zone": "left_mg",
                    "facing": "three_quarter_right",
                    "posture": "standing gripping modao",
                    "props": ["Tang modao"],
                    "gaze_target": "{{C2}}",
                    "prop_state": "held",
                },
                {
                    "character": "安守忠",
                    "zone": "right_mg",
                    "facing": "three_quarter_left",
                    "posture": "mounted on black warhorse",
                    "props": ["curved saber"],
                    "gaze_target": "{{C1}}",
                    "prop_state": "held",
                },
            ],
        },
        timeline=[
            {
                "start_s": 0.0,
                "end_s": 6.0,
                "action": "{{C1}} and {{C2}} hold ground face-to-face.",
                "expression": "Jawlines tighten, eyes unblinking.",
                "camera": "Slow push in.",
                "sfx": "wind over dry loess and creaking armor",
            }
        ],
        entry_state="Both commanders stand face-to-face across the dusty vanguard.",
        exit_state="Both hold their weapons steady.",
    )
    manifest = [subject_li(), subject_an(), scene_front("<Picture 3>")]
    compiled = H3PromptCompiler().compile(
        spec=spec, style=STYLE, manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    desc = compiled.sections["detailed_description"]
    assert compiled.compiler_version == COMPILER_VERSION == "shine-h3-compiler/2.21.0"
    # Camera-first: camera vantage comes BEFORE In frame: and It opens on.
    assert desc.index("Camera positioned on the flank of the confrontation axis") < desc.index("In frame:")
    assert desc.index("In frame:") < desc.index("It opens on")
    assert "framing <Subject 1> (left) and <Subject 2> (right) on the same depth plane directly face-to-face" in desc
    # No lens-baiting three-quarter wording and no leaked internal enum keys.
    assert "turned three-quarter toward" not in compiled.prompt
    assert "angled toward screen-right" in desc
    assert "gaze fixed on <Subject 2>" in desc and "gaze fixed on <Subject 1>" in desc
    for leaked in ("camera_setup", "focus_subject", "flank_axis_two_shot", "scene_angle", "low_angle"):
        assert leaked not in desc
    assert _review(compiled, spec) == []
    assert _rulebook_violations(compiled, spec, manifest) == []


def test_compiler_210_prop_state_eliminates_holding_when_planted_or_concealed():
    planted_spec = ShotSpec(
        story_beat="{{C1}} grips the planted modao and wrenches it free.",
        duration_target_s=6.0,
        style_version_id="style-v1",
        characters=["李嗣业"],
        character_tokens={"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
        camera={
            "composition": "Tight angle on {{C1}} over the planted blade.",
            "shot_size": "MCU",
            "movement": "Slow push in.",
            "camera_setup": "single_focus",
            "focus_subject": "{{C1}}",
        },
        blocking={
            "axis": "battle",
            "placements": [
                {
                    "character": "李嗣业",
                    "zone": "center_fg",
                    "facing": "facing_right",
                    "posture": "standing beside the planted blade",
                    "props": ["Tang modao"],
                    "gaze_target": "安守忠",  # raw Chinese name in single shot resolves safely off-frame
                    "prop_state": "planted_or_placed",
                }
            ],
        },
        timeline=[
            {
                "start_s": 0.0,
                "end_s": 6.0,
                "action": "{{C1}} wrenches the modao out of the earth.",
                "expression": "Brows lock tight, jaw clenches.",
                "camera": "Slow push in.",
                "sfx": "iron blade tearing from packed loess",
            }
        ],
        entry_state="The modao stands planted blade-down in the loess.",
        exit_state="{{C1}} holds the modao upright.",
    )
    manifest = [subject_li(), scene_front("<Picture 2>"), modao("<Picture 3>")]
    compiled = H3PromptCompiler().compile(
        spec=planted_spec, style=STYLE, manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    desc = compiled.sections["detailed_description"]
    assert "holding Tang modao" not in desc
    assert "with hands gripping the already-planted/placed Tang modao from 0.0s" in desc
    assert "without turning to the lens" in desc
    assert "gaze fixed on the opposing counterpart" in desc
    assert "<Subject 2>" not in compiled.prompt  # never emits unresolved off-cast subject
    assert _review(compiled, planted_spec) == []
    assert _rulebook_violations(compiled, planted_spec, manifest) == []

    # Posture fallback when prop_state is None also prevents "holding".
    posture_only = planted_spec.model_copy(
        update={
            "blocking": {
                "axis": "battle",
                "placements": [
                    {
                        "character": "李嗣业",
                        "zone": "center_fg",
                        "facing": "facing_right",
                        "posture": "standing gripping the modao planted in the ground",
                        "props": ["Tang modao"],
                    }
                ],
            }
        }
    )
    c_posture = H3PromptCompiler().compile(
        spec=posture_only, style=STYLE, manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    assert "holding Tang modao" not in c_posture.sections["detailed_description"]
    assert "already-planted/placed Tang modao from 0.0s" in c_posture.sections["detailed_description"]

    # Concealed prop_state omits 0.0s held prop.
    concealed_spec = planted_spec.model_copy(
        update={
            "blocking": {
                "axis": "battle",
                "placements": [
                    {
                        "character": "李嗣业",
                        "zone": "center_fg",
                        "facing": "facing_right",
                        "posture": "hand resting near coat pocket",
                        "props": ["brass key"],
                        "prop_state": "concealed",
                    }
                ],
            }
        }
    )
    c_concealed = H3PromptCompiler().compile(
        spec=concealed_spec, style=STYLE, manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    assert "holding brass key" not in c_concealed.sections["detailed_description"]
    assert "brass key" not in c_concealed.sections["detailed_description"].split("In frame:")[1].split(".")[0]


def test_compiler_210_locks_silent_performer_mouth_on_two_subject_single_speaker_line():
    spec = ShotSpec(
        story_beat="{{C1}} speaks while {{C2}} listens.",
        duration_target_s=6.0,
        style_version_id="style-v1",
        characters=["李嗣业", "安守忠"],
        character_tokens={"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
        dialogue=[DialogueLine(speaker_id="李嗣业", text="今日之战，不死不休！", start_s=1.0, end_s=3.5)],
        camera={
            "composition": "Medium flank two-shot.",
            "movement": "The camera holds still.",
            "camera_setup": "flank_axis_two_shot",
            "focus_subject": "李嗣业",
        },
        blocking={
            "axis": "battle",
            "placements": [
                {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right", "gaze_target": "{{C2}}"},
                {"character": "安守忠", "zone": "right_mg", "facing": "facing_left", "gaze_target": "{{C1}}"},
            ],
        },
    )
    manifest = [subject_li(), subject_an(), scene_front("<Picture 3>")]
    compiled = H3PromptCompiler().compile(
        spec=spec, style=STYLE, manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    expected_line = (
        "<d>[Chinese] 今日之战，不死不休！</d> while the silent performer keeps mouth firmly "
        "closed and gaze fixed on <Subject 1>"
    )
    assert expected_line in compiled.prompt
    assert _review(compiled, spec) == []
    assert _rulebook_violations(compiled, spec, manifest) == []

    # 2.9.0 did not add the silent-performer lock clause.
    c29 = H3PromptCompiler().compile(
        spec=spec,
        style=STYLE,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
    )
    assert "while the silent performer keeps mouth firmly closed" not in c29.prompt


# --- 4. Four universal continuity axioms in continuity_engine ------------------


def _battle_scene_4plus() -> dict:
    return {
        "location": "香积寺外旷野",
        "beats": [
            {
                "beat_type": "establishing",
                "visible_action": "两军阵前对峙。",
                "characters": ["李嗣业", "安守忠"],
                "spoken_lines": [],
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "安守忠勒马劝降。",
                "characters": ["李嗣业", "安守忠"],
                "spoken_lines": [{"speaker": "安守忠", "text": "速速下马受降！"}],
            },
            {
                "beat_type": "action",
                "visible_action": "李嗣业插刀立誓。",
                "characters": ["李嗣业"],
                "spoken_lines": [{"speaker": "李嗣业", "text": "今日不死不休！"}],
            },
            {
                "beat_type": "action",
                "visible_action": "李嗣业拔刀迎战安守忠。",
                "characters": ["李嗣业", "安守忠"],
                "spoken_lines": [],
            },
        ],
    }


def _make_shot(
    sid: str,
    beat_id: str,
    *,
    placements: list[dict],
    dialogue: list[dict] | None = None,
    scene_angle: str = "front",
    camera_setup: str | None = None,
    focus_subject: str = "",
    visual: str = "{{C1}} stands on open loess.",
    entry_state: str = "{{C1}} stands steady.",
    exit_state: str = "{{C1}} holds ground.",
    timeline_action: str = "{{C1}} steadies his grip.",
    motivation: str = "shot_reverse_shot",
) -> dict:
    return {
        "id": sid,
        "beat_ids": [beat_id],
        "duration_s": 6.0,
        "visual_description": visual,
        "asset_ids": [],
        "location": "香积寺外旷野",
        "dialogue": list(dialogue or []),
        "camera": {
            "composition": "Balanced framing.",
            "shot_size": "MS",
            "move": "static",
            "motive": "",
            "movement": "The camera holds still.",
            "lighting": "Hazy autumn sun.",
            **({"camera_setup": camera_setup} if camera_setup else {}),
            **({"focus_subject": focus_subject} if focus_subject else {}),
            "scene_angle": scene_angle,
        },
        "ambience": "Autumn wind.",
        "music": "none",
        "blocking": {"axis": "battle", "placements": placements},
        "environment": {
            "depth": "Thousands of soldiers to the horizon.",
            "light": "Hazy sun.",
            "micro_motion": "Dust.",
        },
        "timeline": [
            {
                "start_s": 0.0,
                "end_s": 6.0,
                "action": timeline_action,
                "expression": "Brows tighten.",
                "camera": "The camera holds still.",
            }
        ],
        "entry_state": entry_state,
        "exit_state": exit_state,
        "transition_motivation": motivation,
        "handoff_cue": "cut",
        "internal_cuts": [],
    }


def _ctx() -> dict:
    return {
        "max_shot_seconds": 10.0,
        "continuity_predecessor": False,
        "registered_locations": [{"name": "香积寺外旷野"}],
        "character_tokens": {"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
    }


def test_axiom_1_speaker_not_primary_focus_refuses_fg_suppression_and_wrong_focus():
    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {"beat_type": "dialogue_exchange", "visible_action": "安守忠喊话，李嗣业听着。",
             "characters": ["李嗣业", "安守忠"],
             "spoken_lines": [{"speaker": "安守忠", "text": "速速下马受降！"}]},
        ],
    }
    # Silent Li in fg, speaking An in mg -> REFUSED SPEAKER_NOT_PRIMARY_FOCUS
    suppressed = _make_shot(
        "S1",
        "B1",
        placements=[
            {"character": "李嗣业", "zone": "left_fg", "facing": "facing_right"},
            {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
        ],
        dialogue=[{"speaker_id": "安守忠", "text": "速速下马受降！", "start_s": 0.8, "end_s": 3.0}],
        camera_setup="flank_axis_two_shot",
        focus_subject="安守忠",
        motivation="establishing_reset",
    )
    v1 = engine.review_scene_board({"shots": [suppressed]}, scene, _ctx())
    assert v1.accepted, v1.refusals
    assert any(w["code"] == "SPEAKER_NOT_PRIMARY_FOCUS" for w in v1.warnings)
    assert engine.repair_note("SPEAKER_NOT_PRIMARY_FOCUS", v1.warnings)

    # focus_subject pointing to silent Li while An speaks -> advisory warning (not blocking)
    wrong_focus = _make_shot(
        "S1",
        "B1",
        placements=[
            {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right"},
            {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
        ],
        dialogue=[{"speaker_id": "安守忠", "text": "速速下马受降！", "start_s": 0.8, "end_s": 3.0}],
        camera_setup="single_focus",
        focus_subject="{{C1}}",  # 李嗣业, NOT speaker 安守忠
        motivation="establishing_reset",
    )
    v2 = engine.review_scene_board({"shots": [wrong_focus]}, scene, _ctx())
    assert v2.accepted, v2.refusals
    assert any(w["code"] == "SPEAKER_NOT_PRIMARY_FOCUS" for w in v2.warnings)

    # Clean reverse_focus on speaker An -> ACCEPTED
    good_focus = _make_shot(
        "S1",
        "B1",
        placements=[
            {
                "character": "安守忠",
                "zone": "right_fg",
                "facing": "facing_left",
                "gaze_target": "off-frame toward {{C1}}",
            }
        ],
        dialogue=[{"speaker_id": "安守忠", "text": "速速下马受降！", "start_s": 0.8, "end_s": 3.0}],
        camera_setup="reverse_focus",
        focus_subject="{{C2}}",
        scene_angle="reverse",
        visual="{{C2}} glares off-frame from the saddle.",
        entry_state="{{C2}} holds the reins taut.",
        exit_state="{{C2}} keeps eyes locked forward.",
        timeline_action="{{C2}} shouts across the field.",
        motivation="establishing_reset",
    )
    v_ok = engine.review_scene_board({"shots": [good_focus]}, scene, _ctx())
    assert v_ok.accepted, v_ok.refusals


def test_axiom_2_missing_reverse_angle_coverage_blocks_all_front_or_zero_rival_focus():
    scene = _battle_scene_4plus()
    # All 4 shots locked on scene_angle="front" AND An has 0 focus shots -> REFUSED
    all_front = [
        _make_shot(
            "S1", "B1",
            placements=[
                {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right"},
                {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
            ],
            camera_setup="flank_axis_two_shot", focus_subject="{{C1}}, {{C2}}", scene_angle="front",
            motivation="establishing_reset",
        ),
        _make_shot(
            "S2", "B2",
            placements=[
                {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right"},
                {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
            ],
            dialogue=[{"speaker_id": "安守忠", "text": "速速下马受降！", "start_s": 0.8, "end_s": 3.0}],
            camera_setup="flank_axis_two_shot", focus_subject="李嗣业, 安守忠", scene_angle="front",
        ),
        _make_shot(
            "S3", "B3",
            placements=[{"character": "李嗣业", "zone": "left_mg", "facing": "facing_right"}],
            dialogue=[{"speaker_id": "李嗣业", "text": "今日不死不休！", "start_s": 0.8, "end_s": 3.0}],
            camera_setup="single_focus", focus_subject="{{C1}}", scene_angle="front",
        ),
        _make_shot(
            "S4", "B4",
            placements=[
                {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right"},
                {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
            ],
            camera_setup="flank_axis_two_shot", focus_subject="{{C1}}, {{C2}}", scene_angle="front",
        ),
    ]
    v_bad = engine.review_scene_board({"shots": all_front}, scene, _ctx())
    assert v_bad.accepted, v_bad.refusals
    ref = next(w for w in v_bad.warnings if w["code"] == "MISSING_REVERSE_ANGLE_COVERAGE")
    assert ref["angles"] == ["front"]
    assert ref["missing_focus"] == ["安守忠"]
    assert engine.repair_note("MISSING_REVERSE_ANGLE_COVERAGE", v_bad.warnings)

    # Cut S2 to reverse_focus on An with scene_angle="reverse" -> ACCEPTED
    good_shots = [
        all_front[0],
        _make_shot(
            "S2", "B2",
            placements=[{"character": "安守忠", "zone": "right_mg", "facing": "facing_left", "gaze_target": "{{C1}}"}],
            dialogue=[{"speaker_id": "安守忠", "text": "速速下马受降！", "start_s": 0.8, "end_s": 3.0}],
            camera_setup="reverse_focus", focus_subject="{{C2}}", scene_angle="reverse",
            visual="{{C2}} delivers the ultimatum from horseback.",
            entry_state="{{C2}} sits mounted.",
            exit_state="{{C2}} waits for an answer.",
            timeline_action="{{C2}} leans forward in the saddle.",
        ),
        all_front[2],
        all_front[3],
    ]
    v_good = engine.review_scene_board({"shots": good_shots}, scene, _ctx())
    assert v_good.accepted, v_good.refusals


def test_axiom_3_staging_back_to_opponent_refuses_false_depth_and_allows_flank_orbit_ots():
    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {"beat_type": "action", "visible_action": "安守忠策马冲来，李嗣业正面迎战格挡。",
             "characters": ["李嗣业", "安守忠"], "spoken_lines": []},
        ],
    }
    # False depth: Li in fg facing three_quarter_right while An charges in bg -> REFUSED
    false_depth = _make_shot(
        "S1", "B1",
        placements=[
            {"character": "李嗣业", "zone": "left_fg", "facing": "three_quarter_right"},
            {"character": "安守忠", "zone": "right_bg", "facing": "facing_left"},
        ],
        visual="{{C1}} parries while {{C2}} charges forward to clash.",
        timeline_action="{{C2}} charges forward and clashes with {{C1}}.",
        motivation="establishing_reset",
    )
    v_bad = engine.review_scene_board({"shots": [false_depth]}, scene, _ctx())
    assert v_bad.accepted, v_bad.refusals
    assert any(w["code"] == "STAGING_BACK_TO_OPPONENT" for w in v_bad.warnings)
    assert engine.repair_note("STAGING_BACK_TO_OPPONENT", v_bad.warnings)

    # Same-depth flank_axis_two_shot -> ACCEPTED
    flank_ok = _make_shot(
        "S1", "B1",
        placements=[
            {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right", "gaze_target": "{{C2}}"},
            {"character": "安守忠", "zone": "right_mg", "facing": "facing_left", "gaze_target": "{{C1}}"},
        ],
        camera_setup="flank_axis_two_shot",
        visual="{{C1}} and {{C2}} lock blades face-to-face on the same depth plane.",
        timeline_action="{{C1}} parries {{C2}}'s charge face-to-face.",
        motivation="establishing_reset",
    )
    assert engine.review_scene_board({"shots": [flank_ok]}, scene, _ctx()).accepted

    # OTS focus or fg back_to_camera -> ACCEPTED
    ots_ok = _make_shot(
        "S1", "B1",
        placements=[
            {"character": "李嗣业", "zone": "left_fg", "facing": "back_to_camera"},
            {"character": "安守忠", "zone": "right_mg", "facing": "facing_left"},
        ],
        camera_setup="ots_focus",
        visual="Over {{C1}}'s shoulder as {{C2}} charges forward.",
        timeline_action="{{C2}} charges straight toward {{C1}}.",
        motivation="establishing_reset",
    )
    assert engine.review_scene_board({"shots": [ots_ok]}, scene, _ctx()).accepted


def test_axiom_4_structured_prop_state_continuity_blocks_phantom_jumps():
    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {
                "beat_type": "action",
                "visible_action": "李嗣业将陌刀插进土里。",
                "characters": ["李嗣业"],
                "spoken_lines": [],
            },
            {
                "beat_type": "action",
                "visible_action": "李嗣业拔刀迎敌。",
                "characters": ["李嗣业"],
                "spoken_lines": [],
            },
        ],
    }
    s1_plant = _make_shot(
        "S1", "B1",
        placements=[{
            "character": "李嗣业", "zone": "center_fg", "facing": "facing_right",
            "posture": "standing holding modao", "props": ["modao"], "prop_state": "held",
        }],
        exit_state="The modao stands planted in the loess.",
        timeline_action="{{C1}} drives the modao blade into the earth.",
        motivation="establishing_reset",
    )
    # Jumping straight to prop_state="held" without pulling out -> REFUSED
    s2_bad_held = _make_shot(
        "S2", "B2",
        placements=[{
            "character": "李嗣业", "zone": "center_fg", "facing": "facing_right",
            "posture": "standing holding modao", "props": ["modao"], "prop_state": "held",
        }],
        entry_state="{{C1}} raises the modao.",
        timeline_action="{{C1}} sweeps the modao forward.",
    )
    v_bad = engine.review_scene_board({"shots": [s1_plant, s2_bad_held]}, scene, _ctx())
    assert any(r["code"] == "CROSS_SHOT_PROP_STATE_CONFLICT" for r in v_bad.refusals)

    # Opening with prop_state="planted_or_placed" and visibly pulling out -> ACCEPTED
    s2_good = _make_shot(
        "S2", "B2",
        placements=[{
            "character": "李嗣业", "zone": "center_fg", "facing": "facing_right",
            "posture": "gripping planted modao", "props": ["modao"], "prop_state": "planted_or_placed",
        }],
        entry_state="{{C1}} grips the planted modao in the earth.",
        timeline_action="{{C1}} pulls the modao out of the earth and raises it.",
        exit_state="{{C1}} holds the raised modao.",
    )
    assert engine.review_scene_board({"shots": [s1_plant, s2_good]}, scene, _ctx()).accepted

    # Concealed -> held without draw action -> REFUSED
    scene_key = {
        "location": "钟表铺",
        "beats": [
            {
                "beat_type": "action",
                "visible_action": "客人把钥匙揣在兜里。",
                "characters": ["客人"],
                "spoken_lines": [],
            },
            {
                "beat_type": "action",
                "visible_action": "客人举起钥匙。",
                "characters": ["客人"],
                "spoken_lines": [],
            },
        ],
    }
    k1 = {
        **_make_shot("S1", "B1", placements=[{
            "character": "客人", "zone": "right_mg", "facing": "facing_left",
            "posture": "standing by counter", "props": ["silver key"], "prop_state": "concealed",
        }], motivation="establishing_reset"),
        "location": "钟表铺",
    }
    k2_bad = {
        **_make_shot("S2", "B2", placements=[{
            "character": "客人", "zone": "right_mg", "facing": "facing_left",
            "posture": "holding silver key", "props": ["silver key"], "prop_state": "held",
        }], timeline_action="Guest taps the key on glass."),
        "location": "钟表铺",
    }
    v_key = engine.review_scene_board(
        {"shots": [k1, k2_bad]}, scene_key, {"max_shot_seconds": 10.0, "character_tokens": {"{{C1}}": "客人"}}
    )
    assert any(
        r["code"] == "CROSS_SHOT_PROP_STATE_CONFLICT" and r["detail"] == "concealed_to_held_without_draw"
        for r in v_key.refusals
    )


def test_landing_rows_preserves_camera_setup_focus_subject_gaze_target_and_prop_state():
    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {"beat_type": "action", "visible_action": "李嗣业立誓。", "characters": ["李嗣业"], "spoken_lines": []},
        ],
    }
    board = {
        "schema_version": "1.0",
        "scene_stage": {
            "layout_summary": "Vanguard loess plain with Tang shield line on left and rebel ridge on right.",
            "actors": [
                {
                    "character": "李嗣业",
                    "world_zone": "tang_vanguard",
                    "faces_target": "安守忠",
                    "stance": "on_foot",
                }
            ],
            "extras_ecology": "Thousands of Tang and rebel troops stand arrayed across the horizon.",
        },
        "shots": [
            _make_shot(
                "S1", "B1",
                placements=[{
                    "character": "李嗣业",
                    "zone": "center_fg",
                    "facing": "facing_right",
                    "posture": "gripping planted modao",
                    "props": ["Tang modao"],
                    "gaze_target": "{{C2}}",
                    "prop_state": "planted_or_placed",
                }],
                camera_setup="single_focus",
                focus_subject="{{C1}}",
                scene_angle="front",
                motivation="establishing_reset",
            )
        ],
    }
    rows, verdict = landing_rows(board, scene, _ctx())
    assert verdict.accepted, verdict.refusals
    assert rows[0]["camera"]["camera_setup"] == "single_focus"
    assert rows[0]["camera"]["focus_subject"] == "{{C1}}"
    assert rows[0]["blocking"]["placements"][0]["gaze_target"] == "{{C2}}"
    assert rows[0]["blocking"]["placements"][0]["prop_state"] == "planted_or_placed"


def test_scene_stage_verbose_zones_and_loess_pull_out_transition():
    from shine.agents.scene_director import SceneShotBoard

    raw_stage = {
        "schema_version": "1.0",
        "scene_stage": {
            "layout_summary": (
                "Open yellow-loess ridge outside Xiangji Temple: Tang shield wall and spear forest stretch left "
                "under red war banners across the dry gully while black-armored rebel cavalry face them along the "
                "opposite slope to the dusty horizon "
            ) * 3,
            "actors": [
                {
                    "character": "李嗣业",
                    "world_zone": "west_loess_slope_in_front_of_tang_shield_wall_and_red_banners_facing_gully",
                    "faces_target": "安守忠 across the gully",
                    "stance": "on_foot_grounded",
                }
            ],
            "extras_ecology": "Dense Tang infantry and black-armored rebel cavalry fill both horizons.",
        },
        "shots": [
            {
                **_make_shot(
                    "S1", "B1",
                    placements=[{
                        "character": "李嗣业", "zone": "left_mg", "facing": "facing_right",
                        "posture": "gripping planted modao", "props": ["modao"], "prop_state": "planted_or_placed",
                    }],
                    entry_state="{{C1}} grips the planted modao.",
                    timeline_action="{{C1}} wrenches the modao free, steel tearing out of the packed loess.",
                    exit_state="{{C1}} raises the modao overhead.",
                    motivation="establishing_reset",
                ),
                "location": "香积寺外旷野",
            },
            {
                **_make_shot(
                    "S2", "B2",
                    placements=[{
                        "character": "李嗣业", "zone": "left_mg", "facing": "facing_right",
                        "posture": "charging forward holding modao", "props": ["modao"], "prop_state": "held",
                    }],
                    entry_state="{{C1}} charges downhill with modao held forward.",
                    timeline_action="{{C1}} leads the Tang infantry charge across the loess.",
                    exit_state="{{C1}} surges into melee.",
                ),
                "location": "香积寺外旷野",
            },
        ],
    }
    parsed, notes = parse_with_salvage(raw_stage, SceneShotBoard)
    dumped = parsed.model_dump(mode="json")
    assert len(dumped["scene_stage"]["layout_summary"]) <= 500
    assert len(dumped["scene_stage"]["actors"][0]["world_zone"]) <= 120
    assert any("clamped_to_500" in note for note in notes)

    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {"beat_type": "action", "visible_action": "李嗣业拔出插在黄土里的陌刀。",
             "characters": ["李嗣业"], "spoken_lines": []},
            {"beat_type": "action", "visible_action": "李嗣业挥刀冲锋。",
             "characters": ["李嗣业"], "spoken_lines": []},
        ],
    }
    verdict = engine.review_scene_board(dumped, scene, _ctx())
    assert verdict.accepted, verdict.refusals

