"""Regression cases for the workbench's timeline save and production endpoints."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from shine.main import create_app
from shine.mv.models import MVProductionRun, MVRenderJob, MVTimelineRevision
from tests.mv_closeout_support import MVStudio

pytestmark = pytest.mark.integration


@pytest.fixture
def workbench(tmp_path):
    studio = MVStudio(tmp_path)
    studio.arrange()
    app = create_app(settings=studio.settings)
    client = TestClient(app, headers={"x-shine-local-action": "1"})
    try:
        yield studio, client, f"/api/v1/mv/projects/{studio.pid}"
    finally:
        client.close()
        app.state.engine.dispose()
        studio.engine.dispose()


def _save(workbench, **changes):
    studio, client, prefix = workbench
    ov = studio.overview()
    response = client.put(f"{prefix}/timeline", json={
        "expected_revision_no": ov["timeline"]["revision_no"],
        "expected_master_sha256": ov["master"]["sha256"],
        "segments": ov["timeline"]["segments"],
        **changes,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("previously_adopted", [False, True])
def test_locked_shot_keeps_its_actual_cast_through_adoption_remap_and_clear(workbench, previously_adopted):
    studio, _, _ = workbench
    segs = studio.overview()["timeline"]["segments"]
    # One phrase crosses a lock boundary. The next shot must still use the new cast.
    span = {
        "start_sample": 100, "end_sample": segs[1]["end_sample"] - 100, "singer_ids": ["a"],
        "vocal_role": "lead", "origin": "user_corrected",
    }
    on = {"label": "A", "role_mode": "on_screen", "target": studio.binding()[0]}
    off = {"label": "A", "role_mode": "off_screen"}
    singing = {"vocal_spans": [span], "singer_cast_map": {"a": on}}
    soundtrack = {"vocal_spans": [span], "singer_cast_map": {"a": off}}
    if previously_adopted:
        _save(workbench, music_performance=singing)
        segs[0]["performance_plan"] = {"singing_assignments": [{
            "start_sample": 5000, "end_sample": 9000, "singer_id": "a", "target": studio.binding()[0],
        }]}
    segs[0]["locked_by_user"] = True
    _save(workbench, segments=segs)
    original = studio.shoot()[0]
    before = studio.overview()["timeline"]["segments"][0]
    assert before["performance_projection"]["has_adopted_contract"] == previously_adopted
    for change in (
        {"music_performance": singing}, {"music_performance": soundtrack}, {},
        {"clear_music_performance": True}, {"music_performance": soundtrack},
    ):
        result = _save(workbench, **change)
        current = result["overview"]["timeline"]["segments"]
        assert current[0]["performance_projection"] == before["performance_projection"]
        assert current[0]["performance_plan"] == before["performance_plan"]
        assert current[0]["active_candidate_job_id"] == original
        assert current[0]["selection"]["status"] == "current"
        if change:
            impact = result["adoption_impact"]
            assert impact["locked_count"] == 1
            assert all(row["segment_key"] != "seg-01" for row in impact["affected_segments"])
        if change.get("music_performance") == soundtrack:
            assert current[1]["performance_projection"]["off_screen_singers"] == ["A"]
            assert current[1]["selection"]["status"] == "superseded"

    retake = studio.shoot(keys=["seg-01"])[0]
    with studio.factory() as db:
        old, new = (db.get(MVRenderJob, key) for key in (original, retake))
        assert new.production_facts_json.get("performance_facts") == old.production_facts_json.get("performance_facts")
        assert new.prompt_text == old.prompt_text
        assert new.compiler_version == old.compiler_version
    current[0]["locked_by_user"] = False
    unlocked = _save(workbench, segments=current)["overview"]["timeline"]["segments"][0]
    assert unlocked["performance_projection"]["off_screen_singers"] == ["A"]
    assert unlocked["selection"]["status"] == "superseded"


def test_conflicting_nested_master_clock_never_creates_a_revision(workbench):
    studio, client, prefix = workbench
    ov = studio.overview()
    revision = ov["timeline"]["revision_no"]
    for field, wrong in {
        "master_id": "old", "master_sha256": "0" * 64, "sample_rate": 44100, "decoded_samples": 10000,
    }.items():
        body = {"expected_revision_no": revision, "segments": studio.payload(ov), "music_performance": {field: wrong}}
        if field != "master_sha256":
            body["expected_master_sha256"] = ov["master"]["sha256"]
        refusal = client.put(f"{prefix}/timeline", json=body)
        assert refusal.status_code == 409
        assert refusal.json()["detail"]["code"] == "MV_MASTER_SHA_MISMATCH"
        assert refusal.json()["detail"]["fields"] == [field]
    with studio.factory() as db:
        assert db.scalar(select(func.max(MVTimelineRevision.revision_no))) == revision
    assert _save(workbench, music_performance={})["revision_no"] == revision + 1


def test_scope_is_never_widened_or_partially_executed(workbench):
    studio, client, prefix = workbench
    url = f"{prefix}/runs"
    for body in (
        {"scope_kind": "segments"}, {"scope_kind": "segments", "segment_keys": []},
        {"scope_kind": "segment", "segment_keys": ["seg-01"]}, {"segment_keys": ["seg-01"]},
        {"scope_kind": "segments", "segment_keys": ["seg-01", "missing"]},
        {"scope_kind": "segments", "segment_keys": ["missing"]}, {"scope_kind": "bogus"},
    ):
        refusal = client.post(url, json=body)
        assert refusal.status_code == 400, refusal.text
    with studio.factory() as db:
        assert db.scalar(select(func.count()).select_from(MVProductionRun)) == 0
        assert db.scalar(select(func.count()).select_from(MVRenderJob)) == 0
    body = {"scope_kind": "segments", "segment_keys": ["seg-01", "seg-01"], "idempotency_key": "retake"}
    first = client.post(url, json=body).json()
    assert len(first["job_ids"]) == 1
    body["segment_keys"] = ["seg-01"]
    assert client.post(url, json=body).json()["run_id"] == first["run_id"]


def test_pre_0015_raw_key_cannot_create_a_duplicate_after_cancel(workbench):
    studio, client, prefix = workbench
    url = f"{prefix}/runs"
    body = {"scope_kind": "all", "segment_keys": [], "idempotency_key": "legacy"}
    first = client.post(url, json=body).json()
    assert len(first["job_ids"]) == 3
    studio.control("cancel", first["run_id"])
    with studio.factory.begin() as db:
        run = db.get(MVProductionRun, first["run_id"])
        run.idempotency_key = "legacy"
        run.request_sha256 = None
    retry = client.post(url, json=body)
    assert retry.status_code == 409
    assert retry.json()["detail"]["code"] == "MV_IDEMPOTENCY_KEY_REUSED"
    assert retry.json()["detail"]["run_id"] == first["run_id"]
    assert "请换一个" not in retry.json()["detail"]["message"]
    with studio.factory() as db:
        assert db.scalar(select(func.count()).select_from(MVProductionRun)) == 1
        assert db.scalar(select(func.count()).select_from(MVRenderJob)) == 3
        run = db.get(MVProductionRun, first["run_id"])
        assert (run.idempotency_key, run.request_sha256) == ("legacy", None)
