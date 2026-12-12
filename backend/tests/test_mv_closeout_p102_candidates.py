"""P1-02 close-out: one adjudication decides whether a candidate may stand for a segment.

Covers, against a real ledger and real frame-exact clips:

- editing production facts (prompt, references, audio-driving mode, performance mode, seed,
  project settings) turns the selected take into a *historical version* - only for that
  segment, never by frame count alone;
- a take from another master or another music interval is technically unusable and can be
  adopted by nothing, even when its target frame count happens to be equal;
- replacing an upstream take invalidates exactly the takes that continued from it, and
  restoring the upstream selection restores them without a re-shoot;
- the delivered cut refuses anything that is not current, an explicit user choice may adopt
  a historical version, and history (takes, deliveries, files) is never deleted or replaced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from shine.mv.models import MVRenderJob
from shine.mv.service import (
    assemble_mv_delivery,
    import_music_master,
    select_segment_candidate,
    start_mv_production_run,
    update_mv_settings,
)
from tests.mv_closeout_support import MVStudio as _MV
from tests.mv_closeout_support import make_wav as _make_wav

pytestmark = pytest.mark.integration


@pytest.fixture
def mv(tmp_path: Path) -> _MV:
    studio = _MV(tmp_path)
    studio.arrange()
    return studio


def _segments(ov: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {seg["segment_key"]: seg for seg in ov["timeline"]["segments"]}


def _refused(code: str) -> HTTPException:
    class _Match:
        def __init__(self):
            self.error: HTTPException | None = None

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            assert exc_type is HTTPException, exc
            assert exc.status_code == 409, exc.detail  # type: ignore[attr-defined]
            assert exc.detail["code"] == code, exc.detail  # type: ignore[attr-defined]
            self.error = exc
            return True

    return _Match()  # type: ignore[return-value]


def test_p102_request_freezes_the_raw_production_facts(mv: _MV):
    (job_id, *_rest) = mv.shoot()
    with mv.factory() as db:
        job = db.get(MVRenderJob, job_id)
        frozen = dict(job.production_facts_json)
        compiled = job.prompt_text
    # The stored prompt is the compiled one; the user's own prompt is only in the frozen facts.
    assert frozen["prompt_text"] == "<Picture 1> sings on stage, take seg-01."
    assert frozen["reference_bindings"] == [
        {"source": "asset", "id": mv.singer["id"], "role": "subject", "name": "Singer"}
    ]
    assert frozen["audio_lock_mode"] == "latent_mask"
    assert frozen["seed"] is None
    assert (frozen["width"], frozen["height"]) == (640, 384)
    assert frozen["director_intent"] == ""
    assert compiled != frozen["prompt_text"]


def test_p102_prompt_edit_supersedes_only_that_segment_and_the_cut_waits_for_a_decision(mv: _MV):
    mv.shoot()
    segments = _segments(mv.overview())
    assert len(segments) == 3
    assert all(seg["selection"]["status"] == "current" for seg in segments.values())
    assert mv.overview()["summary"]["completed_segments"] == 3

    mv.save(**{"seg-02": {"prompt_text": "<Picture 1> sings in the rain, wide shot."}})

    ov = mv.overview()
    segments = _segments(ov)
    assert segments["seg-02"]["selection"]["status"] == "superseded"
    assert segments["seg-02"]["selection"]["changed_facts"] == ["表演提示词"]
    assert segments["seg-02"]["selection"]["deliverable"] is False
    # Neighbours keep their footing: a prompt edit never asks for a global re-shoot.
    assert segments["seg-01"]["selection"]["status"] == "current"
    assert segments["seg-03"]["selection"]["status"] == "current"
    assert ov["summary"]["completed_segments"] == 2
    assert ov["summary"]["superseded_segments"] == 1
    assert ov["summary"]["next_stage"] == "produce"

    with _refused("MV_CANDIDATE_NOT_CURRENT") as refusal:
        with mv.factory.begin() as db:
            assemble_mv_delivery(db, mv.settings, mv.pid)
    assert [item["segment_key"] for item in refusal.error.detail["segments"]] == ["seg-02"]  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("patch", "label"),
    [
        ({"audio_lock_mode": "none"}, "音频驱动方式"),
        ({"performance_mode": "dance"}, "表演模式"),
        ({"seed": 12345}, "固定种子"),
        (
            {
                "reference_bindings": [
                    {"source": "asset", "asset_id": "SINGER", "role": "subject", "name": "Singer"},
                    {"source": "asset", "asset_id": "STAGE", "role": "scene", "name": "Stage"},
                ]
            },
            "参考素材",
        ),
    ],
)
def test_p102_segment_production_fact_changes_are_version_changes(mv: _MV, patch: dict, label: str):
    mv.shoot()
    if "reference_bindings" in patch:
        patch = {
            "reference_bindings": [
                patch["reference_bindings"][0] | {"asset_id": mv.singer["id"]},
                patch["reference_bindings"][1] | {"asset_id": mv.stage["id"]},
            ]
        }
    mv.save(**{"seg-03": patch})

    selection = _segments(mv.overview())["seg-03"]["selection"]
    assert selection["status"] == "superseded"
    assert selection["changed_facts"] == [label]
    # Still the same music: the historical take stays placeable and adoptable.
    assert selection["placement_valid"] is True


def test_p102_project_fact_change_supersedes_and_restoring_it_restores_every_selection(mv: _MV):
    mv.shoot()
    with mv.factory.begin() as db:
        update_mv_settings(db, mv.pid, director_intent="Neon rooftop in the rain")

    segments = _segments(mv.overview())
    assert {seg["selection"]["status"] for seg in segments.values()} == {"superseded"}
    assert {tuple(seg["selection"]["changed_facts"]) for seg in segments.values()} == {("导演意图",)}

    # Restoring the intent makes the same takes current again; nobody has to re-adopt them.
    with mv.factory.begin() as db:
        update_mv_settings(db, mv.pid, director_intent="")
    assert {seg["selection"]["status"] for seg in _segments(mv.overview()).values()} == {"current"}


def test_p102_a_take_from_another_master_is_unusable_even_with_an_equal_frame_count(mv: _MV, tmp_path: Path):
    (v1_job, *_rest) = mv.shoot()
    with mv.factory() as db:
        old = db.get(MVRenderJob, v1_job)
        v1_facts = (old.start_sample, old.end_sample, old.start_frame, old.end_frame, old.target_frames)

    # A different song of exactly the same length: identical intervals and target frames.
    with mv.factory.begin() as db:
        imported = import_music_master(
            db, mv.settings, mv.pid, filename="other.wav",
            raw_bytes=_make_wav(tmp_path / "other.wav", freq=760.0).read_bytes(),
        )

    ov = mv.overview()
    assert imported["version_no"] == 2
    assert ov["master"]["version_no"] == 2
    seg = _segments(ov)["seg-01"]
    assert (
        seg["start_sample"],
        seg["end_sample"],
        seg["start_frame"],
        seg["end_frame"],
        seg["target_frames"],
    ) == v1_facts
    assert seg["selection"] is None  # nothing was carried over to the new master

    historical = next(item for item in seg["candidates"] if item["id"] == v1_job)
    assert historical["validity"]["status"] == "invalid"
    assert historical["validity"]["placement_valid"] is False

    # Frame count alone used to be the whole test; it must adopt nothing now.
    with _refused("MV_CANDIDATE_NOT_USABLE") as refusal:
        with mv.factory.begin() as db:
            select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=v1_job)
    assert "另一版音乐母带" in refusal.error.detail["message"]  # type: ignore[union-attr]


def test_p102_a_take_from_another_music_interval_is_unusable(tmp_path: Path):
    # Two 6 s halves leave room on both sides of their shared boundary.
    mv = _MV(tmp_path, max_segment_s=8.0)
    mv.arrange()
    (seg1_job, seg2_job) = mv.shoot()
    ov = mv.overview()
    assert len(_segments(ov)) == 2
    shift = ov["master"]["sample_rate"] // 4  # move the 01|02 boundary a quarter second later
    mv.save(
        ov,
        **{
            "seg-01": {"end_sample": _segments(ov)["seg-01"]["end_sample"] + shift},
            "seg-02": {"start_sample": _segments(ov)["seg-02"]["start_sample"] + shift},
        },
    )

    segments = _segments(mv.overview())
    assert segments["seg-01"]["selection"] is None
    assert segments["seg-02"]["selection"] is None

    for key, job_id in (("seg-01", seg1_job), ("seg-02", seg2_job)):
        with _refused("MV_CANDIDATE_NOT_USABLE") as refusal:
            with mv.factory.begin() as db:
                select_segment_candidate(db, mv.pid, segment_key=key, job_id=job_id)
        assert "音乐区间" in refusal.error.detail["message"]  # type: ignore[union-attr]
    # Both takes are still recorded; refusing them deletes nothing.
    with mv.factory() as db:
        assert [db.get(MVRenderJob, item).status for item in (seg1_job, seg2_job)] == ["PASSED", "PASSED"]


def test_p102_voiding_an_upstream_interval_invalidates_the_take_that_continued_from_it(mv: _MV):
    # seg-03 skips seg-02 and continues straight from seg-01's closing frame.
    mv.arrange(**{"seg-03": {"continuity_mode": "internal_cut", "continuity_source_segment_key": "seg-01"}})
    (seg1_job, _seg2_job, seg3_job) = mv.shoot()
    with mv.factory() as db:
        assert db.get(MVRenderJob, seg3_job).continuity_source_job_id == seg1_job

    ov = mv.overview()
    shift = -(ov["master"]["sample_rate"] // 4)  # pull the 01|02 boundary a quarter second earlier
    mv.save(
        ov,
        **{
            "seg-01": {"end_sample": _segments(ov)["seg-01"]["end_sample"] + shift},
            "seg-02": {"start_sample": _segments(ov)["seg-02"]["start_sample"] + shift},
        },
    )

    segments = _segments(mv.overview())
    assert segments["seg-01"]["selection"] is None
    assert segments["seg-02"]["selection"] is None
    # seg-03's own interval is untouched, but the take it continued from no longer sits on seg-01.
    selection = segments["seg-03"]["selection"]
    assert selection["status"] == "invalid"
    assert selection["dependency_broken"] is True
    assert selection["placement_valid"] is True
    # The cut is refused: the two re-cut segments have no selection at all, and seg-03's
    # selected take no longer has the upstream it was continued from.
    with _refused("MV_TIMELINE_INCOMPLETE") as refusal:
        with mv.factory.begin() as db:
            assemble_mv_delivery(db, mv.settings, mv.pid)
    assert refusal.error.detail["missing_segment_keys"] == ["seg-01", "seg-02"]  # type: ignore[union-attr]


def test_p102_retake_does_not_mark_pending_or_cancelled_jobs_as_broken_takes(mv: _MV):
    old = mv.shoot()
    discarded = mv.start()
    mv.control("cancel", discarded["run_id"])
    current = mv.start()["job_ids"]
    with mv.factory.begin() as db:
        mv.finish_job(db.get(MVRenderJob, current[0]))
        db.get(MVRenderJob, current[1]).status = "RUNNING"
        db.flush()
        result = select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=current[0])
    assert set(result["invalidated_dependant_job_ids"]) == set(old[1:])
    incomplete = {*current[1:], *discarded["job_ids"][1:]}
    candidates = [c for seg in _segments(mv.overview()).values() for c in seg["candidates"] if c["id"] in incomplete]
    assert {c["id"] for c in candidates} == incomplete
    assert all(c["validity"]["status"] == "incomplete" and not c["stale"] for c in candidates)
    with mv.factory() as db:
        assert all(not db.get(MVRenderJob, key).stale for key in incomplete)


def test_p102_replacing_an_upstream_take_invalidates_only_real_dependants_and_is_reversible(mv: _MV):
    mv.arrange(**{"seg-03": {"continuity_mode": "independent", "continuity_source_segment_key": None}})
    (seg1_job, seg2_job, seg3_job) = mv.shoot()
    (retake_job,) = mv.shoot(keys=["seg-01"])

    # A retake never silently replaces a selection that is still current.
    assert _segments(mv.overview())["seg-01"]["active_candidate_job_id"] == seg1_job

    with mv.factory.begin() as db:
        replaced = select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=retake_job)
    assert replaced["invalidated_dependant_job_ids"] == [seg2_job]

    segments = _segments(mv.overview())
    assert segments["seg-02"]["selection"]["status"] == "invalid"
    assert segments["seg-02"]["selection"]["dependency_broken"] is True
    assert segments["seg-03"]["selection"]["status"] == "current"  # independent: untouched
    with _refused("MV_CANDIDATE_NOT_CURRENT"):
        with mv.factory.begin() as db:
            assemble_mv_delivery(db, mv.settings, mv.pid)

    # Restoring the upstream selection puts the dependent's footing back: no re-shoot needed.
    with mv.factory.begin() as db:
        restored = select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=seg1_job)
    assert restored["invalidated_dependant_job_ids"] == []
    assert _segments(mv.overview())["seg-02"]["selection"]["status"] == "current"
    with mv.factory() as db:
        assert db.get(MVRenderJob, seg2_job).stale is False
        assert db.get(MVRenderJob, seg3_job).stale is False


def test_p102_an_explicit_choice_adopts_a_historical_version_and_history_is_kept(mv: _MV):
    (seg1_job, seg2_job, seg3_job) = mv.shoot()
    with mv.factory.begin() as db:
        first = assemble_mv_delivery(db, mv.settings, mv.pid, delivery_profile="lossless_master")
    first_file = mv.settings.data_dir / first["output_path"]
    first_bytes = first_file.read_bytes()

    mv.save(**{"seg-01": {"prompt_text": "<Picture 1> sings against the sunset."}})
    assert _segments(mv.overview())["seg-01"]["selection"]["status"] == "superseded"
    with _refused("MV_CANDIDATE_NOT_CURRENT"):
        with mv.factory.begin() as db:
            assemble_mv_delivery(db, mv.settings, mv.pid, delivery_profile="lossless_master")

    # The user decides the old take is the one they want.  One explicit action, no re-shoot.
    with mv.factory.begin() as db:
        adopted = select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=seg1_job)
    assert adopted["validity"]["status"] == "current"
    assert adopted["invalidated_dependant_job_ids"] == []  # same take: seg-02 keeps its footing

    with mv.factory.begin() as db:
        second = assemble_mv_delivery(db, mv.settings, mv.pid, delivery_profile="stream_copy")

    ov = mv.overview()
    assert [item["version_no"] for item in ov["deliveries"]] == [2, 1]
    assert second["selection_snapshot"][0]["historical_version_adopted"] is True
    # The earlier delivery, every take and the files on disk are all still there, unchanged.
    assert first_file.read_bytes() == first_bytes
    listed = [item["id"] for seg in ov["timeline"]["segments"] for item in seg["candidates"]]
    assert {seg1_job, seg2_job, seg3_job} <= set(listed)


def test_p102_continuity_source_must_be_a_current_upstream_take(mv: _MV):
    (seg1_job, *_rest) = mv.shoot()
    mv.save(**{"seg-01": {"prompt_text": "<Picture 1> sings against the sunset."}})

    with _refused("MV_CONTINUITY_SOURCE_INVALID"):
        with mv.factory.begin() as db:
            start_mv_production_run(db, mv.settings, mv.pid, scope_kind="segments", segment_keys=["seg-02"])

    with mv.factory.begin() as db:
        select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=seg1_job)
    (job_id,) = mv.shoot(keys=["seg-02"])
    with mv.factory() as db:
        assert db.get(MVRenderJob, job_id).continuity_source_job_id == seg1_job


def test_p102_a_take_without_frozen_facts_is_not_certified_current_but_can_be_adopted(mv: _MV):
    (job_id, *_rest) = mv.shoot()
    with mv.factory.begin() as db:
        db.get(MVRenderJob, job_id).production_facts_json = None  # a row written before facts were frozen

    selection = _segments(mv.overview())["seg-01"]["selection"]
    assert selection["status"] == "superseded"
    assert "未冻结制片事实" in selection["reasons"][0]

    with mv.factory.begin() as db:
        adopted = select_segment_candidate(db, mv.pid, segment_key="seg-01", job_id=job_id)
    assert adopted["validity"]["status"] == "current"
