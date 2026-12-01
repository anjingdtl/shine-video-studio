"""Phase P0 tests: literary antipitfall checks, combat/vfx/orbit skill routing, compiler 2.14.0 & spec_review."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shine.agents.cinema_skills import (
    DEFAULT_SKILL_TOKEN_BUDGET,
    CinemaSkillRegistry,
    derive_task_tags,
    select_skills_for_role,
)
from shine.agents.crew_prompts import drama_screenwriter_prompt
from shine.foundation.h3_audio import (
    find_h3_antipitfall_findings,
    sanitize_h3_camera_and_motion_text,
)
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2130_VERSIONS,
    LEGACY_2140_VERSIONS,
    LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
    LEGACY_GROUNDING_V212_COMPILER_VERSION,
    LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    SKILL_SHA256,
    H3PromptCompiler,
)
from shine.h3.rulebook import PACK_ID, builtin_manifest, digest, recompile_for_provenance
from shine.h3.spec_review import review_h3_prompt
from shine.literary import drama
from shine.schemas import (
    CharacterPlacement,
    DialogueLine,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBlocking,
    ShotSpec,
    TemporalBeat,
)
from tests.test_h3_compiler_v29_immersion import REPLAY_BASELINE, REPLAY_VERSIONS, _compile, replay_cases
from tests.test_unified_world_camera_v210 import STYLE, scene_front, subject_an, subject_li

pytestmark = pytest.mark.unit


def _prop_item(label: str = "<Picture 3>", entity_id: str = "油灯") -> ReferenceManifestItem:
    return ReferenceManifestItem(
        label=label,
        asset_id=f"prop-{entity_id}",
        sha256="d" * 64,
        storage_key=f"assets/{entity_id}.png",
        content_type="image/png",
        use_as=ReferenceUse.PICTURE,
        role=entity_id,
        entity_id=entity_id,
        asset_role="prop",
    )


def test_literary_prompt_iron_rules_and_non_blocking_l0_checks():
    prompt = drama_screenwriter_prompt(scene_budget_seconds=45)
    assert "Short-beat action cap" in prompt
    assert "Self-contained opening" in prompt
    assert "Positive physical wording" in prompt
    assert "Named entities" in prompt

    # Cross-batch lazy reference & short-beat action overload are non-blocking warnings.
    scene = {
        "location": "钟表铺",
        "beats": [
            {
                "visible_action": "承接上一段，老周先把怀表塞进袖口，接着推开门，然后跨过门槛，随后再转身反锁木门。",
                "characters": ["老周"],
                "spoken_lines": [],
            },
            {
                "visible_action": "老周握紧铜钥匙推开柜门。",
                "characters": ["老周"],
                "spoken_lines": [{"speaker": "老周", "text": "门外雨停了，我们现在就出发。"}],
            },
        ],
    }
    verdict = drama.check_drama_scene(
        scene,
        cast=("老周",),
        locations=("钟表铺",),
        dialogue_ratio_percent=0,
    )
    assert verdict.accepted, verdict.refusals
    warn_codes = [w["code"] for w in verdict.warnings]
    assert "CROSS_BATCH_REFERENCE_DETECTED" in warn_codes
    assert "BEAT_ACTION_OVERLOAD" in warn_codes
    assert all(w["beat"] == 0 for w in verdict.warnings if w["code"] in {
        "CROSS_BATCH_REFERENCE_DETECTED", "BEAT_ACTION_OVERLOAD",
    })

    # Clean short action beat must NOT trigger false-positive overload or cross-batch warnings.
    clean_verdict = drama.check_drama_scene(
        {
            "location": "钟表铺",
            "beats": [
                {"visible_action": "老周推开木门，将铜钥匙按在柜台上。", "characters": ["老周"], "spoken_lines": []},
            ],
        },
        cast=("老周",),
        locations=("钟表铺",),
        dialogue_ratio_percent=0,
    )
    assert clean_verdict.accepted
    assert not any(
        w["code"] in {"CROSS_BATCH_REFERENCE_DETECTED", "BEAT_ACTION_OVERLOAD"}
        for w in clean_verdict.warnings
    )


def test_cinema_skills_strict_audit_and_seamless_combat_vfx_orbit_routing():
    version, skills, skipped = CinemaSkillRegistry().load_all(strict=True)
    assert version == "1.0.0"
    assert skipped == []
    by_id = {s.id: s for s in skills}

    # Verify new & updated references exist and carry required guidance.
    obs_refs = {r.path: r for r in by_id["observable-action-performance"].references}
    assert "observable-action-performance/references/action-causality-and-choreography.md" in obs_refs
    cam_refs = {r.path: r for r in by_id["motivated-camera-and-composition"].references}
    assert "motivated-camera-and-composition/references/h3-camera-variable-discipline.md" in cam_refs
    cont_body = by_id["physical-continuity-and-anti-glitch"].references[0].body
    assert "Generic Pronoun or Label Drift" in cont_body
    assert "Cross-Batch Lazy Reference" in cont_body
    assert "Persistent Appendage or Held Prop Omission" in cont_body
    assert "Short-Beat Action Overload" in cont_body

    # 1. Pure dialogue drama scene: does NOT derive combat/vfx/orbit, zero combat reference injection.
    dialogue_brief = "茶馆内，林岚端起瓷杯轻抿一口，平静说道：“账本就在桌下。”"
    dialogue_tags = derive_task_tags(
        "scriptwriter",
        tool="propose",
        brief=dialogue_brief,
        style={"film_type": "live_action"},
        assets=[{"id": "c1", "role": "character", "entity_id": "林岚"}],
    )
    assert "combat" not in dialogue_tags
    assert "vfx" not in dialogue_tags
    assert "orbit" not in dialogue_tags
    dialogue_sel = select_skills_for_role(
        "scriptwriter",
        brief=dialogue_brief,
        style={"film_type": "live_action"},
        assets=[{"id": "c1", "role": "character", "entity_id": "林岚"}],
    )
    selected_ref_paths = [r["path"] for s in dialogue_sel.selected for r in s.references]
    assert "observable-action-performance/references/action-causality-and-choreography.md" not in selected_ref_paths
    assert dialogue_sel.estimated_tokens <= DEFAULT_SKILL_TOKEN_BUDGET

    # 2. Combat + VFX brief: derives combat & vfx, injects action-causality reference within 1200 tokens.
    combat_brief = "城楼雨夜，李嗣业挥剑劈斩，刀光与金色法阵冲击波轰然交锋。"
    combat_tags = derive_task_tags(
        "scriptwriter",
        tool="propose",
        brief=combat_brief,
        style={"film_type": "live_action"},
        assets=[
            {"id": "c1", "role": "character", "entity_id": "李嗣业"},
            {"id": "p1", "role": "prop", "entity_id": "陌刀"},
        ],
    )
    assert "combat" in combat_tags
    assert "vfx" in combat_tags
    combat_sel = select_skills_for_role(
        "scriptwriter",
        brief=combat_brief,
        style={"film_type": "live_action"},
        assets=[
            {"id": "c1", "role": "character", "entity_id": "李嗣业"},
            {"id": "p1", "role": "prop", "entity_id": "陌刀"},
        ],
    )
    combat_ref_paths = [r["path"] for s in combat_sel.selected for r in s.references]
    assert "observable-action-performance/references/action-causality-and-choreography.md" in combat_ref_paths
    assert combat_sel.estimated_tokens <= DEFAULT_SKILL_TOKEN_BUDGET

    # 3. Orbit camera brief: derives orbit and injects H3 camera variable discipline within 1200 tokens.
    orbit_brief = "镜头做360度环绕运镜，围绕两名持剑对峙的角色完整旋转一圈。"
    orbit_tags = derive_task_tags(
        "cinematographer",
        tool="propose",
        brief=orbit_brief,
        style={"film_type": "live_action"},
    )
    assert "orbit" in orbit_tags
    orbit_sel = select_skills_for_role(
        "cinematographer",
        brief=orbit_brief,
        style={"film_type": "live_action"},
    )
    orbit_ref_paths = [r["path"] for s in orbit_sel.selected for r in s.references]
    assert "motivated-camera-and-composition/references/h3-camera-variable-discipline.md" in orbit_ref_paths
    assert orbit_sel.estimated_tokens <= DEFAULT_SKILL_TOKEN_BUDGET


def test_camera_positive_sanitizer_rewrites_bare_negations_and_preserves_replacements():
    raw = (
        "The camera stays in place and does not turn, gliding with no shake while "
        "focal length stays the same. Pause held frozen still."
    )
    cleaned = sanitize_h3_camera_and_motion_text(raw)
    assert "stays in place" not in cleaned.lower()
    assert "does not turn" not in cleaned.lower()
    assert "no shake" not in cleaned.lower()
    assert "focal length stays the same" not in cleaned.lower()
    assert "frozen still" not in cleaned.lower()
    assert "camera position stays locked at a single point" in cleaned.lower()
    assert "heading stays locked in one direction" in cleaned.lower()
    assert "with smooth steady motion" in cleaned.lower()
    assert "focal length stays locked at one setting" in cleaned.lower()
    assert "held completely steady" in cleaned.lower()

    # Replacement-style negations must remain verbatim untouched.
    replacement_prose = (
        "Camera executes a slow dolly-in instead of an optical zoom, "
        "using steady tripod framing rather than handheld movement without shaking."
    )
    cleaned_repl = sanitize_h3_camera_and_motion_text(replacement_prose)
    assert "instead of an optical zoom" in cleaned_repl
    assert "rather than handheld movement without shaking" in cleaned_repl


def test_compiler_214_guardrails_and_exact_213_and_earlier_replay():
    assert COMPILER_VERSION == "shine-h3-compiler/2.15.0"
    assert LEGACY_ANTIPITFALL_V214_COMPILER_VERSION in LEGACY_2140_VERSIONS
    assert LEGACY_ANTIPITFALL_V214_COMPILER_VERSION in KNOWN_COMPILER_VERSIONS
    assert LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION == "shine-h3-compiler/2.13.0"
    assert LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION in LEGACY_2130_VERSIONS
    assert LEGACY_GROUNDING_V212_COMPILER_VERSION in LEGACY_2130_VERSIONS
    assert LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION in KNOWN_COMPILER_VERSIONS
    assert COMPILER_VERSION in KNOWN_COMPILER_VERSIONS

    # 1. All <= 2.9.0 golden hashes remain 100% byte-identical.
    for name, case in replay_cases().items():
        for version in REPLAY_VERSIONS:
            replayed = _compile(case, version)
            assert replayed.prompt_sha256 == REPLAY_BASELINE[name][version], (name, version)

    # 2. Construct a shot exercising every 2.14.0 rule and compare 2.13.0 replay vs 2.14.0 output.
    manifest = [
        subject_li(),
        scene_front("<Picture 2>"),
        _prop_item("<Picture 3>", "油灯"),
    ]
    spec = ShotSpec(
        story_beat="{{C1}} walks along the **rainy corridor** beside the oil lamp.",
        duration_target_s=6.0,
        style_version_id="style-fixture",
        characters=["李嗣业"],
        character_tokens={"{{C1}}": "李嗣业"},
        camera={
            "shot_size": "Medium shot",
            "move": "lateral_track",
            "movement": (
                "Smooth lateral track following {{C1}} with no shake; "
                "the camera does not turn and focal length stays the same, "
                "using physical dolly tracking instead of an optical zoom."
            ),
            "director_style": "Legacy director style note that stays image-only.",
        },
        blocking=ShotBlocking(
            axis="corridor",
            placements=[
                CharacterPlacement(
                    character="李嗣业",
                    zone="center_mg",
                    facing="facing_right",
                    posture="walking steadily along the stone corridor",
                    props=[],
                )
            ],
        ),
        environment={
            "depth": "- weathered stone pillar\n- narrow wooden doorframe\n- distant courtyard wall",
            "light": "Warm lantern glow from screen right.",
            "micro_motion": "Rain streaks drift frozen still in the mist.",
        },
        timeline=[
            TemporalBeat(
                start_s=0.0,
                end_s=6.0,
                action="{{C1}} walks steadily past the **wooden table**.",
                expression="Focused gaze ahead.",
                camera="Lateral track stays in place vertically without shaking.",
            )
        ],
        prop_anchors={"油灯": "resting flat on the wooden table"},
        dialogue=[
            DialogueLine(speaker_id="李嗣业", text="前面就是城门。", start_s=1.0, end_s=3.0),
        ],
    )
    compiler = H3PromptCompiler()
    c213 = compiler.compile(
        spec=spec,
        style=STYLE,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    )
    c214 = compiler.compile(
        spec=spec,
        style=STYLE,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
    )

    # 2.13.0 keeps its exact un-sanitized bytes & replays cleanly via recompile_for_provenance.
    assert "with no shake" in c213.sections["detailed_description"]
    assert "Only <Subject 1> appears in frame throughout." not in c213.sections["detailed_description"]
    assert "contact shadow directly beneath it" not in c213.prompt
    assert "**wooden table**" in c213.prompt
    assert "Director style:" not in c213.prompt

    for stored in (c213, c214):
        frozen = SimpleNamespace(
            compiler_version=stored.compiler_version,
            shot_spec=spec,
            style_snapshot=STYLE,
            reference_manifest=manifest,
            generation_mode=stored.mode,
            project_language="Chinese",
            compiled_prompt=stored.prompt,
            prompt_sha256=stored.prompt_sha256,
            compiled_prompt_sections=stored.sections,
            manual_prompt=False,
            rulepack_id=PACK_ID,
            rulepack_hash=digest(builtin_manifest()),
            rule_version=stored.rule_version,
            prompt_skill_hash=SKILL_SHA256,
            style_version_id=spec.style_version_id,
            style_hash=digest(STYLE.model_dump(mode="json")),
            expected_duration_s=spec.duration_target_s,
        )
        replayed, variant = recompile_for_provenance(frozen)
        assert variant is None
        assert replayed.prompt == stored.prompt
        assert replayed.prompt_sha256 == stored.prompt_sha256

    # 2.14.0 enforces all P0 antipitfall guardrails while preserving 2.13.0 & audio invariants.
    detail_214 = c214.sections["detailed_description"]
    assert c214.compiler_version == "shine-h3-compiler/2.14.0"
    assert "Director style:" not in c214.prompt
    assert c214.sections["non_diegetic_music"] == "N/A"
    assert "**" not in c214.prompt
    assert "wooden table" in detail_214
    assert "with no shake" not in detail_214.lower()
    assert "does not turn" not in detail_214.lower()
    assert "focal length stays the same" not in detail_214.lower()
    assert "without shaking" not in detail_214.lower()
    assert "frozen still" not in detail_214.lower()
    assert "with smooth steady motion" in detail_214.lower()
    assert "camera heading stays locked in one direction" in detail_214.lower()
    assert "focal length stays locked at one setting" in detail_214.lower()
    assert "instead of an optical zoom" in detail_214
    assert "Only <Subject 1> appears in frame throughout." in detail_214
    assert (
        "resting flat on the wooden table, base flush with the surface and casting a contact shadow directly beneath it"
        in detail_214
    )
    assert "Space: weathered stone pillar, narrow wooden doorframe, distant courtyard wall." in detail_214

    # 3. Two-subject lateral track must NOT emit solo exclusivity anchor.
    two_person_spec = spec.model_copy(update={
        "characters": ["李嗣业", "安守忠"],
        "character_tokens": {"{{C1}}": "李嗣业", "{{C2}}": "安守忠"},
    })
    two_person_compiled = compiler.compile(
        spec=two_person_spec,
        style=STYLE,
        manifest=[subject_li(), subject_an(), scene_front("<Picture 3>")],
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
    )
    assert "appears in frame throughout" not in two_person_compiled.sections["detailed_description"]


def test_spec_review_detects_all_antipitfall_warnings_without_false_positives():
    bad_sections = {
        "subject_definitions": (
            "<Subject 1> is the lead (final version v2), shown in <Picture 1>.\n"
            "<Subject 2> is the rival, shown in <Picture 2>."
        ),
        "summary": "Ref2VA single-shot scene.",
        "retention_analysis": "<Subject 1> and <Subject 2> keep their reference look.",
        "detailed_description": (
            "[Shot 1] Continuing from the previous shot, **<Subject 1>** stands on an empty plaza. "
            "The camera stays in place with no shake; there are no pedestrians on the steps."
        ),
        "overall_soundscape": "Full, dynamic diegetic soundscape throughout.",
        "non_diegetic_music": "N/A",
    }
    bad_prompt = "\n\n".join(f"{k}:\n{v}" for k, v in bad_sections.items())
    findings = review_h3_prompt(bad_prompt, bad_sections, mode="ref2va")
    codes = {f["code"] for f in findings}
    assert {
        "H3_FORMATTING",
        "H3_SELF_CONTAINED",
        "H3_NEGATION",
        "H3_SUBJECT_BACKREF",
        "H3_INTERNAL_TOKEN",
    }.issubset(codes)
    assert all(f["severity"] == "warning" for f in findings)

    # Replacement-style negation alone must NOT trigger H3_NEGATION.
    clean_sections = {
        "subject_definitions": "<Subject 1> is the lead performer, shown in <Picture 1>.",
        "summary": "Ref2VA single-shot scene.",
        "retention_analysis": "<Subject 1> keeps the exact reference look.",
        "detailed_description": (
            "[Shot 1] <Subject 1> steps back instead of drawing the sword. "
            "Camera position stays locked at a single point with smooth steady motion."
        ),
        "overall_soundscape": "Full, dynamic diegetic soundscape throughout.",
        "non_diegetic_music": "N/A",
    }
    clean_prompt = "\n\n".join(f"{k}:\n{v}" for k, v in clean_sections.items())
    assert find_h3_antipitfall_findings(clean_prompt, clean_sections, mode="ref2va") == []
    assert review_h3_prompt(clean_prompt, clean_sections, mode="ref2va") == []
