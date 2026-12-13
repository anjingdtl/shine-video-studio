"""Exercise optional setup past enqueue and into the existing installer."""

import copy
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine.comfyops import deployment, setup_preparation, setup_summary
from shine.comfyops.models import InstallationAttempt, InstallationPlan, ModelPackage

pytestmark = pytest.mark.integration


def test_incomplete_mv_audio_catalogue_is_unknown_and_does_not_break_other_cards(studio, monkeypatch):
    client, _, _, _ = studio
    key = setup_summary.CAPABILITY_MV_AUDIO
    load = setup_summary._catalog_for
    partial = copy.deepcopy(load(key))
    partial["components"] = [row for row in partial["components"] if row["component_id"] != "mv-audio-wheels"]
    monkeypatch.setattr(setup_summary, "_catalog_for", lambda cap: partial if cap == key else load(cap))
    response = client.get("/api/v1/setup/summary")
    assert response.status_code == 200, response.text
    cards = response.json()["capabilities"]
    assert "h3" in cards and cards[key]["optional"]
    assert cards[key]["state"] == "UNKNOWN"
    assert cards[key]["missing_files"] == []
    assert cards[key]["next_step"]["code"] == "CATALOG_UNAVAILABLE"


def test_mv_audio_card_and_reconcile_use_the_same_optional_catalogue(studio):
    from shine.api_setup import PrepareRequest
    from shine.comfyops.capability import catalog_capability
    from shine.comfyops.setup_reconcile import _capability_catalog
    from shine.copilot.params import ParamError, validate_params

    client, _, _, _ = studio
    key = setup_summary.CAPABILITY_MV_AUDIO
    payload = {"capabilities": [key]}
    assert PrepareRequest.model_validate(payload).capabilities == [key]
    response = client.post("/api/v1/setup/prepare-plan", json=payload)
    assert response.status_code == 200, response.text
    plans = {row["capability"]: row for row in response.json()["plans"]}
    assert set(plans) == {"asr", key}
    catalog = _capability_catalog(key)
    assert catalog["catalog_id"] == plans[key]["catalog"]
    assert catalog_capability(deployment.MV_AUDIO_CATALOG, catalog) == key
    with pytest.raises(ParamError):
        validate_params("setup_repair", payload)
    assert set(plans[key]["components"]) == set(deployment.MV_AUDIO_COMPONENTS)
    assert plans["asr"]["components"] == ["qwen3-asr-0.6b"]


@pytest.mark.parametrize("capability,catalog_name,components", [
    ("h3_motion_loras", deployment.H3_MOTION_LORA_CATALOG, deployment.H3_MOTION_LORA_COMPONENTS),
    ("h3_lms", "h3-lms-sharpness-windows-x64", ("h3-lms-sharpness-v1",)),
    ("moss_fast_lora", deployment.MOSS_KREA2_CATALOG, deployment.MOSS_FAST_LORA_COMPONENTS),
])
def test_optional_download_reaches_an_approved_installation_plan(studio, monkeypatch,
                                                               capability, catalog_name, components):
    _, factory, _, settings = studio
    catalog = deployment.load_deployment_catalog(catalog_name)
    # Use the actual pinned catalogue, plan builder and approval executor;
    # only the background network worker is replaced in this offline check.
    selected_components = [row for row in catalog["components"] if row["component_id"] in components]
    assert selected_components
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *a, **kw: {"selected": {}})
    monkeypatch.setattr(setup_summary, "runtime_closure_gap", lambda *a, **kw: {"missing_components": []})
    monkeypatch.setattr(setup_summary, "capability_report", lambda *a, **kw: {
        "label": capability, "catalog": catalog["catalog_id"], "catalog_file": catalog_name,
        "missing_files": [{**item, "component_id": row["component_id"]}
                          for row in selected_components for item in row["files"]],
    })
    queued = []

    def queue(*args, **kwargs):
        queued.append(args[2])
        return "offline-attempt", False

    monkeypatch.setattr("shine.comfyops.local.queue_install_attempt", queue)
    task = {"request": {"capabilities": [capability]}, "downloads": {}}
    result = setup_preparation._step_download(factory, settings, task)
    assert result["status"] == "PENDING", result
    assert len(queued) == 1
    with factory() as db:
        plans = db.scalars(select(InstallationPlan)).all()
        assert len(plans) == 1
        assert plans[0].status == "APPROVED"
        assert set(row["id"] for row in plans[0].payload["packages"]) == set(components)
    assert task["downloads"][capability]["attempt_id"] == "offline-attempt"


@pytest.mark.parametrize("capability", ["h3", "h3_lms", "image", "moss_fast_lora"])
def test_card_run_row_uses_the_same_ready_verdict_without_a_render_ticket(capability):
    facts = {"FILES_FOUND": True, "FILES_VERIFIED": True, "INSTANCE_BOUND": True,
             "WORKFLOW_VALIDATED": True, "RENDER_VERIFIED": False}
    state, _, _ = setup_summary._capability_verdict(
        capability, facts, missing_bytes=0, has_installation=True, missing_files=[],
    )
    projection = setup_summary._two_step_projection(
        capability, facts, missing_bytes=0, missing_files=[], advisories=[],
    )
    assert state == "READY"
    assert projection["run"]["state"] == "READY"
    assert "待真实试镜" not in projection["run"]["label"]


def test_two_view_card_reuses_environment_but_never_borrows_generic_render_evidence():
    image = {"key": "image", "state": "VERIFIED_RENDER", "summary": "已经在本机真实生成并留证。",
             "facts": {"FILES_VERIFIED": True, "INSTANCE_BOUND": True, "RENDER_VERIFIED": True},
             "two_step": {"run": {"state": "READY"}}, "next_step": None}
    sheet = setup_summary._character_sheet_capability(image)
    assert sheet["state"] == "READY"
    assert sheet["facts"]["INSTANCE_BOUND"] is True
    assert sheet["facts"]["RENDER_VERIFIED"] is False
    assert "真实生成" not in sheet["summary"]
    assert image["facts"]["RENDER_VERIFIED"] is True


def test_all_six_motion_weights_have_pinned_managed_sources():
    from shine.comfyops.loras import h3_motion_lora_presets

    catalog = deployment.load_deployment_catalog(deployment.H3_MOTION_LORA_CATALOG)
    components = {row["component_id"]: row for row in catalog["components"]}
    presets = h3_motion_lora_presets()
    weights = {row["lora_id"] for preset in presets["presets"].values() for row in preset["loras"]}
    assert weights == set(components) and len(weights) == 6
    assert catalog["total_bytes"] == sum(f["size"] for row in components.values() for f in row["files"])
    for row in components.values():
        assert len(row["origin_revision"]) == 40
        assert f"/resolve/{row['origin_revision']}/" in row["files"][0]["url"]
        assert len(row["files"][0]["sha256"]) == 64


def test_review_registration_retires_only_the_obsolete_renderer_wheel_dependency(studio):
    _, factory, _, _ = studio
    catalog = deployment.load_default_catalog()
    cid = deployment.REVIEW_COMPONENTS["VLM"]
    component = next(row for row in catalog["components"] if row["component_id"] == cid)
    payload = deployment._catalog_package_spec(component, {}).model_dump()
    previous = {**payload, "dependencies": {deployment.WHEEL_COMPONENT_ID: "old-renderer-wheels"}}
    historical = {"packages": [{"id": cid, "spec": copy.deepcopy(previous)}]}
    with factory.begin() as db:
        db.add(ModelPackage(id=cid, payload=previous, sha256="a" * 64, status="UNVERIFIED_ORIGIN"))
        plan = InstallationPlan(payload=historical, sha256="b" * 64, status="COMPLETED")
        db.add(plan)
        db.flush()
        rows = deployment.register_catalog_packages(db, catalog, [cid])
        assert set(rows) == {cid}
        assert rows[cid].payload["dependencies"] == {}
        assert plan.payload == historical
        changed = copy.deepcopy(catalog)
        next(row for row in changed["components"] if row["component_id"] == cid)["files"][0]["sha256"] = "0" * 64
        with pytest.raises(HTTPException, match="CATALOG_COMPONENT_CHANGED"):
            deployment.register_catalog_packages(db, changed, [cid])
    assert not deployment._declaration_only_change(
        {**previous, "dependencies": {"unrelated": "revision"}}, payload,
    )


def test_review_installation_also_prepares_the_existing_shared_overlay(studio, monkeypatch):
    from shine.comfy.workflow import graph_hash
    from shine.comfyops import installation_worker, review_runtime

    _, factory, _, settings = studio
    cid = deployment.REVIEW_COMPONENTS["ASR"]
    component = next(row for row in deployment.load_default_catalog()["components"] if row["component_id"] == cid)
    content = b"synthetic-review-fixture"
    fixture_file = {**component["files"][0], "relative_path": "fixture.bin",
                    "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
    spec = deployment._catalog_package_spec({**component, "files": [fixture_file]}, {}).model_dump()
    with factory.begin() as db:
        plan = InstallationPlan(payload={"packages": [{"id": cid, "spec": spec}], "download_bytes": 0},
                                sha256=graph_hash(spec), status="APPROVED")
        db.add(plan)
        db.flush()
        attempt = InstallationAttempt(plan_id=plan.id, stage="INSTALLING", status="INSTALLING", payload={},
                                      sha256=plan.sha256, lease_owner="setup-test")
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    calls = []
    downloader = object()
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *a, **kw: {"selected": {}})
    monkeypatch.setattr(review_runtime, "ensure_review_runtime_wheels", lambda *a, **kw: calls.append(("wheels", kw)))
    monkeypatch.setattr(review_runtime, "prepare_review_runtime", lambda *a, **kw: calls.append(("overlay", kw)))
    def install(spec):
        directory = settings.comfyops_dir / "isolated-packages" / spec.name
        directory.mkdir(parents=True)
        (directory / "fixture.bin").write_bytes(content)
        return {"status": "AVAILABLE"}

    installer = SimpleNamespace(install=install, downloader=downloader)
    result = installation_worker._run_local_attempt(factory, "setup-test", attempt_id, plan,
                                                    settings=settings, installer=installer)
    assert result == "FILES_VERIFIED_PENDING_RUNTIME"
    assert [item[0] for item in calls] == ["wheels", "overlay"]
    assert calls[0][1]["downloader"] is downloader
