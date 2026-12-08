"""Platform-neutral Public Asset Center contract shared by director7 and manual4.

This facade exposes immutable asset versions, rights verification, single-writer
image generation task queuing (executed by ``asset_center.execution`` via the
resident worker), cross-project explicit authorization, and lossless historical
mapping from legacy ``M4AssetVersion`` rows into ``LibraryVersion``.

Business bindings (7-stage ``shot_asset_bindings`` vs 4-stage
``m4_shot_asset_bindings``) remain strictly independent in each line.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shine.asset_center import service as ac_service
from shine.asset_center.contracts import canonical_hash
from shine.asset_center.models import (
    LibraryAsset,
    LibraryMedia,
    LibraryRenderTask,
    LibraryRights,
    LibraryVersion,
)
from shine.foundation.environment import check_capability
from shine.media.artifacts import safe_asset_path
from shine.media.output_layout import ensure_storage_writable, output_root, store_library_asset
from shine.media.output_names import readable_base
from shine.models import AuditEvent, utcnow
from shine.quality.technical import _full_decode_check
from shine.security import probe_upload, verify_upload

FAMILY_TO_CATEGORY = {
    "character": "character",
    "scene": "scene",
    "prop": "prop",
    "voice": "voice",
    "reference_video": "other",
}
LIBRARY_IMAGE_RETRYABLE_STATUSES = frozenset({"FAILED", "QC_FAILED", "BLOCKED_CAPABILITY", "CANCELLED", "EXPIRED"})


def normalize_image_engine_prefs(
    image_engine: str | None = None,
    engine_params: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Single canonical normalization for Manual4/platform image engine preferences."""
    from shine.asset_center.contracts import normalize_engine_params
    from shine.asset_center.evidence import ENGINE_MOSS_KREA2, ENGINE_QWEN_2_1

    eng = str(image_engine or ENGINE_QWEN_2_1).strip() or ENGINE_QWEN_2_1
    if eng not in {ENGINE_QWEN_2_1, ENGINE_MOSS_KREA2}:
        raise HTTPException(422, {"code": "IMAGE_ENGINE_UNSUPPORTED", "message": f"不支持的生图引擎：{eng}"})
    params = normalize_engine_params(eng, dict(engine_params or {}))
    return eng, params


@dataclass(frozen=True)
class AssetVersionRef:
    library_asset_id: str
    library_version_id: str
    content_sha256: str
    media_kind: str
    category: str
    rights_id: str
    rights_status: str
    rights_snapshot_hash: str
    technical_qc: dict[str, Any] | None
    provenance: dict[str, Any]
    version_hash: str
    storage_path: str
    filename: str
    content_type: str
    width: int | None
    height: int | None
    duration_s: float | None
    status: str
    is_mock: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "library_asset_id": self.library_asset_id,
            "library_version_id": self.library_version_id,
            "content_sha256": self.content_sha256,
            "media_kind": self.media_kind,
            "category": self.category,
            "rights_id": self.rights_id,
            "rights_status": self.rights_status,
            "rights_snapshot_hash": self.rights_snapshot_hash,
            "technical_qc": self.technical_qc,
            "provenance": self.provenance,
            "version_hash": self.version_hash,
            "storage_path": self.storage_path,
            "filename": self.filename,
            "content_type": self.content_type,
            "width": self.width,
            "height": self.height,
            "duration_s": self.duration_s,
            "status": self.status,
            "is_mock": self.is_mock,
        }


def _build_ref(db: Session, asset: LibraryAsset, version: LibraryVersion) -> AssetVersionRef:
    rights = db.get(LibraryRights, version.rights_id)
    snap = ac_service.rights_snapshot(rights)
    return AssetVersionRef(
        library_asset_id=asset.id,
        library_version_id=version.id,
        content_sha256=version.content_sha256,
        media_kind=version.kind,
        category=asset.category,
        rights_id=version.rights_id,
        rights_status=rights.status if rights else "REVOKED",
        rights_snapshot_hash=canonical_hash(snap),
        technical_qc=version.qc,
        provenance=dict(version.provenance or {}),
        version_hash=ac_service.version_snapshot(version, rights),
        storage_path=version.storage_path,
        filename=version.filename,
        content_type=version.content_type,
        width=version.width,
        height=version.height,
        duration_s=version.duration_s,
        status=version.status,
        is_mock=bool(version.is_mock),
    )


def register_uploaded_media_to_library(
    platform_db: Session,
    settings: Any,
    *,
    project_id: str,
    actor: str,
    content: bytes,
    filename: str,
    media_kind: str,
    family: str,
    title: str,
    derived_from_version_id: str | None = None,
    derivation: dict[str, Any] | None = None,
) -> AssetVersionRef:
    """Register user-uploaded media through the public Asset Center's existing lifecycle.

    ``derived_from_version_id`` marks bytes derived from an existing library version
    (e.g. a trimmed/muted video clip). Its rights may never be widened: the derived
    media inherits the source's permitted uses and expiry, restricted to this project.
    """
    if media_kind not in {"image", "audio", "video"}:
        raise ValueError(f"Unsupported library media kind: {media_kind}")
    category = FAMILY_TO_CATEGORY.get(family, "other")
    purpose = {"audio": "audio_import", "video": "video_import"}.get(media_kind, "reference")
    permitted_uses = ["research", "personal", "non_commercial"]
    commercial_allowed = False
    expires_at = None
    source_rights: LibraryRights | None = None
    if derived_from_version_id:
        source_version = platform_db.get(LibraryVersion, derived_from_version_id)
        if source_version is not None:
            source_rights = platform_db.get(LibraryRights, source_version.rights_id)
    if source_rights is not None:
        source_uses = [str(use) for use in (source_rights.permitted_uses or [])]
        if not source_uses:
            raise HTTPException(
                409,
                {
                    "code": "LIBRARY_DERIVED_RIGHTS_EMPTY",
                    "message": "源素材没有可沿用的授权用途，已拒绝派生。",
                },
            )
        permitted_uses = source_uses
        commercial_allowed = bool(source_rights.commercial_allowed)
        expires_at = source_rights.expires_at
    media = ac_service.create_media(
        platform_db,
        settings,
        content=content,
        filename=filename,
        kind=media_kind,
        purpose=purpose,
        actor=actor,
        source_type="user_owned",
        license_kind="USER_UPLOADED_SOURCE",
        scope="asset",
        statement="User uploaded reference material",
        subject=title,
        allowed_project_ids=[project_id],
        permitted_uses=permitted_uses,
        commercial_allowed=commercial_allowed,
        expires_at=expires_at,
    )
    asset = LibraryAsset(
        title=title[:200],
        kind=media_kind,
        category=category,
        tags=[family, "manual4"],
        collection="manual4",
        created_by=actor,
    )
    platform_db.add(asset)
    platform_db.flush()
    version = ac_service.create_version_from_media(
        platform_db,
        settings,
        asset=asset,
        media=media,
        actor=actor,
        source_mode="UPLOAD",
        provenance={
            "requesting_line": "manual4",
            "requesting_project_id": project_id,
            **({"derived_from_library_version_id": derived_from_version_id} if derived_from_version_id else {}),
            **({"derivation": dict(derivation)} if derivation else {}),
        },
        is_mock=False,
    )
    version.qc = {
        "result": "unavailable" if media_kind == "video" else "passed",
        "tool": "upload_probe",
        "width": version.width,
        "height": version.height,
        "duration_s": version.duration_s,
        **({"decode": "NOT_RUN", "container": "probed"} if media_kind == "video" else {}),
    }
    version.status = "READY_FOR_REVIEW"
    platform_db.flush()
    return _build_ref(platform_db, asset, version)


def _run_version_qc(platform_db: Session, settings: Any, version: LibraryVersion) -> dict[str, Any]:
    root = output_root(platform_db, settings)
    content = ac_service.version_bytes(settings, version, root=root)
    verify_upload(version.kind, version.filename, content, settings.max_upload_bytes)
    probe = probe_upload(version.kind, content, version.content_type)
    path = safe_asset_path(root, version.storage_path)
    decoded = _full_decode_check(
        path,
        getattr(settings, "ffmpeg_path", "ffmpeg") or "ffmpeg",
    )
    decoded_dict = decoded.model_dump(mode="json") if hasattr(decoded, "model_dump") else dict(decoded)
    qc = {
        "result": "failed" if decoded_dict.get("status") == "fail" else "passed",
        "width": probe.width,
        "height": probe.height,
        "duration_s": probe.duration_s,
        "decoded": decoded_dict,
    }
    version.qc = qc
    if qc["result"] == "failed":
        version.status = "QC_FAILED"
        raise HTTPException(409, {"code": "LIBRARY_VERSION_QC_FAILED", "message": "素材技术质检未通过。", "qc": qc})
    if version.status == "CANDIDATE":
        version.status = "READY_FOR_REVIEW"
    platform_db.flush()
    return qc


def promote_library_version(
    platform_db: Session,
    settings: Any,
    version_id: str,
    *,
    actor: str,
    project_id: str,
) -> AssetVersionRef:
    """QC, approve rights if declared by local user, issue & consume one-use grant, and promote."""
    version = platform_db.get(LibraryVersion, version_id)
    if version is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "公共素材版本不存在。"})
    if version.is_mock:
        raise HTTPException(
            409,
            {"code": "LIBRARY_MOCK_PROMOTION_FORBIDDEN", "message": "Mock 样本不得晋升为公共正式素材。"},
        )

    asset = platform_db.get(LibraryAsset, version.library_asset_id)
    if asset is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "公共素材主记录不存在。"})

    rights = platform_db.get(LibraryRights, version.rights_id)
    if rights is None or rights.status == "REVOKED":
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_REVOKED", "message": "素材授权已撤销，不可晋升。"})

    # Ensure requesting project is authorized & approve DECLARED local-user rights
    allowed = list(rights.allowed_project_ids or [])
    if "*" not in allowed and project_id not in allowed:
        allowed.append(project_id)
        rights.allowed_project_ids = allowed
    if rights.status == "DECLARED":
        ac_service.enforce_rights_ceiling(
            platform_db,
            rights,
            allowed_project_ids=allowed,
            permitted_uses=list(rights.permitted_uses or ["research"]),
            commercial_allowed=bool(rights.commercial_allowed),
            expires_at=rights.expires_at,
        )
        rights.status = "APPROVED"
        rights.approved_by = actor
        platform_db.flush()

    if version.status == "PROMOTED":
        ac_service.require_version_rights(platform_db, version, project_id=project_id, usage_scope="local")
        return _build_ref(platform_db, asset, version)

    if version.status in {"CANDIDATE", "QC_FAILED"} or version.qc is None:
        _run_version_qc(platform_db, settings, version)

    ac_service.require_version_rights(platform_db, version, project_id=project_id, usage_scope="local")
    grant = ac_service.issue_grant(platform_db, actor, "library_promote", version)
    ac_service.consume_grant(
        platform_db,
        actor,
        "library_promote",
        version,
        grant["grant_id"],
        grant["snapshot"],
    )
    version.status = "PROMOTED"
    version.approved_by = actor
    version.approved_at = utcnow()
    asset.current_version_id = version.id
    asset.state_version += 1
    platform_db.flush()
    return _build_ref(platform_db, asset, version)


def search_library_assets(
    platform_db: Session,
    settings: Any,
    *,
    project_id: str | None = None,
    kind: str | None = None,
    category: str | None = None,
    query: str = "",
    limit: int = 60,
    include_other_projects: bool = True,
) -> list[dict[str, Any]]:
    """Search active PROMOTED non-mock library versions cleanly across projects."""
    stmt = (
        select(LibraryAsset, LibraryVersion)
        .join(LibraryVersion, LibraryVersion.id == LibraryAsset.current_version_id)
        .where(
            LibraryAsset.status == "ACTIVE",
            LibraryVersion.status == "PROMOTED",
            LibraryVersion.is_mock.is_(False),
        )
        .order_by(LibraryAsset.updated_at.desc())
        .limit(max(1, min(200, limit)))
    )
    if kind:
        stmt = stmt.where(LibraryAsset.kind == kind)
    if category:
        stmt = stmt.where(LibraryAsset.category == category)

    q = (query or "").strip().casefold()
    results: list[dict[str, Any]] = []
    for asset, version in platform_db.execute(stmt).all():
        if q:
            haystack = " ".join([asset.title, asset.category, *(asset.tags or [])]).casefold()
            if q not in haystack:
                continue
        rights = platform_db.get(LibraryRights, version.rights_id)
        if rights is None or rights.status != "APPROVED":
            continue
        if rights.expires_at is not None and rights.expires_at <= utcnow():
            continue
        allowed = list(rights.allowed_project_ids or [])
        project_authorized = (project_id is None) or ("*" in allowed) or (project_id in allowed)
        if not include_other_projects and not project_authorized:
            continue
        ref = _build_ref(platform_db, asset, version)
        results.append(
            {
                **ref.to_dict(),
                "title": asset.title,
                "tags": list(asset.tags or []),
                "project_authorized": project_authorized,
                "media_url": f"/api/v1/asset-center/versions/{version.id}/media",
            }
        )
    return results


def authorize_library_version_for_project(
    platform_db: Session,
    settings: Any,
    version_id: str,
    *,
    project_id: str,
    actor: str,
) -> AssetVersionRef:
    """Verify PROMOTED + non-mock + file SHA + rights, explicitly granting project access."""
    version = platform_db.get(LibraryVersion, version_id)
    if version is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "公共素材版本不存在。"})
    if version.is_mock:
        raise HTTPException(409, {"code": "LIBRARY_MOCK_FORBIDDEN", "message": "不允许使用 Mock 素材。"})
    if version.status != "PROMOTED":
        raise HTTPException(
            409,
            {"code": "LIBRARY_VERSION_NOT_PROMOTED", "message": "仅允许引用已晋升为主素材的版本。"},
        )
    asset = platform_db.get(LibraryAsset, version.library_asset_id)
    if asset is None or asset.status != "ACTIVE":
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "公共素材不可用。"})

    root = output_root(platform_db, settings)
    ac_service.version_bytes(settings, version, root=root)

    rights = platform_db.get(LibraryRights, version.rights_id)
    if rights is None or rights.status != "APPROVED":
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_NOT_APPROVED", "message": "素材授权尚未批准或已撤销。"})
    if rights.expires_at is not None and rights.expires_at <= utcnow():
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_EXPIRED", "message": "素材授权已过期。"})
    allowed = list(rights.allowed_project_ids or [])
    if "*" not in allowed and project_id not in allowed:
        rights.allowed_project_ids = [*allowed, project_id]
        platform_db.add(
            AuditEvent(
                project_id=project_id,
                actor=actor,
                event_type="LIBRARY_PROJECT_ACCESS_GRANTED",
                entity_type="library_version",
                entity_id=version.id,
                payload={"library_asset_id": asset.id, "rights_id": rights.id},
            )
        )
        platform_db.flush()

    ac_service.require_version_rights(platform_db, version, project_id=project_id, usage_scope="local")
    return _build_ref(platform_db, asset, version)


def resolve_library_version_file(
    platform_db: Session,
    settings: Any,
    version_id: str,
    *,
    expected_sha256: str | None = None,
) -> tuple[Path, str, str]:
    """Verify disk bytes & SHA-256 and return ``(abs_path, content_type, sha256)``."""
    version = platform_db.get(LibraryVersion, version_id)
    if version is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "公共素材版本不存在。"})
    root = output_root(platform_db, settings)
    raw = ac_service.version_bytes(settings, version, root=root)
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise HTTPException(409, {"code": "LIBRARY_MEDIA_SHA_MISMATCH", "message": "公共素材字节哈希不一致。"})
    path = safe_asset_path(root, version.storage_path)
    return path, version.content_type, digest


def _require_known_library_image_outcome(task: LibraryRenderTask) -> None:
    if task.status == "UNKNOWN" or task.external_outcome == "UNKNOWN":
        raise HTTPException(
            409,
            {
                "code": "M4_MATERIAL_TASK_UNKNOWN_RECONCILE_REQUIRED",
                "message": "该素材上一次生图结果处于待核对状态（UNKNOWN），请先核对。",
            },
        )


def enqueue_library_image_generation(
    platform_db: Session,
    settings: Any,
    *,
    project_id: str,
    actor: str,
    family: str,
    title: str,
    prompt: str,
    width: int,
    height: int,
    seed: int,
    idempotency_key: str,
    negative_prompt: str = "",
    director_style: dict[str, Any] | None = None,
    prompt_template_version: str = "shine-manual4-user-prompt-v1",
    pending_task_id: str | None = None,
    character_sheet_mode: bool = False,
    scene_sheet_mode: bool = False,
    image_engine: str = "qwen_image_2_1",
    engine_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Queue ONE authoritative LibraryRenderTask executed by asset_center.execution."""
    from shine.asset_center.contracts import normalize_engine_params
    from shine.asset_center.evidence import ENGINE_MOSS_KREA2, ENGINE_QWEN_2_1, check_moss_request_readiness

    pending = platform_db.get(LibraryRenderTask, pending_task_id) if pending_task_id else None
    if pending is not None:
        # The requirement's task pointer survives changes to the prompt-derived idempotency key.
        _require_known_library_image_outcome(pending)
        if pending.status not in LIBRARY_IMAGE_RETRYABLE_STATUSES:
            return get_library_task_status(platform_db, settings, pending.id)

    local_enabled = (
        getattr(settings, "render_provider", "mock") == "comfyui"
        or os.getenv("SHINE_ENABLE_LOCAL_EXECUTION", "").strip().lower() in {"1", "true", "yes"}
    )
    if not local_enabled:
        raise HTTPException(
            503,
            {
                "code": "M4_LOCAL_COMFY_DISABLED",
                "message": "未启用本地 ComfyUI 执行（SHINE_ENABLE_LOCAL_EXECUTION=0），请直接上传参考图。",
            },
        )
    if image_engine not in {ENGINE_QWEN_2_1, ENGINE_MOSS_KREA2}:
        raise HTTPException(422, {"code": "IMAGE_ENGINE_UNSUPPORTED", "message": f"不支持的生图引擎：{image_engine}"})
    is_moss = image_engine == ENGINE_MOSS_KREA2
    norm_params = normalize_engine_params(image_engine, dict(engine_params or {}))

    category = FAMILY_TO_CATEGORY.get(family, "character")
    if category not in {"character", "costume", "scene", "prop"}:
        raise HTTPException(
            422,
            {"code": "M4_GENERATE_ONLY_SUPPORTS_IMAGE", "message": "仅人物/场景/道具支持图像生成。"},
        )

    use_char_sheet = bool(character_sheet_mode and category == "character")
    use_scene_sheet = bool(scene_sheet_mode and category == "scene")
    sheet_extra: dict[str, Any] = {}
    eff_width = int(width)
    eff_height = int(height)
    capability_snap: dict[str, Any] = {"can_generate": True}

    if is_moss:
        moss_cap, can_queue = check_moss_request_readiness(
            platform_db,
            settings,
            mode="T2I",
            category=category,
            width=eff_width,
            height=eff_height,
            engine_params=norm_params,
            character_sheet_mode=use_char_sheet,
            scene_sheet_mode=use_scene_sheet,
            validation_only=False,
        )
        if not can_queue:
            raise HTTPException(
                409,
                {
                    "code": "M4_MOSS_KREA2_NOT_READY",
                    "message": moss_cap.get("reason")
                    or "MOSS + Krea 2 尚未完成本机整备，请前往「设置 → 制作环境」完成整备，或切回 Qwen-Image 2.1。",
                    "capability": moss_cap,
                },
            )
        capability_snap = {
            "can_generate": True,
            "runtime_fingerprint": moss_cap.get("runtime_fingerprint"),
        }
    else:
        cap = check_capability(
            platform_db,
            settings,
            recipe={"capability": "image"},
            source_line="manual4",
            project_id=project_id,
        )
        if cap["status"] != "ready":
            # 拒绝的话就是基础配置那张卡的话（同一句结论、同一个下一步），这里不另写一套。
            blocker = (cap.get("blockers") or [{}])[0]
            step = blocker.get("next_step") or {}
            raise HTTPException(
                409,
                {
                    "code": "M4_QWEN_IMAGE_NOT_READY",
                    "message": (
                        f"{blocker.get('message') or '本机 Qwen 出图环境尚未准备好。'}"
                        + (f"下一步：{step['label']}（基础配置）。" if step.get("label") else "")
                        + "你仍可直接上传图片完成 H3 制作。"
                    ),
                    "capability": cap,
                },
            )

    if use_char_sheet:
        sheet_extra = {
            "character_sheet_mode": True,
            "character_sheet_note": title[:200],
        }
    elif use_scene_sheet:
        from shine.asset_center.scene_sheet import SCENE_VIEW_HEIGHT, SCENE_VIEW_WIDTH, freeze_scene_sheet_lora
        from shine.comfyops.loras import StyleLoraError

        try:
            ss_frozen = freeze_scene_sheet_lora(platform_db, settings)
        except StyleLoraError as exc:
            raise HTTPException(409, {"code": exc.code, "message": exc.message}) from exc
        eff_width = SCENE_VIEW_WIDTH
        eff_height = SCENE_VIEW_HEIGHT
        sheet_extra = {
            "scene_sheet_mode": True,
            "scene_sheet_lora": ss_frozen,
            "scene_sheet_note": title[:200],
        }

    payload: dict[str, Any] = {
        "mode": "T2I",
        "category": category,
        "title": title[:200],
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "prompt_template_version": prompt_template_version,
        "output": {"width": eff_width, "height": eff_height},
        "seed": int(seed),
        "candidate_index": 0,
        "requesting_line": "manual4",
        "requesting_project_id": project_id,
        "requested_by": actor,
        "capability": capability_snap,
        **({"image_engine": ENGINE_MOSS_KREA2, "engine_params": norm_params} if is_moss else {}),
        **({"director_style": director_style} if director_style else {}),
        **sheet_extra,
    }
    req_hash = canonical_hash({k: v for k, v in payload.items() if k != "capability"})
    effective_key = idempotency_key
    attempt_no = 1
    while existing := platform_db.scalar(
        select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == effective_key)
    ):
        if existing.request_hash != req_hash:
            raise HTTPException(409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "同一生成幂等键被用于不同参数。"})
        _require_known_library_image_outcome(existing)
        if existing.status not in LIBRARY_IMAGE_RETRYABLE_STATUSES:
            return get_library_task_status(platform_db, settings, existing.id)
        attempt_no += 1
        effective_key = f"{idempotency_key[:88]}-r{attempt_no}"

    task = LibraryRenderTask(
        idempotency_key=effective_key,
        request_hash=req_hash,
        kind="image",
        mode="T2I",
        payload=payload,
        status="QUEUED",
        external_outcome="NOT_SENT",
    )
    platform_db.add(task)
    try:
        platform_db.flush()
    except IntegrityError as exc:
        platform_db.rollback()
        existing = platform_db.scalar(
            select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == effective_key)
        )
        if existing is None:
            raise
        if existing.request_hash != req_hash:
            raise HTTPException(
                409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "同一生成幂等键被用于不同参数。"}
            ) from exc
        _require_known_library_image_outcome(existing)
        return get_library_task_status(platform_db, settings, existing.id)

    platform_db.add(
        AuditEvent(
            project_id=project_id,
            actor=actor,
            event_type="M4_LIBRARY_IMAGE_TASK_QUEUED",
            entity_type="library_render_task",
            entity_id=task.id,
            payload={"category": category, "title": title, "seed": seed},
        )
    )
    platform_db.flush()
    return get_library_task_status(platform_db, settings, task.id)


def _library_task_elapsed_seconds(task: LibraryRenderTask, version_prov: dict[str, Any] | None = None) -> int | None:
    if isinstance(version_prov, dict) and isinstance(version_prov.get("elapsed_seconds"), int | float):
        return max(0, round(float(version_prov["elapsed_seconds"])))
    if task.status not in {"CANDIDATE_READY", "SUCCEEDED", "FAILED", "QC_FAILED", "UNKNOWN"}:
        return None
    start = task.submit_intent_at or task.created_at
    end = task.updated_at
    if start is None or end is None:
        return None
    return max(0, round((end - start).total_seconds()))


def get_library_task_status(platform_db: Session, settings: Any, task_id: str) -> dict[str, Any]:
    task = platform_db.get(LibraryRenderTask, task_id)
    if task is None:
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "生成任务不存在。"})
    ref: AssetVersionRef | None = None
    if task.result_version_id:
        version = platform_db.get(LibraryVersion, task.result_version_id)
        if version is not None:
            asset = platform_db.get(LibraryAsset, version.library_asset_id)
            if asset is not None:
                ref = _build_ref(platform_db, asset, version)
    task_payload = task.payload or {}
    return {
        "task_id": task.id,
        "status": task.status,
        "external_outcome": task.external_outcome,
        "external_prompt_id": task.external_prompt_id,
        "error_code": task.error_code,
        "result_version_id": task.result_version_id,
        "version_ref": ref.to_dict() if ref else None,
        "elapsed_seconds": _library_task_elapsed_seconds(task, ref.provenance if ref else None),
        "character_sheet_mode": bool(task_payload.get("character_sheet_mode")),
        "character_sheet_progress": task_payload.get("character_sheet_progress"),
        "scene_sheet_mode": bool(task_payload.get("scene_sheet_mode")),
        "scene_sheet_progress": task_payload.get("scene_sheet_progress"),
        "image_engine": str(task_payload.get("image_engine") or "qwen_image_2_1"),
        "image_engine_progress": task_payload.get("image_engine_progress"),
        "updated_at": task.updated_at.isoformat() + "Z",
    }


def backfill_m4_asset_to_library(
    platform_db: Session,
    settings: Any,
    *,
    m4_asset_id: str,
    project_id: str,
    family: str,
    entity_name: str,
    filename: str,
    content_type: str,
    sha256: str,
    abs_file_path: Path,
    status: str,
    is_mock: bool,
    provenance: dict[str, Any] | None = None,
    existing_library_version_id: str | None = None,
    actor: str = "migration",
) -> AssetVersionRef:
    """Losslessly map a legacy M4AssetVersion into the Public Asset Center without modifying original bytes/SHAs.

    * Never promotes ``is_mock=True`` files to ``PROMOTED``.
    * Deduplicates idempotently by ``existing_library_version_id`` or provenance ``m4_asset_version_id``.
    """
    if existing_library_version_id:
        lv = platform_db.get(LibraryVersion, existing_library_version_id)
        if lv is not None:
            la = platform_db.get(LibraryAsset, lv.library_asset_id)
            if la is not None:
                return _build_ref(platform_db, la, lv)

    # Check if already backfilled earlier in provenance
    for lv in platform_db.scalars(
        select(LibraryVersion).where(LibraryVersion.content_sha256 == sha256)
    ).all():
        if (lv.provenance or {}).get("m4_asset_version_id") == m4_asset_id:
            la = platform_db.get(LibraryAsset, lv.library_asset_id)
            if la is not None:
                return _build_ref(platform_db, la, lv)

    if not abs_file_path.is_file():
        raise HTTPException(404, {"code": "M4_ASSET_FILE_MISSING", "message": f"历史素材文件缺失：{filename}"})
    content = abs_file_path.read_bytes()
    actual_sha = hashlib.sha256(content).hexdigest()
    if actual_sha != sha256:
        raise HTTPException(409, {"code": "M4_ASSET_SHA_MISMATCH", "message": f"历史素材校验和不一致：{filename}"})

    media_kind = ("video" if content_type.startswith("video/") or family == "reference_video"
                  else "audio" if content_type.startswith("audio/") or family == "voice" else "image")
    category = FAMILY_TO_CATEGORY.get(family, "other")
    purpose = {"audio": "audio_import", "video": "video_import"}.get(media_kind, "reference")

    ensure_storage_writable(platform_db)
    storage_path, _stored = store_library_asset(
        platform_db,
        settings,
        content,
        actual_sha,
        kind=media_kind,
        base=readable_base(filename, media_kind),
        extension=Path(filename).suffix or (".wav" if media_kind == "audio" else ".png"),
    )
    rights_status = "APPROVED" if (status == "promoted" and not is_mock) else "DECLARED"
    rights = LibraryRights(
        source_type="manual4_legacy_migration",
        license_kind="USER_UPLOADED_SOURCE",
        scope="asset",
        statement="Lossless migration from legacy M4AssetVersion",
        subject=entity_name,
        allowed_project_ids=[project_id],
        permitted_uses=["research", "personal", "non_commercial"],
        commercial_allowed=False,
        status=rights_status,
        recorded_actor=actor,
        approved_by=actor if rights_status == "APPROVED" else None,
    )
    platform_db.add(rights)
    platform_db.flush()

    probe = probe_upload(media_kind, content, content_type)
    media = LibraryMedia(
        kind=media_kind,
        purpose=purpose,
        filename=filename,
        content_type=content_type,
        sha256=actual_sha,
        storage_path=storage_path,
        byte_size=len(content),
        width=probe.width,
        height=probe.height,
        duration_s=probe.duration_s,
        rights_id=rights.id,
        created_by=actor,
    )
    platform_db.add(media)
    platform_db.flush()

    la = LibraryAsset(
        title=entity_name[:200],
        kind=media_kind,
        category=category,
        tags=[family, "manual4", "migrated"],
        collection="manual4-migrated",
        created_by=actor,
    )
    platform_db.add(la)
    platform_db.flush()

    target_status = "PROMOTED" if (status == "promoted" and not is_mock) else "CANDIDATE"
    lv = LibraryVersion(
        library_asset_id=la.id,
        ordinal=1,
        filename=filename,
        kind=media_kind,
        content_type=content_type,
        content_sha256=actual_sha,
        storage_path=storage_path,
        byte_size=len(content),
        width=probe.width,
        height=probe.height,
        duration_s=probe.duration_s,
        source_mode="UPLOAD",
        rights_id=rights.id,
        provenance={
            **(provenance or {}),
            "m4_asset_version_id": m4_asset_id,
            "m4_project_id": project_id,
            "migrated_from": "manual4_legacy",
        },
        qc={"result": "passed", "tool": "legacy_migration_sha_verified"},
        status=target_status,
        is_mock=bool(is_mock),
        approved_by=actor if target_status == "PROMOTED" else None,
        approved_at=utcnow() if target_status == "PROMOTED" else None,
        created_by=actor,
    )
    platform_db.add(lv)
    platform_db.flush()
    if target_status == "PROMOTED":
        la.current_version_id = lv.id
    platform_db.flush()
    return _build_ref(platform_db, la, lv)
