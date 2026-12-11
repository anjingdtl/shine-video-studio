"""M1: the master's ledger hash is its only identity, verified inside the slicing path.

``slice_driving_audio`` used to accept ``source_master_sha256`` and write it onto the slice
without ever looking at the file, so a master that had been replaced under its own name still
drove H3 and only the final delivery noticed.  These tests pin the production path itself:
one verified read per batch, every slice cut from those bytes, and a refusal by name - before
any GPU time - when the file is missing, rewritten, replaced or changed mid-batch.
"""

from __future__ import annotations

import hashlib
import wave
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

import shine.mv.service as mv_service
from shine.mv.models import MVMusicMaster, MVProductionRun, MVProject, MVRenderJob
from tests.mv_closeout_support import MVStudio, make_wav

pytestmark = pytest.mark.integration


def _master(studio: MVStudio) -> tuple[Path, str, int]:
    with studio.factory() as db:
        proj = db.get(MVProject, studio.pid)
        assert proj is not None and proj.current_master_id
        master = db.get(MVMusicMaster, proj.current_master_id)
        assert master is not None
        return (studio.settings.data_dir / master.storage_path).resolve(), master.sha256, master.byte_size


def _ledger_counts(studio: MVStudio) -> tuple[int, int]:
    with studio.factory() as db:
        runs = db.scalar(select(func.count()).select_from(MVProductionRun)) or 0
        jobs = db.scalar(select(func.count()).select_from(MVRenderJob)) or 0
    return runs, jobs


def _jobs(studio: MVStudio, run_id: str) -> list[MVRenderJob]:
    with studio.factory() as db:
        return list(
            db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)).all()
        )


def _peak_amplitude(path: Path) -> int:
    with wave.open(str(path), "rb") as handle:
        payload = handle.readframes(handle.getnframes())
    return max(
        (abs(int.from_bytes(payload[i : i + 2], "little", signed=True)) for i in range(0, len(payload), 2)),
        default=0,
    )


def _staging_leftovers(studio: MVStudio) -> list[Path]:
    root = studio.settings.data_dir / "mv" / studio.pid / "driving_audio"
    return sorted(root.glob("stage-*")) if root.is_dir() else []


def _settle(studio: MVStudio, run_id: str, status: str = "CANCELLED") -> None:
    """Put a batch into a terminal state the way the Worker would, without running it."""
    with studio.factory.begin() as db:
        run = db.get(MVProductionRun, run_id)
        assert run is not None
        run.status = status
        for job in db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run_id)).all():
            if job.status in {"QUEUED", "PENDING"}:
                job.status = "CANCELLED"


def test_the_imported_master_is_identified_by_its_stored_bytes(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, recorded_sha, recorded_size = _master(studio)
    assert hashlib.sha256(master_path.read_bytes()).hexdigest() == recorded_sha
    assert master_path.stat().st_size == recorded_size


def test_a_normal_batch_slices_carry_the_ledger_hash_and_the_frozen_audio(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, recorded_sha, _ = _master(studio)
    studio.arrange()
    res = studio.start()
    jobs = _jobs(studio, res["run_id"])
    assert len(jobs) == 3
    for job in jobs:
        assert job.driving_audio_sha256 is not None
        frozen = (studio.settings.data_dir / job.driving_audio_path).resolve()
        assert hashlib.sha256(frozen.read_bytes()).hexdigest() == job.driving_audio_sha256
        assert job.production_facts_json["source_master_sha256"] == recorded_sha
        assert _peak_amplitude(frozen) > 1000
    # The verified staging copy is per batch and gone once the batch is frozen.
    assert _staging_leftovers(studio) == []
    assert hashlib.sha256(master_path.read_bytes()).hexdigest() == recorded_sha


def test_a_rewritten_master_is_refused_before_any_gpu_time(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, _, _ = _master(studio)
    studio.arrange()
    master_path.write_bytes(b"not the imported master any more" * 4000)

    with pytest.raises(HTTPException) as excinfo:
        studio.start()
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "MV_MASTER_HASH_MISMATCH"
    assert _ledger_counts(studio) == (0, 0)
    assert studio.overview()["timeline"]["frozen"] is False
    assert _staging_leftovers(studio) == []


def test_a_same_name_same_size_replacement_is_refused(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, recorded_sha, recorded_size = _master(studio)
    studio.arrange()
    replacement = make_wav(tmp_path / "replacement.wav", freq=880.0)
    assert replacement.stat().st_size == recorded_size
    master_path.write_bytes(replacement.read_bytes())

    with pytest.raises(HTTPException) as excinfo:
        studio.start()
    detail = excinfo.value.detail
    assert detail["code"] == "MV_MASTER_HASH_MISMATCH"
    assert detail["details"]["expected_master_sha256"] == recorded_sha
    assert detail["details"]["actual_master_sha256"] != recorded_sha
    assert _ledger_counts(studio) == (0, 0)


def test_a_master_changed_during_the_batch_cannot_change_what_is_submitted(tmp_path, monkeypatch) -> None:
    studio = MVStudio(tmp_path)
    master_path, recorded_sha, _ = _master(studio)
    studio.arrange()
    silent = tmp_path / "silence.wav"
    make_wav(silent, freq=0.0)
    silence_bytes = silent.read_bytes()

    real_slice = mv_service.slice_driving_audio
    calls = {"n": 0}

    def slice_with_a_swap(master_source, out_wav_path, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # The file is swapped under its own name while the batch is still slicing.
            master_path.write_bytes(silence_bytes)
        return real_slice(master_source, out_wav_path, **kwargs)

    monkeypatch.setattr(mv_service, "slice_driving_audio", slice_with_a_swap)
    res = studio.start()

    assert calls["n"] == 3
    jobs = _jobs(studio, res["run_id"])
    assert len(jobs) == 3
    for job in jobs:
        frozen = (studio.settings.data_dir / job.driving_audio_path).resolve()
        # Every slice still carries the real performance, not the mid-batch silence.
        assert _peak_amplitude(frozen) > 1000
        assert job.production_facts_json["source_master_sha256"] == recorded_sha
    # The swap really did happen: the master on disk is now silent.
    assert _peak_amplitude(master_path) == 0


def test_a_missing_master_is_refused_by_name(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, _, _ = _master(studio)
    studio.arrange()
    master_path.unlink()

    with pytest.raises(HTTPException) as excinfo:
        studio.start()
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "MV_MASTER_FILE_MISSING"
    assert _ledger_counts(studio) == (0, 0)


def test_a_single_segment_retake_is_verified_too(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    master_path, recorded_sha, _ = _master(studio)
    ov = studio.arrange()
    keys = [seg["segment_key"] for seg in ov["timeline"]["segments"]]
    first = studio.start()
    studio.control("cancel", first["run_id"])
    _settle(studio, first["run_id"])

    retake = studio.start(keys=[keys[0]])
    assert retake["job_count"] == 1
    (job,) = _jobs(studio, retake["run_id"])
    assert job.production_facts_json["source_master_sha256"] == recorded_sha
    assert _peak_amplitude((studio.settings.data_dir / job.driving_audio_path).resolve()) > 1000

    studio.control("cancel", retake["run_id"])
    _settle(studio, retake["run_id"])
    replacement = make_wav(tmp_path / "swapped.wav", freq=660.0)
    master_path.write_bytes(replacement.read_bytes())
    with pytest.raises(HTTPException) as excinfo:
        studio.start(keys=[keys[0]])
    assert excinfo.value.detail["code"] == "MV_MASTER_HASH_MISMATCH"
    assert _ledger_counts(studio)[1] == 4
