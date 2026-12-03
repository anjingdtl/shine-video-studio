"""Real-sample evidence in the asset library, in one place.

The asset centre and the material queue are two doors into the same renderer.
A validation sample produced through either door proves the same thing about the
same runtime fingerprint, so both readers must use the same rule - otherwise a
user validates in one workspace and is still refused in the other.

This module owns that rule. It only *reads*; promotion and production contracts
stay where they are.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from shine.asset_center.models import LibraryMedia, LibraryRenderTask, LibraryTaskAttempt, LibraryVersion
from shine.materialprep.engines import moss_krea2
from shine.materialprep.engines.registry import ENGINE_MOSS_KREA2, ENGINE_QWEN_2_1


def validated_library_task(
    db,
    mode: str,
    fingerprint: str | None,
    *,
    category_family: str | None = None,
    require_alpha: bool = False,
    engine_id: str = ENGINE_QWEN_2_1,
    min_long_edge: int = 0,
    settings=None,
):
    """The newest validation task that really produced reviewable bytes.

    A task row is a claim. The evidence is a non-mock version whose QC hash
    matches its bytes, written by an attempt whose output hash matches that
    version, submitted to a renderer this installation owns, against the same
    graph revision - all under the fingerprint being asked about.
    """
    if not fingerprint:
        return None
    from shine.asset_center.contracts import qwen_edit_adapter_hash

    modes = {mode}
    if mode == "RGBA":
        modes.add("T2I")
    rows = db.scalars(
        select(LibraryRenderTask)
        .where(
            LibraryRenderTask.kind == "image",
            LibraryRenderTask.mode.in_(modes),
            LibraryRenderTask.status == "CANDIDATE_READY",
            LibraryRenderTask.external_outcome == "SUCCEEDED",
            LibraryRenderTask.runtime_fingerprint == fingerprint,
        )
        .order_by(LibraryRenderTask.updated_at.desc(), LibraryRenderTask.id)
    ).all()
    for task in rows:
        payload = task.payload or {}
        if not payload.get("validation_only") or payload.get("image_engine", ENGINE_QWEN_2_1) != engine_id:
            continue
        if min_long_edge and max((payload.get("output") or {}).values(), default=0) < min_long_edge:
            continue
        if category_family:
            category = str(payload.get("category") or "")
            family = "character" if category in {"character", "costume"} else category
            if family != category_family:
                continue
        if (engine_id == ENGINE_QWEN_2_1 and task.mode != "T2I"
                and payload.get("validation_adapter_hash") != qwen_edit_adapter_hash(mode)):
            continue
        if require_alpha and not payload.get("transparent"):
            continue
        if mode == "INPAINT" and not (payload.get("mask") or {}).get("sha256"):
            continue
        if mode == "WARDROBE":
            roles = {str(row.get("role")) for row in payload.get("references") or []}
            if not {"subject", "garment"}.issubset(roles):
                continue
        if mode == "MULTIREF" and len(payload.get("references") or []) < 2:
            continue
        version = db.get(LibraryVersion, task.result_version_id) if task.result_version_id else None
        if version is None or version.is_mock or version.status not in {"READY_FOR_REVIEW", "PROMOTED"}:
            continue
        qc = version.qc or {}
        if qc.get("technical") != "pass" or qc.get("sha256") != version.content_sha256:
            continue
        if mode == "INPAINT" and (qc.get("mask_composite") or {}).get("applied_sha256") != (
            payload.get("mask") or {}
        ).get("sha256"):
            continue
        if require_alpha and not (qc.get("alpha") or {}).get("transparent_pixels", 0):
            continue
        attempt = db.scalar(
            select(LibraryTaskAttempt)
            .where(LibraryTaskAttempt.task_id == task.id, LibraryTaskAttempt.external_outcome == "SUCCEEDED")
            .order_by(LibraryTaskAttempt.attempt_no.desc())
            .limit(1)
        )
        if (
            attempt is not None
            and attempt.output_sha256 == version.content_sha256
            and (attempt.payload or {}).get("renderer_owned") is True
            and (attempt.payload or {}).get("graph_sha256") == task.workflow_revision_hash
        ):
            if engine_id == ENGINE_MOSS_KREA2:
                if _moss_sample_matches(db, settings, task, attempt, version, fingerprint):
                    return task
            elif mode == "T2I" or (attempt.payload or {}).get("adapter_hash") == qwen_edit_adapter_hash(mode):
                return task
    return None


def _moss_sample_matches(db, settings, task, attempt, version, fingerprint: str) -> bool:
    from fastapi import HTTPException

    from shine.asset_center import service
    from shine.media.output_layout import output_root

    metadata = attempt.payload or {}
    provenance = version.provenance or {}
    size = task.payload["output"]
    if (not settings or metadata.get("stage") != moss_krea2.STAGE2.key
            or metadata.get("runtime_fingerprint") != fingerprint
            or provenance.get("image_engine") != ENGINE_MOSS_KREA2
            or provenance.get("stage2_graph_sha256") != task.workflow_revision_hash
            or (version.width, version.height) != (size.get("width"), size.get("height"))):
        return False
    root = output_root(db, settings)
    try:
        service.version_bytes(settings, version, root=root)
        if task.mode == "I2I":
            return attempt.attempt_no == 1
        first = db.scalar(select(LibraryTaskAttempt).where(
            LibraryTaskAttempt.task_id == task.id, LibraryTaskAttempt.attempt_no == 1,
        ))
        stage1 = (first.payload or {}) if first else {}
        record = stage1.get("step_record") or {}
        media = db.get(LibraryMedia, record.get("media_id")) if record.get("media_id") else None
        if (attempt.attempt_no != 2 or first is None or first.external_outcome != "SUCCEEDED"
                or stage1.get("stage") != moss_krea2.STAGE1.key or stage1.get("renderer_owned") is not True
                or stage1.get("runtime_fingerprint") != fingerprint or media is None
                or media.purpose != moss_krea2.INTERMEDIATE_PURPOSE
                or media.sha256 != first.output_sha256
                or provenance.get("stage1_moss_media_id") != media.id
                or provenance.get("stage1_graph_sha256") != stage1.get("graph_sha256")):
            return False
        service.media_bytes(settings, media, root=root)
        return True
    except (HTTPException, OSError):
        return False


def validated_families(db, fingerprint: str | None) -> dict[str, str]:
    """Family -> evidence task id for every T2I family validated in the library."""
    families: dict[str, str] = {}
    for family in ("character", "scene", "prop"):
        task = validated_library_task(db, "T2I", fingerprint, category_family=family)
        if task is not None:
            families[family] = task.id
    return families


def check_moss_request_readiness(
    db,
    settings,
    *,
    mode: str,
    category: str,
    width: int,
    height: int,
    engine_params: dict[str, Any],
    character_sheet_mode: bool = False,
    scene_sheet_mode: bool = False,
    validation_only: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Single MOSS + Krea 2 readiness gate shared by Asset Center, Manual4, and MaterialPrep."""
    from shine.api_asset_center import _capabilities, _moss_request_capability

    report = _capabilities(db, settings, engine_params=engine_params)
    probe_payload = {
        "mode": mode,
        "category": category,
        "output": {"width": width, "height": height},
        "character_sheet_mode": character_sheet_mode,
        "scene_sheet_mode": scene_sheet_mode,
        "validation_only": validation_only,
    }
    return _moss_request_capability(report, probe_payload)


def version_is_clean(version: LibraryVersion | None, payload: dict[str, Any] | None = None) -> bool:
    """Convenience predicate used by callers that already hold the version."""
    if version is None or version.is_mock:
        return False
    qc = version.qc or {}
    if qc.get("technical") != "pass" or qc.get("sha256") != version.content_sha256:
        return False
    return not (payload or {}).get("overlay_findings")
