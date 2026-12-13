"""The RelayVSR X2 post-production stage: honest blocker, full chain, contract.

Covers the WP5/WP6 contract:

* when the renderer lacks the native core nodes, an item fails with
  the named blocker and NOTHING is submitted - never a mocked pass;
* with the backend monkeypatched available and a fake renderer speaking the
  official node contract, one item runs the whole chain: upload → intent
  persisted before submit → prompt id recorded → download → lossless audio
  mux → 2x/fps/duration contract → new artifact stored, source untouched;
* an output that is not exactly 2x is a named NEEDS_REVIEW, never a quiet
  1.5x delivery;
* enqueue is idempotent per (project, job, stage), and the episode delivery
  waits while items are unfinished;
* the EDL artifact lookup only returns an upscale artifact whose recorded
  digest really matches the stored artifact row.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from shine.comfy.client import ComfyUIClient
from shine.comfyops.relay_stage import (
    enqueue_relay_items_for_episode,
    episode_relay_items_unfinished,
    relay_artifact_for_job,
    run_pending_relay_items,
)
from shine.comfyops.relayvsr import mux_source_audio
from shine.models import AuditEvent, Job, MediaArtifact, RelayUpscaleItem
from tests.conftest import (
    create_job,
    create_project,
    create_referenced_shot,
    ffmpeg_executable,
    freeze_style,
    make_studio,
    make_test_video_bytes,
    register_workflow_profile,
)
from tests.test_comfy_recovery import fake_comfy, worker_settings  # noqa: F401

pytestmark = pytest.mark.full


def test_relay_mux_keeps_trailing_audio_when_video_ends_first(tmp_path):
    ffmpeg = ffmpeg_executable()
    if not ffmpeg:
        pytest.skip("FFmpeg is required")
    source = tmp_path / "source.mp4"
    frames = tmp_path / "upscaled.mp4"
    output = tmp_path / "muxed.mp4"
    source.write_bytes(make_test_video_bytes(duration_s=1.0, width=96, height=64))
    frames.write_bytes(make_test_video_bytes(duration_s=0.94, width=192, height=128, with_audio=False))

    assert mux_source_audio(frames, source, output, ffmpeg=ffmpeg) == []

    def audio_hash(path):
        return subprocess.check_output([
            ffmpeg, "-loglevel", "error", "-i", str(path), "-map", "0:a:0", "-c:a", "copy",
            "-f", "hash", "-hash", "sha256", "-",
        ])

    assert audio_hash(output) == audio_hash(source)


class _EpisodeStub:
    def __init__(self, shot_ids):
        self.shot_ids = shot_ids


class _RunStub:
    def __init__(self, project_id, run_id):
        self.project_id = project_id
        self.id = run_id


def _relay_object_info() -> dict:
    info = {name: {"input": {"required": {}, "optional": {}}} for name in (
        "Note", "Reroute", "UNETLoader", "VAELoader",
        "BasicScheduler", "BasicGuider", "RandomNoise", "KSamplerSelect",
        "SamplerCustomAdvanced", "CreateVideo", "SaveVideo",
    )}
    info["LoadVideo"] = {"input": {"required": {"file": []}}, "output": ["VIDEO"]}
    info["GetVideoComponents"] = {"input": {"required": {"video": []}}, "output": ["IMAGE"]}
    info["RelayVSRConditioning"] = {"input": {"required": {"model": [], "images": []}, "optional": {}}}
    info["VSRDecode"] = {"input": {"required": {"vae": [], "samples": [], "images": [], "detail": []}, "optional": {}}}
    return info


@pytest.fixture
def studio(tmp_path):
    app, factory, settings = make_studio(tmp_path)
    with TestClient(app) as client:
        yield client, factory, settings
    app.state.engine.dispose()


def _passed_job_with_artifact(client, factory, settings) -> tuple[str, str, str, str]:
    """A passed job owning a real stored video artifact: (project, job, artifact, shot)."""
    from shine.media.artifacts import store_artifact

    project_id = create_project(client, title="超分舞台")
    style = freeze_style(client, project_id)
    shot = create_referenced_shot(client, project_id, style["id"], character="主角")
    profile = register_workflow_profile(client)
    job = create_job(client, project_id, shot["id"], provider="comfyui",
                     workflow_profile_id=profile["id"])
    video = make_test_video_bytes(duration_s=6, width=512, height=288)
    root = Path(settings.data_dir) / "assets"
    storage_path, digest, _size = store_artifact(root, project_id, job["id"], video, "video/mp4")
    with factory.begin() as db:
        row = db.get(Job, job["id"])
        row.status = "PASSED"
        artifact = MediaArtifact(
            project_id=project_id, job_id=job["id"],
            artifact_kind="video", storage_path=storage_path,
            sha256=digest, byte_size=len(video), content_type="video/mp4",
            is_mock=False, provenance={},
        )
        db.add(artifact)
        db.flush()
        row.artifact_id = artifact.id
        return project_id, job["id"], artifact.id, row.shot_id


def _enqueue_one(factory, project_id, job_id, shot_id) -> None:
    with factory.begin() as db:
        run = _RunStub(project_id, "run-1")
        episode = _EpisodeStub([shot_id])
        assert enqueue_relay_items_for_episode(
            db, run, episode, {shot_id: db.get(Job, job_id)}) == 1


def test_unavailable_backend_fails_the_item_by_name_without_submitting(studio, fake_comfy):  # noqa: F811
    """Weights are pinned, but the fake renderer lacks the RelayVSR core nodes:
    the item names the blocker and submits no prompt."""
    client, factory, settings = studio
    project_id, job_id, _artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)
    _enqueue_one(factory, project_id, job_id, shot_id)

    comfy = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    processed = run_pending_relay_items(
        factory, settings=worker_settings(settings), worker_id="relay-worker",
        comfy_client=comfy, asset_root=Path(settings.data_dir) / "assets")
    assert processed == 1
    assert fake_comfy.prompt_count == 0
    with factory() as db:
        item = db.scalar(select(RelayUpscaleItem))
        assert item.status == "NEEDS_REVIEW"
        assert item.error_code == "RELAYVSR_NODES_MISSING_IN_LIVE"
        assert item.prompt_id is None
        event = db.scalars(select(AuditEvent).where(
            AuditEvent.event_type == "RELAY_STAGE_BACKEND_UNAVAILABLE",
            AuditEvent.entity_id == item.id,
        )).one()
        assert event.payload == item.payload["last_error"]
        assert event.payload["blockers"][0]["code"] == item.error_code


def test_full_chain_with_available_backend(studio, fake_comfy, monkeypatch):  # noqa: F811
    """Upload → intent → submit → download → audio mux → 2x contract → artifact."""
    client, factory, settings = studio
    project_id, job_id, artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)
    _enqueue_one(factory, project_id, job_id, shot_id)

    monkeypatch.setattr(ComfyUIClient, "object_info", lambda self: _relay_object_info())
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6, width=1024, height=576)

    comfy = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    processed = run_pending_relay_items(
        factory, settings=worker_settings(settings), worker_id="relay-worker",
        comfy_client=comfy, asset_root=Path(settings.data_dir) / "assets")
    assert processed == 1

    with factory() as db:
        item = db.scalar(select(RelayUpscaleItem))
        assert item.status == "PASSED", (item.error_code, item.payload)
        assert item.prompt_id
        assert item.external_outcome == "SENT"
        assert item.intent_sha256
        assert item.output_width == 1024 and item.output_height == 576
        # The source artifact is untouched; a NEW artifact carries the bytes.
        assert item.output_artifact_id != artifact_id
        output = db.get(MediaArtifact, item.output_artifact_id)
        assert output.provenance["stage"] == "relayvsr_x2"
        assert output.provenance["source_sha256"] == item.source_sha256
        from shine.media.artifacts import safe_asset_path
        from shine.media.probe import probe_file

        path = safe_asset_path(Path(settings.data_dir) / "assets", output.storage_path)
        info = probe_file(path, ffprobe_path=settings.ffprobe_path or "ffprobe",
                          ffmpeg_path=settings.ffmpeg_path or "ffmpeg")
        assert (info.width, info.height) == (1024, 576)
        assert info.has_audio, "the source audio must survive the mux"


def test_not_exactly_2x_is_a_named_refusal(studio, fake_comfy, monkeypatch):  # noqa: F811
    client, factory, settings = studio
    project_id, job_id, _artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)
    _enqueue_one(factory, project_id, job_id, shot_id)

    monkeypatch.setattr(ComfyUIClient, "object_info", lambda self: _relay_object_info())
    # 1.5x: exactly the quiet substitution the contract forbids.
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6, width=768, height=432)

    comfy = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    processed = run_pending_relay_items(
        factory, settings=worker_settings(settings), worker_id="relay-worker",
        comfy_client=comfy, asset_root=Path(settings.data_dir) / "assets")
    assert processed == 1
    with factory() as db:
        item = db.scalar(select(RelayUpscaleItem))
        assert item.status == "NEEDS_REVIEW"
        assert item.error_code.startswith("RELAYVSR_OUTPUT_SIZE_MISMATCH")
        assert item.output_artifact_id is None


def test_enqueue_is_idempotent_and_delivery_waits(studio):
    client, factory, settings = studio
    project_id, job_id, _artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)

    with factory.begin() as db:
        run = _RunStub(project_id, "run-1")
        episode = _EpisodeStub([shot_id])
        first = enqueue_relay_items_for_episode(db, run, episode, {shot_id: db.get(Job, job_id)})
        second = enqueue_relay_items_for_episode(db, run, episode, {shot_id: db.get(Job, job_id)})
    assert (first, second) == (1, 0)
    with factory() as db:
        assert len(db.scalars(select(RelayUpscaleItem.id)).all()) == 1
        assert episode_relay_items_unfinished(db, "run-1", _EpisodeStub([shot_id])) == 1
        item = db.scalar(select(RelayUpscaleItem))
        item.status = "PASSED"
        db.commit()
        assert episode_relay_items_unfinished(db, "run-1", _EpisodeStub([shot_id])) == 0


def test_edl_prefers_a_fully_verified_upscale_artifact(studio):
    client, factory, settings = studio
    project_id, job_id, artifact_id, _shot_id = _passed_job_with_artifact(client, factory, settings)
    with factory.begin() as db:
        db.add(RelayUpscaleItem(
            project_id=project_id, run_id="run-1", job_id=job_id, shot_id=_shot_id,
            stage="relayvsr_x2", source_artifact_id=artifact_id,
            source_sha256="0" * 64, status="PASSED",
            output_artifact_id=artifact_id, output_sha256=None,
        ))
    with factory() as db:
        # output_sha256 None -> the identity check rejects it: a half-written
        # row must never leak into the delivery EDL.
        assert relay_artifact_for_job(db, job_id) is None
        item = db.scalar(select(RelayUpscaleItem))
        item.output_sha256 = db.get(MediaArtifact, artifact_id).sha256
        db.commit()
        assert relay_artifact_for_job(db, job_id).id == artifact_id


def test_failed_upscale_blocks_episode_and_never_silently_delivers_1x(studio):
    """勾选 2X 高清后，超分失败/待核对绝不得静默回退交付 1x 原片。"""
    from shine.comfyops.relay_stage import episode_relay_gate

    client, factory, settings = studio
    project_id, job_id, artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)
    _enqueue_one(factory, project_id, job_id, shot_id)

    with factory.begin() as db:
        item = db.scalar(select(RelayUpscaleItem))
        item.status = "NEEDS_REVIEW"
        item.error_code = "RELAYVSR_NODES_MISSING_IN_LIVE"

    with factory() as db:
        assert episode_relay_items_unfinished(db, "run-1", _EpisodeStub([shot_id])) == 0
        gate = episode_relay_gate(db, "run-1", _EpisodeStub([shot_id]), {shot_id: db.get(Job, job_id)})
        assert gate["ready"] is False
        assert gate["status"] == "BLOCKED"
        assert gate["code"] == "RELAYVSR_NODES_MISSING_IN_LIVE"


def test_relay_worker_starts_and_stops_managed_renderer_when_recipe_exists(studio, fake_comfy, monkeypatch):  # noqa: F811
    """comfy_client=None 且有 managed_recipe 时，RelayVSR 必须启动受管渲染器并在结束后释放。"""
    from shine.comfyops import image_renderer

    client, factory, settings = studio
    project_id, job_id, _artifact_id, shot_id = _passed_job_with_artifact(client, factory, settings)
    _enqueue_one(factory, project_id, job_id, shot_id)

    recipe_file = image_renderer.recipe_path(settings)
    recipe_file.parent.mkdir(parents=True, exist_ok=True)
    recipe_file.write_text('{"renderer": {"instance_id": "inst-relay"}}', encoding="utf-8")

    lifecycle = []
    monkeypatch.setattr(image_renderer, "load_image_recipe",
                        lambda _s: {"renderer": {"instance_id": "inst-relay", "port": 8188}})
    monkeypatch.setattr(image_renderer, "ensure_image_renderer",
                        lambda _f, _s, *, instance_id: lifecycle.append(("start", instance_id)) or {
                            "status": "RUNNING", "base_url": fake_comfy.base_url, "reused": False})
    monkeypatch.setattr(image_renderer, "stop_image_renderer",
                        lambda _f, _s, *, instance_id, actor: lifecycle.append(("stop", instance_id)) or {
                            "status": "STOPPED"})
    monkeypatch.setattr(ComfyUIClient, "object_info", lambda self: _relay_object_info())
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6, width=1024, height=576)

    processed = run_pending_relay_items(
        factory, settings=worker_settings(settings), worker_id="relay-worker",
        comfy_client=None, asset_root=Path(settings.data_dir) / "assets")
    assert processed == 1
    assert lifecycle == [("start", "inst-relay"), ("stop", "inst-relay")]
    with factory() as db:
        assert db.scalar(select(RelayUpscaleItem)).status == "PASSED"
