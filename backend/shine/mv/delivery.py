"""High-fidelity MV assembly, master-audio protection, and delivery verification.

Non-negotiable audio invariants:
1. H3-generated audio NEVER enters any MV delivery. Every candidate video segment
   is verified video-only and concatenated in exact frame order (hard cuts, zero
   crossfade/speed-change/frame-padding).
2. Original user master audio is read ONCE in full and muxed with explicit stream
   mapping (``-map 0:v:0 -map 1:a:0``). The master file must equal the SHA-256 frozen
   with its ledger record at import - checked before anything is written and again after
   the mux - and its first decoded sample must start on frame 0 of the delivered cut.
3. Three explicit delivery profiles:
   - ``stream_copy`` (default): container chosen to stream-copy the original audio
     bitstream verbatim without re-encoding (MKV for FLAC/WAV/Opus/etc., MP4 for AAC/MP3).
   - ``lossless_master``: MKV with lossless FLAC (or PCM) preserving sample rate,
     channels, and decoded PCM sample hash/length (never claiming lossy->lossless
     restores lost fidelity).
   - ``high_quality_aac``: MP4 + AAC 320 kbps, explicitly marked lossy.
4. Never uses ``-shortest`` (which risks truncating the master tail), never forces
   ``-ar`` / ``-ac`` / loudness normalization on the master.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from shine.foundation.delivery_format import (
    DEFAULT_DELIVERY_FORMAT,
    DELIVERY_FORMAT_LOSSLESS_MKV,
    DELIVERY_FORMAT_PRORES_MOV,
    get_delivery_format_spec,
)
from shine.mv.timeline import (
    MVTimelineError,
    count_decoded_video_frames,
    probe_music_master,
)

DEFAULT_MV_DELIVERY_PROFILE = DELIVERY_FORMAT_LOSSLESS_MKV
DELIVERY_PROFILES = (
    DELIVERY_FORMAT_LOSSLESS_MKV,
    DELIVERY_FORMAT_PRORES_MOV,
    "stream_copy",
    "lossless_master",
    "high_quality_aac",
)

# Audio codecs safe to stream-copy into MP4 vs MKV containers
_MP4_COPY_AUDIO_CODECS = frozenset({"aac", "mp3", "alac", "ac3", "eac3"})
_LOSSLESS_AUDIO_CODECS = frozenset({"flac", "alac", "wavpack"})


@dataclass(frozen=True)
class MVAssemblySegmentInput:
    segment_key: str
    ordinal: int
    job_id: str
    video_path: Path
    expected_frames: int
    video_sha256: str


@dataclass(frozen=True)
class MVAssemblyReceipt:
    delivery_profile: str
    video_only_path: Path
    video_only_sha256: str
    output_path: Path
    output_sha256: str
    output_bytes: int
    container: str
    video_codec: str
    audio_codec: str
    audio_sample_rate: int
    audio_channels: int
    audio_stream_copied: bool
    is_lossy_delivery: bool
    master_sha256_before: str
    master_sha256_after: str
    pcm_verified: bool | None
    expected_video_frames: int
    measured_video_frames: int
    measured_video_duration_s: float
    measured_audio_duration_s: float
    duration_delta_s: float
    evidence: dict[str, Any]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _decoded_pcm_digest(
    audio_or_media_path: Path,
    *,
    ffmpeg_path: str = "ffmpeg",
) -> tuple[str, int]:
    """Compute SHA-256 and byte length of exact decoded s32le PCM of stream 0:a:0."""
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg，无法核验 PCM 样本一致性。")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(audio_or_media_path),
        "-map",
        "0:a:0",
        "-f",
        "s32le",
        "-acodec",
        "pcm_s32le",
        "pipe:1",
    ]
    h = hashlib.sha256()
    total_bytes = 0
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None and proc.stderr is not None
    try:
        while True:
            chunk = proc.stdout.read(262144)
            if not chunk:
                break
            h.update(chunk)
            total_bytes += len(chunk)
        stderr_data = proc.stderr.read()
        ret = proc.wait(timeout=180)
    finally:
        proc.stdout.close()
        proc.stderr.close()
    if ret != 0 or total_bytes == 0:
        err = stderr_data.decode("utf-8", errors="replace").strip()
        raise MVTimelineError("MV_PCM_VERIFY_FAILED", f"音频 PCM 解码校验失败：{err[:240]}")
    return h.hexdigest(), total_bytes


def _probe_streams(media_path: Path, *, ffprobe_path: str = "ffprobe") -> dict[str, Any]:
    ffprobe = shutil.which(ffprobe_path)
    if not ffprobe:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFprobe。")
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise MVTimelineError("MV_DELIVERY_PROBE_FAILED", f"成片 ffprobe 校验失败：{proc.stderr.strip()[:240]}")
    return json.loads(proc.stdout or "{}")


def _is_lossless_codec(codec_name: str) -> bool:
    c = str(codec_name or "").lower()
    return c in _LOSSLESS_AUDIO_CODECS or c.startswith("pcm_")


def concat_mv_video_segments(
    segments: Sequence[MVAssemblySegmentInput],
    out_video_only_path: Path,
    *,
    width: int,
    height: int,
    fps_num: int = 24,
    fps_den: int = 1,
    delivery_format: str = DEFAULT_DELIVERY_FORMAT,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> dict[str, Any]:
    """Concatenate ordered MV video-only segments in exact frame order with zero audio."""
    if not segments:
        raise MVTimelineError("MV_ASSEMBLY_NO_SEGMENTS", "没有可供合成的 MV 片段。")
    try:
        fmt_spec = get_delivery_format_spec(delivery_format)
    except ValueError as exc:
        raise MVTimelineError("MV_DELIVERY_PROFILE_UNKNOWN", f"不支持的视频封装格式：{delivery_format}") from exc
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg，无法合成 MV 视频。")

    ordered = sorted(segments, key=lambda s: s.ordinal)
    expected_total_frames = 0
    for seg in ordered:
        if not seg.video_path.is_file():
            raise MVTimelineError(
                "MV_SEGMENT_VIDEO_MISSING",
                f"第 {seg.ordinal} 段视频文件缺失：{seg.video_path.name}",
            )
        actual_sha = _sha256_file(seg.video_path)
        if seg.video_sha256 and actual_sha != seg.video_sha256:
            raise MVTimelineError(
                "MV_SEGMENT_VIDEO_SHA_MISMATCH",
                f"第 {seg.ordinal} 段视频校验和与台账不一致，拒绝合成。",
            )
        frames, _, _, _ = count_decoded_video_frames(seg.video_path, ffprobe_path=ffprobe_path)
        if frames < seg.expected_frames:
            raise MVTimelineError(
                "MV_SOURCE_FRAMES_INSUFFICIENT",
                (
                    f"第 {seg.ordinal} 段视频实际仅 {frames} 帧，"
                    f"少于时间轴要求的 {seg.expected_frames} 帧，请重拍或调整边界。"
                ),
            )
        expected_total_frames += seg.expected_frames

    out_video_only_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_video_only_path.with_suffix(f".tmp{fmt_spec.extension}")
    fps_expr = f"{fps_num}/{fps_den}"

    cmd: list[str] = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    # Segments are joined exactly as rendered.  Shifting each one's mean luma toward the first
    # segment's (the 2026-12-10 close-out fix for a chain that drifted dark every segment) puts
    # a step on every join whose neighbours merely differ in framing: a held continuation is
    # seamless by construction, and three such 8s takes of one shot measured mean luma 62.6 /
    # 56.8 / 65.4 as the camera moved in.  The drift itself ended with the held continuation.
    for idx, seg in enumerate(ordered):
        cmd.extend(["-i", str(seg.video_path)])
        filter_parts.append(
            f"[{idx}:v:0]trim=start_frame=0:end_frame={seg.expected_frames},"
            f"setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:flags=lanczos,setsar=1[v{idx}]"
        )
        concat_inputs.append(f"[v{idx}]")
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(ordered)}:v=1:a=0,setpts=N/({fps_expr})/TB[vout]")

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-an",
            "-r",
            fps_expr,
            *fmt_spec.video_codec_args,
            *fmt_spec.container_flags,
            str(tmp_path),
        ]
    )
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False
    )
    if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError("MV_VIDEO_CONCAT_FAILED", f"MV 纯视频拼接失败：{proc.stderr.strip()[:240]}")

    measured_frames, measured_w, measured_h, measured_fps = count_decoded_video_frames(
        tmp_path, ffprobe_path=ffprobe_path
    )
    if measured_frames != expected_total_frames:
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_VIDEO_CONCAT_FRAME_MISMATCH",
            f"拼接后总帧数 {measured_frames} 与时间轴预期 {expected_total_frames} 不一致。",
        )
    # Confirm zero audio streams
    probe = _probe_streams(tmp_path, ffprobe_path=ffprobe_path)
    if any(s.get("codec_type") == "audio" for s in (probe.get("streams") or [])):
        tmp_path.unlink(missing_ok=True)
        raise MVTimelineError("MV_VIDEO_ONLY_AUDIO_LEAK", "纯视频拼接产物中意外检测到音轨。")

    tmp_path.replace(out_video_only_path)
    return {
        "path": out_video_only_path,
        "sha256": _sha256_file(out_video_only_path),
        "frames": measured_frames,
        "width": measured_w,
        "height": measured_h,
        "fps": measured_fps,
        "duration_s": float(Fraction(measured_frames * fps_den, fps_num)),
    }


def mux_mv_with_master(
    *,
    video_only_path: Path,
    video_only_sha256: str,
    expected_video_frames: int,
    master_path: Path,
    expected_master_sha256: str,
    output_dir: Path,
    output_stem: str,
    delivery_profile: str = DEFAULT_MV_DELIVERY_PROFILE,
    fps_num: int = 24,
    fps_den: int = 1,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> MVAssemblyReceipt:
    """Mux a verified video-only MV timeline once with the unmodified original music master.

    ``expected_master_sha256`` is the hash frozen with the master's ledger record when it was
    imported - the authority the candidates' audio<->frame mapping was built on.  The file on
    disk must still equal it before anything is written and again after the mux.  Hashing the
    file against itself would only show it stayed the same while this function ran; a master
    replaced or rewritten since import would otherwise pass and be delivered against a mapping
    made for different audio.
    """
    profile = str(delivery_profile or DEFAULT_MV_DELIVERY_PROFILE).strip().lower()
    if profile not in DELIVERY_PROFILES:
        raise MVTimelineError(
            "MV_DELIVERY_PROFILE_UNKNOWN",
            f"不支持的 MV 交付档位：{delivery_profile}。",
            {"allowed": list(DELIVERY_PROFILES)},
        )
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg:
        raise MVTimelineError("FFMPEG_UNAVAILABLE", "未检测到 FFmpeg，无法封装母带成片。")

    master_probe = probe_music_master(master_path, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    master_sha_before = master_probe.sha256
    if master_sha_before != expected_master_sha256:
        raise MVTimelineError(
            "MV_MASTER_HASH_MISMATCH",
            "音乐母带文件与导入时冻结的权威哈希不一致，拒绝封装成片：文件可能已被替换或改写，请重新导入母带。",
            {"expected_master_sha256": expected_master_sha256, "actual_master_sha256": master_sha_before},
        )
    src_codec = master_probe.codec.lower()

    audio_args: list[str]
    audio_stream_copied = False
    is_lossy_delivery = False

    if profile == DELIVERY_FORMAT_LOSSLESS_MKV:
        container = "matroska"
        ext = ".mkv"
        extra_flags = []
        is_lossy_delivery = not _is_lossless_codec(src_codec)
        if src_codec == "flac" or not _is_lossless_codec(src_codec):
            # Stream-copy FLAC or original lossy master bitstream verbatim into MKV.
            audio_args = ["-c:a", "copy"]
            audio_stream_copied = True
        else:
            # Uncompressed WAV/PCM -> lossless FLAC preserving original sr/ch and exact PCM.
            audio_args = ["-c:a", "flac", "-compression_level", "5"]
            audio_stream_copied = False
    elif profile == DELIVERY_FORMAT_PRORES_MOV:
        container = "mov"
        ext = ".mov"
        extra_flags = ["-movflags", "+faststart"]
        is_lossy_delivery = not _is_lossless_codec(src_codec)
        audio_args = ["-c:a", "pcm_s24le"]
        audio_stream_copied = False
    elif profile == "stream_copy":
        audio_stream_copied = True
        is_lossy_delivery = not _is_lossless_codec(src_codec)
        if src_codec in _MP4_COPY_AUDIO_CODECS:
            container = "mp4"
            ext = ".mp4"
            extra_flags = ["-movflags", "+faststart"]
        else:
            container = "matroska"
            ext = ".mkv"
            extra_flags = []
        audio_args = ["-c:a", "copy"]
    elif profile == "lossless_master":
        container = "matroska"
        ext = ".mkv"
        extra_flags = []
        is_lossy_delivery = not _is_lossless_codec(src_codec)
        if _is_lossless_codec(src_codec):
            # Stream-copy lossless FLAC/PCM directly if already lossless, else encode FLAC without altering sr/ch
            audio_args = ["-c:a", "copy"] if src_codec == "flac" else ["-c:a", "flac", "-compression_level", "5"]
            audio_stream_copied = src_codec == "flac"
        else:
            # Transcode decoded lossy master to lossless FLAC container (preserving sr/ch;
            # never claims restored fidelity)
            audio_args = ["-c:a", "flac", "-compression_level", "5"]
            audio_stream_copied = False
    else:  # high_quality_aac
        container = "mp4"
        ext = ".mp4"
        extra_flags = ["-movflags", "+faststart"]
        audio_args = ["-c:a", "aac", "-b:a", "320k"]
        audio_stream_copied = False
        is_lossy_delivery = True

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"{output_stem}{ext}"
    tmp_out = output_dir / f".{output_stem}.tmp{ext}"

    # Explicit stream mapping: ONLY video from 0:v:0 and ONLY master audio from 1:a:0.
    # Strictly NO -shortest, NO -ar/-ac forced resampling, NO loudness/fade filters.
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(video_only_path),
        "-i",
        str(master_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        *audio_args,
        *extra_flags,
        str(tmp_out),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False
    )
    if proc.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError("MV_MUX_FAILED", f"MV 母带封装失败：{proc.stderr.strip()[:240]}")

    # Verify the master on disk is still the one the record froze: after, as before.
    master_sha_after = _sha256_file(master_path)
    if master_sha_after != expected_master_sha256:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError("MV_MASTER_MUTATED", "封装后检测到原始音乐母带哈希变化，中止交付。")

    # Verify output streams, frame count, and audio PCM fidelity (for stream_copy / lossless_master)
    measured_frames, _, _, _ = count_decoded_video_frames(tmp_out, ffprobe_path=ffprobe_path)
    if measured_frames != expected_video_frames:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_DELIVERY_FRAME_MISMATCH",
            f"成片视频帧数 {measured_frames} 与时间轴总帧数 {expected_video_frames} 不一致。",
        )

    probe = _probe_streams(tmp_out, ffprobe_path=ffprobe_path)
    streams = probe.get("streams") or []
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if len(v_streams) != 1 or len(a_streams) != 1:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_DELIVERY_STREAM_COUNT_INVALID",
            f"成片流数量异常：video={len(v_streams)}, audio={len(a_streams)}。",
        )

    v_st, a_st = v_streams[0], a_streams[0]
    out_sr = int(a_st.get("sample_rate") or master_probe.sample_rate)
    out_ch = int(a_st.get("channels") or master_probe.channels)
    if out_sr != master_probe.sample_rate or out_ch != master_probe.channels:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_DELIVERY_AUDIO_PARAM_DRIFT",
            (
                f"成片音频采样率/声道 ({out_sr}Hz/{out_ch}ch) 与原母带 "
                f"({master_probe.sample_rate}Hz/{master_probe.channels}ch) 不一致。"
            ),
        )

    # The mapping was built on the decoded master: its first sample sits on frame 0.  The mux
    # must therefore start the audio at 0 - not at the source container's own start offset,
    # which only describes padding in that container (an MP3's encoder delay, for instance).
    frame_period = float(Fraction(fps_den, fps_num))
    try:
        audio_start_s = float(a_st.get("start_time"))
    except (TypeError, ValueError):
        audio_start_s = 0.0
    if abs(audio_start_s) > frame_period:
        tmp_out.unlink(missing_ok=True)
        raise MVTimelineError(
            "MV_DELIVERY_AUDIO_OFFSET",
            f"成片音轨起点 {audio_start_s:.6f}s 偏离 0 超过一帧（{frame_period:.6f}s），封装引入了额外音画偏移。",
            {"output_audio_start_s": audio_start_s, "frame_period_s": frame_period},
        )

    pcm_verified: bool | None = None
    pcm_evidence: dict[str, Any] = {}
    if profile in {DELIVERY_FORMAT_LOSSLESS_MKV, DELIVERY_FORMAT_PRORES_MOV, "stream_copy", "lossless_master"}:
        src_pcm_sha, src_pcm_bytes = _decoded_pcm_digest(master_path, ffmpeg_path=ffmpeg_path)
        out_pcm_sha, out_pcm_bytes = _decoded_pcm_digest(tmp_out, ffmpeg_path=ffmpeg_path)
        # Note: for lossy MP3/AAC stream-copied into MKV/MP4, container priming/padding metadata can
        # slightly shift decoded length across containers; for lossless sources PCM must match byte-for-byte.
        pcm_exact = (src_pcm_sha == out_pcm_sha) and (src_pcm_bytes == out_pcm_bytes)
        pcm_verified = pcm_exact
        pcm_evidence = {
            "source_pcm_sha256": src_pcm_sha,
            "source_pcm_bytes": src_pcm_bytes,
            "output_pcm_sha256": out_pcm_sha,
            "output_pcm_bytes": out_pcm_bytes,
            "exact_pcm_match": pcm_exact,
        }
        if _is_lossless_codec(src_codec) and not pcm_exact:
            tmp_out.unlink(missing_ok=True)
            raise MVTimelineError(
                "MV_LOSSLESS_PCM_MISMATCH",
                "无损母带交付校验失败：成片解码 PCM 与原始母带不一致。",
                pcm_evidence,
            )

    measured_video_dur = float(Fraction(measured_frames * fps_den, fps_num))
    try:
        measured_audio_dur = float(
            a_st.get("duration") or probe.get("format", {}).get("duration") or master_probe.duration_s
        )
    except (TypeError, ValueError):
        measured_audio_dur = master_probe.duration_s
    delta_s = round(measured_video_dur - master_probe.duration_s, 6)

    tmp_out.replace(out_path)
    out_sha = _sha256_file(out_path)
    return MVAssemblyReceipt(
        delivery_profile=profile,
        video_only_path=video_only_path,
        video_only_sha256=video_only_sha256,
        output_path=out_path,
        output_sha256=out_sha,
        output_bytes=out_path.stat().st_size,
        container=container,
        video_codec=str(v_st.get("codec_name") or "h264"),
        audio_codec=str(a_st.get("codec_name") or src_codec),
        audio_sample_rate=out_sr,
        audio_channels=out_ch,
        audio_stream_copied=audio_stream_copied,
        is_lossy_delivery=is_lossy_delivery,
        master_sha256_before=master_sha_before,
        master_sha256_after=master_sha_after,
        pcm_verified=pcm_verified,
        expected_video_frames=expected_video_frames,
        measured_video_frames=measured_frames,
        measured_video_duration_s=measured_video_dur,
        measured_audio_duration_s=measured_audio_dur,
        duration_delta_s=delta_s,
        evidence={
            "profile": profile,
            "container": container,
            "audio_stream_copied": audio_stream_copied,
            "is_lossy_delivery": is_lossy_delivery,
            "source_codec": src_codec,
            "output_audio_codec": a_st.get("codec_name"),
            "master_sha256_authoritative": expected_master_sha256,
            "source_start_time_s": master_probe.start_time_s,
            "output_audio_start_time_s": a_st.get("start_time"),
            "master_duration_s": master_probe.duration_s,
            "video_duration_s": measured_video_dur,
            "duration_delta_s": delta_s,
            "frame_period_s": float(Fraction(fps_den, fps_num)),
            "pcm": pcm_evidence,
        },
    )
