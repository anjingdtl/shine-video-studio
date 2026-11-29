"""PDD8 / 二次精修 / 极速4步 / RelayVSR 2X 的整备与下载能力（工作包5b）。

锁定四件事：
* RelayVSR X2 权重已用官方真实 SHA-256 钉住，清单可加载并归类到 relayvsr 能力；
* RelayVSR 整备复用已有权重，按需补齐官方核心；
* 二次精修（upscale）与 PDD8 纯图方案进入默认清单并可解析登记；
* 极速4步走 NVFP4 候选清单（候选确认下载路径）。
"""

from __future__ import annotations

import re

from shine.comfyops import capability, deployment, relayvsr
from shine.comfyops.setup_preparation import _steps_for
from shine.comfyops.setup_summary import capability_report


def test_relayvsr_weights_are_pinned_with_real_digests():
    pins = relayvsr.relayvsr_weight_pins()
    assert len(pins) == 2
    for p in pins:
        assert re.fullmatch(r"[a-f0-9]{64}", p["sha256"]), p
        assert p["size"] > 0
        assert p["url"].startswith("https://huggingface.co/Comfy-Org/RelayVSR/resolve/")
        assert p["source_revision"] == relayvsr.RELAYVSR_HF_REVISION
    # readiness no longer refuses on "not pinned"; missing files still block.
    report = relayvsr.relayvsr_readiness()
    codes = {b["code"] for b in report["blockers"]}
    assert "RELAYVSR_WEIGHTS_NOT_PINNED" not in codes


def test_relayvsr_catalog_loads_and_is_classified():
    from shine.comfyops.relay_core import core_components

    catalog = deployment.load_deployment_catalog("relayvsr-x2-windows-x64")
    assert capability.catalog_capability("relayvsr-x2-windows-x64", catalog) == "relayvsr"
    ids = {c["component_id"] for c in catalog["components"]}
    core = core_components(catalog)
    assert core[-1]["origin_revision"] == relayvsr.RELAYVSR_MERGE_COMMIT
    assert ids == {*deployment.RELAYVSR_COMPONENTS, *(row["component_id"] for row in core)}
    # catalog digests match the pinned upstream facts exactly.
    by_id = {c["component_id"]: c for c in catalog["components"]}
    pins = {p["filename"]: p for p in relayvsr.relayvsr_weight_pins()}
    dit = by_id["relayvsr-x2-diffusion"]["files"][0]
    assert dit["sha256"] == pins[relayvsr.RELAYVSR_X2_MODEL]["sha256"]
    assert dit["size"] == pins[relayvsr.RELAYVSR_X2_MODEL]["size"]


def test_relayvsr_capability_report_names_missing_weights():
    # No installation root: the weights are simply not present yet.
    report = capability_report(None, None, "relayvsr", installation=None, project_id=None)
    assert report["catalog_file"] == "relayvsr-x2-windows-x64"
    assert report["optional"] is True
    missing_ids = {row["component_id"] for row in report["missing_files"]}
    assert missing_ids == {"relayvsr-x2-diffusion", "relayvsr-x2-flash-vae"}


def test_strategy_and_setup_read_one_relayvsr_verdict(api, tmp_path, monkeypatch):
    """已下载权重只补核心，卡片与策略应读同一个核验结论。"""
    from hashlib import sha256

    from shine.comfyops import setup_summary
    from shine.comfyops.existing_installation import register_verified_packages
    from shine.comfyops.setup_preparation import plan_prepare_downloads
    from shine.comfyops.setup_summary import relayvsr_machine_readiness
    from shine.strategy import (
        GenerationStrategy,
        UpscaleConfig,
        strategy_blockers,
        strategy_options,
    )

    _client, factory, settings = api
    installation = {"instance_id": "relay-test", "root": str(tmp_path), "port": 8188}
    monkeypatch.setattr(setup_summary, "resolve_installation",
                        lambda *_args, **_kwargs: {"selected": installation})
    monkeypatch.setattr(setup_summary, "_runtime_instance_id", lambda *_args: installation["instance_id"])
    live = {"relayvsr": relayvsr.relayvsr_readiness(object_info={})}
    monkeypatch.setattr(setup_summary, "sealed_optional_capabilities", lambda *_args: live)
    strategy = GenerationStrategy(accelerator_id="native20", upscale=UpscaleConfig(enabled=True))

    with factory() as db:
        machine = relayvsr_machine_readiness(db, settings)
        assert machine["available"] is False
        options = strategy_options(db, settings)
        assert options["upscale"][0]["enabled"] is False
        codes = {b["code"] for b in strategy_blockers(strategy, db, settings)}
        assert "UPSCALE_BACKEND_UNAVAILABLE" in codes

    load_catalog = deployment.load_deployment_catalog
    catalog = load_catalog(deployment.RELAYVSR_CATALOG)
    verified = []
    for component in catalog["components"]:
        if component["kind"] != "model":
            continue
        for pin in component["files"]:
            target = tmp_path / "models" / pin["relative_path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x")
            pin.update(sha256=sha256(b"x").hexdigest(), size=1)
            verified.append({**pin, "component_id": component["component_id"], "source": str(target)})
    monkeypatch.setattr(deployment, "load_deployment_catalog",
                        lambda name: catalog if name == deployment.RELAYVSR_CATALOG else load_catalog(name))
    with factory.begin() as db:
        register_verified_packages(db, verified, catalog, root=str(tmp_path))

    with factory() as db:
        pending = capability_report(db, settings, "relayvsr", installation=installation, project_id=None)
        assert pending["missing_files"] == []
        assert pending["next_step"]["code"] == "RELAYVSR_NODES_MISSING_IN_LIVE"
        plan = plan_prepare_downloads(db, settings, capabilities=["relayvsr"])["plans"][0]
        assert set(plan["components"]) == {c["component_id"] for c in catalog["components"]
                                           if c["kind"] != "model"}

    live["relayvsr"] = {"available": True, "blockers": []}
    with factory() as db:
        machine = relayvsr_machine_readiness(db, settings)
        assert machine["available"] is True
        options = strategy_options(db, settings)
        assert options["upscale"][0]["enabled"] is True
        assert strategy_blockers(strategy, db, settings) == []
        assert plan_prepare_downloads(db, settings, capabilities=["relayvsr"])["download_bytes"] == 0


def test_relayvsr_preparation_uses_existing_worker():
    steps = _steps_for(["relayvsr"], verify_runtime=True)
    assert steps == ["TOOL_REPAIR", "RECONCILE", "DOWNLOAD", "RELAYVSR"]
    # With the deep scan requested it leads, but still no H3 runtime chain.
    assert _steps_for(["relayvsr"], verify_runtime=True, deep_scan=True) == [
        "SCAN", "TOOL_REPAIR", "RECONCILE", "DOWNLOAD", "RELAYVSR"]
    # H3 keeps its full chain.
    h3 = _steps_for(["h3"], verify_runtime=True)
    assert "INSTANCE" in h3 and "VALIDATE" in h3


def test_upscale_profile_is_deferred_until_its_weight_is_pinned():
    from shine.comfyops.variant_binding import profile_files

    catalog = deployment.load_default_catalog()
    # 二次精修需要独立的 latent upscaler 权重，尚未钉住、节点未真机验证，
    # 因此刻意留在 deferred：文件可解析，但不进默认自动登记/下载集合。
    deferred = {e["name"] for e in catalog.get("deferred_workflow_profiles") or []}
    assert "local-h3-ref2va-pdd8-upscale-2img" in deferred
    assert "local-h3-ref2va-pdd8-upscale-2img" not in catalog["workflow_profiles"]
    resolved = {p["name"] for p in profile_files(["local-h3-ref2va-pdd8-upscale-2img"])}
    assert "local-h3-ref2va-pdd8-upscale-2img" in resolved
    upscale = next(p for p in profile_files(["local-h3-ref2va-pdd8-upscale-2img"]))
    assert "int8_convrot" in upscale["checkpoint_id"]
    assert "MinimaxH3LatentUpscaler3DRefineHandoff" in upscale["required_nodes"]


def test_four_step_lives_in_the_nvfp4_candidate_catalog():
    catalog = deployment.load_deployment_catalog("h3-ref2va-nvfp4-lowend-windows-x64")
    assert "local-h3-ref2va-nvfp4-turbo-4step-2img" in catalog["workflow_profiles"]
    ids = {c["component_id"] for c in catalog["components"]}
    assert "minimax-h3-turbo-4step" in ids
    assert capability.catalog_capability("h3-ref2va-nvfp4-lowend-windows-x64", catalog) == "h3"


def test_publish_validated_renderer_relocates_review_paths(api, tmp_path, monkeypatch):
    """Publishing a patched RelayVSR renderer must also relocate old review paths."""
    import hashlib
    import json

    from shine.comfy.graph_compiler import INT8_VARIANT_ID
    from shine.comfy.workflow import graph_hash
    from shine.comfyops import relay_core, setup_reconcile
    from shine.comfyops.installer import durable_json
    from shine.comfyops.managed_recipe import adapter_identity, recipe_path
    from shine.comfyops.mode_capabilities import core_mode_node_types
    from shine.comfyops.models import ComfyInstance
    from shine.comfyops.runtime_configuration import (
        _current_identity,
        activate_runtime,
        load_runtime_recipe,
        publish_validated_renderer,
        record_candidate,
        record_service_evidence,
        runtime_report,
    )
    from shine.models import Project

    _client, factory, settings = api
    comfy = tmp_path / "ComfyUI"
    (comfy / "comfy").mkdir(parents=True)
    (comfy / "main.py").write_text("# base entry\n", encoding="utf-8")
    (comfy / "comfyui_version.py").write_text('__version__ = "0.39.0"\n', encoding="utf-8")
    adapter = comfy / "custom_nodes" / "shine_comfy_handoff"
    adapter.mkdir(parents=True)
    (adapter / "__init__.py").write_text("# adapter\n", encoding="utf-8")
    (adapter / "barrier.py").write_text("# barrier\n", encoding="utf-8")
    (comfy / "custom_nodes" / "shine_h3_sampling_mode.py").write_text("# sampling\n", encoding="utf-8")
    python = tmp_path / "python_embeded" / "python.exe"
    python.parent.mkdir()
    python.write_bytes(b"synthetic python")

    weight_bytes = b"synthetic h3 diffusion"
    weight_file = comfy / "models" / "diffusion_models" / "h3.safetensors"
    weight_file.parent.mkdir(parents=True, exist_ok=True)
    weight_file.write_bytes(weight_bytes)
    catalog = {
        "catalog_id": "test-h3-reloc",
        "catalog_version": "1",
        "components": [{
            "component_id": "minimax-h3-test",
            "kind": "model",
            "status": "READY",
            "revision": "r1",
            "license_id": "TEST",
            "usage": "research",
            "dependencies": [],
            "destination_family": "diffusion_models",
            "files": [{
                "relative_path": "h3.safetensors",
                "sha256": hashlib.sha256(weight_bytes).hexdigest(),
                "size": len(weight_bytes),
                "url": "https://example.invalid/h3.safetensors",
            }],
        }],
    }
    monkeypatch.setattr(deployment, "load_default_catalog", lambda: catalog)
    monkeypatch.setattr(setup_reconcile, "_capability_catalog", lambda _cap: catalog)
    monkeypatch.setattr(deployment, "ENV_PATH", tmp_path / "test.env")
    monkeypatch.setattr("shine.comfyops.host_env.probe_gpu", lambda: {"status": "OK", "uuid": "GPU-test"})
    monkeypatch.setattr("shine.comfyops.adoption.probe_comfy_service",
                        lambda _port: {"is_comfyui": False, "version": None})
    monkeypatch.setattr("shine.comfyops.adoption.adopted_installation_blockers", lambda *_a, **_kw: [])

    # Prepare live review manifests and runtime dir in settings.comfyops_dir.
    manifests_dir = settings.comfyops_dir / "setup" / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    for name in ("asr.json", "vlm.json"):
        (manifests_dir / name).write_text("{}", encoding="utf-8")
    (settings.comfyops_dir / "setup" / "review-runtime").mkdir(parents=True, exist_ok=True)
    (settings.comfyops_dir / "adopted-runtime" / "inst-reloc").mkdir(parents=True, exist_ok=True)
    (settings.comfyops_dir / "logs").mkdir(parents=True, exist_ok=True)

    # Prepare RelayVSR core directory with all required pins.
    core = tmp_path / "relay-core" / "ComfyUI-2f89433"
    core.mkdir(parents=True)
    (core / "main.py").write_text("# relay core\n", encoding="utf-8")
    for pin in relay_core.CORE_PINS:
        pin_path = core / pin
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        pin_path.write_text("# pin\n", encoding="utf-8")
    monkeypatch.setattr(relay_core, "core_root", lambda _settings: core)

    with factory() as db:
        adopted = setup_reconcile.reconcile_installation(
            db, settings, path=str(comfy), capability="h3", adopt=True, port=8188,
        )
        instance_id = adopted["adoption"]["instance_id"]
        instance = db.get(ComfyInstance, instance_id)
        instance_sha = instance.sha256
    with factory.begin() as db:
        project = Project(title="reloc-test")
        db.add(project)
        db.flush()
        project_id = project.id

    bootstrap = deployment.REPO_ROOT / "scripts" / "managed_comfy_bootstrap.py"
    review_script = deployment.REPO_ROOT / "scripts" / "local_review_isolated_server.py"
    old_comfyops = tmp_path / "retired-acceptance" / "comfyops"
    path = recipe_path(settings)
    durable_json(path, {
        "renderer": {
            "instance_id": instance_id,
            "python": str(python),
            "root": str(comfy),
            "base_directory": str(comfy),
            "runtime_data_root": str(old_comfyops / "adopted-runtime" / "inst-reloc"),
            "bootstrap": str(bootstrap),
            "adapter_dir": str(adapter),
            "adapter_sha256": adapter_identity(adapter),
            "gpu_uuid": "GPU-test",
            "min_ram_mb": 8192,
            "min_vram_mb": 12000,
            "port": 8188,
            "log_file": str(old_comfyops / "logs" / f"renderer-{instance_id}.log"),
            "installation": {"id": instance_id, "sha256": instance_sha},
            "argv": ["{python}", str(bootstrap), "--port", "{port}"],
            "pinned_files": [
                "{python}", "{root}\\main.py", "{adapter_dir}\\__init__.py",
                "{adapter_dir}\\barrier.py", "{bootstrap}",
                "{root}\\custom_nodes\\shine_h3_sampling_mode.py",
            ],
        },
        "reviews": {
            "ASR": {
                "service_id": "shine-local-asr",
                "python": str(python),
                "manifest": str(old_comfyops / "setup" / "manifests" / "asr.json"),
                "runtime_packages": str(old_comfyops / "setup" / "review-runtime"),
                "port": 8117,
                "argv": ["{python}", str(review_script), "--manifest", "{manifest}",
                         "--runtime-packages", "{runtime_packages}", "--port", "{port}"],
            },
            "VLM": {
                "service_id": "shine-local-vlm",
                "python": str(python),
                "manifest": str(old_comfyops / "setup" / "manifests" / "vlm.json"),
                "runtime_packages": str(old_comfyops / "setup" / "review-runtime"),
                "port": 8116,
                "argv": ["{python}", str(review_script), "--manifest", "{manifest}",
                         "--runtime-packages", "{runtime_packages}", "--port", "{port}"],
            },
        },
    })

    evidence_base = {
        "validated_at": "2026-11-29T10:00:00+08:00",
        "node_count": 100,
        "node_inventory_sha256": graph_hash({"nodes": 100}),
        "workflow_profiles": {},
        "mode_capabilities": {
            "variant_id": INT8_VARIANT_ID,
            "required_nodes": sorted(core_mode_node_types(INT8_VARIANT_ID)),
        },
        "optional_capabilities": {"relayvsr": {"available": True, "blockers": []}},
        "renderer_port": 8188,
        "services_stopped": True,
        "project_id": project_id,
    }
    with factory() as db:
        record_candidate(db, settings, project_id, path, variant_id=INT8_VARIANT_ID)
        db.flush()
        ident = _current_identity(db, settings)
        record_service_evidence(db, ident, evidence_base)
        db.commit()
    with factory() as db:
        activate_runtime(db, settings, project_id, ident["recipe_sha256"], "local-user")
        db.commit()
        assert runtime_report(db, settings)["services_verified"] is True

    patched_renderer = relay_core.with_core(load_runtime_recipe(settings)[0]["renderer"], core)
    with factory() as db:
        previous_identity = _current_identity(db, settings)
        publish_validated_renderer(
            db, settings, previous_identity=previous_identity, renderer=patched_renderer,
            evidence=evidence_base, claim_guard=lambda _db: None,
        )

    reloaded, _ = load_runtime_recipe(settings)
    assert reloaded["renderer"]["root"] == str(core)
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["reviews"]["ASR"]["manifest"] == str(manifests_dir / "asr.json")
    assert written["reviews"]["VLM"]["manifest"] == str(manifests_dir / "vlm.json")
    with factory() as db:
        report = runtime_report(db, settings)
        assert report["status"] == "ACTIVE"
        assert report["services_verified"] is True
