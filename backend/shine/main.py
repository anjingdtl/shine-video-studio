from __future__ import annotations

import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse
from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from shine.api_agent import router as agent_router
from shine.api_comfy import router as comfy_router
from shine.api_delivery import router as delivery_router
from shine.api_film import router as film_router
from shine.api_instances import router as instances_router
from shine.api_library import router as library_router
from shine.api_llm import router as llm_router
from shine.api_operator import Operator
from shine.api_operator import router as operator_router
from shine.api_pipeline import router as pipeline_router
from shine.api_post_enhancement import router as enhancement_router
from shine.api_preparation import Decision
from shine.api_review import router as review_router
from shine.api_setup import router as setup_router
from shine.api_subtitles import router as subtitles_router
from shine.comfyops.runtime_configuration import resolve_runtime
from shine.config import Settings
from shine.db import make_engine, make_session_factory
from shine.media.artifacts import safe_asset_path
from shine.models import (
    AgentArtifact,
    Asset,
    AuditEvent,
    Job,
    JobAttempt,
    MediaArtifact,
    ProductionSeries,
    Project,
    ProjectTerminology,
    ProviderProfile,
    QCReport,
    QualityGate,
    RepairRecord,
    Shot,
    StyleVersion,
    WorkerInstance,
    WorkflowProfile,
    utcnow,
)
from shine.quality.advisory_queue import advisory_reviews_for_job
from shine.quality.gates import DEFAULT_PRIORITY_THRESHOLDS, HARD_RULES, QualityPolicy
from shine.quality.repair import RepairEngine
from shine.quality.technical import TechnicalExpectations, TechnicalQC
from shine.schemas import (
    AssetMetadataUpdate,
    AuditEventItem,
    AuditPage,
    CreateJob,
    CreateProductionSeries,
    CreateProject,
    CreateShot,
    FusedQCResult,
    HardFailure,
    ProjectSettings,
    QualityPolicyUpdate,
    RepairPlan,
    ReplaceBindings,
    ShotContinuityBulkInput,
    ShotContinuityInput,
    ShotSpec,
    StyleBible,
    StyleFreezeRequest,
    SystemStatus,
    TerminologyBody,
    WorkerStatus,
)
from shine.security import (
    is_loopback_peer,
    probe_upload,
    read_verified_upload,
    sha256_bytes,
    validate_asset_role,
    validate_tags,
)
from shine.services import (
    add_audit,
    apply_shot_continuity,
    create_render_job,
    create_shot_record,
    freeze_style,
    make_render_request,
    require_project,
    require_shot,
    revise_shot_record,
    set_shot_bindings,
    transition,
    update_style_draft,
)
from shine.services import (
    create_project as create_project_record,
)
from shine.services import (
    update_project_settings as apply_project_settings,
)

logger = logging.getLogger("shine")


def _session(request: Request):
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


DBSession = Annotated[Session, Depends(_session)]


class StyleDraftUpdate(StyleBible):
    """The style draft plus an explicit indication that its DSE source stays attached."""

    director_style_action: Literal["clear", "preserve"] = "clear"


def _project_data(project: Project) -> dict[str, Any]:
    return {
        "id": project.id,
        "title": project.title,
        "description": project.description,
        "language": project.language,
        "created_at": project.created_at,
        "frozen_style_version_id": project.frozen_style_version_id,
        "style_draft": project.style_draft,
        "allow_remote_review": project.allow_remote_review,
        "auto_repair_enabled": project.auto_repair_enabled,
        "quality_policy": project.quality_policy,
    }


def _asset_data(asset: Asset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "project_id": asset.project_id,
        "filename": asset.filename,
        "kind": asset.kind,
        "content_type": asset.content_type,
        "sha256": asset.sha256,
        "byte_size": asset.byte_size,
        "role": asset.role,
        "entity_id": asset.entity_id,
        "tags": asset.tags or [],
        "duration_s": asset.duration_s,
        "width": asset.width,
        "height": asset.height,
        "derived_from_asset_id": asset.derived_from_asset_id,
        "provenance": asset.provenance,
        "approved": asset.approved,
        "locked": asset.locked,
        "approved_at": asset.approved_at,
        "locked_at": asset.locked_at,
        "created_at": asset.created_at,
    }


def _style_data(style: StyleVersion) -> dict[str, Any]:
    from shine.director_styles.service import binding_summary

    return {
        "id": style.id,
        "project_id": style.project_id,
        "version": style.version,
        "snapshot": style.snapshot,
        "sha256": style.sha256,
        "director_style": binding_summary(style.director_style_binding),
        "approved_by": style.approved_by,
        "approval_note": style.approval_note,
        "frozen_at": style.frozen_at,
    }


def _audit_entity_label(db: Session, entity_type: str, entity_id: str) -> str | None:
    """The readable name of the thing an audit row is about.

    An audit row stores only the id of what it touched.  Eight characters of
    that id tell the reader nothing; the name does.  A type without a readable
    name keeps the id, and the front end falls back to it.
    """
    from shine.asset_center.models import LibraryAsset, LibraryVersion
    from shine.models import SubtitleTrack

    # 术语表与字幕没有名字，但版本号就是它们的可读身份：
    # 「人名对照表 · 版本 2」比「人名对照表 · bd82c0fa…」有用得多。
    revision_models = {"project_terminology": ProjectTerminology, "subtitle_track": SubtitleTrack}
    revision_model = revision_models.get(entity_type)
    if revision_model is not None:
        revision_row = db.get(revision_model, entity_id)
        return f"版本 {revision_row.revision}" if revision_row is not None else None

    getters = {
        "project": (Project, "title"),
        "shot": (Shot, "name"),
        "asset": (Asset, "filename"),
        "provider_profile": (ProviderProfile, "name"),
        "workflow_profile": (WorkflowProfile, "name"),
        "library_asset": (LibraryAsset, "title"),
        "library_version": (LibraryVersion, "filename"),
    }
    entry = getters.get(entity_type)
    if entry is None:
        return None
    model, field = entry
    row = db.get(model, entity_id)
    if row is None:
        return None
    value = getattr(row, field, None)
    text = str(value).strip() if value else ""
    return text or None


def _terminology_data(row: ProjectTerminology) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "revision": row.revision,
        "terms": row.terms,
        "notes": row.notes,
        "sha256": row.sha256,
        "source": row.source,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _shot_data(db: Session, shot: Shot) -> dict[str, Any]:
    bindings = []
    asset_ids = {row.asset_id for row in shot.bindings}
    assets = (
        {asset.id: asset for asset in db.scalars(select(Asset).where(Asset.id.in_(asset_ids))).all()}
        if asset_ids
        else {}
    )
    for row in shot.bindings:
        asset = assets.get(row.asset_id)
        bindings.append(
            {
                "id": row.id,
                "asset_id": row.asset_id,
                "filename": asset.filename if asset else "",
                "kind": asset.kind if asset else "",
                "entity_id": asset.entity_id if asset else None,
                "use_as": row.use_as,
                "role": row.role,
                "frame_role": row.frame_role,
                "ordinal": row.ordinal,
                "sha256": asset.sha256 if asset else "",
            }
        )
    return {
        "id": shot.id,
        "project_id": shot.project_id,
        "name": shot.name,
        "revision": shot.revision,
        "spec": shot.spec,
        "bindings": bindings,
        "created_at": shot.created_at,
    }


def _acceptance_status(db: Session, job: Job) -> dict[str, Any]:
    """Separate production completion from final human/model acceptance.

    A PASSED production job may still carry advisory review findings.  It is
    only "accepted" when the latest final gate really passed; exposing the two
    states explicitly prevents a pending review from being reported as a clean
    five-gate pass.
    """
    if job.status == "FAILED":
        return {"status": "rejected", "final_gate": None,
                "note": "The production attempt failed; it cannot be accepted."}
    if job.status in {"REPAIR_PENDING", "NEEDS_REVIEW"}:
        return {"status": "pending_review", "final_gate": None,
                "note": "The production attempt is not final-passed."}
    if job.status != "PASSED":
        return {"status": "not_run", "final_gate": None,
                "note": "The production attempt has not completed."}
    if job.provider == "mock" or job.quality_verification == "mock_verified":
        return {"status": "mock", "final_gate": None,
                "note": "Mock evidence is not film acceptance."}
    final = db.scalar(
        select(QualityGate)
        .where(QualityGate.job_id == job.id, QualityGate.gate_name == "final")
        .order_by(QualityGate.created_at.desc(), literal_column("quality_gates.rowid").desc())
        .limit(1)
    )
    if final is None:
        return {"status": "not_run", "final_gate": None,
                "note": "No final gate was recorded for this production attempt."}
    if final.status == "passed" and not final.is_mock:
        return {"status": "accepted", "final_gate": final.status,
                "note": "The latest final gate passed."}
    return {"status": "pending_review", "final_gate": final.status,
            "note": "The production attempt is complete, but the final acceptance gate is still pending."}


def _job_data(db: Session, job: Job, *, include_prompt: bool = False) -> dict[str, Any]:
    attempts = db.scalars(select(JobAttempt).where(JobAttempt.job_id == job.id).order_by(JobAttempt.attempt_no)).all()
    shot = db.get(Shot, job.shot_id)
    repairs = db.scalars(
        select(RepairRecord).where(RepairRecord.job_id == job.id).order_by(RepairRecord.created_at)
    ).all()
    job_start = (
        (attempts[-1].submit_intent_at or getattr(attempts[-1], "started_at", None) or job.created_at)
        if attempts
        else job.created_at
    )
    job_elapsed_seconds = (
        max(0, round((job.updated_at - job_start).total_seconds()))
        if job.status in {"PASSED", "FAILED", "NEEDS_REVIEW", "BLOCKED"}
        and job.updated_at is not None
        and job_start is not None
        else None
    )
    data: dict[str, Any] = {
        "id": job.id,
        "project_id": job.project_id,
        "shot_id": job.shot_id,
        "shot_name": shot.name if shot else "",
        "shot_revision": job.shot_revision,
        "status": job.status,
        "state_version": job.state_version,
        "preproduction_manifest_hash": job.preproduction_manifest_hash,
        "provider": job.provider,
        "simulated": job.provider == "mock",
        "video_created": bool(job.artifact_id),
        "paused": job.paused,
        "stale": job.stale,
        "failure_code": job.failure_code,
        "provider_job_id": job.provider_job_id,
        "semantic_retries": job.semantic_retries,
        "max_semantic_retries": job.max_semantic_retries,
        "request_revision": job.request_revision,
        "quality_verification": job.quality_verification,
        **{f"acceptance_{key}": value for key, value in _acceptance_status(db, job).items()},
        "style_version_id": job.style_version_id,
        "generation_mode": job.generation_mode,
        "workflow_profile_id": job.workflow_profile_id,
        "compiled_prompt_sha256": job.compiled_prompt_sha256,
        "artifact_id": job.artifact_id,
        "last_qc_result": job.last_qc_result,
        "last_repair_plan": job.last_repair_plan,
        "advisory_reviews": advisory_reviews_for_job(db, job.project_id, job.id),
        "request": {
            "idempotency_key": job.request.get("idempotency_key"),
            "shot_id": job.request.get("shot_id"),
            "shot_revision": job.request.get("shot_revision"),
            "style_version_id": job.request.get("style_version_id"),
            "style_hash": job.request.get("style_hash"),
            "generation_mode": job.request.get("generation_mode"),
            "provider": job.request.get("provider"),
            "reference_manifest": job.request.get("reference_manifest", []),
            "compiled_prompt_sha256": job.request.get("prompt_sha256"),
            "compiler_version": job.request.get("compiler_version"),
            "rule_version": job.request.get("rule_version"),
            "basic_review_resolution": job.request.get("basic_review_resolution"),
            "self_review_scope": job.request.get("self_review_scope", "full"),
        },
        "attempts": [
            {
                "id": attempt.id,
                "attempt_no": attempt.attempt_no,
                "status": attempt.status,
                "provider_job_id": attempt.provider_job_id,
                "failure_code": attempt.failure_code,
                "submit_intent_at": attempt.submit_intent_at,
                "submit_ack_at": attempt.submit_ack_at,
                "request_fingerprint": attempt.request_fingerprint,
                "attempt_kind": attempt.attempt_kind,
                "parent_attempt_id": attempt.parent_attempt_id,
                "prompt_sha256": attempt.prompt_sha256,
                "parameter_sha256": attempt.parameter_sha256,
                "manifest_sha256": attempt.manifest_sha256,
                "prompt_graph_sha256": attempt.prompt_graph_sha256,
                "repair_reason": attempt.repair_reason,
                "progress": attempt.progress,
                "output_sha256": attempt.output_sha256,
                "output_bytes": attempt.output_bytes,
                "reconciliation_state": attempt.reconciliation_state,
                "reconciled_at": attempt.reconciled_at,
            }
            for attempt in attempts
        ],
        "repairs": [
            {
                "id": record.id,
                "action": record.action,
                "root_cause": record.root_cause,
                "changes": record.changes,
                "outcome": record.outcome,
                "created_at": record.created_at,
            }
            for record in repairs
        ],
        "elapsed_seconds": job_elapsed_seconds,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }
    if include_prompt:
        data["compiled_prompt"] = job.request.get("compiled_prompt")
        data["compiled_prompt_sections"] = job.request.get("compiled_prompt_sections", {})
    return data


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


def _worker_status(instance: WorkerInstance, *, now: datetime, offline_after: int) -> WorkerStatus:
    online = instance.last_heartbeat_at >= now - timedelta(seconds=offline_after) and instance.status != "stopped"
    return WorkerStatus(
        worker_id=instance.worker_id,
        online=online,
        version=instance.version,
        pid=instance.pid,
        status=instance.status,
        current_job_id=instance.current_job_id,
        current_phase=instance.current_phase,
        last_heartbeat_at=instance.last_heartbeat_at,
        last_error=instance.last_error,
        processed_count=instance.processed_count,
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    app.state.engine.dispose()
    m4_engine = getattr(app.state, "m4_engine", None)
    if m4_engine is not None:
        m4_engine.dispose()


_SCHEMA_HEAD: list[str | None] = []


def _code_schema_head() -> str | None:
    """The Alembic head this code ships with, read once from its own scripts."""
    if not _SCHEMA_HEAD:
        try:
            from alembic.config import Config
            from alembic.script import ScriptDirectory

            ini = Path(__file__).resolve().parents[1] / "alembic.ini"
            config = Config(str(ini))
            config.set_main_option("script_location", str(ini.parent / "alembic"))
            _SCHEMA_HEAD.append(ScriptDirectory.from_config(config).get_current_head())
        except Exception:  # noqa: BLE001 - unknown is reported as unknown
            _SCHEMA_HEAD.append(None)
    return _SCHEMA_HEAD[0]


def create_app(
    *,
    settings: Settings | None = None,
    database_url: str | None = None,
    asset_root: Path | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(database_url or settings.database_url)
    session_factory = make_session_factory(engine)
    actual_asset_root = asset_root or settings.data_dir
    actual_asset_root.mkdir(parents=True, exist_ok=True)

    def _asset_root(db) -> Path:
        from shine.media.output_layout import output_root

        return output_root(db, settings, default=actual_asset_root)

    app = FastAPI(
        title="Shine 视频工作台 API",
        version="0.2.0",
        description=(
            "本地制片工作台。Mock 流程只模拟调度与 QC，不生成视频；"
            "真实 MiniMax-H3 渲染必须通过本机 ComfyUI 并完成真机验收。"
        ),
        lifespan=_lifespan,
    )
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.settings = settings
    app.state.asset_root = actual_asset_root
    app.state.mock_llm_responder = None

    from shine.manual4.storage.db import (
        make_m4_engine,
        make_m4_session_factory,
        manual4_data_root,
        manual4_database_url,
    )
    from shine.manual4.storage.migrations import ensure_m4_schema

    m4_root = manual4_data_root(actual_asset_root)
    m4_engine = None
    app.state.m4_engine = None
    app.state.m4_session_factory = None
    app.state.m4_root = m4_root
    app.state.m4_llm_responder = None
    app.state.m4_status = {"available": False, "error_code": None, "error": None}
    try:
        m4_root.mkdir(parents=True, exist_ok=True)
        m4_engine = make_m4_engine(manual4_database_url(actual_asset_root))
        with m4_engine.connect() as m4_conn:
            qc_row = m4_conn.exec_driver_sql("PRAGMA quick_check(1)").fetchone()
            if not qc_row or str(qc_row[0]).lower() != "ok":
                raise RuntimeError(f"manual4.sqlite integrity check failed: {qc_row}")
        ensure_m4_schema(m4_engine)
        app.state.m4_engine = m4_engine
        app.state.m4_session_factory = make_m4_session_factory(m4_engine)
        app.state.m4_status = {"available": True, "error_code": None, "error": None}
    except Exception as exc:  # noqa: BLE001 - manual4 DB failure must never block director7 startup
        logger.warning("manual4_subsystem_degraded error=%s detail=%s", type(exc).__name__, exc)
        if m4_engine is not None:
            try:
                m4_engine.dispose()
            except Exception:
                pass
        app.state.m4_engine = None
        app.state.m4_session_factory = None
        app.state.m4_status = {
            "available": False,
            "error_code": "MANUAL4_DB_UNAVAILABLE",
            "error": f"{type(exc).__name__}: {exc}",
        }
    # A migration runs inside an API request.  If the process died mid-way,
    # the lock it left cannot belong to a live migration any more; clearing it
    # here keeps a crash from refusing every write for the whole stale window.
    try:
        from shine.models import AppSetting

        with session_factory.begin() as startup_db:
            lock = startup_db.get(AppSetting, "output-directory:migration")
            if lock is not None:
                startup_db.delete(lock)
    except Exception:  # noqa: BLE001 - a missing schema is reported elsewhere
        pass

    app.include_router(llm_router)
    app.include_router(agent_router)
    app.include_router(comfy_router)
    app.include_router(film_router)
    app.include_router(review_router)
    app.include_router(delivery_router)
    app.include_router(enhancement_router)
    app.include_router(library_router)
    app.include_router(subtitles_router)
    app.include_router(operator_router)
    app.include_router(pipeline_router)
    app.include_router(instances_router)
    app.include_router(setup_router)
    from shine.api_support import router as support_router

    app.include_router(support_router)
    from shine.api_support_memory import router as support_memory_router

    app.include_router(support_memory_router)
    from shine.api_director_styles import router as director_styles_router

    app.include_router(director_styles_router)
    from shine.api_preparation import router as preparation_router

    app.include_router(preparation_router)
    from shine.api_material import router as material_router

    app.include_router(material_router)
    from shine.api_segments import router as segments_router

    app.include_router(segments_router)
    from shine.api_story import router as story_router

    app.include_router(story_router)
    from shine.api_director import router as director_router

    app.include_router(director_router)

    from shine.api_streamline import router as streamline_router

    app.include_router(streamline_router)

    from shine.api_asset_center import router as asset_center_router

    app.include_router(asset_center_router)
    from shine.runtime_orchestrator.api import router as runtime_orchestrator_router

    app.include_router(runtime_orchestrator_router)
    from shine.api_freezes import router as freezes_router

    app.include_router(freezes_router)
    from shine.api_output import router as output_router

    app.include_router(output_router)
    from shine.api_loras import router as loras_router

    app.include_router(loras_router)

    from shine.manual4.api.router import router as manual4_router
    from shine.mv import models as _mv_models  # noqa: F401 - register MV tables on Base.metadata
    from shine.mv.api import router as mv_router
    from shine.platform_projects import router as platform_router

    app.include_router(platform_router)
    app.include_router(manual4_router)
    app.include_router(mv_router)

    import re as _re

    _SEVEN_STAGE_PROJECT_SUBPATH = _re.compile(r"^/api/v1/projects/([^/]+)/.+$")

    @app.middleware("http")
    async def _cross_line_project_guard(request: Request, call_next):
        match = _SEVEN_STAGE_PROJECT_SUBPATH.match(request.url.path)
        if match:
            project_id = match.group(1)
            try:
                from shine.platform_projects import WORKFLOW_MANUAL4, WORKFLOW_MV, get_workflow_kind_if_known

                with app.state.session_factory() as db:
                    kind = get_workflow_kind_if_known(db, project_id)
                if kind in {WORKFLOW_MANUAL4, WORKFLOW_MV}:
                    from fastapi.responses import JSONResponse

                    return JSONResponse(
                        status_code=409,
                        content={
                            "detail": {
                                "code": "PROJECT_IS_MANUAL4_NOT_DIRECTOR7",
                                "message": "四阶 H3 自主制片项目禁止调用七阶业务接口。",
                                "project_id": project_id,
                                "workflow_kind": kind,
                            }
                        },
                    )
            except Exception:  # noqa: BLE001 - uninitialized DB is handled by the route itself
                pass
        return await call_next(request)

    @app.middleware("http")
    async def _loopback_only(request: Request, call_next):
        """Refuse non-loopback clients until the API has real authentication.

        The ordinary project API is unauthenticated, so it may only answer a
        client on this machine. Binding the socket to loopback is not enough:
        the application itself refuses a request that arrives from anywhere
        else. The in-process test transport has no peer address and is allowed.
        """
        if not settings.allow_non_loopback_api:
            client = request.client
            host = (client.host if client is not None else "") or ""
            if host and host != "testclient" and not is_loopback_peer(host):
                from fastapi.responses import JSONResponse

                return JSONResponse(
                    status_code=403,
                    content={"detail": "The Shine API only answers clients on this machine."},
                )
        return await call_next(request)

    @app.middleware("http")
    async def _api_token_guard(request: Request, call_next):
        """Require a Bearer token on all API routes whenever SHINE_API_TOKEN_SHA256 is set.

        Registered after ``_loopback_only`` so Starlette's LIFO middleware stack
        evaluates Bearer authentication first. Tunnel daemons (such as
        cloudflared on Colab) arrive over loopback, so this check applies
        regardless of client IP whenever configured.
        """
        expected = (settings.api_token_sha256 or "").strip().lower()
        if expected and request.method != "OPTIONS" and request.url.path != "/health":
            auth = (request.headers.get("authorization") or "").strip()
            token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else ""
            if not token or not hmac.compare_digest(digest, expected):
                from fastapi.responses import JSONResponse

                return JSONResponse(
                    status_code=401,
                    content={"detail": "Valid Bearer API token required."},
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return await call_next(request)

    @app.get("/health")
    def health(db: DBSession) -> dict[str, Any]:
        from shine.comfyops.runtime_configuration import runtime_report
        from shine.source_identity import source_identity
        runtime = runtime_report(db, settings)
        return {
            "status": "ok",
            "service": "shine-api",
            "render_provider": runtime['render_provider'],
            # Cheap configured-state flag; the live connection check lives in
            # /api/v1/system/status so health stays answerable without I/O.
            "h3_connected": False,
            "connection_probe": "not_run_use_system_status",
            # Which code this process actually runs (cached per process): the
            # launcher records the same fact at start and compares it before
            # reusing a live stack.
            "source_identity": source_identity(),
            **_schema_identity(db),
        }

    def _source_identity() -> dict[str, Any] | None:
        try:
            from shine.source_identity import source_identity

            return source_identity()
        except Exception:  # noqa: BLE001 - an unreadable identity stays unknown
            return None

    def _schema_identity(db) -> dict[str, str | bool | None]:
        """Which schema revision this database is at versus what this code expects.

        A stack that kept running old code, or a database that was never
        upgraded, otherwise looks healthy while the new routes 404 or a column
        is missing.  Unknown stays unknown: it is never reported as up to date.
        """
        from sqlalchemy import text as sql_text

        try:
            current = db.execute(sql_text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:  # noqa: BLE001 - a missing table is an answer, not a crash
            current = None
        head = _code_schema_head()
        return {
            "schema_revision": current,
            "schema_head": head,
            "schema_up_to_date": (current == head) if (current and head) else None,
        }

    def _h3_connected(effective) -> bool:
        """True only when the configured real renderer answers right now.

        The managed renderer is idle-stopped between shots by design, so this
        probe has to answer fast and once.  With the client's default retries it
        spent eight seconds on a stopped renderer, and the workbench then
        showed "production state unavailable" exactly while the machine was
        healthy and waiting for work.
        """
        if effective is None or effective.render_provider != "comfyui":
            return False
        try:
            from shine.comfy.client import ComfyUIClient

            client = ComfyUIClient(effective.comfyui_base_url, timeout_s=0.75, max_retries=0,
                                   trust_env=effective.allow_remote_comfyui)
            client.system_stats()
            return True
        except Exception:
            return False

    @app.get("/api/v1/system/status", response_model=SystemStatus)
    def system_status(db: DBSession) -> SystemStatus:
        runtime_error = None
        try:
            effective = resolve_runtime(db, settings)
        except HTTPException as exc:
            effective, runtime_error = None, str(exc.detail)
        now = utcnow()
        instances = db.scalars(select(WorkerInstance).order_by(WorkerInstance.started_at)).all()
        workers = [
            _worker_status(instance, now=now, offline_after=settings.worker_offline_after_seconds)
            for instance in instances
        ]
        pending = db.scalar(
            select(func.count(Job.id)).where(Job.status.in_(["PLANNED", "WAITING_ASSET", "READY", "QUEUED"]))
        )
        running = db.scalar(select(func.count(Job.id)).where(Job.status.in_(["SUBMITTING", "RUNNING", "QC_PENDING"])))
        failed = db.scalar(select(func.count(Job.id)).where(Job.status == "FAILED"))
        blocked = db.scalar(select(func.count(Job.id)).where(Job.status == "NEEDS_REVIEW"))
        # A dead worker's historical error is history: only a worker that is
        # still online (fresh heartbeat) may speak for the system right now.
        last_error = next(
            (worker.last_error for worker in reversed(workers) if worker.online and worker.last_error), None
        )
        worker_online = any(worker.online for worker in workers)
        h3_connected = _h3_connected(effective)
        from shine.production_mode import summarize_production_mode
        supervisor_port = None
        try:
            record = json.loads(
                (settings.data_dir / "run" / "supervisor.json").read_text(encoding="utf-8-sig"))
            supervisor_port = int(record["port"]) if record.get("port") else None
        except (OSError, ValueError, TypeError, KeyError):
            supervisor_port = None
        return SystemStatus(
            data_dir=str(settings.data_dir),
            supervisor_port=supervisor_port,
            source_identity=_source_identity(),
            worker_online=worker_online,
            mock_provider_available=True,
            h3_connected=h3_connected,
            render_mode=effective.render_provider if effective else 'unavailable',
            pending_jobs=pending or 0,
            running_jobs=running or 0,
            failed_jobs=failed or 0,
            blocked_jobs=blocked or 0,
            workers=workers,
            last_error=runtime_error or last_error,
            production_mode=summarize_production_mode(
                db, settings,
                effective=effective, runtime_error=runtime_error,
                worker_online=worker_online, renderer_online=h3_connected,
            ),
        )

    @app.get("/api/v1/workers", response_model=list[WorkerStatus])
    def list_workers(db: DBSession) -> list[WorkerStatus]:
        now = utcnow()
        return [
            _worker_status(instance, now=now, offline_after=settings.worker_offline_after_seconds)
            for instance in db.scalars(select(WorkerInstance).order_by(WorkerInstance.started_at)).all()
        ]

    @app.get("/api/v1/projects")
    def list_projects(db: DBSession) -> list[dict[str, Any]]:
        projects = db.scalars(select(Project).order_by(Project.created_at.desc())).all()
        return jsonable_encoder([_project_data(project) for project in projects])

    @app.post("/api/v1/projects", status_code=201)
    def create_project(body: CreateProject, db: DBSession) -> dict[str, Any]:
        project = create_project_record(
            db,
            title=body.title,
            description=body.description,
            language=body.language,
        )
        logger.info("project_created id=%s", project.id)
        return jsonable_encoder(_project_data(project))

    @app.get("/api/v1/projects/{project_id}")
    def get_project(project_id: str, db: DBSession) -> dict[str, Any]:
        return jsonable_encoder(_project_data(require_project(db, project_id)))

    @app.patch("/api/v1/projects/{project_id}/settings")
    def update_project_settings(project_id: str, body: ProjectSettings, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        updates = body.model_dump(exclude_unset=True, exclude_none=True)
        apply_project_settings(db, project, updates)
        return jsonable_encoder(_project_data(project))

    @app.post("/api/v1/projects/{project_id}/assets", status_code=201)
    async def upload_asset(
        project_id: str,
        db: DBSession,
        asset_kind: Annotated[str, Form()],
        file: Annotated[UploadFile, File()],
        role: Annotated[str | None, Form()] = None,
        entity_id: Annotated[str | None, Form()] = None,
        tags: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        project = require_project(db, project_id)
        filename, content, content_type = await read_verified_upload(file, asset_kind, settings.max_upload_bytes)
        asset = persist_upload(db, project, asset_kind, filename, content, content_type, role, entity_id, tags)
        db.commit()
        return jsonable_encoder(_asset_data(asset))

    def persist_upload(db, project, asset_kind, filename, content, content_type, role, entity_id, tags=None):
        digest = sha256_bytes(content)
        from shine.comfyops.models import CandidateAsset

        known_candidates = db.scalars(
            select(CandidateAsset).where(CandidateAsset.payload["content_sha256"].as_string() == digest)
        ).all()
        if any(
            c.project_id == project.id or c.payload.get("provenance", {}).get("is_mock", False)
            for c in known_candidates
        ):
            raise HTTPException(409, "CANDIDATE_REQUIRES_AUTHENTICATED_PROMOTION")
        duplicate = db.scalar(select(Asset).where(Asset.project_id == project.id, Asset.sha256 == digest))
        if duplicate:
            return duplicate
        media = probe_upload(asset_kind, content, content_type)
        from pathlib import Path as _Path

        from shine.media.artifacts import artifact_suffix
        from shine.media.output_layout import (
            ensure_storage_writable,
            output_root,
            store_project_asset,
        )
        from shine.media.output_names import readable_base

        ensure_storage_writable(db)
        base = entity_id or readable_base(filename, "素材")
        storage_key, _stored_name = store_project_asset(
            db, settings, project, content, digest,
            kind=asset_kind,
            base=base,
            extension=_Path(filename).suffix or artifact_suffix(content_type),
            root=output_root(db, settings, default=actual_asset_root),
        )
        asset = Asset(
            project_id=project.id,
            filename=filename,
            kind=asset_kind,
            content_type=content_type,
            sha256=digest,
            storage_path=storage_key,
            byte_size=len(content),
            role=validate_asset_role(role),
            entity_id=(entity_id or "").strip()[:80] or None,
            tags=validate_tags([part.strip() for part in (tags or "").split(",") if part.strip()]),
            duration_s=media.duration_s,
            width=media.width,
            height=media.height,
            approved=False,
            locked=False,
        )
        db.add(asset)
        db.flush()
        add_audit(
            db,
            "user",
            "ASSET_UPLOADED",
            "asset",
            asset.id,
            {
                "kind": asset.kind,
                "role": asset.role,
                "sha256": digest,
                "byte_size": len(content),
                "duration_s": media.duration_s,
            },
            project_id=project.id,
        )
        return asset

    @app.post("/api/v1/projects/{project_id}/material-preparation/requirements/{requirement_id}/upload",
              status_code=201)
    async def upload_requirement_master(
        project_id: str, requirement_id: str, db: DBSession, actor: Operator,
        file: Annotated[UploadFile, File()],
        expected_requirement_hash: Annotated[str, Form()],
    ) -> dict[str, Any]:
        from shine.api_preparation import locked
        from shine.comfyops.models import AssetRequirement
        from shine.comfyops.preproduction import current_material_plan
        from shine.materialprep.service import bind_material_master, retire_unused_masters

        filename, content, content_type = await read_verified_upload(file, "image", settings.max_upload_bytes)
        locked(db)
        project = require_project(db, project_id)
        plan = current_material_plan(db, project_id)
        requirement = db.get(AssetRequirement, requirement_id)
        if plan is None or requirement is None or requirement.project_id != project_id:
            raise HTTPException(404, "MATERIAL_REQUIREMENT_NOT_FOUND")
        if requirement.plan_id != plan.id:
            raise HTTPException(409, "MATERIAL_PLAN_STALE")
        payload = requirement.payload
        family, entity = payload.get("family"), payload.get("entity_id")
        if family not in {"character", "scene", "prop"} or not entity:
            raise HTTPException(422, "MATERIAL_REQUIREMENT_IS_NOT_AN_IMAGE")
        if payload.get("canonical_entity_id"):
            raise HTTPException(409, "请在合并后的主角色需求上传替换图片。")
        selected = db.get(Asset, payload.get("bound_asset_id")) if payload.get("bound_asset_id") else None
        if (selected and selected.approved and selected.locked
                and selected.sha256 == sha256_bytes(content)
                and not (selected.provenance or {}).get("candidate_id")
                and selected.role == family and selected.entity_id == entity):
            path = safe_asset_path(_asset_root(db), selected.storage_path)
            if not path.is_file() or sha256_bytes(path.read_bytes()) != selected.sha256:
                raise HTTPException(409, "ASSET_HASH_CHANGED")
            return jsonable_encoder(_asset_data(selected))
        if requirement.sha256 != expected_requirement_hash:
            raise HTTPException(409, "MATERIAL_REQUIREMENT_CHANGED")
        asset = persist_upload(db, project, "image", filename, content, content_type, family, entity)
        if asset.kind != "image" or asset.role != family or asset.entity_id != entity:
            raise HTTPException(409, "相同图片已经用于其他素材身份，请选择对应图片。")
        if asset.provenance:
            raise HTTPException(409, "该图片已有素材来源记录，请通过已有主素材入口选择。")
        path = safe_asset_path(_asset_root(db), asset.storage_path)
        if not path.is_file() or sha256_bytes(path.read_bytes()) != asset.sha256:
            raise HTTPException(409, "ASSET_HASH_CHANGED")
        asset.approved = asset.locked = True
        asset.approved_by = actor
        asset.approved_at = asset.locked_at = utcnow()
        bind_material_master(db, requirement, asset, actor)
        for alias in db.scalars(select(AssetRequirement).where(
            AssetRequirement.plan_id == plan.id,
            AssetRequirement.payload["family"].as_string() == family,
            AssetRequirement.payload["canonical_entity_id"].as_string() == entity,
        )):
            bind_material_master(db, alias, asset, actor)
        retire_unused_masters(db, plan, asset, actor, entities={entity})
        from shine.materialprep.service import bind_adopted_masters_to_shots
        bind_adopted_masters_to_shots(db, project_id, plan.id, actor)
        add_audit(db, actor, "UPLOADED_MATERIAL_APPROVED_AND_LOCKED", "asset", asset.id,
                  {"requirement_id": requirement_id, "sha256": asset.sha256}, project_id=project_id)
        db.commit()
        return jsonable_encoder(_asset_data(asset))

    @app.get("/api/v1/projects/{project_id}/assets")
    def list_assets(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        require_project(db, project_id)
        assets = db.scalars(select(Asset).where(Asset.project_id == project_id).order_by(Asset.created_at)).all()
        return jsonable_encoder([_asset_data(asset) for asset in assets])

    @app.get("/api/v1/assets/{asset_id}/media")
    def asset_media(asset_id: str, db: DBSession, view_sha256: str | None = None) -> FileResponse:
        """Serve this asset's original bytes, or its scoped, already indexed single-angle scene plate."""
        asset = db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")
        storage = asset.storage_path
        if view_sha256 is not None:
            from shine.asset_center.scene_sheet import find_scene_sheet_view_by_sha

            view = find_scene_sheet_view_by_sha(asset.provenance, view_sha256)
            if view is None:
                raise HTTPException(status_code=404, detail="Scene angle is not part of this asset")
            storage = view[1]["storage_path"]
        path = safe_asset_path(_asset_root(db), storage)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Asset file is missing on disk")
        return FileResponse(path, media_type=None if view_sha256 is not None else asset.content_type,
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/assets/{asset_id}/thumbnail")
    def asset_thumbnail(asset_id: str, request: Request, db: DBSession):
        from shine.media.thumbnails import thumbnail

        asset = db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(404, "Asset not found")
        return thumbnail(safe_asset_path(_asset_root(db), asset.storage_path), asset.sha256,
                         settings.ffmpeg_path, request.headers.get("if-none-match"))

    @app.patch("/api/v1/assets/{asset_id}/metadata")
    def update_asset_metadata(asset_id: str, body: AssetMetadataUpdate, db: DBSession) -> dict[str, Any]:
        asset = db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")
        if (asset.provenance or {}).get("candidate_id"):
            raise HTTPException(409, "PROMOTED_ASSET_IMMUTABLE_CREATE_NEW_VERSION")
        updates = body.model_dump(exclude_unset=True)
        if "role" in updates:
            asset.role = validate_asset_role(updates["role"])
        if "entity_id" in updates:
            asset.entity_id = (updates["entity_id"] or "").strip()[:80] or None
        if "tags" in updates and updates["tags"] is not None:
            asset.tags = validate_tags(updates["tags"])
        add_audit(
            db,
            "user",
            "ASSET_METADATA_UPDATED",
            "asset",
            asset.id,
            {"fields": sorted(updates)},
            project_id=asset.project_id,
        )
        db.commit()
        db.refresh(asset)
        return jsonable_encoder(_asset_data(asset))

    def decide_asset(asset_id, body, actor, db, *, locking=False):
        from shine.api_preparation import locked
        from shine.comfyops.assets import approve_master

        locked(db)
        asset = db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(404, "Asset not found")
        approve_master(db, app.state.settings, asset, actor, body, locking=locking, asset_root=_asset_root(db))
        db.commit()
        return jsonable_encoder(_asset_data(asset))

    @app.post("/api/v1/assets/{asset_id}/approve")
    def approve_asset(asset_id: str, body: Decision, actor: Operator, db: DBSession) -> dict[str, Any]:
        return decide_asset(asset_id, body, actor, db)

    @app.post("/api/v1/assets/{asset_id}/lock")
    def lock_asset(asset_id: str, body: Decision, actor: Operator, db: DBSession) -> dict[str, Any]:
        return decide_asset(asset_id, body, actor, db, locking=True)

    @app.put("/api/v1/projects/{project_id}/style/draft")
    def save_style_draft(project_id: str, body: StyleDraftUpdate, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        style = StyleBible.model_validate(body.model_dump(exclude={"director_style_action"}))
        update_style_draft(db, project, style, preserve_director_style=body.director_style_action == "preserve")
        db.commit()
        from shine.director_styles.service import binding_summary

        return {
            "project_id": project.id,
            "style_draft": project.style_draft,
            "director_style": binding_summary(project.director_style_draft),
            "frozen": False,
        }

    @app.post("/api/v1/projects/{project_id}/style/freeze", status_code=201)
    def freeze_project_style(
        project_id: str,
        request: Request,
        db: DBSession,
        body: StyleFreezeRequest | None = None,
    ) -> dict[str, Any]:
        from sqlalchemy import text

        from shine.api_operator import operator
        from shine.comfyops import approval
        from shine.comfyops.preproduction import current_plan

        require_project(db, project_id)
        protected = bool(current_plan(db, project_id)) or bool(body and body.grant_id)
        actor = "user"
        if protected:
            actor = operator(request, request.app.state.settings, request.headers.get("authorization", ""))
            if not body or not body.grant_id or not body.snapshot:
                raise HTTPException(409, "STYLE_APPROVAL_GRANT_REQUIRED")
            if body.expected_style is None:
                raise HTTPException(409, "STYLE_APPROVAL_CONTENT_REQUIRED")
        if protected or (body and body.expected_style is not None):
            # Compare the displayed content and consume its grant under the same
            # write lock as freezing. A grant alone only binds the server draft
            # at issuance, which may already differ from the approving page.
            db.rollback()
            db.execute(text("BEGIN IMMEDIATE"))
            project = require_project(db, project_id)
            if body and body.expected_style is not None:
                if project.style_draft != body.expected_style.model_dump(mode="json"):
                    raise HTTPException(409, "STYLE_APPROVAL_CONTENT_CHANGED")
        if protected:
            approval.consume(db, actor, "style_freeze", require_project(db, project_id), body.grant_id, body.snapshot)
        project = require_project(db, project_id)
        style, impact = freeze_style(db, project, approval_note=(body.approval_note if body else ""), actor=actor)
        db.commit()
        db.refresh(style)
        data = jsonable_encoder(_style_data(style))
        data["impact"] = jsonable_encoder(impact)
        return data

    @app.get("/api/v1/projects/{project_id}/styles")
    def list_styles(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        require_project(db, project_id)
        styles = db.scalars(
            select(StyleVersion).where(StyleVersion.project_id == project_id).order_by(StyleVersion.version)
        ).all()
        return jsonable_encoder([_style_data(style) for style in styles])

    @app.get("/api/v1/projects/{project_id}/terminology")
    def list_terminology(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        """Every revision of the script's terminology, newest first."""
        require_project(db, project_id)
        rows = db.scalars(
            select(ProjectTerminology)
            .where(ProjectTerminology.project_id == project_id)
            .order_by(ProjectTerminology.revision.desc())
        ).all()
        return jsonable_encoder([_terminology_data(row) for row in rows])

    @app.post("/api/v1/projects/{project_id}/terminology")
    def create_terminology(project_id: str, body: TerminologyBody, db: DBSession) -> dict[str, Any]:
        """Store a new revision of the script's terminology.

        The table is handed to the ASR model before it transcribes, so a proper
        name is read with the characters the script uses.  It never rewrites a
        transcript, and an earlier revision is never changed.
        """
        from shine.services import save_project_terminology

        project = require_project(db, project_id)
        # parse_table 只认 dict：请求体里的词条是 Pydantic 模型，
        # 直接传过去会让每一行都被判成非法行（TERMINOLOGY_ROW_INVALID），
        # 于是界面上的「保存人名对照表」必然 422，ASR 的专名提示永远拿不到词条。
        row = save_project_terminology(
            db, project, terms=[term.model_dump() for term in body.terms],
            notes=body.notes, created_by=body.created_by or "operator",
            source=body.source or "human",
        )
        add_audit(db, body.created_by or "operator", "PROJECT_TERMINOLOGY_SAVED", "project_terminology",
                  row.id, {"revision": row.revision, "terms": len(row.terms or [])}, project_id=project_id)
        db.commit()
        db.refresh(row)
        return jsonable_encoder(_terminology_data(row))

    @app.get("/api/v1/projects/{project_id}/style/impact")
    def style_impact(project_id: str, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        if not project.frozen_style_version_id:
            raise HTTPException(status_code=409, detail="No frozen style version exists")
        shots = db.scalars(select(Shot).where(Shot.project_id == project_id)).all()
        jobs = db.scalars(
            select(Job).where(
                Job.project_id == project_id,
                Job.style_version_id != project.frozen_style_version_id,
            )
        ).all()
        return {
            "current_style_version_id": project.frozen_style_version_id,
            "superseded_shot_ids": sorted(
                shot.id for shot in shots if shot.spec.get("style_version_id") != project.frozen_style_version_id
            ),
            "unstarted_superseded_job_ids": sorted(
                job.id for job in jobs if job.status in {"PLANNED", "READY", "QUEUED", "WAITING_ASSET"}
            ),
        }

    @app.post("/api/v1/projects/{project_id}/shots", status_code=201)
    def create_shot(project_id: str, body: CreateShot, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        shot = create_shot_record(
            db,
            project,
            name=body.name.strip() or "未命名镜头",
            spec=body.spec,
            bindings=body.bindings or None,
        )
        db.commit()
        db.refresh(shot)
        return jsonable_encoder(_shot_data(db, shot))

    @app.get("/api/v1/projects/{project_id}/shots")
    def list_shots(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        require_project(db, project_id)
        shots = db.scalars(select(Shot).where(Shot.project_id == project_id)
                           .order_by(Shot.created_at, Shot.name)).all()
        return jsonable_encoder([_shot_data(db, shot) for shot in shots])

    @app.post("/api/v1/shots/{shot_id}/revise")
    def revise_shot(shot_id: str, body: ShotSpec, db: DBSession) -> dict[str, Any]:
        shot = db.get(Shot, shot_id)
        if not shot:
            raise HTTPException(status_code=404, detail="Shot not found")
        project = require_project(db, shot.project_id)
        result = revise_shot_record(db, project, shot, spec=body)
        db.commit()
        return jsonable_encoder(result)

    @app.get("/api/v1/shots/{shot_id}/bindings")
    def get_bindings(shot_id: str, db: DBSession) -> list[dict[str, Any]]:
        shot = db.get(Shot, shot_id)
        if not shot:
            raise HTTPException(status_code=404, detail="Shot not found")
        return jsonable_encoder(_shot_data(db, shot)["bindings"])

    @app.put("/api/v1/shots/{shot_id}/bindings")
    def replace_bindings(shot_id: str, body: ReplaceBindings, actor: Operator,
                         db: DBSession) -> list[dict[str, Any]]:
        shot = db.get(Shot, shot_id)
        if not shot:
            raise HTTPException(status_code=404, detail="Shot not found")
        project = require_project(db, shot.project_id)
        # This is the compatible binding entry: it stays a pure replacement so a
        # proven pre-submit recovery can repair a mapping without invalidating
        # the shot.  The explicit adoption route (asset center) is the action
        # that always creates a new revision.  A confirmed package is still
        # protected: readiness compares the frozen reference set with the live
        # bindings and refuses to start on any drift.
        set_shot_bindings(db, project, shot, body.bindings, actor=actor)
        db.commit()
        db.refresh(shot)
        return jsonable_encoder(_shot_data(db, shot)["bindings"])

    def _ordered_shots(db: Session, project_id: str) -> list[Shot]:
        """The project's shots in story order.

        Storyboard materialisation writes a whole plan in one transaction, so
        `created_at` ties are the normal case, not the exception.  The name is
        the tiebreaker (`b01`, `b02` ...), which keeps "the shot before it"
        stable instead of letting the database's row order decide the cut.
        """
        rows = list(db.scalars(select(Shot).where(Shot.project_id == project_id)))
        return sorted(rows, key=lambda row: (row.created_at, row.name))

    @app.post("/api/v1/shots/{shot_id}/continuity")
    def set_shot_continuity(shot_id: str, body: ShotContinuityInput, actor: Operator,
                            db: DBSession) -> dict[str, Any]:
        """Decide whether this shot continues the one before it.

        The declaration is the switch between two shots, not a rewrite of a
        shot's content: a take that already passed stays valid, because what
        changes is what the *next* shot is handed when it starts.  No revision
        is bumped for that reason - the shots in a cut keep their identities.
        """
        shot = db.get(Shot, shot_id)
        if not shot:
            raise HTTPException(status_code=404, detail="Shot not found")
        require_project(db, shot.project_id)
        ordered = _ordered_shots(db, shot.project_id)
        position = next((index for index, row in enumerate(ordered) if row.id == shot.id), 0)
        declared = body.previous_shot_id
        if declared is not None:
            earlier_ids = {row.id for row in ordered[:position]}
            if declared not in earlier_ids:
                raise HTTPException(status_code=422, detail={
                    "code": "SHOT_CONTINUITY_PREDECESSOR_NOT_EARLIER",
                    "message": "承接的镜头必须排在这一镜之前。",
                })
        predecessor = declared if declared is not None else (ordered[position - 1].id if position else None)
        apply_shot_continuity(db, shot, body.mode, body.reference_start_s,
                          body.reference_end_s, body.notes, actor,
                          predecessor=predecessor)
        db.commit()
        db.refresh(shot)
        return jsonable_encoder(_shot_data(db, shot))

    @app.post("/api/v1/projects/{project_id}/shots/continuity")
    def set_shots_continuity(project_id: str, body: ShotContinuityBulkInput, actor: Operator,
                             db: DBSession) -> dict[str, Any]:
        """Apply one boundary decision to a selected range in a single write."""
        project = require_project(db, project_id)
        full_order = _ordered_shots(db, project.id)
        index_of = {shot.id: position for position, shot in enumerate(full_order)}
        wanted = set(body.shot_ids)
        ordered = [shot for shot in full_order if shot.id in wanted]
        if not ordered:
            raise HTTPException(status_code=404, detail="No such shot in this project")
        targets = ordered[1:] if body.skip_first and len(ordered) > 1 else ordered
        changed, unchanged = [], []
        for shot in targets:
            position = index_of[shot.id]
            predecessor = full_order[position - 1].id if position else None
            if apply_shot_continuity(db, shot, body.mode, None, None, "", actor,
                                 predecessor=predecessor):
                changed.append(shot.id)
            else:
                unchanged.append(shot.id)
        skipped = [shot.id for shot in ordered if shot not in targets]
        db.commit()
        return {
            "mode": body.mode,
            "updated": changed,
            "unchanged": unchanged,
            "skipped_first": skipped,
            "shots": jsonable_encoder([_shot_data(db, shot) for shot in ordered]),
        }

    @app.post("/api/v1/shots/{shot_id}/compile")
    def compile_shot_prompt(shot_id: str, db: DBSession) -> dict[str, Any]:
        shot = db.get(Shot, shot_id)
        if not shot:
            raise HTTPException(status_code=404, detail="Shot not found")
        project = require_project(db, shot.project_id)
        preview = CreateJob(shot_id=shot.id)
        request, _assets, compiler_meta = make_render_request(
            db, project, shot, preview, enforce_rulepack=False,
        )
        from shine.director.prompt_revisions import derive_shot_inspection

        db.rollback()
        return {
            "shot_id": shot.id,
            "shot_revision": shot.revision,
            "mode": request.generation_mode.value,
            "compiled_prompt": request.compiled_prompt,
            "sections": request.compiled_prompt_sections,
            "prompt_sha256": request.prompt_sha256,
            "compiler_version": request.compiler_version,
            "rule_version": request.rule_version,
            "labels": compiler_meta.get("labels", {}),
            "warnings": compiler_meta.get("warnings", []),
            "rule_validation": compiler_meta.get("rule_validation"),
            "reference_manifest": jsonable_encoder(request.reference_manifest),
            "style_version_id": request.style_version_id,
            "style_hash": request.style_hash,
            "inspection": derive_shot_inspection(
                request.shot_spec,
                request.reference_manifest,
                compiled_prompt=request.compiled_prompt or "",
                sections=request.compiled_prompt_sections,
                prompt_sha256=request.prompt_sha256,
                compiler_version=request.compiler_version,
            ),
        }

    @app.post("/api/v1/projects/{project_id}/jobs", status_code=201)
    def create_job(project_id: str, body: CreateJob, request: Request, db: DBSession) -> dict[str, Any]:
        from shine.api_preparation import locked

        locked(db)
        project = require_project(db, project_id)
        shot = require_shot(db, project_id, body.shot_id)
        job, compiler_meta = create_render_job(
            db, project, shot, body,
            settings=resolve_runtime(db, request.app.state.settings),
            offline=request.app.state.settings.offline_simulation,
        )
        db.commit()
        db.refresh(job)
        data = jsonable_encoder(_job_data(db, job))
        # Compile-time advisory warnings (e.g. a declared transfer family the
        # request does not bind) ride along on the job payload: they are hints
        # for the user, never a refusal.
        data["warnings"] = compiler_meta.get("warnings", [])
        # A repeated submission is the same receipt, not a second render.  The
        # flag lets the workbench scroll to the job it already queued.
        data["replayed"] = bool(compiler_meta.get("replayed"))
        logger.info(
            "job_created id=%s project_id=%s provider=%s status=%s",
            job.id,
            project_id,
            job.provider,
            job.status,
        )
        return data

    @app.get("/api/v1/projects/{project_id}/jobs")
    def list_jobs(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        require_project(db, project_id)
        jobs = db.scalars(select(Job).where(Job.project_id == project_id).order_by(Job.created_at.desc())).all()
        return jsonable_encoder([_job_data(db, job) for job in jobs])

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: str, db: DBSession) -> dict[str, Any]:
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return jsonable_encoder(_job_data(db, job, include_prompt=True))

    def _produced_artifact(job_id: str, db: DBSession) -> MediaArtifact:
        """The media this job really produced, and nothing else."""
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        artifact = db.get(MediaArtifact, job.artifact_id) if job.artifact_id else None
        if not artifact or artifact.job_id != job.id:
            raise HTTPException(status_code=404, detail="This job has no produced media yet")
        if artifact.deleted_at is not None:
            raise HTTPException(status_code=404, detail="This video was deleted from the local library")
        return artifact

    @app.get("/api/v1/jobs/{job_id}/media")
    def job_media(job_id: str, request: Request, db: DBSession):
        """Serve one produced shot so the workbench can preview it.

        The segments grid needs the real bytes of a produced shot.  The operator
        route only answers an operator request, so the workbench had no way to
        play a shot at all.  The bytes are this job's own artifact and are
        checked against the registered digest before they are served.  The
        check is cached by file identity and the digest is an ETag, so a player's
        many Range requests neither re-read the whole file nor re-download it.
        """
        from shine.media.integrity import media_etag, not_modified, verify_media_file

        artifact = _produced_artifact(job_id, db)
        path = safe_asset_path(_asset_root(db), artifact.storage_path)
        verify_media_file(path, artifact.sha256, artifact.byte_size,
                          missing_detail="Artifact file is missing on disk")
        etag = media_etag(artifact.sha256)
        # A retake adoption can swap the file behind this URL, so the browser
        # must revalidate (cheap 304) instead of caching immutably.
        headers = {"Cache-Control": "private, no-cache", "ETag": etag}
        if not_modified(request, etag):
            return Response(status_code=304, headers=headers)
        return FileResponse(path, media_type=artifact.content_type, headers=headers)

    @app.get("/api/v1/jobs/{job_id}/thumbnail")
    def job_thumbnail(job_id: str, request: Request, db: DBSession):
        """A poster frame of a produced shot, so the preview grid is visual."""
        from shine.media.thumbnails import thumbnail

        artifact = _produced_artifact(job_id, db)
        return thumbnail(safe_asset_path(_asset_root(db), artifact.storage_path), artifact.sha256,
                         settings.ffmpeg_path, request.headers.get("if-none-match"), seek_s=1.0)

    @app.post("/api/v1/projects/{project_id}/production-series", status_code=201)
    def create_production_series(
        project_id: str, body: CreateProductionSeries, request: Request, db: DBSession
    ) -> dict[str, Any]:
        """Queue one ordered, unattended real-H3 production run.

        The resident Worker claims the series and drives every shot of it
        behind one managed renderer.  The person in the browser never has to
        run a command for the run to continue.
        """
        from shine.api_preparation import locked

        locked(db)
        project = require_project(db, project_id)
        from shine.schemas import is_real_render_provider

        if not is_real_render_provider(body.provider):
            raise HTTPException(422, "A production series needs a real H3 provider")
        shots = [require_shot(db, project_id, shot_id) for shot_id in body.shot_ids]
        return _create_production_series(
            project, body, request, db, shots)


    def _create_production_series(project, body, request, db, shots):
        """The transaction body: bindings and series commit together.

        The one-click entry sends the references it intends to bind with the start
        request.  They are written here, in the same transaction, and a refusal
        from the profile gate, the asset check or the series itself rolls all of
        them back - the workbench never leaves a half-applied binding plan (J08).
        """
        from shine.comfyops.production_series import create_series, series_public, series_request_receipt_key
        from shine.services import (
            apply_missing_character_bindings,
            bindings_unchanged,
            set_shot_bindings,
            shot_static_blockers,
        )

        try:
            if body.fill_missing_character_bindings and body.request_key:
                receipt = db.get(AppSetting, series_request_receipt_key(project.id, body.shot_ids, body.request_key))
                if receipt is not None:
                    existing = db.get(ProductionSeries, (receipt.value or {}).get("series_id"))
                    if existing is not None:
                        return jsonable_encoder(series_public(db, existing))
            # The snapshot the person acted on must still be the current one:
            # another tab may have changed a shot since the workbench showed
            # it, and a start request never shoots what it did not show.
            if body.expected_shot_revisions:
                drifted = [
                    shot.id for shot in shots
                    if shot.id in body.expected_shot_revisions
                    and body.expected_shot_revisions[shot.id] != shot.revision
                ]
                if drifted:
                    raise HTTPException(409, {
                        "code": "SHOT_REVISION_CHANGED",
                        "message": "这些镜头在你看到之后被改过；请刷新后重新开拍",
                        "shot_ids": drifted,
                    })
            if body.bindings:
                by_id = {shot.id: shot for shot in shots}
                for shot_id, planned in body.bindings.items():
                    shot = by_id.get(shot_id)
                    if shot is None:
                        raise HTTPException(422, "PRODUCTION_SERIES_BINDING_SHOT_NOT_FOUND")
                    if bindings_unchanged(shot, planned):
                        # The person did not change this shot: the start
                        # request does not rewrite what it already carries.
                        continue
                    set_shot_bindings(db, project, shot, planned, actor="user")
                db.flush()
            if body.fill_missing_character_bindings:
                apply_missing_character_bindings(db, project, shots, actor="user")
            job_body = CreateJob(
                shot_id=shots[0].id,
                mock_scenario=body.mock_scenario,
                provider=body.provider,
                generation_mode=body.generation_mode,
                workflow_profile_id=body.workflow_profile_id,
                strategy=body.strategy,
                self_review_scope=body.self_review_scope,
                basic_review_resolution=body.basic_review_resolution,
                output=body.output,
                request_key=body.request_key,
            )
            # Every shot of the batch is judged, not only the first one: a
            # second shot that names a character without a subject reference,
            # a reference the workflow has no slot for, or a shot whose
            # revision moved is refused by name before anything is queued.
            # The refusal keeps the shots that can run, so the person can
            # start those directly instead of losing the whole project.
            blocked: list[dict[str, Any]] = []
            asset_root = _asset_root(db)
            for shot in shots:
                blocked.extend(shot_static_blockers(db, project, shot, body=job_body, asset_root=asset_root))
            if blocked:
                blocked_ids = {str(row.get("shot_id")) for row in blocked}
                raise HTTPException(422, {
                    "code": "PRODUCTION_SERIES_SHOT_NOT_EXECUTABLE",
                    "message": "这一批里有镜头按当前生成方案无法执行；可以先开拍其余镜头",
                    "blocked": blocked,
                    "runnable_shot_ids": [shot.id for shot in shots if shot.id not in blocked_ids],
                })
            series, job = create_series(
                db, project, shots, body=job_body,
                settings=resolve_runtime(db, request.app.state.settings),
                offline=request.app.state.settings.offline_simulation,
            )
            if body.edit_intent_artifact_id:
                artifact = db.get(AgentArtifact, body.edit_intent_artifact_id)
                if (
                    not artifact
                    or artifact.project_id != project.id
                    or artifact.kind != "EditIntentPlan"
                    or artifact.stale
                ):
                    db.rollback()
                    raise HTTPException(
                        422, "EDIT_INTENT_ARTIFACT_INVALID"
                    )
                series.edit_intent_artifact_id = artifact.id
                add_audit(
                    db, "user", "SERIES_EDIT_INTENT_BOUND", "production_series", series.id,
                    {"artifact_id": artifact.id, "sha256": artifact.sha256},
                    project_id=project.id,
                )
            add_audit(
                db, "user", "PRODUCTION_SERIES_CREATED", "production_series", series.id,
                {"shot_count": len(shots), "first_job_id": job.id if job else None,
                 "deferred_first_shot": job is None,
                 "workflow_profile_id": series.workflow_profile_id},
                project_id=project.id,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        db.refresh(series)
        return jsonable_encoder(series_public(db, series))

    @app.get("/api/v1/projects/{project_id}/production-series")
    def list_production_series(project_id: str, db: DBSession) -> list[dict[str, Any]]:
        from shine.comfyops.production_series import series_public

        require_project(db, project_id)
        rows = db.scalars(
            select(ProductionSeries)
            .where(ProductionSeries.project_id == project_id)
            .order_by(ProductionSeries.created_at.desc())
        ).all()
        return jsonable_encoder([series_public(db, row) for row in rows])

    @app.get("/api/v1/production-series/{series_id}")
    def get_production_series(series_id: str, db: DBSession) -> dict[str, Any]:
        from shine.comfyops.production_series import series_public

        series = db.get(ProductionSeries, series_id)
        if not series:
            raise HTTPException(status_code=404, detail="Production series not found")
        return jsonable_encoder(series_public(db, series))

    @app.post("/api/v1/production-series/{series_id}/cancel")
    def cancel_production_series(series_id: str, actor: Operator, db: DBSession) -> dict[str, Any]:
        from shine.comfyops.production_series import cancel_series_in_session, series_public

        series = db.get(ProductionSeries, series_id)
        if not series:
            raise HTTPException(status_code=404, detail="Production series not found")
        cancel_series_in_session(db, series_id, actor=actor)
        add_audit(db, actor, "PRODUCTION_SERIES_CANCELLED", "production_series", series_id,
                  {}, project_id=series.project_id)
        db.commit()
        db.refresh(series)
        return jsonable_encoder(series_public(db, series))

    @app.post("/api/v1/production-series/{series_id}/pause")
    def pause_production_series(series_id: str, db: DBSession) -> dict[str, Any]:
        from shine.comfyops.production_series import series_public

        series = db.get(ProductionSeries, series_id)
        if not series:
            raise HTTPException(status_code=404, detail="Production series not found")
        if series.status not in {"QUEUED", "RUNNING"}:
            raise HTTPException(409, "This production series cannot be paused")
        series.status = "PAUSE_REQUESTED" if series.status == "RUNNING" else "PAUSED"
        series.state_version += 1
        add_audit(db, "user", "PRODUCTION_SERIES_PAUSED", "production_series", series_id,
                  {}, project_id=series.project_id)
        db.commit()
        db.refresh(series)
        return jsonable_encoder(series_public(db, series))

    @app.post("/api/v1/production-series/{series_id}/resume")
    def resume_production_series(series_id: str, db: DBSession) -> dict[str, Any]:
        from shine.comfyops.production_series import resume_series_in_session, series_public

        resume_series_in_session(db, series_id, actor="user")
        db.commit()
        series = db.get(ProductionSeries, series_id)
        db.refresh(series)
        return jsonable_encoder(series_public(db, series))

    @app.post("/api/v1/jobs/{job_id}/pause")
    def pause_job(job_id: str, db: DBSession) -> dict[str, Any]:
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.status not in {"PLANNED", "READY", "QUEUED"}:
            raise HTTPException(status_code=409, detail="Only unsubmitted jobs can be paused")
        job.paused = True
        add_audit(db, "user", "JOB_PAUSED", "job", job.id, project_id=job.project_id)
        db.commit()
        return jsonable_encoder(_job_data(db, job))

    @app.post("/api/v1/jobs/{job_id}/resume")
    def resume_job(job_id: str, db: DBSession) -> dict[str, Any]:
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.stale or job.status not in {"PLANNED", "READY", "QUEUED"}:
            raise HTTPException(status_code=409, detail="This job cannot be resumed")
        job.paused = False
        add_audit(db, "user", "JOB_RESUMED", "job", job.id, project_id=job.project_id)
        db.commit()
        return jsonable_encoder(_job_data(db, job))

    @app.post("/api/v1/jobs/{job_id}/repair")
    def repair_job(job_id: str, plan: RepairPlan, db: DBSession, mock_scenario: str = "success") -> dict[str, Any]:
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.status != "REPAIR_PENDING":
            raise HTTPException(status_code=409, detail="A failed attempt must be diagnosed before repair")
        if plan.human_review_required or plan.action.value == "wait_for_human":
            job.last_repair_plan = plan.model_dump(mode="json")
            transition(job, "NEEDS_REVIEW")
            job.failure_code = "HUMAN_REVIEW_REQUIRED"
            db.add(
                RepairRecord(
                    job_id=job.id,
                    attempt_id=None,
                    action=plan.action.value,
                    root_cause=plan.root_cause,
                    changes=list(plan.changes),
                    outcome="escalated",
                )
            )
            add_audit(
                db,
                "user",
                "REPAIR_ESCALATED",
                "job",
                job.id,
                {"action": plan.action.value, "category": plan.error_category},
                project_id=job.project_id,
            )
            db.commit()
            return jsonable_encoder(_job_data(db, job))
        if job.semantic_retries >= min(job.max_semantic_retries, plan.max_additional_attempts):
            raise HTTPException(status_code=409, detail="Semantic repair budget is exhausted")
        if mock_scenario not in {"success", "delay", "fail", "uncertain", "duplicate"}:
            raise HTTPException(status_code=422, detail="Unknown mock scenario")
        job.semantic_retries += 1
        job.last_repair_plan = plan.model_dump(mode="json")
        job.mock_scenario = mock_scenario
        job.failure_code = None
        transition(job, "READY")
        transition(job, "QUEUED")
        db.add(
            RepairRecord(
                job_id=job.id,
                attempt_id=None,
                action=plan.action.value,
                root_cause=plan.root_cause,
                changes=list(plan.changes),
                outcome="manual_queued",
            )
        )
        add_audit(
            db,
            "user",
            "MOCK_REPAIR_QUEUED",
            "job",
            job.id,
            {"semantic_retry": job.semantic_retries, "action": plan.action.value},
            project_id=job.project_id,
        )
        db.commit()
        return jsonable_encoder(_job_data(db, job))

    @app.post("/api/v1/jobs/{job_id}/repair/suggest")
    def suggest_repair(job_id: str, db: DBSession) -> dict[str, Any]:
        job = db.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        report = db.scalar(select(QCReport).where(QCReport.job_id == job.id).order_by(QCReport.created_at.desc()))
        hard_failures: list[HardFailure] = []
        result = "needs_review"
        confidence = 0.5
        if report:
            raw = report.report or {}
            hard_failures = [HardFailure.model_validate(item) for item in raw.get("hard_failures", [])][:20]
            result = report.result
            confidence = float(raw.get("review_confidence", 0.5))
        fused = FusedQCResult(
            result=result,
            hard_failures=hard_failures,
            review_confidence=confidence,
            human_review_required=result != "passed",
            is_mock=bool(report.is_mock) if report else True,
            coverage={},
        )
        project = require_project(db, job.project_id)
        decision = RepairEngine().plan(
            fused,
            retries_left=max(0, job.max_semantic_retries - job.semantic_retries),
            auto_repair_enabled=project.auto_repair_enabled,
        )
        add_audit(
            db,
            "agent",
            "REPAIR_PLAN_SUGGESTED",
            "job",
            job.id,
            {"action": decision.plan.action.value, "category": decision.error_category},
            project_id=job.project_id,
        )
        db.commit()
        return jsonable_encoder(
            {
                "job_id": job.id,
                "plan": decision.plan.model_dump(mode="json"),
                "auto_apply": decision.auto_apply,
                "error_category": decision.error_category,
            }
        )

    @app.get("/api/v1/jobs/{job_id}/qc")
    def get_job_qc(job_id: str, db: DBSession) -> list[dict[str, Any]]:
        if not db.get(Job, job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        reports = db.scalars(select(QCReport).where(QCReport.job_id == job_id).order_by(QCReport.created_at)).all()
        return jsonable_encoder(
            [
                {
                    "id": report.id,
                    "job_id": report.job_id,
                    "attempt_id": report.attempt_id,
                    "artifact_id": report.artifact_id,
                    "result": report.result,
                    "is_mock": report.is_mock,
                    "reviewer": report.reviewer,
                    "report": report.report,
                    "created_at": report.created_at,
                }
                for report in reports
            ]
        )

    @app.get("/api/v1/jobs/{job_id}/artifacts")
    def list_job_artifacts(job_id: str, db: DBSession) -> list[dict[str, Any]]:
        if not db.get(Job, job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        rows = db.scalars(select(MediaArtifact).where(MediaArtifact.job_id == job_id)).all()
        return jsonable_encoder(
            [
                {
                    "id": row.id,
                    "job_id": row.job_id,
                    "artifact_kind": row.artifact_kind,
                    "sha256": row.sha256,
                    "byte_size": row.byte_size,
                    "content_type": row.content_type,
                    "is_mock": row.is_mock,
                    "created_at": row.created_at,
                }
                for row in rows
            ]
        )

    @app.post("/api/v1/artifacts/{artifact_id}/technical-qc")
    def run_artifact_technical_qc(artifact_id: str, db: DBSession) -> dict[str, Any]:
        artifact = db.get(MediaArtifact, artifact_id)
        if not artifact:
            raise HTTPException(status_code=404, detail="Artifact not found")
        if not artifact.job_id:
            raise HTTPException(status_code=409, detail="Artifact is not attached to a job")
        job = db.get(Job, artifact.job_id)
        if not job:
            raise HTTPException(status_code=409, detail="Artifact job no longer exists")
        attempt = db.get(JobAttempt, artifact.attempt_id) if artifact.attempt_id else None
        if attempt is None:
            raise HTTPException(status_code=409, detail="Artifact has no attempt record for QC")
        path = safe_asset_path(_asset_root(db), artifact.storage_path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Artifact file is missing on disk")
        spec = ShotSpec.model_validate(job.request.get("shot_spec", {}))
        result = TechnicalQC(ffprobe_path=settings.ffprobe_path, ffmpeg_path=settings.ffmpeg_path).check(
            path,
            expectations=TechnicalExpectations(
                duration_s=request_duration(job),
                expect_audio=bool(spec.dialogue),
            ),
        )
        db.add(
            QCReport(
                job_id=job.id,
                attempt_id=attempt.id,
                artifact_id=artifact.id,
                result=result.result,
                is_mock=False,
                reviewer="technical-qc",
                report=result.model_dump(mode="json"),
            )
        )
        job.last_qc_result = result.result
        add_audit(
            db,
            "user",
            "TECHNICAL_QC_RUN",
            "job",
            job.id,
            {"artifact_id": artifact.id, "result": result.result, "tool": result.tool},
            project_id=job.project_id,
        )
        db.commit()
        return jsonable_encoder(result.model_dump(mode="json"))

    @app.get("/api/v1/projects/{project_id}/quality-policy")
    def get_quality_policy(project_id: str, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        return {
            "project_id": project.id,
            "policy": QualityPolicy.from_dict(project.quality_policy).to_dict(),
            "configured": project.quality_policy is not None,
        }

    @app.put("/api/v1/projects/{project_id}/quality-policy")
    def update_quality_policy(project_id: str, body: QualityPolicyUpdate, db: DBSession) -> dict[str, Any]:
        project = require_project(db, project_id)
        payload = body.model_dump()
        if not payload.get("priority_thresholds"):
            payload["priority_thresholds"] = dict(DEFAULT_PRIORITY_THRESHOLDS)
        if not payload.get("hard_rules"):
            payload["hard_rules"] = list(HARD_RULES)
        project.quality_policy = payload
        add_audit(
            db,
            "user",
            "QUALITY_POLICY_UPDATED",
            "project",
            project.id,
            {
                "require_semantic_review": payload["require_semantic_review"],
                "require_audio_review": payload["require_audio_review"],
                "require_style_review": payload["require_style_review"],
                "min_confidence": payload["min_confidence"],
                "accept_mock_review": payload["accept_mock_review"],
                "allow_unverified_technical": payload["allow_unverified_technical"],
                "priority_thresholds": payload["priority_thresholds"],
            },
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
        return {
            "project_id": project.id,
            "policy": QualityPolicy.from_dict(project.quality_policy).to_dict(),
            "configured": True,
        }

    @app.get("/api/v1/jobs/{job_id}/quality-gates")
    def get_job_quality_gates(job_id: str, db: DBSession) -> list[dict[str, Any]]:
        if not db.get(Job, job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        rows = db.scalars(
            select(QualityGate)
            .where(QualityGate.job_id == job_id)
            .order_by(QualityGate.created_at, literal_column("quality_gates.rowid"))
        ).all()
        return jsonable_encoder(
            [
                {
                    "id": row.id,
                    "job_id": row.job_id,
                    "attempt_id": row.attempt_id,
                    "artifact_id": row.artifact_id,
                    "gate_name": row.gate_name,
                    "status": row.status,
                    "required": row.required,
                    "is_mock": row.is_mock,
                    "model": row.model,
                    "confidence": row.confidence,
                    "error_code": row.error_code,
                    "coverage": row.coverage,
                    "evidence": row.evidence,
                    "created_at": row.created_at,
                }
                for row in rows
            ]
        )

    @app.get("/api/v1/projects/{project_id}/events", response_model=AuditPage)
    def list_events(
        project_id: str,
        db: DBSession,
        entity_type: str | None = Query(default=None, max_length=32),
        entity_id: str | None = Query(default=None, max_length=36),
        event_type: str | None = Query(default=None, max_length=64),
        actor: str | None = Query(default=None, max_length=32),
        since: Annotated[datetime | None, Query()] = None,
        until: Annotated[datetime | None, Query()] = None,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> AuditPage:
        require_project(db, project_id)
        filters = [AuditEvent.project_id == project_id]
        if entity_type:
            filters.append(AuditEvent.entity_type == entity_type)
        if entity_id:
            filters.append(AuditEvent.entity_id == entity_id)
        if event_type:
            filters.append(AuditEvent.event_type == event_type)
        if actor:
            filters.append(AuditEvent.actor == actor)
        if since:
            filters.append(AuditEvent.created_at >= _naive_utc(since))
        if until:
            filters.append(AuditEvent.created_at <= _naive_utc(until))
        total = db.scalar(select(func.count(AuditEvent.id)).where(*filters)) or 0
        rows = db.scalars(
            select(AuditEvent)
            .where(*filters)
            .order_by(AuditEvent.created_at.desc(), literal_column("audit_events.rowid").desc())
            .offset(offset)
            .limit(limit)
        ).all()
        return AuditPage(
            items=[
                AuditEventItem(
                    id=row.id,
                    project_id=row.project_id,
                    actor=row.actor,
                    event_type=row.event_type,
                    entity_type=row.entity_type,
                    entity_id=row.entity_id,
                    entity_label=_audit_entity_label(db, row.entity_type, row.entity_id),
                    payload=row.payload,
                    created_at=row.created_at,
                )
                for row in rows
            ],
            total=total,
            limit=limit,
            offset=offset,
        )

    return app


def request_duration(job: Job) -> float | None:
    value = job.request.get("expected_duration_s")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


app = create_app()
