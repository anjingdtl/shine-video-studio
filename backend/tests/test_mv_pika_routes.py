"""MV uses one run ledger for PDD8, optional Pika and the original Tela route."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine import strategy
from shine.mv.models import MVProductionRun, MVRenderJob
from shine.mv.service import start_mv_production_run
from tests.mv_closeout_support import MVStudio


def _shoot(studio, **kwargs):
    with studio.factory.begin() as db:
        return start_mv_production_run(db, studio.settings, studio.pid, scope_kind="all", **kwargs)


@pytest.fixture
def ready_pika(monkeypatch):
    monkeypatch.setattr(strategy, "strategy_blockers", lambda *_: [])


def test_explicit_pika_freezes_the_active_batch_only(tmp_path: Path, ready_pika):
    studio = MVStudio(tmp_path)
    before = studio.arrange()  # Prepare through the real service and SQLite ledger.
    studio.save(before, **{
        "seg-02": {"continuity_mode": "latent_hold", "continuity_source_segment_key": "seg-01"},
    })
    result = _shoot(studio, accelerator_id="pika6", idempotency_key="same-request")
    assert not result.get("reused")
    assert _shoot(studio, accelerator_id="pika6", idempotency_key="same-request")["reused"]
    with pytest.raises(HTTPException) as different:
        _shoot(studio, accelerator_id="pdd8", idempotency_key="same-request")
    assert different.value.detail["code"] == "MV_IDEMPOTENCY_KEY_REUSED"
    with studio.factory() as db:
        jobs = list(db.scalars(select(MVRenderJob).order_by(MVRenderJob.ordinal)))
        assert len(jobs) == 3
        assert [job.accelerator_id for job in jobs] == ["pika6"] * 3
        assert jobs[1].continuity_source_job_id == jobs[0].id
        assert {job.audio_lock_mode for job in jobs} == {"latent_mask"}
        assert all(len(job.workflow_recipe_sha256 or "") == 64 for job in jobs)
        assert jobs[0].workflow_recipe_sha256 != jobs[1].workflow_recipe_sha256
    assert studio.overview()["settings"]["accelerator_id"] == "pdd8"


def test_not_ready_pika_and_incompatible_combinations_do_not_fall_back(tmp_path: Path, monkeypatch):
    studio = MVStudio(tmp_path)
    studio.arrange()
    monkeypatch.setattr(strategy, "strategy_blockers", lambda *_: [{"code": "PIKA_BACKEND_UNAVAILABLE"}])
    with pytest.raises(HTTPException) as not_ready:
        _shoot(studio, accelerator_id="pika6")
    assert not_ready.value.detail["code"] == "STRATEGY_BLOCKED"
    assert not_ready.value.detail["blockers"][0]["code"] == "PIKA_BACKEND_UNAVAILABLE"
    monkeypatch.setattr(strategy, "strategy_blockers", lambda *_: [])
    studio.save(**{"seg-02": {"audio_lock_mode": "add_guide"}})
    with pytest.raises(HTTPException) as guide:
        _shoot(studio, accelerator_id="pika6")
    assert guide.value.detail["code"] == "MV_ACCELERATOR_UNSUPPORTED"
    assert guide.value.detail["segment_key"] == "seg-02"
    with pytest.raises(HTTPException) as mixed:
        _shoot(studio, provider="tela", accelerator_id="pika6")
    assert mixed.value.detail["code"] == "TELA_MV_RECIPE_UNSUPPORTED"
    with studio.factory() as db:
        assert db.scalar(select(MVProductionRun.id)) is None
        assert db.scalar(select(MVRenderJob.id)) is None
    # The unmodified legacy route can still freeze a valid run, even with audio AddGuide.
    assert _shoot(studio)["status"] == "QUEUED"
    with studio.factory() as db:
        assert {j.accelerator_id for j in db.scalars(select(MVRenderJob))} == {"pdd8"}
