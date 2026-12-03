"""Regression coverage for generalized posture continuity, per-shot prop trimming, and compiler 2.12.0."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shine.agents import continuity_engine as engine
from shine.agents import scene_director as director
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2110_VERSIONS,
    LEGACY_ACTING_V211_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.schemas import (
    CharacterPlacement,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBindingInput,
    ShotBlocking,
    ShotSpec,
    TemporalBeat,
)
from shine.services import build_reference_manifest
from tests.test_h3_compiler_v29_immersion import STYLE, _compile, replay_cases
from tests.test_unified_world_camera_v210 import _rulebook_violations, scene_front, subject_an, subject_li

pytestmark = pytest.mark.unit

# Captured directly from commit d42352e8 (shine-h3-compiler/2.11.0).
_V211_PROMPT_HASHES = {
    "silent_vanguard_slam": "2519465c077e605719245c608fa63c3571468f2630c72ed35149de770819054f",
    "silent_pullback_last_frame": "bb9810b40325809dd6f8078ba69b4f3326b4470464a243a40ebb130ece1c234c",
    "dialogue_oath_music_low": "c6390f96282df2ae56c899be3220afd1bf7cd05e3ef2a8b013537eaed55d2cca",
    "dialogue_last_frame_internal_cut": "4110cbd11a676dfc558c27618428664f09ead23828ea1347f48cd56bb40f1f81",
    "silent_crane_establishing_cut": "ccee2644d4bf97a8082a96fd31e1d2d5b8f4422b31a3d6c1d404a01c3e3f736c",
    "narrated_keyframe": "8948cb0e1541b0a902f512594685515707a9f8a41b9afc534a659ca6537e1d16",
    "audio_reference_continuity": "426c9132fc43315156bd3bfccdb84c146d2a76e54a5c2f0f551c5ec5e18b7a03",
    "chinese_facts_scoped_dialogue": "feb675fbe8f7588f3d42f6682f48224a3c01f5297faaf6426a3bd11e3075b40a",
    "silent_no_sound_no_timeline": "2d48b9ebabafe860998b480099132ec1578107368531bd3c1e23b1bdc916e850",
    "silent_style_priming": "a5f1467cb389a5dd6b72c192c2c1638a72f239409659de65aa4de747890ebd14",
    "silent_chinese_style": "48d16ae3d45b74f3dd8b1334376a23abcfe1f7f89aa07bde364154f76149723a",
}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("mounted on a black warhorse", "mounted"),
        ("sits mounted on horseback", "mounted"),
        ("seated at the wooden table", "seated"),
        ("sitting on the wooden bench", "seated"),
        ("standing beside the doorway", "standing"),
        ("walking across the stone courtyard", "standing"),
        ("kneeling on the cold stone floor", "kneeling"),
        ("lying flat on the wooden cot", "lying"),
        ("standing behind a seated woman", None),
        ("tense and leaning slightly forward", None),
    ],
)
def test_body_posture_state_machine_covers_all_five_postures(text, expected):
    assert engine._body_posture_state_from_text(text) == expected


def _table_scene():
    return {
        "location": "兰若寺茶房",
        "beats": [
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "宁采臣与燕赤霞围坐木桌前对谈。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "此地不宜久留。"}],
                "prop_anchors": {"油灯": "resting flat on the wooden table"},
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "燕赤霞低声回应。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "燕赤霞", "text": "且看天亮前如何。"}],
            },
            {
                "beat_type": "reaction",
                "visible_action": "宁采臣神色一紧。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [],
            },
        ],
    }


def _table_shot(
    shot_id: str,
    beat_id: str,
    *,
    posture_a: str,
    posture_b: str | None = "seated at the wooden table",
    motivation: str = "shot_reverse_shot",
    scene_angle: str = "front",
    entry_state: str | None = None,
    exit_state: str | None = None,
    timeline_action: str | None = None,
) -> dict:
    placements = [
        {
            "character": "宁采臣",
            "zone": "left_mg",
            "facing": "facing_right",
            "posture": posture_a,
            "props": [],
            "gaze_target": "{{C2}}",
        }
    ]
    if posture_b is not None:
        placements.append({
            "character": "燕赤霞",
            "zone": "right_mg",
            "facing": "facing_left",
            "posture": posture_b,
            "props": [],
            "gaze_target": "{{C1}}",
        })
    dialogue = []
    if beat_id == "B1":
        dialogue = [{"speaker_id": "宁采臣", "text": "此地不宜久留。", "start_s": 0.8, "end_s": 2.8}]
    elif beat_id == "B2":
        dialogue = [{"speaker_id": "燕赤霞", "text": "且看天亮前如何。", "start_s": 0.8, "end_s": 2.8}]
    focus = "{{C2}}" if beat_id == "B2" else "{{C1}}"
    return {
        "id": shot_id,
        "beat_ids": [beat_id],
        "duration_s": 5.0,
        "visual_description": (
            f"{{{{C1}}}} speaks in {shot_id}." if beat_id != "B2" else f"{{{{C2}}}} answers in {shot_id}."
        ),
        "asset_ids": [],
        "location": "兰若寺茶房",
        "dialogue": dialogue,
        "camera": {
            "composition": "Medium shot across the wooden table.",
            "shot_size": "MS",
            "move": "static",
            "movement": "The camera holds still.",
            "camera_setup": "reverse_focus" if scene_angle == "reverse" else "single_focus",
            "focus_subject": focus,
            "scene_angle": scene_angle,
        },
        "ambience": "Steady rain outside.",
        "music": "none",
        "blocking": {"axis": "group_1", "placements": placements},
        "environment": {
            "depth": "Wooden table in midground, dark walls behind.",
            "light": "Warm oil lamp glow.",
            "micro_motion": "Lamp flame flickers gently.",
        },
        "timeline": [{
            "start_s": 0.0,
            "end_s": 5.0,
            "action": timeline_action or "{{C1}} holds steady at the wooden table.",
            "expression": "Steady eyes.",
            "camera": "The camera holds still.",
        }],
        "entry_state": entry_state or "{{C1}} is seated at the wooden table.",
        "exit_state": exit_state or "{{C1}} remains seated at the wooden table.",
        "transition_motivation": motivation,
        "handoff_cue": "cut across the table",
        "internal_cuts": [],
    }


def test_seated_to_standing_to_seated_cut_is_refused_unless_explicit_transition():
    scene = _table_scene()
    ctx = {
        "max_shot_seconds": 10.0,
        "character_tokens": {"{{C1}}": "宁采臣", "{{C2}}": "燕赤霞"},
    }
    s1 = _table_shot(
        "S1",
        "B1",
        posture_a="seated at the wooden table",
        motivation="establishing_reset",
        scene_angle="front",
    )
    s2_bad = _table_shot(
        "S2",
        "B2",
        posture_a="standing upright in an empty space",
        posture_b="seated at the wooden table",
        motivation="shot_reverse_shot",
        scene_angle="reverse",
        entry_state="{{C1}} stands beside {{C2}}.",
        exit_state="{{C1}} stands still.",
    )
    s3_back = _table_shot(
        "S3",
        "B3",
        posture_a="seated at the wooden table",
        motivation="eyeline_match",
        scene_angle="left",
    )
    verdict_bad = engine.review_scene_board({"shots": [s1, s2_bad, s3_back]}, scene, ctx)
    assert not verdict_bad.accepted
    posture_refusals = [r for r in verdict_bad.refusals if r["code"] == "CROSS_SHOT_MOUNT_CONFLICT"]
    assert [(r["shot_id"], r["previous_state"], r["opening_state"]) for r in posture_refusals] == [
        ("S2", "seated", "standing"),
        ("S3", "standing", "seated"),
    ]
    note = engine.repair_note("CROSS_SHOT_MOUNT_CONFLICT", posture_refusals)
    assert note is not None and "seated" in note and "standing" in note

    # Explicit stand-up at tail of S1 + explicit sit-down at tail of S2 legalizes both cuts.
    s1_rises = {
        **s1,
        "timeline": [{
            "start_s": 0.0,
            "end_s": 5.0,
            "action": "{{C1}} finishes speaking and stands up from the wooden table.",
            "expression": "Jaw tightens.",
            "camera": "The camera holds still.",
        }],
        "exit_state": "{{C1}} stands beside the wooden table while {{C2}} stays seated.",
    }
    s2_sits = {
        **s2_bad,
        "timeline": [{
            "start_s": 0.0,
            "end_s": 5.0,
            "action": "{{C1}} listens, then sits down back at the wooden table.",
            "expression": "Eyes narrow.",
            "camera": "The camera holds still.",
        }],
        "exit_state": "{{C1}} is seated back at the wooden table.",
    }
    verdict_ok = engine.review_scene_board({"shots": [s1_rises, s2_sits, s3_back]}, scene, ctx)
    assert verdict_ok.accepted, verdict_ok.refusals


def test_cross_location_exterior_opening_does_not_inherit_interior_seated_stage_stance():
    scene = _table_scene()
    board = {
        "scene_stage": {
            "layout_summary": "Chamber centered on a wooden table, with an exterior courtyard gate outside.",
            "actors": [
                {"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞",
                 "stance": "seated at the wooden table"},
                {"character": "燕赤霞", "world_zone": "right_mg", "faces_target": "宁采臣",
                 "stance": "seated at the wooden table"},
            ],
        },
        "shots": [
            {
                **_table_shot(
                    "S1",
                    "B1",
                    posture_a="standing beside the courtyard gate",
                    posture_b=None,
                    motivation="establishing_reset",
                    scene_angle="front",
                    entry_state="{{C1}} stands by the courtyard gate.",
                    exit_state="{{C1}} enters the hall.",
                    timeline_action="{{C1}} pushes open the courtyard gate.",
                ),
                "location": "金华城北荒寺",
            },
            _table_shot(
                "S2",
                "B2",
                posture_a="seated at the wooden table",
                motivation="time_or_space_jump",
                scene_angle="reverse",
            ),
            _table_shot(
                "S3",
                "B3",
                posture_a="seated at the wooden table",
                motivation="eyeline_match",
                scene_angle="left",
            ),
        ],
    }
    ctx = {
        "max_shot_seconds": 10.0,
        "registered_locations": ["金华城北荒寺", "兰若寺茶房"],
        "character_tokens": {"{{C1}}": "宁采臣", "{{C2}}": "燕赤霞"},
    }
    verdict = engine.review_scene_board(board, scene, ctx)
    assert verdict.accepted, verdict.refusals


def test_scene_director_preserves_seated_stance_and_support_across_spine_stub_merge_and_landing():
    assert "seated at the wooden table" in director.stage_a_skeleton_prompt(
        max_shot_seconds=10.0, continuity_predecessor=False
    )
    assert "seated at the wooden table" in director.stage_b1_dp_blocking_prompt()

    scene = _table_scene()
    ctx = {
        "max_shot_seconds": 10.0,
        "production_context": {
            "character_tokens": [
                {"token": "{{C1}}", "character": "宁采臣"},
                {"token": "{{C2}}", "character": "燕赤霞"},
            ],
        },
    }
    skeleton = director.SceneSkeleton.model_validate({
        "scene_stage": {
            "layout_summary": "Teahouse chamber centered around a long wooden table.",
            "actors": [
                {"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞",
                 "stance": "seated at the wooden table"},
                {"character": "燕赤霞", "world_zone": "right_mg", "faces_target": "宁采臣",
                 "stance": "seated at the wooden table"},
            ],
        },
        "shots": [
            {"id": "S1", "beat_ids": ["B1"], "duration_s": 5.0, "camera_setup": "single_focus",
             "focus_subject": "{{C1}}", "scene_angle": "front", "transition_motivation": "establishing_reset",
             "framed_characters": ["宁采臣", "燕赤霞"]},
            {"id": "S2", "beat_ids": ["B2"], "duration_s": 5.0, "camera_setup": "reverse_focus",
             "focus_subject": "{{C2}}", "scene_angle": "reverse", "transition_motivation": "shot_reverse_shot",
             "framed_characters": ["宁采臣", "燕赤霞"]},
            {"id": "S3", "beat_ids": ["B3"], "duration_s": 5.0, "camera_setup": "flank_axis_two_shot",
             "focus_subject": "{{C1}}", "scene_angle": "left", "transition_motivation": "eyeline_match",
             "framed_characters": ["宁采臣", "燕赤霞"]},
        ],
    })
    spine = director.build_narrative_spine(
        scene, ctx, scene_stage=skeleton.scene_stage.model_dump(mode="json")
    )
    assert spine["scene_stage"]["actors"][0]["stance"] == "seated at the wooden table"

    stub, _ = director.skeleton_to_board_stub(skeleton, scene, ctx)
    assert stub["shots"][0]["blocking"]["placements"][0]["posture"] == "seated at the wooden table"

    # Simulate Stage B-1 patches omitting 'seated' or dropping the wooden table support.
    b1 = [
        {
            "shot_id": "S1",
            "camera": {"composition": "Medium two-shot.", "move": "static", "movement": "The camera holds still."},
            "blocking": {"axis": "group_1", "placements": [
                {"character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                 "posture": "leaning slightly forward", "props": [], "gaze_target": "{{C2}}"},
                {"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left",
                 "posture": "seated", "props": [], "gaze_target": "{{C1}}"},
            ]},
            "environment": {
                "depth": "Wooden table in midground.",
                "light": "Warm oil lamp.",
                "micro_motion": "Flame flickers.",
            },
            "entry_state": "{{C1}} and {{C2}} sit across the wooden table.",
            "exit_state": "{{C1}} and {{C2}} stay seated at the wooden table.",
        },
        {
            "shot_id": "S2",
            "camera": {
                "composition": "Reverse shot on {{C2}}.",
                "move": "static",
                "movement": "The camera holds still.",
            },
            "blocking": {"axis": "group_1", "placements": [
                {"character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                 "posture": "seated", "props": [], "gaze_target": "{{C2}}"},
                {"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left",
                 "posture": "shoulders relaxed", "props": [], "gaze_target": "{{C1}}"},
            ]},
            "environment": {
                "depth": "Wooden table in midground.",
                "light": "Warm oil lamp.",
                "micro_motion": "Flame flickers.",
            },
            "entry_state": "{{C2}} listens across the wooden table.",
            "exit_state": "{{C2}} lowers his gaze.",
        },
        {
            "shot_id": "S3",
            "camera": {"composition": "Side angle on table.", "move": "static", "movement": "The camera holds still."},
            "blocking": {"axis": "group_1", "placements": [
                {"character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                 "posture": "seated at the wooden table", "props": [], "gaze_target": "{{C2}}"},
                {"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left",
                 "posture": "seated at the wooden table", "props": [], "gaze_target": "{{C1}}"},
            ]},
            "environment": {
                "depth": "Wooden table in midground.",
                "light": "Warm oil lamp.",
                "micro_motion": "Flame flickers.",
            },
            "entry_state": "{{C1}} and {{C2}} stay seated.",
            "exit_state": "Quiet stillness.",
        },
    ]
    b2 = [
        {
            "shot_id": s["id"],
            "visual_description": "{{C1}} and {{C2}} talk across the wooden table.",
            "windows": [{"start_s": 0.0, "end_s": float(s["duration_s"]),
                         "action": "{{C1}} keeps seated at the wooden table.", "expression": "Steady.",
                         "camera": "The camera holds still."}],
        }
        for s in stub["shots"]
    ]
    b3 = [{"shot_id": s["id"], "ambience": "Rain on roof tiles.", "timeline_sfx": [""]} for s in stub["shots"]]
    merged, notes = director.merge_chunked_shotboard(stub, b1, b2, b3, scene, ctx)
    assert (
        merged["shots"][0]["blocking"]["placements"][0]["posture"]
        == "seated at the wooden table, leaning slightly forward"
    )
    assert merged["shots"][0]["blocking"]["placements"][1]["posture"] == "seated at the wooden table"
    assert merged["shots"][1]["blocking"]["placements"][0]["posture"] == "seated at the wooden table"
    assert (
        merged["shots"][1]["blocking"]["placements"][1]["posture"]
        == "seated at the wooden table, shoulders relaxed"
    )
    assert any("seated_stance_preserved" in n for n in notes)

    rows, verdict = director.landing_rows(
        merged,
        scene,
        {"max_shot_seconds": 10.0, "character_tokens": {"{{C1}}": "宁采臣", "{{C2}}": "燕赤霞"}},
    )
    assert verdict.accepted, verdict.refusals
    assert rows[0]["prop_anchors"] == {"油灯": "resting flat on the wooden table"}


def _asset(asset_id: str, role: str, entity_id: str):
    return SimpleNamespace(
        id=asset_id,
        sha256="a" * 64,
        storage_key=f"assets/{asset_id}.png",
        storage_path=f"assets/{asset_id}.png",
        content_type="image/png",
        duration_s=None,
        entity_id=entity_id,
        role=role,
        provenance={},
    )


def test_build_reference_manifest_trims_uninteracted_prop_and_keeps_active_prop():
    assets = {
        "char": _asset("char", "character", "宁采臣"),
        "scene": _asset("scene", "scene", "兰若寺庭院"),
        "lamp": _asset("lamp", "prop", "油灯"),
    }
    bindings = [
        ShotBindingInput(asset_id="char", use_as=ReferenceUse.SUBJECT, role="宁采臣", ordinal=0),
        ShotBindingInput(asset_id="scene", use_as=ReferenceUse.PICTURE, role="scene", ordinal=1),
        ShotBindingInput(asset_id="lamp", use_as=ReferenceUse.PICTURE, role="油灯", ordinal=2),
    ]

    # 1) Courtyard entry shot: pushes open door, does NOT hold or interact with oil lamp -> trimmed!
    entry_spec = ShotSpec(
        story_beat="{{C1}} pushes open the courtyard gate and steps onto the wet stone path.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=["宁采臣"],
        blocking=ShotBlocking(
            axis="group_1",
            placements=[CharacterPlacement(
                character="宁采臣", zone="center_mg", facing="facing_camera",
                posture="standing by the wooden gate", props=[],
            )],
        ),
        timeline=[TemporalBeat(start_s=0.0, end_s=5.0, action="{{C1}} steps into the rainy courtyard.")],
    )
    trimmed = build_reference_manifest(bindings, assets, shot_spec=entry_spec)
    assert [m.asset_id for m in trimmed] == ["char", "scene"]
    assert [m.label for m in trimmed] == ["<Subject 1>", "<Picture 2>"]

    # 2) Concealed oil lamp with no mention in prose/timeline/focus -> trimmed!
    concealed_spec = entry_spec.model_copy(update={
        "blocking": ShotBlocking(
            axis="group_1",
            placements=[CharacterPlacement(
                character="宁采臣", zone="center_mg", facing="facing_camera",
                posture="standing", props=["oil lamp"], prop_state="concealed",
            )],
        ),
    })
    assert [
        m.asset_id for m in build_reference_manifest(bindings, assets, shot_spec=concealed_spec)
    ] == ["char", "scene"]

    # 3) Handheld oil lamp in blocking -> kept!
    held_spec = entry_spec.model_copy(update={
        "blocking": ShotBlocking(
            axis="group_1",
            placements=[CharacterPlacement(
                character="宁采臣", zone="center_mg", facing="facing_camera",
                posture="standing by the wooden gate", props=["oil lamp"], prop_state="held",
            )],
        ),
    })
    kept_held = build_reference_manifest(bindings, assets, shot_spec=held_spec)
    assert [m.asset_id for m in kept_held] == ["char", "scene", "lamp"]
    assert [m.label for m in kept_held] == ["<Subject 1>", "<Picture 2>", "<Picture 3>"]

    # 4) Tabletop prop anchored via prop_anchors -> kept!
    table_spec = entry_spec.model_copy(update={"prop_anchors": {"油灯": "resting flat on the wooden table"}})
    assert [m.asset_id for m in build_reference_manifest(bindings, assets, shot_spec=table_spec)] == [
        "char", "scene", "lamp",
    ]


def test_compiler_v212_grounds_non_held_prop_while_replaying_v211_byte_identically():
    assert COMPILER_VERSION == "shine-h3-compiler/2.19.0"
    assert LEGACY_ACTING_V211_COMPILER_VERSION == "shine-h3-compiler/2.11.0"
    assert LEGACY_ACTING_V211_COMPILER_VERSION in LEGACY_2110_VERSIONS
    assert COMPILER_VERSION in KNOWN_COMPILER_VERSIONS

    base_manifest = [
        subject_li(),
        subject_an(),
        scene_front("<Picture 3>"),
        ReferenceManifestItem(
            label="<Picture 4>",
            asset_id="prop-oil-lamp",
            sha256="d" * 64,
            storage_key="assets/oil-lamp.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="油灯",
            entity_id="油灯",
            asset_role="prop",
        ),
    ]
    spec = ShotSpec(
        story_beat="{{C1}} and {{C2}} sit across the wooden table under the oil lamp.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=["李嗣业", "安守忠"],
        character_tokens={"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
        blocking=ShotBlocking(
            axis="group_1",
            placements=[
                CharacterPlacement(
                    character="李嗣业", zone="left_mg", facing="facing_right",
                    posture="seated at the wooden table", props=[], gaze_target="{{C2}}",
                ),
                CharacterPlacement(
                    character="安守忠", zone="right_mg", facing="facing_left",
                    posture="seated at the wooden table", props=[], gaze_target="{{C1}}",
                ),
            ],
        ),
        timeline=[TemporalBeat(start_s=0.0, end_s=5.0, action="{{C1}} watches {{C2}} across the table.")],
        prop_anchors={"油灯": "resting flat on the wooden table"},
    )
    compiled_212 = H3PromptCompiler().compile(
        spec=spec,
        style=STYLE,
        manifest=base_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version="shine-h3-compiler/2.12.0",
    )
    assert (
        "Prop grounding: <Picture 4> is resting flat on the wooden table."
        in compiled_212.sections["detailed_description"]
    )
    compiled = H3PromptCompiler().compile(
        spec=spec,
        style=STYLE,
        manifest=base_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
    )
    subj_defs = compiled.sections["subject_definitions"]
    detail = compiled.sections["detailed_description"]
    assert "resting flat on the wooden table" in subj_defs
    assert "keep this object's design and details consistent when shown" not in subj_defs
    assert (
        "Prop grounding: <Picture 4> is resting flat on the wooden table, "
        "base flush with the surface and casting a contact shadow directly beneath it."
        in detail
    )
    assert compiled.sections["non_diegetic_music"] == "N/A"
    assert "keep that exact reference appearance, face, hairstyle and outfit throughout" in compiled.prompt
    assert _rulebook_violations(compiled, spec, base_manifest) == []

    # Wall bracket anchor variant works too.
    wall_spec = spec.model_copy(update={"prop_anchors": {"油灯": "mounted on the wooden wall bracket"}})
    wall_compiled = H3PromptCompiler().compile(
        spec=wall_spec, style=STYLE, manifest=base_manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
    )
    assert "mounted on the wooden wall bracket" in wall_compiled.sections["subject_definitions"]
    assert (
        "Prop grounding: <Picture 4> is mounted on the wooden wall bracket."
        in wall_compiled.sections["detailed_description"]
    )

    # Handheld prop keeps standard prop definition without artificial table grounding.
    held_spec = spec.model_copy(update={
        "prop_anchors": {},
        "blocking": ShotBlocking(
            axis="group_1",
            placements=[
                CharacterPlacement(
                    character="李嗣业", zone="left_mg", facing="facing_right",
                    posture="standing by the gate", props=["oil lamp"], prop_state="held", gaze_target="{{C2}}",
                ),
                CharacterPlacement(
                    character="安守忠", zone="right_mg", facing="facing_left",
                    posture="standing by the gate", props=[], gaze_target="{{C1}}",
                ),
            ],
        ),
    })
    held_compiled = H3PromptCompiler().compile(
        spec=held_spec, style=STYLE, manifest=base_manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
    )
    assert (
        "keep this object's design and details consistent when shown."
        in held_compiled.sections["subject_definitions"]
    )
    assert "Prop grounding:" not in held_compiled.sections["detailed_description"]


@pytest.mark.parametrize("name, expected_sha256", _V211_PROMPT_HASHES.items())
def test_v211_replays_byte_identically_after_v212_bump(name, expected_sha256):
    case = replay_cases()[name]
    version = LEGACY_ACTING_V211_COMPILER_VERSION
    compiled = _compile(case, version)
    assert compiled.compiler_version == version
    assert compiled.prompt_sha256 == expected_sha256
    replay, variant = recompile_for_provenance(SimpleNamespace(
        compiler_version=version, shot_spec=case["spec"], style_snapshot=case.get("style", STYLE),
        reference_manifest=case["manifest"], generation_mode=case["mode"], project_language="Chinese",
        compiled_prompt=compiled.prompt, prompt_sha256=expected_sha256, compiled_prompt_sections=compiled.sections,
    ))
    assert variant is None
    assert replay.prompt.encode("utf-8") == compiled.prompt.encode("utf-8")
