"""Latent-hold continuation (``latent_hold``): continue a take without re-rendering the one before.

Every guided continuation (tail frame, context clip, in-shot cut) asks H3 to *draw* the opening
again from a picture of the previous take, and each such drawing moves the performer one step
toward the model's idealised face (2026-12-10: three same-prompt, same-seed takes went natural ->
retouched -> waxy).  ``latent_hold`` instead keeps the upstream take's final moments as latents
(noise mask 0) and regenerates only what comes after them (mask 1).

What is kept is the upstream's *own* latents, saved when it rendered.  Re-encoding its pixels
instead (video -> VAE encode -> decode) came back about 4 luma darker and put a step on every
join of a 9-take chain (2026-12-11).
"""

from __future__ import annotations

import hashlib
import math
import shutil
import wave
from pathlib import Path

import pytest
from sqlalchemy import select

from shine.comfy.graph_compiler import MV_TAIL_LATENT_ROWS, GraphCompileError, compile_mv_ref2va_workflow
from shine.comfy.vram_guard import video_latent_frames
from shine.foundation.h3 import H3ExecutionError
from shine.h3.compiler import H3PromptCompiler
from shine.mv import MV_COMPILER_VERSION, MV_CONTINUITY_MODES
from shine.mv.driver import prepare_mv_submission
from shine.mv.models import MVRenderJob
from shine.mv.timeline import (
    MV_LATENT_HOLD_FRAMES,
    MVTimelineError,
    align_h3_frames,
    latent_tail_rows,
    mv_hold_pre_roll_frames,
    mv_pre_roll_s,
    plan_mv_render_window,
    slice_driving_audio,
)
from shine.mv.worker import _build_job_references, run_mv_production_once
from tests.mv_closeout_support import (
    TAIL_LATENT_ROWS,
    FakeComfy,
    MVStudio,
    install_fake_renderer,
    latent_tail_bytes,
)

pytestmark = pytest.mark.integration


def test_mode_is_registered() -> None:
    assert "latent_hold" in MV_CONTINUITY_MODES


def test_pre_roll_is_the_held_tail() -> None:
    assert MV_LATENT_HOLD_FRAMES == 39 and align_h3_frames(MV_LATENT_HOLD_FRAMES) == MV_LATENT_HOLD_FRAMES
    assert mv_pre_roll_s("latent_hold") == 1.625
    assert mv_pre_roll_s("internal_cut") == 0.5
    assert mv_pre_roll_s("tail_context") == 0.0 and mv_pre_roll_s("independent") == 0.0
    # The bound is in frames, so the same held tail is a legal pre-roll at a lower frame rate.
    slow = mv_pre_roll_s("latent_hold", fps_num=12)
    assert slow == 3.25
    plan = plan_mv_render_window(96, fps_num=12, fps_den=1, max_segment_s=8.0, pre_roll_s=slow)
    assert plan.trim_start_frame == MV_LATENT_HOLD_FRAMES
    with pytest.raises(MVTimelineError) as exc:
        plan_mv_render_window(96, fps_num=24, fps_den=1, max_segment_s=8.0, pre_roll_s=3.0)
    assert exc.value.code == "MV_PREROLL_INVALID"


def test_held_tail_covers_the_upstream_padding_so_the_master_clock_stays_exact() -> None:
    """The upstream's rendered padding lies in this segment's span: it is held, not re-rendered."""
    assert [mv_hold_pre_roll_frames(pad) for pad in (0, 7, 16)] == [39, 32, 23]
    for pad in range(17):
        # 39 rendered frames: (39 - pad) before this segment's first sample, pad inside its span.
        assert mv_hold_pre_roll_frames(pad) + pad == MV_LATENT_HOLD_FRAMES
    with pytest.raises(MVTimelineError) as exc:
        mv_hold_pre_roll_frames(17)
    assert exc.value.code == "MV_HOLD_UPSTREAM_INVALID"
    plan = plan_mv_render_window(144, fps_num=24, fps_den=1, max_segment_s=8.0, pre_roll_s=32 / 24)
    assert (plan.trim_start_frame, plan.render_frames, plan.trim_frame_count) == (32, 192, 144)


def _master_with_a_tone_after(path: Path, *, sample_rate: int, tone_s: float) -> Path:
    """Four seconds of silence, then a 440 Hz tone for ``tone_s`` seconds: a song starting at 4 s."""
    lead = 4 * sample_rate
    tone = bytearray()
    for index in range(int(round(tone_s * sample_rate))):
        value = int(16000 * math.sin(2.0 * math.pi * 440.0 * index / sample_rate))
        tone += value.to_bytes(2, "little", signed=True) * 2
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00\x00\x00" * lead + bytes(tone))
    return path


def _left_channel(path: Path) -> list[int]:
    with wave.open(str(path), "rb") as handle:
        assert (handle.getframerate(), handle.getnchannels()) == (32000, 2)
        payload = handle.readframes(handle.getnframes())
    return [
        int.from_bytes(payload[index * 4 : index * 4 + 2], "little", signed=True)
        for index in range(len(payload) // 4)
    ]


def _rms(samples: list[int]) -> float:
    return math.sqrt(sum(value * value for value in samples) / len(samples))


def test_grid_padding_hears_the_music_that_follows_the_segment(tmp_path: Path) -> None:
    """The held tail includes the upstream's undelivered padding, so that padding is real performance.

    Padding drawn against silence would be kept and delivered by the next take: up to 16 frames
    of a mouth that never heard the first notes of its own segment.
    """
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is unavailable")
    sample_rate = 44100
    start_sample = 4 * sample_rate

    # The song goes on: the padding of a 132-frame segment carries the 0.375 s of music after it.
    song = _master_with_a_tone_after(tmp_path / "song.wav", sample_rate=sample_rate, tone_s=8.0)
    plan = plan_mv_render_window(132, fps_num=24, fps_den=1, max_segment_s=8.0)
    assert (plan.render_frames, plan.pad_audio_frames) == (141, 9)
    sliced = slice_driving_audio(
        song,
        tmp_path / "driving-song.wav",
        source_master_sha256=hashlib.sha256(song.read_bytes()).hexdigest(),
        start_sample=start_sample,
        end_sample=start_sample + 132 * sample_rate // 24,
        source_sample_rate=sample_rate,
        window_plan=plan,
    )
    samples = _left_channel(sliced.path)
    boundary = 132 * 32000 // 24
    assert len(samples) == math.ceil(141 * 32000 / 24)
    assert _rms(samples[boundary - 32000 : boundary]) > 8000 and _rms(samples[boundary:]) > 8000

    # The song ends with its segment: nothing follows, so the padding stays silent.
    last = _master_with_a_tone_after(tmp_path / "last.wav", sample_rate=sample_rate, tone_s=190 / 24)
    plan = plan_mv_render_window(190, fps_num=24, fps_den=1, max_segment_s=8.0)
    assert plan.pad_audio_frames == 2
    sliced = slice_driving_audio(
        last,
        tmp_path / "driving-last.wav",
        source_master_sha256=hashlib.sha256(last.read_bytes()).hexdigest(),
        start_sample=start_sample,
        end_sample=start_sample + round(190 * sample_rate / 24),
        source_sample_rate=sample_rate,
        window_plan=plan,
    )
    samples = _left_channel(sliced.path)
    assert len(samples) == 192 * 32000 // 24
    assert _rms(samples[190 * 32000 // 24 + 64 :]) == 0
    assert _rms(samples[160 * 32000 // 24 : 189 * 32000 // 24]) > 8000


def test_compiled_prompt_continues_from_kept_moments_without_naming_a_label() -> None:
    compiled = H3PromptCompiler().compile_mv(
        director_prompt="<Picture 1> keeps swaying beside the piano.",
        references=[{"family": "image", "role": "subject", "name": "Singer"}],
        performance_mode="narrative",
        continuity_mode="latent_hold",
        duration_s=8.0,
    )
    assert compiled.compiler_version == MV_COMPILER_VERSION
    assert "continues directly from the previous MV segment's final moments" in compiled.prompt
    assert "no new camera angle" in compiled.prompt
    # Nothing was re-drawn, so no derivative picture is presented to the model.
    assert "<Picture 2>" not in compiled.prompt and "<Video 1>" not in compiled.prompt
    # The director's own words still survive verbatim.
    assert "<Picture 1> keeps swaying beside the piano." in compiled.prompt


def test_every_take_saves_the_latent_rows_a_continuation_holds() -> None:
    assert video_latent_frames(MV_LATENT_HOLD_FRAMES) == MV_TAIL_LATENT_ROWS == TAIL_LATENT_ROWS == 12
    plain = compile_mv_ref2va_workflow(image_count=1)
    # The sampled AV latent is split and its last rows are written under a per-take folder.
    assert plain.graph["66"] == {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["53", 0]}}
    assert plain.graph["67"] == {
        "class_type": "LatentCut",
        "inputs": {"samples": ["66", 0], "dim": "t", "index": -12, "amount": 12},
    }
    assert plain.graph["68"] == {
        "class_type": "SaveLatent",
        "inputs": {"samples": ["67", 0], "filename_prefix": "shine/mv-tail"},
    }
    assert plain.parameter_map["tail_latent_prefix"] == "68.inputs.filename_prefix"
    # Node 31's latent is joint video+audio whatever locks the audio, and so is the sampler's
    # output: a plain ``LatentCut`` of it would narrow a nested tensor, so it is always split first.
    for mode in ("none", "add_guide", "latent_mask"):
        sampled = compile_mv_ref2va_workflow(image_count=1, audio_lock_mode=mode)
        assert sampled.graph["66"] == {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["53", 0]}}
        assert sampled.graph["67"]["inputs"]["samples"] == ["66", 0]
    assert "latent_hold" not in plain.model_identity and "latent" not in plain.media_transfers


def test_graph_holds_the_upstream_latents_and_regenerates_only_what_follows() -> None:
    held = compile_mv_ref2va_workflow(image_count=1, hold_latent_frames=39, render_frames=192)
    g = held.graph
    # The take's own latent is joint video+audio (a nested tensor, in which no frame can be
    # replaced - the renderer refuses it at run time), so it is split and the tail goes into video.
    assert g["69"] == {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["31", 1]}}
    assert g["70"] == {"class_type": "LoadLatent", "inputs": {"latent": "shine/mv-hold.latent"}}
    assert held.parameter_map["hold_latent"] == "70.inputs.latent"
    assert g["71"] == {
        "class_type": "ReplaceVideoLatentFrames",
        "inputs": {"destination": ["69", 0], "source": ["70", 0], "index": 0},
    }
    # 192 frames are 57 latent frames and the 39 held ones are 12: mask 0 keeps, mask 1 regenerates.
    assert g["60"]["inputs"] == {"width": 1, "height": 1, "batch_size": 12, "color": 0}
    assert g["61"]["inputs"] == {"width": 1, "height": 1, "batch_size": 45, "color": 0xFFFFFF}
    assert g["62"]["inputs"] == {"image1": ["60", 0], "image2": ["61", 0]}
    assert g["63"] == {"class_type": "ImageToMask", "inputs": {"image": ["62", 0], "channel": "red"}}
    assert g["64"] == {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["71", 0], "mask": ["63", 0]}}
    # The locked driving audio is attached exactly as in a plain take.
    assert g["36"]["inputs"] == {"video_latent": ["64", 0], "audio_latent": ["35", 0]}
    assert g["53"]["inputs"]["latent_image"] == ["36", 0]
    assert held.media_transfers["latent"]["required_node_classes"] == ["LoadLatent"]
    assert "video" not in held.media_transfers
    # Nothing re-encodes the upstream's pixels: its latents are loaded, never rebuilt from a clip.
    assert not any(node["class_type"] in {"VHS_LoadVideo", "VAEEncode"} for node in g.values())
    assert held.model_identity["latent_hold"] == {"hold_frames": 39, "render_frames": 192}
    # With nothing locking the audio, the video rejoins the take's own empty audio stream, as a
    # plain take samples it.
    silent = compile_mv_ref2va_workflow(
        image_count=1, audio_lock_mode="none", hold_latent_frames=39, render_frames=192
    )
    assert silent.graph["36"]["inputs"] == {"video_latent": ["64", 0], "audio_latent": ["69", 1]}
    assert silent.graph["53"]["inputs"]["latent_image"] == ["36", 0]
    assert silent.graph["64"]["class_type"] == "SetLatentNoiseMask"

    for bad in (
        dict(hold_latent_frames=40, render_frames=192),
        dict(hold_latent_frames=39, render_frames=None),
        dict(hold_latent_frames=39, render_frames=39),
        dict(hold_latent_frames=39, render_frames=192, first_frame_guide_slot=1),
    ):
        with pytest.raises(GraphCompileError) as exc:
            compile_mv_ref2va_workflow(image_count=1, **bad)
        assert exc.value.code == "LATENT_HOLD_INVALID"


def test_prepared_submission_carries_the_hold_latent_and_names_the_tail_folder() -> None:
    held = compile_mv_ref2va_workflow(image_count=1, hold_latent_frames=39, render_frames=192)
    prepared = prepare_mv_submission(
        held,
        prompt="<Picture 1> sings",
        render_frames=192,
        fps=24.0,
        width=1344,
        height=768,
        seed=7,
        uploaded_refs={
            "reference_image_1": "shine/singer.png",
            "driving_audio": "shine/seg1.wav",
            "hold_latent": "shine_mv_hold_ab12cd34.latent",
            "tail_latent_prefix": "shine/mv-tail/job-1",
        },
    )
    graph = prepared.prompt
    assert graph["70"]["inputs"]["latent"] == "shine_mv_hold_ab12cd34.latent"
    assert graph["68"]["inputs"]["filename_prefix"] == "shine/mv-tail/job-1"
    assert graph["31"]["inputs"]["length"] == 192
    # ``LoadLatent`` offers only the files lying directly in the renderer's input directory, and a
    # submission naming one in a folder is refused before it runs, so the tail goes to that root.
    assert held.media_transfers["latent"]["subfolder"] == ""


def _jobs(studio: MVStudio, run_id: str) -> list[MVRenderJob]:
    with studio.factory() as db:
        return list(
            db.scalars(
                select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)
            ).all()
        )


def test_latent_hold_window_and_upstream_latent(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is unavailable")
    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    studio.arrange(**{keys[1]: {"continuity_mode": "latent_hold"}})
    res = studio.start()

    with studio.factory() as db:
        source, job = _jobs(studio, res["run_id"])[:2]
    assert job.continuity_mode == "latent_hold"
    assert job.continuity_source_job_id == source.id
    # The held tail is the upstream's last 39 rendered frames.  Its padding is rendered but not
    # delivered, so it lies inside this segment's span and only what precedes the segment is trimmed.
    assert 0 <= source.pad_audio_frames <= 16
    assert job.trim_start_frame == mv_hold_pre_roll_frames(source.pad_audio_frames)
    assert job.render_frames == align_h3_frames(job.trim_start_frame + job.target_frames)
    assert job.trim_frame_count == job.target_frames
    assert job.driving_audio_path is not None
    with studio.factory() as db:
        source, job = db.get(MVRenderJob, source.id), db.get(MVRenderJob, job.id)
        studio.finish_job(source)
        db.flush()
        refs, guide_slot, prev_video, hold = _build_job_references(db, studio.settings, job)
        held_bytes = hold.path.read_bytes() if hold is not None else b""
        held_sha = source.tail_latent_sha256
        held_rel = source.tail_latent_path

    # Nothing derived from the upstream is presented as a reference or a guide.
    assert guide_slot is None
    assert not any(ref.role_label.startswith("Previous Segment") for ref in refs)
    assert prev_video is not None and prev_video.is_file()
    assert hold is not None and hold.family == "latent" and hold.role_label == "Previous Segment Tail Latent"
    # What is held is the upstream take's own saved latents, byte for byte.
    assert hold.path.name == "tail_latent.latent"
    assert held_bytes == (studio.settings.data_dir / held_rel).read_bytes()
    assert hold.sha256 == held_sha == hashlib.sha256(held_bytes).hexdigest()
    assert latent_tail_rows(hold.path) == 12


def test_continuation_refuses_an_upstream_without_usable_latents(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is unavailable")
    studio = MVStudio(tmp_path)
    keys = [seg["segment_key"] for seg in studio.overview()["timeline"]["segments"]]
    studio.arrange(**{keys[1]: {"continuity_mode": "latent_hold"}})
    res = studio.start()
    with studio.factory() as db:
        detached = _jobs(studio, res["run_id"])[:2]
        source, job = (db.get(MVRenderJob, item.id) for item in detached)
        studio.finish_job(source)
        db.flush()
        rel, tail = source.tail_latent_path, studio.settings.data_dir / source.tail_latent_path

        # A take rendered before tails were kept can still be delivered, but not continued from.
        source.tail_latent_path = None
        source.tail_latent_sha256 = None
        db.flush()
        with pytest.raises(H3ExecutionError) as exc:
            _build_job_references(db, studio.settings, job)
        assert exc.value.code == "MV_HOLD_SOURCE_LATENT_MISSING"

        # Latents of another shape than the hold needs are refused the same way, never resized.
        source.tail_latent_path = rel
        source.tail_latent_sha256 = hashlib.sha256(latent_tail_bytes(rows=3)).hexdigest()
        tail.write_bytes(latent_tail_bytes(rows=3))
        db.flush()
        with pytest.raises(H3ExecutionError) as exc:
            _build_job_references(db, studio.settings, job)
        assert exc.value.code == "MV_HOLD_SOURCE_LATENT_INVALID"


def _run_to_completion(studio: MVStudio, run_id: str) -> None:
    for _ in range(20):
        if studio.run_row(run_id)["status"] not in {"QUEUED", "RUNNING"}:
            return
        run_mv_production_once(studio.factory, "worker-a", settings=studio.settings)
    raise AssertionError("the run did not finish")


def test_worker_keeps_each_takes_tail_and_hands_it_to_the_next(tmp_path: Path, monkeypatch) -> None:
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    install_fake_renderer(monkeypatch, client)

    _run_to_completion(studio, run_id)

    jobs = _jobs(studio, run_id)
    assert len(jobs) >= 3 and [job.status for job in jobs] == ["PASSED"] * len(jobs)
    assert [job.continuity_mode for job in jobs] == ["independent"] + ["latent_hold"] * (len(jobs) - 1)
    # Every finished take kept its own final latent rows next to its raw video.
    for job in jobs:
        tail = studio.settings.data_dir / job.tail_latent_path
        assert tail.parent == (studio.settings.data_dir / job.raw_video_path).parent
        assert latent_tail_rows(tail) == 12
        assert job.tail_latent_sha256 == hashlib.sha256(tail.read_bytes()).hexdigest()
    # Each continuation was handed the take before it: its saved latents, under a per-take folder
    # for the renderer's copy and, in the input root it reads from, under one name per project.
    for job, _upstream in zip(jobs[1:], jobs[:-1], strict=True):
        graph = client.submission(job.provider_job_id).graph
        assert graph["70"]["class_type"] == "LoadLatent"
        assert graph["70"]["inputs"]["latent"] == f"shine_mv_hold_{job.project_id[:8]}.latent"
        assert graph["71"]["inputs"] == {"destination": ["69", 0], "source": ["70", 0], "index": 0}
        assert graph["68"]["inputs"]["filename_prefix"] == f"shine/mv-tail/{job.id}"
    hold_name = f"shine_mv_hold_{jobs[0].project_id[:8]}.latent"
    assert client.uploads.count(hold_name) == len(jobs) - 1
    assert not any(name.endswith(".mp4") for name in client.uploads)


def test_a_tail_the_renderer_did_not_save_properly_is_not_continued_from(tmp_path: Path, monkeypatch) -> None:
    studio = MVStudio(tmp_path, comfy=True)
    studio.arrange()
    run_id = studio.start()["run_id"]
    client = FakeComfy(tmp_path / "clips")
    client.bad_tail_latent = True
    install_fake_renderer(monkeypatch, client)

    _run_to_completion(studio, run_id)

    first, second, *rest = _jobs(studio, run_id)
    # The first take is a valid take; it only has nothing a continuation can hold.
    assert first.status == "PASSED" and first.trimmed_video_path is not None
    assert first.tail_latent_path is None and first.tail_latent_sha256 is None
    assert second.status == "FAILED" and second.failure_code == "MV_HOLD_SOURCE_LATENT_MISSING"
    assert studio.run_row(run_id)["status"] == "FAILED"
    # Nothing downstream was submitted on top of a join that could not be made.
    assert rest and all(job.status == "FAILED" and not job.provider_job_id for job in rest)
    unsent = [att for job in rest for att in studio.attempt_rows(job.id)]
    assert all(not att["prompt_id"] and att["submit_intent_at"] is None for att in unsent)
    # Only the first take ever reached the renderer: the refused one failed before its submission.
    assert client.queue_calls == 1
