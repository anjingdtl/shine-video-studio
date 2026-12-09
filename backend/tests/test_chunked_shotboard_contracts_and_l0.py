"""Unit tests for Phase 2 chunked ShotBoard contracts, mechanical field takeover,
Stage A skeleton L0 gate (including empty explicit_angles fix), Narrative Spine + Halo Context,
strict Stage B field ownership, and H3PromptCompiler 2.10.0 compatibility.
"""

from __future__ import annotations

import json

import pytest

from shine.agents import acting_director as ad
from shine.agents import continuity_engine as engine
from shine.agents import scene_director as director
from shine.agents.crew_salvage import parse_with_salvage
from shine.h3.compiler import COMPILER_VERSION, H3PromptCompiler
from shine.schemas import (
    CharacterPlacement,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotSpec,
    StyleBible,
)

pytestmark = pytest.mark.unit


def _qiannu_scene() -> dict:
    return {
        "location": "兰若寺大殿",
        "time_of_day": "night",
        "weather_atmosphere": "寒风夜雨",
        "exit_state": "宁采臣退回廊柱后，门外石阶上的金元宝已被小倩拾走。",
        "beats": [
            {
                "beat_type": "establishing",
                "visible_action": "夜雨中宁采臣提灯跨过门槛，把行李放在廊柱旁。",
                "characters": ["宁采臣"],
                "spoken_lines": [],
                "beat_energy": "calm",
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "宁采臣拱手向燕赤霞借宿，燕赤霞抱剑冷眼审视。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [
                    {"speaker": "宁采臣", "emotion": "礼貌", "text": "夜深雨急，借宝刹避雨一宿。"},
                ],
                "beat_energy": "probe",
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "燕赤霞指向西厢，警告夜半勿出房门。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [
                    {"speaker": "燕赤霞", "emotion": "冷肃", "text": "西厢可宿，子时莫出门。"},
                ],
                "beat_energy": "pressure",
            },
            {
                "beat_type": "action",
                "visible_action": "窗外黑影廊下，姥姥压低声色把金元宝塞给小倩。",
                "characters": ["姥姥", "小倩"],
                "spoken_lines": [
                    {"speaker": "姥姥", "emotion": "阴沉", "text": "拿这金元宝去诱他开门。"},
                ],
                "beat_energy": "pressure",
                "staging_isolation": "separate_subzone",
                "prop_anchors": {"金元宝": "小倩袖中"},
            },
            {
                "beat_type": "reveal",
                "visible_action": "小倩把金元宝掷于门外石阶，指尖露出森白骨节。",
                "characters": ["小倩", "宁采臣"],
                "spoken_lines": [],
                "beat_energy": "erupt",
                "reveal_visibility": "public",
                "prop_anchors": {"金元宝": "门外石阶地面"},
            },
            {
                "beat_type": "reaction",
                "visible_action": "宁采臣倒吸冷气猛退一步，门闩紧握在手。",
                "characters": ["宁采臣"],
                "spoken_lines": [],
                "beat_energy": "aftermath",
                "prop_anchors": {"金元宝": "门外石阶地面"},
            },
        ],
    }


def _context() -> dict:
    return {
        "max_shot_seconds": 10.0,
        "continuity_predecessor": False,
        "registered_locations": [{"name": "兰若寺大殿"}, {"name": "兰若寺门外石阶"}],
        "character_tokens": [
            {"token": "{{C1}}", "character": "宁采臣"},
            {"token": "{{C2}}", "character": "燕赤霞"},
            {"token": "{{C3}}", "character": "姥姥"},
            {"token": "{{C4}}", "character": "小倩"},
        ],
        "production_context": {
            "episode_blueprint": {
                "opening_hook": "雨夜荒寺门槛坠落铜铃",
                "climax_beat": "门外石阶白骨手现形",
                "cliffhanger": "厢房木门自行合拢",
            },
            "scene_slot": {
                "location": "兰若寺大殿",
                "dramatic_goal": "宁采臣借宿破庙，察觉窗外密谋与白骨异象",
                "viewer_must_know": ["宁采臣不贪金元宝", "小倩听命于姥姥"],
                "expected_exit_state": "金元宝留在门外石阶地面，宁采臣退守门内。",
            },
            "registered_locations": [{"name": "兰若寺大殿"}, {"name": "兰若寺门外石阶"}],
            "character_tokens": [
                {"token": "{{C1}}", "character": "宁采臣"},
                {"token": "{{C2}}", "character": "燕赤霞"},
                {"token": "{{C3}}", "character": "姥姥"},
                {"token": "{{C4}}", "character": "小倩"},
            ],
        },
        "memory": {
            "facts": "- 宁采臣：书生，夜宿兰若寺\n- 金元宝：诱饵道具，初始由姥姥交给小倩",
        },
    }


def test_mechanical_fields_populate_verbatim_dialogue_music_none_and_location():
    scene = _qiannu_scene()
    beats_by_id = {b["id"]: b for b in engine.scene_beats(scene)}

    # Default location inherited when blank or unregistered; music always forced to 'none'.
    shot_plain = {
        "id": "S2",
        "beat_ids": ["B2"],
        "duration_s": 5.0,
        "location": "",
        "music": "dramatic erhu score",
    }
    filled = director.apply_mechanical_fields(
        shot_plain,
        scene_location="兰若寺大殿",
        registered_locations={"兰若寺大殿", "兰若寺门外石阶"},
        beats_by_id=beats_by_id,
        max_shot_seconds=10.0,
    )
    assert filled["location"] == "兰若寺大殿"
    assert filled["music"] == "none"
    assert len(filled["dialogue"]) == 1
    assert filled["dialogue"][0]["speaker_id"] == "宁采臣"
    assert filled["dialogue"][0]["text"] == "夜深雨急，借宝刹避雨一宿。"
    assert 0.0 <= filled["dialogue"][0]["start_s"] < filled["dialogue"][0]["end_s"] <= filled["duration_s"] - 0.5

    # Registered cross-space location preserved; internal cut lines align strictly inside windows.
    shot_cut = {
        "id": "S23",
        "beat_ids": ["B2"],
        "duration_s": 7.0,
        "location": "兰若寺门外石阶",
        "internal_cuts": [{"start_s": 3.5, "beat_ids": ["B3"]}],
    }
    filled_cut = director.apply_mechanical_fields(
        shot_cut,
        scene_location="兰若寺大殿",
        registered_locations={"兰若寺大殿", "兰若寺门外石阶"},
        beats_by_id=beats_by_id,
        max_shot_seconds=10.0,
    )
    assert filled_cut["location"] == "兰若寺门外石阶"
    assert filled_cut["music"] == "none"
    t_cut = filled_cut["internal_cuts"][0]["start_s"]
    d0, d1 = filled_cut["dialogue"]
    assert 0.0 <= d0["start_s"] < d0["end_s"] <= t_cut
    assert t_cut <= d1["start_s"] < d1["end_s"] <= filled_cut["duration_s"] - 0.5


def test_cached_translations_reuse_without_cjk_leak():
    style_zh = {
        "photography_language": "克制留白",
        "shot_blocking": "轴线清晰",
        "color_palette": "冷暖对照",
        "lighting_tone": "明暗反差",
        "lens_texture": "自然胶片质感",
        "editing_rhythm": "信息落地后留白",
        "sound_performance": "环境音为主",
        "film_type": "live_action",
    }
    prompt_style, prompt_facts = director.resolve_cached_translations(
        {"production_context": {"translation": {"prompt_story_facts": ["Ning is a scholar."]}}},
        style_snapshot=style_zh,
        locked_story_facts=["主角宁采臣是书生。"],
    )
    assert prompt_style is not None
    assert "film_type" not in prompt_style
    assert all(isinstance(v, str) and v for v in prompt_style.values())
    assert prompt_facts == ["Ning is a scholar."]


def test_stage_a_skeleton_l0_catches_empty_angles_and_focus_violations():
    scene = {
        "location": "兰若寺大殿",
        "beats": [
            {"beat_type": "dialogue_exchange", "visible_action": "宁采臣问。", "characters": ["宁采臣", "燕赤霞"],
             "spoken_lines": [{"speaker": "宁采臣", "text": "请问可否借宿？"}]},
            {"beat_type": "dialogue_exchange", "visible_action": "燕赤霞答。", "characters": ["宁采臣", "燕赤霞"],
             "spoken_lines": [{"speaker": "燕赤霞", "text": "自己找西厢。"}]},
            {"beat_type": "action", "visible_action": "宁采臣拱手谢过。", "characters": ["宁采臣"],
             "spoken_lines": []},
        ],
    }
    ctx = {
        "max_shot_seconds": 10.0,
        "continuity_predecessor": False,
        "character_tokens": [{"token": "{{C1}}", "character": "宁采臣"}, {"token": "{{C2}}", "character": "燕赤霞"}],
    }

    def _stub(angles: tuple[str | None, ...], focus_s2: str = "{{C2}}") -> dict:
        return {
            "shots": [
                {
                    "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0, "location": "兰若寺大殿",
                    "dialogue": [{"speaker_id": "宁采臣", "text": "请问可否借宿？", "start_s": 0.4, "end_s": 2.4}],
                    "camera": {
                        "composition": "", "move": "static", "movement": "", "lighting": "",
                        "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                        **({"scene_angle": angles[0]} if angles[0] else {}),
                    },
                    "blocking": {
                        "axis": "a",
                        "placements": [{"character": "宁采臣", "zone": "left_mg", "facing": "facing_right"}],
                    },
                    "environment": {}, "timeline": [{"start_s": 0.0, "end_s": 5.0, "action": "x"}],
                    "entry_state": "x", "exit_state": "x", "transition_motivation": "establishing_reset",
                },
                {
                    "id": "S2", "beat_ids": ["B2"], "duration_s": 5.0, "location": "兰若寺大殿",
                    "dialogue": [{"speaker_id": "燕赤霞", "text": "自己找西厢。", "start_s": 0.4, "end_s": 2.4}],
                    "camera": {
                        "composition": "", "move": "static", "movement": "", "lighting": "",
                        "camera_setup": "reverse_focus", "focus_subject": focus_s2,
                        **({"scene_angle": angles[1]} if angles[1] else {}),
                    },
                    "blocking": {
                        "axis": "a",
                        "placements": [{"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left"}],
                    },
                    "environment": {}, "timeline": [{"start_s": 0.0, "end_s": 5.0, "action": "x"}],
                    "entry_state": "x", "exit_state": "x", "transition_motivation": "shot_reverse_shot",
                },
                {
                    "id": "S3", "beat_ids": ["B3"], "duration_s": 5.0, "location": "兰若寺大殿",
                    "dialogue": [],
                    "camera": {
                        "composition": "", "move": "static", "movement": "", "lighting": "",
                        "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                        **({"scene_angle": angles[2]} if angles[2] else {}),
                    },
                    "blocking": {
                        "axis": "a",
                        "placements": [{"character": "宁采臣", "zone": "left_mg", "facing": "facing_right"}],
                    },
                    "environment": {}, "timeline": [{"start_s": 0.0, "end_s": 5.0, "action": "x"}],
                    "entry_state": "x", "exit_state": "x", "transition_motivation": "eyeline_match",
                },
            ]
        }

    # Empty explicit_angles and single front angle emit advisory MISSING_REVERSE_ANGLE_COVERAGE warnings.
    v_empty = engine.review_scene_board(_stub((None, None, None)), scene, ctx, stage="skeleton")
    assert v_empty.accepted, v_empty.refusals
    ref = next(w for w in v_empty.warnings if w["code"] == "MISSING_REVERSE_ANGLE_COVERAGE")
    assert ref["angles"] == ["unset"]

    # Single front angle also emits advisory warning.
    v_front = engine.review_scene_board(_stub(("front", "front", "front")), scene, ctx, stage="skeleton")
    assert v_front.accepted, v_front.refusals
    assert "MISSING_REVERSE_ANGLE_COVERAGE" in [w["code"] for w in v_front.warnings]

    # Wrong focus_subject on single-speaker shot emits advisory warning in skeleton stage.
    v_focus = engine.review_scene_board(
        _stub(("front", "reverse", "left"), focus_s2="{{C1}}"), scene, ctx, stage="skeleton"
    )
    assert v_focus.accepted, v_focus.refusals
    assert "SPEAKER_NOT_PRIMARY_FOCUS" in [w["code"] for w in v_focus.warnings]

    # Valid skeleton passes stage="skeleton" even with empty Stage B prose fields.
    v_ok = engine.review_scene_board(_stub(("front", "reverse", "left")), scene, ctx, stage="skeleton")
    assert v_ok.accepted, v_ok.refusals


def test_narrative_spine_and_halo_context_budget_and_chunking():
    assert director.partition_shot_chunks(1) == [[0]]
    assert director.partition_shot_chunks(4) == [[0, 1], [2, 3]]
    assert director.partition_shot_chunks(5) == [[0, 1, 2], [3, 4]]
    assert director.partition_shot_chunks(6) == [[0, 1, 2], [3, 4, 5]]

    scene = _qiannu_scene()
    ctx = _context()
    spine = director.build_narrative_spine(
        scene,
        ctx,
        scene_stage={
            "layout_summary": "Main hall interior with wooden doorway opening onto stone steps in rain.",
            "actors": [{"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞"}],
            "extras_ecology": "Rain sweeping through broken temple lattice.",
        },
    )
    stub_shots = [
        {"id": f"S{i}", "beat_ids": [f"B{i}"], "duration_s": 5.0, "location": "兰若寺大殿",
         "camera": {"camera_setup": "single_focus", "focus_subject": "{{C1}}", "scene_angle": "front"},
         "transition_motivation": "shot_reverse_shot", "framed_characters": ["宁采臣"]}
        for i in range(1, 7)
    ]
    halo = director.build_halo_context(stub_shots, [2, 3, 4])
    assert halo["prev_shot"]["id"] == "S2"
    assert halo["next_shot"]["id"] == "S6"

    combined_bytes = len(
        json.dumps({"spine": spine, "halo": halo}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    # Combined read-only Spine + Halo stays compact (<= ~900 tokens / 3000 UTF-8 bytes).
    assert combined_bytes < 3000


def test_stage_b_strict_field_ownership_and_h3_210_compile():
    scene = {
        "location": "兰若寺大殿",
        "beats": [
            {"beat_type": "dialogue_exchange", "visible_action": "宁采臣问借宿。", "characters": ["宁采臣", "燕赤霞"],
             "spoken_lines": [{"speaker": "宁采臣", "text": "夜深借宿。"}], "beat_energy": "probe"},
            {"beat_type": "dialogue_exchange", "visible_action": "燕赤霞回话。", "characters": ["宁采臣", "燕赤霞"],
             "spoken_lines": [{"speaker": "燕赤霞", "text": "西厢歇脚。"}], "beat_energy": "pressure"},
            {"beat_type": "reaction", "visible_action": "宁采臣退向门边。", "characters": ["宁采臣"],
             "spoken_lines": [], "beat_energy": "aftermath"},
        ],
    }
    ctx = _context()
    skeleton = director.SceneSkeleton.model_validate({
        "scene_stage": {
            "layout_summary": "Main hall doorway separates the wooden threshold from the courtyard stone steps.",
            "actors": [
                {"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞", "stance": "standing"},
                {"character": "燕赤霞", "world_zone": "right_mg", "faces_target": "宁采臣", "stance": "standing"},
            ],
            "extras_ecology": "Steady rain beyond the open doorway.",
        },
        "shots": [
            {"id": "S1", "beat_ids": ["B1"], "duration_s": 5.5, "camera_setup": "single_focus",
             "focus_subject": "{{C1}}", "scene_angle": "front", "transition_motivation": "establishing_reset",
             "framed_characters": ["宁采臣"]},
            {"id": "S2", "beat_ids": ["B2"], "duration_s": 5.5, "camera_setup": "reverse_focus",
             "focus_subject": "{{C2}}", "scene_angle": "reverse", "transition_motivation": "shot_reverse_shot",
             "framed_characters": ["燕赤霞"]},
            {"id": "S3", "beat_ids": ["B3"], "duration_s": 5.0, "camera_setup": "single_focus",
             "focus_subject": "{{C1}}", "scene_angle": "left", "transition_motivation": "eyeline_match",
             "framed_characters": ["宁采臣"]},
        ],
    })
    stub, _ = director.skeleton_to_board_stub(skeleton, scene, ctx)

    b1 = [
        {
            "shot_id": "S1",
            "camera": {
                "composition": "MCU on {{C1}} at doorway.", "shot_size": "MCU", "move": "static",
                "movement": "The camera holds still.", "lighting": "Cool rainlight from doorway.",
                "scene_angle": "reverse",  # unauthorized overwrite attempt!
            },
            "blocking": {
                "axis": "hall",
                "placements": [{
                    "character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                    "posture": "bowing politely", "props": [], "gaze_target": "{{C2}}",
                }],
            },
            "environment": {
                "depth": "Wooden threshold foreground, dark hall behind.",
                "light": "Dim lantern.", "micro_motion": "Rain drips.",
            },
            "entry_state": "{{C1}} stands inside the doorway.",
            "exit_state": "{{C1}} awaits answer.",
            "dialogue": [{"speaker_id": "燕赤霞", "text": "tamper", "start_s": 0.1, "end_s": 1.0}],  # unauthorized!
        },
        {
            "shot_id": "S2",
            "camera": {
                "composition": "Reverse MCU on {{C2}}.", "shot_size": "MCU", "move": "static",
                "movement": "The camera holds still.", "lighting": "Lantern key.",
            },
            "blocking": {
                "axis": "hall",
                "placements": [{
                    "character": "燕赤霞", "zone": "right_mg", "facing": "facing_left",
                    "posture": "arms crossed", "props": [], "gaze_target": "{{C1}}",
                }],
            },
            "environment": {
                "depth": "Pillars and hall floor.", "light": "Dim lantern.", "micro_motion": "Rain drips.",
            },
            "entry_state": "{{C2}} stands across the hall.",
            "exit_state": "{{C2}} points toward west wing.",
        },
        {
            "shot_id": "S3",
            "camera": {
                "composition": "MCU on {{C1}} stepping back.", "shot_size": "MCU", "move": "static",
                "movement": "The camera holds still.", "lighting": "Lantern key.",
            },
            "blocking": {
                "axis": "hall",
                "placements": [{
                    "character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                    "posture": "standing by pillar", "props": [], "gaze_target": "{{C2}}",
                }],
            },
            "environment": {
                "depth": "Pillar foreground, doorway behind.",
                "light": "Dim lantern.", "micro_motion": "Rain drips.",
            },
            "entry_state": "{{C1}} turns slightly.",
            "exit_state": "{{C1}} steps toward west wing.",
        },
    ]
    plans = {s["id"]: ad.compute_pre_speech_budget(s, ad.shot_beat_energies(s, scene)) for s in stub["shots"]}
    b2 = [
        {
            "shot_id": s["id"],
            "visual_description": f"{'{{C1}}' if s['id'] != 'S2' else '{{C2}}'} reacts in the rain-lit hall.",
            "windows": [
                {
                    "start_s": w["start_s"],
                    "end_s": w["end_s"],
                    "action": f"{'{{C1}}' if s['id'] != 'S2' else '{{C2}}'} shifts posture steadily",
                    "expression": "brows tighten and jaw sets calmly",
                    "sfx": "unauthorized b2 voice",  # stripped!
                }
                for w in plans[s["id"]].window_slots
            ],
            "deliveries": (
                [{
                    "line_index": 0,
                    "delivery": {"volume": "hushed", "pace": "measured", "voice_quality": "crisp", "pitch": "steady"},
                }]
                if plans[s["id"]].adjusted_dialogue else []
            ),
        }
        for s in stub["shots"]
    ]
    b3 = [
        {
            "shot_id": s["id"],
            "ambience": "Rain pattering steadily on temple tiles.",
            "timeline_sfx": ["Wet cloth rustle and rain hiss." for _ in plans[s["id"]].window_slots],
        }
        for s in stub["shots"]
    ]

    # Strict ownership mode catches unauthorized field writes.
    with pytest.raises(ValueError, match="PATCH_FIELD_OWNERSHIP_VIOLATION"):
        director.merge_chunked_shotboard(stub, b1, b2, b3, scene, ctx, plans_by_id=plans, strict_ownership=True)

    # Default merge ignores unauthorized writes, logs audit notes, and keeps Stage A / code truth intact.
    merged, notes = director.merge_chunked_shotboard(stub, b1, b2, b3, scene, ctx, plans_by_id=plans)
    assert any("unauthorized_field_ignored:dialogue" in n for n in notes)
    assert any("unauthorized_field_ignored:camera.scene_angle" in n for n in notes)
    assert any("unauthorized_field_ignored:windows.sfx" in n for n in notes)
    assert merged["shots"][0]["camera"]["scene_angle"] == "front"
    assert merged["shots"][0]["dialogue"][0]["text"] == "夜深借宿。"
    assert merged["shots"][0]["music"] == "none"

    rows, verdict = director.landing_rows(merged, scene, ctx)
    assert verdict.accepted, verdict.refusals
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"

    style = StyleBible(
        photography_language="Restrained composition.",
        shot_blocking="Clear 180-degree axis.",
        color_palette="Cool rain and warm lantern.",
        lighting_tone="Motivated lantern shadows.",
        lens_texture="Clean optical texture.",
        editing_rhythm="Hold beats cleanly.",
        sound_performance="Sparse ambience.",
        film_type="live_action",
    )
    row = rows[0]
    spec = ShotSpec(
        story_beat=row["visual"],
        duration_target_s=row["duration_s"],
        style_version_id="style-v1",
        camera=row["camera"],
        characters=row["cast"],
        location_id=row["location"],
        dialogue=row["dialogue"],
        blocking={
            "axis": row["blocking"]["axis"],
            "placements": [CharacterPlacement.model_validate(p) for p in row["blocking"]["placements"]],
        },
        environment=row["environment"],
        timeline=row["timeline"],
        entry_state=row["entry_state"],
        exit_state=row["exit_state"],
        sound={"ambience": row["ambience"], "music": row["music"]},
        character_tokens={"{{C1}}": "宁采臣", "{{C2}}": "燕赤霞"},
    )
    manifest = [
        ReferenceManifestItem(
            label="<Subject 1>",
            asset_id="asset-ning",
            sha256="a" * 64,
            storage_key="assets/ning.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            role="character",
            entity_id="宁采臣",
        )
    ]
    compiled = H3PromptCompiler().compile(
        spec=spec,
        style=style,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
    )
    assert compiled.sections["non_diegetic_music"] == "N/A"
    assert "match face, hairstyle, age and outfit when visible" in compiled.prompt
    assert "夜深借宿。" in compiled.sections["detailed_description"]
    # Parse salvage smoke test for new Stage A/B contracts
    sk_parsed, _ = parse_with_salvage(
        {"scene_stage": {"layout": "Hall"}, "shots": [{
            "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
            "setup": "single_focus", "angle_start": "front", "motivation": "establishing_reset",
        }]},
        director.SceneSkeleton,
    )
    assert sk_parsed.shots[0].camera_setup == "single_focus"
    assert sk_parsed.shots[0].scene_angle == "front"

    # Hybrid name+token normalization ('宁采臣 {{C2}}' -> '宁采臣') & long world_zone clamping
    tmap = {"{{C1}}": "燕赤霞", "{{C2}}": "宁采臣"}
    assert director.normalize_cast_name("宁采臣 {{C2}}", tmap) == "宁采臣"
    assert director.normalize_cast_name("{{C1}}", tmap) == "燕赤霞"
    sk_hybrid, _ = parse_with_salvage(
        {
            "scene_stage": {
                "layout_summary": "Main hall.",
                "actors": [{"character": "宁采臣 {{C2}}", "world_zone": "left side " * 18, "faces_target": "燕赤霞"}],
            },
            "shots": [{
                "id": "S1", "beat_ids": ["B1"], "duration_s": 5.0,
                "camera_setup": "single_focus", "scene_angle": "front",
                "transition_motivation": "establishing_reset", "framed_characters": ["宁采臣 {{C2}}"],
            }],
        },
        director.SceneSkeleton,
    )
    assert len(sk_hybrid.scene_stage.actors[0].world_zone) <= 240
    stub_hybrid, framed_hybrid = director.skeleton_to_board_stub(
        sk_hybrid,
        {"location": "兰若寺大殿", "beats": [{"visible_action": "入殿", "characters": ["宁采臣"], "spoken_lines": []}]},
        {"production_context": {"character_tokens": [{"token": "{{C2}}", "character": "宁采臣"}]}},
    )
    assert framed_hybrid == [["宁采臣"]]
    assert stub_hybrid["scene_stage"]["actors"][0]["character"] == "宁采臣"

    # Both narrator and off-screen character dialogue are allowed in ShotSpec without
    # polluting ShotSpec.characters (which holds only visible on-screen cast).
    narr_spec = ShotSpec.model_validate({
        **spec.model_dump(mode="json"),
        "characters": ["宁采臣"],
        "dialogue": [{"speaker_id": "旁白", "text": "夜色渐深。", "start_s": 0.4, "end_s": 2.2}],
    })
    assert narr_spec.dialogue[0].speaker_id == "旁白"
    offscreen_spec = ShotSpec.model_validate({
        **spec.model_dump(mode="json"),
        "characters": ["宁采臣"],
        "dialogue": [{"speaker_id": "燕赤霞", "text": "自便。", "start_s": 0.4, "end_s": 2.0}],
    })
    assert offscreen_spec.characters == ["宁采臣"]
    assert offscreen_spec.dialogue[0].speaker_id == "燕赤霞"

    # Over-long placement posture (>200 chars) is clamped cleanly during salvage
    long_dp, clamp_notes = parse_with_salvage(
        {
            "shot_id": "S1",
            "camera": {"composition": "Medium shot.", "move": "static", "movement": "The camera holds still.",
                       "lighting": "Rainy lantern."},
            "blocking": {"axis": "group_1", "placements": [{
                "character": "宁采臣", "zone": "left_mg", "facing": "facing_right",
                "posture": "standing by the damp doorway holding a wooden lantern in steady cold rain " * 4,
            }]},
            "environment": {"depth": "Courtyard.", "light": "Warm lantern.", "micro_motion": "Rain."},
            "entry_state": "{{C1}} stands inside.",
            "exit_state": "{{C1}} turns.",
        },
        director.DPShotPatch,
    )
    assert len(long_dp.blocking.placements[0].posture) <= 200
    assert any("posture:clamped_to_200" in n for n in clamp_notes)

    # Non-strict Stage C merge aligns mismatched inter-chunk axis on non-break cuts
    b1_axis_mismatch = [
        {"shot_id": "S1", "camera": {"composition": "Wide.", "move": "static", "movement": "The camera holds still.",
                                     "lighting": "Night."},
         "blocking": {"axis": "courtyard_axis", "placements": [
             {"character": "宁采臣", "zone": "left_mg", "facing": "facing_right", "posture": "standing"},
             {"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left", "posture": "standing"},
         ]},
         "environment": {"depth": "Hall.", "light": "Lantern.", "micro_motion": "Rain."},
         "entry_state": "{{C1}} faces {{C2}}.", "exit_state": "{{C1}} nods."},
        {"shot_id": "S2", "camera": {"composition": "Close.", "move": "push_in", "motive": "focus",
                                     "movement": "Slow push in.", "lighting": "Night."},
         "blocking": {"axis": "other_chunk_axis", "placements": [
             {"character": "宁采臣", "zone": "left_mg", "facing": "facing_right", "posture": "standing"},
             {"character": "燕赤霞", "zone": "right_mg", "facing": "facing_left", "posture": "standing"},
         ]},
         "environment": {"depth": "Hall.", "light": "Lantern.", "micro_motion": "Rain."},
         "entry_state": "{{C1}} faces {{C2}}.", "exit_state": "{{C2}} nods."},
    ]
    sk_two = director.SceneSkeleton.model_validate({
        "scene_stage": {
            "layout_summary": "Temple hall.",
            "actors": [
                {"character": "宁采臣", "world_zone": "left_mg", "faces_target": "燕赤霞"},
                {"character": "燕赤霞", "world_zone": "right_mg", "faces_target": "宁采臣"},
            ],
        },
        "shots": [
            {"id": "S1", "beat_ids": ["B1"], "duration_s": 5.5, "camera_setup": "flank_axis_two_shot",
             "focus_subject": "{{C1}}", "scene_angle": "front", "transition_motivation": "establishing_reset",
             "framed_characters": ["宁采臣", "燕赤霞"]},
            {"id": "S2", "beat_ids": ["B2"], "duration_s": 5.5, "camera_setup": "single_focus",
             "focus_subject": "{{C2}}", "scene_angle": "reverse", "transition_motivation": "shot_reverse_shot",
             "framed_characters": ["宁采臣", "燕赤霞"]},
        ],
    })
    stub_two, _ = director.skeleton_to_board_stub(sk_two, scene, ctx)
    merged_axis, axis_notes = director.merge_chunked_shotboard(
        stub_two, b1_axis_mismatch, [], [], scene, ctx, strict_ownership=False
    )
    assert merged_axis["shots"][1]["blocking"]["axis"] == "courtyard_axis"
    assert any("axis_aligned_to_prev" in n for n in axis_notes)

    # Stage A's explicit focus_subject is preserved untouched (never overwritten by sole speaker),
    # and insert_detail keeps prop focus intact.
    sk_focus = director.SceneSkeleton.model_validate({
        "scene_stage": sk_two.scene_stage.model_dump(mode="json"),
        "shots": [
            {"id": "S1", "beat_ids": ["B1"], "duration_s": 5.0, "camera_setup": "single_focus",
             "focus_subject": "燕赤霞", "scene_angle": "front", "transition_motivation": "match_on_action",
             "framed_characters": ["宁采臣", "燕赤霞"]},
            {"id": "S2", "beat_ids": ["B2"], "duration_s": 5.0, "camera_setup": "insert_detail",
             "focus_subject": "gold ingot", "scene_angle": "reverse", "transition_motivation": "eyeline_match",
             "framed_characters": ["宁采臣"]},
        ],
    })
    stub_focus, _ = director.skeleton_to_board_stub(sk_focus, scene, ctx)
    assert stub_focus["shots"][0]["camera"]["focus_subject"] == "燕赤霞"
    assert stub_focus["shots"][1]["camera"]["focus_subject"] == "gold ingot"
