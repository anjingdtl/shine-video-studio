"""M2 integration tests: 7-stage DirectorPackage per-shot freezing, readiness, runner, series, and worker."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shine.comfy.client import ComfyUIClient
from shine.comfy.graph_compiler import (
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    INT8_VARIANT_ID,
    LMS_SECOND_PASS_RECIPE,
)
from shine.comfyops import setup_summary
from shine.comfyops.production_series import _create_item_job
from shine.director.contracts import digest_of
from shine.director.models import DirectorEpisodePlan, DirectorPackageEpisode, DirectorPackageVersion
from shine.director.package import (
    SHOT_GENERATION_ROUTE_SCHEMA_VERSION,
    build_package,
    confirm_package,
    package_episodes,
    package_public,
    package_readiness,
)
from shine.foundation.h3 import compile_h3_graph
from shine.models import Job, ProductionSeries, ProductionSeriesItem, Project, Shot
from shine.production.models import ProductionRunBatch
from shine.production.runner import _batch_plan, _dispatch_next_batch, create_run
from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy, SecondPassConfig
from shine.worker import run_one
from tests.conftest import (
    PNG,
    asset_decision,
    create_project,
    create_shot,
    freeze_style,
    make_test_video_bytes,
    upload_asset,
)
from tests.test_comfy_recovery import fake_comfy, worker_settings  # noqa: F401
from tests.test_strategy_worker_submission import _compiled_object_info

pytestmark = pytest.mark.integration

LOCAL = {"X-Shine-Local-Action": "1"}


def _stub_fl2va_ready(monkeypatch, ready: bool):
    monkeypatch.setattr(
        setup_summary,
        "fl2va_machine_readiness",
        lambda *a, **kw: {
            "available": ready,
            "status": "READY" if ready else "OPTIONAL_UNCONFIGURED",
            "downloaded_bytes": 0,
            "unet_present": ready,
            "unet_path": None,
            "node_available": ready,
            "accelerators": {
                "fl2v-turbo-8step": {"available": ready, "missing_weights": [] if ready else ["fl2v_8step"]},
                "fl2v-turbo-4step": {"available": ready, "missing_weights": [] if ready else ["fl2v_4step"]},
                "native-50": {"available": ready, "missing_weights": []},
            },
            "missing_nodes": [],
            "missing_weights": [] if ready else ["minimax_h3_fl2va_pruned_int8_convrot.safetensors"],
            "blockers": [] if ready else [{"code": "FL2VA_WEIGHTS_MISSING", "detail": "missing"}],
        },
    )


def _stub_lms_ready(monkeypatch):
    orig = setup_summary.capability_report

    def _patched(db, settings, capability, **kwargs):
        if capability == "h3_lms":
            return {"state": "READY", "summary": "ok", "next_step": None, "advisories": []}
        return orig(db, settings, capability, **kwargs)

    monkeypatch.setattr(setup_summary, "capability_report", _patched)


def _approve_lock(client, asset_id: str) -> None:
    asset_decision(client, asset_id, "approve")
    asset_decision(client, asset_id, "lock")


def _seed_mixed_four_shot_project(client, factory):
    """Build a 4-shot episode covering Ref2VA, I2VA, FL2VA, and Ref2VA continuity."""
    project_id = create_project(client, "M2 混合四镜导演包")
    style = freeze_style(client, project_id)

    hero = upload_asset(
        client, project_id, content=PNG + b"hero", kind="image", role="character", filename="general.png",
    )
    rival = upload_asset(
        client, project_id, content=PNG + b"rival", kind="image", role="character", filename="rival.png",
    )
    battlefield = upload_asset(
        client, project_id, content=PNG + b"battle", kind="image", role="scene", filename="battlefield.png",
    )
    valley = upload_asset(
        client, project_id, content=PNG + b"valley", kind="image", role="scene", filename="empty_valley.png",
    )
    frame_a = upload_asset(
        client, project_id, content=PNG + b"frameA", kind="image", role="scene", filename="bridge_start.png",
    )
    frame_b = upload_asset(
        client, project_id, content=PNG + b"frameB", kind="image", role="scene", filename="bridge_end.png",
    )
    for asset in (hero, rival, battlefield, valley, frame_a, frame_b):
        _approve_lock(client, asset["id"])

    # Shot 1: multi-character battle -> Ref2VA
    s1 = create_shot(
        client, project_id, style["id"],
        title="镜1-战场群像",
        beat="Two armies face off across a wide misty plain with the general leading the vanguard.",
        characters=["General"],
    )
    assert client.put(
        f"/api/v1/shots/{s1['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_id": hero["id"], "use_as": "subject", "role": "General", "ordinal": 0},
            {"asset_id": battlefield["id"], "use_as": "picture", "role": "location", "ordinal": 1},
        ]},
    ).status_code == 200

    # Shot 2: pure empty environment -> auto I2VA
    s2 = create_shot(
        client, project_id, style["id"],
        title="镜2-纯环境空镜",
        beat="Empty ancient mountain valley under drifting dawn mist.",
        characters=[],
    )
    assert client.put(
        f"/api/v1/shots/{s2['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_id": valley["id"], "use_as": "picture", "role": "location", "ordinal": 0},
        ]},
    ).status_code == 200

    # Shot 3: explicit first + last frame -> auto FL2VA
    s3 = create_shot(
        client, project_id, style["id"],
        title="镜3-首尾帧过渡",
        beat="Camera glides smoothly across the stone bridge as storm clouds gather.",
        characters=[],
    )
    assert client.put(
        f"/api/v1/shots/{s3['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_id": frame_a["id"], "use_as": "picture", "role": "location",
             "frame_role": "first_frame", "ordinal": 0},
            {"asset_id": frame_b["id"], "use_as": "picture", "role": "location",
             "frame_role": "last_frame", "ordinal": 1},
        ]},
    ).status_code == 200

    # Shot 4: new entering character + continuity from Shot 3 -> stays Ref2VA
    s4 = create_shot(
        client, project_id, style["id"],
        title="镜4-新入画人物",
        beat="Rival general rides onto the bridge from the mist.",
        characters=["Rival"],
    )
    assert client.put(
        f"/api/v1/shots/{s4['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_id": rival["id"], "use_as": "subject", "role": "Rival", "ordinal": 0},
            {"asset_id": frame_b["id"], "use_as": "picture", "role": "location", "ordinal": 1},
        ]},
    ).status_code == 200

    shot_ids = [s1["id"], s2["id"], s3["id"], s4["id"]]
    with factory.begin() as db:
        plan_payload = {
            "mode": "shots",
            "target_seconds": 30,
            "tolerance_seconds": 15,
            "episodes": [
                {
                    "episode_id": "ep-01",
                    "order": 1,
                    "title": "第1集 混合路由验证",
                    "shot_ids": shot_ids,
                    "planned_seconds": 24.0,
                    "boundary_note": "",
                }
            ],
            "source": {},
        }
        plan = DirectorEpisodePlan(
            project_id=project_id,
            version=1,
            status="CONFIRMED",
            target_seconds=30,
            tolerance_seconds=15,
            payload=plan_payload,
            sha256=digest_of(plan_payload),
        )
        db.add(plan)

    return project_id, shot_ids


def test_m2_mixed_four_shot_package_freezes_and_flows_through_run_series_and_restart(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, True)
    _stub_lms_ready(monkeypatch)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    s1_id, s2_id, s3_id, s4_id = shot_ids

    lms_template = GenerationStrategy(
        accelerator_id="native20",
        second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE, lms_strength=0.8),
    )

    with factory.begin() as db:
        project = db.get(Project, project_id)
        pkg = build_package(
            db,
            project,
            strategy=lms_template.model_dump(mode="json"),
            policy={"batch_shot_limit": 2, "split_continuity": True},
            settings=settings,
        )
        assert pkg.manifest["shot_generation_schema_version"] == SHOT_GENERATION_ROUTE_SCHEMA_VERSION
        readiness = package_readiness(db, pkg)
        assert readiness["ready"] is True, readiness["blockers"]
        assert readiness["legacy_generation_contract"] is False

        eps = package_episodes(db, pkg.id)
        pub = package_public(pkg, episodes=eps)
        shots_by_id = {row["shot_id"]: row for row in pub["episodes"][0]["shots"]}

        # Shot 1 -> Ref2VA + LMS kept
        g1 = shots_by_id[s1_id]["generation"]
        assert g1["mode"] == "Ref2VA"
        assert g1["variant_id"] == INT8_VARIANT_ID
        assert g1["accelerator_id"] == "native20"
        assert g1["effective_strategy"]["second_pass"]["enabled"] is True
        assert g1["excluded_features"] == []

        # Shot 2 -> I2VA + FL2VA + LMS excluded with explicit reason (batch NOT blocked)
        g2 = shots_by_id[s2_id]["generation"]
        assert g2["mode"] == "I2VA"
        assert g2["mode_resolution"]["reason_code"] == "AUTO_EMPTY_SCENE_I2VA"
        assert g2["variant_id"] == FL2VA_VARIANT_ID
        assert g2["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert g2["effective_strategy"]["second_pass"]["enabled"] is False
        assert any(e["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for e in g2["excluded_features"])

        # Shot 3 -> FL2VA + FL2VA + LMS excluded with explicit reason
        g3 = shots_by_id[s3_id]["generation"]
        assert g3["mode"] == "FL2VA"
        assert g3["mode_resolution"]["reason_code"] == "AUTO_EXPLICIT_FIRST_LAST_FL2VA"
        assert g3["variant_id"] == FL2VA_VARIANT_ID
        assert g3["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert any(e["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for e in g3["excluded_features"])

        # Shot 4 -> Ref2VA + LMS kept
        g4 = shots_by_id[s4_id]["generation"]
        assert g4["mode"] == "Ref2VA"
        assert g4["variant_id"] == INT8_VARIANT_ID
        assert g4["effective_strategy"]["second_pass"]["enabled"] is True

        confirm_package(db, pkg, actor="local-user")
        run, created = create_run(db, pkg, idempotency_key="m2-mixed-4shot", actor="local-user")
        assert created is True
        pkg_id = pkg.id
        run_id = run.id
        expected_gens = {s1_id: g1, s2_id: g2, s3_id: g3, s4_id: g4}

    # Now forbid any automatic re-routing during batch dispatch, subsequent shot creation,
    # cross-batch dispatch, and simulated Worker restart!
    def _must_not_reroute(*args, **kwargs):
        raise AssertionError("resolve_shot_generation_mode must NOT be called for frozen package jobs!")

    monkeypatch.setattr("shine.h3.mode_policy.resolve_shot_generation_mode", _must_not_reroute)

    # Dispatch Batch 1 (Shot 1 Ref2VA + Shot 2 I2VA)
    with factory.begin() as db:
        from shine.production.models import ProductionRun

        run_row = db.get(ProductionRun, run_id)
        batch1 = _dispatch_next_batch(db, run_row, settings=settings)
        assert batch1 is not None
        assert batch1.shot_ids == [s1_id, s2_id]
        series1 = db.get(ProductionSeries, batch1.series_id)
        assert series1 is not None
        # ProductionSeries keeps the base template strategy, never polluted by shot 1 or shot 2!
        assert series1.generation_strategy == lms_template.model_dump(mode="json")

        # Shot 1 Job was queued with Shot 1's frozen Ref2VA+LMS contract
        job1 = db.get(Job, series1.current_job_id)
        assert job1.request["generation_mode"] == "Ref2VA"
        assert job1.request["strategy"]["model_variant_id"] == INT8_VARIANT_ID
        assert job1.request["strategy"]["second_pass"]["enabled"] is True
        assert job1.request["strategy"] == expected_gens[s1_id]["effective_strategy"]

        items1 = (
            db.query(ProductionSeriesItem)
            .filter_by(series_id=series1.id)
            .order_by(ProductionSeriesItem.position)
            .all()
        )
        item2_id = items1[1].id
        series1_id = series1.id
        batch1_id = batch1.id

    # Simulate Worker creating Shot 2 (subsequent shot in Batch 1, after Worker restart)
    job2_id = _create_item_job(factory, series1_id, item2_id, settings=settings, offline=False)
    with factory.begin() as db:
        job2 = db.get(Job, job2_id)
        assert job2.request["generation_mode"] == "I2VA"
        assert job2.request["strategy"]["model_variant_id"] == FL2VA_VARIANT_ID
        assert job2.request["strategy"]["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert job2.request["strategy"]["second_pass"]["enabled"] is False
        assert any(e["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for e in job2.request["excluded_features"])
        # Mark Batch 1 & Series 1 completed so Batch 2 (Shot 3 FL2VA + Shot 4 Ref2VA) dispatches
        s1_row = db.get(ProductionSeries, series1_id)
        s1_row.status = "COMPLETED"
        b1_row = db.get(ProductionRunBatch, batch1_id)
        b1_row.status = "PASSED"

    # Dispatch Batch 2 (Shot 3 FL2VA + Shot 4 Ref2VA) — first shot of batch 2 is FL2VA!
    with factory.begin() as db:
        from shine.production.models import ProductionRun

        run_row = db.get(ProductionRun, run_id)
        batch2 = _dispatch_next_batch(db, run_row, settings=settings)
        assert batch2 is not None
        assert batch2.shot_ids == [s3_id, s4_id]
        series2 = db.get(ProductionSeries, batch2.series_id)
        # Even though Shot 3 (first shot of Batch 2) is FL2VA, series2.generation_strategy
        # MUST remain the base template strategy so Shot 4 is NOT polluted!
        assert series2.generation_strategy == lms_template.model_dump(mode="json")

        job3 = db.get(Job, series2.current_job_id)
        assert job3.request["generation_mode"] == "FL2VA"
        assert job3.request["strategy"]["model_variant_id"] == FL2VA_VARIANT_ID
        assert job3.request["strategy"]["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert len(job3.request["reference_manifest"]) == 2

        items2 = (
            db.query(ProductionSeriesItem)
            .filter_by(series_id=series2.id)
            .order_by(ProductionSeriesItem.position)
            .all()
        )
        item4_id = items2[1].id
        series2_id = series2.id

    # Create Shot 4 (subsequent shot in Batch 2) -> must restore Ref2VA + LMS, unpolluted by Shot 3!
    job4_id = _create_item_job(factory, series2_id, item4_id, settings=settings, offline=False)
    with factory() as db:
        job4 = db.get(Job, job4_id)
        assert job4.request["generation_mode"] == "Ref2VA"
        assert job4.request["strategy"]["model_variant_id"] == INT8_VARIANT_ID
        assert job4.request["strategy"]["second_pass"]["enabled"] is True
        assert job4.request["strategy"] == expected_gens[s4_id]["effective_strategy"]
        assert db.get(DirectorPackageVersion, pkg_id) is not None


def test_m2_capability_drift_never_downgrades_or_reroutes_frozen_package(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    _s1, s2_id, _s3, _s4 = shot_ids

    # Case A: Built with FL2VA ready -> Shot 2 frozen as I2VA; later FL2VA becomes missing -> BLOCKED, never downgraded.
    _stub_fl2va_ready(monkeypatch, True)
    with factory.begin() as db:
        project = db.get(Project, project_id)
        pkg_fl2va = build_package(
            db, project, strategy=DEFAULT_STRATEGY.model_dump(mode="json"), settings=settings
        )
        confirm_package(db, pkg_fl2va, actor="local-user")
        pkg_fl2va_id = pkg_fl2va.id
        batch_digest_fl2va = _batch_plan(package_episodes(db, pkg_fl2va.id)[0], batch_shot_limit=6)[0]["input_digest"]

    _stub_fl2va_ready(monkeypatch, False)
    with factory() as db:
        pkg = db.get(DirectorPackageVersion, pkg_fl2va_id)
        r = package_readiness(db, pkg)
        assert r["ready"] is False
        assert r["startable"] is False
        assert any(b["code"] == "STRATEGY_BLOCKED" and b.get("shot_id") == s2_id for b in r["blockers"])

    # Case B: Built while FL2VA is NOT ready -> Shot 2 frozen as Ref2VA (FL2VA_NOT_READY_KEEP_REF2VA);
    # later FL2VA becomes ready -> package stays Ref2VA (no silent reroute) and hashes differ from Case A!
    with factory.begin() as db:
        project = db.get(Project, project_id)
        pkg_ref = build_package(
            db, project, strategy=DEFAULT_STRATEGY.model_dump(mode="json"), settings=settings
        )
        confirm_package(db, pkg_ref, actor="local-user")
        pkg_ref_id = pkg_ref.id
        batch_digest_ref = _batch_plan(package_episodes(db, pkg_ref.id)[0], batch_shot_limit=6)[0]["input_digest"]
        assert batch_digest_ref != batch_digest_fl2va
        assert pkg_ref.scope_digest != db.get(DirectorPackageVersion, pkg_fl2va_id).scope_digest

    _stub_fl2va_ready(monkeypatch, True)
    with factory.begin() as db:
        pkg = db.get(DirectorPackageVersion, pkg_ref_id)
        r = package_readiness(db, pkg)
        assert r["ready"] is True
        run, _ = create_run(db, pkg, idempotency_key="m2-ref-stays-ref", actor="local-user")
        batch = _dispatch_next_batch(db, run, settings=settings)
        assert batch is not None
        series_id = batch.series_id
        item2 = db.query(ProductionSeriesItem).filter_by(series_id=series_id, shot_id=s2_id).one()
        item2_id = item2.id

    job2_id = _create_item_job(factory, series_id, item2_id, settings=settings, offline=False)
    with factory() as db:
        job2 = db.get(Job, job2_id)
        assert job2.request["generation_mode"] == "Ref2VA"
        assert job2.request["mode_resolution"]["reason_code"] == "FL2VA_NOT_READY_KEEP_REF2VA"


def test_m2_explicit_fl2va_missing_capability_reports_strategy_blocked_in_readiness(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, False)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    s2_id = shot_ids[1]

    # User explicitly forces Shot 2 to I2VA while FL2VA is unavailable
    with factory.begin() as db:
        shot2 = db.get(Shot, s2_id)
        shot2.spec = {**shot2.spec, "generation_mode_override": "I2VA"}
        shot2.revision += 1

    with factory.begin() as db:
        project = db.get(Project, project_id)
        pkg = build_package(db, project, strategy=DEFAULT_STRATEGY.model_dump(mode="json"), settings=settings)
        r = package_readiness(db, pkg)
        assert r["ready"] is False
        assert any(b["code"] == "STRATEGY_BLOCKED" and b.get("shot_id") == s2_id for b in r["blockers"])
        with pytest.raises(HTTPException) as exc:
            confirm_package(db, pkg, actor="local-user")
        assert exc.value.status_code == 409


def test_m2_legacy_package_without_shot_generation_stays_compatible_and_unmodified(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, False)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)

    # Build a normal package then craft an authentic pre-M2 legacy package (no shot_generation_schema_version,
    # no per-shot "generation" dict, original digests intact).
    with factory.begin() as db:
        project = db.get(Project, project_id)
        new_pkg = build_package(db, project, strategy=DEFAULT_STRATEGY.model_dump(mode="json"), settings=settings)
        ep_row = package_episodes(db, new_pkg.id)[0]
        legacy_ep_manifest = {
            **ep_row.manifest,
            "shots": [
                {k: v for k, v in s.items() if k != "generation"}
                for s in ep_row.manifest["shots"]
            ],
        }
        legacy_ep_sha = digest_of(legacy_ep_manifest)
        legacy_root = {
            k: v for k, v in new_pkg.manifest.items() if k != "shot_generation_schema_version"
        }
        legacy_root["episodes"] = [
            {**legacy_root["episodes"][0], "manifest_sha256": legacy_ep_sha}
        ]
        legacy_root["scope_digest"] = digest_of({
            "project_id": project_id,
            "episode_ids": ["ep-01"],
            "shot_ids": shot_ids,
            "shot_revisions": [[s["revision"] for s in legacy_ep_manifest["shots"]]],
            "style": legacy_root["style"],
            "binding": legacy_root["binding"],
            "script": legacy_root["script"],
        })
        legacy_root_sha = digest_of(legacy_root)
        legacy_pkg = DirectorPackageVersion(
            project_id=project_id,
            revision=new_pkg.revision + 1,
            status="CONFIRMED",
            manifest=legacy_root,
            scope_digest=legacy_root["scope_digest"],
            manifest_sha256=legacy_root_sha,
            policy_hash=new_pkg.policy_hash,
            episode_count=1,
            shot_count=len(shot_ids),
            episode_plan_id=new_pkg.episode_plan_id,
            created_by="legacy-user",
        )
        db.add(legacy_pkg)
        db.flush()
        db.add(DirectorPackageEpisode(
            package_id=legacy_pkg.id,
            project_id=project_id,
            episode_id="ep-01",
            position=1,
            title=ep_row.title,
            manifest=legacy_ep_manifest,
            manifest_sha256=legacy_ep_sha,
            shot_count=len(shot_ids),
            planned_seconds=ep_row.planned_seconds,
        ))
        db.flush()

        readiness = package_readiness(db, legacy_pkg)
        assert readiness["ready"] is True, readiness["blockers"]
        assert readiness["startable"] is True
        assert readiness["legacy_generation_contract"] is True
        assert any(a["code"] == "LEGACY_PACKAGE_GENERATION_CONTRACT" for a in readiness["advisories"])
        # Legacy manifest and hash were NOT rewritten
        assert legacy_pkg.manifest_sha256 == legacy_root_sha
        assert "shot_generation_schema_version" not in legacy_pkg.manifest


def test_m2_worker_executes_frozen_fl2va_without_rerouting(api, fake_comfy, monkeypatch):  # noqa: F811
    monkeypatch.setattr("shine.worker._handoff_preflight_allowed", lambda *_: True)
    client, factory, settings = api
    _stub_fl2va_ready(monkeypatch, True)
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6)

    project_id = create_project(client, "M2 Worker 冻结执行")
    style = freeze_style(client, project_id)
    scene_a = upload_asset(
        client, project_id, content=PNG + b"sceneA", kind="image", role="scene", filename="scene_a.png",
    )
    scene_b = upload_asset(
        client, project_id, content=PNG + b"sceneB", kind="image", role="scene", filename="scene_b.png",
    )
    _approve_lock(client, scene_a["id"])
    _approve_lock(client, scene_b["id"])

    shot_fl = create_shot(
        client, project_id, style["id"], title="FL2VA 镜", beat="Transition across hall.", characters=[],
    )
    assert client.put(
        f"/api/v1/shots/{shot_fl['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_id": scene_a["id"], "use_as": "picture", "role": "location",
             "frame_role": "first_frame", "ordinal": 0},
            {"asset_id": scene_b["id"], "use_as": "picture", "role": "location",
             "frame_role": "last_frame", "ordinal": 1},
        ]},
    ).status_code == 200

    res = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"shot_id": shot_fl["id"], "provider": "comfyui", "strategy": DEFAULT_STRATEGY.model_dump(mode="json")},
    )
    assert res.status_code == 201, res.text
    job_id = res.json()["id"]

    # Forbid any mode routing inside Worker
    monkeypatch.setattr(
        "shine.h3.mode_policy.resolve_shot_generation_mode",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Worker must not call resolve_shot_generation_mode")),
    )

    expected = compile_h3_graph(
        generation_mode="FL2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
        image_count=2,
    )
    monkeypatch.setattr(ComfyUIClient, "object_info", lambda self: _compiled_object_info(expected.graph))
    comfy_client = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    offline = worker_settings(settings)

    processed = run_one(factory, worker_id="m2-worker", settings=offline, comfy_client=comfy_client)
    assert processed == job_id
    assert fake_comfy.prompt_count == 1
    submitted = fake_comfy.prompts[list(fake_comfy.prompts)[0]]["prompt"]
    classes = {node["class_type"] for node in submitted.values()}
    assert "MiniMaxH3ImageToVideo" in classes
    assert "MiniMaxH3ReferenceToVideo" not in classes


def test_m2_worker_refuses_tampered_mode_strategy_mismatch(api, fake_comfy, monkeypatch):  # noqa: F811
    monkeypatch.setattr("shine.worker._handoff_preflight_allowed", lambda *_: True)
    client, factory, settings = api
    _stub_fl2va_ready(monkeypatch, True)

    project_id = create_project(client, "M2 Worker 篡改拦截")
    style = freeze_style(client, project_id)
    scene_a = upload_asset(
        client, project_id, content=PNG + b"sceneA2", kind="image", role="scene", filename="scene_a.png",
    )
    _approve_lock(client, scene_a["id"])

    shot_bad = create_shot(client, project_id, style["id"], title="篡改检查镜", beat="Empty yard.", characters=[])
    assert client.put(
        f"/api/v1/shots/{shot_bad['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [{"asset_id": scene_a["id"], "use_as": "picture", "role": "location", "ordinal": 0}]},
    ).status_code == 200
    res = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"shot_id": shot_bad["id"], "provider": "comfyui", "strategy": DEFAULT_STRATEGY.model_dump(mode="json")},
    )
    assert res.status_code == 201, res.text
    bad_job_id = res.json()["id"]
    with factory.begin() as db:
        row = db.get(Job, bad_job_id)
        tampered = dict(row.request)
        tampered["strategy"] = {**tampered["strategy"], "generation_mode": "Ref2VA"}
        row.request = tampered

    monkeypatch.setattr(
        "shine.h3.mode_policy.resolve_shot_generation_mode",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Worker must not call resolve_shot_generation_mode")),
    )
    expected = compile_h3_graph(
        generation_mode="I2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
        image_count=1,
    )
    monkeypatch.setattr(ComfyUIClient, "object_info", lambda self: _compiled_object_info(expected.graph))
    comfy_client = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    offline = worker_settings(settings)

    processed = run_one(factory, worker_id="m2-worker", settings=offline, comfy_client=comfy_client)
    assert processed == bad_job_id
    assert fake_comfy.prompt_count == 0
    bad_result = client.get(f"/api/v1/jobs/{bad_job_id}").json()
    assert bad_result["failure_code"] == "STRATEGY_COMPILE_STRATEGY_MODE_MISMATCH"
