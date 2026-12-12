"""Lifecycle, recovery and ownership behaviour of the MV lyrics / singer analysis.

These are the plan's §16.2 cases that the pure alignment / clustering module does not cover:
two tabs at once, a cancel while a model stage runs, a Worker that dies, a result that
finishes late, and which processes and files belong to the work.  Model stages are stand-ins
unless a test says so; nothing here is a claim about how well the models align a real song.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine.comfyops.handoff_startup import release_dead_renderer_lease
from shine.comfyops.installer import process_identity
from shine.comfyops.isolated_stage import WindowsJob
from shine.comfyops.models import ResourceLease
from shine.comfyops.owned_process import (
    CREATE_SUSPENDED,
    inspect_named_group,
    named_group_active_processes,
    resume_process_threads,
    terminate_named_group,
)
from shine.media.output_layout import _referenced_paths
from shine.models import AgentTaskRecord, utcnow
from shine.mv import audio_analysis as aa
from shine.mv.audio_analysis import (
    advance_mv_audio_analysis,
    cancel_mv_audio_analysis,
    queue_mv_audio_analysis,
    suggest_singer_anchor,
)
from shine.mv.models import MVMusicAnalysis, MVProject
from shine.mv.service import get_mv_workspace_overview, import_music_master, update_mv_settings
from tests.mv_closeout_support import MVStudio, make_wav

WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="named Job Objects exist on Windows only")


class _Studio(MVStudio):
    """The shared MV project, read through the overview the Web workbench really serves."""

    def overview(self) -> dict[str, Any]:
        with self.factory() as db:
            return get_mv_workspace_overview(db, self.pid, settings=self.settings)


@pytest.fixture
def analysis_ready(monkeypatch):
    """The optional models are not installed in an isolated test data dir; the queue itself is under test."""
    monkeypatch.setattr(
        "shine.mv.audio_analysis.mv_audio_analysis_readiness",
        lambda settings: {"status": "READY", "missing": []},
    )


def _unit_vec(angle_deg: float, dim: int = 16) -> list[float]:
    rad = math.radians(angle_deg)
    vec = [0.0] * dim
    vec[0] = math.cos(rad)
    vec[1] = math.sin(rad)
    return vec


def _queue(studio: _Studio, **kwargs: Any) -> str:
    with studio.factory.begin() as db:
        return queue_mv_audio_analysis(db, studio.settings, studio.pid, **kwargs)["task_id"]


def _task(studio: _Studio, task_id: str) -> AgentTaskRecord:
    with studio.factory() as db:
        row = db.get(AgentTaskRecord, task_id)
        assert row is not None
        db.expunge(row)
        return row


def _task_ids(studio: _Studio) -> list[str]:
    with studio.factory() as db:
        return [
            row.id
            for row in db.scalars(
                select(AgentTaskRecord)
                .where(
                    AgentTaskRecord.project_id == studio.pid,
                    AgentTaskRecord.role_id == aa.MV_AUDIO_ANALYSIS_ROLE,
                )
                .order_by(AgentTaskRecord.created_at.asc())
            ).all()
        ]


def _set_lyrics(studio: _Studio, text: str) -> None:
    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lyrics_text=text)


def _canned_executor(calls: list[str] | None = None):
    """Stands in for every model stage: separation is absent, aligning and embedding answer."""

    def executor(*, stage, db, settings, master_abs, work_dir, trace, on_child_started):
        if calls is not None:
            calls.append(stage)
        if stage.startswith("align_chunk:"):
            return {
                "chunk_index": int(stage.split(":", 1)[1]),
                "status": "completed",
                "audio_source": "master_fallback",
                "words": [{"text": ch, "start_time": 1.0 + 0.5 * i, "end_time": 1.5 + 0.5 * i}
                          for i, ch in enumerate("夜风轻轻吹过")],
            }
        if stage == "embed":
            return {
                "status": "completed",
                "audio_source": "master_fallback",
                "observations": [
                    {
                        "window_id": "w0",
                        "line_id": "line-001",
                        "start_sample": 48000 * 1,
                        "end_sample": 48000 * 3,
                        "rms": 0.1,
                        "leakage_ratio": 0.1,
                        "embedding": _unit_vec(0),
                    }
                ],
            }
        return {"status": "not_run", "reason": "NOT_INSTALLED"}

    return executor


def _drive(studio: _Studio, executor=None, *, limit: int = 12) -> list[str]:
    """Advance the Worker tick by tick, exactly as the resident Worker would."""
    actions: list[str] = []
    for _ in range(limit):
        acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=executor)
        if acted is None:
            break
        actions.append(acted)
    return actions


def _dead_owner_identity() -> tuple[int, str]:
    """The pid and birth of a process that has really exited."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.4)"])
    try:
        birth = process_identity(child.pid)
    finally:
        child.wait(timeout=15)
    assert birth and process_identity(child.pid) is None
    return child.pid, str(birth)


def _mark_worker_dead(
    studio: _Studio,
    task_id: str,
    *,
    owner: tuple[int, str],
    child_job_name: str | None,
    expired: bool = True,
) -> None:
    """Leave the task exactly as a Worker that vanished mid-stage would: RUNNING, unattended."""
    with studio.factory.begin() as db:
        row = db.get(AgentTaskRecord, task_id)
        trace = dict(row.trace or {})
        trace["owner"] = {"worker_id": "worker-that-died", "pid": owner[0], "birth": owner[1]}
        trace["child_pid"] = None
        trace["child_birth"] = None
        trace["child_job_name"] = child_job_name
        trace["stage_lease_id"] = "lease-of-dead-worker"
        row.trace = trace
        row.status = "RUNNING"
        row.lease_owner = "worker-that-died"
        row.lease_expires_at = utcnow() + (timedelta(seconds=-400) if expired else timedelta(seconds=400))
        row.state_version = int(row.state_version or 0) + 1


def _spawn_in_named_job(job_name: str, script: str) -> tuple[WindowsJob, subprocess.Popen]:
    """Launch a sleeping Python the way the analysis launches its model process."""
    job = WindowsJob(name=job_name)
    child = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | CREATE_SUSPENDED,
    )
    try:
        job.attach(child.pid)
        resume_process_threads(child.pid)
    except BaseException:
        job.close()
        child.kill()
        child.wait(timeout=10)
        raise
    return job, child


def _wait_for(predicate, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached in time")


# ---------------------------------------------------------------------------
# 1. Process ownership: the named Job is the proof, and it is never assumed
# ---------------------------------------------------------------------------


@WINDOWS_ONLY
def test_child_first_runs_inside_its_named_job_so_grandchildren_are_owned_too(tmp_path: Path):
    job_name = "Local\\ShineMVHandoff-" + "a1" * 16
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import pathlib, subprocess, sys, time\n"
        "grand = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(grand.pid))\n"
        "time.sleep(120)\n"
    )
    job, child = _spawn_in_named_job(job_name, script)
    try:
        _wait_for(pid_file.is_file)
        grand_pid = int(pid_file.read_text())
        # The grandchild was started by a process that was already a job member, so it is one too.
        assert inspect_named_group(job_name, grand_pid, process_identity(grand_pid)) is True
        assert named_group_active_processes(job_name) >= 2
        evidence = terminate_named_group(job_name)
        assert evidence["active_processes"] == 0
        # Leaving the job and the process object being signalled are two kernel steps: a member
        # that has left the job can no longer run, and its object follows within moments.
        _wait_for(lambda: process_identity(grand_pid) is None and process_identity(child.pid) is None)
    finally:
        job.close()


@WINDOWS_ONLY
def test_analysis_child_runs_in_the_stage_job_and_leaves_nothing_behind(tmp_path: Path):
    job_name = "Local\\ShineMVHandoff-" + "b2" * 16
    seen: dict[str, Any] = {}
    work_dir = tmp_path / "analysis" / "work"
    with pytest.raises(RuntimeError, match="MV_SDK_CHILD_FAILED:SDK_ROLE_METHOD_CONTRACT_INVALID"):
        aa._run_sdk_child_owned(
            python_exe=Path(sys.executable),
            package_dirs=[],
            request_body={"role": "mv", "method": "nope", "kwargs": {}, "versions": {}, "package": {"files": []}},
            timeout_s=60,
            on_child_started=lambda pid, birth, name: seen.update(pid=pid, birth=birth, job=name),
            work_dir=work_dir,
            job_name=job_name,
        )
    assert seen["job"] == job_name
    assert process_identity(seen["pid"]) is None  # the model process has really exited
    assert named_group_active_processes(job_name) == 0  # and so has everything it could have started
    assert list(work_dir.iterdir()) == []  # the request / answer folder went with it


def _add_lease(studio: _Studio, lease_id: str, owner: str, *, expires_in_s: float) -> None:
    with studio.factory.begin() as db:
        db.add(
            ResourceLease(
                id=lease_id,
                owner=owner,
                gpu="gpu-0",
                budget_mb=2560,
                exclusive=True,
                priority=100,
                status="ACTIVE",
                heartbeat_at=utcnow() + timedelta(seconds=min(0.0, expires_in_s)),
                expires_at=utcnow() + timedelta(seconds=expires_in_s),
            )
        )


@WINDOWS_ONLY
@pytest.mark.integration
def test_orphan_analysis_lease_is_released_only_once_its_job_is_empty(tmp_path: Path, analysis_ready):
    studio = _Studio(tmp_path)
    task_id = _queue(studio)
    lease_id = "lease-mv-audio-orphan"
    job_name = aa.mv_audio_stage_job_name(task_id, lease_id)
    _add_lease(studio, lease_id, f"mv-audio:{task_id}:separate", expires_in_s=-500)
    job, _child = _spawn_in_named_job(job_name, "import time; time.sleep(120)")
    try:
        # The Worker died and its lease expired, but the model process it launched is alive:
        # the lease is a claim on that process, so it keeps blocking every later admission.
        with studio.factory() as db:
            assert release_dead_renderer_lease(db, db.get(ResourceLease, lease_id)) is False
        with studio.factory() as db:
            assert db.get(ResourceLease, lease_id).status == "ACTIVE"
        terminate_named_group(job_name)
        with studio.factory.begin() as db:
            assert release_dead_renderer_lease(db, db.get(ResourceLease, lease_id)) is True
        with studio.factory() as db:
            assert db.get(ResourceLease, lease_id).status == "RELEASED"
    finally:
        job.close()

    # A lease that is still being renewed is never released, however empty its job is.
    _add_lease(studio, "lease-mv-audio-live", f"mv-audio:{task_id}:embed", expires_in_s=400)
    with studio.factory() as db:
        assert release_dead_renderer_lease(db, db.get(ResourceLease, "lease-mv-audio-live")) is False
    with studio.factory() as db:
        assert db.get(ResourceLease, "lease-mv-audio-live").status == "ACTIVE"


# ---------------------------------------------------------------------------
# 2. Queue: two tabs, a cancel, a dead Worker, a result that finishes late
# ---------------------------------------------------------------------------


def _ready(monkeypatch) -> None:
    monkeypatch.setattr(
        aa, "mv_audio_analysis_readiness", lambda settings: {"status": "READY", "missing": []}
    )


def _analysis_rows(studio: _Studio) -> dict[str, MVMusicAnalysis]:
    """The enhanced analyses of the work, by the task that produced them."""
    with studio.factory() as db:
        rows = db.scalars(
            select(MVMusicAnalysis)
            .where(MVMusicAnalysis.project_id == studio.pid, MVMusicAnalysis.analyzer_name == "mv_lyrics_singer_v1")
            .order_by(MVMusicAnalysis.created_at.asc())
        ).all()
        return {row.source_task_id: row for row in rows}


@pytest.mark.integration
def test_two_tabs_queueing_at_once_leave_one_task_and_the_callers_work_intact(tmp_path, monkeypatch):
    studio = _Studio(tmp_path)
    _ready(monkeypatch)
    _set_lyrics(studio, "夜风轻轻吹过")
    competing: dict[str, Any] = {}

    def other_tab_commits_first(settings):
        # This session has already looked and found no task when the other tab commits its own.
        if not competing:
            monkeypatch.setattr(aa, "mv_audio_analysis_readiness", lambda _s: {"status": "READY", "missing": []})
            competing["task_id"] = _queue(studio, idempotency_key="tab-b")
        return {"status": "READY", "missing": []}

    monkeypatch.setattr(aa, "mv_audio_analysis_readiness", other_tab_commits_first)
    with studio.factory.begin() as db:
        project = db.get(MVProject, studio.pid)
        project.director_intent = "霓虹雨夜"  # another change of the same save, not written yet
        res = queue_mv_audio_analysis(db, studio.settings, studio.pid, idempotency_key="tab-a")
    assert res["reused"] is True
    assert res["task_id"] == competing["task_id"]
    assert _task_ids(studio) == [competing["task_id"]]
    with studio.factory() as db:
        # The lost race cost the caller nothing: its own change in the same transaction landed.
        assert db.get(MVProject, studio.pid).director_intent == "霓虹雨夜"


@pytest.mark.integration
def test_cancel_during_a_stage_waits_for_the_child_exit_proof(tmp_path, monkeypatch):
    studio = _Studio(tmp_path)
    _ready(monkeypatch)
    _set_lyrics(studio, "夜风轻轻吹过")
    task_id = _queue(studio)

    def cancel_from_the_page(*, stage, db, settings, master_abs, work_dir, trace, on_child_started):
        on_child_started(4242, "99", "Local\\ShineMVHandoff-" + "c3" * 16)
        with studio.factory.begin() as other:
            return cancel_mv_audio_analysis(other, studio.settings, studio.pid)

    # The child's exit cannot be confirmed: the cancel is only requested, and the task stays
    # with its Worker, whose guarded write-back settles it once the stage has returned.
    monkeypatch.setattr(
        aa,
        "stop_mv_audio_child_for_task",
        lambda trace: {"stopped": False, "reason": "child_membership_unconfirmed"},
    )
    acted = advance_mv_audio_analysis(
        studio.factory, studio.settings, "worker-test", stage_executor=cancel_from_the_page,
    )
    assert acted == f"mv-audio-analysis:separate:{task_id}"
    task = _task(studio, task_id)
    assert task.status == "CANCELLED"
    assert task.error_code == "CANCELLED_BY_USER"
    assert task.lease_owner is None and task.lease_expires_at is None
    assert task.trace["completed_stages"] == ["separate"]  # what really finished is kept as evidence

    # The named job was terminated and the kernel confirmed it empty: the cancel settles at
    # once, and the Worker's later write-back no longer owns the task, so it writes nothing.
    task_id = _queue(studio, force_retry=True, idempotency_key="again")
    monkeypatch.setattr(
        aa, "stop_mv_audio_child_for_task", lambda trace: {"stopped": True, "reason": "terminated_named_job"}
    )
    advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=cancel_from_the_page)
    task = _task(studio, task_id)
    assert task.status == "CANCELLED"
    assert task.trace["completed_stages"] == []


@pytest.mark.integration
def test_dead_worker_resumes_from_its_checkpoint_only_once_its_child_is_gone(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("named Job Objects exist on Windows only")
    studio = _Studio(tmp_path)
    _ready(monkeypatch)
    _set_lyrics(studio, "夜风轻轻吹过")
    task_id = _queue(studio)
    calls: list[str] = []
    executor = _canned_executor(calls)
    _drive(studio, executor, limit=1)  # "separate" is checkpointed
    assert calls == ["separate"]

    dead = _dead_owner_identity()
    gone_job = "Local\\ShineMVHandoff-" + "d4" * 16
    WindowsJob(name=gone_job).close()  # the job existed and is gone: nothing of the stage survives
    _mark_worker_dead(studio, task_id, owner=dead, child_job_name=gone_job)
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=executor)
    assert acted == f"mv-audio-analysis:resumed:{task_id}"
    task = _task(studio, task_id)
    assert task.status == "QUEUED" and task.lease_owner is None
    assert task.trace["completed_stages"] == ["separate"]
    assert "child_job_name" not in task.trace and "stage_lease_id" not in task.trace

    live_job_name = "Local\\ShineMVHandoff-" + "d5" * 16
    job, live = _spawn_in_named_job(live_job_name, "import time; time.sleep(120)")
    try:
        # A Worker that is still alive and still inside its lease keeps its task untouched.
        _mark_worker_dead(
            studio, task_id, owner=(live.pid, str(process_identity(live.pid))), child_job_name=gone_job, expired=False
        )
        before = _task(studio, task_id).state_version
        acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=executor)
        assert acted is None
        assert _task(studio, task_id).state_version == before

        # A dead Worker whose model process is still running: nothing is preempted or restarted.
        _mark_worker_dead(studio, task_id, owner=dead, child_job_name=live_job_name)
        acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=executor)
        assert acted is None
        task = _task(studio, task_id)
        assert task.status == "RUNNING" and task.lease_owner == "worker-that-died"
        assert task.trace["recovery_note"].startswith("child_alive_or_unverifiable:")
        assert calls == ["separate"]  # the stage was never started a second time
    finally:
        job.close()
    live.wait(timeout=15)

    # With the child gone the checkpoint continues where it stopped, not from the beginning.
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=executor)
    assert acted == f"mv-audio-analysis:resumed:{task_id}"
    _drive(studio, executor)
    assert _task(studio, task_id).status == "COMPLETED"
    assert calls.count("separate") == 1


@pytest.mark.integration
def test_finished_report_whose_row_was_lost_is_committed_once_and_only_if_it_verifies(tmp_path, monkeypatch):
    studio = _Studio(tmp_path)
    _ready(monkeypatch)
    _set_lyrics(studio, "夜风轻轻吹过")
    task_id = _queue(studio)
    _drive(studio, _canned_executor())
    first = _task(studio, task_id)
    assert first.status == "COMPLETED"
    analysis_id = first.trace["analysis_id"]
    with studio.factory() as db:
        row = db.get(MVMusicAnalysis, analysis_id)
        input_sha = row.input_sha256
        report_path = studio.settings.data_dir / row.derived_artifacts_json["final_report_path"]
    assert report_path.is_file()

    # The report file was written and the database write was lost with the Worker.
    with studio.factory.begin() as db:
        db.delete(db.get(MVMusicAnalysis, analysis_id))
    _mark_worker_dead(studio, task_id, owner=_dead_owner_identity(), child_job_name=None)
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test")
    assert acted == f"mv-audio-analysis:recovered:{task_id}"
    recovered = _task(studio, task_id)
    assert recovered.status == "COMPLETED"
    assert recovered.trace["recovery_note"] == "committed_from_verified_artifact"
    rows = _analysis_rows(studio)
    assert set(rows) == {task_id}
    assert rows[task_id].input_sha256 == input_sha
    assert rows[task_id].report_json["input_sha256"] == input_sha
    assert advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test") is None  # never a second row

    # A report that no longer matches the task's own input is not committed: the task is redone.
    report_path.write_text(json.dumps({"input_sha256": "0" * 64, "report": {}, "derived": {}}), encoding="utf-8")
    with studio.factory.begin() as db:
        db.delete(db.get(MVMusicAnalysis, rows[task_id].id))
    _mark_worker_dead(studio, task_id, owner=_dead_owner_identity(), child_job_name=None)
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test")
    assert acted == f"mv-audio-analysis:resumed:{task_id}"
    assert _task(studio, task_id).status == "QUEUED"
    assert _analysis_rows(studio) == {}


@pytest.mark.integration
def test_a_result_of_an_older_input_never_passes_as_the_current_one(tmp_path, monkeypatch):
    studio = _Studio(tmp_path)
    _ready(monkeypatch)
    _set_lyrics(studio, "第一版歌词")
    old_task = _queue(studio)
    _drive(studio, _canned_executor(), limit=1)
    # The user edits the lyrics while the first analysis is between two stages.
    _set_lyrics(studio, "第二版歌词")
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test", stage_executor=_canned_executor())
    assert acted == f"mv-audio-analysis:superseded:{old_task}"
    old = _task(studio, old_task)
    assert old.status == "CANCELLED" and old.error_code == aa.SUPERSEDED_CODE
    assert _analysis_rows(studio) == {}  # nothing was produced for an input that is no longer current
    assert studio.overview()["audio_analysis"]["current_analysis"] is None

    new_task = _queue(studio)
    _drive(studio, _canned_executor())
    block = studio.overview()["audio_analysis"]
    assert block["current_analysis"]["source_task_id"] == new_task
    assert block["task"]["id"] == new_task and block["task"]["status"] == "COMPLETED"

    # Coming back to the earlier lyrics resumes that task with its finished stage, and its own
    # result then stands next to the other one; neither is overwritten by the other.
    _set_lyrics(studio, "第一版歌词")
    with studio.factory.begin() as db:
        again = queue_mv_audio_analysis(db, studio.settings, studio.pid)
    assert again["reused"] is False and again["task_id"] == old_task
    assert _task(studio, old_task).trace["completed_stages"] == ["separate"]
    _drive(studio, _canned_executor())
    assert studio.overview()["audio_analysis"]["current_analysis"]["source_task_id"] == old_task
    _set_lyrics(studio, "第二版歌词")
    assert studio.overview()["audio_analysis"]["current_analysis"]["source_task_id"] == new_task
    assert set(_analysis_rows(studio)) == {old_task, new_task}


@pytest.mark.integration
def test_without_the_optional_models_manual_mv_work_is_untouched(tmp_path):
    studio = _Studio(tmp_path)  # the real readiness of an isolated data dir: nothing is installed
    studio.arrange()
    studio.shoot()
    before = studio.overview()
    block = before["audio_analysis"]
    assert block["capability_ready"] is False
    assert block["task"] is None and block["current_analysis"] is None

    with studio.factory.begin() as db:
        with pytest.raises(HTTPException) as exc_info:
            queue_mv_audio_analysis(db, studio.settings, studio.pid)
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "MV_AUDIO_ANALYSIS_NOT_READY"
    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lyrics_text="没有模型也能手排", settings=studio.settings)
    run = studio.start(idempotency_key="manual-without-models")
    assert isinstance(run, dict) and run
    assert _task_ids(studio) == []
    after = studio.overview()
    assert after["audio_analysis"]["task"] is None
    assert {s["segment_key"]: s["selection"]["status"] for s in after["timeline"]["segments"]} == {
        s["segment_key"]: s["selection"]["status"] for s in before["timeline"]["segments"]
    }


# ---------------------------------------------------------------------------
# 3. The real stage executor over a stand-in model process
# ---------------------------------------------------------------------------


class _FakeModelProcess:
    """Stands where the managed model process stands: it is handed the same requests."""

    def __init__(self, *, transcripts: list[str] | None = None, vectors: list[list[float]] | None = None,
                 delay_samples: int = 0, delay_reliable: bool = True):
        self.calls: list[dict[str, Any]] = []
        self.transcripts = list(transcripts or [])
        self.vectors = vectors or [_unit_vec(0)]
        self.delay_samples = delay_samples
        self.delay_reliable = delay_reliable
        self.chunk_lengths: list[float] = []  # seconds of audio each align / transcribe call was given

    def __call__(self, *, python_exe, package_dirs, request_body, timeout_s, on_child_started, work_dir, job_name=None):
        import wave

        role, kwargs = request_body["role"], request_body["kwargs"]
        self.calls.append(json.loads(json.dumps(request_body)))
        pid = os.getpid()
        on_child_started(pid, str(process_identity(pid)), job_name)
        if role == "separate":
            out = Path(kwargs["output_vocals_path"])
            out.parent.mkdir(parents=True, exist_ok=True)
            make_wav(out, freq=520.0)  # a different tone from the master: provably not the master file
            return {
                "is_mock": False,
                "output_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
                "sample_rate": 48000,
                "channels": 1,
                "samples": 48000 * 12,
                "device": "cuda:0",
                "measured_delay_samples": self.delay_samples,
                "delay_confidence": 14.0 if self.delay_reliable else 2.0,
                "delay_reliable": self.delay_reliable,
            }
        if role in {"asr", "align"}:
            with wave.open(str(kwargs["audio_path"]), "rb") as audio:
                self.chunk_lengths.append(audio.getnframes() / float(audio.getframerate()))
        if role == "asr":
            text = self.transcripts.pop(0) if self.transcripts else ""
            return {
                "is_mock": False,
                "transcript": {"text": text, "language": "Chinese", "speaker": "UNKNOWN", "confidence": 0},
            }
        if role == "align":
            # One word per character, spread evenly over the middle of the chunk it was given.
            chars = [ch for ch in str(kwargs["text"]) if ch.strip() and ch not in "，。！？!?；;,. \n"]
            step = min(0.6, max(0.05, (self.chunk_lengths[-1] - 2.0) / max(1, len(chars))))
            return {
                "is_mock": False,
                "words": [
                    {"text": ch, "start_time": round(1.0 + step * i, 4), "end_time": round(1.0 + step * (i + 1), 4)}
                    for i, ch in enumerate(chars)
                ],
            }
        if role == "embed":
            windows = kwargs["windows"]
            return {
                "is_mock": False,
                "observations": [
                    {**win, "rms": 0.2, "leakage_ratio": 0.1, "embedding": self.vectors[i % len(self.vectors)]}
                    for i, win in enumerate(windows)
                ],
            }
        raise AssertionError(role)

    def calls_for(self, role: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["role"] == role]


def _install_fake_model(monkeypatch, tmp_path: Path, child: _FakeModelProcess) -> None:
    """Every optional model present, the managed interpreter at hand, and the child replaced."""
    monkeypatch.setattr(
        aa,
        "mv_audio_analysis_readiness",
        lambda settings: {
            "status": "READY",
            "missing": [],
            "components": {
                cid: {"ready": True}
                for cid in ("melband-roformer-vocals", "qwen3-forced-aligner-0.6b", "campplus-cn-common")
            },
            "review_runtime_dir": str(tmp_path / "review-runtime"),
            "mv_audio_runtime_dir": str(tmp_path / "mv-audio-runtime"),
            "mv_overlay_ready": True,
            "review_overlay_ready": True,
            "asr_reused_ready": True,
        },
    )
    monkeypatch.setattr(aa, "_resolve_managed_python", lambda db, settings: Path(sys.executable))
    monkeypatch.setattr(aa, "_probe_versions", lambda python_exe, package_dirs, names: {})
    monkeypatch.setattr(aa, "_run_sdk_child_owned", child)


def _current_report(studio: _Studio) -> tuple[Any, dict[str, Any]]:
    block = studio.overview()["audio_analysis"]
    assert block["current_analysis"] is not None, block
    with studio.factory() as db:
        row = db.get(MVMusicAnalysis, block["current_analysis"]["id"])
        db.expunge(row)
    return row, block["current_analysis"]["report"]


@pytest.mark.integration
def test_separation_is_done_once_per_master_and_redone_when_its_file_no_longer_verifies(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is needed to cut the analysis chunks")
    studio = _Studio(tmp_path)
    child = _FakeModelProcess()
    _install_fake_model(monkeypatch, tmp_path, child)
    _set_lyrics(studio, "夜风轻轻吹过")
    _queue(studio)
    _drive(studio)
    row, report = _current_report(studio)
    assert report["audio_source"] == "separated_vocals"
    assert report["lyric_lines"][0]["text"] == "夜风轻轻吹过"
    assert len(report["clusters"]) == 1
    assert len(child.calls_for("separate")) == 1
    sep_dir = aa._separation_dir(studio.settings, studio.pid, str(report["master_sha256"]))
    vocals = sep_dir / "vocals.wav"
    assert vocals.is_file() and (sep_dir / "vocals.meta.json").is_file()
    assert len(child.chunk_lengths) == 1 and abs(child.chunk_lengths[0] - 12.0) < 0.05
    with studio.factory() as db:
        owned = _referenced_paths(db, studio.pid)
    assert row.derived_artifacts_json["vocals_path"] in owned
    assert row.derived_artifacts_json["final_report_path"] in owned

    # Another lyrics edit analyses the same master: the separation is reused, not recomputed.
    _set_lyrics(studio, "星光落在肩头")
    _queue(studio)
    _drive(studio)
    _, second = _current_report(studio)
    assert second["lyric_lines"][0]["text"] == "星光落在肩头"
    assert second["audio_source"] == "separated_vocals"
    assert len(child.calls_for("separate")) == 1
    assert second["separation_delay"]["measured_delay_samples"] == 0

    # A copy whose bytes no longer match what was recorded is never trusted for timing.
    data = vocals.read_bytes()
    vocals.write_bytes(data[:-4096] + bytes(4096))
    _set_lyrics(studio, "月色慢慢升起")
    _queue(studio)
    _drive(studio)
    _, third = _current_report(studio)
    assert len(child.calls_for("separate")) == 2
    assert third["audio_source"] == "separated_vocals"
    assert vocals.read_bytes() == data


def _master_sha(studio: _Studio) -> str:
    return str(studio.overview()["master"]["sha256"])


def _master_file(studio: _Studio) -> Path:
    with studio.factory() as db:
        from shine.mv.models import MVMusicMaster

        master = db.get(MVMusicMaster, db.get(MVProject, studio.pid).current_master_id)
        return studio.settings.data_dir / master.storage_path


@pytest.mark.integration
def test_a_measured_separation_offset_is_compensated_or_flagged_never_assumed(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is needed to cut the analysis chunks")
    studio = _Studio(tmp_path)
    child = _FakeModelProcess(delay_samples=4800)  # the separated vocals lag the master by 100 ms at 48 kHz
    _install_fake_model(monkeypatch, tmp_path, child)
    _set_lyrics(studio, "夜风轻轻吹过")
    _queue(studio)
    _drive(studio)
    row, report = _current_report(studio)
    delay = report["separation_delay"]
    assert delay["measured_delay_samples"] == 4800 and delay["delay_reliable"] is True
    assert delay["effective_delay_samples"] == 4800 and delay["needs_manual_sync"] is False
    # The window handed to the aligner starts 100 ms into the derived file, so its own clock is
    # the master's; the same offset is what the embedder applies to every window.
    assert abs(child.chunk_lengths[0] - 11.9) < 0.05
    assert child.calls_for("align")[0]["kwargs"]["audio_path"] != str(_master_file(studio))
    assert child.calls_for("embed")[0]["kwargs"]["delay_samples"] == 4800
    assert row.derived_artifacts_json["needs_manual_sync"] is False
    assert "补偿" in delay["note"]

    # An offset that could not be measured reliably is neither applied nor hidden.
    shaky = _FakeModelProcess(delay_samples=4800, delay_reliable=False)
    _install_fake_model(monkeypatch, tmp_path, shaky)
    other = _Studio(tmp_path / "unreliable")
    _set_lyrics(other, "月色慢慢升起")
    _queue(other)
    _drive(other)
    row, report = _current_report(other)
    delay = report["separation_delay"]
    assert len(shaky.calls_for("separate")) == 1
    assert delay["measured_delay_samples"] == 4800 and delay["delay_reliable"] is False
    assert delay["effective_delay_samples"] == 0 and delay["needs_manual_sync"] is True
    assert row.derived_artifacts_json["needs_manual_sync"] is True
    assert "无法可靠测量" in delay["note"]


@pytest.mark.integration
def test_no_lyrics_recognition_is_a_draft_and_a_same_song_anchor_is_advisory(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg cuts the analysis chunks")
    studio = _Studio(tmp_path)
    _install_fake_model(monkeypatch, tmp_path, _FakeModelProcess(transcripts=["夜风轻轻吹过。星光落在肩头。 "]))
    _queue(studio)
    _drive(studio)
    row, report = _current_report(studio)
    assert report["lyrics_origin"] == "asr_draft"
    assert "夜风轻轻吹过" in report["asr_draft_text"]
    assert "星光落在肩头" in report["lyrics_source_text"]
    overview = studio.overview()
    assert overview["settings"]["lyrics_text"] == ""
    assert overview["timeline"]["music_performance"] is None
    assert report["clusters"]
    clip = report["clusters"][0]["representative_clips"][0]
    with studio.factory() as db:
        anchor = suggest_singer_anchor(
            db, project_id=studio.pid, analysis_id=row.id,
            start_sample=clip["start_sample"], end_sample=clip["end_sample"],
        )
    assert anchor["window_count"] > 0
    assert anchor["scores"][0]["cluster_id"] == report["clusters"][0]["cluster_id"]
    assert studio.overview()["timeline"]["music_performance"] is None


@pytest.mark.integration
def test_worker_aligns_a_long_master_in_bounded_chunks_without_merging_repeated_lyrics(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg builds and cuts the analysis master")
    studio = _Studio(tmp_path)
    wav = tmp_path / "long.wav"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=16000:duration=315", str(wav)], check=True)
    with studio.factory.begin() as db:
        import_music_master(db, studio.settings, studio.pid, filename=wav.name, raw_bytes=wav.read_bytes())
    child = _FakeModelProcess()
    _install_fake_model(monkeypatch, tmp_path, child)
    _set_lyrics(studio, (
        "[00:01.00]夜风轻轻吹过\n[01:16.00]长夜听见回声\n[02:30.00]夜风轻轻吹过\n"
        "[03:43.00]温柔灯光落下\n[04:57.00]夜风轻轻吹过"
    ))
    task_id = _queue(studio)

    def no_separator(*, stage, **kwargs):
        if stage == "separate":
            return {"status": "not_run", "reason": "test master fallback"}
        return aa._default_stage_executor(stage=stage, **kwargs)

    _drive(studio, no_separator)
    assert _task(studio, task_id).status == "COMPLETED"
    _, report = _current_report(studio)
    assert report["audio_source"] == "master_fallback"
    assert len(report["chunks"]) == 5
    assert len(child.calls_for("align")) == 5
    assert max(child.chunk_lengths) <= 120
    repeated = [line for line in report["lyric_lines"] if line["text"] == "夜风轻轻吹过"]
    assert len({line["occurrence_id"] for line in repeated}) == 3
    assert all(line["start_sample"] is not None for line in repeated)
    assert [line["start_sample"] for line in repeated] == sorted({line["start_sample"] for line in repeated})

