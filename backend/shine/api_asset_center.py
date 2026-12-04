from __future__ import annotations

import hashlib
import json
import logging
from itertools import islice
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError

from shine.api_common import DBSession, app_settings
from shine.api_loras import _raise_lora_http, resolve_image_style_request
from shine.api_operator import Operator
from shine.asset_center import service
from shine.asset_center.character_sheet import (
    CHARACTER_SHEET_LAYOUT_VERSION,
    CHARACTER_SHEET_NEGATIVE_PROMPT,
    CHARACTER_SHEET_OPERATION,
    CLOSEUP_TARGET_WIDTH,
    STEP_SPECS,
    STEP_TARGET_HEIGHT,
    freeze_character_sheet_lora,
    project_character_sheet_lora,
)
from shine.asset_center.contracts import (
    MAX_QWEN_EDIT_IMAGES,
    QWEN_EDIT_COMMIT,
    QWEN_EDIT_PATH,
    QWEN_EDIT_REPOSITORY,
    QWEN_EDIT_TEMPLATE_SHA256,
    map_qwen_reference_slots,
    normalize_engine_params,
    qwen_edit_adapter_hash,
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
from shine.comfyops.assets import require_rights as require_project_rights
from shine.comfyops.models import RightsRecord
from shine.config import Settings
from shine.materialprep import runtime as image_runtime
from shine.materialprep.contracts import ImageStyleRequest
from shine.materialprep.engines import moss_krea2
from shine.materialprep.engines.registry import ENGINE_MOSS_KREA2, ENGINE_QWEN_2_1, ENGINES
from shine.media.artifacts import safe_asset_path
from shine.models import Asset, Project, new_id, utcnow
from shine.platform_projects import WORKFLOW_MANUAL4, get_workflow_kind_if_known
from shine.security import probe_upload, safe_filename, verify_upload
from shine.services import add_audit

router = APIRouter(prefix="/api/v1", tags=["shine-assets-center"])
SettingsDep = Annotated[Settings, Depends(app_settings)]
log = logging.getLogger(__name__)
_ACTIVE_OR_UNCERTAIN_IMAGE_TASKS = (
    "QUEUED", "WAITING_GPU", "RUNNING", "CANCEL_REQUESTED", "UNKNOWN", "RECONCILE_REQUIRED",
)


def _require_director7_project_if_present(db: DBSession, project_id: str | None) -> None:
    if not project_id:
        return
    if get_workflow_kind_if_known(db, project_id) == WORKFLOW_MANUAL4:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "PROJECT_IS_MANUAL4_NOT_DIRECTOR7",
                "message": "该项目属于四阶 H3 自主制片线，禁止通过七阶资产入口写入七阶业务表。",
                "project_id": project_id,
            },
        )


def _asset_root(db, settings):
    from shine.media.output_layout import output_root

    return output_root(db, settings)


def _validated_library_task(
    db, mode: str, fingerprint: str | None, *, category_family: str | None = None, require_alpha: bool = False
):
    """Thin alias - the rule itself lives in ``shine.asset_center.evidence``."""
    from shine.asset_center.evidence import validated_library_task

    return validated_library_task(
        db, mode, fingerprint, category_family=category_family, require_alpha=require_alpha
    )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateAsset(Strict):
    title: str = Field(min_length=1, max_length=200)
    kind: Literal["image", "audio"]
    category: Literal["character", "scene", "prop", "costume", "voice", "dialogue", "sfx", "music", "other"]
    tags: list[str] = Field(default_factory=list, max_length=40)
    collection: str | None = Field(default=None, max_length=120)
    media_id: str | None = None
    source_mode: str = Field(default="UPLOAD", max_length=24)
    prompt: str = Field(default="", max_length=8000)


class PatchAsset(Strict):
    expected_state_version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = None
    tags: list[str] | None = Field(default=None, max_length=40)
    collection: str | None = Field(default=None, max_length=120)
    favorite: bool | None = None


class NewVersion(Strict):
    media_id: str
    parent_version_id: str | None = None
    source_mode: str = Field(default="UPLOAD", max_length=24)
    prompt: str = Field(default="", max_length=8000)
    references: list[dict[str, Any]] = Field(default_factory=list, max_length=10)


class RightsApproval(Strict):
    expected_snapshot: str
    evidence: str = Field(min_length=8, max_length=2000)
    allowed_project_ids: list[str] = Field(default_factory=list, max_length=200)
    permitted_uses: list[Literal["research", "personal", "non_commercial", "commercial"]] = Field(default_factory=list)
    commercial_allowed: bool = False


class RightsPatch(Strict):
    expected_snapshot: str
    evidence: str = Field(min_length=8, max_length=2000)
    allowed_project_ids: list[str] = Field(max_length=200)
    permitted_uses: list[Literal["research", "personal", "non_commercial", "commercial"]] = Field(max_length=4)
    commercial_allowed: bool = False
    expires_at: str | None = None
    license_kind: str | None = Field(default=None, max_length=80)


class PromoteVersion(Strict):
    grant_id: str
    snapshot: str
    evidence: str = Field(default="", max_length=2000)


class Assignment(Strict):
    project_id: str
    library_version_id: str
    role: Literal[
        "character", "costume", "scene", "prop", "voice", "dialogue", "sfx", "music", "style_reference", "generic"
    ]
    entity_id: str | None = Field(default=None, max_length=80)
    usage_scope: Literal["local", "research", "personal", "non_commercial", "commercial"] = "local"
    idempotency_key: str = Field(min_length=8, max_length=100)
    confirmed: bool = True
    requirement_context: dict[str, str] | None = None


class SaveToLibrary(Strict):
    title: str = Field(min_length=1, max_length=200)
    category: Literal["character", "scene", "prop", "costume", "voice", "dialogue", "sfx", "music", "other"]
    tags: list[str] = Field(default_factory=list, max_length=40)
    confirmed_rights: bool = True


class ImageReference(Strict):
    media_id: str | None = None
    version_id: str | None = None
    order: int = Field(ge=0, le=9)
    role: str = Field(min_length=1, max_length=32)


class ImageJobRequest(ImageStyleRequest):
    idempotency_key: str = Field(min_length=8, max_length=80)
    title: str = Field(default="", max_length=200)
    mode: Literal["T2I", "I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"]
    prompt: str = Field(default="", max_length=8000)
    negative_prompt: str = Field(default="", max_length=1200)
    references: list[ImageReference] = Field(default_factory=list, max_length=10)
    mask_media_id: str | None = None
    output: dict[str, Any] = Field(default_factory=lambda: {"width": 1024, "height": 1024})
    seed: int | None = None
    candidate_count: int = Field(default=1, ge=1, le=4)
    category: str = "other"
    requirement_context: dict[str, Any] | None = None
    project_id: str | None = None
    transparent: bool = False
    target_asset_id: str | None = None
    parent_version_id: str | None = None
    expected_asset_state_version: int | None = Field(default=None, ge=1)
    validation_only: bool = False
    character_sheet: bool = False
    character_sheet_note: str = Field(default="", max_length=600)
    image_engine: Literal["qwen_image_2_1", "moss_krea2"] = ENGINE_QWEN_2_1
    engine_params: dict[str, Any] = Field(default_factory=dict)
    character_sheet_mode: bool = False
    scene_sheet_mode: bool = False


class VoiceJobRequest(Strict):
    idempotency_key: str = Field(min_length=8, max_length=80)
    mode: Literal["DESIGN", "AUTHORIZED_CLONE", "TTS"]
    title: str = Field(min_length=1, max_length=200)
    character: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=2000)
    reference_text: str = Field(default="", max_length=1000)
    text: str = Field(default="", max_length=1000)
    reference_media_id: str | None = None
    rights_id: str | None = None
    voice_profile_id: str | None = None
    emotion: str = Field(default="neutral", max_length=100)
    speed: float = Field(default=1, ge=0.5, le=2, allow_inf_nan=False)
    pause: float = Field(default=0, ge=0, le=3, allow_inf_nan=False)


class VoiceFreeze(Strict):
    grant_id: str
    snapshot: str
    listened: bool
    evidence: str = Field(min_length=4, max_length=1000)


class ReconcileRequest(Strict):
    evidence: str = Field(default="", max_length=1000)


class NewImageAttempt(Strict):
    confirmed: bool
    idempotency_key: str = Field(min_length=8, max_length=80)


def _capabilities(
    db, settings, *, engine_params: dict | None = None, object_info: dict | None = None,
    renderer_owned: bool | None = None,
) -> dict[str, Any]:
    _ = renderer_owned
    from shine.asset_center.scene_sheet import project_scene_sheet_lora
    from shine.comfyops.setup_summary import image_production_verdict, refuse_unprepared_image
    from shine.materialprep import qwen_workflow

    config = image_runtime.load_config(settings)
    try:
        fingerprint = image_runtime.current_fingerprint(config)
    except Exception:  # noqa: BLE001 - simplified test stubs may omit runtime config fields
        fingerprint = ""
    verified_families = [
        family for family in ("character", "scene", "prop")
        if fingerprint and _validated_library_task(db, "T2I", fingerprint, category_family=family) is not None
    ]
    # 唯一裁决：出图环境是否已整备就绪只问「基础配置」是否已绑定出图运行时（不重扫磁盘、
    # 不重算权重哈希、不重审节点合同、不查小样）。基础配置一次整备绑定后，素材中心全部
    # 创作方式直接放行，任何真实缺件由 ComfyUI 执行时原样回报。
    qwen_verdict = image_production_verdict(db, settings)
    qwen_admitted = bool(qwen_verdict["admitted"])
    setup_card = {key: qwen_verdict[key] for key in ("key", "label", "state", "summary", "next_step")}
    qwen_reason = (
        f"与「基础配置」同一结论：{qwen_verdict['summary']}" if qwen_admitted
        else refuse_unprepared_image(qwen_verdict)
    )
    cs_lora = project_character_sheet_lora(db, settings, object_info=object_info, probe_comfy=False)
    scene_lora = project_scene_sheet_lora(db, settings, object_info=object_info, probe_comfy=False)

    def lora_missing(lora: dict) -> str:
        return (f"未检测到「{lora.get('display_name') or 'Qwen 多视角镜头'}」LoRA"
                f"（{lora.get('lora_status') or 'NOT_INSTALLED'}）。{lora.get('setup_hint') or ''}")

    def qwen_row(extra: dict | None = None) -> dict[str, Any]:
        return {
            "state": "READY" if qwen_admitted else str(qwen_verdict["state"]),
            "can_generate": qwen_admitted,
            "can_validate": qwen_admitted,
            "reason": qwen_reason,
            "setup": setup_card,
            "graph_report": None,
            **(extra or {}),
        }

    # 多视图只多问一件事：那枚 LoRA 在不在（不可静默降级为无 LoRA）。
    cs_ready = qwen_admitted and bool(cs_lora["lora_ready"])
    from shine.asset_center.voice_execution import can_queue_voice

    voices = {
        "VOICE_DESIGN": {
            "state": "PENDING_LOCAL_VALIDATION",
            "can_generate": False,
            "can_queue": can_queue_voice(db, settings, "DESIGN"),
            "reason": "本机声音模型服务尚未完成此工作流的真人工验收。",
        },
        "VOICE_CLONE": {
            "state": "PENDING_LOCAL_VALIDATION",
            "can_generate": False,
            "can_queue": can_queue_voice(db, settings, "AUTHORIZED_CLONE"),
            "reason": "声音克隆使用本机声音模型和 WAV 样本，生成后可试听候选。",
        },
        "TTS_MANDARIN": {
            "state": "PENDING_LOCAL_VALIDATION",
            "can_generate": False,
            "can_queue": can_queue_voice(db, settings, "TTS"),
            "reason": "普通话合成、ASR、时间对齐和试听质量需本机实测。",
        },
        "SFX_MUSIC_IMPORT": {
            "state": "READY",
            "can_generate": False,
            "can_queue": False,
            "reason": "支持本地导入、播放、分类和检索，不提供虚构生成。",
        },
    }
    provenance = {
        "workflow": f"{QWEN_EDIT_REPOSITORY}/{QWEN_EDIT_PATH}",
        "source_commit": QWEN_EDIT_COMMIT,
        "source_sha256": QWEN_EDIT_TEMPLATE_SHA256,
        "max_total_images": MAX_QWEN_EDIT_IMAGES,
    }
    qwen_layer = (
        image_runtime.LAYER_RENDER_VERIFIED if len(verified_families) == len(image_runtime.FAMILIES)
        else (image_runtime.LAYER_GRAPH_VERIFIED if qwen_admitted else image_runtime.LAYER_NOT_CONFIGURED)
    )
    result = {
        "workspaces": ["director", "assets", "settings"],
        "image_capabilities": {
            "QWEN_IMAGE_T2I": qwen_row({"verified_families": verified_families}),
            "QWEN_IMAGE_I2I": qwen_row(provenance),
            "QWEN_IMAGE_CHARACTER_SHEET": qwen_row({
                **provenance,
                "state": "READY" if cs_ready else (
                    str(qwen_verdict["state"]) if not qwen_admitted else "LORA_REQUIRED"
                ),
                "can_generate": cs_ready,
                "can_validate": False,
                "reason": lora_missing(cs_lora) if qwen_admitted and not cs_ready else qwen_reason,
                "inherits": "QWEN_IMAGE_I2I",
                "lora_id": cs_lora["lora_id"],
                "lora_sha256": cs_lora["lora_sha256"],
                "lora_status": cs_lora["lora_status"],
                "lora_ready": cs_lora["lora_ready"],
                "setup_hint": cs_lora["setup_hint"],
                "layout_version": CHARACTER_SHEET_LAYOUT_VERSION,
            }),
            "QWEN_IMAGE_INPAINT": qwen_row(provenance),
            "QWEN_IMAGE_MULTIREF": qwen_row(provenance),
            "QWEN_IMAGE_WARDROBE": qwen_row({**provenance, "inherits": "QWEN_IMAGE_MULTIREF"}),
            "QWEN_IMAGE_RGBA": qwen_row(),
        },
        "voice_capabilities": voices,
        "t2i_runtime": {
            "layer": qwen_layer,
            "fingerprint": fingerprint,
            "graph_sha256": getattr(config, "graph_sha256", None) or qwen_workflow.BASE_GRAPH_SHA256,
            "output_node_id": getattr(config, "output_node_id", None),
            "blockers": [],
        },
    }
    engine_params = engine_params or moss_krea2.DEFAULT_PARAMS
    moss_card_verdict = image_production_verdict(db, settings, engine_params=engine_params)
    moss_modes = moss_card_verdict.get("modes") or {}

    def moss_words(verdict: dict) -> str:
        return (f"与「基础配置」同一结论：{verdict['summary']}" if verdict["admitted"]
                else refuse_unprepared_image(verdict))

    def moss_card_of(verdict: dict) -> dict:
        return {key: verdict[key] for key in ("key", "label", "state", "summary", "next_step")}

    reports: dict[str, dict[str, Any]] = {}
    for mode in moss_krea2.SPEC.supported_modes:
        try:
            names, mode_fp = image_runtime.moss_model_names(settings, config, mode, engine_params)
        except Exception:  # noqa: BLE001 - simplified test stubs may omit runtime config fields
            names, mode_fp = {}, None
        verdict = moss_modes.get(mode) or moss_card_verdict
        reports[mode] = {
            "layer": image_runtime.LAYER_GRAPH_VERIFIED if verdict["admitted"] else image_runtime.LAYER_NOT_CONFIGURED,
            "fingerprint": mode_fp,
            "names": names,
            "blockers": [],
            "graph_report": None,
        }
    from shine.asset_center.evidence import validated_library_task

    t2i, i2i = reports["T2I"], reports["I2I"]
    evidence = {"settings": settings, "engine_id": ENGINE_MOSS_KREA2}
    moss_families = {
        family: task.id for family in image_runtime.FAMILIES
        if t2i["fingerprint"] and (task := validated_library_task(
            db, "T2I", t2i["fingerprint"], category_family=family, **evidence,
        ))
    }
    refine_sample = (
        validated_library_task(db, "I2I", i2i["fingerprint"], **evidence) if i2i["fingerprint"] else None
    )

    def moss_cap(report: dict, mode: str, extra: dict | None = None) -> dict:
        verdict = moss_modes.get(mode) or moss_card_verdict
        admitted = bool(verdict["admitted"])
        return {
            "state": "READY" if admitted else str(verdict["state"]),
            "can_generate": admitted,
            "can_validate": admitted,
            "reason": moss_words(verdict),
            "setup": moss_card_of(verdict),
            "runtime_fingerprint": report["fingerprint"],
            "graph_report": None,
            "blockers": [],
            **(extra or {}),
        }

    moss_t2i = moss_cap(t2i, "T2I", {"verified_families": list(moss_families), "evidence_tasks": moss_families})
    moss_i2i = moss_cap(i2i, "I2I", {"verified": refine_sample is not None})
    result["image_capabilities"].update({
        moss_krea2.CAPABILITY_KEYS["T2I"]: moss_t2i,
        moss_krea2.CAPABILITY_KEYS["I2I"]: moss_i2i,
    })
    moss_sheets = {}
    for family, lora in (("character", cs_lora), ("scene", scene_lora)):
        sheet_ready = moss_t2i["can_generate"] and bool(lora.get("lora_ready"))
        sheet_verdict = moss_modes.get("T2I") or moss_card_verdict
        moss_sheets[family] = {
            **moss_t2i,
            "can_generate": sheet_ready,
            "can_validate": False,
            "state": "READY" if sheet_ready else (
                str(sheet_verdict["state"]) if not sheet_verdict["admitted"] else "LORA_REQUIRED"
            ),
            "reason": lora_missing(lora) if sheet_verdict["admitted"] and not sheet_ready else moss_t2i["reason"],
        }
    result["image_engines"] = {
        "default_engine": ENGINE_QWEN_2_1,
        "engines": {
            engine_id: {"label": spec.label, "supported_modes": list(spec.supported_modes),
                        "execution_topology": spec.execution_topology,
                        "supports_character_sheet": True, "supports_scene_sheet": True}
            for engine_id, spec in ENGINES.items()
        },
    }
    result["image_engines"]["engines"][ENGINE_QWEN_2_1]["runtime"] = result["t2i_runtime"]
    moss_layer = (
        image_runtime.LAYER_RENDER_VERIFIED if len(moss_families) == len(image_runtime.FAMILIES) else t2i["layer"]
    )
    result["image_engines"]["engines"][ENGINE_MOSS_KREA2].update({
        "runtime": {**t2i, "layer": moss_layer},
        "mode_runtimes": reports, "sheet_capabilities": moss_sheets,
    })
    return result


def _moss_request_capability(report: dict, payload: dict) -> tuple[dict, bool]:
    """Whether one MOSS + Krea 2 request may queue, read off the report's single verdict."""
    mode = payload["mode"]
    engine = report["image_engines"]["engines"][ENGINE_MOSS_KREA2]
    if payload.get("character_sheet_mode"):
        capability = engine["sheet_capabilities"]["character"]
    elif payload.get("scene_sheet_mode"):
        capability = engine["sheet_capabilities"]["scene"]
    else:
        capability = report["image_capabilities"][moss_krea2.CAPABILITY_KEYS[mode]]
    return capability, bool(capability["can_generate"])


def _media_public(row: LibraryMedia, rights: LibraryRights | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "purpose": row.purpose,
        "filename": row.filename,
        "content_type": row.content_type,
        "sha256": row.sha256,
        "byte_size": row.byte_size,
        "width": row.width,
        "height": row.height,
        "duration_s": row.duration_s,
        "rights_id": row.rights_id,
        "rights_snapshot_hash": service.canonical_hash(service.rights_snapshot(rights)) if rights else None,
        "media_url": f"/api/v1/asset-center/media/{row.id}/content",
        "created_at": row.created_at,
    }


@router.get("/asset-center/capabilities")
def capabilities(
    settings: SettingsDep, db: DBSession, moss_variant: Literal["sft", "base"] = "sft",
    use_moss_fast_lora: bool = False,
):
    params = normalize_engine_params(ENGINE_MOSS_KREA2, {
        "moss_variant": moss_variant, "use_moss_fast_lora": use_moss_fast_lora,
    })
    result = _capabilities(db, settings, engine_params=params)
    db.commit()
    return result


@router.post("/asset-center/uploads", status_code=201)
async def upload_media(
    file: Annotated[UploadFile, File()],
    asset_kind: Annotated[Literal["image", "audio"], Form()],
    purpose: Annotated[Literal["source", "reference", "mask", "audio_import", "voice_sample"], Form()],
    settings: SettingsDep,
    db: DBSession,
    source_type: Annotated[str, Form()] = "local_upload",
    license_kind: Annotated[str, Form()] = "UNSPECIFIED",
    rights_statement: Annotated[str, Form()] = "",
    subject: Annotated[str, Form()] = "",
    allowed_project_ids: Annotated[str, Form()] = "[]",
    permitted_uses: Annotated[str, Form()] = '["research"]',
    commercial_allowed: Annotated[bool, Form()] = False,
    expires_at: Annotated[str | None, Form()] = None,
):
    if purpose in {"mask", "reference", "source"} and asset_kind != "image":
        raise HTTPException(422, {"code": "UPLOAD_KIND_PURPOSE_MISMATCH", "message": "此入口需要图片文件"})
    if purpose in {"audio_import", "voice_sample"} and asset_kind != "audio":
        raise HTTPException(422, {"code": "UPLOAD_KIND_PURPOSE_MISMATCH", "message": "此入口需要音频文件"})
    filename = safe_filename(file.filename)
    content = await file.read(settings.max_upload_bytes + 1)
    if purpose == "mask" and Path(filename).suffix.lower() != ".png":
        raise HTTPException(415, {"code": "MASK_PNG_REQUIRED", "message": "遮罩画布只接受 PNG 文件"})
    projects = service.safe_json_list(allowed_project_ids, label="PROJECT_SCOPE")
    uses = service.safe_json_list(permitted_uses, label="PERMITTED_USES", max_length=4)
    expires = service.parse_expiry(expires_at)
    row = service.create_media(
        db,
        settings,
        content=content,
        filename=filename,
        kind=asset_kind,
        purpose=purpose,
        actor="local-user",
        source_type=source_type.strip()[:32],
        license_kind=license_kind.strip()[:80],
        scope="voice_clone" if purpose == "voice_sample" else "asset",
        statement=rights_statement.strip()[:2000],
        subject=subject.strip()[:160],
        allowed_project_ids=projects,
        permitted_uses=uses,
        commercial_allowed=commercial_allowed,
        expires_at=expires,
    )
    db.commit()
    return {**_media_public(row, db.get(LibraryRights, row.rights_id)), "rights_status": "DECLARED"}


@router.get("/asset-center/media/{media_id}/content")
def media_content(media_id: str, settings: SettingsDep, db: DBSession):
    row = db.get(LibraryMedia, media_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_MEDIA_NOT_FOUND", "message": "素材不存在"})
    path = safe_asset_path(_asset_root(db, settings), row.storage_path)
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row.sha256:
        raise HTTPException(409, {"code": "LIBRARY_MEDIA_HASH_CHANGED", "message": "素材校验失败"})
    return FileResponse(path, media_type=row.content_type, headers={"Cache-Control": "no-store"})


@router.get("/asset-center/assets")
def list_library_assets(
    db: DBSession,
    q: str = Query(default="", max_length=200),
    kind: str | None = None,
    category: str | None = None,
    favorite: bool | None = None,
    status: str = "ACTIVE",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    stmt = select(LibraryAsset).where(LibraryAsset.status == status)
    if kind:
        stmt = stmt.where(LibraryAsset.kind == kind)
    if category:
        stmt = stmt.where(LibraryAsset.category == category)
    if favorite is not None:
        stmt = stmt.where(LibraryAsset.favorite.is_(favorite))
    normalized = q.casefold().strip()
    stmt = stmt.order_by(LibraryAsset.updated_at.desc(), LibraryAsset.id)
    if normalized:
        matches = (
            row for row in db.scalars(stmt.execution_options(yield_per=100))
            if _matches_library_query(row, normalized)
        )
        rows = list(islice(matches, offset, offset + limit))
    else:
        rows = db.scalars(stmt.offset(offset).limit(limit)).all()
    output = []
    for row in rows:
        result = service.asset_data(db, row)
        result["usage_count"] = (
            db.query(LibraryProjectLink).filter(LibraryProjectLink.library_asset_id == row.id).count()
        )
        output.append(result)
    return {"items": output, "limit": limit, "offset": offset, "query": q}


def _matches_library_query(asset: LibraryAsset, term: str) -> bool:
    return not term or term in asset.title.casefold() or any(term in tag.casefold() for tag in (asset.tags or []))


@router.post("/asset-center/assets", status_code=201)
def create_library_asset(body: CreateAsset, settings: SettingsDep, db: DBSession):
    db.execute(text("BEGIN IMMEDIATE"))
    title = body.title.strip()
    if not title:
        raise HTTPException(422, {"code": "ASSET_TITLE_REQUIRED", "message": "请填写素材名称"})
    if body.media_id is None:
        row = LibraryAsset(
            title=title,
            kind=body.kind,
            category=body.category,
            tags=body.tags,
            collection=body.collection,
            created_by="local-user",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return service.asset_data(db, row, include_versions=True)
    media = db.get(LibraryMedia, body.media_id)
    if media is None:
        raise HTTPException(404, {"code": "LIBRARY_MEDIA_NOT_FOUND", "message": "导入文件不存在"})
    row = LibraryAsset(
        title=title,
        kind=body.kind,
        category=body.category,
        tags=body.tags,
        collection=body.collection,
        created_by="local-user",
    )
    db.add(row)
    db.flush()
    service.create_version_from_media(
        db, settings, asset=row, media=media, actor="local-user", source_mode=body.source_mode, prompt=body.prompt
    )
    add_audit(
        db, "local-user", "LIBRARY_ASSET_CREATED", "library_asset", row.id, {"kind": row.kind, "category": row.category}
    )
    db.commit()
    db.refresh(row)
    return service.asset_data(db, row, include_versions=True)


@router.get("/asset-center/assets/{asset_id}")
def get_library_asset(asset_id: str, db: DBSession):
    row = db.get(LibraryAsset, asset_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "素材不存在"})
    result = service.asset_data(db, row, include_versions=True)
    result["usage"] = [
        {
            "project_id": link.project_id,
            "project_asset_id": link.project_asset_id,
            "version_id": link.library_version_id,
            "role": link.role,
            "entity_id": link.entity_id,
            "usage_scope": link.usage_scope,
            "created_at": link.created_at,
        }
        for link in db.scalars(
            select(LibraryProjectLink)
            .where(LibraryProjectLink.library_asset_id == row.id)
            .order_by(LibraryProjectLink.created_at.desc())
        ).all()
    ]
    return result


@router.patch("/asset-center/assets/{asset_id}")
def patch_library_asset(asset_id: str, body: PatchAsset, db: DBSession):
    row = db.get(LibraryAsset, asset_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "素材不存在"})
    if row.state_version != body.expected_state_version:
        raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材已经在别处更新，请刷新后再改"})
    updates = body.model_dump(exclude_unset=True, exclude={"expected_state_version"})
    if "category" in updates and updates["category"] not in service.ASSET_CATEGORIES:
        raise HTTPException(422, {"code": "LIBRARY_CATEGORY_INVALID", "message": "素材分类无效"})
    if "tags" in updates and updates["tags"] is not None:
        updates["tags"] = list(dict.fromkeys(tag.strip() for tag in updates["tags"] if tag.strip()))
    result = db.execute(
        update(LibraryAsset)
        .where(
            LibraryAsset.id == row.id,
            LibraryAsset.state_version == body.expected_state_version,
        )
        .values(**updates, state_version=body.expected_state_version + 1, updated_at=utcnow())
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材已经在别处更新，请刷新后再改"})
    add_audit(
        db,
        "local-user",
        "LIBRARY_ASSET_METADATA_UPDATED",
        "library_asset",
        row.id,
        {"fields": sorted(updates), "state_version": body.expected_state_version + 1},
    )
    db.commit()
    db.refresh(row)
    return service.asset_data(db, row, include_versions=True)


@router.post("/asset-center/assets/{asset_id}/archive")
def archive_library_asset(asset_id: str, db: DBSession):
    row = db.get(LibraryAsset, asset_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "素材不存在"})
    row.status = "ARCHIVED"
    row.state_version += 1
    add_audit(db, "local-user", "LIBRARY_ASSET_ARCHIVED", "library_asset", row.id)
    db.commit()
    return service.asset_data(db, row)


@router.post("/asset-center/assets/{asset_id}/versions", status_code=201)
def new_library_version(asset_id: str, body: NewVersion, settings: SettingsDep, db: DBSession):
    db.execute(text("BEGIN IMMEDIATE"))
    asset = db.get(LibraryAsset, asset_id)
    media = db.get(LibraryMedia, body.media_id)
    if asset is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "素材不存在"})
    if media is None:
        raise HTTPException(404, {"code": "LIBRARY_MEDIA_NOT_FOUND", "message": "导入文件不存在"})
    refs = [item.model_dump() for item in body.references]
    version = service.create_version_from_media(
        db,
        settings,
        asset=asset,
        media=media,
        actor="local-user",
        source_mode=body.source_mode,
        prompt=body.prompt,
        parent_version_id=body.parent_version_id,
        references_manifest=refs,
    )
    db.commit()
    return service.version_data(db, version)


@router.get("/asset-center/assets/{asset_id}/versions")
def list_library_versions(asset_id: str, db: DBSession):
    if db.get(LibraryAsset, asset_id) is None:
        raise HTTPException(404, {"code": "LIBRARY_ASSET_NOT_FOUND", "message": "素材不存在"})
    rows = db.scalars(
        select(LibraryVersion)
        .where(LibraryVersion.library_asset_id == asset_id, LibraryVersion.status != "DELETED")
        .order_by(LibraryVersion.ordinal.desc())
    ).all()
    return [service.version_data(db, row) for row in rows]


@router.get("/asset-center/versions/{version_id}/media")
def version_media(version_id: str, settings: SettingsDep, db: DBSession):
    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    service.version_bytes(settings, row, root=_asset_root(db, settings))
    return FileResponse(
        safe_asset_path(_asset_root(db, settings), row.storage_path),
        media_type=row.content_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/asset-center/versions/{version_id}")
def get_library_version(version_id: str, db: DBSession):
    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    return service.version_data(db, row)


@router.post("/asset-center/rights/{rights_id}/approve")
def approve_library_rights(rights_id: str, body: RightsApproval, actor: Operator, db: DBSession):
    rights = db.get(LibraryRights, rights_id)
    if rights is None:
        raise HTTPException(404, {"code": "LIBRARY_RIGHTS_NOT_FOUND", "message": "授权记录不存在"})
    if rights.status == "REVOKED":
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_REVOKED", "message": "已撤销的授权不能恢复，请重新登记"})
    current_snapshot = service.canonical_hash(service.rights_snapshot(rights))
    if body.expected_snapshot != current_snapshot:
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_CHANGED", "message": "授权记录已变化，请刷新后重新确认"})
    if body.commercial_allowed and "commercial" not in body.permitted_uses:
        raise HTTPException(422, {"code": "COMMERCIAL_SCOPE_MISSING", "message": "商业授权需要同时勾选商业用途"})
    if rights.license_kind.upper().startswith("QWEN") and body.commercial_allowed:
        raise HTTPException(409, {"code": "MODEL_LICENSE_NONCOMMERCIAL", "message": "Qwen 研究许可不包含商业用途"})
    service.enforce_rights_ceiling(
        db,
        rights,
        allowed_project_ids=body.allowed_project_ids,
        permitted_uses=body.permitted_uses,
        commercial_allowed=body.commercial_allowed,
        expires_at=rights.expires_at,
    )
    rights.allowed_project_ids = body.allowed_project_ids
    rights.permitted_uses = body.permitted_uses
    rights.commercial_allowed = body.commercial_allowed
    rights.status = "APPROVED"
    rights.approved_by = actor
    add_audit(
        db,
        actor,
        "LIBRARY_RIGHTS_APPROVED",
        "library_rights",
        rights.id,
        {
            "evidence": body.evidence,
            "scope": rights.scope,
            "license_kind": rights.license_kind,
            "allowed_project_count": len(body.allowed_project_ids),
            "commercial_allowed": body.commercial_allowed,
        },
    )
    db.commit()
    return {**service.rights_snapshot(rights), "snapshot_hash": service.canonical_hash(service.rights_snapshot(rights))}


@router.patch("/asset-center/rights/{rights_id}")
def update_library_rights(rights_id: str, body: RightsPatch, actor: Operator, db: DBSession):
    rights = db.get(LibraryRights, rights_id)
    if rights is None:
        raise HTTPException(404, {"code": "LIBRARY_RIGHTS_NOT_FOUND", "message": "授权记录不存在"})
    if rights.status == "REVOKED" or rights.revoked_at is not None:
        raise HTTPException(
            409, {"code": "LIBRARY_RIGHTS_REVOKED", "message": "已撤销的授权不能恢复，请重新导入并登记"}
        )
    if service.canonical_hash(service.rights_snapshot(rights)) != body.expected_snapshot:
        raise HTTPException(409, {"code": "LIBRARY_RIGHTS_CHANGED", "message": "授权已变化，请刷新后重试"})
    if body.commercial_allowed and ("commercial" not in body.permitted_uses or not body.license_kind):
        raise HTTPException(
            422, {"code": "COMMERCIAL_LICENSE_EVIDENCE_REQUIRED", "message": "商业用途需要明确许可类型与授权范围"}
        )
    if (body.license_kind or rights.license_kind).upper().startswith("QWEN") and body.commercial_allowed:
        raise HTTPException(409, {"code": "MODEL_LICENSE_NONCOMMERCIAL", "message": "Qwen 研究许可不包含商业用途"})
    expires_at = service.parse_expiry(body.expires_at)
    service.enforce_rights_ceiling(
        db,
        rights,
        allowed_project_ids=body.allowed_project_ids,
        permitted_uses=body.permitted_uses,
        commercial_allowed=body.commercial_allowed,
        expires_at=expires_at,
    )
    rights.allowed_project_ids = body.allowed_project_ids
    rights.permitted_uses = body.permitted_uses
    rights.commercial_allowed = body.commercial_allowed
    rights.expires_at = expires_at
    if body.license_kind:
        rights.license_kind = body.license_kind
    rights.status = "APPROVED"
    rights.approved_by = actor
    add_audit(
        db,
        actor,
        "LIBRARY_RIGHTS_SCOPE_UPDATED",
        "library_rights",
        rights.id,
        {"evidence": body.evidence, "commercial_allowed": rights.commercial_allowed},
    )
    db.commit()
    return {**service.rights_snapshot(rights), "snapshot_hash": service.canonical_hash(service.rights_snapshot(rights))}


@router.post("/asset-center/rights/{rights_id}/revoke")
def revoke_library_rights(
    rights_id: str, evidence: Annotated[str, Query(min_length=4, max_length=1000)], actor: Operator, db: DBSession
):
    rights = db.get(LibraryRights, rights_id)
    if rights is None:
        raise HTTPException(404, {"code": "LIBRARY_RIGHTS_NOT_FOUND", "message": "授权记录不存在"})
    rights.status = "REVOKED"
    rights.revoked_at = utcnow()
    add_audit(db, actor, "LIBRARY_RIGHTS_REVOKED", "library_rights", rights.id, {"evidence": evidence})
    db.commit()
    return service.rights_snapshot(rights)


@router.post("/asset-center/versions/{version_id}/qc")
def qc_library_version(version_id: str, settings: SettingsDep, db: DBSession):
    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    if row.status == "PROMOTED":
        raise HTTPException(409, {"code": "LIBRARY_VERSION_IMMUTABLE", "message": "正式版本不可覆盖审核结果"})
    data = service.version_bytes(settings, row, root=_asset_root(db, settings))
    verify_upload(row.kind, row.filename, data, settings.max_upload_bytes)
    media = probe_upload(row.kind, data, row.content_type)
    from shine.quality.technical import _full_decode_check

    decoded = _full_decode_check(safe_asset_path(_asset_root(db, settings), row.storage_path), settings.ffmpeg_path)
    alpha: Any = "NOT_REQUESTED"
    if row.content_type == "image/png" and (row.provenance or {}).get("transparent"):
        alpha = validate_rgba_output(data)
    prior_qc = row.qc or {}
    dialogue_qc = prior_qc.get("dialogue") or (row.provenance or {}).get("dialogue_qc")
    hard_dialogue_errors = (dialogue_qc or {}).get("hard_errors") or []
    qc = {
        "technical": decoded.status,
        "decode": decoded.model_dump(),
        "sha256": row.content_sha256,
        "dimensions": {"width": media.width, "height": media.height},
        "alpha": alpha,
        "semantic": "PENDING_HUMAN_REVIEW",
        "is_mock": row.is_mock,
        "dialogue": dialogue_qc,
    }
    if hard_dialogue_errors or decoded.status == "fail":
        status = "QC_FAILED"
    else:
        # ``unavailable``（工具缺失，无法判定）与 ``pass`` 都进入人工审片：
        # 审查模块以辅助为定位，不作为项目硬阻滞设置；只有真实技术失败或对白硬错误才标 QC_FAILED。
        status = "READY_FOR_REVIEW"
    updated = db.execute(update(LibraryVersion).where(
        LibraryVersion.id == version_id, LibraryVersion.status == row.status,
    ).values(qc=qc, status=status))
    if updated.rowcount != 1:
        raise HTTPException(409, {"code": "LIBRARY_VERSION_CHANGED", "message": "素材版本已变更，请刷新。"})
    add_audit(db, "local-user", "LIBRARY_VERSION_TECHNICAL_QC", "library_version", row.id, qc)
    db.commit()
    return service.version_data(db, row)


@router.post("/asset-center/versions/{version_id}/grant")
def grant_version_promotion(version_id: str, actor: Operator, db: DBSession):
    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    if row.status != "READY_FOR_REVIEW" or row.is_mock:
        raise HTTPException(
            409, {"code": "LIBRARY_VERSION_NOT_REVIEWABLE", "message": "技术审核未通过或结果来自模拟执行"}
        )
    service.require_version_rights(db, row)
    return service.issue_grant(db, actor, "library_promote", row)


@router.post("/asset-center/versions/{version_id}/promote")
def promote_version(version_id: str, body: PromoteVersion, actor: Operator, settings: SettingsDep, db: DBSession):
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    service.consume_grant(db, actor, "library_promote", row, body.grant_id, body.snapshot)
    if row.status != "READY_FOR_REVIEW" or row.is_mock:
        raise HTTPException(409, {"code": "LIBRARY_VERSION_NOT_REVIEWABLE", "message": "候选版本还不能晋升"})
    service.require_version_rights(db, row)
    service.version_bytes(settings, row, root=_asset_root(db, settings))
    row.status = "PROMOTED"
    row.approved_by = actor
    row.approved_at = utcnow()
    asset = db.get(LibraryAsset, row.library_asset_id)
    if asset is None:
        raise HTTPException(409, {"code": "LIBRARY_ASSET_MISSING", "message": "素材记录不存在"})
    expected_asset_state_version = asset.state_version
    result = db.execute(
        update(LibraryAsset)
        .where(
            LibraryAsset.id == asset.id,
            LibraryAsset.state_version == expected_asset_state_version,
        )
        .values(
            current_version_id=row.id,
            state_version=expected_asset_state_version + 1,
            updated_at=utcnow(),
        )
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材状态已更新，请刷新"})
    if asset.category == "voice":
        profile = db.scalar(select(LibraryVoiceProfile).where(LibraryVoiceProfile.version_id == row.id))
        if profile is None:
            profile = LibraryVoiceProfile(
                library_asset_id=asset.id,
                version_id=row.id,
                conditioning_media_id=(row.provenance or {}).get("reference_media_id")
                or (
                    (row.provenance or {}).get("source_media_id")
                    if (row.provenance or {}).get("media_purpose") == "voice_sample"
                    else None
                ),
                voice_hash=row.content_sha256,
                source=(row.provenance or {}).get("voice_source")
                or (
                    "AUTHORIZED_CLONE"
                    if (row.provenance or {}).get("media_purpose") == "voice_sample"
                    else "ORIGINAL_DESIGN"
                ),
                description=row.prompt,
                rights_id=row.rights_id,
                status="PREVIEW",
                created_by=actor,
            )
            db.add(profile)
    add_audit(
        db,
        actor,
        "LIBRARY_VERSION_PROMOTED",
        "library_version",
        row.id,
        {"asset_id": asset.id, "content_sha256": row.content_sha256, "evidence": body.evidence},
    )
    db.commit()
    return service.version_data(db, row)


@router.post("/asset-center/assets/{asset_id}/select-version")
def select_library_version(
    asset_id: str,
    version_id: Annotated[str, Query()],
    expected_state_version: Annotated[int, Query(ge=1)],
    db: DBSession,
):
    asset = db.get(LibraryAsset, asset_id)
    row = db.get(LibraryVersion, version_id)
    if asset is None or row is None or row.library_asset_id != asset_id:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "版本不存在"})
    if asset.state_version != expected_state_version:
        raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材状态已更新，请刷新"})
    if row.status != "PROMOTED":
        raise HTTPException(409, {"code": "LIBRARY_VERSION_NOT_PROMOTED", "message": "只能选择已晋升版本"})
    result = db.execute(
        update(LibraryAsset)
        .where(
            LibraryAsset.id == asset.id,
            LibraryAsset.state_version == expected_state_version,
        )
        .values(
            current_version_id=row.id,
            state_version=expected_state_version + 1,
            updated_at=utcnow(),
        )
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材状态已更新，请刷新"})
    add_audit(
        db,
        "local-user",
        "LIBRARY_CURRENT_VERSION_CHANGED",
        "library_asset",
        asset.id,
        {"version_id": row.id, "sha256": row.content_sha256},
    )
    db.commit()
    db.refresh(asset)
    return service.asset_data(db, asset, include_versions=True)


@router.get("/asset-center/visual-facts")
def asset_visual_facts(project_id: Annotated[str, Query()], db: DBSession):
    """Read-only projection of the facts that govern a project's material images."""
    from shine.materialprep.prompt_source import project_visual_facts

    _require_director7_project_if_present(db, project_id)
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND", "message": "作品不存在"})
    return {**project_visual_facts(db, project_id), "project_title": project.title}


@router.post("/asset-center/image-jobs", status_code=202)
def create_image_jobs(body: ImageJobRequest, settings: SettingsDep, db: DBSession):
    return _queue_image_jobs(body, settings, db)


def _queue_image_jobs(body: ImageJobRequest, settings, db, *, prior_payload: dict | None = None):
    payload = body.model_dump(mode="json", exclude={
        "style_preset", "style_loras", "negative_prompt", "image_engine", "engine_params",
        "character_sheet_mode", "scene_sheet_mode",
    })
    is_moss = body.image_engine == ENGINE_MOSS_KREA2
    params = normalize_engine_params(body.image_engine, body.engine_params)
    refs = None
    if is_moss:
        payload.update(image_engine=body.image_engine, engine_params=params,
                       character_sheet_mode=body.character_sheet_mode, scene_sheet_mode=body.scene_sheet_mode)
        refs = validate_image_request(payload)
        if body.validation_only and body.has_image_style:
            raise HTTPException(422, {
                "code": "ENGINE_VALIDATION_STYLE_UNSUPPORTED", "message": "验证小样使用基础精修模型",
            })
    elif body.character_sheet_mode or body.scene_sheet_mode:
        raise HTTPException(422, {"code": "ENGINE_MODE_UNSUPPORTED", "message": "请使用现有的 Qwen 多视图入口"})
    if body.category not in service.ASSET_CATEGORIES:
        raise HTTPException(422, {"code": "LIBRARY_CATEGORY_INVALID", "message": "素材分类无效"})
    if not (body.character_sheet or body.character_sheet_mode) and body.character_sheet_note.strip():
        raise HTTPException(
            422, {"code": "CHARACTER_SHEET_NOTE_REQUIRES_MODE", "message": "补充描述仅用于角色定妆照生成模式"}
        )
    if body.mode == "RGBA" and body.mask_media_id and body.has_image_style:
        raise HTTPException(422, {"code": "IMAGE_LORA_UNSUPPORTED_FOR_LOCAL_OPERATION",
                                  "message": "手动画布抠图直接处理像素，不能挂载生图 LoRA。"})
    if body.character_sheet:
        if body.mode != "I2I":
            raise HTTPException(
                422, {"code": "CHARACTER_SHEET_REQUIRES_I2I", "message": "角色定妆照仅支持从图生图（I2I）入口启动"}
            )
        if body.has_image_style:
            raise HTTPException(
                422,
                {
                    "code": "CHARACTER_SHEET_STYLE_CONFLICT",
                    "message": "角色定妆照模式自动挂载「Qwen 多视角镜头」LoRA，禁止叠加其他风格配方或 LoRA",
                },
            )
        if body.category not in {"character", "costume"}:
            raise HTTPException(
                422, {"code": "CHARACTER_SHEET_CATEGORY_INVALID", "message": "角色定妆照仅支持人物或服装分类"}
            )
        from sqlalchemy import text

        from shine.comfyops.loras import (
            IMAGE_LORA_BASE,
            StyleLoraError,
            evaluate_style_lora_selection,
            image_style_payload,
        )

        try:
            db.execute(text("BEGIN IMMEDIATE"))
            if prior_payload is not None:
                image_style = image_style_payload(prior_payload)
                evaluate_style_lora_selection(
                    db,
                    settings,
                    image_style.get("style_loras"),
                    base_model=IMAGE_LORA_BASE,
                    frozen_image_metadata=True,
                )
            else:
                image_style = freeze_character_sheet_lora(db, settings)
        except StyleLoraError as exc:
            _raise_lora_http(exc)
    elif is_moss:
        from shine.comfyops.loras import KREA_IMAGE_LORA_BASE

        image_style = resolve_image_style_request(db, settings, body, prior_payload=prior_payload,
                                                  base_model=KREA_IMAGE_LORA_BASE)
    else:
        image_style = resolve_image_style_request(db, settings, body, prior_payload=prior_payload)
    payload.update(image_style)
    # A project-scoped generation inherits the frozen film medium and the story
    # world / era through the one composer, so the asset centre cannot render a
    # different film (photoreal / modern) than the project the user selected.
    facts_project = body.project_id or (body.requirement_context or {}).get("project_id")
    _require_director7_project_if_present(db, facts_project)
    if body.character_sheet:
        note = body.character_sheet_note.strip()
        payload["i2i_operation"] = CHARACTER_SHEET_OPERATION
        payload["character_sheet"] = True
        payload["character_sheet_note"] = note
        payload["character_sheet_layout_version"] = CHARACTER_SHEET_LAYOUT_VERSION
        payload["user_prompt"] = note
        payload["prompt"] = note
        payload["negative_prompt"] = CHARACTER_SHEET_NEGATIVE_PROMPT
    elif prior_payload is not None:
        payload.update({key: prior_payload[key] for key in (
            "user_prompt", "prompt", "negative_prompt", "prompt_template_version", "prompt_evidence",
            "project_visual_facts",
        ) if key in prior_payload})
    elif facts_project and body.prompt.strip() and (
        body.mode == "T2I" or (body.mode == "RGBA" and not body.references)
    ):
        from shine.materialprep.prompt_source import (
            PromptSourceError,
            compose_user_image_prompt,
            project_visual_facts,
        )

        facts = project_visual_facts(db, facts_project)
        family = "scene" if body.category == "scene" else "prop" if body.category == "prop" else "character"
        try:
            composed = compose_user_image_prompt(
                user_prompt=body.prompt, family=family, facts=facts, image_style=None if is_moss else image_style,
                negative_prompt=body.negative_prompt)
        except PromptSourceError as exc:
            raise HTTPException(
                422, {"code": exc.code, "message": "素材提示词无法合成", **exc.details}) from exc
        payload["user_prompt"] = body.prompt
        payload["prompt"] = composed.prompt
        payload["negative_prompt"] = composed.negative_prompt
        payload["prompt_template_version"] = composed.template_version
        payload["prompt_evidence"] = composed.as_evidence()
        payload["project_visual_facts"] = {
            "film_style": facts["film_style"], "film_type": facts["film_type"],
            "world": facts["world"], "style_version_id": facts["style_version_id"],
            "director_style_summary": facts.get("director_style_summary"),
        }
    elif is_moss:
        payload["negative_prompt"] = body.negative_prompt
    elif image_style or body.negative_prompt:
        from shine.materialprep.prompt_source import apply_image_lora_prompts

        payload["user_prompt"] = body.prompt
        payload["prompt"], payload["negative_prompt"] = apply_image_lora_prompts(
            body.prompt, body.negative_prompt, image_style.get("style_loras") or [],
            style_preset=image_style.get("style_preset_snapshot"),
        )
    if body.requirement_context:
        from shine.comfyops.models import PLAN_PURPOSE_ASSET_PREPARATION, AssetRequirement, PreProductionPlan

        project_id = body.requirement_context.get("project_id")
        requirement_id = body.requirement_context.get("requirement_id")
        expected_hash = body.requirement_context.get("requirement_hash")
        requirement = db.get(AssetRequirement, requirement_id) if requirement_id else None
        plan = db.get(PreProductionPlan, requirement.plan_id) if requirement else None
        if (
            requirement is None
            or requirement.project_id != project_id
            or requirement.sha256 != expected_hash
            or plan is None
            or plan.project_id != project_id
            or plan.purpose != PLAN_PURPOSE_ASSET_PREPARATION
        ):
            raise HTTPException(
                409, {"code": "MATERIAL_REQUIREMENT_STALE", "message": "素材需求已经变化，请刷新后重新生成"}
            )
        payload["requirement_context"] = {
            "project_id": project_id,
            "requirement_id": requirement_id,
            "requirement_hash": expected_hash,
            "plan_id": plan.id,
        }
    if body.target_asset_id:
        target_asset = db.get(LibraryAsset, body.target_asset_id)
        if target_asset is None or target_asset.kind != "image" or target_asset.status != "ACTIVE":
            raise HTTPException(404, {"code": "IMAGE_TARGET_ASSET_NOT_FOUND", "message": "找不到可继续创作的图片素材"})
        if body.category != target_asset.category:
            raise HTTPException(
                409, {"code": "IMAGE_TARGET_CATEGORY_MISMATCH", "message": "新版本会沿用原素材分类，请先统一分类"}
            )
        if body.expected_asset_state_version != target_asset.state_version:
            raise HTTPException(409, {"code": "LIBRARY_ASSET_CHANGED", "message": "素材版本已变化，请刷新后重新选择"})
        parent_id = body.parent_version_id or target_asset.current_version_id
        parent = db.get(LibraryVersion, parent_id) if parent_id else None
        if parent is None or parent.library_asset_id != target_asset.id:
            raise HTTPException(
                409, {"code": "IMAGE_PARENT_VERSION_INVALID", "message": "请选择此素材中已晋升的来源版本"}
            )
        if parent.status != "PROMOTED" or parent.is_mock:
            raise HTTPException(
                409, {"code": "IMAGE_PARENT_VERSION_NOT_PROMOTED", "message": "只能从已晋升的真实版本继续创作"}
            )
        parent_rights = service.require_version_rights(db, parent, usage_scope="local")
        service.version_bytes(settings, parent, root=_asset_root(db, settings))
        payload["target_asset_id"] = target_asset.id
        payload["parent_version_id"] = parent.id
        payload["expected_asset_state_version"] = target_asset.state_version
        payload["target_asset_title"] = target_asset.title
        payload["parent_version_snapshot"] = {
            "version_id": parent.id,
            "sha256": parent.content_sha256,
            "rights_id": parent_rights.id,
            "rights_snapshot": service.rights_snapshot(parent_rights),
        }
    elif body.parent_version_id or body.expected_asset_state_version is not None:
        raise HTTPException(422, {"code": "IMAGE_TARGET_ASSET_REQUIRED", "message": "选择来源版本时需要同时选择素材"})
    if refs is None:
        refs = validate_image_request({**payload, "prompt": body.prompt})
    payload["output"] = (
        {"width": CLOSEUP_TARGET_WIDTH, "height": STEP_TARGET_HEIGHT}
        if body.character_sheet
        else {
            "width": (body.output or {}).get("width", 1024),
            "height": (body.output or {}).get("height", 1024),
        }
    )
    if body.scene_sheet_mode:
        from shine.asset_center.scene_sheet import SCENE_VIEW_HEIGHT, SCENE_VIEW_WIDTH

        payload["output"] = {"width": SCENE_VIEW_WIDTH, "height": SCENE_VIEW_HEIGHT}
    reference_rows = []
    for ref in refs:
        if ref.get("media_id"):
            media = db.get(LibraryMedia, ref["media_id"])
            if media is None or media.kind != "image" or media.purpose in {"mask", moss_krea2.INTERMEDIATE_PURPOSE}:
                raise HTTPException(
                    404, {"code": "IMAGE_REFERENCE_NOT_FOUND", "message": "有一张参考图不存在或用途不正确"}
                )
            rights = service.require_rights(db.get(LibraryRights, media.rights_id), usage_scope="local")
            service.media_bytes(settings, media, root=_asset_root(db, settings))
            reference_rows.append(
                {
                    **ref,
                    "sha256": media.sha256,
                    "rights_id": rights.id,
                    "rights_snapshot": service.rights_snapshot(rights),
                    "width": media.width,
                    "height": media.height,
                }
            )
        else:
            version = db.get(LibraryVersion, ref.get("version_id"))
            if version is None or version.kind != "image" or version.status != "PROMOTED" or version.is_mock:
                raise HTTPException(
                    404, {"code": "IMAGE_REFERENCE_NOT_FOUND", "message": "全局参考版本不存在或尚未晋升"}
                )
            rights = service.require_version_rights(db, version, usage_scope="local")
            service.version_bytes(settings, version, root=_asset_root(db, settings))
            reference_rows.append(
                {
                    **ref,
                    "sha256": version.content_sha256,
                    "rights_id": rights.id,
                    "rights_snapshot": service.rights_snapshot(rights),
                    "width": version.width,
                    "height": version.height,
                }
            )
    mask_info = None
    if body.mask_media_id:
        mask = db.get(LibraryMedia, body.mask_media_id)
        if mask is None or mask.purpose != "mask" or mask.kind != "image" or not reference_rows:
            raise HTTPException(409, {"code": "MASK_MEDIA_NOT_FOUND", "message": "遮罩文件或原图不存在"})
        first_reference = reference_rows[0]
        source = (
            db.get(LibraryMedia, first_reference["media_id"])
            if first_reference.get("media_id")
            else db.get(LibraryVersion, first_reference.get("version_id"))
        )
        mask_rights = service.require_rights(db.get(LibraryRights, mask.rights_id), usage_scope="local")
        mask_info = validate_aligned_mask(
            (source.width or 0),
            (source.height or 0),
            service.media_bytes(settings, mask, root=_asset_root(db, settings)),
        )
        mask_info["media_id"] = mask.id
        mask_info["rights_snapshot"] = service.rights_snapshot(mask_rights)
    if body.mode == "INPAINT":
        source = (
            db.get(LibraryMedia, reference_rows[0]["media_id"])
            if reference_rows[0].get("media_id")
            else db.get(LibraryVersion, reference_rows[0].get("version_id"))
        )
        if source is None or source.content_type != "image/png":
            raise HTTPException(
                415,
                {
                    "code": "INPAINT_PNG_SOURCE_REQUIRED",
                    "message": "局部修订目前要求使用 PNG 底图，以保证遮罩像素逐点对齐",
                },
            )
        if payload["output"]["width"] != source.width or payload["output"]["height"] != source.height:
            raise HTTPException(
                409, {"code": "INPAINT_OUTPUT_SIZE_MISMATCH", "message": "局部修订输出尺寸必须与底图和遮罩完全一致"}
            )
    manual_cutout = body.mode == "RGBA" and mask_info is not None
    if manual_cutout:
        if len(reference_rows) != 1:
            raise HTTPException(
                422, {"code": "RGBA_CUTOUT_SINGLE_SOURCE_REQUIRED", "message": "手动画布去背景需要且只需要一张底图"}
            )
        source_ref = reference_rows[0]
        source = (
            db.get(LibraryMedia, source_ref["media_id"])
            if source_ref.get("media_id")
            else db.get(LibraryVersion, source_ref["version_id"])
        )
        if source is None or source.content_type != "image/png":
            raise HTTPException(415, {"code": "RGBA_CUTOUT_PNG_REQUIRED", "message": "手动画布去背景目前需要 PNG 底图"})
        if payload["output"]["width"] != source.width or payload["output"]["height"] != source.height:
            raise HTTPException(409, {"code": "RGBA_CUTOUT_SIZE_MISMATCH", "message": "输出尺寸必须与底图和遮罩一致"})
        if body.candidate_count != 1:
            raise HTTPException(422, {"code": "RGBA_CUTOUT_CANDIDATE_COUNT", "message": "一次去背景只建立一个候选版本"})
        mask_info["semantics"] = "white=keep_subject,black=remove_background"
        payload["alpha_operation"] = "MASK_CUTOUT_V1"
    payload["references"] = reference_rows
    payload["mask"] = mask_info
    payload["transparent"] = bool(body.transparent or body.mode == "RGBA")
    payload["validation_only"] = body.validation_only
    graph_references = list(reference_rows)
    if body.mode == "INPAINT" and mask_info is not None:
        graph_references.append(
            {
                "order": len(graph_references),
                "role": "mask_annotation",
                "sha256": mask_info["sha256"],
                "media_id": mask_info["media_id"],
                "width": mask_info["width"],
                "height": mask_info["height"],
            }
        )
    payload["graph_references"] = graph_references
    payload["reference_slot_map"] = (
        {"LoadImage.image": {**graph_references[0], "slot": 1}} if is_moss and graph_references
        else map_qwen_reference_slots(graph_references) if graph_references else {}
    )
    if is_moss:
        if body.validation_only and body.candidate_count != 1:
            raise HTTPException(
                422, {"code": "VALIDATION_CANDIDATE_COUNT_INVALID", "message": "本机验证一次只排队 1 个样例"}
            )
        report = _capabilities(db, settings, engine_params=params)
        capability, can_queue = _moss_request_capability(report, payload)
        if can_queue and (body.character_sheet_mode or body.scene_sheet_mode):
            from shine.asset_center.scene_sheet import freeze_scene_sheet_lora
            from shine.comfyops.loras import StyleLoraError

            field = "character_sheet_lora" if body.character_sheet_mode else "scene_sheet_lora"
            freeze_lora = freeze_character_sheet_lora if body.character_sheet_mode else freeze_scene_sheet_lora
            try:
                payload[field] = prior_payload[field] if prior_payload and field in prior_payload else freeze_lora(
                    db, settings,
                )
            except StyleLoraError as exc:
                _raise_lora_http(exc)
    else:
        cap_key = {
            "T2I": "QWEN_IMAGE_T2I",
            "I2I": "QWEN_IMAGE_I2I",
            "INPAINT": "QWEN_IMAGE_INPAINT",
            "MULTIREF": "QWEN_IMAGE_MULTIREF",
            "WARDROBE": "QWEN_IMAGE_WARDROBE",
            "RGBA": "QWEN_IMAGE_RGBA",
        }[body.mode]
        if body.character_sheet:
            cap_key = "QWEN_IMAGE_CHARACTER_SHEET"
        elif body.transparent:
            cap_key = "QWEN_IMAGE_RGBA"
        capabilities = _capabilities(db, settings)["image_capabilities"]
        capability = capabilities[cap_key]
        # 唯一裁决：能不能排队只看基础配置那张卡的结论（已经算进 can_generate / can_validate）。
        # 这里曾经再按素材分族要一份小样、再按尺寸要一份 2K 小样，是与卡片并列的第二套裁决。
        can_queue = capability.get("can_generate", False)
        if manual_cutout:
            capability = {
                "state": "READY",
                "can_generate": True,
                "reason": "按用户实际绘制的白色主体遮罩生成透明 PNG；此为确定性本机像素操作，不调用图像模型。",
                "operation": "MASK_CUTOUT_V1",
            }
            can_queue = True
        if body.validation_only:
            if body.candidate_count != 1:
                raise HTTPException(
                    422, {"code": "VALIDATION_CANDIDATE_COUNT_INVALID", "message": "本机验证一次只排队 1 个样例"}
                )
            can_queue = bool(capability.get("can_validate"))
            if body.mode in {"I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"}:
                payload["validation_adapter_hash"] = qwen_edit_adapter_hash(body.mode)
        if body.mode == "T2I" and body.category not in {"character", "costume", "scene", "prop"}:
            can_queue = False
            capability = {**capability, "can_generate": False, "can_validate": False,
                          "reason": "请选择人物、服装、场景或道具分类。"}
    created = []
    for index in range(body.candidate_count):
        candidate_seed = (body.seed + index) if body.seed is not None else None
        if candidate_seed is not None and candidate_seed > 0xFFFFFFFFFFFFFFFF:
            raise HTTPException(422, {"code": "IMAGE_SEED_OUT_OF_RANGE", "message": "候选图片的随机种子超出范围"})
        item_payload = {**payload, "candidate_index": index, "seed": candidate_seed, "capability": capability}
        item_key = f"{body.idempotency_key}:{index + 1}"
        request_hash = service.canonical_hash(
            {key: value for key, value in item_payload.items() if key != "capability"}
        )
        prior = db.scalar(select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == item_key))
        if prior:
            if prior.request_hash != request_hash:
                raise HTTPException(409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "此生成编号已用于不同参数"})
            created.append(task_data(db, prior))
            continue
        task = LibraryRenderTask(
            idempotency_key=item_key,
            request_hash=request_hash,
            kind="image",
            mode=body.mode,
            payload=item_payload,
            workflow_revision_hash=(
                "MASK_CUTOUT_V1" if manual_cutout
                else None if is_moss or body.mode == "T2I"
                else QWEN_EDIT_TEMPLATE_SHA256
            ),
            runtime_fingerprint=None,
            status="QUEUED" if can_queue else "BLOCKED_CAPABILITY",
            external_outcome="NOT_SENT",
        )
        db.add(task)
        if image_style:
            db.flush()
            add_audit(db, "local-user", "LIBRARY_IMAGE_STYLE_SELECTED", "library_render_task", task.id,
                      image_style, project_id=facts_project)
        created.append(task)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        rows = [
            db.scalar(
                select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == f"{body.idempotency_key}:{i + 1}")
            )
            for i in range(body.candidate_count)
        ]
        if all(row is None for row in rows):
            raise HTTPException(
                409,
                {"code": "IMAGE_TASK_PERSISTENCE_CONFLICT", "message": "生成任务未能安全保存，请刷新后重试"},
            ) from exc
        if any(row is None for row in rows) or any(
            row.request_hash
            != service.canonical_hash(
                {**payload, "candidate_index": i, "seed": (body.seed + i) if body.seed is not None else None}
            )
            for i, row in enumerate(rows)
        ):
            raise HTTPException(
                409, {"code": "IMAGE_JOB_IDEMPOTENCY_CONFLICT", "message": "生成请求发生冲突，请刷新后重试"}
            ) from exc
        created = [task_data(db, row) for row in rows]
    created = [task_data(db, row) if isinstance(row, LibraryRenderTask) else row for row in created]
    if can_queue:
        notice = "任务已排入本机生成队列。"
    else:
        # 被挡住的任务不会自己醒过来，所以不说「验证后就会进入队列」；说清卡片的下一步，
        # 以及环境准备好之后由人在任务上重新生成。
        step = ((capability.get("setup") or {}).get("next_step") or {}).get("label")
        notice = "任务已保存，但没有排入生成队列：本机出图环境尚未准备好。" + (
            f"下一步：{step}（基础配置）。准备好后在这条任务上重新生成。" if step else ""
        )
    return {
        "items": created,
        "capability": capability,
        "notice": notice,
    }


def _task_result_version(db, version: LibraryVersion | None) -> dict[str, Any] | None:
    """The library version a task really produced, in the library's own terms.

    The task row only names the version; the bytes, status and media address
    belong to the version row.  Surfaces that show a finished task read that
    row through here, so a result card and the library page can never describe
    the same picture differently.
    """
    if version is None or version.status == "DELETED":
        return None
    asset = db.get(LibraryAsset, version.library_asset_id)
    provenance = version.provenance if isinstance(version.provenance, dict) else {}
    return {
        "id": version.id,
        "asset_id": version.library_asset_id,
        "asset_title": asset.title if asset is not None else None,
        "asset_category": asset.category if asset is not None else None,
        "ordinal": version.ordinal,
        "status": version.status,
        "kind": version.kind,
        "filename": version.filename,
        "content_type": version.content_type,
        "width": version.width,
        "height": version.height,
        "sha256": version.content_sha256,
        "is_mock": version.is_mock,
        "media_id": provenance.get("source_media_id"),
        "media_url": f"/api/v1/asset-center/versions/{version.id}/media",
    }


def _task_replay_request(db, payload: dict[str, Any], mode: str) -> dict[str, Any]:
    """The person's own inputs of an image task, shaped as the image-job request.

    "Generate it again" is a new request decided by the person, so it goes
    through the one request entry (``POST /asset-center/image-jobs``) under a
    fresh idempotency key rather than a second submit path.  A task row already
    holds what was asked for; this only reads it back.  What the server froze
    for the old task (compiled prompts, graph slots, style snapshots, the state
    version of the asset at that time) is deliberately not replayed: the entry
    freezes all of it again for the new request against the facts of now.
    """
    references = [
        {key: reference[key] for key in ("media_id", "version_id", "order", "role") if reference.get(key) is not None}
        for reference in (payload.get("references") or [])
        if isinstance(reference, dict)
    ]
    character_sheet = bool(payload.get("character_sheet"))
    request: dict[str, Any] = {
        "title": str(payload.get("title") or ""),
        "mode": mode,
        # ``prompt`` may be the compiled prompt (trigger words, project facts);
        # the person's own words are ``user_prompt`` wherever both exist.
        "prompt": "" if character_sheet else str(
            payload["user_prompt"] if "user_prompt" in payload else payload.get("prompt") or ""
        ),
        "category": str(payload.get("category") or "other"),
        "references": references,
        "mask_media_id": (payload.get("mask") or {}).get("media_id"),
        "output": {
            "width": int((payload.get("output") or {}).get("width") or 1024),
            "height": int((payload.get("output") or {}).get("height") or 1024),
        },
        "candidate_count": 1,
        "transparent": bool(payload.get("transparent")),
        "validation_only": bool(payload.get("validation_only")),
        "character_sheet": character_sheet,
        "character_sheet_mode": bool(payload.get("character_sheet_mode")),
        "scene_sheet_mode": bool(payload.get("scene_sheet_mode")),
        "image_engine": payload.get("image_engine", ENGINE_QWEN_2_1),
        "engine_params": dict(payload.get("engine_params") or {}),
    }
    for key in ("project_id", "character_sheet_note", "style_preset"):
        if payload.get(key):
            request[key] = payload[key]
    if payload.get("style_loras"):
        request["style_loras"] = [
            {field: item.get(field) for field in ("lora_id", "sha256", "strength_model")}
            for item in payload["style_loras"] if isinstance(item, dict)
        ]
    if payload.get("requirement_context"):
        request["requirement_context"] = dict(payload["requirement_context"])
    if payload.get("target_asset_id"):
        request["target_asset_id"] = payload["target_asset_id"]
        request["parent_version_id"] = payload.get("parent_version_id")
        target = db.get(LibraryAsset, payload["target_asset_id"])
        if target is not None:
            request["expected_asset_state_version"] = target.state_version
    return request


def task_data(db, row: LibraryRenderTask):
    attempts = db.scalars(
        select(LibraryTaskAttempt).where(LibraryTaskAttempt.task_id == row.id).order_by(LibraryTaskAttempt.attempt_no)
    ).all()
    payload = row.payload or {}
    character_sheet_data = None
    if payload.get("i2i_operation") == CHARACTER_SHEET_OPERATION:
        outputs_map: dict[str, Any] = {}
        raw_outputs = payload.get("character_sheet_outputs") or {}
        for role_key in ("composite_sheet", "closeup_front", "closeup_3_4", "fullbody_triview"):
            entry = raw_outputs.get(role_key)
            if isinstance(entry, dict) and entry.get("version_id"):
                ver = db.get(LibraryVersion, entry["version_id"])
                if ver is not None and ver.status != "DELETED":
                    outputs_map[role_key] = {
                        "version_id": ver.id,
                        "asset_id": ver.library_asset_id,
                        "ordinal": ver.ordinal,
                        "status": ver.status,
                        "width": ver.width,
                        "height": ver.height,
                        "sha256": ver.content_sha256,
                        "media_url": f"/api/v1/asset-center/versions/{ver.id}/media",
                    }
        character_sheet_data = {
            "enabled": True,
            "layout_version": payload.get("character_sheet_layout_version") or CHARACTER_SHEET_LAYOUT_VERSION,
            "note": payload.get("character_sheet_note") or "",
            "progress": payload.get("character_sheet_progress")
            or {
                "current_step": None,
                "current_step_label": None,
                "completed_steps": [],
                "total_steps": len(STEP_SPECS),
            },
            "outputs": outputs_map,
        }
    result_version = (
        db.get(LibraryVersion, row.result_version_id) if row.result_version_id else None
    )
    result_version_public = _task_result_version(db, result_version)
    elapsed_seconds: int | None = None
    if result_version is not None:
        prov = result_version.provenance if isinstance(result_version.provenance, dict) else {}
        raw_ev = prov.get("elapsed_seconds")
        if isinstance(raw_ev, int | float):
            elapsed_seconds = max(0, round(float(raw_ev)))
    terminal_statuses = {
        "CANDIDATE_READY",
        "SUCCEEDED",
        "FAILED",
        "QC_FAILED",
        "UNKNOWN",
        "RECONCILE_REQUIRED",
    }
    if elapsed_seconds is None and row.status in terminal_statuses:
        start_ts = row.submit_intent_at or row.created_at
        if start_ts is not None and row.updated_at is not None:
            elapsed_seconds = max(0, round((row.updated_at - start_ts).total_seconds()))
    return {
        "id": row.id,
        "kind": row.kind,
        "mode": row.mode,
        "status": row.status,
        "state_version": row.state_version,
        "error_code": row.error_code,
        "external_outcome": row.external_outcome,
        "external_prompt_id": row.external_prompt_id,
        "result_version_id": row.result_version_id,
        "elapsed_seconds": elapsed_seconds,
        **({"result_version": result_version_public} if result_version_public is not None else {}),
        **({"request": _task_replay_request(db, payload, row.mode)} if row.kind == "image" else {}),
        "capability": payload.get("capability"),
        "candidate_index": payload.get("candidate_index"),
        **({"image_engine": payload.get("image_engine", ENGINE_QWEN_2_1),
            "engine_params": payload.get("engine_params", {}),
            "image_engine_progress": payload.get("image_engine_progress"),
            "sheet_progress": payload.get("character_sheet_progress") or payload.get("scene_sheet_progress"),
            } if payload.get("image_engine") == ENGINE_MOSS_KREA2 else {}),
        **({"style_preset": payload.get("style_preset"), "style_loras": payload["style_loras"]}
           if payload.get("style_loras") else {}),
        **({"character_sheet": character_sheet_data} if character_sheet_data is not None else {}),
        "can_new_attempt": bool(
            row.kind == "image"
            and row.status == "FAILED"
            and row.external_outcome == "NOT_SENT"
            and row.submit_intent_at is None
            and row.external_prompt_id is None
        ),
        "attempts": [
            {
                "id": attempt.id,
                "attempt_no": attempt.attempt_no,
                "status": attempt.status,
                "external_prompt_id": attempt.external_prompt_id,
                "external_outcome": attempt.external_outcome,
                "error_code": attempt.error_code,
                "output_sha256": attempt.output_sha256,
                **({"stage": attempt.payload["stage"]} if (attempt.payload or {}).get("stage") else {}),
            }
            for attempt in attempts
        ],
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("/asset-center/image-jobs")
def list_library_image_tasks(
    db: DBSession, limit: int = Query(4, ge=1, le=20), offset: int = Query(0, ge=0),
):
    db.execute(text("BEGIN"))
    visible = (
        LibraryRenderTask.kind == "image",
        func.coalesce(LibraryRenderTask.payload["hidden_in_workshop"].as_boolean(), False).is_not(True),
    )
    total = db.scalar(select(func.count()).select_from(LibraryRenderTask).where(*visible)) or 0
    rows = db.scalars(
        select(LibraryRenderTask).where(*visible)
        .order_by(LibraryRenderTask.created_at.desc(), LibraryRenderTask.id.desc())
        .offset(offset).limit(limit)
    ).all()
    return {"items": [task_data(db, row) for row in rows], "total": total,
            "limit": limit, "offset": offset, "has_more": offset + len(rows) < total}


def _ensure_candidate_deletable(db, task: LibraryRenderTask) -> tuple[list[LibraryVersion], set[str]]:
    if task.status in _ACTIVE_OR_UNCERTAIN_IMAGE_TASKS:
        raise HTTPException(409, {
            "code": "LIBRARY_TASK_ACTIVE_OR_UNKNOWN", "message": "任务仍在执行或等待核对，暂不能删除候选图。",
        })
    sheet_outputs = (task.payload or {}).get("character_sheet_outputs") or {}
    output_ids = {task.result_version_id} - {None}
    output_ids.update(
        entry["version_id"] for entry in sheet_outputs.values()
        if isinstance(entry, dict) and entry.get("version_id")
    )
    versions = db.scalars(select(LibraryVersion).where(or_(
        LibraryVersion.id.in_(output_ids),
        LibraryVersion.provenance["task_id"].as_string() == task.id,
    ))).all()
    ids = [version.id for version in versions]
    if not ids:
        raise HTTPException(404, {"code": "LIBRARY_CANDIDATE_NOT_FOUND", "message": "此任务没有候选图片。"})
    blockers = (
        (select(LibraryAsset.id).where(LibraryAsset.current_version_id.in_(ids)),
         "LIBRARY_CANDIDATE_CURRENT", "当前采用的版本不能删除。"),
        (select(LibraryProjectLink.id).where(LibraryProjectLink.library_version_id.in_(ids)),
         "LIBRARY_CANDIDATE_ASSIGNED", "已分配给作品的版本不能删除。"),
        (select(LibrarySourceReference.id).where(LibrarySourceReference.source_version_id.in_(ids)),
         "LIBRARY_CANDIDATE_REFERENCED", "其他素材版本正在引用这张图，不能删除。"),
        (select(LibraryVersion.id).where(LibraryVersion.parent_version_id.in_(ids)),
         "LIBRARY_CANDIDATE_HAS_CHILDREN", "这张图已有派生版本，不能删除。"),
    )
    if any(version.status == "PROMOTED" for version in versions):
        raise HTTPException(409, {"code": "LIBRARY_CANDIDATE_PROMOTED", "message": "已正式入库的版本不能删除。"})
    payload = task.payload or {}
    if payload.get("requesting_line") == WORKFLOW_MANUAL4 and payload.get("requesting_project_id"):
        raise HTTPException(409, {
            "code": "LIBRARY_CANDIDATE_ASSIGNED", "message": "此候选图已交给四阶项目，不能从图片工坊删除。",
        })
    for query, code, message in blockers:
        if db.scalar(query.limit(1)) is not None:
            raise HTTPException(409, {"code": code, "message": message})
    media_ids = {(version.provenance or {}).get("source_media_id") for version in versions} - {None}
    version_ids = set(ids)
    for payload in db.scalars(select(LibraryRenderTask.payload).where(
        LibraryRenderTask.id != task.id, LibraryRenderTask.status.in_(_ACTIVE_OR_UNCERTAIN_IMAGE_TASKS),
    )):
        for reference in (*(payload.get("references") or []), payload.get("mask") or {}):
            if isinstance(reference, dict):
                media_ids.discard(reference.get("media_id"))
                if reference.get("version_id") in version_ids:
                    raise HTTPException(409, {
                        "code": "LIBRARY_CANDIDATE_REFERENCED", "message": "在途任务正在引用这张图，暂不能删除。",
                    })
    return versions, media_ids


def _retire_generated_candidate_media(db, media_ids: set[str]) -> set[str]:
    """Generated source media can also be the input to another render or version."""
    paths = set()
    for media in db.scalars(select(LibraryMedia).where(
        LibraryMedia.id.in_(media_ids), LibraryMedia.purpose == "generated",
        LibraryMedia.created_by == "shine-worker",
    )):
        used = (
            select(LibraryVersion.id).where(
                LibraryVersion.status != "DELETED",
                LibraryVersion.provenance["source_media_id"].as_string() == media.id,
            ),
            select(LibrarySourceReference.id).where(LibrarySourceReference.media_id == media.id),
            select(LibraryVoiceProfile.id).where(LibraryVoiceProfile.conditioning_media_id == media.id),
        )
        if not any(db.scalar(query.limit(1)) for query in used):
            paths.add(media.storage_path)
            db.delete(media)
    return paths


@router.delete("/asset-center/image-jobs/{task_id}/candidate")
def delete_library_image_candidate(task_id: str, actor: Operator, settings: SettingsDep, db: DBSession):
    from shine.media.output_layout import _referenced_paths, ensure_storage_writable

    db.execute(text("BEGIN IMMEDIATE"))
    ensure_storage_writable(db)
    task = db.get(LibraryRenderTask, task_id)
    if task is None or task.kind != "image":
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "图片任务不存在。"})
    if (task.payload or {}).get("hidden_in_workshop"):
        return {"id": task_id, "deleted": True}
    versions, media_ids = _ensure_candidate_deletable(db, task)
    paths = {version.storage_path for version in versions}
    for version in versions:
        version.status = "DELETED"
    db.flush()
    paths.update(_retire_generated_candidate_media(db, media_ids))
    for asset_id in {version.library_asset_id for version in versions}:
        if db.scalar(select(LibraryVersion.id).where(
            LibraryVersion.library_asset_id == asset_id, LibraryVersion.status != "DELETED",
        ).limit(1)) is None:
            asset = db.get(LibraryAsset, asset_id)
            asset.status = "ARCHIVED"
            asset.state_version += 1
    task.payload = {**(task.payload or {}), "hidden_in_workshop": True, "candidate_deleted_at": utcnow().isoformat()}
    task.state_version += 1
    add_audit(db, actor, "LIBRARY_CANDIDATE_DELETED", "library_render_task", task_id,
              {"version_ids": sorted(version.id for version in versions)})
    root = _asset_root(db, settings)
    db.commit()

    db.execute(text("BEGIN IMMEDIATE"))
    try:
        live = _referenced_paths(db)
        for key in paths - live:
            try:
                path = safe_asset_path(root, key)
                if path.is_file():
                    path.unlink()
            except (HTTPException, OSError):
                log.warning("Candidate file cleanup failed for task %s", task_id, exc_info=True)
    finally:
        db.rollback()
    return {"id": task_id, "deleted": True}


@router.get("/asset-center/image-jobs/{task_id}")
@router.get("/asset-center/voice-jobs/{task_id}")
def get_library_task(task_id: str, db: DBSession):
    row = db.get(LibraryRenderTask, task_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "任务不存在"})
    return task_data(db, row)


@router.post("/asset-center/image-jobs/{task_id}/cancel")
@router.post("/asset-center/voice-jobs/{task_id}/cancel")
def cancel_library_task(task_id: str, db: DBSession):
    row = db.get(LibraryRenderTask, task_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "任务不存在"})
    if row.status in {"SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN", "RECONCILE_REQUIRED"}:
        raise HTTPException(409, {"code": "LIBRARY_TASK_TERMINAL", "message": "任务已结束或需要对账"})
    if row.submit_intent_at is not None or row.external_prompt_id is not None or row.external_outcome != "NOT_SENT":
        raise HTTPException(
            409,
            {
                "code": "LIBRARY_TASK_ALREADY_SUBMITTED",
                "message": "任务已经进入显卡提交阶段，不能安全中断；可继续核对结果",
            },
        )
    if row.status == "RUNNING":
        row.cancel_requested = True
        row.state_version += 1
        row.status = "CANCELLED"
    else:
        row.status = "CANCELLED"
        row.state_version += 1
    add_audit(
        db,
        "local-user",
        "LIBRARY_TASK_CANCEL_REQUESTED",
        "library_render_task",
        row.id,
        {"status": row.status, "external_call": False},
    )
    db.commit()
    return task_data(db, row)


@router.post("/asset-center/image-jobs/{task_id}/reconcile")
def reconcile_library_image_task(
    task_id: str, body: ReconcileRequest, request: Request, settings: SettingsDep, db: DBSession
):
    row = db.get(LibraryRenderTask, task_id)
    if row is None or row.kind != "image":
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "图片任务不存在"})
    if row.status not in {"UNKNOWN", "RECONCILE_REQUIRED"}:
        if row.status != "RECONCILING":
            raise HTTPException(409, {"code": "LIBRARY_TASK_NOT_UNKNOWN", "message": "当前任务不需要对账"})
    if not row.external_prompt_id:
        return {
            **task_data(db, row),
            "reconciliation": "NO_EXTERNAL_PROMPT_ID",
            "next_action": "保留记录，检查本机 ComfyUI 队列后由操作人决定是否创建新任务。",
        }
    config = image_runtime.load_config(settings)
    if not config.base_url:
        raise HTTPException(409, {"code": "IMAGE_RUNTIME_NOT_BOUND", "message": "本机图片服务尚未绑定"})
    from shine.comfy.client import ComfyUIClient

    client = ComfyUIClient(config.base_url, max_retries=0)
    try:
        history = client.history(row.external_prompt_id).get(row.external_prompt_id)
    except Exception as exc:  # noqa: BLE001 - read-only reconciliation only
        raise HTTPException(503, {"code": "RECONCILIATION_READ_FAILED", "message": "暂时无法读取本机任务记录"}) from exc
    if not history:
        return {
            **task_data(db, row),
            "reconciliation": "PROMPT_NOT_FOUND",
            "next_action": "不会自动重提；请检查 ComfyUI 历史记录。",
        }
    prompt_id = row.external_prompt_id
    db.rollback()
    try:
        from shine.asset_center.execution import reconcile_completed_history

        result = reconcile_completed_history(
            request.app.state.session_factory,
            settings,
            task_id,
            prompt_id,
            history,
            client,
            body.evidence,
        )
    except RuntimeError as exc:
        code = str(exc)
        if code == "LIBRARY_RECONCILIATION_RACE":
            raise HTTPException(409, {"code": code, "message": "另一项对账正在处理，请刷新任务状态"}) from exc
        raise HTTPException(
            503, {"code": code, "message": "无法安全收获此结果，请保留任务并检查本机 ComfyUI 记录"}
        ) from exc
    except Exception as exc:  # noqa: BLE001 - a failed read/adoption never starts a new render
        raise HTTPException(
            503, {"code": "RECONCILIATION_ADOPTION_FAILED", "message": "无法安全收获此结果，请稍后检查任务"}
        ) from exc
    refreshed = db.get(LibraryRenderTask, task_id)
    return {**task_data(db, refreshed), **result, "next_action": "候选已保留在素材库中，请完成技术检查和人工审核。"}


@router.post("/asset-center/image-jobs/{task_id}/new-attempt", status_code=202)
def new_image_attempt(task_id: str, body: NewImageAttempt, settings: SettingsDep, db: DBSession):
    previous = db.get(LibraryRenderTask, task_id)
    if previous is None or previous.kind != "image":
        raise HTTPException(404, {"code": "LIBRARY_TASK_NOT_FOUND", "message": "图片任务不存在"})
    if not body.confirmed:
        raise HTTPException(
            409, {"code": "NEW_ATTEMPT_CONFIRMATION_REQUIRED", "message": "请明确确认创建新的物理执行任务"}
        )
    if (
        previous.status != "FAILED"
        or previous.external_outcome != "NOT_SENT"
        or previous.submit_intent_at is not None
        or previous.external_prompt_id is not None
    ):
        raise HTTPException(
            409,
            {
                "code": "NEW_ATTEMPT_NOT_SAFE",
                "message": "只有已确认未提交到 ComfyUI 的失败任务才能复制；UNKNOWN 结果必须先对账。",
            },
        )
    prior_payload = dict(previous.payload or {})
    if prior_payload.get("requirement_context"):
        raise HTTPException(
            409,
            {
                "code": "MATERIAL_REQUIREMENT_REQUEUE_REQUIRES_REFRESH",
                "message": "请回到当前项目素材需求并刷新后重新提交。",
            },
        )
    new_key = body.idempotency_key
    ref_rows = [
        {key: value for key, value in row.items() if key in {"media_id", "version_id", "order", "role"}}
        for row in (prior_payload.get("references") or [])
    ]
    request = ImageJobRequest(
        idempotency_key=new_key,
        title=str(prior_payload.get("title") or ""),
        mode=previous.mode,
        prompt=str(prior_payload.get("user_prompt") or prior_payload.get("prompt") or ""),
        references=ref_rows,
        mask_media_id=(prior_payload.get("mask") or {}).get("media_id"),
        output=prior_payload.get("output") or {"width": 1024, "height": 1024},
        seed=prior_payload.get("seed"),
        candidate_count=1,
        category=str(prior_payload.get("category") or "other"),
        transparent=bool(prior_payload.get("transparent")),
        target_asset_id=prior_payload.get("target_asset_id"),
        parent_version_id=prior_payload.get("parent_version_id"),
        expected_asset_state_version=prior_payload.get("expected_asset_state_version"),
        validation_only=bool(prior_payload.get("validation_only")),
        character_sheet=bool(prior_payload.get("character_sheet")),
        character_sheet_note=str(prior_payload.get("character_sheet_note") or ""),
        project_id=prior_payload.get("project_id"),
        image_engine=prior_payload.get("image_engine", ENGINE_QWEN_2_1),
        engine_params=prior_payload.get("engine_params") or {},
        character_sheet_mode=bool(prior_payload.get("image_engine") == ENGINE_MOSS_KREA2
                                  and prior_payload.get("character_sheet_mode")),
        scene_sheet_mode=bool(prior_payload.get("image_engine") == ENGINE_MOSS_KREA2
                              and prior_payload.get("scene_sheet_mode")),
    )
    result = _queue_image_jobs(request, settings, db, prior_payload=prior_payload)
    created = result["items"][0]
    add_audit(
        db,
        "local-user",
        "LIBRARY_IMAGE_NEW_ATTEMPT_CREATED",
        "library_render_task",
        created["id"],
        {"previous_task_id": previous.id, "idempotency_key": new_key, "confirmed": True},
    )
    db.commit()
    return {**task_data(db, db.get(LibraryRenderTask, created["id"])), "notice": result["notice"]}


@router.post("/asset-center/assignments", status_code=201)
def assign_library_version(body: Assignment, actor: Operator, settings: SettingsDep, db: DBSession):
    _require_director7_project_if_present(db, body.project_id)
    version = db.get(LibraryVersion, body.library_version_id)
    if version is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    if body.requirement_context:
        from shine.comfyops.models import PLAN_PURPOSE_ASSET_PREPARATION, AssetRequirement, PreProductionPlan
        from shine.comfyops.preproduction import current_material_plan

        project_id = body.requirement_context.get("project_id")
        requirement_id = body.requirement_context.get("requirement_id")
        expected_hash = body.requirement_context.get("requirement_hash")
        requirement = db.get(AssetRequirement, requirement_id) if requirement_id else None
        plan = db.get(PreProductionPlan, requirement.plan_id) if requirement else None
        active_plan = current_material_plan(db, body.project_id)
        item = (requirement.payload or {}) if requirement else {}
        if (
            requirement is None
            or requirement.project_id != body.project_id
            or project_id != body.project_id
            or requirement.sha256 != expected_hash
            or plan is None
            or plan.project_id != body.project_id
            or plan.purpose != PLAN_PURPOSE_ASSET_PREPARATION
            or active_plan is None
            or active_plan.id != plan.id
            or item.get("family") != body.role
            or item.get("entity_id") != (body.entity_id or "")
        ):
            raise HTTPException(
                409, {"code": "MATERIAL_REQUIREMENT_STALE", "message": "素材需求已经变化，请刷新后重新分配"}
            )
    elif body.role in {"character", "scene", "prop", "costume"} and body.entity_id:
        # Manual project assignments remain available outside a script demand;
        # the requirement path above is bound to the exact family and identity.
        pass
    link = service.assign_to_project(
        db,
        settings,
        project_id=body.project_id,
        version=version,
        role=body.role,
        entity_id=body.entity_id.strip() if body.entity_id else None,
        usage_scope=body.usage_scope,
        idempotency_key=body.idempotency_key,
        actor=actor,
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.scalar(
            select(LibraryProjectLink).where(
                LibraryProjectLink.project_id == body.project_id,
                LibraryProjectLink.library_version_id == body.library_version_id,
                LibraryProjectLink.role == body.role,
                LibraryProjectLink.entity_id.is_(None)
                if not body.entity_id
                else LibraryProjectLink.entity_id == body.entity_id.strip(),
                LibraryProjectLink.usage_scope == body.usage_scope,
            )
        )
        if existing:
            return {
                "id": existing.id,
                "project_id": existing.project_id,
                "library_asset_id": existing.library_asset_id,
                "library_version_id": existing.library_version_id,
                "project_asset_id": existing.project_asset_id,
                "project_voice_profile_id": existing.project_voice_profile_id,
                "role": existing.role,
                "entity_id": existing.entity_id,
                "usage_scope": existing.usage_scope,
                "rights_snapshot_hash": existing.rights_snapshot_hash,
            }
        raise HTTPException(
            409,
            {"code": "PROJECT_ASSET_ALREADY_REGISTERED", "message": "此项目已登记相同文件内容，请复用原项目素材身份"},
        ) from exc
    db.refresh(link)
    return {
        "id": link.id,
        "project_id": link.project_id,
        "library_asset_id": link.library_asset_id,
        "library_version_id": link.library_version_id,
        "project_asset_id": link.project_asset_id,
        "project_voice_profile_id": link.project_voice_profile_id,
        "role": link.role,
        "entity_id": link.entity_id,
        "usage_scope": link.usage_scope,
        "rights_snapshot_hash": link.rights_snapshot_hash,
    }


@router.get("/asset-center/assignments")
def list_assignments(db: DBSession, project_id: str | None = None, asset_id: str | None = None):
    _require_director7_project_if_present(db, project_id)
    stmt = select(LibraryProjectLink)
    if project_id:
        stmt = stmt.where(LibraryProjectLink.project_id == project_id)
    if asset_id:
        stmt = stmt.where(LibraryProjectLink.library_asset_id == asset_id)
    links = db.scalars(stmt.order_by(LibraryProjectLink.created_at.desc()).limit(500)).all()
    rows = []
    for link in links:
        project = db.get(Project, link.project_id)
        asset = db.get(LibraryAsset, link.library_asset_id)
        version = db.get(LibraryVersion, link.library_version_id)
        rows.append(
            {
                "id": link.id,
                "project_id": link.project_id,
                "project_title": project.title if project else "",
                "library_asset_id": link.library_asset_id,
                "title": asset.title if asset else "",
                "library_version_id": link.library_version_id,
                "version": version.ordinal if version else None,
                "content_sha256": version.content_sha256 if version else None,
                "project_asset_id": link.project_asset_id,
                "project_voice_profile_id": link.project_voice_profile_id,
                "role": link.role,
                "entity_id": link.entity_id,
                "usage_scope": link.usage_scope,
                "created_at": link.created_at,
            }
        )
    return {"items": rows}


@router.get("/projects/{project_id}/asset-center/search")
def search_library_for_project(
    project_id: str, db: DBSession, q: str = Query(default="", max_length=200),
    category: str | None = None, scope: str = Query(default="project", max_length=16),
):
    """Search the library from inside one project's material step.

    The default scope is this project. The library is shared on purpose - a good
    plate or a coat can serve several productions - but a person preparing
    materials for one film must not be shown another film's generated stills as
    if they were candidates for this one. Anything this project never linked is
    excluded unless the caller explicitly asks for the whole library.
    """
    if db.get(Project, project_id) is None:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND", "message": "找不到所选影视项目"})
    project_versions: set[str] = set()
    if scope != "library":
        project_versions = {
            version_id
            for version_id in db.scalars(
                select(LibraryProjectLink.library_version_id).where(
                    LibraryProjectLink.project_id == project_id,
                    LibraryProjectLink.library_version_id.is_not(None),
                )
            )
            if version_id
        }
        if not project_versions:
            return {"items": [], "scope": "project",
                    "note": "这个项目还没有用过素材库里的版本；如需跨项目挑选，请显式选择搜索全部素材库。"}
    stmt = select(LibraryAsset).where(LibraryAsset.status == "ACTIVE")
    if category:
        stmt = stmt.where(LibraryAsset.category == category)
    rows = db.scalars(stmt.order_by(LibraryAsset.updated_at.desc(), LibraryAsset.id).execution_options(yield_per=100))
    term = q.casefold().strip()
    output = []
    for asset in rows:
        if not _matches_library_query(asset, term):
            continue
        version = db.get(LibraryVersion, asset.current_version_id) if asset.current_version_id else None
        if version is None or version.status != "PROMOTED" or version.is_mock:
            continue
        if project_versions and version.id not in project_versions:
            # Another production's still. It is not a candidate for this one.
            continue
        try:
            service.require_version_rights(db, version, project_id=project_id, usage_scope="local")
        except HTTPException:
            continue
        output.append({"asset": service.asset_data(db, asset), "version": service.version_data(db, version)})
        if len(output) == 200:
            break
    return {"items": output}


@router.post("/projects/{project_id}/assets/{asset_id}/save-to-library", status_code=201)
def save_project_asset_to_library(
    project_id: str,
    asset_id: str,
    body: SaveToLibrary,
    actor: Operator,
    settings: SettingsDep,
    db: DBSession,
):
    project = db.get(Project, project_id)
    asset = db.get(Asset, asset_id)
    if project is None or asset is None or asset.project_id != project_id:
        raise HTTPException(404, {"code": "PROJECT_ASSET_NOT_FOUND", "message": "项目素材不存在"})
    if not asset.approved or not asset.locked or (asset.provenance or {}).get("offline_only"):
        raise HTTPException(
            409, {"code": "PROJECT_ASSET_NOT_EXPORTABLE", "message": "只有已批准、锁定且非离线模拟的项目素材可以收藏"}
        )
    project_rights_id = (asset.provenance or {}).get("rights_id")
    project_rights = db.get(RightsRecord, project_rights_id) if project_rights_id else None
    if project_rights_id:
        require_project_rights(db, project_id, project_rights_id)
    source_rights = project_rights.payload if project_rights else {}
    path = safe_asset_path(_asset_root(db, settings), asset.storage_path)
    content = path.read_bytes() if path.is_file() else b""
    if not content or hashlib.sha256(content).hexdigest() != asset.sha256:
        raise HTTPException(409, {"code": "PROJECT_ASSET_HASH_CHANGED", "message": "项目素材文件校验失败"})
    from pathlib import Path

    from shine.media.artifacts import artifact_suffix
    from shine.media.output_layout import ensure_storage_writable, store_library_asset
    from shine.media.output_names import readable_base

    ensure_storage_writable(db)
    library_storage, _library_name = store_library_asset(
        db, settings, content, asset.sha256,
        kind=asset.kind,
        base=asset.entity_id or readable_base(asset.filename, body.category),
        extension=Path(asset.filename).suffix or artifact_suffix(asset.content_type),
    )
    global_rights = LibraryRights(
        source_type="project_asset",
        license_kind=str(source_rights.get("license_kind") or source_rights.get("license_id", "UNSPECIFIED")),
        scope="asset",
        statement=f"从作品 {project.title} 收藏。",
        subject=str(source_rights.get("subject", "")),
        allowed_project_ids=[project_id],
        permitted_uses=["research"],
        commercial_allowed=False,
        status="APPROVED",
        recorded_actor=actor,
        approved_by=actor,
        expires_at=service.parse_expiry(source_rights.get("expires_at")),
    )
    db.add(global_rights)
    db.flush()
    global_media = LibraryMedia(
        kind=asset.kind,
        purpose="source",
        filename=asset.filename,
        content_type=asset.content_type,
        sha256=asset.sha256,
        storage_path=library_storage,
        byte_size=asset.byte_size,
        width=asset.width,
        height=asset.height,
        duration_s=asset.duration_s,
        rights_id=global_rights.id,
        created_by=actor,
    )
    db.add(global_media)
    db.flush()
    library_asset = LibraryAsset(
        title=body.title.strip(), kind=asset.kind, category=body.category, tags=body.tags, created_by=actor
    )
    db.add(library_asset)
    db.flush()
    version = service.create_version_from_media(
        db,
        settings,
        asset=library_asset,
        media=global_media,
        actor=actor,
        source_mode="PROJECT_ASSET",
        provenance={
            "source_project_id": project.id,
            "source_project_asset_id": asset.id,
            "source_rights_id": project_rights_id,
        },
    )
    version.status = "READY_FOR_REVIEW"
    version.qc = {
        "technical": "pass",
        "decode": {"status": "pass"},
        "semantic": "PENDING_HUMAN_REVIEW",
        "source_locked_project_asset": asset.id,
    }
    add_audit(
        db,
        actor,
        "PROJECT_ASSET_SAVED_TO_LIBRARY",
        "library_version",
        version.id,
        {"project_asset_id": asset.id, "sha256": asset.sha256, "cross_project_scope": "NOT_GRANTED"},
        project_id=project.id,
    )
    db.commit()
    return service.asset_data(db, library_asset, include_versions=True)


@router.post("/asset-center/voice-jobs", status_code=202)
def create_voice_job(body: VoiceJobRequest, settings: SettingsDep, db: DBSession):
    payload = body.model_dump(mode="json")
    if body.mode == "DESIGN" and (not body.description.strip() or not body.text.strip()):
        raise HTTPException(422, {"code": "VOICE_DESIGN_INPUT_REQUIRED", "message": "音色设计需要声音描述和试听文本"})
    if body.mode == "TTS" and not body.text.strip():
        raise HTTPException(422, {"code": "VOICE_DIALOGUE_TEXT_REQUIRED", "message": "普通话对白不能为空"})
    if body.mode == "AUTHORIZED_CLONE":
        media = db.get(LibraryMedia, body.reference_media_id) if body.reference_media_id else None
        rights = db.get(LibraryRights, media.rights_id) if media else None
        if (
            media is None
            or media.kind != "audio"
            or media.purpose != "voice_sample"
            or media.content_type != "audio/wav"
            or rights is None
            or rights.scope != "voice_clone"
        ):
            raise HTTPException(
                409, {"code": "VOICE_SAMPLE_REQUIRED", "message": "声音克隆需要导入一段 WAV 录音作为声音样本"}
            )
        if body.rights_id and body.rights_id != rights.id:
            raise HTTPException(409, {"code": "VOICE_CONSENT_SOURCE_MISMATCH", "message": "授权记录与来源录音不匹配"})
        if not body.reference_text.strip():
            raise HTTPException(
                422, {"code": "VOICE_REFERENCE_TRANSCRIPT_REQUIRED", "message": "授权克隆需要填写录音中的实际对白"}
            )
        service.require_rights(rights, usage_scope="local")
        payload["rights_id"] = rights.id
        payload["reference_media_sha256"] = media.sha256
        payload["rights_snapshot"] = service.rights_snapshot(rights)
    elif body.mode == "TTS":
        profile = db.get(LibraryVoiceProfile, body.voice_profile_id) if body.voice_profile_id else None
        if profile is None or profile.status != "FROZEN":
            raise HTTPException(409, {"code": "VOICE_PROFILE_NOT_FROZEN", "message": "对白生成需要已试听冻结的音色"})
        voice_version = db.get(LibraryVersion, profile.version_id)
        if voice_version is None:
            raise HTTPException(409, {"code": "VOICE_PROFILE_VERSION_MISSING", "message": "冻结音色缺少对应版本"})
        service.require_version_rights(db, voice_version, usage_scope="local")
        service.require_rights(db.get(LibraryRights, profile.rights_id), usage_scope="local")
        payload["voice_hash"] = profile.voice_hash
        payload["rights_snapshot"] = service.rights_snapshot(db.get(LibraryRights, profile.rights_id))
        payload["voice_version_id"] = profile.version_id
    from shine.asset_center.voice_execution import can_queue_voice

    can_queue = can_queue_voice(db, settings, body.mode)
    capability = {
        "state": "PENDING_LOCAL_VALIDATION",
        "can_generate": False,
        "can_queue": can_queue,
        "reason": "任务仅在已配置的本机声音 Provider 中排队；推理结果仍需真人试听和人工审核。",
    }
    request_hash = service.canonical_hash(payload)
    key = body.idempotency_key + ":1"
    prior = db.scalar(select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == key))
    if prior:
        if prior.request_hash != request_hash:
            raise HTTPException(409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "此声音任务编号已用于不同参数"})
        return {
            "item": task_data(db, prior),
            "capability": capability,
            "notice": "已恢复此前保存的同一声音任务，没有重复创建。",
        }
    payload["capability"] = capability
    row = LibraryRenderTask(
        id=new_id(),
        idempotency_key=key,
        request_hash=request_hash,
        kind="voice",
        mode=body.mode,
        payload=payload,
        status="QUEUED" if can_queue else "BLOCKED_CAPABILITY",
        external_outcome="NOT_SENT",
    )
    db.add(row)
    add_audit(
        db,
        "local-user",
        "LIBRARY_VOICE_JOB_REQUESTED",
        "library_render_task",
        row.id,
        {"mode": row.mode, "status": row.status, "is_mock": False, "can_queue": can_queue},
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        prior = db.scalar(select(LibraryRenderTask).where(LibraryRenderTask.idempotency_key == key))
        if prior is None:
            raise HTTPException(
                409, {"code": "VOICE_TASK_PERSISTENCE_CONFLICT", "message": "声音任务未能安全保存，请刷新后重试"}
            ) from exc
        if prior.request_hash != request_hash:
            raise HTTPException(
                409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "此声音任务编号已用于不同参数"}
            ) from exc
        return {"item": task_data(db, prior), "capability": capability}
    return {
        "item": task_data(db, row),
        "capability": capability,
        "notice": "声音任务已保存；如果本机 Provider 尚未配置，任务会安全停留在待验证状态。",
    }


@router.post("/asset-center/voice-profiles/{profile_id}/grant")
def grant_voice_freeze(profile_id: str, actor: Operator, db: DBSession):
    profile = db.get(LibraryVoiceProfile, profile_id)
    if profile is None:
        raise HTTPException(404, {"code": "LIBRARY_VOICE_NOT_FOUND", "message": "全局音色不存在"})
    version = db.get(LibraryVersion, profile.version_id)
    if version is None or version.status != "PROMOTED" or version.is_mock:
        raise HTTPException(409, {"code": "VOICE_VERSION_NOT_REVIEWABLE", "message": "请先完成真实音频审核和晋升"})
    service.require_version_rights(db, version, usage_scope="local")
    service.require_rights(db.get(LibraryRights, profile.rights_id), usage_scope="local")
    return service.issue_grant(db, actor, "library_voice_freeze", version)


@router.post("/asset-center/voice-profiles/{profile_id}/freeze")
def freeze_library_voice(profile_id: str, body: VoiceFreeze, actor: Operator, db: DBSession):
    profile = db.get(LibraryVoiceProfile, profile_id)
    if profile is None:
        raise HTTPException(404, {"code": "LIBRARY_VOICE_NOT_FOUND", "message": "全局音色不存在"})
    if not body.listened:
        raise HTTPException(409, {"code": "VOICE_LISTENING_CONFIRMATION_REQUIRED", "message": "请先实际试听候选音频"})
    version = db.get(LibraryVersion, profile.version_id)
    if version is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "音色版本不存在"})
    service.consume_grant(db, actor, "library_voice_freeze", version, body.grant_id, body.snapshot)
    service.require_version_rights(db, version, usage_scope="local")
    service.require_rights(db.get(LibraryRights, profile.rights_id), usage_scope="local")
    if version.status != "PROMOTED" or version.is_mock:
        raise HTTPException(409, {"code": "VOICE_VERSION_NOT_REVIEWABLE", "message": "模拟或未晋升音频不能冻结"})
    profile.status = "FROZEN"
    profile.frozen_by = actor
    profile.frozen_at = utcnow()
    add_audit(
        db,
        actor,
        "LIBRARY_VOICE_FROZEN",
        "library_voice_profile",
        profile.id,
        {"version_id": version.id, "voice_hash": profile.voice_hash, "listened": True, "evidence": body.evidence},
    )
    db.commit()
    return {
        "id": profile.id,
        "status": profile.status,
        "voice_hash": profile.voice_hash,
        "frozen_by": profile.frozen_by,
        "frozen_at": profile.frozen_at,
    }


@router.get("/asset-center/voice-profiles")
def list_library_voices(db: DBSession):
    rows = db.scalars(select(LibraryVoiceProfile).order_by(LibraryVoiceProfile.created_at.desc()).limit(200)).all()
    result = []
    for row in rows:
        asset = db.get(LibraryAsset, row.library_asset_id)
        version = db.get(LibraryVersion, row.version_id)
        result.append(
            {
                "id": row.id,
                "title": asset.title if asset else "",
                "version_id": row.version_id,
                "voice_hash": row.voice_hash,
                "source": row.source,
                "status": row.status,
                "rights": service.rights_snapshot(db.get(LibraryRights, row.rights_id)),
                "media_url": f"/api/v1/asset-center/versions/{version.id}/media" if version else None,
                "created_at": row.created_at,
            }
        )
    return {"items": result}


@router.get("/asset-center/local-validation-plan")
def local_validation_plan():
    return {
        "workflow": {
            "repository": QWEN_EDIT_REPOSITORY,
            "path": QWEN_EDIT_PATH,
            "commit": QWEN_EDIT_COMMIT,
            "sha256": QWEN_EDIT_TEMPLATE_SHA256,
        },
        "model": {"repository": "Comfy-Org/Qwen-Image-2.1", "revision": "aacf31a6d48e707f352ecba714cee0680da3479b"},
        "image_slots": {"total": 10, "image_1": "edit_target", "image_2_to_10": "ordered_references"},
        "mask": {
            "status": "PENDING_LOCAL_VALIDATION",
            "current_workflow_has_mask_input": False,
            "transport": (
                "actual PNG bytes are appended as the final images.image_N annotation slot, "
                "then exact-pixel compositing is applied"
            ),
            "required_semantics": "white=edit,black=preserve",
            "must_match_source_pixels": True,
        },
        "output": {"node_id": "461", "format": "PNG", "must_check_hash_and_decode": True},
        "required_evidence": [
            "ComfyUI object_info",
            "model file hashes",
            "API graph hash",
            "prompt_id",
            "declared output node",
            "output SHA-256",
            "decoded dimensions",
            "alpha pixels",
            "mask dimensions and semantics",
            "GPU peak and release",
            "human review",
        ],
        "safety": "Do not run against a live H3 job or user's production library; use an isolated local test dataset.",
    }


# ---------------------------------------------------------------------------
# Assign -> adopt: the project master becomes a reference on exact shots
# ---------------------------------------------------------------------------


class AdoptionPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    library_version_id: str | None = None
    project_asset_id: str
    shot_ids: list[str] | None = Field(default=None, max_length=200)
    role: str | None = None
    entity_id: str | None = None
    allow_revise_frozen: bool = False


class AdoptionRequest(AdoptionPreviewRequest):
    expected_shot_revisions: dict[str, int] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=120)
    confirmed: bool = False


def _adoption_asset(db, body: AdoptionPreviewRequest):
    from shine.models import Asset

    asset = db.get(Asset, body.project_asset_id)
    if asset is None or asset.project_id != body.project_id:
        raise HTTPException(404, {"code": "PROJECT_ASSET_NOT_FOUND", "message": "项目素材不存在"})
    provenance = asset.provenance or {}
    if body.library_version_id is not None and provenance.get("library_version_id") != body.library_version_id:
        raise HTTPException(409, {
            "code": "LIBRARY_ASSIGNMENT_REQUIRED",
            "message": "先把全局版本分配到本项目，再采用到镜头",
            "library_version_id": body.library_version_id,
        })
    if body.role is not None and body.role != asset.role:
        raise HTTPException(409, {"code": "ASSET_ROLE_MISMATCH", "message": "素材用途与作品中的用途不一致"})
    if body.entity_id is not None and body.entity_id != asset.entity_id:
        raise HTTPException(409, {"code": "ASSET_ENTITY_MISMATCH", "message": "素材身份与作品中的身份不一致"})
    if not (asset.approved and asset.locked):
        raise HTTPException(409, {"code": "ASSET_NOT_MASTER", "message": "项目素材尚未确认并锁定"})
    return asset


def _confirmed_package_for_shot(db, project_id: str, shot_id: str) -> str | None:
    """The *current* confirmed package that still contains this shot.

    A confirmed package from an earlier revision is history, not a lock: once a
    newer package revision exists, the person has already started the path that
    replaces it.  Blocking on the oldest confirmed row forever made an explicit
    material replacement impossible to finish (J07).
    """
    from shine.director.models import DirectorPackageEpisode, DirectorPackageVersion

    latest = db.scalars(
        select(DirectorPackageVersion)
        .where(DirectorPackageVersion.project_id == project_id)
        .order_by(DirectorPackageVersion.revision.desc())
        .limit(1)
    ).first()
    if latest is None or latest.status != "CONFIRMED" or latest.stale:
        return None
    packages = [latest]
    for package in packages:
        episodes = db.scalars(
            select(DirectorPackageEpisode).where(DirectorPackageEpisode.package_id == package.id)
        ).all()
        if any(
            shot.get("shot_id") == shot_id
            for episode in episodes
            for shot in (episode.manifest or {}).get("shots", [])
        ):
            return package.id
    return None


def _adoption_plan(db, body: AdoptionPreviewRequest) -> tuple[Any, list[dict[str, Any]]]:
    from shine.models import Asset, Job, Shot
    from shine.schemas import ShotSpec
    from shine.services import UNKNOWN_SUBMISSION_CODES

    _require_director7_project_if_present(db, body.project_id)
    asset = _adoption_asset(db, body)
    from shine.comfyops.assets import rights_status

    # A revoked licence is a fact about the material, not about the shot:
    # the preview names it and the apply refuses it, so no revision is
    # written for an asset nobody may use any more.
    rights = rights_status(db, body.project_id, (asset.provenance or {}).get("rights_id"))
    shots = list(db.scalars(select(Shot).where(Shot.project_id == body.project_id)).all())
    if body.shot_ids is not None:
        by_id = {shot.id: shot for shot in shots}
        missing = [shot_id for shot_id in body.shot_ids if shot_id not in by_id]
        if missing:
            raise HTTPException(404, {"code": "SHOT_NOT_FOUND", "missing": missing})
        scoped = [by_id[shot_id] for shot_id in dict.fromkeys(body.shot_ids)]
    else:
        # No explicit list: the shots whose storyboard asks for this identity.
        wanted_entity = (asset.entity_id or "").strip()
        scoped = []
        for shot in shots:
            try:
                spec = ShotSpec.model_validate(shot.spec)
            except Exception:
                continue
            if asset.role == "character" and wanted_entity in spec.characters:
                scoped.append(shot)
            elif wanted_entity and any(
                (required := db.get(Asset, asset_id)) is not None
                and required.project_id == body.project_id
                and required.role == asset.role
                and required.entity_id == wanted_entity
                for asset_id in spec.required_asset_ids
            ):
                scoped.append(shot)
    use_as = "subject" if (body.role == "character" or asset.kind == "image" and asset.role == "character") else (
        {"image": "picture", "video": "video", "audio": "audio"}.get(asset.kind, "picture")
    )
    from shine.materialprep.service import _entity_matches

    target_entity = (body.entity_id or asset.entity_id or "").strip()
    entries = []
    for shot in scoped:
        already = [row for row in shot.bindings if row.asset_id == asset.id]
        package_id = _confirmed_package_for_shot(db, body.project_id, shot.id)
        in_flight = db.scalars(
            select(Job).where(
                Job.project_id == body.project_id,
                Job.shot_id == shot.id,
                Job.stale.is_(False),
                or_(
                    Job.status.in_(["PLANNED", "QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING"]),
                    and_(Job.status == "NEEDS_REVIEW", Job.failure_code.in_(sorted(UNKNOWN_SUBMISSION_CODES))),
                ),
            ).order_by(Job.created_at.desc())
        ).first()
        replaced_links = []
        for link in sorted(shot.bindings, key=lambda item: item.ordinal):
            if link.asset_id == asset.id or link.use_as != use_as:
                continue
            linked_asset = db.get(Asset, link.asset_id)
            if linked_asset is None:
                continue
            if asset.role == "scene":
                if linked_asset.role == "scene" and (
                    not target_entity or _entity_matches("scene", linked_asset.entity_id, target_entity)
                ):
                    replaced_links.append((link, linked_asset))
            elif linked_asset.role == asset.role and target_entity and (
                _entity_matches(asset.role, link.role, target_entity)
                or _entity_matches(asset.role, linked_asset.entity_id, target_entity)
            ):
                replaced_links.append((link, linked_asset))
        package_blocker = bool(package_id and not body.allow_revise_frozen)
        entries.append({
            "shot_id": shot.id,
            "shot_name": shot.name,
            "revision": shot.revision,
            "already_bound": bool(already),
            "current_binding_count": len(list(shot.bindings)),
            "use_as": already[0].use_as if already else use_as,
            "will_bump_revision": not already,
            "confirmed_package_id": package_id,
            "requires_shot_revision": bool(package_id and body.allow_revise_frozen and not already),
            "replaces_asset_id": replaced_links[0][1].id if replaced_links else None,
            "replaces_asset_filename": replaced_links[0][1].filename if replaced_links else None,
            "production_job_id": getattr(in_flight, "id", None),
            "production_status": getattr(in_flight, "status", None),
            "rights": {"approved": rights["approved"], "code": rights["code"],
                       "message": rights["message"]},
            "conflict": (
                "ASSET_RIGHTS_NOT_APPROVED" if not rights["approved"]
                else None if already
                else ("SHOT_PRODUCTION_IN_FLIGHT" if in_flight
                      else "SHOT_IN_CONFIRMED_PACKAGE" if package_blocker else None)
            ),
            "action": (
                "REPLACE_WITH_AUTHORIZED_VERSION" if not rights["approved"]
                else None if already
                else ("RECONCILE_OR_FINISH_CURRENT_TAKE" if in_flight
                      else "REGENERATE_PACKAGE_AFTER_ADOPTION" if package_blocker else None)
            ),
        })
    return asset, entries


@router.post("/asset-center/adoptions/preview")
def preview_adoption(body: AdoptionPreviewRequest, db: DBSession):
    """What adopting this version onto these shots would change, before consent.

    The preview names the exact shot revisions and the conflicts (an already
    confirmed package).  It never writes a binding.
    """
    asset, entries = _adoption_plan(db, body)
    return {
        "project_id": body.project_id,
        "project_asset_id": asset.id,
        "library_version_id": body.library_version_id,
        "asset_sha256": asset.sha256,
        "shot_count": len(entries),
        "shots": entries,
        "blocked": [row for row in entries if row["conflict"]],
    }


@router.post("/asset-center/adoptions", status_code=201)
def adopt_into_shots(body: AdoptionRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Apply the project master to exactly the shots the person agreed to.

    Each shot that really changes becomes a new shot revision; the previous
    take is invalidated, never overwritten.  A shot inside an already confirmed
    package is a named conflict: the person must re-freeze the package instead
    of silently producing a different film than the one confirmed.
    """
    from shine.models import AppSetting, Project, Shot
    from shine.schemas import ShotBindingInput, ShotSpec
    from shine.services import revise_shot_record

    _require_director7_project_if_present(db, body.project_id)
    project = db.get(Project, body.project_id)
    if project is None:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND"})

    if not body.confirmed:
        raise HTTPException(409, {"code": "ADOPTION_CONFIRMATION_REQUIRED",
                                  "message": "请先确认采用范围与镜头版本"})
    # The canonical request is part of the receipt: the same key with a
    # different payload is a named conflict, never a replay of the old answer
    # (J07's second counterexample).
    request_digest = hashlib.sha256(json.dumps({
        "project_id": body.project_id,
        "library_version_id": body.library_version_id,
        "project_asset_id": body.project_asset_id,
        "shot_ids": sorted(set(body.shot_ids)) if body.shot_ids is not None else None,
        "role": body.role,
        "entity_id": body.entity_id,
        "allow_revise_frozen": body.allow_revise_frozen,
        "expected_shot_revisions": {key: body.expected_shot_revisions[key]
                                    for key in sorted(body.expected_shot_revisions)},
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    # AppSetting.key is String(80); the digest keeps the receipt id bounded
    # while scoping the caller's key to this project.
    receipt_key = "asset-adoption:" + hashlib.sha256(
        f"{body.project_id}:{body.idempotency_key}".encode()
    ).hexdigest()
    previous = db.get(AppSetting, receipt_key)
    if previous is not None:
        if (previous.value or {}).get("request_digest") != request_digest:
            raise HTTPException(409, {
                "code": "ADOPTION_IDEMPOTENCY_CONFLICT",
                "message": "同一个请求编号被用于了不同的采用内容；请用新的编号重新确认",
                "adoption_id": receipt_key,
            })
        return {**previous.value, "replayed": True}
    asset, entries = _adoption_plan(db, body)
    blocked = [row for row in entries if row["conflict"]]
    if blocked:
        in_flight = [row for row in blocked if row["conflict"] == "SHOT_PRODUCTION_IN_FLIGHT"]
        raise HTTPException(409, {
            "code": "ADOPTION_BLOCKED",
            "message": (
                "这些镜头正在拍摄或结果未知：先按原尝试收束，再继续采用"
                if in_flight else
                "这些镜头属于当前已确认的导演包；先生成并确认新的导演包，不能静默替换已确认的内容"
            ),
            "blocked": blocked,
        })
    if not entries:
        raise HTTPException(422, {"code": "ADOPTION_SHOTS_REQUIRED", "message": "请选择需要采用素材的镜头"})
    path = safe_asset_path(_asset_root(db, settings), asset.storage_path)
    try:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise HTTPException(409, {"code": "PROJECT_ASSET_FILE_MISSING", "message": "项目素材文件不可读取"}) from exc
    if digest != asset.sha256:
        raise HTTPException(409, {"code": "PROJECT_ASSET_HASH_CHANGED", "message": "项目素材文件校验失败"})
    from shine.materialprep.service import _entity_matches
    from shine.models import Asset

    results = []
    target_entity = (body.entity_id or asset.entity_id or "").strip()
    link_role = None if asset.role == "scene" else (body.entity_id or asset.entity_id or asset.role)
    for entry in entries:
        shot = db.get(Shot, entry["shot_id"])
        expected = body.expected_shot_revisions.get(shot.id)
        if expected is None or expected != shot.revision:
            raise HTTPException(409, {
                "code": "SHOT_REVISION_CHANGED",
                "message": "镜头在你确认之后被修改过，请重新预览",
                "shot_id": shot.id,
                "expected": expected,
                "current": shot.revision,
            })
        existing_links = sorted(shot.bindings, key=lambda link: link.ordinal)
        if any(row.asset_id == asset.id for row in existing_links):
            results.append({"shot_id": shot.id, "status": "ALREADY_BOUND", "revision": shot.revision})
            continue
        kept: list[ShotBindingInput] = []
        replaced_ids: list[str] = []
        inserted = False
        for row in existing_links:
            is_same_slot = False
            if row.use_as == entry["use_as"]:
                old_asset = db.get(Asset, row.asset_id)
                if old_asset is not None:
                    if asset.role == "scene":
                        is_same_slot = old_asset.role == "scene" and (
                            not target_entity or _entity_matches("scene", old_asset.entity_id, target_entity)
                        )
                    elif old_asset.role == asset.role and target_entity:
                        is_same_slot = (
                            _entity_matches(asset.role, row.role, target_entity)
                            or _entity_matches(asset.role, old_asset.entity_id, target_entity)
                        )
            if is_same_slot:
                replaced_ids.append(row.asset_id)
                if not inserted:
                    kept.append(ShotBindingInput(
                        asset_id=asset.id,
                        use_as=entry["use_as"],
                        role=link_role,
                        ordinal=len(kept),
                    ))
                    inserted = True
                continue
            kept.append(ShotBindingInput(
                asset_id=row.asset_id, use_as=row.use_as, role=row.role,
                frame_role=row.frame_role, ordinal=len(kept),
            ))
        if not inserted:
            if len(kept) >= 12:
                raise HTTPException(409, {"code": "SHOT_REFERENCE_LIMIT", "shot_id": shot.id})
            kept.append(ShotBindingInput(
                asset_id=asset.id,
                use_as=entry["use_as"],
                role=link_role,
                ordinal=len(kept),
            ))
        spec = ShotSpec.model_validate(shot.spec)
        replaced_set = set(replaced_ids)
        next_required = list(dict.fromkeys([
            *[aid for aid in (spec.required_asset_ids or []) if aid not in replaced_set],
            *[item.asset_id for item in kept],
        ]))
        revise_shot_record(
            db, project, shot,
            spec=spec.model_copy(update={"required_asset_ids": next_required}),
            bindings=kept, actor=actor,
        )
        results.append({
            "shot_id": shot.id,
            "status": "ADOPTED",
            "from_revision": entry["revision"],
            "to_revision": shot.revision,
            "use_as": entry["use_as"],
            "replaced_asset_ids": replaced_ids,
            "revised_from_confirmed_package": bool(entry.get("confirmed_package_id")),
        })
    receipt = {
        "adoption_id": receipt_key,
        "request_digest": request_digest,
        "project_id": body.project_id,
        "library_version_id": body.library_version_id,
        "project_asset_id": asset.id,
        "asset_sha256": asset.sha256,
        "shots": results,
        "adopted_count": sum(1 for row in results if row["status"] == "ADOPTED"),
        "reused_count": sum(1 for row in results if row["status"] == "ALREADY_BOUND"),
    }
    db.add(AppSetting(key=receipt_key, value=receipt))
    db.commit()
    return {**receipt, "replayed": False}
