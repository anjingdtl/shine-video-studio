"""P2-05 close-out: pause, resume, cancel and crash recovery keep one ledger truthful.

The Worker's own ``finally`` and the recovery of a dead Worker's runs settle through the same
function, so these tests drive the real Worker code (scripted ComfyUI, real GPU lease) and
pin that:

- a pause takes effect at the next job boundary; an immediate resume - even one that lands
  while the renderer is being stopped - leaves the batch queued, never paused;
- a cancel asked mid-render lets the running job finish, is recorded as what it really became,
  and ends the batch ``CANCELLED``, never ``FAILED``;
- a dead Worker's in-flight job is parked for review with its identity kept unless it provably
  never left the machine; the batch then resumes at its first unfinished job;
- a lost acknowledgement is recovered by identity or parked as unknown - never resent - and
  only an explicit user decision may give it up;
- nothing is ever left ``SUBMITTING``/``RUNNING`` after the Worker lets go, and a dead MV
  renderer's lease is released only on the same three facts as every other line.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine.comfy.workflow import graph_hash
from shine.comfyops.handoff_startup import release_dead_renderer_lease
from shine.comfyops.models import ResourceLease
from shine.models import utcnow
from shine.mv.models import MVJobAttempt, MVProductionRun, MVRenderJob
from shine.mv.service import adopt_passed_candidate
from shine.mv.worker import recover_mv_interrupted_runs, run_mv_production_once
from shine.platform_gpu import acquire_mv_gpu_lease, inspect_gpu_status, is_mv_renderer_gone_for_lease
from tests.mv_closeout_support import FakeComfy, MVStudio, install_fake_renderer

pytestmark = pytest.mark.integration

DEAD_WORKER = "worker-dead"
NEW_WORKER = "worker-new"
INTENT_SHA = "f" * 64
EXTERNAL_PROMPT = "ext-prompt-1"
FREE = {"worker_id": None, "lease_id": None, "lease_owner": None, "error_code": None}


class _Refused:
    """``with _Refused("CODE"): ...`` - the block must raise that named 409."""

    def __init__(self, code: str):
        self.code = code
        self.error: HTTPException | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        assert exc_type is HTTPException, exc
        assert exc.status_code == 409, exc.detail  # type: ignore[attr-defined]
        assert exc.detail["code"] == self.code, exc.detail  # type: ignore[attr-defined]
        self.error = exc  # type: ignore[assignment]
        return True


def _once(studio: MVStudio, worker: str = "worker-a") -> str | None:
    return run_mv_production_once(studio.factory, worker, settings=studio.settings)


def _queued_run(tmp_path: Path, **client_options: Any) -> tuple[MVStudio, str, FakeComfy]:
    """A producing studio with one frozen run: three chained segments, all queued."""
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    return studio, run_id, FakeComfy(tmp_path / "clips", **client_options)


def _renderer(monkeypatch, client: FakeComfy, **hooks: Any) -> list[str]:
    """Install the managed-renderer stand-in; returns the lease owners asked for, in order."""
    return install_fake_renderer(monkeypatch, client, **hooks)


def _assert_completed(studio: MVStudio, run_id: str, client: FakeComfy, *, submitted: int = 3) -> None:
    assert studio.run_row(run_id) == {"status": "COMPLETED", **FREE}
    assert [job["status"] for job in studio.job_rows(run_id)] == ["PASSED"] * 3
    assert client.queue_calls == submitted  # every job was submitted exactly once
    assert studio.overview()["summary"]["completed_segments"] == 3


def _assert_nothing_in_flight(studio: MVStudio, run_id: str) -> None:
    assert not {"SUBMITTING", "RUNNING"} & {job["status"] for job in studio.job_rows(run_id)}
    assert {row["status"] for row in studio.leases()} <= {"RELEASED"}
    assert inspect_gpu_status(studio.factory, studio.settings.data_dir)["busy"] is False


def _hold_prompts(client: FakeComfy, while_segment_2_renders: Any) -> None:
    """Keep each prompt in flight until polled; the hook runs while segment 2 is rendering."""

    def on_poll(prompt_id: str) -> None:
        if prompt_id == "fake-prompt-2":
            while_segment_2_renders()
        client.finish(prompt_id)

    client.finish_on_submit = False
    client.on_poll = on_poll


def _leave_behind(
    studio: MVStudio, run_id: str, *, run_status: str, job_states: list[str], lease: dict | None = None
) -> None:
    """Overwrite a freshly frozen run with the ledger a Worker that died would have left.

    Job states: ``PASSED``, ``QUEUED``, ``SUBMITTING`` (no submit intent yet), ``INTENT``
    (intent persisted, no acknowledgement) and ``RUNNING`` (external prompt id known).
    """
    with studio.factory.begin() as db:
        run = db.get(MVProductionRun, run_id)
        run.status = run_status
        run.worker_id = DEAD_WORKER
        run.lease_id = lease["lease_id"] if lease else None
        run.lease_owner = lease["owner"] if lease else None
        jobs = db.scalars(
            select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)
        ).all()
        assert len(jobs) == len(job_states)
        for job, state in zip(jobs, job_states, strict=True):
            if state == "PASSED":
                studio.finish_job(job)
                adopt_passed_candidate(db, job)  # the Worker adopts a take as it passes
                continue
            if state == "QUEUED":
                continue
            job.status = "RUNNING" if state == "RUNNING" else "SUBMITTING"
            job.attempt_count = 1
            attempt = MVJobAttempt(
                job_id=job.id, project_id=studio.pid, attempt_no=1,
                idempotency_key=f"{job.idempotency_key}:attempt:1",
                status="RUNNING" if state == "RUNNING" else "SUBMITTING",
            )
            if state != "SUBMITTING":
                attempt.prompt_graph_sha256 = INTENT_SHA
                attempt.submit_intent_at = utcnow()
                job.prompt_graph_sha256 = INTENT_SHA
            if state == "RUNNING":
                attempt.prompt_id = EXTERNAL_PROMPT
                attempt.submitted_at = utcnow()
                job.provider_job_id = EXTERNAL_PROMPT
            db.add(attempt)


# ---------------------------------------------------------------- pause / resume / cancel


def test_p205_pause_and_an_immediate_resume_during_a_render_keep_the_batch_running(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)

    def pause_then_resume() -> None:
        assert studio.control("pause", run_id)["status"] == "PAUSE_REQUESTED"
        assert studio.control("resume", run_id)["status"] == "QUEUED"

    _hold_prompts(client, pause_then_resume)
    owners = _renderer(monkeypatch, client)
    assert _once(studio) == f"mv-run:{run_id}"
    _assert_completed(studio, run_id, client)
    assert len(owners) == 1  # the renderer was never stopped between the two requests


def test_p205_a_pause_takes_effect_at_the_job_boundary_and_resume_continues_where_it_stopped(
    tmp_path, monkeypatch
):
    studio, run_id, client = _queued_run(tmp_path)
    _hold_prompts(client, lambda: studio.control("pause", run_id))
    owners = _renderer(monkeypatch, client)

    assert _once(studio) == f"mv-run:{run_id}"
    assert studio.run_row(run_id) == {"status": "PAUSED", **FREE}
    assert [job["status"] for job in studio.job_rows(run_id)] == ["PASSED", "PASSED", "QUEUED"]
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == [
        {"status": "PAUSED", "passed": 2, "needs_review": 0, "total": 3}
    ]
    _assert_nothing_in_flight(studio, run_id)
    assert _once(studio) is None  # a paused batch is never claimed

    assert studio.control("resume", run_id)["status"] == "QUEUED"
    assert _once(studio) == f"mv-run:{run_id}"
    _assert_completed(studio, run_id, client)  # segment 3 once; segments 1-2 never again
    assert len(owners) == 2


def test_p205_a_resume_landing_while_the_renderer_stops_leaves_the_batch_queued(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)
    _hold_prompts(client, lambda: studio.control("pause", run_id))
    teardowns: list[str] = []

    def user_resumes_during_teardown(owner: str) -> None:
        teardowns.append(owner)
        if len(teardowns) == 1:  # the first stop is the pause's; the second is the batch finishing
            assert studio.control("resume", run_id)["status"] == "QUEUED"

    owners = _renderer(monkeypatch, client, on_exit=user_resumes_during_teardown)

    # The Worker that still holds the batch settles it - as the queue the user just asked for.
    assert _once(studio) == f"mv-run:{run_id}"
    assert studio.run_row(run_id) == {"status": "QUEUED", **FREE}
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == [
        {"status": "QUEUED", "passed": 2, "needs_review": 0, "total": 3}
    ]
    assert _once(studio) == f"mv-run:{run_id}"
    _assert_completed(studio, run_id, client)
    assert len(owners) == 2


@pytest.mark.parametrize("pause_first", [False, True], ids=["while_rendering", "while_pause_pending"])
def test_p205_cancel_lets_the_running_job_finish_and_ends_cancelled_never_failed(
    tmp_path, monkeypatch, pause_first: bool
):
    studio, run_id, client = _queued_run(tmp_path)

    def cancel_mid_render() -> None:
        if pause_first:
            assert studio.control("pause", run_id)["status"] == "PAUSE_REQUESTED"
        assert studio.control("cancel", run_id)["status"] == "CANCEL_REQUESTED"

    _hold_prompts(client, cancel_mid_render)
    _renderer(monkeypatch, client)
    assert _once(studio) == f"mv-run:{run_id}"
    assert studio.run_row(run_id) == {"status": "CANCELLED", **FREE}
    # The job that was rendering is recorded as what it really became; the rest was never sent.
    assert [job["status"] for job in studio.job_rows(run_id)] == ["PASSED", "PASSED", "CANCELLED"]
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == [
        {"status": "CANCELLED", "passed": 2, "needs_review": 0, "total": 3}
    ]
    _assert_nothing_in_flight(studio, run_id)
    assert _once(studio) is None
    assert studio.control("cancel", run_id)["unchanged"] is True


# ---------------------------------------------------------------- crash recovery


@pytest.mark.parametrize(
    ("left_behind", "run_status", "expected_run", "expected_jobs"),
    [
        ("RUNNING", "RUNNING", "NEEDS_REVIEW", ["NEEDS_REVIEW", "QUEUED", "QUEUED"]),
        ("INTENT", "RUNNING", "NEEDS_REVIEW", ["NEEDS_REVIEW", "QUEUED", "QUEUED"]),
        ("SUBMITTING", "RUNNING", "QUEUED", ["QUEUED", "QUEUED", "QUEUED"]),
        ("QUEUED", "PAUSE_REQUESTED", "PAUSED", ["QUEUED", "QUEUED", "QUEUED"]),
        ("QUEUED", "CANCEL_REQUESTED", "CANCELLED", ["CANCELLED", "CANCELLED", "CANCELLED"]),
    ],
)
def test_p205_a_dead_worker_s_batch_is_settled_by_the_same_rules_and_never_resubmitted(
    tmp_path, monkeypatch, left_behind, run_status, expected_run, expected_jobs
):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    _leave_behind(studio, run_id, run_status=run_status, job_states=[left_behind, "QUEUED", "QUEUED"])

    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 1
    assert studio.run_row(run_id) == {"status": expected_run, **FREE}
    assert [job["status"] for job in studio.job_rows(run_id)] == expected_jobs
    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 0  # settled once, not again

    if expected_run == "NEEDS_REVIEW":
        # An unknown submission keeps its identity and is parked; the rest is not sent behind it.
        first = studio.job_rows(run_id)[0]
        known = left_behind == "RUNNING"
        assert first["failure_code"] == "MV_WORKER_INTERRUPTED_IN_FLIGHT"
        assert first["provider_job_id"] == (EXTERNAL_PROMPT if known else None)
        assert first["prompt_graph_sha256"] == INTENT_SHA
        attempt = studio.attempt_rows(first["id"])[0]
        assert (attempt["status"], attempt["prompt_id"]) == ("NEEDS_REVIEW", EXTERNAL_PROMPT if known else None)
        assert _once(studio, NEW_WORKER) is None  # not claimable while the outcome is unknown
        assert client.queue_calls == 0
        with _Refused("MV_RUN_UNRESOLVED") as refused:
            studio.control("resume", run_id)
        assert refused.error.detail["unresolved_jobs"] == 1  # type: ignore[union-attr]
    elif expected_run == "QUEUED":
        # Provably never sent: queued again.  The interrupted attempt is closed and the new
        # attempt is the only submission that ever reached ComfyUI.
        assert _once(studio, NEW_WORKER) == f"mv-run:{run_id}"
        attempts = studio.attempt_rows(studio.job_rows(run_id)[0]["id"])
        assert [row["status"] for row in attempts] == ["FAILED", "SUCCEEDED"]
        assert attempts[0]["error_code"] == "MV_ATTEMPT_INTERRUPTED_BEFORE_SUBMIT"
        _assert_completed(studio, run_id, client)
    elif expected_run == "PAUSED":
        assert _once(studio, NEW_WORKER) is None  # a pause the user asked for is not resumed for them
        assert studio.control("resume", run_id)["status"] == "QUEUED"
        assert _once(studio, NEW_WORKER) == f"mv-run:{run_id}"
        _assert_completed(studio, run_id, client)
    else:
        assert _once(studio, NEW_WORKER) is None
        assert studio.run_row(run_id)["status"] == "CANCELLED"
        assert client.queue_calls == 0


def test_p205_a_dead_worker_between_jobs_resumes_at_the_first_unfinished_job(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    _leave_behind(studio, run_id, run_status="RUNNING", job_states=["PASSED", "QUEUED", "QUEUED"])

    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 1
    assert studio.run_row(run_id) == {"status": "QUEUED", **FREE}
    assert _once(studio, NEW_WORKER) == f"mv-run:{run_id}"
    _assert_completed(studio, run_id, client, submitted=2)  # the finished segment is not rendered again
    first = studio.job_rows(run_id)[0]
    assert (first["attempt_count"], studio.attempt_rows(first["id"])) == (0, [])


def test_p205_an_in_flight_job_stranded_in_a_batch_nobody_owns_is_parked_for_review(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    _leave_behind(studio, run_id, run_status="PAUSED", job_states=["RUNNING", "QUEUED", "QUEUED"])

    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 1
    assert studio.run_row(run_id)["status"] == "NEEDS_REVIEW"
    assert [job["status"] for job in studio.job_rows(run_id)] == ["NEEDS_REVIEW", "QUEUED", "QUEUED"]
    assert client.queue_calls == 0


# ---------------------------------------------------------------- lost acknowledgement


def test_p205_a_lost_acknowledgement_is_recovered_by_identity_and_the_prompt_is_sent_once(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path, ack_lost=True)
    _renderer(monkeypatch, client)
    assert _once(studio) == f"mv-run:{run_id}"
    _assert_completed(studio, run_id, client)
    for job, submission in zip(studio.job_rows(run_id), client.submissions, strict=True):
        assert job["provider_job_id"] == submission.prompt_id
        # What found the original task was the identity persisted before /prompt.
        assert job["prompt_graph_sha256"] == graph_hash(submission.graph)
        key = submission.extra_data["shine"]["idempotency_key"]
        assert job["segment_key"] in key and key.endswith(":attempt:1")


def test_p205_an_unrecoverable_acknowledgement_is_parked_and_only_the_user_may_give_it_up(
    tmp_path, monkeypatch
):
    studio, run_id, client = _queued_run(tmp_path, ack_dropped=True)
    _renderer(monkeypatch, client)
    assert _once(studio) == f"mv-run:{run_id}"
    first, *rest = studio.job_rows(run_id)
    parked = studio.run_row(run_id)
    assert (parked["status"], parked["worker_id"], parked["error_code"]) == ("NEEDS_REVIEW", None, None)
    # It keeps the lease it held - the evidence the release decision checks - and holds nothing.
    assert parked["lease_id"] is not None and parked["lease_owner"].startswith(f"mv:{run_id}:")
    assert (first["status"], first["failure_code"]) == ("NEEDS_REVIEW", "COMFY_SUBMISSION_UNCERTAIN")
    assert [job["status"] for job in rest] == ["QUEUED", "QUEUED"]  # not sent behind an unknown result
    attempt = studio.attempt_rows(first["id"])[0]
    assert (attempt["status"], attempt["prompt_id"], attempt["submit_intent_at"] is not None) == (
        "NEEDS_REVIEW", None, True,
    )
    assert len(attempt["prompt_graph_sha256"]) == 64
    assert client.queue_calls == 1
    _assert_nothing_in_flight(studio, run_id)
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == [
        {"status": "NEEDS_REVIEW", "passed": 0, "needs_review": 1, "total": 3}
    ]

    # Neither the Worker nor recovery touches it again, and it cannot be resumed past.
    assert _once(studio) is None
    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 0
    with _Refused("MV_RUN_UNRESOLVED"):
        studio.control("resume", run_id)
    with _Refused("MV_RUN_CANNOT_PAUSE"):
        studio.control("pause", run_id)
    assert client.queue_calls == 1

    # The user's explicit decision gives it up; its identity is kept as evidence, not resent.
    abandoned = studio.control("cancel", run_id)
    assert (abandoned["status"], abandoned["abandoned_unknown_jobs"]) == ("CANCELLED", 1)
    assert [job["status"] for job in studio.job_rows(run_id)] == ["FAILED", "CANCELLED", "CANCELLED"]
    first = studio.job_rows(run_id)[0]
    assert first["failure_code"] == "USER_ABANDONED_UNRECONCILED"
    assert first["prompt_graph_sha256"] == attempt["prompt_graph_sha256"]
    attempt_after = studio.attempt_rows(first["id"])[0]
    assert (attempt_after["status"], attempt_after["error_code"]) == ("FAILED", "USER_ABANDONED_UNRECONCILED")
    assert attempt_after["prompt_graph_sha256"] == attempt["prompt_graph_sha256"]
    assert studio.audit_payloads("MV_RUN_CONTROLLED", run_id)[-1]["abandoned_unknown_jobs"] == 1
    assert client.queue_calls == 1

    # The batch is closed, so the segment can be retaken.
    assert studio.start(keys=["seg-01"])["status"] == "QUEUED"


def test_p205_an_unknown_result_is_not_given_up_while_its_renderer_may_still_be_running(tmp_path, monkeypatch):
    studio, run_id, _client = _queued_run(tmp_path)
    held = acquire_mv_gpu_lease(
        studio.factory, studio.settings.data_dir, owner=f"mv:{run_id}:crashed", budget_mb=16384
    )
    _leave_behind(
        studio, run_id, run_status="RUNNING", job_states=["RUNNING", "QUEUED", "QUEUED"], lease=held
    )
    assert recover_mv_interrupted_runs(studio.factory, NEW_WORKER) == 1

    with _Refused("MV_RENDERER_NOT_STOPPED") as refused:
        studio.control("cancel", run_id)
    assert refused.error.detail["lease_status"] == "ACTIVE"  # type: ignore[union-attr]
    assert [job["status"] for job in studio.job_rows(run_id)] == ["NEEDS_REVIEW", "QUEUED", "QUEUED"]

    # Once the lease is provably released the same decision goes through.
    with studio.factory.begin() as db:
        lease = db.get(ResourceLease, held["lease_id"])
        assert release_dead_renderer_lease(db, lease) is False  # still renewed: not proven stopped
        lease.expires_at = utcnow() - timedelta(seconds=5)
        assert release_dead_renderer_lease(db, lease) is True
    assert studio.control("cancel", run_id)["abandoned_unknown_jobs"] == 1
    assert studio.run_row(run_id)["status"] == "CANCELLED"


# ---------------------------------------------------------------- execution errors


def test_p205_a_worker_error_inside_a_submitted_job_parks_it_with_the_real_reason(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    client.fail_view_for.add("fake-prompt-2")  # the renderer finished; taking its result off failed

    assert _once(studio) == f"mv-run:{run_id}"
    jobs = studio.job_rows(run_id)
    assert [job["status"] for job in jobs] == ["PASSED", "NEEDS_REVIEW", "QUEUED"]
    assert (jobs[1]["failure_code"], jobs[1]["provider_job_id"]) == ("MV_RUN_INTERNAL_ERROR", "fake-prompt-2")
    with studio.factory() as db:
        detail = db.get(MVRenderJob, jobs[1]["id"]).failure_detail
    assert "simulated download failure" in detail and "不会自动重投" in detail
    attempt = studio.attempt_rows(jobs[1]["id"])[0]
    assert (attempt["status"], attempt["prompt_id"]) == ("NEEDS_REVIEW", "fake-prompt-2")
    assert studio.run_row(run_id)["status"] == "NEEDS_REVIEW"
    assert client.queue_calls == 2
    _assert_nothing_in_flight(studio, run_id)


def test_p205_a_worker_error_before_submission_fails_the_job_and_closes_the_batch_truthfully(
    tmp_path, monkeypatch
):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    client.object_info_error = RuntimeError("simulated renderer API outage")

    assert _once(studio) == f"mv-run:{run_id}"
    jobs = studio.job_rows(run_id)
    # Nothing was sent for any of them: the chain stops at its first failed link.
    assert [job["status"] for job in jobs] == ["FAILED"] * 3
    assert [job["failure_code"] for job in jobs] == [
        "MV_RUN_INTERNAL_ERROR", "MV_CONTINUITY_SOURCE_UNAVAILABLE", "MV_CONTINUITY_SOURCE_UNAVAILABLE",
    ]
    with studio.factory() as db:
        detail = db.get(MVRenderJob, jobs[0]["id"]).failure_detail
    assert "提交到 ComfyUI 之前发生内部错误" in detail and "simulated renderer API outage" in detail
    assert studio.run_row(run_id) == {
        "status": "FAILED", **{**FREE, "error_code": "MV_RUN_INTERNAL_ERROR"},
    }
    assert client.queue_calls == 0
    _assert_nothing_in_flight(studio, run_id)


def test_p205_a_short_render_fails_that_segment_and_its_dependants_are_never_submitted(tmp_path, monkeypatch):
    studio, run_id, client = _queued_run(tmp_path)
    _renderer(monkeypatch, client)
    client.finish_on_submit = False
    client.on_poll = lambda prompt_id: client.finish(prompt_id, short=prompt_id == "fake-prompt-2")

    assert _once(studio) == f"mv-run:{run_id}"
    jobs = studio.job_rows(run_id)
    assert [job["status"] for job in jobs] == ["PASSED", "FAILED", "FAILED"]
    # The dependent segment is refused by its continuity check before anything is submitted for it.
    assert [job["failure_code"] for job in jobs] == [
        None, "MV_SOURCE_FRAMES_INSUFFICIENT", "MV_CONTINUITY_SOURCE_UNAVAILABLE",
    ]
    assert studio.run_row(run_id)["error_code"] == "MV_SOURCE_FRAMES_INSUFFICIENT"
    assert client.queue_calls == 2
    _assert_nothing_in_flight(studio, run_id)


# ---------------------------------------------------------------- repeated requests


def test_p205_repeated_requests_are_safe_and_terminal_batches_stay_closed(tmp_path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    run_id = studio.start()["run_id"]
    with _Refused("MV_RUN_ALREADY_ACTIVE") as refused:
        studio.start()
    assert refused.error.detail["run_id"] == run_id  # type: ignore[union-attr]

    assert studio.control("pause", run_id) == {"run_id": run_id, "status": "PAUSED", "abandoned_unknown_jobs": 0}
    assert studio.control("pause", run_id) == {
        "run_id": run_id, "status": "PAUSED", "unchanged": True, "abandoned_unknown_jobs": 0,
    }
    assert len(studio.audit_payloads("MV_RUN_CONTROLLED", run_id)) == 1  # a repeated click is not an event

    assert studio.control("resume", run_id)["status"] == "QUEUED"
    assert studio.control("resume", run_id)["unchanged"] is True

    cancelled = {"run_id": run_id, "status": "CANCELLED", "abandoned_unknown_jobs": 0}
    assert studio.control("cancel", run_id) == cancelled
    assert studio.control("cancel", run_id) == {**cancelled, "unchanged": True}
    assert {job["status"] for job in studio.job_rows(run_id)} == {"CANCELLED"}
    with _Refused("MV_RUN_CANNOT_PAUSE"):
        studio.control("pause", run_id)
    with _Refused("MV_RUN_CANNOT_RESUME"):
        studio.control("resume", run_id)
    with pytest.raises(HTTPException) as unknown:
        studio.control("explode", run_id)
    assert (unknown.value.status_code, unknown.value.detail["code"]) == (400, "MV_RUN_ACTION_UNKNOWN")

    assert studio.start()["status"] == "QUEUED"  # the closed batch no longer blocks a new one


# ---------------------------------------------------------------- dead renderer lease


def _mv_runtime_state(data_dir: Path, **fields: Any) -> None:
    path = data_dir / "mv" / "_runtime" / "runtime_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields), encoding="utf-8")


def _probes(monkeypatch, *, pid_alive: bool | None, job_processes: int | None, port_listeners: int | None) -> None:
    """Script the three physical facts; ``None`` makes that probe raise (unreadable)."""
    import shine.comfyops.installer as installer
    import shine.comfyops.owned_process as owned
    import shine.comfyops.renderer_supervisor as supervisor

    def identity(pid: int) -> str:
        if pid_alive is None:
            raise OSError("identity unreadable")
        return "birth-1234" if pid_alive else f"reused-{pid}"

    def job_count(name: str) -> int:
        if job_processes is None:
            raise OSError("job object unreadable")
        return job_processes

    def listeners(port: int) -> list[int]:
        if port_listeners is None:
            raise OSError("port table unreadable")
        return [port] if port_listeners else []

    monkeypatch.setattr(installer, "process_identity", identity)
    monkeypatch.setattr(owned, "named_group_active_processes", job_count)
    monkeypatch.setattr(supervisor, "windows_port_listeners", listeners)


def _tracked_renderer(data_dir: Path, *, lease_id: str, job_name: str | None = None) -> None:
    _mv_runtime_state(
        data_dir, lease_id=lease_id, job_name=job_name or f"Local\\ShineMVHandoff-{uuid4().hex}",
        pid=4242, birth_time="birth-1234", port=18208,
    )


@pytest.mark.parametrize(
    ("pid_alive", "job_processes", "port_listeners", "gone"),
    [
        (True, 0, 0, False),  # the recorded process is alive
        (False, 2, 0, False),  # its Job Object still has members
        (False, 0, 1, False),  # its port is still occupied
        (False, 0, 0, True),  # all three facts agree: nothing is left
        (None, 0, 0, False),  # an unreadable identity is not a death proof
        (False, None, 0, False),
        (False, 0, None, False),
    ],
)
def test_p205_an_mv_renderer_is_gone_only_when_process_job_and_port_agree(
    tmp_path, monkeypatch, pid_alive, job_processes, port_listeners, gone
):
    data_dir = tmp_path / "data"
    _probes(monkeypatch, pid_alive=pid_alive, job_processes=job_processes, port_listeners=port_listeners)
    _tracked_renderer(data_dir, lease_id="lease-1")

    assert is_mv_renderer_gone_for_lease(data_dir, "lease-1") is gone


@pytest.mark.parametrize(
    ("record", "gone"),
    [
        ("none", True),  # no renderer is tracked at all
        ("other_lease", True),  # the record moved on to another lease
        ("unreadable", False),
        ("not_a_dict", False),
        ("unnameable_job", False),  # a renderer that cannot be named cannot be proven gone
    ],
)
def test_p205_an_mv_renderer_record_that_cannot_be_trusted_never_proves_death(
    tmp_path, monkeypatch, record, gone
):
    data_dir = tmp_path / "data"
    _probes(monkeypatch, pid_alive=False, job_processes=0, port_listeners=0)
    state = data_dir / "mv" / "_runtime" / "runtime_state.json"
    if record == "other_lease":
        _tracked_renderer(data_dir, lease_id="lease-older")
    elif record == "unreadable":
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{not json", encoding="utf-8")
    elif record == "not_a_dict":
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("[1, 2]", encoding="utf-8")
    elif record == "unnameable_job":
        _tracked_renderer(data_dir, lease_id="lease-1", job_name="Local\\Whatever-123")

    assert is_mv_renderer_gone_for_lease(data_dir, "lease-1") is gone


def test_p205_a_dead_mv_renderer_s_lease_is_released_once_it_stops_being_renewed(tmp_path, monkeypatch):
    studio = MVStudio(tmp_path / "ledger")
    data_dir = studio.settings.data_dir
    held = acquire_mv_gpu_lease(
        studio.factory, data_dir, owner=f"mv:run-of-a-dead-worker:{uuid4().hex[:8]}", budget_mb=16384
    )
    _tracked_renderer(data_dir, lease_id=held["lease_id"])

    _probes(monkeypatch, pid_alive=True, job_processes=1, port_listeners=1)
    with studio.factory.begin() as db:
        lease = db.get(ResourceLease, held["lease_id"])
        lease.expires_at = utcnow() - timedelta(seconds=5)
        # A clock timeout alone proves nothing while the renderer is still there.
        assert release_dead_renderer_lease(db, lease) is False
        assert lease.status == "ACTIVE"

    _probes(monkeypatch, pid_alive=False, job_processes=0, port_listeners=0)
    with studio.factory.begin() as db:
        lease = db.get(ResourceLease, held["lease_id"])
        lease.expires_at = utcnow() + timedelta(seconds=30)
        assert release_dead_renderer_lease(db, lease) is False  # still renewed: its holder may be alive
        assert lease.status == "ACTIVE"
        lease.expires_at = utcnow() - timedelta(seconds=5)
        assert release_dead_renderer_lease(db, lease) is True
        assert lease.status == "RELEASED"
        assert release_dead_renderer_lease(db, lease) is True  # repeating it is not a second release
        assert lease.status == "RELEASED"
    assert inspect_gpu_status(studio.factory, data_dir)["busy"] is False
