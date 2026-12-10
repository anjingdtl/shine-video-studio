"""Delivery exposure alignment: a chained continuation must not drift darker every segment.

The MV candidate chain conditions each segment on the previous take's last frame, so exposure
can slide monotonically across a cut.  ``concat_mv_video_segments`` measures each segment's
mean luma and shifts it toward the first segment's luma before the frames are concatenated.
Only luma is shifted: frame count, fps, duration and every audio byte stay untouched.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from shine.mv.delivery import MVAssemblySegmentInput, concat_mv_video_segments
from shine.mv.timeline import sample_mean_luma
from tests.mv_closeout_support import make_clip

pytestmark = pytest.mark.integration


def _frame_luma(ffmpeg: str, path: Path, frame: int) -> float:
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-i", str(path),
            "-vf", f"select='eq(n\\,{frame})',scale=8:8:flags=area,format=gray",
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


def test_darker_continuations_are_lifted_toward_the_first_segment(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    segments = _segments(tmp_path, ["0xA0A0A0", "0x606060", "0x383838"])
    sources = [round(sample_mean_luma(s.video_path, ffmpeg_path=ffmpeg), 1) for s in segments]
    assert sources[0] > sources[1] > sources[2] > 0

    out = tmp_path / "video_only.mp4"
    result = concat_mv_video_segments(
        segments, out, width=320, height=192, fps_num=24, fps_den=1,
        ffmpeg_path=ffmpeg, ffprobe_path="ffprobe",
    )

    assert result["frames"] == 48 * 3
    assert result["fps"] == 24
    entries = result["exposure_alignment"]
    assert len(entries) == 3
    assert entries[0]["applied"] is False and entries[0]["luma_offset"] == 0.0
    assert entries[1]["applied"] is True and entries[1]["luma_offset"] > 0
    assert entries[2]["applied"] is True and entries[2]["luma_offset"] > 0

    target = sources[0]
    delivered = [
        _frame_luma(ffmpeg, out, 24),
        _frame_luma(ffmpeg, out, 48 + 24),
        _frame_luma(ffmpeg, out, 96 + 24),
    ]
    assert max(abs(value - target) for value in delivered) <= 6, (sources, delivered, target)
    # The original spread was ~100 luma; after alignment the segments read as one exposure.
    assert max(delivered) - min(delivered) <= 10


def test_identical_exposure_is_left_untouched(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    segments = _segments(tmp_path, ["0x808080", "0x808080"])
    out = tmp_path / "video_only_same.mp4"
    result = concat_mv_video_segments(
        segments, out, width=320, height=192,
        ffmpeg_path=ffmpeg, ffprobe_path="ffprobe",
    )
    entries = result["exposure_alignment"]
    assert all(entry["applied"] is False and entry["luma_offset"] == 0.0 for entry in entries)


def test_render_side_tail_image_is_normalized_to_the_chain_root(tmp_path: Path) -> None:
    """A dark tail PNG must be lifted to the chain root's exposure before it anchors H3."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    from shine.mv.worker import _normalize_image_exposure
    from tests.mv_closeout_support import make_png

    root = make_clip(tmp_path / "root.mp4", frames=48, color="0xA0A0A0")
    target = sample_mean_luma(root, ffmpeg_path=ffmpeg)
    tail = make_png(tmp_path / "tail.png", "0x404040")
    out = tmp_path / "tail_exposure.png"
    offset = _normalize_image_exposure(tail, target, out, ffmpeg_path=ffmpeg)
    assert offset is not None and offset > 0
    assert abs(sample_mean_luma(out, ffmpeg_path=ffmpeg) - target) <= 6


def test_render_side_context_clip_is_normalized_to_the_chain_root(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    from shine.mv.worker import _normalize_video_exposure

    root = make_clip(tmp_path / "root2.mp4", frames=48, color="0xA0A0A0")
    target = sample_mean_luma(root, ffmpeg_path=ffmpeg)
    ctx = make_clip(tmp_path / "ctx.mp4", frames=48, color="0x484848")
    out = tmp_path / "ctx_exposure.mp4"
    offset = _normalize_video_exposure(ctx, target, out, ffmpeg_path=ffmpeg)
    assert offset is not None and offset > 0
    assert abs(sample_mean_luma(out, ffmpeg_path=ffmpeg) - target) <= 6
