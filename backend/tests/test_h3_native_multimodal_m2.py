"""Existing media lifecycle, reference purposes, transport limits and actual graph slots."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from shine.director.prompt_revisions import reference_signature
from shine.foundation.h3 import (
    ComfyH3Executor,
    H3ExecutionError,
    H3ExecutionRequest,
    H3ReferenceInput,
    compile_h3_ref2va_graph,
)
from shine.foundation.h3_references import video_reference_purpose
from shine.h3.compiler import PromptCompilationError, validate_reference_manifest
from shine.media.probe import make_mp4_fixture
from shine.schemas import DialogueLine, ReferenceManifestItem, ShotBindingInput
from shine.services import build_reference_manifest, validate_reference_durations
from tests.conftest import make_test_video_bytes
from tests.manual4.test_p4_production import (
    LOCAL_ACTION_HEADERS,
    _prepare_two_shots_materials_ready,
    _setup_m4_client,
)
from tests.test_h3_native_multimodal_m1 import _manifest, _native, _spec


def _video(duration=2.0, role="motion_reference"):
    return ReferenceManifestItem(label="<Video 1>", asset_id="motion", sha256="d" * 64,
                                 storage_key="motion.mp4", content_type="video/mp4", use_as="video",
                                 role=role, duration_s=duration)


@pytest.mark.parametrize("duration", [2.0, 15.0])
def test_reference_media_boundaries_are_shared(duration):
    manifest = [*_manifest(include_b=False), _video(duration)]
    validate_reference_manifest(manifest)
    validate_reference_durations(manifest)


@pytest.mark.parametrize("duration", [None, 1.99, 15.01, float("inf"), float("nan")])
def test_illegal_or_unknown_duration_has_the_existing_error_contract(duration):
    manifest = [*_manifest(include_b=False), _video(duration)]
    with pytest.raises(PromptCompilationError) as error:
        validate_reference_manifest(manifest)
    assert error.value.code == ("H3_REFERENCE_DURATION_UNKNOWN" if duration is None else "H3_REFERENCE_DURATION")
    with pytest.raises(HTTPException) as error:
        validate_reference_durations(manifest)
    assert error.value.status_code == 422


def test_per_family_total_and_mix_limits_still_use_existing_manifest_contract():
    second = _video(8).model_copy(update={"label": "<Video 2>", "asset_id": "motion2"})
    with pytest.raises(PromptCompilationError, match="Total video"):
        validate_reference_manifest([_video(8), second])
    with pytest.raises(PromptCompilationError) as error:
        validate_reference_manifest([_video(2).model_copy(update={"label": f"<Video {i}>"}) for i in range(1, 5)])
    assert error.value.code == "H3_REFERENCE_LIMIT"


@pytest.mark.parametrize("purpose, words", [
    ("motion_reference", "grounded gait and weight shifts"),
    ("camera_reference", "camera trajectory and rhythm"),
    ("group_motion_reference", "storyboard's numbers"),
])
def test_reference_purpose_replays_v224_and_does_not_alter_default_v223_production(purpose, words):
    from shine.h3.compiler import COMPILER_VERSION, H3PromptCompiler
    from shine.schemas import GenerationMode
    from tests.test_director_convergence_m2_constraints_and_compiler import _style

    manifest = [*_manifest(include_b=False), _video(role=purpose)]
    # Historical 2.24.0 exact replay remains intact.
    replayed_v224 = _native(_spec(), manifest)
    assert words in replayed_v224.sections["retention_analysis"]
    assert "Use the visual track only" in replayed_v224.sections["retention_analysis"]
    assert replayed_v224.mode.value == "Ref2VA"
    assert manifest[-1].sha256 == "d" * 64
    assert "mask" not in replayed_v224.sections["retention_analysis"]

    # Formal default 2.23.0 ignores video purpose tags and stays byte-identical to untagged video refs.
    assert COMPILER_VERSION == "shine-h3-compiler/2.23.0"
    default_tagged = H3PromptCompiler().compile(
        spec=_spec(), style=_style(), manifest=manifest, mode_hint=GenerationMode.REF2VA,
    )
    default_plain = H3PromptCompiler().compile(
        spec=_spec(), style=_style(), manifest=[*_manifest(include_b=False), _video(role=None)],
        mode_hint=GenerationMode.REF2VA,
    )
    assert default_tagged.compiler_version == "shine-h3-compiler/2.23.0"
    assert default_tagged.prompt == default_plain.prompt
    assert default_tagged.prompt_sha256 == default_plain.prompt_sha256


def test_video_purpose_tag_does_not_auto_inject_manifest_role_or_break_prompt_signature():
    asset = SimpleNamespace(id="clip", kind="video", role="generic", entity_id="walk", tags=["h3:camera_reference"],
                            provenance={"reference_purpose": "camera_reference"}, sha256="a" * 64,
                            storage_path="walk.mp4", content_type="video/mp4", duration_s=2.0)
    auto = build_reference_manifest([ShotBindingInput(asset_id="clip", use_as="video")], {"clip": asset})
    explicit = build_reference_manifest(
        [ShotBindingInput(asset_id="clip", use_as="video", role="motion_reference")], {"clip": asset},
    )
    assert auto[0].role is None and explicit[0].role == "motion_reference"
    assert auto[0].sha256 == explicit[0].sha256
    assert reference_signature(auto) == reference_signature(explicit) == [{"label": "<Video 1>", "asset_id": "clip"}]
    assert video_reference_purpose("group_motion_reference", asset.provenance) == "group_motion_reference"
    assert video_reference_purpose("continuity_derivative", asset.provenance) is None


def test_audio_timbre_is_assigned_to_scripted_speaker_without_changing_dialogue():
    spec = _spec(dialogue=[DialogueLine(speaker_id="岳飞", text="稳住阵脚。", start_s=0.5, end_s=2.0)])
    audio = ReferenceManifestItem(label="<Audio 1>", asset_id="voice", sha256="e" * 64,
                                  storage_key="voice.wav", content_type="audio/wav", use_as="audio",
                                  entity_id="岳飞", asset_role="voice", duration_s=2.0)
    compiled = _native(spec, [*_manifest(include_b=False), audio])
    assert "voice timbre from <Audio 1>" in compiled.sections["detailed_description"]
    assert "<d>[Chinese] 稳住阵脚。</d>" in compiled.prompt
    assert spec.dialogue[0].text == "稳住阵脚。"


def test_actual_graph_routes_video_and_audio_to_separate_slots():
    compiled = compile_h3_ref2va_graph(image_count=1, video_count=1, audio_count=1)
    node = next(n for n in compiled.graph.values() if n["class_type"] == "MiniMaxH3ReferenceToVideo")
    assert "ref_images.ref_image_0" in node["inputs"]
    assert "ref_videos.ref_video_0" in node["inputs"]
    assert "ref_audios.ref_audio_0" in node["inputs"]
    assert not any("ref_video_audio" in key for key in node["inputs"])
    assert any(n["class_type"] == "VHS_LoadVideo" for n in compiled.graph.values())


def test_executor_uses_final_reference_limit_before_any_external_request(tmp_path):
    data = make_mp4_fixture(duration_s=16)
    path = tmp_path / "long.mp4"
    path.write_bytes(data)
    ref = H3ReferenceInput(family="video", path=path, filename=path.name, content_type="video/mp4",
                           sha256=hashlib.sha256(data).hexdigest(), duration_s=16)
    text = "Reference generation"
    request = H3ExecutionRequest(prompt_text=text, prompt_sha256=hashlib.sha256(text.encode()).hexdigest(),
                                 duration_s=4, width=672, height=384, seed=77, references=[ref])
    with pytest.raises(H3ExecutionError) as error:
        ComfyH3Executor().execute(object(), request)
    assert error.value.code == "H3_REFERENCE_DURATION"


def test_video_import_uses_existing_library_lifecycle_and_preserves_bytes(api):
    client, _, _ = api
    data = make_mp4_fixture(duration_s=2)
    uploaded = client.post("/api/v1/asset-center/uploads", data={"asset_kind": "video", "purpose": "video_import"},
                           files={"file": ("walk.mp4", data, "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    response = client.post("/api/v1/asset-center/assets", json={
        "title": "步态", "kind": "video", "category": "other", "tags": ["h3:motion_reference"],
        "media_id": uploaded.json()["id"],
    })
    assert response.status_code == 201, response.text
    row = response.json()["versions"][0]
    assert row["status"] == "CANDIDATE"
    assert row["content_sha256"] == hashlib.sha256(data).hexdigest()
    assert row["provenance"]["reference_purpose"] == "motion_reference"
    assert row["duration_s"] == 2


def test_manual4_video_upload_registers_same_shared_library_instead_of_local_unlinked(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _ = _prepare_two_shots_materials_ready(client)
        response = client.post(f"/api/v1/manual4/projects/{pid}/assets/upload", headers=LOCAL_ACTION_HEADERS,
                               data={"family": "reference_video", "entity_name": "步态"},
                               files={"file": ("walk.mp4", make_mp4_fixture(duration_s=2), "video/mp4")})
        assert response.status_code == 200, response.text
        asset = response.json()["asset"]
        assert asset["family"] == "reference_video"
        assert asset["library_version_id"] and asset["library_asset_id"]
        assert asset["duration_s"] == 2


def test_manual4_library_video_adoption_keeps_default_purpose_without_overriding_binding(tmp_path):
    from shine.manual4.prompts.service import build_shot_reference_manifest
    from shine.manual4.storage.models import M4Shot

    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots = _prepare_two_shots_materials_ready(client)
        data = make_test_video_bytes(duration_s=2, width=256, height=256)
        upload = client.post("/api/v1/asset-center/uploads", headers=LOCAL_ACTION_HEADERS,
                             data={"asset_kind": "video", "purpose": "video_import"},
                             files={"file": ("motion.mp4", data, "video/mp4")})
        assert upload.status_code == 201, upload.text
        rights = client.post(f"/api/v1/asset-center/rights/{upload.json()['rights_id']}/approve",
                             headers=LOCAL_ACTION_HEADERS, json={
                                 "expected_snapshot": upload.json()["rights_snapshot_hash"],
                                 "evidence": "Synthetic software-test fixture authorization",
                                 "allowed_project_ids": [pid],
                                 "permitted_uses": ["research"],
                             })
        assert rights.status_code == 200, rights.text
        created = client.post("/api/v1/asset-center/assets", headers=LOCAL_ACTION_HEADERS, json={
            "title": "synthetic software-test video", "kind": "video", "category": "other",
            "tags": ["h3:motion_reference"], "media_id": upload.json()["id"],
        })
        assert created.status_code == 201, created.text
        version_id = created.json()["versions"][0]["id"]
        assert client.post(f"/api/v1/asset-center/versions/{version_id}/qc").status_code == 200
        grant = client.post(f"/api/v1/asset-center/versions/{version_id}/grant",
                            headers=LOCAL_ACTION_HEADERS).json()
        promoted = client.post(f"/api/v1/asset-center/versions/{version_id}/promote", headers=LOCAL_ACTION_HEADERS,
                               json={"grant_id": grant["grant_id"], "snapshot": grant["snapshot"]})
        assert promoted.status_code == 200, promoted.text
        adopted = client.post(f"/api/v1/manual4/projects/{pid}/materials/library/adopt", headers=LOCAL_ACTION_HEADERS,
                              json={"version_id": version_id, "family": "reference_video",
                                    "shot_ids": [shots[0]["id"]]})
        assert adopted.status_code == 200, adopted.text
        with app.state.m4_session_factory() as db:
            manifest = build_shot_reference_manifest(db, db.get(M4Shot, shots[0]["id"]))
            video = next(item for item in manifest if item["family"] == "reference_video")
            assert video.get("reference_purpose") == "motion_reference"
        # The same source is independently usable as a camera reference.
        rebound = client.put(f"/api/v1/manual4/projects/{pid}/shots/{shots[1]['id']}/bindings",
                             headers=LOCAL_ACTION_HEADERS, json={"bindings": [{
                                 "asset_version_id": video["asset_version_id"], "use_as": "video",
                                 "role_label": "camera_reference",
                             }]})
        assert rebound.status_code == 200, rebound.text
        with app.state.m4_session_factory() as db:
            manifest = build_shot_reference_manifest(db, db.get(M4Shot, shots[1]["id"]))
            assert manifest[0]["reference_purpose"] == "camera_reference"
