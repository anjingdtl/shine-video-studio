"""MV exposure is owned by the render alone: nothing downstream shifts it.

A continuation used to be re-rendered from the previous take's pixels, and that chain drifted
darker with every segment.  Two patches evened the result out afterwards - the continuity
references were lifted toward the first take's mean luma, and the delivered segments were
shifted the same way before concatenation.  Both put a brightness step on the very join they
were meant to hide (2026-12-10: an 80-luma final frame pulled to a 59-luma mean made the next
take open 24 luma darker).  Segments now continue from the previous take's held latents, so a
join is seamless by construction and framing alone changes a segment's mean luma (three 8s
takes of one shot measured 62.6 / 56.8 / 65.4 as the camera moved in).  These tests keep both
patches from coming back.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from shine.mv.delivery import MVAssemblySegmentInput, concat_mv_video_segments
from tests.mv_closeout_support import MVStudio, make_clip

pytestmark = pytest.mark.integration


def _mean_luma(ffmpeg: str, path: Path) -> float:
    """Mean luma (8x8 gray): frames sampled at 2/s of a clip, or the one frame of a still."""
    still = path.suffix.lower() == ".png"
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path),
         "-vf", "scale=8:8:flags=area,format=gray" if still else "fps=2,scale=8:8:flags=area,format=gray",
         *(["-frames:v", "1"] if still else []), "-f", "rawvideo", "-"],
        capture_output=True,
        check=False,
    )
    data = proc.stdout
    assert proc.returncode == 0 and data, proc.stderr[:200]
    return sum(data) / len(data)


def _frame_luma(ffmpeg: str, path: Path, frame: int) -> float:
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-i", str(path),
            "-vf", f"select='eq(n\,{frame})',scale=8:8:flags=area,format=gray",
            "-frames:v", "1", "-f", "rawvideo", "-",
        ],
        capture_output=True,
        check=False,
    )
    data = proc.stdout
    assert proc.returncode == 0 and data, proc.stderr[:200]
    return sum(data) / len(data)


def _segments(tmp_path: Path, colors: list[str], frames: int = 48) -> list[MVAssemblySegmentInput]:
    out = []
    for i, color in enumerate(colors, start=1):
        clip = make_clip(tmp_path / f"clip_{i}.mp4", frames=frames, color=color)
        out.append(
            MVAssemblySegmentInput(
                segment_key=f"seg-{i:02d}",
                ordinal=i,
                job_id=f"job-{i}",
                video_path=clip,
                expected_frames=frames,
                video_sha256="",
            )
        )
    return out


def test_segments_are_delivered_as_rendered(tmp_path: Path) -> None:
    """A segment brighter or darker than the first one is not pulled toward it."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    # Bright, dark, then in between: an old-style delivery would have lifted the last two.
    segments = _segments(tmp_path, ["0xA0A0A0", "0x606060", "0x383838"])
    sources = [round(_mean_luma(ffmpeg, s.video_path), 1) for s in segments]
    assert sources[0] - sources[1] >= 30 and sources[1] - sources[2] >= 10

    out = tmp_path / "video_only.mp4"
    result = concat_mv_video_segments(
        segments, out, width=320, height=192, fps_num=24, fps_den=1,
        ffmpeg_path=ffmpeg, ffprobe_path="ffprobe",
    )

    assert result["frames"] == 48 * 3
    assert result["fps"] == 24
    delivered = [_frame_luma(ffmpeg, out, 24), _frame_luma(ffmpeg, out, 48 + 24), _frame_luma(ffmpeg, out, 96 + 24)]
    # Every segment keeps its own exposure (the delivery re-encodes once, hence the tolerance).
    assert all(abs(value - source) <= 6 for value, source in zip(delivered, sources, strict=True)), (sources, delivered)
    assert delivered[0] - delivered[1] >= 24 and delivered[1] - delivered[2] >= 8


def _finish_with(studio: MVStudio, job, color: str) -> Path:
    """Record ``job`` as a finished take holding a real clip of one flat ``color``."""
    clip = studio.settings.data_dir / "mv" / studio.pid / "candidates" / job.id / "clip.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    make_clip(clip, frames=job.target_frames, color=color)
    job.status = "PASSED"
    job.trimmed_video_path = clip.relative_to(studio.settings.data_dir).as_posix()
    job.trimmed_video_sha256 = hashlib.sha256(clip.read_bytes()).hexdigest()
    job.measured_frames = job.target_frames
    return clip


def test_guided_continuity_references_keep_the_upstream_exposure(tmp_path: Path) -> None:
    """A guided continuation hands H3 the upstream's real pixels, never a shifted copy."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    from sqlalchemy import select

    from shine.mv.models import MVRenderJob
    from shine.mv.worker import _build_job_references

    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    studio.arrange(**{keys[1]: {"continuity_mode": "internal_cut"}, keys[2]: {"continuity_mode": "video_context"}})
    res = studio.start()
    with studio.factory() as db:
        jobs = list(
            db.scalars(
                select(MVRenderJob).where(MVRenderJob.run_id == res["run_id"]).order_by(MVRenderJob.ordinal)
            ).all()
        )
        root, dark, context_job = jobs[0], jobs[1], jobs[2]
        root_clip = _finish_with(studio, root, "white")
        dark_clip = _finish_with(studio, dark, "0x202020")
        db.flush()

        cut_refs, cut_guide_slot, _prev, cut_hold = _build_job_references(db, studio.settings, jobs[1])
        context_refs, _slot, _prev2, context_hold = _build_job_references(db, studio.settings, context_job)

        tail = next(ref for ref in cut_refs if ref.role_label == "Previous Segment Final Frame")
        # The in-shot cut's guide frame is the upstream's real last frame, not a re-grade.
        assert abs(_mean_luma(ffmpeg, tail.path) - _mean_luma(ffmpeg, root_clip)) <= 1.5
        assert cut_guide_slot == sum(1 for ref in cut_refs if ref.family == "image")
        assert cut_hold is None  # a guided continuation re-renders its opening; it has nothing to keep

        upstream_luma = _mean_luma(ffmpeg, dark_clip)
        assert upstream_luma < 50
        context = next(ref for ref in context_refs if ref.role_label == "Previous Segment Context Clip")
        # The dark upstream is neither lifted toward the bright chain root nor re-graded.
        assert abs(_mean_luma(ffmpeg, context.path) - upstream_luma) <= 2.5
        assert context_hold is None
        assert tail.path.name == f"tail_from_{root.id[:8]}.png"
        assert context.path.name == f"ctx_from_{dark.id[:8]}.mp4"
