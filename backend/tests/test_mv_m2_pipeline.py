"""M2 integration & real FFmpeg media verification tests for Shine MV Studio V1.0.

Covers IT-01 (migrations, cross-line isolation, master versions, optimistic revision lock,
AI proposal preserving user-locked segments), IT-02 (shared GPU lease exclusion, crash
recovery without blind resubmission, run controls), IT-03 (candidate selection & selective
continuity invalidation, immutable delivery versions), and MEDIA-01 (multi-segment real
FFmpeg concat + master mux across stream_copy / lossless_master / high_quality_aac with
byte-exact PCM verification).
"""

from __future__ import annotations

import hashlib
import math
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from alembic import command
from alembic.config import Config
from shine.config import Settings
from shine.db import make_engine, make_session_factory
from shine.main import create_app
from shine.models import Base, utcnow
from shine.mv.delivery import (
    MVAssemblySegmentInput,
    concat_mv_video_segments,
    mux_mv_with_master,
)
from shine.mv.models import (
    MVJobAttempt,
    MVProductionRun,
    MVRenderJob,
    MVSegment,
)
from shine.mv.worker import recover_mv_interrupted_runs
from shine.platform_gpu import (
    acquire_m4_gpu_lease,
    acquire_mv_gpu_lease,
    release_m4_gpu_lease,
    release_mv_gpu_lease,
)

pytestmark = pytest.mark.integration

_LOCAL_HEADERS = {"x-shine-local-action": "1"}


def _make_wav(path: Path, *, sample_rate: int = 48000, duration_s: float = 12.3, freq: float = 330.0) -> Path:
    n = int(round(sample_rate * duration_s))
    buf = bytearray()
    for i in range(n):
        v = int(14000 * math.sin(2.0 * math.pi * freq * i / sample_rate))
        s = v.to_bytes(2, "little", signed=True)
        buf.extend(s)
        buf.extend(s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))
    return path


def _make_flac_from_wav(wav_path: Path, flac_path: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_path), "-c:a", "flac", str(flac_path)],
        check=True,
    )
    return flac_path


def _make_video_clip(
    path: Path, *, frames: int, width: int = 640, height: int = 384, color: str = "blue", with_audio: bool = False
) -> Path:
    dur = frames / 24.0
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={width}x{height}:r=24:d={dur:.6f}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=880:sample_rate=32000:duration={dur:.6f}"])
    cmd.extend(["-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac"])
    else:
        cmd.append("-an")
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


def _make_png(path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=orange:s=512x512:d=0.04",
            "-frames:v",
            "1",
            str(path),
        ],
        check=True,
    )
    return path


def _make_app(tmp_path: Path) -> tuple[TestClient, Settings]:
    settings = Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{(tmp_path / 'data' / 'shine.db').as_posix()}",
        render_provider="mock",
        offline_simulation=True,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(settings=settings)
    Base.metadata.create_all(app.state.engine)
    return TestClient(app), settings


# ---------------------------------------------------------------------------
# IT-01: Alembic migration, cross-line isolation, master versions & revision lock
# ---------------------------------------------------------------------------


def test_it01_alembic_upgrade_downgrade_and_cross_line_isolation(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "mig" / "shine.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SHINE_DATA_DIR", str(db_file.parent))
    monkeypatch.setenv("SHINE_DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "f180f0010010")
    command.upgrade(cfg, "head")

    client, _ = _make_app(tmp_path)
    # Create one 7-stage project and one MV project
    d7 = client.post("/api/v1/projects", json={"title": "Drama7"}, headers=_LOCAL_HEADERS)
    assert d7.status_code == 201, d7.text
    d7_id = d7.json()["id"]

    mv = client.post("/api/v1/platform/mv-projects", json={"title": "SongMV"}, headers=_LOCAL_HEADERS)
    assert mv.status_code == 201, mv.text
    mv_id = mv.json()["id"]
    assert mv.json()["workflow_kind"] == "mv"

    # Cross-line guards: 7-stage endpoints refuse MV project; MV endpoints refuse 7-stage project
    assert client.get(f"/api/v1/projects/{mv_id}/journey").status_code == 409
    assert client.get(f"/api/v1/mv/projects/{d7_id}/overview").status_code == 409
    assert (
        client.post(
            f"/api/v1/platform/projects/{mv_id}/workflow",
            json={"workflow_kind": "director7"},
            headers=_LOCAL_HEADERS,
        ).status_code
        == 409
    )


def test_it01_master_import_versions_optimistic_lock_and_locked_segments(tmp_path: Path):
    client, _ = _make_app(tmp_path)
    mv_id = client.post(
        "/api/v1/platform/mv-projects",
        json={"title": "Test Song MV", "max_segment_s": 6.0},
        headers=_LOCAL_HEADERS,
    ).json()["id"]

    wav_v1 = _make_wav(tmp_path / "song_v1.wav", sample_rate=48000, duration_s=11.0)
    with wav_v1.open("rb") as fh:
        res1 = client.post(
            f"/api/v1/mv/projects/{mv_id}/master",
            files={"file": ("song_v1.wav", fh, "audio/wav")},
            headers=_LOCAL_HEADERS,
        )
    assert res1.status_code == 201, res1.text
    ov = res1.json()["overview"]
    assert ov["master"]["version_no"] == 1
    assert ov["master"]["decoded_samples"] == 48000 * 11
    assert len(ov["timeline"]["segments"]) >= 2
    # Default continuity: seg-01 is independent; seg-02+ continue from the previous segment by
    # holding its final moments as latents, so the join adds no generation to the chain (the
    # still-pinned, context-only and in-shot-cut modes stay explicit per-segment choices).
    assert ov["timeline"]["segments"][0]["continuity_mode"] == "independent"
    assert ov["timeline"]["segments"][1]["continuity_mode"] == "latent_hold"
    assert (
        ov["timeline"]["segments"][1]["continuity_source_segment_key"]
        == ov["timeline"]["segments"][0]["segment_key"]
    )
    rev1 = ov["timeline"]["revision_no"]

    # Edit timeline and lock segment 1
    segs = ov["timeline"]["segments"]
    segs[0]["prompt_text"] = "User custom locked prompt for seg 1"
    segs[0]["locked_by_user"] = True
    save_ok = client.put(
        f"/api/v1/mv/projects/{mv_id}/timeline",
        json={"expected_revision_no": rev1, "segments": segs},
        headers=_LOCAL_HEADERS,
    )
    assert save_ok.status_code == 200, save_ok.text
    rev2 = save_ok.json()["revision_no"]
    assert rev2 == rev1 + 1

    # Stale revision rejected with 409 optimistic lock
    stale_res = client.put(
        f"/api/v1/mv/projects/{mv_id}/timeline",
        json={"expected_revision_no": rev1, "segments": segs},
        headers=_LOCAL_HEADERS,
    )
    assert stale_res.status_code == 409

    # Apply AI proposal: user-locked segment 1 keeps its prompt intact!
    prop = client.post(
        f"/api/v1/mv/projects/{mv_id}/timeline/propose",
        json={"director_intent": "Neon rooftop", "use_llm": False},
        headers=_LOCAL_HEADERS,
    ).json()
    # A physical continuation is not a camera reset. A future casting can make
    # Picture 1 the listener, so only the compiler should assign the vocal role.
    continuation = prop["segments"][1]
    assert continuation["continuity_mode"] == "latent_hold"
    assert "continue the preceding framing" in continuation["prompt_text"]
    assert "<Picture 1> sings" not in continuation["prompt_text"]
    # Keep exact boundaries of seg 1 so lock match applies
    prop["segments"][0]["segment_key"] = segs[0]["segment_key"]
    prop["segments"][0]["start_sample"] = segs[0]["start_sample"]
    prop["segments"][0]["end_sample"] = segs[0]["end_sample"]
    prop["segments"][0]["prompt_text"] = "AI would overwrite if unlocked"
    if len(prop["segments"]) > 1:
        prop["segments"][1]["start_sample"] = segs[0]["end_sample"]
    applied = client.post(
        f"/api/v1/mv/projects/{mv_id}/timeline/apply-proposal",
        json={"expected_revision_no": rev2, "segments": prop["segments"]},
        headers=_LOCAL_HEADERS,
    )
    assert applied.status_code == 200, applied.text
    new_segs = applied.json()["overview"]["timeline"]["segments"]
    assert new_segs[0]["prompt_text"] == "User custom locked prompt for seg 1"
    assert new_segs[0]["locked_by_user"] is True

    # Settings reject max_segment_s outside the policy range: inside it a segment is a legal
    # (plain or context-window) take, beyond it the whole clip would no longer fit the policy.
    bad_max = client.patch(
        f"/api/v1/mv/projects/{mv_id}/settings",
        json={"max_segment_s": 25.0},
        headers=_LOCAL_HEADERS,
    )
    assert bad_max.status_code == 400
    assert bad_max.json()["detail"]["code"] == "MV_MAX_SEGMENT_INVALID"

    # Importing a second master version keeps v1 in master_versions history
    wav_v2 = _make_wav(tmp_path / "song_v2.wav", sample_rate=44100, duration_s=8.0)
    with wav_v2.open("rb") as fh:
        res2 = client.post(
            f"/api/v1/mv/projects/{mv_id}/master",
            files={"file": ("song_v2.wav", fh, "audio/wav")},
            headers=_LOCAL_HEADERS,
        )
    assert res2.status_code == 201
    ov2 = res2.json()["overview"]
    assert ov2["master"]["version_no"] == 2
    assert len(ov2["master_versions"]) == 2


# ---------------------------------------------------------------------------
# IT-02: Shared GPU lease exclusion & crash recovery without blind resubmission
# ---------------------------------------------------------------------------


def test_it02_shared_gpu_lease_exclusion_and_crash_recovery(tmp_path: Path):
    data_dir = tmp_path / "gpu-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(f"sqlite:///{(data_dir / 'shine.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    # M4 holds GPU lease -> MV must be refused cleanly with GPU_BUSY_OTHER_LINE (no double lease)
    m4_lease = acquire_m4_gpu_lease(factory, data_dir, owner="m4:run-1", budget_mb=16384)
    with pytest.raises(HTTPException) as exc:
        acquire_mv_gpu_lease(factory, data_dir, owner="mv:run-1", budget_mb=16384)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "GPU_BUSY_OTHER_LINE"
    assert exc.value.detail["blocking_line"] == "manual4"

    release_m4_gpu_lease(factory, data_dir, lease_id=m4_lease["lease_id"], owner="m4:run-1")

    # Now MV acquires lease -> M4 must be refused cleanly
    mv_lease = acquire_mv_gpu_lease(factory, data_dir, owner="mv:run-2", budget_mb=16384)
    with pytest.raises(HTTPException) as exc2:
        acquire_m4_gpu_lease(factory, data_dir, owner="m4:run-2", budget_mb=16384)
    assert exc2.value.status_code == 409
    assert exc2.value.detail["blocking_line"] == "mv"
    release_mv_gpu_lease(factory, data_dir, lease_id=mv_lease["lease_id"], owner="mv:run-2")
    engine.dispose()


def test_it02_and_it03_crash_recovery_and_selective_invalidation(tmp_path: Path):
    client, settings = _make_app(tmp_path)
    mv_id = client.post(
        "/api/v1/platform/mv-projects",
        json={"title": "Recovery MV", "max_segment_s": 5.0},
        headers=_LOCAL_HEADERS,
    ).json()["id"]

    wav = _make_wav(tmp_path / "rec.wav", sample_rate=48000, duration_s=12.0)
    with wav.open("rb") as fh:
        ov = client.post(
            f"/api/v1/mv/projects/{mv_id}/master",
            files={"file": ("rec.wav", fh, "audio/wav")},
            headers=_LOCAL_HEADERS,
        ).json()["overview"]

    png = _make_png(tmp_path / "singer.png")
    with png.open("rb") as fh:
        ref = client.post(
            f"/api/v1/mv/projects/{mv_id}/references",
            files={"file": ("singer.png", fh, "image/png")},
            data={"role": "subject", "name": "Singer"},
            headers=_LOCAL_HEADERS,
        ).json()

    # Bind reference to all 3 segments; seg-02 depends on seg-01, seg-03 is independent
    segs = ov["timeline"]["segments"]
    assert len(segs) >= 3
    for s in segs:
        s["reference_bindings"] = [{"source": "asset", "asset_id": ref["id"], "role": "subject", "name": "Singer"}]
        s["prompt_text"] = "<Picture 1> sings on stage"
    segs[1]["continuity_mode"] = "internal_cut"
    segs[1]["continuity_source_segment_key"] = segs[0]["segment_key"]
    segs[2]["continuity_mode"] = "independent"

    client.put(
        f"/api/v1/mv/projects/{mv_id}/timeline",
        json={"expected_revision_no": ov["timeline"]["revision_no"], "segments": segs},
        headers=_LOCAL_HEADERS,
    )

    run_res = client.post(f"/api/v1/mv/projects/{mv_id}/runs", json={"scope_kind": "all"}, headers=_LOCAL_HEADERS)
    assert run_res.status_code == 201, run_res.text
    run_id = run_res.json()["run_id"]
    job_ids = run_res.json()["job_ids"]

    # Simulate dead worker crashing mid-submission on job 0 -> must become NEEDS_REVIEW, NOT re-queued!
    factory = client.app.state.session_factory
    with factory.begin() as db:
        run = db.get(MVProductionRun, run_id)
        run.status = "RUNNING"
        run.worker_id = "dead-worker-1"
        j0 = db.get(MVRenderJob, job_ids[0])
        j0.status = "RUNNING"
        j0.provider_job_id = "comfy-pid-unknown"
        db.add(
            MVJobAttempt(
                job_id=j0.id,
                project_id=mv_id,
                attempt_no=1,
                idempotency_key=f"{j0.idempotency_key}:a1",
                status="RUNNING",
                prompt_id="comfy-pid-unknown",
                submit_intent_at=utcnow(),
                submitted_at=utcnow(),
            )
        )

    recovered = recover_mv_interrupted_runs(factory, "live-worker-2")
    assert recovered == 1
    with factory() as db:
        assert db.get(MVProductionRun, run_id).status == "NEEDS_REVIEW"
        assert db.get(MVRenderJob, job_ids[0]).status == "NEEDS_REVIEW"
        assert db.get(MVRenderJob, job_ids[1]).status == "QUEUED"

    # IT-03: Candidate selection invalidates ONLY direct continuity dependant (seg-02), NOT independent seg-03
    with factory.begin() as db:
        j0, j1, j2 = db.get(MVRenderJob, job_ids[0]), db.get(MVRenderJob, job_ids[1]), db.get(MVRenderJob, job_ids[2])
        for j in (j0, j1, j2):
            clip = settings.data_dir / "mv" / mv_id / "candidates" / j.id / "clip.mp4"
            clip.parent.mkdir(parents=True, exist_ok=True)
            _make_video_clip(clip, frames=j.target_frames)
            j.status = "PASSED"
            j.trimmed_video_path = clip.relative_to(settings.data_dir).as_posix()
            j.trimmed_video_sha256 = hashlib.sha256(clip.read_bytes()).hexdigest()
            j.measured_frames = j.target_frames
            seg = db.get(MVSegment, j.segment_id)
            seg.active_candidate_job_id = j.id
        # Add a retake candidate for seg-01
        j0_alt = MVRenderJob(
            run_id=run_id,
            project_id=mv_id,
            timeline_revision_id=j0.timeline_revision_id,
            segment_id=j0.segment_id,
            segment_key=j0.segment_key,
            segment_revision=j0.segment_revision,
            ordinal=j0.ordinal,
            idempotency_key=f"{j0.idempotency_key}:alt",
            start_sample=j0.start_sample,
            end_sample=j0.end_sample,
            start_frame=j0.start_frame,
            end_frame=j0.end_frame,
            target_frames=j0.target_frames,
            render_frames=j0.render_frames,
            trim_start_frame=0,
            trim_frame_count=j0.target_frames,
            fps_num=j0.fps_num,
            fps_den=j0.fps_den,
            width=j0.width,
            height=j0.height,
            performance_mode="singing",
            audio_lock_mode="latent_mask",
            continuity_mode="independent",
            variant_id=j0.variant_id,
            accelerator_id=j0.accelerator_id,
            seed=999,
            prompt_text=j0.prompt_text,
            prompt_sha256=j0.prompt_sha256,
            compiler_version=j0.compiler_version,
            reference_manifest_json=[],
            status="PASSED",
            trimmed_video_path=j0.trimmed_video_path,
            trimmed_video_sha256=j0.trimmed_video_sha256,
            measured_frames=j0.target_frames,
        )
        db.add(j0_alt)
        db.flush()
        alt_id = j0_alt.id

    sel = client.post(
        f"/api/v1/mv/projects/{mv_id}/segments/{segs[0]['segment_key']}/select-candidate",
        json={"job_id": alt_id},
        headers=_LOCAL_HEADERS,
    )
    assert sel.status_code == 200, sel.text
    assert sel.json()["invalidated_dependant_job_ids"] == [job_ids[1]]
    with factory() as db:
        assert db.get(MVRenderJob, job_ids[1]).stale is True
        assert db.get(MVRenderJob, job_ids[2]).stale is False


# ---------------------------------------------------------------------------
# MEDIA-01: Real FFmpeg video-only concat + lossless/stream-copy/AAC master mux
# ---------------------------------------------------------------------------


def test_media01_lossless_stream_copy_and_aac_delivery_verification(tmp_path: Path):
    # 5.04s master (non-integer frames at 24fps: 5.04 * 24 = 120.96 -> ceil = 121 frames,
    # tail residual = 0.00167s < 1 frame)
    wav = _make_wav(tmp_path / "master.wav", sample_rate=48000, duration_s=5.04, freq=523.25)
    flac = _make_flac_from_wav(wav, tmp_path / "master.flac")
    flac_sha_before = hashlib.sha256(flac.read_bytes()).hexdigest()

    # Create two clips (one intentionally with H3 dummy audio to verify stripping!) totaling 121 frames
    c1 = _make_video_clip(tmp_path / "seg1.mp4", frames=60, color="navy", with_audio=True)
    c2 = _make_video_clip(tmp_path / "seg2.mp4", frames=61, color="crimson", with_audio=False)
    vo_path = tmp_path / "video_only.mp4"

    concat = concat_mv_video_segments(
        [
            MVAssemblySegmentInput("seg-01", 1, "j1", c1, 60, hashlib.sha256(c1.read_bytes()).hexdigest()),
            MVAssemblySegmentInput("seg-02", 2, "j2", c2, 61, hashlib.sha256(c2.read_bytes()).hexdigest()),
        ],
        vo_path,
        width=640,
        height=384,
        fps_num=24,
        fps_den=1,
    )
    assert concat["frames"] == 121

    # 1. stream_copy on FLAC -> MKV with exact bit-for-bit PCM match
    r_copy = mux_mv_with_master(
        video_only_path=vo_path,
        video_only_sha256=concat["sha256"],
        expected_video_frames=121,
        master_path=flac,
        expected_master_sha256=flac_sha_before,  # the hash frozen with the master's record
        output_dir=tmp_path / "out",
        output_stem="mv_copy",
        delivery_profile="stream_copy",
    )
    assert r_copy.container == "matroska"
    assert r_copy.audio_stream_copied is True
    assert r_copy.pcm_verified is True
    assert r_copy.measured_video_frames == 121
    assert abs(r_copy.duration_delta_s) < (1.0 / 24.0) + 1e-6
    assert r_copy.master_sha256_before == flac_sha_before
    assert r_copy.master_sha256_after == flac_sha_before

    # 2. lossless_master on WAV -> MKV/FLAC with exact PCM match
    r_lossless = mux_mv_with_master(
        video_only_path=vo_path,
        video_only_sha256=concat["sha256"],
        expected_video_frames=121,
        master_path=wav,
        expected_master_sha256=hashlib.sha256(wav.read_bytes()).hexdigest(),
        output_dir=tmp_path / "out",
        output_stem="mv_lossless",
        delivery_profile="lossless_master",
    )
    assert r_lossless.audio_codec == "flac"
    assert r_lossless.pcm_verified is True
    assert r_lossless.measured_video_frames == 121

    # 3. high_quality_aac -> MP4/AAC explicitly flagged lossy
    r_aac = mux_mv_with_master(
        video_only_path=vo_path,
        video_only_sha256=concat["sha256"],
        expected_video_frames=121,
        master_path=flac,
        expected_master_sha256=flac_sha_before,  # the hash frozen with the master's record
        output_dir=tmp_path / "out",
        output_stem="mv_aac",
        delivery_profile="high_quality_aac",
    )
    assert r_aac.container == "mp4"
    assert r_aac.audio_codec == "aac"
    assert r_aac.is_lossy_delivery is True
    assert r_aac.measured_video_frames == 121
    assert hashlib.sha256(flac.read_bytes()).hexdigest() == flac_sha_before


def test_mv_project_locks_release_and_deletion_cleanup(tmp_path: Path):
    from shine.mv.models import MVProductionRun
    from shine.project_deletion import delete_project, project_locks, release_project_locks

    client, settings = _make_app(tmp_path)
    factory = client.app.state.session_factory

    wav = _make_wav(tmp_path / "song.wav", duration_s=4.0)
    png = _make_png(tmp_path / "singer.png")
    proj_resp = client.post("/api/v1/platform/mv-projects", json={"title": "MV Delete Test"}, headers=_LOCAL_HEADERS)
    assert proj_resp.status_code == 201, proj_resp.text
    pid = proj_resp.json()["id"]

    m_res = client.post(
        f"/api/v1/mv/projects/{pid}/master",
        files={"file": ("song.wav", wav.read_bytes(), "audio/wav")},
        headers=_LOCAL_HEADERS,
    )
    assert m_res.status_code == 201, m_res.text
    ov = m_res.json()["overview"]
    ref = client.post(
        f"/api/v1/mv/projects/{pid}/references",
        data={"role": "subject", "name": "Singer"},
        files={"file": ("singer.png", png.read_bytes(), "image/png")},
        headers=_LOCAL_HEADERS,
    ).json()
    segs = ov["timeline"]["segments"]
    for s in segs:
        s["prompt_text"] = "<Picture 1> sings."
        s["reference_bindings"] = [{"source": "asset", "asset_id": ref["id"], "role": "subject", "name": "Singer"}]
    assert (
        client.put(
            f"/api/v1/mv/projects/{pid}/timeline",
            json={"expected_revision_no": ov["timeline"]["revision_no"], "segments": segs},
            headers=_LOCAL_HEADERS,
        ).status_code
        == 200
    )
    run_res = client.post(
        f"/api/v1/mv/projects/{pid}/runs", json={"scope_kind": "all"}, headers=_LOCAL_HEADERS
    )
    assert run_res.status_code == 201, run_res.text
    run_id = run_res.json()["run_id"]

    # Simulate RUNNING state -> project_locks reports MV_PRODUCTION_IN_FLIGHT
    with factory.begin() as db:
        run = db.get(MVProductionRun, run_id)
        assert run is not None
        run.status = "RUNNING"
        run.worker_id = "w-test"
    with factory() as db:
        codes = {b["code"] for b in project_locks(db, pid)}
        assert "MV_PRODUCTION_IN_FLIGHT" in codes

    # release_project_locks settles MV run/jobs cleanly
    rel = release_project_locks(factory, pid, actor="test", reason="TEST_UNLOCK")
    assert rel["counts"]["mv_items"] >= 1
    with factory() as db:
        codes_after = {b["code"] for b in project_locks(db, pid)}
        assert "MV_PRODUCTION_IN_FLIGHT" not in codes_after

    # delete_project cascades MV rows and deletes data_dir/mv/<project_id>
    mv_dir = settings.data_dir / "mv" / pid
    assert mv_dir.is_dir()
    res = delete_project(factory, pid, actor="test", root=settings.data_dir, data_dir=settings.data_dir)
    assert res["deleted"] is True
    assert not mv_dir.exists()

