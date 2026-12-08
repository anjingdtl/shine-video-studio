"""Immutable derived video-reference clips for Manual4.

FFmpeg only performs media processing here: trimming a chosen window and
dropping or keeping the source soundtrack. The result is a new immutable
asset version; the source file is never modified.
"""

from __future__ import annotations

import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from shine.foundation.h3_references import MAX_REFERENCE_DURATION_S, MIN_REFERENCE_DURATION_S

VIDEO_CLIP_TOOL_VERSION = "m4-ffmpeg-video-clip-v1"
DEFAULT_VIDEO_CLIP_TIMEOUT_S = 600.0
_WINDOW_TOLERANCE_S = 0.05
_DURATION_TOLERANCE_S = 0.5
_STREAM_COPY_SUFFIXES = {".mp4", ".mov", ".mkv"}


@dataclass(frozen=True)
class VideoClipWindow:
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


def resolve_video_clip_window(
    duration_s: float | None,
    start_s: float | None,
    end_s: float | None,
) -> VideoClipWindow:
    """Resolve one non-empty, finite window inside the probed source duration."""
    if duration_s is None or not math.isfinite(float(duration_s)) or float(duration_s) <= 0:
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_CLIP_SOURCE_UNPROBED",
                "message": "源视频没有可用的探测时长，无法裁剪；请重新上传可解码的视频文件。",
            },
        )
    total = float(duration_s)
    start = 0.0 if start_s is None else float(start_s)
    end = total if end_s is None else float(end_s)
    if not (math.isfinite(start) and math.isfinite(end)):
        raise HTTPException(
            422,
            {"code": "M4_VIDEO_CLIP_RANGE_INVALID", "message": "起止时间必须是有限数值（秒）。"},
        )
    if start < -_WINDOW_TOLERANCE_S or end > total + _WINDOW_TOLERANCE_S:
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_CLIP_RANGE_INVALID",
                "message": f"起止时间超出源视频时长（0–{total:.2f} 秒）。",
            },
        )
    start = min(max(start, 0.0), total)
    end = min(max(end, 0.0), total)
    window = VideoClipWindow(start_s=round(start, 3), end_s=round(end, 3))
    if window.duration_s < MIN_REFERENCE_DURATION_S:
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_CLIP_TOO_SHORT",
                "message": (
                    f"片段时长 {window.duration_s:.2f} 秒低于 H3 单条视频参考下限 "
                    f"（{MIN_REFERENCE_DURATION_S:g} 秒）。"
                ),
            },
        )
    if window.duration_s > MAX_REFERENCE_DURATION_S:
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_CLIP_TOO_LONG",
                "message": (
                    f"片段时长 {window.duration_s:.2f} 秒超过 H3 单条视频参考上限 "
                    f"（{MAX_REFERENCE_DURATION_S:g} 秒），请缩短起止区间。"
                ),
            },
        )
    return window


def video_clip_needs_derivation(
    *,
    duration_s: float | None,
    has_audio: bool,
    window: VideoClipWindow,
) -> bool:
    """A source without an audio track that is used whole needs no new bytes."""
    if has_audio:
        return True
    if duration_s is None:
        return False
    return (
        window.start_s > _WINDOW_TOLERANCE_S
        or window.end_s < float(duration_s) - _WINDOW_TOLERANCE_S
    )


def video_clip_variant_label(window: VideoClipWindow, *, keep_audio: bool) -> str:
    audio = "保留原声" if keep_audio else "静音"
    return f"片段 {window.start_s:.1f}–{window.end_s:.1f}s · {audio}"


def build_video_clip_command(
    *,
    ffmpeg_bin: str,
    src: Path,
    dst: Path,
    window: VideoClipWindow,
    duration_s: float,
    has_audio: bool,
    keep_audio: bool,
) -> tuple[list[str], dict[str, bool]]:
    """Argument-array FFmpeg command (never a shell string)."""
    trimmed = (
        window.start_s > _WINDOW_TOLERANCE_S
        or window.end_s < float(duration_s) - _WINDOW_TOLERANCE_S
    )
    keep_soundtrack = bool(keep_audio and has_audio)
    reencode = trimmed or src.suffix.lower() not in _STREAM_COPY_SUFFIXES
    cmd = [ffmpeg_bin, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    if trimmed:
        cmd += ["-ss", f"{window.start_s:.3f}"]
    cmd += ["-i", str(src)]
    if trimmed:
        cmd += ["-t", f"{window.duration_s:.3f}"]
    cmd += ["-map", "0:v:0"]
    if keep_soundtrack:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    if reencode:
        cmd += ["-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "copy"]
    if not keep_soundtrack:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd, {"trimmed": trimmed, "reencoded": reencode, "kept_soundtrack": keep_soundtrack}


def run_video_clip_derivation(
    *,
    src: Path,
    dst: Path,
    window: VideoClipWindow,
    duration_s: float,
    has_audio: bool,
    keep_audio: bool,
    ffmpeg_path: str = "ffmpeg",
    timeout_s: float = DEFAULT_VIDEO_CLIP_TIMEOUT_S,
) -> dict[str, Any]:
    """Produce ``dst`` from ``src`` and report what the command really did."""
    ffmpeg_bin = shutil.which(ffmpeg_path or "ffmpeg")
    if not ffmpeg_bin:
        raise HTTPException(
            503,
            {
                "code": "M4_VIDEO_CLIP_FFMPEG_MISSING",
                "message": "本机找不到 FFmpeg，无法裁剪或静音视频参考。",
            },
        )
    cmd, flags = build_video_clip_command(
        ffmpeg_bin=ffmpeg_bin,
        src=src,
        dst=dst,
        window=window,
        duration_s=duration_s,
        has_audio=has_audio,
        keep_audio=keep_audio,
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            504,
            {
                "code": "M4_VIDEO_CLIP_TIMEOUT",
                "message": f"视频片段处理超时（{timeout_s:g} 秒），请缩短片段或改用更小的源视频。",
            },
        ) from exc
    except OSError as exc:
        raise HTTPException(
            503,
            {"code": "M4_VIDEO_CLIP_FFMPEG_FAILED", "message": f"无法启动 FFmpeg：{exc}"},
        ) from exc
    if completed.returncode != 0 or not dst.is_file() or dst.stat().st_size <= 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_CLIP_FFMPEG_FAILED",
                "message": "视频片段处理失败，源视频可能无法解码。",
                "detail": stderr[-400:],
            },
        )
    return {
        "tool": VIDEO_CLIP_TOOL_VERSION,
        "start_s": window.start_s,
        "end_s": window.end_s,
        "keep_audio": flags["kept_soundtrack"],
        "source_has_audio": bool(has_audio),
        "trimmed": flags["trimmed"],
        "reencoded": flags["reencoded"],
    }


def verify_video_clip_output(
    *,
    window: VideoClipWindow,
    expect_audio: bool,
    measured_duration_s: float | None,
    measured_has_audio: bool | None,
) -> None:
    """Refuse a derived file whose probed audio state or duration is not what was asked."""
    if measured_has_audio is not None and bool(measured_has_audio) != bool(expect_audio):
        raise HTTPException(
            409,
            {
                "code": "M4_VIDEO_CLIP_AUDIO_STATE_UNEXPECTED",
                "message": (
                    "派生片段的音轨状态与要求不一致"
                    f"（期望{'保留原声' if expect_audio else '静音'}），已拒绝该文件。"
                ),
            },
        )
    if measured_duration_s is None or not math.isfinite(float(measured_duration_s)):
        raise HTTPException(
            409,
            {
                "code": "M4_VIDEO_CLIP_DURATION_UNEXPECTED",
                "message": "派生片段没有可探测的时长，已拒绝该文件。",
            },
        )
    if abs(float(measured_duration_s) - window.duration_s) > _DURATION_TOLERANCE_S:
        raise HTTPException(
            409,
            {
                "code": "M4_VIDEO_CLIP_DURATION_UNEXPECTED",
                "message": (
                    f"派生片段实际时长 {float(measured_duration_s):.2f} 秒与所选区间 "
                    f"{window.duration_s:.2f} 秒相差过大，已拒绝该文件。"
                ),
            },
        )
