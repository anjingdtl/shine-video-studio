from __future__ import annotations

import hashlib
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from shine import api_asset_center
from shine.asset_center import character_sheet, execution, scene_sheet
from shine.asset_center.contracts import build_qwen_edit_graph
from shine.asset_center.models import LibraryAsset, LibraryMedia, LibraryRenderTask, LibraryTaskAttempt, LibraryVersion
from shine.comfyops import image_renderer
from shine.comfyops.image_edit_validation import _solid_png
from shine.comfyops.models import ComfyInstance, ResourceLease
from shine.materialprep import execution as image_execution
from shine.materialprep import qwen_workflow, runtime
from shine.materialprep.engines import moss_krea2, qwen21
from tests.test_asset_center import _rights_upload

pytestmark = pytest.mark.integration

ROOT = "/api/v1/asset-center"


class FakeComfy:
    def __init__(self, factory, base_url, graphs):
        self.factory = factory
        self.base_url = base_url
        self.events = []
        self.submissions = []
        self.images = {}
        self.responses = {}
        self.leases = set()
        self.infos = {}
        self.fail_release = False
        for graph in graphs:
            for node in graph.values():
                inputs = self.infos.setdefault(node["class_type"], {"input": {"required": {}}})["input"]["required"]
                for key, value in node["inputs"].items():
                    if key in {"type", "unet_name", "clip_name", "vae_name", "lora_name"}:
                        choices = inputs.setdefault(key, [[]])[0]
                        if value not in choices:
                            choices.append(value)
                    elif key.startswith("images."):
                        inputs["images"] = ["COMFY_AUTOGROW_V3"]
                    else:
                        inputs[key] = ["TEST_INPUT"]

    def object_info(self):
        return self.infos

    def queue_prompt(self, graph, *, extra_data):
        task_id = extra_data["shine_task"]
        with self.factory() as db:
            task = db.get(LibraryRenderTask, task_id)
            attempt = db.get(LibraryTaskAttempt, extra_data["shine_attempt"])
            assert task.external_prompt_id is None
            assert attempt.submit_stage == "SUBMIT_INTENT"
            assert db.get(ResourceLease, task.lease_owner).status == "ACTIVE"
            self.leases.add(task.lease_owner)
        self.submissions.append(graph)
        prompt_id = str(uuid4())
        output = next(node_id for node_id, node in graph.items() if node["class_type"] == "SaveImage")
        dimensions = graph[{"561": "556", "661": "659", "461": "7010"}[output]]["inputs"]
        self.events.append(f"submit:{output}")
        self.images[prompt_id] = _solid_png(dimensions["width"], dimensions["height"], (232, 234, 237))
        self.responses[prompt_id] = {"outputs": {output: {"images": [{"filename": prompt_id, "type": "output"}]}}}
        return {"prompt_id": prompt_id}

    def history(self, prompt_id):
        return {prompt_id: self.responses[prompt_id]}

    def view(self, filename, **_kwargs):
        self.events.append("harvest")
        return self.images[filename]

    def free_models(self):
        self.events.append("free")
        if self.fail_release:
            raise RuntimeError("MODEL_RELEASE_UNCONFIRMED")

    def upload_image(self, name, content, **_kwargs):
        assert name.startswith(hashlib.sha256(content).hexdigest())
        self.events.append("upload")
        return {"name": name, "subfolder": ""}


@pytest.fixture
def engine(monkeypatch, api, tmp_path):
    client, factory, settings = api
    model_root = tmp_path / "managed" / "models"
    catalog = deepcopy(moss_krea2.manifest())
    names = {}
    for component in catalog["components"]:
        role, folder = component["role"], component["destination_family"]
        entry = component["files"][0]
        content = role.encode()
        path = model_root / folder / entry["relative_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        entry.update(size=len(content), sha256=hashlib.sha256(content).hexdigest())
        component["status"] = "READY"
        names[role] = entry["relative_path"]
    monkeypatch.setattr(moss_krea2, "manifest", lambda: catalog)
    config = runtime.ImageRuntimeConfig(
        instance_id="fixture-image", model_root=str(model_root), base_url=settings.comfyui_base_url,
    )
    runtime.save_config(settings, config)
    with factory.begin() as db:
        db.add(ComfyInstance(id=config.instance_id, status="READY", sha256="0" * 64, payload={"managed": True}))
    monkeypatch.setattr(image_renderer, "image_recipe_state", lambda _settings: {"state": "READY"})
    qwen_fingerprint = runtime.current_fingerprint(config)
    lora_ready = {"ready": False}
    monkeypatch.setattr(runtime, "readiness", lambda *_args, **_kwargs: {
        "layer": runtime.LAYER_GRAPH_VERIFIED, "fingerprint": qwen_fingerprint, "families": {},
        "renderer": {"state": "RUNNING"}, "scene_sheet_lora": {"lora_ready": lora_ready["ready"]},
    })
    monkeypatch.setattr(api_asset_center, "project_character_sheet_lora", lambda *_args, **_kwargs: {
        "lora_ready": lora_ready["ready"], "display_name": "test angles", "lora_status": "test",
        "setup_hint": "test", "lora_id": "test", "lora_sha256": "test",
    })
    monkeypatch.setattr(api_asset_center, "_validated_library_task", lambda _db, mode, *a, **k: (
        object() if mode == "I2I" and lora_ready["ready"] else None
    ))
    lora = SimpleNamespace(canonical_dict=lambda: {}, lora_name="test.safetensors", strength_model=1.0)
    edit = build_qwen_edit_graph(prompt="probe", uploaded_names=["probe.png"], width=1024, height=1024, seed=0,
                                 style_loras=(lora,))
    fake = FakeComfy(factory, config.base_url, [edit, *(
        graph for _, graph in moss_krea2.contract_graphs("T2I", names, moss_krea2.DEFAULT_PARAMS)
    )])
    for module in (api_asset_center, execution, image_execution):
        monkeypatch.setattr(module, "ComfyUIClient", lambda *_args, **_kwargs: fake)
    monkeypatch.setattr(image_execution, "_ensure_renderer", lambda *_args: {
        "renderer_owned": True, "renderer_instance_id": config.instance_id,
    })
    monkeypatch.setattr(image_execution, "_renderer_answers", lambda _url: True)
    for module in (api_asset_center, character_sheet, scene_sheet):
        if hasattr(module, "freeze_character_sheet_lora"):
            monkeypatch.setattr(module, "freeze_character_sheet_lora", lambda *_args: {"style_loras": [{}]})
        if hasattr(module, "freeze_scene_sheet_lora"):
            monkeypatch.setattr(module, "freeze_scene_sheet_lora", lambda *_args: {"style_loras": [{}]})
    monkeypatch.setattr(execution, "resolve_live_image_loras", lambda *_a, **_k: (lora,))
    return SimpleNamespace(client=client, factory=factory, settings=settings, fake=fake, names=names,
                           catalog=catalog, root=model_root, config=config, lora_ready=lora_ready)


def _enqueue(client, *, mode="T2I", category="character", validation_only=False, **options):
    return client.post(f"{ROOT}/image-jobs", json={
        "idempotency_key": uuid4().hex, "image_engine": moss_krea2.SPEC.engine_id, "mode": mode,
        "category": category, "validation_only": validation_only, "output": {"width": 256, "height": 256},
        "prompt": "a single subject, masterpiece", **options,
    })


def _cap(client, name):
    response = client.get(f"{ROOT}/capabilities")
    assert response.status_code == 200, response.text
    return response.json()["image_capabilities"][name]


def _run(engine, response, expected="CANDIDATE_READY"):
    assert response.status_code == 202, response.text
    task = response.json()["items"][0]
    assert task["status"] == "QUEUED", task
    assert execution.run_one_pending_job(engine.factory, engine.settings, "test-worker", task_ids={task["id"]}) == 1
    result = engine.client.get(f"{ROOT}/image-jobs/{task['id']}").json()
    assert result["status"] == expected, (result["error_code"], result["attempts"])
    return result


def test_qwen_strategy_delegates_graph_and_readiness_without_engine_pollution(engine):
    assert qwen21.BASE_GRAPH_SHA256 == qwen_workflow.BASE_GRAPH_SHA256
    assert qwen21.base_graph() == qwen_workflow.base_graph()
    assert qwen21.runtime_fingerprint is qwen_workflow.runtime_fingerprint
    report = engine.client.get(f"{ROOT}/capabilities").json()
    qwen = report["image_engines"]["engines"][qwen21.SPEC.engine_id]
    assert qwen["runtime"]["fingerprint"] == runtime.current_fingerprint(engine.config)
    assert len(qwen["supported_modes"]) == 6
    assert report["image_engines"]["engines"][moss_krea2.SPEC.engine_id]["runtime"]["fingerprint"] != (
        qwen["runtime"]["fingerprint"]
    )


@pytest.mark.parametrize(("options", "code"), [
    ({"mode": "MULTIREF"}, "ENGINE_MODE_UNSUPPORTED"),
    ({"mode": "WARDROBE"}, "ENGINE_MODE_UNSUPPORTED"),
    ({"mode": "RGBA"}, "ENGINE_MODE_UNSUPPORTED"),
    ({"mode": "INPAINT"}, "ENGINE_MODE_UNSUPPORTED"),
    ({"mode": "I2I", "character_sheet": True}, "ENGINE_MODE_UNSUPPORTED"),
    ({"mode": "I2I"}, "MOSS_KREA2_I2I_SINGLE_SOURCE_REQUIRED"),
    ({"engine_params": {"refiner_denoise": 0.61}}, "ENGINE_PARAM_OUT_OF_RANGE"),
    ({"engine_params": {"refiner_denoise": True}}, "ENGINE_PARAM_OUT_OF_RANGE"),
    ({"engine_params": {"moss_variant": "unknown"}}, "ENGINE_PARAM_INVALID"),
    ({"engine_params": {"steps": 42}}, "ENGINE_PARAM_UNSUPPORTED"),
])
def test_invalid_engine_request_is_rejected_before_queue(api, options, code):
    client, factory, _ = api
    response = _enqueue(client, **options)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code
    with factory() as db:
        assert db.scalar(select(LibraryRenderTask)) is None


def test_t2i_runs_two_stages_on_one_lease_and_only_final_image_can_be_reviewed(engine):
    client, fake = engine.client, engine.fake
    row = _run(engine, _enqueue(client, validation_only=True, engine_params={"refiner_denoise": 0.48}))
    assert fake.events == ["submit:561", "harvest", "free", "upload", "submit:661", "harvest", "free"]
    assert len(fake.leases) == 1
    first, last = fake.submissions
    assert first["556"]["class_type"] == "EmptyFlux2LatentImage"
    assert "#E8EAED" in first["553"]["inputs"]["text"]
    assert "masterpiece" not in first["553"]["inputs"]["text"]
    assert last["658"]["inputs"]["steps"] == 8 and last["658"]["inputs"]["cfg"] == 1.0
    assert last["658"]["inputs"]["denoise"] == 0.48
    with engine.factory() as db:
        attempts = db.scalars(select(LibraryTaskAttempt).order_by(LibraryTaskAttempt.attempt_no)).all()
        assert [item.payload["stage"] for item in attempts] == ["moss_stage1", "krea2_refine"]
        version = db.get(LibraryVersion, row["result_version_id"])
        assert version.status == "READY_FOR_REVIEW"
        assert db.get(LibraryAsset, version.library_asset_id).current_version_id is None
        intermediate = db.get(LibraryMedia, version.provenance["stage1_moss_media_id"])
        assert intermediate.purpose == "intermediate_stage1"
        assert intermediate.sha256 == attempts[0].output_sha256
        media_id = intermediate.id
        assert len(db.scalars(select(LibraryVersion)).all()) == 1
    assert _cap(client, "MOSS_KREA2_T2I")["verified_families"] == ["character"]
    assert _cap(client, "MOSS_KREA2_T2I")["state"] != "READY"
    response = client.post(f"{ROOT}/assets", json={
        "title": "Cannot promote intermediate", "kind": "image", "category": "character", "media_id": media_id,
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INTERMEDIATE_MEDIA_NOT_PROMOTABLE"


def test_i2i_runs_only_krea_refine_and_requires_a_real_validation_receipt(engine):
    client, fake = engine.client, engine.fake
    source = _rights_upload(client, _solid_png(256, 256, (10, 100, 220))).json()
    refs = [{"media_id": source["id"], "order": 0, "role": "canvas"}]
    assert _enqueue(client, mode="I2I", references=refs).json()["items"][0]["status"] == "BLOCKED_CAPABILITY"
    _run(engine, _enqueue(client, mode="I2I", references=refs, validation_only=True))
    assert fake.events == ["upload", "submit:661", "harvest", "free"]
    assert fake.submissions[0]["658"]["inputs"]["denoise"] == 0.35
    assert _cap(client, "MOSS_KREA2_I2I_REFINE")["state"] == "READY"
    assert _cap(client, "MOSS_KREA2_T2I")["state"] != "READY"
    with engine.factory() as db:
        assert db.scalar(select(LibraryMedia).where(LibraryMedia.purpose == "intermediate_stage1")) is None


@pytest.mark.parametrize(("family", "pipeline_flag", "edits"), [
    ("character", "character_sheet_mode", len(character_sheet.STEP_SPECS)),
    ("scene", "scene_sheet_mode", len(scene_sheet.EDIT_STEP_SPECS)),
])
def test_hybrid_uses_both_gates_and_keeps_existing_qwen_view_order(engine, family, pipeline_flag, edits):
    client, fake = engine.client, engine.fake
    engine.lora_ready["ready"] = True
    blocked = _enqueue(client, category=family, **{pipeline_flag: True}).json()["items"][0]
    assert blocked["status"] == "BLOCKED_CAPABILITY"
    for category in ("character", "scene", "prop"):
        _run(engine, _enqueue(client, category=category, validation_only=True))
    assert _cap(client, "MOSS_KREA2_T2I")["state"] == "READY"
    engine.lora_ready["ready"] = False
    blocked = _enqueue(client, category=family, **{pipeline_flag: True}).json()["items"][0]
    assert blocked["status"] == "BLOCKED_CAPABILITY"
    engine.lora_ready["ready"] = True
    fake.events.clear()
    fake.leases.clear()
    row = _run(engine, _enqueue(client, category=family, **{pipeline_flag: True}))
    submissions = [item for item in fake.events if item.startswith("submit:")]
    assert submissions == ["submit:561", "submit:661", *["submit:461"] * edits]
    assert fake.events[:8] == ["submit:561", "harvest", "free", "upload", "submit:661", "harvest", "free", "upload"]
    assert len(fake.leases) == 1
    assert len(row["attempts"]) == 2 + edits
    if family == "scene":
        assert fake.submissions[-edits - 2]["556"]["inputs"]["width"] == 1344


def test_corrupt_weight_and_node_schema_do_not_open_the_gate(engine):
    clip = engine.root / "text_encoders" / engine.names["moss_clip"]
    clip.write_bytes(b"x" * len(b"moss_clip"))
    assert not _cap(engine.client, "MOSS_KREA2_T2I")["can_validate"]
    assert _cap(engine.client, "MOSS_KREA2_I2I_REFINE")["can_validate"]
    clip.write_bytes(b"moss_clip")
    engine.fake.infos["CLIPLoader"]["input"]["required"]["type"] = [["krea2", "qwen_image"]]
    cap = _cap(engine.client, "MOSS_KREA2_T2I")
    assert not cap["can_validate"]
    assert cap["graph_report"]["stages"]["moss_stage1"]["invalid_options"]


def test_unconfirmed_release_cannot_start_stage2_or_release_the_gpu_lease(engine):
    engine.fake.fail_release = True
    _run(engine, _enqueue(engine.client, validation_only=True), expected="FAILED")
    assert engine.fake.events[:3] == ["submit:561", "harvest", "free"]
    assert "upload" not in engine.fake.events
    with engine.factory() as db:
        lease = db.get(ResourceLease, next(iter(engine.fake.leases)))
        assert lease.status == "RECONCILE_REQUIRED"
        assert db.scalar(select(LibraryVersion)) is None
