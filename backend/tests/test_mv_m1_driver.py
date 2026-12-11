"""M1 specialized tests for Shine MV Studio V1.0.

Covers UT-01 (rational fps / exact sample timeline / long audio / tail residual),
UT-02 (H3 17k+5 frame grid / pad+trim / ultra-short tail / max cap refusal), and
UT-03 (MV Ref2VA Audio Lock graph compilation / slot mapping / MV prompt compiler
isolation from drama silence contracts / legacy drama replay byte invariance).
"""

from __future__ import annotations

import hashlib
import math
import wave
from fractions import Fraction
from pathlib import Path

import pytest

from shine.comfy.graph_compiler import (
    H3_CONTEXT_WINDOWS_NODE,
    MV_WORKFLOW_DEFINITION,
    ContextWindowSpec,
    GraphCompileError,
    compile_mv_ref2va_workflow,
)
from shine.comfy.workflow import validate_against_object_info
from shine.h3.compiler import H3PromptCompiler, PromptCompilationError
from shine.mv import MV_COMPILER_VERSION
from shine.mv.driver import prepare_mv_submission
from shine.mv.timeline import (
    H3_AUDIO_VAE_SAMPLE_RATE,
    MV_POLL_TIMEOUT_BASE_S,
    MV_POLL_TIMEOUT_MIN_S,
    MV_POLL_TIMEOUT_PER_FRAME_S,
    MVTimelineError,
    default_segment_boundaries,
    map_boundaries_to_segments,
    open_verified_master,
    plan_mv_render_window,
    probe_music_master,
    slice_driving_audio,
)

pytestmark = pytest.mark.unit


def _write_test_wav(path: Path, *, sample_rate: int = 48000, duration_s: float = 10.0, freq: float = 440.0) -> Path:
    n_samples = int(round(sample_rate * duration_s))
    frames = bytearray()
    for i in range(n_samples):
        val = int(12000 * math.sin(2.0 * math.pi * freq * i / sample_rate))
        s = val.to_bytes(2, "little", signed=True)
        frames.extend(s)
        frames.extend(s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


# ---------------------------------------------------------------------------
# UT-01: Exact sample-coordinate timeline & rational FPS (no cumulative drift)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sample_rate", "fps_num", "fps_den", "duration_s"),
    [
        (48000, 24, 1, 24.0),
        (44100, 24, 1, 187.31),
        (48000, 25, 1, 215.73),
        (48000, 24000, 1001, 243.19),
        (44100, 24000, 1001, 61.007),
    ],
)
def test_ut01_exact_timeline_no_gaps_overlaps_or_drift(sample_rate: int, fps_num: int, fps_den: int, duration_s: float):
    decoded_samples = int(round(sample_rate * duration_s))
    boundaries = default_segment_boundaries(
        decoded_samples, sample_rate, max_segment_s=9.0, fps_num=fps_num, fps_den=fps_den
    )
    spans, total_frames, residual = map_boundaries_to_segments(
        boundaries,
        decoded_samples=decoded_samples,
        sample_rate=sample_rate,
        fps_num=fps_num,
        fps_den=fps_den,
    )
    assert spans[0].start_sample == 0
    assert spans[-1].end_sample == decoded_samples
    assert spans[0].start_frame == 0
    assert spans[-1].end_frame == total_frames
    assert sum(s.target_frames for s in spans) == total_frames
    for prev, cur in zip(spans, spans[1:], strict=False):
        assert prev.end_sample == cur.start_sample
        assert prev.end_frame == cur.start_frame
        assert cur.target_frames > 0
    frame_period = float(Fraction(fps_den, fps_num))
    assert 0.0 <= residual < frame_period + 1e-12


def test_ut01_plan_example_48k_24fps_exact_boundaries():
    # Plan §7.2 example: 48kHz, 24fps, boundaries 0, 7.2, 15.1, 24s -> frames 0, 173, 362, 576
    sr = 48000
    boundaries = [0, int(7.2 * sr), int(15.1 * sr), 24 * sr]
    spans, total_frames, residual = map_boundaries_to_segments(
        boundaries, decoded_samples=24 * sr, sample_rate=sr, fps_num=24, fps_den=1
    )
    assert total_frames == 576
    assert residual == 0.0
    assert [(s.start_frame, s.end_frame, s.target_frames) for s in spans] == [
        (0, 173, 173),
        (173, 362, 189),
        (362, 576, 214),
    ]


def test_ut01_zero_frame_segment_rejected():
    with pytest.raises(MVTimelineError) as exc:
        map_boundaries_to_segments(
            [0, 100, 48000],  # 100 samples at 48kHz rounds to frame 0 -> [0, 0)
            decoded_samples=48000,
            sample_rate=48000,
            fps_num=24,
            fps_den=1,
        )
    assert exc.value.code == "MV_ZERO_FRAME_SEGMENT"


# ---------------------------------------------------------------------------
# UT-02: H3 17k+5 frame grid, pad+trim, ultra-short tail, max cap refusal
# ---------------------------------------------------------------------------


def test_ut02_h3_grid_alignment_and_short_tail():
    # Ultra-short tail: 12 frames (~0.5s) -> snaps to 22 frames (17*1+5), pads 10 frames of driving audio only
    plan = plan_mv_render_window(12, fps_num=24, fps_den=1, max_segment_s=10.0)
    assert plan.target_frames == 12
    assert plan.render_frames == 22
    assert plan.render_frames % 17 == 5
    assert plan.pad_audio_frames == 10
    assert plan.trim_start_frame == 0
    assert plan.trim_frame_count == 12

    # Exact grid match: 175 frames -> 17*10+5 = 175, zero padding
    exact = plan_mv_render_window(175, fps_num=24, fps_den=1, max_segment_s=10.0)
    assert exact.render_frames == 175
    assert exact.pad_audio_frames == 0

    # A single pass is bounded by H3_HARD_MAX_FRAMES.  A 24s segment is still legal: it is one
    # take sampled through context windows, so it keeps the same grid, pad and trim rules.
    long_plan = plan_mv_render_window(576, fps_num=24, fps_den=1, max_segment_s=24.0)
    assert long_plan.render_frames == 583  # 17*34 + 5
    assert long_plan.pad_audio_frames == 7
    assert long_plan.trim_start_frame == 0
    assert long_plan.context_window is True
    assert long_plan.poll_timeout_s > MV_POLL_TIMEOUT_MIN_S
    assert plan.context_window is False

    # The segment cap itself is refused beyond the policy range: the whole take is decoded
    # in host RAM, and takes longer than the verified 24s are not offered.
    with pytest.raises(MVTimelineError) as exc_cap:
        plan_mv_render_window(240, fps_num=24, fps_den=1, max_segment_s=25.0)
    assert exc_cap.value.code == "MV_MAX_SEGMENT_INVALID"

    with pytest.raises(MVTimelineError) as exc_min:
        plan_mv_render_window(72, fps_num=24, fps_den=1, max_segment_s=3.0)
    assert exc_min.value.code == "MV_MAX_SEGMENT_INVALID"

    with pytest.raises(MVTimelineError) as exc:
        plan_mv_render_window(250, fps_num=24, fps_den=1, max_segment_s=10.0)
    assert exc.value.code == "MV_SEGMENT_EXCEEDS_MAX_DURATION"

    # internal_cut adds 0.5s (12 frames at 24fps) pre-roll while keeping exact target trim count
    ic_plan = plan_mv_render_window(180, fps_num=24, fps_den=1, max_segment_s=8.0, pre_roll_s=0.5)
    assert ic_plan.target_frames == 180
    assert ic_plan.trim_start_frame == 12
    assert ic_plan.trim_frame_count == 180
    assert ic_plan.render_frames == 192  # 180 + 12 = 192 (17*11 + 5)
    assert ic_plan.pad_audio_frames == 0

    # Even at max 10.0s (240f) + 0.5s pre-roll (12f) -> 252f -> snaps to 260f <= personal GPU cap
    ic_max = plan_mv_render_window(240, fps_num=24, fps_den=1, max_segment_s=10.0, pre_roll_s=0.5)
    assert ic_max.render_frames == 260
    assert ic_max.trim_start_frame == 12
    assert ic_max.trim_frame_count == 240
    assert ic_plan.context_window is False and ic_max.context_window is False
    # The poll budget follows the clip length: never below the floor, never shorter than the take.
    assert ic_max.poll_timeout_s == MV_POLL_TIMEOUT_BASE_S + MV_POLL_TIMEOUT_PER_FRAME_S * 260
    assert long_plan.poll_timeout_s > ic_max.poll_timeout_s


def test_ut02_probe_and_driving_audio_slice_master_unchanged(tmp_path: Path):
    master = _write_test_wav(tmp_path / "song.wav", sample_rate=44100, duration_s=6.5)
    before_sha = hashlib.sha256(master.read_bytes()).hexdigest()

    probed = probe_music_master(master)
    assert probed.sha256 == before_sha
    assert probed.sample_rate == 44100
    assert probed.channels == 2
    assert probed.bit_depth == 16
    assert probed.decoded_samples == int(round(44100 * 6.5))

    plan = plan_mv_render_window(100, fps_num=24, fps_den=1, max_segment_s=10.0)
    assert plan.render_frames == 107  # 17*6 + 5
    out_wav = tmp_path / "drive.wav"
    sliced = slice_driving_audio(
        open_verified_master(
            master,
            expected_sha256=probed.sha256,
            expected_byte_size=probed.byte_size,
            staging_path=tmp_path / "staged" / master.name,
        ),
        out_wav,
        start_sample=0,
        end_sample=int(round(100 / 24 * 44100)),
        source_sample_rate=44100,
        window_plan=plan,
    )
    assert sliced.path.is_file()
    assert sliced.output_sample_rate == H3_AUDIO_VAE_SAMPLE_RATE
    assert sliced.output_channels == 2
    assert sliced.render_frames == 107
    assert sliced.pad_audio_frames == 7
    assert sliced.duration_s >= plan.render_duration_s - 0.001
    # Master bytes untouched
    assert hashlib.sha256(master.read_bytes()).hexdigest() == before_sha


# ---------------------------------------------------------------------------
# UT-03: MV Audio Lock graph compilation & MV H3PromptCompiler isolation
# ---------------------------------------------------------------------------


def test_ut03_mv_graph_latent_mask_audio_lock_and_video_only():
    compiled = compile_mv_ref2va_workflow(
        image_count=2,
        video_count=1,
        audio_lock_mode="latent_mask",
        first_frame_guide_slot=2,
        accelerator_id="pdd8",
    )
    assert compiled.model_identity["definition"] == MV_WORKFLOW_DEFINITION
    assert compiled.model_identity["audio_lock_mode"] == "latent_mask"
    assert compiled.model_identity["video_only_output"] is True
    assert "driving_audio" in compiled.parameter_map
    assert "reference_image_1" in compiled.parameter_map
    assert "reference_image_2" in compiled.parameter_map
    assert "reference_video_1" in compiled.parameter_map
    assert "frame_count" in compiled.parameter_map

    g = compiled.graph
    assert g["29"]["class_type"] == "VHS_LoadAudioUpload"
    assert g["33"]["class_type"] == "VAEEncodeAudio"
    assert g["34"]["class_type"] == "SolidMask"
    assert g["34"]["inputs"]["value"] == 0.0
    assert g["35"]["class_type"] == "SetLatentNoiseMask"
    assert g["36"]["class_type"] == "LTXVConcatAVLatent"
    assert g["53"]["inputs"]["latent_image"] == ["36", 0]
    # First-frame continuity guide preserved alongside audio lock
    assert g["32"]["class_type"] == "MiniMaxH3AddGuide"
    assert g["32"]["inputs"]["image"] == ["41", 0]
    # Video-only output: no VAEDecodeAudio and no audio input on CreateVideo
    assert "55" not in g
    assert "audio" not in g["56"]["inputs"]

    prepared = prepare_mv_submission(
        compiled,
        prompt="test mv prompt",
        render_frames=175,
        fps=24.0,
        width=1344,
        height=768,
        seed=42,
        uploaded_refs={
            "reference_image_1": "shine/singer.png",
            "reference_image_2": "shine/tail.png",
            "reference_video_1": "shine/ctx.mp4",
            "driving_audio": "shine/seg1.wav",
            "tail_latent_prefix": "shine/mv-tail/job-1",
        },
    )
    assert prepared.prompt["31"]["inputs"]["length"] == 175
    assert prepared.prompt["29"]["inputs"]["audio"] == "shine/seg1.wav"
    assert prepared.prompt["40"]["inputs"]["image"] == "shine/singer.png"
    assert prepared.prompt["41"]["inputs"]["image"] == "shine/tail.png"
    assert prepared.prompt["26"]["inputs"]["video"] == "shine/ctx.mp4"
    # Every take saves its final latent rows under its own folder.
    assert prepared.prompt["68"]["inputs"]["filename_prefix"] == "shine/mv-tail/job-1"


def test_ut03_mv_graph_add_guide_and_none_modes_and_t2va_refusal():
    guide_wf = compile_mv_ref2va_workflow(image_count=1, audio_lock_mode="add_guide")
    assert guide_wf.graph["33"]["class_type"] == "MiniMaxH3AddGuide"
    assert guide_wf.graph["33"]["inputs"]["audio"] == ["29", 0]
    assert guide_wf.graph["50"]["inputs"]["conditioning"] == ["33", 0]

    plate_wf = compile_mv_ref2va_workflow(image_count=1, audio_lock_mode="none")
    assert "29" not in plate_wf.graph
    assert "driving_audio" not in plate_wf.parameter_map

    # Pure text T2VA forbidden
    with pytest.raises(GraphCompileError) as exc:
        compile_mv_ref2va_workflow(image_count=0, video_count=0, audio_lock_mode="latent_mask")
    assert exc.value.code == "REF2VA_IMAGE_REFERENCE_REQUIRED"


def test_ut03_mv_context_window_wraps_the_accelerated_model_and_leaves_plain_passes_untouched():
    plain = compile_mv_ref2va_workflow(image_count=1)
    assert H3_CONTEXT_WINDOWS_NODE not in plain.graph
    assert plain.graph["50"]["inputs"]["model"] == ["19", 0]
    assert "context_windows" not in plain.model_identity

    windowed = compile_mv_ref2va_workflow(
        image_count=1, context_window=ContextWindowSpec(context_length=226, context_overlap=39)
    )
    node = windowed.graph["58"]
    assert node["class_type"] == H3_CONTEXT_WINDOWS_NODE
    # The windows wrap the accelerated model; the guider sees the wrapped one, the sigmas do not change.
    assert node["inputs"]["model"] == ["19", 0]
    assert node["inputs"]["context_length"] == 226
    assert node["inputs"]["context_overlap"] == 39
    assert node["inputs"]["freenoise"] is True
    assert node["inputs"]["sequential_steps"] == 0
    assert node["inputs"]["carry_frames"] == 5
    assert windowed.graph["50"]["inputs"]["model"] == ["58", 0]
    assert windowed.graph["53"]["inputs"]["sigmas"] == ["19", 1]
    assert H3_CONTEXT_WINDOWS_NODE in windowed.required_nodes
    assert windowed.model_identity["context_windows"] == {
        "context_length": 226, "context_overlap": 39, "fuse_method": "pyramid", "freenoise": True,
        "sequential_steps": 0, "carry_frames": 5,
    }
    # One recipe per window shape: the same graph with other windows is another recipe.
    other = compile_mv_ref2va_workflow(
        image_count=1, context_window=ContextWindowSpec(context_length=175, context_overlap=39)
    )
    assert other.recipe_sha256 != windowed.recipe_sha256 != plain.recipe_sha256
    # Windows that continue each other before the joint finish are part of that same identity.
    sequential = compile_mv_ref2va_workflow(
        image_count=1,
        context_window=ContextWindowSpec(context_length=226, context_overlap=39, sequential_steps=4, carry_frames=39),
    )
    assert sequential.graph["58"]["inputs"]["sequential_steps"] == 4
    assert sequential.graph["58"]["inputs"]["carry_frames"] == 39
    assert sequential.recipe_sha256 != windowed.recipe_sha256

    # A window the node would silently clamp is refused here instead.
    def window(**overrides: object) -> ContextWindowSpec:
        return ContextWindowSpec(context_length=226, context_overlap=39, **overrides)  # type: ignore[arg-type]

    for bad, code in (
        (ContextWindowSpec(context_length=225, context_overlap=39), "CONTEXT_WINDOW_GRID_INVALID"),
        (ContextWindowSpec(context_length=226, context_overlap=40), "CONTEXT_WINDOW_GRID_INVALID"),
        (ContextWindowSpec(context_length=226, context_overlap=226), "CONTEXT_WINDOW_INVALID"),
        (ContextWindowSpec(context_length=5, context_overlap=5), "CONTEXT_WINDOW_INVALID"),
        (window(fuse_method="nearest"), "CONTEXT_WINDOW_FUSE_UNKNOWN"),
        (window(sequential_steps=-1), "CONTEXT_WINDOW_SEQUENTIAL_INVALID"),
        # Off the 17k+5 grid, and above the overlap it is meant to carry.
        (window(sequential_steps=4, carry_frames=6), "CONTEXT_WINDOW_CARRY_INVALID"),
        (window(sequential_steps=4, carry_frames=56), "CONTEXT_WINDOW_CARRY_INVALID"),
    ):
        with pytest.raises(GraphCompileError) as exc:
            compile_mv_ref2va_workflow(image_count=1, context_window=bad)
        assert exc.value.code == code

    # A renderer without the node (ComfyUI < 0.44.0) reports it missing, so the caller refuses by name.
    object_info = {kind: {} for kind in windowed.required_nodes if kind != H3_CONTEXT_WINDOWS_NODE}
    object_info["MiniMaxH3ReferenceToVideo"] = {}
    checked = validate_against_object_info(windowed.graph, windowed.parameter_map, object_info)
    assert checked["missing_nodes"] == [H3_CONTEXT_WINDOWS_NODE]
    # A renderer with the node but without the sequential inputs (ComfyUI 0.44.0 - 0.47.0)
    # reports exactly those two inputs, which the caller refuses as the same shortfall.
    older_inputs = {"input": {"required": {name: ["ANY"] for name in (
        "model", "context_length", "context_overlap", "fuse_method", "freenoise", "split_conds_to_windows",
    )}}}
    older = dict(object_info)
    older[H3_CONTEXT_WINDOWS_NODE] = older_inputs
    checked = validate_against_object_info(windowed.graph, windowed.parameter_map, older)
    assert checked["missing_nodes"] == []
    assert [item["input"] for item in checked["missing_inputs"]] == ["sequential_steps", "carry_frames"]
    assert {item["class_type"] for item in checked["missing_inputs"]} == {H3_CONTEXT_WINDOWS_NODE}


def test_ut03_mv_prompt_compiler_singing_not_silenced():
    compiler = H3PromptCompiler()
    res = compiler.compile_mv(
        director_prompt=(
            "<Picture 1> stands on a misty rooftop at twilight, singing passionately "
            "while raising her right hand, slow dolly-in."
        ),
        references=[
            {"family": "image", "role": "subject", "name": "Lead Singer", "asset_id": "asset-1"},
        ],
        performance_mode="singing",
        audio_lock_mode="latent_mask",
        duration_s=7.29,
        song_language="Chinese",
    )
    assert res.compiler_version == MV_COMPILER_VERSION
    assert "<Picture 1>" in res.prompt
    assert "<d>" not in res.prompt
    # Must NOT inject drama's non-vocal / silent-lips prohibition into singing mode
    assert "closed lips throughout" not in res.prompt.lower()
    assert "non-vocal" not in res.prompt.lower()
    assert "sings naturally in Chinese" in res.prompt

    # Unresolved reference label is refused
    with pytest.raises(PromptCompilationError) as exc:
        compiler.compile_mv(
            director_prompt="<Picture 1> and <Picture 2> sing together",
            references=[{"family": "image", "role": "subject", "name": "Singer"}],
            performance_mode="singing",
        )
    assert exc.value.code == "H3_UNRESOLVED_LABEL"


def test_ut03_mv_internal_cut_prompt_and_preroll_audio_slice(tmp_path: Path):
    compiler = H3PromptCompiler()
    res = compiler.compile_mv(
        director_prompt="<Picture 1> sings the chorus in a tight emotional close-up, slow arc.",
        references=[
            {"family": "image", "role": "subject", "name": "Lead Singer", "asset_id": "asset-1"},
            {"family": "image", "role": "continuity", "name": "Previous Segment Final Frame", "asset_id": "cont-1"},
        ],
        performance_mode="singing",
        audio_lock_mode="latent_mask",
        duration_s=8.0,
        continuity_mode="internal_cut",
        pre_roll_s=0.5,
        song_language="Chinese",
    )
    assert "[Shot 1] From 0.00s to 0.50s, open directly on <Picture 2>" in res.prompt
    assert "[Shot 2] At 00:00.500, a clean hard cut to a new camera angle" in res.prompt
    assert "sings naturally in Chinese" in res.prompt

    # Driving audio slice with 0.5s pre-roll starts 0.5s before start_sample so start_sample lands at frame 12
    master = _write_test_wav(tmp_path / "song12.wav", sample_rate=48000, duration_s=12.0)
    probed = probe_music_master(master)
    ic_plan = plan_mv_render_window(120, fps_num=24, fps_den=1, max_segment_s=8.0, pre_roll_s=0.5)
    assert ic_plan.trim_start_frame == 12
    assert ic_plan.render_frames == 141  # 120 + 12 = 132 -> 17*8+5 = 141
    sliced = slice_driving_audio(
        open_verified_master(
            master,
            expected_sha256=probed.sha256,
            expected_byte_size=probed.byte_size,
            staging_path=tmp_path / "staged-ic" / master.name,
        ),
        tmp_path / "drive_ic.wav",
        start_sample=48000 * 5,
        end_sample=48000 * 10,
        source_sample_rate=48000,
        window_plan=ic_plan,
    )
    assert sliced.path.is_file()
    assert sliced.output_samples >= int(141 * 32000 / 24)


def test_ut03_mv_internal_cut_seam_trim_uses_real_seam_analysis(tmp_path: Path):
    import subprocess

    from shine.mv.driver import _resolve_internal_cut_trim

    prev_mp4 = tmp_path / "prev.mp4"
    raw_early_mp4 = tmp_path / "raw_early.mp4"
    # prev = 24f dark blue; raw_early = 7f dark blue + 49f bright yellow (hard cut at frame 7 <= planned 12)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x102040:s=160x96:r=24:d=1.0",
            "-frames:v", "24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(prev_mp4),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x102040:s=160x96:r=24:d=0.5",
            "-f", "lavfi", "-i", "color=c=0xF0D020:s=160x96:r=24:d=2.5",
            "-filter_complex", "[0:v]trim=0:end_frame=7,setpts=PTS-STARTPTS[a];"
            "[1:v]trim=0:end_frame=49,setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-r", "24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(raw_early_mp4),
        ],
        check=True,
    )
    eff_start, payload = _resolve_internal_cut_trim(
        prev_video_path=prev_mp4,
        raw_video_path=raw_early_mp4,
        planned_start_frame=12,
        planned_pre_roll_s=0.5,
        render_duration_s=56 / 24.0,
        fps_float=24.0,
    )
    assert payload["preroll_status"] == "trimmed_at_detected_cut"
    assert payload["detected_cut_frame"] == 7
    assert payload["boundary_mae_raw"] is not None
    assert payload["boundary_mae_trimmed"] is not None
    # Cut landed early (frame 7 <= 12) -> keep planned_start 12 so lip-sync stays 0ms locked!
    assert eff_start == 12
    assert payload["effective_trim_start_frame"] == 12
    assert payload["preroll_residual_frames"] == 0
    assert payload["review_note"] is None
