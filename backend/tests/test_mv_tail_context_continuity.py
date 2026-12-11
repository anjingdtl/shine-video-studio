"""Combined tail-frame + video-context continuity (``tail_context``).

A still-frame-only continuation pinned the opening frame but started from a still;
``video_context`` hands H3 only the previous clip, so the model re-frames the opening frame.
``tail_context`` does both: the previous take's real final frame pins the composition at the
cut, and the previous clip stays attached as motion/rhythm context.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from shine.h3.compiler import H3PromptCompiler
from shine.mv import MV_COMPILER_VERSION, MV_CONTINUITY_MODES
from shine.mv.models import MVProject, MVRenderJob, MVSegment
from shine.mv.worker import _build_job_references
from tests.mv_closeout_support import MVStudio

pytestmark = pytest.mark.integration


def test_mode_is_registered() -> None:
    assert "tail_context" in MV_CONTINUITY_MODES


def test_compiled_prompt_pins_the_opening_frame_and_keeps_the_clip_for_motion() -> None:
    compiled = H3PromptCompiler().compile_mv(
        director_prompt="<Picture 1> keeps swaying beside the piano.",
        references=[
            {"family": "image", "role": "subject", "name": "Singer"},
            {"family": "image", "role": "continuity", "name": "Previous Segment Final Frame"},
            {"family": "video", "role": "continuity", "name": "Previous Segment Context Clip"},
        ],
        performance_mode="narrative",
        continuity_mode="tail_context",
        duration_s=8.0,
    )
    assert compiled.compiler_version == MV_COMPILER_VERSION
    assert "Opening from <Picture 2> at 00:00.000" in compiled.prompt
    assert "<Video 1> supplies motion and rhythm continuity only" in compiled.prompt
    assert "no new camera angle" in compiled.prompt
    # The director's own words still survive verbatim.
    assert "<Picture 1> keeps swaying beside the piano." in compiled.prompt


def test_tail_context_binds_tail_frame_guide_and_context_clip(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is unavailable")
    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    studio.arrange(**{keys[1]: {"continuity_mode": "tail_context"}})
    res = studio.start()

    with studio.factory() as db:
        jobs = list(
            db.scalars(
                select(MVRenderJob).where(MVRenderJob.run_id == res["run_id"]).order_by(MVRenderJob.ordinal)
            ).all()
        )
        source, job = jobs[0], jobs[1]
        assert job.continuity_mode == "tail_context"
        assert job.continuity_source_job_id == source.id
        studio.finish_job(source)
        db.flush()

        refs, guide_slot, prev_video, hold = _build_job_references(db, studio.settings, job)

        images = [ref for ref in refs if ref.family == "image"]
        videos = [ref for ref in refs if ref.family == "video"]
        assert images[-1].role_label == "Previous Segment Final Frame"
        assert guide_slot == len(images)
        assert [ref.role_label for ref in videos] == ["Previous Segment Context Clip"]
        assert videos[0].soundtrack is False
        assert prev_video is not None and prev_video.is_file()
        assert hold is None
        assert all(ref.path.is_file() for ref in refs)

        seg = db.scalar(
            select(MVSegment).where(
                MVSegment.timeline_revision_id == db.get(MVProject, studio.pid).current_timeline_revision_id,
                MVSegment.segment_key == keys[1],
            )
        )
        assert seg is not None and seg.continuity_mode == "tail_context"
        assert "Opening from <Picture 2> at 00:00.000" in seg.compiled_prompt_text
        assert "<Video 1> supplies motion and rhythm continuity only" in seg.compiled_prompt_text
