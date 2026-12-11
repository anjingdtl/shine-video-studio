"""Delivery assembly: an edit decision list becomes a real, traceable reel.

These tests use synthetic test-pattern media. They never use or assert on
character, location or prop master assets.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from shine.models import Job, JobAttempt, MediaArtifact, QualityGate
from tests.conftest import create_project, create_shot, freeze_style, make_test_video_bytes


def test_open_video_folder_only_opens_registered_local_video_directory(api, monkeypatch):
    client, factory, settings = api
    project = create_project(client, "目录入口")
    relative = "artifacts/测试 项目/video.mp4"
    path = settings.data_dir / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"fixture")
    with factory.begin() as db:
        artifact = MediaArtifact(project_id=project, artifact_kind="delivery", storage_path=relative,
                                 sha256=hashlib.sha256(b"fixture").hexdigest(),
                                 byte_size=7, content_type="video/mp4")
        db.add(artifact)
        db.flush()
        artifact_id = artifact.id
    from shine.foundation import folder_reveal

    opened: list[tuple[list[str], object]] = []
    # Keep pathlib and pytest on the host OS while emulating Explorer locally.
    monkeypatch.setattr(folder_reveal, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        folder_reveal.subprocess,
        "STARTUPINFO",
        lambda: type("SI", (), {"dwFlags": 0, "wShowWindow": 0})(),
        raising=False,
    )
    monkeypatch.setattr(folder_reveal.subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(
        folder_reveal.subprocess,
        "Popen",
        lambda args, **kwargs: opened.append((args, kwargs.get("startupinfo"))),
    )
    endpoint = f"/api/v1/video-artifacts/{artifact_id}/open-folder"
    headers = {"X-Shine-Local-Action": "1"}

    assert client.post(endpoint, headers={**headers, "Origin": "https://other.example"}).status_code == 403
    assert client.post(endpoint, headers=headers).status_code == 204
    assert len(opened) == 1
    args, startupinfo = opened[0]
    assert args[1:] == ["/select,", str(path.resolve())]
    assert startupinfo.dwFlags & 1
    assert startupinfo.wShowWindow == 1

    path.unlink()
    assert client.post(endpoint, headers=headers).status_code == 404
    assert len(opened) == 1


def _ffprobe(path, settings) -> dict:
    executable = shutil.which(settings.ffprobe_path)
    if not executable:
        pytest.skip("FFprobe is not installed")
    completed = subprocess.run(
        [
            executable,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    return json.loads(completed.stdout.decode("utf-8") or "{}")


def _seed_passed_job(session_factory, settings, project_id, shot_id, style_id, *, duration_s=2.0):
    """Create a passed job with a real artifact and a real technical QC report."""
    content = make_test_video_bytes(duration_s=duration_s, width=320, height=240, with_audio=True)
    digest = hashlib.sha256(content).hexdigest()
    relative = f"artifacts/{project_id}/delivery-test/{digest}.mp4"
    target = settings.data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    session = session_factory()
    try:
        job = Job(
            project_id=project_id,
            shot_id=shot_id,
            shot_revision=1,
            style_version_id=style_id,
            request={},
            idempotency_key=uuid4().hex,
            status="PASSED",
            quality_verification="real",
            provider="comfyui",
            generation_mode="Ref2VA",
        )
        session.add(job)
        session.flush()
        attempt = JobAttempt(
            job_id=job.id,
            attempt_no=1,
            request_fingerprint=digest,
            status="COMPLETED",
            lease_owner="test-worker",
            lease_expires_at=job.created_at,
            output_path=relative,
            output_sha256=digest,
            output_bytes=len(content),
        )
        session.add(attempt)
        session.flush()
        artifact = MediaArtifact(
            project_id=project_id,
            job_id=job.id,
            attempt_id=attempt.id,
            artifact_kind="video",
            storage_path=relative,
            sha256=digest,
            byte_size=len(content),
            content_type="video/mp4",
            is_mock=False,
        )
        session.add(artifact)
        session.flush()
        job.artifact_id = artifact.id
        for name in ("semantic", "audio", "style", "final"):
            session.add(
                QualityGate(
                    job_id=job.id,
                    attempt_id=attempt.id,
                    artifact_id=artifact.id,
                    gate_name=name,
                    status="passed",
                    is_mock=False,
                )
            )
        session.add(
            QualityGate(
                job_id=job.id,
                attempt_id=attempt.id,
                artifact_id=artifact.id,
                gate_name="technical",
                status="passed",
                required=True,
                is_mock=False,
                model="ffprobe",
                coverage="covered",
                evidence={"tool": "ffprobe", "result": "passed"},
            )
        )
        session.commit()
        return job.id, attempt.id, artifact.id, relative, digest
    finally:
        session.close()


def test_delivery_assembles_a_playable_reel(studio):
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付测试")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, relative, digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"]
    )

    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.5,
                    "transition": "CUT",
                    "reason": "keep the first move",
                }
            ],
            "fps": 24.0,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["duration_s"] == pytest.approx(1.5, abs=0.25)
    assert body["width"] == 320 and body["height"] == 240
    assert body["review_state"] == "all_passed"

    # The reel is a real, decodable file with exactly one video and one audio stream.
    reel = settings.data_dir / body["storage_path"]
    assert reel.is_file()
    probe = _ffprobe(reel, settings)
    kinds = [stream["codec_type"] for stream in probe.get("streams", [])]
    assert kinds.count("video") == 1
    assert kinds.count("audio") == 1

    # Every segment is traceable to the artifact it came from.
    assert body["clips"][0]["artifact_id"] == artifact_id
    assert body["clips"][0]["source_job_status"] == "PASSED"

    # The source artifact is untouched.
    source = settings.data_dir / relative
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest

    # The delivery is listed and downloadable.
    listing = client.get(f"/api/v1/projects/{project}/deliveries").json()
    assert [row["artifact_id"] for row in listing] == [body["artifact_id"]]
    media = client.get(f"/api/v1/deliveries/{body['artifact_id']}/media")
    assert media.status_code == 200
    assert media.content == reel.read_bytes()

    events = client.get(f"/api/v1/projects/{project}/events?limit=200").json()["items"]
    assert any(event["event_type"] == "DELIVERY_ASSEMBLED" for event in events)


def test_delivery_burns_subtitles_with_a_windows_safe_filter_path(studio):
    """字幕烧录：ASS 文本落盘+filtergraph 转义，Windows 盘符/反斜杠不再炸滤镜。"""
    client, factory, tmp_path, settings = studio
    project = create_project(client, "字幕烧录")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, relative, digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"]
    )
    saved = client.post(f"/api/v1/projects/{project}/subtitles", headers={"X-Shine-Local-Action": "1"},
                        json={"cues": [{"index": 1, "start_s": 0.2, "end_s": 1.2, "text": "殿下，醒醒……"}]})
    assert saved.status_code == 201, saved.text
    rev = saved.json()["revision"]
    assert client.post(f"/api/v1/projects/{project}/subtitles/{rev}/approve",
                       headers={"X-Shine-Local-Action": "1"}).status_code == 200

    response = client.post(f"/api/v1/projects/{project}/deliveries", json={
        "schema_version": "1.1",
        "clips": [{"job_id": job_id, "attempt_id": attempt_id, "artifact_id": artifact_id,
                   "in_s": 0.0, "out_s": 1.5, "transition": "CUT", "reason": "burn"}],
        "fps": 24.0, "subtitle_revision": rev,
    })
    assert response.status_code == 201, response.text
    body = response.json()
    reel = settings.data_dir / body["storage_path"]
    assert reel.is_file()
    kinds = [s["codec_type"] for s in _ffprobe(reel, settings).get("streams", [])]
    assert kinds.count("video") == 1 and kinds.count("audio") == 1
    with factory() as db:
        from shine.models import MediaArtifact
        artifact = db.get(MediaArtifact, body["artifact_id"])
        assert artifact.provenance.get("subtitles_composited") is True
        assert artifact.provenance.get("subtitles_sha256") == saved.json()["sha256"]


def test_delivery_refuses_a_source_without_a_passed_technical_gate(studio):
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付门禁")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, _relative, _digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"]
    )

    session = factory()
    try:
        gate = (
            session.query(QualityGate)
            .filter(QualityGate.attempt_id == attempt_id, QualityGate.gate_name == "technical")
            .one()
        )
        gate.status = "failed"
        session.commit()
    finally:
        session.close()

    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.0,
                    "transition": "CUT",
                    "reason": "gated",
                }
            ],
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "DELIVERY_SOURCE_TECHNICAL_GATE_NOT_PASSED"


def test_delivery_refuses_a_tampered_source_file(studio):
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付防篡改")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, relative, _digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"]
    )

    (settings.data_dir / relative).write_bytes(b"not the recorded media")

    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.0,
                    "transition": "CUT",
                    "reason": "tampered",
                }
            ],
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "DELIVERY_SOURCE_FILE_HASH_MISMATCH"


def test_delivery_refuses_a_clip_outside_the_source_duration(studio):
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付越界")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, _relative, _digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"], duration_s=1.0
    )

    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 30.0,
                    "transition": "CUT",
                    "reason": "beyond the source",
                }
            ],
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "DELIVERY_CLIP_OUTSIDE_SOURCE_DURATION"


def test_delivery_refuses_an_artifact_from_another_project(studio):
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付跨项目")
    other = create_project(client, "另一个项目")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, _relative, _digest = _seed_passed_job(
        factory, settings, other, shot["id"], style["id"]
    )

    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.0,
                    "transition": "CUT",
                    "reason": "cross project",
                }
            ],
        },
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "DELIVERY_SOURCE_ARTIFACT_NOT_FOUND"


def test_delivery_keeps_a_single_audio_track_across_clips(studio):
    """Two clips must produce one audio stream, never a duplicated or missing track."""
    client, factory, tmp_path, settings = studio
    project = create_project(client, "交付音轨")
    style = freeze_style(client, project)
    shot_a = create_shot(client, project, style["id"])
    shot_b = create_shot(client, project, style["id"])
    first = _seed_passed_job(factory, settings, project, shot_a["id"], style["id"])
    second = _seed_passed_job(factory, settings, project, shot_b["id"], style["id"])

    clips = [
        {
            "job_id": job_id,
            "attempt_id": attempt_id,
            "artifact_id": artifact_id,
            "in_s": 0.0,
            "out_s": 1.0,
            "transition": "CUT",
            "reason": f"segment {index}",
        }
        for index, (job_id, attempt_id, artifact_id, _r, _d) in enumerate([first, second])
    ]
    response = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={"schema_version": "1.1", "clips": clips, "fps": 24.0},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["duration_s"] == pytest.approx(2.0, abs=0.4)
    probe = _ffprobe(settings.data_dir / body["storage_path"], settings)
    kinds = [stream["codec_type"] for stream in probe.get("streams", [])]
    assert kinds.count("video") == 1
    assert kinds.count("audio") == 1


@pytest.mark.parametrize(
    "case,detail",
    [
        ("mock", "DELIVERY_SOURCE_NOT_REAL_VIDEO"),
        ("revision", "DELIVERY_SOURCE_REVISION_IS_NOT_CURRENT"),
        ("latest_failure", "DELIVERY_SOURCE_TECHNICAL_GATE_NOT_PASSED"),
    ],
)
def test_delivery_rejects_mock_stale_revision_and_newer_failure(studio, case, detail):
    from datetime import timedelta

    from shine.media.assembly import DeliveryAssembler, DeliveryClip, DeliveryError
    from shine.models import Shot, utcnow

    client, factory, _, settings = studio
    project = create_project(client)
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job, attempt, artifact, _, _ = _seed_passed_job(factory, settings, project, shot["id"], style["id"])
    with factory.begin() as db:
        if case == "mock":
            db.get(MediaArtifact, artifact).is_mock = True
        elif case == "revision":
            db.get(Shot, shot["id"]).revision += 1
        else:
            db.add(
                QualityGate(
                    job_id=job,
                    attempt_id=attempt,
                    artifact_id=artifact,
                    gate_name="technical",
                    status="failed",
                    is_mock=False,
                    created_at=utcnow() + timedelta(seconds=1),
                )
            )
    with factory() as db:
        assembler = DeliveryAssembler(asset_root=settings.data_dir)
        with pytest.raises(DeliveryError) as caught:
            assembler._resolve(db, project, DeliveryClip(job, attempt, artifact, 0, 1))
        assert caught.value.detail == detail


@pytest.mark.parametrize("case", ["missing", "mock", "failed"])
def test_delivery_review_complete_requires_all_five_real_gates(studio, case):
    from shine.media.assembly import DeliveryAssembler, DeliveryClip

    client, factory, _, settings = studio
    project = create_project(client)
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job, attempt, artifact, _, _ = _seed_passed_job(factory, settings, project, shot["id"], style["id"])
    assembler = DeliveryAssembler(asset_root=settings.data_dir)
    clip = DeliveryClip(job, attempt, artifact, 0, 1)
    with factory.begin() as db:
        assert assembler._review_complete(db, clip)
        gate = db.query(QualityGate).filter_by(attempt_id=attempt, gate_name="final").one()
        if case == "missing":
            db.delete(gate)
        elif case == "mock":
            gate.is_mock = True
        else:
            gate.status = "failed"
    with factory() as db:
        assert not assembler._review_complete(db, clip)


def test_delivery_media_refuses_tampered_file(studio):
    client, factory, _, settings = studio
    project = create_project(client)
    relative = f"artifacts/{project}/delivery/tampered.mp4"
    path = settings.data_dir / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"tampered")
    with factory.begin() as db:
        row = MediaArtifact(
            project_id=project,
            artifact_kind="delivery",
            storage_path=relative,
            sha256="0" * 64,
            byte_size=8,
            content_type="video/mp4",
            is_mock=False,
        )
        db.add(row)
        db.flush()
        artifact_id = row.id
    response = client.get(f"/api/v1/deliveries/{artifact_id}/media")
    assert response.status_code == 409
    assert response.json()["detail"] == "DELIVERY_FILE_HASH_MISMATCH"


def _make_mismatched_av_clip(tmp_path, name: str, *, frames: int, audio_dur_s: float, ffmpeg: str) -> bytes:
    """Synthetic H3-like 24fps video + 32kHz AAC audio with explicit A/V duration ratio."""
    v_only = tmp_path / f"{name}_v.mp4"
    a_only = tmp_path / f"{name}_a.m4a"
    muxed = tmp_path / f"{name}.mp4"
    subprocess.run(
        [
            ffmpeg, "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x192:rate=24",
            "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p",
            str(v_only),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            ffmpeg, "-nostdin", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=32000:duration={audio_dur_s:.6f}",
            "-c:a", "aac", "-ar", "32000", "-ac", "2",
            str(a_only),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [ffmpeg, "-nostdin", "-y", "-i", str(v_only), "-i", str(a_only), "-c", "copy", str(muxed)],
        check=True,
        capture_output=True,
    )
    return muxed.read_bytes()


def _assert_clean_24fps_reel(reel_path, *, expected_frames: int, ffmpeg: str, ffprobe: str) -> None:
    decode = subprocess.run(
        [ffmpeg, "-v", "error", "-xerror", "-threads", "1", "-i", str(reel_path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert decode.returncode == 0, decode.stderr
    assert decode.stderr.strip() == "", f"unexpected decode warning: {decode.stderr}"

    probe = subprocess.run(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            "-count_packets",
            "-show_entries", "stream=avg_frame_rate,nb_frames,nb_read_packets",
            "-of", "json", str(reel_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    v_stream = json.loads(probe.stdout)["streams"][0]
    assert v_stream["avg_frame_rate"] == "24/1"
    counted_frames = int(v_stream.get("nb_frames") or v_stream["nb_read_packets"])
    assert counted_frames == expected_frames

    for stream in ("v:0", "a:0"):
        pkts = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", stream,
                "-show_entries", "packet=dts", "-of", "csv=p=0", str(reel_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip().splitlines()
        dts_values = [int(line) for line in pkts if line.strip()]
        assert len(dts_values) >= 2
        assert all(dts_values[i] > dts_values[i - 1] for i in range(1, len(dts_values))), (
            f"non-monotonic DTS in {stream}"
        )


def _seed_passed_job_bytes(session_factory, settings, project_id, shot_id, style_id, content: bytes):
    digest = hashlib.sha256(content).hexdigest()
    relative = f"artifacts/{project_id}/delivery-seam/{digest}.mp4"
    target = settings.data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    with session_factory.begin() as db:
        job = Job(
            project_id=project_id,
            shot_id=shot_id,
            shot_revision=1,
            style_version_id=style_id,
            request={},
            idempotency_key=uuid4().hex,
            status="PASSED",
            quality_verification="real",
            provider="comfyui",
            generation_mode="Ref2VA",
        )
        db.add(job)
        db.flush()
        attempt = JobAttempt(
            job_id=job.id,
            attempt_no=1,
            request_fingerprint=digest,
            status="COMPLETED",
            lease_owner="test-worker",
            lease_expires_at=job.created_at,
            output_path=relative,
            output_sha256=digest,
            output_bytes=len(content),
        )
        db.add(attempt)
        db.flush()
        artifact = MediaArtifact(
            project_id=project_id,
            job_id=job.id,
            attempt_id=attempt.id,
            artifact_kind="video",
            storage_path=relative,
            sha256=digest,
            byte_size=len(content),
            content_type="video/mp4",
            is_mock=False,
        )
        db.add(artifact)
        db.flush()
        for gate_name in ("technical", "semantic", "audio", "style", "final"):
            db.add(
                QualityGate(
                    job_id=job.id,
                    attempt_id=attempt.id,
                    artifact_id=artifact.id,
                    gate_name=gate_name,
                    status="passed",
                    is_mock=False,
                )
            )
        job.artifact_id = artifact.id
        return job.id, attempt.id, artifact.id, relative, digest


@pytest.mark.parametrize(
    ("frames", "audio_dur_s", "page_size"),
    [
        # 107f / 4.458s previously triggered mvhd/elst rounding down to 4458ms -> 107 >= 107 DTS collision
        (107, 4.458, 100),
        # 107f / 4.479s matches H3 longer-audio ratio -> previously produced 986112/41215 avg_frame_rate
        (107, 4.479, 2),
        # 104f / 4.333s previously triggered 104 >= 104 DTS collision and 479232/19967 avg_frame_rate
        (104, 4.333, 100),
    ],
)
def test_delivery_assembler_keeps_monotonic_seam_dts_and_exact_24fps(
    studio, tmp_path, frames, audio_dur_s, page_size
):
    from shine.media.assembly import DeliveryAssembler, DeliveryClip
    from shine.media.probe import probe_file

    client, factory, _, settings = studio
    ffmpeg = shutil.which(settings.ffmpeg_path)
    ffprobe = shutil.which(settings.ffprobe_path)
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg/FFprobe not installed")

    project = create_project(client)
    style = freeze_style(client, project)
    raw = _make_mismatched_av_clip(tmp_path, f"f{frames}_{int(audio_dur_s * 1000)}", frames=frames,
                                   audio_dur_s=audio_dur_s, ffmpeg=ffmpeg)
    clips: list[DeliveryClip] = []
    for idx in range(3):
        shot = create_shot(client, project, style["id"], title=f"Shot {idx + 1}")
        job_id, attempt_id, artifact_id, rel, _sha = _seed_passed_job_bytes(
            factory, settings, project, shot["id"], style["id"], raw
        )
        probed = probe_file(settings.data_dir / rel, ffprobe_path=ffprobe, ffmpeg_path=ffmpeg)
        assert probed.duration_s is not None
        clips.append(DeliveryClip(job_id, attempt_id, artifact_id, 0.0, probed.duration_s))

    assembler = DeliveryAssembler(asset_root=settings.data_dir, ffmpeg_path=ffmpeg, ffprobe_path=ffprobe)
    with factory.begin() as db:
        result = assembler.assemble(db, project, clips, fps=24.0, width=320, height=192, page_size=page_size)
        reel_path = settings.data_dir / result.artifact.storage_path

    _assert_clean_24fps_reel(reel_path, expected_frames=frames * 3, ffmpeg=ffmpeg, ffprobe=ffprobe)


def test_manual4_assembler_keeps_monotonic_seam_dts_and_exact_24fps(tmp_path):
    from shine.manual4.delivery.assembler import M4ClipSpec, assemble_m4_episode_reel
    from shine.manual4.materials.probe import probe_file

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg/FFprobe not installed")

    raw = _make_mismatched_av_clip(tmp_path, "m4_107_short", frames=107, audio_dur_s=4.458, ffmpeg=ffmpeg)
    digest = hashlib.sha256(raw).hexdigest()
    m4_root = tmp_path / "m4"
    rel = "projects/p1/clips/shot.mp4"
    clip_path = m4_root / rel
    clip_path.parent.mkdir(parents=True, exist_ok=True)
    clip_path.write_bytes(raw)
    probed = probe_file(clip_path, ffprobe_path=ffprobe, ffmpeg_path=ffmpeg)
    assert probed.duration_s is not None

    clips = [
        M4ClipSpec(
            shot_id=f"s{i}",
            shot_code=f"S{i}",
            job_id=f"j{i}",
            storage_path=rel,
            expected_sha256=digest,
            in_s=0.0,
            out_s=probed.duration_s,
            target_width=320,
            target_height=192,
        )
        for i in range(3)
    ]
    out = assemble_m4_episode_reel(
        m4_root, "p1", clips, out_filename="ep01.mp4", fps=24.0, ffmpeg_path=ffmpeg, ffprobe_path=ffprobe
    )
    _assert_clean_24fps_reel(m4_root / out["storage_path"], expected_frames=321, ffmpeg=ffmpeg, ffprobe=ffprobe)


def test_delivery_default_lossless_mkv_and_optional_prores_mov_single_pass_subtitles(studio, monkeypatch):
    """Default delivery is bit-exact lossless MKV; ProRes MOV is optional; subtitle burn never double-encodes."""
    from shine.media.assembly import DeliveryAssembler

    client, factory, _tmp_path, settings = studio
    ffmpeg = shutil.which(settings.ffmpeg_path)
    ffprobe = shutil.which(settings.ffprobe_path)
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg/FFprobe not installed")

    project = create_project(client, "无损交付校验")
    style = freeze_style(client, project)
    shot = create_shot(client, project, style["id"])
    job_id, attempt_id, artifact_id, relative, _digest = _seed_passed_job(
        factory, settings, project, shot["id"], style["id"], duration_s=1.0
    )

    # 1. Default format -> lossless MKV (H.264 CRF 0 + FLAC), mathematically lossless video (PSNR = inf)
    resp_mkv = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.0,
                    "transition": "CUT",
                    "reason": "lossless default",
                }
            ],
            "fps": 24.0,
        },
    )
    assert resp_mkv.status_code == 201, resp_mkv.text
    mkv_body = resp_mkv.json()
    assert mkv_body["delivery_format"] == "lossless_mkv"
    assert mkv_body["content_type"] == "video/x-matroska"
    assert mkv_body["storage_path"].endswith(".mkv")
    mkv_path = settings.data_dir / mkv_body["storage_path"]
    mkv_probe = _ffprobe(mkv_path, settings)
    assert "matroska" in mkv_probe["format"]["format_name"]
    v_mkv = next(s for s in mkv_probe["streams"] if s["codec_type"] == "video")
    a_mkv = next(s for s in mkv_probe["streams"] if s["codec_type"] == "audio")
    assert v_mkv["codec_name"] == "h264"
    assert a_mkv["codec_name"] == "flac"

    # Measure PSNR frame-by-frame against the source clip -> must be infinite (zero pixel distortion).
    psnr = subprocess.run(
        [
            ffmpeg, "-nostdin", "-i", str(mkv_path), "-i", str(settings.data_dir / relative),
            "-lavfi", "[0:v]settb=1/24,setpts=N[a];[1:v]settb=1/24,setpts=N[b];[a][b]psnr", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert "average:inf" in psnr.stderr, psnr.stderr

    # 2. Optional ProRes 422 HQ MOV with burned subtitles -> ProRes encoder invoked EXACTLY ONCE.
    saved = client.post(
        f"/api/v1/projects/{project}/subtitles",
        headers={"X-Shine-Local-Action": "1"},
        json={"cues": [{"index": 1, "start_s": 0.1, "end_s": 0.9, "text": "单次压制校验"}]},
    )
    assert saved.status_code == 201, saved.text
    rev = saved.json()["revision"]
    assert client.post(
        f"/api/v1/projects/{project}/subtitles/{rev}/approve",
        headers={"X-Shine-Local-Action": "1"},
    ).status_code == 200

    recorded_cmds: list[list[str]] = []
    orig_run = DeliveryAssembler._run

    def spy_run(self, command, cwd=None):
        recorded_cmds.append(list(command))
        return orig_run(self, command, cwd=cwd)

    monkeypatch.setattr(DeliveryAssembler, "_run", spy_run)

    resp_mov = client.post(
        f"/api/v1/projects/{project}/deliveries",
        json={
            "schema_version": "1.1",
            "clips": [
                {
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "artifact_id": artifact_id,
                    "in_s": 0.0,
                    "out_s": 1.0,
                    "transition": "CUT",
                    "reason": "prores master with subtitles",
                }
            ],
            "fps": 24.0,
            "delivery_format": "prores_mov",
            "subtitle_revision": rev,
        },
    )
    assert resp_mov.status_code == 201, resp_mov.text
    mov_body = resp_mov.json()
    assert mov_body["delivery_format"] == "prores_mov"
    assert mov_body["content_type"] == "video/quicktime"
    assert mov_body["storage_path"].endswith(".mov")
    mov_path = settings.data_dir / mov_body["storage_path"]
    mov_probe = _ffprobe(mov_path, settings)
    v_mov = next(s for s in mov_probe["streams"] if s["codec_type"] == "video")
    a_mov = next(s for s in mov_probe["streams"] if s["codec_type"] == "audio")
    assert v_mov["codec_name"] == "prores"
    assert a_mov["codec_name"] == "pcm_s24le"

    # ProRes encoding must occur exactly once (during final subtitle burn), never twice.
    prores_runs = [cmd for cmd in recorded_cmds if "prores_ks" in cmd]
    assert len(prores_runs) == 1, f"expected 1 prores_ks pass, got {len(prores_runs)}: {recorded_cmds}"
    # Normalization pass must be lossless (-crf 0), never lossy (-crf 18).
    assert any("-crf" in cmd and "0" in cmd for cmd in recorded_cmds)
    assert not any("-crf" in cmd and "18" in cmd for cmd in recorded_cmds)
