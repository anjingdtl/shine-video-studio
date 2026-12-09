"""Native multimodal V1: scope automatic choices, preserve explicit/frozen facts."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from shine.api_film import _land_shot
from shine.asset_identity import shot_visible_characters
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    NATIVE_MULTIMODAL_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.models import Asset, Project, Shot
from shine.schemas import (
    CreateJob,
    GenerationMode,
    InternalCut,
    ShotBindingInput,
    ShotSpec,
    TemporalBeat,
)
from shine.services import build_reference_manifest, make_render_request, set_shot_bindings
from tests.conftest import PNG, approve_lock, create_project, freeze_style, upload_asset
from tests.test_director_convergence_m2_constraints_and_compiler import _battle_world, _manifest, _style
from tests.test_h3_compiler_v29_immersion import STYLE, _compile, replay_cases


def _spec(**updates):
    return ShotSpec.model_validate({
        "story_beat": "{{C1}} walks forward, stops and watches the far ridge.",
        "style_version_id": "style-v1", "duration_target_s": 6,
        "characters": ["岳飞"], "character_tokens": {"{{C1}}": "岳飞", "{{C2}}": "金兀术"},
        "camera": {"move": "track", "movement": "The camera tracks smoothly.", "shot_size": "MS"},
        "blocking": {"placements": [
            {"character": "岳飞", "zone": "center_mg", "facing": "facing_right", "posture": "standing"},
        ]},
        "timeline": [{"start_s": 0, "end_s": 6, "action": "{{C1}} walks forward and stops.",
                      "camera": "The camera tracks smoothly.", "subjects": ["岳飞"]}],
        **updates,
    })


def _native(spec, manifest=None, style=None):
    return H3PromptCompiler().compile(
        spec=spec, style=style or _style(), manifest=manifest or _manifest(include_b=False),
        mode_hint=GenerationMode.REF2VA, compiler_version=NATIVE_MULTIMODAL_COMPILER_VERSION,
    )


def test_all_released_compilers_match_pre_edit_full_object_baseline_and_provenance():
    # Captured on main b3f1d103 BEFORE edits. Includes prompt, sections, labels,
    # warnings and all rule/compiler identities, not a self-comparison hash.
    historical = [
        v for v in KNOWN_COMPILER_VERSIONS
        if v not in {NATIVE_MULTIMODAL_COMPILER_VERSION, COMPILER_VERSION}
    ]
    assert len(historical) == 31
    result = {}
    for version in historical:
        result[version] = {}
        for name, case in replay_cases().items():
            compiled = _compile(case, version)
            result[version][name] = compiled.model_dump(mode="json")
            frozen = SimpleNamespace(
                compiler_version=version, shot_spec=case["spec"], style_snapshot=case.get("style", _style()),
                reference_manifest=case["manifest"], generation_mode=case["mode"], project_language="Chinese",
                compiled_prompt=compiled.prompt, compiled_prompt_sections=compiled.sections,
                prompt_sha256=compiled.prompt_sha256, strategy=None,
            )
            frozen.style_snapshot = case.get("style", STYLE)
            replayed, variant = recompile_for_provenance(frozen)
            assert variant is None and replayed.model_dump() == compiled.model_dump(), (version, name)
    digest = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert digest == "a3ce83723a98c66ed4d2543c69a1bc7f68a701601e79ddc366370517e88668df"


def test_visibility_is_structured_tristate_and_does_not_mutate_world_or_spec():
    spec = _spec(characters=["岳飞", "金兀术"], world=_battle_world())
    before = spec.model_dump_json()
    assert shot_visible_characters(spec) == ["岳飞"]
    assert shot_visible_characters(spec.model_dump()) == ["岳飞"]
    assert spec.model_dump_json() == before
    assert shot_visible_characters({"characters": ["旧甲", "旧乙"]}) == ["旧甲", "旧乙"]
    assert shot_visible_characters({"characters": ["旧甲"], "blocking": {"placements": []}}) == []


def test_internal_cut_cast_is_local_and_inherited_old_cuts_remain_readable():
    spec = _spec(
        characters=["岳飞", "金兀术"],
        internal_cuts=[InternalCut(start_s=3, visual_description="{{C2}} watches the valley.", characters=["金兀术"])],
        timeline=[TemporalBeat(start_s=0, end_s=3, action="{{C1}} watches.", subjects=["岳飞"]),
                  TemporalBeat(start_s=3, end_s=6, action="{{C2}} turns.", subjects=["金兀术"])],
    )
    assert shot_visible_characters(spec) == ["岳飞", "金兀术"]
    assert shot_visible_characters(spec, 0) == ["岳飞"]
    assert shot_visible_characters(spec, 3) == ["金兀术"]
    compiled = _native(spec, _manifest())
    opening, ending = compiled.sections["detailed_description"].split("[Shot 2]")
    assert "<Subject 2>" not in opening
    assert "<Subject 2>" in ending
    legacy = spec.model_copy(update={
        "internal_cuts": [InternalCut(start_s=3, visual_description="The camera returns.")],
    })
    assert shot_visible_characters(legacy, 3) == ["岳飞", "金兀术"]


def test_native_camera_is_stated_once_and_global_style_does_not_override_it():
    style = _style().model_copy(update={
        "photography_language": "Fixed tripod in every shot.", "film_type": "live_action",
    })
    compiled = _native(_spec(), style=style)
    detailed = compiled.sections["detailed_description"]
    assert detailed.count("The camera tracks smoothly") == 1
    assert "Fixed tripod" not in compiled.prompt
    assert "walks forward and stops" in detailed
    assert compiled.sections["non_diegetic_music"] == "N/A"
    assert "live-action" not in compiled.sections["summary"].lower()
    assert compiled.prompt_sha256 == hashlib.sha256(compiled.prompt.encode()).hexdigest()


def test_empty_reference_picture_has_no_generic_performer_or_impact_foley():
    spec = _spec(characters=[], blocking={"placements": []}, timeline=[], story_beat="Mist drifts over the valley.")
    compiled = _native(spec, _manifest(include_a=False, include_b=False))
    assert "Performers act" not in compiled.prompt
    assert "impact acoustics" not in compiled.sections["overall_soundscape"]
    assert "no dialogue" in compiled.sections["overall_soundscape"]
    assert "unpopulated" in compiled.sections["detailed_description"]


def test_closeup_keeps_world_scale_distance_band_and_terrain_without_opposing_portraits():
    spec = _spec(world=_battle_world(gap_note="across the stone ford"),
                 camera={"shot_size": "CU", "move": "static", "movement": "The camera holds still."})
    compiled = _native(spec)
    detailed = compiled.sections["detailed_description"]
    assert "two kilometres" in detailed and "stone ford" in detailed
    assert "very far" in detailed and "off-screen" in detailed
    assert "<Subject 2>" not in compiled.prompt


@pytest.mark.parametrize("explicit_empty", [False, True])
def test_automatic_landing_scopes_references_but_preserves_later_explicit_binding(api, explicit_empty):
    client, factory, _settings = api
    pid = create_project(client)
    freeze_style(client, pid)
    hero = upload_asset(client, pid, PNG + b"hero", role="character", entity_id="岳飞")
    other = upload_asset(client, pid, PNG + b"other", role="character", entity_id="金兀术")
    scene = upload_asset(client, pid, PNG + b"scene", role="scene", entity_id="battlefield")
    for asset in (hero, other, scene):
        approve_lock(client, asset["id"])
    spec = _spec(characters=["岳飞", "金兀术"], world=_battle_world())
    with factory() as db:
        project = db.get(Project, pid)
        shot_id = _land_shot(
            db, pid, project, director_binding=None, shot_name="scope", shot_key="scope",
            visual="Wind crosses the battlefield." if explicit_empty else spec.story_beat,
            duration_s=6, asset_ids=[hero["id"], other["id"], scene["id"]], location=None,
            cast=spec.characters, dialogue=[], camera_fields=spec.camera, sound_fields={}, internal_cuts=[],
            locked_story_facts=[], prompt_story_facts=[], prompt_style=None, scene_tags=[],
            blocked_style_constraints=[], continuity=None, material_notices=[], style_warnings=[],
            extra_spec_fields={"blocking": {"placements": []} if explicit_empty else spec.blocking.model_dump(),
                               "world": spec.world.model_dump(), "character_tokens": spec.character_tokens},
        )
        db.flush()
        shot = db.get(Shot, shot_id)
        assert shot.spec["characters"] == ([] if explicit_empty else ["岳飞"])
        assert len(shot.spec["world"]["actors"]) == 2
        expected = {scene["id"]} | (set() if explicit_empty else {hero["id"]})
        assert {link.asset_id for link in shot.bindings} == expected
        current = [ShotBindingInput(asset_id=link.asset_id, use_as=link.use_as, role=link.role)
                   for link in shot.bindings]
        current.append(ShotBindingInput(asset_id=other["id"], use_as="subject", role="金兀术"))
        rows = set_shot_bindings(db, project, shot, current)
        assets = {asset_id: db.get(Asset, asset_id)
                  for asset_id in {row.asset_id for row in rows}}
        manifest = build_reference_manifest(current, assets, shot_spec=shot.spec)
        assert other["id"] in {item.asset_id for item in manifest}


def test_explicit_prop_binding_is_retained_even_when_automatic_prop_selection_would_omit_it(api):
    client, factory, _ = api
    pid = create_project(client)
    style = freeze_style(client, pid)
    prop = upload_asset(client, pid, PNG + b"key", role="prop", entity_id="iron key")
    scene = upload_asset(client, pid, PNG + b"courtyard", role="scene", entity_id="courtyard")
    for asset in (prop, scene):
        approve_lock(client, asset["id"])
    body = {
        "name": "显式道具参考", "spec": {
            "story_beat": "Wind stirs the empty courtyard.", "style_version_id": style["id"],
            "duration_target_s": 4, "characters": [], "camera": {"focus_subject": "courtyard"},
            "blocking": {"placements": []},
            "timeline": [{"start_s": 0, "end_s": 4, "subjects": [], "action": "Wind moves the leaves."}],
            "required_asset_ids": [prop["id"], scene["id"]],
        },
        "bindings": [{"asset_id": asset["id"], "use_as": "picture"} for asset in (prop, scene)],
    }
    created = client.post(f"/api/v1/projects/{pid}/shots", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["revision"] == 1
    # A camera/story edit from an older client omits the optional provenance.
    # It must preserve the user's selected references without another binding.
    revised = client.post(f"/api/v1/shots/{created.json()['id']}/revise", json=body["spec"])
    assert revised.status_code == 200, revised.text
    with factory() as db:
        shot = db.get(Shot, created.json()["id"])
        request, _, _ = make_render_request(db, db.get(Project, pid), shot, CreateJob(shot_id=shot.id))
        assert prop["id"] in {item.asset_id for item in request.reference_manifest}


def test_existing_unfrozen_shot_prunes_redundant_offscreen_character_while_protecting_explicit_and_continuity(api):
    from shine.director.journey import _shot_material_problems
    from shine.models import ShotAssetBinding
    from shine.schemas import FrameRole
    from shine.services import create_shot_record, extract_shot_mode_inputs

    client, factory, _ = api
    pid = create_project(client)
    style = freeze_style(client, pid)
    hero = upload_asset(client, pid, PNG + b"hero-legacy", role="character", entity_id="岳飞")
    offscreen = upload_asset(client, pid, PNG + b"other-legacy", role="character", entity_id="金兀术")
    scene = upload_asset(client, pid, PNG + b"scene-legacy", role="scene", entity_id="battlefield")
    for asset in (hero, offscreen, scene):
        approve_lock(client, asset["id"])

    legacy_spec = _spec(
        style_version_id=style["id"],
        characters=["岳飞", "金兀术"],
        world=_battle_world(),
        required_asset_ids=[hero["id"], offscreen["id"], scene["id"]],
    )
    with factory() as db:
        project = db.get(Project, pid)
        # Simulate a pre-existing un-frozen 7-stage shot (actor="director", no explicit_reference_asset_ids)
        # carrying both visible 岳飞 and redundant off-screen 金兀术 bindings.
        legacy_shot = create_shot_record(
            db, project, name="legacy-unfrozen", spec=legacy_spec,
            bindings=[
                ShotBindingInput(asset_id=hero["id"], use_as="subject", role="岳飞", ordinal=0),
                ShotBindingInput(asset_id=offscreen["id"], use_as="subject", role="金兀术", ordinal=1),
                ShotBindingInput(asset_id=scene["id"], use_as="picture", role="battlefield", ordinal=2),
            ],
            actor="director",
        )
        db.flush()
        db.expire(legacy_shot, ["bindings"])

        # 1. Manifest & default 2.23.0 render request prune off-screen 金兀术 without mutating DB shot.spec.
        request, _, _ = make_render_request(db, project, legacy_shot, CreateJob(shot_id=legacy_shot.id))
        assert request.compiler_version == "shine-h3-compiler/2.25.0"
        manifest_ids = {item.asset_id for item in request.reference_manifest}
        assert hero["id"] in manifest_ids and scene["id"] in manifest_ids
        assert offscreen["id"] not in manifest_ids
        assert legacy_shot.spec["characters"] == ["岳飞", "金兀术"]  # No forced DB migration
        assert len(list(legacy_shot.bindings)) == 3  # Original bindings rows untouched

        # Exact provenance replay of the new request succeeds byte-for-byte under 2.23.0.
        replayed, variant = recompile_for_provenance(request)
        assert variant is None and replayed.prompt_sha256 == request.prompt_sha256

        # Journey material check uses the same on-screen visibility truth.
        for link in list(legacy_shot.bindings):
            if link.asset_id == offscreen["id"]:
                db.delete(link)
        db.flush()
        db.expire(legacy_shot, ["bindings"])
        assert not any("金兀术" in prob for prob in _shot_material_problems(db, legacy_shot))

        # 2. Continuity prev_visible_chars also uses structured visibility (not raw spec.characters),
        # so a next shot where 金兀术 enters on screen recognizes 金兀术 as newly entering.
        next_spec = _spec(
            style_version_id=style["id"],
            characters=["金兀术"],
            blocking={"placements": [
                {"character": "金兀术", "zone": "center_mg", "facing": "facing_left", "posture": "standing"},
            ]},
            timeline=[{"start_s": 0, "end_s": 6, "action": "{{C2}} steps forward.", "subjects": ["金兀术"]}],
            continuity={"mode": "last_frame", "previous_shot_id": legacy_shot.id},
        )
        next_shot = create_shot_record(
            db, project, name="next-entering", spec=next_spec,
            bindings=[ShotBindingInput(asset_id=offscreen["id"], use_as="subject", role="金兀术", ordinal=0)],
            actor="director",
        )
        db.flush()
        mode_inputs = extract_shot_mode_inputs(db, next_shot, next_spec, [])
        assert mode_inputs["previous_visible_subjects"] == ["岳飞"]

        # 3. Continuity derivative & explicit frame_role bindings are never pruned.
        cont_asset = db.get(Asset, offscreen["id"])
        hero_asset = db.get(Asset, hero["id"])
        scene_asset = db.get(Asset, scene["id"])
        protected_manifest = build_reference_manifest(
            [
                ShotBindingInput(asset_id=hero["id"], use_as="subject", role="岳飞", ordinal=0),
                ShotBindingInput(asset_id=offscreen["id"], use_as="subject", role="continuity_derivative", ordinal=1),
                ShotBindingInput(asset_id=scene["id"], use_as="picture", frame_role=FrameRole.FIRST, ordinal=2),
            ],
            {hero["id"]: hero_asset, offscreen["id"]: cont_asset, scene["id"]: scene_asset},
            shot_spec=legacy_spec,
        )
        assert {item.asset_id for item in protected_manifest} == {hero["id"], offscreen["id"], scene["id"]}

        # 4. User explicit binding survives off-screen pruning.
        set_shot_bindings(
            db, project, legacy_shot,
            [
                ShotBindingInput(asset_id=hero["id"], use_as="subject", role="岳飞", ordinal=0),
                ShotBindingInput(asset_id=offscreen["id"], use_as="subject", role="金兀术", ordinal=1),
                ShotBindingInput(asset_id=scene["id"], use_as="picture", role="battlefield", ordinal=2),
            ],
            actor="user",
        )
        db.flush()
        db.expire(legacy_shot, ["bindings"])
        explicit_request, _, _ = make_render_request(db, project, legacy_shot, CreateJob(shot_id=legacy_shot.id))
        assert offscreen["id"] in {item.asset_id for item in explicit_request.reference_manifest}
        assert db.get(ShotAssetBinding, legacy_shot.bindings[0].id) is not None


def test_video_reference_purpose_ui_label_does_not_claim_hard_isolation():
    from shine.director.prompt_revisions import _reference_purpose
    from shine.schemas import ReferenceManifestItem

    item = ReferenceManifestItem(
        label="<Video 1>", asset_id="v1", sha256="a" * 64, storage_key="v1.mp4",
        content_type="video/mp4", use_as="video", role="motion_reference", duration_s=3.0,
    )
    label = _reference_purpose(item)
    assert "整帧视频参考" in label
    assert "不硬隔离" in label
    assert "外观与场景仍按本镜素材" not in label
