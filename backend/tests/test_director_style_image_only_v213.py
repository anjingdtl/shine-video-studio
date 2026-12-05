"""Regression coverage for converging director styles to image generation only & shine-h3-compiler/2.13.0."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from shine.agents.scene_director import resolve_cached_translations
from shine.asset_center.character_sheet import STEP_SPECS as CHAR_STEP_SPECS
from shine.asset_center.character_sheet import build_step_prompts
from shine.asset_center.models import LibraryRenderTask
from shine.asset_center.scene_sheet import EDIT_STEP_SPECS as SCENE_EDIT_SPECS
from shine.asset_center.scene_sheet import build_scene_step_prompts
from shine.comfyops.models import PLAN_PURPOSE_ASSET_PREPARATION, AssetRequirement, PreProductionPlan
from shine.director_styles.catalog import CatalogEntry, DirectorStyleCatalog, canonical_sha256
from shine.director_styles.contracts import DirectorStyleProfile
from shine.director_styles.service import (
    DEFAULT_STYLE_BIBLE_EN,
    camera_style_text,
    image_style_projection,
    make_binding,
    sound_style_text,
)
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2120_VERSIONS,
    LEGACY_GROUNDING_V212_COMPILER_VERSION,
    LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    SKILL_SHA256,
    H3PromptCompiler,
)
from shine.h3.rulebook import PACK_ID, builtin_manifest, digest, recompile_for_provenance
from shine.materialprep import execution as mp_execution
from shine.materialprep import image_prompts
from shine.materialprep.contracts import MaterialImageBrief, MaterialVisualDirection
from shine.materialprep.models import MaterialItem, MaterialRun
from shine.materialprep.prompt_source import (
    MANUAL_TEMPLATE_VERSION,
    PromptSourceError,
    compose_requirement_prompt,
    compose_user_image_prompt,
    project_visual_facts,
)
from shine.materialprep.qwen_image_standard import NEUTRAL_STUDIO_LIGHTING
from shine.schemas import (
    FrameRole,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotSpec,
    StyleBible,
)
from tests.conftest import create_project
from tests.test_h3_compiler_v29_immersion import REPLAY_BASELINE, REPLAY_VERSIONS, _compile, replay_cases

pytestmark = pytest.mark.integration


def _freeze_director_style(client, project_id: str, profile_id: str = "wong-kar-wai", *, strength: str = "balanced"):
    entry = DirectorStyleCatalog().get(profile_id)
    state = client.get(f"/api/v1/projects/{project_id}/director-style").json()
    applied = client.post(
        f"/api/v1/projects/{project_id}/director-style/apply-draft",
        json={
            "profile_id": entry.profile.id,
            "profile_version": entry.profile.version,
            "profile_sha256": entry.sha256,
            "strength": strength,
            "expected_draft_sha256": state["draft_sha256"],
        },
    )
    assert applied.status_code == 200, applied.text
    frozen = client.post(f"/api/v1/projects/{project_id}/style/freeze", json={})
    assert frozen.status_code == 201, frozen.text
    return entry, frozen.json()


def test_image_style_projection_family_whitelists_priority_and_strength():
    entry = DirectorStyleCatalog().get("wong-kar-wai")
    balanced = make_binding(entry, "balanced", entry.profile.style_bible)
    subtle = make_binding(entry, "subtle", entry.profile.style_bible)
    strong = make_binding(entry, "strong", entry.profile.style_bible)

    assert image_style_projection(None, family="scene") is None
    assert image_style_projection({}, family="scene") is None
    assert image_style_projection(balanced, family="unknown") is None

    # Scene allows lighting + color + texture; video-dynamic targets are never present.
    scene_proj = image_style_projection(balanced, family="scene")
    assert scene_proj is not None
    assert scene_proj["profile_id"] == "wong-kar-wai"
    assert scene_proj["strength"] == "balanced"
    assert scene_proj["applied_targets"] == ["lighting", "color", "texture"]
    assert "warm practical source" in scene_proj["lighting"].lower()
    assert "warm amber" in scene_proj["color"].lower()
    assert "gentle optical softness" in scene_proj["texture"].lower()
    assert not scene_proj["lighting"].endswith(".")
    for dynamic_key in ("camera", "editing", "sound"):
        assert dynamic_key not in scene_proj
    joined_scene = " ".join((scene_proj["lighting"], scene_proj["color"], scene_proj["texture"])).lower()
    assert "layered foreground" not in joined_scene
    assert "reaction space" not in joined_scene
    assert "city ambience" not in joined_scene

    # Character and prop allow ONLY color + texture; lighting is strictly withheld.
    for family in ("character", "prop"):
        proj = image_style_projection(balanced, family=family)
        assert proj is not None
        assert proj["applied_targets"] == ["color", "texture"]
        assert proj["lighting"] == ""
        assert "warm amber" in proj["color"].lower()
        assert "gentle optical softness" in proj["texture"].lower()

    # Strength levels propagate through the single resolve_frozen_binding adjudicator.
    subtle_proj = image_style_projection(subtle, family="scene")
    strong_proj = image_style_projection(strong, family="scene")
    assert subtle_proj["strength"] == "subtle"
    assert strong_proj["strength"] == "strong"
    strength_hashes = {
        subtle_proj["resolution_sha256"],
        scene_proj["resolution_sha256"],
        strong_proj["resolution_sha256"],
    }
    assert len(strength_hashes) == 3

    # Multi-technique target takes only the highest-priority single instruction_en.
    payload = entry.profile.model_dump(mode="json")
    payload["id"] = "multi-color-test"
    payload["techniques"].append({
        "id": "z-secondary-color",
        "target": "color",
        "priority": 99,
        "when": {"scene_tags_any": []},
        "instruction_en": "Keep cool slate shadows balanced with muted ivory highlights.",
        "requires_capabilities": [],
        "conflicts_with": [],
    })
    custom_profile = DirectorStyleProfile.model_validate(payload)
    custom_entry = CatalogEntry(
        profile=custom_profile,
        sha256=canonical_sha256(custom_profile.model_dump(mode="json")),
    )
    custom_binding = make_binding(custom_entry, "strong", custom_profile.style_bible)
    custom_proj = image_style_projection(custom_binding, family="character")
    assert custom_proj["color"] == "Keep cool slate shadows balanced with muted ivory highlights"
    assert "amber" not in custom_proj["color"].lower()

    # Tampered/invalid strength fails closed via validate_binding.
    bad_binding = {**balanced, "strength": "invalid-strength"}
    with pytest.raises(HTTPException) as exc_info:
        image_style_projection(bad_binding, family="scene")
    assert exc_info.value.status_code == 409


def test_preview_and_execution_share_exact_bytes_sha256_and_preserve_manual_and_lora_rules(api):
    client, factory, _settings = api
    project_id = create_project(client, "生图导演风格一致性")
    _entry, frozen = _freeze_director_style(client, project_id, "wong-kar-wai", strength="balanced")

    scene_brief = {
        "appearance": "empty rain-slicked alley with weathered brick walls and wet cobblestones",
        "must_keep": ["weathered brick walls"],
        "avoid": [],
        "questions": [],
    }
    char_brief = {
        "appearance": "young detective in a dark wool overcoat with short black hair",
        "must_keep": ["dark wool overcoat"],
        "avoid": [],
        "questions": [],
    }
    base_direction = {"era": "1960s Hong Kong", "palette": "", "lighting": "", "texture": "", "notes": ""}

    with factory.begin() as db:
        facts = project_visual_facts(db, project_id)
        assert facts["director_style_binding"] is not None
        assert facts["director_style_summary"]["profile_id"] == "wong-kar-wai"
        assert facts["director_style_summary"]["resolution_sha256"] == frozen["director_style"]["resolution_sha256"]

        plan = PreProductionPlan(
            project_id=project_id,
            purpose=PLAN_PURPOSE_ASSET_PREPARATION,
            status="READY",
            sha256="1" * 64,
            payload={"visual_direction": base_direction},
        )
        db.add(plan)
        db.flush()

        scene_req = AssetRequirement(
            project_id=project_id,
            plan_id=plan.id,
            status="REQUIRED",
            sha256="2" * 64,
            payload={"family": "scene", "entity_id": "Alley", "brief": scene_brief},
        )
        char_req = AssetRequirement(
            project_id=project_id,
            plan_id=plan.id,
            status="REQUIRED",
            sha256="3" * 64,
            payload={"family": "character", "entity_id": "Detective", "brief": char_brief},
        )
        manual_req = AssetRequirement(
            project_id=project_id,
            plan_id=plan.id,
            status="REQUIRED",
            sha256="4" * 64,
            payload={
                "family": "scene",
                "entity_id": "ManualAlley",
                "brief": scene_brief,
                "manual_prompt": {
                    "prompt": "Handcrafted verbatim scene prompt kept untouched.",
                    "negative_prompt": "blurry",
                    "sha256": hashlib.sha256(b"Handcrafted verbatim scene prompt kept untouched.").hexdigest(),
                },
            },
        )
        db.add_all([scene_req, char_req, manual_req])
        db.flush()

        run = MaterialRun(
            project_id=project_id,
            plan_id=plan.id,
            confirmation_id="conf-1",
            confirmation_hash="5" * 64,
            idempotency_key="mat-run-v213-1",
            request_hash="6" * 64,
            mode="production",
            status="QUEUED",
            payload={},
            sha256="7" * 64,
        )
        db.add(run)
        db.flush()

        scene_item = MaterialItem(
            run_id=run.id,
            project_id=project_id,
            requirement_id=scene_req.id,
            status="QUEUED",
            payload={"family": "scene", "brief": scene_brief, "visual_direction": base_direction},
            sha256="8" * 64,
        )
        char_item = MaterialItem(
            run_id=run.id,
            project_id=project_id,
            requirement_id=char_req.id,
            status="QUEUED",
            payload={"family": "character", "brief": char_brief, "visual_direction": base_direction},
            sha256="9" * 64,
        )
        manual_item = MaterialItem(
            run_id=run.id,
            project_id=project_id,
            requirement_id=manual_req.id,
            status="QUEUED",
            payload={"family": "scene", "brief": scene_brief, "visual_direction": base_direction},
            sha256="a" * 64,
        )
        db.add_all([scene_item, char_item, manual_item])
        db.flush()
        scene_req_id, char_req_id, manual_req_id = scene_req.id, char_req.id, manual_req.id
        scene_item_id, char_item_id, manual_item_id = scene_item.id, char_item.id, manual_item.id

    # 1. Scene preview vs real execution: byte-identical prompt, negative_prompt, and sha256.
    scene_preview = client.get(
        f"/api/v1/projects/{project_id}/director/materials/requirements/{scene_req_id}/prompt"
    )
    assert scene_preview.status_code == 200, scene_preview.text
    scene_exec = mp_execution._compose_prompt(mp_execution._load_context(factory, scene_item_id))
    assert scene_preview.json()["prompt"] == scene_exec.prompt
    assert scene_preview.json()["negative_prompt"] == scene_exec.negative_prompt
    assert scene_preview.json()["prompt_sha256"] == scene_exec.sha256
    assert scene_exec.template_version == image_prompts.PROMPT_TEMPLATE_VERSION == "material-image-v7-qwen21"
    assert "warm practical source" in scene_exec.prompt.lower()
    assert "warm amber" in scene_exec.prompt.lower()
    assert "gentle optical softness" in scene_exec.prompt.lower()
    assert "layered foreground" not in scene_exec.prompt.lower()

    # 2. Character preview vs real execution: neutral studio lighting intact, no director lighting.
    char_preview = client.get(
        f"/api/v1/projects/{project_id}/director/materials/requirements/{char_req_id}/prompt"
    )
    assert char_preview.status_code == 200, char_preview.text
    char_exec = mp_execution._compose_prompt(mp_execution._load_context(factory, char_item_id))
    assert char_preview.json()["prompt"] == char_exec.prompt
    assert char_preview.json()["negative_prompt"] == char_exec.negative_prompt
    assert char_preview.json()["prompt_sha256"] == char_exec.sha256
    assert NEUTRAL_STUDIO_LIGHTING in char_exec.prompt
    assert "warm practical source" not in char_exec.prompt.lower()
    assert "warm amber" in char_exec.prompt.lower()
    assert "gentle optical softness" in char_exec.prompt.lower()

    # 3. Frozen manual prompt stays verbatim and is never overwritten by director style.
    manual_preview = client.get(
        f"/api/v1/projects/{project_id}/director/materials/requirements/{manual_req_id}/prompt"
    )
    assert manual_preview.status_code == 200, manual_preview.text
    manual_exec = mp_execution._compose_prompt(mp_execution._load_context(factory, manual_item_id))
    assert manual_preview.json()["prompt"] == manual_exec.prompt == "Handcrafted verbatim scene prompt kept untouched."
    assert manual_preview.json()["prompt_sha256"] == manual_exec.sha256
    assert manual_exec.template_version == MANUAL_TEMPLATE_VERSION

    # 4. Styled (LoRA / Preset) lighting deference & MAX_COMPOSED_PROMPT_CHARS guardrail stay intact.
    with factory() as db:
        facts = project_visual_facts(db, project_id)
    styled_scene = compose_requirement_prompt(
        family="scene",
        brief=MaterialImageBrief.model_validate(scene_brief),
        visual_direction=MaterialVisualDirection.model_validate(base_direction),
        director_style_binding=facts["director_style_binding"],
        image_style={"style_preset_snapshot": {"positive_prompt": "cinematic neon wash", "negative_prompt": ""}},
    )
    assert "warm practical source" not in styled_scene.prompt.lower()
    assert "cinematic neon wash" in styled_scene.prompt.lower()
    assert "warm amber" in styled_scene.prompt.lower()

    with pytest.raises(PromptSourceError) as too_long:
        compose_requirement_prompt(
            family="scene",
            brief=MaterialImageBrief.model_construct(
                appearance="stone wall " * 400, must_keep=[], avoid=[], questions=[],
            ),
            visual_direction=MaterialVisualDirection(),
            director_style_binding=facts["director_style_binding"],
        )
    assert too_long.value.code == "MATERIAL_PROMPT_TOO_LONG"

    # 5. Asset-center custom T2I inherits director style & records director_style_summary.
    job_resp = client.post("/api/v1/asset-center/image-jobs", json={
        "idempotency_key": "director-style-t2i-scene-001",
        "mode": "T2I",
        "category": "scene",
        "prompt": "quiet rain-soaked courtyard at dusk",
        "project_id": project_id,
    })
    assert job_resp.status_code == 202, job_resp.text
    task_id = job_resp.json()["items"][0]["id"]
    with factory() as db:
        task_payload = dict(db.get(LibraryRenderTask, task_id).payload or {})
    expected_user = compose_user_image_prompt(
        user_prompt="quiet rain-soaked courtyard at dusk",
        family="scene",
        facts=facts,
    )
    assert task_payload["prompt"] == expected_user.prompt
    assert task_payload["prompt_evidence"]["prompt_sha256"] == expected_user.sha256
    assert task_payload["project_visual_facts"]["director_style_summary"]["profile_id"] == "wong-kar-wai"
    assert "warm practical source" in task_payload["prompt"].lower()
    assert "warm amber" in task_payload["prompt"].lower()


def test_character_sheet_and_scene_sheet_edit_steps_have_zero_director_style_injection():
    lora_stub = [{"trigger_word": "<mva>", "trigger_position": "prefix", "negative_trigger_word": ""}]
    forbidden_terms = ("warm practical source", "warm amber", "layered foreground", "director style")

    for spec in CHAR_STEP_SPECS:
        positive, _negative = build_step_prompts(
            spec.key,
            note="dark wool trousers and leather shoes",
            style_loras=lora_stub if spec.uses_lora else (),
        )
        assert "#E8EAED" in positive
        assert "even soft studio lighting" in positive.lower()
        for term in forbidden_terms:
            assert term not in positive.lower()

    for spec in SCENE_EDIT_SPECS:
        positive, _negative = build_scene_step_prompts(
            spec.key,
            note="weathered brick alley with wet cobblestones",
            style_loras=lora_stub,
        )
        assert positive.startswith("<mva>")
        assert "lighting direction, and color temperature from the reference image" in positive
        for term in forbidden_terms:
            assert term not in positive.lower()


def test_scene_director_translation_ignores_director_binding_and_uses_neutral_english_style():
    entry = DirectorStyleCatalog().get("wong-kar-wai")
    binding = make_binding(entry, "strong", entry.profile.style_bible)
    snapshot = entry.profile.style_bible.model_dump(mode="json")

    prompt_style, _facts = resolve_cached_translations(
        {},
        style_snapshot=snapshot,
        director_style_binding=binding,
        locked_story_facts=[],
    )
    assert prompt_style is not None
    assert not any("\u3400" <= ch <= "\u9fff" for val in prompt_style.values() if isinstance(val, str) for ch in val)
    assert prompt_style["photography_language"] == DEFAULT_STYLE_BIBLE_EN["photography_language"]
    assert prompt_style["color_palette"] == DEFAULT_STYLE_BIBLE_EN["color_palette"]
    assert "layered foreground" not in prompt_style["photography_language"].lower()
    assert "warm amber" not in prompt_style["color_palette"].lower()


def test_landed_shot_omits_director_camera_and_ambience_and_h3_213_replays_v212_byte_identically(studio):
    from tests.test_film_crew import CAMERA, CONTINUITY, DIRECTOR, ENGLISH_STYLE, SCRIPT, call, prepare

    client, _factory, _root, _settings = studio
    project_id, _legacy_style, _provider = prepare(client, freeze=False)
    entry, _frozen = _freeze_director_style(client, project_id, "wong-kar-wai", strength="strong")

    script = call(client, project_id, "scriptwriter", {**SCRIPT, "prompt_style": ENGLISH_STYLE})
    master = next(
        row for row in client.get(f"/api/v1/projects/{project_id}/assets").json()
        if row["entity_id"] == "Lin"
    )
    director = call(
        client, project_id, "director",
        {"shots": [{**DIRECTOR["shots"][0], "asset_ids": [master["id"]]}]},
        inputs=[script["id"]],
    )
    camera = call(client, project_id, "cinematographer", CAMERA, inputs=[director["id"]])
    continuity = call(
        client, project_id, "continuity_supervisor", CONTINUITY, inputs=[director["id"], camera["id"]]
    )
    applied = client.post(
        f"/api/v1/projects/{project_id}/film-artifacts/{camera['id']}/apply-camera",
        json={"continuity_artifact_id": continuity["id"]},
    )
    assert applied.status_code == 200, applied.text
    shot_id = applied.json()["shot_ids"][0]
    shot = next(
        item for item in client.get(f"/api/v1/projects/{project_id}/shots").json() if item["id"] == shot_id
    )
    assert "director_style" not in shot["spec"]["camera"]
    assert "city ambience" not in str(shot["spec"]["sound"].get("ambience") or "").lower()
    assert shot["spec"]["director_style_resolution_sha256"] is None
    assert shot["spec"]["director_style_technique_ids"] == []

    # Compiler 2.13.0+ version constants & stripping of legacy camera["director_style"].
    assert COMPILER_VERSION == "shine-h3-compiler/2.20.0"
    assert LEGACY_GROUNDING_V212_COMPILER_VERSION == "shine-h3-compiler/2.12.0"
    assert LEGACY_GROUNDING_V212_COMPILER_VERSION in LEGACY_2120_VERSIONS
    assert LEGACY_GROUNDING_V212_COMPILER_VERSION in KNOWN_COMPILER_VERSIONS
    assert COMPILER_VERSION in KNOWN_COMPILER_VERSIONS

    resolution = entry.profile.techniques
    assert resolution
    from shine.director_styles.resolver import DirectorStyleResolver

    resolved = DirectorStyleResolver().resolve(entry, strength="strong")
    legacy_camera_style = camera_style_text(resolved)
    assert legacy_camera_style and sound_style_text(resolved)

    style = StyleBible.model_validate(ENGLISH_STYLE)
    legacy_shot = ShotSpec(
        story_beat="Lin pauses beside the doorway.",
        duration_target_s=6.0,
        style_version_id="style-fixture",
        camera={"shot_size": "Medium close-up", "director_style": legacy_camera_style},
    )
    manifest = [ReferenceManifestItem(
        label="<Picture 1>",
        asset_id="still-1",
        sha256="a" * 64,
        storage_key="assets/still-1.png",
        content_type="image/png",
        use_as=ReferenceUse.PICTURE,
        frame_role=FrameRole.KEYFRAME,
    )]
    compiler = H3PromptCompiler()
    compiled_212 = compiler.compile(
        spec=legacy_shot,
        style=style,
        manifest=manifest,
        project_language="English",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_GROUNDING_V212_COMPILER_VERSION,
    )
    compiled_213 = compiler.compile(
        spec=legacy_shot,
        style=style,
        manifest=manifest,
        project_language="English",
        mode_hint=GenerationMode.REF2VA,
    )
    assert "Director style:" in compiled_212.sections["detailed_description"]
    assert "Director style:" not in compiled_213.sections["detailed_description"]
    assert "Medium close-up" in compiled_213.sections["detailed_description"]
    assert "[Shot 1]" in compiled_213.sections["detailed_description"]
    assert compiled_212.prompt_sha256 != compiled_213.prompt_sha256

    # Clean shot without camera["director_style"] compiles identically across 2.12.0 and 2.13.0.
    clean_shot = legacy_shot.model_copy(update={"camera": {"shot_size": "Medium close-up"}})
    clean_212 = compiler.compile(
        spec=clean_shot, style=style, manifest=manifest, project_language="English",
        mode_hint=GenerationMode.REF2VA, compiler_version=LEGACY_GROUNDING_V212_COMPILER_VERSION,
    )
    clean_213 = compiler.compile(
        spec=clean_shot, style=style, manifest=manifest, project_language="English",
        mode_hint=GenerationMode.REF2VA, compiler_version=LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    )
    assert clean_212.prompt == clean_213.prompt
    assert clean_212.prompt_sha256 == clean_213.prompt_sha256

    # Provenance replay verifies both 2.12.0 (with Director style:) and 2.13.0 (without) cleanly.
    for stored, ver in ((compiled_212, LEGACY_GROUNDING_V212_COMPILER_VERSION), (compiled_213, COMPILER_VERSION)):
        frozen_req = SimpleNamespace(
            compiler_version=ver,
            shot_spec=legacy_shot,
            style_snapshot=style,
            reference_manifest=manifest,
            generation_mode=stored.mode,
            project_language="English",
            compiled_prompt=stored.prompt,
            prompt_sha256=stored.prompt_sha256,
            compiled_prompt_sections=stored.sections,
            manual_prompt=False,
            rulepack_id=PACK_ID,
            rulepack_hash=digest(builtin_manifest()),
            rule_version=stored.rule_version,
            prompt_skill_hash=SKILL_SHA256,
            style_version_id=legacy_shot.style_version_id,
            style_hash=digest(style.model_dump(mode="json")),
            expected_duration_s=legacy_shot.duration_target_s,
        )
        replayed, variant = recompile_for_provenance(frozen_req)
        assert variant is None
        assert replayed.prompt == stored.prompt
        assert replayed.prompt_sha256 == stored.prompt_sha256

    # All <= 2.9.0 golden hashes remain 100% byte-identical.
    for name, case in replay_cases().items():
        for version in REPLAY_VERSIONS:
            replayed = _compile(case, version)
            assert replayed.prompt_sha256 == REPLAY_BASELINE[name][version], (name, version)


def test_image_style_projection_strips_human_face_and_skin_terms_for_scene_and_prop():
    import re

    human_re = re.compile(
        r"\b(?:face|faces|facial|skin|portrait|portraits|person|people|human|character|characters|figure|figures)\b",
        re.IGNORECASE,
    )
    entries = DirectorStyleCatalog().list_latest()
    assert entries
    for entry in entries:
        binding = make_binding(entry, "balanced", entry.profile.style_bible)
        for family in ("scene", "prop"):
            proj = image_style_projection(binding, family=family)
            assert proj is not None
            assert proj["applied_targets"], (entry.profile.id, family)
            for field in ("lighting", "color", "texture"):
                text = proj[field]
                assert not human_re.search(text), (entry.profile.id, family, field, text)
