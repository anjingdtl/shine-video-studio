"""P1-01 close-out: an ``internal_cut`` never moves the frozen audio<->frame mapping.

The music timeline is the only time fact.  The driving WAV is sliced so the segment's
first master sample lands on the frozen ``trim_start_frame``; the final cut muxes that
master untouched.  These tests pin, against real decoded FFmpeg output, that the kept
window always starts at the frozen frame no matter where the model's visual hard cut
landed (early / on plan / late / not detectable), and that the cut measurement is only
reported.
"""

from __future__ import annotations

import hashlib
import math
import subprocess
import wave
from pathlib import Path

import pytest

from shine.foundation.h3 import H3ReferenceInput
from shine.mv.driver import MVNativeDriver, MVSegmentRenderSpec, _resolve_internal_cut_trim
from shine.mv.timeline import plan_mv_render_window, slice_driving_audio
from tests.mv_closeout_support import open_test_master

pytestmark = pytest.mark.unit

FPS = 24
PLANNED_START = 12  # 0.5s pre-roll at 24 fps
TARGET_FRAMES = 72
_COLOR_A = (16, 32, 64)  # inherited opening frame (dark blue)
_COLOR_B = (240, 208, 32)  # new camera angle (yellow)
_PROBE_SIZE = (32, 18)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _hex(color: tuple[int, int, int]) -> str:
    return f"0x{color[0]:02X}{color[1]:02X}{color[2]:02X}"


def _flat_clip(path: Path, *, frames: int, color: tuple[int, int, int]) -> Path:
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c={_hex(color)}:s=160x96:r={FPS}:d={frames / FPS:.6f}",
        "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
    )
    return path


def _hard_cut_clip(path: Path, *, cut_at: int, frames: int = 90) -> Path:
    """``cut_at`` frames of the inherited opening, then the new angle until ``frames``."""
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c={_hex(_COLOR_A)}:s=160x96:r={FPS}:d={cut_at / FPS:.6f}",
        "-f", "lavfi", "-i", f"color=c={_hex(_COLOR_B)}:s=160x96:r={FPS}:d={(frames - cut_at) / FPS:.6f}",
        "-filter_complex",
        f"[0:v]trim=0:end_frame={cut_at},setpts=PTS-STARTPTS[a];"
        f"[1:v]trim=0:end_frame={frames - cut_at},setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-r", str(FPS), "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-an", str(path),
    )
    return path


def _dissolve_clip(path: Path, *, frames: int = 90, fade_from: int = 8, fade_to: int = 32) -> Path:
    """A gradual dissolve instead of a hard cut (no single detectable cut frame)."""
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c={_hex(_COLOR_A)}:s=160x96:r={FPS}:d={frames / FPS:.6f}",
        "-f", "lavfi", "-i", f"color=c={_hex(_COLOR_B)}:s=160x96:r={FPS}:d={frames / FPS:.6f}",
        "-filter_complex",
        "[0:v][1:v]blend=all_expr="
        f"'if(lt(N,{fade_from}),A,if(lt(N,{fade_to}),A*({fade_to}-N)/{fade_to - fade_from}"
        f"+B*(N-{fade_from})/{fade_to - fade_from},B))'[v]",
        "-map", "[v]", "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
    )
    return path


def _decoded_frames(path: Path) -> list[tuple[float, float, float]]:
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
            "-vf", f"scale={_PROBE_SIZE[0]}:{_PROBE_SIZE[1]}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        check=True,
        capture_output=True,
    ).stdout
    size = _PROBE_SIZE[0] * _PROBE_SIZE[1] * 3
    pixels = _PROBE_SIZE[0] * _PROBE_SIZE[1]
    means = []
    for index in range(len(raw) // size):
        frame = raw[index * size : (index + 1) * size]
        means.append(tuple(round(sum(frame[channel::3]) / pixels, 1) for channel in range(3)))
    return means


def _nearest(rgb: tuple[float, float, float]) -> str:
    da = math.dist(rgb, _COLOR_A)
    db = math.dist(rgb, _COLOR_B)
    assert min(da, db) < 40, f"frame is neither the opening nor the new angle: {rgb}"
    return "A" if da < db else "B"


def _png(path: Path) -> Path:
    _ffmpeg(
        "-f", "lavfi", "-i", "color=c=orange:s=64x64:d=0.04", "-frames:v", "1", str(path),
    )
    return path


class _FakeComfy:
    """Minimal ComfyUI stand-in: one accepted prompt, one finished history record."""

    def __init__(self, raw_video: bytes, *, reject_first_ack: bool = False):
        self._raw = raw_video
        self.base_url = "http://127.0.0.1:9"
        self.uploads: list[str] = []
        self.queue_calls = 0
        self.graphs: list[dict] = []

    def object_info(self):
        return None

    def upload_file(self, filename, raw, **kwargs):
        self.uploads.append(filename)
        return {"name": filename, "subfolder": kwargs.get("subfolder") or ""}

    def queue_prompt(self, prompt, *, extra_data=None):
        self.queue_calls += 1
        self.graphs.append(prompt)
        return {"prompt_id": f"fake-prompt-{self.queue_calls}"}

    def history(self, prompt_id=None):
        record = {
            "status": {"status_str": "success"},
            "outputs": {"57": {"videos": [{"filename": "raw.mp4", "subfolder": "shine", "type": "output"}]}},
        }
        return {prompt_id: record} if prompt_id else {"fake-prompt-1": record}

    def queue(self):
        return {"queue_running": [], "queue_pending": []}

    def view(self, filename, *, subfolder="", file_type="output"):
        return self._raw


@pytest.mark.parametrize(
    ("cut_at", "expected_status", "expected_residual"),
    [
        (7, "trimmed_at_detected_cut", 0),  # early
        (PLANNED_START, "trimmed_at_detected_cut", 0),  # exactly on plan
        (20, "trimmed_at_detected_cut", 8),  # late: 8 inherited frames stay in the kept window
    ],
)
def test_p101_hard_cut_early_on_plan_or_late_never_moves_the_frozen_trim(
    tmp_path: Path, cut_at: int, expected_status: str, expected_residual: int
):
    prev = _flat_clip(tmp_path / "prev.mp4", frames=48, color=_COLOR_A)
    raw = _hard_cut_clip(tmp_path / "raw.mp4", cut_at=cut_at)

    trim_start, payload = _resolve_internal_cut_trim(
        prev_video_path=prev,
        raw_video_path=raw,
        planned_start_frame=PLANNED_START,
        planned_pre_roll_s=0.5,
        render_duration_s=90 / FPS,
        fps_float=float(FPS),
    )

    assert payload["detected_cut_frame"] == cut_at
    assert payload["preroll_status"] == expected_status
    # The one invariant of P1-01: the kept window always starts where the first master sample sits.
    assert trim_start == PLANNED_START
    assert payload["planned_trim_start_frame"] == PLANNED_START
    assert payload["effective_trim_start_frame"] == PLANNED_START
    assert payload["audio_video_mapping_locked"] is True
    assert payload["preroll_residual_frames"] == expected_residual
    # A late cut is reported for review, never silently "fixed" by shifting the video.
    assert (payload["review_note"] is not None) is (expected_residual > 0)


@pytest.mark.parametrize("builder", [_flat_clip, _dissolve_clip], ids=["no_cut", "dissolve"])
def test_p101_undetectable_cut_keeps_frozen_trim_and_flags_review(tmp_path: Path, builder):
    prev = _flat_clip(tmp_path / "prev.mp4", frames=48, color=_COLOR_A)
    raw = builder(tmp_path / "raw.mp4", frames=90, color=_COLOR_A) if builder is _flat_clip else builder(
        tmp_path / "raw.mp4", frames=90
    )

    trim_start, payload = _resolve_internal_cut_trim(
        prev_video_path=prev,
        raw_video_path=raw,
        planned_start_frame=PLANNED_START,
        planned_pre_roll_s=0.5,
        render_duration_s=90 / FPS,
        fps_float=float(FPS),
    )

    assert payload["preroll_status"].endswith("_kept_raw")
    assert payload["detected_cut_frame"] is None
    assert trim_start == PLANNED_START
    assert payload["effective_trim_start_frame"] == PLANNED_START
    assert payload["preroll_residual_frames"] is None
    assert payload["review_note"] is not None


def test_p101_driver_keeps_frozen_window_for_a_late_cut_with_real_decoded_frames(tmp_path: Path):
    """End to end through the driver: a late visual cut must not slide the kept video."""
    prev = _flat_clip(tmp_path / "prev.mp4", frames=48, color=_COLOR_A)
    raw_clip = _hard_cut_clip(tmp_path / "raw_source.mp4", cut_at=20)
    ref = _png(tmp_path / "singer.png")

    plan = plan_mv_render_window(TARGET_FRAMES, fps_num=FPS, fps_den=1, max_segment_s=10.0, pre_roll_s=0.5)
    assert plan.trim_start_frame == PLANNED_START
    assert plan.render_frames == 90
    prompt = "<Picture 1> sings the chorus in an emotional close-up."
    client = _FakeComfy(raw_clip.read_bytes())
    receipt = MVNativeDriver().execute(
        client,
        MVSegmentRenderSpec(
            prompt_text=prompt,
            prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            window_plan=plan,
            width=160,
            height=96,
            seed=7,
            references=[
                H3ReferenceInput(
                    family="image",
                    path=ref,
                    filename=ref.name,
                    content_type="image/png",
                    sha256=hashlib.sha256(ref.read_bytes()).hexdigest(),
                    role_label="Lead Singer",
                )
            ],
            audio_lock_mode="none",
            continuity_mode="internal_cut",
            prev_video_path=prev,
            planned_pre_roll_s=0.5,
            idempotency_key="p101-late-cut",
        ),
        raw_output_path=tmp_path / "raw_h3.mp4",
        trimmed_output_path=tmp_path / "trimmed.mp4",
    )

    assert receipt.status == "completed", receipt.error
    assert client.queue_calls == 1  # one submission, never a blind second one
    assert receipt.measured_frames == TARGET_FRAMES
    assert receipt.seam_analysis["detected_cut_frame"] == 20
    assert receipt.seam_analysis["preroll_residual_frames"] == 8

    frames = _decoded_frames(receipt.trimmed_video_path)
    assert len(frames) == TARGET_FRAMES
    # Kept frame 0 is raw frame 12 (still the inherited angle), and the new angle appears
    # at kept index 8 == raw frame 20.  The pre-fix behaviour started the clip at raw frame 20.
    assert _nearest(frames[0]) == "A"
    assert _nearest(frames[7]) == "A"
    assert _nearest(frames[8]) == "B"
    assert _nearest(frames[-1]) == "B"


def test_p101_driving_audio_puts_the_first_master_sample_on_the_frozen_frame(tmp_path: Path):
    """The other half of the mapping: master ``start_sample`` sits at frame ``trim_start_frame``."""
    sample_rate = 44100
    start_sample = 5 * sample_rate
    master = tmp_path / "song.wav"
    with wave.open(str(master), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        # Silence, then a tone burst that starts exactly on the segment's first master sample.
        silence = b"\x00\x00\x00\x00" * start_sample
        tone = bytearray()
        for index in range(3 * sample_rate):
            value = int(16000 * math.sin(2.0 * math.pi * 440.0 * index / sample_rate))
            tone += value.to_bytes(2, "little", signed=True) * 2
        handle.writeframes(silence + bytes(tone))

    plan = plan_mv_render_window(TARGET_FRAMES, fps_num=FPS, fps_den=1, max_segment_s=10.0, pre_roll_s=0.5)
    sliced = slice_driving_audio(
        open_test_master(tmp_path, master),
        tmp_path / "driving.wav",
        start_sample=start_sample,
        end_sample=start_sample + 6 * sample_rate,
        source_sample_rate=sample_rate,
        window_plan=plan,
    )

    with wave.open(str(sliced.path), "rb") as handle:
        assert handle.getframerate() == 32000
        payload = handle.readframes(handle.getnframes())
    left = [
        int.from_bytes(payload[index * 4 : index * 4 + 2], "little", signed=True)
        for index in range(0, len(payload) // 4, 8)
    ]
    onset = next(i * 8 for i, value in enumerate(left) if abs(value) > 2000)
    expected = round(PLANNED_START / FPS * 32000)  # 0.5s of pre-roll at the VAE rate
    # 5 ms is far below one frame (41.7 ms): the anchor is sample-accurate, not frame-approximate.
    assert abs(onset - expected) <= 160, (onset, expected)
    # Nothing but pre-roll silence precedes the segment's first master sample.
    assert all(abs(value) <= 2000 for value in left[: (expected - 160) // 8])
