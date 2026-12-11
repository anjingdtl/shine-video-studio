"""The retired MV continuation strategies stay retired - by name, on every path.

``tail_context`` re-rendered the previous take's pixels from fresh noise on every segment and
drifted towards the model's idealised face generation after generation; ``last_frame`` was
retired with the same finding.  Neither may be offered, validated in, compiled, assembled or
silently re-interpreted as "independent".  A historical work that still carries one of them is
told, in the words the workbench shows, to restart on the current engine - its ledger is not
rewritten and its files are not touched.
"""

from __future__ import annotations

import inspect

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine.foundation.h3 import H3ExecutionError
from shine.h3.compiler import H3PromptCompiler
from shine.mv import MV_CONTINUITY_MODES, MV_RETIRED_CONTINUITY_MESSAGE, MV_RETIRED_CONTINUITY_MODES
from shine.mv import worker as mv_worker
from shine.mv.models import MVRenderJob, MVSegment
from shine.mv.worker import _build_job_references
from tests.mv_closeout_support import MVStudio

pytestmark = pytest.mark.integration


def test_only_the_four_current_modes_are_registered() -> None:
    assert MV_CONTINUITY_MODES == ("latent_hold", "video_context", "internal_cut", "independent")
    assert set(MV_CONTINUITY_MODES).isdisjoint(MV_RETIRED_CONTINUITY_MODES)
    assert set(MV_RETIRED_CONTINUITY_MODES) == {"tail_context", "last_frame"}


def test_a_retired_mode_is_refused_when_a_timeline_is_saved(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    with pytest.raises(HTTPException) as excinfo:
        studio.save(**{keys[1]: {"continuity_mode": "tail_context"}})
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail["code"] == "MV_CONTINUITY_RETIRED"
    assert excinfo.value.detail["message"] == MV_RETIRED_CONTINUITY_MESSAGE


def test_the_compiler_has_no_retired_continuity_branch() -> None:
    source = inspect.getsource(H3PromptCompiler.compile_mv)
    for retired in MV_RETIRED_CONTINUITY_MODES:
        assert f'"{retired}"' not in source, f"compile_mv still branches on retired mode {retired}"
    compiled = H3PromptCompiler().compile_mv(
        director_prompt="<Picture 1> sings on stage.",
        references=[{"family": "image", "role": "subject", "name": "Singer"}],
        performance_mode="singing",
        continuity_mode="independent",
        duration_s=8.0,
    )
    assert "previous take" not in compiled.prompt.lower()
    assert "Opening from" not in compiled.prompt


def test_the_worker_refuses_a_retired_job_by_name_instead_of_rendering_it(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    res = studio.start()
    with studio.factory() as db:
        job = db.scalar(select(MVRenderJob).where(MVRenderJob.run_id == res["run_id"]))
        job.continuity_mode = "tail_context"
        db.flush()
        with pytest.raises(H3ExecutionError) as excinfo:
            _build_job_references(db, studio.settings, job)
    assert excinfo.value.code == "MV_CONTINUITY_RETIRED"
    assert excinfo.value.message == MV_RETIRED_CONTINUITY_MESSAGE


def test_reference_assembly_has_no_retired_branch() -> None:
    source = inspect.getsource(mv_worker._build_job_references)
    for retired in MV_RETIRED_CONTINUITY_MODES:
        assert f'"{retired}"' not in source, f"_build_job_references still assembles retired mode {retired}"


def _make_the_work_historical(studio: MVStudio, revision_id: str) -> None:
    """Rewrite the frozen rows the way an older build wrote them (the ledger is not migrated)."""
    with studio.factory.begin() as db:
        segs = list(db.scalars(select(MVSegment).where(MVSegment.timeline_revision_id == revision_id)).all())
        segs[1].continuity_mode = "tail_context"
        segs[2].continuity_mode = "tail_context"


def test_a_historical_work_is_told_to_restart_on_the_current_engine(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    studio.arrange()
    revision_id = studio.overview()["timeline"]["id"]
    _make_the_work_historical(studio, revision_id)

    ov = studio.overview()
    legacy = ov["legacy_continuity"]
    assert legacy is not None
    assert legacy["message"] == MV_RETIRED_CONTINUITY_MESSAGE
    assert legacy["retired_modes"] == ["tail_context"]
    assert sorted(legacy["segment_keys"]) == sorted(
        seg["segment_key"] for seg in ov["timeline"]["segments"][1:]
    )
    assert ov["summary"]["legacy_continuity_segments"] == 2
    # The ledger itself is untouched: history keeps what it was frozen with.
    assert [seg["continuity_mode"] for seg in ov["timeline"]["segments"]] == [
        "independent",
        "tail_context",
        "tail_context",
    ]

    with pytest.raises(HTTPException) as excinfo:
        studio.start()
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "MV_LEGACY_CONTINUITY_RETIRED"
    assert excinfo.value.detail["message"] == MV_RETIRED_CONTINUITY_MESSAGE


def test_a_current_work_is_never_flagged_as_incompatible(tmp_path) -> None:
    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    ov = studio.arrange(
        **{
            keys[1]: {"continuity_mode": "internal_cut"},
            keys[2]: {"continuity_mode": "video_context"},
        }
    )
    assert ov["legacy_continuity"] is None
    assert ov["summary"]["legacy_continuity_segments"] == 0
    res = studio.start()
    assert res["job_count"] == 3
