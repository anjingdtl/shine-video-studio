from __future__ import annotations

import binascii
import hashlib
import io
import struct
import wave
import zlib
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine import api_asset_center
from shine.asset_center import execution as asset_execution
from shine.asset_center import service
from shine.asset_center.contracts import (
    build_qwen_edit_graph,
    composite_masked_png,
    cutout_png_by_mask,
    map_qwen_reference_slots,
    validate_aligned_mask,
    validate_image_request,
    validate_rgba_output,
)
from shine.asset_center.models import (
    LibraryAsset,
    LibraryMedia,
    LibraryProjectLink,
    LibraryRenderTask,
    LibraryRights,
    LibrarySourceReference,
    LibraryTaskAttempt,
    LibraryVersion,
    LibraryVoiceProfile,
)
from shine.comfyops.models import (
    PLAN_PURPOSE_ASSET_PREPARATION,
    AssetRequirement,
    PreProductionPlan,
    ResourceLease,
    RightsRecord,
    VoiceProfile,
)
from shine.materialprep import runtime as image_runtime
from shine.models import Asset, AuditEvent, Project, utcnow

pytestmark = pytest.mark.integration


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", binascii.crc32(kind + body) & 0xFFFFFFFF)


def _png(width: int, rows: list[list[tuple[int, int, int, int]]], *, rgba: bool = True) -> bytes:
    color_type = 6 if rgba else 2
    channels = 4 if rgba else 3
    scanlines = bytearray()
    for row in rows:
        scanlines.append(0)
        for pixel in row:
            scanlines.extend(pixel[:channels])
    header = struct.pack(">IIBBBBB", width, len(rows), 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(bytes(scanlines)))
        + _chunk(b"IEND", b"")
    )


def _rights_upload(client, png: bytes):
    return client.post(
        "/api/v1/asset-center/uploads",
        data={
            "asset_kind": "image",
            "purpose": "source",
            "source_type": "authorized_local_upload",
            "license_kind": "USER_OWNED_FIXTURE",
            "rights_statement": "Synthetic test fixture owned by the test author.",
            "subject": "test fixture",
            "allowed_project_ids": "[]",
            "permitted_uses": '["research"]',
            "commercial_allowed": "false",
        },
        files={"file": ("source.png", png, "image/png")},
    )


def _mask_upload(client, png: bytes):
    return client.post(
        "/api/v1/asset-center/uploads",
        data={
            "asset_kind": "image",
            "purpose": "mask",
            "source_type": "authorized_local_upload",
            "license_kind": "USER_OWNED_FIXTURE",
            "rights_statement": "Synthetic test fixture owned by the test author.",
            "subject": "test fixture mask",
            "allowed_project_ids": "[]",
            "permitted_uses": '["research"]',
            "commercial_allowed": "false",
        },
        files={"file": ("mask.png", png, "image/png")},
    )


def _wav_fixture() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\x00\x00" * 16000)
    return buffer.getvalue()


def test_projectless_import_persists_and_asset_metadata_uses_compare_and_swap(api):
    client, factory, _settings = api
    png = _png(2, [[(20, 40, 60, 255), (60, 80, 100, 255)]])

    uploaded = _rights_upload(client, png)
    assert uploaded.status_code == 201, uploaded.text
    media_id = uploaded.json()["id"]
    created = client.post(
        "/api/v1/asset-center/assets",
        json={"title": "雨伞", "kind": "image", "category": "prop", "tags": ["道具"], "media_id": media_id},
    )
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset["current_version"] is None
    assert asset["versions"][0]["status"] == "CANDIDATE"
    assert asset["versions"][0]["is_mock"] is False

    listing = client.get("/api/v1/asset-center/assets?q=雨伞")
    assert listing.status_code == 200
    assert [row["id"] for row in listing.json()["items"]] == [asset["id"]]
    fetched = client.get(f"/api/v1/asset-center/assets/{asset['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["versions"][0]["content_sha256"] == uploaded.json()["sha256"]
    with factory() as db:
        assert db.scalar(select(Project.id).limit(1)) is None

    changed = client.patch(
        f"/api/v1/asset-center/assets/{asset['id']}",
        json={"expected_state_version": asset["state_version"], "title": "雨伞·蓝色", "favorite": True},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["title"] == "雨伞·蓝色"
    stale = client.patch(
        f"/api/v1/asset-center/assets/{asset['id']}",
        json={"expected_state_version": asset["state_version"], "title": "错误覆盖"},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "LIBRARY_ASSET_CHANGED"


def test_rights_approval_rejects_stale_snapshot_and_research_license_cannot_be_commercial(api):
    client, factory, _settings = api
    uploaded = _rights_upload(client, _png(1, [[(1, 2, 3, 255)]]))
    rights_id = uploaded.json()["rights_id"]
    with factory() as db:
        rights = db.get(LibraryRights, rights_id)
        snapshot = service.canonical_hash(service.rights_snapshot(rights))

    stale = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/approve",
        headers={"X-Shine-Local-Action": "1"},
        json={
            "expected_snapshot": "0" * 64,
            "evidence": "verified fixture ownership",
            "allowed_project_ids": [],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "LIBRARY_RIGHTS_CHANGED"

    approved = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/approve",
        headers={"X-Shine-Local-Action": "1"},
        json={
            "expected_snapshot": snapshot,
            "evidence": "verified fixture ownership",
            "allowed_project_ids": [],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
        },
    )
    assert approved.status_code == 200, approved.text

    with factory.begin() as db:
        rights = db.get(LibraryRights, rights_id)
        rights.license_kind = "QWEN_RESEARCH_NONCOMMERCIAL"
        current = service.canonical_hash(service.rights_snapshot(rights))
    refused = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/approve",
        headers={"X-Shine-Local-Action": "1"},
        json={
            "expected_snapshot": current,
            "evidence": "research-only model license",
            "allowed_project_ids": ["*"],
            "permitted_uses": ["research", "commercial"],
            "commercial_allowed": True,
        },
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "MODEL_LICENSE_NONCOMMERCIAL"


def test_revoked_global_rights_cannot_be_restored_by_scope_patch(api):
    client, _factory, _settings = api
    uploaded = _rights_upload(client, _png(1, [[(4, 5, 6, 255)]]))
    rights_id = uploaded.json()["rights_id"]
    revoked = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/revoke?evidence=owner%20withdrew%20permission",
        headers={"X-Shine-Local-Action": "1"},
    )
    assert revoked.status_code == 200, revoked.text
    restored = client.patch(
        f"/api/v1/asset-center/rights/{rights_id}",
        headers={"X-Shine-Local-Action": "1"},
        json={
            "expected_snapshot": "0" * 64,
            "evidence": "new scope request after revocation",
            "allowed_project_ids": ["*"],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
            "expires_at": None,
        },
    )
    assert restored.status_code == 409
    assert restored.json()["detail"]["code"] == "LIBRARY_RIGHTS_REVOKED"


def test_derived_version_cannot_expand_or_outlive_source_project_rights(api):
    _client, factory, _settings = api
    source_sha = "1" * 64
    with factory.begin() as db:
        source_rights = LibraryRights(
            source_type="authorized_local_upload",
            license_kind="PROJECT_A_RESEARCH_ONLY",
            scope="asset",
            statement="Authorized for project A research use.",
            subject="synthetic fixture",
            allowed_project_ids=["project-a"],
            permitted_uses=["research"],
            commercial_allowed=False,
            status="APPROVED",
            recorded_actor="fixture",
            approved_by="fixture",
        )
        source_asset = LibraryAsset(title="source", kind="image", category="character", created_by="fixture")
        output_asset = LibraryAsset(title="derived", kind="image", category="character", created_by="fixture")
        db.add_all([source_rights, source_asset, output_asset])
        db.flush()
        source = LibraryVersion(
            library_asset_id=source_asset.id,
            ordinal=1,
            filename="source.png",
            kind="image",
            content_type="image/png",
            content_sha256=source_sha,
            storage_path="unused/source.png",
            byte_size=10,
            source_mode="UPLOAD",
            rights_id=source_rights.id,
            status="PROMOTED",
            created_by="fixture",
        )
        output_rights = LibraryRights(
            source_type="qwen_derived_output",
            license_kind="QWEN_RESEARCH_WITH_SOURCE_RESTRICTIONS",
            scope="asset",
            statement="Research only; source scope inherited.",
            subject="synthetic derived fixture",
            allowed_project_ids=["project-a"],
            permitted_uses=["research"],
            commercial_allowed=False,
            status="APPROVED",
            recorded_actor="fixture",
            approved_by="fixture",
        )
        db.add_all([source, output_rights])
        db.flush()
        output = LibraryVersion(
            library_asset_id=output_asset.id,
            ordinal=1,
            filename="derived.png",
            kind="image",
            content_type="image/png",
            content_sha256="2" * 64,
            storage_path="unused/derived.png",
            byte_size=10,
            source_mode="I2I",
            rights_id=output_rights.id,
            status="PROMOTED",
            created_by="fixture",
        )
        db.add(output)
        db.flush()
        db.add(
            LibrarySourceReference(
                version_id=output.id,
                ordinal=0,
                slot_role="canvas",
                source_version_id=source.id,
                sha256=source_sha,
                rights_snapshot=service.rights_snapshot(source_rights),
            )
        )
        output_id = output.id
        output_rights_id = output_rights.id

    with factory() as db:
        output = db.get(LibraryVersion, output_id)
        output_rights = db.get(LibraryRights, output_rights_id)
        approval_snapshot = service.version_snapshot(output, output_rights)
        output_rights.statement = "Changed while review grant is pending."
        assert service.version_snapshot(output, output_rights) != approval_snapshot
        output_rights.statement = "Research only; source scope inherited."
        source_reference = db.scalar(
            select(LibrarySourceReference).where(LibrarySourceReference.version_id == output_id)
        )
        source = db.get(LibraryVersion, source_reference.source_version_id)
        source_rights = db.get(LibraryRights, source.rights_id)
        inherited = asset_execution._new_image_output_rights(
            db,
            {
                "references": [
                    {
                        "version_id": source.id,
                        "sha256": source.content_sha256,
                        "rights_snapshot": service.rights_snapshot(source_rights),
                    }
                ]
            },
        )
        assert inherited.status == "DECLARED"
        assert inherited.allowed_project_ids == ["project-a"]
        assert inherited.permitted_uses == ["research"]
        assert inherited.commercial_allowed is False
        service.require_version_rights(db, output, project_id="project-a", usage_scope="research")
        with pytest.raises(HTTPException) as denied:
            service.require_version_rights(db, output, project_id="project-b", usage_scope="research")
        assert denied.value.detail["code"] == "LIBRARY_PROJECT_NOT_AUTHORIZED"
        service.enforce_rights_ceiling(
            db,
            db.get(LibraryRights, output_rights_id),
            allowed_project_ids=["project-a"],
            permitted_uses=["research"],
            commercial_allowed=False,
        )
        with pytest.raises(HTTPException) as widened:
            service.enforce_rights_ceiling(
                db,
                db.get(LibraryRights, output_rights_id),
                allowed_project_ids=["*"],
                permitted_uses=["research"],
                commercial_allowed=False,
            )
        assert widened.value.detail["code"] == "RIGHTS_SCOPE_EXCEEDS_SOURCE"

    with factory.begin() as db:
        db.get(LibraryRights, source_rights.id).status = "REVOKED"
        db.get(LibraryRights, source_rights.id).revoked_at = utcnow()
    with factory() as db:
        with pytest.raises(HTTPException) as revoked:
            service.require_version_rights(db, db.get(LibraryVersion, output_id), project_id="project-a")
        assert revoked.value.status_code == 409


def test_image_contracts_preserve_all_reference_slots_and_reject_fake_inputs():
    references = [
        {"media_id": f"media-{index}", "order": index, "role": "subject" if index == 0 else "garment"}
        for index in range(10)
    ]
    slots = map_qwen_reference_slots(references)
    assert len(slots) == 10
    assert slots["images.image_1"]["media_id"] == "media-0"
    assert slots["images.image_10"]["media_id"] == "media-9"
    graph = build_qwen_edit_graph(
        prompt="keep the person's face and apply the selected clothing",
        uploaded_names=[f"input-{index}.png" for index in range(10)],
        width=640,
        height=448,
        seed=17,
    )
    assert graph["474"]["inputs"]["images.image_10"] == ["709", 0]
    assert graph["709"]["inputs"]["image"] == "input-9.png"
    assert graph["474"]["inputs"]["resolution"] == 544
    resize_node, _ = graph["461"]["inputs"]["images"]
    assert graph[resize_node]["class_type"] == "ImageScale"
    assert (graph[resize_node]["inputs"]["width"], graph[resize_node]["inputs"]["height"]) == (640, 448)
    assert not any("mask" in key.lower() for node in graph.values() for key in node.get("inputs", {}))
    assert validate_image_request(
        {"mode": "I2I", "prompt": "revise", "references": [{"version_id": "version-1", "order": 0, "role": "canvas"}]}
    ) == [{"version_id": "version-1", "order": 0, "role": "canvas"}]

    with pytest.raises(HTTPException) as err:
        validate_image_request({"mode": "T2I", "prompt": "sunset", "references": references[:1]})
    assert err.value.detail["code"] == "T2I_REFERENCES_NOT_ALLOWED"
    with pytest.raises(HTTPException) as err:
        validate_image_request({"mode": "I2I", "prompt": "repaint", "references": []})
    assert err.value.detail["code"] == "I2I_SOURCE_REQUIRED"
    with pytest.raises(HTTPException) as err:
        validate_image_request(
            {
                "mode": "I2I",
                "prompt": "repaint",
                "references": [
                    {"media_id": "first", "order": 0, "role": "canvas"},
                    {"media_id": "third", "order": 2, "role": "prop"},
                ],
            }
        )
    assert err.value.detail["code"] == "REFERENCE_ORDER_GAP"
    assert "从 0" in err.value.detail["message"]
    with pytest.raises(HTTPException) as err:
        validate_image_request(
            {
                "mode": "MULTIREF",
                "prompt": "combine",
                "references": [
                    {"media_id": "garment", "order": 0, "role": "garment"},
                    {"media_id": "subject", "order": 1, "role": "subject"},
                ],
            }
        )
    assert err.value.detail["code"] == "MULTIREF_EDIT_TARGET_REQUIRED"
    with pytest.raises(HTTPException) as err:
        validate_image_request(
            {
                "mode": "WARDROBE",
                "prompt": "dress the person",
                "references": [
                    {"media_id": "garment", "order": 0, "role": "garment"},
                    {"media_id": "subject", "order": 1, "role": "subject"},
                ],
            }
        )
    assert err.value.detail["code"] == "WARDROBE_SUBJECT_MUST_BE_FIRST"
    with pytest.raises(HTTPException) as err:
        validate_image_request(
            {
                "mode": "MULTIREF",
                "prompt": "combine",
                "references": references + [{"media_id": "extra", "order": 10, "role": "prop"}],
            }
        )
    assert err.value.detail["code"] == "REFERENCE_COUNT_OUT_OF_RANGE"
    with pytest.raises(HTTPException) as err:
        validate_image_request(
            {
                "mode": "INPAINT",
                "prompt": "edit this region",
                "references": [
                    {"media_id": f"image-{index}", "order": index, "role": "canvas" if index == 0 else "prop"}
                    for index in range(10)
                ],
                "mask_media_id": "mask-1",
            }
        )
    assert err.value.detail["code"] == "INPAINT_TOTAL_INPUT_LIMIT"


def test_edit_adapter_uploads_every_reference_byte_and_preserves_slot_order(monkeypatch):
    class FakeClient:
        def __init__(self):
            self.uploads = []

        def upload_image(self, filename, content, **kwargs):
            self.uploads.append((filename, content, kwargs))
            return {"name": filename}

        def object_info(self):
            return {}

    monkeypatch.setattr(
        "shine.comfy.workflow.validate_against_object_info",
        lambda graph, parameter_map, object_info: {"missing_nodes": [], "missing_inputs": []},
    )
    references = [
        {"order": index, "role": "subject" if index == 0 else "accessory", "sha256": f"{index:064x}"}
        for index in range(10)
    ]
    contents = [(f"image-bytes-{index}".encode(), "image/png") for index in range(10)]
    client = FakeClient()
    graph = asset_execution._edit_graph(
        client,
        {"mode": "MULTIREF", "prompt": "combine these", "references": references},
        1024,
        1024,
        7,
        contents,
    )
    assert len(client.uploads) == 10
    assert [item[1] for item in client.uploads] == [item[0] for item in contents]
    assert all(item[2]["subfolder"] == "" for item in client.uploads)
    assert graph["474"]["inputs"]["images.image_1"] == ["700", 0]
    assert graph["474"]["inputs"]["images.image_10"] == ["709", 0]
    assert graph["474"]["inputs"]["prompt"].endswith("<image10> is the accessory reference")

    canvas = {"order": 0, "role": "canvas", "sha256": "1" * 64}
    mask = {"order": 1, "role": "mask_annotation", "sha256": "2" * 64}
    mask_contents = [(b"actual-canvas-bytes", "image/png"), (b"actual-mask-bytes", "image/png")]
    mask_client = FakeClient()
    inpaint_graph = asset_execution._edit_graph(
        mask_client,
        {
            "mode": "INPAINT",
            "prompt": "edit the white mask area",
            "references": [canvas],
            "graph_references": [canvas, mask],
            "mask": {"sha256": mask["sha256"]},
        },
        1024,
        1024,
        8,
        mask_contents,
    )
    assert [row[1] for row in mask_client.uploads] == [b"actual-canvas-bytes", b"actual-mask-bytes"]
    assert inpaint_graph["474"]["inputs"]["images.image_2"] == ["701", 0]
    assert "white pixels are selected for editing" in inpaint_graph["474"]["inputs"]["prompt"]


def test_mask_pixel_contract_and_rgba_validation_are_byte_level():
    mask = _png(2, [[(255, 255, 255, 255), (0, 0, 0, 255)]])
    report = validate_aligned_mask(2, 1, mask)
    assert report["semantics"] == "white=edit,black=preserve"
    assert report["changed_pixels"] == report["retained_pixels"] == 1
    assert report["sha256"]
    with pytest.raises(HTTPException) as err:
        validate_aligned_mask(3, 1, mask)
    assert err.value.detail["code"] == "MASK_DIMENSIONS_MISMATCH"
    with pytest.raises(HTTPException) as err:
        validate_aligned_mask(2, 1, _png(2, [[(0, 0, 0, 255), (0, 0, 0, 255)]]))
    assert err.value.detail["code"] == "MASK_EMPTY"
    with pytest.raises(HTTPException) as err:
        validate_aligned_mask(2, 1, _png(2, [[(255, 255, 255, 255), (255, 255, 255, 255)]]))
    assert err.value.detail["code"] == "MASK_FULL_FRAME"
    assert validate_rgba_output(_png(2, [[(2, 3, 4, 255), (5, 6, 7, 120)]]))["partial_alpha_pixels"] == 1
    with pytest.raises(HTTPException) as err:
        validate_rgba_output(_png(1, [[(1, 2, 3)]], rgba=False))
    assert err.value.detail["code"] == "RGBA_ALPHA_CHANNEL_MISSING"

    original = _png(2, [[(10, 20, 30, 255), (40, 50, 60, 255)]])
    generated = _png(2, [[(100, 110, 120, 255), (130, 140, 150, 255)]])
    combined = composite_masked_png(original, generated, mask)
    from shine.asset_center.contracts import _decode_png_rows

    width, height, channels, pixels = _decode_png_rows(combined)
    assert (width, height, channels) == (2, 1, 4)
    assert pixels[0] == bytes((100, 110, 120, 255, 40, 50, 60, 255))

    cutout = cutout_png_by_mask(original, mask)
    assert validate_rgba_output(cutout)["transparent_pixels"] == 1
    _, _, _, cutout_rows = _decode_png_rows(cutout)
    assert cutout_rows[0] == bytes((10, 20, 30, 255, 40, 50, 60, 0))


def test_inpaint_upload_uses_actual_mask_bytes_and_persists_pixel_contract(api):
    client, factory, _settings = api
    source_rows = [[(20, 40, 60, 255)] * 256 for _ in range(256)]
    mask_rows = [[(255, 255, 255, 255)] * 128 + [(0, 0, 0, 255)] * 128 for _ in range(256)]
    source = _rights_upload(client, _png(256, source_rows))
    mask = _mask_upload(client, _png(256, mask_rows))
    assert source.status_code == mask.status_code == 201
    with factory.begin() as db:
        for row_id in (source.json()["rights_id"], mask.json()["rights_id"]):
            rights = db.get(LibraryRights, row_id)
            rights.status = "APPROVED"
            rights.allowed_project_ids = ["*"]
            rights.permitted_uses = ["research"]

    response = client.post(
        "/api/v1/asset-center/image-jobs",
        json={
            "idempotency_key": "inpaint-mask-input-0001",
            "mode": "INPAINT",
            "prompt": "replace the selected region with a blue tile",
            "references": [{"media_id": source.json()["id"], "order": 0, "role": "canvas"}],
            "mask_media_id": mask.json()["id"],
            "output": {"width": 256, "height": 256},
            "category": "prop",
        },
    )
    assert response.status_code == 202, response.text
    with factory() as db:
        task = db.scalar(
            select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == "inpaint-mask-input-0001:1")
        )
        assert task is not None
        assert task.payload["mask"]["sha256"] == hashlib.sha256(_png(256, mask_rows)).hexdigest()
        assert task.payload["mask"]["sha256"] != source.json()["sha256"]
        assert task.payload["mask"]["changed_pixels"] == task.payload["mask"]["retained_pixels"] == 32768
        assert task.payload["graph_references"][1]["role"] == "mask_annotation"
        assert task.payload["reference_slot_map"]["images.image_2"]["sha256"] == task.payload["mask"]["sha256"]


def test_rgba_manual_cutout_runs_as_local_worker_candidate_without_qwen_or_gpu(api):
    client, factory, settings = api
    source_rows = [[(20, 40, 60, 255)] * 256 for _ in range(256)]
    mask_rows = [[(255, 255, 255, 255)] * 128 + [(0, 0, 0, 255)] * 128 for _ in range(256)]
    source = _rights_upload(client, _png(256, source_rows))
    mask = _mask_upload(client, _png(256, mask_rows))
    with factory.begin() as db:
        for row_id in (source.json()["rights_id"], mask.json()["rights_id"]):
            rights = db.get(LibraryRights, row_id)
            rights.status = "APPROVED"
            rights.allowed_project_ids = ["*"]
            rights.permitted_uses = ["research"]

    queued = client.post(
        "/api/v1/asset-center/image-jobs",
        json={
            "idempotency_key": "manual-cutout-worker-0001",
            "mode": "RGBA",
            "references": [{"media_id": source.json()["id"], "order": 0, "role": "canvas"}],
            "mask_media_id": mask.json()["id"],
            "output": {"width": 256, "height": 256},
            "category": "prop",
        },
    )
    assert queued.status_code == 202, queued.text
    task_id = queued.json()["items"][0]["id"]
    assert queued.json()["capability"]["operation"] == "MASK_CUTOUT_V1"
    assert asset_execution.run_one_pending_job(factory, settings, "test-worker") == 1

    with factory() as db:
        task = db.get(LibraryRenderTask, task_id)
        assert task.status == "CANDIDATE_READY"
        assert task.external_outcome == "NOT_SENT"
        assert task.external_prompt_id is None
        version = db.get(LibraryVersion, task.result_version_id)
        assert version is not None and version.status == "READY_FOR_REVIEW"
        assert version.provenance["template_commit"] == "MASK_CUTOUT_V1"
        assert version.rights_id != source.json()["rights_id"]
        output_rights = db.get(LibraryRights, version.rights_id)
        assert output_rights.license_kind == "USER_OWNED_FIXTURE"
        assert output_rights.permitted_uses == ["research"]
        sources = db.scalars(
            select(LibrarySourceReference).where(LibrarySourceReference.version_id == version.id)
        ).all()
        assert {row.slot_role for row in sources} == {"canvas", "mask"}
        output = service.version_bytes(settings, version)
        assert validate_rgba_output(output)["transparent_pixels"] == 256 * 128
        version_id, asset_id = version.id, version.library_asset_id
        storage_path = version.storage_path
        output_path = settings.data_dir / storage_path
        assert output_path.is_file()

    headers = {"X-Shine-Local-Action": "1"}
    endpoint = f"/api/v1/asset-center/image-jobs/{task_id}/candidate"
    denied = client.delete(endpoint)
    assert denied.status_code in (401, 403), denied.text
    with factory.begin() as db:
        db.get(LibraryVersion, version_id).status = "PROMOTED"
    denied = client.delete(endpoint, headers=headers)
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "LIBRARY_CANDIDATE_PROMOTED"
    assert output_path.is_file()
    with factory.begin() as db:
        db.get(LibraryVersion, version_id).status = "READY_FOR_REVIEW"
    deleted = client.delete(endpoint, headers=headers)
    assert deleted.status_code == 200, deleted.text
    assert client.delete(endpoint, headers=headers).status_code == 200
    assert not output_path.exists()
    assert client.get(f"/api/v1/asset-center/versions/{version_id}/media").status_code == 404
    assert client.get(f"/api/v1/asset-center/assets/{asset_id}/versions").json() == []
    assert client.get("/api/v1/asset-center/image-jobs").json()["items"] == []
    from shine.media.output_layout import _collect_targets, _referenced_paths

    with factory() as db:
        assert db.get(LibraryVersion, version_id).status == "DELETED"
        assert db.get(LibraryAsset, asset_id).status == "ARCHIVED"
        assert db.get(LibraryRenderTask, task_id).payload["candidate_deleted_at"]
        assert storage_path not in _referenced_paths(db)
        assert not any(target.old_rel == storage_path for target in _collect_targets(db, settings.data_dir))
        events = db.scalars(select(AuditEvent).where(AuditEvent.event_type == "LIBRARY_CANDIDATE_DELETED")).all()
        assert [event.entity_id for event in events] == [task_id]


def test_image_workshop_pagination_filters_kind_and_tombstones_and_breaks_timestamp_ties(api):
    client, factory, _ = api
    timestamp = datetime(2026, 1, 1)
    visible = [
        LibraryRenderTask(
            id=f"task-{i}", idempotency_key=f"job-{i}", request_hash="a" * 64,
            kind="image", mode="T2I", status="QUEUED", created_at=timestamp, payload={},
        )
        for i in range(5)
    ]
    with factory.begin() as db:
        db.add_all(visible + [
            LibraryRenderTask(
                id="task-hidden", idempotency_key="job-hidden", request_hash="a" * 64, kind="image",
                mode="T2I", status="CANDIDATE_READY", created_at=timestamp, payload={"hidden_in_workshop": True},
            ),
            LibraryRenderTask(
                id="task-voice", idempotency_key="job-voice", request_hash="a" * 64,
                kind="voice", mode="DESIGN", status="RUNNING", created_at=timestamp,
            ),
        ])
    endpoint = "/api/v1/asset-center/image-jobs"
    first = client.get(endpoint).json()
    last = client.get(endpoint, params={"limit": 4, "offset": 4}).json()
    assert [item["id"] for item in first["items"]] == ["task-4", "task-3", "task-2", "task-1"]
    assert first["total"] == 5 and first["has_more"]
    assert [item["id"] for item in last["items"]] == ["task-0"]
    assert last["offset"] == 4 and not last["has_more"]
    denied = client.delete(f"{endpoint}/task-0/candidate", headers={"X-Shine-Local-Action": "1"})
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "LIBRARY_TASK_ACTIVE_OR_UNKNOWN"


def test_projectless_image_job_is_persisted_but_never_claimed_as_ready(api):
    client, factory, _settings = api
    response = client.post(
        "/api/v1/asset-center/image-jobs",
        json={
            "idempotency_key": "projectless-t2i-0001",
            "mode": "T2I",
            "prompt": "a paper lantern",
            "category": "other",
        },
    )
    assert response.status_code == 202, response.text
    task = response.json()["items"][0]
    assert task["status"] == "BLOCKED_CAPABILITY"
    assert task["external_outcome"] == "NOT_SENT"
    with factory() as db:
        stored = db.get(LibraryRenderTask, task["id"])
        assert stored is not None and stored.submit_intent_at is None
        assert db.scalar(select(Project.id).limit(1)) is None


def test_every_image_mode_queues_once_the_card_says_the_environment_is_prepared(api, monkeypatch):
    """基础配置说环境已准备好，每一种创作方式就都能排队——不需要先各自出一份小样。

    卡住用户的正是这里：卡片写着「已经在本机真实生成并留证」，图生图、局部修订、
    多图合成、人物穿戴、透明背景、超过 1024 的尺寸却各要一份自己的验证小样，
    一次整备跑通过的机器也过不完。"""
    client, _factory, _settings = api
    _stub_image_card(monkeypatch)
    first = _rights_upload(client, _png(8, [[(20, 40, 60, 255)] * 8], rgba=False)).json()
    second = _rights_upload(client, _png(8, [[(90, 70, 50, 255)] * 8], rgba=False)).json()
    report = client.get("/api/v1/asset-center/capabilities").json()["image_capabilities"]
    for key in ("QWEN_IMAGE_T2I", "QWEN_IMAGE_I2I", "QWEN_IMAGE_INPAINT", "QWEN_IMAGE_MULTIREF",
                "QWEN_IMAGE_WARDROBE", "QWEN_IMAGE_RGBA"):
        assert report[key]["can_generate"] is True, key
        assert report[key]["can_validate"] is True, key
        # 每一行带的都是卡片原话，不是素材中心自己另写的一套状态词。
        assert report[key]["setup"]["state"] == "READY", key
        assert report[key]["setup"]["summary"] == "出图环境已准备好，尚需生成一次验证样片。", key
    assert "QWEN_IMAGE_2K" not in report

    canvas = {"media_id": first["id"], "order": 0, "role": "canvas"}
    requests = [
        {"idempotency_key": "card-admits-t2i-2k-scene", "mode": "T2I", "prompt": "a paper lantern",
         "category": "scene", "output": {"width": 2048, "height": 2048}},
        {"idempotency_key": "card-admits-i2i-large", "mode": "I2I", "prompt": "warmer light",
         "references": [canvas], "output": {"width": 1344, "height": 768}},
        {"idempotency_key": "card-admits-multiref", "mode": "MULTIREF", "prompt": "combine",
         "references": [canvas, {"media_id": second["id"], "order": 1, "role": "scene"}]},
        {"idempotency_key": "card-admits-wardrobe", "mode": "WARDROBE", "prompt": "wear it",
         "references": [{"media_id": first["id"], "order": 0, "role": "subject"},
                        {"media_id": second["id"], "order": 1, "role": "garment"}]},
        {"idempotency_key": "card-admits-rgba", "mode": "RGBA", "prompt": "a red apple cutout", "transparent": True},
    ]
    for body in requests:
        response = client.post("/api/v1/asset-center/image-jobs", json=body)
        assert response.status_code == 202, response.text
        assert response.json()["items"][0]["status"] == "QUEUED", body["mode"]
        assert response.json()["notice"] == "任务已排入本机生成队列。"


def test_a_refusal_carries_the_card_s_own_words_and_next_step(api, monkeypatch):
    """卡片说没准备好，素材中心就说卡片的那句话、给卡片的那个下一步，不另写一套。"""
    client, _factory, _settings = api
    _stub_image_card(monkeypatch, admitted=False)
    report = client.get("/api/v1/asset-center/capabilities").json()["image_capabilities"]
    for key in ("QWEN_IMAGE_T2I", "QWEN_IMAGE_I2I", "QWEN_IMAGE_INPAINT", "QWEN_IMAGE_MULTIREF",
                "QWEN_IMAGE_WARDROBE", "QWEN_IMAGE_RGBA", "QWEN_IMAGE_CHARACTER_SHEET"):
        assert report[key]["can_generate"] is False, key
        assert report[key]["state"] == "MISSING", key
        assert report[key]["reason"] == "本机还没有这套资源。下一步：准备环境（基础配置）。", key
        assert report[key]["setup"]["next_step"]["label"] == "准备环境", key
    response = client.post("/api/v1/asset-center/image-jobs", json={
        "idempotency_key": "card-refuses-t2i", "mode": "T2I", "prompt": "a paper lantern", "category": "scene",
    })
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["items"][0]["status"] == "BLOCKED_CAPABILITY"
    assert body["notice"] == (
        "任务已保存，但没有排入生成队列：本机出图环境尚未准备好。"
        "下一步：准备环境（基础配置）。准备好后在这条任务上重新生成。"
    )


def test_character_sheet_needs_the_multiview_lora_and_nothing_else(api, monkeypatch):
    """定妆照只比图生图多问一件事：那枚 LoRA 在不在。不再要求先有一份图生图小样。"""
    client, _factory, _settings = api
    _stub_image_card(monkeypatch)
    lora = {"ready": False}

    def listed(*_args, **_kwargs):
        return {"lora_ready": lora["ready"], "display_name": "Qwen 多视角镜头", "lora_status": "NOT_INSTALLED",
                "setup_hint": "请前往基础配置安装。", "lora_id": "mva", "lora_sha256": "0" * 64}

    monkeypatch.setattr(api_asset_center, "project_character_sheet_lora", listed)
    key = "QWEN_IMAGE_CHARACTER_SHEET"

    def sheet():
        return client.get("/api/v1/asset-center/capabilities").json()["image_capabilities"][key]

    assert sheet()["can_generate"] is False
    assert "LoRA" in sheet()["reason"]
    lora["ready"] = True
    assert sheet()["can_generate"] is True
    assert sheet()["reason"] == "与「基础配置」同一结论：出图环境已准备好，尚需生成一次验证样片。"


def test_image_and_voice_request_retries_with_same_idempotency_key_reuse_task(api):
    client, factory, _settings = api
    image_body = {
        "idempotency_key": "image-request-recover-0001",
        "mode": "T2I",
        "prompt": "a blue paper lantern",
        "category": "prop",
    }
    image_first = client.post("/api/v1/asset-center/image-jobs", json=image_body)
    image_retry = client.post("/api/v1/asset-center/image-jobs", json=image_body)
    assert image_first.status_code == image_retry.status_code == 202
    assert image_first.json()["items"][0]["id"] == image_retry.json()["items"][0]["id"]

    voice_body = {
        "idempotency_key": "voice-request-recover-0001",
        "mode": "DESIGN",
        "title": "Narrator",
        "description": "warm narrator",
        "text": "hello there",
        "character": "narrator",
    }
    voice_first = client.post("/api/v1/asset-center/voice-jobs", json=voice_body)
    voice_retry = client.post("/api/v1/asset-center/voice-jobs", json=voice_body)
    assert voice_first.status_code == voice_retry.status_code == 202
    assert voice_first.json()["item"]["id"] == voice_retry.json()["item"]["id"]
    assert "没有重复创建" in voice_retry.json()["notice"]

    voice_conflict = client.post(
        "/api/v1/asset-center/voice-jobs",
        json={**voice_body, "text": "different text"},
    )
    assert voice_conflict.status_code == 409
    assert voice_conflict.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    with factory() as db:
        image_key = "image-request-recover-0001:1"
        voice_key = "voice-request-recover-0001:1"
        assert db.scalar(select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == image_key))
        assert db.scalar(select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == voice_key))


def test_upload_rejects_mime_signature_mismatch_before_creating_media(api):
    client, factory, _settings = api
    response = client.post(
        "/api/v1/asset-center/uploads",
        data={
            "asset_kind": "image",
            "purpose": "source",
            "source_type": "authorized_local_upload",
            "license_kind": "USER_OWNED_FIXTURE",
            "rights_statement": "Synthetic test fixture owned by the test author.",
        },
        files={"file": ("portrait.png", b"not a PNG image", "image/png")},
    )
    assert response.status_code == 415
    with factory() as db:
        assert db.scalar(select(LibraryMedia.id).limit(1)) is None


@pytest.mark.parametrize(
    ("rights_status", "expired", "error_code"),
    [
        ("REVOKED", False, "LIBRARY_RIGHTS_NOT_APPROVED"),
        ("APPROVED", True, "LIBRARY_RIGHTS_EXPIRED"),
    ],
)
def test_authorized_voice_clone_rejects_revoked_or_expired_consent(api, rights_status, expired, error_code):
    client, factory, _settings = api
    with factory.begin() as db:
        rights = LibraryRights(
            source_type="speaker_consent",
            license_kind="VOICE_SAMPLE_CONSENT",
            scope="voice_clone",
            statement="Synthetic authorized clone fixture.",
            subject="consenting test speaker",
            allowed_project_ids=["*"],
            permitted_uses=["research"],
            status=rights_status,
            revoked_at=utcnow() if rights_status == "REVOKED" else None,
            expires_at=utcnow() - timedelta(days=1) if expired else utcnow() + timedelta(days=1),
            recorded_actor="test-user",
            approved_by="test-user" if rights_status == "APPROVED" else None,
        )
        db.add(rights)
        db.flush()
        media = LibraryMedia(
            kind="audio",
            purpose="voice_sample",
            filename="speaker.wav",
            content_type="audio/wav",
            sha256="a" * 64,
            storage_path="unused-test-fixture.wav",
            byte_size=128,
            rights_id=rights.id,
            created_by="test-user",
        )
        db.add(media)
        db.flush()
        media_id, rights_id = media.id, rights.id

    response = client.post(
        "/api/v1/asset-center/voice-jobs",
        json={
            "idempotency_key": f"voice-clone-{rights_status.lower()}-{expired}",
            "mode": "AUTHORIZED_CLONE",
            "title": "授权测试音色",
            "character": "测试说话人",
            "reference_text": "你好，欢迎来到测试。",
            "text": "你好，欢迎来到测试。",
            "reference_media_id": media_id,
            "rights_id": rights_id,
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == error_code
    with factory() as db:
        assert db.scalar(select(LibraryRenderTask.id).limit(1)) is None


def test_authorized_voice_sample_can_be_reviewed_frozen_and_assigned_with_new_project_identity(api):
    client, factory, _settings = api
    local_action = {"X-Shine-Local-Action": "1"}
    project_id = client.post("/api/v1/projects", json={"title": "声音复用测试项目"}).json()["id"]
    transcript = "你好，欢迎来到这个声音测试。"
    uploaded = client.post(
        "/api/v1/asset-center/uploads",
        data={"asset_kind": "audio", "purpose": "voice_sample"},
        files={"file": ("speaker.wav", _wav_fixture(), "audio/wav")},
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = client.post(
        "/api/v1/asset-center/assets",
        json={
            "title": "授权测试音色",
            "kind": "audio",
            "category": "voice",
            "media_id": uploaded.json()["id"],
            "source_mode": "AUTHORIZED_CLONE",
            "prompt": transcript,
        },
    )
    assert asset.status_code == 201, asset.text
    version_id = asset.json()["versions"][0]["id"]
    assert uploaded.json()["rights_status"] == "DECLARED"
    clone = client.post(
        "/api/v1/asset-center/voice-jobs",
        json={
            "idempotency_key": "local-voice-clone-01",
            "mode": "AUTHORIZED_CLONE",
            "title": "本机声音克隆",
            "character": "旁白甲",
            "reference_media_id": uploaded.json()["id"],
            "reference_text": transcript,
        },
    )
    assert clone.status_code == 202, clone.text
    checked = client.post(f"/api/v1/asset-center/versions/{version_id}/qc")
    assert checked.status_code == 200 and checked.json()["status"] == "READY_FOR_REVIEW", checked.text
    grant = client.post(f"/api/v1/asset-center/versions/{version_id}/grant", headers=local_action)
    promoted = client.post(
        f"/api/v1/asset-center/versions/{version_id}/promote",
        headers=local_action,
        json={
            "grant_id": grant.json()["grant_id"],
            "snapshot": grant.json()["snapshot"],
            "evidence": "核对合成录音候选。",
        },
    )
    assert promoted.status_code == 200, promoted.text
    voice = client.get("/api/v1/asset-center/voice-profiles").json()["items"][0]
    assert voice["status"] == "PREVIEW"
    with factory() as db:
        profile = db.get(LibraryVoiceProfile, voice["id"])
        assert profile.source == "AUTHORIZED_CLONE"
        assert profile.conditioning_media_id == uploaded.json()["id"]
        assert db.get(LibraryVersion, version_id).prompt == transcript
    voice_grant = client.post(f"/api/v1/asset-center/voice-profiles/{voice['id']}/grant", headers=local_action)
    frozen = client.post(
        f"/api/v1/asset-center/voice-profiles/{voice['id']}/freeze",
        headers=local_action,
        json={
            "grant_id": voice_grant.json()["grant_id"],
            "snapshot": voice_grant.json()["snapshot"],
            "listened": True,
            "evidence": "已试听并确认测试音色。",
        },
    )
    assert frozen.status_code == 200 and frozen.json()["status"] == "FROZEN", frozen.text

    assigned = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={
            "project_id": project_id,
            "library_version_id": version_id,
            "role": "voice",
            "entity_id": "旁白甲",
            "idempotency_key": "authorized-voice-project-use-01",
        },
    )
    assert assigned.status_code == 201, assigned.text
    assert assigned.json()["project_voice_profile_id"] != voice["id"]
    with factory() as db:
        local_profile = db.get(VoiceProfile, assigned.json()["project_voice_profile_id"])
        assert local_profile.project_id == project_id
        assert local_profile.payload["shine_assets_library_version_id"] == version_id
        assert db.scalar(
            select(LibraryRenderTask.id).where(
                LibraryRenderTask.idempotency_key == "frozen-global-voice-tts-01:1"
            )
        ) is None
    tts = client.post(
        "/api/v1/asset-center/voice-jobs",
        json={
            "idempotency_key": "frozen-global-voice-tts-01",
            "mode": "TTS",
            "title": "旁白测试对白",
            "character": "旁白甲",
            "text": "早上好。",
            "voice_profile_id": voice["id"],
        },
    )
    assert tts.status_code == 202, tts.text
    with factory() as db:
        task = db.get(LibraryRenderTask, tts.json()["item"]["id"])
        assert task.mode == "TTS"
        assert task.payload["voice_profile_id"] == voice["id"]


def _stub_image_card(monkeypatch, *, admitted: bool = True) -> dict:
    """基础配置卡片在此替身上如实作答；卡片自己的阶梯由 test_two_step_and_edit_validation 等覆盖。

    返回的字典是测试的开关：拨 ``admitted`` 就是拨卡片的结论。"""
    from shine.comfyops import setup_summary

    switch = {"admitted": admitted}

    def verdict(_db, _settings, *, engine_params=None, mode=None):
        ready = switch["admitted"]
        return {
            "key": "moss_krea2" if engine_params is not None else "image",
            "label": "MOSS + Krea 2 电影质感出图" if engine_params is not None else "素材出图（Qwen-Image 2.1）",
            "state": "READY" if ready else "MISSING",
            "summary": "出图环境已准备好，尚需生成一次验证样片。" if ready else "本机还没有这套资源。",
            "next_step": None if ready else {
                "code": "FILES_MISSING", "label": "准备环境", "action": "PREPARE_ENVIRONMENT",
            },
            "optional": engine_params is not None, "verified": False, "admitted": ready, "facts": {},
        }

    monkeypatch.setattr(setup_summary, "image_production_verdict", verdict)
    return switch


def test_runtime_fingerprint_drift_retires_old_sample_evidence_but_not_the_card_verdict(monkeypatch, api):
    """指纹变了，旧小样不再是留证（verified_families 清空）；但生产不因此被挡。

    能不能生成只由基础配置卡片裁决一次。此前一次漂移就让素材中心整页退回
    「待本机验证」，而用户早已一次整备把全部方式跑通过。"""
    from types import SimpleNamespace

    client, factory, _settings = api
    _stub_image_card(monkeypatch)
    old_fingerprint = "a" * 64
    graph_sha = "b" * 64
    digest = "c" * 64
    with factory.begin() as db:
        rights = LibraryRights(
            source_type="authorized_local_upload",
            license_kind="USER_OWNED_FIXTURE",
            scope="asset",
            statement="Synthetic test fixture owned by the test author.",
            allowed_project_ids=["*"],
            permitted_uses=["research"],
            status="APPROVED",
            recorded_actor="test-user",
            approved_by="test-user",
        )
        asset = LibraryAsset(title="验证图", kind="image", category="prop", created_by="test-user")
        db.add_all([rights, asset])
        db.flush()
        version = LibraryVersion(
            library_asset_id=asset.id,
            ordinal=1,
            filename="verified.png",
            kind="image",
            content_type="image/png",
            content_sha256=digest,
            storage_path="unused-test-fixture.png",
            byte_size=64,
            width=16,
            height=16,
            source_mode="T2I",
            rights_id=rights.id,
            provenance={},
            qc={"technical": "pass", "sha256": digest},
            status="READY_FOR_REVIEW",
            is_mock=False,
            created_by="test-user",
        )
        db.add(version)
        db.flush()
        task = LibraryRenderTask(
            idempotency_key="fingerprint-drift-task:1",
            request_hash="d" * 64,
            kind="image",
            mode="T2I",
            payload={"validation_only": True, "category": "prop"},
            workflow_revision_hash=graph_sha,
            runtime_fingerprint=old_fingerprint,
            status="CANDIDATE_READY",
            external_outcome="SUCCEEDED",
            result_version_id=version.id,
        )
        db.add(task)
        db.flush()
        db.add(
            LibraryTaskAttempt(
                task_id=task.id,
                attempt_no=1,
                snapshot_hash="e" * 64,
                submit_stage="OUTPUT_STORED",
                status="SUCCEEDED",
                external_outcome="SUCCEEDED",
                output_sha256=digest,
                payload={"renderer_owned": True, "graph_sha256": graph_sha},
            )
        )

    monkeypatch.setattr(
        image_runtime,
        "load_config",
        lambda _settings: SimpleNamespace(base_url="", instance_id=None),
    )
    monkeypatch.setattr(image_runtime, "current_fingerprint", lambda *_args, **_kwargs: old_fingerprint)
    valid = client.get("/api/v1/asset-center/capabilities").json()
    assert valid["image_capabilities"]["QWEN_IMAGE_T2I"]["can_generate"] is True
    assert valid["image_capabilities"]["QWEN_IMAGE_T2I"]["verified_families"] == ["prop"]

    monkeypatch.setattr(image_runtime, "current_fingerprint", lambda *_args, **_kwargs: "f" * 64)
    drifted = client.get("/api/v1/asset-center/capabilities").json()
    # 指纹变了，旧小样不再是留证——这是事实，随报告给出。
    assert drifted["image_capabilities"]["QWEN_IMAGE_T2I"]["verified_families"] == []
    # 但生产不因此被挡：能不能生成由基础配置卡片决定，卡片在这里仍说环境已准备好。
    # 此前一次漂移就让素材中心整页退回「待本机验证」，而用户早已一次整备跑通过全部方式。
    assert drifted["image_capabilities"]["QWEN_IMAGE_T2I"]["can_generate"] is True
    assert drifted["image_capabilities"]["QWEN_IMAGE_T2I"]["state"] == "READY"


def test_worker_request_reaches_the_runtime_resolver_whatever_produced_its_evidence(monkeypatch, api):
    """验证样片与正式请求走同一个运行时解析入口，不再各走一道门。

    此前验证任务被放低一层，正式任务则要求「这一分族先有真实小样」，否则在 Worker 里
    被拒（IMAGE_FAMILY_NOT_RENDER_VERIFIED）。现在能不能排队由基础配置卡片裁决一次，
    Worker 只保留对着活体渲染器才能做的复核，两类任务一视同仁。"""
    _client, factory, settings = api
    for index, validation_only in enumerate((True, False), start=1):
        with factory.begin() as db:
            db.add(
                LibraryRenderTask(
                    idempotency_key=f"resolver-path-{index:04d}",
                    request_hash="v" * 64,
                    kind="image",
                    mode="T2I",
                    payload={
                        "mode": "T2I",
                        "category": "prop",
                        "output": {"width": 1024, "height": 1024},
                        "validation_only": validation_only,
                        "capability": {"can_generate": not validation_only},
                    },
                    status="QUEUED",
                    external_outcome="NOT_SENT",
                )
            )

    @contextmanager
    def fake_resource_slot(*_args, **_kwargs):
        yield "test-image-lease"

    observed = []
    monkeypatch.setattr(asset_execution, "resource_slot", fake_resource_slot)
    monkeypatch.setattr(
        asset_execution.image_execution,
        "_ensure_renderer",
        lambda *_args, **_kwargs: {"renderer_owned": True, "renderer_instance_id": "test"},
    )

    def stop_after_resolver(*_args, **_kwargs):
        observed.append(_kwargs)
        raise RuntimeError("stop before external submission")

    monkeypatch.setattr(asset_execution.image_execution, "resolve_runtime", stop_after_resolver)
    assert asset_execution.run_one_pending_job(factory, settings, "test-worker") == 1
    assert asset_execution.run_one_pending_job(factory, settings, "test-worker") == 1
    assert observed == [{}, {}]
    with factory() as db:
        tasks = db.scalars(select(LibraryRenderTask)).all()
        assert len(tasks) == 2
        for task in tasks:
            assert task.status == "FAILED"
            assert task.external_outcome == "NOT_SENT"
            assert task.submit_intent_at is None


def test_runtime_resolver_admits_bound_runtime_without_duplicate_preflight_audits(monkeypatch, api):
    """基础配置绑定后，运行时解析器只检查绑定与环回安全边界，不再在生产阶段重审文件与节点合同。"""
    from types import SimpleNamespace

    _client, factory, settings = api
    from shine.materialprep import execution as material_execution

    fingerprint = "f" * 64
    monkeypatch.setattr(
        image_runtime, "load_config", lambda _settings: SimpleNamespace(
            base_url="http://127.0.0.1:8189", instance_id="fixture-image",
        ),
    )
    monkeypatch.setattr(image_runtime, "current_fingerprint", lambda *_args, **_kwargs: fingerprint)

    for family in ("character", "scene", "prop"):
        resolved = material_execution.resolve_runtime(factory, settings, family)
        assert resolved["fingerprint"] == fingerprint
        assert resolved["base_url"] == "http://127.0.0.1:8189"

    # 未在基础配置绑定运行时仍具名拒绝。
    monkeypatch.setattr(
        image_runtime, "load_config", lambda _settings: SimpleNamespace(base_url="", instance_id=""),
    )
    with pytest.raises(material_execution.ImageExecutionError) as refused:
        material_execution.resolve_runtime(factory, settings, "scene")
    assert refused.value.details["code_detail"] == "IMAGE_RUNTIME_NOT_BOUND"


def test_projectless_image_and_voice_jobs_share_worker_in_creation_order(monkeypatch, api):
    from shine.asset_center import voice_execution
    from shine.materialprep import execution as material_execution

    _client, factory, settings = api
    created = utcnow()
    with factory.begin() as db:
        db.add_all(
            [
                LibraryRenderTask(
                    idempotency_key="queue-image-arrives-second-0001",
                    request_hash="i" * 64,
                    kind="image",
                    mode="T2I",
                    payload={},
                    status="QUEUED",
                    external_outcome="NOT_SENT",
                    created_at=created + timedelta(seconds=2),
                ),
                LibraryRenderTask(
                    idempotency_key="queue-voice-arrives-first-0001",
                    request_hash="v" * 64,
                    kind="voice",
                    mode="DESIGN",
                    payload={},
                    status="QUEUED",
                    external_outcome="NOT_SENT",
                    created_at=created,
                ),
            ]
        )
    monkeypatch.setattr(material_execution, "claim_next_item", lambda *_args, **_kwargs: None)
    calls = []
    monkeypatch.setattr(asset_execution, "run_one_pending_job", lambda *_args: calls.append("image") or 1)
    monkeypatch.setattr(voice_execution, "run_one_pending_job", lambda *_args: calls.append("voice") or 1)

    assert material_execution.run_pending_image_items(factory, settings, "test-worker") == 1
    assert calls == ["voice"]


def test_voice_task_returns_to_queue_when_h3_holds_the_shared_resource_lease(monkeypatch, api):
    from shine.asset_center import voice_execution

    _client, factory, settings = api
    with factory.begin() as db:
        db.add(
            LibraryRenderTask(
                idempotency_key="voice-defer-behind-h3-0001",
                request_hash="v" * 64,
                kind="voice",
                mode="DESIGN",
                payload={"mode": "DESIGN", "description": "warm narrator", "text": "hello", "character": "narrator"},
                status="QUEUED",
                external_outcome="NOT_SENT",
            )
        )
        db.add(
            ResourceLease(
                owner="h3:active-production",
                budget_mb=16384,
                exclusive=True,
                priority=100,
                status="ACTIVE",
                expires_at=utcnow() + timedelta(minutes=5),
            )
        )

    monkeypatch.setattr(
        voice_execution,
        "_claim_inputs",
        lambda *_args: (
            {"mode": "DESIGN", "description": "warm narrator", "text": "hello", "character": "narrator"},
            {},
        ),
    )

    class Provider:
        def resource_budget_mb(self, _method):
            return 4096

        def release_models(self):
            raise AssertionError("provider must not unload while the H3 lease is active")

    monkeypatch.setattr(voice_execution, "_provider", lambda *_args: Provider())
    assert voice_execution.run_one_pending_job(factory, settings, "test-worker") == 1
    with factory() as db:
        task = db.scalar(
            select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == "voice-defer-behind-h3-0001")
        )
        h3_lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:active-production"))
        assert task.status == "QUEUED"
        assert task.external_outcome == "NOT_SENT"
        assert task.submit_intent_at is None
        assert task.worker_id is None
        assert task.lease_owner is None
        assert task.error_code == "GPU_BUSY_RETRY_OR_QUEUE"
        assert h3_lease.status == "ACTIVE"


@pytest.mark.parametrize("fail_release_number", [None, 2])
def test_voice_tts_releases_each_gpu_model_before_invoking_the_next_stage(monkeypatch, api, fail_release_number):
    from types import SimpleNamespace

    from shine.asset_center import voice_execution

    _client, factory, settings = api
    with factory.begin() as db:
        task = LibraryRenderTask(
            idempotency_key="voice-serial-stage-contract-01",
            request_hash="s" * 64,
            kind="voice",
            mode="TTS",
            payload={"mode": "TTS"},
            status="QUEUED",
            external_outcome="NOT_SENT",
        )
        db.add(task)
        db.flush()
        task_id = task.id

    events = []
    release_count = 0

    class Provider:
        is_mock = False

        def resource_budget_mb(self, _method):
            return 4096

        def release_models(self):
            nonlocal release_count
            release_count += 1
            events.append("release")
            if release_count == fail_release_number:
                raise RuntimeError("MODEL_RELEASE_UNCONFIRMED")
            return {"released": True}

        def prepare_conditioning(self, *_args):
            events.append("prepare")

        def synthesize(self, *_args):
            events.append("synthesize")
            return {"audio": b"audio", "speaker": "narrator", "duration_s": 1.0}

        def transcribe(self, _audio):
            events.append("transcribe")
            return {"text": "你好", "speaker": "narrator", "language": "zh-CN", "confidence": 0.99}

        def align(self, _audio, _text):
            events.append("align")
            return [{"text": "你好", "start_s": 0.0, "end_s": 0.5}]

    provider = Provider()
    monkeypatch.setattr(voice_execution, "_claim_inputs", lambda *_args: (
        {
            "mode": "TTS",
            "text": "你好",
            "character": "narrator",
            "emotion": "neutral",
            "speed": 1.0,
            "pause": 0.0,
            "voice_hash": "v" * 64,
        },
        {
            "profile": SimpleNamespace(voice_hash="v" * 64),
            "conditioning": b"condition",
            "conditioning_text": "你好",
        },
    ))
    monkeypatch.setattr(voice_execution, "_provider", lambda *_args: provider)
    monkeypatch.setattr(voice_execution, "_open_attempt", lambda *_args: "attempt-serial-01")
    monkeypatch.setattr(voice_execution, "_store_candidate", lambda *_args: events.append("store"))

    class VoiceConfig:
        def routing(self):
            return {}

        def runtimes(self):
            return {}

    monkeypatch.setattr("shine.voiceops.runtime_config.load_voice_config", lambda _settings: VoiceConfig())
    assert voice_execution.run_one_pending_job(factory, settings, "serial-worker") == 1
    if fail_release_number is None:
        assert events == [
            "release",  # ResourceLease preflight.
            "prepare",
            "synthesize",
            "release",  # Confirm GPU/model release before ASR.
            "transcribe",
            "release",  # Confirm GPU/model release before alignment.
            "align",
            "store",
            "release",  # ResourceLease postflight before next worker tick.
        ]
    else:
        assert events == ["release", "prepare", "synthesize", "release", "release"]
        with factory() as db:
            task = db.get(LibraryRenderTask, task_id)
            lease = db.scalar(select(ResourceLease).order_by(ResourceLease.created_at.desc()))
            assert task.status == "UNKNOWN"
            assert task.external_outcome == "UNKNOWN"
            assert lease.status == "RELEASED"  # A later confirmation completed before lease release.


def test_unknown_image_task_cannot_be_retried_and_confirmed_not_sent_can_get_new_identity(api):
    client, factory, _settings = api
    initial = client.post(
        "/api/v1/asset-center/image-jobs",
        json={
            "idempotency_key": "safe-retry-source-01",
            "mode": "T2I",
            "prompt": "a lantern",
            "category": "other",
        },
    )
    original = initial.json()["items"][0]
    with factory.begin() as db:
        row = db.get(LibraryRenderTask, original["id"])
        row.status = "UNKNOWN"
        row.external_outcome = "UNKNOWN"
        row.external_prompt_id = "prompt-may-have-been-accepted"
    denied = client.post(
        f"/api/v1/asset-center/image-jobs/{original['id']}/new-attempt",
        json={"confirmed": True, "idempotency_key": "unsafe-retry-new-001"},
    )
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "NEW_ATTEMPT_NOT_SAFE"

    with factory.begin() as db:
        row = db.get(LibraryRenderTask, original["id"])
        row.status = "FAILED"
        row.external_outcome = "NOT_SENT"
        row.external_prompt_id = None
    accepted = client.post(
        f"/api/v1/asset-center/image-jobs/{original['id']}/new-attempt",
        json={"confirmed": True, "idempotency_key": "safe-retry-new-001"},
    )
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["id"] != original["id"]
    assert accepted.json()["external_outcome"] == "NOT_SENT"
    assert accepted.json()["status"] == "BLOCKED_CAPABILITY"


def test_project_assignment_is_scoped_immutable_and_idempotency_binds_identity(api):
    client, factory, _settings = api
    local_action = {"X-Shine-Local-Action": "1"}
    project_a = client.post("/api/v1/projects", json={"title": "项目 A"}).json()["id"]
    project_b = client.post("/api/v1/projects", json={"title": "项目 B"}).json()["id"]
    with factory.begin() as db:
        plan = PreProductionPlan(
            project_id=project_a,
            purpose=PLAN_PURPOSE_ASSET_PREPARATION,
            status="CONFIRMED",
            sha256="p" * 64,
            payload={},
        )
        db.add(plan)
        db.flush()
        requirement = AssetRequirement(
            project_id=project_a,
            plan_id=plan.id,
            status="OPEN",
            sha256="r" * 64,
            payload={"family": "character", "entity_id": "林知远"},
        )
        db.add(requirement)
        db.flush()
        requirement_id = requirement.id
    uploaded = _rights_upload(client, _png(2, [[(25, 35, 45, 255), (55, 65, 75, 255)]]))
    media_id = uploaded.json()["id"]
    asset = client.post(
        "/api/v1/asset-center/assets",
        json={"title": "共享素材", "kind": "image", "category": "character", "media_id": media_id},
    ).json()
    version_id = asset["versions"][0]["id"]
    rights_id = uploaded.json()["rights_id"]
    with factory() as db:
        snapshot = service.canonical_hash(service.rights_snapshot(db.get(LibraryRights, rights_id)))
    approved_rights = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/approve",
        headers=local_action,
        json={
            "expected_snapshot": snapshot,
            "evidence": "fixture owned by the test",
            "allowed_project_ids": [project_a],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
        },
    )
    assert approved_rights.status_code == 200, approved_rights.text
    qc = client.post(f"/api/v1/asset-center/versions/{version_id}/qc")
    assert qc.status_code == 200 and qc.json()["status"] == "READY_FOR_REVIEW", qc.text
    unreviewed = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={
            "project_id": project_a,
            "library_version_id": version_id,
            "role": "character",
            "entity_id": "林知远",
            "usage_scope": "research",
            "idempotency_key": "assign-before-promotion-01",
            "confirmed": True,
        },
    )
    assert unreviewed.status_code == 409
    assert unreviewed.json()["detail"]["code"] == "LIBRARY_VERSION_NOT_ASSIGNABLE"
    grant = client.post(f"/api/v1/asset-center/versions/{version_id}/grant", headers=local_action)
    assert grant.status_code == 200, grant.text
    promoted = client.post(
        f"/api/v1/asset-center/versions/{version_id}/promote",
        headers=local_action,
        json={
            "grant_id": grant.json()["grant_id"],
            "snapshot": grant.json()["snapshot"],
            "evidence": "reviewed fixture",
        },
    )
    assert promoted.status_code == 200 and promoted.json()["status"] == "PROMOTED", promoted.text

    queued = client.post(
        "/api/v1/asset-center/image-jobs",
        json={
            "idempotency_key": "asset-version-branch-0001",
            "mode": "T2I",
            "prompt": "prepare a new candidate without changing the approved source",
            "category": "character",
            "target_asset_id": asset["id"],
            "parent_version_id": version_id,
            "expected_asset_state_version": asset["state_version"] + 1,
        },
    )
    assert queued.status_code == 202, queued.text
    task_id = queued.json()["items"][0]["id"]
    with factory() as db:
        task = db.get(LibraryRenderTask, task_id)
        assert task.status == "BLOCKED_CAPABILITY"
        assert task.payload["target_asset_id"] == asset["id"]
        assert task.payload["parent_version_id"] == version_id
        assert db.get(LibraryVersion, version_id).status == "PROMOTED"

    body = {
        "project_id": project_a,
        "library_version_id": version_id,
        "role": "character",
        "entity_id": "林知远",
        "usage_scope": "research",
        "idempotency_key": "assign-project-a-0001",
        "confirmed": True,
        "requirement_context": {
            "project_id": project_a,
            "requirement_id": requirement_id,
            "requirement_hash": "r" * 64,
        },
    }
    assigned = client.post("/api/v1/asset-center/assignments", headers=local_action, json=body)
    assert assigned.status_code == 201, assigned.text
    first = assigned.json()
    assert first["project_id"] == project_a
    assert first["library_version_id"] == version_id

    with factory.begin() as db:
        db.get(AssetRequirement, requirement_id).sha256 = "s" * 64
    stale_requirement = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={**body, "idempotency_key": "assign-stale-requirement-01"},
    )
    assert stale_requirement.status_code == 409
    assert stale_requirement.json()["detail"]["code"] == "MATERIAL_REQUIREMENT_STALE"
    with factory.begin() as db:
        db.get(AssetRequirement, requirement_id).sha256 = "r" * 64

    same = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={**body, "idempotency_key": "assign-project-a-0002"},
    )
    assert same.status_code == 201, same.text
    assert same.json()["id"] == first["id"]
    assert same.json()["project_asset_id"] == first["project_asset_id"]

    reused = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={**body, "role": "prop", "idempotency_key": body["idempotency_key"], "requirement_context": None},
    )
    assert reused.status_code == 409
    assert reused.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    cross_project = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={**body, "project_id": project_b, "idempotency_key": "assign-project-b-0001", "requirement_context": None},
    )
    assert cross_project.status_code == 403
    assert cross_project.json()["detail"]["code"] == "LIBRARY_PROJECT_NOT_AUTHORIZED"

    with factory() as db:
        current_rights = service.canonical_hash(service.rights_snapshot(db.get(LibraryRights, rights_id)))
    expanded_rights = client.post(
        f"/api/v1/asset-center/rights/{rights_id}/approve",
        headers=local_action,
        json={
            "expected_snapshot": current_rights,
            "evidence": "项目 B 的权利范围也已逐项核实",
            "allowed_project_ids": [project_a, project_b],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
        },
    )
    assert expanded_rights.status_code == 200, expanded_rights.text
    assigned_b = client.post(
        "/api/v1/asset-center/assignments",
        headers=local_action,
        json={
            **body,
            "project_id": project_b,
            "entity_id": "林知远·乙项目",
            "idempotency_key": "assign-project-b-0001",
            "requirement_context": None,
        },
    )
    assert assigned_b.status_code == 201, assigned_b.text
    assert assigned_b.json()["library_version_id"] == first["library_version_id"]
    assert assigned_b.json()["project_asset_id"] != first["project_asset_id"]
    with factory() as db:
        project_asset_a = db.get(Asset, first["project_asset_id"])
        project_asset_b = db.get(Asset, assigned_b.json()["project_asset_id"])
        assert project_asset_a.project_id == project_a and project_asset_b.project_id == project_b
        assert project_asset_a.sha256 == project_asset_b.sha256 == asset["versions"][0]["content_sha256"]

    with factory.begin() as db:
        # Exercise the project-link guard independently of the earlier promotion/current-version guards.
        version = db.get(LibraryVersion, version_id)
        version.status = "READY_FOR_REVIEW"
        db.get(LibraryAsset, version.library_asset_id).current_version_id = None
        image_task = LibraryRenderTask(
            idempotency_key="project-link-delete-fixture", request_hash="a" * 64,
            kind="image", mode="T2I", status="CANDIDATE_READY", result_version_id=version_id,
        )
        db.add(image_task)
        db.flush()
        image_task_id = image_task.id
    denied = client.delete(f"/api/v1/asset-center/image-jobs/{image_task_id}/candidate", headers=local_action)
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "LIBRARY_CANDIDATE_ASSIGNED"
    with factory.begin() as db:
        version = db.get(LibraryVersion, version_id)
        version.status = "PROMOTED"
        db.get(LibraryAsset, version.library_asset_id).current_version_id = version_id

    source_v2 = _rights_upload(client, _png(2, [[(110, 120, 130, 255), (140, 150, 160, 255)]]))
    with factory() as db:
        v2_rights_snapshot = service.canonical_hash(
            service.rights_snapshot(db.get(LibraryRights, source_v2.json()["rights_id"]))
        )
    v2_rights = client.post(
        f"/api/v1/asset-center/rights/{source_v2.json()['rights_id']}/approve",
        headers=local_action,
        json={
            "expected_snapshot": v2_rights_snapshot,
            "evidence": "V2 测试图拥有者授权复核",
            "allowed_project_ids": [project_a, project_b],
            "permitted_uses": ["research"],
            "commercial_allowed": False,
        },
    )
    assert v2_rights.status_code == 200, v2_rights.text
    version2 = client.post(
        f"/api/v1/asset-center/assets/{asset['id']}/versions",
        json={"media_id": source_v2.json()["id"], "source_mode": "UPLOAD", "parent_version_id": version_id},
    )
    assert version2.status_code == 201, version2.text
    assert version2.json()["parent_version_id"] == version_id
    assert client.post(f"/api/v1/asset-center/versions/{version2.json()['id']}/qc").status_code == 200
    v2_grant = client.post(f"/api/v1/asset-center/versions/{version2.json()['id']}/grant", headers=local_action).json()
    v2_promoted = client.post(
        f"/api/v1/asset-center/versions/{version2.json()['id']}/promote",
        headers=local_action,
        json={"grant_id": v2_grant["grant_id"], "snapshot": v2_grant["snapshot"], "evidence": "V2 人工审核"},
    )
    assert v2_promoted.status_code == 200, v2_promoted.text
    latest_asset = client.get(f"/api/v1/asset-center/assets/{asset['id']}").json()
    selected_v2 = client.post(
        f"/api/v1/asset-center/assets/{asset['id']}/select-version",
        params={"version_id": version2.json()["id"], "expected_state_version": latest_asset["state_version"]},
    )
    assert selected_v2.status_code == 200, selected_v2.text
    assert selected_v2.json()["current_version"]["id"] == version2.json()["id"]
    assert assigned_b.json()["library_version_id"] == first["library_version_id"]
    with factory.begin() as db:
        db.delete(db.get(Project, project_b))
    with factory() as db:
        remaining_links = db.scalars(
            select(LibraryProjectLink).where(LibraryProjectLink.project_id == project_a)
        ).all()
        assert len(remaining_links) == 1
        assert remaining_links[0].library_version_id == version_id
        assert db.scalar(select(LibraryProjectLink.id).where(LibraryProjectLink.project_id == project_b)) is None
        assert db.scalar(select(RightsRecord.id).where(RightsRecord.project_id == project_b)) is None
        assert db.get(Asset, first["project_asset_id"]) is not None
        assert db.scalar(select(RightsRecord.id).where(RightsRecord.project_id == project_a)) is not None
        frozen_v1 = db.get(LibraryVersion, version_id)
        assert frozen_v1.status == "PROMOTED"
        frozen_v1_sha = hashlib.sha256(service.version_bytes(_settings, frozen_v1)).hexdigest()
        assert frozen_v1_sha == asset["versions"][0]["content_sha256"]

    saved = client.post(
        f"/api/v1/projects/{project_a}/assets/{first['project_asset_id']}/save-to-library",
        headers=local_action,
        json={"title": "林知远·全局收藏", "category": "character", "tags": ["复用"], "confirmed_rights": True},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["versions"][0]["content_sha256"] == asset["versions"][0]["content_sha256"]
    assert saved.json()["versions"][0]["status"] == "READY_FOR_REVIEW"
    with factory() as db:
        links = db.scalars(select(LibraryProjectLink).where(LibraryProjectLink.project_id == project_a)).all()
        assert len(links) == 1
        project_asset = db.get(Asset, first["project_asset_id"])
        project_rights_id = project_asset.provenance["rights_id"]
        from shine.comfyops.assets import require_rights as require_project_asset_rights

        require_project_asset_rights(db, project_a, project_rights_id)
    with factory.begin() as db:
        source_rights = db.get(LibraryRights, rights_id)
        source_rights.status = "REVOKED"
        source_rights.revoked_at = utcnow()
    with factory() as db:
        with pytest.raises(HTTPException):
            require_project_asset_rights(db, project_a, project_rights_id)


def test_stale_worker_recovery_keeps_uncertain_external_tasks_out_of_queue(api):
    from shine.asset_center.execution import _claim_next, recover_stale_projectless_tasks

    _client, factory, _settings = api
    old = utcnow() - timedelta(hours=1)
    with factory.begin() as db:
        not_sent = LibraryRenderTask(
            idempotency_key="stale-not-sent-0001",
            request_hash="a" * 64,
            kind="image",
            mode="T2I",
            payload={"mode": "T2I"},
            status="RUNNING",
            external_outcome="NOT_SENT",
            worker_id="worker-old",
            lease_owner="IMAGE:lease-old",
            created_at=old,
            updated_at=old,
            heartbeat_at=old,
        )
        unknown = LibraryRenderTask(
            idempotency_key="stale-unknown-0001",
            request_hash="b" * 64,
            kind="image",
            mode="T2I",
            payload={"mode": "T2I"},
            status="RUNNING",
            submit_intent_at=old,
            external_prompt_id="prompt-may-exist",
            external_outcome="UNKNOWN",
            worker_id="worker-old",
            lease_owner="IMAGE:lease-old",
            created_at=old,
            updated_at=old,
            heartbeat_at=old,
        )
        db.add_all([not_sent, unknown])
        db.flush()
        not_sent_id, unknown_id = not_sent.id, unknown.id

    assert recover_stale_projectless_tasks(factory) == 2
    with factory() as db:
        assert db.get(LibraryRenderTask, not_sent_id).status == "QUEUED"
        row = db.get(LibraryRenderTask, unknown_id)
        assert row.status == "UNKNOWN"
        assert row.external_outcome == "UNKNOWN"
        assert row.submit_intent_at is not None
        assert row.worker_id is None and row.lease_owner is None
    assert _claim_next(factory, "worker-new") == not_sent_id
    with factory() as db:
        assert db.get(LibraryRenderTask, unknown_id).status == "UNKNOWN"


def test_a_validation_sample_in_the_library_clears_the_material_family_gate(api):
    """Two doors, one renderer: validating in the workshop must count everywhere.

    A user who runs the single local validation sample in the asset centre has
    already produced the bytes the material queue wants as evidence.  Refusing
    them there - with no way to tell why - was the dead end this test pins shut.
    """
    _client, factory, _settings = api
    fingerprint = "9" * 64
    graph_sha = "8" * 64
    digest = "7" * 64
    with factory.begin() as db:
        rights = LibraryRights(
            source_type="authorized_local_upload",
            license_kind="USER_OWNED_FIXTURE",
            scope="asset",
            statement="Synthetic test fixture owned by the test author.",
            allowed_project_ids=["*"],
            permitted_uses=["research"],
            status="APPROVED",
            recorded_actor="test-user",
            approved_by="test-user",
        )
        asset = LibraryAsset(title="验证图", kind="image", category="character", created_by="test-user")
        db.add_all([rights, asset])
        db.flush()
        version = LibraryVersion(
            library_asset_id=asset.id,
            ordinal=1,
            filename="verified.png",
            kind="image",
            content_type="image/png",
            content_sha256=digest,
            storage_path="unused-test-fixture.png",
            byte_size=64,
            width=16,
            height=16,
            source_mode="T2I",
            rights_id=rights.id,
            provenance={},
            qc={"technical": "pass", "sha256": digest},
            status="READY_FOR_REVIEW",
            is_mock=False,
            created_by="test-user",
        )
        db.add(version)
        db.flush()
        task = LibraryRenderTask(
            idempotency_key="material-gate-from-library:1",
            request_hash="6" * 64,
            kind="image",
            mode="T2I",
            payload={"validation_only": True, "category": "character"},
            workflow_revision_hash=graph_sha,
            runtime_fingerprint=fingerprint,
            status="CANDIDATE_READY",
            external_outcome="SUCCEEDED",
            result_version_id=version.id,
        )
        db.add(task)
        db.flush()
        db.add(
            LibraryTaskAttempt(
                task_id=task.id,
                attempt_no=1,
                snapshot_hash="5" * 64,
                submit_stage="OUTPUT_STORED",
                status="SUCCEEDED",
                external_outcome="SUCCEEDED",
                output_sha256=digest,
                payload={"renderer_owned": True, "graph_sha256": graph_sha},
            )
        )

    with factory() as db:
        verified = image_runtime.render_verified_families(db, fingerprint)
    assert verified == {"character": task.id}, verified
    # ... and it must not leak into a different runtime identity.
    with factory() as db:
        assert image_runtime.render_verified_families(db, "4" * 64) == {}


def test_unpromoted_candidate_is_the_cover_until_a_version_is_adopted(api):
    """An asset with no adopted version still has a picture.

    ``current_version`` is only written by a promotion, so a freshly generated
    candidate used to reach the list as "no version" and every surface drew a
    placeholder for a picture that existed.  The list and the detail must both
    carry the newest version, and the adopted version must not move on its own.
    """
    client, _factory, _settings = api
    local_action = {"X-Shine-Local-Action": "1"}
    first_bytes = _png(2, [[(25, 35, 45, 255), (55, 65, 75, 255)]])
    first = _rights_upload(client, first_bytes).json()
    asset = client.post(
        "/api/v1/asset-center/assets",
        json={"title": "白玉京", "kind": "image", "category": "scene", "media_id": first["id"]},
    ).json()
    version_id = asset["versions"][0]["id"]

    for row in (
        client.get("/api/v1/asset-center/assets?q=白玉京").json()["items"][0],
        client.get(f"/api/v1/asset-center/assets/{asset['id']}").json(),
    ):
        assert row["current_version"] is None
        assert row["latest_version"]["id"] == version_id
        assert row["latest_version"]["status"] == "CANDIDATE"
        assert row["latest_version"]["media_url"] == f"/api/v1/asset-center/versions/{version_id}/media"
    # The address the list hands out really serves the candidate's bytes.
    served = client.get(f"/api/v1/asset-center/versions/{version_id}/media")
    assert served.status_code == 200 and served.content == first_bytes

    assert client.post(f"/api/v1/asset-center/versions/{version_id}/qc").json()["status"] == "READY_FOR_REVIEW"
    grant = client.post(f"/api/v1/asset-center/versions/{version_id}/grant", headers=local_action).json()
    promoted = client.post(
        f"/api/v1/asset-center/versions/{version_id}/promote",
        headers=local_action,
        json={"grant_id": grant["grant_id"], "snapshot": grant["snapshot"], "evidence": "reviewed fixture"},
    )
    assert promoted.status_code == 200 and promoted.json()["status"] == "PROMOTED"
    adopted = client.get(f"/api/v1/asset-center/assets/{asset['id']}").json()
    assert adopted["current_version"]["id"] == adopted["latest_version"]["id"] == version_id

    # A newer candidate joins the asset; the adopted version does not move.
    second = _rights_upload(client, _png(2, [[(90, 90, 90, 255), (120, 120, 120, 255)]])).json()
    newer = client.post(
        f"/api/v1/asset-center/assets/{asset['id']}/versions",
        json={"media_id": second["id"], "parent_version_id": version_id, "source_mode": "I2I"},
    )
    assert newer.status_code == 201, newer.text
    grown = client.get(f"/api/v1/asset-center/assets/{asset['id']}").json()
    assert grown["current_version"]["id"] == version_id
    assert grown["latest_version"]["id"] == newer.json()["id"]
    assert grown["latest_version"]["status"] == "CANDIDATE"


def test_finished_task_reports_its_result_version_and_the_persons_own_request(api):
    """A finished task shows the picture it produced and can be asked for again.

    The task row already names its result version and stores what was asked
    for.  Both are projected from that one row: the result in the library's own
    terms, the request as the image-job entry accepts it - with the person's
    words rather than the compiled prompt, and nothing the entry freezes again.
    """
    client, factory, _settings = api
    with factory.begin() as db:
        rights = LibraryRights(
            source_type="authorized_local_upload",
            license_kind="USER_OWNED_FIXTURE",
            scope="asset",
            statement="Synthetic test fixture owned by the test author.",
            allowed_project_ids=["*"],
            permitted_uses=["research"],
            status="APPROVED",
            recorded_actor="test-user",
            approved_by="test-user",
        )
        target = LibraryAsset(
            title="灯笼", kind="image", category="prop", state_version=3, created_by="test-user"
        )
        db.add_all([rights, target])
        db.flush()
        media = LibraryMedia(
            kind="image",
            purpose="generated",
            filename="lantern.png",
            content_type="image/png",
            sha256="b" * 64,
            storage_path="unused-lantern.png",
            byte_size=64,
            width=768,
            height=1024,
            rights_id=rights.id,
            created_by="shine-worker",
        )
        db.add(media)
        db.flush()
        version = LibraryVersion(
            library_asset_id=target.id,
            ordinal=2,
            filename="lantern.png",
            kind="image",
            content_type="image/png",
            content_sha256="b" * 64,
            storage_path="unused-lantern.png",
            byte_size=64,
            width=768,
            height=1024,
            source_mode="I2I",
            rights_id=rights.id,
            provenance={"source_media_id": media.id, "elapsed_seconds": 41.6},
            qc={"technical": "pass", "sha256": "b" * 64},
            status="READY_FOR_REVIEW",
            is_mock=False,
            created_by="shine-worker",
        )
        db.add(version)
        db.flush()
        task = LibraryRenderTask(
            idempotency_key="result-card-replay:1",
            request_hash="c" * 64,
            kind="image",
            mode="I2I",
            payload={
                "title": "灯笼",
                "user_prompt": "把灯笼改成蓝色",
                "prompt": "<style trigger word>, 把灯笼改成蓝色",
                "negative_prompt": "compiled negative prompt",
                "category": "prop",
                "references": [
                    {"media_id": "media-ref-1", "order": 0, "role": "canvas", "sha256": "d" * 64,
                     "rights_snapshot": {"id": "frozen"}, "width": 768, "height": 1024},
                    {"version_id": "version-ref-2", "order": 1, "role": "style"},
                ],
                "mask": {"media_id": "media-mask-1", "sha256": "e" * 64},
                "output": {"width": 768, "height": 1024},
                "transparent": False,
                "validation_only": True,
                "image_engine": "moss_krea2",
                "engine_params": {"refiner_denoise": 0.35, "moss_variant": "sft", "use_moss_fast_lora": False},
                "style_preset": "preset-ink",
                "style_loras": [
                    {"lora_id": "lora-1", "sha256": "a" * 64, "strength_model": 0.8,
                     "trigger_word": "<style>", "negative_trigger_word": "blurry"},
                ],
                "style_sampling": {"steps": 8},
                "target_asset_id": target.id,
                "parent_version_id": "version-parent-1",
                "expected_asset_state_version": 1,
                "graph_references": [{"media_id": "media-ref-1"}],
                "reference_slot_map": {"LoadImage.image": {"media_id": "media-ref-1", "slot": 1}},
            },
            runtime_fingerprint="9" * 64,
            status="CANDIDATE_READY",
            external_outcome="SUCCEEDED",
            result_version_id=version.id,
        )
        db.add(task)
        db.flush()
        task_id, version_id, media_id, target_id = task.id, version.id, media.id, target.id

    task = client.get(f"/api/v1/asset-center/image-jobs/{task_id}").json()
    assert task["result_version"] == {
        "id": version_id, "asset_id": target_id, "asset_title": "灯笼", "asset_category": "prop",
        "ordinal": 2, "status": "READY_FOR_REVIEW", "kind": "image", "filename": "lantern.png",
        "content_type": "image/png", "width": 768, "height": 1024, "sha256": "b" * 64, "is_mock": False,
        "media_id": media_id, "media_url": f"/api/v1/asset-center/versions/{version_id}/media",
    }
    assert task["elapsed_seconds"] == 42
    assert task["request"] == {
        "title": "灯笼",
        "mode": "I2I",
        "prompt": "把灯笼改成蓝色",
        "category": "prop",
        "references": [
            {"media_id": "media-ref-1", "order": 0, "role": "canvas"},
            {"version_id": "version-ref-2", "order": 1, "role": "style"},
        ],
        "mask_media_id": "media-mask-1",
        "output": {"width": 768, "height": 1024},
        "candidate_count": 1,
        "transparent": False,
        "validation_only": True,
        "character_sheet": False,
        "character_sheet_mode": False,
        "scene_sheet_mode": False,
        "image_engine": "moss_krea2",
        "engine_params": {"refiner_denoise": 0.35, "moss_variant": "sft", "use_moss_fast_lora": False},
        "style_preset": "preset-ink",
        "style_loras": [{"lora_id": "lora-1", "sha256": "a" * 64, "strength_model": 0.8}],
        "target_asset_id": target_id,
        "parent_version_id": "version-parent-1",
        # The state version of the asset as it is now, not as it was then.
        "expected_asset_state_version": 3,
    }
    for server_frozen in ("negative_prompt", "graph_references", "reference_slot_map", "style_sampling", "seed"):
        assert server_frozen not in task["request"]

    # Reading the task re-submits nothing: the finished row is exactly as left.
    with factory() as db:
        row = db.get(LibraryRenderTask, task_id)
        assert row.status == "CANDIDATE_READY" and row.external_outcome == "SUCCEEDED"

    # A task that has not produced anything yet reports no result at all, and
    # an unset project stays unset rather than becoming a null the entry rejects.
    pending = client.post(
        "/api/v1/asset-center/image-jobs",
        json={"idempotency_key": "result-card-pending-01", "mode": "T2I", "prompt": "a lantern",
              "category": "prop"},
    ).json()["items"][0]
    assert "result_version" not in pending
    assert pending["request"]["prompt"] == "a lantern"
    assert "project_id" not in pending["request"]
    assert "target_asset_id" not in pending["request"]
