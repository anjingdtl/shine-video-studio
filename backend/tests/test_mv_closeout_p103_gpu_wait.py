"""P1-03 close-out: waiting for the GPU is neither a pause nor a failure.

The GPU lease ledger is the one fact all three production lines share.  These tests run the
real Worker claim / admission / settlement code against that ledger, with a scripted ComfyUI
standing in for the renderer, and pin that:

- a run that finds the GPU held by another line is left queued and untouched - no lease rows
  are churned into the shared ledger by the wait, nothing is settled, nothing says "paused";
- the same Worker continues the run by itself once the GPU is free, holding the lease across
  the whole batch and releasing it once at the end;
- a run that loses the admission race goes back to the queue and gets in on its next look;
- pause, resume and cancel are honoured while the run is waiting;
- a lease awaiting reconciliation is waited for, never turned into a failed MV run.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

from shine.comfyops.models import ResourceLease
from shine.models import utcnow
from shine.mv.worker import run_mv_production_once
from shine.platform_gpu import (
    acquire_m4_gpu_lease,
    acquire_mv_gpu_lease,
    inspect_gpu_status,
    release_m4_gpu_lease,
)
from tests.mv_closeout_support import FakeComfy, MVStudio, install_fake_renderer

pytestmark = pytest.mark.integration

OTHER_LINE = "m4:another-production-line"


def _other_line_takes_gpu(studio: MVStudio) -> dict:
    return acquire_m4_gpu_lease(studio.factory, studio.settings.data_dir, owner=OTHER_LINE, budget_mb=16384)


def _other_line_lets_go(studio: MVStudio, lease: dict) -> None:
    release_m4_gpu_lease(
        studio.factory, studio.settings.data_dir, lease_id=lease["lease_id"], owner=OTHER_LINE
    )


def _once(studio: MVStudio, worker: str = "worker-a") -> str | None:
    return run_mv_production_once(studio.factory, worker, settings=studio.settings)


def _completed(studio: MVStudio, run_id: str, client: FakeComfy) -> None:
    assert studio.run_row(run_id) == {
        "status": "COMPLETED", "worker_id": None, "lease_id": None, "lease_owner": None, "error_code": None,
    }
    jobs = studio.job_rows(run_id)
    assert [job["status"] for job in jobs] == ["PASSED"] * 3
    assert [job["attempt_count"] for job in jobs] == [1, 1, 1]
    # Every segment was submitted exactly once, and the finished takes were adopted.
    assert client.queue_calls == 3
    assert studio.overview()["summary"]["completed_segments"] == 3


def test_p103_a_held_gpu_leaves_the_run_queued_untouched_and_the_worker_continues_when_it_is_free(
    tmp_path: Path, monkeypatch
):
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    owners = install_fake_renderer(monkeypatch, client)
    held = _other_line_takes_gpu(studio)

    # 1) The GPU is held: nothing is claimed, written, submitted or settled, and nothing is paused.
    for _ in range(3):
        assert _once(studio) is None
    assert studio.run_row(run_id) == {
        "status": "QUEUED", "worker_id": None, "lease_id": None, "lease_owner": None, "error_code": None,
    }
    assert {job["status"] for job in studio.job_rows(run_id)} == {"QUEUED"}
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == []
    # The wait itself added nothing to the ledger the three lines share.
    assert studio.leases() == [{"owner": OTHER_LINE, "status": "ACTIVE"}]
    assert (client.queue_calls, owners) == (0, [])

    # 2) The other line lets go: the same Worker's next look continues the run by itself.
    _other_line_lets_go(studio, held)
    refusals: dict[str, dict] = {}

    def late_arriver_is_refused(prompt_id: str) -> None:
        if not refusals:
            with pytest.raises(HTTPException) as info:
                acquire_m4_gpu_lease(studio.factory, studio.settings.data_dir, owner="m4:late", budget_mb=16384)
            refusals["detail"] = info.value.detail
        client.finish(prompt_id)

    client.finish_on_submit = False
    client.on_poll = late_arriver_is_refused
    assert _once(studio) == f"mv-run:{run_id}"
    _completed(studio, run_id, client)
    # While MV produced, the GPU stayed exclusive across the lines...
    assert refusals["detail"]["code"] == "GPU_BUSY_OTHER_LINE"
    assert refusals["detail"]["blocking_line"] == "mv"
    # ...and the lease was asked for once, under this run's owner, and released once at the end.
    assert len(owners) == 1 and owners[0].startswith(f"mv:{run_id}:")
    # (The refused late arrival left its own released row, as every refused admission does.)
    mv_rows = [row for row in studio.leases() if row["owner"].startswith("mv:")]
    assert mv_rows == [{"owner": owners[0], "status": "RELEASED"}]
    assert {row["status"] for row in studio.leases()} == {"RELEASED"}
    assert inspect_gpu_status(studio.factory, studio.settings.data_dir)["busy"] is False
    settled = studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id)
    assert [(row["status"], row["passed"], row["total"]) for row in settled] == [("COMPLETED", 3, 3)]
    # The GPU is theirs again.  (A new owner: the scheduler never re-admits an owner it has
    # already refused, which is exactly why the MV Worker asks under a new owner per attempt.)
    after = acquire_m4_gpu_lease(studio.factory, studio.settings.data_dir, owner="m4:after", budget_mb=16384)
    release_m4_gpu_lease(studio.factory, studio.settings.data_dir, lease_id=after["lease_id"], owner="m4:after")


def test_p103_losing_the_admission_race_hands_the_run_back_to_the_queue_and_the_next_look_gets_in(
    tmp_path: Path, monkeypatch
):
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    race: dict[str, dict] = {}

    def other_line_slips_in() -> None:
        # Taken in the gap between the Worker's look at the ledger and its own admission.
        if not race:
            race["lease"] = _other_line_takes_gpu(studio)

    owners = install_fake_renderer(monkeypatch, client, before_acquire=other_line_slips_in)

    assert _once(studio) is None
    # Back in the queue - not paused, not failed, and not settled as if either had happened.
    assert studio.run_row(run_id) == {
        "status": "QUEUED", "worker_id": None, "lease_id": None, "lease_owner": None, "error_code": None,
    }
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == []
    refused = [row for row in studio.leases() if row["owner"].startswith("mv:")]
    assert [row["status"] for row in refused] == ["RELEASED"]  # the refused attempt holds nothing
    assert client.queue_calls == 0

    _other_line_lets_go(studio, race["lease"])
    assert _once(studio) == f"mv-run:{run_id}"
    _completed(studio, run_id, client)
    # The scheduler keeps a released row per owner, so the second look has to ask as someone new.
    assert len(owners) == 2 and owners[0] != owners[1]
    assert all(owner.startswith(f"mv:{run_id}:") for owner in owners)


def test_p103_pause_resume_and_cancel_are_honoured_while_the_run_waits_for_the_gpu(
    tmp_path: Path, monkeypatch
):
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    install_fake_renderer(monkeypatch, client)
    held = _other_line_takes_gpu(studio)

    assert _once(studio) is None
    assert studio.control("pause", run_id)["status"] == "PAUSED"
    assert _once(studio) is None
    assert studio.run_row(run_id)["status"] == "PAUSED"  # a paused run is never claimed

    assert studio.control("resume", run_id)["status"] == "QUEUED"
    assert _once(studio) is None
    assert studio.run_row(run_id)["status"] == "QUEUED"

    cancelled = studio.control("cancel", run_id)
    assert (cancelled["status"], cancelled["abandoned_unknown_jobs"]) == ("CANCELLED", 0)
    assert {job["status"] for job in studio.job_rows(run_id)} == {"CANCELLED"}

    _other_line_lets_go(studio, held)
    assert _once(studio) is None
    assert studio.run_row(run_id)["status"] == "CANCELLED"
    assert client.queue_calls == 0  # nothing is submitted for a batch the user closed


def test_p103_a_lease_awaiting_reconciliation_is_waited_for_and_never_fails_the_run(
    tmp_path: Path, monkeypatch
):
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    install_fake_renderer(monkeypatch, client)
    stale = _other_line_takes_gpu(studio)
    with studio.factory.begin() as db:
        db.get(ResourceLease, stale["lease_id"]).expires_at = utcnow() - timedelta(seconds=5)
    status = inspect_gpu_status(studio.factory, studio.settings.data_dir)
    assert status["busy"] is True
    assert status["active_leases"] == []
    assert [row["status"] for row in status["reconcile_required"]] == ["RECONCILE_REQUIRED"]

    # Its holder stopped renewing but it is not cleared yet: the run waits, it does not fail.
    assert _once(studio) is None
    assert studio.run_row(run_id) == {
        "status": "QUEUED", "worker_id": None, "lease_id": None, "lease_owner": None, "error_code": None,
    }
    assert studio.audit_payloads("MV_PRODUCTION_RUN_SETTLED", run_id) == []

    # Cleared by the release action: the run continues on the next look.
    release_m4_gpu_lease(
        studio.factory, studio.settings.data_dir, lease_id=stale["lease_id"], owner=OTHER_LINE, reconciled=True
    )
    assert _once(studio) == f"mv-run:{run_id}"
    _completed(studio, run_id, client)


def test_p103_an_mv_lease_left_by_a_dead_worker_is_released_by_the_worker_tick(tmp_path: Path):
    """A dead MV Worker must not lock the GPU against all three lines.

    ``reconcile_dead_renderer_leases`` is the reconciliation every Worker tick starts with, and
    ``release_dead_renderer_lease`` is its one release.  An MV lease stops being renewed when
    its Worker dies; it must reach that release by itself - without any line first having to
    ask for admission and be refused - and be released once its renderer is provably gone.
    """
    from shine.worker import recover_expired_jobs

    studio = MVStudio(tmp_path / "ledger")
    data_dir = studio.settings.data_dir
    gone = acquire_mv_gpu_lease(
        studio.factory, data_dir, owner="mv:run-of-a-dead-worker:deadbeef", budget_mb=16384
    )
    with studio.factory.begin() as db:
        db.get(ResourceLease, gone["lease_id"]).expires_at = utcnow() - timedelta(seconds=5)
    assert [row["status"] for row in studio.leases()] == ["ACTIVE"]  # expired, not yet relabelled
    assert inspect_gpu_status(studio.factory, data_dir)["busy"] is True

    for _ in range(2):  # the second tick finds nothing left to release
        recover_expired_jobs(studio.factory, "worker-new", settings=studio.settings, comfy_client=object())

    assert studio.leases() == [{"owner": "mv:run-of-a-dead-worker:deadbeef", "status": "RELEASED"}]
    assert inspect_gpu_status(studio.factory, data_dir)["busy"] is False
