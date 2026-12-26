"""Manual4 Stage 3 HTTP endpoints (manual H3 prompts, snapshot preview, runs & worker controls)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from shine.foundation.h3 import (
    MAX_STYLE_LORAS,
    STANDARD_SECOND_PASS_RECIPE,
    SecondPassConfig,
    StyleLoraConfig,
)
from shine.manual4.api.deps import (
    M4DB,
    M4Operator,
    PlatformDB,
)
from shine.manual4.api.deps import (
    require_m4_project as _project,
)
from shine.manual4.production.continuity import (
    apply_m4_boundary_changes,
    preview_m4_boundary_changes,
    suggest_m4_boundary_grouping,
)
from shine.manual4.production.service import (
    control_production_run,
    create_production_run,
    create_retake_job_run,
    get_production_state,
    preview_execution_snapshot,
    reconcile_m4_job,
)
from shine.manual4.prompts.bulk_import import parse_bulk_prompts_for_project
from shine.manual4.prompts.service import (
    apply_bulk_prompt_import,
    batch_freeze_prompts,
    freeze_prompt,
    preview_prompt_draft,
    save_prompt_draft,
    update_shot_render_options,
)
from shine.manual4.storage.db import begin_m4_write
from shine.manual4.storage.files import safe_m4_path
from shine.manual4.storage.models import M4Job
from shine.manual4.storyboard.parser import MAX_DOCUMENT_BYTES
from shine.platform_projects import resolve_platform_llm_connection

production_router = APIRouter()


class M4ShotOptionsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aspect_ratio: str | None = None
    continuity_mode: str | None = None
    anchor_shot_id: str | None = None
    carry_prev_tail: bool | None = None
    blocking_anchor: str | None = None
    generation_mode_override: Literal["auto", "Ref2VA", "I2VA", "L2VA", "FL2VA"] | None = None
    motion_lora_preset: str | None = Field(default=None, max_length=80)
    frame_roles: dict[str, Literal["first_frame", "last_frame"] | None] | None = None
    tail_continuity_mode: Literal["auto", "next_first_frame", "off"] | None = None


class M4PromptDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_text: str
    operation: Literal["save", "preview", "save_revision"] = "save"


class M4PromptFreezeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_text: str | None = None


class M4BatchPromptFreezeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    prompt_text: str | None = None


class M4BatchPromptFreezeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[M4BatchPromptFreezeItem] = Field(default_factory=list)


class M4BulkPromptApplyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    prompt_text: str
    parsed_seconds: FiniteFloat | None = None


class M4BulkPromptApplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[M4BulkPromptApplyItem] = Field(default_factory=list)
    extractor: str | None = None


class M4SecondPassBody(SecondPassConfig):
    nfe: str = "8"

    def snapshot_payload(self) -> dict:
        # The original API did not serialize recipe_id for the standard pass.
        return self.model_dump(exclude={"recipe_id"} if self.recipe_id == STANDARD_SECOND_PASS_RECIPE else None)


class M4UpscaleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    engine: Literal["relayvsr"] = "relayvsr"
    variant: Literal["x2"] = "x2"
    quality_preset: Literal["balanced", "quality", "fast"] = "balanced"


class M4SnapshotConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_kind: str = "project"
    scope_target_ids: list[str] = Field(default_factory=list)
    variant_id: str = "h3-ref2va-int8-convrot"
    accelerator_id: str = "pdd8"
    resolution_scale: float = Field(default=1.0, ge=0.3, le=1.0)
    second_pass: M4SecondPassBody | None = None
    upscale: M4UpscaleBody | None = None
    seed: int = Field(default=77, ge=0)
    provider: str = "comfyui"
    idempotency_key: str | None = None
    style_loras: list[StyleLoraConfig] = Field(default_factory=list, max_length=MAX_STYLE_LORAS)


class M4ReconcileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str


@production_router.get("/projects/{project_id}/production/state")
def m4_production_state(
    project_id: str,
    request: Request,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    settings = getattr(request.app.state, "settings", None)
    state = get_production_state(m4_db, project, platform_db=platform_db, settings=settings)
    if m4_db.new or m4_db.dirty or m4_db.deleted:
        m4_db.commit()
    return state


@production_router.put("/projects/{project_id}/shots/{shot_id}/render-options")
def m4_update_shot_options(
    project_id: str,
    shot_id: str,
    body: M4ShotOptionsBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    res = update_shot_render_options(
        m4_db,
        project,
        shot_id,
        actor=actor,
        aspect_ratio=body.aspect_ratio,
        continuity_mode=body.continuity_mode,
        anchor_shot_id=body.anchor_shot_id,
        carry_prev_tail=body.carry_prev_tail,
        blocking_anchor=body.blocking_anchor,
        generation_mode_override=body.generation_mode_override,
        motion_lora_preset=body.motion_lora_preset,
        frame_roles=body.frame_roles,
        tail_continuity_mode=body.tail_continuity_mode,
    )
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {**res, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


class M4OpeningChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_version_id: str | None = None
    placement: Literal["reference", "guide_frame_0", "remove"] | None = None


class M4BoundaryChangeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str | None = None
    shot_code: str | None = None
    boundary: str = "unchanged"
    reason: str = Field(default="", max_length=300)
    anchor_shot_id: str | None = None
    carry_prev_tail: bool | None = None
    opening: M4OpeningChangeBody | None = None


class M4BoundaryBatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_revision: str | None = None
    changes: list[M4BoundaryChangeItem] = Field(default_factory=list, max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=120)


def _boundary_change_dicts(body: M4BoundaryBatchBody) -> list[dict[str, Any]]:
    return [item.model_dump() for item in body.changes]


@production_router.post("/projects/{project_id}/shots/boundary-preview")
def m4_preview_boundary_changes(
    project_id: str,
    body: M4BoundaryBatchBody,
    request: Request,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    result = preview_m4_boundary_changes(
        m4_db,
        project,
        changes=_boundary_change_dicts(body),
        base_revision=body.base_revision,
    )
    if m4_db.in_transaction():
        m4_db.rollback()
    settings = getattr(request.app.state, "settings", None)
    return {**result, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


class M4BoundarySuggestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_id: str | None = None
    shot_ids: list[str] = Field(default_factory=list, max_length=500)
    group_size: int = Field(default=2, ge=1, le=12)


@production_router.post("/projects/{project_id}/shots/boundary-suggest")
def m4_suggest_boundary_grouping(
    project_id: str,
    body: M4BoundarySuggestBody,
    request: Request,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    return suggest_m4_boundary_grouping(
        m4_db,
        project,
        episode_id=body.episode_id,
        shot_ids=body.shot_ids,
        group_size=body.group_size,
    )


@production_router.post("/projects/{project_id}/shots/boundary-apply")
def m4_apply_boundary_changes(
    project_id: str,
    body: M4BoundaryBatchBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    begin_m4_write(m4_db)
    try:
        result = apply_m4_boundary_changes(
            m4_db,
            project,
            actor=actor,
            changes=_boundary_change_dicts(body),
            base_revision=body.base_revision,
            idempotency_key=body.idempotency_key,
        )
        m4_db.commit()
    except Exception:
        m4_db.rollback()
        raise
    settings = getattr(request.app.state, "settings", None)
    return {**result, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.put("/projects/{project_id}/shots/{shot_id}/prompt/draft")
def m4_save_prompt_draft(
    project_id: str,
    shot_id: str,
    body: M4PromptDraftBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    if body.operation != "preview":
        begin_m4_write(m4_db)
    project = _project(project_id, platform_db, m4_db)
    if body.operation == "preview":
        return {"preview": preview_prompt_draft(m4_db, project, shot_id, prompt_text=body.prompt_text)}
    prompt = save_prompt_draft(
        m4_db, project, shot_id, actor=actor, prompt_text=body.prompt_text,
        new_revision=body.operation == "save_revision",
    )
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {"prompt": prompt, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/shots/{shot_id}/prompt/freeze")
def m4_freeze_prompt(
    project_id: str,
    shot_id: str,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
    body: M4PromptFreezeBody | None = None,
) -> dict[str, Any]:
    begin_m4_write(m4_db)
    project = _project(project_id, platform_db, m4_db)
    prompt = freeze_prompt(
        m4_db,
        project,
        shot_id,
        actor=actor,
        prompt_text=body.prompt_text if body else None,
    )
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {"prompt": prompt, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/prompts/batch-freeze")
def m4_batch_freeze_prompts(
    project_id: str,
    body: M4BatchPromptFreezeBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    begin_m4_write(m4_db)
    project = _project(project_id, platform_db, m4_db)
    result = batch_freeze_prompts(
        m4_db,
        project,
        actor=actor,
        items=[item.model_dump() for item in body.items],
    )
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {**result, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/prompts/bulk-parse")
def m4_bulk_parse_prompts(
    project_id: str,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
    file: Annotated[UploadFile | None, File()] = None,
    text: Annotated[str | None, Form()] = None,
    filename: Annotated[str | None, Form()] = None,
    episode_id: Annotated[str | None, Form()] = None,
    use_llm: Annotated[bool, Form()] = False,
    force_llm: Annotated[bool, Form()] = False,
    llm_profile_id: Annotated[str | None, Form()] = None,
    remote_consent: Annotated[bool, Form()] = False,
) -> dict[str, Any]:
    _ = actor
    project = _project(project_id, platform_db, m4_db)
    if file is not None:
        raw_name = file.filename or "prompts.txt"
        raw_bytes = file.file.read(MAX_DOCUMENT_BYTES + 1)
    elif text is not None:
        raw_name = (filename or "pasted_prompts.txt").strip() or "pasted_prompts.txt"
        raw_bytes = text.encode("utf-8")
    else:
        raise HTTPException(
            422,
            {"code": "M4_IMPORT_INPUT_REQUIRED", "message": "请上传提示词文件或粘贴整份提示词文本。"},
        )

    llm_conn = None
    if use_llm and llm_profile_id:
        llm_conn = resolve_platform_llm_connection(
            platform_db, request.app.state.settings, llm_profile_id, remote_consent=remote_consent,
        )

    return parse_bulk_prompts_for_project(
        m4_db,
        project,
        filename=raw_name,
        content=raw_bytes,
        episode_id=(episode_id or "").strip() or None,
        use_llm=use_llm,
        force_llm=force_llm,
        llm_connection=llm_conn,
        mock_responder=getattr(request.app.state, "m4_llm_responder", None),
    )


@production_router.post("/projects/{project_id}/prompts/bulk-apply")
def m4_bulk_apply_prompts(
    project_id: str,
    body: M4BulkPromptApplyBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    begin_m4_write(m4_db)
    project = _project(project_id, platform_db, m4_db)
    result = apply_bulk_prompt_import(
        m4_db,
        project,
        actor=actor,
        items=[item.model_dump() for item in body.items],
        extractor=body.extractor,
    )
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {**result, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/production/snapshot/preview")
def m4_preview_snapshot(
    project_id: str,
    body: M4SnapshotConfigBody,
    request: Request,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    settings = getattr(request.app.state, "settings", None)
    return preview_execution_snapshot(
        m4_db,
        project,
        scope_kind=body.scope_kind,
        scope_target_ids=body.scope_target_ids,
        variant_id=body.variant_id,
        accelerator_id=body.accelerator_id,
        resolution_scale=body.resolution_scale,
        second_pass=body.second_pass.snapshot_payload() if body.second_pass else None,
        upscale=body.upscale.model_dump() if body.upscale else None,
        seed=body.seed,
        provider=body.provider,
        style_loras=[item.model_dump() for item in body.style_loras],
        platform_db=platform_db,
        settings=settings,
    )


@production_router.post("/projects/{project_id}/production/runs", status_code=201)
def m4_create_run(
    project_id: str,
    body: M4SnapshotConfigBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    settings = getattr(request.app.state, "settings", None)
    run = create_production_run(
        m4_db,
        project,
        actor=actor,
        scope_kind=body.scope_kind,
        scope_target_ids=body.scope_target_ids,
        variant_id=body.variant_id,
        accelerator_id=body.accelerator_id,
        resolution_scale=body.resolution_scale,
        second_pass=body.second_pass.snapshot_payload() if body.second_pass else None,
        upscale=body.upscale.model_dump() if body.upscale else None,
        seed=body.seed,
        provider=body.provider,
        idempotency_key=body.idempotency_key,
        style_loras=[item.model_dump() for item in body.style_loras],
        platform_db=platform_db,
        settings=settings,
    )
    m4_db.commit()
    return {"run": run, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/production/runs/{run_id}/{action}")
def m4_control_run(
    project_id: str,
    run_id: str,
    action: str,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    run = control_production_run(m4_db, project, run_id, actor=actor, action=action)
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {"run": run, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/shots/{shot_id}/retake", status_code=201)
def m4_retake_shot(
    project_id: str,
    shot_id: str,
    body: M4SnapshotConfigBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    settings = getattr(request.app.state, "settings", None)
    run = create_retake_job_run(
        m4_db,
        project,
        shot_id,
        actor=actor,
        variant_id=body.variant_id,
        accelerator_id=body.accelerator_id,
        resolution_scale=body.resolution_scale,
        second_pass=body.second_pass.snapshot_payload() if body.second_pass else None,
        upscale=body.upscale.model_dump() if body.upscale else None,
        seed=body.seed,
        provider=body.provider,
        style_loras=[item.model_dump() for item in body.style_loras],
        platform_db=platform_db,
        settings=settings,
    )
    m4_db.commit()
    return {"run": run, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/jobs/{job_id}/reconcile")
def m4_reconcile_job(
    project_id: str,
    job_id: str,
    body: M4ReconcileBody,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    project = _project(project_id, platform_db, m4_db)
    job = reconcile_m4_job(m4_db, project, job_id, actor=actor, decision=body.decision)
    m4_db.commit()
    settings = getattr(request.app.state, "settings", None)
    return {"job": job, "state": get_production_state(m4_db, project, platform_db=platform_db, settings=settings)}


@production_router.post("/projects/{project_id}/jobs/{job_id}/adopt-as-video-reference")
def m4_adopt_job_output_as_video_reference(
    project_id: str,
    job_id: str,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, Any]:
    """Adopt one real passed shot output as a reusable video-reference asset version."""
    from shine.manual4.materials.service import (
        adopt_m4_job_output_as_reference,
        get_materials_state,
    )

    project = _project(project_id, platform_db, m4_db)
    result = adopt_m4_job_output_as_reference(
        m4_db,
        platform_db,
        request.app.state.settings,
        request.app.state.m4_root,
        project,
        job_id,
        actor=actor,
    )
    platform_db.commit()
    m4_db.commit()
    return {
        **result,
        "state": get_materials_state(m4_db, project, platform_db=platform_db, settings=request.app.state.settings),
    }


@production_router.get("/projects/{project_id}/jobs/{job_id}/media")
def m4_job_media(
    project_id: str,
    job_id: str,
    request: Request,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> FileResponse:
    project = _project(project_id, platform_db, m4_db)
    job = m4_db.get(M4Job, job_id)
    if job is None or job.project_id != project.id or not job.output_storage_path:
        raise HTTPException(404, {"code": "M4_JOB_MEDIA_MISSING", "message": "该镜头尚无视频输出。"})
    path = safe_m4_path(request.app.state.m4_root, job.output_storage_path)
    if not path.is_file():
        raise HTTPException(404, {"code": "M4_JOB_FILE_MISSING", "message": "视频文件缺失。"})
    return FileResponse(path, media_type="video/mp4")


@production_router.post("/projects/{project_id}/jobs/{job_id}/open-folder")
def m4_open_job_folder(
    project_id: str,
    job_id: str,
    request: Request,
    actor: M4Operator,
    platform_db: PlatformDB,
    m4_db: M4DB,
) -> dict[str, str]:
    """Open the stored shot video's directory on the local Windows desktop."""
    _ = actor
    project = _project(project_id, platform_db, m4_db)
    job = m4_db.get(M4Job, job_id)
    if job is None or job.project_id != project.id or not job.output_storage_path:
        raise HTTPException(404, {"code": "M4_JOB_MEDIA_MISSING", "message": "该镜头尚无视频输出。"})
    path = safe_m4_path(request.app.state.m4_root, job.output_storage_path)
    if not path.is_file():
        raise HTTPException(404, {"code": "M4_JOB_FILE_MISSING", "message": "视频文件已移动或缺失。"})
    from shine.foundation.folder_reveal import DesktopRevealUnsupported, reveal_file_in_explorer

    try:
        resolved = reveal_file_in_explorer(path)
    except DesktopRevealUnsupported as exc:
        raise HTTPException(
            501,
            {"code": "M4_OPEN_FOLDER_UNSUPPORTED", "message": str(exc)},
        ) from exc
    except OSError as exc:
        raise HTTPException(
            409,
            {"code": "M4_OPEN_FOLDER_FAILED", "message": "Windows 无法打开视频所在文件夹。"},
        ) from exc
    return {"folder": str(resolved.parent), "file": str(resolved)}
