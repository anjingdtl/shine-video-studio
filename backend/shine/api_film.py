from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import Field, ValidationError
from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from shine.agents import character_binding, continuity_engine, scene_director
from shine.agents.editorial_timing import editorial_timing_preview
from shine.agents.execution import UNKNOWN_CODES
from shine.agents.film import (
    FilmAgentDispatcher,
    _effective_narrative_policy,
    asset_context,
    load_inputs,
    material_request_issues,
)
from shine.agents.film_contracts import CameraPlan, FilmAgentRegistry, FilmRunRequest, StyleInputWire, StyleProposal
from shine.api_common import DBSession, llm_gateway
from shine.api_operator import Operator
from shine.asset_identity import resolve_character_asset, split_character_names
from shine.h3.compiler import non_vocal_ambience_text
from shine.h3.narrator import is_narrator_speaker
from shine.h3.rulebook import PACK_ID, H3RulebookRegistry, RuleValidationReport, digest
from shine.llm.base import LLMError, text_provider_snapshot
from shine.llm.gateway import LLMGateway
from shine.models import (
    AgentArtifact,
    AgentRoute,
    AgentTaskRecord,
    AppSetting,
    Asset,
    ProjectDocument,
    ProviderProfile,
    RulePack,
    Shot,
    StyleVersion,
    WorkflowProfile,
    utcnow,
)
from shine.schemas import (
    DEFAULT_MAX_SHOT_SECONDS,
    APIModel,
    CreateJob,
    RenderRequest,
    ShotBindingInput,
    ShotSpec,
    StyleBible,
)
from shine.security import is_loopback_url
from shine.services import (
    add_audit,
    complete_location_binding,
    create_shot_record,
    make_render_request,
    order_bindings_for_cast,
    require_project,
)

router = APIRouter(prefix="/api/v1", tags=["film-crew", "rulebook"])

#: How many times one agent task may be released for a fresh request after the
#: provider answered without a usable answer.  The budget keeps a role the
#: model can never satisfy from burning calls.
MAX_RECONCILE_ATTEMPTS = 2
CREW_TASK_DEAD_MARGIN_S = 60.0

logger = logging.getLogger(__name__)


class AbandonRemoteResponse(APIModel):
    grant_id: str
    snapshot: str
    evidence: str = Field(min_length=1, max_length=2000)


class ReconcileFilmTask(APIModel):
    expected_state_version: int = Field(ge=0)


@router.post("/projects/{project_id}/film-runs/{task_id}/abandon-remote-response")
def abandon_remote(project_id: str, task_id: str, body: AbandonRemoteResponse, actor: Operator, db: DBSession):
    from shine.agents.execution import abandon_remote_response
    from shine.api_preparation import locked

    locked(db)
    row = db.get(AgentTaskRecord, task_id)
    if not row or row.project_id != project_id:
        raise HTTPException(404, "Agent task not found for project")
    return abandon_remote_response(db, row, actor, body.grant_id, body.snapshot, body.evidence)


def _crew_task_dead(task) -> bool:
    """True when a RUNNING crew task cannot still be in flight.

    The provider call cannot outlive its own timeout, so a task that has been
    running longer than that timeout belongs to a process that died.  The
    attempt is finished, not running: it has to be reconciled like any other.
    """
    trace = task.trace or {}
    timeout = trace.get("network_timeout_s")
    started = trace.get("phase_started_at")
    if not isinstance(timeout, int | float) or isinstance(timeout, bool):
        return False
    if not isinstance(started, str):
        return False
    try:
        age = (utcnow() - datetime.fromisoformat(started)).total_seconds()
    except ValueError:
        return False
    return age > float(timeout) + CREW_TASK_DEAD_MARGIN_S


@router.post("/projects/{project_id}/film-runs/{task_id}/reconcile")
def reconcile_film_task(project_id: str, task_id: str, body: ReconcileFilmTask,
                        actor: Operator, db: DBSession):
    """Inspect a film-agent result without contacting the provider."""
    from shine.h3.rulebook import digest
    from shine.materialprep.agent_call import PRE_REQUEST_PHASES
    from shine.models import AgentArtifact
    from shine.services import add_audit

    require_project(db, project_id)
    task = db.get(AgentTaskRecord, task_id)
    if not task or task.project_id != project_id or task.role_id not in FilmAgentRegistry.roles:
        raise HTTPException(404, "FILM_AGENT_TASK_NOT_FOUND")
    decided = (task.trace.get("reconciliation") or {}).get("outcome")
    if decided in {"RESULT_ADOPTED", "NOT_SENT_PROVEN", "RESPONSE_RECEIVED_NO_ANSWER",
                   "USER_AUTHORIZED_NEW_REQUEST"}:
        # Reconciling twice must never turn a released task back into an
        # unconfirmable one, and the version the caller holds is allowed to be
        # the one it had before the first reconciliation.
        return {"outcome": decided, "task_id": task.id, "state_version": task.state_version,
                "resubmittable": decided != "RESULT_ADOPTED",
                "note": "这一项已经核对过，结论不变。"}
    if task.status == "RUNNING" or task.lease_expires_at and task.lease_expires_at > utcnow():
        if not _crew_task_dead(task):
            raise HTTPException(409, "FILM_AGENT_TASK_STILL_RUNNING")
        # A dead task is a finished attempt: its version is not a live cursor
        # anymore, so the version the caller holds may be the one it had when
        # the attempt started.
        # The process that owned this call is gone.  A call that provably never
        # left this machine is released; a call that may have reached the
        # provider keeps its unknown outcome and waits for the person.
        phase = (task.trace or {}).get("phase")
        if phase in PRE_REQUEST_PHASES:
            task.status = "SUPERSEDED"
            task.error_code = None
            task.state_version += 1
            task.trace = {**task.trace, "external_outcome": "NOT_SENT", "reconciliation": {
                "outcome": "NOT_SENT_PROVEN", "dead_worker": True, "resubmittable": True,
                "checked_at": utcnow().isoformat()}}
            add_audit(db, actor, "FILM_AGENT_NOT_SENT_PROVEN", "agent_task", task.id,
                      {"role": task.role_id, "resubmittable": True, "external_calls": 0,
                       "dead_worker": True}, project_id=project_id)
            db.commit()
            return {"outcome": "NOT_SENT_PROVEN", "task_id": task.id,
                    "state_version": task.state_version, "resubmittable": True,
                    "note": "持有这次调用的进程已经结束，请求确定没有发出；可以重做这一场。"}
        task.status = "NEEDS_REVIEW"
        task.state_version += 1
        task.trace = {**task.trace, "external_outcome": "UNKNOWN", "reconciliation": {
            "outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT", "dead_worker": True, "resubmittable": False,
            "checked_at": utcnow().isoformat()}}
        add_audit(db, actor, "FILM_AGENT_DEAD_WORKER_UNCONFIRMABLE", "agent_task", task.id,
                  {"role": task.role_id, "resubmittable": False, "external_calls": 0,
                   "dead_worker": True, "external_outcome": "UNKNOWN"}, project_id=project_id)
        db.commit()
        return {"outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT", "task_id": task.id,
                "state_version": task.state_version, "resubmittable": False,
                "note": "持有这次调用的进程已经结束，但请求可能已经发出、结果无法取回；"
                        "需要你明确重发这一场，系统才会以一次新的模型请求重问。"}
    if task.state_version != body.expected_state_version:
        raise HTTPException(409, "FILM_AGENT_TASK_STATE_CHANGED")

    artifact = db.scalar(select(AgentArtifact).where(
        AgentArtifact.source_task_id == task.id, AgentArtifact.stale.is_(False),
    ))
    if (artifact and artifact.project_id == project_id
            and artifact.sha256 == digest(artifact.payload_json)
            and task.trace.get("output_hash") == artifact.sha256):
        if task.status != "SUCCEEDED":
            task.status = "SUCCEEDED"
            task.error_code = None
            task.state_version += 1
            task.trace = {**task.trace, "reconciliation": {
                "outcome": "RESULT_ADOPTED", "artifact_id": artifact.id,
                "checked_at": utcnow().isoformat(),
            }}
            add_audit(db, actor, "FILM_AGENT_RESULT_ADOPTED", "agent_task", task.id,
                      {"artifact_id": artifact.id, "artifact_sha256": artifact.sha256,
                       "external_calls": 0}, project_id=project_id)
            db.commit()
        return {"outcome": "RESULT_ADOPTED", "task_id": task.id, "artifact_id": artifact.id,
                "artifact_sha256": artifact.sha256, "resubmittable": False}

    if (task.status in {"REJECTED", "FAILED"}
            and task.trace.get("external_outcome") == "NOT_SENT"):
        task.status = "SUPERSEDED"
        task.error_code = None
        task.state_version += 1
        task.trace = {**task.trace, "reconciliation": {
            "outcome": "NOT_SENT_PROVEN", "checked_at": utcnow().isoformat(),
        }}
        add_audit(db, actor, "FILM_AGENT_NOT_SENT_PROVEN", "agent_task", task.id,
                  {"role": task.role_id, "resubmittable": True, "external_calls": 0},
                  project_id=project_id)
        db.commit()
        return {"outcome": "NOT_SENT_PROVEN", "task_id": task.id,
                "state_version": task.state_version, "resubmittable": True}

    # The provider answered and produced no usable answer: a refusal (wrong
    # key, unknown model, rate limit) or an answer that broke the contract.
    # The request is finished, so no answer exists that a second request
    # could duplicate.  This is not "not sent" and it is not "unknown", and
    # the retry stays bounded.
    if (task.status in {"REJECTED", "FAILED"}
            and task.trace.get("external_outcome") == "RESPONSE_RECEIVED"):
        attempts = int((task.trace.get("reconciliation") or {}).get("attempt", 0))
        if attempts >= MAX_RECONCILE_ATTEMPTS:
            add_audit(db, actor, "FILM_AGENT_RETRIES_EXHAUSTED", "agent_task", task.id,
                      {"attempts": attempts, "external_calls": 0, "resubmittable": False})
            db.commit()
            return {"outcome": "RETRIES_EXHAUSTED", "task_id": task.id,
                    "state_version": task.state_version, "resubmittable": False,
                    "note": "这一项已经重试到上限；请修改输入后重新提交，或取消本次任务。"}
        previous_identity = task.request_identity
        task.status = "SUPERSEDED"
        task.error_code = None
        task.request_identity = None
        task.lease_owner, task.lease_expires_at = None, None
        task.state_version += 1
        task.trace = {**task.trace, "reconciliation": {
            "outcome": "RESPONSE_RECEIVED_NO_ANSWER", "attempt": attempts + 1,
            "error_code": task.error_code, "response_status": task.trace.get("response_status"),
            "previous_request_identity": previous_identity, "checked_at": utcnow().isoformat(),
        }}
        add_audit(db, actor, "FILM_AGENT_RESPONSE_RECEIVED_NO_ANSWER", "agent_task", task.id,
                  {"previous_request_identity": previous_identity, "attempt": attempts + 1,
                   "response_status": task.trace.get("response_status"),
                   "resubmittable": True, "external_calls": 0})
        db.commit()
        return {"outcome": "RESPONSE_RECEIVED_NO_ANSWER", "task_id": task.id,
                "state_version": task.state_version, "resubmittable": True,
                "note": "服务商已经答复但没有可用结果；再次提交时会创建一次新的模型请求。"}

    external_outcome = task.trace.get("external_outcome") or "UNKNOWN"
    if (external_outcome == "UNKNOWN"
            and task.status in {"NEEDS_REVIEW", "REJECTED", "FAILED"}):
        # The provider may have answered and the answer may have been lost.
        # The outcome stays unknown, so only the person can decide to ask
        # again: the panel's "核对并只重做这一场" is that decision.
        task.trace = {**task.trace, "reconciliation": {
            "outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT", "resubmittable": False,
            "external_outcome": "UNKNOWN", "checked_at": utcnow().isoformat()}}
        task.state_version += 1
        add_audit(db, actor, "FILM_AGENT_UNKNOWN_REQUIRES_NEW_ATTEMPT", "agent_task", task.id,
                  {"status": task.status, "external_outcome": external_outcome,
                   "resubmittable": False, "external_calls": 0}, project_id=project_id)
        db.commit()
        return {"outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT", "task_id": task.id,
                "state_version": task.state_version, "resubmittable": False,
                "external_outcome": "UNKNOWN",
                "note": "上一次调用可能已经发出、结果无法取回；需要你明确重发这一场，"
                        "系统才会以一次新的模型请求重问。"}
    add_audit(db, actor, "FILM_AGENT_RECONCILIATION_UNCONFIRMABLE", "agent_task", task.id,
              {"status": task.status, "external_outcome": external_outcome,
               "resubmittable": False, "external_calls": 0}, project_id=project_id)
    db.commit()
    return {"outcome": "UNCONFIRMABLE", "task_id": task.id, "state_version": task.state_version,
            "external_outcome": external_outcome, "resubmittable": False}


@router.post("/projects/{project_id}/film-runs/{task_id}/resend-unknown")
def resend_unknown_film_run(project_id: str, task_id: str, body: ReconcileFilmTask,
                            actor: Operator, db: DBSession):
    """The person asks one unknown crew call again, because they decided to.

    The old request may still own an answer upstream, so this never happens by
    itself: the person confirms, the decision is audited, and the call is
    made exactly once more.  The old row stays what it is - an unknown
    outcome that a person overrode, never a "not sent".
    """
    from shine.services import add_audit

    require_project(db, project_id)
    task = db.get(AgentTaskRecord, task_id)
    if not task or task.project_id != project_id or task.role_id not in FilmAgentRegistry.roles:
        raise HTTPException(404, "FILM_AGENT_TASK_NOT_FOUND")
    if task.state_version != body.expected_state_version:
        raise HTTPException(409, "FILM_AGENT_TASK_STATE_CHANGED")
    decided = (task.trace.get("reconciliation") or {}).get("outcome")
    if decided != "UNKNOWN_REQUIRES_NEW_ATTEMPT":
        raise HTTPException(409, "FILM_AGENT_UNKNOWN_RESEND_NOT_ALLOWED")
    task.status = "SUPERSEDED"
    task.error_code = None
    task.state_version += 1
    task.trace = {**task.trace, "reconciliation": {
        "outcome": "USER_AUTHORIZED_NEW_REQUEST", "resubmittable": True,
        "previous_external_outcome": task.trace.get("external_outcome"),
        "checked_at": utcnow().isoformat()}}
    add_audit(db, actor, "FILM_AGENT_UNKNOWN_RESEND_AUTHORIZED", "agent_task", task.id,
              {"role": task.role_id, "resubmitted": True, "external_calls": 1,
               "previous_external_outcome": task.trace.get("external_outcome")},
              project_id=project_id)
    db.commit()
    return {"outcome": "USER_AUTHORIZED_NEW_REQUEST", "task_id": task.id,
            "state_version": task.state_version, "resubmittable": True,
            "note": "已登记你的确认：这一场会以一次新的模型请求重问；旧请求的结果仍然未知，不会被自动采用。"}


def _registry(request: Request):
    return H3RulebookRegistry(request.app.state.settings.data_dir / "h3-source-cache")


def _film_asset_root(request: Request, db):
    from shine.media.output_layout import output_root_for_request

    return output_root_for_request(request, db)


class RuleLockRequest(APIModel):
    rulepack_id: str = PACK_ID


class CandidatePack(APIModel):
    manifest: dict


class SourceImport(APIModel):
    source_path: str


class ApplyCamera(APIModel):
    continuity_artifact_id: str | None = None
    arbitration_artifact_id: str | None = None
    name_prefix: str = Field(default="专业分镜", max_length=80)
    previous_shot_id: str | None = Field(
        default=None, max_length=36,
        description="The last shot the previous unit of the SAME episode landed. It is the predecessor "
                    "of this plan's first shot when that shot continues the take. The first unit of an "
                    "episode passes nothing: its first shot is a cut, never another episode's last frame.",
    )


def _scene_style_tags(beat: dict, intent: dict) -> list[str]:
    text = " ".join((str(beat.get("description", "")), str(intent.get("visual_description", "")))).lower()
    vocabulary = {
        "action": ("fight", "chase", "attack", "combat", "打斗", "追逐", "战斗"),
        "architecture": ("building", "bridge", "corridor", "stair", "建筑", "桥", "走廊", "楼梯"),
        "day": ("daylight", "daytime", "morning", "afternoon", "白天", "清晨", "上午", "下午"),
        "emotion": ("grief", "fear", "longing", "anger", "悲伤", "害怕", "思念", "愤怒"),
        "exterior": ("outside", "outdoor", "exterior", "户外", "外景", "街道"),
        "interior": ("inside", "indoors", "interior", "room", "室内", "内景", "房间"),
        "mystery": ("clue", "secret", "mystery", "线索", "秘密", "谜"),
        "night": ("night", "nighttime", "evening", "dark", "夜晚", "夜里", "晚上", "傍晚"),
        "urban": ("city", "urban", "street", "城市", "都市", "街道"),
        "drama": ("dialogue", "argument", "confession", "对白", "争吵", "坦白"),
    }
    tags = [tag for tag, words in vocabulary.items() if any(word in text for word in words)]
    if beat.get("dialogue") and "dialogue" not in tags:
        tags.append("dialogue")
    return sorted(tags)
def _arbitration_releases(arbitration: dict | None, issues: list[str]) -> bool:
    """Whether a crew arbitration releases every raised issue.

    A ruling is only usable when it answers every issue by name, cites rules
    that exist in the locked rule pack, and leaves no conflict standing.  The
    arbitration is a proposal: a human still applies the storyboard.
    """
    if not arbitration or not issues:
        return False
    rulings = arbitration.get("rulings") or []
    ruled = [ruling.get("issue") for ruling in rulings]
    if sorted(ruled) != sorted(issues) or len(ruled) != len(issues):
        return False
    known = {rule["id"] for rule in H3RulebookRegistry().search(())}
    if any(ruling.get("rule_id") not in known for ruling in rulings):
        return False
    if any(ruling.get("verdict") != "not_a_conflict" for ruling in rulings):
        return False
    return arbitration.get("recommendation") == "proceed_to_preflight"


def _load_arbitration(db, project_id: str, arbitration_id: str | None,
                      continuity_id: str, camera_id: str) -> dict | None:
    """The arbitration artifact of this project, when it really arbitrates this pair."""
    row = db.get(AgentArtifact, arbitration_id) if arbitration_id else None
    if (
        not row
        or row.project_id != project_id
        or row.stale
        or row.kind != "ContinuityArbitration"
    ):
        return None
    if continuity_id not in row.input_revision_ids or camera_id not in row.input_revision_ids:
        return None
    return row.payload_json


def _artifact(row: AgentArtifact):
    return {
        "id": row.id,
        "kind": row.kind,
        "schema_version": row.schema_version,
        "payload_json": row.payload_json,
        "sha256": row.sha256,
        "producer_role": row.producer_role,
        "source_task_id": row.source_task_id,
        "input_revision_ids": row.input_revision_ids,
        "stale": row.stale,
        "approved_by": row.approved_by,
        "created_at": row.created_at,
    }


@router.get("/film-agents")
def film_agents(db: DBSession):
    rows = []
    for role, (label, contract, required, sections) in FilmAgentRegistry.roles.items():
        route = db.scalar(select(AgentRoute).where(AgentRoute.role == role))
        profile = db.get(ProviderProfile, route.provider_profile_id) if route else None
        rows.append(
            {
                "role": role,
                "label": label,
                "version": "1.3" if role == "comfyops" else "1.1",
                "output_kind": contract.__name__,
                "output_schema": contract.model_json_schema(),
                **({"model_response_protocol": "independent-text-v2",
                    "model_response_schema": StyleInputWire.model_json_schema()} if role == "qc_reviewer" else {}),
                "required_inputs": required,
                "required_rule_sections": sections,
                "tool_allowlist": ["propose"]
                + (["style_proposal"] if role in {"scriptwriter", "director", "cinematographer", "editor"} else []),
                "profile_id": profile.id if profile else None,
                "model": profile.model if profile else None,
                "permissions": "仅结构化建议；无主资产/风格审批、数据库写入或渲染提交权限",
            }
        )
    return rows


@router.post("/projects/{project_id}/film-agents/{role}/run", status_code=201)
def run_role(
    project_id: str,
    role: str,
    body: FilmRunRequest,
    request: Request,
    db: DBSession,
    gateway: Annotated[LLMGateway, Depends(llm_gateway)],
):
    try:
        return _artifact(
            FilmAgentDispatcher(
                gateway, request.app.state.settings.data_dir,
                asset_root=_film_asset_root(request, db),
            ).run(db, project_id, role, body)
        )
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/projects/{project_id}/film-runs")
def runs(project_id: str, db: DBSession):
    require_project(db, project_id)
    return [
        {
            "id": r.id,
            "role_id": r.role_id,
            "input_hash": r.input_hash,
            "style_version_id": r.style_version_id,
            "asset_manifest_hash": r.asset_manifest_hash,
            "rulepack_id": r.rulepack_id,
            "rulepack_hash": r.rulepack_hash,
            "model_profile_id": r.model_profile_id,
            "model_id": r.model_id,
            "status": r.status,
            "error_code": r.error_code,
            "state_version": r.state_version,
            "trace": {key: value for key, value in r.trace.items() if key != "checkpoint"},
            "created_at": r.created_at,
        }
        for r in db.scalars(
            select(AgentTaskRecord)
            .where(AgentTaskRecord.project_id == project_id)
            .order_by(AgentTaskRecord.created_at.desc(), literal_column("agent_task_records.rowid").desc())
            .limit(200)
        )
    ]


@router.get("/projects/{project_id}/film-artifacts")
def artifacts(project_id: str, db: DBSession):
    require_project(db, project_id)
    return [
        _artifact(a)
        for a in db.scalars(
            select(AgentArtifact)
            .where(AgentArtifact.project_id == project_id)
            .order_by(AgentArtifact.created_at.desc(), literal_column("agent_artifacts.rowid").desc())
            .limit(200)
        )
    ]


def _require_beat_coverage(db, project_id: str, script, direction, camera_plan) -> None:
    """Refuse to shoot a plan that leaves a scripted beat on the floor.

    This is the last gate before money is spent on rendering, so it is the right
    place to insist that every beat the breakdown names is carried by a shot
    that actually lands.  Coverage is therefore measured on the *camera* plan,
    not on the director's intent list: an intent nobody filmed is exactly the
    hole this gate exists to catch.  Each landed camera shot names an intent, and
    the intent names its beat, so the mapping is read - never inferred.

    The check is local and touches no model, and a correct plan never pays
    anything for it.  ``qa=off`` is the declared escape hatch for an operator;
    ``shadow`` is not: an uncovered beat is a fact, not an opinion.
    """
    from shine.literary import flags, qa, triage

    if flags.mode("qa", db, project_id) == "off":
        return
    intents = {str(shot.get("id")): shot for shot in direction.payload_json.get("shots") or []}
    landed = []
    for camera in camera_plan.shots:
        intent = intents.get(str(camera.intent_id)) or {}
        landed.append({"beat_id": intent.get("beat_id"),
                       "cuts": intent.get("cuts") or []})
    report = qa.check_beat_coverage(script.payload_json, {"shots": landed})
    blocking = [check for check in report.checks if check.severity == triage.HARD_BLOCK]
    if not blocking:
        return
    check = blocking[0]
    logger.warning("apply_camera_beat_coverage_blocked project=%s code=%s evidence=%s",
                   project_id, check.code, check.evidence)
    raise HTTPException(status_code=409, detail={
        "code": check.code,
        "message": "有剧情节拍没有被任何镜头覆盖，不能落镜。请补镜头后重新生成分镜。",
        "details": check.evidence,
        "next_action": "regenerate_storyboard",
    })


def _land_shot(
    db: Session,
    project_id: str,
    project,
    *,
    director_binding: dict | None,
    shot_name: str,
    shot_key: str,
    visual: str,
    duration_s: float,
    asset_ids: list[str],
    location: str | None,
    cast: list[str],
    dialogue: list[dict],
    camera_fields: dict[str, str],
    sound_fields: dict[str, str],
    internal_cuts: list[dict],
    locked_story_facts: list[str],
    prompt_story_facts: list[str],
    prompt_style,
    scene_tags: list[str],
    blocked_style_constraints: list[str],
    continuity: dict | None,
    extra_spec_fields: dict,
    material_notices: list[dict],
    style_warnings: list[dict],
) -> str:
    """Land one directed shot into the authoritative Shot + ShotBinding ledger."""
    from shine.asset_identity import character_reference_matches, shot_visible_characters
    from shine.services import complete_character_bindings, complete_prop_bindings

    # This is automatic landing, before any user-edited bindings or frozen
    # request exists. Off-screen world actors are not reference candidates.
    cast = shot_visible_characters({"characters": cast, "internal_cuts": internal_cuts, **extra_spec_fields})
    bindings: list[ShotBindingInput] = []
    shot_notices: list[dict] = []
    for identity in dict.fromkeys(asset_ids):
        asset = db.get(Asset, identity)
        if not asset or asset.project_id != project_id or not asset.approved or not asset.locked:
            shot_notices.append({
                "code": "MISSING_IMAGE_MATERIAL",
                "message": "这一镜缺少已确认的参考图；开拍前需要补上，或改为不使用该参考",
                "asset_id": identity,
            })
            continue
        if (
            asset.kind == "image"
            and asset.role == "character"
            and asset.entity_id
            and not any(character_reference_matches(name, asset.entity_id) for name in cast)
        ):
            # Never bind an off-camera character just because the director copied extra UUIDs into asset_ids.
            shot_notices.append({"code": "AUTO_REFERENCE_OUT_OF_FRAME", "asset_id": identity,
                                 "message": "未自动选用画外人物参考；其世界状态保留。"})
            continue
        if asset.kind == "audio" and asset.role == "voice" and not any(
            character_reference_matches(
                line.get("speaker_id") if isinstance(line, dict) else line.speaker_id, asset.entity_id,
            ) for line in dialogue
        ):
            # Native H3 speech needs no voice master. Only actual scripted
            # speakers receive automatically suggested voice references.
            shot_notices.append({"code": "AUTO_VOICE_NOT_SPEAKING", "asset_id": identity,
                                 "message": "本镜未使用这位角色的对白，未自动加入其音色参考。"})
            continue
        use_as = {
            "image": "subject" if asset.role == "character" else "picture",
            "audio": "audio",
            "video": "video",
        }[asset.kind]
        bindings.append(ShotBindingInput(asset_id=identity, use_as=use_as, ordinal=len(bindings)))
    bindings = complete_character_bindings(db, project_id, cast, bindings)
    bindings, scene_request = complete_location_binding(db, project_id, location, bindings)
    prop_cues: list[str] = [visual]
    blocking_raw = extra_spec_fields.get("blocking")
    if isinstance(blocking_raw, dict):
        for pl in blocking_raw.get("placements") or []:
            if isinstance(pl, dict):
                prop_cues.append(str(pl.get("posture") or ""))
                prop_cues.extend(str(p) for p in (pl.get("props") or []) if str(p or "").strip())
    prop_cues.append(str(extra_spec_fields.get("entry_state") or ""))
    prop_cues.append(str(extra_spec_fields.get("exit_state") or ""))
    for win in extra_spec_fields.get("timeline") or []:
        if isinstance(win, dict):
            prop_cues.append(str(win.get("action") or ""))
    bindings = complete_prop_bindings(db, project_id, prop_cues, bindings)
    camera_out = dict(camera_fields)
    sound_out = dict(sound_fields)
    spec = ShotSpec(
        story_beat=visual,
        duration_target_s=duration_s,
        style_version_id=project.frozen_style_version_id,
        director_style_resolution_sha256=None,
        director_style_technique_ids=[],
        required_asset_ids=[binding.asset_id for binding in bindings],
        characters=cast,
        dialogue=dialogue,
        locked_story_facts=locked_story_facts,
        prompt_story_facts=prompt_story_facts,
        prompt_style=prompt_style,
        camera=camera_out,
        sound=sound_out,
        internal_cuts=internal_cuts,
        requested_assets=[scene_request] if scene_request else [],
        **({"continuity": continuity} if continuity else {}),
        **extra_spec_fields,
    )
    ordered_assets = {binding.asset_id: db.get(Asset, binding.asset_id) for binding in bindings}
    bindings = order_bindings_for_cast(bindings, cast, ordered_assets)
    shot = create_shot_record(db, project, name=shot_name, spec=spec, bindings=bindings, actor="director")
    db.flush()
    try:
        make_render_request(db, project, shot, CreateJob(shot_id=shot.id))
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        if detail.get("code") not in {"H3_CHARACTER_REFERENCE_MISSING", "H3_SPEAKER_REFERENCE_MISSING"}:
            raise
        shot_notices.append({
            "code": detail["code"],
            "message": "镜头已落地，使用 Ref2VA 开拍前需补齐对应人物主体",
            "details": detail.get("details"),
        })
    material_notices.extend({**notice, "shot_id": shot.id} for notice in shot_notices)
    return shot.id


@router.post("/projects/{project_id}/film-artifacts/{artifact_id}/apply-camera")
def apply_camera(project_id: str, artifact_id: str, body: ApplyCamera, db: DBSession):
    try:
        project = require_project(db, project_id)
        artifact = load_inputs(db, project_id, [artifact_id])[0]
        if artifact.kind not in {"CameraPlan", "SceneShotBoard"}:
            raise ValueError("WRONG_HANDOFF_KIND")
        key = f"film-apply:{artifact_id}"
        applied = db.get(AppSetting, key)
        if applied:
            return applied.value
        frozen_style = (
            db.get(StyleVersion, project.frozen_style_version_id)
            if project.frozen_style_version_id
            else None
        )
        director_binding = frozen_style.director_style_binding if frozen_style else None
        predecessor = None
        earlier = None
        if body.previous_shot_id:
            earlier = db.get(Shot, body.previous_shot_id)
            if earlier is None or earlier.project_id != project_id:
                raise HTTPException(422, {
                    "code": "SHOT_CONTINUITY_PREDECESSOR_UNKNOWN",
                    "message": "接拍依赖的上一镜不存在或不属于本作品",
                    "shot_id": body.previous_shot_id,
                })
            predecessor = earlier.id
        created: list[str] = []
        material_notices: list[dict] = []
        style_warnings: list[dict] = []

        if artifact.kind == "SceneShotBoard":
            board = artifact.payload_json
            scene_id = board.get("drama_scene_artifact_id")
            scene_sha = board.get("drama_scene_sha256")
            scene = db.get(AgentArtifact, scene_id) if isinstance(scene_id, str) and scene_id else None
            if (
                not scene
                or scene.project_id != project_id
                or scene.stale
                or scene.kind != "DramaSceneScript"
                or scene.sha256 != scene_sha
            ):
                raise ValueError("FILM_HANDOFF_REJECTED")
            cap = (
                float(frozen_style.snapshot["max_shot_seconds"])
                if frozen_style and frozen_style.snapshot.get("max_shot_seconds") is not None
                else DEFAULT_MAX_SHOT_SECONDS
            )
            arch_row = db.execute(
                select(AgentArtifact)
                .where(AgentArtifact.project_id == project_id, AgentArtifact.kind == "SeriesArchitecture")
                .order_by(AgentArtifact.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            reg_locs = list(((arch_row.payload_json or {}) if arch_row else {}).get("locations") or [])
            rows, verdict = scene_director.landing_rows(
                board,
                scene.payload_json,
                {
                    "max_shot_seconds": cap,
                    "continuity_predecessor": bool(predecessor),
                    "registered_locations": reg_locs,
                    "character_tokens": board.get("character_tokens") or {},
                    **(
                        {"board_continuity_policy": board["continuity_policy"]}
                        if board.get("continuity_policy")
                        else {}
                    ),
                    **(
                        {"internal_cut_preroll_s": board["internal_cut_preroll_s"]}
                        if board.get("internal_cut_preroll_s") is not None
                        else {}
                    ),
                    **(
                        {
                            "previous_blocking": (earlier.spec or {}).get("blocking"),
                            "previous_shot": earlier.spec,
                        }
                        if earlier is not None
                        else {}
                    ),
                },
            )
            if not verdict.accepted:
                code = verdict.first_code() or "BOARD_CONTINUITY_REFUSED"
                raise HTTPException(409, {
                    "code": code,
                    "message": continuity_engine.refusal_label(code) or "分镜板连续性校验未通过，请重新生成分镜",
                    "details": verdict.refusals[:12],
                    "next_action": "regenerate_storyboard",
                })
            existing_names = set(db.scalars(select(Shot.name).where(Shot.project_id == project_id)).all())
            section_id = str(board.get("production_section_id") or "").strip()
            locked_facts = list(board.get("locked_story_facts") or [])
            prompt_facts = list(board.get("prompt_story_facts") or [])
            prompt_style = board.get("prompt_style")
            # Keep <Subject 1>/<Subject 2> ordinals fixed across shots and unit
            # boundaries inside the same episode: seed from all already-landed
            # shots of earlier sections in this episode (plus predecessor if any),
            # then append new scene performers in order of first appearance.
            canonical_cast_order: list[str] = []

            def _record_cast(names):
                for name in names or []:
                    if isinstance(name, str) and name and name not in canonical_cast_order:
                        canonical_cast_order.append(name)

            episode_id = str(board.get("episode_id") or "").strip()
            if episode_id and predecessor is not None:
                from shine.director.streamline import _latest_plan
                from shine.materialprep.story import section_storyboard_shot_ids

                ep_plan = _latest_plan(db, project_id)
                ep_row = next(
                    (ep for ep in ((ep_plan.payload if ep_plan else {}) or {}).get("episodes") or []
                     if ep.get("episode_id") == episode_id),
                    None,
                )
                for prior_sec in (ep_row or {}).get("section_ids") or []:
                    if section_id and prior_sec == section_id:
                        break
                    for sid in section_storyboard_shot_ids(db, project_id, prior_sec).get("shot_ids") or []:
                        prior_shot = db.get(Shot, sid)
                        if prior_shot is not None:
                            _record_cast((prior_shot.spec or {}).get("characters"))
            if earlier is not None:
                _record_cast((earlier.spec or {}).get("characters"))
            for row in rows:
                _record_cast(row["cast"])
            created_by_board_id: dict[str, str] = {}
            for row in rows:
                ordered_cast = [n for n in canonical_cast_order if n in row["cast"]]
                ordered_cast.extend(n for n in row["cast"] if n not in ordered_cast)
                source = created[-1] if created else predecessor
                continuity = None
                if row["mode"] == "last_frame" and source:
                    continuity = {"mode": "last_frame", "previous_shot_id": source}
                    if row.get("boundary_kind"):
                        continuity["boundary_kind"] = row["boundary_kind"]
                    if row.get("pre_roll_s"):
                        continuity["pre_roll_s"] = float(row["pre_roll_s"])
                    blocking_anchor = str(row.get("blocking_anchor") or "").strip()
                    if blocking_anchor:
                        continuity["blocking_anchor"] = blocking_anchor[:240]
                    note = str(row.get("note") or "").strip()
                    if note:
                        continuity["notes"] = note[:500]
                elif row["mode"] == "cut" and row.get("boundary_kind") == "independent":
                    # Only carry an explicit reset reason into continuity.notes when a predecessor
                    # existed; an episode-opening shot with no predecessor keeps notes empty.
                    note = str(row.get("note") or "").strip() if source else ""
                    continuity = {
                        "mode": "cut",
                        "boundary_kind": "independent",
                        **({"notes": note[:500]} if note else {}),
                    }
                elif row["mode"] == "same_scene_cut":
                    anchor_board_id = str(row.get("anchor_shot_id") or "").strip()
                    anchor_shot_id = (
                        created_by_board_id.get(anchor_board_id)
                        or (created[0] if created else predecessor)
                    )
                    if anchor_shot_id:
                        continuity = {
                            "mode": "same_scene_cut",
                            "anchor_shot_id": anchor_shot_id,
                            "previous_shot_id": source or anchor_shot_id,
                        }
                        if row.get("carry_prev_tail"):
                            continuity["carry_prev_tail"] = True
                        blocking_anchor = str(row.get("blocking_anchor") or "").strip()
                        if blocking_anchor:
                            continuity["blocking_anchor"] = blocking_anchor[:240]
                        note = str(row.get("note") or "").strip()
                        if note:
                            continuity["notes"] = note[:500]
                sound_fields: dict[str, str] = {}
                ambience = str(row.get("ambience") or "").strip()
                if ambience and not row["dialogue"]:
                    ambience = non_vocal_ambience_text(ambience)
                if ambience:
                    sound_fields["ambience"] = ambience
                music = str(row.get("music") or "").strip()
                if music:
                    sound_fields["music"] = music
                blocked_style_constraints = ["axis-locked", "duration-locked"]
                if row["dialogue"]:
                    blocked_style_constraints.append("dialogue-locked")
                if row["asset_ids"]:
                    blocked_style_constraints.append("approved-asset-only")
                base_name = f"{body.name_prefix}-{row['id']}"
                shot_name = (
                    f"{body.name_prefix}-{section_id}-{row['id']}"
                    if (base_name in existing_names and section_id)
                    else base_name
                )
                existing_names.add(shot_name)
                shot_id = _land_shot(
                    db, project_id, project,
                    director_binding=director_binding,
                    shot_name=shot_name,
                    shot_key=row["id"],
                    visual=row["visual"],
                    duration_s=row["duration_s"],
                    asset_ids=row["asset_ids"],
                    location=row["location"] or None,
                    cast=ordered_cast,
                    dialogue=row["dialogue"],
                    camera_fields=row["camera"],
                    sound_fields=sound_fields,
                    internal_cuts=row["internal_cuts"],
                    locked_story_facts=locked_facts,
                    prompt_story_facts=prompt_facts,
                    prompt_style=prompt_style,
                    scene_tags=_scene_style_tags(
                        {"description": row["visual"], "dialogue": row["dialogue"]},
                        {"visual_description": row["visual"]},
                    ),
                    blocked_style_constraints=blocked_style_constraints,
                    continuity=continuity,
                    extra_spec_fields={
                        "location_id": row["location"] or None,
                        "transition_motivation": row["motivation"] or None,
                        "blocking": row["blocking"],
                        "environment": row["environment"],
                        "timeline": row["timeline"],
                        "entry_state": row["entry_state"],
                        "exit_state": row["exit_state"],
                        **(
                            {"character_tokens": dict(board["character_tokens"])}
                            if isinstance(board.get("character_tokens"), dict) and board.get("character_tokens")
                            else {}
                        ),
                        **(
                            {"prop_anchors": dict(row["prop_anchors"])}
                            if isinstance(row.get("prop_anchors"), dict) and row.get("prop_anchors")
                            else {}
                        ),
                        # The world this shot opens on, frozen beside it: a board
                        # that stated none lands exactly as it did before.
                        **(
                            {"world": row["world"]}
                            if isinstance(row.get("world"), dict) and row.get("world")
                            else {}
                        ),
                    },
                    material_notices=material_notices,
                    style_warnings=style_warnings,
                )
                created.append(shot_id)
                created_by_board_id[row["id"]] = shot_id
        else:
            if not body.continuity_artifact_id:
                raise ValueError("CONTINUITY_REVIEW_REQUIRED")
            continuity = load_inputs(db, project_id, [body.continuity_artifact_id])[0]
            if continuity.kind != "ContinuityReport":
                raise ValueError("WRONG_HANDOFF_KIND")
            parents = load_inputs(db, project_id, artifact.input_revision_ids)
            direction = next(a for a in parents if a.kind == "DirectorialPlan")
            reported = list(continuity.payload_json.get("issues") or [])
            requests = material_request_issues(db, project_id, direction.payload_json, reported)
            issues = [issue for issue in reported if issue not in requests]
            arbitration = None
            if artifact_id not in continuity.input_revision_ids:
                raise ValueError("CONTINUITY_REVIEW_REQUIRED")
            if issues or (not requests
                          and continuity.payload_json.get("recommendation") != "proceed_to_preflight"):
                arbitration = _load_arbitration(
                    db, project_id, body.arbitration_artifact_id, continuity.id, artifact_id
                )
                if not _arbitration_releases(arbitration, issues):
                    raise ValueError("CONTINUITY_REVIEW_REQUIRED")
            scripts = load_inputs(db, project_id, direction.input_revision_ids)
            script = next(a for a in scripts if a.kind == "ScriptBreakdown")
            camera_plan = CameraPlan.model_validate(artifact.payload_json)
            _require_beat_coverage(db, project_id, script, direction, camera_plan)
            beats = {b["id"]: b for b in script.payload_json["beats"]}
            intents = {s["id"]: s for s in direction.payload_json["shots"]}
            for camera in camera_plan.shots:
                intent = intents[camera.intent_id]
                beat = beats[intent["beat_id"]]
                cuts = intent.get("cuts", [])
                visual = intent["visual_description"]
                internal_cuts: list[dict] = []
                if cuts:
                    characters = list(beat["characters"])
                    lines = list(beat["dialogue"])
                    for cut in cuts:
                        cut_beat = beats[cut["beat_id"]]
                        offset = cut["start_s"]
                        internal_cuts.append({"start_s": offset, "beat_id": cut["beat_id"],
                                              "visual_description": cut["visual_description"]})
                        characters.extend(cut_beat["characters"])
                        lines.extend({**line, "start_s": round(line["start_s"] + offset, 3),
                                      "end_s": round(line["end_s"] + offset, 3)} for line in cut_beat["dialogue"])
                    beat = {**beat, "characters": list(dict.fromkeys(characters)), "dialogue": lines}
                duration = float(intent["duration_s"])
                long_lines = [line["text"] for line in beat["dialogue"] if float(line["end_s"]) > duration]
                if long_lines:
                    raise HTTPException(409, {
                        "code": "SHOT_DIALOGUE_LONGER_THAN_SHOT",
                        "message": "这一镜的台词比镜头本身还长，无法按原速说完；请重新生成分镜或调长这一镜",
                        "intent_id": camera.intent_id, "duration_s": duration, "lines": long_lines[:5],
                    })
                dialogue = [dict(line) for line in beat["dialogue"]]
                cast = list(dict.fromkeys(
                    name for entry in beat["characters"] for name in split_character_names(entry)
                ))
                for line in beat["dialogue"]:
                    for name in split_character_names(line.get("speaker_id") or ""):
                        if name and name not in cast:
                            cast.append(name)
                camera_fields = {
                    "composition": camera.composition,
                    "movement": camera.movement,
                    "lighting": camera.lighting,
                    "axis_rule": camera.axis,
                }
                blocked_style_constraints = ["axis-locked", "duration-locked"]
                if beat.get("dialogue"):
                    blocked_style_constraints.append("dialogue-locked")
                if intent.get("asset_ids"):
                    blocked_style_constraints.append("approved-asset-only")
                declared = intent.get("continuity") or None
                source = created[-1] if created else predecessor
                shot_continuity = None
                if declared and declared.get("mode") not in (None, "cut") and source:
                    shot_continuity = {"mode": declared["mode"], "previous_shot_id": source}
                    if declared.get("mode") == "same_scene_cut":
                        shot_continuity["anchor_shot_id"] = created[0] if created else source
                        if declared.get("carry_prev_tail"):
                            shot_continuity["carry_prev_tail"] = True
                        b_anchor = str(declared.get("blocking_anchor") or "").strip()
                        if b_anchor:
                            shot_continuity["blocking_anchor"] = b_anchor[:240]
                    note = str(declared.get("note") or "").strip()
                    if note:
                        shot_continuity["notes"] = note[:500]
                shot_id = _land_shot(
                    db, project_id, project,
                    director_binding=director_binding,
                    shot_name=f"{body.name_prefix}-{camera.intent_id}",
                    shot_key=camera.intent_id,
                    visual=visual,
                    duration_s=duration,
                    asset_ids=intent["asset_ids"],
                    location=intent.get("location"),
                    cast=cast,
                    dialogue=dialogue,
                    camera_fields=camera_fields,
                    sound_fields={},
                    internal_cuts=internal_cuts,
                    locked_story_facts=script.payload_json["locked_story_facts"],
                    prompt_story_facts=script.payload_json.get("prompt_story_facts", []),
                    prompt_style=script.payload_json.get("prompt_style"),
                    scene_tags=_scene_style_tags(beat, intent),
                    blocked_style_constraints=blocked_style_constraints,
                    continuity=shot_continuity,
                    extra_spec_fields={"location_id": intent.get("location") or None},
                    material_notices=material_notices,
                    style_warnings=style_warnings,
                )
                created.append(shot_id)
        artifact.approved_by = "user"
        artifact.approved_at = utcnow()
        result = {"shot_ids": created, "source_artifact_id": artifact.id,
                  "material_notices": material_notices, "style_warnings": style_warnings}
        db.add(AppSetting(key=key, value=result))
        add_audit(db, "user", "FILM_CAMERA_PLAN_APPLIED", "agent_artifact", artifact.id, result, project_id=project_id)
        db.commit()
        return result
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, StopIteration, KeyError, ValidationError) as exc:
        db.rollback()
        logger.error("apply_camera_rejected artifact=%s reason=%s", artifact_id, exc)
        raise HTTPException(status_code=422, detail="FILM_HANDOFF_REJECTED") from None


class StyleDraftApply(APIModel):
    """Adopt an AI style proposal into the draft only when the server draft is
    exactly what the user was looking at (`base_style`); `None` means the
    server draft must still be empty.  Any other writer's change refuses the
    adoption so an in-flight proposal can never silently overwrite newer
    content (docs/UI_SIMPLIFICATION_PLAN_20261102.md §7.2)."""

    base_style: StyleBible | None


@router.post("/projects/{project_id}/film-artifacts/{artifact_id}/style-draft")
def apply_style_suggestion(project_id: str, artifact_id: str, body: StyleDraftApply, db: DBSession):
    from shine.services import update_style_draft

    project = require_project(db, project_id)
    try:
        artifact = load_inputs(db, project_id, [artifact_id])[0]
        if artifact.kind != "StyleProposal":
            raise ValueError("NOT_A_STYLE_PROPOSAL")
        expected = body.base_style.model_dump(mode="json") if body.base_style is not None else None
        if project.style_draft != expected:
            raise HTTPException(status_code=409, detail="STYLE_DRAFT_CHANGED")
        proposal = StyleProposal.model_validate(artifact.payload_json)
        update_style_draft(db, project, proposal.suggestion)
        add_audit(db, "user", "FILM_STYLE_SUGGESTION_APPLIED", "agent_artifact", artifact.id, project_id=project_id)
        db.commit()
        return {"status": "DRAFT_ONLY", "requires_user_freeze": True}
    except ValueError:
        db.rollback()
        raise HTTPException(status_code=422, detail="STYLE_SUGGESTION_REJECTED") from None


@router.get("/h3-rulebook")
def rulebook(request: Request, db: DBSession, q: str = ""):
    registry = _registry(request)
    registry.ensure_builtin(db)
    packs = list(db.scalars(select(RulePack).order_by(RulePack.created_at)))
    db.commit()
    workflows = list(db.scalars(select(WorkflowProfile)))
    return {
        "packs": [
            {"id": p.id, "sha256": p.sha256, "approved_at": p.approved_at, "manifest": p.manifest} for p in packs
        ],
        "sources": registry.cache_status(),
        "rules": registry.search(query=q),
        "modes": ["T2VA", "I2VA", "FL2VA", "L2VA", "Ref2VA"],
        "raw_source_distribution": "DISALLOWED_PENDING_LICENSE_REVIEW",
        "machine_rules_status": "AVAILABLE_SHINE_AUTHORED",
        "local_workflow_capabilities": [
            {
                "id": w.id,
                "name": w.name,
                "mode": w.mode,
                "graph_sha256": w.graph_sha256,
                "status": "PENDING_LOCAL_H3",
                "validated_against": w.validated_against,
            }
            for w in workflows
        ],
    }


@router.post("/h3-rulebook/recheck")
def recheck(request: Request, db: DBSession):
    registry = _registry(request)
    for pack in db.scalars(select(RulePack)):
        try:
            registry.verify_pack(pack)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"sources": registry.cache_status(), "raw_text_required_for_machine_rules": False}


@router.post("/h3-rulebook/cache")
async def import_cache(request: Request, source_path: str, file: Annotated[UploadFile, File()]):
    content = await file.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise HTTPException(status_code=413, detail="SOURCE_TOO_LARGE")
    try:
        _registry(request).import_source(source_path, content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"status": "VERIFIED_LOCAL_CACHE_ONLY"}


@router.post("/h3-rulebook/candidates", status_code=201)
def propose_pack(body: CandidatePack, db: DBSession):
    registry = H3RulebookRegistry()
    original = registry.ensure_builtin(db)
    identity = body.manifest.get("id", "")
    if not isinstance(identity, str) or not 1 <= len(identity) <= 80 or db.get(RulePack, identity):
        raise HTTPException(status_code=422, detail="RULEPACK_ID_INVALID_OR_EXISTS")
    pack = RulePack(id=identity, manifest=body.manifest, sha256=digest(body.manifest))
    try:
        registry.verify_pack(pack)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    differences = {
        k: {"before": original.manifest.get(k), "after": v}
        for k, v in body.manifest.items()
        if original.manifest.get(k) != v
    }
    db.add(pack)
    add_audit(db, "user", "RULEPACK_CANDIDATE_CREATED", "rulepack", pack.id, {"diff": differences})
    db.commit()
    return {"id": pack.id, "sha256": pack.sha256, "diff": differences, "status": "REQUIRES_USER_APPROVAL"}


@router.post("/h3-rulebook/packs/{pack_id:path}/approve")
def approve_pack(pack_id: str, db: DBSession):
    pack = db.get(RulePack, pack_id)
    if not pack:
        raise HTTPException(status_code=404, detail="RULEPACK_NOT_FOUND")
    try:
        H3RulebookRegistry().verify_pack(pack)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if pack.approved_at is None:
        pack.approved_at = utcnow()
        add_audit(db, "user", "RULEPACK_APPROVED", "rulepack", pack.id, {"hash": pack.sha256})
    db.commit()
    return {"id": pack.id, "approved_at": pack.approved_at}


@router.post("/projects/{project_id}/rulepack/freeze")
def freeze_rulepack(project_id: str, body: RuleLockRequest, db: DBSession):
    require_project(db, project_id)
    try:
        lock = H3RulebookRegistry().lock(db, project_id, body.rulepack_id)
        add_audit(
            db,
            "user",
            "PROJECT_RULEPACK_FROZEN",
            "project",
            project_id,
            {"rulepack_id": lock.rulepack_id, "hash": lock.rulepack_hash},
            project_id=project_id,
        )
        db.commit()
        return {"rulepack_id": lock.rulepack_id, "rulepack_hash": lock.rulepack_hash}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/projects/{project_id}/rulepack")
def project_rulepack(project_id: str, db: DBSession):
    require_project(db, project_id)
    pack = H3RulebookRegistry().for_project(db, project_id)
    return {
        "rulepack_id": pack.id if pack else None,
        "rulepack_hash": pack.sha256 if pack else None,
        "status": "FROZEN" if pack else "LEGACY_COMPILER_PIN_ONLY",
    }


@router.post("/h3-rulebook/validate", response_model=RuleValidationReport)
def validate_request(body: RenderRequest, db: DBSession):
    pack = db.get(RulePack, body.rulepack_id)
    if not pack or not pack.approved_at:
        raise HTTPException(status_code=409, detail="RULEPACK_NOT_APPROVED")
    try:
        return H3RulebookRegistry().validate(body, pack)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


class StoryboardRequest(APIModel):
    """One complete-script storyboard generation request (five crew roles)."""

    document_id: str | None = None
    text: str | None = Field(default=None, max_length=60000)
    allow_remote_text: bool = False
    locked_story_facts: list[str] = Field(default_factory=list, max_length=100)
    confirm_characters: bool = False
    # Resume support: start at one crew role and reuse the artifacts the
    # earlier roles already produced.  A failed role is retried from itself
    # instead of paying for the whole chain again.
    start_role: Literal[
        "series_architecture", "drama_scene", "scene_board",
        "scriptwriter", "director", "cinematographer", "continuity_supervisor", "editor", "director_arbitration"
    ] | None = None
    resume_steps: dict[str, str] = Field(default_factory=dict, max_length=10)
    replace_interrupted_task_id: str | None = Field(default=None, max_length=36)
    # A refused answer that really arrived is a finished call, not an unknown
    # outcome: the user may authorize exactly one new request for the same
    # context, and the refused record is kept as SUPERSEDED history. Without a
    # named record the guard still refuses a silent replay.
    authorize_replay_task_id: str | None = Field(default=None, max_length=36)
    # The refusal this retry replaces, as a named lesson for the first call
    # (reason code plus the field that broke the rule).  It carries no answer
    # text and authorizes nothing: it only stops a retry from re-buying
    # the very refusal it was launched to repair.
    retry_lesson: dict | None = None
    production_context: dict | None = None
    consent_document_id: str | None = None
    consent_document_sha256: str | None = None
    # A draft storyboard is produced BEFORE style freezing and master
    # approval: it uses the project's saved style draft as the camera
    # language template and never blocks on missing masters.  Applying a
    # draft still runs the full apply-camera gates.
    draft: bool = False
    # The director lane's novel path (V4): the raw source of this unit is
    # adapted into a drama scene script BEFORE any crew role reads it.  An
    # imported finished script, and a unit that already has a confirmed scene
    # script, never set it.
    dramatize: bool = False


# The crew order. The chain and the resume request both walk this list.
STORYBOARD_CHAIN = (
    "scriptwriter", "director", "cinematographer", "continuity_supervisor", "editor",
)

# The drama layer (V4) runs before the crew, on the existing scriptwriter
# route: the architect ranks the confirmed plan once, then every scene is
# adapted before any crew role reads it.
DRAMA_STEPS = ("series_architecture", "drama_scene")
STORYBOARD_STEP_ROLES = {
    "series_architecture": "scriptwriter", "drama_scene": "scriptwriter",
    "scene_board": "director",
    "editor_edit_intent": "editor", "director_arbitration": "director",
}


def storyboard_step_role(step: str | None) -> str:
    """The crew role that answers one step of the chain."""
    step = step or "scriptwriter"
    return STORYBOARD_STEP_ROLES.get(step, step)

CONTRACT_REPAIR_NOTES = {
    "DIALOGUE_NOT_IN_USER_SCRIPT": (
        " The previous answer contained a spoken line that is not in the user's script. Copy every "
        "dialogue line character-for-character from the script text, keep its speaker and its "
        "punctuation, and write no line that the script does not contain."
    ),
    "ADAPTED_DIALOGUE_SPEAKER_NOT_IN_SOURCE_BEAT": (
        " The previous answer gave a spoken line to someone the beat does not contain. Every speaker "
        "of every line must be one of the characters listed in that beat."
    ),
    "ADAPTED_DIALOGUE_OUTSIDE_BEAT_WINDOW": (
        " The previous answer placed a spoken line outside its beat's time window. Keep every line "
        "inside its own beat window and never let two lines overlap."
    ),
    "LOCKED_FACTS_CHANGED": (
        " The previous answer changed a locked fact. Return the locked facts exactly as they were "
        "supplied, in the same order."
    ),
    "UNAPPROVED_ASSET_OR_UNKNOWN_BEAT": (
        " The previous answer referenced a shot's asset_ids that are not on the approved list, or a "
        "beat_id the breakdown does not contain. Copy every beat_id exactly from the breakdown and "
        "put only approved asset ids from the context into asset_ids; when no approved master exists "
        "for a character, leave asset_ids empty — the material stage prepares it, it is never "
        "invented here."
    ),
    "H3_STYLE_TRANSLATION_REQUIRED": (
        " The previous answer did not translate the frozen style into English. Provide prompt_style "
        "with one faithful English translation per frozen field, in the same order."
    ),
    "H3_LOCKED_FACT_TRANSLATION_REQUIRED": (
        " The previous answer did not translate the locked facts into English. Provide "
        "prompt_story_facts with exactly one faithful English translation per locked fact, in the "
        "same order."
    ),
    "ARBITRATION_ISSUE_COVERAGE": (
        " The previous arbitration did not rule on every issue. Return exactly one ruling per issue "
        "in arbitration_subject.issues: issue_index must run from 0 to the last issue index with no "
        "index missing and none repeated. Rule on every issue even when you judge it not_a_conflict; "
        "an issue you skip makes the whole arbitration unusable."
    ),
    "ARBITRATION_UNKNOWN_RULE": (
        " The previous arbitration cited a rule_id that is not in arbitration_subject.rule_ids. Every "
        "ruling must cite exactly one rule_id copied verbatim from that list."
    ),
}
"""What a bounded retry may add when the server refused the answer.

The note names the rule the answer broke and never carries the refused text:
a retry that repeats the same prompt repeats the same mistake.
"""


def _agent_step_delay_seconds() -> float:
    """The pause between two crew calls.

    Two real model calls back to back share the same provider connection and
    the same rate limit; the gap keeps the second call from starting while the
    first one is still settling, and gives the workbench a visible boundary
    between two steps.
    """
    try:
        return max(0.0, int(os.getenv("SHINE_AGENT_STEP_DELAY_MS", "1200")) / 1000)
    except ValueError:
        return 1.2


def _character_coverage(assets: list[dict], breakdown: dict) -> list[str]:
    """Characters without one uniquely matching approved character master.

    The rule mirrors ``validate_output`` for DirectorialPlan: every beat
    character must be covered by an approved, locked image/character asset,
    or the shots that need them cannot enter real production.
    """
    character_assets = [a for a in assets if a["kind"] == "image" and a["role"] == "character"]
    named: list[str] = []
    for beat in breakdown.get("beats", []):
        for name in beat.get("characters", []):
            for part in split_character_names(name if isinstance(name, str) else str(name)):
                if part not in named:
                    named.append(part)
        for line in beat.get("dialogue", []):
            speaker = line.get("speaker_id") if isinstance(line, dict) else getattr(line, "speaker_id", None)
            for part in split_character_names(speaker if isinstance(speaker, str) else None):
                if part not in named:
                    named.append(part)
    return [
        name for name in named
        if not is_narrator_speaker(name) and resolve_character_asset(name, character_assets) is None
    ]


def _location_coverage(assets: list[dict], location: str | None) -> list[str]:
    """Return [location] when no approved locked scene master matches it."""
    from shine.asset_identity import character_reference_key

    loc = (location or "").strip()
    if not loc:
        return []
    key = character_reference_key(loc)
    known = {
        character_reference_key(a.get("entity_id") or "")
        for a in assets
        if a.get("kind") == "image" and a.get("role") == "scene"
    }
    return [] if key in known else [loc]





def _storyboard_qa(db, project_id: str, steps: dict, *, draft: bool) -> dict | None:
    """L0 review of a generated storyboard, stored as its own versioned verdict.

    A draft is not a deliverable, so it is not judged as one.  The verdict never
    rewrites the plan and never fails the chain: an uncovered beat decides
    whether the result may be called ``PROPOSED`` or must be ``NEEDS_REVIEW``.
    """
    from shine.literary import flags, qa

    if draft or not {"scriptwriter", "director"} <= set(steps):
        return None
    try:
        mode = flags.mode("qa", db, project_id)
        if mode == "off":
            return None
        breakdown = db.get(AgentArtifact, steps["scriptwriter"]["artifact_id"])
        plan = db.get(AgentArtifact, steps["director"]["artifact_id"])
        if breakdown is None or plan is None:
            return None
        report = qa.check_beat_coverage(breakdown.payload_json, plan.payload_json)
        payload = {"source": "storyboard", "mode": mode,
                   "breakdown_artifact_id": breakdown.id,
                   "breakdown_sha256": breakdown.sha256,
                   "plan_artifact_id": plan.id, "plan_sha256": plan.sha256,
                   **report.as_dict()}
        artifact = AgentArtifact(
            project_id=project_id, kind=qa.REPORT_KIND, schema_version="1.0",
            payload_json=payload, sha256=digest(payload), producer_role="continuity_supervisor",
            source_task_id=plan.source_task_id,
            input_revision_ids=[breakdown.id, plan.id])
        db.add(artifact)
        db.flush()
        return {"mode": mode, "state": report.state, "artifact_id": artifact.id,
                "checks": [check.as_dict() for check in report.checks]}
    except Exception:  # noqa: BLE001 - a review never fails the chain
        logger.exception("storyboard_qa_failed project=%s", project_id)
        return {"state": "WARNING", "checks": [
            {"code": "QA_PENDING", "severity": "WARNING",
             "message": "分镜终校未能完成，已记录。", "evidence": {}}]}


@router.post("/projects/{project_id}/storyboard/generate", status_code=201)
def generate_storyboard(
    project_id: str,
    body: StoryboardRequest,
    request: Request,
    db: DBSession,
    gateway: Annotated[LLMGateway, Depends(llm_gateway)],
) -> dict:
    """Run the real crew chain on one complete script.

    scriptwriter -> director -> cinematographer -> continuity supervisor ->
    editor (frozen edit intent).  Every step is a real routed LLM call with
    its own task record and trace.  Characters without approved masters block
    the chain with an explicit missing list; nothing is auto-created.
    """
    import hashlib

    if body.replace_interrupted_task_id:
        raise HTTPException(409, "AGENT_UNKNOWN_OUTCOME_REQUIRES_RECONCILIATION")

    project = require_project(db, project_id)
    if body.authorize_replay_task_id:
        # Only a finished refusal whose answer really arrived may be replaced.
        # An unknown outcome keeps its reconciliation path, and a record from
        # another project or role is never a valid target.
        replay_target = db.get(AgentTaskRecord, body.authorize_replay_task_id)
        if (
            not replay_target
            or replay_target.project_id != project_id
            or replay_target.role_id != storyboard_step_role(body.start_role)
            or replay_target.status not in {"REJECTED", "FAILED"}
            or replay_target.trace.get("external_outcome") != "RESPONSE_RECEIVED"
            or replay_target.trace.get("is_mock") is True
        ):
            raise HTTPException(409, "STORYBOARD_REPLAY_TARGET_NOT_RESPONSE_RECEIVED")
    if not project.frozen_style_version_id and not body.draft:
        raise HTTPException(409, "STORYBOARD_STYLE_NOT_FROZEN")
    if body.document_id:
        document = db.get(ProjectDocument, body.document_id)
        if not document or document.project_id != project_id:
            raise HTTPException(404, "Script document not found in this project")
        script_text, source = document.text, f"document:{document.id}"
    elif body.text and body.text.strip():
        script_text, source = body.text.strip(), "inline"
    else:
        raise HTTPException(422, "STORYBOARD_SCRIPT_REQUIRED")

    if body.production_context is not None:
        from shine.materialprep.story import verified_production_context
        body.production_context = verified_production_context(db, project_id, script_text, body.production_context)
    needed_roles = ("scriptwriter", "director") if body.dramatize else STORYBOARD_CHAIN
    routes = {}
    for role in needed_roles:
        try:
            routes[role] = gateway.profile_for_role(db, role)
        except LLMError as exc:
            raise HTTPException(
                409, f"STORYBOARD_AGENT_ROUTE_MISSING:{role}:{exc.code}"
            ) from None
        if routes[role].kind != "mock" and not is_loopback_url(routes[role].base_url) and not body.allow_remote_text:
            raise HTTPException(403, "REMOTE_AGENT_CONSENT_REQUIRED")

    dispatcher = FilmAgentDispatcher(
        gateway, request.app.state.settings.data_dir,
        asset_root=_film_asset_root(request, db),
    )

    # A definitive contract rejection is a per-sample property of a real text
    # model, not an uncertain external outcome: the guard keeps the rejected
    # task record, and a bounded second call is allowed.  Uncertain outcomes
    # (timeouts, unknown server errors) are never replayed here.
    # A rate limit and a schema mismatch are answered-but-unusable results:
    # the provider refused or answered with something the contract rejected,
    # so one more call buys one new answer and never a second copy of one.
    RETRYABLE_REJECTIONS = {"CONTRACT_OR_POLICY_REJECTED", "AGENT_CALL_FAILED",
                            "LLM_RATE_LIMIT", "LLM_FORMAT"}

    steps: dict[str, dict] = {}
    rejections: list[dict] = []

    # Resume: reuse the artifacts the earlier roles already produced instead of
    # calling them again.  The server checks every referenced artifact: it must
    # belong to this project, carry the role's contract kind and not be stale.
    start_role = body.start_role or "scriptwriter"
    if start_role not in (*DRAMA_STEPS, "scene_board", *STORYBOARD_CHAIN, "director_arbitration"):
        raise HTTPException(422, "STORYBOARD_RESUME_ROLE_UNKNOWN")

    delay = _agent_step_delay_seconds()
    calls_in_request = 0
    # Everything this request records is newer than this instant; anything
    # older belongs to an earlier run and its reason is not this one's.
    request_started_at = utcnow()
    # The identity of the crew chain's requests.  On the drama path it is only
    # known once the scene script exists, so the drama steps carry their own.
    storyboard_request_sha256: str | None = None

    def _run(role: str, *, attempts: int = 3, repair_director: bool = False,
             request_sha256: str | None = None, **kwargs) -> dict:
        nonlocal calls_in_request
        # The named refusal this retry replaces (if any) travels with the
        # request so the first call starts already knowing it.
        lesson = body.retry_lesson
        if (role == storyboard_step_role(body.start_role)
                and (lesson or {}).get("reconciliation_outcome") == "USER_AUTHORIZED_NEW_REQUEST"):
            attempts = 1
        # The consent identity travels with EVERY crew call, not only with a
        # production-context request: the volume storyboard lane sends derived
        # script text with a document consent and no production context, and
        # dropping the fields here made the Dispatcher skip its per-role
        # consent guard entirely.
        if body.consent_document_id is not None:
            kwargs.update(consent_document_id=body.consent_document_id,
                          consent_document_sha256=body.consent_document_sha256)
        if body.production_context is not None:
            kwargs.update(production_context=body.production_context)
        last: ValueError | LLMError | None = None
        repair_visual_language = False
        repair_contract_note: str | None = None
        escalate_output_budget = False
        # A bounded retry of one crew call must be able to replace the record
        # that the *same* request just created.  Without this the guard sees the
        # first refusal and blocks the second attempt, so the designed retry
        # could never run.  The authorization is always the record this request
        # produced, never an unrelated one.
        authorized_replay = (body.authorize_replay_task_id
                             if role == storyboard_step_role(body.start_role) else None)
        if authorized_replay:
            # A retry arrives with the record it replaces.  That record's trace
            # is the last refusal, and the first call must already know it:
            # without this seed the 2026-11-15 scene-2 retry spent its first
            # call re-buying the same refusal, and when that call was then
            # truncated by an unrelated rule, the earlier lesson was dropped
            # and the scene answered the old mistake again.
            seed_row = db.get(AgentTaskRecord, authorized_replay)
            seed = (seed_row.trace or {}) if seed_row is not None else {}
            # Same test the run uses to authorize the replacement: an answer
            # arrived (the digest proves it) even when a local validator, not
            # the provider, produced the refusal.
            if (seed.get("external_outcome") == "RESPONSE_RECEIVED"
                    or seed.get("received_result_sha256")):
                from shine.agents.execution import retry_lesson_from_trace

                lesson = lesson or retry_lesson_from_trace(seed)
        if role == storyboard_step_role(body.start_role) and (lesson or {}).get(
                "rejection_reason_code"):
            # The lesson is prompt guidance only: it authorizes nothing and
            # carries no answer text, so a mock or an unauthorized lane may
            # still carry it — a retry that does not know the last refusal
            # simply buys it again.
            reason = lesson["rejection_reason_code"]
            repair_visual_language = (
                role in {"director", "cinematographer"}
                and (
                    reason == "VISUAL_TEXT_MUST_BE_PROMPT_LANGUAGE"
                    or bool((lesson or {}).get("visual_fields"))
                ))
            escalate_output_budget = lesson.get("provider_finish_reason") in {
                "length", "max_tokens", "content_filter"}
            repair_contract_note = _contract_repair_note(reason, lesson)
        for attempt in range(1, attempts + 1):
            if calls_in_request:
                # Leave a real gap between two crew calls, and between the
                # retry of one crew call and its next attempt.
                time.sleep(delay)
            calls_in_request += 1
            try:
                artifact = dispatcher.run(
                    db,
                    project_id,
                    role,
                    FilmRunRequest(**kwargs),
                    draft=body.draft,
                    repair_visual_language=repair_visual_language,
                    repair_contract_note=repair_contract_note,
                    repair_director=repair_director,
                    escalate_output_budget=escalate_output_budget,
                    replace_interrupted_task_id=(body.replace_interrupted_task_id
                        if role == body.start_role and role in {"director", "editor"} and not repair_director
                        and kwargs.get("tool") != "continuity_arbitration" else None),
                    authorize_replay_task_id=authorized_replay,
                    storyboard_request_sha256=request_sha256 or storyboard_request_sha256,
                )
                return {"artifact_id": artifact.id, "kind": artifact.kind,
                        "sha256": artifact.sha256, "attempt": attempt}
            except (ValueError, LLMError) as exc:
                last = exc
                code = str(exc)
                if code not in RETRYABLE_REJECTIONS or attempt == attempts:
                    raise
                failure = _rejection(role, exc, request_sha256)
                if failure.get("external_outcome") in {"UNKNOWN", "NOT_SENT"}:
                    # Nothing came back, or nothing was ever sent: another call
                    # would repeat the same refusal or buy the same answer
                    # twice.  Only a definite answer that arrived is worth one
                    # bounded retry.
                    raise
                # The next attempt replaces the refusal this request just
                # recorded, so the guard lets the bounded retry through.
                authorized_replay = failure.get("task_id") or authorized_replay
                # A lesson already learned in this request is kept, never
                # replaced: the 2026-11-15 scene-2 retry knew the visual
                # language refusal, its first call was then truncated, and
                # overwriting the lesson with the truncation's note made the
                # second call answer the old mistake again.
                if (role in {"director", "cinematographer"}
                        and (
                            failure.get("rejection_reason_code") == "VISUAL_TEXT_MUST_BE_PROMPT_LANGUAGE"
                            or bool(failure.get("visual_fields"))
                        )):
                    repair_visual_language = True
                # A truncated answer (finish_reason=length) is a budget miss, not
                # a content refusal: one bounded retry may spend up to the verified
                # output ceiling instead of re-buying the same truncation.  This
                # never raises max_tokens beyond what the model declared.
                if failure.get("provider_finish_reason") in {"length", "max_tokens", "content_filter"}:
                    escalate_output_budget = True
                # A refusal without a named reason repeats itself: the retry
                # has to say what the server refused, or the same answer is
                # bought twice and refused twice.  Notes from an earlier
                # attempt stay in place beside the new one.
                note = _contract_repair_note(failure.get("rejection_reason_code"), failure)
                if note and note not in (repair_contract_note or ""):
                    repair_contract_note = (repair_contract_note or "") + note
        raise last  # pragma: no cover - the loop always raises or returns

    def _visual_language_note(failure: dict) -> str:
        fields = [
            str(f).strip()
            for f in (failure.get("visual_fields") or [])
            if isinstance(f, str) and f.strip()
        ]
        if not fields and isinstance(failure.get("visual_field"), str) and failure["visual_field"].strip():
            fields = [failure["visual_field"].strip()]
        where = (
            f" The Chinese text was in {', '.join(fields[:8])}."
            if fields else ""
        )
        return (
            where + " Rewrite every affected field in English prose and re-check all visual, camera, "
            "blocking.placements[].posture, blocking.placements[].props, timeline, environment, "
            "entry_state, exit_state, and scene_stage fields (including all cuts): no Chinese names, "
            "titles, prop nouns, stage directions or lyrics outside dialogue blocks; refer to people by "
            "English role labels or {{Ck}} tokens, and write props in short English nouns (e.g. 'iron key'). "
            "A Chinese inscription the shot must show verbatim may stay only inside quotation marks "
            "(「」, “” or \"\"), never as bare prose."
        )

    def _invalid_assets_note(failure: dict) -> str:
        invalid_ids = [
            str(item).strip()
            for item in (failure.get("invalid_asset_ids") or [])
            if isinstance(item, str) and item.strip()
        ]
        if not invalid_ids and not failure.get("approved_assets_empty"):
            return ""
        if failure.get("approved_assets_empty"):
            return (
                " Note: context.assets is empty right now, so NO approved masters exist yet — set "
                "asset_ids to [] on EVERY shot (never put character names, {{Ck}} tokens, or guessed "
                f"ids such as {invalid_ids[:4]} into asset_ids)."
            )
        return (
            f" Remove unrecognized ids {invalid_ids[:4]} from shots[].asset_ids and list ONLY ids "
            "copied verbatim from context.assets."
        )

    def _contract_repair_note(reason: str | None, failure: dict) -> str | None:
        """The one instruction a retry may add, named by the refusal itself."""
        if reason == "LLM_FORMAT":
            path = failure.get("provider_schema_path")
            validator = failure.get("provider_schema_validator")
            where = f" (field {path}, rule {validator})" if path and validator else ""
            return (
                " The previous answer did not satisfy the JSON contract" + where + ". Return every "
                "required field of the contract with the right type and no extra keys, and return "
                "one JSON object only."
            )
        if reason == "VISUAL_TEXT_MUST_BE_PROMPT_LANGUAGE":
            return _visual_language_note(failure) + _invalid_assets_note(failure)
        if reason == "SCHEMA_VALIDATION_FAILED":
            formatted_errors: list[str] = []
            for item in (failure.get("schema_errors") or [])[:6]:
                if not isinstance(item, dict) or not item.get("path"):
                    continue
                parts: list[str] = []
                if isinstance(item.get("type"), str) and item["type"]:
                    parts.append(item["type"])
                if isinstance(item.get("expected"), str) and item["expected"]:
                    parts.append(f"expected: {item['expected']}")
                elif isinstance(item.get("min_length"), int):
                    parts.append(f"min_length: {item['min_length']}")
                elif isinstance(item.get("ge"), int | float):
                    parts.append(f"min: {item['ge']}")
                elif isinstance(item.get("le"), int | float):
                    parts.append(f"max: {item['le']}")
                detail = f" ({'; '.join(parts)})" if parts else ""
                formatted_errors.append(f"{item['path']}{detail}")
            where = f" at: {', '.join(formatted_errors)}" if formatted_errors else ""
            return (
                " The previous answer did not satisfy the JSON contract" + where + ". Return every "
                "required field of the contract with the exact canonical key name (such as "
                "dialogue[].speaker_id, camera.move, blocking.placements[].zone, "
                "blocking.placements[].facing, transition_motivation) and allowed literal/enum "
                "values, with no extra keys, and return one JSON object only."
            )
        if reason == "SHOT_DURATION_OVER_LIMIT":
            return (
                " The previous answer gave a shot longer than the per-shot ceiling. Every shot's "
                "duration_s must be at most the max_shot_seconds stated in the context (the H3 hard "
                "ceiling is 15 seconds). Split a longer beat into several shots or internal cuts, each "
                "within the ceiling, with cut start times strictly increasing inside the shot."
            )
        if reason == "EDITORIAL_TIMING_CONFLICT":
            # Without a cut table the director owns the durations and can
            # lengthen a shot; with one they are fixed facts it must copy.
            return (
                " The previous answer placed a spoken line outside its shot. Every shot's duration_s must "
                "contain the latest dialogue end_s of each beat it carries (its opening beat and every "
                "cut's beat), with a short tail after the last word. When the context carries an "
                "editorial_timing_plan its durations and cut offsets are fixed: copy every duration_s and "
                "start_s exactly and address each beat exactly once. Without one, lengthen that shot "
                "within the per-shot ceiling or move the beat into a shot that contains it, and never "
                "shorten a line or move it onto another beat."
            )
        if reason == "SHOT_LOCATION_UNKNOWN":
            return (
                " The previous answer named a place the context does not list. Set each shot's location "
                "to a name copied exactly from production_context.locations."
            )
        if reason == "CONTINUITY_CONFLICT":
            issues_list = failure.get("continuity_issues") or []
            detail = "; ".join(str(item).strip() for item in issues_list[:3] if str(item).strip())
            where = f": {detail}" if detail else ""
            return (
                " The previous directorial/camera plan had unresolved continuity conflict(s)" + where
                + ". Revise the shot blocking, character sightlines, and prop/object positions so "
                "physical state transitions stay strictly consistent across and within shots."
            )
        drama_note = _drama_repair_note(reason or "", failure)
        if drama_note:
            return drama_note
        if reason in continuity_engine.refusal_codes():
            details = failure.get("refusal_details") or []
            note = continuity_engine.repair_notes_for_refusals(details) or continuity_engine.repair_note(
                reason, details) or ""
            if failure.get("visual_fields") or failure.get("visual_field"):
                note += _visual_language_note(failure)
            if failure.get("invalid_asset_ids"):
                note += _invalid_assets_note(failure)
            return note or None
        note = CONTRACT_REPAIR_NOTES.get(reason or "")
        if reason == "UNAPPROVED_ASSET_OR_UNKNOWN_BEAT" and note is not None:
            note += _invalid_assets_note(failure)
        if reason == "DIALOGUE_NOT_IN_USER_SCRIPT" and isinstance(failure.get("offending_line"), str):
            note += (
                f" The refused line was: «{failure['offending_line']}». It does not appear in the "
                "script text; either replace it with the exact source line or remove it."
            )
        return note

    def _drama_repair_note(reason: str, failure: dict) -> str | None:
        """The repair note of a drama-layer refusal, in the verdict's own numbers."""
        details = [item for item in (failure.get("refusal_details") or []) if isinstance(item, dict)]
        first = details[0] if details else {}

        def refused(with_lines: bool = False) -> str:
            labels: list[str] = []
            for item in details:
                if "beat" not in item:
                    continue
                label = f"beat {item['beat'] + 1}"
                if with_lines and "line" in item:
                    label += f", line {item['line'] + 1}"
                if label not in labels:
                    labels.append(label)
            return " and ".join(labels[:6])

        omitted = ", ".join(
            dict.fromkeys(str(d.get("character")) for d in details if d.get("character"))
        ) or "a character"
        # The beat ceiling the gate itself read; a refusal stored before the
        # payload carried it falls back to the one verdict's default.
        from shine.literary.drama import max_beat_speech_seconds

        raw_ceiling = first.get("max_seconds")
        beat_ceiling = (
            float(raw_ceiling) if isinstance(raw_ceiling, int | float) and not isinstance(raw_ceiling, bool)
            else max_beat_speech_seconds()
        )
        lines = {
            "DRAMA_LOCATION_MISSING": (
                " The previous answer left location empty. Copy it from production_context.scene_slot.location."),
            "DRAMA_LOCATION_UNKNOWN": (
                f" The previous answer set the scene in a place the architecture did not register: "
                f"{first.get('location', '')}. Copy location exactly from "
                "production_context.scene_slot.location."),
            "DRAMA_BEATS_MISSING": (
                " The previous answer had no beats. Write the scene as at least one beat with a visible "
                "action."),
            "DRAMA_ENTRY_BRIDGE_MISSING": (
                f" The previous answer left entry_bridge empty for transition "
                f"'{first.get('transition', 'non-opening')}'. Write a concrete visible action, sound, "
                "or time/space anchor that bridges from the previous scene into this scene's opening beat."),
            "DRAMA_ACTION_MISSING": (
                f" The previous answer has a beat without a visible action ({refused()}). Give every beat the "
                "action a camera records."),
            "DRAMA_LINE_EMPTY": (
                f" The previous answer has an empty spoken line ({refused(True)}). Write each line or "
                "remove it."),
            "DRAMA_LINE_TOO_LONG": (
                f" The previous answer has a spoken line of {first.get('characters', '?')} characters "
                f"({first.get('seconds', '?')} s) in {refused(True)}; one line is at most 27 characters "
                "(6.5 s). Deliver it as two shorter lines in two beats, each with its own action, or write "
                "it shorter; never squeeze it into one."),
            "DRAMA_BEAT_SPEECH_TOO_LONG": (
                f" The previous answer put {first.get('seconds', '?')} s of speech in one beat "
                f"({refused()}); one beat carries at most {beat_ceiling:g} s. Move a line into its own "
                "beat with its own action."),
            "DRAMA_VISIBLE_CHARACTER_OMITTED": (
                f" The previous answer mentioned {omitted} "
                f"in visible_action ({refused() or 'a beat'}) without listing them in that beat's "
                "characters[]. List EVERY character who appears in visible_action or speaks in "
                "spoken_lines inside that beat's characters[] array."),
            "DRAMA_NARRATION_FORBIDDEN": (
                f" The previous answer included narrator line(s) in {refused(True) or 'the scene'}, "
                "but narration_level is 'none'. Remove every narrator/voice-over line and convey the "
                "information through on-screen character dialogue or visible action instead."),
            "DRAMA_NARRATION_RATIO_EXCEEDED": (
                f" The previous answer overused narration under narration_level='low': "
                f"{first.get('narration_lines', '?')} narrator lines (max {first.get('max_narration_lines', 2)}), "
                f"{first.get('narration_chars', '?')} narrator chars out of {first.get('total_spoken_chars', '?')} "
                f"total spoken chars ({first.get('narration_ratio_percent', '?')}%, max "
                f"{first.get('max_ratio_percent', 35)}%). Keep at most {first.get('max_narration_lines', 2)} brief "
                "narrator line(s) solely for opening orientation or time/place transitions, and convert "
                "the remaining exposition into crisp character dialogue."),
            "DRAMA_DIALOGUE_TOO_SPARSE": (
                f" The previous answer had too little informative dialogue for a "
                f"'{first.get('scene_conflict_mode', 'dialogue')}' scene: only "
                f"{first.get('spoken_beats', '?')}/{first.get('beats_total', '?')} beats carried speech "
                f"(need at least {first.get('min_spoken_beats', 2)} beats) with average non-narrator line "
                f"length {first.get('avg_dialogue_chars', '?')} chars (minimum "
                f"{first.get('min_avg_dialogue_chars', 6)} chars for dialogue/hybrid scenes). Rewrite "
                "key confrontation/exchange beats as concrete 8-24 character spoken lines that advance stakes "
                "or reveal facts, eliminating empty one-word filler."),
            "DRAMA_UNFILMABLE_ON_SCREEN_TEXT": (
                f" The previous answer placed unfilmable on-screen calligraphy, written text, or subtitle "
                f"instructions ('{first.get('matched', '')}') inside visible_action ({refused() or 'a beat'}). "
                "Video models distort rendered text: remove all on-screen text/calligraphy descriptions from "
                "visible_action and express the meaning through physical action, reaction, spoken dialogue, "
                "or (if allowed) off-screen narration."),
            "DRAMA_STATIC_PINGPONG": (
                f" The previous answer staged {first.get('run_length', 3)} consecutive static short-dialogue "
                f"beats ({refused() or 'consecutive beats'}) for the same cast ({first.get('characters', [])}) "
                "with no physical movement or prop state change. Merge short Q&A lines into a cohesive "
                "multi-line exchange beat or insert concrete blocking, doorway threshold crossing, or prop "
                "interaction."),
            "DRAMA_STAGING_ISOLATION_CONFLICT": (
                f" The previous answer violated staging isolation in {refused() or 'a beat'} "
                f"(staging_isolation={first.get('staging_isolation', 'shared_space')}, "
                f"reveal_visibility={first.get('reveal_visibility', 'none')}, "
                f"reason={first.get('reason', 'sightline_conflict')}): a private subzone or audience-only "
                "reveal was written as an open-window or face-to-face witness exposure. Keep uninvolved "
                "characters out of separate_subzone beats or add explicit physical concealment/back-turned blocking."),
            "DRAMA_PUBLIC_REVEAL_NO_REACTION": (
                f" The previous answer staged a public reveal with multiple on-screen characters "
                f"({first.get('characters', [])}) in {refused() or 'a beat'} without any visible witness "
                "reaction. Add concrete physical shock, flinch, step-back, or dropped-prop reaction inside "
                "that beat or in the immediately following beat."),
            "ARCHITECTURE_LOCATIONS_MISSING": (
                " The previous answer registered no place. locations needs one entry per distinct place "
                "the scenes are staged in."),
            "ARCHITECTURE_LOCATION_REPEATED": (
                " The previous answer registered one place twice. Merge aliases of one place into one "
                "entry with one name."),
            "ARCHITECTURE_EPISODE_REPEATED": (
                " The previous answer listed one episode twice. episodes has exactly one entry per "
                "episode_id of production_context.plan."),
            "ARCHITECTURE_EPISODE_COVERAGE": (
                " The previous answer did not address every episode of the plan exactly once: missing "
                f"{first.get('missing', [])}, not in the plan {first.get('unknown', [])}. Copy every "
                "episode_id from production_context.plan and invent none."),
            "ARCHITECTURE_SCENE_COVERAGE": (
                " The previous answer did not give every section of the plan exactly one slot: missing "
                f"{first.get('missing', [])}, not in the plan {first.get('unknown', [])}. Copy every "
                "section's production_section_id from production_context.plan into one scene_slots entry "
                "and invent none."),
            "ARCHITECTURE_LOCATION_UNKNOWN": (
                " The previous answer staged scenes in places it did not register: "
                f"{first.get('locations', [])}. Every scene_slots.location must be the name of one "
                "locations entry."),
            "ARCHITECTURE_TRANSITION_UNKNOWN": (
                " The previous answer used a transition_from_prev outside the contract. It is "
                "episode_open for the first scene of an episode and one of continuous_time, "
                "same_day_later, time_jump, location_switch, flashback_in, flashback_out otherwise."),
        }
        return lines.get(reason or "")

    def _rejection(role: str, exc: Exception, request_sha256: str | None = None) -> dict:
        rejection = {"role": role, "code": getattr(exc, "code", None) or str(exc) or "AGENT_CALL_FAILED"}
        details = getattr(exc, "details", {})
        if isinstance(details, dict) and details.get("external_outcome") in {"NOT_SENT", "UNKNOWN"}:
            rejection["external_outcome"] = details["external_outcome"]
        task_id = getattr(exc, "task_id", None)
        task = db.get(AgentTaskRecord, task_id) if isinstance(task_id, str) and task_id else None
        if task is not None and (task.project_id != project_id or task.role_id != role):
            task = None
        if task is None:
            rows = list(db.scalars(select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project_id,
                AgentTaskRecord.role_id == role,
            ).order_by(AgentTaskRecord.created_at.desc()).limit(20)))
            request = request_sha256 or storyboard_request_sha256
            matching = [row for row in rows if request
                        and row.trace.get("storyboard_request_sha256") == request]
            task = next((row for row in matching if row.status != "SUCCEEDED"),
                        matching[0] if matching else None)
        if task:
            rejection["task_id"] = task.id
            # The exact version the panel must present to reconcile this task.
            rejection["state_version"] = task.state_version
            reason = task.trace.get("rejection_reason_code")
            if reason and task.created_at >= request_started_at:
                # The precise reason the role's answer was refused, taken from
                # the record this request itself produced.  Without it the
                # operator only sees a generic code and cannot tell a contract
                # miss from an unrepairable request.  A record left by an
                # earlier run never masquerades as this refusal's reason.
                rejection["rejection_reason_code"] = reason
            # Which field of the contract the answer missed, named by the
            # record itself.  A JSON pointer and a validator name are not
            # provider text, so a retry may be told exactly what to repair.
            for key in ("provider_schema_path", "provider_schema_validator", "visual_field",
                        "offending_line", "provider_finish_reason"):
                value = task.trace.get(key)
                if isinstance(value, str) and value:
                    rejection[key] = value
            if isinstance(task.trace.get("schema_errors"), list):
                rejection["schema_errors"] = task.trace["schema_errors"]
            if isinstance(task.trace.get("visual_fields"), list):
                rejection["visual_fields"] = task.trace["visual_fields"]
            if isinstance(task.trace.get("invalid_asset_ids"), list):
                rejection["invalid_asset_ids"] = task.trace["invalid_asset_ids"]
            if isinstance(task.trace.get("approved_assets_empty"), bool):
                rejection["approved_assets_empty"] = task.trace["approved_assets_empty"]
            # What the server's own verdict refused (which beat, line or
            # section): computed numbers and indexes, so a retry may be told.
            if isinstance(task.trace.get("refusal_details"), list):
                rejection["refusal_details"] = task.trace["refusal_details"]
            outcome = task.trace.get("external_outcome")
            if outcome in {"NOT_SENT", "UNKNOWN"}:
                rejection["external_outcome"] = outcome
            # The deadline the call ran under and the phase it reached are the
            # facts that let the panel say "the model did not answer within N
            # seconds" rather than a generic connection label. They are read
            # from this same record, never invented by the display layer.
            timeout_s = task.trace.get("network_timeout_s")
            if isinstance(timeout_s, int | float) and not isinstance(timeout_s, bool) and timeout_s > 0:
                rejection["network_timeout_s"] = timeout_s
            phase = task.trace.get("phase")
            if isinstance(phase, str) and phase:
                rejection["phase"] = phase
            blocking = task.trace.get("blocking_task")
            if isinstance(blocking, dict) and blocking.get("task_id"):
                rejection["blocking_task"] = blocking
        return rejection

    # --- The drama layer (V4): the novel becomes a shooting script first -------
    #
    # On the director lane's raw-source path nothing is handed to the crew
    # until the scene exists as a drama scene script.  Both answers are the
    # ledger's facts: a scene already written for this unit, architecture and
    # frozen style is found and reused, so a retry after a later role failed
    # never buys the scene again, and a crash before the run recorded anything
    # loses nothing.
    if body.dramatize:
        from shine.literary.drama import architecture_brief
        from shine.materialprep import story

        base = body.production_context
        if base is None or not base.get("plan_sha256"):
            raise HTTPException(422, "STORYBOARD_DRAMA_REQUIRES_PLAN")
        raw_text = script_text
        outline = db.get(AgentArtifact, base["outline_artifact_id"])
        document = db.get(ProjectDocument, base["document_id"])
        plan = story.confirmed_plan(db, project_id, outline, {"plan_sha256": base["plan_sha256"]})
        writes_drama = body.start_role is None or body.start_role in DRAMA_STEPS
        active_step = "series_architecture"
        try:
            architecture = story.current_architecture(db, project_id, outline.sha256, plan.sha256)
            if architecture is None and writes_drama:
                brief = architecture_brief(outline.payload_json, plan.payload, document.text)
                body.production_context = story.verified_architecture_context(
                    db, project_id, brief,
                    {"outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
                     "plan_sha256": plan.sha256})
                step_sha = digest({"step": active_step, "production_context": body.production_context,
                                   "locked_story_facts": body.locked_story_facts})
                steps[active_step] = _run(
                    "scriptwriter", tool=active_step, brief=brief,
                    locked_story_facts=body.locked_story_facts,
                    allow_remote_text=body.allow_remote_text, request_sha256=step_sha)
                architecture = db.get(AgentArtifact, steps[active_step]["artifact_id"])
            if architecture is None:
                # A later role was asked to resume, but the plan has no
                # architecture: the run restarts from the step that writes it.
                raise HTTPException(409, "STORYBOARD_ARCHITECTURE_MISSING")
            steps["series_architecture"] = {"artifact_id": architecture.id, "kind": architecture.kind,
                                            "sha256": architecture.sha256}
            active_step = "drama_scene"
            scene = story.drama_scene_for(
                db, project_id, outline_sha256=outline.sha256, architecture_sha256=architecture.sha256,
                production_section_id=base["production_section_id"], source_offsets=base["source_offsets"],
                style_version_id=project.frozen_style_version_id)
            if scene is None and writes_drama:
                body.production_context = story.verified_production_context(
                    db, project_id, raw_text,
                    {**base, "architecture_artifact_id": architecture.id,
                     "architecture_sha256": architecture.sha256},
                    require_architecture=True)
                step_sha = digest({"step": active_step, "production_context": body.production_context,
                                   "locked_story_facts": body.locked_story_facts})
                steps[active_step] = _run(
                    "scriptwriter", tool=active_step, brief=raw_text,
                    locked_story_facts=body.locked_story_facts,
                    allow_remote_text=body.allow_remote_text, request_sha256=step_sha)
                scene = db.get(AgentArtifact, steps[active_step]["artifact_id"])
            if scene is None:
                raise HTTPException(409, "STORYBOARD_DRAMA_SCENE_MISSING")
        except (ValueError, LLMError) as exc:
            rejection = _rejection("scriptwriter", exc, digest(
                {"step": active_step, "production_context": body.production_context}))
            rejection["role"] = active_step
            rejections.append(rejection)
            return {
                "status": "REJECTED",
                "script_source": source,
                "steps": steps,
                "rejections": rejections,
                "failed_role": active_step,
                "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
            }
        steps["drama_scene"] = {"artifact_id": scene.id, "kind": scene.kind, "sha256": scene.sha256}
        # From here the scene script IS the script: the crew reads it, and the
        # source range the raw offsets name stays its immutable provenance.
        script_text = scene.payload_json["text"]
        body.production_context = story.verified_production_context(
            db, project_id, script_text,
            {**base, "architecture_artifact_id": architecture.id, "architecture_sha256": architecture.sha256,
             "creative_source": "drama_scene_script", "script_artifact_id": scene.id,
             "script_sha256": scene.sha256},
            require_architecture=True)

    storyboard_request_sha256 = digest({
        "project_id": project_id,
        "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
        "locked_story_facts": body.locked_story_facts,
        # The consent scope is part of the request identity: a request made
        # under one document consent may not be adopted under another.
        "consent_document_id": body.consent_document_id,
        "consent_document_sha256": body.consent_document_sha256,
        **({"production_context": body.production_context} if body.production_context is not None else {}),
        "style_version_id": project.frozen_style_version_id,
        "approved_asset_manifest": asset_context(db, project_id),
        "agent_routes": {role: text_provider_snapshot(routes[role]) for role in needed_roles},
    })

    if body.dramatize:
        for prior in db.scalars(select(AgentTaskRecord).where(
            AgentTaskRecord.project_id == project_id,
            AgentTaskRecord.role_id.in_(needed_roles),
        )):
            if prior.trace.get("storyboard_request_sha256") != storyboard_request_sha256:
                continue
            unresolved = (
                prior.status in {"RUNNING", "NEEDS_REVIEW", "RECONCILING"}
                or prior.status == "REJECTED" and prior.error_code in UNKNOWN_CODES
                and prior.trace.get("external_outcome") != "NOT_SENT"
                or prior.status == "ABANDONED" and prior.trace.get("external_outcome") == "UNKNOWN"
            )
            if unresolved and prior.trace.get("is_mock") is not True:
                code = ("AGENT_REQUEST_REPLAY_BLOCKED" if prior.status == "ABANDONED"
                        else "AGENT_REQUEST_RECONCILIATION_REQUIRED")
                return {
                    "status": "REJECTED",
                    "script_source": source,
                    "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
                    "steps": steps,
                    "missing_characters": [],
                    "rejections": [{"role": prior.role_id, "code": code, "task_id": prior.id,
                                    "state_version": prior.state_version,
                                    "external_outcome": prior.trace.get("external_outcome"),
                                    "blocking_task": {"task_id": prior.id, "status": prior.status,
                                                      "external_outcome": prior.trace.get("external_outcome"),
                                                      "phase": prior.trace.get("phase")}}],
                    "failed_role": prior.role_id,
                    "resume_steps": dict(body.resume_steps or {}),
                }
        try:
            steps["scene_board"] = _run(
                "director",
                tool="scene_board",
                brief=script_text,
                input_revision_ids=[scene.id],
                locked_story_facts=body.locked_story_facts,
                allow_remote_text=body.allow_remote_text,
                request_sha256=storyboard_request_sha256,
            )
        except (ValueError, LLMError) as exc:
            db.rollback()
            rejection = _rejection("director", exc, storyboard_request_sha256)
            rejection["role"] = "scene_board"
            rejections.append(rejection)
            return {
                "status": "REJECTED",
                "script_source": source,
                "steps": steps,
                "rejections": rejections,
                "failed_role": "scene_board",
                "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
            }
        board_artifact = db.get(AgentArtifact, steps["scene_board"]["artifact_id"])
        board_payload = board_artifact.payload_json
        scene_beats_for_cov = {
            "beats": [
                {
                    "characters": beat.get("characters") or [],
                    "dialogue": [
                        {"speaker_id": line.get("speaker") or ""}
                        for line in (beat.get("spoken_lines") or [])
                    ],
                }
                for beat in (scene.payload_json.get("beats") or [])
            ]
        }
        assets_ctx = asset_context(db, project_id)
        missing = _character_coverage(assets_ctx, scene_beats_for_cov)
        used_locations: list[str] = []
        for candidate in [
            scene.payload_json.get("location"),
            *[shot.get("location") for shot in (board_payload.get("shots") or []) if isinstance(shot, dict)],
        ]:
            loc_name = str(candidate or "").strip()
            if loc_name and loc_name not in used_locations:
                used_locations.append(loc_name)
        missing_locations = []
        for loc_name in used_locations:
            for item in _location_coverage(assets_ctx, loc_name):
                if item not in missing_locations:
                    missing_locations.append(item)
        material_requirements: dict = {"characters": [], "locations": [], "note": ""}
        if missing or missing_locations:
            material_requirements = {
                "characters": list(missing),
                "locations": list(missing_locations),
                "note": "这些角色或场景还没有已确认的主素材；落镜不因此停下，但真实开拍前需要先准备、"
                        "确认并锁定对应主素材，否则用到这些角色或地点的镜头会停在素材缺口上。",
            }
        add_audit(
            db, "film-agent", "STORYBOARD_GENERATED", "project", project.id,
            {
                "script_source": source,
                "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
                "steps": {name: step["sha256"] for name, step in steps.items()},
                "blocked_by_continuity": False,
                "arbitrated_by": None,
            },
            project_id=project_id,
        )
        db.commit()
        return {
            "status": "PROPOSED",
            "script_source": source,
            "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
            "steps": steps,
            "missing_characters": list(missing),
            "missing_locations": list(missing_locations),
            "material_requirements": material_requirements,
            "rejections": [],
            "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
            "continuity_issues": [],
            "board_warnings": list(board_payload.get("warnings") or []),
            "prompt_story_facts": board_payload.get("prompt_story_facts", []),
            "prompt_style": board_payload.get("prompt_style"),
            "next": {
                "apply_camera": {
                    "board_artifact_id": steps["scene_board"]["artifact_id"],
                }
            },
            "user_actions_required": ["APPLY_CAMERA"],
        }

    if start_role != "scriptwriter":
        frozen_style = (
            db.get(StyleVersion, project.frozen_style_version_id) if project.frozen_style_version_id else None
        )
        _, ratio = _effective_narrative_policy(frozen_style.snapshot if frozen_style else None)
        explicit_ratio = frozen_style.snapshot.get("dialogue_ratio_percent") if frozen_style else None
        prior_roles = (STORYBOARD_CHAIN if start_role == "director_arbitration"
                       else STORYBOARD_CHAIN[:STORYBOARD_CHAIN.index(start_role)]
                       if start_role in STORYBOARD_CHAIN else [])
        for role in prior_roles:
            step_name = "editor_edit_intent" if role == "editor" else role
            artifact_id = (body.resume_steps or {}).get(step_name)
            if not artifact_id:
                raise HTTPException(409, f"STORYBOARD_RESUME_STEP_MISSING:{role}")
            artifact = db.get(AgentArtifact, artifact_id)
            expected_kind = "EditIntentPlan" if role == "editor" else FilmAgentRegistry.roles[role][1].__name__
            if (
                not artifact
                or artifact.project_id != project_id
                or artifact.stale
                or artifact.kind != expected_kind
            ):
                raise HTTPException(409, f"STORYBOARD_RESUME_STEP_INVALID:{role}")
            if role == "scriptwriter":
                task = db.get(AgentTaskRecord, artifact.source_task_id)
                previous_ratio = (task.trace.get("dialogue_coverage") or {}).get("target_percent") if task else None
                if previous_ratio is None:
                    if explicit_ratio is not None:
                        raise HTTPException(409, "STORYBOARD_DIALOGUE_RATIO_CHANGED")
                elif previous_ratio != ratio:
                    raise HTTPException(409, "STORYBOARD_DIALOGUE_RATIO_CHANGED")
            steps[step_name] = {"artifact_id": artifact.id, "kind": artifact.kind, "sha256": artifact.sha256}

    if start_role == "director_arbitration":
        lineage = [steps[role]["artifact_id"] for role in (
            "scriptwriter", "director", "cinematographer", "continuity_supervisor", "editor_edit_intent")]
        for index, artifact_id in enumerate(lineage[1:], start=1):
            artifact = db.get(AgentArtifact, artifact_id)
            inputs_match = artifact.input_revision_ids == lineage[:index]
            if index == 1 and len(artifact.input_revision_ids) == 5:
                repair_inputs = [db.get(AgentArtifact, item) for item in artifact.input_revision_ids]
                inputs_match = (artifact.input_revision_ids[0] == lineage[0]
                                and all(item and item.project_id == project_id and not item.stale
                                        and item.sha256 == digest(item.payload_json) for item in repair_inputs)
                                and [item.kind for item in repair_inputs] == ["ScriptBreakdown", "DirectorialPlan",
                                    "CameraPlan", "ContinuityReport", "ContinuityArbitration"])
            if not inputs_match or artifact.sha256 != digest(artifact.payload_json):
                raise HTTPException(409, "STORYBOARD_RESUME_LINEAGE_INVALID")

    recovered_director = None
    recovered_editor = None
    for prior in db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id.in_(needed_roles),
    )):
        if prior.trace.get("storyboard_request_sha256") != storyboard_request_sha256:
            continue
        # A historical replacement result may be adopted after its successful
        # response was durably recorded. This path only reads the artifact and
        # never authorizes another provider request.
        receipt = db.get(AppSetting, f"film-replacement:{prior.id}")
        replacement = db.get(AgentTaskRecord, receipt.value.get("replacement_task_id")) if receipt else None
        writer_id = (body.resume_steps or {}).get("scriptwriter")
        candidate = db.scalar(select(AgentArtifact).where(
            AgentArtifact.source_task_id == replacement.id,
            AgentArtifact.kind == "DirectorialPlan",
        )) if replacement else None
        requested_director_id = (body.resume_steps or {}).get("director")
        requested_director = db.get(AgentArtifact, requested_director_id) if requested_director_id else None
        repair_source = db.get(AgentTaskRecord, requested_director.source_task_id) if requested_director else None
        valid_repair = bool(candidate and requested_director and repair_source
            and requested_director.project_id == project_id and requested_director.kind == "DirectorialPlan"
            and not requested_director.stale and requested_director.sha256 == digest(requested_director.payload_json)
            and len(requested_director.input_revision_ids) == 5
            and requested_director.input_revision_ids[:2] == [writer_id, candidate.id]
            and repair_source.project_id == project_id and repair_source.role_id == "director"
            and repair_source.status == "SUCCEEDED"
            and repair_source.trace.get("storyboard_request_sha256") == storyboard_request_sha256
            and repair_source.trace.get("output_hash") == requested_director.sha256)
        if (body.start_role and body.start_role != "scriptwriter" and writer_id
                and prior.role_id == "director" and prior.status == "ABANDONED"
                and prior.trace.get("local_interruption_verified") is True
                and prior.trace.get("external_outcome") == "UNKNOWN"
                and prior.trace.get("input_revision_ids") == [writer_id]
                and replacement and replacement.project_id == project_id
                and replacement.role_id == "director" and replacement.status == "SUCCEEDED"
                and replacement.trace.get("storyboard_request_sha256") == storyboard_request_sha256
                and replacement.trace.get("input_revision_ids") == [writer_id]
                and candidate and candidate.project_id == project_id and not candidate.stale
                and candidate.producer_role == "director" and candidate.input_revision_ids == [writer_id]
                and candidate.sha256 == digest(candidate.payload_json)
                and replacement.trace.get("output_hash") == candidate.sha256
                and (not requested_director_id or requested_director_id == candidate.id or valid_repair)):
            if recovered_director and recovered_director.id != candidate.id:
                raise HTTPException(409, "STORYBOARD_RECOVERY_AMBIGUOUS")
            recovered_director = candidate
            continue
        # Reuse an already-recorded editor result from a historical run only
        # when its artifact and input lineage are still intact.
        if (body.start_role and body.start_role != "scriptwriter" and prior.role_id == "editor"
                and prior.status == "ABANDONED" and prior.trace.get("local_interruption_verified") is True
                and prior.trace.get("external_outcome") == "UNKNOWN"):
            editor_receipt = db.get(AppSetting, f"film-replacement:{prior.id}")
            editor_replacement = (db.get(AgentTaskRecord, editor_receipt.value.get("replacement_task_id"))
                                  if editor_receipt else None)
            editor_artifact = db.scalar(select(AgentArtifact).where(
                AgentArtifact.source_task_id == editor_replacement.id,
                AgentArtifact.kind == "EditIntentPlan",
            )) if editor_replacement else None
            selected_editor_id = (body.resume_steps or {}).get("editor_edit_intent")
            valid_editor = bool(
                editor_replacement and editor_artifact
                and selected_editor_id == editor_artifact.id
                and editor_replacement.project_id == project_id and editor_replacement.role_id == "editor"
                and editor_replacement.status == "SUCCEEDED"
                and editor_replacement.trace.get("storyboard_request_sha256") == storyboard_request_sha256
                and editor_replacement.trace.get("input_revision_ids") == prior.trace.get("input_revision_ids")
                and editor_artifact.project_id == project_id and not editor_artifact.stale
                and editor_artifact.producer_role == "editor"
                and editor_artifact.input_revision_ids == prior.trace.get("input_revision_ids")
                and editor_artifact.sha256 == digest(editor_artifact.payload_json)
                and editor_replacement.trace.get("output_hash") == editor_artifact.sha256
            )
            if valid_editor:
                recovered_editor = editor_artifact
                continue
        unresolved = (
            prior.status in {"RUNNING", "NEEDS_REVIEW", "RECONCILING"}
            or prior.status == "REJECTED" and prior.error_code in UNKNOWN_CODES
            and prior.trace.get("external_outcome") != "NOT_SENT"
            or prior.status == "ABANDONED" and prior.trace.get("external_outcome") == "UNKNOWN"
        )
        if unresolved and prior.trace.get("is_mock") is not True:
            code = ("AGENT_REQUEST_REPLAY_BLOCKED" if prior.status == "ABANDONED"
                    else "AGENT_REQUEST_RECONCILIATION_REQUIRED")
            return {
                "status": "REJECTED",
                "script_source": source,
                "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
                "steps": steps,
                "missing_characters": [],
                # The version travels with the task: the panel reconciles this
                # exact record, and without the version it could not ask.
                "rejections": [{"role": prior.role_id, "code": code, "task_id": prior.id,
                                "state_version": prior.state_version,
                                "external_outcome": prior.trace.get("external_outcome"),
                                "blocking_task": {"task_id": prior.id, "status": prior.status,
                                                  "external_outcome": prior.trace.get("external_outcome"),
                                                  "phase": prior.trace.get("phase")}}],
                "failed_role": prior.role_id,
                # Keep the validated resume selection so reconciliation can
                # inspect the original task without changing its identity.
                "resume_steps": dict(body.resume_steps or {}),
            }

    if recovered_director and start_role == "director":
        steps["director"] = {"artifact_id": recovered_director.id, "kind": recovered_director.kind,
                             "sha256": recovered_director.sha256}
    if recovered_editor and start_role == "editor":
        steps["editor_edit_intent"] = {"artifact_id": recovered_editor.id, "kind": recovered_editor.kind,
                                       "sha256": recovered_editor.sha256}

    try:
        if "scriptwriter" not in steps:
            steps["scriptwriter"] = _run(
                "scriptwriter",
                brief=script_text,
                locked_story_facts=body.locked_story_facts,
                allow_remote_text=body.allow_remote_text,
            )
    except (ValueError, LLMError) as exc:
        rejections.append(_rejection("scriptwriter", exc))
        return {
            "status": "REJECTED",
            "script_source": source,
            "steps": steps,
            "rejections": rejections,
            "failed_role": "scriptwriter",
            "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
        }

    breakdown_artifact = db.get(AgentArtifact, steps["scriptwriter"]["artifact_id"])
    breakdown = breakdown_artifact.payload_json
    writer_task = db.get(AgentTaskRecord, breakdown_artifact.source_task_id)
    missing = _character_coverage(
        asset_context(db, project_id),
        breakdown,
    )
    if body.confirm_characters and "director" not in steps and character_binding.script_characters(breakdown):
        return {
            "status": "AWAITING_CHARACTER_CONFIRMATION",
            "script_source": source,
            "steps": steps,
            "missing_characters": missing,
            "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
            "action": "CONFIRM_CHARACTER_BINDINGS_THEN_RESUME_DIRECTOR",
        }
    # 分镜提出的是**需求**，不是素材：缺哪个角色主素材被如实记下来，交给
    # 素材层去准备。剧本与分镜不因为素材库还没备齐而停下——素材是为
    # 剧本和分镜服务的，需求先立起来，素材再跟上。落镜与导演包冻结仍然
    # 会逐镜校验这些需求是否已被满足。
    material_requirements: dict = {"characters": [], "note": ""}
    if missing:
        material_requirements = {
            "characters": list(missing),
            "note": "这些角色还没有已确认的主素材；落镜不因此停下，但真实开拍前需要先准备、"
                    "确认并锁定主素材，否则用到这些角色的镜头会停在素材缺口上。",
        }

    def _run_step(name: str, role: str, **kwargs) -> dict:
        """Run one crew role unless a resumed step already produced it."""
        if name in steps:
            return steps[name]
        return _run(role, **kwargs)

    active_role = "director"
    storyboard_qa: dict | None = None
    try:
        steps["director"] = _run_step(
            "director", "director",
            brief=script_text,
            input_revision_ids=[steps["scriptwriter"]["artifact_id"]],
            locked_story_facts=body.locked_story_facts,
            allow_remote_text=body.allow_remote_text,
        )
        storyboard_qa = _storyboard_qa(db, project_id, steps, draft=body.draft)
        active_role = "cinematographer"
        steps["cinematographer"] = _run_step(
            "cinematographer", "cinematographer",
            brief=script_text,
            locked_story_facts=body.locked_story_facts,
            input_revision_ids=[steps["scriptwriter"]["artifact_id"], steps["director"]["artifact_id"]],
            allow_remote_text=body.allow_remote_text,
        )
        active_role = "continuity_supervisor"
        steps["continuity_supervisor"] = _run_step(
            "continuity_supervisor", "continuity_supervisor",
            brief=script_text,
            locked_story_facts=body.locked_story_facts,
            # The script breakdown is part of the review basis: without it the
            # supervisor cannot see the dialogue structure and would flag the
            # dialogue it cannot see as unverifiable.
            input_revision_ids=[
                steps["scriptwriter"]["artifact_id"],
                steps["director"]["artifact_id"],
                steps["cinematographer"]["artifact_id"],
            ],
            allow_remote_text=body.allow_remote_text,
        )
        active_role = "editor"
        steps["editor_edit_intent"] = _run_step(
            "editor_edit_intent", "editor",
            tool="edit_intent",
            brief=script_text,
            locked_story_facts=body.locked_story_facts,
            input_revision_ids=[steps["scriptwriter"]["artifact_id"], steps["director"]["artifact_id"],
                                steps["cinematographer"]["artifact_id"],
                                steps["continuity_supervisor"]["artifact_id"]],
            allow_remote_text=body.allow_remote_text,
        )
    except (ValueError, LLMError) as exc:
        db.rollback()
        rejections.append(_rejection(active_role, exc))
        return {
            "status": "REJECTED",
            "script_source": source,
            "missing_characters": missing,
            "steps": steps,
            "rejections": rejections,
            "failed_role": active_role,
            "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
        }

    continuity = db.get(AgentArtifact, steps["continuity_supervisor"]["artifact_id"]).payload_json
    reported = list(continuity.get("issues") or [])
    # A master the material stage has not prepared yet is a request for that
    # stage, never a continuity conflict: the storyboard names what it needs,
    # the shot lands anyway and H3 generates what is missing.  Only real
    # conflicts are arbitrated and only real conflicts block the unit.
    requests = material_request_issues(
        db, project_id, db.get(AgentArtifact, steps["director"]["artifact_id"]).payload_json, reported)
    issues = [issue for issue in reported if issue not in requests]
    arbitration = None
    if issues:
        # The roles of the crew contradict each other.  The role that owns the
        # shots arbitrates, once, on the official criteria of the locked rule
        # pack; a contradiction that nobody can rule away still needs a human.
        try:
            ruling = _run(
                "director",
                tool="continuity_arbitration",
                brief=script_text,
                locked_story_facts=body.locked_story_facts,
                input_revision_ids=[
                    steps["director"]["artifact_id"],
                    steps["cinematographer"]["artifact_id"],
                    steps["continuity_supervisor"]["artifact_id"],
                ],
                allow_remote_text=body.allow_remote_text,
            )
        except (ValueError, LLMError) as exc:
            db.rollback()
            arbitration_rejection = _rejection("director", exc)
            arbitration_rejection["role"] = "director_arbitration"
            rejections.append(arbitration_rejection)
            return {
                "status": "REJECTED",
                "script_source": source,
                "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
                "steps": steps,
                "missing_characters": [],
                "rejections": rejections,
                "continuity_issues": issues,
                "failed_role": "director_arbitration",
                "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
            }
        steps["director_arbitration"] = ruling
        arbitration = db.get(AgentArtifact, ruling["artifact_id"]).payload_json
    blocked = bool(issues) and not _arbitration_releases(arbitration, issues)
    if not issues and not requests and continuity.get("recommendation") != "proceed_to_preflight":
        # No issue to arbitrate, but the supervisor still asked for a human.
        blocked = True
    repair_failure = None
    if blocked and arbitration and any(r.get("verdict") == "conflict" for r in arbitration.get("rulings", [])):
        # One bounded repair round creates new proposals; no master, frozen style,
        # prior artifact or user approval is overwritten. Unknown outcomes stop.
        original_steps = dict(steps)
        repair_role = "director"
        try:
            common = {"brief": script_text, "locked_story_facts": body.locked_story_facts,
                      "allow_remote_text": body.allow_remote_text}
            steps["director"] = _run("director", repair_director=True, **common, input_revision_ids=[
                original_steps["scriptwriter"]["artifact_id"], original_steps["director"]["artifact_id"],
                original_steps["cinematographer"]["artifact_id"],
                original_steps["continuity_supervisor"]["artifact_id"],
                original_steps["director_arbitration"]["artifact_id"],
            ])
            repair_role = "cinematographer"
            steps["cinematographer"] = _run("cinematographer", **common, input_revision_ids=[
                steps["scriptwriter"]["artifact_id"], steps["director"]["artifact_id"]])
            repair_role = "continuity_supervisor"
            steps["continuity_supervisor"] = _run("continuity_supervisor", **common, input_revision_ids=[
                steps["scriptwriter"]["artifact_id"], steps["director"]["artifact_id"],
                steps["cinematographer"]["artifact_id"]])
            repair_role = "editor"
            steps["editor_edit_intent"] = _run("editor", tool="edit_intent", **common, input_revision_ids=[
                steps["scriptwriter"]["artifact_id"], steps["director"]["artifact_id"],
                steps["cinematographer"]["artifact_id"], steps["continuity_supervisor"]["artifact_id"]])
            continuity = db.get(AgentArtifact, steps["continuity_supervisor"]["artifact_id"]).payload_json
            reported = list(continuity.get("issues") or [])
            # A master the material stage has not prepared yet is a request for
            # that stage, never a continuity conflict: the shot still lands and
            # H3 generates what is missing.  Only real conflicts are arbitrated
            # and only real conflicts block the unit.
            requests = material_request_issues(
                db, project_id, db.get(AgentArtifact, steps["director"]["artifact_id"]).payload_json, reported)
            issues = [issue for issue in reported if issue not in requests]
            arbitration = None
            steps.pop("director_arbitration", None)
            if issues:
                repair_role = "director_arbitration"
                steps["director_arbitration"] = _run("director", tool="continuity_arbitration", **common,
                    input_revision_ids=[steps["director"]["artifact_id"], steps["cinematographer"]["artifact_id"],
                                        steps["continuity_supervisor"]["artifact_id"]])
                arbitration = db.get(AgentArtifact, steps["director_arbitration"]["artifact_id"]).payload_json
            blocked = (bool(issues) and not _arbitration_releases(arbitration, issues)) or (
                not issues and not requests and continuity.get("recommendation") != "proceed_to_preflight")
            if (storyboard_qa or {}).get("state") == "HARD_BLOCK":
                blocked = True
        except (ValueError, LLMError) as exc:
            db.rollback()
            failure = _rejection("director" if repair_role == "director_arbitration" else repair_role, exc)
            failure["role"] = repair_role
            if failure.get("external_outcome") == "UNKNOWN" or failure["code"] in {
                "AGENT_REQUEST_RECONCILIATION_REQUIRED", "AGENT_REQUEST_REPLAY_BLOCKED",
                "LLM_TIMEOUT", "LLM_CONNECTION", "LLM_SERVER",
            }:
                return {"status": "REJECTED", "script_source": source, "steps": steps,
                        "rejections": [failure], "failed_role": repair_role,
                        "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
                        "continuity_issues": issues}
            repair_failure = failure
            steps = original_steps
            continuity = db.get(AgentArtifact, steps["continuity_supervisor"]["artifact_id"]).payload_json
            issues = list(continuity.get("issues") or [])
            arbitration = db.get(AgentArtifact, steps["director_arbitration"]["artifact_id"]).payload_json
            blocked = True
    add_audit(
        db, "film-agent", "STORYBOARD_GENERATED", "project", project.id,
        {
            "script_source": source,
            "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
            "steps": {name: step["sha256"] for name, step in steps.items()},
            "blocked_by_continuity": blocked,
            "arbitrated_by": "director" if arbitration else None,
        },
        project_id=project_id,
    )
    db.commit()
    return {
        "status": "NEEDS_REVIEW" if blocked else "PROPOSED",
        "script_source": source,
        "script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
        "steps": steps,
        "missing_characters": list(missing),
        "material_requirements": material_requirements,
        "rejections": [],
        "resume_steps": {role: step["artifact_id"] for role, step in steps.items()},
        "continuity_issues": continuity.get("issues", []),
        "qa": storyboard_qa,
        "repair_failure": repair_failure,
        "editorial_timing_preview": editorial_timing_preview(script_text),
        "dialogue_coverage": writer_task.trace.get("dialogue_coverage") if writer_task else None,
        "prompt_story_facts": breakdown.get("prompt_story_facts", []),
        "prompt_style": breakdown.get("prompt_style"),
        "continuity_arbitration": (
            {"artifact_id": steps["director_arbitration"]["artifact_id"],
             "rulings": arbitration.get("rulings", []),
             "recommendation": arbitration.get("recommendation"),
             "released": _arbitration_releases(arbitration, issues)}
            if arbitration else None
        ),
        "next": {
            "apply_camera": {
                "camera_artifact_id": steps["cinematographer"]["artifact_id"],
                "continuity_artifact_id": steps["continuity_supervisor"]["artifact_id"],
                "edit_intent_artifact_id": steps["editor_edit_intent"]["artifact_id"],
                "arbitration_artifact_id": (
                    steps["director_arbitration"]["artifact_id"] if arbitration else None
                ),
            }
        },
        "user_actions_required": ["APPLY_CAMERA"] if not blocked else ["RESOLVE_CONTINUITY_ISSUES"],
    }


class CharacterBindingRequest(APIModel):
    """Ask which uploaded master answers each character the script named."""

    breakdown_artifact_id: str | None = None


class CharacterBindingConfirm(APIModel):
    """The user's own answer: this script character is this master, under this name."""

    script_name: str = Field(min_length=1, max_length=80)
    asset_id: str = Field(min_length=1, max_length=36)
    name: str = Field(min_length=1, max_length=80)


class CharacterBindingApply(APIModel):
    breakdown_artifact_id: str = Field(min_length=1, max_length=36)
    bindings: list[CharacterBindingConfirm] = Field(default_factory=list, max_length=32)


def _character_masters(db: Session, project_id: str) -> list[dict]:
    """Every character image of the project, confirmed or not.

    The naming step happens before the material is frozen, so an image the
    user has not confirmed yet still has to be offered.
    """
    rows = db.scalars(
        select(Asset)
        .where(Asset.project_id == project_id, Asset.kind == "image", Asset.role == "character")
        .order_by(Asset.created_at, Asset.id)
    ).all()
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "role": row.role,
            "filename": row.filename,
            "entity_id": row.entity_id,
            "tags": list(row.tags or []),
            "approved": bool(row.approved),
            "locked": bool(row.locked),
        }
        for row in rows
    ]


def _load_breakdown(db: Session, project_id: str, artifact_id: str | None) -> AgentArtifact:
    if artifact_id:
        artifact = db.get(AgentArtifact, artifact_id)
    else:
        artifact = db.scalar(
            select(AgentArtifact)
            .where(
                AgentArtifact.project_id == project_id,
                AgentArtifact.kind == "ScriptBreakdown",
                AgentArtifact.stale.is_(False),
            )
            .order_by(
                AgentArtifact.created_at.desc(),
                literal_column("agent_artifacts.rowid").desc(),
            )
            .limit(1)
        )
    if not artifact or artifact.project_id != project_id or artifact.kind != "ScriptBreakdown":
        raise HTTPException(404, "Script breakdown not found in this project")
    if artifact.stale:
        raise HTTPException(409, "SCRIPT_BREAKDOWN_STALE")
    return artifact


@router.post("/projects/{project_id}/storyboard/character-binding/proposal", status_code=201)
def character_binding_proposal(project_id: str, body: CharacterBindingRequest, db: DBSession) -> dict:
    """Propose, for every character the script names, which master answers it.

    The proposal is a reading of the user's own uploads.  It never approves,
    locks or replaces an asset, and the user still confirms every row.
    """
    require_project(db, project_id)
    breakdown = _load_breakdown(db, project_id, body.breakdown_artifact_id)
    payload = breakdown.payload_json or {}
    characters = character_binding.script_characters(payload)
    masters = _character_masters(db, project_id)
    proposals = character_binding.propose_bindings(characters, masters)
    proposed_names = payload.get("character_names") or {}
    for row in proposals:
        name = proposed_names.get(row["script_name"])
        if isinstance(name, str) and name.strip() and len(name.strip()) <= 80:
            row["suggested_name"] = name.strip()
    confirmed_rows = payload.get("character_bindings") or []
    approved_masters = asset_context(db, project_id)
    already_confirmed = bool(confirmed_rows) and {row.get("name") for row in confirmed_rows} == set(characters)
    already_confirmed = already_confirmed and all(
        (resolve_character_asset(row.get("name"), approved_masters) or {}).get("id") == row.get("asset_id")
        for row in confirmed_rows
    )
    proposal_payload = {
        "breakdown_artifact_id": breakdown.id,
        "breakdown_sha256": breakdown.sha256,
        "characters": proposals,
        "unbound_masters": character_binding.unbound_masters(masters, proposals),
        "source": "DETERMINISTIC_NAME_AND_ORDER_MATCH",
    }
    artifact = AgentArtifact(
        project_id=project_id,
        kind="CharacterBindingProposal",
        schema_version="1.1",
        payload_json=proposal_payload,
        sha256=digest(proposal_payload),
        producer_role="scriptwriter",
        source_task_id=breakdown.source_task_id,
        input_revision_ids=[breakdown.id],
        stale=False,
    )
    db.add(artifact)
    add_audit(
        db, "film-agent", "CHARACTER_BINDING_PROPOSED", "project", project_id,
        {"breakdown_artifact_id": breakdown.id, "characters": len(characters)},
        project_id=project_id,
    )
    db.commit()
    return {
        "proposal_id": artifact.id,
        "breakdown_artifact_id": breakdown.id,
        "already_confirmed": already_confirmed,
        "characters": proposals,
        "unbound_masters": proposal_payload["unbound_masters"],
        "masters": masters,
    }


@router.post("/projects/{project_id}/storyboard/character-binding/apply", status_code=201)
def character_binding_apply(project_id: str, body: CharacterBindingApply, db: DBSession) -> dict:
    """Apply the user's confirmed mapping: name the masters and re-key the script.

    The master keeps its bytes and its identity; only the name the crew binds
    to changes, and only because the user said so.  The script breakdown is
    rewritten into a new artifact so the earlier one stays readable.
    """
    require_project(db, project_id)
    breakdown = _load_breakdown(db, project_id, body.breakdown_artifact_id)
    if not body.bindings:
        raise HTTPException(422, "CHARACTER_BINDING_EMPTY")

    expected = set(character_binding.script_characters(breakdown.payload_json))
    supplied = [row.script_name.strip() for row in body.bindings]
    if set(supplied) != expected or len(supplied) != len(expected):
        raise HTTPException(422, "CHARACTER_BINDING_CONFIRM_EVERY_CHARACTER")
    if len({row.asset_id for row in body.bindings}) != len(body.bindings):
        raise HTTPException(409, "CHARACTER_BINDING_MASTER_REUSED")

    names = [row.name.strip() for row in body.bindings]
    if len(set(names)) != len(names):
        raise HTTPException(409, "CHARACTER_NAME_DUPLICATED_IN_CONFIRMATION")

    assets = {
        row.id: row
        for row in db.scalars(
            select(Asset).where(Asset.project_id == project_id, Asset.id.in_([r.asset_id for r in body.bindings]))
        ).all()
    }
    bound_ids = set(assets)
    for row in body.bindings:
        asset = assets.get(row.asset_id)
        if not asset or asset.kind != "image" or asset.role != "character":
            raise HTTPException(409, f"CHARACTER_MASTER_NOT_IN_PROJECT:{row.asset_id}")

    # A name that already belongs to another master makes the binding
    # ambiguous, and an ambiguous binding is a blocked shot.
    others = db.scalars(
        select(Asset).where(
            Asset.project_id == project_id,
            Asset.kind == "image",
            Asset.role == "character",
            Asset.id.notin_(bound_ids),
        )
    ).all()
    taken = {str(row.entity_id or "").strip() for row in others if row.entity_id}
    for row in body.bindings:
        if row.name.strip() in taken:
            raise HTTPException(409, f"CHARACTER_NAME_ALREADY_IN_USE:{row.name.strip()}")

    rename = {row.script_name.strip(): row.name.strip() for row in body.bindings}
    for row in body.bindings:
        assets[row.asset_id].entity_id = row.name.strip()

    payload = dict(breakdown.payload_json or {})
    rewritten_beats = []
    for beat in payload.get("beats", []) or []:
        beat = dict(beat)
        characters: list[str] = []
        for name in beat.get("characters", []) or []:
            for part in split_character_names(name if isinstance(name, str) else str(name)):
                canonical = rename.get(part, part)
                if canonical not in characters:
                    characters.append(canonical)
        beat["characters"] = characters
        dialogue = []
        for line in beat.get("dialogue", []) or []:
            line = dict(line)
            speaker = line.get("speaker_id")
            if isinstance(speaker, str):
                # A chorus line can name several speakers in one field
                # ("S1, S2, S3").  The rename is per label, so the field has to
                # be split the same way every other consumer splits it; a
                # whole-list speaker would otherwise keep its placeholders
                # and block the shot forever.
                parts = split_character_names(speaker)
                if parts:
                    line["speaker_id"] = ", ".join(rename.get(part, part) for part in parts)
            dialogue.append(line)
        beat["dialogue"] = dialogue
        rewritten_beats.append(beat)
    payload["beats"] = rewritten_beats
    payload["character_bindings"] = [
        {"script_name": row.script_name.strip(), "asset_id": row.asset_id, "name": row.name.strip()}
        for row in body.bindings
    ]

    artifact = AgentArtifact(
        project_id=project_id,
        kind="ScriptBreakdown",
        schema_version="1.1",
        payload_json=payload,
        sha256=digest(payload),
        producer_role="scriptwriter",
        source_task_id=breakdown.source_task_id,
        input_revision_ids=[breakdown.id],
        stale=False,
    )
    db.add(artifact)
    add_audit(
        db, "local-user", "CHARACTER_BINDING_APPLIED", "project", project_id,
        {
            "breakdown_artifact_id": breakdown.id,
            "new_breakdown_artifact_id": artifact.id,
            "bindings": payload["character_bindings"],
        },
        project_id=project_id,
    )
    db.commit()
    return {
        "artifact_id": artifact.id,
        "breakdown_artifact_id": breakdown.id,
        "assets": [
            {"id": row.asset_id, "entity_id": row.name.strip(), "locked": bool(assets[row.asset_id].locked)}
            for row in body.bindings
        ],
        "resume_steps": {"scriptwriter": artifact.id},
        "next": "FREEZE_AND_RESUME",
    }


class ShotRepolishActingBody(APIModel):
    previous_exit_state: str = Field(default="", max_length=200)
    beat_energies: list[str] = Field(default_factory=list, max_length=8)


def _confirmed_outline_film_profile(db, project_id: str) -> str | None:
    """The film profile of the project's confirmed outline, or ``None``."""
    from shine.api_director import _confirmed_outline

    outline = _confirmed_outline(db, project_id)
    return (outline.payload_json or {}).get("pacing") if outline is not None else None


@router.post("/shots/{shot_id}/repolish-acting")
def repolish_shot_acting(
    shot_id: str,
    db: DBSession,
    gateway: Annotated[LLMGateway, Depends(llm_gateway)],
    actor: Operator,
    body: ShotRepolishActingBody | None = None,
) -> dict:
    """Run the non-blocking Acting Pass on one landed shot and bump its revision."""
    from shine.agents.acting_director import ActingGroupPatch, polish_single_shot_spec
    from shine.services import revise_shot_record

    shot = db.get(Shot, shot_id)
    if shot is None:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    project = require_project(db, shot.project_id)
    req_body = body or ShotRepolishActingBody()
    acting_schema = ActingGroupPatch.model_json_schema()

    def _call_acting_llm(sys_prompt: str, user_payload: dict, _label: str):
        res = gateway.complete_for_role(
            db,
            "director",
            system=sys_prompt,
            user=json.dumps(user_payload, ensure_ascii=False, separators=(",", ":")),
            schema=acting_schema,
            budget={"completion_cap": 1536},
        )
        return res.parsed if res.parsed is not None else res.raw_text

    merged_dict, warnings, meta = polish_single_shot_spec(
        dict(shot.spec or {}),
        shot_id=shot.id,
        call_llm=_call_acting_llm,
        previous_exit_state=req_body.previous_exit_state,
        beat_energies=req_body.beat_energies,
        # The same one fact the scene chain read: the confirmed outline's profile.
        film_profile=_confirmed_outline_film_profile(db, shot.project_id),
    )
    if not meta.get("polished"):
        return {
            "shot_id": shot.id,
            "revision": shot.revision,
            "polished": False,
            "warnings": warnings,
            "meta": meta,
            "spec": shot.spec,
        }
    validated = ShotSpec.model_validate(merged_dict)
    revised = revise_shot_record(db, project, shot, spec=validated, actor=actor)
    add_audit(
        db, actor, "SHOT_ACTING_REPOLISHED", "shot", shot.id,
        {"revision": revised["revision"], "meta": meta, "warnings": warnings},
        project_id=project.id,
    )
    db.commit()
    return {
        "shot_id": shot.id,
        "revision": revised["revision"],
        "polished": True,
        "warnings": warnings,
        "meta": meta,
        "spec": revised["spec"],
    }
