"""M2: the server decides a batch under a database transaction, not in one process's memory.

Every test here uses the real SQLite ledger on disk, one connection per caller and real
concurrent threads.  What is being pinned: a project never runs two batches at once, a repeated
idempotency key is answered with the batch it already produced (and refused when the request
differs), a key belongs to its project only, and a refused or crashed freeze leaves no batch,
no orphan job, no frozen timeline and no ownerless slice behind.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

import shine.mv.service as mv_service
from shine.db import make_engine, make_session_factory
from shine.mv.models import (
    MV_ACTIVE_RUN_STATUSES,
    MVMusicMaster,
    MVProductionRun,
    MVProject,
    MVRenderJob,
    MVSegment,
    MVTimelineRevision,
)
from shine.mv.service import (
    create_mv_project,
    get_mv_workspace_overview,
    import_music_master,
    save_timeline_segments,
    start_mv_production_run,
    upload_mv_reference_asset,
)
from tests.mv_closeout_support import MVStudio, make_png, make_wav

pytestmark = pytest.mark.integration


def _start(studio: MVStudio, **kwargs):
    """Start a batch on its own connection, as one HTTP request would."""
    with studio.factory() as db:
        try:
            result = start_mv_production_run(db, studio.settings, studio.pid, **kwargs)
            db.commit()
            return result
        except HTTPException as exc:
            db.rollback()
            return exc


def _active_runs(studio: MVStudio, project_id: str | None = None) -> list[MVProductionRun]:
    with studio.factory() as db:
        stmt = select(MVProductionRun).where(MVProductionRun.status.in_(MV_ACTIVE_RUN_STATUSES))
        if project_id:
            stmt = stmt.where(MVProductionRun.project_id == project_id)
        return list(db.scalars(stmt).all())


def _run_count(studio: MVStudio) -> int:
    with studio.factory() as db:
        return int(db.scalar(select(func.count()).select_from(MVProductionRun)) or 0)


def _job_count(studio: MVStudio) -> int:
    with studio.factory() as db:
        return int(db.scalar(select(func.count()).select_from(MVRenderJob)) or 0)


def _second_project(studio: MVStudio, title: str = "Second Song") -> str:
    """A second, fully arranged MV project inside the same ledger (same database file)."""
    with studio.factory.begin() as db:
        pid = create_mv_project(db, title=title, width=640, height=384, max_segment_s=5.5)["id"]
        import_music_master(
            db,
            studio.settings,
            pid,
            filename="song.wav",
            raw_bytes=make_wav(studio.root / f"{title}.wav", freq=392.0).read_bytes(),
        )
        ref = upload_mv_reference_asset(
            db,
            studio.settings,
            pid,
            filename="second-singer.png",
            raw_bytes=make_png(studio.root / "second-singer.png", "green").read_bytes(),
            content_type="image/png",
            role="subject",
            name="Singer",
        )
    with studio.factory.begin() as db:
        overview = get_mv_workspace_overview(db, pid)
        segments = []
        for seg in overview["timeline"]["segments"]:
            segments.append(
                {
                    "segment_key": seg["segment_key"],
                    "start_sample": seg["start_sample"],
                    "end_sample": seg["end_sample"],
                    "performance_mode": seg["performance_mode"],
                    "audio_lock_mode": seg["audio_lock_mode"],
                    "continuity_mode": seg["continuity_mode"],
                    "continuity_source_segment_key": seg["continuity_source_segment_key"],
                    "prompt_text": f"<Picture 1> sings on stage, {seg['segment_key']}.",
                    "reference_bindings": [
                        {"source": "asset", "asset_id": ref["id"], "role": "subject", "name": "Singer"}
                    ],
                    "seed": seg["seed"],
                    "locked_by_user": seg["locked_by_user"],
                }
            )
        save_timeline_segments(
            db,
            pid,
            expected_revision_no=overview["timeline"]["revision_no"],
            segments_in=segments,
        )
    return pid


def test_concurrent_starts_create_exactly_one_batch(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    barrier = threading.Barrier(3)

    def worker(index: int):
        barrier.wait()
        return _start(studio, idempotency_key=f"click-{index}")

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(worker, range(3)))

    accepted = [r for r in results if isinstance(r, dict)]
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(accepted) == 1
    assert len(refused) == 2
    assert {r.detail["code"] for r in refused} == {"MV_RUN_ALREADY_ACTIVE"}
    assert _run_count(studio) == 1
    assert _job_count(studio) == 3
    assert len(_active_runs(studio)) == 1


def test_the_same_key_concurrently_returns_the_same_batch(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    barrier = threading.Barrier(3)

    def worker(_index: int):
        barrier.wait()
        return _start(studio, idempotency_key="same-key")

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(worker, range(3)))

    assert all(isinstance(result, dict) for result in results), results
    assert len({result["run_id"] for result in results}) == 1
    assert _run_count(studio) == 1
    assert _job_count(studio) == 3


def test_a_key_is_scoped_to_its_own_project(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    other_pid = _second_project(studio)

    first = _start(studio, idempotency_key="shared-key")
    assert isinstance(first, dict)

    # The second project may use the very same client key; it must not be answered with, or
    # blocked by, the first project's batch.
    with studio.factory() as db:
        assert db.get(MVProject, other_pid) is not None
    with studio.factory() as db:
        second = start_mv_production_run(db, studio.settings, other_pid, idempotency_key="shared-key")
        db.commit()
    assert second["run_id"] != first["run_id"]
    assert second.get("reused") is None
    assert _run_count(studio) == 2

    # ... and asking again with the same key still lands on each project's own batch.
    again = _start(studio, idempotency_key="shared-key")
    assert again["run_id"] == first["run_id"] and again["reused"] is True


def test_the_same_key_never_silently_reuses_a_different_request(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    ov = studio.arrange()
    keys = [seg["segment_key"] for seg in ov["timeline"]["segments"]]
    first = _start(studio, idempotency_key="retry-key")
    studio.control("cancel", first["run_id"])
    with studio.factory.begin() as db:
        run = db.get(MVProductionRun, first["run_id"])
        run.status = "CANCELLED"
        for job in db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run.id)).all():
            job.status = "CANCELLED"

    # Same key, same request: the same batch comes back.
    same = _start(studio, idempotency_key="retry-key")
    assert same["run_id"] == first["run_id"] and same["reused"] is True

    # Same key, another request (a single-segment retake): refused by name, nothing is created.
    other = _start(studio, idempotency_key="retry-key", scope_kind="segments", segment_keys=[keys[1]])
    assert isinstance(other, HTTPException)
    assert other.status_code == 409
    assert other.detail["code"] == "MV_IDEMPOTENCY_KEY_REUSED"
    assert _run_count(studio) == 1
    assert _job_count(studio) == 3


def test_a_whole_song_batch_and_a_retake_cannot_run_together(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    ov = studio.arrange()
    keys = [seg["segment_key"] for seg in ov["timeline"]["segments"]]
    barrier = threading.Barrier(2)

    def whole_song():
        barrier.wait()
        return _start(studio, idempotency_key="whole")

    def retake():
        barrier.wait()
        return _start(studio, idempotency_key="retake", scope_kind="segments", segment_keys=[keys[0]])

    with ThreadPoolExecutor(max_workers=2) as pool:
        whole = pool.submit(whole_song)
        single = pool.submit(retake)
        results = [whole.result(), single.result()]

    accepted = [r for r in results if isinstance(r, dict)]
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(accepted) == 1 and len(refused) == 1
    assert refused[0].detail["code"] == "MV_RUN_ALREADY_ACTIVE"
    assert _run_count(studio) == 1
    assert len(_active_runs(studio)) == 1
    expected_jobs = 3 if accepted[0]["job_count"] == 3 else 1
    assert _job_count(studio) == expected_jobs


def test_a_failed_freeze_leaves_no_batch_job_frozen_timeline_or_slice(tmp_path, monkeypatch) -> None:
    studio = MVStudio(tmp_path)
    ov = studio.arrange()
    assert ov["timeline"]["frozen"] is False

    def refuse(*_args, **_kwargs):
        raise HTTPException(409, {"code": "MV_TEST_SLICE_REFUSED", "message": "synthetic failure"})

    monkeypatch.setattr(mv_service, "slice_driving_audio", refuse)
    result = _start(studio)
    assert isinstance(result, HTTPException)
    assert result.detail["code"] == "MV_TEST_SLICE_REFUSED"

    assert _run_count(studio) == 0
    assert _job_count(studio) == 0
    with studio.factory() as db:
        timeline_id = studio.overview()["timeline"]["id"]
        tl = db.get(MVTimelineRevision, timeline_id)
        assert tl is not None and tl.frozen is False
        current_segments = (
            db.scalar(select(func.count()).select_from(MVSegment).where(MVSegment.timeline_revision_id == timeline_id))
            or 0
        )
        assert current_segments == 3
    driving_root = studio.settings.data_dir / "mv" / studio.pid / "driving_audio"
    assert not driving_root.exists() or list(driving_root.iterdir()) == []


def test_idempotency_survives_a_service_restart(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    first = _start(studio, idempotency_key="restart-key")
    assert isinstance(first, dict)

    # A brand new engine/session factory on the same ledger file, as after a restart.
    engine = make_engine(studio.settings.database_url)
    factory = make_session_factory(engine)
    with factory() as db:
        again = start_mv_production_run(db, studio.settings, studio.pid, idempotency_key="restart-key")
        db.commit()
    engine.dispose()
    assert again["run_id"] == first["run_id"]
    assert again["reused"] is True
    assert _run_count(studio) == 1
    assert _job_count(studio) == 3


def test_pause_resume_cancel_and_a_new_batch_keep_one_active_batch(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    run_a = _start(studio)
    studio.control("pause", run_a["run_id"])

    # A paused batch does not block a new one, but it cannot be resumed beside it.
    run_b = _start(studio, idempotency_key="after-pause")
    assert isinstance(run_b, dict)
    with pytest.raises(HTTPException) as excinfo:
        studio.control("resume", run_a["run_id"])
    assert excinfo.value.detail["code"] == "MV_RUN_ALREADY_ACTIVE"
    assert len(_active_runs(studio)) == 1

    # Cancelling the active batch and creating the next one concurrently: whatever the order,
    # the project never holds two active batches and a settled project admits a new one.
    barrier = threading.Barrier(2)

    def cancel_old():
        barrier.wait()
        return studio.control("cancel", run_b["run_id"])

    def start_new():
        barrier.wait()
        return _start(studio, idempotency_key="after-cancel")

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled = pool.submit(cancel_old)
        created = pool.submit(start_new)
        cancel_result, create_result = cancelled.result(), created.result()

    assert cancel_result["status"] in {"CANCELLED", "CANCEL_REQUESTED"}
    active = _active_runs(studio)
    if isinstance(create_result, dict):
        assert [run.id for run in active] == [create_result["run_id"]]
    else:
        assert create_result.detail["code"] == "MV_RUN_ALREADY_ACTIVE"
        assert active == []

    # Once the cancelled batch is settled, a fresh batch is admitted again.
    with studio.factory.begin() as db:
        old = db.get(MVProductionRun, run_b["run_id"])
        old.status = "CANCELLED"
    final = _start(studio, idempotency_key="final")
    assert isinstance(final, dict)
    assert len(_active_runs(studio)) == 1
    assert _active_runs(studio)[0].id == final["run_id"]


def test_a_master_that_is_no_longer_its_record_is_refused_under_the_same_entry(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    with studio.factory() as db:
        proj = db.get(MVProject, studio.pid)
        master = db.get(MVMusicMaster, proj.current_master_id)
        path = (studio.settings.data_dir / master.storage_path).resolve()
    path.write_bytes(b"\x00" * 64)
    result = _start(studio, idempotency_key="broken-master")
    assert isinstance(result, HTTPException)
    assert result.detail["code"] == "MV_MASTER_HASH_MISMATCH"
    assert _run_count(studio) == 0
    assert _job_count(studio) == 0
