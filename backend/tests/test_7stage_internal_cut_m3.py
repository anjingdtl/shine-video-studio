"""M3 unit & media tests: real hard-cut pre-roll detection, safety guards, trim fidelity, subtitle sync."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from shine.media.assembly import DeliveryAssembler, DeliveryClip
from shine.media.probe import probe_file
from shine.media.seam import analyze_continuity_seam, apply_seam_analysis_to_edl


def _make_video(
    path: Path,
    frames_rgb: list[tuple[int, int, int]],
    *,
    fps: int = 24,
    with_audio: bool = False,
) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg required for M3 seam tests"
    w, h = 96, 54
    raw = bytearray()
    for r, g, b in frames_rgb:
        raw.extend(bytes((r, g, b)) * (w * h))
    dur_s = len(frames_rgb) / float(fps)
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "-",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur_s:.3f}:sample_rate=48000"]
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "10", str(path)]
    subprocess.run(cmd, input=bytes(raw), capture_output=True, check=True)


pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe unavailable",
)


def test_preroll_hard_cut_detected_at_exact_and_shifted_frames(tmp_path: Path):
    prev_mp4 = tmp_path / "prev.mp4"
    exact_mp4 = tmp_path / "exact_050.mp4"
    shifted_mp4 = tmp_path / "shifted_075.mp4"

    # Prev ends at dark slate-blue (30, 50, 90)
    _make_video(prev_mp4, [(30, 50, 90)] * 48)
    # Exact 0.5s cut (frame 12 @ 24fps) -> bright warm amber (220, 170, 90)
    exact_frames = [(30, 50, 90)] * 12 + [(220, 170, 90)] * 84  # 4.0s total
    _make_video(exact_mp4, exact_frames, with_audio=True)
    # Shifted 0.75s cut (frame 18 @ 24fps) -> bright warm amber (220, 170, 90)
    shifted_frames = [(30, 50, 90)] * 18 + [(220, 170, 90)] * 78  # 4.0s total
    _make_video(shifted_mp4, shifted_frames, with_audio=True)

    # 1. Exact 0.50s cut
    s_exact = analyze_continuity_seam(
        prev_mp4, exact_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
        curr_fps=24.0,
    )
    assert s_exact.status == "measured"
    assert s_exact.preroll_status == "trimmed_at_detected_cut"
    assert s_exact.trim_reason == "trim_internal_cut_preroll"
    assert s_exact.detected_cut_frame == 12
    assert s_exact.recommended_in_s == 0.5
    assert s_exact.cut_deviation_s == 0.0

    # 2. Shifted 0.75s cut -> trims at MEASURED 0.75s, NOT blind 0.50s!
    s_shifted = analyze_continuity_seam(
        prev_mp4, shifted_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
        curr_fps=24.0,
    )
    assert s_shifted.preroll_status == "trimmed_at_detected_cut"
    assert s_shifted.detected_cut_frame == 18
    assert s_shifted.recommended_in_s == 0.75
    assert s_shifted.cut_deviation_s == 0.25

    # 3. Frame-accurate FFmpeg trim preserves immutable raw file & produces exact effective duration!
    raw_sha_before = hashlib.sha256(shifted_mp4.read_bytes()).hexdigest()
    assembler = DeliveryAssembler(asset_root=tmp_path)
    out_clip = tmp_path / "trimmed.mp4"
    assembler._normalise_clip(
        shifted_mp4,
        out_clip,
        DeliveryClip(job_id="j1", attempt_id="a1", artifact_id="art1", in_s=0.75, out_s=4.0),
        width=96,
        height=54,
        fps=24.0,
        crf=18,
        has_audio=True,
    )
    assert hashlib.sha256(shifted_mp4.read_bytes()).hexdigest() == raw_sha_before
    info = probe_file(out_clip)
    assert info.duration_s is not None
    assert abs(info.duration_s - 3.25) <= 0.10
    assert info.has_audio is True


def test_preroll_rejects_dissolve_flash_no_cut_dialogue_clip_and_user_lock_without_blind_cut(tmp_path: Path):
    prev_mp4 = tmp_path / "prev.mp4"
    dissolve_mp4 = tmp_path / "dissolve.mp4"
    flash_mp4 = tmp_path / "flash.mp4"
    nocut_mp4 = tmp_path / "nocut.mp4"
    multicut_mp4 = tmp_path / "multicut.mp4"

    _make_video(prev_mp4, [(30, 50, 90)] * 48)

    # 1. Gradual dissolve over 18 frames (never blind-cut!)
    dissolve_frames = [(30, 50, 90)] * 6
    for i in range(1, 19):
        t = i / 18.0
        dissolve_frames.append((
            round(30 + (220 - 30) * t),
            round(50 + (170 - 50) * t),
            round(90 + (90 - 90) * t),
        ))
    dissolve_frames += [(220, 170, 90)] * 72
    _make_video(dissolve_mp4, dissolve_frames)
    s_dissolve = analyze_continuity_seam(
        prev_mp4, dissolve_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
    )
    assert s_dissolve.recommended_in_s == 0.0
    assert s_dissolve.preroll_status == "dissolve_detected_kept_raw"

    # 2. Single-frame bright flash at frame 12 returning to old scene (NOT a hard cut!)
    flash_frames = [(30, 50, 90)] * 12 + [(250, 250, 250)] + [(30, 50, 90)] * 83
    _make_video(flash_mp4, flash_frames)
    s_flash = analyze_continuity_seam(
        prev_mp4, flash_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
    )
    assert s_flash.recommended_in_s == 0.0
    assert s_flash.preroll_status == "cut_not_detected_kept_raw"

    # 3. No cut at all (never blind-cut fixed 0.5s!)
    _make_video(nocut_mp4, [(30, 50, 90)] * 96)
    s_nocut = analyze_continuity_seam(
        prev_mp4, nocut_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
    )
    assert s_nocut.recommended_in_s == 0.0
    assert s_nocut.preroll_status == "cut_not_detected_kept_raw"

    # 4. Multi-cut clip (pre-roll cut at 0.50s + story internal cut at 2.25s): trims ONLY 0.50s!
    multi_frames = [(30, 50, 90)] * 12 + [(220, 170, 90)] * 42 + [(40, 180, 60)] * 42
    _make_video(multicut_mp4, multi_frames)
    s_multi = analyze_continuity_seam(
        prev_mp4, multicut_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
        first_story_cut_s=2.25,
    )
    assert s_multi.preroll_status == "trimmed_at_detected_cut"
    assert s_multi.recommended_in_s == 0.5

    # 5. Dialogue protection: cut at 0.50s but speech starts at 0.45s -> never clip speech!
    s_dlg = analyze_continuity_seam(
        prev_mp4, multicut_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
        first_dialogue_start_s=0.45,
    )
    assert s_dlg.recommended_in_s == 0.0
    assert s_dlg.preroll_status == "skipped_dialogue_protection"

    # 6. User-locked cut in EpisodePostContract is never overwritten!
    s_locked = analyze_continuity_seam(
        prev_mp4, multicut_mp4,
        continuity_mode="last_frame",
        boundary_kind="internal_cut",
        planned_pre_roll_s=0.5,
        curr_duration_s=4.0,
        user_locked_cut=True,
    )
    assert s_locked.recommended_in_s == 0.0
    assert s_locked.preroll_status == "user_locked_cut"

    # 7. Continuous shot (boundary_kind="continuous") is NOT trimmed by pre-roll logic!
    s_cont = analyze_continuity_seam(
        prev_mp4, multicut_mp4,
        continuity_mode="last_frame",
        boundary_kind="continuous",
        planned_pre_roll_s=0.0,
        curr_duration_s=4.0,
    )
    assert s_cont.preroll_status is None
    assert s_cont.recommended_in_s < 0.25  # only Rule A 1..4 frame anchor dedupe, never 0.5s cut!


def test_apply_seam_analysis_to_edl_internal_cut_telemetry_and_no_double_trim(tmp_path: Path):
    prev_mp4 = tmp_path / "prev.mp4"
    curr_mp4 = tmp_path / "curr.mp4"
    _make_video(prev_mp4, [(30, 50, 90)] * 48)
    _make_video(curr_mp4, [(30, 50, 90)] * 14 + [(220, 170, 90)] * 82)  # hard cut at frame 14 (0.583s)

    jobs = {
        "j1": SimpleNamespace(id="j1", shot_id="s1", request={"shot_spec": {"continuity": {"mode": "cut"}}}),
        "j2": SimpleNamespace(
            id="j2",
            shot_id="s2",
            request={
                "shot_spec": {
                    "continuity": {
                        "mode": "last_frame",
                        "boundary_kind": "internal_cut",
                        "pre_roll_s": 0.5,
                    },
                    "dialogue": [{"speaker_id": "林晚", "text": "你好", "start_s": 1.0, "end_s": 2.0}],
                }
            },
        ),
    }

    def _run_edl():
        clips = [
            {"job_id": "j1", "artifact_id": "a1", "shot_id": "s1", "in_s": 0.0, "out_s": 2.0, "reason": "s1"},
            {"job_id": "j2", "artifact_id": "a2", "shot_id": "s2", "in_s": 0.0, "out_s": 4.0, "reason": "s2"},
        ]
        report = apply_seam_analysis_to_edl(
            clips,
            jobs_by_id=jobs,
            paths_by_artifact_id={"a1": prev_mp4, "a2": curr_mp4},
        )
        return clips, report

    clips_1, rep_1 = _run_edl()
    clips_2, rep_2 = _run_edl()
    assert clips_1[1]["in_s"] == round(14 / 24.0, 3)
    assert clips_2[1]["in_s"] == clips_1[1]["in_s"]  # deterministic, never double-trims!
    assert rep_1[0]["preroll_status"] == "trimmed_at_detected_cut"
    assert rep_1[0]["detected_cut_frame"] == 14
    assert rep_1[0]["planned_pre_roll_s"] == 0.5
    assert "实测硬切点" in clips_1[1]["reason"]


def test_delivery_normalise_clip_keeps_audio_and_video_synced_when_in_s_positive(tmp_path: Path):
    """Trimming a pre-roll (in_s > 0) must not double-shorten audio via post-input -ss + atrim."""
    import json

    from shine.media.assembly import DeliveryAssembler, DeliveryClip

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe required")

    src = tmp_path / "src_with_audio.mp4"
    subprocess.run(
        [
            ffmpeg, "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=0x224466:s=160x96:r=24:d=4.0",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    out = tmp_path / "trimmed.mp4"
    assembler = DeliveryAssembler(asset_root=tmp_path, ffmpeg_path=ffmpeg, ffprobe_path=ffprobe)
    clip = DeliveryClip(job_id="j1", attempt_id="att1", artifact_id="a1", in_s=0.5, out_s=4.0)
    assembler._normalise_clip(src, out, clip, width=160, height=96, fps=24.0, crf=23, has_audio=True)

    probe = json.loads(
        subprocess.check_output([ffprobe, "-v", "error", "-show_streams", "-of", "json", str(out)], text=True)
    )
    v_dur = float(next(s["duration"] for s in probe["streams"] if s["codec_type"] == "video"))
    a_dur = float(next(s["duration"] for s in probe["streams"] if s["codec_type"] == "audio"))
    assert abs(v_dur - 3.5) <= 0.08
    assert abs(a_dur - v_dur) <= 0.08
