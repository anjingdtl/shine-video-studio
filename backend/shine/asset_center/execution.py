"""Execute global image candidates through Shine's existing Worker and GPU lease.

T2I uses the pinned Qwen T2I graph. Edit modes use the separately pinned native
Qwen edit graph only after live node validation; no mode silently falls back to
T2I. This module never starts another renderer or worker.
"""

from __future__ import annotations

import hashlib
import mimetypes
import time
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from shine.asset_center import service
from shine.asset_center.character_sheet import (
    CHARACTER_SHEET_BASE_SAMPLING,
    CHARACTER_SHEET_LAYOUT_VERSION,
    CHARACTER_SHEET_LORA_SAMPLING,
    CHARACTER_SHEET_OPERATION,
    CHARACTER_SHEET_SOURCE_MODE,
    STEP_SPECS,
    build_step_prompts,
    compose_character_sheet,
    step_dimensions,
)
from shine.asset_center.contracts import (
    QWEN_EDIT_COMMIT,
    build_qwen_edit_graph,
    canonical_hash,
    composite_masked_png,
    cutout_png_by_mask,
    qwen_edit_adapter_hash,
    validate_rgba_output,
)
from shine.asset_center.models import (
    LibraryAsset,
    LibraryMedia,
    LibraryRenderTask,
    LibraryRights,
    LibraryTaskAttempt,
    LibraryVersion,
)
from shine.asset_center.scene_sheet import SCENE_SHEET_OPERATION
from shine.comfy.client import ComfyUIClient
from shine.comfy.workflow import graph_hash
from shine.comfyops.loras import StyleLoraError, image_style_payload, resolve_live_image_loras
from shine.comfyops.scheduler import resource_slot
from shine.materialprep import execution as image_execution
from shine.materialprep import qwen_workflow
from shine.materialprep.engines import moss_krea2
from shine.materialprep.engines.base import GraphStage
from shine.materialprep.engines.registry import ENGINE_MOSS_KREA2, ENGINE_QWEN_2_1
from shine.models import utcnow
from shine.security import probe_upload, verify_upload
from shine.services import add_audit

_IMAGE_BUDGET_MB = image_execution.IMAGE_BUDGET_MB
_POLL_INTERVAL_S = image_execution.POLL_INTERVAL_S
_POLL_LIMIT = image_execution.POLL_LIMIT


def _claim_next(
    factory,
    worker_id: str,
    *,
    task_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> str | None:
    if task_ids is not None and not task_ids:
        return None
    with factory() as db:
        stmt = (
            select(LibraryRenderTask)
            .where(
                LibraryRenderTask.kind == "image",
                LibraryRenderTask.mode.in_({"T2I", "I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"}),
                LibraryRenderTask.status == "QUEUED",
                LibraryRenderTask.external_outcome == "NOT_SENT",
            )
            .order_by(LibraryRenderTask.created_at, LibraryRenderTask.id)
            .limit(1)
        )
        if task_ids is not None:
            stmt = stmt.where(LibraryRenderTask.id.in_(tuple(task_ids)))
        row = db.scalar(stmt)
        if row is None:
            return None
        result = db.execute(
            update(LibraryRenderTask)
            .where(
                LibraryRenderTask.id == row.id,
                LibraryRenderTask.state_version == row.state_version,
                LibraryRenderTask.status == "QUEUED",
                LibraryRenderTask.external_outcome == "NOT_SENT",
            )
            .values(
                status="RUNNING",
                worker_id=worker_id,
                heartbeat_at=utcnow(),
                state_version=row.state_version + 1,
                updated_at=utcnow(),
            )
        )
        if result.rowcount != 1:
            db.rollback()
            return None
        db.commit()
        return row.id


def _load_task(factory, task_id: str) -> tuple[dict[str, Any], int]:
    with factory() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None:
            raise RuntimeError("LIBRARY_TASK_MISSING")
        return dict(task.payload or {}), task.state_version


def _heartbeat(factory, task_id: str, worker_id: str, expected_state: int) -> None:
    with factory.begin() as db:
        db.execute(
            update(LibraryRenderTask)
            .where(
                LibraryRenderTask.id == task_id,
                LibraryRenderTask.worker_id == worker_id,
                LibraryRenderTask.state_version == expected_state,
                LibraryRenderTask.status == "RUNNING",
            )
            .values(heartbeat_at=utcnow(), updated_at=utcnow())
        )


def _open_attempt(
    factory,
    task_id: str,
    worker_id: str,
    payload: dict[str, Any],
    graph_sha: str,
    fingerprint: str,
    width: int,
    height: int,
    seed: int,
    renderer: dict[str, Any],
    prompt_inputs: dict[str, Any] | None = None,
) -> tuple[str, int]:
    with factory() as db:
        task_row = db.get(LibraryRenderTask, task_id)
        request_hash = task_row.request_hash if task_row else ""
    snapshot = canonical_hash(
        {
            "task_id": task_id,
            "request_hash": request_hash,
            "payload": payload,
            "graph_sha256": graph_sha,
            "runtime_fingerprint": fingerprint,
            "output_node_id": qwen_workflow.OUTPUT_NODE,
            "seed": seed,
            "width": width,
            "height": height,
        }
    )
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.status != "RUNNING" or task.worker_id != worker_id:
            raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
        if task.external_outcome != "NOT_SENT" or task.submit_intent_at is not None:
            raise RuntimeError("LIBRARY_TASK_ALREADY_SUBMITTED")
        attempt_no = (
            db.scalar(
                select(LibraryTaskAttempt.attempt_no)
                .where(LibraryTaskAttempt.task_id == task_id)
                .order_by(LibraryTaskAttempt.attempt_no.desc())
                .limit(1)
            )
            or 0
        ) + 1
        attempt = LibraryTaskAttempt(
            task_id=task_id,
            attempt_no=attempt_no,
            snapshot_hash=snapshot,
            submit_stage="SUBMIT_INTENT",
            status="SUBMIT_INTENT",
            external_outcome="NOT_SENT",
            payload={
                "graph_sha256": graph_sha,
                "runtime_fingerprint": fingerprint,
                "output_node_id": qwen_workflow.OUTPUT_NODE,
                "output_class_type": qwen_workflow.OUTPUT_CLASS_TYPE,
                "model_revision": qwen_workflow.MODEL_REVISION,
                "template_commit": QWEN_EDIT_COMMIT if payload.get("mode") != "T2I" else qwen_workflow.TEMPLATE_COMMIT,
                "adapter_hash": qwen_edit_adapter_hash(str(payload.get("mode")))
                if payload.get("mode") in {"I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"}
                else None,
                "seed": seed,
                "width": width,
                "height": height,
                "renderer_owned": bool(renderer.get("renderer_owned")),
                "renderer_instance_id": str(renderer.get("renderer_instance_id") or ""),
                **image_style_payload(payload),
                **({key: prompt_inputs[key] for key in ("prompt", "negative_prompt")} if prompt_inputs else {}),
            },
        )
        db.add(attempt)
        task.submit_intent_at = utcnow()
        task.workflow_revision_hash = graph_sha
        task.runtime_fingerprint = fingerprint
        task.state_version += 1
        task.heartbeat_at = utcnow()
        task.updated_at = utcnow()
        db.flush()
        return attempt.id, task.state_version


def _open_local_attempt(
    factory, task_id: str, worker_id: str, payload: dict[str, Any], operation_hash: str, expected_state: int
) -> str:
    with factory() as db:
        task_row = db.get(LibraryRenderTask, task_id)
        request_hash = task_row.request_hash if task_row else ""
    snapshot_hash = canonical_hash(
        {"task_id": task_id, "request_hash": request_hash, "operation_hash": operation_hash, "payload": payload}
    )
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if (
            task is None
            or task.status != "RUNNING"
            or task.worker_id != worker_id
            or task.state_version != expected_state
            or task.submit_intent_at is not None
            or task.external_outcome != "NOT_SENT"
        ):
            raise RuntimeError("LIBRARY_LOCAL_TASK_CLAIM_LOST")
        attempt_no = (
            db.scalar(
                select(LibraryTaskAttempt.attempt_no)
                .where(LibraryTaskAttempt.task_id == task_id)
                .order_by(LibraryTaskAttempt.attempt_no.desc())
                .limit(1)
            )
            or 0
        ) + 1
        attempt = LibraryTaskAttempt(
            task_id=task_id,
            attempt_no=attempt_no,
            snapshot_hash=snapshot_hash,
            submit_stage="LOCAL_OPERATION",
            status="RUNNING",
            external_outcome="NOT_SENT",
            payload={"operation": "MASK_CUTOUT_V1", "operation_hash": operation_hash},
        )
        db.add(attempt)
        task.workflow_revision_hash = operation_hash
        task.state_version += 1
        task.heartbeat_at = utcnow()
        task.updated_at = utcnow()
        db.flush()
        return attempt.id


def _set_attempt_and_task(
    factory,
    task_id: str,
    attempt_id: str,
    *,
    task_status: str,
    attempt_status: str,
    outcome: str,
    error_code: str | None = None,
    prompt_id: str | None = None,
    output_sha256: str | None = None,
    result_version_id: str | None = None,
    expected_state: int | None = None,
    details: dict[str, Any] | None = None,
) -> int | None:
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        attempt = db.get(LibraryTaskAttempt, attempt_id)
        if task is None or attempt is None:
            return None
        if expected_state is not None and task.state_version != expected_state:
            return None
        task.status = task_status
        task.external_outcome = outcome
        task.external_prompt_id = prompt_id or task.external_prompt_id
        task.error_code = error_code
        task.result_version_id = result_version_id
        task.state_version += 1
        task.heartbeat_at = utcnow()
        task.updated_at = utcnow()
        if task_status in {"CANDIDATE_READY", "QC_FAILED", "FAILED", "UNKNOWN", "BLOCKED_CAPABILITY", "CANCELLED"}:
            task.worker_id = None
            task.lease_owner = None
        attempt.status = attempt_status
        attempt.external_outcome = outcome
        attempt.external_prompt_id = prompt_id or attempt.external_prompt_id
        attempt.error_code = error_code
        attempt.output_sha256 = output_sha256
        attempt.submit_stage = task_status
        if details:
            attempt.payload = {**(attempt.payload or {}), "details": {**details}}
        return task.state_version


def _poll_with_heartbeat(
    client: ComfyUIClient, factory, task_id: str, worker_id: str, state_version: int, prompt_id: str
) -> dict[str, Any]:
    for index in range(_POLL_LIMIT):
        history = client.history(prompt_id)
        entry = history.get(prompt_id)
        if entry:
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                raise image_execution.ImageExecutionError("IMAGE_EXECUTION_FAILED", prompt_id=prompt_id)
            if entry.get("outputs") or status.get("completed"):
                return entry
        if index and index % 15 == 0:
            _heartbeat(factory, task_id, worker_id, state_version)
        time.sleep(_POLL_INTERVAL_S)
    raise image_execution.ImageExecutionError("IMAGE_OUTCOME_RECONCILIATION_REQUIRED", prompt_id=prompt_id)


def _save_candidate(
    factory,
    settings,
    task_id: str,
    payload: dict[str, Any],
    content: bytes,
    graph_sha: str,
    fingerprint: str,
    prompt_id: str,
    renderer: dict[str, Any],
    attempt_id: str | None = None,
    *,
    elapsed_seconds: int | None = None,
    extra_provenance: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    filename = f"shine-assets-{task_id[:8]}.png"
    content_type = verify_upload("image", filename, content, settings.max_upload_bytes)
    media_info = probe_upload("image", content, content_type)
    digest = hashlib.sha256(content).hexdigest()
    for reference in payload.get("references") or []:
        _read_reference(factory, settings, reference)
    if payload.get("mask"):
        _read_mask(factory, settings, payload["mask"])
    _verify_parent_snapshot(factory, settings, payload)
    from shine.media.output_layout import (
        ensure_storage_writable,
        output_root,
        store_library_asset,
    )

    with factory() as db:
        ensure_storage_writable(db)
        root = output_root(db, settings)
    storage_path, stored_name = store_library_asset(
        None, settings, content, digest,
        kind="image",
        base=str(payload.get("title") or "图片候选"),
        extension=".png",
        root=root,
    )
    filename = stored_name
    expected = payload.get("output") or {}
    dimensions_match = media_info.width == expected.get("width") and media_info.height == expected.get("height")

    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.external_prompt_id != prompt_id:
            raise RuntimeError("LIBRARY_TASK_PROMPT_ID_CHANGED")
        version = db.get(LibraryVersion, task.result_version_id) if task.result_version_id else None
        if version:
            if version.content_sha256 != digest or (version.provenance or {}).get("task_id") != task_id:
                raise RuntimeError("LIBRARY_CANDIDATE_ADOPTION_CONFLICT")
            storage_path = version.storage_path
            filename = version.filename
        else:
            if payload.get("alpha_operation") == "MASK_CUTOUT_V1":
                source_ref = (payload.get("references") or [])[0]
                source_row = (
                    db.get(LibraryMedia, source_ref.get("media_id"))
                    if source_ref.get("media_id")
                    else db.get(LibraryVersion, source_ref.get("version_id"))
                )
                source_rights = db.get(LibraryRights, source_row.rights_id) if source_row else None
                service.require_rights(source_rights, usage_scope="local")
                if source_rights is None or canonical_hash(service.rights_snapshot(source_rights)) != canonical_hash(
                    source_ref.get("rights_snapshot") or {}
                ):
                    raise RuntimeError("LIBRARY_SOURCE_RIGHTS_CHANGED")
                rights = LibraryRights(
                    source_type="inherited_image_rights",
                    license_kind=source_rights.license_kind,
                    scope="asset",
                    statement=f"手动画布去背景结果继承底图授权：{source_rights.statement}",
                    subject=source_rights.subject,
                    allowed_project_ids=list(source_rights.allowed_project_ids or []),
                    permitted_uses=list(source_rights.permitted_uses or []),
                    commercial_allowed=source_rights.commercial_allowed,
                    status="APPROVED",
                    recorded_actor="shine-worker",
                    approved_by=source_rights.approved_by,
                    expires_at=source_rights.expires_at,
                )
            else:
                rights = _new_image_output_rights(db, payload)
            db.add(rights)
            db.flush()
            media = LibraryMedia(
                kind="image",
                purpose="generated",
                filename=filename,
                content_type=content_type,
                sha256=digest,
                storage_path=storage_path,
                byte_size=len(content),
                width=media_info.width,
                height=media_info.height,
                duration_s=None,
                rights_id=rights.id,
                created_by="shine-worker",
            )
            db.add(media)
            db.flush()
            category = str(payload.get("category") or "other")
            if payload.get("target_asset_id"):
                asset = db.get(LibraryAsset, payload["target_asset_id"])
                parent = db.get(LibraryVersion, payload.get("parent_version_id"))
                if asset is None or parent is None or parent.library_asset_id != asset.id:
                    raise RuntimeError("LIBRARY_IMAGE_PARENT_CHANGED")
            else:
                title = str(payload.get("title") or f"{category} 图片候选").strip()[:200]
                if int(payload.get("candidate_index", 0)):
                    title = f"{title} · 候选 {int(payload['candidate_index']) + 1}"[:200]
                asset = LibraryAsset(title=title, kind="image", category=category, tags=[], created_by="shine-worker")
                db.add(asset)
                db.flush()
            manifest = list(payload.get("references") or [])
            if payload.get("parent_version_id"):
                manifest.append(
                    {
                        "order": len(manifest),
                        "role": "asset_parent",
                        "version_id": payload["parent_version_id"],
                        "rights_snapshot": (payload.get("parent_version_snapshot") or {}).get("rights_snapshot"),
                    }
                )
            if payload.get("mask"):
                manifest.append(
                    {
                        "order": len(manifest),
                        "role": "mask",
                        "media_id": payload["mask"]["media_id"],
                        "mask_sha256": payload["mask"]["sha256"],
                        "rights_snapshot": payload["mask"].get("rights_snapshot"),
                    }
                )
            version = service.create_version_from_media(
                db,
                settings,
                asset=asset,
                media=media,
                actor="shine-worker",
                source_mode=str(payload.get("mode") or "T2I"),
                prompt=str(payload.get("prompt") or ""),
                parent_version_id=payload.get("parent_version_id"),
                workflow_revision_hash=graph_sha,
                references_manifest=manifest,
                provenance={
                    "source": "shine_assets_image_worker",
                    "task_id": task_id,
                    "external_prompt_id": prompt_id,
                    "output_node_id": qwen_workflow.OUTPUT_NODE,
                    "runtime_fingerprint": fingerprint,
                    "model_revision": None if payload.get("alpha_operation") else qwen_workflow.MODEL_REVISION,
                    "template_commit": "MASK_CUTOUT_V1"
                    if payload.get("alpha_operation")
                    else QWEN_EDIT_COMMIT
                    if payload.get("mode") != "T2I"
                    else qwen_workflow.TEMPLATE_COMMIT,
                    "usage_scope": "RESEARCH_AND_EVALUATION_ONLY",
                    "renderer_owned": bool(renderer.get("renderer_owned")),
                    "candidate_index": payload.get("candidate_index", 0),
                    "target_asset_id": payload.get("target_asset_id"),
                    "parent_version_id": payload.get("parent_version_id"),
                    "target_asset_state_version": payload.get("expected_asset_state_version"),
                    "transparent": bool(payload.get("transparent")),
                    "validation_only": bool(payload.get("validation_only")),
                    **({"elapsed_seconds": max(0, int(elapsed_seconds))} if elapsed_seconds is not None else {}),
                    **(extra_provenance or {}),
                    **(_moss_provenance(db, task) if payload.get("image_engine") == ENGINE_MOSS_KREA2 else {}),
                    **image_style_payload(payload),
                },
            )
            version.qc = {
                "technical": "PENDING",
                "semantic": "PENDING_HUMAN_REVIEW",
                "dimensions_match_request": dimensions_match,
                "sha256": digest,
            }
            task.result_version_id = version.id
            add_audit(
                db,
                "shine-worker",
                "LIBRARY_IMAGE_CANDIDATE_STORED",
                "library_version",
                version.id,
                {"task_id": task_id, "sha256": digest, "prompt_id": prompt_id, "graph_sha256": graph_sha},
            )
            db.flush()
        version_id = version.id

    from shine.media.artifacts import safe_asset_path
    from shine.quality.technical import _full_decode_check

    path = safe_asset_path(root, storage_path)
    decoded = _full_decode_check(path, settings.ffmpeg_path)
    qc = {
        "technical": decoded.status,
        "decode": decoded.model_dump(),
        "dimensions": {"width": media_info.width, "height": media_info.height},
        "dimensions_match_request": dimensions_match,
        "sha256": digest,
        "semantic": "PENDING_HUMAN_REVIEW",
        "is_mock": False,
    }
    mode_contract_pass = True
    if payload.get("mask"):
        qc["mask_composite"] = {
            "applied_sha256": payload["mask"].get("sha256"),
            "changed_pixels": payload["mask"].get("changed_pixels"),
            "retained_pixels": payload["mask"].get("retained_pixels"),
            "semantics": payload["mask"].get("semantics"),
        }
    if payload.get("transparent"):
        try:
            qc["alpha"] = validate_rgba_output(content)
        except Exception as exc:  # noqa: BLE001 - alpha is a QC failure, not an unknown submit
            qc["alpha"] = {"status": "failed", "error_code": getattr(exc, "detail", None)}
            mode_contract_pass = False
    with factory.begin() as db:
        version = db.get(LibraryVersion, version_id)
        task = db.get(LibraryRenderTask, task_id)
        if version is None or task is None or task.external_prompt_id != prompt_id:
            raise RuntimeError("LIBRARY_CANDIDATE_ADOPTION_CONFLICT")
        passed = decoded.status == "pass" and dimensions_match and mode_contract_pass
        version.qc = qc
        version.status = "READY_FOR_REVIEW" if passed else "QC_FAILED"
        version_id = version.id
        task.result_version_id = version.id
        task.status = "CANDIDATE_READY" if passed else "QC_FAILED"
        external_outcome = "NOT_SENT" if payload.get("alpha_operation") else "SUCCEEDED"
        task.external_outcome = external_outcome
        task.error_code = None if passed else "IMAGE_TECHNICAL_QC_FAILED"
        task.state_version += 1
        task.updated_at = utcnow()
        task.heartbeat_at = utcnow()
        task.worker_id = None
        task.lease_owner = None
        if attempt_id:
            attempt = db.get(LibraryTaskAttempt, attempt_id)
            if attempt:
                attempt.status = task.status
                attempt.external_outcome = external_outcome
                attempt.output_sha256 = digest
                attempt.submit_stage = "LOCAL_OUTPUT_STORED" if payload.get("alpha_operation") else "OUTPUT_STORED"
                attempt.payload = {**(attempt.payload or {}), "version_id": version.id}
        add_audit(db, "shine-worker", "LIBRARY_IMAGE_CANDIDATE_QC", "library_version", version.id, qc)
    return version_id, digest, "CANDIDATE_READY" if passed else "QC_FAILED"


def _read_reference(factory, settings, reference: dict[str, Any]) -> tuple[bytes, str]:
    """Recheck the snapshotted rights and digest immediately before execution."""
    with factory() as db:
        if reference.get("media_id"):
            row = db.get(LibraryMedia, reference["media_id"])
            if row is None or row.kind != "image" or row.purpose in {"mask", moss_krea2.INTERMEDIATE_PURPOSE}:
                raise RuntimeError("LIBRARY_REFERENCE_CHANGED")
            from shine.media.output_layout import output_root

            content = service.media_bytes(settings, row, root=output_root(db, settings))
            content_type = row.content_type
            digest = row.sha256
            rights = service.require_rights(db.get(LibraryRights, row.rights_id), usage_scope="local")
        else:
            row = db.get(LibraryVersion, reference.get("version_id"))
            if row is None or row.kind != "image" or row.status != "PROMOTED" or row.is_mock:
                raise RuntimeError("LIBRARY_REFERENCE_CHANGED")
            from shine.media.output_layout import output_root

            content = service.version_bytes(settings, row, root=output_root(db, settings))
            content_type = row.content_type
            digest = row.content_sha256
            rights = service.require_version_rights(db, row, usage_scope="local")
        if canonical_hash(service.rights_snapshot(rights)) != canonical_hash(reference.get("rights_snapshot") or {}):
            raise RuntimeError("LIBRARY_RIGHTS_SNAPSHOT_CHANGED")
        if digest != reference.get("sha256") or hashlib.sha256(content).hexdigest() != digest:
            raise RuntimeError("LIBRARY_REFERENCE_HASH_CHANGED")
        return content, content_type


def _read_mask(factory, settings, mask_info: dict[str, Any]) -> bytes:
    if not mask_info or not mask_info.get("media_id"):
        raise RuntimeError("LIBRARY_MASK_MISSING")
    with factory() as db:
        row = db.get(LibraryMedia, mask_info["media_id"])
        if row is None or row.kind != "image" or row.purpose != "mask":
            raise RuntimeError("LIBRARY_MASK_CHANGED")
        rights = service.require_rights(db.get(LibraryRights, row.rights_id), usage_scope="local")
        if canonical_hash(service.rights_snapshot(rights)) != canonical_hash(mask_info.get("rights_snapshot") or {}):
            raise RuntimeError("LIBRARY_MASK_RIGHTS_CHANGED")
        from shine.media.output_layout import output_root

        content = service.media_bytes(settings, row, root=output_root(db, settings))
        if row.sha256 != mask_info.get("sha256") or hashlib.sha256(content).hexdigest() != row.sha256:
            raise RuntimeError("LIBRARY_MASK_HASH_CHANGED")
        return content


def _verify_parent_snapshot(factory, settings, payload: dict[str, Any]) -> None:
    snapshot = payload.get("parent_version_snapshot")
    if not snapshot:
        return
    with factory() as db:
        version = db.get(LibraryVersion, snapshot.get("version_id"))
        if version is None or version.status != "PROMOTED" or version.is_mock:
            raise RuntimeError("LIBRARY_PARENT_VERSION_CHANGED")
        rights = service.require_version_rights(db, version, usage_scope="local")
        if version.content_sha256 != snapshot.get("sha256") or version.rights_id != snapshot.get("rights_id"):
            raise RuntimeError("LIBRARY_PARENT_VERSION_CHANGED")
        if canonical_hash(service.rights_snapshot(rights)) != canonical_hash(snapshot.get("rights_snapshot") or {}):
            raise RuntimeError("LIBRARY_PARENT_RIGHTS_CHANGED")
        from shine.media.output_layout import output_root

        service.version_bytes(settings, version, root=output_root(db, settings))


def _reference_prompt(prompt: str, references: list[dict[str, Any]]) -> str:
    roles = {
        "canvas": "the edit target",
        "subject": "the edit target and subject",
        "face": "the face reference",
        "garment": "the garment reference",
        "hair": "the hair reference",
        "shoe": "the shoe reference",
        "bag": "the bag reference",
        "hat": "the hat reference",
        "prop": "the prop reference",
        "scene": "the scene reference",
        "style": "the style reference",
        "accessory": "the accessory reference",
        "mask_annotation": (
            "the binary edit mask; white pixels are selected for editing "
            "and black pixels must be preserved"
        ),
    }
    mapping = "; ".join(
        f"<image{index}> is {roles.get(str(row.get('role')), str(row.get('role')))}"
        for index, row in enumerate(references, 1)
    )
    return f"{prompt.strip()}\n\nReference image map (use each assigned image): {mapping}"


def _edit_graph(
    client,
    payload: dict[str, Any],
    width: int,
    height: int,
    seed: int,
    reference_contents: list[tuple[bytes, str]],
    *,
    object_info: dict | None = None,
    style_loras=(),
) -> dict[str, Any]:
    references = sorted(
        payload.get("graph_references") or payload.get("references") or [], key=lambda row: row["order"]
    )
    if not references:
        raise RuntimeError("QWEN_EDIT_SOURCE_REQUIRED")
    uploaded_names: list[str] = []
    for reference, (content, content_type) in zip(references, reference_contents, strict=True):
        extension = mimetypes.guess_extension(content_type) or ".img"
        if extension == ".jpe":
            extension = ".jpg"
        uploaded = client.upload_image(
            f"{reference['sha256']}{extension}",
            content,
            subfolder="",
            content_type=content_type,
        )
        name = str(uploaded.get("name") or "")
        if not name or "/" in name or "\\" in name:
            raise RuntimeError("COMFY_INPUT_UPLOAD_RESPONSE_INVALID")
        uploaded_names.append(name)
    mode = str(payload.get("mode") or "I2I")
    graph = build_qwen_edit_graph(
        prompt=_reference_prompt(str(payload.get("prompt") or ""), references),
        negative_prompt=str(payload.get("negative_prompt") or ""),
        uploaded_names=uploaded_names,
        width=width,
        height=height,
        seed=seed,
        style_loras=style_loras,
        **(payload.get("style_sampling") or {}),
    )
    if object_info is None:
        object_info = client.object_info()
    from shine.comfy.workflow import validate_against_object_info, validate_graph

    validate_graph(graph, required_nodes=[str(node["class_type"]) for node in graph.values()])
    report = validate_against_object_info(graph, {}, object_info)
    if report["missing_nodes"] or report["missing_inputs"]:
        raise RuntimeError("QWEN_EDIT_WORKFLOW_CONTRACT_CHANGED")
    if mode == "INPAINT":
        # The pinned official edit graph has no mask input. The actual mask is
        # applied after harvest, with exact-pixel preservation enforced below.
        if not (payload.get("mask") or {}).get("sha256"):
            raise RuntimeError("LIBRARY_MASK_MISSING")
    return graph


def _new_image_output_rights(db, payload: dict[str, Any]) -> LibraryRights:
    source_rights_rows = []
    source_entries = list(payload.get("references") or [])
    if payload.get("parent_version_snapshot"):
        source_entries.append(payload["parent_version_snapshot"])
    if payload.get("mask"):
        source_entries.append(payload["mask"])
    seen_source_ids: set[tuple[str, str]] = set()
    for source in source_entries:
        media_id = source.get("media_id")
        version_id = source.get("version_id")
        identity = ("media", str(media_id)) if media_id else ("version", str(version_id))
        if identity in seen_source_ids:
            continue
        seen_source_ids.add(identity)
        source_row = db.get(LibraryMedia, media_id) if media_id else db.get(LibraryVersion, version_id)
        if isinstance(source_row, LibraryVersion):
            source_rights = service.require_version_rights(db, source_row, usage_scope="local")
        else:
            source_rights = service.require_rights(
                db.get(LibraryRights, source_row.rights_id) if source_row else None,
                usage_scope="local",
            )
        expected_snapshot = source.get("rights_snapshot") or {}
        current_snapshot = canonical_hash(service.rights_snapshot(source_rights)) if source_rights else None
        if source_rights is None or current_snapshot != canonical_hash(expected_snapshot):
            raise RuntimeError("LIBRARY_SOURCE_RIGHTS_CHANGED")
        expected_sha = source.get("sha256")
        actual_sha = source_row.sha256 if isinstance(source_row, LibraryMedia) else source_row.content_sha256
        if expected_sha and actual_sha != expected_sha:
            raise RuntimeError("LIBRARY_SOURCE_HASH_CHANGED")
        source_rights_rows.append(source_rights)

    project_scopes = [
        set(row.allowed_project_ids or [])
        for row in source_rights_rows
        if "*" not in (row.allowed_project_ids or [])
    ]
    allowed_project_ids = (
        sorted(set.intersection(*project_scopes)) if project_scopes else ["*"]
    ) if source_rights_rows else []
    moss = payload.get("image_engine") == ENGINE_MOSS_KREA2
    label = "MOSS + Krea 2" if moss else "Qwen-Image-2.1"
    return LibraryRights(
        source_type="moss_krea2_derived_output" if moss else "qwen_derived_output",
        license_kind="KREA_COMMUNITY_WITH_SOURCE_RESTRICTIONS" if moss else "QWEN_RESEARCH_WITH_SOURCE_RESTRICTIONS",
        scope="asset",
        statement=f"{label} 输出；仅研究用途，来源授权范围继续适用。授权不会由模型自动产生。",
        subject=f"{label} model output with inherited source restrictions",
        allowed_project_ids=allowed_project_ids,
        permitted_uses=["research"],
        commercial_allowed=False,
        status="DECLARED",
        recorded_actor="shine-worker",
        expires_at=min((row.expires_at for row in source_rights_rows if row.expires_at), default=None),
    )


def _resolve_image_engine(factory, settings, payload: dict, family: str, renderer: dict) -> dict:
    kind = "validation" if payload.get("validation_only") else "production"
    if payload.get("image_engine") == ENGINE_MOSS_KREA2:
        return image_execution.resolve_runtime(
            factory, settings, family, kind=kind, engine_id=ENGINE_MOSS_KREA2, engine_payload=payload,
            renderer_owned=bool(renderer.get("renderer_owned")),
        )
    return image_execution.resolve_runtime(factory, settings, family, kind=kind)


def _execute_one(factory, settings, task_id: str, worker_id: str) -> None:
    started_mono = time.monotonic()
    payload, expected_state = _load_task(factory, task_id)
    mode = str(payload.get("mode") or "T2I")
    engine_id = payload.get("image_engine", ENGINE_QWEN_2_1)
    if engine_id not in {ENGINE_QWEN_2_1, ENGINE_MOSS_KREA2} or (
        engine_id == ENGINE_MOSS_KREA2 and mode not in moss_krea2.SPEC.supported_modes
    ):
        _finish_without_submit(factory, task_id, "BLOCKED_CAPABILITY", "ENGINE_MODE_UNSUPPORTED")
        return
    is_moss = engine_id == ENGINE_MOSS_KREA2
    category = str(payload.get("category") or "")
    family = "scene" if category == "scene" else "prop" if category == "prop" else "character"
    if mode == "RGBA" and payload.get("alpha_operation") == "MASK_CUTOUT_V1":
        _execute_mask_cutout(factory, settings, task_id, worker_id, payload, expected_state)
        return
    if mode == "I2I" and payload.get("i2i_operation") == CHARACTER_SHEET_OPERATION:
        _execute_character_sheet(factory, settings, task_id, worker_id, payload, expected_state)
        return
    if mode == "T2I" and family == "character" and bool(payload.get("character_sheet_mode")):
        _execute_t2i_character_sheet(factory, settings, task_id, worker_id, payload, expected_state)
        return
    if mode == "T2I" and family == "scene" and bool(payload.get("scene_sheet_mode")):
        _execute_t2i_scene_sheet(factory, settings, task_id, worker_id, payload, expected_state)
        return
    if mode == "T2I" and category not in {"character", "costume", "scene", "prop"}:
        _finish_without_submit(factory, task_id, "BLOCKED_CAPABILITY", "IMAGE_FAMILY_NOT_VERIFIED")
        return
    width = int((payload.get("output") or {}).get("width", 1024))
    height = int((payload.get("output") or {}).get("height", 1024))
    seed = payload.get("seed")
    if seed is None:
        seed = int.from_bytes(hashlib.sha256(task_id.encode()).digest()[:8], "big")
    has_2k_capability = bool((payload.get("capability") or {}).get("can_generate"))
    if (
        width > 2048
        or height > 2048
        or (not is_moss and (width > 1024 or height > 1024)
            and not payload.get("validation_only") and not has_2k_capability)
    ):
        _finish_without_submit(factory, task_id, "BLOCKED_CAPABILITY", "IMAGE_2K_NOT_LOCALLY_VERIFIED")
        return
    clients: dict[str, Any] = {}

    def release_models() -> None:
        client = clients.get("client")
        if client is None:
            return
        try:
            client.free_models()
        except Exception:
            if image_execution._renderer_answers(client.base_url):
                raise

    try:
        with resource_slot(
            factory, "IMAGE", _IMAGE_BUDGET_MB, release_models=release_models, wait_seconds=0
        ) as lease_id:
            renderer = image_execution._ensure_renderer(factory, settings, family)
            # A validation-only task is the evidence that clears the production
            # family gate. Sending it through the production resolver would
            # make first validation impossible (a circular readiness check).
            resolved = _resolve_image_engine(factory, settings, payload, family, renderer)
            config = resolved["config"]
            client = ComfyUIClient(resolved["base_url"], max_retries=0)
            clients["client"] = client
            if is_moss:
                candidate = _run_moss_stages(
                    factory, settings, task_id, worker_id, payload, client, renderer, lease_id, resolved,
                    width=width, height=height, seed=int(seed), expected_state=expected_state,
                )
                if candidate:
                    version_id, digest, task_status = _save_candidate(
                        factory, settings, task_id, payload, candidate["content"], candidate["graph_sha"],
                        resolved["fingerprint"], candidate["prompt_id"], renderer, candidate["attempt_id"],
                        elapsed_seconds=max(0, round(time.monotonic() - started_mono)),
                    )
                    with factory.begin() as db:
                        add_audit(
                            db,
                            "shine-worker",
                            "LIBRARY_IMAGE_TASK_FINISHED",
                            "library_render_task",
                            task_id,
                            {
                                "status": task_status,
                                "image_engine": ENGINE_MOSS_KREA2,
                                "prompt_id": candidate["prompt_id"],
                                "version_id": version_id,
                                "sha256": digest,
                                "lease_id": lease_id,
                            },
                        )
                return
            object_info = resolved.get("object_info")
            style_loras = resolve_live_image_loras(
                factory, settings, payload,
                object_info=object_info if object_info is not None else client.object_info(),
            ) if payload.get("style_loras") else ()
            if style_loras:
                payload = {**payload, "style_loras": [row.canonical_dict() for row in style_loras]}
            reference_rows = sorted(payload.get("references") or [], key=lambda row: row["order"])
            reference_contents = [_read_reference(factory, settings, reference) for reference in reference_rows]
            mask_content = _read_mask(factory, settings, payload["mask"]) if mode == "INPAINT" else None
            _verify_parent_snapshot(factory, settings, payload)
            if mode == "T2I" or (mode == "RGBA" and not reference_rows):
                # The prompt was composed at creation (project film medium + world
                # note + negatives).  Submit exactly that text and its negative;
                # an empty negative here would drop the medium exclusions.
                prompt = image_execution.image_prompts.ImagePrompt(
                    prompt=str(payload.get("prompt") or ""),
                    negative_prompt=str(payload.get("negative_prompt") or ""),
                    template_version=str(payload.get("prompt_template_version") or "shine-assets-user-prompt-v1"),
                    sha256=hashlib.sha256(str(payload.get("prompt") or "").encode()).hexdigest(),
                )
                graph = image_execution._build_graph(
                    config, prompt, seed=int(seed), width=width, height=height,
                    style_loras=style_loras, style_sampling=payload.get("style_sampling"),
                )
            else:
                if mode == "INPAINT":
                    if mask_content is None:
                        raise RuntimeError("LIBRARY_MASK_MISSING")
                    reference_contents.append((mask_content, "image/png"))
                graph = _edit_graph(client, payload, width, height, int(seed), reference_contents,
                                    object_info=object_info, style_loras=style_loras)
                # Recheck all rights and content hashes after uploads and live node
                # validation, immediately before writing the submission intent.
                for reference in reference_rows:
                    _read_reference(factory, settings, reference)
                if mode == "INPAINT":
                    _read_mask(factory, settings, payload["mask"])
                _verify_parent_snapshot(factory, settings, payload)
            graph_sha = graph_hash(graph)
            attempt_id, expected_state = _open_attempt(
                factory,
                task_id,
                worker_id,
                payload,
                graph_sha,
                resolved["fingerprint"],
                width,
                height,
                int(seed),
                renderer,
                prompt_inputs=graph["474" if "474" in graph else qwen_workflow.TEXT_ENCODE_NODE]["inputs"],
            )
            with factory.begin() as db:
                task = db.get(LibraryRenderTask, task_id)
                if task is None or task.state_version != expected_state or task.worker_id != worker_id:
                    raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
                task.lease_owner = lease_id
                task.heartbeat_at = utcnow()
            try:
                response = client.queue_prompt(
                    graph,
                    extra_data={"shine_kind": "asset_center_image", "shine_task": task_id, "shine_attempt": attempt_id},
                )
            except Exception as exc:  # noqa: BLE001 - submission outcomes are not all knowable
                attempt_status, outcome, error_code = image_execution._submit_outcome(exc)
                task_status = "UNKNOWN" if outcome == "UNKNOWN" else "FAILED"
                _set_attempt_and_task(
                    factory,
                    task_id,
                    attempt_id,
                    task_status=task_status,
                    attempt_status=attempt_status,
                    outcome=outcome,
                    error_code=error_code,
                    expected_state=expected_state,
                )
                return
            prompt_id = str(response.get("prompt_id") or "")
            if not prompt_id:
                _set_attempt_and_task(
                    factory,
                    task_id,
                    attempt_id,
                    task_status="UNKNOWN",
                    attempt_status="UNKNOWN",
                    outcome="UNKNOWN",
                    error_code="IMAGE_SUBMISSION_ACK_MISSING_PROMPT_ID",
                    expected_state=expected_state,
                )
                return
            next_state = _set_attempt_and_task(
                factory,
                task_id,
                attempt_id,
                task_status="RUNNING",
                attempt_status="SUBMITTED",
                outcome="ACKNOWLEDGED",
                prompt_id=prompt_id,
                expected_state=expected_state,
            )
            if next_state is None:
                return
            try:
                history_entry = _poll_with_heartbeat(client, factory, task_id, worker_id, next_state, prompt_id)
                content, source = image_execution._harvest(client, history_entry)
                if mode == "INPAINT":
                    if not reference_contents or mask_content is None:
                        raise RuntimeError("INPAINT_INPUTS_MISSING")
                    content = composite_masked_png(reference_contents[0][0], content, mask_content)
                version_id, digest, task_status = _save_candidate(
                    factory,
                    settings,
                    task_id,
                    payload,
                    content,
                    graph_sha,
                    resolved["fingerprint"],
                    prompt_id,
                    renderer,
                    attempt_id,
                    elapsed_seconds=max(0, round(time.monotonic() - started_mono)),
                )
                with factory.begin() as db:
                    attempt = db.get(LibraryTaskAttempt, attempt_id)
                    task = db.get(LibraryRenderTask, task_id)
                    if attempt and task:
                        attempt.status = task_status
                        attempt.external_outcome = "SUCCEEDED"
                        attempt.output_sha256 = digest
                        attempt.submit_stage = "OUTPUT_STORED"
                        attempt.payload = {**(attempt.payload or {}), "harvest": source, "version_id": version_id}
                        task.lease_owner = None
                        task.worker_id = None
                        task.result_version_id = version_id
                        task.status = task_status
                        task.external_outcome = "SUCCEEDED"
                        task.error_code = None if task_status == "CANDIDATE_READY" else "IMAGE_TECHNICAL_QC_FAILED"
                        task.state_version += 1
                        task.updated_at = utcnow()
                        task.heartbeat_at = utcnow()
                        add_audit(
                            db,
                            "shine-worker",
                            "LIBRARY_IMAGE_TASK_FINISHED",
                            "library_render_task",
                            task_id,
                            {
                                "status": task_status,
                                "prompt_id": prompt_id,
                                "version_id": version_id,
                                "sha256": digest,
                                "lease_id": lease_id,
                            },
                        )
            except image_execution.ImageExecutionError as exc:
                unknown = exc.code == "IMAGE_OUTCOME_RECONCILIATION_REQUIRED"
                _set_attempt_and_task(
                    factory,
                    task_id,
                    attempt_id,
                    task_status="UNKNOWN" if unknown else "FAILED",
                    attempt_status="UNKNOWN" if unknown else "FAILED",
                    outcome="UNKNOWN" if unknown else "FAILED",
                    error_code=exc.code,
                    prompt_id=prompt_id,
                    expected_state=next_state,
                )
            except Exception as exc:  # noqa: BLE001 - after submit, an unproven fault is UNKNOWN
                # After the submission the outcome is unknown, but the *reason*
                # has to be readable.  "IMAGE_POST_SUBMIT_ComfyUnavailable" only
                # repeats the exception class; a renderer that is provably gone
                # gets its own code, and the exception class stays in the
                # attempt payload as the raw detail.
                gone = image_execution._renderer_gone(factory, settings, renderer)
                _set_attempt_and_task(
                    factory,
                    task_id,
                    attempt_id,
                    task_status="UNKNOWN",
                    attempt_status="UNKNOWN",
                    outcome="UNKNOWN",
                    error_code=("IMAGE_RENDERER_GONE" if gone
                                else f"IMAGE_POST_SUBMIT_{type(exc).__name__}"),
                    prompt_id=prompt_id,
                    expected_state=next_state,
                    details={"error_type": type(exc).__name__, "renderer_gone": gone},
                )
    except Exception as exc:  # noqa: BLE001 - no external submission has happened before _open_attempt
        if is_moss:
            _finish_interrupted_sheet(factory, task_id, worker_id, "MOSS_KREA2", exc)
            return
        with factory.begin() as db:
            task = db.get(LibraryRenderTask, task_id)
            if (
                task
                and task.status == "RUNNING"
                and task.external_outcome == "NOT_SENT"
                and task.submit_intent_at is None
            ):
                task.status = "QUEUED" if "GPU_BUSY_RETRY_OR_QUEUE" in str(exc) else "FAILED"
                if isinstance(exc, image_execution.ImageExecutionError):
                    task.error_code = exc.details.get("code_detail") or exc.code
                elif isinstance(exc, StyleLoraError):
                    task.error_code = exc.code
                else:
                    task.error_code = (
                        "GPU_BUSY_RETRY_OR_QUEUE" if "GPU_BUSY_RETRY_OR_QUEUE" in str(exc) else type(exc).__name__
                    )
                task.worker_id = None
                task.lease_owner = None
                task.state_version += 1
                task.updated_at = utcnow()


def _open_sheet_step_attempt(
    factory,
    task_id: str,
    worker_id: str,
    payload: dict[str, Any],
    *,
    operation: str,
    step_index: int,
    step_key: str,
    step_label: str,
    completed_steps: list[dict[str, Any]],
    progress_field: str,
    total_steps: int,
    graph_sha: str,
    fingerprint: str,
    width: int,
    height: int,
    seed: int,
    renderer: dict[str, Any],
    lease_id: str,
    prompt_inputs: dict[str, Any],
    expected_state: int,
    stage: GraphStage | None = None,
    attempt_offset: int = 0,
    task_fingerprint: str | None = None,
) -> tuple[str, int]:
    attempt_no = step_index + attempt_offset + 1
    output_node = stage.output_node if stage else qwen_workflow.OUTPUT_NODE
    mode = str(payload.get("mode") or "I2I")
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if (
            task is None
            or task.status != "RUNNING"
            or task.worker_id != worker_id
            or task.state_version != expected_state
        ):
            raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
        previous = db.scalar(
            select(LibraryTaskAttempt)
            .where(LibraryTaskAttempt.task_id == task_id)
            .order_by(LibraryTaskAttempt.attempt_no.desc())
            .limit(1)
        )
        if attempt_no == 1:
            if previous is not None or task.external_outcome != "NOT_SENT" or task.submit_intent_at is not None:
                raise RuntimeError("LIBRARY_TASK_ALREADY_SUBMITTED")
        elif (
            previous is None
            or previous.attempt_no != attempt_no - 1
            or previous.submit_stage != "STEP_HARVESTED"
            or previous.external_outcome != "SUCCEEDED"
            or task.external_outcome != "SUCCEEDED"
        ):
            raise RuntimeError("LIBRARY_SHEET_PREVIOUS_STEP_NOT_SETTLED")
        snapshot = canonical_hash(
            {
                "task_id": task_id,
                "request_hash": task.request_hash,
                "operation": operation,
                "step_key": step_key,
                "attempt_no": attempt_no,
                "graph_sha256": graph_sha,
                "runtime_fingerprint": fingerprint,
                "output_node_id": output_node,
                "seed": seed,
                "width": width,
                "height": height,
            }
        )
        attempt = LibraryTaskAttempt(
            task_id=task_id,
            attempt_no=attempt_no,
            snapshot_hash=snapshot,
            submit_stage="SUBMIT_INTENT",
            status="SUBMIT_INTENT",
            external_outcome="NOT_SENT",
            payload={
                "operation": operation,
                "step_key": step_key,
                "step_label": step_label,
                "step_index": step_index,
                "graph_sha256": graph_sha,
                "runtime_fingerprint": fingerprint,
                "output_node_id": output_node,
                "output_class_type": qwen_workflow.OUTPUT_CLASS_TYPE,
                "model_revision": None if stage else qwen_workflow.MODEL_REVISION,
                "template_commit": (None if stage else qwen_workflow.TEMPLATE_COMMIT if mode == "T2I"
                                    else QWEN_EDIT_COMMIT),
                "adapter_hash": None if stage or mode == "T2I" else qwen_edit_adapter_hash(mode),
                **({"stage": stage.key, "image_engine": ENGINE_MOSS_KREA2} if stage else {}),
                "seed": seed,
                "width": width,
                "height": height,
                "renderer_owned": bool(renderer.get("renderer_owned")),
                "renderer_instance_id": str(renderer.get("renderer_instance_id") or ""),
                **image_style_payload(payload),
                "prompt": prompt_inputs["prompt"],
                "negative_prompt": prompt_inputs["negative_prompt"],
            },
        )
        db.add(attempt)
        task.submit_intent_at = task.submit_intent_at or utcnow()
        task.external_outcome = "NOT_SENT"
        # The previous ACK remains on its attempt. This intent has no ACK yet.
        task.external_prompt_id = None
        task.lease_owner = lease_id
        task.workflow_revision_hash = graph_sha
        task.runtime_fingerprint = task_fingerprint or fingerprint
        task.payload = {
            **(task.payload or {}),
            progress_field: {
                "current_step": step_key,
                "current_step_label": step_label,
                "completed_steps": completed_steps,
                "total_steps": total_steps,
            },
        }
        task.state_version += 1
        task.heartbeat_at = utcnow()
        task.updated_at = utcnow()
        db.flush()
        return attempt.id, task.state_version


def _save_character_sheet_candidates(
    factory,
    settings,
    task_id: str,
    payload: dict[str, Any],
    *,
    closeup_front_bytes: bytes,
    closeup_front_prompt: str,
    closeup_front_graph_sha: str,
    closeup_3_4_bytes: bytes,
    closeup_3_4_prompt: str,
    closeup_3_4_graph_sha: str,
    triview_bytes: bytes,
    triview_prompt: str,
    triview_graph_sha: str,
    composite_bytes: bytes,
    composite_layout: dict[str, Any],
    step_records: list[dict[str, Any]],
    fingerprint: str,
    renderer: dict[str, Any],
    lease_id: str,
    expected_state: int,
) -> tuple[str, str, str]:
    for reference in payload.get("references") or []:
        _read_reference(factory, settings, reference)
    _verify_parent_snapshot(factory, settings, payload)

    from shine.media.artifacts import safe_asset_path
    from shine.media.output_layout import ensure_storage_writable, output_root, store_library_asset
    from shine.quality.technical import _full_decode_check

    with factory() as db:
        ensure_storage_writable(db)
        root = output_root(db, settings)

    base_title = str(payload.get("title") or "角色定妆照").strip() or "角色定妆照"
    artifact_specs = [
        (
            "closeup_front",
            "肩上正面照",
            f"{base_title} · 肩上正面照",
            closeup_front_bytes,
            closeup_front_prompt,
            closeup_front_graph_sha,
        ),
        (
            "closeup_3_4",
            "3/4 侧面肩上照",
            f"{base_title} · 3/4 侧面肩上照",
            closeup_3_4_bytes,
            closeup_3_4_prompt,
            closeup_3_4_graph_sha,
        ),
        (
            "fullbody_triview",
            "全身三视图（正面/侧面/背面）",
            f"{base_title} · 全身三视图",
            triview_bytes,
            triview_prompt,
            triview_graph_sha,
        ),
        (
            "composite_sheet",
            "16:9 整体角色定妆照（正面/3/4 侧面肩上 + 全身三视图）",
            base_title,
            composite_bytes,
            payload.get("character_sheet_note") or "",
            canonical_hash([step["graph_sha256"] for step in step_records]),
        ),
    ]

    prepared: list[dict[str, Any]] = []
    for role_key, role_label, storage_base, content, ver_prompt, ver_graph_sha in artifact_specs:
        filename = f"shine-assets-{task_id[:8]}-{role_key}.png"
        content_type = verify_upload("image", filename, content, settings.max_upload_bytes)
        media_info = probe_upload("image", content, content_type)
        digest = hashlib.sha256(content).hexdigest()
        storage_path, stored_name = store_library_asset(
            None,
            settings,
            content,
            digest,
            kind="image",
            base=storage_base,
            extension=".png",
            root=root,
        )
        prepared.append(
            {
                "role_key": role_key,
                "role_label": role_label,
                "content_type": content_type,
                "width": media_info.width,
                "height": media_info.height,
                "byte_size": len(content),
                "sha256": digest,
                "storage_path": storage_path,
                "filename": stored_name,
                "prompt": ver_prompt,
                "graph_sha256": ver_graph_sha,
            }
        )

    source_ref_sha = str(((payload.get("references") or [{}])[0]).get("sha256") or "")
    lora_meta = dict((payload.get("style_loras") or [{}])[0])
    last_prompt_id = str(step_records[-1]["prompt_id"])

    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.state_version != expected_state:
            raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
        category = str(payload.get("category") or "character")
        parent_version_id = payload.get("parent_version_id")
        if payload.get("target_asset_id"):
            asset = db.get(LibraryAsset, payload["target_asset_id"])
            parent = db.get(LibraryVersion, parent_version_id) if parent_version_id else None
            if asset is None or parent is None or parent.library_asset_id != asset.id:
                raise RuntimeError("LIBRARY_IMAGE_PARENT_CHANGED")
        else:
            asset = LibraryAsset(
                title=base_title[:200],
                kind="image",
                category=category,
                tags=[],
                created_by="shine-worker",
            )
            db.add(asset)
            db.flush()

        manifest = list(payload.get("references") or [])
        if parent_version_id:
            manifest.append(
                {
                    "order": len(manifest),
                    "role": "asset_parent",
                    "version_id": parent_version_id,
                    "rights_snapshot": (payload.get("parent_version_snapshot") or {}).get("rights_snapshot"),
                }
            )

        created_versions: list[tuple[dict[str, Any], LibraryVersion]] = []
        for item in prepared:
            rights = _new_image_output_rights(db, payload)
            db.add(rights)
            db.flush()
            media = LibraryMedia(
                kind="image",
                purpose="generated",
                filename=item["filename"],
                content_type=item["content_type"],
                sha256=item["sha256"],
                storage_path=item["storage_path"],
                byte_size=item["byte_size"],
                width=item["width"],
                height=item["height"],
                duration_s=None,
                rights_id=rights.id,
                created_by="shine-worker",
            )
            db.add(media)
            db.flush()
            version = service.create_version_from_media(
                db,
                settings,
                asset=asset,
                media=media,
                actor="shine-worker",
                source_mode=CHARACTER_SHEET_SOURCE_MODE,
                prompt=item["prompt"],
                parent_version_id=parent_version_id,
                workflow_revision_hash=item["graph_sha256"],
                references_manifest=manifest,
                provenance={
                    "source": "shine_assets_image_worker",
                    "task_id": task_id,
                    "external_prompt_id": last_prompt_id,
                    "output_node_id": qwen_workflow.OUTPUT_NODE,
                    "runtime_fingerprint": fingerprint,
                    "model_revision": qwen_workflow.MODEL_REVISION,
                    "template_commit": QWEN_EDIT_COMMIT,
                    "usage_scope": "RESEARCH_AND_EVALUATION_ONLY",
                    "renderer_owned": bool(renderer.get("renderer_owned")),
                    "candidate_index": payload.get("candidate_index", 0),
                    "target_asset_id": payload.get("target_asset_id"),
                    "parent_version_id": parent_version_id,
                    "target_asset_state_version": payload.get("expected_asset_state_version"),
                    "transparent": False,
                    "validation_only": False,
                    **image_style_payload(payload),
                },
            )
            version.qc = {
                "technical": "PENDING",
                "semantic": "PENDING_HUMAN_REVIEW",
                "dimensions_match_request": True,
                "sha256": item["sha256"],
            }
            created_versions.append((item, version))

        derived_versions = {
            item["role_key"]: {
                "version_id": ver.id,
                "asset_id": asset.id,
                "ordinal": ver.ordinal,
                "label": item["role_label"],
                "sha256": item["sha256"],
                "width": item["width"],
                "height": item["height"],
                "media_url": f"/api/v1/asset-center/versions/{ver.id}/media",
            }
            for item, ver in created_versions
        }
        for item, ver in created_versions:
            ver.provenance = {
                **(ver.provenance or {}),
                "character_sheet": {
                    "operation": CHARACTER_SHEET_OPERATION,
                    "artifact_role": item["role_key"],
                    "artifact_label": item["role_label"],
                    "layout_version": CHARACTER_SHEET_LAYOUT_VERSION,
                    "layout": composite_layout,
                    "source_reference_sha256": source_ref_sha,
                    "note": payload.get("character_sheet_note") or "",
                    "lora": lora_meta,
                    "steps": step_records,
                    "derived_versions": derived_versions,
                },
            }
            add_audit(
                db,
                "shine-worker",
                "LIBRARY_IMAGE_CANDIDATE_STORED",
                "library_version",
                ver.id,
                {
                    "task_id": task_id,
                    "sha256": item["sha256"],
                    "prompt_id": last_prompt_id,
                    "graph_sha256": item["graph_sha256"],
                    "artifact_role": item["role_key"],
                },
            )

        composite_ver = created_versions[-1][1]
        task.result_version_id = composite_ver.id
        task.payload = {
            **(task.payload or {}),
            "character_sheet_outputs": derived_versions,
        }
        task.state_version += 1
        task.updated_at = utcnow()
        task.heartbeat_at = utcnow()
        next_state = task.state_version
        version_ids = [(item["role_key"], item["storage_path"], item["width"], item["height"], item["sha256"], ver.id)
                       for item, ver in created_versions]

    qc_results: list[tuple[str, str, dict[str, Any], bool]] = []
    all_passed = True
    for role_key, storage_path, width, height, digest, ver_id in version_ids:
        path = safe_asset_path(root, storage_path)
        decoded = _full_decode_check(path, settings.ffmpeg_path)
        qc = {
            "technical": decoded.status,
            "decode": decoded.model_dump(),
            "dimensions": {"width": width, "height": height},
            "dimensions_match_request": True,
            "sha256": digest,
            "semantic": "PENDING_HUMAN_REVIEW",
            "is_mock": False,
            "character_sheet_role": role_key,
        }
        passed = decoded.status == "pass"
        all_passed = all_passed and passed
        qc_results.append((ver_id, role_key, qc, passed))

    final_status = "CANDIDATE_READY" if all_passed else "QC_FAILED"
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.state_version != next_state:
            raise RuntimeError("LIBRARY_CANDIDATE_ADOPTION_CONFLICT")
        for ver_id, _role_key, qc, passed in qc_results:
            ver = db.get(LibraryVersion, ver_id)
            if ver is None:
                raise RuntimeError("LIBRARY_CANDIDATE_ADOPTION_CONFLICT")
            ver.qc = qc
            ver.status = "READY_FOR_REVIEW" if passed else "QC_FAILED"
            add_audit(db, "shine-worker", "LIBRARY_IMAGE_CANDIDATE_QC", "library_version", ver.id, qc)
        composite_entry = derived_versions["composite_sheet"]
        task.result_version_id = composite_entry["version_id"]
        task.status = final_status
        task.external_outcome = "SUCCEEDED"
        task.error_code = None if all_passed else "IMAGE_TECHNICAL_QC_FAILED"
        task.worker_id = None
        task.lease_owner = None
        task.payload = {
            **(task.payload or {}),
            "character_sheet_progress": {
                "current_step": None,
                "current_step_label": None,
                "completed_steps": step_records,
                "total_steps": len(STEP_SPECS),
            },
        }
        task.state_version += 1
        task.heartbeat_at = utcnow()
        task.updated_at = utcnow()
        add_audit(
            db,
            "shine-worker",
            "LIBRARY_IMAGE_TASK_FINISHED",
            "library_render_task",
            task_id,
            {
                "status": final_status,
                "prompt_id": last_prompt_id,
                "version_id": composite_entry["version_id"],
                "sha256": composite_entry["sha256"],
                "lease_id": lease_id,
                "operation": CHARACTER_SHEET_OPERATION,
            },
        )
    return composite_entry["version_id"], composite_entry["sha256"], final_status


def _execute_character_sheet(
    factory, settings, task_id: str, worker_id: str, payload: dict[str, Any], expected_state: int
) -> None:
    base_seed = payload.get("seed")
    if base_seed is None:
        base_seed = int.from_bytes(hashlib.sha256(task_id.encode()).digest()[:8], "big")
    base_seed = int(base_seed)
    note = str(payload.get("character_sheet_note") or "")
    clients: dict[str, Any] = {}

    def release_models() -> None:
        client = clients.get("client")
        if client is None:
            return
        try:
            client.free_models()
        except Exception:
            if image_execution._renderer_answers(client.base_url):
                raise

    try:
        with resource_slot(
            factory, "IMAGE", _IMAGE_BUDGET_MB, release_models=release_models, wait_seconds=0
        ) as lease_id:
            renderer = image_execution._ensure_renderer(factory, settings, "character")
            resolved = image_execution.resolve_runtime(factory, settings, "character", kind="production")
            client = ComfyUIClient(resolved["base_url"], max_retries=0)
            clients["client"] = client
            object_info = resolved.get("object_info")
            live_object_info = object_info if object_info is not None else client.object_info()
            style_loras = resolve_live_image_loras(
                factory, settings, payload, object_info=live_object_info,
            )
            if not style_loras:
                raise RuntimeError("CHARACTER_SHEET_LORA_REQUIRED")
            payload = {**payload, "style_loras": [row.canonical_dict() for row in style_loras]}

            reference_rows = sorted(payload.get("references") or [], key=lambda row: row["order"])
            if len(reference_rows) != 1:
                raise RuntimeError("CHARACTER_SHEET_SINGLE_SOURCE_REQUIRED")
            ref_bytes, ref_content_type = _read_reference(factory, settings, reference_rows[0])
            ref_info = probe_upload("image", ref_bytes, ref_content_type)
            _verify_parent_snapshot(factory, settings, payload)

            step_outputs: dict[str, bytes] = {}
            step_records: list[dict[str, Any]] = []
            step_prompts: dict[str, str] = {}
            step_graph_hashes: dict[str, str] = {}
            front_dims: tuple[int, int] | None = None

            for step_index, spec in enumerate(STEP_SPECS):
                step_seed = (base_seed + step_index) & qwen_workflow.MAX_SEED
                step_loras = style_loras if spec.uses_lora else ()
                step_sampling = dict(CHARACTER_SHEET_LORA_SAMPLING if spec.uses_lora else CHARACTER_SHEET_BASE_SAMPLING)

                if spec.reference_source == "input":
                    if spec.key.startswith("closeup_"):
                        step_w, step_h = spec.target_width, spec.target_height
                    else:
                        step_w, step_h = step_dimensions(
                            ref_info.width,
                            ref_info.height,
                            target_width=spec.target_width,
                            target_height=spec.target_height,
                        )
                    step_ref_bytes, step_ref_type = ref_bytes, ref_content_type
                    step_ref_sha = str(reference_rows[0]["sha256"])
                else:
                    front_bytes = step_outputs["fullbody_front"]
                    step_w, step_h = front_dims or (spec.target_width, spec.target_height)
                    step_ref_bytes, step_ref_type = front_bytes, "image/png"
                    step_ref_sha = hashlib.sha256(front_bytes).hexdigest()

                step_pos, step_neg = build_step_prompts(
                    spec.key,
                    note=note,
                    style_loras=payload["style_loras"] if spec.uses_lora else (),
                )
                step_payload = {
                    **payload,
                    "prompt": step_pos,
                    "negative_prompt": step_neg,
                    "style_sampling": step_sampling,
                    "graph_references": [{"order": 0, "role": "subject", "sha256": step_ref_sha}],
                }
                graph = _edit_graph(
                    client,
                    step_payload,
                    step_w,
                    step_h,
                    step_seed,
                    [(step_ref_bytes, step_ref_type)],
                    object_info=live_object_info,
                    style_loras=step_loras,
                )
                # Recheck authoritative source rights & digest immediately before SUBMIT_INTENT.
                _read_reference(factory, settings, reference_rows[0])
                _verify_parent_snapshot(factory, settings, payload)

                ok, step = _run_sheet_step(
                    factory=factory,
                    settings=settings,
                    task_id=task_id,
                    worker_id=worker_id,
                    payload={
                        **step_payload,
                        "style_loras": [row.canonical_dict() for row in step_loras],
                    },
                    operation=CHARACTER_SHEET_OPERATION,
                    client=client,
                    lease_id=lease_id,
                    renderer=renderer,
                    fingerprint=resolved["fingerprint"],
                    graph=graph,
                    width=step_w,
                    height=step_h,
                    seed=step_seed,
                    step_index=step_index,
                    step_key=spec.key,
                    step_label=spec.label,
                    progress_field="character_sheet_progress",
                    total_steps=len(STEP_SPECS),
                    completed_steps=step_records,
                    expected_state=expected_state,
                )
                if not ok:
                    return
                expected_state = step["expected_state"]
                step_records.append(step["record"])
                step_outputs[spec.key] = step["content"]
                step_prompts[spec.key] = step_pos
                step_graph_hashes[spec.key] = step["graph_sha"]
                if spec.key == "fullbody_front":
                    front_dims = (step["width"], step["height"])

            composed = compose_character_sheet(
                closeup_front_bytes=step_outputs["closeup_front"],
                closeup_3_4_bytes=step_outputs["closeup_3_4"],
                front_bytes=step_outputs["fullbody_front"],
                side_bytes=step_outputs["fullbody_side"],
                back_bytes=step_outputs["fullbody_back"],
            )
            _save_character_sheet_candidates(
                factory,
                settings,
                task_id,
                payload,
                closeup_front_bytes=step_outputs["closeup_front"],
                closeup_front_prompt=step_prompts["closeup_front"],
                closeup_front_graph_sha=step_graph_hashes["closeup_front"],
                closeup_3_4_bytes=step_outputs["closeup_3_4"],
                closeup_3_4_prompt=step_prompts["closeup_3_4"],
                closeup_3_4_graph_sha=step_graph_hashes["closeup_3_4"],
                triview_bytes=composed["fullbody_triview_bytes"],
                triview_prompt=step_prompts["fullbody_front"],
                triview_graph_sha=canonical_hash(
                    [
                        step_graph_hashes["fullbody_front"],
                        step_graph_hashes["fullbody_side"],
                        step_graph_hashes["fullbody_back"],
                    ]
                ),
                composite_bytes=composed["composite_sheet_bytes"],
                composite_layout=composed["layout"],
                step_records=step_records,
                fingerprint=resolved["fingerprint"],
                renderer=renderer,
                lease_id=lease_id,
                expected_state=expected_state,
            )
    except Exception as exc:  # noqa: BLE001 - the persisted attempt decides whether the outcome is known
        _finish_interrupted_sheet(factory, task_id, worker_id, "CHARACTER_SHEET", exc)


def _run_sheet_step(
    *,
    factory,
    settings,
    task_id: str,
    worker_id: str,
    payload: dict[str, Any],
    operation: str,
    client: ComfyUIClient,
    lease_id: str,
    renderer: dict[str, Any],
    fingerprint: str,
    graph: dict[str, Any],
    width: int,
    height: int,
    seed: int,
    step_index: int,
    step_key: str,
    step_label: str,
    progress_field: str,
    total_steps: int,
    completed_steps: list[dict[str, Any]],
    expected_state: int,
    stage: GraphStage | None = None,
    attempt_offset: int = 0,
    task_fingerprint: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    graph_sha = graph_hash(graph)
    prompt_node_key = "474" if "474" in graph else qwen_workflow.TEXT_ENCODE_NODE
    prompt_inputs = (
        {"prompt": graph[stage.positive_node]["inputs"]["text"],
         "negative_prompt": graph[stage.negative_node]["inputs"]["text"]}
        if stage else graph[prompt_node_key]["inputs"]
    )
    attempt_id, expected_state = _open_sheet_step_attempt(
        factory,
        task_id,
        worker_id,
        payload,
        operation=operation,
        step_index=step_index,
        step_key=step_key,
        step_label=step_label,
        progress_field=progress_field,
        total_steps=total_steps,
        completed_steps=list(completed_steps),
        graph_sha=graph_sha,
        fingerprint=fingerprint,
        width=width,
        height=height,
        seed=seed,
        renderer=renderer,
        lease_id=lease_id,
        prompt_inputs=prompt_inputs,
        expected_state=expected_state,
        stage=stage,
        attempt_offset=attempt_offset,
        task_fingerprint=task_fingerprint,
    )
    try:
        response = client.queue_prompt(
            graph,
            extra_data={
                "shine_kind": "asset_center_image",
                "shine_task": task_id,
                "shine_attempt": attempt_id,
                "shine_step": step_key,
                "shine_step_index": step_index,
            },
        )
    except Exception as exc:  # noqa: BLE001
        attempt_status, outcome, error_code = image_execution._submit_outcome(exc)
        task_status = "UNKNOWN" if outcome == "UNKNOWN" else "FAILED"
        _set_attempt_and_task(
            factory,
            task_id,
            attempt_id,
            task_status=task_status,
            attempt_status=attempt_status,
            outcome=outcome,
            error_code=error_code,
            expected_state=expected_state,
            details={"step_key": step_key},
        )
        return False, {}
    prompt_id = str(response.get("prompt_id") or "")
    if not prompt_id:
        _set_attempt_and_task(
            factory,
            task_id,
            attempt_id,
            task_status="UNKNOWN",
            attempt_status="UNKNOWN",
            outcome="UNKNOWN",
            error_code="IMAGE_SUBMISSION_ACK_MISSING_PROMPT_ID",
            expected_state=expected_state,
            details={"step_key": step_key},
        )
        return False, {}
    next_state = _set_attempt_and_task(
        factory,
        task_id,
        attempt_id,
        task_status="RUNNING",
        attempt_status="SUBMITTED",
        outcome="ACKNOWLEDGED",
        prompt_id=prompt_id,
        expected_state=expected_state,
    )
    if next_state is None:
        return False, {}
    try:
        history_entry = _poll_with_heartbeat(client, factory, task_id, worker_id, next_state, prompt_id)
        content, source = (
            image_execution._harvest(client, history_entry, output_node=stage.output_node)
            if stage else image_execution._harvest(client, history_entry)
        )
        content_type = verify_upload("image", f"{step_key}.png", content, settings.max_upload_bytes)
        media_info = probe_upload("image", content, content_type)
        if (media_info.width, media_info.height) != (width, height):
            raise image_execution.ImageExecutionError("IMAGE_STEP_DIMENSIONS_MISMATCH", prompt_id=prompt_id)
        step_sha = hashlib.sha256(content).hexdigest()
        record = {
            "step_key": step_key,
            "label": step_label,
            "prompt_id": prompt_id,
            "graph_sha256": graph_sha,
            "sha256": step_sha,
            "seed": seed,
            "width": media_info.width,
            "height": media_info.height,
            "uses_lora": (any(node["class_type"] == "LoraLoaderModelOnly" for node in graph.values())
                          if stage else bool(payload.get("style_loras"))),
            "sampling": payload.get("style_sampling") or {},
        }
        with factory.begin() as db:
            attempt = db.get(LibraryTaskAttempt, attempt_id)
            task = db.get(LibraryRenderTask, task_id)
            if attempt is None or task is None or task.state_version != next_state:
                raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
            if stage == moss_krea2.STAGE1:
                media = service.create_media(
                    db, settings, content=content, filename=f"moss-stage1-{task_id[:8]}.png", kind="image",
                    purpose=moss_krea2.INTERMEDIATE_PURPOSE, actor="shine-worker", source_type="moss_stage1",
                    license_kind="Apache-2.0", scope="technical", statement="MOSS 起底过程图", subject="",
                    allowed_project_ids=[], permitted_uses=[], commercial_allowed=False, expires_at=None,
                )
                record.update(media_id=media.id, purpose=media.purpose)
            attempt.status = "SUCCEEDED"
            attempt.external_outcome = "SUCCEEDED"
            attempt.output_sha256 = step_sha
            attempt.submit_stage = "STEP_HARVESTED"
            attempt.payload = {**(attempt.payload or {}), "harvest": source, "step_record": record}
            task.external_outcome = "SUCCEEDED"
            task.payload = {
                **(task.payload or {}),
                progress_field: {
                    "current_step": step_key,
                    "current_step_label": step_label,
                    "completed_steps": [*completed_steps, record],
                    "total_steps": total_steps,
                },
            }
            task.state_version += 1
            task.heartbeat_at = utcnow()
            task.updated_at = utcnow()
            next_expected = task.state_version
        return True, {
            "content": content,
            "content_type": content_type,
            "width": media_info.width,
            "height": media_info.height,
            "sha256": step_sha,
            "prompt_id": prompt_id,
            "graph_sha": graph_sha,
            "attempt_id": attempt_id,
            "record": record,
            "expected_state": next_expected,
        }
    except image_execution.ImageExecutionError as exc:
        unknown = exc.code == "IMAGE_OUTCOME_RECONCILIATION_REQUIRED"
        _set_attempt_and_task(
            factory,
            task_id,
            attempt_id,
            task_status="UNKNOWN" if unknown else "FAILED",
            attempt_status="UNKNOWN" if unknown else "FAILED",
            outcome="UNKNOWN" if unknown else "FAILED",
            error_code=exc.code,
            prompt_id=prompt_id,
            expected_state=next_state,
            details={"step_key": step_key},
        )
        return False, {}
    except Exception as exc:  # noqa: BLE001
        gone = image_execution._renderer_gone(factory, settings, renderer)
        _set_attempt_and_task(
            factory,
            task_id,
            attempt_id,
            task_status="UNKNOWN",
            attempt_status="UNKNOWN",
            outcome="UNKNOWN",
            error_code=("IMAGE_RENDERER_GONE" if gone else f"IMAGE_POST_SUBMIT_{type(exc).__name__}"),
            prompt_id=prompt_id,
            expected_state=next_state,
            details={"step_key": step_key, "error_type": type(exc).__name__, "renderer_gone": gone},
        )
        return False, {}


def _moss_provenance(db, task: LibraryRenderTask) -> dict:
    params = task.payload["engine_params"]
    attempts = db.scalars(select(LibraryTaskAttempt).where(LibraryTaskAttempt.task_id == task.id)).all()
    stages = {(row.payload or {}).get("stage"): row for row in attempts}
    stage2 = stages[moss_krea2.STAGE2.key]
    result = {
        "image_engine": ENGINE_MOSS_KREA2,
        "execution_topology": moss_krea2.SPEC.execution_topology if task.mode == "T2I" else "single_lease_refine",
        "output_node_id": qwen_workflow.OUTPUT_NODE
        if task.payload.get("character_sheet_mode") or task.payload.get("scene_sheet_mode") else moss_krea2.OUTPUT_NODE,
        "model_revision": None,
        "template_commit": moss_krea2.ADAPTER_REVISION,
        "stage2_graph_sha256": stage2.payload["graph_sha256"],
        **params,
    }
    if task.mode == "T2I":
        stage1 = stages[moss_krea2.STAGE1.key]
        record = stage1.payload["step_record"]
        result.update(intermediate_stage1=record, stage1_moss_media_id=record["media_id"],
                      stage1_graph_sha256=stage1.payload["graph_sha256"])
    return result


def _release_between_stages(factory, task_id: str, worker_id: str, state: int, client, label: str) -> None:
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if (task is None or task.status != "RUNNING" or task.worker_id != worker_id or task.state_version != state):
            raise RuntimeError("LIBRARY_TASK_CLAIM_LOST")
        progress = task.payload["image_engine_progress"]
        task.payload = {**task.payload, "image_engine_progress": {
            **progress, "current_step": "free_models", "current_step_label": label,
        }}
        task.updated_at = task.heartbeat_at = utcnow()
    try:
        client.free_models()
    except Exception as exc:
        raise image_execution.ImageExecutionError("IMAGE_MODEL_SWITCH_RELEASE_UNCONFIRMED") from exc
    _heartbeat(factory, task_id, worker_id, state)


def _run_moss_stages(
    factory, settings, task_id: str, worker_id: str, payload: dict, client, renderer: dict, lease_id: str,
    resolved: dict, *, width: int, height: int, seed: int, expected_state: int,
) -> dict | None:
    from shine.comfyops.loras import KREA_IMAGE_LORA_BASE
    from shine.materialprep.prompt_source import apply_image_lora_prompts

    mode = payload["mode"]
    category = payload["category"]
    family = "character" if category == "costume" else category
    prompt = str(payload.get("prompt") or "")
    params = payload["engine_params"]
    negative_prompt = str(payload.get("negative_prompt") or "")
    common = dict(names=resolved["names"], params=params, width=width, height=height, seed=seed)
    style_loras = resolve_live_image_loras(factory, settings, payload, object_info=resolved["object_info"],
                                         base_model=KREA_IMAGE_LORA_BASE) if payload.get("style_loras") else ()
    completed = []

    def run(stage: GraphStage, graph: dict, label: str) -> dict | None:
        if not moss_krea2.verify_graph(stage, graph, resolved["object_info"])["complete"]:
            raise image_execution.ImageExecutionError("IMAGE_GRAPH_NOT_VERIFIED", stage=stage.key)
        ok, step = _run_sheet_step(
            factory=factory, settings=settings, task_id=task_id, worker_id=worker_id,
            payload={**payload, "style_loras": []} if stage == moss_krea2.STAGE1 and style_loras else payload,
            operation=moss_krea2.SPEC.execution_topology, client=client, lease_id=lease_id, renderer=renderer,
            fingerprint=resolved["fingerprint"], graph=graph, width=width, height=height, seed=seed,
            step_index=len(completed), step_key=stage.key, step_label=label, progress_field="image_engine_progress",
            total_steps=2 if mode == "T2I" else 1, completed_steps=completed, expected_state=expected_state,
            stage=stage,
        )
        return step if ok else None

    _verify_parent_snapshot(factory, settings, payload)
    if mode == "T2I":
        graph = moss_krea2.moss_stage1_graph(
            **common, prompt=moss_krea2.adapt_prompt(prompt, family, refine=False), negative_prompt=negative_prompt,
        )
        stage1 = run(moss_krea2.STAGE1, graph, moss_krea2.STAGE1.label)
        if stage1 is None:
            return None
        completed.append(stage1["record"])
        expected_state = stage1["expected_state"]
        _release_between_stages(factory, task_id, worker_id, expected_state, client, "显存切换 · 加载 Krea 2")
        with factory() as db:
            from shine.media.output_layout import output_root

            media = db.get(LibraryMedia, stage1["record"]["media_id"])
            if not media or media.sha256 != stage1["sha256"]:
                raise RuntimeError("MOSS_STAGE1_MEDIA_CHANGED")
            contents = service.media_bytes(settings, media, root=output_root(db, settings))
            content_type = media.content_type
        digest = stage1["sha256"]
    else:
        (reference,) = payload["references"]
        contents, content_type = _read_reference(factory, settings, reference)
        digest = reference["sha256"]

    extension = mimetypes.guess_extension(content_type) or ".png"
    upload = client.upload_image(f"{digest}{extension}", contents, subfolder="", content_type=content_type)
    name = str(upload.get("name") or "")
    if not name or "/" in name or "\\" in name or upload.get("subfolder"):
        raise RuntimeError("COMFY_INPUT_UPLOAD_RESPONSE_INVALID")
    if mode == "I2I":
        _read_reference(factory, settings, reference)
    _verify_parent_snapshot(factory, settings, payload)
    refined_prompt = moss_krea2.adapt_prompt(prompt, family, refine=True) if mode == "T2I" else prompt
    refined_prompt, refined_negative = apply_image_lora_prompts(
        refined_prompt, negative_prompt, [lora.canonical_dict() for lora in style_loras],
    )
    graph = moss_krea2.krea2_refine_graph(
        **common, prompt=refined_prompt, negative_prompt=refined_negative, uploaded_name=name, style_loras=style_loras,
    )
    return run(moss_krea2.STAGE2, graph, moss_krea2.STAGE2.label if mode == "T2I" else "Krea 2 质感精修")


def _finish_interrupted_sheet(factory, task_id: str, worker_id: str, kind: str, exc: Exception) -> None:
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.status != "RUNNING" or task.worker_id != worker_id:
            return
        pending = db.scalar(
            select(LibraryTaskAttempt)
            .where(LibraryTaskAttempt.task_id == task_id)
            .order_by(LibraryTaskAttempt.attempt_no.desc())
            .limit(1)
        )
        code = (exc.details.get("code_detail") or exc.code) if isinstance(exc, image_execution.ImageExecutionError) \
            else f"{kind}_{type(exc).__name__}"
        if pending is not None and pending.status in {"SUBMIT_INTENT", "SUBMITTED"}:
            task.status = "UNKNOWN"
            task.external_outcome = "UNKNOWN"
            pending.status = pending.external_outcome = pending.submit_stage = "UNKNOWN"
            pending.error_code = code
        elif task.submit_intent_at is None:
            busy = "GPU_BUSY_RETRY_OR_QUEUE" in str(exc)
            task.status = "QUEUED" if busy else "FAILED"
            if isinstance(exc, image_execution.ImageExecutionError):
                code = exc.details.get("code_detail") or exc.code
            elif isinstance(exc, StyleLoraError):
                code = exc.code
            else:
                code = "GPU_BUSY_RETRY_OR_QUEUE" if busy else type(exc).__name__
        else:
            task.status = "FAILED"
        task.error_code = code
        task.worker_id = None
        task.lease_owner = None
        task.state_version += 1
        task.updated_at = task.heartbeat_at = utcnow()


def _execute_t2i_character_sheet(
    factory, settings, task_id: str, worker_id: str, payload: dict[str, Any], expected_state: int
) -> None:
    """Generate a 16:9 5-view character sheet from a T2I prompt inside ONE GPU lease."""
    from shine.asset_center.character_sheet import freeze_character_sheet_lora

    started_mono = time.monotonic()
    base_seed = payload.get("seed")
    if base_seed is None:
        base_seed = int.from_bytes(hashlib.sha256(task_id.encode()).digest()[:8], "big")
    base_seed = int(base_seed)
    width = int((payload.get("output") or {}).get("width", 1024))
    height = int((payload.get("output") or {}).get("height", 1024))
    note = str(payload.get("character_sheet_note") or "")
    is_moss = payload.get("image_engine") == ENGINE_MOSS_KREA2
    clients: dict[str, Any] = {}

    def release_models() -> None:
        client = clients.get("client")
        if client is None:
            return
        try:
            client.free_models()
        except Exception:
            if image_execution._renderer_answers(client.base_url):
                raise

    try:
        with resource_slot(
            factory, "IMAGE", _IMAGE_BUDGET_MB, release_models=release_models, wait_seconds=0
        ) as lease_id:
            renderer = image_execution._ensure_renderer(factory, settings, "character")
            resolved = _resolve_image_engine(factory, settings, payload, "character", renderer)
            config = resolved["config"]
            client = ComfyUIClient(resolved["base_url"], max_retries=0)
            clients["client"] = client
            live_object_info = resolved.get("object_info") or client.object_info()

            cs_frozen = payload.get("character_sheet_lora")
            if not isinstance(cs_frozen, dict) or not cs_frozen.get("style_loras"):
                with factory.begin() as db:
                    cs_frozen = freeze_character_sheet_lora(db, settings)
            cs_loras = resolve_live_image_loras(
                factory,
                settings,
                {
                    "style_loras": cs_frozen["style_loras"],
                    "style_sampling": cs_frozen.get("style_sampling") or dict(CHARACTER_SHEET_LORA_SAMPLING),
                },
                object_info=live_object_info,
            )
            if not cs_loras:
                raise StyleLoraError("CHARACTER_SHEET_LORA_REQUIRED", "缺少「Qwen 多视角镜头」LoRA 权重。")
            lora_dicts = [row.canonical_dict() for row in cs_loras]

            total_steps = 1 + len(STEP_SPECS)
            step_records: list[dict[str, Any]] = []

            # Step 0: T2I seed portrait
            if is_moss:
                seed_res = _run_moss_stages(
                    factory, settings, task_id, worker_id, payload, client, renderer, lease_id, resolved,
                    width=width, height=height, seed=base_seed, expected_state=expected_state,
                )
                if seed_res is None:
                    return
                _release_between_stages(
                    factory, task_id, worker_id, seed_res["expected_state"], client, "显存切换 · 加载 Qwen 多视角",
                )
                seed_res["record"] = {**seed_res["record"], "step_key": "t2i_seed_portrait", "label": "基础角色定妆图",
                        "image_engine": ENGINE_MOSS_KREA2}
            else:
                t2i_prompt = image_execution.image_prompts.ImagePrompt(
                    prompt=str(payload.get("prompt") or ""),
                    negative_prompt=str(payload.get("negative_prompt") or ""),
                    template_version=str(payload.get("prompt_template_version") or "shine-manual4-user-prompt-v1"),
                    sha256=hashlib.sha256(str(payload.get("prompt") or "").encode()).hexdigest(),
                )
                t2i_graph = image_execution._build_graph(
                    config, t2i_prompt, seed=base_seed, width=width, height=height
                )
                ok, seed_res = _run_sheet_step(
                    factory=factory,
                    settings=settings,
                    task_id=task_id,
                    worker_id=worker_id,
                    payload=payload,
                    operation=CHARACTER_SHEET_OPERATION,
                    client=client,
                    lease_id=lease_id,
                    renderer=renderer,
                    fingerprint=resolved["fingerprint"],
                    graph=t2i_graph,
                    width=width,
                    height=height,
                    seed=base_seed,
                    step_index=0,
                    step_key="t2i_seed_portrait",
                    step_label="基础角色定妆图",
                    progress_field="character_sheet_progress",
                    total_steps=total_steps,
                    completed_steps=step_records,
                    expected_state=expected_state,
                )
                if not ok:
                    return
            expected_state = seed_res["expected_state"]
            step_records.append(seed_res["record"])
            seed_bytes = seed_res["content"]
            seed_type = seed_res["content_type"]
            seed_w, seed_h = seed_res["width"], seed_res["height"]
            seed_sha = seed_res["sha256"]

            step_outputs: dict[str, bytes] = {}
            front_dims: tuple[int, int] | None = None
            last_step_res = seed_res
            for idx, spec in enumerate(STEP_SPECS, start=1):
                step_seed = (base_seed + idx) & qwen_workflow.MAX_SEED
                step_loras = cs_loras if spec.uses_lora else ()
                step_sampling = dict(CHARACTER_SHEET_LORA_SAMPLING if spec.uses_lora else CHARACTER_SHEET_BASE_SAMPLING)
                if spec.reference_source == "input":
                    if spec.key.startswith("closeup_"):
                        step_w, step_h = spec.target_width, spec.target_height
                    else:
                        step_w, step_h = step_dimensions(
                            seed_w, seed_h, target_width=spec.target_width, target_height=spec.target_height
                        )
                    ref_bytes, ref_type, ref_sha = seed_bytes, seed_type, seed_sha
                else:
                    ref_bytes = step_outputs["fullbody_front"]
                    ref_type = "image/png"
                    ref_sha = hashlib.sha256(ref_bytes).hexdigest()
                    step_w, step_h = front_dims or (spec.target_width, spec.target_height)
                step_pos, step_neg = build_step_prompts(
                    spec.key, note=note, style_loras=lora_dicts if spec.uses_lora else ()
                )
                step_payload = {
                    **payload,
                    "mode": "I2I",
                    "style_loras": lora_dicts if spec.uses_lora else [],
                    "prompt": step_pos,
                    "negative_prompt": step_neg,
                    "style_sampling": step_sampling,
                    "graph_references": [{"order": 0, "role": "subject", "sha256": ref_sha}],
                }
                graph = _edit_graph(
                    client,
                    step_payload,
                    step_w,
                    step_h,
                    step_seed,
                    [(ref_bytes, ref_type)],
                    object_info=live_object_info,
                    style_loras=step_loras,
                )
                ok, sres = _run_sheet_step(
                    factory=factory,
                    settings=settings,
                    task_id=task_id,
                    worker_id=worker_id,
                    payload=step_payload,
                    operation=CHARACTER_SHEET_OPERATION,
                    client=client,
                    lease_id=lease_id,
                    renderer=renderer,
                    fingerprint=resolved.get("qwen_fingerprint", resolved["fingerprint"]),
                    graph=graph,
                    width=step_w,
                    height=step_h,
                    seed=step_seed,
                    step_index=idx,
                    step_key=spec.key,
                    step_label=spec.label,
                    progress_field="character_sheet_progress",
                    total_steps=total_steps,
                    completed_steps=step_records,
                    expected_state=expected_state,
                    **({"attempt_offset": 1, "task_fingerprint": resolved["fingerprint"]} if is_moss else {}),
                )
                if not ok:
                    return
                expected_state = sres["expected_state"]
                step_records.append(sres["record"])
                step_outputs[spec.key] = sres["content"]
                if spec.key == "fullbody_front":
                    front_dims = (sres["width"], sres["height"])
                last_step_res = sres

            composed = compose_character_sheet(
                closeup_front_bytes=step_outputs["closeup_front"],
                closeup_3_4_bytes=step_outputs["closeup_3_4"],
                front_bytes=step_outputs["fullbody_front"],
                side_bytes=step_outputs["fullbody_side"],
                back_bytes=step_outputs["fullbody_back"],
            )
            elapsed = max(0, round(time.monotonic() - started_mono))
            save_payload = {
                **payload,
                "output": {
                    "width": composed["layout"]["composite_width"],
                    "height": composed["layout"]["composite_height"],
                },
            }
            version_id, digest, task_status = _save_candidate(
                factory,
                settings,
                task_id,
                save_payload,
                composed["composite_sheet_bytes"],
                canonical_hash([r["graph_sha256"] for r in step_records]),
                resolved["fingerprint"],
                last_step_res["prompt_id"],
                renderer,
                elapsed_seconds=elapsed,
                extra_provenance={
                    "pipeline": "t2i_to_character_sheet_v2",
                    "character_sheet_mode": True,
                    "character_sheet": {
                        "layout_version": CHARACTER_SHEET_LAYOUT_VERSION,
                        "layout": composed["layout"],
                        "steps": step_records,
                        "note": note,
                    },
                },
            )
            with factory.begin() as db:
                add_audit(
                    db,
                    "shine-worker",
                    "LIBRARY_IMAGE_TASK_FINISHED",
                    "library_render_task",
                    task_id,
                    {
                        "status": task_status,
                        "pipeline": "t2i_to_character_sheet_v2",
                        "version_id": version_id,
                        "sha256": digest,
                        "elapsed_seconds": elapsed,
                        "lease_id": lease_id,
                    },
                )
    except Exception as exc:  # noqa: BLE001 - the persisted attempt decides whether the outcome is known
        _finish_interrupted_sheet(factory, task_id, worker_id, "CHARACTER_SHEET", exc)


def _execute_t2i_scene_sheet(
    factory, settings, task_id: str, worker_id: str, payload: dict[str, Any], expected_state: int
) -> None:
    """Generate a 16:9 4-view scene sheet (front + 3 angles + 4-in-1 master) inside ONE GPU lease."""
    from shine.asset_center.scene_sheet import (
        ALL_STEP_SPECS,
        EDIT_STEP_SPECS,
        FRONT_STEP_SPEC,
        SCENE_SHEET_LAYOUT_VERSION,
        SCENE_SHEET_LORA_SAMPLING,
        SCENE_SHEET_PIPELINE,
        SCENE_VIEW_HEIGHT,
        SCENE_VIEW_WIDTH,
        build_scene_step_prompts,
        compose_scene_sheet,
        freeze_scene_sheet_lora,
    )

    started_mono = time.monotonic()
    base_seed = payload.get("seed")
    if base_seed is None:
        base_seed = int.from_bytes(hashlib.sha256(task_id.encode()).digest()[:8], "big")
    base_seed = int(base_seed)
    note = str(payload.get("scene_sheet_note") or "")
    is_moss = payload.get("image_engine") == ENGINE_MOSS_KREA2
    clients: dict[str, Any] = {}

    def release_models() -> None:
        client = clients.get("client")
        if client is None:
            return
        try:
            client.free_models()
        except Exception:
            if image_execution._renderer_answers(client.base_url):
                raise

    try:
        with resource_slot(
            factory, "IMAGE", _IMAGE_BUDGET_MB, release_models=release_models, wait_seconds=0
        ) as lease_id:
            renderer = image_execution._ensure_renderer(factory, settings, "scene")
            resolved = _resolve_image_engine(factory, settings, payload, "scene", renderer)
            config = resolved["config"]
            client = ComfyUIClient(resolved["base_url"], max_retries=0)
            clients["client"] = client
            live_object_info = resolved.get("object_info") or client.object_info()

            ss_frozen = payload.get("scene_sheet_lora")
            if not isinstance(ss_frozen, dict) or not ss_frozen.get("style_loras"):
                with factory.begin() as db:
                    ss_frozen = freeze_scene_sheet_lora(db, settings)
            ss_loras = resolve_live_image_loras(
                factory,
                settings,
                {
                    "style_loras": ss_frozen["style_loras"],
                    "style_sampling": ss_frozen.get("style_sampling") or dict(SCENE_SHEET_LORA_SAMPLING),
                },
                object_info=live_object_info,
            )
            if not ss_loras:
                raise StyleLoraError("SCENE_SHEET_LORA_REQUIRED", "缺少「Qwen 多视角镜头」LoRA 权重。")
            lora_dicts = [row.canonical_dict() for row in ss_loras]

            total_steps = len(ALL_STEP_SPECS)
            step_records: list[dict[str, Any]] = []

            # Step 0: front_wide T2I (1344x768)
            if is_moss:
                front_res = _run_moss_stages(
                    factory, settings, task_id, worker_id, payload, client, renderer, lease_id, resolved,
                    width=SCENE_VIEW_WIDTH, height=SCENE_VIEW_HEIGHT, seed=base_seed, expected_state=expected_state,
                )
                if front_res is None:
                    return
                _release_between_stages(
                    factory, task_id, worker_id, front_res["expected_state"], client, "显存切换 · 加载 Qwen 多视角",
                )
                front_res["record"] = {**front_res["record"], "step_key": FRONT_STEP_SPEC.key,
                                       "label": FRONT_STEP_SPEC.label, "image_engine": ENGINE_MOSS_KREA2}
            else:
                t2i_prompt = image_execution.image_prompts.ImagePrompt(
                    prompt=str(payload.get("prompt") or ""),
                    negative_prompt=str(payload.get("negative_prompt") or ""),
                    template_version=str(payload.get("prompt_template_version") or "shine-manual4-user-prompt-v1"),
                    sha256=hashlib.sha256(str(payload.get("prompt") or "").encode()).hexdigest(),
                )
                t2i_graph = image_execution._build_graph(
                    config, t2i_prompt, seed=base_seed, width=SCENE_VIEW_WIDTH, height=SCENE_VIEW_HEIGHT
                )
                ok, front_res = _run_sheet_step(
                    factory=factory,
                    settings=settings,
                    task_id=task_id,
                    worker_id=worker_id,
                    payload=payload,
                    operation=SCENE_SHEET_OPERATION,
                    client=client,
                    lease_id=lease_id,
                    renderer=renderer,
                    fingerprint=resolved["fingerprint"],
                    graph=t2i_graph,
                    width=SCENE_VIEW_WIDTH,
                    height=SCENE_VIEW_HEIGHT,
                    seed=base_seed,
                    step_index=0,
                    step_key=FRONT_STEP_SPEC.key,
                    step_label=FRONT_STEP_SPEC.label,
                    progress_field="scene_sheet_progress",
                    total_steps=total_steps,
                    completed_steps=step_records,
                    expected_state=expected_state,
                )
                if not ok:
                    return
            expected_state = front_res["expected_state"]
            step_records.append(front_res["record"])
            view_bytes: dict[str, bytes] = {FRONT_STEP_SPEC.angle_key: front_res["content"]}
            last_step_res = front_res

            # Steps 1..3: left_quarter, right_quarter, reverse_wide
            for idx, spec in enumerate(EDIT_STEP_SPECS, start=1):
                step_seed = (base_seed + idx) & qwen_workflow.MAX_SEED
                step_pos, step_neg = build_scene_step_prompts(
                    spec.key, note=note, style_loras=lora_dicts
                )
                step_payload = {
                    **payload,
                    "mode": "I2I",
                    "style_loras": lora_dicts,
                    "prompt": step_pos,
                    "negative_prompt": step_neg,
                    "style_sampling": dict(SCENE_SHEET_LORA_SAMPLING),
                    "graph_references": [{"order": 0, "role": "scene", "sha256": front_res["sha256"]}],
                }
                graph = _edit_graph(
                    client,
                    step_payload,
                    spec.target_width,
                    spec.target_height,
                    step_seed,
                    [(front_res["content"], front_res["content_type"])],
                    object_info=live_object_info,
                    style_loras=ss_loras,
                )
                ok, sres = _run_sheet_step(
                    factory=factory,
                    settings=settings,
                    task_id=task_id,
                    worker_id=worker_id,
                    payload=step_payload,
                    operation=SCENE_SHEET_OPERATION,
                    client=client,
                    lease_id=lease_id,
                    renderer=renderer,
                    fingerprint=resolved.get("qwen_fingerprint", resolved["fingerprint"]),
                    graph=graph,
                    width=spec.target_width,
                    height=spec.target_height,
                    seed=step_seed,
                    step_index=idx,
                    step_key=spec.key,
                    step_label=spec.label,
                    progress_field="scene_sheet_progress",
                    total_steps=total_steps,
                    completed_steps=step_records,
                    expected_state=expected_state,
                    **({"attempt_offset": 1, "task_fingerprint": resolved["fingerprint"]} if is_moss else {}),
                )
                if not ok:
                    return
                expected_state = sres["expected_state"]
                step_records.append(sres["record"])
                view_bytes[spec.angle_key] = sres["content"]
                last_step_res = sres

            composed = compose_scene_sheet(
                front_bytes=view_bytes["front"],
                left_bytes=view_bytes["left"],
                right_bytes=view_bytes["right"],
                reverse_bytes=view_bytes["reverse"],
            )
            elapsed = max(0, round(time.monotonic() - started_mono))
            save_payload = {
                **payload,
                "output": {
                    "width": composed["layout"]["composite_width"],
                    "height": composed["layout"]["composite_height"],
                },
            }
            version_id, digest, task_status = _save_candidate(
                factory,
                settings,
                task_id,
                save_payload,
                composed["composite_sheet_bytes"],
                canonical_hash([r["graph_sha256"] for r in step_records]),
                resolved["fingerprint"],
                last_step_res["prompt_id"],
                renderer,
                elapsed_seconds=elapsed,
                extra_provenance={
                    "pipeline": SCENE_SHEET_PIPELINE,
                    "scene_sheet_mode": True,
                    "scene_sheet": {
                        "layout_version": SCENE_SHEET_LAYOUT_VERSION,
                        "layout": composed["layout"],
                        "steps": step_records,
                        "note": note,
                    },
                },
            )
            with factory.begin() as db:
                add_audit(
                    db,
                    "shine-worker",
                    "LIBRARY_IMAGE_TASK_FINISHED",
                    "library_render_task",
                    task_id,
                    {
                        "status": task_status,
                        "pipeline": SCENE_SHEET_PIPELINE,
                        "version_id": version_id,
                        "sha256": digest,
                        "elapsed_seconds": elapsed,
                        "lease_id": lease_id,
                    },
                )
    except Exception as exc:  # noqa: BLE001 - the persisted attempt decides whether the outcome is known
        _finish_interrupted_sheet(factory, task_id, worker_id, "SCENE_SHEET", exc)


def _execute_mask_cutout(
    factory, settings, task_id: str, worker_id: str, payload: dict[str, Any], expected_state: int
) -> None:
    attempt_id = None
    try:
        references = sorted(payload.get("references") or [], key=lambda row: row["order"])
        if len(references) != 1:
            raise RuntimeError("RGBA_CUTOUT_SINGLE_SOURCE_REQUIRED")
        source, _ = _read_reference(factory, settings, references[0])
        mask = _read_mask(factory, settings, payload.get("mask") or {})
        _verify_parent_snapshot(factory, settings, payload)
        output = cutout_png_by_mask(source, mask)
        operation_hash = canonical_hash(
            {
                "operation": "MASK_CUTOUT_V1",
                "source_sha256": references[0]["sha256"],
                "mask_sha256": (payload.get("mask") or {}).get("sha256"),
                "output": payload.get("output"),
            }
        )
        attempt_id = _open_local_attempt(factory, task_id, worker_id, payload, operation_hash, expected_state)
        _save_candidate(
            factory,
            settings,
            task_id,
            payload,
            output,
            operation_hash,
            "local-mask-cutout-v1",
            None,
            {"renderer_owned": False, "renderer_instance_id": ""},
            attempt_id,
        )
    except Exception as exc:  # noqa: BLE001 - local transforms have no external outcome to reconcile
        with factory.begin() as db:
            task = db.get(LibraryRenderTask, task_id)
            if task and task.status == "RUNNING" and task.external_outcome == "NOT_SENT":
                task.status = "FAILED"
                task.error_code = f"RGBA_CUTOUT_{type(exc).__name__}"
                task.worker_id = None
                task.lease_owner = None
                task.state_version += 1
                task.updated_at = utcnow()
            if attempt_id:
                attempt = db.get(LibraryTaskAttempt, attempt_id)
                if attempt:
                    attempt.status = "FAILED"
                    attempt.external_outcome = "NOT_SENT"
                    attempt.submit_stage = "LOCAL_FAILED"
                    attempt.error_code = f"RGBA_CUTOUT_{type(exc).__name__}"


def _finish_without_submit(factory, task_id: str, status: str, error_code: str) -> None:
    with factory.begin() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task and task.status == "RUNNING" and task.external_outcome == "NOT_SENT" and task.submit_intent_at is None:
            task.status = status
            task.error_code = error_code
            task.worker_id = None
            task.state_version += 1
            task.updated_at = utcnow()


def run_one_pending_job(
    factory,
    settings,
    worker_id: str,
    *,
    task_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> int:
    """Process at most one projectless T2I job after project and H3 work."""
    task_id = _claim_next(factory, worker_id, task_ids=task_ids)
    if task_id is None:
        return 0
    _execute_one(factory, settings, task_id, worker_id)
    return 1


def recover_stale_projectless_tasks(factory, *, stale_minutes: int = 30) -> int:
    """Recover worker claims without ever replaying an intent that may have run."""
    cutoff = utcnow() - timedelta(minutes=stale_minutes)
    recovered = 0
    with factory.begin() as db:
        rows = db.scalars(
            select(LibraryRenderTask)
            .where(
                LibraryRenderTask.kind.in_({"image", "voice"}),
                LibraryRenderTask.status == "RUNNING",
                LibraryRenderTask.updated_at < cutoff,
            )
            .with_for_update()
        ).all()
        for task in rows:
            submitted_or_uncertain = bool(
                task.submit_intent_at is not None or task.external_prompt_id or task.external_outcome != "NOT_SENT"
            )
            task.status = "UNKNOWN" if submitted_or_uncertain else "QUEUED"
            task.error_code = "WORKER_HEARTBEAT_EXPIRED" if submitted_or_uncertain else None
            task.worker_id = None
            task.lease_owner = None
            task.state_version += 1
            task.updated_at = utcnow()
            task.heartbeat_at = utcnow()
            attempts = db.scalars(
                select(LibraryTaskAttempt).where(
                    LibraryTaskAttempt.task_id == task.id,
                    LibraryTaskAttempt.status.in_({"SUBMIT_INTENT", "SUBMITTED", "UNKNOWN"}),
                )
            ).all()
            if submitted_or_uncertain:
                task.external_outcome = "UNKNOWN"
                for attempt in attempts:
                    attempt.status = "UNKNOWN"
                    attempt.external_outcome = "UNKNOWN"
                    attempt.error_code = "WORKER_HEARTBEAT_EXPIRED"
                    attempt.submit_stage = "UNKNOWN"
            add_audit(
                db,
                "shine-worker",
                "LIBRARY_TASK_STALE_RECOVERED",
                "library_render_task",
                task.id,
                {"status": task.status, "submit_intent": submitted_or_uncertain},
            )
            recovered += 1
    return recovered


def reconcile_completed_history(
    factory, settings, task_id: str, prompt_id: str, history: dict[str, Any], client, evidence: str
) -> dict[str, Any]:
    """Adopt a known Comfy result exactly once; this path never submits work."""
    history_status = str((history.get("status") or {}).get("status_str") or "")
    outputs = history.get("outputs") or {}
    with factory() as db:
        task = db.get(LibraryRenderTask, task_id)
        if task is None or task.external_prompt_id != prompt_id:
            raise RuntimeError("LIBRARY_RECONCILIATION_PROMPT_MISMATCH")
        if task.status in {"CANDIDATE_READY", "QC_FAILED"} and task.result_version_id:
            return {"status": task.status, "version_id": task.result_version_id, "reconciliation": "ALREADY_ADOPTED"}
        if task.status not in {"UNKNOWN", "RECONCILE_REQUIRED", "RECONCILING"}:
            raise RuntimeError("LIBRARY_TASK_NOT_RECONCILABLE")
        expected_state = task.state_version
        prior_status = task.status
        prior_heartbeat = task.heartbeat_at
        attempt = db.scalar(
            select(LibraryTaskAttempt)
            .where(LibraryTaskAttempt.task_id == task_id, LibraryTaskAttempt.external_prompt_id == prompt_id)
            .order_by(LibraryTaskAttempt.attempt_no.desc())
            .limit(1)
        )
        if attempt is None:
            raise RuntimeError("LIBRARY_ATTEMPT_NOT_FOUND")
        attempt_id = attempt.id
        attempt_payload = dict(attempt.payload or {})
        payload = dict(task.payload or {})
    if prior_status == "RECONCILING" and (prior_heartbeat is None or prior_heartbeat > utcnow() - timedelta(hours=1)):
        return {"status": "RECONCILING", "reconciliation": "ALREADY_IN_PROGRESS"}

    if history_status == "error":
        with factory.begin() as db:
            updated = db.execute(
                update(LibraryRenderTask)
                .where(
                    LibraryRenderTask.id == task_id,
                    LibraryRenderTask.state_version == expected_state,
                    LibraryRenderTask.external_prompt_id == prompt_id,
                    LibraryRenderTask.status == prior_status,
                )
                .values(
                    status="FAILED",
                    error_code="IMAGE_EXECUTION_FAILED",
                    worker_id=None,
                    lease_owner=None,
                    state_version=expected_state + 1,
                    updated_at=utcnow(),
                    heartbeat_at=utcnow(),
                )
            )
            if updated.rowcount != 1:
                raise RuntimeError("LIBRARY_RECONCILIATION_RACE")
            attempt = db.get(LibraryTaskAttempt, attempt_id)
            if attempt:
                attempt.status = "FAILED"
                attempt.external_outcome = "FAILED"
                attempt.error_code = "IMAGE_EXECUTION_FAILED"
                attempt.submit_stage = "FAILED"
            add_audit(
                db,
                "local-user",
                "LIBRARY_TASK_RECONCILED_FAILED",
                "library_render_task",
                task_id,
                {"prompt_id": prompt_id, "history_status": history_status, "evidence": evidence},
            )
        return {"status": "FAILED", "reconciliation": "COMFY_HISTORY_FAILED"}

    if not outputs and not (history.get("status") or {}).get("completed"):
        with factory.begin() as db:
            task = db.get(LibraryRenderTask, task_id)
            if task and task.state_version == expected_state:
                task.payload = {
                    **(task.payload or {}),
                    "reconciliation": {"history_status": history_status or "pending", "evidence": evidence},
                }
                add_audit(
                    db,
                    "local-user",
                    "LIBRARY_TASK_RECONCILIATION_PENDING",
                    "library_render_task",
                    task_id,
                    {"prompt_id": prompt_id, "history_status": history_status or "pending"},
                )
        return {"status": prior_status, "reconciliation": "HISTORY_PENDING"}

    is_scene_sheet = bool(payload.get("scene_sheet_mode"))
    sheet_kind = (
        "SCENE_SHEET" if is_scene_sheet
        else "CHARACTER_SHEET" if payload.get("character_sheet_mode")
        or payload.get("i2i_operation") == CHARACTER_SHEET_OPERATION
        else ""
    )
    if sheet_kind or attempt_payload.get("stage") == moss_krea2.STAGE1.key:
        is_character_sheet = sheet_kind == "CHARACTER_SHEET"
        sheet_kind = sheet_kind or "MOSS_KREA2"
        with factory.begin() as db:
            task = db.get(LibraryRenderTask, task_id)
            if task is None or task.state_version != expected_state or task.external_prompt_id != prompt_id:
                raise RuntimeError("LIBRARY_RECONCILIATION_RACE")
            task.status = "UNKNOWN"
            task.error_code = f"{sheet_kind}_PARTIAL_RECONCILED"
            task.worker_id = None
            task.lease_owner = None
            task.state_version = expected_state + 1
            task.updated_at = utcnow()
            task.heartbeat_at = utcnow()
            task.payload = {
                **(task.payload or {}),
                "reconciliation": {
                    "history_status": history_status or "completed",
                    "prompt_id": prompt_id,
                    "step_key": attempt_payload.get("step_key"),
                    "output_nodes": sorted(outputs),
                    "evidence": evidence,
                },
            }
            add_audit(
                db,
                "local-user",
                (
                    "LIBRARY_SCENE_SHEET_STEP_RECONCILED" if is_scene_sheet
                    else "LIBRARY_CHARACTER_SHEET_STEP_RECONCILED" if is_character_sheet
                    else "LIBRARY_TASK_RECONCILIATION_PENDING"
                ),
                "library_render_task",
                task_id,
                {
                    "prompt_id": prompt_id,
                    "step_key": attempt_payload.get("step_key"),
                    "output_nodes": sorted(outputs),
                    "evidence": evidence,
                },
            )
        return {
            "status": "UNKNOWN",
            "reconciliation": f"{sheet_kind}_STEP_RECONCILED_INCOMPLETE",
            "step_key": attempt_payload.get("step_key"),
            "prompt_id": prompt_id,
        }

    token = f"reconcile:{uuid.uuid4()}"
    claim = update(LibraryRenderTask).where(
        LibraryRenderTask.id == task_id,
        LibraryRenderTask.state_version == expected_state,
        LibraryRenderTask.external_prompt_id == prompt_id,
        LibraryRenderTask.status == prior_status,
    )
    if prior_status == "RECONCILING":
        claim = claim.where(LibraryRenderTask.heartbeat_at == prior_heartbeat)
    with factory.begin() as db:
        result = db.execute(
            claim.values(
                status="RECONCILING",
                worker_id=token,
                heartbeat_at=utcnow(),
                state_version=expected_state + 1,
                updated_at=utcnow(),
            )
        )
        if result.rowcount != 1:
            raise RuntimeError("LIBRARY_RECONCILIATION_RACE")
        add_audit(
            db,
            "local-user",
            "LIBRARY_TASK_RECONCILIATION_STARTED",
            "library_render_task",
            task_id,
            {"prompt_id": prompt_id, "output_nodes": sorted(outputs), "evidence": evidence},
        )

    try:
        if attempt_payload.get("stage") == moss_krea2.STAGE2.key:
            content, harvest = image_execution._harvest(client, history, output_node=moss_krea2.OUTPUT_NODE)
        else:
            content, harvest = image_execution._harvest(client, history)
        renderer = {
            "renderer_owned": bool(attempt_payload.get("renderer_owned")),
            "renderer_instance_id": attempt_payload.get("renderer_instance_id"),
        }
        version_id, digest, status = _save_candidate(
            factory,
            settings,
            task_id,
            payload,
            content,
            str(attempt_payload.get("graph_sha256") or ""),
            str(attempt_payload.get("runtime_fingerprint") or ""),
            prompt_id,
            renderer,
            attempt_id,
        )
        with factory.begin() as db:
            attempt = db.get(LibraryTaskAttempt, attempt_id)
            if attempt:
                attempt.payload = {
                    **(attempt.payload or {}),
                    "harvest": harvest,
                    "version_id": version_id,
                    "reconciled": True,
                }
            add_audit(
                db,
                "local-user",
                "LIBRARY_TASK_RECONCILIATION_ADOPTED",
                "library_render_task",
                task_id,
                {"prompt_id": prompt_id, "version_id": version_id, "sha256": digest, "status": status},
            )
        return {"status": status, "version_id": version_id, "reconciliation": "CANDIDATE_ADOPTED"}
    except Exception:
        with factory.begin() as db:
            task = db.get(LibraryRenderTask, task_id)
            if task and task.status == "RECONCILING" and task.worker_id == token:
                task.status = "UNKNOWN"
                task.error_code = "IMAGE_RECONCILIATION_HARVEST_FAILED"
                task.worker_id = None
                task.lease_owner = None
                task.state_version += 1
                task.updated_at = utcnow()
                attempt = db.get(LibraryTaskAttempt, attempt_id)
                if attempt:
                    attempt.status = "UNKNOWN"
                    attempt.external_outcome = "UNKNOWN"
                    attempt.error_code = task.error_code
                add_audit(
                    db,
                    "local-user",
                    "LIBRARY_TASK_RECONCILIATION_FAILED",
                    "library_render_task",
                    task_id,
                    {"prompt_id": prompt_id, "error_code": task.error_code},
                )
        raise
