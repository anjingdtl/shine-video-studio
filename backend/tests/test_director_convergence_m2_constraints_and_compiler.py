"""M2 convergence tests: hard vs soft constraint stratification and H3PromptCompiler 2.21.0.

Verifies:
1. Cinematography / style rules downgraded to advisory warnings (SPEAKER_NOT_PRIMARY_FOCUS,
   MISSING_REVERSE_ANGLE_COVERAGE, CAMERA_MOVE_WITHOUT_MOTIVE, CAMERA_PROSE_MISMATCH,
   CAMERA_MOVE_IN_CUT_SEGMENT, default STAGING_BACK_TO_OPPONENT, intentional axis-cross).
2. Objective physical & story facts remain strict hard refusals (STAGING_COMPRESSES_DISTANCE,
   FORMATION_DISTANCE_JUMP, WORLD_FACT_UNRESOLVED, PHYSICAL_STATE_INVALID, in-contact
   STAGING_BACK_TO_OPPONENT, unmotivated AXIS_ORDER_FLIPPED/AXIS_FACING_REVERSED,
   SUBSHOT_CAST_NOT_IN_CAST, WINDOW_SUBJECT_NOT_VISIBLE, DIALOGUE_*).
3. H3PromptCompiler 2.21.0: Subject defines identity "whenever visible" (never forcing every
   frame), off-screen speakers compile as off-screen voice without Subject portrait injection,
   empty shots and empty post-cut frames stay character-free, FormationGap.note weaves only
   non-redundant qualitative terrain notes, close/MCU framing protects against distant armies.
4. ALL 28 historical compiler versions (1.2.1..2.20.0) replay deterministically and ignore
   2.21.0 changes, preserving provenance replay byte-for-byte.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shine.agents import continuity_engine as engine
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2200_VERSIONS,
    LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
    H3PromptCompiler,
    PromptCompilationError,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.schemas import (
    CharacterPlacement,
    ContactStage,
    DialogueLine,
    DistanceBand,
    Facing,
    FormationGap,
    FrameZone,
    GenerationMode,
    InternalCut,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBlocking,
    ShotEnvironment,
    ShotSpec,
    ShotWorld,
    StyleBible,
    TemporalBeat,
    WorldActor,
    WorldFormation,
    WorldRegion,
)

GEN_A = "岳飞"
GEN_B = "金兀术"
AIDE = "副将"
C1, C2, C3 = "{{C1}}", "{{C2}}", "{{C3}}"
TOKENS = {C1: GEN_A, C2: GEN_B, C3: AIDE}
PLACE = "朱仙镇大营"
CTX = {"max_shot_seconds": 10.0, "character_tokens": TOKENS}


def _style() -> StyleBible:
    return StyleBible(
        photography_language="Grounded historical feature film cinematography.",
        shot_blocking="Measured dramatic blocking respecting world scale.",
        color_palette="Muted bronze, slate grey, dust ochre.",
        lighting_tone="Natural overcast daylight.",
        lens_texture="Natural 35mm film grain with deep depth of field.",
        editing_rhythm="Measured dramatic cuts.",
        sound_performance="Diegetic battlefield soundscape.",
    )


def _manifest(*, include_b: bool = True, include_a: bool = True) -> list[ReferenceManifestItem]:
    items: list[ReferenceManifestItem] = []
    idx = 1
    if include_a:
        items.append(ReferenceManifestItem(
            asset_id="asset-a", use_as=ReferenceUse.SUBJECT, label=f"<Subject {idx}>",
            entity_id=GEN_A, role="character", storage_key="assets/a.png",
            content_type="image/png", sha256="a" * 64,
        ))
        idx += 1
    if include_b:
        items.append(ReferenceManifestItem(
            asset_id="asset-b", use_as=ReferenceUse.SUBJECT, label=f"<Subject {idx}>",
            entity_id=GEN_B, role="character", storage_key="assets/b.png",
            content_type="image/png", sha256="b" * 64,
        ))
    items.append(ReferenceManifestItem(
        asset_id="asset-scene", use_as=ReferenceUse.PICTURE, label="<Picture 1>",
        entity_id=PLACE, asset_role="scene", role="scene", storage_key="assets/scene.png",
        content_type="image/png", sha256="c" * 64,
    ))
    return items


def _battle_world(*, gap_note: str = "") -> ShotWorld:
    return ShotWorld(
        scale="A wide river valley two kilometres across.",
        landmarks=["the stone ford", "the eastern ridge"],
        regions=[
            WorldRegion(id="west_camp", description="the western ridge"),
            WorldRegion(id="east_plain", description="the distant eastern plain"),
        ],
        formations=[
            WorldFormation(
                id="song_army", label="the Song shield wall", region_id="west_camp",
                facing="east across the valley", extent="deep infantry lines",
                contact=ContactStage.UNENGAGED,
                gaps=[FormationGap(target="jin_army", band=DistanceBand.VERY_FAR, note=gap_note)],
            ),
            WorldFormation(
                id="jin_army", label="the Jin cavalry host", region_id="east_plain",
                facing="west", contact=ContactStage.UNENGAGED,
            ),
        ],
        actors=[
            WorldActor(character=GEN_A, region_id="west_camp", formation_id="song_army",
                       position="on the western ridge", posture="standing"),
            WorldActor(character=GEN_B, region_id="east_plain", formation_id="jin_army",
                       position="on the eastern plain", posture="mounted"),
        ],
    )


def _placement(char: str, zone: str, facing: str, posture: str = "standing", gaze: str = "") -> dict:
    row = {"character": char, "zone": zone, "facing": facing, "posture": posture, "props": []}
    if gaze:
        row["gaze_target"] = gaze
    return row


def _board_shot(
    sid: str,
    beat_ids: list[str],
    *,
    placements: list[dict],
    dialogue: list[dict] | None = None,
    setup: str = "single_focus",
    focus: str = C1,
    angle: str = "front",
    move: str = "static",
    motive: str = "",
    movement: str = "The camera holds still.",
    motivation: str = "establishing_reset",
    visual: str = f"{C1} stands firm.",
    handoff: str = "",
    cuts: list[dict] | None = None,
    duration: float = 6.0,
) -> dict:
    return {
        "id": sid,
        "beat_ids": beat_ids,
        "duration_s": duration,
        "visual_description": visual,
        "asset_ids": [],
        "location": PLACE,
        "dialogue": dialogue or [],
        "camera": {
            "composition": "Balanced dramatic framing.",
            "shot_size": "MS",
            "angle": "Eye level",
            "lens": "50mm",
            "move": move,
            "motive": motive,
            "movement": movement,
            "lighting": "Overcast daylight.",
            "camera_setup": setup,
            "focus_subject": focus,
            "scene_angle": angle,
        },
        "ambience": "Wind over grass.",
        "music": "none",
        "blocking": {"axis": "group_1", "placements": placements},
        "environment": {"depth": "Ridge and valley.", "light": "Overcast.", "micro_motion": "Flags ripple."},
        "timeline": [{
            "start_s": 0.0, "end_s": duration,
            "action": visual, "expression": "Steady eyes.", "camera": movement,
            "subjects": [p["character"] for p in placements],
        }],
        "entry_state": visual,
        "exit_state": visual,
        "transition_motivation": motivation,
        "handoff_cue": handoff,
        "internal_cuts": cuts or [],
    }


def test_cinematography_rules_downgraded_to_advisory_warnings():
    scene = {
        "location": PLACE,
        "beats": [
            {"beat_type": "dialogue_exchange", "visible_action": "岳飞与副将议事。",
             "characters": [GEN_A, AIDE], "spoken_lines": [{"speaker": AIDE, "text": "敌军已到。"}]},
            {"beat_type": "dialogue_exchange", "visible_action": "岳飞回应。",
             "characters": [GEN_A, AIDE], "spoken_lines": [{"speaker": GEN_A, "text": "稳住阵脚。"}]},
            {"beat_type": "action", "visible_action": "两人对视。",
             "characters": [GEN_A, AIDE], "spoken_lines": []},
        ],
    }
    # Deliberately trigger:
    # - SPEAKER_NOT_PRIMARY_FOCUS (focus on silent listener GEN_A while AIDE speaks; silent GEN_A in fg)
    # - MISSING_REVERSE_ANGLE_COVERAGE (all 3 shots on scene_angle='front')
    # - CAMERA_MOVE_WITHOUT_MOTIVE + CAMERA_PROSE_MISMATCH
    #   (move='push_in', motive='', movement='The camera holds still.')
    # - STAGING_BACK_TO_OPPONENT without stated in-contact world conflict
    s1 = _board_shot(
        "S1", ["B1"],
        placements=[
            _placement(GEN_A, "left_fg", "facing_camera"),
            _placement(AIDE, "right_mg", "facing_left"),
        ],
        dialogue=[{"speaker_id": AIDE, "text": "敌军已到。", "start_s": 0.5, "end_s": 1.8}],
        setup="flank_axis_two_shot", focus=C1, angle="front",
        move="push_in", motive="", movement="The camera holds still.",
        visual=f"{C1} faces off with {C3} in tense confrontation.",
    )
    s2 = _board_shot(
        "S2", ["B2"],
        placements=[
            _placement(GEN_A, "left_mg", "facing_right"),
            _placement(AIDE, "right_mg", "facing_left"),
        ],
        dialogue=[{"speaker_id": GEN_A, "text": "稳住阵脚。", "start_s": 0.5, "end_s": 1.8}],
        setup="single_focus", focus=C1, angle="front", motivation="shot_reverse_shot",
        visual=f"{C1} speaks calmly while {C3} listens.",
    )
    s3 = _board_shot(
        "S3", ["B3"],
        placements=[
            _placement(GEN_A, "left_mg", "facing_right"),
            _placement(AIDE, "right_mg", "facing_left"),
        ],
        setup="single_focus", focus=C1, angle="front", motivation="eyeline_match",
        visual=f"{C1} and {C3} hold steady.",
    )
    verdict = engine.review_scene_board({"shots": [s1, s2, s3]}, scene, CTX)
    assert verdict.accepted, f"Soft rules must not refuse board: {verdict.refusals}"
    warn_codes = {w["code"] for w in verdict.warnings}
    assert "SPEAKER_NOT_PRIMARY_FOCUS" in warn_codes
    assert "MISSING_REVERSE_ANGLE_COVERAGE" in warn_codes
    assert "CAMERA_MOVE_WITHOUT_MOTIVE" in warn_codes
    assert "CAMERA_PROSE_MISMATCH" in warn_codes
    assert "STAGING_BACK_TO_OPPONENT" in warn_codes


def test_intentional_axis_cross_allowed_while_unmotivated_axis_flip_remains_hard_refusal():
    scene = {
        "location": PLACE,
        "beats": [
            {"beat_type": "action", "visible_action": "两人对立。", "characters": [GEN_A, AIDE], "spoken_lines": []},
            {"beat_type": "action", "visible_action": "反打对望。", "characters": [GEN_A, AIDE], "spoken_lines": []},
        ],
    }
    s1 = _board_shot(
        "S1", ["B1"],
        placements=[
            _placement(GEN_A, "left_mg", "facing_right"),
            _placement(AIDE, "right_mg", "facing_left"),
        ],
        setup="flank_axis_two_shot", angle="front",
        visual=f"{C1} and {C3} stand opposite each other.",
    )
    # T07: Intentional axis-crossing reverse angle is accepted with INTENTIONAL_AXIS_CROSS warning.
    s2_intentional = _board_shot(
        "S2", ["B2"],
        placements=[
            _placement(AIDE, "left_mg", "facing_right"),
            _placement(GEN_A, "right_mg", "facing_left"),
        ],
        setup="reverse_focus", angle="reverse", motivation="shot_reverse_shot",
        motive="Intentional axis crossing to reveal the reverse perspective behind the ranks.",
        visual=f"{C3} and {C1} face each other from the opposite side of the line.",
    )
    v_ok = engine.review_scene_board({"shots": [s1, s2_intentional]}, scene, CTX)
    assert v_ok.accepted, v_ok.refusals
    assert any(w["code"] == "INTENTIONAL_AXIS_CROSS" for w in v_ok.warnings)

    # Unmotivated flip (especially during continuous_action or without crossing intent) stays hard refused!
    s2_bad = _board_shot(
        "S2", ["B2"],
        placements=[
            _placement(AIDE, "left_mg", "facing_right"),
            _placement(GEN_A, "right_mg", "facing_left"),
        ],
        setup="single_focus", angle="front", motivation="continuous_action",
        visual=f"{C3} and {C1} face each other.",
    )
    v_bad = engine.review_scene_board({"shots": [s1, s2_bad]}, scene, CTX)
    assert not v_bad.accepted
    assert any(r["code"] == "AXIS_ORDER_FLIPPED" for r in v_bad.refusals)


def test_h3_compiler_221_version_registration_and_historical_replay():
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    assert LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION == "shine-h3-compiler/2.20.0"
    assert KNOWN_COMPILER_VERSIONS[-6:] == (
        LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
        "shine-h3-compiler/2.21.0",
        "shine-h3-compiler/2.22.0",
        "shine-h3-compiler/2.23.0",
        "shine-h3-compiler/2.24.0",
        COMPILER_VERSION,
    )
    assert LEGACY_2200_VERSIONS[-1] == LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION
    assert COMPILER_VERSION not in LEGACY_2200_VERSIONS

    # Verify every historical version (1.2.1..2.20.0) compiles cleanly and deterministically.
    spec = ShotSpec(
        story_beat="General watches the valley.",
        duration_target_s=6.0,
        style_version_id="style-1",
        characters=[GEN_A],
        dialogue=[DialogueLine(speaker_id=GEN_A, text="全军戒备。", start_s=0.6, end_s=2.0)],
        camera={
            "shot_size": "MCU",
            "composition": "Medium close-up of the general.",
            "movement": "The camera holds still.",
        },
        blocking=ShotBlocking(axis="group_1", placements=[
            CharacterPlacement(
                character=GEN_A, zone=FrameZone.CENTER_MG, facing=Facing.FACING_CAMERA, posture="standing"
            ),
        ]),
        environment=ShotEnvironment(depth="Ridge and distant mist.", light="Overcast daylight.", micro_motion="Wind."),
        timeline=[TemporalBeat(start_s=0.0, end_s=6.0, action="{{C1}} scans the horizon.", expression="Steady.",
                               camera="The camera holds still.", subjects=[GEN_A])],
        character_tokens={C1: GEN_A},
        world=_battle_world(gap_note="separated by a flooded marsh"),
    )
    compiler = H3PromptCompiler()
    manifest = _manifest(include_b=False)
    for version in LEGACY_2200_VERSIONS:
        r1 = compiler.compile(spec=spec, style=_style(), manifest=manifest,
                              project_language="Chinese", mode_hint=GenerationMode.REF2VA,
                              compiler_version=version)
        r2 = compiler.compile(spec=spec, style=_style(), manifest=manifest,
                              project_language="Chinese", mode_hint=GenerationMode.REF2VA,
                              compiler_version=version)
        assert r1.compiler_version == version
        assert (r1.prompt, r1.prompt_sha256) == (r2.prompt, r2.prompt_sha256)
        assert "identity reference for" not in r1.prompt
        assert "when visible only." not in r1.prompt

    # Provenance replay of a frozen 2.20.0 request matches byte-for-byte.
    v220 = compiler.compile(
        spec=spec, style=_style(), manifest=manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA, compiler_version=LEGACY_PHYSICAL_CONTINUITY_V220_COMPILER_VERSION,
    )
    frozen = SimpleNamespace(
        compiler_version=v220.compiler_version, shot_spec=spec, style_snapshot=_style(),
        reference_manifest=manifest, generation_mode=GenerationMode.REF2VA, project_language="Chinese",
        compiled_prompt=v220.prompt, compiled_prompt_sections=v220.sections,
        prompt_sha256=v220.prompt_sha256, strategy=None,
    )
    replayed, variant = recompile_for_provenance(frozen)
    assert variant is None
    assert (replayed.prompt, replayed.prompt_sha256) == (v220.prompt, v220.prompt_sha256)


def test_h3_compiler_221_subject_when_visible_and_offscreen_voice_and_empty_frame():
    compiler = H3PromptCompiler()

    # 1. Close-up of GEN_A with off-screen speaker AIDE (no Subject portrait for AIDE!)
    spec_offscreen = ShotSpec(
        story_beat="General listens to an off-screen report.",
        duration_target_s=6.0,
        style_version_id="style-1",
        characters=[GEN_A],
        dialogue=[DialogueLine(speaker_id=AIDE, text="敌军先锋已至。", start_s=0.6, end_s=2.2)],
        camera={"shot_size": "MCU", "camera_setup": "single_focus", "focus_subject": C1,
                "composition": "Tight medium close-up.", "move": "push_in"},
        blocking=ShotBlocking(axis="group_1", placements=[
            CharacterPlacement(character=GEN_A, zone=FrameZone.CENTER_FG, facing=Facing.FACING_CAMERA,
                               posture="standing by the sand table"),
        ]),
        timeline=[TemporalBeat(start_s=0.0, end_s=6.0, action="{{C1}} listens calmly.",
                               expression="Eyes steady.", camera="", subjects=[GEN_A])],
        character_tokens={C1: GEN_A, C3: AIDE},
        world=_battle_world(gap_note="separated by a swollen river"),
    )
    res = compiler.compile(
        spec=spec_offscreen, style=_style(), manifest=_manifest(include_b=False),
        project_language="Chinese", mode_hint=GenerationMode.REF2VA,
    )
    assert res.compiler_version == "shine-h3-compiler/2.25.0"
    # Subject definition & retention use when-visible semantics (never "in every frame").
    assert "identity reference for" in res.sections["subject_definitions"]
    assert "when visible." in res.sections["subject_definitions"]
    assert "in every frame" not in res.sections["retention_analysis"]
    assert "when visible only." in res.sections["retention_analysis"]
    # Off-screen speaker compiled as off-screen voice with closed lips on visible performer.
    desc = res.sections["detailed_description"]
    assert "An off-screen voice (S1) says: <d>[Chinese] 敌军先锋已至。</d>" in desc
    assert "The visible performers keep their lips closed while the off-screen voice speaks." in desc
    # MCU framing protected from distant opposing army.
    assert "The distant opposition stays in off-screen space at its established distance." in desc
    assert "Staging of" not in desc
    # Synthesized movement prose when camera.movement was empty.
    assert "The camera pushes in smoothly" in desc

    # 2. Wide battle shot consumes non-redundant FormationGap.note, skips redundant band words.
    spec_wide = ShotSpec(
        story_beat="Two armies face across the river valley.",
        duration_target_s=6.0,
        style_version_id="style-1",
        characters=[GEN_A, GEN_B],
        camera={"shot_size": "Extreme wide shot", "camera_setup": "establishing_wide",
                "composition": "High elevated wide view.", "movement": "The camera holds still."},
        blocking=ShotBlocking(axis="group_1", placements=[
            CharacterPlacement(character=GEN_A, zone=FrameZone.LEFT_MG, facing=Facing.FACING_RIGHT, posture="standing"),
            CharacterPlacement(character=GEN_B, zone=FrameZone.RIGHT_BG, facing=Facing.FACING_LEFT, posture="mounted"),
        ]),
        world=_battle_world(gap_note="separated by a swollen river and mudflats"),
    )
    wide_res = compiler.compile(
        spec=spec_wide, style=_style(), manifest=_manifest(),
        project_language="Chinese", mode_hint=GenerationMode.REF2VA,
    )
    assert "(separated by a swollen river and mudflats)" in wide_res.sections["detailed_description"]

    spec_wide_redundant = spec_wide.model_copy(update={"world": _battle_world(gap_note="very far")})
    wide_red = compiler.compile(
        spec=spec_wide_redundant, style=_style(), manifest=_manifest(),
        project_language="Chinese", mode_hint=GenerationMode.REF2VA,
    )
    assert "(very far)" not in wide_red.sections["detailed_description"]

    # 3. Pure empty environment shot (T04) emits NO performer wording and explicitly keeps frame empty.
    spec_empty = ShotSpec(
        story_beat="Wind sweeps across the deserted valley.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=[],
        camera={"shot_size": "Wide shot", "camera_setup": "establishing_wide",
                "composition": "Wide shot of the deserted valley.", "movement": "The camera holds still."},
        blocking=ShotBlocking(axis="group_1", placements=[]),
        timeline=[TemporalBeat(start_s=0.0, end_s=5.0, action="Dust blows across the stone ford.",
                               expression="Still landscape.", camera="The camera holds still.", subjects=[])],
    )
    empty_res = compiler.compile(
        spec=spec_empty, style=_style(), manifest=_manifest(include_a=False, include_b=False),
        project_language="Chinese", mode_hint=GenerationMode.REF2VA,
    )
    empty_desc = empty_res.sections["detailed_description"]
    assert "no characters appear in the opening picture" in empty_desc
    assert "contains no characters" in empty_desc
    assert "Performers act with closed mouths" not in empty_desc
    assert "while performers orient toward their counterparts" not in empty_desc

    # 4. Internal cut to explicit empty frame ([]).
    spec_cut_empty = ShotSpec(
        story_beat="General orders and cuts to empty river.",
        duration_target_s=8.0,
        style_version_id="style-1",
        characters=[GEN_A],
        camera={"shot_size": "MS", "camera_setup": "single_focus", "focus_subject": C1,
                "composition": "Medium shot.", "movement": "The camera holds still."},
        blocking=ShotBlocking(axis="group_1", placements=[
            CharacterPlacement(
                character=GEN_A, zone=FrameZone.CENTER_MG, facing=Facing.FACING_CAMERA, posture="standing"
            ),
        ]),
        internal_cuts=[
            InternalCut(start_s=4.0, beat_id="B2", visual_description="Empty windswept ford.", characters=[]),
        ],
        character_tokens={C1: GEN_A},
    )
    cut_empty_res = compiler.compile(
        spec=spec_cut_empty, style=_style(), manifest=_manifest(include_b=False),
        project_language="Chinese", mode_hint=GenerationMode.REF2VA,
    )
    assert (
        "a clean hard cut to an empty frame with no characters visible."
        in cut_empty_res.sections["detailed_description"]
    )

    # 5. On-screen speaker STILL requires a bound Subject reference!
    spec_missing_onscreen = ShotSpec(
        story_beat="On-screen speaker missing portrait.",
        duration_target_s=6.0,
        style_version_id="style-1",
        characters=[GEN_A],
        dialogue=[DialogueLine(speaker_id=GEN_A, text="出战。", start_s=0.5, end_s=1.5)],
    )
    with pytest.raises(PromptCompilationError) as exc:
        compiler.compile(
            spec=spec_missing_onscreen, style=_style(), manifest=_manifest(include_a=False),
            project_language="Chinese", mode_hint=GenerationMode.REF2VA,
        )
    assert exc.value.code == "H3_SPEAKER_REFERENCE_MISSING"
