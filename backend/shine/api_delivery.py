"""Delivery endpoints: turn an edit decision list into a real, playable reel.

The editor agent proposes an ``EditDecisionList``. These endpoints apply that
proposal to the artifacts it names and store the resulting reel as a content
addressed artifact, so a delivery can never overwrite a passed shot artifact
and every segment stays traceable to the artifact it came from.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from shine.agents.film_contracts import EditDecisionList
from shine.api_common import DBSession, app_settings
from shine.api_operator import Operator
from shine.config import Settings
from shine.foundation.delivery_format import (
    DEFAULT_DELIVERY_FORMAT,
    delivery_format_from_path,
)
from shine.media.artifacts import artifact_suffix, safe_asset_path
from shine.media.assembly import DeliveryAssembler, DeliveryClip, DeliveryError
from shine.models import MediaArtifact, Project, SubtitleTrack
from shine.services import add_audit, require_project

router = APIRouter(prefix="/api/v1", tags=["delivery"])

SettingsDep = Annotated[Settings, Depends(app_settings)]


class DeliveryRequest(EditDecisionList):
    """The editor's proposal plus the assembly parameters."""

    fps: float = Field(default=24.0, gt=0, le=120, allow_inf_nan=False)
    width: int | None = Field(default=None, ge=2, le=8192, multiple_of=2)
    height: int | None = Field(default=None, ge=2, le=8192, multiple_of=2)
    crf: int = Field(default=0, ge=0, le=51)
    delivery_format: Literal["lossless_mkv", "prores_mov"] = DEFAULT_DELIVERY_FORMAT
    subtitle_revision: int | None = Field(default=None, ge=1, le=100000)
    """The approved subtitle revision to composite into the reel.

    The subtitles are composited at the very end, so the picture and the audio
    of the shots are never touched by them.
    """


@router.post("/projects/{project_id}/deliveries", status_code=201)
def create_delivery(
    project_id: str,
    body: DeliveryRequest,
    request: Request,
    db: DBSession,
    settings: SettingsDep,
) -> dict[str, Any]:
    require_project(db, project_id)
    clips = [
        DeliveryClip(
            job_id=clip.job_id,
            attempt_id=clip.attempt_id,
            artifact_id=clip.artifact_id,
            in_s=clip.in_s,
            out_s=clip.out_s,
        )
        for clip in body.clips
    ]
    from shine.media.output_layout import output_root_for_request

    assembler = DeliveryAssembler(
        asset_root=output_root_for_request(request, db),
        ffmpeg_path=settings.ffmpeg_path,
        ffprobe_path=settings.ffprobe_path,
    )
    subtitle_ass = None
    subtitle_sha256 = None
    if body.subtitle_revision is not None:
        track = db.scalar(
            select(SubtitleTrack).where(
                SubtitleTrack.project_id == project_id,
                SubtitleTrack.revision == body.subtitle_revision,
            )
        )
        if track is None:
            raise HTTPException(status_code=404, detail="Subtitle revision not found")
        if track.status != "APPROVED":
            # Only an approved revision is composited; a draft is never burned in.
            raise HTTPException(status_code=409, detail="SUBTITLE_REVISION_NOT_APPROVED")
        subtitle_ass = track.ass
        subtitle_sha256 = track.sha256
    try:
        result = assembler.assemble(
            db,
            project_id,
            clips,
            fps=body.fps,
            width=body.width,
            height=body.height,
            delivery_format=body.delivery_format,
            subtitle_ass=subtitle_ass,
            subtitle_sha256=subtitle_sha256,
        )
    except DeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    add_audit(
        db,
        "user",
        "DELIVERY_ASSEMBLED",
        "artifact",
        result.artifact.id,
        {
            "sha256": result.artifact.sha256,
            "byte_size": result.artifact.byte_size,
            "duration_s": result.duration_s,
            "width": result.width,
            "height": result.height,
            "fps": result.fps,
            "clip_count": len(result.clips),
            "review_state": result.review_state,
            "sources": [
                {
                    "artifact_id": clip["artifact_id"],
                    "job_id": clip["job_id"],
                    "attempt_id": clip["attempt_id"],
                    "in_s": clip["in_s"],
                    "out_s": clip["out_s"],
                    "source_job_status": clip["source_job_status"],
                }
                for clip in result.clips
            ],
        },
        project_id=project_id,
    )
    db.commit()
    db.refresh(result.artifact)
    return {
        "artifact_id": result.artifact.id,
        "sha256": result.artifact.sha256,
        "byte_size": result.artifact.byte_size,
        "storage_path": result.artifact.storage_path,
        "content_type": result.artifact.content_type,
        "delivery_format": (result.artifact.provenance or {}).get("delivery_format")
        or delivery_format_from_path(result.artifact.storage_path),
        "duration_s": result.duration_s,
        "width": result.width,
        "height": result.height,
        "fps": result.fps,
        "review_state": result.review_state,
        "clips": result.clips,
    }


@router.get("/projects/{project_id}/deliveries")
def list_deliveries(project_id: str, db: DBSession) -> list[dict[str, Any]]:
    require_project(db, project_id)
    rows = (
        db.query(MediaArtifact)
        .filter(
            MediaArtifact.project_id == project_id,
            MediaArtifact.artifact_kind == "delivery",
        )
        .order_by(MediaArtifact.created_at.desc())
        .all()
    )
    return [
        {
            "artifact_id": row.id,
            "sha256": row.sha256,
            "byte_size": row.byte_size,
            "storage_path": row.storage_path,
            "created_at": row.created_at,
            "provenance": row.provenance,
            "deleted": row.deleted_at is not None,
        }
        for row in rows
    ]


@router.get("/projects/{project_id}/delivery-orders")
def list_delivery_orders(project_id: str, db: DBSession) -> list[dict[str, Any]]:
    """The durable auto-delivery orders of a project, newest version first."""
    from shine.media.delivery_engine import _order_public
    from shine.media.delivery_models import DeliveryOrder

    require_project(db, project_id)
    rows = (
        db.query(DeliveryOrder)
        .filter(DeliveryOrder.project_id == project_id)
        .order_by(DeliveryOrder.created_at.desc(), DeliveryOrder.version.desc())
        .all()
    )
    result = []
    for order in rows:
        payload = _order_public(order)
        # A deleted history reel keeps its receipt; the UI must not offer a
        # player for bytes that are gone, so the deleted state travels with it.
        artifact = db.get(MediaArtifact, order.artifact_id) if order.artifact_id else None
        payload["artifact_deleted"] = bool(artifact and artifact.deleted_at is not None)
        result.append(payload)
    return result


@router.post("/delivery-orders/{order_id}/retry", status_code=202)
def retry_delivery_order(order_id: str, db: DBSession) -> dict[str, Any]:
    """Requeue a failed auto-delivery order (bounded again by max_attempts)."""
    from shine.media.delivery_models import DeliveryOrder
    from shine.services import add_audit

    order = db.get(DeliveryOrder, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Delivery order not found")
    if order.status not in {"FAILED", "BLOCKED"}:
        raise HTTPException(status_code=409, detail="DELIVERY_ORDER_NOT_RETRYABLE")
    order.status = "PENDING"
    order.attempt_count = 0
    order.failure_code = None
    order.failure_note = None
    order.state_version += 1
    add_audit(db, "user", "AUTO_DELIVERY_RETRY_QUEUED", "delivery_order", order.id,
              {"series_id": order.series_id, "version": order.version},
              project_id=order.project_id)
    db.commit()
    return {"id": order.id, "status": order.status}


@router.post("/projects/{project_id}/production-series/{series_id}/assemble", status_code=202)
def assemble_completed_series(project_id: str, series_id: str, actor: Operator, db: DBSession):
    from shine.api_preparation import locked
    from shine.media.delivery_engine import DeliveryBlock, _order_public, enqueue_auto_delivery
    from shine.models import ProductionSeries

    locked(db)
    series = db.get(ProductionSeries, series_id)
    if series is None or series.project_id != project_id:
        raise HTTPException(404, "PRODUCTION_SERIES_NOT_FOUND")
    if series.status != "COMPLETED":
        raise HTTPException(409, "PRODUCTION_SERIES_NOT_COMPLETED")
    try:
        order = enqueue_auto_delivery(db, series)
    except DeliveryBlock as exc:
        raise HTTPException(409, exc.code) from exc
    if order is None:
        raise HTTPException(409, "DELIVERY_MANAGED_BY_PRODUCTION_RUN_OR_RETAKE")
    add_audit(db, actor, "AUTO_DELIVERY_REQUESTED", "delivery_order", order.id,
              {"series_id": series_id, "version": order.version}, project_id=project_id)
    db.commit()
    return _order_public(order)


@router.get("/deliveries/{artifact_id}/media")
def delivery_media(artifact_id: str, request: Request, db: DBSession):
    from shine.media.integrity import media_etag, not_modified, verify_media_file

    artifact = db.get(MediaArtifact, artifact_id)
    if not artifact or artifact.artifact_kind != "delivery":
        raise HTTPException(status_code=404, detail="Delivery artifact not found")
    if artifact.deleted_at is not None:
        raise HTTPException(status_code=404, detail="VIDEO_DELETED")
    from shine.media.output_layout import output_root_for_request

    path: Path = safe_asset_path(output_root_for_request(request, db), artifact.storage_path)
    verify_media_file(path, artifact.sha256, artifact.byte_size,
                      mismatch_code="DELIVERY_FILE_HASH_MISMATCH",
                      missing_detail="Delivery file is missing on disk")
    etag = media_etag(artifact.sha256)
    headers = {"Cache-Control": "private, no-cache", "ETag": etag}
    if not_modified(request, etag):
        return Response(status_code=304, headers=headers)
    return FileResponse(
        path,
        media_type=artifact.content_type,
        filename=_delivery_download_filename(db, artifact),
        headers=headers,
    )


@router.get("/deliveries/{artifact_id}/thumbnail")
def delivery_thumbnail(artifact_id: str, request: Request, db: DBSession):
    """A poster frame of one reel, for the project's video library."""
    from shine.media.thumbnails import thumbnail

    artifact = db.get(MediaArtifact, artifact_id)
    if not artifact or artifact.artifact_kind != "delivery" or artifact.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Delivery artifact not found")
    from shine.media.output_layout import output_root_for_request

    return thumbnail(safe_asset_path(output_root_for_request(request, db), artifact.storage_path), artifact.sha256,
                     request.app.state.settings.ffmpeg_path, request.headers.get("if-none-match"),
                     seek_s=1.0)


class AcceptanceDecision(BaseModel):
    """The person's watched-and-decided answer about one delivered reel."""

    model_config = ConfigDict(extra="forbid")
    decision: Literal["accepted", "rejected"]
    watched: bool = False
    evidence: str = Field(default="", max_length=2000)
    request_id: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")
    expected_sha256: str = Field(min_length=64, max_length=64)


@router.get("/deliveries/{artifact_id}/acceptance")
def get_delivery_acceptance(artifact_id: str, db: DBSession):
    from shine.media.delivery_acceptance import acceptance_public, latest_acceptance

    artifact = db.get(MediaArtifact, artifact_id)
    if not artifact or artifact.artifact_kind != "delivery":
        raise HTTPException(status_code=404, detail="DELIVERY_NOT_FOUND")
    return {
        "artifact_id": artifact.id,
        "artifact_sha256": artifact.sha256,
        "acceptance": acceptance_public(latest_acceptance(db, artifact_id)),
    }


@router.post("/deliveries/{artifact_id}/acceptance")
def post_delivery_acceptance(artifact_id: str, body: AcceptanceDecision, actor: Operator,
                             settings: SettingsDep, db: DBSession):
    """Record the explicit human acceptance (or rejection) of a delivered reel.

    This is the action behind 「待你确认」: it never re-renders, never rewrites
    a gate or the assembly provenance, and never accepts a mock or a file whose
    bytes no longer match the version the person saw.
    """
    from shine.api_preparation import locked
    from shine.media.delivery_acceptance import record_acceptance

    locked(db)
    return record_acceptance(
        db, settings, artifact_id,
        actor=actor, decision=body.decision, watched=body.watched,
        evidence=body.evidence, request_id=body.request_id,
        expected_sha256=body.expected_sha256,
    )


@router.post("/video-artifacts/{artifact_id}/open-folder", status_code=204, response_class=Response)
def open_video_folder(artifact_id: str, request: Request, db: DBSession, _actor: Operator) -> Response:
    """Open the stored video's directory on the local Windows desktop."""
    artifact = db.get(MediaArtifact, artifact_id)
    if not artifact or artifact.artifact_kind not in {"video", "delivery"}:
        raise HTTPException(404, "找不到这段视频的存储记录。")
    from shine.foundation.folder_reveal import DesktopRevealUnsupported, reveal_file_in_explorer
    from shine.media.output_layout import output_root_for_request

    path = safe_asset_path(output_root_for_request(request, db), artifact.storage_path)
    if not path.is_file():
        raise HTTPException(404, "视频文件已移动或缺失。")
    try:
        reveal_file_in_explorer(path)
    except DesktopRevealUnsupported as exc:
        raise HTTPException(501, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(409, "Windows 无法打开视频所在文件夹。") from exc
    return Response(status_code=204)


def _delivery_download_filename(db: DBSession, artifact: MediaArtifact) -> str:
    """Give downloads a project/episode name while keeping storage content-addressed."""
    from shine.media.delivery_models import DeliveryOrder
    from shine.production.models import ProductionRunEpisode

    project = db.get(Project, artifact.project_id)
    title = project.title if project else "项目"
    title = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "-", title)
    title = re.sub(r"\s+", " ", title).strip(" .-")[:140].rstrip(" .-") or "项目"

    order = db.scalar(
        select(DeliveryOrder)
        .where(
            DeliveryOrder.project_id == artifact.project_id,
            DeliveryOrder.artifact_id == artifact.id,
        )
        .order_by(DeliveryOrder.version.desc())
        .limit(1)
    )
    episode = None
    version = 1
    if order is not None:
        version = order.version
        if order.scope_kind == "episode" and order.scope_id:
            episode = db.get(ProductionRunEpisode, order.scope_id)
    if episode is None:
        episode = db.scalar(
            select(ProductionRunEpisode).where(
                ProductionRunEpisode.project_id == artifact.project_id,
                ProductionRunEpisode.delivered_artifact_id == artifact.id,
            )
        )

    if episode is not None:
        sibling_ids = db.scalars(
            select(ProductionRunEpisode.id)
            .where(ProductionRunEpisode.run_id == episode.run_id)
            .order_by(ProductionRunEpisode.position, ProductionRunEpisode.id)
        ).all()
        episode_number = sibling_ids.index(episode.id) + 1
        suffix = f"-第{episode_number}集"
    else:
        suffix = "-成片"
    if version > 1:
        suffix += f"-v{version}"
    ext = Path(artifact.storage_path or "").suffix.lower() or artifact_suffix(artifact.content_type)
    return f"{title}{suffix}{ext}"
