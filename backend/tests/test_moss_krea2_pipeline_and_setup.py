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


def test_moss_krea2_reconcile_reuses_qwen_vae_with_zero_cache_copy_and_bound_verdict(api, tmp_path, monkeypatch):
    """Reconciling ComfyUI with Qwen/qwen_image_vae adopts cleanly with zero 30GiB cache copies and returns BOUND."""
    import hashlib

    from shine.comfyops import existing_installation, host_env, setup_reconcile

    _client, factory, settings = api
    base_cat = deployment.load_deployment_catalog(deployment.MOSS_KREA2_CATALOG)
    sample_bytes = b"tiny-test-weight"
    sample_sha = hashlib.sha256(sample_bytes).hexdigest()
    tiny_catalog = {
        **base_cat,
        "components": [
            {
                **comp,
                "files": [
                    {**f, "size": len(sample_bytes), "sha256": sample_sha}
                    for f in (comp.get("files") or [])
                ],
            }
            for comp in base_cat["components"]
            if comp.get("component_id") in deployment.MOSS_KREA2_COMPONENTS
        ],
    }

    comfy_root = tmp_path / "ComfyUI"
    (comfy_root / "main.py").parent.mkdir(parents=True, exist_ok=True)
    (comfy_root / "main.py").write_text("# stub\n", encoding="utf-8")
    (comfy_root / "comfy").mkdir(exist_ok=True)
    (comfy_root / "pyproject.toml").write_text('[project]\nname = "ComfyUI"\nversion = "0.42.1"\n', encoding="utf-8")
    py_exe = tmp_path / "python_embeded" / "python.exe"
    py_exe.parent.mkdir(parents=True, exist_ok=True)
    py_exe.write_bytes(b"MZ")

    models = comfy_root / "models"
    for comp in tiny_catalog["components"]:
        family = comp["destination_family"]
        for f in comp["files"]:
            rel = Path("Qwen") / f["relative_path"] if comp["role"] == "krea_vae" else Path(f["relative_path"])
            target = models / family / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(sample_bytes)

    monkeypatch.setattr(
        setup_reconcile,
        "_capability_catalog",
        lambda cap: tiny_catalog if cap == "moss_krea2" else base_cat,
    )
    monkeypatch.setattr(setup_summary, "_catalog_for", lambda cap: tiny_catalog if cap == "moss_krea2" else None)
    monkeypatch.setattr(host_env, "probe_port", lambda port: {"port": port, "identity": host_env.PORT_FREE})
    monkeypatch.setattr(
        "shine.comfyops.adoption.probe_comfy_service",
        lambda port: {"is_comfyui": False, "version": None},
    )
    monkeypatch.setattr(
        deployment,
        "load_default_catalog",
        lambda: {"components": [], "catalog_id": "test", "catalog_version": "1"},
    )
    monkeypatch.setattr(existing_installation, "load_default_catalog", lambda: {"components": []}, raising=False)

    with factory() as db:
        rec = setup_reconcile.reconcile_installation(
            db, settings, path=str(comfy_root), project_id=None,
            capability="moss_krea2", adopt=True, port=8188, actor="test",
        )
        assert rec["status"] == "RECONCILED"
        assert rec["complete"] is True
        assert rec["copied_bytes"] == 0
        assert rec["cached_from_scan"] == []
        assert (rec.get("adoption") or {}).get("instance_id")

        cache_dir = Path(settings.comfyops_dir) / "isolated-packages" / ".cache"
        cached_blobs = [p for p in cache_dir.iterdir() if p.name != ".receipts"] if cache_dir.exists() else []
        assert cached_blobs == []

        rep = setup_summary.capability_report(
            db, settings, "moss_krea2",
            installation={"root": str(comfy_root), "instance_id": rec["adoption"]["instance_id"], "port": 8188},
            project_id=None,
        )
        # Before MOSS_VERIFY/MOSS_SAMPLES, state must never claim READY.
        assert rep["state"] != "READY"
        assert rep["facts"]["FILES_VERIFIED"] is True


def test_m4_prompt_compiler_unique_seeds_group_framing_and_engine_persistence(tmp_path):
    """M4 persists image engine, compiles group/male English prompts via LLM, and derives unique seeds."""
    from fastapi.testclient import TestClient

    from shine.config import Settings
    from shine.db import Base, make_engine, make_session_factory
    from shine.main import create_app
    from tests.manual4.test_p3_materials import LOCAL_ACTION_HEADERS, _minimal_png

    db_path = tmp_path / "shine.db"
    database_url = f"sqlite:///{db_path.as_posix()}"
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path, database_url=database_url, node_pack_gate="diagnose")
    app = create_app(settings=settings, database_url=database_url, asset_root=tmp_path)
    app.state.engine.dispose()
    app.state.engine = engine
    app.state.session_factory = factory

    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "尧山大战测试", "max_shot_seconds": 10.0},
        ).json()["id"]

        wuzhu_anchor = (
            "a 42-year-old male Jurchen prince-general, broad face and braided hair, "
            "gold-trimmed black heavy armor"
        )
        doc_text = (
            "## 全局设定\n"
            "**画风锚点：**\n"
            "> Photorealistic live-action historical war epic, Northern Song dynasty China in 1131 AD.\n\n"
            "**人物锚点：**\n"
            f"- 完颜兀术 Wanyan Wuzhu: `{wuzhu_anchor}`\n\n"
            "## 第1镜（8s）\n"
            "完颜兀术指挥金军铁浮屠列阵。\n"
            "人物：完颜兀术、金军铁浮屠\n"
            "场景：尧山北原\n"
            "## 第2镜（8s）\n"
            "岳飞率领背嵬军骑兵突击。\n"
            "人物：背嵬军骑兵\n"
        )
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": doc_text, "filename": "yaoshan.md", "import_mode": "storyboard"},
        )
        assert imp.status_code == 201
        conf = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": False},
        )
        assert conf.status_code == 200

        pref_resp = client.put(
            f"/api/v1/manual4/projects/{pid}/image-engine",
            headers=LOCAL_ACTION_HEADERS,
            json={"image_engine": "moss_krea2", "engine_params": {"refiner_denoise": 0.48}},
        )
        assert pref_resp.status_code == 200
        assert pref_resp.json()["image_engine"] == "moss_krea2"

        state = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        assert state["image_engine"] == "moss_krea2"
        assert state["engine_params"]["refiner_denoise"] == 0.48
        by_name = {r["entity_name"]: r for r in state["requirements"]}

        llm_calls: list[dict] = []
        provider_calls: list[dict] = []

        def fake_llm(_system: str, user_msg: str) -> dict:
            import json as _json
            body = _json.loads(user_msg)
            llm_calls.append(body)
            if "骑兵" in body["entity_name"] or "骑兵" in body.get("user_custom_prompt", ""):
                return {
                    "appearance_en": (
                        "a formation of mounted male Song dynasty Beiwei elite heavy cavalrymen "
                        "charging on armored warhorses"
                    ),
                    "subject_kind": "group",
                    "avoid_en": ["modern objects", "female warrior"],
                }
            return {
                "appearance_en": wuzhu_anchor,
                "subject_kind": "single",
                "avoid_en": ["modern objects"],
            }

        def fake_provider(**kwargs):
            provider_calls.append(kwargs)
            return {"bytes": _minimal_png(64, 64), "is_mock": False, "provider": "stub-moss"}

        app.state.m4_llm_responder = fake_llm
        app.state.m4_image_provider = fake_provider

        cavalry_id = by_name["背嵬军骑兵"]["id"]
        wuzhu_id = by_name["完颜兀术"]["id"]

        g1 = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{cavalry_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate", "prompt": "宋朝背嵬军骑兵", "use_llm_prompt": True},
        )
        assert g1.status_code == 200
        asset1 = g1.json()["asset"]
        assert asset1["source_kind"] == "moss_krea2_t2i"
        assert asset1["provenance"]["image_engine"] == "moss_krea2"
        assert asset1["provenance"]["prompt_compiler"] == "llm"
        assert asset1["provenance"]["subject_mode"] == "group"
        assert "A cohesive group study showing multiple figures" in provider_calls[0]["prompt"]
        assert "One person framed from the waist up" not in provider_calls[0]["prompt"]

        # Regenerating without explicit seed must advance seed automatically
        g2 = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{cavalry_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate", "prompt": "宋朝背嵬军骑兵", "use_llm_prompt": True},
        )
        assert g2.status_code == 200
        assert provider_calls[1]["seed"] != provider_calls[0]["seed"]

        # Distinct entity gets distinct seed, solo portrait framing, and source anchor fallback when LLM is off
        g3 = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{wuzhu_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate", "use_llm_prompt": False},
        )
        assert g3.status_code == 200
        assert g3.json()["asset"]["provenance"]["prompt_compiler"] == "source_anchor"
        assert provider_calls[2]["seed"] != provider_calls[0]["seed"]
        assert "One person framed from the waist up" in provider_calls[2]["prompt"]
        assert "male Jurchen prince-general" in provider_calls[2]["prompt"]
