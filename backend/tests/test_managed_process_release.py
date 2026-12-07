"""Closing the workbench closes the backends it started.

ComfyUI and the local reviewers belong to this installation: they are started
by it and they must not outlive it.  A renderer that survives the stack keeps
the model resident in GPU memory and blocks the next run, so the workbench
needs one action that releases it — and that action may only ever touch a
process whose ownership is proven.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from shine.comfyops import renderer_release as release
from shine.comfyops.models import ResourceLease
from shine.models import AppSetting, Job, utcnow

JOB_NAME = "Local\\ShineHandoff-" + "a" * 32


def _record(db, *, stage="RUNNING", instance_id="renderer-1", lease_id=None, pid=4242, port=8188):
    db.add(AppSetting(key=f"renderer-startup:{instance_id}", value={
        "stage": stage,
        "instance_id": instance_id,
        "lease_id": lease_id,
        "port": port,
        "process": {"pid": pid, "birth": "12345", "job_name": JOB_NAME},
        "recorded_at": "2026-11-04T00:00:00",
    }))
    db.flush()


def _lease(db, *, owner="h3:job-1", status="ACTIVE"):
    lease = ResourceLease(
        owner=owner, budget_mb=16384, exclusive=True, priority=100, status=status,
        expires_at=utcnow(),
    )
    db.add(lease)
    db.flush()
    return lease


def _owned(monkeypatch, *, alive=True, owned=True, members=1, port_busy=True):
    physical = {"alive": alive, "owned": owned, "members": members, "port_busy": port_busy}
    monkeypatch.setattr(release, "process_identity", lambda pid: "12345" if physical["alive"] else None)
    monkeypatch.setattr(release, "inspect_named_group", lambda name, pid, birth: physical["owned"])
    monkeypatch.setattr(release, "named_group_active_processes", lambda name: physical["members"])
    monkeypatch.setattr(
        release, "windows_port_listeners",
        lambda port: [("127.0.0.1", 4242)] if physical["port_busy"] else [],
    )
    return physical


def test_a_renderer_that_is_provably_gone_is_recorded_stopped_and_its_lease_released(api, monkeypatch):
    client, factory, _settings = api
    _owned(monkeypatch, alive=False, owned=False, members=0, port_busy=False)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["stopped"][0]["outcome"] == "released"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        record = db.get(AppSetting, "renderer-startup:renderer-1")
        assert record.value["stage"] == "STOPPED"


def test_a_renderer_that_serves_a_running_attempt_is_never_stopped(api, monkeypatch):
    from tests.conftest import create_job, create_project, create_shot, freeze_style

    client, factory, _settings = api
    _owned(monkeypatch)
    project_id = create_project(client)
    style = freeze_style(client, project_id)
    shot = create_shot(client, project_id, style["id"])
    job = create_job(client, project_id, shot["id"])
    with factory.begin() as db:
        row = db.get(Job, job["id"])
        row.status = "RUNNING"
        lease = _lease(db, owner="h3:" + job["id"])
        _record(db, lease_id=lease.id)
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["refused"][0]["outcome"] == "busy"
    assert report["stopped"] == []


def test_an_owned_renderer_is_stopped_and_its_lease_released(api, monkeypatch):
    client, factory, _settings = api
    physical = _owned(monkeypatch)
    terminated: list[str] = []

    def terminate(name, *, timeout=10):
        terminated.append(name)
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0, "total_processes": 3}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert terminated == [JOB_NAME]
    assert report["stopped"][0]["outcome"] == "stopped"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        assert db.get(AppSetting, "renderer-startup:renderer-1").value["stage"] == "STOPPED"


@pytest.mark.parametrize("owned", [True, False])
def test_explicit_interrupt_stops_owned_active_renderer_but_preserves_submission(api, monkeypatch, owned):
    from shine.models import JobAttempt
    from tests.conftest import create_job, create_project, create_shot, freeze_style

    client, factory, _settings = api
    physical = _owned(monkeypatch, owned=owned)
    project = create_project(client)
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id = create_job(client, project, shot["id"])["id"]
    with factory.begin() as db:
        job = db.get(Job, job_id)
        job.status, job.provider_job_id = "RUNNING", "ack-preserved"
        frozen_request = job.request
        attempt = JobAttempt(job_id=job_id, attempt_no=1, request_fingerprint="a" * 64,
                             status="RUNNING", provider_job_id="ack-preserved", prompt_graph_sha256="b" * 64,
                             lease_owner="stopped-worker", lease_expires_at=utcnow())
        db.add(attempt)
        lease = _lease(db, owner="h3:" + job_id)
        _record(db, lease_id=lease.id)
        lease_id, attempt_id = lease.id, attempt.id

    def terminate(name, **kwargs):
        assert owned
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    report = release.release_managed_processes_guarded(
        factory, actor="local-user", reason="manual-stop", interrupt=True,
    )
    assert bool(report["stopped"]) is owned
    assert bool(report["refused"]) is not owned
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == ("RECONCILE_REQUIRED" if owned else "ACTIVE")
        assert db.get(Job, job_id).request == frozen_request
        assert db.get(Job, job_id).provider_job_id == "ack-preserved"
        assert db.get(JobAttempt, attempt_id).prompt_graph_sha256 == "b" * 64
        assert db.get(JobAttempt, attempt_id).provider_job_id == "ack-preserved"


def test_a_process_without_proven_ownership_is_never_touched(api, monkeypatch):
    client, factory, _settings = api
    _owned(monkeypatch, alive=True, owned=False, members=1)
    monkeypatch.setattr(
        release, "terminate_named_group",
        lambda name, *, timeout=10: pytest.fail("an unproven process must never be terminated"),
    )
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["refused"][0]["outcome"] == "unverified"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "ACTIVE"


def test_the_workbench_reports_the_managed_processes_it_owns(api, monkeypatch):
    client, factory, _settings = api
    _owned(monkeypatch)
    with factory.begin() as db:
        _record(db)
    response = client.get("/api/v1/setup/managed-processes")
    assert response.status_code == 200, response.text
    rows = response.json()["processes"]
    assert rows[0]["kind"] == "renderer"
    assert rows[0]["state"] == "RUNNING"


def test_the_operator_can_release_the_backends_from_the_workbench(api, monkeypatch):
    client, factory, _settings = api
    physical = _owned(monkeypatch)

    def terminate(name, *, timeout=10):
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0, "total_processes": 1}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    response = client.post("/api/v1/setup/managed-processes/release", json={},
                           headers={"X-Shine-Local-Action": "1"})
    assert response.status_code == 200, response.text
    assert response.json()["stopped"][0]["outcome"] == "stopped"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"


def test_the_residual_cleanup_refuses_while_the_stack_still_runs(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import release_residual_backends as cleanup  # noqa: PLC0415

    data_dir = tmp_path / "data"
    (data_dir / "run").mkdir(parents=True)
    monkeypatch.setattr(cleanup, "_stack_is_running", lambda _data_dir: True)
    report = cleanup.release_residual_backends(data_dir)
    assert report["errors"]
    assert report["managed"]["stopped"] == []


def test_an_interrupted_startup_keeps_the_identity_it_needs_to_be_released(api, monkeypatch):
    """A reconciliation that drops the process identity strands the lease.

    The record is the only proof that this installation owns the process.  A
    reconciliation that rewrites it without that proof leaves the renderer
    unstoppable and the lease unreleasable.
    """
    from shine.comfyops import handoff_startup

    client, factory, _settings = api
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, stage="LISTENING", lease_id=lease.id)
        row = db.get(AppSetting, "renderer-startup:renderer-1")
        row.value = {**row.value, "owner_pid": 999999, "owner_birth": "1"}
    monkeypatch.setattr(handoff_startup, "process_identity", lambda pid: None)
    monkeypatch.setattr(handoff_startup, "inspect_named_group", lambda name, pid, birth: False)
    findings = handoff_startup.reconcile_managed_startups(factory, None, terminate=lambda name: {})
    assert findings and findings[0]["action"] == "already_exited"
    with factory() as db:
        value = db.get(AppSetting, "renderer-startup:renderer-1").value
        assert value["stage"] == "RECONCILE_REQUIRED"
        assert value["process"]["pid"] == 4242
        assert value["process"]["job_name"] == JOB_NAME
        assert value["lease_id"]
        assert value["port"] == 8188


def test_an_interrupted_startup_without_worker_identity_is_not_reconciled(api, monkeypatch):
    from shine.comfyops import handoff_startup

    _, factory, _ = api
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, stage="LISTENING", lease_id=lease.id)
    monkeypatch.setattr(handoff_startup, "process_identity", lambda pid: None)
    assert handoff_startup.reconcile_managed_startups(
        factory, None, terminate=lambda name: pytest.fail("unverified worker"),
    ) == []
    with factory() as db:
        assert db.get(AppSetting, "renderer-startup:renderer-1").value["stage"] == "LISTENING"


def test_an_uncertain_startup_is_released_once_the_renderer_is_provably_gone(api, monkeypatch):
    """An uncertain event is still judged by the physical facts.

    A lease may only be released when the renderer is provably gone, and a
    record that lost its identity is exactly the case that used to strand it.
    """
    client, factory, _settings = api
    _owned(monkeypatch, alive=False, owned=False, members=0, port_busy=False)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, stage="RECONCILE_REQUIRED", lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["stopped"][0]["outcome"] == "released"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        assert db.get(AppSetting, "renderer-startup:renderer-1").value["stage"] == "STOPPED"


def test_a_released_startup_is_not_reconciled_again(api, monkeypatch):
    """A released record states that its process is gone; nothing may revive it."""
    from shine.comfyops import handoff_startup

    client, factory, _settings = api
    _owned(monkeypatch)
    with factory.begin() as db:
        _record(db, stage="STOPPED")
    monkeypatch.setattr(handoff_startup, "process_identity", lambda pid: "12345")
    findings = handoff_startup.reconcile_managed_startups(factory, None, terminate=lambda name: {})
    assert findings == []


def test_an_orphan_h3_lease_without_any_startup_record_is_released_by_conservative_proof(api, monkeypatch):
    """A worker that died before writing its startup journal must not deadlock the GPU.

    The lease has no record to match, so the orphan proof applies: a dead job,
    no live recorded renderer process or owned group anywhere, and a free
    managed port release the ledger entry.  Nothing is resubmitted.
    """
    from shine.comfyops import handoff_startup
    from shine.comfyops.models import ComfyInstance

    client, factory, _settings = api
    monkeypatch.setattr(handoff_startup, "process_identity", lambda pid: None)
    monkeypatch.setattr(handoff_startup, "named_group_active_processes", lambda name: 0)
    monkeypatch.setattr(handoff_startup, "windows_port_listeners", lambda port: [])
    with factory.begin() as db:
        db.add(ComfyInstance(payload={"name": "shine-h3", "port": 8188, "managed": True},
                             sha256="x" * 64, status="STOPPED"))
        lease = ResourceLease(owner="h3:missing-job", budget_mb=16384, exclusive=True,
                              priority=100, status="RECONCILE_REQUIRED", expires_at=utcnow())
        db.add(lease)
        db.flush()
        lease_id = lease.id
    findings = handoff_startup.reconcile_dead_renderer_leases(factory)
    assert findings and findings[0]["action"] == "released"
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"


def test_an_orphan_lease_is_kept_when_any_recorded_renderer_is_still_alive(api, monkeypatch):
    """One live recorded renderer — even for another lease — blocks the orphan release."""
    from shine.comfyops import handoff_startup

    client, factory, _settings = api
    monkeypatch.setattr(handoff_startup, "process_identity", lambda pid: "12345")
    monkeypatch.setattr(handoff_startup, "named_group_active_processes", lambda name: 0)
    monkeypatch.setattr(handoff_startup, "windows_port_listeners", lambda port: [])
    with factory.begin() as db:
        # A startup record for an unrelated instance whose process is alive.
        db.add(AppSetting(key="renderer-startup:other", value={
            "stage": "RUNNING", "instance_id": "other", "lease_id": None,
            "port": 8199, "process": {"pid": 999, "birth": "12345", "job_name": JOB_NAME},
            "recorded_at": "2026-11-04T00:00:00",
        }))
        lease = ResourceLease(owner="h3:missing-job", budget_mb=16384, exclusive=True,
                              priority=100, status="RECONCILE_REQUIRED", expires_at=utcnow())
        db.add(lease)
        db.flush()
        lease_id = lease.id
    findings = handoff_startup.reconcile_dead_renderer_leases(factory)
    assert findings == []
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RECONCILE_REQUIRED"


@pytest.mark.parametrize("external_marker", [None, "graph", "ack", "activation"])
def test_failed_pre_submit_attempt_is_reconciled_only_without_external_markers(api, monkeypatch, external_marker):
    from datetime import timedelta

    from shine.comfyops import handoff_startup
    from shine.models import Job, JobAttempt
    from tests.conftest import create_job, create_project, create_shot, freeze_style

    client, factory, settings = api
    project = create_project(client)
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id = create_job(client, project, shot["id"])["id"]
    monkeypatch.setattr(handoff_startup, "windows_port_listeners", lambda port: [])
    with factory.begin() as db:
        job = db.get(Job, job_id)
        job.provider = "comfyui"
        job.status = "REPAIR_PENDING"
        job.failure_code = "STRATEGY_RENDERER_OBJECT_INFO_UNAVAILABLE"
        lease = ResourceLease(owner="h3:" + job_id, budget_mb=16384, exclusive=True,
                              status="RECONCILE_REQUIRED", priority=100,
                              expires_at=utcnow() - timedelta(seconds=60))
        attempt = JobAttempt(job_id=job_id, attempt_no=1, request_fingerprint="a" * 64,
                             status="FAILED", lease_owner="dead-worker", lease_expires_at=utcnow(),
                             failure_code=job.failure_code)
        if external_marker == "graph":
            attempt.prompt_graph_sha256 = "b" * 64
        if external_marker == "ack":
            attempt.submit_ack_at = utcnow()
        db.add_all([lease, attempt])
        db.flush()
        lease_id = lease.id
        if external_marker == "activation":
            db.add(AppSetting(key="renderer-activation:" + attempt.id, value={"stage": "INTENT"}))
    handoff_startup.reconcile_dead_renderer_leases(factory, settings)
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == ("RELEASED" if external_marker is None
                                                         else "RECONCILE_REQUIRED")
        assert db.get(Job, job_id).status == "REPAIR_PENDING"


def _agent_orphan(factory, *, expires_at=None):
    from datetime import timedelta

    with factory.begin() as db:
        lease = ResourceLease(owner="agent:" + "d" * 32, budget_mb=1, exclusive=True,
                              priority=10, status="RECONCILE_REQUIRED",
                              expires_at=expires_at or (utcnow() - timedelta(seconds=60)))
        db.add(lease)
        db.flush()
        return lease.id


def test_an_orphan_agent_text_lease_no_longer_deadlocks_the_gpu_ledger(api):
    """The production failure: a workbench killed during a remote text call.

    An ``agent:`` slot owns no renderer, so no startup journal ever matches it
    and the renderer proof can never run.  Its lease stayed
    ``RECONCILE_REQUIRED`` forever and one such row blocks every later
    admission, so the whole ledger refused all work with ``GPU_BUSY_RETRY_OR_QUEUE``.
    A remote-only text configuration has nothing resident to unload, so the
    orphan is released and a fresh admission succeeds again.
    """
    from shine.comfyops import handoff_startup
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.models import AuditEvent, ProviderProfile

    client, factory, _settings = api
    with factory.begin() as db:
        db.add(ProviderProfile(name="remote-text", kind="openai_compatible",
                               base_url="https://api.minimax.cn/v1", model="MiniMax-M3.1-flash",
                               enabled=True))
    lease_id = _agent_orphan(factory)

    findings = handoff_startup.reconcile_dead_renderer_leases(factory)

    assert [f["lease_id"] for f in findings] == [lease_id]
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        audit = db.scalars(select(AuditEvent).where(
            AuditEvent.event_type == "RESOURCE_ORPHAN_AGENT_LEASE_RELEASED")).one()
        assert audit.entity_type == "resource_lease" and audit.entity_id == lease_id
        assert audit.payload["resubmitted"] is False
    # The deadlock is gone: a later serial model stage is admitted again.
    with factory.begin() as db:
        fresh = ResourceScheduler().enqueue(db, "agent:" + "e" * 32, 1, True, 10).id
    with factory() as db:
        assert ResourceScheduler().admit(db, fresh) is True


def test_an_orphan_agent_lease_stays_blocked_when_a_local_text_model_cannot_confirm_unload(api, monkeypatch):
    """A loopback text runtime that will not confirm its unload is uncertainty."""
    from shine.comfyops import handoff_startup
    from shine.llm import lifecycle
    from shine.llm.gateway import LLMGateway
    from shine.models import ProviderProfile

    client, factory, _settings = api
    with factory.begin() as db:
        db.add(ProviderProfile(name="local-text", kind="openai_compatible",
                               base_url="http://127.0.0.1:11434/v1", model="local", enabled=True))
    lease_id = _agent_orphan(factory)
    monkeypatch.setattr(LLMGateway, "config_for", lambda self, profile, **kw: object())
    monkeypatch.setattr(lifecycle, "release_text_model",
                        lambda config: (_ for _ in ()).throw(ValueError("LOCAL_LLM_RELEASE_UNCONFIRMED")))

    assert handoff_startup.reconcile_dead_renderer_leases(factory) == []
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RECONCILE_REQUIRED"


def test_a_local_text_model_that_confirms_its_unload_releases_the_orphan_agent_lease(api, monkeypatch):
    """The proof is the slot's own declared protocol, so a confirmed unload releases."""
    from shine.comfyops import handoff_startup
    from shine.llm import lifecycle
    from shine.llm.gateway import LLMGateway
    from shine.models import ProviderProfile

    client, factory, _settings = api
    with factory.begin() as db:
        db.add(ProviderProfile(name="local-text", kind="openai_compatible",
                               base_url="http://127.0.0.1:11434/v1", model="local", enabled=True))
    lease_id = _agent_orphan(factory)
    calls = []
    monkeypatch.setattr(LLMGateway, "config_for", lambda self, profile, **kw: object())
    monkeypatch.setattr(lifecycle, "release_text_model", lambda config: calls.append(config))

    findings = handoff_startup.reconcile_dead_renderer_leases(factory)

    assert [f["lease_id"] for f in findings] == [lease_id] and len(calls) == 1
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"


def test_a_live_agent_lease_is_never_released_by_the_orphan_proof(api):
    """An unexpired lease may still have its owner inside the call."""
    from datetime import timedelta

    from shine.comfyops import handoff_startup
    from shine.models import ProviderProfile

    client, factory, _settings = api
    with factory.begin() as db:
        db.add(ProviderProfile(name="remote-text", kind="openai_compatible",
                               base_url="https://api.minimax.cn/v1", model="m", enabled=True))
    lease_id = _agent_orphan(factory, expires_at=utcnow() + timedelta(seconds=60))

    assert handoff_startup.reconcile_dead_renderer_leases(factory) == []
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RECONCILE_REQUIRED"


def test_an_already_stopped_renderer_still_repairs_its_instance_row(api, monkeypatch):
    """The image runtime keeps its process in the startup record, not on the
    shared row, so a stopped renderer leaves no mark to match.  The release
    path must still write the instance row back to STOPPED -- otherwise the
    row stays RUNNING_PENDING_HEALTH forever and every later start is refused
    with IMAGE_RENDERER_INSTANCE_NOT_STOPPED (the live stack hit exactly this
    after a restart while the image renderer was idle-stopped)."""
    from shine.comfy.workflow import graph_hash
    from shine.comfyops.models import ComfyInstance

    client, factory, _settings = api
    _owned(monkeypatch, alive=False, port_busy=False)
    with factory.begin() as db:
        payload = {"managed": True, "adopted": True, "port": 8188, "process": None}
        db.add(ComfyInstance(id="image-inst", status="RUNNING_PENDING_HEALTH",
                             payload=payload, sha256=graph_hash(payload)))
        db.add(AppSetting(key="renderer-startup:image:image-inst", value={
            "stage": "STOPPED", "instance_id": "image-inst", "lease_id": None,
            "port": 8188, "process": {"pid": 4242, "birth": "12345", "job_name": JOB_NAME},
            "recorded_at": "2026-11-04T00:00:00",
        }))
    response = client.post("/api/v1/setup/managed-processes/release", json={},
                           headers={"X-Shine-Local-Action": "1"})
    assert response.status_code == 200, response.text
    assert response.json()["stopped"][0]["outcome"] == "already_stopped"
    with factory() as db:
        assert db.get(ComfyInstance, "image-inst").status == "STOPPED"


def test_stop_image_renderer_on_an_already_stopped_record_repairs_the_row(api):
    from shine.comfy.workflow import graph_hash
    from shine.comfyops.image_renderer import stop_image_renderer
    from shine.comfyops.models import ComfyInstance

    client, factory, settings = api
    with factory.begin() as db:
        payload = {"managed": True, "port": 8188, "process": None}
        db.add(ComfyInstance(id="image-inst", status="RUNNING_PENDING_HEALTH",
                             payload=payload, sha256=graph_hash(payload)))
        db.add(AppSetting(key="renderer-startup:image:image-inst", value={
            "stage": "STOPPED", "instance_id": "image-inst", "lease_id": None,
            "port": 8188, "process": {"pid": 4242, "birth": "12345", "job_name": JOB_NAME},
            "recorded_at": "2026-11-04T00:00:00",
        }))
    result = stop_image_renderer(factory, settings, instance_id="image-inst", actor="local-user")
    assert result["outcome"] == "already_stopped"
    with factory() as db:
        assert db.get(ComfyInstance, "image-inst").status == "STOPPED"


def _restarted_handoff_fixture(api, monkeypatch, *, submit_intent=False, expired_before_claim=False):
    from uuid import uuid4

    from shine.comfy.workflow import graph_hash
    from shine.comfyops.models import ComfyInstance
    from shine.models import AuditEvent, JobAttempt
    from tests.conftest import create_job, create_project, create_shot, freeze_style

    client, factory, _settings = api
    project_id = create_project(client, "handoff restart release")
    style = freeze_style(client, project_id)
    shot = create_shot(client, project_id, style["id"])
    prior_job = create_job(client, project_id, shot["id"])
    # The previous job is finished before the next one starts: a shot that is
    # still being produced belongs to that production (R05).
    with factory.begin() as db:
        db.get(Job, prior_job["id"]).status = "PASSED"
    blocked_job = create_job(client, project_id, shot["id"])
    old_attempt_id = str(uuid4())
    instance_id = "renderer-restarted"
    old_lease_id = None
    new_lease_id = None
    old_process = {"pid": 4242, "birth": "12345", "job_name": JOB_NAME}
    restarted_process = {"pid": 4343, "birth": "67890", "job_name": JOB_NAME.replace("a" * 32, "b" * 32)}
    installation = {"id": "installation-1", "sha256": "c" * 64, "attempt_id": "install-attempt-1"}
    startup_id = "startup-id-1"
    current_payload = {
        "managed": True,
        "is_mock": False,
        "url": "http://127.0.0.1:8188",
        "port": 8188,
        "process": restarted_process,
        "startup_id": startup_id,
        "installation": installation,
    }
    restarted_sha256 = graph_hash(current_payload)
    worker_pid = 7000
    worker_birth = "worker-birth-1"
    physical = {"alive": True, "members": 1, "port_busy": True}

    def identity(pid):
        if pid == restarted_process["pid"]:
            return restarted_process["birth"] if physical["alive"] else None
        if pid == old_process["pid"]:
            return None
        return None

    monkeypatch.setattr(release, "process_identity", identity)
    monkeypatch.setattr(release, "inspect_named_group", lambda name, pid, birth: name == restarted_process["job_name"])
    monkeypatch.setattr(release, "named_group_active_processes", lambda _name: physical["members"])
    monkeypatch.setattr(release, "windows_port_listeners",
                        lambda _port: [("127.0.0.1", restarted_process["pid"])] if physical["port_busy"] else [])

    with factory.begin() as db:
        prior = db.get(Job, prior_job["id"])
        prior.provider = "comfyui"
        prior.status = "PASSED"
        target = db.get(Job, blocked_job["id"])
        target.provider = "comfyui"
        target.status = "NEEDS_REVIEW"
        target.failure_code = "PENDING_WORKFLOW_MAPPING"
        target.lease_owner = None
        target.lease_expires_at = None
        old_lease = _lease(db, owner="h3:" + prior.id, status="RELEASED")
        new_lease = _lease(db, owner="h3:" + target.id, status="RECONCILE_REQUIRED")
        old_lease_id, new_lease_id = old_lease.id, new_lease.id
        if not expired_before_claim:
            db.add(JobAttempt(
                job_id=target.id,
                attempt_no=1,
                request_fingerprint="f" * 64,
                status="FAILED",
                failure_code="PENDING_WORKFLOW_MAPPING",
                lease_owner="worker-1",
                lease_expires_at=utcnow(),
            ))
        db.add(AppSetting(key="renderer-startup:" + instance_id, value={
            "stage": "RUNNING",
            "instance_id": instance_id,
            "startup_id": startup_id,
            "lease_id": old_lease.id,
            "instance_sha256": "d" * 64,
            "installation": installation,
            "port": 8188,
            "process": old_process,
            "recorded_at": "2026-11-07T00:00:00",
        }))
        db.add(ComfyInstance(id=instance_id, payload=current_payload, sha256=restarted_sha256,
                             status="RUNNING_PENDING_HEALTH"))
        db.add(AppSetting(key="handoff:" + old_attempt_id, value={
            "stage": "RESTARTED",
            "job_id": prior.id,
            "attempt_id": old_attempt_id,
            "resource_id": old_lease.id,
            "instance_id": instance_id,
            "instance_sha256": "d" * 64,
            "restarted_instance_sha256": restarted_sha256,
            "process": old_process,
            "worker_pid": worker_pid,
            "worker_birth": worker_birth,
            "evidence": {
                "STOPPED": {"pid": old_process["pid"], "active_processes": 0},
                "RESTARTED": {"process": restarted_process},
            },
        }))
        db.add(AppSetting(key="handoff-reservation:" + target.id, value={
            "stage": "RESERVED" if expired_before_claim else "RECONCILE_REQUIRED",
            "reason": None if expired_before_claim else "MANAGED_RUN_INCOMPLETE",
            "old_job_id": prior.id,
            "old_attempt_id": old_attempt_id,
            "old_lease_id": old_lease.id,
            "job_id": target.id,
            "lease_id": new_lease.id,
            "instance_id": instance_id,
            "worker_pid": worker_pid,
            "worker_birth": worker_birth,
        }))
        if not expired_before_claim:
            db.add(AuditEvent(project_id=project_id, actor="comfy-worker",
                          event_type="COMFY_WORKFLOW_MAPPING_PENDING", entity_type="job",
                          entity_id=target.id, payload={"details": {"reason": "PENDING_WORKFLOW_MAPPING"}}))
        if submit_intent:
            db.add(AuditEvent(project_id=project_id, actor="comfy-worker",
                              event_type="COMFY_SUBMIT_INTENT", entity_type="job",
                              entity_id=target.id, payload={"prompt_graph_sha256": "a" * 64}))
        if expired_before_claim:
            target.status, target.failure_code = "QUEUED", None
            new_lease.status = "ACTIVE"
    return factory, physical, restarted_process, blocked_job["id"], old_lease_id, new_lease_id


@pytest.mark.parametrize(("submit_intent", "already_stopped"), [(False, False), (True, False), (False, True)])
def test_close_reconciles_expired_continuation_only_when_it_never_submitted(
    api, monkeypatch, submit_intent, already_stopped,
):
    from shine.worker import _block_interrupted_handoff

    client, _factory, _settings = api
    factory, physical, restarted_process, job_id, _old_lease, next_lease = _restarted_handoff_fixture(
        api, monkeypatch, submit_intent=submit_intent, expired_before_claim=True,
    )
    assert _block_interrupted_handoff(factory, job_id)

    def terminate(name, *, timeout=10):
        assert name == restarted_process["job_name"]
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    headers = {"X-Shine-Local-Action": "1"}
    if already_stopped:
        with monkeypatch.context() as old:
            old.setattr(release, "_reconcile_pre_submit_reservation", lambda *_args, **_kwargs: None)
            response = client.post("/api/v1/setup/managed-processes/release", json={}, headers=headers)
            assert response.status_code == 200 and not response.json()["refused"]
        monkeypatch.setattr(release, "terminate_named_group",
                            lambda *_args, **_kwargs: pytest.fail("the renderer has already stopped"))
    result = client.post("/api/v1/setup/managed-processes/release", json={}, headers=headers)
    assert result.status_code == 200 and not result.json()["refused"]
    second = client.post("/api/v1/setup/managed-processes/release", json={}, headers=headers)
    assert second.status_code == 200 and second.json()["released"] == []
    with factory() as db:
        lease = db.get(ResourceLease, next_lease)
        reservation = db.get(AppSetting, "handoff-reservation:" + job_id)
        job = db.get(Job, job_id)
        assert not job.attempts and job.status == "NEEDS_REVIEW"
        if submit_intent:
            assert lease.status == "RECONCILE_REQUIRED"
            assert reservation.value["stage"] == "RECONCILE_REQUIRED"
        else:
            assert lease.status == "RELEASED"
            assert reservation.value["external_submission"] == "NOT_SENT_PROVEN"


def test_handoff_restart_proof_releases_only_the_proven_pre_submit_reservation(api, monkeypatch):
    from sqlalchemy import select

    from shine.models import AuditEvent

    factory, physical, restarted_process, blocked_job_id, old_lease_id, new_lease_id = (
        _restarted_handoff_fixture(api, monkeypatch)
    )
    terminated = []

    def terminate(name, *, timeout=10):
        terminated.append(name)
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0, "total_processes": 2}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert terminated == [restarted_process["job_name"]]
    assert report["refused"] == []
    assert any(item.get("lease_id") == new_lease_id
               and item.get("external_submission") == "NOT_SENT_PROVEN" for item in report["released"])
    with factory() as db:
        assert db.get(ResourceLease, old_lease_id).status == "RELEASED"
        assert db.get(ResourceLease, new_lease_id).status == "RELEASED"
        reservation = db.get(AppSetting, "handoff-reservation:" + blocked_job_id)
        assert reservation.value["stage"] == "RECONCILE_COMPLETE"
        assert reservation.value["external_submission"] == "NOT_SENT_PROVEN"
        assert reservation.value["reconciled_by"] == "local-user"
        event = db.scalar(select(AuditEvent).where(
            AuditEvent.entity_id == blocked_job_id,
            AuditEvent.event_type == "COMFY_HANDOFF_PRE_SUBMIT_LEASE_RELEASED",
        ))
        assert event.actor == "local-user"


def test_handoff_restart_does_not_release_a_reservation_with_submit_intent(api, monkeypatch):
    factory, physical, restarted_process, _blocked_job_id, _old_lease_id, new_lease_id = (
        _restarted_handoff_fixture(api, monkeypatch, submit_intent=True)
    )

    def terminate(_name, *, timeout=10):
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": restarted_process["job_name"], "active_processes": 0, "total_processes": 2}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["refused"] == []
    assert all(item.get("lease_id") != new_lease_id for item in report["released"])
    with factory() as db:
        assert db.get(ResourceLease, new_lease_id).status == "RECONCILE_REQUIRED"


def test_handoff_restart_rebind_refuses_a_changed_installation_pin(api, monkeypatch):
    from shine.comfy.workflow import graph_hash
    from shine.comfyops.models import ComfyInstance

    factory, physical, _restarted_process, _job_id, _old_lease_id, _new_lease_id = (
        _restarted_handoff_fixture(api, monkeypatch)
    )
    with factory.begin() as db:
        instance = db.get(ComfyInstance, "renderer-restarted")
        instance.payload = {**instance.payload,
                            "installation": {**instance.payload["installation"], "sha256": "e" * 64}}
        instance.sha256 = graph_hash(instance.payload)
    monkeypatch.setattr(release, "terminate_named_group",
                        lambda *_args, **_kwargs: pytest.fail("changed installation pin must not be stopped"))
    with factory.begin() as db:
        processes = release.describe_managed_processes(db)
    assert processes[0]["ownership_evidence"] == "startup_record"
    assert processes[0]["state"] == "UNVERIFIED"
    assert physical["alive"] is True


@pytest.mark.parametrize("next_owner", ["h3:next-shot", "image:next-qwen"])
def test_keeper_observes_concurrent_operator_release_without_reviving_the_lease(api, monkeypatch, next_owner):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from datetime import timedelta
    from os import getpid
    from threading import Event, RLock

    from shine.comfyops.handoff_idle import IdleHandoffKeeper
    from shine.comfyops.handoff_journal import fail_handoff
    from shine.comfyops.renderer_supervisor import RendererSupervisor
    from shine.comfyops.resource_epoch import read_epoch
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.worker import recover_expired_jobs

    client, _factory, settings = api
    factory, physical, _process, _blocked, lease_id, _next_lease = _restarted_handoff_fixture(api, monkeypatch)
    with factory.begin() as db:
        journal = db.scalar(select(AppSetting).where(AppSetting.key.like("handoff:%")))
        attempt_id = journal.value["attempt_id"]
        journal.value = {**journal.value, "worker_pid": getpid(), "resource_epoch": read_epoch(db)}
        lease = db.get(ResourceLease, lease_id)
        lease.status, lease.expires_at = "ACTIVE", utcnow() + timedelta(seconds=60)
        db.get(ResourceLease, _next_lease).status = "RELEASED"
    monkeypatch.setattr("shine.comfyops.handoff_idle.process_identity", lambda _: "worker-birth-1")
    supervisor = RendererSupervisor(object(), "http://127.0.0.1:8188", "t" * 40, "a" * 64)

    def verify(*_args):
        assert physical["alive"], "the operator already stopped this renderer"

    monkeypatch.setattr(supervisor, "verify_drained_binding", verify)
    lock, stopping, trying_pulse = RLock(), Event(), Event()

    @contextmanager
    def guard(installation_id):
        assert installation_id == "installation-1"
        if stopping.is_set():
            trying_pulse.set()
        with lock:
            yield

    monkeypatch.setattr("shine.comfyops.handoff_idle.renderer_lifecycle_guard", guard)
    monkeypatch.setattr("shine.runtime_orchestrator.guard.renderer_lifecycle_guard", guard)

    def terminate(name, *, timeout=10):
        stopping.set()
        assert trying_pulse.wait(5)
        physical.update(alive=False, members=0, port_busy=False)
        return {"job_name": name, "active_processes": 0}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    keeper = IdleHandoffKeeper(factory, attempt_id, supervisor, interval=20).start()
    try:
        # Worker recovery can run while a prior terminal shot still owns a
        # fenced renderer. The unexpired lease stays active until the close.
        recover_expired_jobs(factory, "recovery", settings=settings)
        with factory.begin() as db:
            assert db.get(ResourceLease, lease_id).status == "ACTIVE"
            waiting = ResourceScheduler().enqueue(db, next_owner, 1).id
        with factory() as db:
            assert not ResourceScheduler().admit(db, waiting)
        with ThreadPoolExecutor(max_workers=2) as executor:
            closed = executor.submit(client.post, "/api/v1/setup/managed-processes/release", json={},
                                     headers={"X-Shine-Local-Action": "1"})
            assert stopping.wait(5)
            pulse = executor.submit(keeper.check)
            response = closed.result(timeout=10)
            assert response.status_code == 200 and response.json()["refused"] == []
            assert pulse.result(timeout=5) is False
        fail_handoff(factory, attempt_id, "late heartbeat")
        with factory() as db:
            assert db.get(ResourceLease, lease_id).status == "RELEASED"
            assert db.get(AppSetting, "handoff:" + attempt_id).value["stage"] == "RESTARTED"
            assert ResourceScheduler().admit(db, waiting)
    finally:
        keeper.close()


@pytest.mark.parametrize("unknown", [False, True])
def test_operator_release_respects_continuation_ownership_after_transfer(api, monkeypatch, unknown):
    from shine.models import JobAttempt

    factory, _physical, _process, job_id, _old_lease_id, lease_id = _restarted_handoff_fixture(api, monkeypatch)
    with factory.begin() as db:
        job = db.get(Job, job_id)
        job.status = "NEEDS_REVIEW" if unknown else "QUEUED"
        job.failure_code = "COMFY_SUBMISSION_OUTCOME_UNKNOWN" if unknown else None
        reservation = db.get(AppSetting, "handoff-reservation:" + job_id)
        reservation.value = {**reservation.value, "stage": "RESERVED"}
        if unknown:
            db.scalar(select(JobAttempt).where(JobAttempt.job_id == job_id)).reconciliation_state = "submission_unknown"
        else:
            db.get(ResourceLease, lease_id).status = "ACTIVE"
    monkeypatch.setattr(release, "terminate_named_group",
                        lambda *_a, **_kw: pytest.fail("renderer still belongs to the continuation"))
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["released"] == []
    assert report["refused"][0]["outcome"] == ("unknown_outcome" if unknown else "busy")


def test_release_waits_briefly_for_port_teardown_after_terminate(api, monkeypatch):
    client, factory, _settings = api
    physical = _owned(monkeypatch)
    checks = {"port": 0}

    def terminate(name, *, timeout=10):
        physical.update(alive=False, members=0)
        return {"job_name": name, "active_processes": 0, "total_processes": 1}

    def listeners(_port):
        if physical["alive"]:
            return [("127.0.0.1", 4242)]
        checks["port"] += 1
        return [("127.0.0.1", 4242)] if checks["port"] < 3 else []

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    monkeypatch.setattr(release, "windows_port_listeners", listeners)
    monkeypatch.setattr(release, "STOP_CONFIRM_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(release, "STOP_CONFIRM_POLL_SECONDS", 0.005)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["refused"] == []
    assert report["stopped"][0]["outcome"] == "stopped"
    assert checks["port"] == 3
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"
        assert db.get(AppSetting, "renderer-startup:renderer-1").value["stage"] == "STOPPED"


def test_release_still_refuses_when_port_stays_busy_past_grace(api, monkeypatch):
    client, factory, _settings = api
    physical = _owned(monkeypatch)

    def terminate(name, *, timeout=10):
        physical.update(alive=False, members=0)
        return {"job_name": name, "active_processes": 0, "total_processes": 1}

    monkeypatch.setattr(release, "terminate_named_group", terminate)
    monkeypatch.setattr(release, "STOP_CONFIRM_TIMEOUT_SECONDS", 0.04)
    monkeypatch.setattr(release, "STOP_CONFIRM_POLL_SECONDS", 0.01)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["stopped"] == []
    assert report["refused"][0]["outcome"] == "unverified"
    assert report["refused"][0]["stop_checks"] == {
        "process_exited": True, "group_empty": True, "port_free": False,
    }
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "ACTIVE"


def test_release_resolves_named_job_not_found_only_when_all_three_stop_proofs_pass(api, monkeypatch):
    client, factory, _settings = api
    physical = _owned(monkeypatch)

    def terminate_already_gone(_name, *, timeout=10):
        physical.update(alive=False, members=0, port_busy=False)
        raise ValueError("NAMED_JOB_NOT_FOUND")

    monkeypatch.setattr(release, "terminate_named_group", terminate_already_gone)
    with factory.begin() as db:
        lease = _lease(db)
        _record(db, lease_id=lease.id)
        lease_id = lease.id
    with factory.begin() as db:
        report = release.release_managed_processes(db, actor="local-user", reason="test")
    assert report["refused"] == []
    assert report["stopped"][0]["outcome"] == "stopped"
    assert report["stopped"][0]["evidence"]["already_exited"] is True
    with factory() as db:
        assert db.get(ResourceLease, lease_id).status == "RELEASED"

    physical_busy = _owned(monkeypatch)

    def terminate_still_listening(_name, *, timeout=10):
        physical_busy.update(alive=False, members=0, port_busy=True)
        raise ValueError("NAMED_JOB_NOT_FOUND")

    monkeypatch.setattr(release, "terminate_named_group", terminate_still_listening)
    monkeypatch.setattr(release, "STOP_CONFIRM_TIMEOUT_SECONDS", 0.04)
    monkeypatch.setattr(release, "STOP_CONFIRM_POLL_SECONDS", 0.01)
    with factory.begin() as db:
        lease2 = _lease(db, owner="h3:job-2")
        _record(db, instance_id="renderer-2", lease_id=lease2.id)
        lease2_id = lease2.id
    with factory.begin() as db:
        report2 = release.release_managed_processes(db, actor="local-user", reason="test")
    assert [(row["id"], row["outcome"]) for row in report2["stopped"]] == [
        ("renderer-1", "already_stopped"),
    ]
    assert report2["refused"][0]["id"] == "renderer-2"
    assert report2["refused"][0]["outcome"] == "unverified"
    assert report2["refused"][0]["stop_checks"]["port_free"] is False
    with factory() as db:
        assert db.get(ResourceLease, lease2_id).status == "ACTIVE"
