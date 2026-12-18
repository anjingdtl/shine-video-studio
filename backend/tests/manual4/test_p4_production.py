"""P4 acceptance tests: manual H3 prompts, execution snapshots, worker state machine & GPU coordination."""

from __future__ import annotations

import os
import sqlite3
import struct
import zlib
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from shine.comfyops.models import ResourceLease
from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.main import create_app
from shine.manual4.materials.probe import make_mp4_fixture
from shine.manual4.storage.models import M4Job, M4JobAttempt, M4ProductionRun, M4WorkerInstance, m4_utcnow
from shine.manual4.worker import execute_next_m4_run, reconcile_stalled_m4_runs
from shine.platform_gpu import acquire_m4_gpu_lease

pytestmark = pytest.mark.integration

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 16, height: int = 16) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x20\x60\xd0" * width) for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _setup_m4_client(tmp_path):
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
    return app, tmp_path


def _prepare_two_shots_materials_ready(client: TestClient) -> tuple[str, list[dict]]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": "四阶排片与 Worker 测试", "max_shot_seconds": 15.0},
    ).json()["id"]
    raw_text = (
        "第1集：雨夜重逢（目标总时长：12s）\n"
        "第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n"
        "人物：林晚\n"
        "第2镜（6s）：林晚独自走近路灯。\n"
        "人物：林晚\n"
    )
    client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL_ACTION_HEADERS,
        data={"text": raw_text, "filename": "plan.txt"},
    )
    client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL_ACTION_HEADERS,
        json={"acknowledge_duration_mismatch": False},
    )
    mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
    req_id = mat["requirements"][0]["id"]
    png_bytes = _minimal_png()
    up = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
        files={"file": ("linwan.png", png_bytes, "image/png")},
    ).json()["asset"]
    prom = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
        headers=LOCAL_ACTION_HEADERS,
        json={},
    ).json()
    shots = prom["state"]["shots"]
    return pid, shots


def test_p4_manual_prompt_invalidation_refuses_fallback_and_worker_executes_and_retakes(tmp_path):
    app, data_dir = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id, s2_id = shots[0]["id"], shots[1]["id"]

        # Freeze manual prompts for both shots (even with Chinese non-blocking lint warning)
        p1_text = "subject_definitions:\n<Subject 1>: 林晚\ndetailed_description:\n林晚在雨夜撑伞回头看镜头。"
        p2_text = "subject_definitions:\n<Subject 1>: 林晚\ndetailed_description:\nClose-up under warm streetlamp."
        f1 = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": p1_text},
        )
        assert f1.status_code == 200
        assert f1.json()["prompt"]["status"] == "FROZEN"
        assert any(w["code"] == "H3_ENGLISH" for w in f1.json()["prompt"]["warnings"])

        f2 = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": p2_text},
        )
        assert f2.status_code == 200

        # Invalid accelerator turbo4 must be refused explicitly
        bad_acc = client.post(
            f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "accelerator_id": "turbo4"},
        )
        assert bad_acc.status_code == 422
        assert bad_acc.json()["detail"]["code"] == "M4_ACCELERATOR_UNVERIFIED"

        # Duration change invalidates shot1's frozen prompt -> run creation REFUSES (no compiler fallback!)
        sb = client.get(f"/api/v1/manual4/projects/{pid}/storyboard/draft").json()["draft"]
        edited = dict(sb["payload"])
        edited["episodes"][0]["shots"][0]["target_seconds"] = 7.0
        client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": sb["revision"], "payload": edited},
        )
        conf2 = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": True},
        )
        assert conf2.status_code == 200
        assert "ep01-s01" in conf2.json()["invalidated_prompts"]

        # Note: after storyboard confirm, new M4Shot IDs were materialized for rev 2
        prod_state = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        rev2_s1 = prod_state["episodes"][0]["shots"][0]
        rev2_s2 = prod_state["episodes"][0]["shots"][1]
        assert rev2_s1["prompt_valid_for_run"] is False
        assert rev2_s2["prompt_valid_for_run"] is True

        blocked_run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock"},
        )
        assert blocked_run.status_code == 409
        assert blocked_run.json()["detail"]["code"] == "M4_PROMPT_NOT_FROZEN"

        # Re-freeze rev2_s1 manually with updated text -> now snapshot & run creation succeed
        p1_v2_text = "subject_definitions:\n<Subject 1>: 林晚\ndetailed_description:\nEdited 7s manual H3 prompt."
        assert (
            client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{rev2_s1['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": p1_v2_text},
            ).status_code
            == 200
        )

        created = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "project",
                "accelerator_id": "pdd8",
                "resolution_scale": 0.5,
                "provider": "mock",
                "idempotency_key": "run-fixed-key-1",
            },
        )
        assert created.status_code == 201
        run1 = created.json()["run"]
        assert len(run1["jobs"]) == 2

        # Idempotent re-post returns the SAME run id
        dup = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "project",
                "accelerator_id": "pdd8",
                "resolution_scale": 0.5,
                "provider": "mock",
                "idempotency_key": "run-fixed-key-1",
            },
        )
        assert dup.status_code == 201
        assert dup.json()["run"]["id"] == run1["id"]

        # Execute with worker + video_stub producing duration-matched MP4 fixtures
        seen_prompts: list[str] = []

        def _stub_video(*, shot_code, prompt_text, duration_s, width, height, **_kwargs):
            seen_prompts.append(prompt_text)
            return {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            }

        ran_id = execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="test-w1",
            video_stub=_stub_video,
        )
        assert ran_id == run1["id"]
        assert seen_prompts == [p1_v2_text, p2_text]

        after = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert after["readiness"]["stages"][2]["done"] is True
        old_s2_job = after["episodes"][0]["shots"][1]["latest_job"]
        old_s2_sha = old_s2_job["output_sha256"]

        # Single-shot retake preserves historical artifact while creating a new PASSED job
        retake = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{rev2_s2['id']}/retake",
            headers=LOCAL_ACTION_HEADERS,
            json={"seed": 123, "resolution_scale": 0.5, "provider": "mock"},
        )
        assert retake.status_code == 201
        retake_run = retake.json()["run"]
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="test-w1",
            video_stub=_stub_video,
        )
        after_retake = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert after_retake["readiness"]["stages"][2]["done"] is True
        assert any(r["id"] == retake_run["id"] and r["status"] == "COMPLETED" for r in after_retake["runs"])
        assert (
            client.get(f"/api/v1/manual4/projects/{pid}/jobs/{old_s2_job['id']}/media").status_code == 200
        )
        assert old_s2_sha != ""

    with sqlite3.connect(data_dir / "shine.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM job_attempts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM shots").fetchone()[0] == 0


def test_p4_worker_crash_reconciliation_and_cross_line_gpu_lease_exclusion(tmp_path):
    app, data_dir = _setup_m4_client(tmp_path)

    # 1. Cross-line GPU mutex: when director7 holds resource_leases, manual4 must refuse acquire
    with app.state.session_factory.begin() as pdb:
        pdb.add(
            ResourceLease(
                id="d7-lease-1",
                owner="d7:worker-1",
                gpu="gpu-0",
                budget_mb=16384,
                exclusive=True,
                priority=10,
                status="ACTIVE",
                heartbeat_at=m4_utcnow(),
                expires_at=m4_utcnow() + timedelta(minutes=10),
            )
        )
    with pytest.raises(HTTPException) as exc_info:
        acquire_m4_gpu_lease(app.state.session_factory, data_dir, owner="m4:worker-1")
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "GPU_BUSY_OTHER_LINE"

    # Release d7 lease cleanly
    with app.state.session_factory.begin() as pdb:
        lease = pdb.get(ResourceLease, "d7-lease-1")
        lease.status = "RELEASED"

    # 2. Simulate crashed worker with 1 RUNNING job + 1 QUEUED job -> reconcile marks RUNNING as NEEDS_REVIEW
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        for idx, sh in enumerate(shots):
            client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": f"detailed_description:\nShot {idx + 1} crash test prompt."},
            )
        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock"},
        ).json()["run"]

        with app.state.m4_session_factory.begin() as mdb:
            mdb.add(
                M4WorkerInstance(
                    worker_id="dead-w",
                    pid=999999,
                    version="4.0.0",
                    status="RUNNING",
                    last_heartbeat_at=m4_utcnow() - timedelta(minutes=10),
                )
            )
            r_row = mdb.get(M4ProductionRun, run["id"])
            r_row.status = "RUNNING"
            r_row.worker_id = "dead-w"
            j0 = mdb.get(M4Job, run["jobs"][0]["id"])
            j0.status = "RUNNING"
            mdb.add(
                M4JobAttempt(
                    job_id=j0.id,
                    attempt_no=1,
                    status="RUNNING",
                    prompt_id="external-comfy-pid-99",
                    prompt_graph_sha256="abc",
                )
            )

        recovered = reconcile_stalled_m4_runs(app.state.m4_session_factory, stale_seconds=60)
        assert recovered == 1

        st = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert st["runs"][0]["status"] == "NEEDS_REVIEW"
        assert st["runs"][0]["jobs"][0]["status"] == "NEEDS_REVIEW"
        assert st["runs"][0]["jobs"][1]["status"] == "QUEUED"

        # Operator reconciles job0 -> requeue, then worker runs both cleanly
        rec = client.post(
            f"/api/v1/manual4/projects/{pid}/jobs/{run['jobs'][0]['id']}/reconcile",
            headers=LOCAL_ACTION_HEADERS,
            json={"decision": "requeue"},
        )
        assert rec.status_code == 200
        assert rec.json()["job"]["status"] == "QUEUED"


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_m4_control_keeps_uncertain_current_shot_and_refuses_duplicate(tmp_path, action):
    from shine.foundation.h3 import ComfySubmissionUncertain

    app, data_dir = _setup_m4_client(tmp_path)
    factory = app.state.m4_session_factory
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        url = f"/api/v1/manual4/projects/{pid}"
        for shot in shots:
            assert client.post(
                f"{url}/shots/{shot['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": "detailed_description:\nLin Wan waits under a streetlamp."},
            ).status_code == 200
        config = {"scope_kind": "project", "provider": "mock"}
        created = client.post(f"{url}/production/runs", headers=LOCAL_ACTION_HEADERS, json=config)
        assert created.status_code == 201, created.text
        run = created.json()["run"]

        def lose_ack(**_kwargs):
            response = client.post(
                f"{url}/production/runs/{run['id']}/{action}", headers=LOCAL_ACTION_HEADERS,
            )
            assert response.status_code == 200, response.text
            assert response.json()["run"]["status"] == f"{action.upper()}_REQUESTED"
            raise ComfySubmissionUncertain("外部回执丢失")

        assert execute_next_m4_run(
            app.state.session_factory, factory, app.state.settings, data_dir / "manual4",
            worker_id="control-test", video_stub=lose_ack,
        ) == run["id"]
        with factory() as db:
            assert db.get(M4ProductionRun, run["id"]).status == "NEEDS_REVIEW"
            current, next_job = (db.get(M4Job, job["id"]) for job in run["jobs"])
            assert current.status == "NEEDS_REVIEW"
            assert next_job.status == ("CANCELLED" if action == "cancel" else "QUEUED")

        duplicate = client.post(f"{url}/production/runs", headers=LOCAL_ACTION_HEADERS, json={**config, "seed": 123})
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()["detail"]["code"] == "M4_SHOT_NEEDS_REVIEW"


@pytest.mark.parametrize("has_relay_receipt", [False, True])
def test_m4_recovery_requires_relay_receipt_before_adopting_an_upscaled_shot(
    tmp_path, monkeypatch, has_relay_receipt,
):
    from shine.manual4.storage.models import M4AuditEvent

    app, data_dir = _setup_m4_client(tmp_path)
    factory = app.state.m4_session_factory
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        url = f"/api/v1/manual4/projects/{pid}"
        assert client.post(
            f"{url}/shots/{shots[0]['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\nLin Wan waits under a streetlamp."},
        ).status_code == 200
        result = client.post(
            f"{url}/production/runs", headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [shots[0]["id"]],
                  "provider": "mock", "upscale": {"enabled": True}},
        )
        assert result.status_code == 201, result.text
        run = result.json()["run"]
    job_id = run["jobs"][0]["id"]
    with factory.begin() as db:
        db.get(M4ProductionRun, run["id"]).status = "RUNNING"
        db.get(M4Job, job_id).status = "RUNNING"
        attempt = M4JobAttempt(job_id=job_id, attempt_no=1, prompt_id="h3-only", status="RUNNING")
        db.add(attempt)
        if has_relay_receipt:
            db.flush()
            for event, evidence in (
                ("M4_RELAY_SUBMIT_INTENT", {"prompt_graph_sha256": "relay-graph", "idempotency_key": "relay-key"}),
                ("M4_RELAY_SUBMITTED", {"prompt_id": "relay-id"}),
            ):
                db.add(M4AuditEvent(
                    project_id=pid, actor="worker", stage="production", event_type=event,
                    entity_type="m4_job_attempt", entity_id=attempt.id, payload=evidence,
                ))

    class FakeComfy:
        def history(self, prompt_id):
            assert prompt_id in {"h3-only", "relay-id"}
            return {prompt_id: {"outputs": {"video": {"videos": [{"filename": f"{prompt_id}.mp4"}]}}}}

        def view(self, filename, **_kwargs):
            assert filename == "h3-only.mp4"
            return b"h3-source-output"

    def finalize_relay(client, record, source, *, evidence, **_kwargs):
        assert record == client.history("relay-id")["relay-id"]
        assert source == b"h3-source-output"
        assert evidence["prompt_id"] == "relay-id"
        return b"relay-2x-output", evidence

    monkeypatch.setattr("shine.manual4.worker.enforce_h3_render_audio_contract", lambda data, **_kwargs: data)
    monkeypatch.setattr("shine.manual4.worker.recover_relayvsr_x2_output", finalize_relay)
    monkeypatch.setattr(
        "shine.manual4.worker.evaluate_h3_technical_qc",
        lambda *_args, **_kwargs: {"result": "passed", "duration_s": 6, "width": 672, "height": 384, "fps": 24},
    )
    assert reconcile_stalled_m4_runs(factory, comfy_client=FakeComfy(), m4_root=data_dir / "manual4") == 1
    with factory() as db:
        job = db.get(M4Job, job_id)
        if has_relay_receipt:
            assert job.status == "PASSED"
            assert job.qc_result["upscale"]["prompt_id"] == "relay-id"
            assert (data_dir / "manual4" / job.output_storage_path).read_bytes() == b"relay-2x-output"
        else:
            assert job.status == "NEEDS_REVIEW"
            assert job.output_storage_path is None


def _m4_renderer_state(mf, lease_id, owner, *, status="RECONCILE_REQUIRED"):
    from shine.manual4.storage.models import M4RendererState
    with mf.begin() as db:
        db.add(M4RendererState(
            id="comfyui-m4", status=status, port=8198,
            job_name=r"Local\ShineM4Handoff-test", pid=999999, birth="birth-x",
            lease_id=lease_id, lease_owner=owner,
        ))


def test_idle_m4_renderer_orphan_is_stopped_and_lease_released(tmp_path, monkeypatch):
    """远端报障（2026-11-21）：四阶工人空闲无任务时仍持 ACTIVE GPU 租约（一次运行后
    渲染器 terminate 未生效而 linger），runtime-orchestrator/stop 被 409
    RUNTIME_WORK_IN_FLIGHT 拒。reconcile_m4_renderer 作为唯一执行者，须停止无活跃
    运行的归属渲染器并释放租约。"""
    from shine.manual4.comfy import managed_instance
    from shine.manual4.storage.models import M4RendererState

    app, data_dir = _setup_m4_client(tmp_path)
    pf, mf = app.state.session_factory, app.state.m4_session_factory
    lease = acquire_m4_gpu_lease(pf, data_dir, owner="m4:worker-1")
    lease_id = lease["lease_id"]
    _m4_renderer_state(mf, lease_id, "m4:worker-1")

    alive = {"value": True}
    monkeypatch.setattr(managed_instance, "process_identity", lambda pid: "birth-x")
    monkeypatch.setattr(managed_instance, "inspect_named_group", lambda *a: True)
    monkeypatch.setattr(managed_instance, "_renderer_is_gone", lambda state: not alive["value"])
    terminated = []

    def fake_terminate(job_name, timeout=15):
        terminated.append(job_name)
        alive["value"] = False
        return {"active_processes": 0}

    monkeypatch.setattr(managed_instance, "terminate_named_group", fake_terminate)
    result = managed_instance.reconcile_m4_renderer(pf, mf, data_dir)
    assert result["reconciled"] is True
    assert terminated == [r"Local\ShineM4Handoff-test"]
    with mf() as db:
        state = db.get(M4RendererState, "comfyui-m4")
        assert state.status == "STOPPED" and state.lease_id is None
    with pf() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"


@pytest.mark.parametrize("run_status", ["RUNNING", "CANCEL_REQUESTED"])
@pytest.mark.parametrize("interrupt", [False, True])
def test_active_m4_renderer_only_stops_for_explicit_operator_interrupt(tmp_path, monkeypatch, run_status, interrupt):
    """自动对账保护活跃运行；用户显式停止复用同一执行者，并保留运行记录。"""
    from shine.manual4.comfy import managed_instance
    from shine.manual4.storage.models import (
        M4ExecutionSnapshot,
        M4ProductionRun,
        M4Project,
        M4RendererState,
        M4StoryboardRevision,
    )

    app, data_dir = _setup_m4_client(tmp_path)
    pf, mf = app.state.session_factory, app.state.m4_session_factory
    lease = acquire_m4_gpu_lease(pf, data_dir, owner="m4:worker-1")
    lease_id = lease["lease_id"]
    _m4_renderer_state(mf, lease_id, "m4:worker-1")
    with mf.begin() as db:
        project = M4Project(title="活跃运行保护")
        db.add(project)
        db.flush()
        revision = M4StoryboardRevision(project_id=project.id, revision=1)
        db.add(revision)
        db.flush()
        snapshot = M4ExecutionSnapshot(
            project_id=project.id, storyboard_revision_id=revision.id, snapshot_sha256="0" * 64)
        db.add(snapshot)
        db.flush()
        db.add(M4ProductionRun(
            project_id=project.id, execution_snapshot_id=snapshot.id,
            idempotency_key="active-run-1", scope_kind="project", status=run_status))

    gone = {"value": False}
    monkeypatch.setattr(managed_instance, "_renderer_is_gone", lambda state: gone["value"])
    monkeypatch.setattr(managed_instance, "process_identity", lambda pid: "birth-x")
    monkeypatch.setattr(managed_instance, "inspect_named_group", lambda *a: True)

    termination_attempts = []

    def terminate(job_name, timeout=15):
        termination_attempts.append(job_name)
        assert interrupt, "automatic reconciliation must not stop an active run"
        gone["value"] = True
        return {"active_processes": 0}

    monkeypatch.setattr(managed_instance, "terminate_named_group", terminate)
    if interrupt:
        result = managed_instance.reconcile_m4_renderer(pf, mf, data_dir, interrupt=True)
        assert result["reconciled"] and termination_attempts == [r"Local\ShineM4Handoff-test"]
    else:
        with pytest.raises(HTTPException) as exc:
            managed_instance.reconcile_m4_renderer(pf, mf, data_dir)
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "M4_RENDERER_STILL_RUNNING"
        assert termination_attempts == []
    with pf() as db:
        assert db.get(ResourceLease, lease_id).status == ("RELEASED" if interrupt else "ACTIVE")
    with mf() as db:
        assert db.get(M4RendererState, "comfyui-m4").status == ("STOPPED" if interrupt else "RECONCILE_REQUIRED")
        assert db.scalar(select(M4ProductionRun)).status == run_status


def test_live_m4_renderer_reports_busy_not_reconciling_and_failed_run_closes_queued_jobs(tmp_path, monkeypatch):
    """BUG-2/BUG-3：活体四阶渲染器持租约时快照应为 BUSY 而非 RECONCILING；失败批次不得遗留 QUEUED 孤儿任务。"""
    from shine.manual4.storage.models import (
        M4ExecutionSnapshot,
        M4Job,
        M4ProductionRun,
        M4Project,
        M4RendererState,
        M4StoryboardRevision,
    )
    from shine.manual4.worker import execute_next_m4_run
    from shine.runtime_orchestrator.status import runtime_snapshot

    app, data_dir = _setup_m4_client(tmp_path)
    pf, mf = app.state.session_factory, app.state.m4_session_factory
    settings = app.state.settings

    lease = acquire_m4_gpu_lease(pf, data_dir, owner="m4:worker-live")
    with mf.begin() as db:
        db.add(M4RendererState(
            id="comfyui-m4", status="RUNNING", port=8198,
            job_name=r"Local\ShineM4Handoff-live", pid=os.getpid(), birth="birth-live",
            lease_id=lease["lease_id"], lease_owner="m4:worker-live",
        ))
    import shine.comfyops.installer as _inst
    monkeypatch.setattr(_inst, "process_identity", lambda pid: "birth-live" if pid == os.getpid() else "")
    with pf() as db:
        snap = runtime_snapshot(db, settings)
    assert snap["state"] == "BUSY"
    assert snap["recovery"]["required"] is False

    # BUG-3：启动异常导致运行 FAILED 时，未提交的 QUEUED 任务同步收口为 FAILED。
    with mf.begin() as db:
        project = M4Project(title="失败收口")
        db.add(project)
        db.flush()
        rev = M4StoryboardRevision(project_id=project.id, revision=1)
        db.add(rev)
        db.flush()
        ex_snap = M4ExecutionSnapshot(project_id=project.id, storyboard_revision_id=rev.id, snapshot_sha256="1" * 64)
        db.add(ex_snap)
        db.flush()
        run = M4ProductionRun(
            project_id=project.id, execution_snapshot_id=ex_snap.id,
            idempotency_key="fail-run-1", scope_kind="project", provider="comfyui", status="PENDING")
        db.add(run)
        db.flush()
        qjob = M4Job(
            project_id=project.id, run_id=run.id, episode_id="ep-1", shot_id="shot-1",
            shot_revision=1, ordinal=1, idempotency_key="fail-job-1",
            prompt_revision_id="pr-1", prompt_sha256="2" * 64,
            reference_manifest_sha256="3" * 64, target_seconds=5.0, status="QUEUED",
        )
        db.add(qjob)
        db.flush()
        run_id, job_id = run.id, qjob.id

    import shine.manual4.worker as m4_worker

    @contextmanager
    def _boom(*_a, **_k):
        raise HTTPException(504, {"code": "M4_COMFY_STARTUP_TIMEOUT", "message": "四阶 ComfyUI 启动超时"})
        yield

    from dataclasses import replace

    monkeypatch.setattr(m4_worker, "managed_m4_comfyui", _boom)
    settings = replace(settings, render_provider="comfyui")
    execute_next_m4_run(pf, mf, settings, data_dir / "manual4", worker_id="w-m4")
    with mf() as db:
        r = db.get(M4ProductionRun, run_id)
        j = db.get(M4Job, job_id)
        assert r.status == "FAILED"
        assert r.error_code == "M4_COMFY_STARTUP_TIMEOUT"
        assert j.status == "FAILED"
        assert j.failure_code == "M4_COMFY_STARTUP_TIMEOUT"


def test_p4_batch_freeze_prompts_freezes_entered_shots_and_skips_empty(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id, s2_id = shots[0]["id"], shots[1]["id"]

        # Save draft on shot 1, pass direct text on shot 2, plus an empty-text entry for shot 2 is handled cleanly
        draft_resp = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\nShot 1 draft prompt"},
        )
        assert draft_resp.status_code == 200

        batch = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "items": [
                    {"shot_id": s1_id, "prompt_text": None},
                    {"shot_id": s2_id, "prompt_text": "detailed_description:\nShot 2 entered prompt"},
                ]
            },
        )
        assert batch.status_code == 200
        body = batch.json()
        assert body["frozen_shot_ids"] == [s1_id, s2_id]
        assert body["errors"] == []
        ep_shots = body["state"]["episodes"][0]["shots"]
        assert all(sh["prompt_valid_for_run"] is True for sh in ep_shots)

        # Empty text shot -> skipped without failing whole batch
        skip_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"items": [{"shot_id": s1_id, "prompt_text": "   "}]},
        )
        assert skip_resp.status_code == 200
        assert skip_resp.json()["frozen_shot_ids"] == []
        assert len(skip_resp.json()["skipped"]) == 1
        assert skip_resp.json()["skipped"][0]["code"] == "M4_PROMPT_EMPTY"


def test_p4_episode_scope_does_not_block_on_other_episode_readiness(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "分集排片不互阻测试", "max_shot_seconds": 15.0},
        ).json()["id"]
        raw_text = (
            "第1集：大漠迷窟\n"
            "第1镜（5s）：沙丘全景。\n"
            "人物：林风\n"
            "第2集：幽冥玄棺\n"
            "第1镜（5s）：地下神殿。\n"
            "人物：林风\n"
        )
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": raw_text},
        ).json()["draft"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": imp["revision"]},
        )
        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req_id = mat["requirements"][0]["id"]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林风", "requirement_id": req_id},
            files={"file": ("linfeng.png", _minimal_png(), "image/png")},
        ).json()["asset"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )

        pstate0 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        ep1 = pstate0["episodes"][0]
        ep2 = pstate0["episodes"][1]
        # Freeze only ep1 shot; leave ep2 unfrozen
        fr = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{ep1['shots'][0]['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\nEp1 shot1 prompt"},
        )
        assert fr.status_code == 200
        readiness = fr.json()["state"]["readiness"]
        assert readiness["can_start_production"] is True
        prod_stage = next(s for s in readiness["stages"] if s["key"] == "production")
        assert prod_stage["facts"]["ready_episode_ids"] == [ep1["id"]]
        ep2_blockers = [b for b in prod_stage["blockers"] if b["code"] == "M4_SHOT_PROMPT_NOT_FROZEN"]
        assert len(ep2_blockers) == 1
        assert ep2_blockers[0]["episode_id"] == ep2["id"]
        assert ep2_blockers[0]["episode_code"] == "ep02"
        no_run = [b for b in prod_stage["blockers"] if b["code"] == "M4_NO_PRODUCTION_RUN"]
        assert len(no_run) == 1 and "按集排片" in no_run[0]["message"]

        # Schedule ep1 only -> succeeds & passes ep1
        run_ep1 = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "episode",
                "scope_target_ids": [ep1["id"]],
                "provider": "mock",
                "resolution_scale": 0.5,
            },
        )
        assert run_ep1.status_code == 201
        pstate_after_run = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert pstate_after_run["runs"][0]["scope_kind"] == "episode"
        assert pstate_after_run["runs"][0]["scope_target_ids"] == [ep1["id"]]
        assert pstate_after_run["runs"][0]["config"]["resolution_scale"] == 0.5
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="ep1-w",
            video_stub=lambda *, shot_code, duration_s, width, height, **_kw: {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            },
        )

        # Delivery for ep1 is unblocked even though ep2 is not produced yet
        ov_after = client.get(f"/api/v1/manual4/projects/{pid}/overview").json()
        assert ov_after["readiness"]["can_assemble_delivery"] is True
        deliv_stage = next(s for s in ov_after["readiness"]["stages"] if s["key"] == "delivery")
        assert not any(b["code"] == "M4_DELIVERY_WAIT_PRODUCTION" for b in deliv_stage["blockers"])
        prog = ov_after["production_progress"]
        assert prog is not None
        assert prog["status"] == "COMPLETED"
        assert prog["phase"] == "COMPLETED"
        assert prog["progress_pct"] == 100
        assert prog["passed_jobs"] == 1 and prog["total_jobs"] == 1
        assert prog["created_at"].endswith("Z") and prog["updated_at"].endswith("Z")


@pytest.mark.parametrize("provider", ["comfyui", "tela"])
def test_p4_progress_does_not_promise_a_cancelled_take_or_misname_the_engine(tmp_path, provider):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        first = shots[0]["id"]
        response = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{first}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\nA person waits in the hallway."},
        )
        assert response.is_success
        response = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [first], "provider": "mock"},
        )
        assert response.status_code == 201
        with app.state.m4_session_factory.begin() as db:
            run = db.scalar(select(M4ProductionRun).where(M4ProductionRun.project_id == pid))
            run.provider = provider
            run.status = "RUNNING"
            job = db.scalar(select(M4Job).where(M4Job.run_id == run.id))
            job.provider = provider
            job.status = "SUBMITTING"
        progress = client.get(f"/api/v1/manual4/projects/{pid}/overview").json()["production_progress"]
        assert progress["provider"] == provider
        assert progress["phase"] == "SUBMITTING"
        assert progress["phase_label"] == "正在向渲染器提交参考与提示词"
        with app.state.m4_session_factory.begin() as db:
            run = db.scalar(select(M4ProductionRun).where(M4ProductionRun.project_id == pid))
            run.status = "CANCEL_REQUESTED"
        progress = client.get(f"/api/v1/manual4/projects/{pid}/overview").json()["production_progress"]
        assert progress["phase"] == "CANCEL_REQUESTED"
        assert progress["is_working"] is True
        assert progress["phase_label"] == "正在取消并等待渲染器安全收尾，已生成的成片会保留"


@pytest.mark.parametrize("safe_exit", [True, False])
def test_owned_tela_cancel_settles_only_after_verified_renderer_exit(tmp_path, monkeypatch, safe_exit):
    from shine.manual4 import worker as runtime

    app, data_dir = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        project_id, shots = _prepare_two_shots_materials_ready(client)
        for shot in shots:
            r = client.post(
                f"/api/v1/manual4/projects/{project_id}/shots/{shot['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS, json={"prompt_text": "A person waits in the hallway."},
            )
            assert r.status_code == 200
        r = client.post(
            f"/api/v1/manual4/projects/{project_id}/production/runs",
            headers=LOCAL_ACTION_HEADERS, json={"scope_kind": "project", "provider": "mock"},
        )
        assert r.status_code == 201

        factory = app.state.m4_session_factory
        with factory.begin() as db:
            planned = db.scalar(select(M4ProductionRun).where(M4ProductionRun.project_id == project_id))
            planned.provider = "tela"
            run_id = planned.id

        calls = []
        executing = []

        @contextmanager
        def owned_renderer(*args, **kwargs):
            yield object()
            with factory() as db:
                assert db.get(M4Job, executing[0]).status == "RUNNING"
            calls.append("release")
            if not safe_exit:
                raise RuntimeError("owned renderer exit not proven")

        def acknowledged_cancel(_factory, _root, info, job_id, *_args, **_kwargs):
            calls.append("ack")
            executing.append(job_id)
            with factory.begin() as db:
                db.get(M4ProductionRun, info["id"]).status = "CANCEL_REQUESTED"
                db.get(M4Job, job_id).status = "RUNNING"
                db.add(M4JobAttempt(job_id=job_id, attempt_no=1, status="RUNNING"))
            return "CANCEL_ACK"

        monkeypatch.setattr("shine.foundation.h3.managed_tela_server", owned_renderer)
        monkeypatch.setattr(runtime, "_execute_single_job", acknowledged_cancel)

        assert execute_next_m4_run(
            app.state.session_factory, factory, SimpleNamespace(render_provider="comfyui"),
            data_dir / "manual4", worker_id="m4-cancel-contract",
        ) == run_id
        assert calls == ["ack", "release"]
        with factory() as db:
            expected = "CANCELLED" if safe_exit else "NEEDS_REVIEW"
            assert db.get(M4ProductionRun, run_id).status == expected
            active_take = db.get(M4Job, executing[0])
            assert active_take.status == expected and not active_take.output_storage_path
            attempt = db.scalar(select(M4JobAttempt).where(M4JobAttempt.job_id == active_take.id))
            assert attempt.status == expected
            later = db.scalar(select(M4Job).where(M4Job.run_id == run_id, M4Job.id != active_take.id))
            assert later.status == "CANCELLED"


def test_p4_job_elapsed_seconds_and_open_folder(tmp_path, monkeypatch):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id = shots[0]["id"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\nElapsed & folder test prompt"},
        )
        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [s1_id], "provider": "mock", "resolution_scale": 0.5},
        ).json()["run"]
        job_id = run["jobs"][0]["id"]
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="elapsed-w",
            video_stub=lambda *, shot_code, duration_s, width, height, **_kw: {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            },
        )

        # Pin attempt timestamps so elapsed_seconds is exact (75s)
        with app.state.m4_session_factory.begin() as mdb:
            att = mdb.query(M4JobAttempt).filter(M4JobAttempt.job_id == job_id).one()
            att.submit_intent_at = att.updated_at - timedelta(seconds=75)

        pstate = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        lj = pstate["episodes"][0]["shots"][0]["latest_job"]
        assert lj["elapsed_seconds"] == 75
        assert pstate["runs"][0]["jobs"][0]["elapsed_seconds"] == 75

        from shine.foundation import folder_reveal

        opened: list[tuple[list[str], object]] = []
        # Emulate this executor only; changing global os.name breaks Linux pathlib.
        monkeypatch.setattr(folder_reveal, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(
            folder_reveal.subprocess,
            "STARTUPINFO",
            lambda: type("SI", (), {"dwFlags": 0, "wShowWindow": 0})(),
            raising=False,
        )
        monkeypatch.setattr(folder_reveal.subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
        monkeypatch.setattr(
            folder_reveal.subprocess,
            "Popen",
            lambda args, **kwargs: opened.append((args, kwargs.get("startupinfo"))),
        )
        resp = client.post(
            f"/api/v1/manual4/projects/{pid}/jobs/{job_id}/open-folder",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert resp.status_code == 200
        assert len(opened) == 1
        args, startupinfo = opened[0]
        assert args[1:] == ["/select,", resp.json()["file"]]
        assert startupinfo.wShowWindow == 1
        assert resp.json()["file"].startswith(resp.json()["folder"])
        assert resp.json()["file"].endswith(".mp4")
        assert lj["output_sha256"] in resp.json()["file"]


def test_p4_sqlite_lock_retry_config_timeout_and_needs_review_closure(tmp_path, monkeypatch):
    import os

    from sqlalchemy.exc import OperationalError

    import shine.manual4.worker as m4_worker
    from shine.config import Settings
    from shine.manual4.worker import heartbeat_m4_worker, register_m4_worker

    timeout_val = Settings.from_env().comfy_render_timeout_seconds
    assert timeout_val >= 3600 or "SHINE_COMFY_RENDER_TIMEOUT_S" in os.environ

    app, _ = _setup_m4_client(tmp_path)
    mf = app.state.m4_session_factory

    # 1) Transient sqlite lock during register & heartbeat must retry instead of crashing
    register_m4_worker(mf, "m4-lock-test", status="IDLE")
    orig_begin = mf.begin
    calls = {"n": 0}

    def flaky_begin():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("UPDATE m4_workers ...", {}, Exception("database is locked"))
        return orig_begin()

    monkeypatch.setattr(m4_worker.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mf, "begin", flaky_begin)
    heartbeat_m4_worker(mf, "m4-lock-test", status="OFFLINE", current_run_id=None)
    assert calls["n"] == 2
    monkeypatch.setattr(mf, "begin", orig_begin)

    # If locked every attempt, heartbeat_m4_worker defers gracefully instead of crashing finally
    monkeypatch.setattr(
        mf,
        "begin",
        lambda: (_ for _ in ()).throw(OperationalError("UPDATE", {}, Exception("database is locked"))),
    )
    heartbeat_m4_worker(mf, "m4-lock-test", status="OFFLINE", current_run_id=None)
    monkeypatch.setattr(mf, "begin", orig_begin)

    # 2) mark_failed closes parent NEEDS_REVIEW run & cancels remaining QUEUED jobs
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        for idx, sh in enumerate(shots):
            client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": f"detailed_description:\nShot {idx + 1} reconcile closeout"},
            )
        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock"},
        ).json()["run"]
        j0_id = run["jobs"][0]["id"]
        with mf.begin() as mdb:
            r_row = mdb.get(M4ProductionRun, run["id"])
            r_row.status = "NEEDS_REVIEW"
            j0 = mdb.get(M4Job, j0_id)
            j0.status = "NEEDS_REVIEW"
            j0.failure_code = "M4_COMFY_SUBMISSION_OUTCOME_UNKNOWN"
            mdb.add(M4JobAttempt(job_id=j0.id, attempt_no=1, status="NEEDS_REVIEW", prompt_id="pid-abc-123"))

        rec = client.post(
            f"/api/v1/manual4/projects/{pid}/jobs/{j0_id}/reconcile",
            headers=LOCAL_ACTION_HEADERS,
            json={"decision": "mark_failed"},
        )
        assert rec.status_code == 200
        assert rec.json()["job"]["attempts"][0]["prompt_id"] == "pid-abc-123"
        closed_run = rec.json()["state"]["runs"][0]
        assert closed_run["status"] == "FAILED"
        assert closed_run["jobs"][0]["status"] == "FAILED"
        assert closed_run["jobs"][1]["status"] == "CANCELLED"

        # A cancellation stops queued work. Closing a review requires the job decision.
        run2 = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "idempotency_key": "cancel-review-test"},
        ).json()["run"]
        with mf.begin() as mdb:
            mdb.get(M4ProductionRun, run2["id"]).status = "NEEDS_REVIEW"
            mdb.get(M4Job, run2["jobs"][0]["id"]).status = "NEEDS_REVIEW"
        cancelled = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs/{run2['id']}/cancel",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["run"]["status"] == "NEEDS_REVIEW"
        assert [j["status"] for j in cancelled.json()["run"]["jobs"]] == ["NEEDS_REVIEW", "CANCELLED"]


def test_p4_h3_audio_contract_enforces_chinese_tags_and_silences_hallucinations(tmp_path):
    import re
    import shutil
    import subprocess
    from types import SimpleNamespace

    from shine.comfy.provider import ComfyUIRenderService
    from shine.foundation.h3_audio import (
        enforce_h3_render_audio_contract,
        ensure_h3_execution_prompt_contract,
        has_authorized_h3_speech,
        sanitize_h3_dialogue_text,
    )

    assert sanitize_h3_dialogue_text("“这就是……古地图上的遗迹，”") == "这就是，古地图上的遗迹"

    refs = [
        {"h3_label": "<Subject 1>", "image_slot": 1, "use_as": "image", "role_label": "林风", "entity_name": "林风"},
        {"h3_label": "<Picture 2>", "image_slot": 2, "use_as": "image", "role_label": "沙漠", "entity_name": "沙漠"},
    ]

    silent_prompt = "[Subject Definitions]\n<Subject 1>=林风, <Picture 2>=沙漠\n[Detailed Description]\n林风 walking."
    silent_enforced = ensure_h3_execution_prompt_contract(silent_prompt, references=refs, dialogue=[])
    assert "<Picture 1>" in silent_enforced
    assert "entirely non-vocal" in silent_enforced
    assert "non_diegetic_music:\nInstrumental only." in silent_enforced
    assert has_authorized_h3_speech(silent_enforced, dialogue=[]) is False

    spoken_prompt = "[Subject Definitions]\n<Subject 1>=林风, <Picture 2>=沙漠\n[Detailed Description]\n林风 speaking."
    spoken_enforced = ensure_h3_execution_prompt_contract(
        spoken_prompt,
        references=refs,
        dialogue=[{"speaker": "林风", "text": "“注意脚下……”"}],
    )
    assert "<d>[Chinese] 注意脚下</d>" in spoken_enforced
    assert "Every voice in this shot speaks Chinese." in spoken_enforced
    assert has_authorized_h3_speech(spoken_enforced, dialogue=[]) is True

    ffmpeg_exe = shutil.which("ffmpeg")
    if ffmpeg_exe:
        noisy_mp4 = tmp_path / "noisy.mp4"
        subprocess.run(
            [
                ffmpeg_exe, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=128x128:rate=24:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "2", "-ar", "48000",
                str(noisy_mp4),
            ],
            check=True,
        )
        raw_bytes = noisy_mp4.read_bytes()
        assert len(raw_bytes) > 4096

        # Dialogue-free shot must be silenced deterministically
        cleaned_bytes = enforce_h3_render_audio_contract(
            raw_bytes,
            prompt_text=silent_enforced,
            dialogue=[],
            ffmpeg_path=ffmpeg_exe,
        )
        cleaned_mp4 = tmp_path / "cleaned.mp4"
        cleaned_mp4.write_bytes(cleaned_bytes)
        vol = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(cleaned_mp4), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            check=False,
        )
        m_max = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vol.stderr)
        assert m_max is not None and float(m_max.group(1)) <= -60.0

        # Spoken shot with <d>[Chinese] ...</d> preserves real audio
        kept_bytes = enforce_h3_render_audio_contract(
            raw_bytes,
            prompt_text=spoken_enforced,
            dialogue=[],
            ffmpeg_path=ffmpeg_exe,
        )
        assert kept_bytes == raw_bytes

        # 7-stage ComfyUIRenderService.poll enforces silence on silent prompt recovered from history
        fake_client = SimpleNamespace(
            history=lambda pid: {
                pid: {
                    "prompt": [0, pid, {"31": {"inputs": {"prompt": silent_enforced}}}, {}, []],
                    "outputs": {"9": {"videos": [{"filename": "out.mp4", "subfolder": "", "type": "output"}]}},
                }
            },
            view=lambda *_a, **_kw: raw_bytes,
        )
        svc = ComfyUIRenderService(fake_client, tmp_path, ffmpeg_path=ffmpeg_exe)
        res = svc.poll("pid-silent-1")
        assert res.status == "completed" and res.content is not None
        svc_mp4 = tmp_path / "svc_cleaned.mp4"
        svc_mp4.write_bytes(res.content)
        vol2 = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(svc_mp4), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            check=False,
        )
        m_max2 = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vol2.stderr)
        assert m_max2 is not None and float(m_max2.group(1)) <= -60.0


def test_p4_last_frame_continuity_injects_picture_slot_alignment_and_syncs_storyboard(tmp_path):
    from types import SimpleNamespace

    from shine.foundation.h3 import ComfyH3Executor, H3ExecutionRequest, H3ReferenceInput
    from shine.foundation.h3_audio import ensure_h3_execution_prompt_contract
    from shine.manual4.comfy.h3_adapter import compile_m4_ref2va_workflow
    from shine.manual4.storage.files import sha256_bytes
    from shine.manual4.storage.models import M4StoryboardRevision

    # 1. Updating continuity_mode on Stage 3 syncs M4StoryboardRevision.payload so Stage 1 & 3 keep one truth
    app, data_dir = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id, s2_id = shots[0]["id"], shots[1]["id"]
        r_opt = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "last_frame"},
        )
        assert r_opt.status_code == 200
        with app.state.m4_session_factory() as mdb:
            conf = mdb.scalars(
                mdb.query(M4StoryboardRevision).statement.where(
                    M4StoryboardRevision.project_id == pid,
                    M4StoryboardRevision.status == "CONFIRMED",
                )
            ).first()
            assert conf is not None
            s2_payload = conf.payload["episodes"][0]["shots"][1]
            assert s2_payload["continuity_mode"] == "last_frame"

        # 2. Freeze prompts & verify run chains Shot 2 -> Shot 1, and single-shot retake on Shot 2 resolves Shot 1
        assert (
            client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": "detailed_description:\nShot 1 opening."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": "[Subject Definitions]\n<Subject 1>=林晚\n[Detailed Description]\nWalk forward."},
            ).status_code
            == 200
        )
        created = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock"},
        ).json()["run"]
        assert created["jobs"][1]["continuity_mode"] == "last_frame"
        assert created["jobs"][1]["previous_job_id"] == created["jobs"][0]["id"]

    # 3. Verify ensure_h3_execution_prompt_contract & ComfyH3Executor declare <Picture N> as 0.00s opening frame
    subj_png = tmp_path / "linwan.png"
    last_png = tmp_path / "c_prev.png"
    subj_png.write_bytes(_minimal_png(32, 32))
    last_png.write_bytes(_minimal_png(64, 64))

    refs = [
        {"use_as": "image", "role_label": "林晚", "entity_name": "林晚", "h3_label": "<Subject 1>", "image_slot": 1},
        {
            "use_as": "image",
            "family": "scene",
            "role_label": "last_frame_continuity",
            "entity_name": "last_frame_continuity",
            "h3_label": "<Picture 2>",
            "image_slot": 2,
            "frame_role": "first_frame",
        },
    ]
    raw_prompt = "[Subject Definitions]\n<Subject 1>=林晚\n[Detailed Description]\nLin Wan steps forward."
    contracted = ensure_h3_execution_prompt_contract(raw_prompt, references=refs, dialogue=[])
    assert "at 0.00 seconds into the target video, <Picture 2>" in contracted
    assert "<Picture 2> is the first_frame continuity reference" in contracted
    assert "<Picture 2> ([Shot 1] first_frame frame): fully_preserved" in contracted

    compiled = compile_m4_ref2va_workflow(accelerator_id="native20", image_count=2)
    object_info = {
        node["class_type"]: {"input": {"required": {}, "optional": {}}}
        for node in compiled.graph.values()
    }
    captured_graphs: list[dict] = []
    out_mp4 = make_mp4_fixture(duration_s=5.0, width=768, height=1344, fps=24)

    class _FakeComfy:
        def object_info(self):
            return object_info

        def upload_file(self, filename, _raw, **_kw):
            return {"name": filename, "subfolder": "shine"}

        def queue_prompt(self, graph, **_kw):
            captured_graphs.append(graph)
            return {"prompt_id": "pid-cont-1"}

        def history(self, pid=None):
            rec = {
                "prompt": [0, "pid-cont-1", captured_graphs[-1], {}, []],
                "outputs": {"57": {"videos": [{"filename": "cont.mp4", "subfolder": "", "type": "output"}]}},
            }
            return {"pid-cont-1": rec} if pid else {"pid-cont-1": rec}

        def queue(self):
            return {"queue_running": [], "queue_pending": []}

        def view(self, *_a, **_kw):
            return out_mp4

    _ = SimpleNamespace
    req = H3ExecutionRequest(
        prompt_text=raw_prompt,
        prompt_sha256=sha256_bytes(raw_prompt.encode()),
        duration_s=5.0,
        width=1344,
        height=768,
        seed=77,
        accelerator_id="native20",
        references=[
            H3ReferenceInput(
                family="image", path=subj_png, filename="linwan.png",
                content_type="image/png", sha256=sha256_bytes(subj_png.read_bytes()), role_label="林晚",
            ),
            H3ReferenceInput(
                family="image", path=last_png, filename="c_prev.png",
                content_type="image/png", sha256=sha256_bytes(last_png.read_bytes()),
                role_label="last_frame_continuity",
            ),
        ],
        reference_manifest=refs,
        normalize_audio_prompt=True,
    )
    receipt = ComfyH3Executor().execute(_FakeComfy(), req)
    assert receipt.status == "completed"
    submitted_prompt = captured_graphs[0]["31"]["inputs"]["prompt"]
    assert captured_graphs[0]["40"]["inputs"]["image"] == "shine/linwan.png"
    assert captured_graphs[0]["41"]["inputs"]["image"] == "shine/c_prev.png"
    assert "at 0.00 seconds into the target video, <Picture 2>" in submitted_prompt
    assert "<Picture 2> ([Shot 1] first_frame frame): fully_preserved" in submitted_prompt



def test_p4_opening_frame_binding_freezes_only_on_independent_ref2va(tmp_path):
    from shine.manual4.storage.models import M4ExecutionSnapshot

    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        stage = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        current = [shot for episode in stage["episodes"] for shot in episode["shots"]]
        assert [shot["id"] for shot in current] == [shot["id"] for shot in shots]
        for idx, shot in enumerate(current):
            role_id = next(ref["asset_version_id"] for ref in shot["reference_manifest"] if ref["use_as"] == "image")
            options = client.put(
                f"/api/v1/manual4/projects/{pid}/shots/{shot['id']}/render-options",
                headers=LOCAL_ACTION_HEADERS,
                json={
                    "continuity_mode": "last_frame" if idx else "cut",
                    "generation_mode_override": "Ref2VA",
                    "frame_roles": {role_id: "first_frame"},
                },
            )
            assert options.status_code == 200, options.text
            frozen = client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{shot['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": "[Subject Definitions]\\n<Subject 1>=林晚\\n[Detailed Description]\\nLook ahead."},
            )
            assert frozen.status_code == 200, frozen.text
        created = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock"},
        )
        assert created.status_code in {200, 201}, created.text
        with app.state.m4_session_factory() as db:
            row = db.get(M4ProductionRun, created.json()["run"]["id"])
            assert row is not None
            snap = db.get(M4ExecutionSnapshot, row.execution_snapshot_id)
            assert snap is not None
            first, continuation = snap.items_json
            assert first["first_frame_guide_slot"] == 1
            assert first["frame_roles"]
            assert "first_frame_guide_slot" not in continuation
            assert continuation["frame_roles"]
            assert continuation["latent_hold_frames"] == 39


def test_p4_batch_freeze_prompts_survives_concurrent_worker_heartbeat(tmp_path):
    import threading
    import time

    from shine.manual4.worker import heartbeat_m4_worker, register_m4_worker

    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id, s2_id = shots[0]["id"], shots[1]["id"]
        register_m4_worker(app.state.m4_session_factory, "w-concurrent-hb", status="IDLE")

        stop = threading.Event()
        hb_errors: list[Exception] = []

        def _spam_heartbeats() -> None:
            while not stop.is_set():
                try:
                    heartbeat_m4_worker(app.state.m4_session_factory, "w-concurrent-hb", status="IDLE")
                except Exception as exc:
                    hb_errors.append(exc)
                time.sleep(0.002)

        t = threading.Thread(target=_spam_heartbeats, daemon=True)
        t.start()
        try:
            for idx in range(10):
                resp = client.post(
                    f"/api/v1/manual4/projects/{pid}/prompts/batch-freeze",
                    headers=LOCAL_ACTION_HEADERS,
                    json={
                        "items": [
                            {"shot_id": s1_id, "prompt_text": f"detailed_description:\nShot 1 round {idx}"},
                            {"shot_id": s2_id, "prompt_text": f"detailed_description:\nShot 2 round {idx}"},
                        ]
                    },
                )
                assert resp.status_code == 200, resp.text
                assert resp.json()["frozen_shot_ids"] == [s1_id, s2_id]
        finally:
            stop.set()
            t.join(timeout=5)
        assert hb_errors == []


def test_p4_narrator_contract_convergence_freeze_and_legacy_refreeze(tmp_path):
    """Bug 1: single narrator adjudicator + visible freeze contract + no silent rewrite of old frozen prompts."""
    import hashlib

    from shine.foundation.h3_audio import ensure_h3_execution_prompt_contract, narrator_sentence
    from shine.manual4.h3 import spec_review as m4_spec_review
    from shine.manual4.storage.models import M4AuditEvent, M4ManualPromptRevision, M4Shot

    # Single source of truth: mirrored narrator vocabulary & helper are removed from manual4.
    assert not hasattr(m4_spec_review, "NARRATOR_SPEAKER_NAMES")
    assert not hasattr(m4_spec_review, "_is_narrator")

    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        s1_id, s2_id = shots[0]["id"], shots[1]["id"]

        # s1 has narrator with parenthetical voice description; s2 has on-screen character with voice description.
        with app.state.m4_session_factory.begin() as mdb:
            mdb.get(M4Shot, s1_id).dialogue = [
                {"speaker": "旁白（男声，沉稳，叙述调，音量中）", "text": "那年秋天的校园很安静。"}
            ]
            mdb.get(M4Shot, s2_id).dialogue = [
                {"speaker": "林晚（普通话，年轻女声，轻声）", "text": "前面就是电教楼。"}
            ]

        # 1. Draft review flags H3_NARRATOR; preview visibly includes narrator_sentence().
        draft_text_s1 = "detailed_description:\n<Subject 1> walks quietly down the hallway."
        draft_s1 = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": draft_text_s1, "operation": "save"},
        )
        assert draft_s1.status_code == 200, draft_s1.text
        assert "H3_NARRATOR" in {w["code"] for w in draft_s1.json()["prompt"]["warnings"]}

        preview_s1 = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": draft_text_s1, "operation": "preview"},
        )
        assert preview_s1.status_code == 200, preview_s1.text
        assert narrator_sentence() in preview_s1.json()["preview"]["prompt_text"]

        # 2. Freeze s1 -> narrator_sentence() lands in frozen prompt_text, prompt_sha256, and audit event.
        frozen_s1 = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": draft_text_s1},
        )
        assert frozen_s1.status_code == 200, frozen_s1.text
        p1 = frozen_s1.json()["prompt"]
        assert narrator_sentence() in p1["prompt_text"]
        assert p1["prompt_sha256"] == hashlib.sha256(p1["prompt_text"].encode("utf-8")).hexdigest()
        assert "H3_NARRATOR" not in {w["code"] for w in p1["warnings"]}

        # 3. Freeze s2 (non-narrator) -> text stays byte-for-byte unchanged.
        draft_text_s2 = "detailed_description:\n<Subject 1> points toward the teaching building."
        frozen_s2 = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": draft_text_s2},
        )
        assert frozen_s2.status_code == 200, frozen_s2.text
        p2 = frozen_s2.json()["prompt"]
        assert p2["prompt_text"] == draft_text_s2
        assert narrator_sentence() not in p2["prompt_text"]
        assert p2["prompt_sha256"] == hashlib.sha256(draft_text_s2.encode("utf-8")).hexdigest()

        with app.state.m4_session_factory() as mdb:
            ev1 = mdb.scalar(
                select(M4AuditEvent).where(
                    M4AuditEvent.event_type == "M4_PROMPT_FROZEN",
                    M4AuditEvent.entity_id == p1["id"],
                )
            )
            ev2 = mdb.scalar(
                select(M4AuditEvent).where(
                    M4AuditEvent.event_type == "M4_PROMPT_FROZEN",
                    M4AuditEvent.entity_id == p2["id"],
                )
            )
            assert ev1 is not None and ev1.payload["narrator_contract_appended"] is True
            assert ev2 is not None and ev2.payload["narrator_contract_appended"] is False

        # 4. Simulate historical already-frozen prompt missing narrator_sentence():
        #    MUST NOT be silently rewritten; run creation refuses with M4_NARRATOR_CONTRACT_REQUIRED,
        #    and re-freezing supersedes the old revision without mutating its historical bytes.
        legacy_text = "detailed_description:\nLegacy frozen prompt without narrator sentence."
        legacy_sha = hashlib.sha256(legacy_text.encode("utf-8")).hexdigest()
        with app.state.m4_session_factory.begin() as mdb:
            row = mdb.get(M4ManualPromptRevision, p1["id"])
            row.prompt_text = legacy_text
            row.prompt_sha256 = legacy_sha

        state_before = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1_state = next(s for s in state_before["episodes"][0]["shots"] if s["id"] == s1_id)
        assert s1_state["prompt_valid_for_run"] is False
        assert s1_state["prompt_invalid_reason"] == "M4_NARRATOR_CONTRACT_REQUIRED"
        assert s1_state["frozen_prompt"]["prompt_text"] == legacy_text
        assert s1_state["frozen_prompt"]["prompt_sha256"] == legacy_sha

        blocked = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5},
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"]["code"] == "M4_MANUAL_PROMPT_INVALIDATED"
        assert blocked.json()["detail"]["reason"] == "M4_NARRATOR_CONTRACT_REQUIRED"

        # Re-freezing resolves cleanly while preserving old revision history.
        refrozen = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": legacy_text},
        )
        assert refrozen.status_code == 200, refrozen.text
        p1_new = refrozen.json()["prompt"]
        assert p1_new["revision"] == p1["revision"] + 1
        assert narrator_sentence() in p1_new["prompt_text"]
        assert p1_new["prompt_sha256"] != legacy_sha
        with app.state.m4_session_factory() as mdb:
            old_row = mdb.get(M4ManualPromptRevision, p1["id"])
            assert old_row.status == "SUPERSEDED"
            assert old_row.prompt_text == legacy_text
            assert old_row.prompt_sha256 == legacy_sha

        # 5. Execution prompt contract maps narrator speaker to off-screen narrator, never <Subject 1>.
        enforced = ensure_h3_execution_prompt_contract(
            p1_new["prompt_text"],
            references=[{"use_as": "image", "h3_label": "<Subject 1>", "role_label": "林晚", "image_slot": 1}],
            dialogue=[{"speaker": "旁白（男声，沉稳，叙述调，音量中）", "text": "那年秋天的校园很安静。"}],
            project_language="Chinese",
        )
        expected_line = (
            "An off-screen narrator (S1) says in Mandarin Chinese: "
            "<d>[Chinese] 那年秋天的校园很安静。</d>"
        )
        assert expected_line in enforced
        assert "<Subject 1> (S1) says" not in enforced
