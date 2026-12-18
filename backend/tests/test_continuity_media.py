"""Continuity derivatives use real decoded media, never master assets."""

import hashlib
import shutil

import pytest

from shine.comfy.media import ComfyReferenceError
from shine.comfy.provider import ComfyUIRenderService
from shine.media.continuity import derive_continuity_media, load_continuity_reference, prepare_continuity_artifact
from shine.media.probe import probe_file
from shine.models import Job, MediaArtifact, Project, Shot
from shine.schemas import ContinuityMode, CreateJob, GenerationMode, RenderProvider, ShotSpec
from shine.services import make_render_request
from tests.conftest import make_test_video_bytes
from tests.test_director_long_form import _seed_passed_job, _studio


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_derives_frame_video_and_audio_from_verified_source(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(make_test_video_bytes(duration_s=4, width=64, height=64))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    frame = derive_continuity_media(source, digest, "last_frame")
    assert frame.content.startswith(b"\x89PNG\r\n\x1a\n")
    for mode, suffix, mime in [("video_reference", ".mp4", "video/mp4"), ("audio_reference", ".wav", "audio/wav")]:
        result = derive_continuity_media(source, digest, mode, start_s=1, end_s=3)
        target = tmp_path / (mode + suffix)
        target.write_bytes(result.content)
        info = probe_file(target)
        assert result.content_type == mime and result.source_sha256 == digest
        assert result.start_s == 1 and result.end_s == 3 and result.duration_s == 2
        assert 1.95 <= info.duration_s <= 2.1
        assert info.has_video if mode == "video_reference" else info.has_audio
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_HASH_MISMATCH"):
        derive_continuity_media(source, "0" * 64, "last_frame")
    with pytest.raises(ValueError, match="CONTINUITY_REFERENCE_WINDOW_INVALID"):
        derive_continuity_media(source, digest, "video_reference", start_s=0, end_s=1)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_absent_audio_is_not_silently_substituted(tmp_path):
    source = tmp_path / "silent.mp4"
    source.write_bytes(make_test_video_bytes(duration_s=4, width=64, height=64, with_audio=False))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_AUDIO_MISSING"):
        derive_continuity_media(source, digest, "audio_reference")


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_derivative_is_idempotent_and_source_invalidation_blocks_reuse(api):
    client, factory, settings = api
    studio = _studio(client, shots=1)
    job_id = _seed_passed_job(factory, settings, studio["project"], studio["shots"][0]["id"], studio["style"]["id"])
    artifact_id = prepare_continuity_artifact(factory, settings, studio["project"], job_id, "last_frame")
    assert prepare_continuity_artifact(factory, settings, studio["project"], job_id, "last_frame") == artifact_id
    with factory.begin() as db:
        artifact = db.get(MediaArtifact, artifact_id)
        assert artifact.artifact_kind == "continuity"
        assert artifact.provenance["source"]["job_id"] == job_id
        assert artifact.is_mock is False
        ref = load_continuity_reference(db, studio["project"], artifact_id, job_id, "last_frame")
        assert ref.sha256 == artifact.sha256
        with pytest.raises(ValueError, match="CONTINUITY_DERIVATIVE_INVALID"):
            load_continuity_reference(db, studio["project"], artifact_id, job_id, "audio_reference")
        db.get(Job, job_id).stale = True
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_NOT_VERIFIED"):
        prepare_continuity_artifact(factory, settings, studio["project"], job_id, "last_frame")


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_source_invalidated_during_extraction_is_not_recorded(api, monkeypatch):
    from sqlalchemy import select

    from shine.media import continuity

    client, factory, settings = api
    studio = _studio(client, shots=1)
    job_id = _seed_passed_job(factory, settings, studio["project"], studio["shots"][0]["id"], studio["style"]["id"])
    derive = continuity.derive_continuity_media

    def invalidate_after_read(*args, **kwargs):
        result = derive(*args, **kwargs)
        with factory.begin() as db:
            db.get(Job, job_id).stale = True
        return result

    monkeypatch.setattr(continuity, "derive_continuity_media", invalidate_after_read)
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_NOT_VERIFIED"):
        prepare_continuity_artifact(factory, settings, studio["project"], job_id, "last_frame")
    with factory() as db:
        assert not db.scalars(
            select(MediaArtifact).where(MediaArtifact.job_id == job_id, MediaArtifact.artifact_kind == "continuity")
        ).all()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_verified_mie_native_tail_reuses_the_same_continuity_derivative(api):
    from shine.comfy.latent_tail import TAIL_LATENT_FRAMES, TAIL_LATENT_ROWS
    from shine.media.continuity import LATENT_TAIL_MODE
    from shine.tela.mie_graph import MIE_TELA_PROTOCOL, TELA_HTTP_PROTOCOL
    from tests.mv_closeout_support import latent_tail_bytes

    client, factory, settings = api
    studio = _studio(client, shots=1)
    project_id = studio["project"]
    source_id = _seed_passed_job(factory, settings, project_id, studio["shots"][0]["id"], studio["style"]["id"])
    tail = latent_tail_bytes()
    digest = hashlib.sha256(tail).hexdigest()
    rel = f"continuity-tails/{source_id}/tail.latent"
    path = settings.data_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(tail)
    with factory.begin() as db:
        job = db.get(Job, source_id)
        job.provider = "tela"
        job.request = {**job.request, "tela_runtime": {"protocol": TELA_HTTP_PROTOCOL}, "tail_latent": True}
        job.tail_latent_path = rel
        job.tail_latent_sha256 = digest

    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_NOT_VERIFIED"):
        prepare_continuity_artifact(factory, settings, project_id, source_id, LATENT_TAIL_MODE)

    with factory.begin() as db:
        job = db.get(Job, source_id)
        job.request = {**job.request, "tela_runtime": {"protocol": MIE_TELA_PROTOCOL}}
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_NOT_VERIFIED"):
        prepare_continuity_artifact(factory, settings, project_id, source_id, "last_frame")

    artifact_id = prepare_continuity_artifact(factory, settings, project_id, source_id, LATENT_TAIL_MODE)
    assert prepare_continuity_artifact(factory, settings, project_id, source_id, LATENT_TAIL_MODE) == artifact_id
    with factory.begin() as db:
        ref = load_continuity_reference(db, project_id, artifact_id, source_id, LATENT_TAIL_MODE)
        assert ref.sha256 == digest
        assert (settings.data_dir / ref.storage_path).read_bytes() == tail
        assert ref.provenance["source"]["renderer_protocol"] == MIE_TELA_PROTOCOL
        assert ref.provenance["frames"] == TAIL_LATENT_FRAMES
        assert ref.provenance["rows"] == TAIL_LATENT_ROWS
        db.get(Job, source_id).tail_latent_sha256 = "0" * 64
    with factory() as db:
        with pytest.raises(ValueError, match="CONTINUITY_DERIVATIVE_INVALID"):
            load_continuity_reference(db, project_id, artifact_id, source_id, LATENT_TAIL_MODE)
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_TAIL_INVALID"):
        prepare_continuity_artifact(factory, settings, project_id, source_id, LATENT_TAIL_MODE)


class _RecordingClient:
    """Stands in for the renderer's upload endpoint and remembers what it was given."""

    def __init__(self):
        self.uploads: list[tuple[str, bytes, dict]] = []

    def upload_file(self, filename, content, **kwargs):
        self.uploads.append((filename, content, kwargs))
        return {"name": filename}


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_continued_request_holds_the_source_tail_and_keeps_master_bindings(api, monkeypatch):
    """A shot that continues the previous one holds that take's own tail: no picture, no extra slot."""
    import hashlib

    from fastapi import HTTPException

    import shine.strategy as shine_strategy
    from shine.comfy.latent_tail import TAIL_LATENT_FRAMES
    from shine.director.contracts import planned_seconds, request_shot_spec
    from shine.media.continuity import LATENT_TAIL_MODE
    from shine.strategy import DEFAULT_STRATEGY
    from tests.mv_closeout_support import latent_tail_bytes

    client, factory, settings = api
    monkeypatch.setattr(shine_strategy, "strategy_blockers", lambda *a, **kw: [])
    studio = _studio(client, shots=2)
    source_id = _seed_passed_job(factory, settings, studio["project"], studio["shots"][0]["id"], studio["style"]["id"])
    with factory() as db:
        shot = db.get(Shot, studio["shots"][1]["id"])
        plan = ShotSpec.model_validate(shot.spec)
        plan.continuity.mode = ContinuityMode.LAST_FRAME
        plan.continuity.previous_shot_id = db.get(Job, source_id).shot_id
        plan.continuity.previous_job_id = source_id
    body = CreateJob(
        shot_id=shot.id, provider=RenderProvider.COMFYUI,
        strategy=DEFAULT_STRATEGY.model_dump(mode="json"),
    )

    # A take rendered before tails were kept has none to hold, and its final frame is not drawn again.
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_TAIL_MISSING"):
        prepare_continuity_artifact(factory, settings, studio["project"], source_id, LATENT_TAIL_MODE)
    with factory() as db:
        with pytest.raises(HTTPException) as missing:
            make_render_request(
                db, db.get(Project, studio["project"]), db.get(Shot, shot.id), body, spec=plan,
            )
    assert missing.value.detail["code"] == "CONTINUITY_TAIL_REQUIRED"
    assert "上一镜" in missing.value.detail["message"]

    # The Worker stores a take's own tail beside its ledger row.
    tail = latent_tail_bytes()
    tail_sha256 = hashlib.sha256(tail).hexdigest()
    tail_relative = f"continuity-tails/{source_id}/tail.latent"
    target = settings.data_dir / tail_relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(tail)
    # A keyframe-mode take is sampled by another graph and keeps no tail either: said by name.
    with factory.begin() as db:
        job = db.get(Job, source_id)
        job.generation_mode = "FL2VA"
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_KEYFRAME_MODE"):
        prepare_continuity_artifact(factory, settings, studio["project"], source_id, LATENT_TAIL_MODE)
    with factory.begin() as db:
        job = db.get(Job, source_id)
        job.generation_mode = "Ref2VA"
        job.tail_latent_path = tail_relative
        job.tail_latent_sha256 = "0" * 64
    # A tail that is not the bytes the ledger names is refused, never trimmed to size.
    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_TAIL_INVALID"):
        prepare_continuity_artifact(factory, settings, studio["project"], source_id, LATENT_TAIL_MODE)
    with factory.begin() as db:
        db.get(Job, source_id).tail_latent_sha256 = tail_sha256

    derived_id = prepare_continuity_artifact(factory, settings, studio["project"], source_id, LATENT_TAIL_MODE)
    assert prepare_continuity_artifact(
        factory, settings, studio["project"], source_id, LATENT_TAIL_MODE,
    ) == derived_id

    with factory() as db:
        request, assets, _ = make_render_request(
            db, db.get(Project, studio["project"]), db.get(Shot, shot.id), body,
            spec=plan, continuity_artifact_id=derived_id,
        )
        # The held tail is not a picture: no label in the prompt and no reference slot taken.
        assert [ref for ref in request.reference_manifest if ref.role == "continuity_derivative"] == []
        assert len(request.reference_manifest) == len(db.get(Shot, shot.id).bindings)
        assert request.hold_latent == {
            "artifact_id": derived_id, "source_job_id": source_id,
            "sha256": tail_sha256, "frames": TAIL_LATENT_FRAMES,
        }
        # This shot is the last of its project, so nobody continues from it: it holds the source's
        # rows and saves none of its own.
        assert request.tail_latent is False
        assert request.generation_mode == GenerationMode.REF2VA
        assert request.mode_resolution["holds_tail_latent"] is True
        assert request.mode_resolution["blocked_code"] is None
        # The whole timeline sits behind the held tail; the story keeps its own length.  The
        # stored request also keeps the per-shot English style projection the compiler used, so
        # everything except that projection is the converted plan.
        model = request.shot_spec
        expected = request_shot_spec(plan)
        assert model.model_copy(update={"prompt_style": expected.prompt_style}) == expected
        assert model.continuity.held_tail_frames == TAIL_LATENT_FRAMES
        assert model.continuity.boundary_kind == "continuous"
        assert model.duration_target_s == round(plan.duration_target_s + TAIL_LATENT_FRAMES / 24, 3)
        assert request.expected_duration_s == model.duration_target_s
        assert planned_seconds(model) == planned_seconds(plan) == plan.duration_target_s
        assert plan.continuity.held_tail_frames is None  # the plan itself is never rewritten
        # The graph the request froze is the one with the held rows, and the form resolver
        # the Worker asks finds it again from the request's own facts.
        from shine.comfy.graph_compiler import resolve_frozen_graph_execution_form
        from shine.foundation.h3 import render_reference_counts, request_tail_inputs

        counts = render_reference_counts(request.reference_manifest)
        strategy_facts = {
            "variant_id": DEFAULT_STRATEGY.model_variant_id,
            "accelerator_id": DEFAULT_STRATEGY.accelerator_id,
        }
        assert resolve_frozen_graph_execution_form(
            request.workflow_profile_hash, image_count=counts["image_count"],
            audio_count=counts["audio_count"], video_count=counts["video_count"],
            **strategy_facts,
            **request_tail_inputs(
                tail_latent=request.tail_latent, hold_latent=True,
                duration_s=request.expected_duration_s,
            ),
        ) is not None
        assert resolve_frozen_graph_execution_form(
            request.workflow_profile_hash, image_count=counts["image_count"], **strategy_facts,
        ) is None

        # Right before it leaves the machine the tail is checked like any other reference, the
        # same way the Worker loads it: under its own identity, never as a manifest reference.
        held = load_continuity_reference(
            db, studio["project"], derived_id, source_id, LATENT_TAIL_MODE,
        )
        registry = {asset.id: asset for asset in assets}
        registry[held.id] = held
        ref = registry[derived_id]
        service = ComfyUIRenderService(_RecordingClient(), settings.data_dir)
        name = service._upload_held_tail(request, registry, project_id=studio["project"])["hold_latent"]
        assert name.startswith("shine_tail_") and name.endswith(".latent")
        assert [content for _n, content, _kw in service.client.uploads] == [tail]
        assert service.client.uploads[0][2]["subfolder"] == ""  # LoadLatent lists the input root only
        stored = settings.data_dir / ref.storage_path
        stored.write_bytes(b"tampered")
        with pytest.raises(ComfyReferenceError, match="held tail changed"):
            service._upload_held_tail(request, registry, project_id=studio["project"])
