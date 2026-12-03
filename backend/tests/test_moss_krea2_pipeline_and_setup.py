from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine import api_asset_center
from shine.asset_center.models import LibraryRenderTask
from shine.comfyops import capability, deployment, setup_preparation, setup_summary
from shine.comfyops.image_edit_validation import _solid_png
from shine.comfyops.models import PLAN_PURPOSE_ASSET_PREPARATION, AssetRequirement, PreProductionPlan
from shine.foundation.materials import enqueue_library_image_generation
from shine.materialprep import execution as mp_execution
from shine.materialprep import service as mp_service
from shine.materialprep.engines import moss_krea2
from shine.materialprep.models import MaterialItem, MaterialRun
from shine.models import Project
from tests.conftest import make_sparse_file

pytestmark = pytest.mark.integration


def test_setup_summary_and_preparation_include_moss_krea2_capability(api, tmp_path):
    """Setup card exposes moss_krea2, reuses Qwen/qwen_image_vae, and queues MOSS_VERIFY/MOSS_SAMPLES."""
    from shine.comfyops import installer

    catalog = deployment.load_deployment_catalog(deployment.MOSS_KREA2_CATALOG)
    assert capability.catalog_capability(deployment.MOSS_KREA2_CATALOG, catalog) == capability.CAPABILITY_MOSS_KREA2
    # Every pinned MOSS+Krea2 file (including XetHub redirect host) must pass installer.PackageFile validation.
    for comp in catalog["components"]:
        for entry in comp["files"]:
            pf = installer.PackageFile.model_validate(entry)
            assert pf.sha256 == entry["sha256"]

    comfy_root = tmp_path / "ComfyUI"
    (comfy_root / "main.py").parent.mkdir(parents=True, exist_ok=True)
    (comfy_root / "main.py").write_text("# stub\n", encoding="utf-8")
    models = comfy_root / "models"
    for comp in catalog["components"]:
        if comp["component_id"] not in deployment.MOSS_KREA2_COMPONENTS:
            continue
        family = comp["destination_family"]
        for f in comp["files"]:
            rel = Path("Qwen") / f["relative_path"] if comp["role"] == "krea_vae" else Path(f["relative_path"])
            make_sparse_file(models / family / rel, f["size"])

    _client, factory, settings = api
    with factory() as db:
        rep = setup_summary.capability_report(
            db, settings, "moss_krea2",
            installation={"root": str(comfy_root), "instance_id": None, "port": 8188},
            project_id=None,
        )
        assert rep["key"] == "moss_krea2"
        assert rep["optional"] is True
        assert rep["catalog"] == "shine-moss-krea2-windows-x64"
        assert rep["required_files"] == 6
        assert rep["facts"]["FILES_FOUND"] is True
        assert rep["missing_files"] == []

        task = setup_preparation.enqueue(
            db, project_id=None, capabilities=["moss_krea2"],
            installation_path=str(comfy_root), port=8188, verify_runtime=True, settings=settings,
        )
        step_ids = [s["id"] for s in task["steps"]]
        assert "RECONCILE" in step_ids
        assert "DOWNLOAD" in step_ids
        assert "IMAGE_BIND" in step_ids
        assert "MOSS_VERIFY" in step_ids
        assert "MOSS_SAMPLES" in step_ids


def test_manual4_enqueue_supports_moss_krea2_gate_and_payload(api, monkeypatch):
    """Four-stage enqueue validates engine_params, enforces MOSS readiness, and passes engine into LibraryRenderTask."""
    _client, factory, settings = api
    monkeypatch.setenv("SHINE_ENABLE_LOCAL_EXECUTION", "1")

    with factory() as db:
        project = Project(title="M4 Moss Test", language="Chinese")
        db.add(project)
        db.commit()
        pid = project.id

    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            enqueue_library_image_generation(
                db, settings, project_id=pid, actor="local-user", family="character",
                title="Hero", prompt="cinematic portrait", width=1024, height=1024, seed=7,
                idempotency_key="m4-moss-bad-param", image_engine="moss_krea2",
                engine_params={"refiner_denoise": 0.99},
            )
        assert exc.value.status_code == 422

        with pytest.raises(HTTPException) as exc_not_ready:
            enqueue_library_image_generation(
                db, settings, project_id=pid, actor="local-user", family="character",
                title="Hero", prompt="cinematic portrait", width=1024, height=1024, seed=7,
                idempotency_key="m4-moss-not-ready", image_engine="moss_krea2",
            )
        assert exc_not_ready.value.status_code == 409
        assert exc_not_ready.value.detail["code"] == "M4_MOSS_KREA2_NOT_READY"

    fake_report = {
        "image_capabilities": {
            "MOSS_KREA2_T2I": {
                "can_generate": True, "can_validate": True,
                "reason": "MOSS + Krea 2 文生图", "runtime_fingerprint": "fp-moss-1",
            },
        },
        "image_engines": {
            "engines": {
                "moss_krea2": {
                    "sheet_capabilities": {},
                },
            },
        },
    }
    monkeypatch.setattr(api_asset_center, "_capabilities", lambda *a, **k: fake_report)

    with factory() as db:
        queued = enqueue_library_image_generation(
            db, settings, project_id=pid, actor="local-user", family="character",
            title="Hero", prompt="cinematic portrait", width=1024, height=1024, seed=7,
            idempotency_key="m4-moss-ok", image_engine="moss_krea2",
            engine_params={"refiner_denoise": 0.42, "moss_variant": "sft", "use_moss_fast_lora": False},
        )
        db.commit()
        assert queued["image_engine"] == "moss_krea2"
        task = db.get(LibraryRenderTask, queued["task_id"])
        assert task is not None
        assert task.payload["image_engine"] == "moss_krea2"
        assert task.payload["engine_params"]["refiner_denoise"] == 0.42


def test_seven_stage_preferences_batch_and_moss_execution(api, monkeypatch):
    """Seven-stage persists engine prefs, gates MOSS batches, and runs MOSS->free->Krea2 in one lease."""
    client, factory, settings = api

    with factory() as db:
        project = Project(title="7Stage Moss Test", language="Chinese")
        db.add(project)
        db.flush()
        pid = project.id
        conf_id = "a" * 64
        conf_hash = "b" * 64
        plan = PreProductionPlan(
            project_id=pid,
            purpose=PLAN_PURPOSE_ASSET_PREPARATION,
            status="CONFIRMED",
            payload={"confirmation": {"confirmation_id": conf_id, "confirmation_hash": conf_hash}},
            sha256="c" * 64,
        )
        db.add(plan)
        db.flush()
        req = AssetRequirement(
            project_id=pid,
            plan_id=plan.id,
            status="CONFIRMED",
            payload={"family": "character", "entity_id": "lin_mo", "strategy": "generate", "brief_note": "hero"},
            sha256="d" * 64,
        )
        db.add(req)
        db.commit()
        rid = req.id

    # Preferences persistence
    resp = client.put(
        f"/api/v1/projects/{pid}/material-preparation/preferences",
        json={"image_engine": "moss_krea2", "engine_params": {"refiner_denoise": 0.45}},
        headers={"x-shine-local-action": "1"},
    )
    assert resp.status_code == 200
    assert resp.json()["image_engine"] == "moss_krea2"
    assert resp.json()["engine_params"]["refiner_denoise"] == 0.45

    # Unready MOSS batch is refused fast
    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            mp_service.create_batch(
                db, pid, confirmation_id=conf_id, confirmation_hash=conf_hash,
                requirement_ids=[rid], idempotency_key="7s-moss-unready", rights_id=None,
                image_engine="moss_krea2", settings=settings,
            )
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "MOSS_KREA2_NOT_READY"

    # Ready MOSS batch persists engine into run & item, then executes two-stage inside one lease
    fake_report = {
        "image_capabilities": {
            "MOSS_KREA2_T2I": {
                "can_generate": True, "can_validate": True,
                "reason": "MOSS + Krea 2 文生图", "runtime_fingerprint": "fp-moss-7s",
            },
        },
        "image_engines": {"engines": {"moss_krea2": {"sheet_capabilities": {}}}},
    }
    monkeypatch.setattr(api_asset_center, "_capabilities", lambda *a, **k: fake_report)

    with factory() as db:
        batch = mp_service.create_batch(
            db, pid, confirmation_id=conf_id, confirmation_hash=conf_hash,
            requirement_ids=[rid], idempotency_key="7s-moss-ready", rights_id=None,
            briefs={rid: {"schema_version": "1", "appearance": "tall young swordsman",
                          "must_keep": ["dark coat"], "avoid": [], "questions": []}},
            image_engine="moss_krea2", engine_params={"refiner_denoise": 0.4}, settings=settings,
        )
        run = db.get(MaterialRun, batch["run_id"])
        item = db.scalar(select(MaterialItem).where(MaterialItem.run_id == run.id))
        assert run.payload["image_engine"] == "moss_krea2"
        assert item.payload["image_engine"] == "moss_krea2"
        assert item.payload["engine_params"]["refiner_denoise"] == 0.4
        item_id = item.id

    # Verify two-stage execution helper sequence: submit MOSS -> free -> upload -> submit Krea2
    names = {
        "moss_sft": "moss_image_sft_int8_convrot.safetensors",
        "moss_clip": "qwen3.5_9b_w4a8_gptq.safetensors",
        "moss_vae": "flux2-vae_small.safetensors",
        "krea_unet": "krea2_turbo_int8_convrot.safetensors",
        "krea_clip": "qwen3vl_4b_fp8_scaled.safetensors",
        "krea_vae": "Qwen/qwen_image_vae.safetensors",
    }
    probe_graphs = [g for _, g in moss_krea2.contract_graphs("T2I", names, moss_krea2.DEFAULT_PARAMS)]
    obj_info: dict = {}
    for g in probe_graphs:
        for node in g.values():
            req_in = obj_info.setdefault(node["class_type"], {"input": {"required": {}}})["input"]["required"]
            for k, v in node["inputs"].items():
                if k in {"type", "unet_name", "clip_name", "vae_name", "lora_name"}:
                    opts = req_in.setdefault(k, [[]])[0]
                    if v not in opts:
                        opts.append(v)
                else:
                    req_in[k] = ["ANY"]

    events: list[str] = []

    class _StubClient:
        base_url = "http://127.0.0.1:8188"

        def queue_prompt(self, graph, *, extra_data):
            out = next(nid for nid, n in graph.items() if n["class_type"] == "SaveImage")
            events.append(f"submit:{out}")
            return {"prompt_id": f"p-{out}-{uuid4().hex[:6]}"}

        def history(self, pid_str):
            out = "561" if "561" in pid_str else "661"
            return {pid_str: {"outputs": {out: {"images": [{"filename": f"{pid_str}.png", "type": "output"}]}}}}

        def view(self, filename, **_kw):
            return _solid_png(512, 512, (232, 234, 237))

        def free_models(self):
            events.append("free")

        def upload_image(self, name, content, **_kw):
            events.append("upload")
            return {"name": name, "subfolder": ""}

    context = mp_execution._load_context(factory, item_id)
    context["renderer"] = {"renderer_owned": True, "renderer_instance_id": "inst-1"}
    prompt = mp_execution.image_prompts.ImagePrompt(
        prompt="tall young swordsman", negative_prompt="", template_version="test", sha256="e" * 64,
    )
    out = mp_execution._render_moss_inside_lease(
        factory, settings, context, context["item_state_version"],
        _StubClient(), "lease-1", {"names": names, "object_info": obj_info}, "fp-moss-7s",
        "character", prompt, context["renderer"], width=512, height=512, seed=1,
    )
    assert out["status"] == "CANDIDATE_READY"
    assert events == ["submit:561", "free", "upload", "submit:661"]
