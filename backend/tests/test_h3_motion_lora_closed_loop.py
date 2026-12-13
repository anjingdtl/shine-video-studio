"""Offline contracts for optional setup, both pipelines and immutable motion choices."""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from shine.comfy.graph_compiler import INT8_VARIANT_ID, W6A8_VARIANT_ID, MotionLoraSpec, compile_ref2va_workflow
from shine.comfyops import deployment, loras, resource_discovery, setup_summary
from shine.comfyops.setup_preparation import _steps_for
from shine.foundation.h3 import H3ExecutionError
from shine.manual4.comfy.h3_adapter import compile_m4_h3_workflow
from shine.manual4.storage.models import M4ExecutionSnapshot, M4Job, M4ManualPromptRevision, M4ProductionRun
from shine.manual4.worker import _execute_single_job
from shine.models import Job, Project, Shot
from shine.schemas import CreateJob, RenderRequest
from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy, project_strategy_for_shot_mode
from tests.conftest import create_job, create_project, create_referenced_shot, freeze_style, make_studio
from tests.manual4.test_p4_production import (
    LOCAL_ACTION_HEADERS,
    _prepare_two_shots_materials_ready,
    _setup_m4_client,
)
from tests.test_h3_antipitfall_p2_motion_lora_and_offset import _write_safetensors

pytestmark = pytest.mark.integration


def test_optional_motion_setup_is_files_only_and_never_enters_h3_core(api):
    client, factory, settings = api
    catalog = deployment.load_deployment_catalog(deployment.H3_MOTION_LORA_CATALOG)
    ids = {row["component_id"] for row in catalog["components"]}
    assert ids == set(deployment.H3_MOTION_LORA_COMPONENTS)
    assert len(ids) == 6
    assert ids.isdisjoint(row["component_id"] for row in deployment.load_default_catalog()["components"])
    assert _steps_for(["h3_motion_loras"], verify_runtime=True) == ["RECONCILE", "DOWNLOAD"]
    assert deployment.optional_only_plan({"packages": [{"id": cid} for cid in ids]})
    assert deployment.image_lora_only_plan({"packages": [{"id": cid} for cid in ids]})
    assert "h3_motion_loras" in setup_summary.OPTIONAL_CAPABILITIES
    with factory() as db:
        report = setup_summary.capability_report(db, settings, "h3_motion_loras", installation=None, project_id=None)
        assert report["optional"] and report["missing_bytes"] == catalog["total_bytes"]
        assert setup_summary._next_action(
            {"choice_required": False}, {"h3_motion_loras": report}, project_id=None,
        ) is None
        assert "h3_motion_loras" in resource_discovery.report(db)["capabilities"]
    response = client.post("/api/v1/setup/prepare/execute", headers=LOCAL_ACTION_HEADERS,
                           json={"capabilities": ["h3_motion_loras"], "verify_runtime": True})
    assert response.status_code == 200, response.text
    assert response.json()["steps"] == ["RECONCILE", "DOWNLOAD"]


def test_motion_api_discovers_imports_without_a_parallel_registry(api, tmp_path):
    client, factory, settings = api
    path = _write_safetensors(tmp_path / "Crash_Zoom_MinimaxH3_v1.safetensors")
    response = client.post("/api/v1/loras/import", headers=LOCAL_ACTION_HEADERS, json={"local_path": str(path)})
    assert response.status_code == 201, response.text
    for base in ("h3", "minimax_h3"):
        response = client.get(f"/api/v1/loras?base_model={base}")
        assert response.status_code == 200, response.text
        presets = {row["id"]: row for row in response.json()["motion_presets"]}
        assert len(presets) == 6 and presets["crash_zoom"]["status"] == "READY"
        assert presets["crash_zoom"]["loras"][0]["download_managed"] is True
        assert presets["motion_repair"]["explicit_only"]
        assert presets["motion_repair"]["loras"][0]["lora_id"] == "h3-motion-repair-v2"
        assert presets["motion_repair"]["status"] == "NATIVE_FALLBACK"
        assert presets["dutch_angle"]["status"] == "NATIVE_FALLBACK"
    with factory() as db:
        specs = loras.resolve_h3_motion_loras(None, explicit_preset="crash_zoom", db=db, settings=settings)
        assert len(specs) == 1 and specs[0].intent == "crash_zoom"
    paths = json.loads(loras.style_lora_extra_paths_file(settings).read_text(encoding="utf-8"))
    roots = paths["shine_style_loras"]["loras"]
    assert all(cid in roots for cid in deployment.H3_MOTION_LORA_COMPONENTS)


@pytest.mark.parametrize("mode,variant", [("I2VA", INT8_VARIANT_ID), ("FL2VA", INT8_VARIANT_ID),
                                          ("Ref2VA", W6A8_VARIANT_ID)])
def test_explicit_selection_falls_back_for_final_mode_and_variant(tmp_path, mode, variant):
    _, factory, settings = make_studio(tmp_path)
    _write_safetensors(settings.comfyops_dir / "models/loras/Crash_Zoom_MinimaxH3_v1.safetensors")
    with factory() as db:
        result = loras.project_h3_motion_loras(None, explicit_preset="crash_zoom", generation_mode=mode,
                                             variant_id=variant, db=db, settings=settings)
    assert result["motion_loras"] == [] and "原生 H3" in result["fallback_reason"]
    strategy = GenerationStrategy(model_variant_id=variant, accelerator_id="native20")
    projected = project_strategy_for_shot_mode(strategy, mode, has_motion_lora_intent=True)
    assert any(item["feature"] == "motion_loras" for item in projected.excluded_features)


def test_repair_opt_in_reuses_bytes_is_ref_only_and_never_double_mounts(api):
    from shine.comfy.graph_compiler import StyleLoraSpec

    _, factory, settings = api
    path = _write_safetensors(settings.comfyops_dir / "isolated-packages/h3-motion-repair-v2/"
                             "Motion_Repair_V2.safetensors")
    _write_safetensors(settings.comfyops_dir / "models/loras/Crash_Zoom_MinimaxH3_v1.safetensors",
                       payload_seed=b"xy")
    with factory() as db:
        def resolve(intent=None, **kwargs):
            return loras.resolve_h3_motion_loras(intent, db=db, settings=settings, **kwargs)

        for intent in ("walk", "dance", "motion_repair", "singing", {"move": "turn"}, None):
            assert not loras.has_specialized_motion_lora_intent(intent)
            assert not resolve(intent)
        assert resolve({"motion_intent": "motion_repair", "move": "crash_zoom"})[0].intent == "crash_zoom"
        assert not resolve("crash_zoom", explicit_preset="none")
        specs = resolve("crash_zoom", explicit_preset="motion_repair")
        assert len(specs) == 1 and specs[0].sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert specs[0].strength_model == 0.5 and specs[0].intent == "motion_repair"
        assert not resolve(explicit_preset="motion_repair", variant_id=W6A8_VARIANT_ID)
        for mode in ("I2VA", "L2VA", "FL2VA"):
            assert not resolve(explicit_preset="motion_repair", generation_mode=mode)
        style = StyleLoraSpec("imported", "other-name.safetensors", specs[0].sha256, 0.3)
        projected = loras.project_h3_motion_loras(
            None, explicit_preset="motion_repair", db=db, settings=settings, style_loras=(style,),
        )
        assert not projected["motion_loras"] and "重复" in projected["fallback_reason"]
        base = compile_ref2va_workflow(image_count=1)
        repaired = compile_ref2va_workflow(image_count=1, motion_loras=specs)
        assert repaired.recipe_sha256 != base.recipe_sha256
        assert repaired.graph_sha256 != base.graph_sha256
        assert set(repaired.graph).difference(base.graph) == {"121"}
        assert repaired.graph["121"]["class_type"] == "LoraLoaderModelOnly"
        once = compile_ref2va_workflow(image_count=1, style_loras=(style,))
        both = compile_ref2va_workflow(image_count=1, style_loras=(style,), motion_loras=specs)
        assert both.graph_sha256 == once.graph_sha256 and both.recipe_sha256 == once.recipe_sha256
        assert not both.motion_loras
        assert not resolve(explicit_preset="motion_repair", object_info={})
        path.unlink()
        assert not resolve(explicit_preset="motion_repair")


def test_auto_none_explicit_and_shared_graph_and_trigger_contract(api):
    _, factory, settings = api
    path = _write_safetensors(settings.comfyops_dir / "isolated-packages/h3-motion-orbit-360/"
                             "minimax_h3_flf2v_lora_v1.safetensors",
                             metadata={"ss_tag_frequency": json.dumps({"full frozen camera caption": 1})})
    with factory() as db:
        auto = loras.resolve_h3_motion_loras({"move": "orbit_360"}, db=db, settings=settings)
        explicit = loras.resolve_h3_motion_loras({"move": "static"}, explicit_preset="orbit_360",
                                                db=db, settings=settings)
        assert auto == explicit and len(auto) == 1
        assert loras.resolve_h3_motion_loras("orbit_360", explicit_preset="none", db=db, settings=settings) == ()
        info = {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[path.name]]}}}}
        loras.verify_frozen_motion_loras(db, settings, auto, object_info=info)
        assert loras.resolve_h3_motion_loras("orbit_360", db=db, settings=settings, object_info={}) == ()
    seven = compile_ref2va_workflow(image_count=1, motion_loras=auto)
    four = compile_m4_h3_workflow(image_count=1, motion_loras=auto, accelerator_id=seven.accelerator_id)
    assert seven.graph_sha256 == four.graph_sha256 and seven.recipe_sha256 == four.recipe_sha256
    prompt = "detailed_description:\nA person.\n\noverall_soundscape:\nFootsteps.\n\nnon_diegetic_music:\nN/A"
    changed = loras.apply_motion_lora_triggers(prompt, auto)
    assert changed.endswith(prompt.split("\n\noverall_soundscape:")[1])
    assert "full frozen camera caption\n\noverall_soundscape:" in changed
    assert loras.apply_motion_lora_triggers(changed, auto) == changed
    assert loras.apply_motion_lora_triggers("manual visual text", auto).endswith("full frozen camera caption")


def test_seven_stage_override_freezes_choice_and_preserves_package_resolution(api, monkeypatch):
    client, factory, settings = api
    project = create_project(client)
    style = freeze_style(client, project)
    shot = create_referenced_shot(client, project, style["id"], duration=5)
    _write_safetensors(settings.comfyops_dir / "models/loras/Crash_Zoom_MinimaxH3_v1.safetensors")
    endpoint = f"/api/v1/projects/{project}/director/storyboard/shots/{shot['id']}/generation-mode"
    changed = client.put(endpoint, headers=LOCAL_ACTION_HEADERS, json={"motion_lora_preset": "crash_zoom"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["motion_lora_preset"] == "crash_zoom"
    job = create_job(client, project, shot["id"], provider="comfyui")
    with factory() as db:
        request = RenderRequest.model_validate(db.get(Job, job["id"]).request)
        assert [spec.intent for spec in request.motion_loras] == ["crash_zoom"]
        from shine.director.package import _build_shot_generation_snapshot
        from shine.services import make_render_request

        shot_row, project_row = db.get(Shot, shot["id"]), db.get(Project, project)
        route = _build_shot_generation_snapshot(
            db, shot_row, ep_shot_ids=[shot_row.id], base_strategy=DEFAULT_STRATEGY,
            binding_generation_mode="Ref2VA", fl2va_ready=False, settings=settings,
        )
        assert route["motion_lora_resolution"]["resolved_preset"] == "crash_zoom"

        def forbid_reroute(*args, **kwargs):
            raise AssertionError("A frozen package must not resolve motion LoRAs again")

        with monkeypatch.context() as frozen_patch:
            frozen_patch.setattr(loras, "resolve_h3_motion_loras", forbid_reroute)
            frozen_request, _, _ = make_render_request(
                db, project_row, shot_row, CreateJob(shot_id=shot_row.id, provider="comfyui"),
                settings=settings, frozen_generation=route,
            )
        assert frozen_request.motion_loras == request.motion_loras
    assert client.put(endpoint, headers=LOCAL_ACTION_HEADERS,
                      json={"motion_lora_preset": "unknown"}).status_code == 422
    changed = client.put(endpoint, headers=LOCAL_ACTION_HEADERS, json={"motion_lora_preset": "none"})
    assert changed.json()["motion_lora_resolution"]["motion_loras"] == []


def test_read_projections_reuse_validated_bytes_and_revalidate_changed_file(api, monkeypatch):
    _, factory, settings = api
    path = _write_safetensors(settings.comfyops_dir / "models/loras/Crash_Zoom_MinimaxH3_v1.safetensors")
    validate = loras._validate_safetensors_and_hash
    calls = []

    def track(file):
        calls.append(file)
        return validate(file)

    monkeypatch.setattr(loras, "_validate_safetensors_and_hash", track)
    with factory() as db:
        first = loras.resolve_h3_motion_loras(None, explicit_preset="crash_zoom", db=db, settings=settings)
        second = loras.resolve_h3_motion_loras(None, explicit_preset="crash_zoom", db=db, settings=settings)
        assert first == second and calls == [path]
        _write_safetensors(path, payload_seed=b"\x66\x77")
        changed = loras.resolve_h3_motion_loras(None, explicit_preset="crash_zoom", db=db, settings=settings)
        assert changed[0].sha256 != first[0].sha256 and calls == [path, path]


def test_manual4_freezes_caption_hash_and_worker_uses_frozen_motion(tmp_path, monkeypatch):
    app, data = _setup_m4_client(tmp_path)
    settings = app.state.settings
    caption = "Full orbital camera caption"
    path = _write_safetensors(settings.comfyops_dir / "models/loras/minimax_h3_flf2v_lora_v1.safetensors",
                             metadata={"ss_tag_frequency": json.dumps({caption: 3})})
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        for index, shot in enumerate(shots):
            endpoint = f"/api/v1/manual4/projects/{pid}/shots/{shot['id']}"
            changed = client.put(endpoint + "/render-options", headers=LOCAL_ACTION_HEADERS,
                                 json={"motion_lora_preset": "orbit_360" if index == 0 else "none"})
            assert changed.status_code == 200, changed.text
            assert changed.json()["state"]["episodes"][0]["shots"][index]["motion_lora_preset"] == (
                "orbit_360" if index == 0 else "none")
            frozen = client.post(endpoint + "/prompt/freeze", headers=LOCAL_ACTION_HEADERS, json={
                "prompt_text": "subject_definitions:\n<Subject 1>: woman\n\ndetailed_description:\nA woman walks."
                               "\n\noverall_soundscape:\nFootsteps.\n\nnon_diegetic_music:\nN/A",
            })
            assert frozen.status_code == 200, frozen.text
        created = client.post(f"/api/v1/manual4/projects/{pid}/production/runs", headers=LOCAL_ACTION_HEADERS,
                              json={"scope_kind": "project", "provider": "mock", "resolution_scale": .5})
        assert created.status_code == 201, created.text
        run_id = created.json()["run"]["id"]
        mf, pf = app.state.m4_session_factory, app.state.session_factory
        with mf() as db:
            run = db.get(M4ProductionRun, run_id)
            snap = db.get(M4ExecutionSnapshot, run.execution_snapshot_id)
            first, second = snap.items_json
            assert first["motion_loras"] and second["motion_loras"] == []
            assert first["prompt_text"].count(caption) == 1
            assert first["prompt_sha256"] == hashlib.sha256(first["prompt_text"].encode()).hexdigest()
            job = db.scalar(select(M4Job).where(M4Job.run_id == run_id))
            assert caption not in db.get(M4ManualPromptRevision, job.prompt_revision_id).prompt_text
            specs = tuple(MotionLoraSpec(**item) for item in first["motion_loras"])
        # Exercise the real worker pre-submit branch without launching a renderer.
        from shine.manual4 import worker

        run_info, items, job_ids = worker._load_run_context(mf, run_id)
        checked = []

        def verify(db, cfg, frozen_specs, *, object_info):
            checked.append(frozen_specs)
            loras.verify_frozen_motion_loras(db, cfg, frozen_specs, object_info=object_info)
            raise H3ExecutionError("OFFLINE_STOP_BEFORE_SUBMIT", "离线测试停止于真实提交之前。")

        monkeypatch.setattr(worker, "verify_frozen_motion_loras", verify)
        info = {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[path.name]]}}}}
        assert _execute_single_job(mf, data / "manual4", run_info, job_ids[0], first,
                                   worker_id="motion-test", object_info=info,
                                   platform_factory=pf, settings=settings) == "FAILED"
        assert checked == [specs]
        # The caption check already succeeded; a file replacement is refused by the shared verifier.
        _write_safetensors(path, payload_seed=b"\x22\x33")
        with pf() as db, pytest.raises(loras.StyleLoraError, match="文件内容已变化"):
            loras.verify_frozen_motion_loras(db, settings, specs, object_info=info)
        with mf() as db:
            assert db.get(M4Job, job_ids[0]).failure_code == "OFFLINE_STOP_BEFORE_SUBMIT"
