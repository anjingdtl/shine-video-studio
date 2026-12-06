"""Phase 2 end-to-end offline tests: camera-first world-stage directing,
camera-adaptive acting polish, and compilation across two contrasting genres:
  1. Genre A — Indoor two-person suspense dialogue (雨夜钟表铺)
  2. Genre B — Grand historical battle action (香积寺大战)
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from shine.agents import acting_director as ad
from shine.agents.crew_salvage import parse_with_salvage
from shine.agents.scene_director import SceneShotBoard, landing_rows, scene_director_prompt
from shine.h3.compiler import COMPILER_VERSION, SKILL_SHA256, H3PromptCompiler
from shine.h3.rulebook import PACK_ID, H3RulebookRegistry, RulePack, builtin_manifest, digest
from shine.h3.spec_review import review_h3_prompt
from shine.schemas import GenerationMode, ReferenceManifestItem, ReferenceUse, ShotSpec, StyleBible

pytestmark = pytest.mark.unit


def _en_style() -> StyleBible:
    return StyleBible(
        photography_language="Grounded cinematic realism with motivated camera angles",
        shot_blocking="Physical world axis with performers oriented toward dramatic counterparts",
        color_palette="Deep rain-washed indigo and warm tungsten / ochre dust and iron",
        lighting_tone="Motivated practical key light or hazy late-afternoon sun",
        lens_texture="35mm anamorphic cinema grain",
        editing_rhythm="Dynamic alternation between wide spatial anchors and focal close-ups",
        sound_performance="Clear Mandarin speech synced with diegetic physical acoustics",
    )


def _manifest_for_shot(row: dict, scene_name: str, prop_names: tuple[str, ...] = ()) -> list[ReferenceManifestItem]:
    items: list[ReferenceManifestItem] = []
    img_pos = 0
    for idx, char in enumerate(row["cast"], start=1):
        img_pos += 1
        items.append(
            ReferenceManifestItem(
                label=f"<Subject {idx}>",
                asset_id=f"char-{idx}-{char}",
                sha256="a" * 64,
                storage_key=f"assets/{char}.png",
                content_type="image/png",
                use_as=ReferenceUse.SUBJECT,
                role=char,
                entity_id=char,
                asset_role="character",
            )
        )
    angle = row["camera"].get("scene_angle") or "front"
    img_pos += 1
    items.append(
        ReferenceManifestItem(
            label=f"<Picture {img_pos}>",
            asset_id=f"scene-{angle}",
            sha256="b" * 64,
            storage_key=f"assets/scene_{angle}.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role=f"scene_angle:{angle}",
            entity_id=scene_name,
            asset_role="scene",
        )
    )
    for prop in prop_names:
        img_pos += 1
        items.append(
            ReferenceManifestItem(
                label=f"<Picture {img_pos}>",
                asset_id=f"prop-{prop}",
                sha256="c" * 64,
                storage_key=f"assets/{prop}.png",
                content_type="image/png",
                use_as=ReferenceUse.PICTURE,
                role=prop,
                entity_id=prop,
                asset_role="prop",
            )
        )
    return items


def _compile_and_verify(
    row: dict,
    tokens: dict[str, str],
    scene_name: str,
    prop_names: tuple[str, ...] = (),
) -> tuple[object, ShotSpec]:
    spec = ShotSpec(
        story_beat=row["visual"],
        duration_target_s=row["duration_s"],
        style_version_id="style-e2e",
        characters=row["cast"],
        character_tokens=tokens,
        camera=row["camera"],
        dialogue=row["dialogue"],
        sound={"ambience": row["ambience"], "music": row["music"]},
        blocking=row["blocking"],
        environment=row["environment"],
        timeline=row["timeline"],
        entry_state=row["entry_state"],
        exit_state=row["exit_state"],
        location_id=row["location"],
        transition_motivation=row["motivation"],
    )
    manifest = _manifest_for_shot(row, scene_name, prop_names=prop_names)
    compiled = H3PromptCompiler().compile(
        spec=spec, style=_en_style(), manifest=manifest, project_language="Chinese", mode_hint=GenerationMode.REF2VA
    )
    assert compiled.compiler_version == COMPILER_VERSION == "shine-h3-compiler/2.23.0"
    findings = review_h3_prompt(
        compiled.prompt,
        compiled.sections,
        mode=GenerationMode.REF2VA.value,
        dialogue=spec.dialogue,
        duration_s=spec.duration_target_s,
        defined_labels={m.label for m in manifest} | {f"<Picture {i}>" for i in range(1, len(manifest) + 1)},
    )
    assert findings == [], findings
    pack = RulePack(id=PACK_ID, manifest=builtin_manifest(), sha256=digest(builtin_manifest()))
    req = SimpleNamespace(
        compiler_version=compiled.compiler_version,
        shot_spec=spec,
        style_snapshot=_en_style(),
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
        style_hash=digest(_en_style().model_dump(mode="json")),
        expected_duration_s=spec.duration_target_s,
    )
    report = H3RulebookRegistry().validate(req, pack)
    assert report.passed, report.violations
    return compiled, spec


def _mock_camera_adaptive_acting_llm(seen_payloads: list[dict]):
    def _call(_sys: str, payload: dict, _label: str) -> dict:
        seen_payloads.append(copy.deepcopy(payload))
        shots = []
        for row in payload["shots"]:
            setup = row.get("camera_setup") or ""
            toks = list((row.get("allowed_tokens") or {}).keys())
            t0 = toks[0] if toks else "the performer"
            t1 = toks[1] if len(toks) > 1 else ""
            windows = []
            for idx, slot in enumerate(row["window_slots"]):
                summary = (row.get("visual_summary") or "").lower()
                if idx == 0 and "planted" in (row.get("entry_state") or "").lower() and "wrenches" in summary:
                    action = f"{t0} pulls the modao out of the earth and levels it forward"
                    expr = "Brows lock tight, nostrils flare, jaw clenches hard"
                    cam_beat = "Camera tilts upward following the rising blade."
                elif idx == 0 and "drives the modao" in summary:
                    action = f"{t0} drives the modao blade-tip down into the earth"
                    expr = "Inner brows draw tight, jaw clenches before lips part"
                    cam_beat = "Slow push-in settles onto the eyes."
                elif idx == 0 and "picks up" in summary:
                    action = f"{t0} picks up the brass pocket watch and studies the dial"
                    expr = "Brows knit together, gaze fixed on the dial"
                    cam_beat = ""
                elif setup in {"flank_axis_two_shot", "dynamic_orbit", "establishing_wide"} and t1:
                    action = f"{t0} and {t1} hold steady face-to-face opposition across the physical axis"
                    expr = f"{t0}'s jaw clenches in side profile while {t1}'s brow furrows, both locking eyelines"
                    cam_beat = "Orbiting camera sweeps smoothly across both profiles without breaking axis."
                else:
                    action = f"{t0} keeps gaze fixed toward the off-frame counterpart"
                    expr = "Inner brows draw together, upper eyelids tighten, nostrils flare, jaw clenches"
                    cam_beat = "Slow push-in settles onto the eyes before delivery."
                windows.append({
                    "start_s": slot["start_s"],
                    "end_s": slot["end_s"],
                    "action": action,
                    "expression": expr,
                    "camera_beat": cam_beat if row["camera_move"] != "static" else "",
                    "world_reaction": "rain patters outside while hanging pendulums sway steadily",
                    "sfx": "brass tick, rain on window glass, cloth rustling",
                })
            deliveries = [
                {
                    "line_index": dl["line_index"],
                    "delivery": {
                        "volume": "hushed",
                        "pace": "measured",
                        "voice_quality": "strained",
                        "pitch": "low_flat",
                    },
                }
                for dl in row["dialogue_lines"]
            ]
            shots.append({
                "shot_id": row["shot_id"],
                "windows": windows,
                "deliveries": deliveries,
                "exit_acting_state": f"{t0}: jaw clenched, gaze locked on counterpart",
            })
        return {"shots": shots}

    return _call


# --- Prompt contracts -----------------------------------------------------------


def test_phase2_prompts_teach_world_stage_camera_first_and_adaptive_density():
    sd_prompt = scene_director_prompt(
        max_shot_seconds=10.0,
        continuity_predecessor=False,
        translation_supplied=True,
        narration_allowed=False,
        scene_budget_seconds=60.0,
    )
    assert "UNIFIED WORLD-STAGE & CAMERA-FIRST DIRECTING" in sd_prompt
    assert "scene_stage" in sd_prompt
    assert "camera.camera_setup" in sd_prompt and "camera.focus_subject" in sd_prompt
    assert "gaze_target" in sd_prompt and "prop_state" in sd_prompt
    assert "a speaker is a sound fact and does NOT automatically become" in sd_prompt
    assert "vary camera angles (front/reverse/left/right)" in sd_prompt
    assert "FACE-TO-FACE STAGING AXIOM" in sd_prompt

    ad_prompt = ad.acting_director_system_prompt()
    assert "11. CAMERA-ADAPTIVE PERFORMANCE DENSITY (compiler 2.10.0)" in ad_prompt
    assert "single_focus / reverse_focus / ots_focus" in ad_prompt
    assert "flank_axis_two_shot / dynamic_orbit / establishing_wide" in ad_prompt


# --- Genre A: Indoor 2-person suspense drama (雨夜钟表铺) -----------------------


def test_genre_a_indoor_suspense_camera_first_end_to_end():
    scene = {
        "location": "雨夜钟表铺",
        "beats": [
            {"beat_type": "establishing", "visible_action": "老周在柜台后擦表，客人站在柜台前。",
             "characters": ["老周", "客人"], "spoken_lines": [], "beat_energy": "calm"},
            {"beat_type": "dialogue_exchange", "visible_action": "老周抬眼问客人。",
             "characters": ["老周", "客人"],
             "spoken_lines": [{"speaker": "老周", "text": "这表停了十年。"}], "beat_energy": "probe"},
            {"beat_type": "dialogue_exchange", "visible_action": "客人按住柜台上的铜怀表反问。",
             "characters": ["老周", "客人"],
             "spoken_lines": [{"speaker": "客人", "text": "今晚能修好吗？"}], "beat_energy": "pressure"},
            {"beat_type": "action", "visible_action": "老周拿起柜台上的铜怀表细看。",
             "characters": ["老周", "客人"], "spoken_lines": [], "beat_energy": "turn_pause"},
        ],
    }
    raw_board = {
        "scene_stage": {
            "layout_summary": (
                "A narrow rain-streaked watch shop divided by a wooden counter separating Zhou behind "
                "from the Guest in front."
            ),
            "actors": [
                {"character": "老周", "world_zone": "behind_counter", "faces_target": "客人", "stance": "seated"},
                {"character": "客人", "world_zone": "customer_side", "faces_target": "老周", "stance": "standing"},
            ],
            "extras_ecology": "Wall clocks swing pendulums behind the counter as rain lashes the front glass.",
        },
        "shots": [
            {
                "id": "S1", "beat_ids": ["B1"], "duration_s": 6.0,
                "visual_description": "{{C1}} sits behind the counter cleaning a watch while {{C2}} stands opposite.",
                "location": "雨夜钟表铺", "dialogue": [],
                "camera": {
                    "composition": "Wide two-shot across the shop counter.",
                    "shot_size": "WS", "move": "static", "movement": "The camera holds still.",
                    "camera_setup": "establishing_wide", "focus_subject": "{{C1}}, {{C2}}", "scene_angle": "front",
                },
                "ambience": "Rain tapping glass and clock pendulums.", "music": "none",
                "blocking": {"axis": "counter", "placements": [
                    {"character": "老周", "zone": "left_mg", "facing": "facing_right",
                     "posture": "seated behind the wooden counter", "props": ["brass pocket watch"],
                     "gaze_target": "{{C2}}", "prop_state": "planted_or_placed"},
                    {"character": "客人", "zone": "right_mg", "facing": "facing_left",
                     "posture": "standing in front of the wooden counter", "props": [],
                     "gaze_target": "{{C1}}"},
                ]},
                "environment": {
                    "depth": "Wooden counter foreground, clock wall behind.",
                    "light": "Amber desk lamp.",
                    "micro_motion": "Rain on glass.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 6.0,
                    "action": "{{C1}} rests the watch on velvet while {{C2}} waits.",
                    "expression": "Brows calm, eyes steady.",
                    "camera": "The camera holds still.",
                }],
                "entry_state": "The pocket watch rests placed on the counter velvet.",
                "exit_state": "The pocket watch remains placed on the counter velvet.",
                "transition_motivation": "establishing_reset",
            },
            {
                "id": "S2", "beat_ids": ["B2"], "duration_s": 6.0,
                "visual_description": "{{C1}} speaks off-frame across the wooden counter.",
                "location": "雨夜钟表铺",
                "dialogue": [{"speaker_id": "老周", "text": "这表停了十年。", "start_s": 1.0, "end_s": 3.0}],
                "camera": {
                    "composition": "Medium close-up on {{C1}} behind the counter.",
                    "shot_size": "MCU", "move": "push_in", "motive": "press the question",
                    "movement": "Slow push in onto {{C1}}.",
                    "camera_setup": "single_focus", "focus_subject": "{{C1}}", "scene_angle": "left",
                },
                "ambience": "Steady rain and ticking clocks.", "music": "none",
                "blocking": {"axis": "counter", "placements": [
                    {"character": "老周", "zone": "left_mg", "facing": "three_quarter_right",
                     "posture": "seated behind the wooden counter", "props": ["brass pocket watch"],
                     "gaze_target": "off-frame toward {{C2}}", "prop_state": "planted_or_placed"},
                ]},
                "environment": {
                    "depth": "Velvet tray and hanging clocks behind.",
                    "light": "Amber desk lamp.",
                    "micro_motion": "Pendulums swing.",
                },
                "timeline": [{"start_s": 0.0, "end_s": 6.0, "action": "{{C1}} keeps his fingers beside the watch.",
                              "expression": "Eyelids narrow, jaw sets.", "camera": "Slow push in."}],
                "entry_state": "{{C1}} seated behind counter, watch placed on velvet.",
                "exit_state": "Watch remains placed on velvet.",
                "transition_motivation": "shot_reverse_shot",
            },
            {
                "id": "S3", "beat_ids": ["B3"], "duration_s": 6.0,
                "visual_description": "Reverse close-up on {{C2}} leaning over the counter.",
                "location": "雨夜钟表铺",
                "dialogue": [{"speaker_id": "客人", "text": "今晚能修好吗？", "start_s": 1.0, "end_s": 3.0}],
                "camera": {
                    "composition": "Reverse medium close-up on {{C2}}.",
                    "shot_size": "MCU", "move": "push_in", "motive": "reveal guest urgency",
                    "movement": "Slow push in onto {{C2}}.",
                    "camera_setup": "reverse_focus", "focus_subject": "{{C2}}", "scene_angle": "reverse",
                },
                "ambience": "Rain drumming outside.", "music": "none",
                "blocking": {"axis": "counter", "placements": [
                    {"character": "客人", "zone": "right_mg", "facing": "three_quarter_left",
                     "posture": "standing leaning toward the counter", "props": [],
                     "gaze_target": "off-frame toward {{C1}}"},
                ]},
                "environment": {
                    "depth": "Rain-streaked glass behind {{C2}}.",
                    "light": "Warm spill from desk lamp.",
                    "micro_motion": "Rain streaks.",
                },
                "timeline": [{"start_s": 0.0, "end_s": 6.0, "action": "{{C2}} presses a hand onto the counter edge.",
                              "expression": "Nostrils flare, lips part.", "camera": "Slow push in."}],
                "entry_state": "{{C2}} faces across the counter.",
                "exit_state": "{{C2}} waits without blinking.",
                "transition_motivation": "shot_reverse_shot",
            },
            {
                "id": "S4", "beat_ids": ["B4"], "duration_s": 6.0,
                "visual_description": "Flank two-shot as {{C1}} picks up the watch from the counter.",
                "location": "雨夜钟表铺", "dialogue": [],
                "camera": {
                    "composition": "Flank medium two-shot across the wooden counter.",
                    "shot_size": "MS", "move": "static", "movement": "The camera holds still.",
                    "camera_setup": "flank_axis_two_shot", "focus_subject": "{{C1}}, {{C2}}", "scene_angle": "right",
                },
                "ambience": "Ticking clocks and soft rain.", "music": "none",
                "blocking": {"axis": "counter", "placements": [
                    {"character": "老周", "zone": "left_mg", "facing": "facing_right",
                     "posture": "seated behind the wooden counter", "props": ["brass pocket watch"],
                     "gaze_target": "{{C2}}", "prop_state": "planted_or_placed"},
                    {"character": "客人", "zone": "right_mg", "facing": "facing_left",
                     "posture": "standing in front of the wooden counter", "props": [],
                     "gaze_target": "{{C1}}"},
                ]},
                "environment": {
                    "depth": "Counter in center, clock wall behind.",
                    "light": "Amber lamp.",
                    "micro_motion": "Dust in lamp beam.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 6.0,
                    "action": "{{C1}} picks up the brass pocket watch and studies the dial.",
                    "expression": "Brows knit together, gaze fixed on the dial.",
                    "camera": "The camera holds still.",
                }],
                "entry_state": "The brass pocket watch rests placed on the counter.",
                "exit_state": "{{C1}} holds the pocket watch in his palm.",
                "transition_motivation": "match_on_action",
            },
        ],
    }

    tokens = {"{{C1}}": "老周", "{{C2}}": "客人"}
    ctx = {"max_shot_seconds": 10.0, "continuity_predecessor": False,
           "registered_locations": [{"name": "雨夜钟表铺"}], "character_tokens": tokens}

    parsed, salvage_notes = parse_with_salvage(raw_board, SceneShotBoard)
    assert salvage_notes == []
    board_dict = parsed.model_dump(mode="json")

    seen_payloads: list[dict] = []
    polished, acting_warnings, meta = ad.polish_scene_board_acting(
        board_dict, scene, ctx, call_llm=_mock_camera_adaptive_acting_llm(seen_payloads)
    )
    assert acting_warnings == [] and meta["polished_shots"] == 4
    assert seen_payloads[0]["scene_stage"]["layout_summary"].startswith("A narrow rain-streaked watch shop")
    assert seen_payloads[0]["shots"][2]["camera_setup"] == "reverse_focus"
    assert seen_payloads[0]["shots"][2]["gaze_targets"]["客人"] == "off-frame toward {{C1}}"

    rows, verdict = landing_rows(polished, scene, ctx)
    assert verdict.accepted, verdict.refusals
    assert not any(
        r["code"] in {"SPEAKER_NOT_PRIMARY_FOCUS", "MISSING_REVERSE_ANGLE_COVERAGE",
                      "STAGING_BACK_TO_OPPONENT", "CROSS_SHOT_PROP_STATE_CONFLICT"}
        for r in verdict.refusals
    )

    for row in rows:
        compiled, _spec = _compile_and_verify(row, tokens, "雨夜钟表铺", prop_names=("brass pocket watch",))
        assert "turned three-quarter toward" not in compiled.prompt
        assert "holding brass pocket watch" not in compiled.sections["detailed_description"]
        if row["id"] in {"S1", "S2", "S4"}:
            assert (
                "already-planted/placed brass pocket watch from 0.0s"
                in compiled.sections["detailed_description"]
            )


# --- Genre B: Epic historical battle (香积寺大战) -------------------------------


def test_genre_b_epic_battle_camera_first_end_to_end():
    scene = {
        "location": "香积寺外旷野",
        "beats": [
            {"beat_type": "establishing", "visible_action": "两军阵前对峙。", "characters": ["李嗣业", "安守忠"],
             "spoken_lines": [], "beat_energy": "calm"},
            {"beat_type": "dialogue_exchange", "visible_action": "安守忠在敌阵前劝降。",
             "characters": ["李嗣业", "安守忠"],
             "spoken_lines": [{"speaker": "安守忠", "text": "李嗣业，降者免死！"}], "beat_energy": "probe"},
            {"beat_type": "action", "visible_action": "李嗣业将陌刀插进黄土立誓。", "characters": ["李嗣业"],
             "spoken_lines": [{"speaker": "李嗣业", "text": "今日之战，不死不休！"}], "beat_energy": "pressure"},
            {"beat_type": "action", "visible_action": "李嗣业握住插地陌刀拔出迎敌。", "characters": ["李嗣业"],
             "spoken_lines": [], "beat_energy": "turn_pause"},
            {"beat_type": "action", "visible_action": "两军正面冲锋格挡厮杀。", "characters": ["李嗣业", "安守忠"],
             "spoken_lines": [], "beat_energy": "erupt"},
        ],
    }
    raw_board = {
        "scene_stage": {
            "layout_summary": (
                "A broad loess plain before Xiangji Temple separating the Tang vanguard on the west "
                "from Rebel heavy cavalry on the east."
            ),
            "actors": [
                {"character": "李嗣业", "world_zone": "tang_vanguard", "faces_target": "安守忠", "stance": "on_foot"},
                {"character": "安守忠", "world_zone": "rebel_vanguard", "faces_target": "李嗣业", "stance": "mounted"},
            ],
            "extras_ecology": (
                "Thousands of Tang shield-bearers and Rebel heavy cavalry ranks stretch to the dusty horizon "
                "under whipping banners."
            ),
        },
        "shots": [
            {
                "id": "S1", "beat_ids": ["B1"], "duration_s": 7.0,
                "visual_description": "High wide across the open loess plain showing Tang ranks facing Rebel cavalry.",
                "location": "香积寺外旷野", "dialogue": [],
                "camera": {
                    "composition": "High wide framing both armies across the plain.",
                    "shot_size": "EWS", "move": "crane", "motive": "establish scale of both armies",
                    "movement": "Slow crane sweeps across the vanguard.",
                    "camera_setup": "establishing_wide", "focus_subject": "{{C1}}, {{C2}}",
                    "scene_angle": "front", "scene_angle_end": "left", "camera_height": "high_angle",
                },
                "ambience": "Howling wind and flapping war banners.", "music": "none",
                "blocking": {"axis": "plain", "placements": [
                    {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right",
                     "posture": "standing on foot at head of Tang line", "props": ["Tang modao"],
                     "gaze_target": "{{C2}}", "prop_state": "held"},
                    {"character": "安守忠", "zone": "right_mg", "facing": "facing_left",
                     "posture": "mounted on black warhorse", "props": ["curved saber"],
                     "gaze_target": "{{C1}}", "prop_state": "held"},
                ]},
                "environment": {
                    "depth": (
                        "Foreground commanders, midground shield wall, far background sea of thousands of "
                        "armored ranks stretching to the horizon."
                    ),
                    "light": "Hazy late-afternoon sun.",
                    "micro_motion": "Dust clouds and banners whipping.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 7.0,
                    "action": "{{C1}} and {{C2}} hold line opposite each other.",
                    "expression": "Jaws set, eyes locked.",
                    "camera": "Slow crane sweeps.",
                    "world_reaction": "thousands of spears glint as horses stamp",
                    "sfx": "wind across dry loess, armor clanking",
                }],
                "entry_state": "Two armies hold opposite sides of the plain.",
                "exit_state": "Both commanders stare face-to-face.",
                "transition_motivation": "establishing_reset",
            },
            {
                "id": "S2", "beat_ids": ["B2"], "duration_s": 6.5,
                "visual_description": "Reverse close angle on {{C2}} speaking from horseback.",
                "location": "香积寺外旷野",
                "dialogue": [{"speaker_id": "安守忠", "text": "李嗣业，降者免死！", "start_s": 1.0, "end_s": 3.4}],
                "camera": {
                    "composition": "Reverse low-angle close-up on {{C2}}.",
                    "shot_size": "MCU", "move": "push_in", "motive": "focus on the ultimatum",
                    "movement": "Slow push in onto {{C2}}.",
                    "camera_setup": "reverse_focus", "focus_subject": "{{C2}}",
                    "scene_angle": "reverse", "camera_height": "low_angle",
                },
                "ambience": "Wind and restless horses.", "music": "none",
                "blocking": {"axis": "plain", "placements": [
                    {"character": "安守忠", "zone": "right_fg", "facing": "three_quarter_left",
                     "posture": "mounted on black warhorse", "props": ["curved saber"],
                     "gaze_target": "off-frame toward {{C1}}", "prop_state": "held"},
                ]},
                "environment": {
                    "depth": "Thousands of rebel cavalry ranks stretching behind {{C2}} to the horizon.",
                    "light": "Hazy sun.", "micro_motion": "Black banners whipping.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 6.5,
                    "action": "{{C2}} leans slightly forward in the saddle.",
                    "expression": "Upper eyelids narrow, chin lifts.",
                    "camera": "Slow push in.",
                    "world_reaction": "warhorses stamp in the dusty ranks behind",
                    "sfx": "leather saddle creaking, hooves stamping",
                }],
                "entry_state": "{{C2}} mounted facing off-frame left.",
                "exit_state": "{{C2}} holds his saber steady.",
                "transition_motivation": "shot_reverse_shot",
            },
            {
                "id": "S3", "beat_ids": ["B3"], "duration_s": 6.5,
                "visual_description": "Tight low angle on {{C1}} driving the modao into the earth.",
                "location": "香积寺外旷野",
                "dialogue": [{"speaker_id": "李嗣业", "text": "今日之战，不死不休！", "start_s": 1.0, "end_s": 3.6}],
                "camera": {
                    "composition": "Low-angle MCU on {{C1}}.",
                    "shot_size": "MCU", "move": "push_in", "motive": "tighten on oath",
                    "movement": "Push in toward {{C1}}.",
                    "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                    "scene_angle": "front", "camera_height": "low_angle",
                },
                "ambience": "Dry wind and drumbeats.", "music": "none",
                "blocking": {"axis": "plain", "placements": [
                    {"character": "李嗣业", "zone": "left_fg", "facing": "three_quarter_right",
                     "posture": "standing on foot gripping modao", "props": ["Tang modao"],
                     "gaze_target": "off-frame toward {{C2}}", "prop_state": "held"},
                ]},
                "environment": {
                    "depth": "Thousands of Tang infantry ranks behind {{C1}}.",
                    "light": "Hazy sun.", "micro_motion": "Yellow dust rolling.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 7.0,
                    "action": "{{C1}} drives the modao blade-tip down into the loess.",
                    "expression": "Brows lock, jaw clenches.",
                    "camera": "Push in settles.",
                    "world_reaction": "Tang shield ranks brace forward",
                    "sfx": "heavy iron blade slamming into hard earth",
                }],
                "entry_state": "{{C1}} grips the modao upright on foot.",
                "exit_state": "The heavy modao stands planted in the loess.",
                "transition_motivation": "shot_reverse_shot",
            },
            {
                "id": "S4", "beat_ids": ["B4"], "duration_s": 6.0,
                "visual_description": "{{C1}} grips the planted modao and wrenches it out of the earth.",
                "location": "香积寺外旷野", "dialogue": [],
                "camera": {
                    "composition": "Medium close angle on {{C1}} pulling the planted modao.",
                    "shot_size": "MCU", "move": "tilt", "motive": "follow the blade rising from ground",
                    "movement": "Camera tilts up with the blade.",
                    "camera_setup": "single_focus", "focus_subject": "{{C1}}",
                    "scene_angle": "left", "camera_height": "ground_level",
                },
                "ambience": "Wind over dry dust.", "music": "none",
                "blocking": {"axis": "plain", "placements": [
                    {"character": "李嗣业", "zone": "left_fg", "facing": "facing_right",
                     "posture": "standing on foot with both hands on planted haft", "props": ["Tang modao"],
                     "gaze_target": "off-frame toward {{C2}}", "prop_state": "planted_or_placed"},
                ]},
                "environment": {
                    "depth": "Dense Tang spear ranks in midground and distant horizon.",
                    "light": "Hazy sun.", "micro_motion": "Dust swirls.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 6.0,
                    "action": "{{C1}} pulls the modao out of the earth and levels it.",
                    "expression": "Nostrils flare, lips press shut.",
                    "camera": "Camera tilts upward.",
                    "world_reaction": "thousands of spears angle forward",
                    "sfx": "iron blade tearing free of packed loess",
                }],
                "entry_state": "The modao stands planted in the loess under {{C1}}'s hands.",
                "exit_state": "{{C1}} holds the modao raised across his shoulder.",
                "transition_motivation": "match_on_action",
            },
            {
                "id": "S5", "beat_ids": ["B5"], "duration_s": 7.0,
                "visual_description": "Dynamic orbit around {{C1}} and {{C2}} colliding blade-to-blade face-to-face.",
                "location": "香积寺外旷野", "dialogue": [],
                "camera": {
                    "composition": "Dynamic low orbit circling the blade clash between {{C1}} and {{C2}}.",
                    "shot_size": "MS", "move": "orbit", "motive": "capture full-force blade clash",
                    "movement": "Fast low orbit sweeps around the clash.",
                    "camera_setup": "dynamic_orbit", "focus_subject": "{{C1}}, {{C2}}",
                    "scene_angle": "right", "scene_angle_end": "reverse", "camera_height": "low_angle",
                },
                "ambience": "Thunderous hooves and clashing steel.", "music": "none",
                "blocking": {"axis": "plain", "placements": [
                    {"character": "李嗣业", "zone": "left_mg", "facing": "facing_right",
                     "posture": "standing on foot bracing against charge", "props": ["Tang modao"],
                     "gaze_target": "{{C2}}", "prop_state": "held"},
                    {"character": "安守忠", "zone": "right_mg", "facing": "facing_left",
                     "posture": "mounted on black warhorse leaning into strike", "props": ["curved saber"],
                     "gaze_target": "{{C1}}", "prop_state": "held"},
                ]},
                "environment": {
                    "depth": (
                        "Foreground dust rushing past, midground clash, far background sea of thousands of "
                        "cavalry and infantry stretching to the horizon."
                    ),
                    "light": "Hazy sun.",
                    "micro_motion": "Towering dust clouds billowing.",
                },
                "timeline": [{
                    "start_s": 0.0,
                    "end_s": 7.0,
                    "action": "{{C1}} parries {{C2}}'s descending saber face-to-face.",
                    "expression": "Both lock eyes, jaws clenched hard.",
                    "camera": "Orbit sweeps around the locked blades.",
                    "world_reaction": "two massive lines collide across the dusty plain",
                    "sfx": "ringing steel clash, war drums, pounding hooves",
                }],
                "entry_state": "{{C1}} and {{C2}} collide face-to-face.",
                "exit_state": "Blades lock sparks mid-air between them.",
                "transition_motivation": "match_on_action",
            },
        ],
    }

    tokens = {"{{C1}}": "李嗣业", "{{C2}}": "安守忠"}
    ctx = {"max_shot_seconds": 10.0, "continuity_predecessor": False,
           "registered_locations": [{"name": "香积寺外旷野"}], "character_tokens": tokens}

    parsed = SceneShotBoard.model_validate(raw_board)
    board_dict = parsed.model_dump(mode="json")
    seen_payloads: list[dict] = []
    polished, acting_warnings, meta = ad.polish_scene_board_acting(
        board_dict, scene, ctx, call_llm=_mock_camera_adaptive_acting_llm(seen_payloads)
    )
    assert acting_warnings == [] and meta["polished_shots"] == 5

    rows, verdict = landing_rows(polished, scene, ctx)
    assert verdict.accepted, verdict.refusals
    # All 4 post-establishing shots in this fixture default to "cut", so only the new soft
    # SAME_SCENE_ALL_CUT_WARNING should fire (no other continuity warnings).
    assert [w["code"] for w in verdict.warnings] == ["SAME_SCENE_ALL_CUT_WARNING"]

    for row in rows:
        compiled, _spec = _compile_and_verify(row, tokens, "香积寺外旷野", prop_names=("Tang modao",))
        assert compiled.sections["non_diegetic_music"] == "N/A"
        assert "turned three-quarter toward" not in compiled.prompt
        desc = compiled.sections["detailed_description"]
        if row["id"] == "S4":
            assert "holding Tang modao" not in desc
            assert "already-planted/placed Tang modao from 0.0s" in desc
        if row["id"] == "S5":
            orbit_clause = (
                "Camera orbits dynamically around the center of the clash between <Subject 1> "
                "and <Subject 2> while both remain locked face-to-face"
            )
            assert desc.index(orbit_clause) < desc.index("In frame:")
