"""FastAPI routes for Shine MV Studio V1.0 (`/api/v1/mv/...`).

Mounted on Shine's single FastAPI app with loopback + local-action write protection,
reading and writing exclusively through ``shine.mv.service``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from shine.foundation.delivery_format import delivery_content_type_for_path
from shine.models import Asset
from shine.mv.audio_analysis import cancel_mv_audio_analysis, queue_mv_audio_analysis, suggest_singer_anchor
from shine.mv.dance import DanceChoices
from shine.mv.dance_arrangement import DanceAdoption
from shine.mv.delivery import DEFAULT_MV_DELIVERY_PROFILE
from shine.mv.grouping import (
    apply_mv_boundary_changes,
    preview_mv_boundary_changes,
    suggest_mv_boundary_grouping,
)
from shine.mv.models import MVDelivery, MVMusicAnalysis, MVMusicMaster, MVRenderJob
from shine.mv.service import (
    MVLoraSelection,
    MVSegmentLoraSelection,
    apply_mv_arrangement_proposal,
    assemble_mv_delivery,
    control_mv_run,
    get_mv_workspace_overview,
    import_music_master,
    propose_mv_arrangement,
    require_mv_project,
    save_timeline_segments,
    select_segment_candidate,
    start_mv_production_run,
    update_mv_settings,
    upload_mv_reference_asset,
)
from shine.platform_projects import _require_loopback_operator

router = APIRouter(prefix="/api/v1/mv", tags=["mv"])


def _mv_db(request: Request):
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


MVDB = Annotated[Session, Depends(_mv_db)]
MVActor = Annotated[str, Depends(_require_loopback_operator)]


class MVSettingsPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fps_num: int | None = None
    fps_den: int | None = None
    width: int | None = None
    height: int | None = None
    max_segment_s: float | None = None
    variant_id: str | None = None
    accelerator_id: str | None = None
    audio_lock_mode: str | None = None
    song_language: str | None = None
    director_intent: str | None = None
    lyrics_text: str | None = None
    lora_selection: MVLoraSelection | None = None


class MVSegmentInputBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    segment_key: str | None = None
    start_sample: int
    end_sample: int
    performance_mode: str = "singing"
    audio_lock_mode: str | None = None
    continuity_mode: str = "independent"
    continuity_source_segment_key: str | None = None
    prompt_text: str = ""
    reference_bindings: list[dict[str, Any]] = Field(default_factory=list)
    performance_plan: dict[str, Any] | None = None
    lora_selection: MVSegmentLoraSelection | None = None
    seed: int | None = None
    locked_by_user: bool = False


class MVTimelineSaveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision_no: int | None = None
    expected_master_sha256: str | None = None
    segments: list[MVSegmentInputBody] = Field(min_length=1)
    source_kind: str = "manual_edit"
    music_performance: dict[str, Any] | None = None
    clear_music_performance: bool = False


class MVAnchorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: str
    start_sample: int = Field(ge=0)
    end_sample: int = Field(ge=1)


class MVAnalysisActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = "start"
    master_id: str | None = None
    expected_master_sha256: str | None = None
    lyrics_sha256: str | None = None
    idempotency_key: str | None = None
    force_retry: bool = False
    task_id: str | None = None
    enabled_steps: list[str] | None = None
    #: ``action="anchor"``: compare one chosen stretch of this song with the singer clusters.
    anchor: MVAnchorBody | None = None


class MVProposeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    director_intent: str | None = None
    use_llm: bool = True
    llm_profile_id: str | None = None
    dance_choices: DanceChoices | None = None
    dance_segment_keys: list[str] | None = None


class MVApplyProposalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision_no: int | None = None
    segments: list[MVSegmentInputBody] | None = Field(default=None, min_length=1)
    dance_director: DanceAdoption | None = None


class MVStartRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_kind: str = "all"
    segment_keys: list[str] | None = None
    seed_override: int | None = None
    idempotency_key: str | None = None
    provider: Literal["comfyui", "tela"] = "comfyui"
    accelerator_id: Literal["pdd8", "pika6", "native20"] | None = None


class MVSelectCandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str


class MVAssembleDeliveryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery_profile: str = DEFAULT_MV_DELIVERY_PROFILE
    upscale_enabled: bool = False


@router.get("/projects/{project_id}/overview")
def read_mv_overview(project_id: str, request: Request, db: MVDB) -> dict[str, Any]:
    return get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)


@router.patch("/projects/{project_id}/settings")
def patch_mv_settings(
    project_id: str,
    body: MVSettingsPatchBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    update_mv_settings(db, project_id, settings=request.app.state.settings, **body.model_dump(exclude_unset=True))
    db.commit()
    return get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)


@router.post("/projects/{project_id}/analysis", status_code=202)
def post_mv_analysis(
    project_id: str,
    body: MVAnalysisActionBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    require_mv_project(db, project_id)
    if body.action == "cancel":
        res = cancel_mv_audio_analysis(db, request.app.state.settings, project_id, task_id=body.task_id)
    elif body.action == "start":
        res = queue_mv_audio_analysis(
            db,
            request.app.state.settings,
            project_id,
            master_id=body.master_id,
            expected_master_sha256=body.expected_master_sha256,
            client_lyrics_sha256=body.lyrics_sha256,
            idempotency_key=body.idempotency_key,
            force_retry=body.force_retry,
            enabled_steps=body.enabled_steps,
        )
    elif body.action == "anchor":
        if body.anchor is None:
            raise HTTPException(400, {"code": "MV_ANCHOR_REQUIRED", "message": "缺少参考片段的起止范围。"})
        res = suggest_singer_anchor(
            db,
            project_id=project_id,
            analysis_id=body.anchor.analysis_id,
            start_sample=body.anchor.start_sample,
            end_sample=body.anchor.end_sample,
        )
        return {**res, "action": "anchor"}
    else:
        raise HTTPException(400, {"code": "MV_ANALYSIS_ACTION_UNKNOWN", "message": f"不支持的分析动作：{body.action}"})
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.get("/projects/{project_id}/analyses/{analysis_id}/vocals")
def stream_mv_analysis_vocals(project_id: str, analysis_id: str, request: Request, db: MVDB):
    """Stream analysis-only separated vocals for audition (NEVER replaces driving or delivery audio)."""
    require_mv_project(db, project_id)
    row = db.get(MVMusicAnalysis, analysis_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(404, "MV_ANALYSIS_NOT_FOUND")
    derived = row.derived_artifacts_json if isinstance(row.derived_artifacts_json, dict) else {}
    rel = derived.get("vocals_path")
    if not rel:
        raise HTTPException(404, "MV_ANALYSIS_VOCALS_NOT_FOUND")
    data_root = request.app.state.settings.data_dir.resolve()
    path = (data_root / str(rel)).resolve()
    if not path.is_relative_to(data_root) or not path.is_file():
        raise HTTPException(404, "MV_ANALYSIS_VOCALS_FILE_MISSING")
    return FileResponse(path, media_type="audio/wav", filename=path.name)


@router.post("/projects/{project_id}/master", status_code=201)
async def upload_mv_master(
    project_id: str,
    request: Request,
    db: MVDB,
    _actor: MVActor,
    file: Annotated[UploadFile, File()],
) -> dict[str, Any]:
    raw = await file.read()
    res = import_music_master(
        db,
        request.app.state.settings,
        project_id,
        filename=file.filename or "song.wav",
        raw_bytes=raw,
        content_type=file.content_type or "audio/wav",
    )
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.get("/projects/{project_id}/masters/{master_id}/media")
def stream_mv_master_media(project_id: str, master_id: str, request: Request, db: MVDB):
    require_mv_project(db, project_id)
    master = db.get(MVMusicMaster, master_id)
    if master is None or master.project_id != project_id:
        raise HTTPException(404, "MV_MASTER_NOT_FOUND")
    path = (request.app.state.settings.data_dir / master.storage_path).resolve()
    if not path.is_file():
        raise HTTPException(404, "MV_MASTER_FILE_MISSING")
    return FileResponse(path, media_type=master.content_type or "audio/wav", filename=master.filename)


@router.post("/projects/{project_id}/references", status_code=201)
async def upload_mv_reference(
    project_id: str,
    request: Request,
    db: MVDB,
    _actor: MVActor,
    file: Annotated[UploadFile, File()],
    role: Annotated[str, Form()] = "subject",
    name: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    raw = await file.read()
    res = upload_mv_reference_asset(
        db,
        request.app.state.settings,
        project_id,
        filename=file.filename or "ref.png",
        raw_bytes=raw,
        content_type=file.content_type or "image/png",
        role=role,
        name=name,
    )
    db.commit()
    return res


@router.get("/projects/{project_id}/references/{asset_id}/media")
def stream_mv_reference_media(project_id: str, asset_id: str, request: Request, db: MVDB):
    require_mv_project(db, project_id)
    asset = db.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id:
        raise HTTPException(404, "MV_REFERENCE_NOT_FOUND")
    path = (request.app.state.settings.data_dir / asset.storage_path).resolve()
    if not path.is_file():
        raise HTTPException(404, "REFERENCE_FILE_MISSING")
    return FileResponse(path, media_type=asset.content_type or "application/octet-stream", filename=asset.filename)


@router.put("/projects/{project_id}/timeline")
def put_mv_timeline(
    project_id: str,
    body: MVTimelineSaveBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    fields_set = body.model_fields_set
    save_kwargs: dict[str, Any] = {
        "expected_revision_no": body.expected_revision_no,
        "expected_master_sha256": body.expected_master_sha256,
        "segments_in": [s.model_dump(exclude_unset=True) for s in body.segments],
        "source_kind": body.source_kind,
        "clear_music_performance": body.clear_music_performance,
    }
    if "music_performance" in fields_set:
        save_kwargs["music_performance"] = body.music_performance
    res = save_timeline_segments(db, project_id, **save_kwargs)
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.post("/projects/{project_id}/timeline/propose")
def post_mv_timeline_proposal(
    project_id: str,
    body: MVProposeBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    return propose_mv_arrangement(
        db,
        request.app.state.settings,
        project_id,
        director_intent=body.director_intent,
        use_llm=body.use_llm,
        llm_profile_id=body.llm_profile_id,
        dance_choices=body.dance_choices,
        dance_segment_keys=body.dance_segment_keys,
    )


@router.post("/projects/{project_id}/timeline/apply-proposal")
def post_mv_apply_proposal(
    project_id: str,
    body: MVApplyProposalBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    if (body.segments is None) == (body.dance_director is None) or (
        body.dance_director is not None and body.expected_revision_no is not None
    ):
        raise HTTPException(422, "请一次只提交普通排片或舞蹈建议（采用建议时只读取建议版本）。")
    res = apply_mv_arrangement_proposal(
        db,
        project_id,
        proposal_segments=[s.model_dump(exclude_unset=True) for s in body.segments or []],
        expected_revision_no=body.expected_revision_no,
        dance=body.dance_director,
    )
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


class MVBoundaryOpeningBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_version_id: str | None = None
    source: Literal["asset", "library"] | None = None
    placement: Literal["reference", "guide_frame_0", "remove"] | None = None


class MVBoundaryChangeItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_key: str | None = None
    boundary: str = "unchanged"
    reason: str = Field(default="", max_length=300)
    opening: MVBoundaryOpeningBody | None = None


class MVBoundaryBatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changes: list[MVBoundaryChangeItemBody] = Field(default_factory=list, max_length=500)
    expected_revision_no: int | None = None
    expected_master_sha256: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)


class MVBoundarySuggestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_keys: list[str] | None = None
    group_size: int = Field(default=2, ge=2, le=24)


@router.post("/projects/{project_id}/continuity/boundaries/suggest")
def post_mv_boundary_suggest(
    project_id: str,
    body: MVBoundarySuggestBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    return suggest_mv_boundary_grouping(
        db,
        project_id,
        segment_keys=body.segment_keys,
        group_size=body.group_size,
    )


@router.post("/projects/{project_id}/continuity/boundaries/preview")
def post_mv_boundary_preview(
    project_id: str,
    body: MVBoundaryBatchBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    result = preview_mv_boundary_changes(
        db,
        project_id,
        changes=[c.model_dump() for c in body.changes],
        expected_revision_no=body.expected_revision_no,
    )
    return {**result, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.post("/projects/{project_id}/continuity/boundaries/apply")
def post_mv_boundary_apply(
    project_id: str,
    body: MVBoundaryBatchBody,
    request: Request,
    db: MVDB,
    actor: MVActor,
) -> dict[str, Any]:
    try:
        result = apply_mv_boundary_changes(
            db,
            request.app.state.settings,
            project_id,
            actor=actor,
            changes=[c.model_dump() for c in body.changes],
            expected_revision_no=body.expected_revision_no,
            expected_master_sha256=body.expected_master_sha256,
            idempotency_key=body.idempotency_key,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/projects/{project_id}/runs", status_code=201)
def post_mv_start_run(
    project_id: str,
    body: MVStartRunBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    res = start_mv_production_run(
        db,
        request.app.state.settings,
        project_id,
        scope_kind=body.scope_kind,
        segment_keys=body.segment_keys,
        seed_override=body.seed_override,
        idempotency_key=body.idempotency_key,
        provider=body.provider,
        accelerator_id=body.accelerator_id,
    )
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.post("/projects/{project_id}/runs/{run_id}/{action}")
def post_mv_control_run(
    project_id: str,
    run_id: str,
    action: str,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    res = control_mv_run(db, project_id, run_id, action)
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.post("/projects/{project_id}/segments/{segment_key}/select-candidate")
def post_mv_select_candidate(
    project_id: str,
    segment_key: str,
    body: MVSelectCandidateBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    res = select_segment_candidate(db, project_id, segment_key=segment_key, job_id=body.job_id)
    db.commit()
    return {**res, "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings)}


@router.get("/projects/{project_id}/jobs/{job_id}/media")
def stream_mv_job_media(project_id: str, job_id: str, request: Request, db: MVDB):
    require_mv_project(db, project_id)
    job = db.get(MVRenderJob, job_id)
    if job is None or job.project_id != project_id or not job.trimmed_video_path:
        raise HTTPException(404, "MV_CANDIDATE_MEDIA_NOT_FOUND")
    path = (request.app.state.settings.data_dir / job.trimmed_video_path).resolve()
    if not path.is_file():
        raise HTTPException(404, "MV_CANDIDATE_FILE_MISSING")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@router.post("/projects/{project_id}/deliveries", status_code=201)
def post_mv_delivery(
    project_id: str,
    body: MVAssembleDeliveryBody,
    request: Request,
    db: MVDB,
    _actor: MVActor,
) -> dict[str, Any]:
    delivery = assemble_mv_delivery(
        db,
        request.app.state.settings,
        project_id,
        delivery_profile=body.delivery_profile,
        upscale_enabled=body.upscale_enabled,
    )
    db.commit()
    return {
        "delivery": delivery,
        "overview": get_mv_workspace_overview(db, project_id, settings=request.app.state.settings),
    }


@router.get("/projects/{project_id}/deliveries/{delivery_id}/media")
def stream_mv_delivery_media(project_id: str, delivery_id: str, request: Request, db: MVDB):
    require_mv_project(db, project_id)
    delivery = db.get(MVDelivery, delivery_id)
    if delivery is None or delivery.project_id != project_id or not delivery.output_path:
        raise HTTPException(404, "MV_DELIVERY_MEDIA_NOT_FOUND")
    path = (request.app.state.settings.data_dir / delivery.output_path).resolve()
    if not path.is_file():
        raise HTTPException(404, "MV_DELIVERY_FILE_MISSING")
    media_type = delivery_content_type_for_path(path)
    return FileResponse(path, media_type=media_type, filename=path.name)
