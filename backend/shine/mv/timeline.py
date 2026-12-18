"""Exact sample-coordinate music timeline, H3 frame-grid adjudicator, and FFmpeg media helpers.

Single authoritative time model for MV Studio:
- Decoded master audio samples ``[0, N)`` at sample rate ``R`` are the sole time truth.
- Frame rate is an exact rational ``F = fps_num / fps_den`` (default ``24 / 1``).
- Interior boundary mapping uses exact integer round-half-up:
      frame(s) = floor((2 * s * fps_num + R * fps_den) / (2 * R * fps_den))
- Final total frame count uses exact ceiling so the video covers the master tail
  with tail residual strictly less than one frame:
      total_frames = ceil(N * fps_num / (R * fps_den))
- Segment effective frame counts are derived exclusively by subtracting consecutive
  global frame boundaries, eliminating per-segment rounding drift.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from shine.comfy.vram_guard import H3_FRAME_GRID

# MiniMax-H3 audio VAE native rate (verified in ComfyUI comfy_extras/nodes_minimax_h3.py)
H3_AUDIO_VAE_SAMPLE_RATE = 32000
H3_AUDIO_VAE_CHANNELS = 2
H3_MIN_FRAMES = 5
# Personal-GPU MV segment duration policy: target 4.0..24.0s (default 8.0s).
# One plain pass covers a 10.0s target (240f at 24fps) + 0.5s internal_cut pre-roll (12f) -> 252f
# -> 260f (17*15+5).  A longer segment is one take sampled through overlapping context windows
# (``MiniMaxH3ContextWindows``): per-step VRAM is then bounded by the window, and what still
# grows with the take is host RAM (the clip is decoded and encoded whole).  24s (583 frames) is
# the longest take rendered through on a 16GB card with 32GB of RAM (2026-12-10, free RAM fell
# to about 4.5GB while decoding); longer takes are not verified, so the cap stops there.
MV_MIN_SEGMENT_S = 4.0
MV_MAX_SEGMENT_S = 24.0
MV_DEFAULT_MAX_SEGMENT_S = 8.0
MV_INTERNAL_CUT_PREROLL_S = 0.5
H3_HARD_MAX_FRAMES = 260
# One window is what a 16GB-class card already renders in a single pass, and the overlap is
# the node's own default; both sit on H3's 17k+5 grid so windows start on a latent chunk.
MV_CONTEXT_WINDOW_FRAMES = 226  # 17*13+5
MV_CONTEXT_OVERLAP_FRAMES = 39  # 17*2+5
# Windows sampled jointly at every step each read the same noise as their own framing, and the
# blend re-frames the shot where they meet (2026-12-10: a 24 s take jumped shot size at both
# window boundaries).  The leading steps therefore run window by window, each keeping the whole
# overlap of the window before it, and only then does the take finish jointly.
MV_CONTEXT_SEQUENTIAL_STEPS = 4
MV_CONTEXT_CARRY_FRAMES = MV_CONTEXT_OVERLAP_FRAMES
# A windowed take keeps one renderer busy far longer than a single pass; the poll budget
# grows with the clip so a healthy long take is never abandoned as a timeout.
MV_POLL_TIMEOUT_BASE_S = 600.0
MV_POLL_TIMEOUT_PER_FRAME_S = 5.0
MV_POLL_TIMEOUT_MIN_S = 1200.0
# Auto-arranged segments continue from the previous take by holding its final moments as
# latents (``latent_hold``): the model never re-renders those frames, so the join adds no
# generation to the chain.  Guiding a new pass with the previous take's pixels instead makes
# every segment one step towards the model's idealised face: three same-prompt, same-seed
# 8s takes went natural -> retouched -> waxy (2026-12-10), while two held joins kept the
# skin texture of the first take and their seams were continuous.  The context-only,
# in-shot-cut and still-less modes remain explicit choices.
MV_DEFAULT_CONTINUITY_MODE = "latent_hold"
# The count is the overlap the official context windows use, and a whole number of latent chunks.
# What is held is the upstream take's own final latents (the last ``MV_LATENT_HOLD_FRAMES``
# frames it rendered, saved when it rendered), never a re-encoding of its pixels: a VAE
# encode->decode round trip of those frames came back about 4 luma darker and put a step on
# every join (2026-12-11, measured on a 9-take chain).
MV_LATENT_HOLD_FRAMES = 39  # 17*2+5
#: The most frames any continuity mode may render before a segment's first master sample.
MV_MAX_PRE_ROLL_FRAMES = 48  # 2.0s at 24 fps


def align_h3_frames(frame_count: int) -> int:
    """Snap an integer video frame count up to MiniMax-H3's exact ``17k + 5`` grid."""
    n = max(H3_MIN_FRAMES, int(frame_count))
    rem = (n - 5) % 17
    return n if rem == 0 else n + (17 - rem)


def mv_pre_roll_s(continuity_mode: str, *, fps_num: int = 24, fps_den: int = 1) -> float:
    """Seconds of the upstream's tail a continuity mode renders before the segment's first master sample."""
    if continuity_mode == "internal_cut":
        return MV_INTERNAL_CUT_PREROLL_S
    if continuity_mode == "latent_hold":
        return MV_LATENT_HOLD_FRAMES * fps_den / float(fps_num)
    return 0.0


def mv_hold_pre_roll_frames(upstream_pad_frames: int) -> int:
    """Frames a ``latent_hold`` take renders before its own first master sample.

    The held tail is the upstream's last ``MV_LATENT_HOLD_FRAMES`` *rendered* frames.  The
    upstream's grid padding is rendered but never delivered, so those frames lie inside this
    segment's own span: the take holds them as well and generates only where the upstream
    render ended, which keeps the master clock exact.
    """
    pad = int(upstream_pad_frames)
    if not 0 <= pad <= H3_FRAME_GRID - 1:
        raise MVTimelineError(
            "MV_HOLD_UPSTREAM_INVALID",
            f"上游任务的帧格补齐帧数 {pad} 超出 0..{H3_FRAME_GRID - 1}，无法确定钉住续写的预热帧数。",
            {"upstream_pad_frames": pad},
        )
    return MV_LATENT_HOLD_FRAMES - pad


def latent_tail_rows(path: Path) -> int | None:
    """Temporal length of the ``latent_tensor`` stored in a ComfyUI ``.latent`` file.

    Reads the safetensors header only (8-byte little-endian header size, then JSON).  ``None``
    means the file is not a readable 5-D latent tensor.
    """
    try:
        with Path(path).open("rb") as handle:
            size = int.from_bytes(handle.read(8), "little")
            if not 0 < size <= 64 * 1024 * 1024:
                return None
            shape = json.loads(handle.read(size))["latent_tensor"]["shape"]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    return int(shape[2]) if isinstance(shape, list) and len(shape) == 5 else None


class MVTimelineError(ValueError):
    """Named refusal raised when a music timeline or H3 window cannot be represented legally."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class MasterAudioProbe:
    """Verified metadata of an immutable user music master."""

    sha256: str
    byte_size: int
    container: str
    codec: str
    sample_rate: int
    channels: int
    bit_depth: int | None
    decoded_samples: int
    duration_s: float
    start_time_s: float
    stream_info: dict[str, Any]


@dataclass(frozen=True)
class MappedSegmentSpan:
    """One timeline segment projected onto both sample and global frame coordinates."""

    ordinal: int
    start_sample: int
    end_sample: int
    start_frame: int
    end_frame: int

    @property
    def target_frames(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def sample_count(self) -> int:
        return self.end_sample - self.start_sample

    def start_seconds(self, sample_rate: int) -> float:
        return self.start_sample / float(sample_rate)

    def end_seconds(self, sample_rate: int) -> float:
        return self.end_sample / float(sample_rate)


@dataclass(frozen=True)
class MVRenderWindowPlan:
    """Single adjudicated physical H3 render window and deterministic keep/trim plan."""

    target_frames: int
    render_frames: int
    trim_start_frame: int
    trim_frame_count: int
    pad_audio_frames: int
    fps_num: int
    fps_den: int
    render_duration_s: float
    target_duration_s: float

    @property
    def context_window(self) -> bool:
        """Whether this window is one take sampled through ``MiniMaxH3ContextWindows``.

        One plain pass is bounded by ``H3_HARD_MAX_FRAMES``; anything longer is still a
        single sampling run, only through overlapping windows.  The rule reads nothing but
        the frozen ``render_frames``, so a Worker that rebuilds the plan from the ledger
        reaches the same verdict the plan was admitted under.
        """
        return self.render_frames > H3_HARD_MAX_FRAMES

    @property
    def poll_timeout_s(self) -> float:
        return max(
            MV_POLL_TIMEOUT_MIN_S,
            MV_POLL_TIMEOUT_BASE_S + MV_POLL_TIMEOUT_PER_FRAME_S * self.render_frames,
        )


@dataclass(frozen=True)
class DrivingAudioSlice:
    """Provenance record for a derived driving audio slice (never replaces master)."""

    path: Path
    sha256: str
    byte_size: int
    source_master_sha256: str
    start_sample: int
    end_sample: int
    source_sample_rate: int
    output_sample_rate: int
    output_channels: int
    target_frames: int
    render_frames: int
    pad_audio_frames: int
    output_samples: int
    duration_s: float


class VerifiedMasterSource:
    """One verified read of a music master, shared by every slice of one production batch.

    ``MVMusicMaster.sha256`` is the master's only authoritative identity, so the bytes every
    driving slice is cut from must be exactly the bytes that hash to it.  The batch opens the
    record's file once, hashes it while copying it to a private staging file, and cuts every
    segment's slice from that private copy: the master is therefore read once per batch
    instead of once per segment, and a file replaced, rewritten or deleted after the check
    cannot change what the rest of the batch will submit to H3.
    """

    def __init__(self, *, path: Path, sha256: str, byte_size: int, source_path: Path) -> None:
        self.path = path
        self.sha256 = sha256
        self.byte_size = byte_size
        self.source_path = source_path

    def close(self) -> None:
        """Drop the private copy; the slices are the batch's derived artifacts."""
        self.path.unlink(missing_ok=True)


def open_verified_master(
    master_path: Path,
    *,
    expected_sha256: str,
    expected_byte_size: int | None,
    staging_path: Path,
    chunk_size: int = 4 * 1024 * 1024,
) -> VerifiedMasterSource:
    """Verify ``master_path`` against its ledger identity and stage the verified bytes.

    Hashing and copying happen in the same pass, so the master is read once.  A file that is
    missing, truncated, rewritten or replaced under its own name is refused by name here -
    before any GPU time is spent on a batch whose audio would not be the imported master's.
    """
    path = Path(master_path)
    if not path.is_file():
        raise MVTimelineError(
            "MV_MASTER_FILE_MISSING",
            f"音乐母带文件缺失：{path.name}；该作品的母带无法再核验，请重新导入母带。",
            {"expected_master_sha256": expected_sha256},
        )
    staging_path = Path(staging_path)
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = staging_path.with_suffix(staging_path.suffix + ".tmp")
    digest = hashlib.sha256()
    copied = 0
    try:
        with path.open("rb") as src, tmp_path.open("wb") as dst:
            for chunk in iter(lambda: src.read(chunk_size), b""):
                digest.update(chunk)
                dst.write(chunk)
                copied += len(chunk)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_MASTER_READ_FAILED",
            f"音乐母带读取失败：{path.name}（{exc}）。",
            {"expected_master_sha256": expected_sha256},
        ) from exc
    actual_sha = digest.hexdigest()
    if actual_sha != expected_sha256 or (expected_byte_size is not None and copied != int(expected_byte_size)):
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_MASTER_HASH_MISMATCH",
            (
                "音乐母带文件与导入时记录的权威哈希不一致，已在出片前停止：文件可能已被替换、改写或损坏，"
                "请重新导入母带后再生产。"
            ),
            {
                "expected_master_sha256": expected_sha256,
                "actual_master_sha256": actual_sha,
                "expected_byte_size": expected_byte_size,
                "actual_byte_size": copied,
            },
        )
    tmp_path.replace(staging_path)
    return VerifiedMasterSource(
        path=staging_path,
        sha256=actual_sha,
        byte_size=copied,
        source_path=path,
    )


def validate_rational_fps(fps_num: int, fps_den: int) -> Fraction:
    if not isinstance(fps_num, int) or not isinstance(fps_den, int) or fps_num <= 0 or fps_den <= 0:
        raise MVTimelineError(
            "MV_FPS_INVALID",
            f"帧率必须为正整数有理数，收到 {fps_num}/{fps_den}。",
            {"fps_num": fps_num, "fps_den": fps_den},
        )
    return Fraction(fps_num, fps_den)


def sample_to_frame(sample: int, sample_rate: int, fps_num: int = 24, fps_den: int = 1) -> int:
    """Exact integer round-half-up projection from sample index to global video frame index."""
    if sample < 0:
        raise MVTimelineError("MV_SAMPLE_NEGATIVE", f"采样坐标不能为负数：{sample}。")
    if sample_rate <= 0:
        raise MVTimelineError("MV_SAMPLE_RATE_INVALID", f"采样率必须为正整数：{sample_rate}。")
    validate_rational_fps(fps_num, fps_den)
    denom = sample_rate * fps_den
    return (2 * sample * fps_num + denom) // (2 * denom)


def total_video_frames(decoded_samples: int, sample_rate: int, fps_num: int = 24, fps_den: int = 1) -> int:
    """Exact ceiling frame count covering the full decoded master duration."""
    if decoded_samples <= 0:
        raise MVTimelineError("MV_MASTER_EMPTY", "母带解码采样数必须大于 0。")
    if sample_rate <= 0:
        raise MVTimelineError("MV_SAMPLE_RATE_INVALID", f"采样率必须为正整数：{sample_rate}。")
    validate_rational_fps(fps_num, fps_den)
    denom = sample_rate * fps_den
    return (decoded_samples * fps_num + denom - 1) // denom


def seconds_to_sample(seconds: float, sample_rate: int, decoded_samples: int) -> int:
    """Convert a floating-point timestamp (seconds) into a clamped integer sample index."""
    if not math.isfinite(seconds):
        raise MVTimelineError("MV_TIMESTAMP_INVALID", "时间边界必须是有限数值。")
    if sample_rate <= 0 or decoded_samples <= 0:
        raise MVTimelineError("MV_MASTER_INVALID", "母带采样参数无效。")
    raw = int(math.floor(seconds * sample_rate + 0.5))
    return max(0, min(decoded_samples, raw))


def tail_residual_seconds(
    decoded_samples: int,
    sample_rate: int,
    fps_num: int = 24,
    fps_den: int = 1,
) -> float:
    """Exact tail difference (video_duration - master_duration), guaranteed in [0, 1/fps)."""
    frames = total_video_frames(decoded_samples, sample_rate, fps_num, fps_den)
    video_s = Fraction(frames * fps_den, fps_num)
    master_s = Fraction(decoded_samples, sample_rate)
    return float(video_s - master_s)


def map_boundaries_to_segments(
    boundaries: Sequence[int],
    *,
    decoded_samples: int,
    sample_rate: int,
    fps_num: int = 24,
    fps_den: int = 1,
) -> tuple[list[MappedSegmentSpan], int, float]:
    """Project ordered sample boundaries ``[0, b1, ..., N]`` onto global frame coordinates.

    Guarantees:
    - Starts at 0 and ends at ``decoded_samples`` (strictly increasing, no gaps/overlaps).
    - Last boundary maps to ``total_video_frames`` (ceiling coverage).
    - Every segment produces at least 1 frame; any zero-frame segment raises
      ``MV_ZERO_FRAME_SEGMENT`` instead of silently creating an invalid render task.
    """
    validate_rational_fps(fps_num, fps_den)
    if len(boundaries) < 2:
        raise MVTimelineError("MV_BOUNDARIES_TOO_FEW", "时间轴至少需要起点和终点两个边界。")
    pts = [int(x) for x in boundaries]
    if pts[0] != 0 or pts[-1] != decoded_samples:
        raise MVTimelineError(
            "MV_TIMELINE_COVERAGE_INVALID",
            f"时间轴边界必须完整覆盖母带 [0, {decoded_samples})，当前为 [{pts[0]}, {pts[-1]})。",
            {"first": pts[0], "last": pts[-1], "decoded_samples": decoded_samples},
        )
    for idx in range(len(pts) - 1):
        if pts[idx] >= pts[idx + 1]:
            raise MVTimelineError(
                "MV_BOUNDARIES_NOT_STRICTLY_INCREASING",
                f"时间轴边界必须严格递增：边界 {idx} ({pts[idx]}) >= 边界 {idx + 1} ({pts[idx + 1]})。",
            )

    end_total_frames = total_video_frames(decoded_samples, sample_rate, fps_num, fps_den)
    frame_pts: list[int] = [0]
    for sample_idx in pts[1:-1]:
        frame_pts.append(sample_to_frame(sample_idx, sample_rate, fps_num, fps_den))
    frame_pts.append(end_total_frames)

    spans: list[MappedSegmentSpan] = []
    for ordinal in range(len(pts) - 1):
        sf, ef = frame_pts[ordinal], frame_pts[ordinal + 1]
        if ef <= sf:
            raise MVTimelineError(
                "MV_ZERO_FRAME_SEGMENT",
                f"第 {ordinal + 1} 段映射到视频帧区间 [{sf}, {ef}) 为 0 帧，请合并或拉宽该段。",
                {
                    "ordinal": ordinal + 1,
                    "start_sample": pts[ordinal],
                    "end_sample": pts[ordinal + 1],
                    "start_frame": sf,
                    "end_frame": ef,
                },
            )
        spans.append(
            MappedSegmentSpan(
                ordinal=ordinal + 1,
                start_sample=pts[ordinal],
                end_sample=pts[ordinal + 1],
                start_frame=sf,
                end_frame=ef,
            )
        )
    residual = tail_residual_seconds(decoded_samples, sample_rate, fps_num, fps_den)
    return spans, end_total_frames, residual


def default_segment_boundaries(
    decoded_samples: int,
    sample_rate: int,
    *,
    max_segment_s: float = MV_DEFAULT_MAX_SEGMENT_S,
    fps_num: int = 24,
    fps_den: int = 1,
    candidate_cut_samples: Sequence[int] = (),
) -> list[int]:
    """Split a master into full-coverage segments respecting ``[4.0, 10.0]s`` (default 8.0s).

    When ``candidate_cut_samples`` (e.g. local energy dips/silences) are supplied,
    prefers cuts near the target cadence without ever violating ``max_segment_s``
    or leaving short (<4s) tail slivers whenever total duration allows balancing.
    """
    if decoded_samples <= 0 or sample_rate <= 0:
        raise MVTimelineError("MV_MASTER_INVALID", "母带时长无效，无法分段。")
    if not math.isfinite(max_segment_s) or max_segment_s < MV_MIN_SEGMENT_S or max_segment_s > MV_MAX_SEGMENT_S:
        raise MVTimelineError(
            "MV_MAX_SEGMENT_INVALID",
            f"单段最大时长必须在 [{MV_MIN_SEGMENT_S:.1f}, {MV_MAX_SEGMENT_S:.1f}] 秒之间，收到 {max_segment_s}。",
        )
    fps = validate_rational_fps(fps_num, fps_den)
    # Keep each segment target <= max_segment_s (leaving headroom for 0.5s internal_cut pre-roll on personal GPUs)
    max_target_frames = max(H3_MIN_FRAMES, int(Fraction(max_segment_s).limit_denominator(1000) * fps))
    max_seg_samples = max(1, int(Fraction(max_target_frames * sample_rate, fps)))
    min_seg_samples = max(1, int(min(max_seg_samples // 2, int(MV_MIN_SEGMENT_S * sample_rate))))

    if decoded_samples <= max_seg_samples:
        return [0, decoded_samples]

    sorted_cuts = sorted({int(c) for c in candidate_cut_samples if 0 < int(c) < decoded_samples})
    boundaries = [0]
    cursor = 0
    while decoded_samples - cursor > max_seg_samples:
        remaining = decoded_samples - cursor
        # Avoid leaving a short tail (< 4s) by balancing the last two segments cleanly inside [4s, max_segment_s].
        if remaining <= max_seg_samples + min_seg_samples:
            target = cursor + remaining // 2
        else:
            target = cursor + max_seg_samples
        lo = cursor + max(min_seg_samples, int(max_seg_samples * 0.55))
        hi = min(decoded_samples - min_seg_samples, cursor + max_seg_samples)
        chosen = target
        if sorted_cuts and lo <= hi:
            nearby = [c for c in sorted_cuts if lo <= c <= hi]
            if nearby:
                chosen = min(nearby, key=lambda c: abs(c - target))
        chosen = max(cursor + 1, min(decoded_samples - 1, chosen))
        boundaries.append(chosen)
        cursor = chosen
    boundaries.append(decoded_samples)
    return boundaries


def plan_mv_render_window(
    target_frames: int,
    *,
    fps_num: int = 24,
    fps_den: int = 1,
    max_segment_s: float = MV_DEFAULT_MAX_SEGMENT_S,
    min_render_frames: int = H3_MIN_FRAMES,
    pre_roll_s: float = 0.0,
) -> MVRenderWindowPlan:
    """Single MV adjudicator mapping a segment's ``target_frames`` (+ optional pre-roll)
    to H3's ``17k+5`` grid within the ``MV_MIN_SEGMENT_S..MV_MAX_SEGMENT_S`` bounds.

    - ``target_frames`` must stay within ``max_segment_s`` (itself capped at ``MV_MAX_SEGMENT_S``).
    - When ``pre_roll_s > 0`` (0.5s for ``internal_cut``, the held tail for ``latent_hold``), prepends
      ``pre_roll_frames`` to ``render_frames``, sets ``trim_start_frame = pre_roll_frames``, and keeps
      ``trim_frame_count = target_frames`` so the final trimmed clip matches the master
      timeline frame-for-frame with zero lip-sync drift.
    - A window longer than one plain pass (``H3_HARD_MAX_FRAMES``) is one take sampled
      through context windows; it is refused only beyond the segment bound.
    - ``pad_audio_frames = render_frames - (pre_roll_frames + target_frames)`` pads tail
      silence strictly on the driving WAV copy.
    """
    fps = validate_rational_fps(fps_num, fps_den)
    if target_frames <= 0:
        raise MVTimelineError("MV_ZERO_FRAME_SEGMENT", "目标片段帧数必须大于 0。")
    if not math.isfinite(max_segment_s) or max_segment_s < MV_MIN_SEGMENT_S or max_segment_s > MV_MAX_SEGMENT_S:
        raise MVTimelineError(
            "MV_MAX_SEGMENT_INVALID",
            f"单段上限必须在 [{MV_MIN_SEGMENT_S:.1f}, {MV_MAX_SEGMENT_S:.1f}] 秒范围内，当前为 {max_segment_s}。",
        )
    pre_s = max(0.0, float(pre_roll_s or 0.0))
    pre_roll_frames = int(round(pre_s * float(fps))) if pre_s > 0.0 else 0
    # A pre-roll is a number of frames (12 for an in-shot cut, 39 for a held tail), so the bound
    # is one too: two seconds' worth at the model's native 24 fps, whatever the project's fps.
    if pre_roll_frames > MV_MAX_PRE_ROLL_FRAMES:
        raise MVTimelineError(
            "MV_PREROLL_INVALID",
            f"接续预热必须在 [0, {MV_MAX_PRE_ROLL_FRAMES}] 帧范围内，当前为 {pre_roll_frames} 帧。",
            {"pre_roll_frames": pre_roll_frames, "max_pre_roll_frames": MV_MAX_PRE_ROLL_FRAMES},
        )

    # The target cap allows the one frame a fractional-second ceiling can add.
    user_target_cap = int(math.ceil(float(Fraction(max_segment_s).limit_denominator(1000) * fps)))
    if target_frames > user_target_cap:
        raise MVTimelineError(
            "MV_SEGMENT_EXCEEDS_MAX_DURATION",
            (
                f"该段目标帧数 {target_frames} 超出当前单段上限 {user_target_cap} 帧"
                f"（{max_segment_s:.1f}s），请拆分该段或将单段上限调至 4–{MV_MAX_SEGMENT_S:.0f} 秒内的合适值。"
            ),
            {"target_frames": target_frames, "max_frames": user_target_cap, "max_segment_s": max_segment_s},
        )
    effective_min = align_h3_frames(max(H3_MIN_FRAMES, int(min_render_frames)))
    total_needed = pre_roll_frames + target_frames
    render_frames = align_h3_frames(max(effective_min, total_needed))
    long_take_cap = align_h3_frames(user_target_cap + pre_roll_frames)
    if render_frames > long_take_cap:
        raise MVTimelineError(
            "MV_SEGMENT_EXCEEDS_MAX_DURATION",
            (
                f"对齐 H3 17k+5 帧格（含 {pre_roll_frames} 帧镜内切预热）后需要 {render_frames} 帧，"
                f"超出单段上限 {max_segment_s:.1f} 秒（{long_take_cap} 帧），请拆分该段。"
            ),
            {
                "target_frames": target_frames,
                "render_frames": render_frames,
                "max_frames": long_take_cap,
                "max_segment_s": max_segment_s,
            },
        )
    pad_frames = max(0, render_frames - total_needed)
    return MVRenderWindowPlan(
        target_frames=target_frames,
        render_frames=render_frames,
        trim_start_frame=pre_roll_frames,
        trim_frame_count=target_frames,
        pad_audio_frames=pad_frames,
        fps_num=fps_num,
        fps_den=fps_den,
        render_duration_s=float(Fraction(render_frames, fps)),
        target_duration_s=float(Fraction(target_frames, fps)),
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_int_or_none(val: Any) -> int | None:
    if val is None or val == "" or str(val).upper() == "N/A":
        return None
    try:
        parsed = int(val)
        return parsed if parsed > 0 else None
    except (TypeError, ValueError):
        return None


def probe_music_master(
    path: Path,
    *,
    ffprobe_path: str = "ffprobe",
    ffmpeg_path: str = "ffmpeg",
) -> MasterAudioProbe:
    """Inspect a music master via ffprobe + true PCM decode sample count.

    Never mutates ``path`` and never guesses unknown bit depth.
    """
    if not path.is_file():
        raise MVTimelineError("MV_MASTER_FILE_MISSING", f"音乐母带文件不存在：{path.name}")
    ffprobe = shutil.which(ffprobe_path)
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffprobe or not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg/FFprobe，无法解码音乐母带。")

    probe_cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(
        probe_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False
    )
    if proc.returncode != 0:
        raise MVTimelineError("MV_MASTER_PROBE_FAILED", f"无法解析音频元数据：{proc.stderr.strip()[:240]}")
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise MVTimelineError("MV_MASTER_PROBE_FAILED", "ffprobe 输出 JSON 无法解析。") from exc

    streams = [s for s in (payload.get("streams") or []) if s.get("codec_type") == "audio"]
    if not streams:
        raise MVTimelineError("MV_MASTER_NO_AUDIO_STREAM", "上传文件中不包含有效音频轨。")
    stream = streams[0]
    fmt = payload.get("format") or {}

    sample_rate = _parse_int_or_none(stream.get("sample_rate"))
    channels = _parse_int_or_none(stream.get("channels"))
    if not sample_rate or not channels:
        raise MVTimelineError("MV_MASTER_STREAM_INVALID", "无法识别音频采样率或声道数。")

    bit_depth = _parse_int_or_none(stream.get("bits_per_raw_sample")) or _parse_int_or_none(
        stream.get("bits_per_sample")
    )
    start_time_raw = stream.get("start_time")
    if start_time_raw in (None, "", "N/A"):
        start_time_raw = fmt.get("start_time")
    try:
        start_time_s = float(start_time_raw) if start_time_raw not in (None, "", "N/A") else 0.0
    except (TypeError, ValueError):
        start_time_s = 0.0

    # Count exact decoded PCM samples per channel (s32le = 4 bytes/sample/channel).
    # Reading streamed stdout avoids creating any temp file and captures real gapless length.
    decode_cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-f",
        "s32le",
        "-acodec",
        "pcm_s32le",
        "pipe:1",
    ]
    decoded_bytes = 0
    proc_dec = subprocess.Popen(decode_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc_dec.stdout is not None and proc_dec.stderr is not None
    try:
        while True:
            chunk = proc_dec.stdout.read(262144)
            if not chunk:
                break
            decoded_bytes += len(chunk)
        stderr_data = proc_dec.stderr.read()
        ret = proc_dec.wait(timeout=120)
    finally:
        proc_dec.stdout.close()
        proc_dec.stderr.close()

    if ret != 0 or decoded_bytes == 0:
        err = stderr_data.decode("utf-8", errors="replace").strip()
        raise MVTimelineError("MV_MASTER_DECODE_FAILED", f"音频母带解码失败：{err[:240]}")

    bytes_per_frame = 4 * channels
    decoded_samples = decoded_bytes // bytes_per_frame
    if decoded_samples <= 0:
        raise MVTimelineError("MV_MASTER_EMPTY", "音频母带解码后采样数为 0。")

    return MasterAudioProbe(
        sha256=_sha256_file(path),
        byte_size=path.stat().st_size,
        container=str(fmt.get("format_name") or path.suffix.lstrip(".") or "unknown"),
        codec=str(stream.get("codec_name") or "unknown"),
        sample_rate=sample_rate,
        channels=channels,
        bit_depth=bit_depth,
        decoded_samples=decoded_samples,
        duration_s=decoded_samples / float(sample_rate),
        start_time_s=start_time_s,
        stream_info={
            "codec_name": stream.get("codec_name"),
            "codec_long_name": stream.get("codec_long_name"),
            "sample_fmt": stream.get("sample_fmt"),
            "channel_layout": stream.get("channel_layout"),
            "bit_rate": stream.get("bit_rate") or fmt.get("bit_rate"),
            "format_name": fmt.get("format_name"),
        },
    )


def slice_driving_audio(
    master: VerifiedMasterSource,
    out_wav_path: Path,
    *,
    start_sample: int,
    end_sample: int,
    source_sample_rate: int,
    window_plan: MVRenderWindowPlan,
    output_sample_rate: int = H3_AUDIO_VAE_SAMPLE_RATE,
    output_channels: int = H3_AUDIO_VAE_CHANNELS,
    ffmpeg_path: str = "ffmpeg",
) -> DrivingAudioSlice:
    """Extract an exact sample-bounded driving WAV copy for H3 Audio Lock.

    - Cuts from ``master.path``, the batch's verified copy of the imported master, and records
      the ledger's authoritative hash on every slice, so what H3 receives is the audio the
      request was frozen on - never a file that changed under its own name mid-batch.
    - Reads that copy read-only; never modifies or normalizes the original master.
    - Uses ``atrim=start_sample=S:end_sample=E,asetpts=PTS-STARTPTS`` on the
      decoded master before resampling to H3 Audio VAE's native 32 kHz stereo.
    - Covers the full ``render_frames`` H3 grid exactly.  The grid padding past the segment's
      end is driven by the master samples that really follow it, because a ``latent_hold``
      continuation keeps and delivers those very frames; only where the master itself ends is
      what is left silent.
    """
    master_path = master.path
    if not master_path.is_file():
        raise MVTimelineError(
            "MV_MASTER_FILE_MISSING", f"本次生产已核验的音乐母带副本缺失：{master_path.name}"
        )
    if start_sample < 0 or end_sample <= start_sample:
        raise MVTimelineError(
            "MV_SLICE_RANGE_INVALID",
            f"驱动音频切片范围无效：[{start_sample}, {end_sample})。",
        )
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg，无法切分驱动音频。")

    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    fps = Fraction(window_plan.fps_num, window_plan.fps_den)
    # When internal_cut pre-roll is active (trim_start_frame > 0), start the driving WAV
    # exactly pre_roll_frames BEFORE start_sample so that master sample `start_sample` lands
    # at exact frame `trim_start_frame` (e.g. 0.500s) with 0ms lip-sync offset.
    pre_roll_frames = max(0, int(window_plan.trim_start_frame))
    pre_roll_src_samples = (
        int(round(float(Fraction(pre_roll_frames * source_sample_rate, fps))))
        if pre_roll_frames > 0
        else 0
    )
    eff_start_sample = max(0, start_sample - pre_roll_src_samples)
    lead_silence_src_samples = max(0, pre_roll_src_samples - start_sample)
    lead_silence_ms = (
        round(lead_silence_src_samples * 1000.0 / float(source_sample_rate), 3)
        if lead_silence_src_samples > 0
        else 0.0
    )

    # Exact sample count at output_sample_rate covering render_frames at fps
    render_out_samples = int(math.ceil(float(Fraction(window_plan.render_frames * output_sample_rate, fps))))
    target_out_samples = int(
        round(
            float(
                Fraction(
                    (end_sample - eff_start_sample + lead_silence_src_samples) * output_sample_rate,
                    source_sample_rate,
                )
            )
        )
    )
    final_out_samples = max(render_out_samples, target_out_samples, 1)

    # ``atrim`` past the end of the master simply yields fewer samples, so the last segment of a
    # song gets silence for its padding without the master's length having to be known here.
    tail_src_samples = int(
        round(float(Fraction(max(0, int(window_plan.pad_audio_frames)) * source_sample_rate, fps)))
    )
    filters = [
        f"atrim=start_sample={eff_start_sample}:end_sample={end_sample + tail_src_samples}",
        "asetpts=PTS-STARTPTS",
        f"aresample={output_sample_rate}:async=0",
        f"aformat=sample_fmts=s16:channel_layouts={'stereo' if output_channels == 2 else 'mono'}",
    ]
    if lead_silence_ms > 0.0:
        filters.append(f"adelay={lead_silence_ms}:all=1")
    filters.extend(
        [
            f"apad=whole_len={final_out_samples}",
            f"atrim=start_sample=0:end_sample={final_out_samples}",
            "asetpts=PTS-STARTPTS",
        ]
    )
    tmp_path = out_wav_path.with_suffix(".tmp.wav")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(master_path),
        "-map",
        "0:a:0",
        "-af",
        ",".join(filters),
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(output_sample_rate),
        "-ac",
        str(output_channels),
        str(tmp_path),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False
    )
    if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError("MV_DRIVING_SLICE_FAILED", f"驱动音频切片失败：{proc.stderr.strip()[:240]}")
    tmp_path.replace(out_wav_path)
    return DrivingAudioSlice(
        path=out_wav_path,
        sha256=_sha256_file(out_wav_path),
        byte_size=out_wav_path.stat().st_size,
        source_master_sha256=master.sha256,
        start_sample=start_sample,
        end_sample=end_sample,
        source_sample_rate=source_sample_rate,
        output_sample_rate=output_sample_rate,
        output_channels=output_channels,
        target_frames=window_plan.target_frames,
        render_frames=window_plan.render_frames,
        pad_audio_frames=window_plan.pad_audio_frames,
        output_samples=final_out_samples,
        duration_s=final_out_samples / float(output_sample_rate),
    )


def count_decoded_video_frames(
    video_path: Path,
    *,
    ffprobe_path: str = "ffprobe",
) -> tuple[int, int, int, float]:
    """Count exact decoded video frames and dimensions via ffprobe ``-count_frames``."""
    ffprobe = shutil.which(ffprobe_path)
    if not ffprobe:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFprobe，无法核验视频帧数。")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-count_frames",
        "-show_entries",
        "stream=nb_read_frames,nb_frames,width,height,r_frame_rate,avg_frame_rate",
        "-print_format",
        "json",
        str(video_path),
    ]
    # Full-resolution 2x outputs (2688x1536, ~118 s / 2832 frames) take well over two
    # minutes to decode in ffprobe -count_frames on CPU; keep real headroom for x2 delivery.
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False
    )
    if proc.returncode != 0:
        raise MVTimelineError("MV_VIDEO_PROBE_FAILED", f"视频帧数核验失败：{proc.stderr.strip()[:240]}")
    payload = json.loads(proc.stdout or "{}")
    streams = payload.get("streams") or []
    if not streams:
        raise MVTimelineError("MV_VIDEO_STREAM_MISSING", "视频文件缺少有效视频流。")
    st = streams[0]
    frames = _parse_int_or_none(st.get("nb_read_frames")) or _parse_int_or_none(st.get("nb_frames")) or 0
    width = _parse_int_or_none(st.get("width")) or 0
    height = _parse_int_or_none(st.get("height")) or 0
    rate_str = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "24/1")
    try:
        fps = float(Fraction(rate_str)) if "/" in rate_str else float(rate_str)
    except (ValueError, ZeroDivisionError):
        fps = 24.0
    return frames, width, height, fps


def trim_and_strip_h3_video(
    raw_video_path: Path,
    out_video_path: Path,
    *,
    trim_start_frame: int,
    target_frames: int,
    fps_num: int = 24,
    fps_den: int = 1,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> dict[str, Any]:
    """Deterministically trim raw H3 output to ``[trim_start_frame, +target_frames)`` and strip ALL audio.

    H3 audio is never allowed into MV candidates or deliveries.
    Refuses if source has fewer decoded frames than ``trim_start_frame + target_frames``
    (never silently pads black/freeze frames).
    """
    if not raw_video_path.is_file():
        raise MVTimelineError("MV_RAW_VIDEO_MISSING", f"原始生成视频缺失：{raw_video_path.name}")
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg，无法裁切视频。")

    src_frames, _, _, _ = count_decoded_video_frames(raw_video_path, ffprobe_path=ffprobe_path)
    end_frame = trim_start_frame + target_frames
    if src_frames < end_frame:
        raise MVTimelineError(
            "MV_SOURCE_FRAMES_INSUFFICIENT",
            f"H3 输出有效帧数 {src_frames} 少于目标区间 [{trim_start_frame}, {end_frame})，请重拍或调整分段。",
            {"source_frames": src_frames, "trim_start_frame": trim_start_frame, "target_frames": target_frames},
        )

    out_video_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_video_path.with_suffix(".tmp.mp4")
    fps_expr = f"{fps_num}/{fps_den}"
    vf = f"trim=start_frame={trim_start_frame}:end_frame={end_frame},setpts=N/({fps_expr})/TB"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(raw_video_path),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        vf,
        "-r",
        fps_expr,
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-preset",
        "medium",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(tmp_path),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False
    )
    if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError("MV_VIDEO_TRIM_FAILED", f"视频帧裁切与音轨剥离失败：{proc.stderr.strip()[:240]}")

    out_frames, out_w, out_h, out_fps = count_decoded_video_frames(tmp_path, ffprobe_path=ffprobe_path)
    if out_frames != target_frames:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_VIDEO_TRIM_FRAME_MISMATCH",
            f"裁切后实际帧数 {out_frames} 与目标帧数 {target_frames} 不一致。",
            {"measured_frames": out_frames, "target_frames": target_frames},
        )
    tmp_path.replace(out_video_path)
    return {
        "path": str(out_video_path),
        "sha256": _sha256_file(out_video_path),
        "byte_size": out_video_path.stat().st_size,
        "frames": out_frames,
        "width": out_w,
        "height": out_h,
        "fps": out_fps,
        "duration_s": float(Fraction(out_frames * fps_den, fps_num)),
        "audio_stripped": True,
    }
