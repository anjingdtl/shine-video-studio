from __future__ import annotations

import argparse
import logging
import os
import re
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from shine.asset_identity import character_reference_matches
from shine.comfy.client import ComfyError, ComfySubmissionUncertain, ComfyUIClient, ComfyUIError
from shine.comfy.media import ComfyPendingWorkflowMapping, ComfyReferenceError
from shine.comfy.provider import ComfyResult, ComfySubmission, ComfyUIRenderService
from shine.config import Settings
from shine.db import make_engine, make_session_factory
from shine.media.artifacts import store_artifact
from shine.media.frames import extract_frames
from shine.models import (
    Asset,
    ExternalJobReconciliation,
    Job,
    JobAttempt,
    JobDependency,
    MediaArtifact,
    Project,
    QCReport,
    QualityGate,
    RepairRecord,
    Shot,
    WorkerInstance,
    WorkflowProfile,
    utcnow,
)
from shine.providers import MockH3Provider, MockSubmission, ProviderFailure, SubmissionUncertain

if TYPE_CHECKING:  # pragma: no cover - typing only
    from shine.production.runner import RunAdvanceSummary
from shine.quality.gates import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
    VERIFICATION_MOCK,
    VERIFICATION_PARTIAL,
    VERIFICATION_REAL,
    GateOutcome,
    QualityPolicy,
    evaluate_gates,
)
from shine.quality.repair import RepairEngine
from shine.quality.revisions import (
    RequestRevision,
    derive_seed,
    manifest_fingerprint,
    parameter_fingerprint,
    revision_for_parameters,
    revision_for_prompt,
    revision_for_references,
)
from shine.quality.semantic import (
    ReceivedReviewError,
    ReviewContext,
    Transcript,
    dialogue_findings,
)
from shine.quality.technical import TechnicalExpectations, TechnicalQC
from shine.schemas import (
    FusedQCResult,
    HardFailure,
    ReferenceManifestItem,
    ReferenceUse,
    RenderRequest,
    RepairAction,
    ShotSpec,
    StyleBible,
)
from shine.services import (
    add_audit,
    job_fingerprint,
    manifest_from_shot_bindings,
    mark_stale_descendants,
    transition,
    try_transition,
)

WORKER_VERSION = "shine-worker/3.0"
logger = logging.getLogger("shine.worker")

ACTIVE_STATUSES = ("SUBMITTING", "RUNNING", "QC_PENDING")

# ComfyUI removes a prompt from its queue before the matching history record is
# readable. A worker that samples exactly in that window sees neither the
# queue entry nor the history entry and would otherwise discard a render that
# actually succeeded. The worker therefore treats a missing external record as
# provisional for this long before it declares the submission lost.
EXTERNAL_MISSING_GRACE_SECONDS = 30

# Failure codes that mean "the external outcome is not known". Such a job may
# still be reconcilable against ComfyUI history and must never be resubmitted.
RECONCILABLE_FAILURE_CODES = (
    "COMFY_JOB_NOT_FOUND",
    "QC_RECHECK_REQUESTED",
    "COMFY_WORKER_EXCEPTION_WITH_EXTERNAL",
    "COMFY_ACTIVATION_RECONCILIATION_REQUIRED",
    # A handoff that was interrupted leaves an unknown external side effect.
    # Such a job may still be reconciled against the stored result and must
    # never be resubmitted.
    "COMFY_HANDOFF_RECONCILIATION_REQUIRED",
)


def _register_worker(db: Session, worker_id: str) -> None:
    now = utcnow()
    instance = db.get(WorkerInstance, worker_id)
    if instance is None:
        db.add(
            WorkerInstance(
                worker_id=worker_id,
                version=WORKER_VERSION,
                pid=os.getpid(),
                status="online",
                started_at=now,
                last_heartbeat_at=now,
            )
        )
        db.flush()
    else:
        instance.version = WORKER_VERSION
        instance.pid = os.getpid()
        instance.status = "online"
        instance.last_heartbeat_at = now


def heartbeat(
    session_factory,
    worker_id: str,
    *,
    status: str = "online",
    current_job_id: str | None = None,
    phase: str | None = None,
    error: str | None = None,
    processed_delta: int = 0,
    expected_state_version: int | None = None,
    attempt_id: str | None = None,
    lease_seconds: int = 30,
    allow_ack_transition: bool = False,
) -> bool:
    try:
        with session_factory.begin() as db:
            from sqlalchemy import text

            db.execute(text("BEGIN IMMEDIATE"))
            _register_worker(db, worker_id)
            instance = db.get(WorkerInstance, worker_id)
            instance.status = status
            instance.current_job_id = current_job_id
            instance.current_phase = phase
            resource_ok = True
            if current_job_id and expected_state_version is not None and attempt_id:
                from shine.comfyops.models import ResourceLease

                job, attempt, now = db.get(Job, current_job_id), db.get(JobAttempt, attempt_id), utcnow()
                if job and job.provider == "tela":
                    # Managed Tela holds its own exclusive ResourceLease under owner="tela-*"
                    # via managed_tela_server (or injected client in unit tests); never fabricate
                    # a duplicate "h3:<job_id>" lease here.
                    resource = db.scalar(
                        select(ResourceLease).where(
                            ResourceLease.status == "ACTIVE",
                            ResourceLease.owner.like("tela-%"),
                        ).limit(1)
                    )
                else:
                    resource = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + current_job_id))
                version_matches = bool(job and (job.state_version == expected_state_version or (
                    allow_ack_transition and job.state_version == expected_state_version + 1
                    and job.status == "RUNNING" and attempt and attempt.provider_job_id
                    and job.provider_job_id == attempt.provider_job_id)))
                owned = (job and attempt and attempt.job_id == job.id and job.lease_owner == worker_id
                         and attempt.lease_owner == worker_id and version_matches
                         and job.status in {"SUBMITTING", "RUNNING", "QC_PENDING"})
                if not owned:
                    resource_ok = False
                elif job.provider == "tela":
                    if (not job.lease_expires_at or job.lease_expires_at <= now
                            or not attempt.lease_expires_at or attempt.lease_expires_at <= now
                            or job.stale or not _shot_is_current(db, job)):
                        resource_ok = False
                    else:
                        if resource is not None and resource.expires_at > now:
                            resource.heartbeat_at, resource.expires_at = now, now + timedelta(seconds=60)
                        job.heartbeat_at = attempt.heartbeat_at = now
                        job.lease_expires_at = attempt.lease_expires_at = now + timedelta(seconds=lease_seconds)
                elif (not resource or resource.status != "ACTIVE" or resource.expires_at <= now
                      or not job.lease_expires_at or job.lease_expires_at <= now
                      or not attempt.lease_expires_at or attempt.lease_expires_at <= now
                      or job.stale or not _shot_is_current(db, job)):
                    if not resource:
                        from shine.comfyops.scheduler import ResourceScheduler

                        resource = ResourceScheduler().enqueue(db, "h3:" + current_job_id, 16384, True, 100)
                    resource.status = "RECONCILE_REQUIRED"
                    if try_transition(job, "NEEDS_REVIEW"):
                        job.failure_code = "COMFY_HEARTBEAT_RECONCILIATION_REQUIRED"
                        job.lease_owner, job.lease_expires_at = None, None
                        add_audit(db, "comfy-worker", "COMFY_HEARTBEAT_RECONCILIATION_REQUIRED", "job", job.id,
                                  {"attempt_id": attempt_id, "resubmitted": False}, project_id=job.project_id)
                    resource_ok = False
                else:
                    resource.heartbeat_at, resource.expires_at = now, now + timedelta(seconds=60)
                    job.heartbeat_at = attempt.heartbeat_at = now
                    job.lease_expires_at = attempt.lease_expires_at = now + timedelta(seconds=lease_seconds)
            instance.last_heartbeat_at = utcnow()
            instance.processed_count += processed_delta
            if error:
                instance.last_error = error[:2000]
        return resource_ok
    except Exception as exc:
        from sqlalchemy.exc import OperationalError

        if isinstance(exc, OperationalError) and (
            "database is locked" in str(exc).lower() or "database is busy" in str(exc).lower()
        ):
            # Another writer (a submit guard or a state transition) held the
            # SQLite writer briefly. That is writer contention, not proof that
            # this worker lost its claim; the next pulse re-verifies the lease.
            logger.warning("worker_heartbeat_deferred reason=database_locked")
            return True
        logger.error("worker_heartbeat_failed error_type=%s", type(exc).__name__)
        return False


def _promote_dependencies(db: Session) -> None:
    planned = db.scalars(select(Job).where(Job.status.in_(["PLANNED", "WAITING_ASSET"]))).all()
    for job in planned:
        dependencies = db.scalars(select(JobDependency).where(JobDependency.child_job_id == job.id)).all()
        parents = [db.get(Job, dep.parent_job_id) for dep in dependencies]
        if any(parent and (parent.stale or parent.status in {"FAILED", "NEEDS_REVIEW"}) for parent in parents):
            job.failure_code = "DEPENDENCY_BLOCKED"
            if try_transition(job, "NEEDS_REVIEW"):
                add_audit(
                    db,
                    "orchestrator",
                    "JOB_BLOCKED_BY_DEPENDENCY",
                    "job",
                    job.id,
                    project_id=job.project_id,
                )
        elif all(parent and parent.status == "PASSED" for parent in parents):
            if try_transition(job, "QUEUED"):
                add_audit(
                    db,
                    "orchestrator",
                    "JOB_DEPENDENCIES_READY",
                    "job",
                    job.id,
                    project_id=job.project_id,
                )


def _latest_attempt(db: Session, job_id: str) -> JobAttempt | None:
    return db.scalar(select(JobAttempt).where(JobAttempt.job_id == job_id).order_by(JobAttempt.attempt_no.desc()))


def _shot_is_current(db: Session, job: Job) -> bool:
    shot = db.get(Shot, job.shot_id)
    return bool(shot and not job.stale and shot.revision == job.shot_revision)


def _discard_stale_result(
    db: Session,
    job: Job,
    attempt: JobAttempt | None,
    *,
    reason: str,
    worker_id: str,
) -> None:
    job.lease_owner = None
    job.lease_expires_at = None
    job.stale = True
    job.failure_code = reason
    if job.status not in {"NEEDS_REVIEW", "FAILED"} and try_transition(job, "NEEDS_REVIEW"):
        pass
    if attempt:
        attempt.status = "STALE"
        attempt.failure_code = reason
        attempt.reconciliation_state = "discarded"
    add_audit(
        db,
        "orchestrator",
        "STALE_RESULT_DISCARDED",
        "job",
        job.id,
        {"reason": reason, "worker_id": worker_id, "shot_revision": job.shot_revision},
        project_id=job.project_id,
    )


def _guard_claimed_job(
    db: Session,
    *,
    job_id: str,
    expected_state_version: int,
    worker_id: str,
    attempt_id: str,
    allowed_status: tuple[str, ...] = ("SUBMITTING",),
    settings: Settings | None = None,
) -> tuple[Job, JobAttempt] | None:
    job = db.get(Job, job_id)
    attempt = db.get(JobAttempt, attempt_id)
    if not job or not attempt:
        return None
    if job.state_version != expected_state_version or job.lease_owner != worker_id:
        return None
    if job.status not in allowed_status:
        return None
    if not _shot_is_current(db, job):
        _discard_stale_result(db, job, attempt, reason="SHOT_REVISION_SUPERSEDED", worker_id=worker_id)
        return None
    from shine.comfyops.preproduction import enforce_job

    if job.provider == "comfyui" and job.status == "SUBMITTING":
        from shine.comfyops.models import ResourceLease

        resource = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job.id))
        if not resource or resource.status != "ACTIVE" or resource.expires_at <= utcnow():
            job.failure_code = "GPU_RESOURCE_LEASE_LOST"
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "NEEDS_REVIEW"
            transition(job, "NEEDS_REVIEW")
            return None
    try:
        enforce_job(db, job, settings)
    except HTTPException as exc:
        job.failure_code = str(exc.detail)
        job.lease_owner = None
        job.lease_expires_at = None
        attempt.status = "NEEDS_REVIEW"
        transition(job, "NEEDS_REVIEW")
        return None
    return job, attempt


def _record_mock_qc(db: Session, job: Job, attempt: JobAttempt, report: dict[str, Any]) -> None:
    db.add(
        QCReport(
            job_id=job.id,
            attempt_id=attempt.id,
            result="passed",
            is_mock=True,
            reviewer="mock",
            report=report,
        )
    )


def _project_policy(db: Session, project_id: str) -> QualityPolicy:
    project = db.get(Project, project_id)
    return QualityPolicy.from_dict(project.quality_policy if project else None)


def _record_gates(
    db: Session,
    job: Job,
    attempt: JobAttempt,
    artifact: MediaArtifact | None,
    gates: list[GateOutcome],
    fused: FusedQCResult,
    transcript: Transcript | None = None,
) -> None:
    payload = fused.model_dump(mode="json")
    if transcript is not None:
        # The real transcript is the evidence behind the dialogue gate.  It is
        # derived from this project's own media, so it belongs in the report.
        payload["transcript"] = {
            "text": transcript.text,
            "is_mock": transcript.is_mock,
            "model": transcript.model,
        }
    existing = db.scalars(select(QCReport).where(QCReport.job_id == job.id, QCReport.attempt_id == attempt.id)).all()
    if any(row.report == payload and row.artifact_id == (artifact.id if artifact else None) for row in existing):
        # Idempotent crash recovery; changed reviews are new immutable reports.
        return
    for gate in gates:
        db.add(
            QualityGate(
                job_id=job.id,
                attempt_id=attempt.id,
                artifact_id=artifact.id if artifact else None,
                gate_name=gate.gate_name,
                status=gate.status,
                required=gate.required,
                is_mock=gate.is_mock,
                model=gate.model,
                confidence=gate.confidence,
                error_code=gate.error_code,
                coverage=gate.coverage,
                evidence=gate.evidence,
            )
        )
    db.add(
        QCReport(
            job_id=job.id,
            attempt_id=attempt.id,
            artifact_id=artifact.id if artifact else None,
            result=fused.result,
            is_mock=fused.is_mock,
            reviewer="quality-gates",
            report=payload,
        )
    )


def _raise_if_managed_review(reviewer):
    """An uncertain managed stage must reach its handoff context unchanged."""
    from shine.comfyops.handoff_preparation import HandoffReviewProvider

    if isinstance(reviewer, HandoffReviewProvider):
        raise


def _only_advisory_reviews_outstanding(gates) -> bool:
    """True when the advisory model reviews are the only open gates.

    The deterministic gates (technical QC, the compiled prompt, the approved
    masters) decide whether a shot may be produced.  The local small-model
    self-review reports its verdict for the human review that follows, and it
    never stops the autonomous film generation.  The final gate is the summary
    of the others, so it is not counted twice.
    """
    measured = [gate for gate in gates if gate.gate_name != "final"]
    blocking_open = [
        gate for gate in measured
        if not gate.advisory and gate.status not in {STATUS_PASSED, STATUS_NOT_APPLICABLE}
    ]
    advisory_open = [
        gate for gate in measured
        if gate.advisory and gate.status not in {STATUS_PASSED, STATUS_NOT_APPLICABLE}
    ]
    return not blocking_open and bool(advisory_open)


def _semantic_review(
    *,
    reviewer,
    job_id: str,
    spec: ShotSpec,
    style: StyleBible,
    artifact_path: Path,
    artifact_sha256: str,
    settings: Settings,
    asset_root: Path | None = None,
    remote_consent: bool = False,
    project_id: str,
    transcript: Transcript | None,
    local_reference_frames=(),
    reference_manifest=(),
    review_revision=None,
    independent_input=None,
) -> tuple[list[Any], str | None]:
    """Run the semantic reviewer, classifying every failure mode separately."""
    if reviewer is None:
        return [], None
    asset_root = asset_root or settings.data_dir
    if getattr(reviewer, "accepts_local_references", False) and reference_manifest:
        from shine.media.frames import reference_thumbnails

        try:
            local_reference_frames = reference_thumbnails(
                asset_root,
                reference_manifest,
                settings.data_dir / "evidence" / project_id / job_id / "references",
                ffmpeg_path=settings.ffmpeg_path,
            )
        except Exception as exc:
            return [], f"SEMANTIC_REFERENCE_EVIDENCE_FAILED: {type(exc).__name__}"
    frames: list[Path] = []
    if getattr(reviewer, "is_mock", False) is False:
        frames = extract_frames(
            artifact_path,
            settings.data_dir / "evidence" / project_id / job_id,
            ffmpeg_path=settings.ffmpeg_path,
            duration_s=spec.duration_target_s,
            include_boundaries=True,
        )
    identity_labels = {
        f"{entry.label} / {entry.entity_id or entry.role or 'reference'}"
        for entry in reference_manifest
        if entry.content_type.startswith("image/") and entry.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}
        and (entry.role or "").casefold() not in {"scene", "location", "prop", "costume", "voice"}
        and (entry.role in spec.characters
             or any(character_reference_matches(character, entry.entity_id) for character in spec.characters))
    }
    context = ReviewContext(
        job_id=job_id,
        shot_spec=spec,
        style=style,
        artifact_path=artifact_path,
        artifact_sha256=artifact_sha256,
        frame_paths=tuple(frames),
        transcript=transcript,
        remote_consent=remote_consent,
        local_reference_frames=local_reference_frames,
        review_revision=review_revision,
        independent_input=independent_input,
        identity_reference_labels=tuple(label for label, _ in local_reference_frames if label in identity_labels),
    )
    try:
        result = reviewer.review(context)
    except PermissionError as exc:
        _raise_if_managed_review(reviewer)
        return [], f"SEMANTIC_REVIEW_FAILED: {exc}"
    except (TimeoutError, httpx.TimeoutException):
        _raise_if_managed_review(reviewer)
        return [], "SEMANTIC_REVIEW_TIMEOUT: response unavailable"
    except ReceivedReviewError as exc:
        if str(exc) == "VLM_RESPONSE_INCOMPLETE":
            finish = exc.finish_reason if exc.finish_reason in {"length", "content_filter"} else "UNSPECIFIED"
            return [], f"SEMANTIC_REVIEW_INCOMPLETE: {finish}"
        reason = (exc.validation or {}).get("code")
        if reason == "JSON_DECODE_FAILED":
            return [], "SEMANTIC_REVIEW_INVALID_JSON: JSON_DECODE_FAILED"
        allowed = {"STYLE_INPUT_COVERAGE_MISSING", "STYLE_INPUT_DECISION_CONTRADICTION",
                   "SCHEMA_VALIDATION_FAILED", "HTTP_REQUEST_REJECTED", "VLM_DECISION_MISSING",
                   "VLM_VERDICT_INVALID", "VLM_DIALOGUE_EVIDENCE_MISSING", "VLM_DIALOGUE_HARD_UNSUPPORTED",
                   "VLM_IDENTITY_REFERENCE_MISSING", "VLM_FINDING_DETAIL_TOO_LONG", "VLM_SUMMARY_TOO_LONG",
                   "RESPONSE_SHAPE_INVALID"}
        # The review finished and its answer breaks the contract.  That is a
        # failed review, not an uncertain external stage: the isolation receipt
        # proves the call completed, the artifact stays valid and the shot
        # needs a human.  Escalating it would hold the GPU lease for a
        # probabilistic answer and stop the whole run.
        return [], f"SEMANTIC_REVIEW_CONTRACT_INVALID: {reason if reason in allowed else 'RESPONSE_REJECTED'}"
    except ValueError as exc:
        return [], f"SEMANTIC_REVIEW_INVALID_JSON: {exc}"
    except Exception as exc:  # pragma: no cover - defensive
        _raise_if_managed_review(reviewer)
        return [], f"SEMANTIC_REVIEW_FAILED: {type(exc).__name__}"
    if result is None:
        return [], "SEMANTIC_REVIEW_INVALID_JSON: the reviewer returned no result"
    if getattr(reviewer, "is_mock", False) and not result.is_mock:
        result = result.model_copy(update={"is_mock": True})
    return [result], None


def _asr_accepts_context(asr) -> bool:
    """Whether the recognizer takes the script's terminology as a hint.

    The capability is checked before the call, never after a failed one: a
    retry would run the same external review a second time, and the second
    call would be refused because the first one is still in flight.
    """
    import inspect

    target = getattr(asr, "provider", asr)
    method = getattr(target, "transcribe", None)
    if method is None:
        return False
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return False
    if "context" in parameters:
        return True
    return any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values())


def _transcript_review(
    *,
    asr,
    artifact_path: Path,
    spec: ShotSpec,
    remote_consent: bool = False,
    context: str = "",
) -> tuple[Transcript | None, list[Any] | None, str | None]:
    if asr is None:
        return None, None, None
    if getattr(asr, "requires_remote_consent", False) and not remote_consent:
        return None, None, "ASR_REMOTE_CONSENT_REQUIRED"
    try:
        # The script's terminology is a hint for the recognizer, so a proper
        # name is read with the characters the script uses.  The transcript
        # that comes back is never rewritten.
        if context and _asr_accepts_context(asr):
            transcript = asr.transcribe(artifact_path, context=context)
        else:
            transcript = asr.transcribe(artifact_path)
    except TimeoutError as exc:
        _raise_if_managed_review(asr)
        return None, None, f"ASR_FAILED: {exc}"
    except Exception as exc:  # pragma: no cover - defensive
        _raise_if_managed_review(asr)
        return None, None, f"ASR_FAILED: {type(exc).__name__}"
    if getattr(asr, "is_mock", False) and not transcript.is_mock:
        transcript = replace(transcript, is_mock=True)
    findings = dialogue_findings(spec, transcript)
    return transcript, findings, None


def _repair_root_cause_repeated(db: Session, job: Job, category: str) -> bool:
    records = db.scalars(select(RepairRecord).where(RepairRecord.job_id == job.id)).all()
    return sum(1 for record in records if record.action and category and category in record.root_cause) > 0


def _build_repair_revision(
    db: Session,
    job: Job,
    attempt: JobAttempt,
    *,
    action: RepairAction,
    root_cause: str,
    project_language: str,
) -> RequestRevision | None:
    """Produce a materially different request for the repair, or ``None``."""
    request = dict(job.request or {})
    if not request:
        return None
    try:
        spec = ShotSpec.model_validate(request.get("shot_spec", {}))
        style = StyleBible.model_validate(request.get("style_snapshot", {}))
    except Exception:
        return None
    manifest = [ReferenceManifestItem.model_validate(item) for item in request.get("reference_manifest", [])]
    if action == RepairAction.ADJUST_PROMPT_STRATEGY:
        return revision_for_prompt(
            request=request,
            spec=spec,
            style=style,
            manifest=manifest,
            root_cause=root_cause,
            attempt_no=attempt.attempt_no,
            project_language=project_language,
        )
    if action == RepairAction.REBUILD_REFERENCE_BINDINGS:
        shot = db.get(Shot, job.shot_id)
        if shot is None:
            return None
        rebuilt = manifest_from_shot_bindings(db, shot)
        if not rebuilt:
            return None
        return revision_for_references(
            request=request,
            manifest=rebuilt,
            root_cause=root_cause,
            attempt_no=attempt.attempt_no,
        )
    if action in {RepairAction.ADJUST_WORKFLOW_PARAMETERS, RepairAction.RERENDER_AFTER_TRANSIENT}:
        seed = derive_seed(request, attempt.attempt_no)
        return revision_for_parameters(
            request=request,
            root_cause=root_cause,
            attempt_no=attempt.attempt_no,
            new_seed=seed,
            reason=(
                "Re-validated the workflow profile and changed the generation parameters"
                if action == RepairAction.ADJUST_WORKFLOW_PARAMETERS
                else "Reconciled the previous submission and changed the generation parameters"
            ),
        )
    return None


def _effective_auto_repair(job: Job, project: Any) -> bool:
    """The auto-repair flag that really governs this job.

    A job created under a frozen director package carries the package's own
    flag; only jobs without one follow the project default, so a run that froze
    ``auto_repair=false`` never picks the project's later ``true`` up again.
    """
    if job.auto_repair is not None:
        return bool(job.auto_repair)
    return bool(project is not None and project.auto_repair_enabled)


def _auto_repair(
    db: Session,
    job: Job,
    attempt: JobAttempt,
    *,
    report: FusedQCResult,
    failure_code: str,
    project_auto_enabled: bool,
    worker_id: str,
    project_language: str = "Chinese",
) -> bool:
    """Turn a QC failure into a *different* request, or escalate to a human."""
    if not RepairEngine.guard_passed(job):
        return False
    repeated = _repair_root_cause_repeated(db, job, report.hard_failures[0].code if report.hard_failures else "")
    decision = RepairEngine().plan(
        report,
        retries_left=max(0, job.max_semantic_retries - job.semantic_retries),
        auto_repair_enabled=project_auto_enabled,
        repeated_root_cause=repeated,
    )
    job.last_repair_plan = decision.plan.model_dump(mode="json")
    revision: RequestRevision | None = None
    if decision.auto_apply:
        revision = _build_repair_revision(
            db,
            job,
            attempt,
            action=decision.plan.action,
            root_cause=decision.plan.root_cause,
            project_language=project_language,
        )
        if revision is None:
            decision = RepairEngine().plan(
                report,
                retries_left=max(0, job.max_semantic_retries - job.semantic_retries),
                auto_repair_enabled=False,
                repeated_root_cause=True,
            )
            job.last_repair_plan = decision.plan.model_dump(mode="json")
    if revision is None or not decision.auto_apply:
        job.failure_code = failure_code
        db.add(
            RepairRecord(
                job_id=job.id,
                attempt_id=attempt.id,
                action=decision.plan.action.value,
                root_cause=decision.plan.root_cause,
                changes=list(decision.plan.changes),
                outcome="escalated",
            )
        )
        add_audit(
            db,
            "orchestrator",
            "REPAIR_ESCALATED",
            "job",
            job.id,
            {
                "action": decision.plan.action.value,
                "category": decision.error_category,
                "reason": "no safe automatic change was possible",
            },
            project_id=job.project_id,
        )
        return False

    job.semantic_retries += 1
    job.failure_code = None
    job.mock_scenario = "success" if job.provider == "mock" else job.mock_scenario
    new_request = dict(revision.request)
    new_request["idempotency_key"] = uuid4().hex
    job.request = new_request
    job.request_revision = (job.request_revision or 1) + 1
    job.pending_repair_context = {
        "attempt_kind": "repair",
        "parent_attempt_id": attempt.id,
        "reason": revision.reason,
        "changes": list(revision.changes),
        "action": revision.action,
        "prompt_sha256": revision.prompt_sha256,
        "parameter_sha256": revision.parameter_sha256,
        "manifest_sha256": revision.manifest_sha256,
    }
    if job.status == "REPAIR_PENDING":
        transition(job, "READY")
        transition(job, "QUEUED")
    db.add(
        RepairRecord(
            job_id=job.id,
            attempt_id=attempt.id,
            action=decision.plan.action.value,
            root_cause=decision.plan.root_cause,
            changes=list(revision.changes),
            outcome="auto_queued",
        )
    )
    add_audit(
        db,
        "orchestrator",
        "AUTO_REPAIR_QUEUED",
        "job",
        job.id,
        {
            "action": decision.plan.action.value,
            "retry": job.semantic_retries,
            "changes": list(revision.changes),
            "prompt_sha256": revision.prompt_sha256,
            "parameter_sha256": revision.parameter_sha256,
            "manifest_sha256": revision.manifest_sha256,
            "request_revision": job.request_revision,
        },
        project_id=job.project_id,
    )
    mark_stale_descendants(db, [job.id], project_id=job.project_id)
    logger.info(
        "auto_repair_queued job_id=%s retry=%s action=%s",
        job.id,
        job.semantic_retries,
        decision.plan.action.value,
    )
    return True


def _mock_report(submission: MockSubmission) -> dict[str, Any]:
    return {
        "simulated": True,
        "video_created": False,
        "artifact_kind": "none",
        "provider_job_id": submission.provider_job_id,
        "duplicate_acknowledgement": submission.duplicate,
        "model_checkpoint_id": "MiniMax-H3-Base",
        "technical_qc": "not_applicable",
        "semantic_qc": "not_applicable",
        "verification": VERIFICATION_MOCK,
    }


def run_one(
    session_factory,
    provider=None,
    worker_id=None,
    *,
    settings=None,
    comfy_service=None,
    comfy_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
):
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler

    worker_id = worker_id or f"worker-{uuid4().hex[:12]}"
    heartbeat(session_factory, worker_id, phase="claiming")
    scheduler = ResourceScheduler()
    resource_id, owner = None, None
    with session_factory.begin() as resource_db:
        _promote_dependencies(resource_db)
        resource_db.flush()
        candidate = resource_db.scalar(
            select(Job)
            .where(Job.status == "QUEUED", Job.paused.is_(False), Job.stale.is_(False),
                   Job.id.not_in(_series_job_ids()))
            .order_by(Job.created_at, Job.id)
            .limit(1)
        )
        if not candidate:
            return None
        selected_job_id, selected_provider = candidate.id, candidate.provider
    effective_settings = settings or Settings.from_env()
    if selected_provider == "tela" and not effective_settings.offline_simulation:
        from shine.tela.client import TelaClient

        injected_tela = comfy_client if isinstance(comfy_client, TelaClient) else None
        shots = _run_managed_tela_loop(
            session_factory,
            worker_id,
            settings=effective_settings,
            max_shots=1,
            tela_client=injected_tela,
            semantic_reviewer=semantic_reviewer,
            asr_reviewer=asr_reviewer,
            first_job_id=selected_job_id,
            exclude_series_jobs=True,
        )
        return shots[0] if shots else None
    if selected_provider == "comfyui":
        effective_settings = settings or Settings.from_env()
        managed_recipe, managed_error = None, None
        try:
            managed_recipe = _managed_recipe(effective_settings)
        except HTTPException as exc:
            managed_error = str(exc.detail)
        if managed_recipe is not None and not effective_settings.offline_simulation:
            # A shot can arrive after the tick's queue scan. Its first start
            # still needs the same managed finalizer as the ordinary queue.
            shots = _run_managed_loop(
                session_factory, worker_id, settings=effective_settings, recipe=managed_recipe,
                review_configs=_managed_review_specs(managed_recipe, semantic_reviewer, asr_reviewer),
                max_shots=1, comfy_service=comfy_service, comfy_client=comfy_client,
                semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                first_job_id=selected_job_id, exclude_series_jobs=True,
            )
            return shots[0] if shots else None
        job_id = selected_job_id
        owner = "h3:" + job_id
        with session_factory.begin() as resource_db:
            lease = scheduler.enqueue(resource_db, owner, 16384, True, 100)
            if lease.status == "RELEASED":
                lease.status = "WAITING"  # A bounded repair attempt may reserve the same logical owner again.
            resource_id = lease.id
        with session_factory() as resource_db:
            if not scheduler.admit(resource_db, resource_id):
                return None
        if managed_error is not None:
            with session_factory.begin() as resource_db:
                resource_db.get(ResourceLease, resource_id).status = "RECONCILE_REQUIRED"
                blocked = resource_db.get(Job, job_id)
                if blocked and blocked.status == "QUEUED":
                    try_transition(blocked, "NEEDS_REVIEW")
                    blocked.failure_code = managed_error
                    add_audit(resource_db, "orchestrator", "COMFY_MANAGED_STARTUP_BLOCKED", "job", job_id,
                              {"submitted": False, "resource_id": resource_id, "reason": managed_error},
                              project_id=blocked.project_id)
            return job_id
        if not _handoff_preflight_allowed(effective_settings, (semantic_reviewer, asr_reviewer)):
            with session_factory.begin() as resource_db:
                resource_db.get(ResourceLease, resource_id).status = "RECONCILE_REQUIRED"
                blocked = resource_db.get(Job, job_id)
                if blocked and blocked.status == "QUEUED":
                    try_transition(blocked, "NEEDS_REVIEW")
                    blocked.failure_code = "COMFY_HANDOFF_OWNERSHIP_UNVERIFIED"
                    add_audit(resource_db, "orchestrator", "COMFY_HANDOFF_PREFLIGHT_BLOCKED", "job", job_id,
                              {"submitted": False, "resource_id": resource_id}, project_id=blocked.project_id)
            return job_id
        release_client = comfy_client or (comfy_service.client if comfy_service else None)
        if release_client is None and settings:
            release_client = _renderer_client(settings, max_retries=0)
        try:
            if release_client is None or not hasattr(release_client, "free_models"):
                raise ValueError("MODEL_RELEASE_REQUIRES_LOCAL_RECONCILIATION")
            release_client.free_models()
        except Exception:
            with session_factory.begin() as resource_db:
                resource_db.get(ResourceLease, resource_id).status = "RECONCILE_REQUIRED"
                blocked = resource_db.get(Job, job_id)
                if blocked and blocked.status == "QUEUED":
                    try_transition(blocked, "NEEDS_REVIEW")
                    blocked.failure_code = "MODEL_RELEASE_RECONCILIATION_REQUIRED"
                    add_audit(
                        resource_db,
                        "orchestrator",
                        "H3_PREFLIGHT_RELEASE_UNCONFIRMED",
                        "job",
                        job_id,
                        {"submitted": False, "resource_id": resource_id},
                        project_id=blocked.project_id,
                    )
            return job_id
    from shine.comfyops.scheduler import CURRENT_RESOURCE

    resource_token = CURRENT_RESOURCE.set(resource_id)
    try:
        return _run_one(
            session_factory,
            provider,
            worker_id,
            settings=settings,
            comfy_service=comfy_service,
            comfy_client=comfy_client,
            semantic_reviewer=semantic_reviewer,
            asr_reviewer=asr_reviewer,
            expected_job_id=selected_job_id,
        )
    finally:
        CURRENT_RESOURCE.reset(resource_token)
        if resource_id:
            with session_factory.begin() as resource_db:
                job = resource_db.get(Job, job_id)
                lease = resource_db.get(ResourceLease, resource_id)
                if job and job.lease_owner and job.lease_owner != worker_id:
                    # A newer claim owns the job; this worker must not alter its lease.
                    pass
                elif lease.status in {"RELEASED", "RECONCILE_REQUIRED"}:
                    # Never turn an already-released or uncertain handoff into a
                    # release/reconcile override by touching it a second time.
                    pass
                elif not _isolated_mock_handoff(
                    settings or Settings.from_env(), (semantic_reviewer, asr_reviewer)
                ):
                    # Unload acknowledgement alone is never physical proof.
                    lease.status = "RECONCILE_REQUIRED"
                elif job and (
                    job.status in {"SUBMITTING", "RUNNING"}
                    or job.failure_code in {"COMFY_SUBMISSION_OUTCOME_UNKNOWN", "COMFY_WORKER_EXCEPTION_WITH_EXTERNAL"}
                ):
                    lease.status = "RECONCILE_REQUIRED"
                else:
                    release_client = comfy_client or (comfy_service.client if comfy_service else None)
                    if release_client is None and settings:
                        release_client = _renderer_client(settings, max_retries=0)
                    try:
                        if release_client is None or not hasattr(release_client, "free_models"):
                            raise ValueError("MODEL_RELEASE_REQUIRES_LOCAL_RECONCILIATION")
                        release_client.free_models()
                    except Exception:
                        lease.status = "RECONCILE_REQUIRED"
                    else:
                        scheduler.release(resource_db, resource_id, owner, reconciled=True)


class _ManagedRenderHeartbeat:
    """Extend the claimed job, attempt and resource during slow owned operations."""

    def __init__(self, factory, worker_id, job_id, attempt_id, state_version, lease_seconds):
        from threading import Event

        self.factory, self.worker_id, self.job_id = factory, worker_id, job_id
        self.attempt_id, self.state_version, self.lease_seconds = attempt_id, state_version, lease_seconds
        self.stopped, self.error, self.thread = Event(), False, None

    def _pulse(self):
        return heartbeat(self.factory, self.worker_id, current_job_id=self.job_id,
                         expected_state_version=self.state_version, attempt_id=self.attempt_id,
                         lease_seconds=self.lease_seconds, allow_ack_transition=True)

    def _run(self):
        interval = min(10.0, max(0.1, self.lease_seconds / 3))
        while not self.stopped.wait(interval):
            if not self._pulse():
                self.error = True
                self.stopped.set()
                return

    def __enter__(self):
        from threading import Thread

        if not self._pulse():
            raise HTTPException(409, "COMFY_HEARTBEAT_RECONCILIATION_REQUIRED")
        self.thread = Thread(target=self._run, name="shine-managed-render-heartbeat", daemon=True)
        self.thread.start()
        return self

    def check(self):
        if self.error:
            raise HTTPException(409, "COMFY_HEARTBEAT_RECONCILIATION_REQUIRED")

    def stop(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=12)
            if self.thread.is_alive():
                raise HTTPException(409, "COMFY_HEARTBEAT_EXIT_UNCONFIRMED")
        self.check()

    def __exit__(self, exc_type, exc, traceback):
        self.stop()


class _ManagedAttemptContext:
    """What a managed attempt context must provide to the render path.

    Two kinds exist: the first attempt of a fresh managed startup, and the
    continuation of a previous handoff. Both own the renderer, prepare the
    references and open the renderer for one claimed attempt.
    """

    job_id: str
    next: Any

    @property
    def instance_id(self) -> str:
        """The managed ComfyUI instance this context owns."""
        raise NotImplementedError

    @property
    def supervisor(self):
        """The supervisor bound to that instance."""
        raise NotImplementedError

    def before_prepare(self, service, attempt_id, worker_id, state_version):
        raise NotImplementedError

    def activate(self, attempt_id, worker_id, state_version):
        raise NotImplementedError


class _ManagedContinuation(_ManagedAttemptContext):
    """In-process authority for one previously reserved managed continuation."""

    @property
    def instance_id(self) -> str:
        return self.previous.instance_id

    @property
    def supervisor(self):
        return self.previous.replacement

    def __init__(self, factory, settings, previous, boundary, job_id, lease_id):
        from shine.comfyops.handoff_preparation import ManagedReviewCoordinator

        self.factory, self.settings, self.previous, self.boundary = factory, settings, previous, boundary
        self.job_id, self.lease_id = job_id, lease_id
        self.next = ManagedReviewCoordinator(
            previous.replacement, previous.instance_id, previous.history_dir, previous.gpu_uuid,
            min_ram_mb=previous.min_ram_mb, min_vram_mb=previous.min_vram_mb,
            review_configs=previous._review_configs,
        )
        self.next._previous_releases = dict(previous._previous_releases)
        self.next._cold_fences = dict(previous._cold_fences)

    def before_prepare(self, service, attempt_id, worker_id, state_version):
        from shine.comfy.provider import ComfyUIRenderService
        from shine.comfyops.models import ComfyInstance, ResourceLease
        from shine.comfyops.resource_epoch import read_epoch
        from shine.models import AppSetting

        client = getattr(service, "client", None)
        simulated = bool(self.settings.offline_simulation and getattr(service, "is_mock", False))
        if (not client or getattr(client, "base_url", "").rstrip("/") != self.previous.replacement._url
                or (not simulated and (type(service) is not ComfyUIRenderService
                    or type(client) is not ComfyUIClient or client._transport is not None
                    or client.trust_env is not False))):
            raise HTTPException(409, "HANDOFF_RENDER_CLIENT_UNVERIFIED")
        with self.factory.begin() as db:
            guarded = _guard_claimed_job(db, job_id=self.job_id, expected_state_version=state_version,
                                         worker_id=worker_id, attempt_id=attempt_id, settings=self.settings)
            row = db.get(AppSetting, "handoff-reservation:" + self.job_id)
            lease, instance = db.get(ResourceLease, self.lease_id), db.get(ComfyInstance, self.previous.instance_id)
            if (not guarded or not guarded[0].lease_expires_at or guarded[0].lease_expires_at <= utcnow()
                    or guarded[1].lease_owner != worker_id or guarded[1].lease_expires_at <= utcnow()
                    or not row or row.value.get("stage") != "RESERVED"
                    or row.value.get("lease_id") != self.lease_id or not lease or lease.status != "ACTIVE"
                    or not instance or read_epoch(db) != row.value.get("resource_epoch")):
                raise HTTPException(409, "HANDOFF_RESERVATION_INVALID")
            payload, instance_hash = dict(instance.payload), instance.sha256
        self.boundary.verify(self.factory, self.settings, self.previous.instance_id, attempt_id, self.lease_id)
        self.previous.replacement.verify_drained_binding(payload.get("url", ""), payload.get("process"))
        with self.factory() as db:
            instance = db.get(ComfyInstance, self.previous.instance_id)
            row = db.get(AppSetting, "handoff-reservation:" + self.job_id)
            if (not instance or instance.sha256 != instance_hash or instance.payload != payload or not row
                    or read_epoch(db) != row.value.get("resource_epoch")):
                raise HTTPException(409, "HANDOFF_RESERVATION_INVALID")

    def activate(self, attempt_id, worker_id, state_version):
        from shine.comfyops.handoff_activation import activate_renderer_for_attempt

        return activate_renderer_for_attempt(
            self.factory, self.settings, self.previous.replacement, self.job_id, attempt_id, self.lease_id,
            self.previous.instance_id, worker_id, state_version, physical_boundary=self.boundary,
        )


def _worker_birth() -> str:
    """This worker process's OS birth identity, for control-operation claims."""
    from shine.comfyops.installer import process_identity

    return str(process_identity(os.getpid()))


def _retire_idle_image_renderer(factory, settings, installation_id):
    """An idle image renderer yields its GPU to an admitted H3 lease (R4).

    The image renderer stays resident between items, which used to deadlock
    H3 behind COMFY_INSTALLATION_BINDING_CHANGED with no automatic way out.
    The decision and the stop live in ``image_renderer`` so the H3 startup
    section can repeat it under the installation guard: a renderer that is
    provably running and idle is stopped, a busy one refuses by name, and a
    record that cannot be proven is left for reconciliation.
    """
    from shine.comfyops.image_renderer import retire_idle_image_renderer

    result = retire_idle_image_renderer(
        factory, settings, installation_id, actor="worker:h3-coordination",
    )
    if result is not None:
        logger.info("idle image renderer retired for H3 start: %s", result)
    return result


class _FirstManagedContinuation(_ManagedAttemptContext):
    """In-process authority for the first managed attempt of a fresh startup.

    Unlike the continuation of a previous handoff, this one owns the very first
    renderer: it starts the closed renderer behind a durable intent, proves the
    ownership and the physical baseline, and opens it only for a claimed attempt.
    """

    def __init__(self, factory, settings, *, job_id, lease_id, recipe, review_configs, history_dir):
        self.factory, self.settings = factory, settings
        self.job_id, self.lease_id = job_id, lease_id
        self.recipe = recipe
        self.review_configs = review_configs
        self.history_dir = Path(history_dir)
        self.renderer = None
        self.review_services = {}
        self.coordinator = None
        self.next = None

    @property
    def instance_id(self) -> str:
        return self.renderer.instance_id if self.renderer is not None else ""

    @property
    def supervisor(self):
        return self.renderer.supervisor if self.renderer is not None else None

    def before_prepare(self, service, attempt_id, worker_id, state_version):
        from shine.comfyops.handoff_preparation import ManagedReviewCoordinator
        from shine.comfyops.handoff_startup import start_managed_renderer, start_managed_review_service
        from shine.comfyops.managed_recipe import (
            build_renderer_launch,
            build_review_launch,
            managed_run_binding,
            managed_run_identity,
        )

        if self.renderer is not None:
            raise HTTPException(409, "COMFY_STARTUP_ALREADY_RECORDED")
        recipe = self.recipe
        installation, runtime_id = managed_run_binding(recipe, attempt_id)
        if installation:
            # One physical installation, one managed renderer (audit R4): an
            # idle image renderer on the same install yields the GPU now that
            # the H3 lease is admitted; a busy one refuses by name instead of
            # the cryptic binding-changed blocker.
            _retire_idle_image_renderer(self.factory, self.settings, installation["id"])
        argv, cwd, env, pins, token, port = build_renderer_launch(recipe)
        self.renderer = start_managed_renderer(
            self.factory, self.settings,
            instance_id=runtime_id, lease_id=self.lease_id, job_id=self.job_id,
            worker_id=worker_id, argv=argv, cwd=cwd, env=env, pinned_files=pins,
            port=port, handoff_token=token, adapter_sha256=recipe["adapter_sha256"],
            gpu_uuid=recipe["gpu_uuid"], min_ram_mb=recipe["min_ram_mb"],
            min_vram_mb=recipe["min_vram_mb"],
            **({'installation': installation} if installation else {}),
        )
        client = getattr(service, "client", None)
        if (not client or getattr(client, "base_url", "").rstrip("/") != self.renderer.url
                or type(client) is not ComfyUIClient or client._transport is not None
                or client.trust_env is not False):
            raise HTTPException(409, "HANDOFF_RENDER_CLIENT_UNVERIFIED")
        configs = {}
        fences = {}
        for kind, spec in self.review_configs.items():
            service_id = (managed_run_identity(runtime_id, kind + ':' + spec['service_id'])
                          if installation else spec['service_id'])
            review_argv, review_cwd, review_env, review_pins, review_token = build_review_launch(spec)
            started = start_managed_review_service(
                self.factory, self.settings,
                service_id=service_id, lease_id=self.lease_id, job_id=self.job_id,
                worker_id=worker_id, argv=review_argv, cwd=review_cwd, env=review_env,
                pinned_files=review_pins, port=spec["port"], handoff_token=review_token,
                runtime_sha256=spec.get("runtime_sha256"), gpu_uuid=recipe["gpu_uuid"],
                min_ram_mb=spec.get("min_ram_mb", 8000), min_vram_mb=spec.get("min_vram_mb", 8000),
                base_url=spec.get("base_url"),
                **({'renderer_instance_id': runtime_id, 'logical_service_id': spec['service_id']}
                   if installation else {}),
            )
            self.review_services[kind] = started
            configs[kind] = started["config"]
            # The fence belongs to the coordinator, not to the release config:
            # the release config is what the fence verification receives.
            fences[kind] = started["fence"]["fence_id"]
        self.coordinator = ManagedReviewCoordinator(
            self.renderer.supervisor, self.renderer.instance_id, self.history_dir,
            self.renderer.gpu_uuid, min_ram_mb=self.renderer.min_ram_mb,
            min_vram_mb=self.renderer.min_vram_mb, review_configs=configs,
        )
        self.coordinator._cold_fences.update(fences)
        self.next = self.coordinator

    def activate(self, attempt_id, worker_id, state_version):
        from shine.comfyops.handoff_activation import activate_renderer_for_first_attempt
        from shine.comfyops.handoff_startup import StartupBoundary

        if self.renderer is None:
            raise HTTPException(409, "COMFY_STARTUP_BOUNDARY_INVALID")
        return activate_renderer_for_first_attempt(
            self.factory, self.settings, self.renderer.supervisor, self.job_id, attempt_id,
            self.lease_id, self.renderer.instance_id, worker_id, state_version,
            startup_boundary=StartupBoundary(self.renderer),
        )


def run_managed_first(session_factory, worker_id, *, settings, recipe, review_configs,
                      comfy_service=None, comfy_client=None, semantic_reviewer=None, asr_reviewer=None,
                      expected_job_id: str | None = None):
    """Run the first managed job behind a freshly started, closed renderer.

    The renderer is created only after an exclusive lease exists, and every
    external action is preceded by its own durable intent.

    ``expected_job_id`` pins the shot this startup belongs to.  A production
    series owns the order of its shots, so the series scheduler names the job
    instead of letting the global queue decide.
    """
    from shine.comfyops.scheduler import CURRENT_RESOURCE, ResourceScheduler

    if (not isinstance(recipe, dict) or not recipe.get("instance_id")
            or not isinstance(review_configs, dict)
            or not set(review_configs).issubset({"VLM", "ASR"})):
        raise HTTPException(409, "COMFY_STARTUP_ARGUMENTS_INVALID")
    scheduler = ResourceScheduler()
    with session_factory.begin() as db:
        if expected_job_id:
            candidate = db.get(Job, expected_job_id)
            if (candidate is None or candidate.status != "QUEUED" or candidate.paused
                    or candidate.stale or candidate.provider != "comfyui"):
                return None
        else:
            candidate = db.scalar(
                select(Job)
                .where(Job.status == "QUEUED", Job.paused.is_(False), Job.stale.is_(False),
                       Job.provider == "comfyui")
                .order_by(Job.created_at, Job.id)
                .limit(1)
            )
            if not candidate:
                return None
        owner = "h3:" + candidate.id
        lease = scheduler.enqueue(db, owner, 16384, True, 100)
        if lease.status == "RELEASED":
            lease.status = "WAITING"
        db.commit()
        lease_id, job_id = lease.id, candidate.id
    with session_factory() as db:
        if not scheduler.admit(db, lease_id):
            return None
    history_dir = Path(settings.data_dir).resolve() / "comfyops" / "handoff-history"
    continuation = _FirstManagedContinuation(
        session_factory, settings, job_id=job_id, lease_id=lease_id, recipe=recipe,
        review_configs=review_configs, history_dir=history_dir,
    )
    token = CURRENT_RESOURCE.set(lease_id)
    try:
        return _run_one(session_factory, worker_id=worker_id, settings=settings,
                        comfy_service=comfy_service, comfy_client=comfy_client,
                        semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                        expected_job_id=job_id, managed_continuation=continuation)
    finally:
        CURRENT_RESOURCE.reset(token)


def run_managed_once(session_factory, worker_id, previous, *, settings, comfy_service=None, comfy_client=None,
                     semantic_reviewer=None, asr_reviewer=None, expected_job_id: str | None = None,
                     exclude_series_jobs: bool = False):
    """Continue one queued H3 job from a live prior handoff; no first-start authority is implied.

    ``expected_job_id`` pins the shot this continuation belongs to, so a
    production series keeps its own order instead of inheriting the global
    queue order.
    """
    from shine.comfyops.handoff_activation import ReviewReleaseBoundary
    from shine.comfyops.handoff_idle import IdleHandoffKeeper
    from shine.comfyops.handoff_preparation import ManagedReviewCoordinator
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import CURRENT_RESOURCE
    from shine.models import AppSetting

    if (not isinstance(previous, ManagedReviewCoordinator) or not previous.session or not previous.session.finished
            or not isinstance(previous.keeper, IdleHandoffKeeper) or not previous.replacement
            or previous.keeper.factory is not session_factory
            or previous.keeper.attempt_id != previous.session.attempt_id
            or previous.keeper.supervisor is not previous.replacement
            or previous.session.factory is not session_factory):
        raise HTTPException(409, "HANDOFF_COORDINATOR_INVALID")
    if (Path(settings.data_dir).resolve() != Path(previous.session.settings.data_dir).resolve()
            or settings.database_url != previous.session.settings.database_url
            or bool(settings.offline_simulation) != bool(previous.session.settings.offline_simulation)):
        raise HTTPException(409, "HANDOFF_SETTINGS_MISMATCH")
    if not settings.offline_simulation and any(
        getattr(provider, "is_mock", None) is not False for provider in (semantic_reviewer, asr_reviewer) if provider
    ):
        raise HTTPException(409, "HANDOFF_MOCK_REVIEW_FORBIDDEN")
    with session_factory.begin() as db:
        _promote_dependencies(db)
        db.flush()
        if expected_job_id:
            job = db.get(Job, expected_job_id)
            if (job is None or job.status != "QUEUED" or job.paused or job.stale
                    or job.provider != "comfyui"):
                return None, previous
        else:
            statement = select(Job).where(Job.status == "QUEUED", Job.paused.is_(False), Job.stale.is_(False))
            if exclude_series_jobs:
                statement = statement.where(Job.id.not_in(_series_job_ids()))
            job = db.scalar(statement.order_by(Job.created_at, Job.id).limit(1))
            if not job or job.provider != "comfyui":
                return None, previous
        request = RenderRequest.model_validate(job.request)
        policy = _project_policy(db, job.project_id)
        required = set() if policy.advisory_model_reviews else (
            ({"VLM"} if policy.require_semantic_review or policy.require_style_review else set()) | (
                {"ASR"} if policy.require_audio_review and request.shot_spec.dialogue else set()))
        available = {kind for kind, provider in (("VLM", semantic_reviewer), ("ASR", asr_reviewer))
                     if provider and kind in previous._review_configs}
        if not required.issubset(available):
            raise HTTPException(409, "HANDOFF_REQUIRED_REVIEW_MISSING")
        if (not settings.offline_simulation
                and not available.issubset(set(previous._previous_releases) | set(previous._cold_fences))):
            raise HTTPException(409, "HANDOFF_REVIEW_COLD_FENCE_REQUIRED")
        from urllib.parse import urlsplit

        ports = [urlsplit(previous._review_configs[kind]["base_url"]).port for kind in available]
        if len(ports) != len(set(ports)):
            raise HTTPException(409, "HANDOFF_REVIEW_SERVICE_SHARED")
        job_id = job.id
    boundary = ReviewReleaseBoundary(previous.session, min_ram_mb=previous.min_ram_mb,
                                     min_vram_mb=previous.min_vram_mb, cold_fences=previous._cold_fences,
                                     review_configs=previous._review_configs,
                                     prior_releases=previous._previous_releases)
    reserved = previous.keeper.reserve(settings, boundary, job_id, previous.instance_id)
    if reserved is None:
        # Explicit release won the lifecycle section. The queued job has no
        # reservation or external intent and can start normally on a later tick.
        return None, previous
    lease_id = reserved["lease_id"]
    continuation, token = None, None
    result = None
    try:
        continuation = _ManagedContinuation(session_factory, settings, previous, boundary, job_id, lease_id)
        token = CURRENT_RESOURCE.set(lease_id)
        result = _run_one(session_factory, worker_id=worker_id, settings=settings, comfy_service=comfy_service,
                          comfy_client=comfy_client, semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                          expected_job_id=job_id, managed_continuation=continuation)
    finally:
        if token is not None:
            CURRENT_RESOURCE.reset(token)
        if not (continuation and continuation.next.session and continuation.next.session.finished
                and continuation.next.keeper):
            with session_factory.begin() as db:
                lease, job = db.get(ResourceLease, lease_id), db.get(Job, job_id)
                row = db.get(AppSetting, "handoff-reservation:" + job_id)
                newer_claim = bool(job and job.lease_owner and job.lease_owner != worker_id)
                if lease and lease.owner == "h3:" + job_id and lease.status == "ACTIVE" and not newer_claim:
                    lease.status = "RECONCILE_REQUIRED"
                if row and row.value.get("stage") == "RESERVED" and not newer_claim:
                    row.value = {**row.value, "stage": "RECONCILE_REQUIRED", "reason": "MANAGED_RUN_INCOMPLETE"}
                if job and job.status == "QUEUED" and not newer_claim:
                    try_transition(job, "NEEDS_REVIEW")
                    job.failure_code = "COMFY_HANDOFF_RECONCILIATION_REQUIRED"
    return result, continuation.next


def release_managed_series(session_factory, settings, coordinator, *, series_id=None, worker_id=None):
    """End a managed series: stop the owned renderer, then release its lease.

    The renderer is stopped and proved empty first, the exclusive lease is
    released afterwards. The idle keeper stops renewing before that shutdown.
    A failure at any step keeps the lease for reconciliation instead of
    pretending the hardware was released.

    When a production series owns the run, the intent to release is recorded
    before the first external action, and the lease release and the series
    state transition commit in ONE transaction.  A crash or a failed commit can
    therefore never leave a released lease behind a series that still claims
    to hold it, and a release that already committed is idempotent instead of
    being reported as a failure.
    """
    from sqlalchemy import text

    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler

    if coordinator is None or coordinator.keeper is None or coordinator.replacement is None:
        raise HTTPException(409, "HANDOFF_COORDINATOR_INVALID")
    supervisor, keeper = coordinator.replacement, coordinator.keeper
    lease_id = coordinator.session.lease_id
    if series_id and worker_id:
        from shine.comfyops.production_series import record_finalization_intent

        record_finalization_intent(session_factory, series_id, worker_id, lease_id, coordinator)
    # Stop renewal first: the heartbeat verifies a live, drained renderer, so
    # stopping the renderer while it still renews would make the keeper fail
    # and abort the very release it is meant to complete.
    keeper.stop_renewal()
    with keeper.lifecycle():
        with session_factory() as db:
            lease = db.get(ResourceLease, lease_id)
            status = lease.status if lease else None
        stopped = None
        if status == "ACTIVE":
            stopped = supervisor.stop_closed()
            supervisor.check_memory(coordinator.gpu_uuid, min_ram_mb=coordinator.min_ram_mb,
                                    min_vram_mb=coordinator.min_vram_mb)
        elif status != "RELEASED":
            raise HTTPException(409, "HANDOFF_RESOURCE_LEASE_LOST")
        with session_factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            lease = db.get(ResourceLease, lease_id)
            if lease is None:
                raise HTTPException(409, "HANDOFF_RESOURCE_LEASE_LOST")
            if stopped is not None and lease.status in {"ACTIVE", "RECONCILE_REQUIRED"}:
                ResourceScheduler().release(db, lease.id, lease.owner, reconciled=True)
            elif lease.status != "RELEASED":
                raise HTTPException(409, "HANDOFF_RESOURCE_LEASE_LOST")
            if series_id and worker_id:
                from shine.comfyops.production_series import mark_series_released

                mark_series_released(db, series_id, worker_id)
    keeper.finalize()
    return {"lease_id": lease_id, "stopped": stopped, "released": True, "idempotent": stopped is None}


_QUEUE_CHOICE = object()
"""Sentinel: let the global job queue pick the next shot of a sequence."""


def _series_job_ids():
    """The job ids a production series owns; the ordinary queue leaves them alone."""
    from shine.models import ProductionSeriesItem

    return select(ProductionSeriesItem.job_id).where(ProductionSeriesItem.job_id.is_not(None))


def _run_managed_loop(
    session_factory,
    worker_id,
    *,
    settings,
    recipe,
    review_configs,
    max_shots=8,
    comfy_service=None,
    comfy_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
    first_job_id=None,
    next_job_id=None,
    on_shot_complete=None,
    series_id=None,
    exclude_series_jobs=False,
):
    """The one managed production loop.

    ``first_job_id`` names the shot of the fresh managed startup.  ``next_job_id``
    is consulted after every finished shot and returns the job the run continues
    with, or ``None`` to end the run.  The exclusive lease is held across the
    whole run and released exactly once, at the end.

    ``exclude_series_jobs`` keeps the ordinary job queue away from the jobs a
    production series owns: a series drives its own shots in its own order.
    """
    from shine.comfyops.scheduler import CURRENT_RESOURCE, ResourceScheduler

    renderer_recipe = recipe.get("renderer") if isinstance(recipe, dict) else None
    if (not isinstance(renderer_recipe, dict) or not renderer_recipe.get("instance_id")
            or not isinstance(review_configs, dict)
            or not set(review_configs).issubset({"VLM", "ASR"})):
        raise HTTPException(409, "COMFY_STARTUP_ARGUMENTS_INVALID")
    if type(max_shots) is not int or not 1 <= max_shots <= 64:
        raise HTTPException(409, "COMFY_SERIES_LENGTH_INVALID")
    if on_shot_complete is not None and not callable(on_shot_complete):
        raise HTTPException(409, "COMFY_SERIES_CALLBACK_INVALID")
    if next_job_id is not None and not callable(next_job_id):
        raise HTTPException(409, "COMFY_SERIES_CALLBACK_INVALID")
    scheduler = ResourceScheduler()

    def begin(job_id_hint: str | None):
        """Reserve the exclusive lease and take ownership of a fresh start.

        Used for the first shot of a run and again whenever the renderer of the
        previous shot was already shut down: a run that has to start the
        renderer a second time is slower, but it is not a failed run.
        """
        with session_factory.begin() as db:
            if job_id_hint:
                candidate = db.get(Job, job_id_hint)
                if (candidate is None or candidate.status != "QUEUED" or candidate.paused
                        or candidate.stale or candidate.provider != "comfyui"):
                    logger.info("managed_loop_no_start job=%s status=%s", job_id_hint,
                                candidate.status if candidate else None)
                    return None
            else:
                statement = (
                    select(Job)
                    .where(Job.status == "QUEUED", Job.paused.is_(False), Job.stale.is_(False),
                           Job.provider == "comfyui")
                )
                if exclude_series_jobs:
                    statement = statement.where(Job.id.not_in(_series_job_ids()))
                candidate = db.scalar(statement.order_by(Job.created_at, Job.id).limit(1))
                if not candidate:
                    return None
            owner = "h3:" + candidate.id
            lease = scheduler.enqueue(db, owner, 16384, True, 100)
            if lease.status == "RELEASED":
                lease.status = "WAITING"
            db.commit()
            lease_id, job_id, project_id = lease.id, candidate.id, candidate.project_id
        with session_factory() as db:
            if not scheduler.admit(db, lease_id):
                logger.info("managed_loop_lease_not_admitted job=%s lease=%s", job_id, lease_id)
                return None
        with session_factory() as policy_db:
            advisory_only = _project_policy(policy_db, project_id).advisory_model_reviews
        configs = {} if advisory_only else review_configs
        if series_id:
            # The exclusive GPU lease is the proof of life of a running series.
            # Persist it on the series so a crashed worker leaves a reconciliation
            # trail instead of a series that can be re-queued under a live lease.
            from shine.comfyops.production_series import record_series_lease

            record_series_lease(session_factory, series_id, worker_id, lease_id)
        history_dir = Path(settings.data_dir).resolve() / "comfyops" / "handoff-history"
        continuation = _FirstManagedContinuation(
            session_factory, settings, job_id=job_id, lease_id=lease_id, recipe=renderer_recipe,
            review_configs=configs, history_dir=history_dir)
        return continuation, lease_id, job_id

    started = begin(first_job_id)
    if started is None:
        return []
    continuation, lease_id, job_id = started
    token = CURRENT_RESOURCE.set(lease_id)
    try:
        result = _run_one(session_factory, worker_id=worker_id, settings=settings,
                          comfy_service=comfy_service, comfy_client=comfy_client,
                          semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                          expected_job_id=job_id, managed_continuation=continuation)
    finally:
        CURRENT_RESOURCE.reset(token)
    shots = [result]
    coordinator = continuation.coordinator
    try:
        while coordinator is not None and len(shots) < max_shots:
            if on_shot_complete is not None:
                on_shot_complete(shots[-1], coordinator)
            target = next_job_id(shots[-1]) if next_job_id is not None else _QUEUE_CHOICE
            if target is _QUEUE_CHOICE:
                if coordinator.keeper is None:
                    break  # Recovery owns incomplete handoffs before any new start.
                result, coordinator = run_managed_once(session_factory, worker_id, coordinator, settings=settings,
                                                        comfy_service=comfy_service, comfy_client=comfy_client,
                                                        semantic_reviewer=semantic_reviewer,
                                                        asr_reviewer=asr_reviewer,
                                                        exclude_series_jobs=exclude_series_jobs)
            elif target is None:
                logger.info("managed_loop_no_next_job previous=%s", shots[-1])
                break
            elif getattr(coordinator, "keeper", None) is None:
                # The renderer of the previous shot was already shut down -
                # nothing held it in the idle handoff - so this shot cannot
                # continue a live handoff.  Starting the renderer again is
                # slower, but a run that has to do it is not a failed run.
                restarted = begin(target)
                if restarted is None:
                    logger.info("managed_loop_restart_unavailable previous=%s", shots[-1])
                    break
                continuation, fresh_lease, fresh_job = restarted
                token = CURRENT_RESOURCE.set(fresh_lease)
                try:
                    result = _run_one(session_factory, worker_id=worker_id, settings=settings,
                                      comfy_service=comfy_service, comfy_client=comfy_client,
                                      semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                                      expected_job_id=fresh_job, managed_continuation=continuation)
                finally:
                    CURRENT_RESOURCE.reset(token)
                coordinator = continuation.coordinator
            else:
                result, coordinator = run_managed_once(session_factory, worker_id, coordinator, settings=settings,
                                                        comfy_service=comfy_service, comfy_client=comfy_client,
                                                        semantic_reviewer=semantic_reviewer,
                                                        asr_reviewer=asr_reviewer,
                                                        expected_job_id=target)
            if result is None:
                logger.info("managed_loop_next_returned_none previous=%s", shots[-1])
                break
            shots.append(result)
    finally:
        # Every exit path releases the renderer and its exclusive lease.  A
        # failure in the completion callback or in the next-job resolver must
        # never leave the GPU leased with no series-driven recovery.  A release
        # failure is recorded, but it never masks the original error.
        if coordinator is not None and coordinator.keeper is not None:
            try:
                release_managed_series(session_factory, settings, coordinator, series_id=series_id,
                                        worker_id=worker_id if series_id else None)
            except Exception:
                logger.exception("managed_series_release_failed series_id=%s worker_id=%s",
                                 series_id, worker_id)
        else:
            logger.info("managed_loop_release_skipped coordinator=%s keeper=%s", coordinator is not None,
                        getattr(coordinator, "keeper", None) is not None)
    return shots


def run_managed_series(session_factory, worker_id, *, settings, recipe, review_configs, max_shots=8,
                       comfy_service=None, comfy_client=None, semantic_reviewer=None, asr_reviewer=None,
                       on_shot_complete=None):
    """Drive a queue of H3 shots behind one managed renderer.

    The first shot owns a fresh managed startup.  Every following shot
    continues the same fenced renderer through the idle keeper's lease
    transfer, so no second renderer is started and no exclusive resource is
    released between two shots: the serial model stages can never overlap.
    This is the unattended production path — the caller queues the shots and
    the worker drives them to completion.

    ``on_shot_complete`` is called with the finished job id before the next
    shot is reserved.  A dependent shot can only be created after its source
    job passed, so the hook is where the caller queues it; the fenced
    renderer keeps holding the exclusive admission across that gap.
    """
    return _run_managed_loop(
        session_factory, worker_id,
        settings=settings, recipe=recipe, review_configs=review_configs, max_shots=max_shots,
        comfy_service=comfy_service, comfy_client=comfy_client,
        semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
        on_shot_complete=on_shot_complete,
    )


def _run_managed_tela_loop(
    session_factory,
    worker_id,
    *,
    settings,
    max_shots: int = 16,
    tela_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
    first_job_id: str | None = None,
    next_job_id=None,
    on_shot_complete=None,
    series_id: str | None = None,
    exclude_series_jobs: bool = False,
) -> list[str]:
    """Run one or more independent Ref2VA shots behind a single managed Tela server."""
    from contextlib import nullcontext

    from shine.tela.managed_server import managed_tela_server

    if getattr(settings, "offline_simulation", False):
        # Offline simulation and mock never start a real backend and never upload to it.
        return []

    def _find_first_tela_job() -> str | None:
        if first_job_id:
            return first_job_id
        with session_factory() as db:
            stmt = select(Job).where(
                Job.status == "QUEUED",
                Job.paused.is_(False),
                Job.stale.is_(False),
                Job.provider == "tela",
            )
            if exclude_series_jobs:
                stmt = stmt.where(Job.id.not_in(_series_job_ids()))
            row = db.scalar(stmt.order_by(Job.created_at, Job.id).limit(1))
            return row.id if row is not None else None

    target_job_id = _find_first_tela_job()
    if not target_job_id:
        return []

    # ResourceScheduler keeps released leases as immutable receipts. A newly
    # admitted managed renderer needs its own owner identity, even when it is
    # resuming the same series/job. The shared arbiter still fences any old
    # ACTIVE or unreconciled owner; a released row is never recycled.
    owner_scope = f"tela-series:{series_id}" if series_id else f"tela-job:{target_job_id}"
    owner = f"{owner_scope}:{uuid4().hex[:12]}"
    with session_factory() as db:
        target = db.get(Job, target_job_id)
        frozen_runtime = (target.request or {}).get("tela_runtime") if target is not None else None
    ctx = (
        nullcontext(None)
        if tela_client is not None
        else managed_tela_server(
            session_factory,
            settings,
            purpose="tela_h3",
            owner=owner,
            **({"frozen_runtime": frozen_runtime} if frozen_runtime else {}),
        )
    )
    shots: list[str] = []
    with ctx as inst:
        active_client = tela_client or (inst.client if inst is not None else None)
        if active_client is None:
            raise HTTPException(409, "TELA_CLIENT_UNAVAILABLE")
        while target_job_id is not None and len(shots) < max_shots:
            done_id = _run_one(
                session_factory,
                worker_id=worker_id,
                settings=settings,
                tela_client=active_client,
                tela_instance=inst,
                semantic_reviewer=semantic_reviewer,
                asr_reviewer=asr_reviewer,
                expected_job_id=target_job_id,
            )
            if not done_id:
                break
            shots.append(done_id)
            if on_shot_complete is not None:
                on_shot_complete(done_id, None)
            if next_job_id is not None:
                target_job_id = next_job_id(done_id)
            else:
                target_job_id = None
    return shots


def _run_one(
    session_factory,
    provider: MockH3Provider | None = None,
    worker_id: str | None = None,
    *,
    settings: Settings | None = None,
    comfy_service: ComfyUIRenderService | None = None,
    comfy_client=None,
    tela_client=None,
    tela_instance=None,
    semantic_reviewer=None,
    asr_reviewer=None,
    expected_job_id=None,
    managed_continuation=None,
) -> str | None:
    worker_id = worker_id or f"worker-{uuid4().hex[:12]}"
    if provider is None:
        provider = MockH3Provider()
    heartbeat(session_factory, worker_id, status="online", phase="claiming")
    claimed: tuple[str, str, str, int, str, str, str] | None = None
    try:
        with session_factory.begin() as db:
            _register_worker(db, worker_id)
            _promote_dependencies(db)
            db.flush()
            candidate = db.scalar(
                select(Job)
                .where(Job.status == "QUEUED", Job.paused.is_(False), Job.stale.is_(False), Job.id == expected_job_id)
                .order_by(Job.created_at, Job.id)
                .limit(1)
            )
            if not candidate:
                return None
            from shine.comfyops.preproduction import enforce
            from shine.media.output_layout import output_root

            try:
                current_preproduction_hash = enforce(
                    db,
                    candidate.project_id,
                    offline=candidate.provider == "mock" or bool(settings and settings.offline_simulation),
                    data_dir=output_root(db, settings) if settings else None,
                    workflow_profile_id=candidate.workflow_profile_id if candidate.provider == "comfyui" else None,
                    render_request=candidate.request,
                )
                if candidate.preproduction_manifest_hash != current_preproduction_hash:
                    raise HTTPException(409, "PREPRODUCTION_OUTDATED")
            except HTTPException as exc:
                candidate.status = "NEEDS_REVIEW"
                candidate.state_version += 1
                candidate.failure_code = str(exc.detail)
                add_audit(
                    db,
                    "orchestrator",
                    "PREPRODUCTION_BLOCKED",
                    "job",
                    candidate.id,
                    {"code": str(exc.detail)},
                    project_id=candidate.project_id,
                )
                return candidate.id
            # Recheck immutable rules at the last boundary, including requests
            # rebuilt by the existing repair engine. A failed rule never submits.
            from shine.models import ProjectRuleLock

            if (candidate.request or {}).get("rulepack_id") or db.get(ProjectRuleLock, candidate.project_id):
                from shine.h3.rulebook import H3RulebookRegistry

                registry = H3RulebookRegistry(settings.data_dir / "h3-source-cache" if settings else None)
                try:
                    if settings and any(s["local_cache_status"] == "TAMPERED" for s in registry.cache_status()):
                        raise ValueError("OFFICIAL_CACHE_TAMPERED")
                    pack = registry.for_project(db, candidate.project_id)
                    request = RenderRequest.model_validate(candidate.request)
                    if not pack or not registry.validate(request, pack).passed:
                        raise ValueError("RULE_PREFLIGHT_FAILED")
                except ValueError:
                    candidate.status = "NEEDS_REVIEW"
                    candidate.state_version += 1
                    candidate.failure_code = "RULE_PREFLIGHT_FAILED"
                    add_audit(
                        db,
                        "orchestrator",
                        "RULE_PREFLIGHT_FAILED",
                        "job",
                        candidate.id,
                        project_id=candidate.project_id,
                    )
                    return candidate.id
            now = utcnow()
            lease_seconds = settings.worker_lease_seconds if settings else 30
            result = db.execute(
                update(Job)
                .where(
                    Job.id == candidate.id,
                    Job.status == "QUEUED",
                    Job.paused.is_(False),
                    Job.stale.is_(False),
                )
                .values(
                    status="SUBMITTING",
                    state_version=candidate.state_version + 1,
                    lease_owner=worker_id,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    heartbeat_at=now,
                )
            )
            if result.rowcount != 1:
                return None
            job = db.get(Job, candidate.id)
            attempt_no = len(job.attempts) + 1
            repair_context = job.pending_repair_context or {}
            manifest = [
                ReferenceManifestItem.model_validate(item) for item in (job.request or {}).get("reference_manifest", [])
            ]
            attempt = JobAttempt(
                job_id=job.id,
                attempt_no=attempt_no,
                request_fingerprint=job_fingerprint(job.request),
                status="SUBMIT_INTENT",
                lease_owner=worker_id,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                heartbeat_at=now,
                attempt_kind=str(repair_context.get("attempt_kind") or "initial"),
                parent_attempt_id=repair_context.get("parent_attempt_id"),
                request_snapshot=job.request,
                prompt_sha256=(job.request or {}).get("prompt_sha256"),
                parameter_sha256=parameter_fingerprint(job.request or {}),
                manifest_sha256=manifest_fingerprint(manifest),
                repair_reason=repair_context.get("reason"),
                repair_root_cause=repair_context.get("reason"),
            )
            db.add(attempt)
            db.flush()
            job.pending_repair_context = None
            add_audit(
                db,
                "orchestrator",
                "SUBMIT_INTENT",
                "job",
                job.id,
                {
                    "attempt_no": attempt_no,
                    "provider": job.provider,
                    "attempt_kind": attempt.attempt_kind,
                    "request_revision": job.request_revision,
                    "prompt_sha256": attempt.prompt_sha256,
                    "parameter_sha256": attempt.parameter_sha256,
                },
                project_id=job.project_id,
            )
            claimed = (
                job.id,
                job.idempotency_key,
                attempt.id,
                job.state_version,
                job.provider,
                job.mock_scenario,
                job.project_id,
            )
    except Exception as exc:
        heartbeat(session_factory, worker_id, status="error", error=f"claim: {type(exc).__name__}")
        logger.exception("claim_failed")
        return None

    job_id, idempotency_key, attempt_id, expected_version, job_provider, scenario, project_id = claimed
    try:
        if job_provider == "tela" and not (settings is not None and settings.offline_simulation):
            return _run_tela_job(
                session_factory,
                job_id=job_id,
                attempt_id=attempt_id,
                expected_version=expected_version,
                worker_id=worker_id,
                settings=settings,
                tela_client=tela_client,
                tela_instance=tela_instance,
                semantic_reviewer=semantic_reviewer,
                asr_reviewer=asr_reviewer,
            )
        if job_provider == "comfyui":
            from contextlib import nullcontext

            guard_scope = (_ManagedRenderHeartbeat(session_factory, worker_id, job_id, attempt_id,
                                                    expected_version, settings.worker_lease_seconds)
                           if managed_continuation is not None else nullcontext(None))
            with guard_scope as managed_guard:
                return _run_comfy_job(
                    session_factory,
                    job_id=job_id,
                    attempt_id=attempt_id,
                    expected_version=expected_version,
                    worker_id=worker_id,
                    settings=settings,
                    comfy_service=comfy_service,
                    comfy_client=comfy_client,
                    semantic_reviewer=semantic_reviewer,
                    asr_reviewer=asr_reviewer,
                    managed_continuation=managed_continuation,
                    managed_guard=managed_guard,
                )
        return _run_mock_job(
            session_factory,
            provider,
            job_id=job_id,
            idempotency_key=idempotency_key,
            attempt_id=attempt_id,
            expected_version=expected_version,
            scenario=scenario,
            worker_id=worker_id,
            settings=settings,
        )
    except Exception as exc:
        # Provider exception text may contain URLs, credentials, or private input.
        logger.error("job_execution_failed job_id=%s error_type=%s", job_id, type(exc).__name__)
        detail = getattr(exc, "detail", None)
        if isinstance(detail, str) and detail:
            # The exception's own code names the blocked step without carrying
            # provider text, URLs or payloads into the log.
            logger.error("job_execution_failed_code job_id=%s code=%s", job_id, detail)
        elif isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{3,63}", str(exc)):
            logger.error("job_execution_failed_code job_id=%s code=%s", job_id, str(exc))
        try:
            with session_factory.begin() as db:
                job = db.get(Job, job_id)
                attempt = db.get(JobAttempt, attempt_id)
                expected_failure_version = expected_version
                if (job and attempt and job.status == "RUNNING" and job.provider_job_id
                        and attempt.provider_job_id == job.provider_job_id):
                    expected_failure_version += 1  # Acknowledgement is one guarded transition.
                owned = (job and attempt and job.lease_owner == worker_id and attempt.lease_owner == worker_id
                         and job.state_version == expected_failure_version and job.status in {"SUBMITTING", "RUNNING"}
                         and job.lease_expires_at and job.lease_expires_at > utcnow()
                         and attempt.lease_expires_at > utcnow() and not job.stale and _shot_is_current(db, job))
                if owned:
                    from shine.schemas import is_real_render_provider

                    real_provider = is_real_render_provider(job.provider)
                    if real_provider and attempt.provider_job_id:
                        job.failure_code = (
                            "TELA_WORKER_EXCEPTION_WITH_EXTERNAL"
                            if job.provider == "tela"
                            else "COMFY_WORKER_EXCEPTION_WITH_EXTERNAL"
                        )
                        attempt.reconciliation_state = "worker_exception_known_id"
                    elif real_provider and attempt.prompt_graph_sha256:
                        job.failure_code = (
                            "TELA_SUBMISSION_OUTCOME_UNKNOWN"
                            if job.provider == "tela"
                            else "COMFY_SUBMISSION_OUTCOME_UNKNOWN"
                        )
                        attempt.status = "ACK_UNCERTAIN"
                        attempt.reconciliation_state = "submission_unknown"
                    else:
                        job.failure_code = "WORKER_EXCEPTION"
                    job.lease_owner = None
                    job.lease_expires_at = None
                    try_transition(job, "NEEDS_REVIEW")
                    if not real_provider or not (attempt.provider_job_id or attempt.prompt_graph_sha256):
                        attempt.status = "FAILED"
                        attempt.failure_code = "WORKER_EXCEPTION"
                    add_audit(
                        db,
                        "orchestrator",
                        "WORKER_EXCEPTION",
                        "job",
                        job.id,
                        {"error": type(exc).__name__},
                        project_id=job.project_id,
                    )
        except Exception:  # pragma: no cover
            logger.exception("worker_error_state_failed")
        heartbeat(session_factory, worker_id, status="error", error=f"job: {type(exc).__name__}")
        return job_id


def _run_mock_job(
    session_factory,
    provider: MockH3Provider,
    *,
    job_id: str,
    idempotency_key: str,
    attempt_id: str,
    expected_version: int,
    scenario: str,
    worker_id: str,
    settings: Settings | None = None,
) -> str:
    heartbeat(session_factory, worker_id, current_job_id=job_id, phase="submitting")
    try:
        submission = provider.submit(idempotency_key, scenario)
    except SubmissionUncertain as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = str(exc)
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "ACK_UNCERTAIN"
            attempt.failure_code = str(exc)
            transition(job, "NEEDS_REVIEW")
            add_audit(
                db,
                "orchestrator",
                "SUBMISSION_ACK_UNCERTAIN",
                "job",
                job.id,
                {"resubmitted": False},
                project_id=job.project_id,
            )
        heartbeat(session_factory, worker_id, phase="review")
        return job_id
    except ProviderFailure as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = exc.code
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = exc.code
            transition(job, "REPAIR_PENDING")
            add_audit(
                db,
                "mock-worker",
                "MOCK_RENDER_FAILED",
                "job",
                job.id,
                {"failure_code": exc.code},
                project_id=job.project_id,
            )
            project = db.get(Project, job.project_id)
            report = FusedQCResult(
                result="failed",
                hard_failures=[HardFailure(code=exc.code, evidence="The mock renderer reported a scripted failure")],
                review_confidence=1.0,
                human_review_required=True,
                is_mock=True,
                coverage={"technical": "not_run", "semantic": "not_run", "asr": "not_run"},
            )
            _auto_repair(
                db,
                job,
                attempt,
                report=report,
                failure_code=exc.code,
                project_auto_enabled=_effective_auto_repair(job, project),
                worker_id=worker_id,
            )
        return job_id

    with session_factory.begin() as db:
        guarded = _guard_claimed_job(
            db,
            job_id=job_id,
            expected_state_version=expected_version,
            worker_id=worker_id,
            attempt_id=attempt_id,
            settings=settings,
        )
        if guarded is None:
            return job_id
        job, attempt = guarded
        job.provider_job_id = submission.provider_job_id
        job.heartbeat_at = utcnow()
        attempt.provider_job_id = submission.provider_job_id
        attempt.submit_ack_at = utcnow()
        attempt.status = "ACKNOWLEDGED"
        transition(job, "RUNNING")
        transition(job, "QC_PENDING")
        report = _mock_report(submission)
        _record_mock_qc(db, job, attempt, report)
        transition(job, "PASSED")
        job.last_qc_result = "passed"
        job.quality_verification = VERIFICATION_MOCK
        job.lease_owner = None
        job.lease_expires_at = None
        add_audit(
            db,
            "mock-worker",
            "MOCK_WORKFLOW_PASSED",
            "job",
            job.id,
            report,
            project_id=job.project_id,
        )
    heartbeat(session_factory, worker_id, phase="idle", processed_delta=1)
    return job_id


def _load_comfy_context(
    db: Session, job: Job
) -> tuple[WorkflowProfile | None, RenderRequest, list[ReferenceManifestItem], dict[str, Asset], QualityPolicy, str]:
    profile = db.get(WorkflowProfile, job.workflow_profile_id) if job.workflow_profile_id else None
    request = RenderRequest.model_validate(job.request)
    manifest = [ReferenceManifestItem.model_validate(item) for item in request.reference_manifest]
    assets = {
        asset.id: asset
        for asset in db.scalars(select(Asset).where(Asset.id.in_([item.asset_id for item in manifest]))).all()
    }
    # A continuity derivative is not an Asset: it is a derived, provenance-bound
    # artifact of a source job.  It is loaded under its own identity and is
    # never mistaken for a user-approved master.
    for item in manifest:
        if item.asset_id in assets:
            continue
        if item.role != "continuity_derivative":
            raise ComfyReferenceError(
                "A manifest reference is missing from the local asset registry",
                details={"label": item.label, "asset_id": item.asset_id},
            )
        from shine.media.continuity import load_continuity_reference
        from shine.schemas import FrameRole

        continuity = request.shot_spec.continuity
        if item.frame_role == FrameRole.LAST and continuity.next_job_id:
            source_job_id = continuity.next_job_id
            cont_mode = "next_first_frame"
        else:
            if continuity.mode.value == "cut" or not continuity.previous_job_id:
                raise ComfyReferenceError(
                    "A continuity reference has no bound source job",
                    details={"label": item.label, "asset_id": item.asset_id},
                )
            source_job_id = continuity.previous_job_id
            cont_mode = continuity.mode.value
        try:
            assets[item.asset_id] = load_continuity_reference(
                db, job.project_id, item.asset_id, source_job_id, cont_mode,
            )
        except ValueError as exc:
            raise ComfyReferenceError(
                str(exc), details={"label": item.label, "asset_id": item.asset_id},
            ) from exc
    # The held tail is not a manifest reference either: it is the previous take's own final latent
    # rows, loaded under their own identity and checked against what the frozen request names.
    if request.hold_latent:
        from shine.comfy.latent_tail import TAIL_LATENT_FRAMES
        from shine.media.continuity import LATENT_TAIL_MODE, load_continuity_reference

        hold = request.hold_latent
        artifact_id = str(hold.get("artifact_id") or "")
        source_job_id = str(hold.get("source_job_id") or "")
        if not artifact_id or not source_job_id or int(hold.get("frames") or 0) != TAIL_LATENT_FRAMES:
            raise ComfyReferenceError(
                "The request names no usable held tail",
                details={"artifact_id": artifact_id, "source_job_id": source_job_id},
            )
        try:
            held = load_continuity_reference(db, job.project_id, artifact_id, source_job_id, LATENT_TAIL_MODE)
        except ValueError as exc:
            raise ComfyReferenceError(str(exc), details={"artifact_id": artifact_id}) from exc
        if held.sha256 != str(hold.get("sha256") or ""):
            raise ComfyReferenceError(
                "The held tail changed after the request was frozen",
                details={"artifact_id": held.id, "expected": hold.get("sha256"), "actual": held.sha256},
            )
        assets[held.id] = held
    # A stored request names the path its reference had when the job was
    # created.  Moving the output root changes that path without changing the
    # bytes or the asset identity, so the in-memory request is pointed at the
    # current file before upload/QC reads it.
    from shine.media.output_layout import refresh_reference_paths

    request = refresh_reference_paths(db, request)
    manifest = [ReferenceManifestItem.model_validate(item) for item in request.reference_manifest]
    project = db.get(Project, job.project_id)
    policy = QualityPolicy.from_dict(project.quality_policy if project else None)
    language = project.language if project else "Chinese"
    return profile, request, manifest, assets, policy, language


def _renderer_client(settings: Settings, *, max_retries: int = 2):
    """The renderer client for this worker.

    A local renderer must never be reached through an environment proxy: the
    managed path refuses a client that could be redirected, and reference
    bytes travel over that connection. Only an explicitly allowed remote
    renderer keeps the environment proxy behaviour.
    """

    return ComfyUIClient(
        settings.comfyui_base_url, timeout_s=10, max_retries=max_retries,
        trust_env=bool(settings.allow_remote_comfyui),
    )


def _isolated_mock_handoff(settings, reviewers):
    """Only isolated offline simulation may use the synthetic handoff."""
    return settings.offline_simulation and all(
        reviewer is None or getattr(reviewer, "is_mock", False) for reviewer in reviewers
    )


def _managed_recipe(settings):
    """Read the operator's managed renderer recipe, if one is configured."""
    path = settings.managed_recipe_path or os.getenv("SHINE_MANAGED_RECIPE", "").strip()
    if not path:
        return None
    from shine.comfyops.runtime_configuration import load_runtime_recipe

    recipe, _sha = load_runtime_recipe(
        settings, expected_sha256=settings.managed_recipe_sha256 or None, path=path)
    return recipe


def _managed_review_specs(recipe, semantic_reviewer, asr_reviewer):
    """Bind each configured reviewer to its own owned review service."""
    from urllib.parse import urlsplit

    specs = {}
    for kind, provider in (("VLM", semantic_reviewer), ("ASR", asr_reviewer)):
        if provider is None:
            continue
        config = getattr(provider, "config", None)
        base_url = getattr(config, "base_url", None)
        port = urlsplit(base_url).port if base_url else None
        entry = (recipe.get("reviews") or {}).get(kind)
        if entry is None or not port or entry["port"] != port:
            # Review is advisory. Missing route/service coverage is recorded
            # by QC, while the real H3 render continues normally.
            continue
        specs[kind] = {**entry, "base_url": base_url}
    return specs


def _handoff_preflight_allowed(settings, reviewers):
    return _isolated_mock_handoff(settings, reviewers)


def _collect_comfy_reviews(*, request, settings, artifact_path, digest, job_id, project_id, remote_consent,
                           semantic_reviewer, asr_reviewer, review_revision, asset_root=None, terminology_hint=""):
    technical = TechnicalQC(ffprobe_path=settings.ffprobe_path, ffmpeg_path=settings.ffmpeg_path).check(
        artifact_path,
        expectations=TechnicalExpectations(
            duration_s=request.expected_duration_s, expect_audio=bool(request.shot_spec.dialogue),
            expected_width=request.output_width, expected_height=request.output_height,
            expected_frames=request.expected_frames,
        ),
        shot_spec=request.shot_spec,
    )
    transcript, transcript_findings, asr_error = _transcript_review(
        asr=asr_reviewer, artifact_path=artifact_path, spec=request.shot_spec, remote_consent=remote_consent,
        context=terminology_hint,
    )
    semantic_results, semantic_error = _semantic_review(
        reviewer=semantic_reviewer, job_id=job_id, spec=request.shot_spec, style=request.style_snapshot,
        artifact_path=artifact_path, artifact_sha256=digest, settings=settings, asset_root=asset_root,
        remote_consent=remote_consent,
        project_id=project_id, transcript=transcript, reference_manifest=request.reference_manifest,
        review_revision=review_revision,
        independent_input=({"artifact_id": request.style_input_assessment_id,
                            "sha256": request.style_input_assessment_sha256}
                           if request.style_input_assessment_id else None),
    )
    return technical, transcript, transcript_findings, asr_error, semantic_results, semantic_error


def _finalize_comfy_attempt(
    session_factory,
    *,
    job_id: str,
    attempt_id: str,
    expected_state_version: int | None,
    worker_id: str,
    settings: Settings,
    service: ComfyUIRenderService | None,
    prompt_id: str,
    semantic_reviewer=None,
    asr_reviewer=None,
    managed_handoff=None,
    prefetched_output: tuple[bytes, str] | None = None,
    prefetched_tail: bytes | None = None,
) -> str:
    """Download the external output, run every quality gate and decide the outcome.

    This is shared by the normal render path and by crash recovery, so a task
    that ComfyUI already finished is always collected, checked and advanced
    without a second render.
    """
    with session_factory.begin() as db:
        job = db.get(Job, job_id)
        attempt = db.get(JobAttempt, attempt_id)
        if not job or not attempt:
            return job_id
        profile, request, manifest, assets, policy, language = _load_comfy_context(db, job)
        project = db.get(Project, job.project_id)
        remote_consent = bool(project and project.allow_remote_review)
        project_id = job.project_id
        existing = db.get(MediaArtifact, job.artifact_id) if job.artifact_id else None
        from shine.media.artifacts import safe_asset_path
        from shine.media.output_layout import (
            ensure_storage_writable,
            output_root,
            project_type_dir,
        )
        from shine.media.output_names import TYPE_VIDEO
        from shine.media.video_layout import shot_output_subdir
        from shine.media.video_naming import clip_filename

        # The real file on disk carries the project, shot and episode the
        # ledger already knows; the hash remains the identity.  An adopted
        # first take goes to the adopted folder, a retake waits in history
        # until the person explicitly selects it.

        clip_name = clip_filename(db, project, job)
        clip_folder = shot_output_subdir(db, job)
        clip_directory = project_type_dir(db, project, TYPE_VIDEO, subdir=clip_folder)
        root = output_root(db, settings)
        ensure_storage_writable(db)
        from shine.models import AppSetting

        recheck = db.get(AppSetting, "qc-recheck:" + job.id)
        review_revision = recheck.value.get("request_id") if recheck else None
        if existing and existing.attempt_id != attempt_id:
            existing = None
        artifact_path: Path | None = None
        if existing:
            # Preserve the distinction between an absent stored artifact and
            # a render that has not yet been collected. Never redownload an
            # existing attempt's missing or changed artifact during recheck.
            artifact_path = safe_asset_path(root, existing.storage_path)

    relative: str
    digest: str
    byte_size: int
    content_type: str
    tail_relative: str | None = None
    tail_sha256: str | None = None
    if artifact_path is None:
        if prefetched_output is not None:
            from types import SimpleNamespace

            result = SimpleNamespace(
                status="completed",
                content=prefetched_output[0],
                content_type=prefetched_output[1],
                tail_latent_bytes=prefetched_tail,
                error_code=None,
            )
        else:
            assert service is not None
            result = service.poll(prompt_id)
        if result.status != "completed" or result.content is None or not result.content_type:
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db,
                    job_id=job_id,
                    expected_state_version=expected_state_version if expected_state_version is not None else -1,
                    worker_id=worker_id,
                    attempt_id=attempt_id,
                    allowed_status=("RUNNING", "QC_PENDING", "SUBMITTING"),
                    settings=settings,
                )
                if guarded is None:
                    return job_id
                job, attempt = guarded
                job.failure_code = result.error_code or "COMFY_OUTPUT_MISSING"
                job.lease_owner = None
                job.lease_expires_at = None
                attempt.status = "FAILED"
                attempt.failure_code = job.failure_code
                attempt.reconciliation_state = result.status
                if job.status in {"SUBMITTING", "RUNNING"}:
                    try_transition(job, "QC_PENDING")
                try_transition(job, "NEEDS_REVIEW")
                db.add(
                    ExternalJobReconciliation(
                        job_id=job.id,
                        provider_job_id=prompt_id,
                        action="collect_output",
                        result=result.status,
                        evidence={"error_code": result.error_code},
                    )
                )
                add_audit(
                    db,
                    "comfy-worker",
                    "COMFY_OUTPUT_RECONCILIATION_REQUIRED",
                    "job",
                    job.id,
                    {"result": result.status, "error_code": result.error_code},
                    project_id=job.project_id,
                )
            return job_id
        relative, digest, byte_size = store_artifact(
            root, project_id, job_id, result.content, result.content_type,
            filename=clip_name, subdir=clip_folder, directory=clip_directory,
        )
        content_type = result.content_type
        artifact_path = root / relative
        if result.tail_latent_bytes:
            # The take's own final rows, exactly as they were sampled: what the shot that continues
            # from it holds.  They belong to this take and not to the output library.
            from shine.comfy.latent_tail import write_tail_latent

            data_dir = Path(settings.data_dir)
            tail_sha256 = write_tail_latent(
                result.tail_latent_bytes, data_dir / "continuity-tails" / job_id / "tail.latent",
            )
            tail_relative = f"continuity-tails/{job_id}/tail.latent"
        stored_digest = _file_digest(artifact_path)
        if stored_digest != digest:
            with session_factory.begin() as db:
                job = db.get(Job, job_id)
                attempt = db.get(JobAttempt, attempt_id)
                if job:
                    job.failure_code = "ARTIFACT_HASH_MISMATCH"
                    job.lease_owner = None
                    job.lease_expires_at = None
                    if job.status not in {"NEEDS_REVIEW", "FAILED"}:
                        try_transition(job, "NEEDS_REVIEW")
                    if attempt:
                        attempt.status = "FAILED"
                        attempt.failure_code = "ARTIFACT_HASH_MISMATCH"
            return job_id
    else:
        relative = str(existing.storage_path)  # type: ignore[union-attr]
        digest = str(existing.sha256)  # type: ignore[union-attr]
        byte_size = int(existing.byte_size)  # type: ignore[union-attr]
        content_type = str(existing.content_type)  # type: ignore[union-attr]
        # A previously collected artifact may have changed since recheck was
        # requested. Revalidate it before giving any bytes to a reviewer.
        try:
            artifact_path = safe_asset_path(root, relative)
            if artifact_path.stat().st_size != byte_size or _file_digest(artifact_path) != digest:
                raise ValueError("artifact changed")
        except (OSError, ValueError, HTTPException):
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db, job_id=job_id,
                    expected_state_version=expected_state_version if expected_state_version is not None else -1,
                    worker_id=worker_id, attempt_id=attempt_id,
                    allowed_status=("RUNNING", "QC_PENDING", "SUBMITTING"), settings=settings,
                )
                if guarded:
                    job, _attempt = guarded
                    job.failure_code = "ARTIFACT_HASH_MISMATCH"
                    job.lease_owner = None
                    job.lease_expires_at = None
                    try_transition(job, "NEEDS_REVIEW")
            return job_id

    # Record the downloaded bytes before any process lifecycle operation. A
    # ComfyUI restart may erase in-memory history; recovery must retain the
    # exact output and must never submit the render again to recover it.
    with session_factory.begin() as db:
        guarded = _guard_claimed_job(
            db, job_id=job_id,
            expected_state_version=expected_state_version if expected_state_version is not None else -1,
            worker_id=worker_id, attempt_id=attempt_id,
            allowed_status=("RUNNING", "QC_PENDING", "SUBMITTING"), settings=settings,
        )
        if guarded is None:
            return job_id
        collected_job, collected_attempt = guarded
        if not collected_job.artifact_id:
            artifact = MediaArtifact(
                project_id=project_id, job_id=job_id, attempt_id=attempt_id,
                artifact_kind="video", storage_path=relative, sha256=digest,
                byte_size=byte_size, content_type=content_type, is_mock=False,
                provenance={"prompt_id": prompt_id},
            )
            db.add(artifact)
            db.flush()
            collected_job.artifact_id = artifact.id
            collected_attempt.output_path = relative
            collected_attempt.output_sha256 = digest
            collected_attempt.output_bytes = byte_size
            add_audit(db, "comfy-worker", "COMFY_OUTPUT_PERSISTED", "job", job_id,
                      {"attempt_id": attempt_id, "artifact_id": artifact.id, "sha256": digest},
                      project_id=project_id)
        if tail_relative and not collected_job.tail_latent_path:
            collected_job.tail_latent_path = tail_relative
            collected_job.tail_latent_sha256 = tail_sha256
            add_audit(db, "comfy-worker", "COMFY_TAIL_LATENT_PERSISTED", "job", job_id,
                      {"attempt_id": attempt_id, "sha256": tail_sha256}, project_id=project_id)

    if request.self_review_scope == "basic" and not request.shot_spec.characters:
        semantic_reviewer = None
    # Real local reviewers are suggestions for the human who follows.  They
    # are queued as durable, independent work items after this shot's bytes and
    # technical checks are final, so they never hold the renderer or the GPU
    # lease and never gate the next shot.  Explicit mock reviewers remain on
    # the offline/simulation path, where they are cheap and are the only QC.
    mock_only = (
        (semantic_reviewer is None or getattr(semantic_reviewer, "is_mock", False))
        and (asr_reviewer is None or getattr(asr_reviewer, "is_mock", False))
        and bool(semantic_reviewer or asr_reviewer)
    )
    decoupled_reviews = bool(policy.advisory_model_reviews) and not mock_only
    if decoupled_reviews:
        semantic_reviewer = None
        asr_reviewer = None
    review_scope = None
    if semantic_reviewer or asr_reviewer or managed_handoff is not None:
        from shine.comfyops.model_calls import TrackedProvider
        from shine.comfyops.models import ResourceLease
        from shine.comfyops.scheduler import CURRENT_RESOURCE, ResourceScheduler

        # Offline simulation is restricted to isolated mock reviewers. A real
        # renderer's HTTP unload is not evidence of process ownership or host
        # memory release, even if its own CUDA counters report idle.
        simulated = _isolated_mock_handoff(settings, (semantic_reviewer, asr_reviewer))
        if not simulated and managed_handoff is None:
            with session_factory.begin() as release_db:
                current_job = release_db.get(Job, job_id)
                lease = release_db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job_id))
                if lease is None:
                    lease = ResourceScheduler().enqueue(release_db, "h3:" + job_id, 16384, True, 100)
                lease.status = "RECONCILE_REQUIRED"
                current_job.failure_code = "COMFY_HANDOFF_OWNERSHIP_UNVERIFIED"
                current_job.lease_owner = None
                current_job.lease_expires_at = None
                try_transition(current_job, "NEEDS_REVIEW")
                add_audit(release_db, "comfy-worker", "COMFY_HANDOFF_BLOCKED", "job", job_id,
                          {"attempt_id": attempt_id, "reason": current_job.failure_code,
                           "render_resubmission": False}, project_id=project_id)
            return job_id

        if managed_handoff is None:
            # This path is limited to isolated offline mock simulation.
            try:
                service.client.free_models()
            except Exception:
                with session_factory.begin() as release_db:
                    current_job = release_db.get(Job, job_id)
                    current_job.failure_code = "MODEL_RELEASE_RECONCILIATION_REQUIRED"
                    current_job.lease_owner = None
                    current_job.lease_expires_at = None
                    try_transition(current_job, "NEEDS_REVIEW")
                return job_id
            with session_factory.begin() as release_db:
                lease = release_db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job_id))
                if lease:
                    ResourceScheduler().release(release_db, lease.id, lease.owner, reconciled=True)
            CURRENT_RESOURCE.set(None)
        if semantic_reviewer and request.self_review_scope == "basic":
            from shine.quality.basic_character_reviewer import BasicCharacterReviewer
            from shine.quality.semantic import LocalVisionReviewer

            if isinstance(semantic_reviewer, LocalVisionReviewer):
                semantic_reviewer = BasicCharacterReviewer(
                    semantic_reviewer.config, resource_mb=semantic_reviewer.resource_budget_mb("review")
                )
        if managed_handoff is not None:
            from shine.comfyops.handoff_preparation import ManagedReviewCoordinator

            if not isinstance(managed_handoff, ManagedReviewCoordinator):
                raise HTTPException(409, "HANDOFF_COORDINATOR_INVALID")
            with session_factory() as db:
                lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job_id))
                if not lease:
                    raise HTTPException(409, "HANDOFF_RESOURCE_LEASE_LOST")
                lease_id = lease.id
            review_scope = managed_handoff.review(
                session_factory, settings, job_id, attempt_id, lease_id, worker_id, expected_state_version,
                project_id, semantic_reviewer, asr_reviewer,
            )
        else:
            if semantic_reviewer:
                semantic_reviewer = TrackedProvider(semantic_reviewer, session_factory, project_id,
                                                     reviewer_kind="VLM", production_job_id=job_id)
            if asr_reviewer:
                asr_reviewer = TrackedProvider(asr_reviewer, session_factory, project_id, reviewer_kind="ASR",
                                               production_job_id=job_id)

    from contextlib import nullcontext

    # The script's own terminology is handed to the recognizer before the
    # transcript exists, so a proper name is read with the characters the
    # script uses instead of being corrected afterwards.
    from shine.services import project_terminology_hint

    with session_factory() as db:
        terminology_hint = project_terminology_hint(db, project_id)

    with review_scope or nullcontext((semantic_reviewer, asr_reviewer)) as (semantic, asr):
        reviewed = _collect_comfy_reviews(
            request=request, settings=settings, artifact_path=artifact_path, digest=digest, job_id=job_id,
            project_id=project_id, remote_consent=remote_consent, semantic_reviewer=semantic, asr_reviewer=asr,
            review_revision=review_revision, asset_root=root, terminology_hint=terminology_hint,
        )
        technical, transcript, transcript_findings, asr_error, semantic_results, semantic_error = reviewed
    if request.self_review_scope == "basic":
        from shine.quality.basic_character_reviewer import CharacterReview
        from shine.quality.basic_review import (
            CharacterReviewResponse,
            character_evidence_from_response,
            dialogue_evidence_from_transcript,
            evaluate_basic_gates,
        )

        characters = ()
        character_response = None
        if not semantic_error and len(semantic_results) == 1 and isinstance(semantic_results[0], CharacterReview):
            result = semantic_results[0]
            character_response = result.response
            bound = {
                character
                for character in request.shot_spec.characters
                if any(
                    item.content_type.startswith("image/")
                    and item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}
                    and (item.role or "").casefold() not in {"scene", "location", "prop", "costume", "voice"}
                    and (item.asset_id == character or item.role == character
                         or character_reference_matches(character, item.entity_id))
                    for item in request.reference_manifest
                )
            }
            try:
                characters = character_evidence_from_response(
                    CharacterReviewResponse.model_validate(result.response),
                    expected_characters=request.shot_spec.characters, reference_characters=bound,
                    artifact_sha256=result.input_sha256, reviewer=result.model, is_mock=result.is_mock,
                )
            except ValueError:
                characters = ()
                character_response = None
                semantic_error = "BASIC_CHARACTER_RESPONSE_INVALID"
        dialogue = (dialogue_evidence_from_transcript(request.shot_spec, transcript, digest)
                    if transcript and not asr_error and request.shot_spec.dialogue else None)
        size = request.basic_review_resolution
        gates, fused = evaluate_basic_gates(
            shot=request.shot_spec, technical=technical, expected_resolution=(size.width, size.height),
            artifact_sha256=digest, characters=characters, dialogue=dialogue, character_response=character_response,
            character_error=semantic_error, audio_error=asr_error,
            offline_simulation=bool(settings.offline_simulation),
        )
    else:
        gates, fused = evaluate_gates(
            policy=policy,
            shot_spec=request.shot_spec,
            technical=technical,
            semantic_results=semantic_results,
            semantic_error=semantic_error,
            transcript_findings=transcript_findings,
            asr_error=asr_error,
            transcript_model=transcript.model if transcript else None,
            transcript_is_mock=bool(transcript.is_mock) if transcript else False,
            style_version_id=request.style_version_id,
            style_hash=request.style_hash,
            reference_count=len(manifest),
        )

    with session_factory.begin() as db:
        guarded = _guard_claimed_job(
            db,
            job_id=job_id,
            expected_state_version=expected_state_version if expected_state_version is not None else -1,
            worker_id=worker_id,
            attempt_id=attempt_id,
            allowed_status=("RUNNING", "QC_PENDING", "SUBMITTING"),
            settings=settings,
        )
        if guarded is None:
            return job_id
        job, attempt = guarded
        job.provider_job_id = job.provider_job_id or prompt_id
        artifact = db.get(MediaArtifact, job.artifact_id) if job.artifact_id else None
        if artifact is None or artifact.attempt_id != attempt.id:
            artifact = MediaArtifact(
                project_id=job.project_id,
                job_id=job.id,
                attempt_id=attempt.id,
                artifact_kind="video",
                storage_path=relative,
                sha256=digest,
                byte_size=byte_size,
                content_type=content_type,
                is_mock=False,
                provenance={"prompt_id": prompt_id},
            )
            db.add(artifact)
            db.flush()
            job.artifact_id = artifact.id
        attempt.output_path = relative
        attempt.output_sha256 = digest
        attempt.output_bytes = byte_size
        attempt.progress = 100
        attempt.status = "COMPLETED"
        if attempt.reconciliation_state != "adopted_persisted_artifact":
            # An adopted artifact keeps how it was recovered; only bytes that
            # were downloaded here are recorded as collected.
            attempt.reconciliation_state = "collected"
        attempt.reconciled_at = utcnow()
        job.last_qc_result = fused.result
        _record_gates(db, job, attempt, artifact, gates, fused, transcript)
        if job.status in {"SUBMITTING", "RUNNING"}:
            transition(job, "QC_PENDING")
        job.lease_owner = None
        job.lease_expires_at = None
        job.quality_verification = (
            VERIFICATION_MOCK if any(gate.is_mock for gate in gates)
            else VERIFICATION_PARTIAL if request.self_review_scope == "basic" and fused.result == "needs_review"
            else VERIFICATION_REAL
        )
        if fused.result == STATUS_PASSED:
            job.failure_code = None
            transition(job, "PASSED")
        elif fused.result == STATUS_FAILED:
            transition(job, "REPAIR_PENDING")
            job.failure_code = "QC_FAILED"
            project = db.get(Project, job.project_id)
            _auto_repair(
                db,
                job,
                attempt,
                report=fused,
                failure_code="QC_FAILED",
                project_auto_enabled=_effective_auto_repair(job, project),
                worker_id=worker_id,
                project_language=language,
            )
        elif _only_advisory_reviews_outstanding(gates):
            # The local small-model self-review is outstanding and nothing
            # else is.  Its findings are reported for the human review that
            # follows, but they never stop the autonomous film generation and
            # they never spend a repair on a model opinion.
            job.failure_code = None
            transition(job, "PASSED")
            add_audit(
                db,
                "comfy-worker",
                "ADVISORY_MODEL_REVIEW_PENDING",
                "job",
                job.id,
                {
                    "gates": [
                        gate.gate_name for gate in gates
                        if gate.advisory and gate.status not in {STATUS_PASSED, STATUS_NOT_APPLICABLE}
                    ],
                    "qc_result": fused.result,
                    "human_review_required": True,
                },
                project_id=job.project_id,
            )
        else:
            try_transition(job, "NEEDS_REVIEW")
            job.failure_code = "QC_NEEDS_REVIEW"
            decision = RepairEngine().plan(
                fused,
                retries_left=max(0, job.max_semantic_retries - job.semantic_retries),
                auto_repair_enabled=False,
            )
            job.last_repair_plan = decision.plan.model_dump(mode="json")
        add_audit(
            db,
            "comfy-worker",
            "COMFY_ARTIFACT_QC",
            "job",
            job.id,
            {
                "qc_result": fused.result,
                "sha256": digest,
                "coverage": fused.coverage,
                "gates": {gate.gate_name: gate.status for gate in gates},
                "verification": job.quality_verification,
            },
            project_id=job.project_id,
        )
        technical_gate = next((gate for gate in gates if gate.gate_name == "technical"), None)
        if decoupled_reviews and technical_gate is not None and technical_gate.status == STATUS_PASSED:
            from shine.quality.advisory_queue import enqueue_advisory_reviews

            enqueue_advisory_reviews(db, job, attempt, artifact, policy)
    heartbeat(session_factory, worker_id, phase="idle", processed_delta=1)
    return job_id


def _file_digest(path: Path) -> str:
    import hashlib

    with path.open("rb") as media:
        return hashlib.file_digest(media, "sha256").hexdigest()


def _run_tela_job(
    session_factory,
    *,
    job_id: str,
    attempt_id: str,
    expected_version: int,
    worker_id: str,
    settings: Settings | None,
    tela_client,
    tela_instance=None,
    semantic_reviewer=None,
    asr_reviewer=None,
) -> str:
    """Execute one 7-stage Ref2VA job on its frozen local Tela transport and shared QC."""
    import tempfile

    from shine.comfy.client import ComfyError, ComfySubmissionUncertain
    from shine.comfy.workflow import graph_hash
    from shine.foundation.h3 import (
        ComfyH3Executor,
        H3ExecutionError,
        H3ExecutionRequest,
        H3ReferenceInput,
        resolve_ref2va_first_frame_guide_slot,
    )
    from shine.media.artifacts import safe_asset_path
    from shine.media.output_layout import output_root
    from shine.models import ProductionSeries, ProductionSeriesItem
    from shine.strategy import GenerationStrategy
    from shine.tela.client import TelaClientError, TelaSubmissionUncertain
    from shine.tela.executor import run_tela_h3_ref2va, validate_tela_h3_request
    from shine.tela.mie_graph import MIE_TELA_PROTOCOL

    settings = settings or Settings.from_env()
    if tela_client is None:
        raise HTTPException(409, "TELA_CLIENT_UNAVAILABLE")

    with session_factory.begin() as db:
        job = db.get(Job, job_id)
        attempt = db.get(JobAttempt, attempt_id)
        if not job or not attempt:
            return job_id
        _profile, request, manifest, assets, _policy, _language = _load_comfy_context(db, job)
        root = output_root(db, settings)
        frozen_runtime = getattr(request, "tela_runtime", None) or {}
        mie = frozen_runtime.get("protocol") == MIE_TELA_PROTOCOL
        ref_inputs: list[H3ReferenceInput] = []
        for entry in manifest:
            asset = assets.get(entry.asset_id)
            if asset is None:
                raise H3ExecutionError("TELA_REFERENCE_ASSET_MISSING", f"参考素材不存在：{entry.asset_id}")
            ref_path = safe_asset_path(root, asset.storage_path)
            ctype = (entry.content_type or asset.content_type or "").lower()
            family = (
                "audio"
                if ctype.startswith("audio/") or entry.use_as.value == "audio"
                else ("video" if ctype.startswith("video/") or entry.use_as.value == "video" else "image")
            )
            ref_inputs.append(
                H3ReferenceInput(
                    family=family,
                    path=ref_path,
                    filename=asset.filename or ref_path.name,
                    content_type=asset.content_type or entry.content_type or "application/octet-stream",
                    sha256=asset.sha256,
                    role_label=entry.label or "",
                    duration_s=entry.duration_s if mie else None,
                    soundtrack=bool(getattr(entry, "soundtrack", False)),
                )
            )
        strategy_obj = GenerationStrategy.model_validate(request.strategy) if request.strategy else None
        prompt_text = str(request.compiled_prompt or "")
        held_ref = None
        if mie and request.hold_latent:
            held = assets[str(request.hold_latent["artifact_id"])]
            held_ref = H3ReferenceInput(
                family="latent", path=safe_asset_path(root, held.storage_path),
                filename=held.filename, content_type=held.content_type, sha256=held.sha256,
            )
        h3_req = H3ExecutionRequest(
            prompt_text=prompt_text,
            prompt_sha256=str(request.prompt_sha256 or ""),
            duration_s=float(request.expected_duration_s),
            width=int(request.output_width or 672),
            height=int(request.output_height or 384),
            seed=int(request.seed if request.seed is not None else 77),
            references=ref_inputs,
            generation_mode=request.generation_mode.value,
            variant_id=strategy_obj.model_variant_id if strategy_obj is not None else "h3-ref2va-int8-convrot",
            accelerator_id=strategy_obj.accelerator_id if strategy_obj is not None else "native20",
            second_pass=strategy_obj.second_pass_spec() if strategy_obj is not None else None,
            style_loras=strategy_obj.style_lora_specs() if strategy_obj is not None else (),
            motion_loras=(),
            tail_latent=bool(request.tail_latent) if mie else False,
            hold_latent=held_ref,
            tela_runtime=frozen_runtime if mie else None,
            frozen_graph_sha256=request.workflow_profile_hash if mie else None,
            first_frame_guide_slot=(
                resolve_ref2va_first_frame_guide_slot(
                    manifest, request.shot_spec.continuity.mode.value,
                    generation_mode="Ref2VA", holds_tail=held_ref is not None,
                )
                if mie and held_ref is None else None
            ),
            dialogue=[line.model_dump(mode="json") for line in request.shot_spec.dialogue] if mie else [],
            reference_manifest=[entry.model_dump(mode="json") for entry in manifest] if mie else [],
            idempotency_key=request.idempotency_key,
            ffmpeg_path=settings.ffmpeg_path,
        )
        blockers = [] if mie else validate_tela_h3_request(h3_req)
        if blockers:
            job.failure_code = blockers[0]["code"]
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = blockers[0]["code"]
            try_transition(job, "NEEDS_REVIEW")
            return job_id
        from shine.tela.binding import h3_runtime_drift

        live_identity = (getattr(tela_instance, "spec", None) or {}).get("model_identity") or {}
        drift = h3_runtime_drift(frozen_runtime, live_identity) if tela_instance is not None else []
        if mie and tela_instance is None:
            drift = ["owned_runtime"]
        if drift:
            # The plan froze one runtime; this instance is another.  The take is
            # not submitted and the difference is named for a human.
            job.failure_code = "TELA_RUNTIME_CHANGED"
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.failure_code = "TELA_RUNTIME_CHANGED"
            add_audit(db, "tela-worker", "TELA_RUNTIME_CHANGED", "job", job.id,
                      {"drift": drift}, project_id=job.project_id)
            try_transition(job, "NEEDS_REVIEW")
            return job_id

    if not heartbeat(
        session_factory,
        worker_id,
        current_job_id=job_id,
        phase="submitting",
        expected_state_version=expected_version,
        attempt_id=attempt_id,
        lease_seconds=settings.worker_lease_seconds,
    ):
        return job_id

    intent_sha = graph_hash({
        "job_id": job_id,
        "attempt_id": attempt_id,
        "prompt_sha256": h3_req.prompt_sha256,
        "seed": h3_req.seed,
        "width": h3_req.width,
        "height": h3_req.height,
        "duration_s": h3_req.duration_s,
        "refs": [r.sha256 for r in h3_req.references],
    })
    def _record_intent(actual_sha: str, _graph: dict[str, Any] | None = None) -> None:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                raise H3ExecutionError("TELA_OWNERSHIP_LOST", "任务已不允许提交。")
            g_job, g_attempt = guarded
            g_attempt.prompt_graph_sha256 = actual_sha
            g_attempt.submit_intent_at = utcnow()
            add_audit(
                db,
                "tela-worker",
                "TELA_SUBMIT_INTENT",
                "job",
                g_job.id,
                {"attempt_id": attempt_id, "intent_sha256": actual_sha},
                project_id=g_job.project_id,
            )

    if not mie:
        _record_intent(intent_sha)

    current_version = expected_version

    def _on_submitted(video_id: str) -> None:
        nonlocal current_version
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=current_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                allowed_status=("SUBMITTING",),
                settings=settings,
            )
            if guarded is None:
                return
            g_job, g_attempt = guarded
            g_job.provider_job_id = video_id
            g_attempt.provider_job_id = video_id
            g_attempt.submit_ack_at = utcnow()
            try_transition(g_job, "RUNNING")
            current_version = g_job.state_version
            add_audit(
                db,
                "tela-worker",
                "TELA_SUBMITTED",
                "job",
                g_job.id,
                {"attempt_id": attempt_id, "video_id": video_id},
                project_id=g_job.project_id,
            )

    def _hb() -> None:
        if mie:
            assert_instance_ownership(session_factory, tela_instance)
        if not heartbeat(
            session_factory,
            worker_id,
            current_job_id=job_id,
            phase="rendering",
            expected_state_version=current_version,
            attempt_id=attempt_id,
            lease_seconds=settings.worker_lease_seconds,
        ):
            raise H3ExecutionError("TELA_OWNERSHIP_LOST", "本次运行的归属在执行期间丢失，已停止提交与发布。")

    from shine.tela.managed_server import assert_instance_ownership

    try:
        assert_instance_ownership(session_factory, tela_instance)
    except HTTPException as exc:
        code = str((exc.detail or {}).get("code") if isinstance(exc.detail, dict) else exc.detail)
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=current_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                allowed_status=("SUBMITTING", "RUNNING"),
                settings=settings,
            )
            if guarded is not None:
                g_job, g_attempt = guarded
                g_job.failure_code = code[:64] or "TELA_INSTANCE_OWNERSHIP_LOST"
                g_job.lease_owner = None
                g_job.lease_expires_at = None
                g_attempt.failure_code = g_job.failure_code
                try_transition(g_job, "NEEDS_REVIEW")
        return job_id

    last_cancel_check = 0.0

    def _should_cancel() -> bool:
        nonlocal last_cancel_check
        if time.monotonic() - last_cancel_check < 1.0:
            return False
        last_cancel_check = time.monotonic()
        with session_factory() as db:
            state = db.scalar(
                select(ProductionSeries.status)
                .join(ProductionSeriesItem, ProductionSeriesItem.series_id == ProductionSeries.id)
                .where(ProductionSeriesItem.job_id == job_id)
            )
            return state in {"CANCEL_REQUESTED", "CANCELLED"}

    try:
        if mie:
            tela_res = ComfyH3Executor().execute(
                tela_client, h3_req, on_before_submit=_record_intent, on_submitted=_on_submitted,
                should_cancel=_should_cancel, on_heartbeat=_hb,
                poll_timeout_s=settings.comfy_render_timeout_seconds, poll_interval_s=0.5,
            )
        else:
            with tempfile.TemporaryDirectory(prefix="shine-tela-d7-") as tmp:
                tela_res = run_tela_h3_ref2va(
                    tela_client, h3_req, work_dir=Path(tmp),
                    instance_startup_id=(
                        getattr(tela_instance, "instance_startup_id", None)
                        or getattr(tela_instance, "startup_id", None)
                        or "tela-injected"
                    ),
                    config_sha256=getattr(tela_instance, "config_sha256", None) or intent_sha,
                    model_identity=(getattr(tela_instance, "spec", None) or {}).get("model_identity"),
                    on_submitted=_on_submitted, on_heartbeat=_hb,
                )
        if tela_res.status != "completed" or not tela_res.output_bytes:
            code = "RUN_CANCELLED" if tela_res.status == "cancelled" else "TELA_EXECUTION_FAILED"
            raise H3ExecutionError(
                str(tela_res.error_code or code),
                str(tela_res.error or "Tela 未返回视频输出"),
            )
        mp4_bytes = tela_res.output_bytes
        video_id = str(tela_res.prompt_id or "")
        if mie:
            _hb()
    except (TelaSubmissionUncertain, ComfySubmissionUncertain):
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=current_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                allowed_status=("SUBMITTING", "RUNNING"),
                settings=settings,
            )
            if guarded is not None:
                g_job, g_attempt = guarded
                g_job.failure_code = "TELA_SUBMISSION_OUTCOME_UNKNOWN"
                g_job.lease_owner = None
                g_job.lease_expires_at = None
                g_attempt.status = "ACK_UNCERTAIN"
                g_attempt.reconciliation_state = "submission_unknown"
                g_attempt.failure_code = "TELA_SUBMISSION_OUTCOME_UNKNOWN"
                try_transition(g_job, "NEEDS_REVIEW")
        return job_id
    except (H3ExecutionError, TelaClientError, ComfyError) as exc:
        code = getattr(exc, "code", None) or "TELA_EXECUTION_FAILED"
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=current_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                allowed_status=("SUBMITTING", "RUNNING"),
                settings=settings,
            )
            if guarded is not None:
                g_job, g_attempt = guarded
                g_job.failure_code = str(code)[:64]
                g_job.lease_owner = None
                g_job.lease_expires_at = None
                g_attempt.status = "FAILED"
                g_attempt.failure_code = str(code)[:64]
                try_transition(g_job, "NEEDS_REVIEW")
        return job_id

    outcome = _finalize_comfy_attempt(
        session_factory,
        job_id=job_id,
        attempt_id=attempt_id,
        expected_state_version=current_version,
        worker_id=worker_id,
        settings=settings,
        service=None,
        prompt_id=video_id,
        semantic_reviewer=semantic_reviewer,
        asr_reviewer=asr_reviewer,
        prefetched_output=(mp4_bytes, "video/mp4"),
        prefetched_tail=tela_res.tail_latent_bytes if mie else None,
    )
    if not mie:
        _cleanup_tela_remote_after_publish(
            session_factory, tela_client, job_id=job_id, attempt_id=attempt_id, video_id=video_id
        )
    return outcome


def _cleanup_tela_remote_after_publish(
    session_factory, tela_client, *, job_id: str, attempt_id: str, video_id: str
) -> None:
    """The remote copy may only go once the artifact, its SHA and the receipt are durable."""
    from shine.tela.executor import cleanup_remote_video

    if not video_id:
        return
    with session_factory() as db:
        job = db.get(Job, job_id)
        attempt = db.get(JobAttempt, attempt_id)
        durable = bool(
            job
            and job.artifact_id
            and attempt
            and attempt.output_sha256
            and attempt.provider_job_id == video_id
        )
    if durable:
        cleanup_remote_video(tela_client, video_id)


def _run_comfy_job(
    session_factory,
    *,
    job_id: str,
    attempt_id: str,
    expected_version: int,
    worker_id: str,
    settings: Settings | None,
    comfy_service: ComfyUIRenderService | None,
    comfy_client,
    semantic_reviewer=None,
    asr_reviewer=None,
    managed_continuation=None,
    managed_guard=None,
) -> str:
    settings = settings or Settings.from_env()
    client = comfy_client or _renderer_client(settings)
    if comfy_service is None:
        from shine.media.output_layout import output_root

        with session_factory() as db:
            root = output_root(db, settings)
        service = ComfyUIRenderService(client, root)
    else:
        service = comfy_service
    with session_factory.begin() as db:
        job = db.get(Job, job_id)
        attempt = db.get(JobAttempt, attempt_id)
        if not job or not attempt:
            return job_id
        profile, request, manifest, assets, _policy, _language = _load_comfy_context(db, job)
        project_id = job.project_id
        is_oom_fallback_attempt = attempt.attempt_kind == "oom_low_vram"
        prior_oom_fallback = is_oom_fallback_attempt or any(
            a.attempt_kind == "oom_low_vram" or a.failure_code == "COMFY_CUDA_OOM"
            for a in job.attempts
            if a.id != attempt.id
        )
        if profile is None and request.strategy is None:
            job.failure_code = "COMFY_WORKFLOW_PROFILE_MISSING"
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = job.failure_code
            try_transition(job, "REPAIR_PENDING")
            add_audit(
                db,
                "orchestrator",
                "COMFY_WORKFLOW_MISSING",
                "job",
                job.id,
                project_id=job.project_id,
            )
            return job_id
    if not heartbeat(session_factory, worker_id, current_job_id=job_id, phase="submitting",
                     expected_state_version=expected_version, attempt_id=attempt_id,
                     lease_seconds=settings.worker_lease_seconds):
        return job_id
    if managed_continuation is not None:
        if not isinstance(managed_continuation, _ManagedAttemptContext) or managed_continuation.job_id != job_id:
            raise HTTPException(409, "HANDOFF_COORDINATOR_INVALID")
        managed_guard.check()
        managed_continuation.before_prepare(service, attempt_id, worker_id, expected_version)
    low_vram_decision = None
    if profile is None and request.strategy is not None:
        # Dynamic per-shot compilation: this job carries a frozen strategy, so
        # its graph is compiled here from the strategy plus this shot's own
        # reference manifest.  The compilation happens OUTSIDE any write
        # transaction (it reads the live renderer's object_info over HTTP) and
        # is fully deterministic - the same strategy and manifest re-compile
        # to the same graph hash that the request builder already recorded.
        from shine.comfyops.loras import verify_frozen_motion_loras
        from shine.foundation.h3 import (
            GraphCompileError,
            H3ExecutionError,
            StyleLoraError,
            compile_h3_graph,
            decide_low_vram_attention,
            evaluate_style_lora_selection,
            is_low_vram_guard_variant,
            render_reference_counts,
            request_tail_inputs,
            resolve_frozen_graph_execution_form,
            resolve_ref2va_first_frame_guide_slot,
        )
        from shine.strategy import GenerationStrategy

        try:
            strategy = GenerationStrategy.model_validate(request.strategy)
        except ValueError:
            strategy = None
        if strategy is None:
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db, job_id=job_id, expected_state_version=expected_version,
                    worker_id=worker_id, attempt_id=attempt_id, settings=settings)
                if guarded is None:
                    return job_id
                job, attempt = guarded
                job.failure_code = "STRATEGY_CONTRACT_INVALID"
                job.lease_owner = None
                job.lease_expires_at = None
                attempt.status = "FAILED"
                attempt.failure_code = job.failure_code
                try_transition(job, "REPAIR_PENDING")
            return job_id
        try:
            live_object_info = client.object_info()
        except Exception as exc:  # noqa: BLE001 - an unreachable renderer must not silently compile an unverifiable graph
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db, job_id=job_id, expected_state_version=expected_version,
                    worker_id=worker_id, attempt_id=attempt_id, settings=settings)
                if guarded is None:
                    return job_id
                job, attempt = guarded
                job.failure_code = "STRATEGY_RENDERER_OBJECT_INFO_UNAVAILABLE"
                job.lease_owner = None
                job.lease_expires_at = None
                attempt.status = "FAILED"
                attempt.failure_code = job.failure_code
                try_transition(job, "REPAIR_PENDING")
                add_audit(db, "comfy-worker", "STRATEGY_RENDERER_UNREACHABLE", "job", job.id, {
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    "hint": "渲染器不可达或未启动；确认受管实例运行后再重试。",
                }, project_id=project_id)
            return job_id
        try:
            resolved_loras = ()
            frozen_specs = strategy.style_lora_specs()
            motion_loras = request.motion_loras
            if strategy.style_loras or motion_loras:
                with session_factory() as ro_db:
                    if strategy.style_loras:
                        resolved_loras = evaluate_style_lora_selection(
                            ro_db, settings, strategy.style_loras,
                            variant_id=strategy.model_variant_id, object_info=live_object_info,
                        )
                    if motion_loras:
                        verify_frozen_motion_loras(ro_db, settings, motion_loras, object_info=live_object_info)
            shot_mode = request.generation_mode.value
            is_fl2va_job = shot_mode in {"I2VA", "L2VA", "FL2VA"}
            # Worker only executes the frozen per-shot request; it never re-routes
            # modes or substitutes another weight family.
            if strategy.generation_mode != shot_mode:
                raise GraphCompileError(
                    "STRATEGY_MODE_MISMATCH",
                    "冻结请求的生片模式与冻结有效策略的模式不一致，拒绝执行。",
                    {"request_mode": shot_mode, "strategy_mode": strategy.generation_mode},
                )
            if is_fl2va_job and strategy.second_pass.enabled:
                raise GraphCompileError(
                    "SECOND_PASS_UNSUPPORTED_FOR_MODE",
                    f"{shot_mode} 模式不支持开启二次精修，拒绝执行。",
                    {"generation_mode": shot_mode, "recipe_id": strategy.second_pass.recipe_id},
                )
            ref_counts = render_reference_counts(manifest)
            guide_slot = (
                None
                if is_fl2va_job
                else resolve_ref2va_first_frame_guide_slot(
                    manifest,
                    request.shot_spec.continuity.mode.value,
                    generation_mode=shot_mode,
                    holds_tail=(request.hold_latent is not None),
                )
            )
            # The tail arguments come from the frozen request itself, so the graph compiled here is
            # the one the request builder recorded the hash of.  Saving a tail and holding one are
            # separate: the request says which of the two this take does.
            tail_inputs = request_tail_inputs(
                tail_latent=bool(request.tail_latent),
                hold_latent=request.hold_latent is not None,
                duration_s=request.expected_duration_s,
            )
            low_vram_decision = decide_low_vram_attention(
                width=request.output_width,
                height=request.output_height,
                duration_s=request.expected_duration_s,
                guide_frame_count=(
                    ref_counts["image_count"] if is_fl2va_job else (1 if guide_slot is not None else 0)
                ),
                threshold=settings.h3_low_vram_attention_token_threshold,
                force_low_vram_attention=True if is_oom_fallback_attempt else None,
                **ref_counts,
            )
            # The frozen request is the authority for the graph it demands.  One
            # shot has two legal graphs (MiniMaxLowVRAMAttention mounted or not);
            # a request frozen before the high-watermark gate (or pre-v3 LoRA
            # migration / pre-guide upgrade) keeps rendering exactly as it was frozen.
            resolved_form = resolve_frozen_graph_execution_form(
                request.workflow_profile_hash,
                generation_mode=shot_mode,
                variant_id=strategy.model_variant_id,
                accelerator_id=strategy.accelerator_id,
                second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                first_frame_guide_slot=guide_slot,
                style_loras=resolved_loras,
                motion_loras=motion_loras,
                **ref_counts,
                **tail_inputs,
            )
            if resolved_form is None and frozen_specs and resolved_loras != frozen_specs:
                resolved_form = resolve_frozen_graph_execution_form(
                    request.workflow_profile_hash,
                    generation_mode=shot_mode,
                    variant_id=strategy.model_variant_id,
                    accelerator_id=strategy.accelerator_id,
                    second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                    first_frame_guide_slot=guide_slot,
                    style_loras=frozen_specs,
                    motion_loras=motion_loras,
                    **ref_counts,
                    **tail_inputs,
                )
            frozen_form = resolved_form[0] if resolved_form is not None else None
            legacy_realism_lora = resolved_form[1] if resolved_form is not None else False
            effective_guide_slot = resolved_form[2] if resolved_form is not None else guide_slot
            if (not is_oom_fallback_attempt and frozen_form is not None
                    and frozen_form != low_vram_decision.enabled):
                low_vram_decision = replace(
                    low_vram_decision, enabled=frozen_form, reason="frozen_request")
            profile = compile_h3_graph(
                generation_mode=shot_mode,
                variant_id=strategy.model_variant_id,
                accelerator_id=strategy.accelerator_id,
                second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                first_frame_guide_slot=effective_guide_slot,
                object_info=live_object_info,
                low_vram_attention=low_vram_decision.enabled,
                low_vram_decision=low_vram_decision,
                style_loras=resolved_loras,
                motion_loras=motion_loras,
                _legacy_realism_lora=legacy_realism_lora,
                **ref_counts,
                **tail_inputs,
            )
            hash_matches = profile.graph_sha256 == request.workflow_profile_hash
            if (
                not hash_matches
                and resolved_loras
                and frozen_specs
                and [(s.lora_id, s.sha256, s.strength_model, s.trigger_word) for s in resolved_loras]
                == [(s.lora_id, s.sha256, s.strength_model, s.trigger_word) for s in frozen_specs]
            ):
                frozen_profile = compile_h3_graph(
                    generation_mode=shot_mode,
                    variant_id=strategy.model_variant_id,
                    accelerator_id=strategy.accelerator_id,
                    second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                    first_frame_guide_slot=effective_guide_slot,
                    object_info=live_object_info,
                    low_vram_attention=low_vram_decision.enabled,
                    low_vram_decision=low_vram_decision,
                    style_loras=frozen_specs,
                    motion_loras=motion_loras,
                    _legacy_realism_lora=legacy_realism_lora,
                    **ref_counts,
                    **tail_inputs,
                )
                hash_matches = frozen_profile.graph_sha256 == request.workflow_profile_hash
                if not hash_matches and is_oom_fallback_attempt and low_vram_decision.enabled:
                    hash_matches = is_low_vram_guard_variant(
                        frozen_profile.graph_sha256,
                        expected_graph_sha256=request.workflow_profile_hash,
                        generation_mode=shot_mode,
                        variant_id=strategy.model_variant_id,
                        accelerator_id=strategy.accelerator_id,
                        second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                        first_frame_guide_slot=effective_guide_slot,
                        style_loras=frozen_specs,
                        motion_loras=motion_loras,
                        **ref_counts,
                        **tail_inputs,
                    )
            if not hash_matches and is_oom_fallback_attempt and low_vram_decision.enabled:
                hash_matches = is_low_vram_guard_variant(
                    profile.graph_sha256,
                    expected_graph_sha256=request.workflow_profile_hash,
                    generation_mode=shot_mode,
                    variant_id=strategy.model_variant_id,
                    accelerator_id=strategy.accelerator_id,
                    second_pass=None if is_fl2va_job else strategy.second_pass_spec(),
                    first_frame_guide_slot=effective_guide_slot,
                    style_loras=resolved_loras,
                    motion_loras=motion_loras,
                    **ref_counts,
                    **tail_inputs,
                )
            if not hash_matches or profile.checkpoint_id != request.model_checkpoint_id:
                raise GraphCompileError(
                    "WORKFLOW_IDENTITY_CHANGED", "逐镜执行图与冻结请求的图哈希或 checkpoint 不一致。",
                    {"expected": request.workflow_profile_hash, "actual": profile.graph_sha256},
                )
        except (GraphCompileError, H3ExecutionError, StyleLoraError) as exc:
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db, job_id=job_id, expected_state_version=expected_version,
                    worker_id=worker_id, attempt_id=attempt_id, settings=settings)
                if guarded is None:
                    return job_id
                job, attempt = guarded
                job.failure_code = exc.code if isinstance(exc, StyleLoraError) else f"STRATEGY_COMPILE_{exc.code}"
                job.lease_owner = None
                job.lease_expires_at = None
                attempt.status = "FAILED"
                attempt.failure_code = job.failure_code
                try_transition(job, "REPAIR_PENDING")
                add_audit(db, "comfy-worker", "STRATEGY_COMPILE_FAILED", "job", job.id, {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }, project_id=job.project_id)
            return job_id
        if profile.validated_against and (
                profile.validated_against.get("missing_nodes")
                or profile.validated_against.get("missing_inputs")):
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db, job_id=job_id, expected_state_version=expected_version,
                    worker_id=worker_id, attempt_id=attempt_id, settings=settings)
                if guarded is None:
                    return job_id
                job, attempt = guarded
                job.failure_code = "STRATEGY_GRAPH_NODE_MISSING"
                job.lease_owner = None
                job.lease_expires_at = None
                attempt.status = "FAILED"
                attempt.failure_code = job.failure_code
                try_transition(job, "REPAIR_PENDING")
                add_audit(db, "comfy-worker", "STRATEGY_GRAPH_NODE_MISSING", "job", job.id, {
                    "missing_nodes": profile.validated_against.get("missing_nodes"),
                    "missing_inputs": profile.validated_against.get("missing_inputs"),
                }, project_id=job.project_id)
            return job_id
        with session_factory.begin() as db:
            # "seq_len", not "tokens": the audit sanitizer treats any key containing
            # "token" as a credential and stores it as "[redacted]".
            add_audit(db, "comfy-worker", "STRATEGY_GRAPH_COMPILED", "job", job_id, {
                "execution_identity": profile.execution_identity(),
                "low_vram_attention": low_vram_decision.enabled,
                "low_vram_attention_reason": low_vram_decision.reason,
                "estimated_attention_seq_len": (
                    low_vram_decision.estimate.total_tokens if low_vram_decision.estimate is not None else None
                ),
                "low_vram_attention_threshold": low_vram_decision.threshold,
            }, project_id=project_id)
    if not heartbeat(session_factory, worker_id, current_job_id=job_id, phase="submitting",
                     expected_state_version=expected_version, attempt_id=attempt_id,
                     lease_seconds=settings.worker_lease_seconds):
        return job_id
    try:
        prepared = service.prepare(
            request,
            profile,
            assets,
            seed=request.seed,
            project_id=project_id,
        )
    except ComfyPendingWorkflowMapping as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = exc.code
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = exc.code
            transition(job, "NEEDS_REVIEW")
            add_audit(
                db,
                "comfy-worker",
                "COMFY_WORKFLOW_MAPPING_PENDING",
                "job",
                job.id,
                {"details": exc.details},
                project_id=job.project_id,
            )
        return job_id
    except ComfyError as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = exc.code
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = exc.code
            attempt.reconciliation_state = "rejected_before_queue"
            transition(job, "REPAIR_PENDING")
            add_audit(
                db,
                "comfy-worker",
                "COMFY_SUBMIT_FAILED",
                "job",
                job.id,
                {"code": exc.code, "details": exc.details},
                project_id=job.project_id,
            )
        return job_id

    if managed_guard is not None:
        managed_guard.check()
    # The submission intent is durable before the external call. If the call
    # is accepted but the response is lost, the persisted graph hash is enough
    # to find the original task instead of submitting a second one.
    with session_factory.begin() as db:
        attempt = db.get(JobAttempt, attempt_id)
        if attempt is None:
            return job_id
        attempt.prompt_graph_sha256 = prepared.prompt_graph_sha256
        attempt.status = "SUBMIT_INTENT"
        attempt.heartbeat_at = utcnow()
        add_audit(
            db,
            "comfy-worker",
            "COMFY_SUBMIT_INTENT",
            "job",
            job_id,
            {
                "prompt_graph_sha256": prepared.prompt_graph_sha256,
                "uploaded_references": prepared.uploaded_references,
            },
            project_id=project_id,
        )

    if managed_continuation is not None:
        managed_continuation.activate(attempt_id, worker_id, expected_version)
        managed_guard.check()

    try:
        with session_factory() as submit_db:
            from sqlalchemy import text

            from shine.comfyops.preproduction import enforce

            submit_db.execute(text("BEGIN IMMEDIATE"))
            current = submit_db.get(Job, job_id)
            try:
                from shine.media.output_layout import output_root

                pin = enforce(
                    submit_db,
                    project_id,
                    offline=settings.offline_simulation,
                    data_dir=output_root(submit_db, settings),
                    workflow_profile_id=current.workflow_profile_id,
                    render_request=current.request,
                )
                if pin != current.preproduction_manifest_hash:
                    raise HTTPException(409, "PREPRODUCTION_OUTDATED")
                if not _guard_claimed_job(
                    submit_db,
                    job_id=job_id,
                    expected_state_version=expected_version,
                    worker_id=worker_id,
                    attempt_id=attempt_id,
                    settings=settings,
                ):
                    submit_db.commit()  # persist a guard's rejection before ending this writer transaction
                    return job_id
                if managed_continuation is not None:
                    from copy import deepcopy

                    from shine.comfy.workflow import graph_hash
                    from shine.comfyops.handoff_activation import _check
                    from shine.comfyops.resource_epoch import read_epoch
                    from shine.models import AppSetting

                    _, managed_instance = _check(
                        submit_db, settings, job_id, attempt_id, managed_continuation.lease_id,
                        managed_continuation.instance_id, worker_id, expected_version,
                    )
                    activation = submit_db.get(AppSetting, "renderer-activation:" + attempt_id)
                    activation_value = activation.value if activation else {}
                    if (activation_value.get("stage") != "CONFIRMED" or activation_value.get("job_id") != job_id
                            or activation_value.get("lease_id") != managed_continuation.lease_id
                            or activation_value.get("instance_sha256") != managed_instance.sha256
                            or read_epoch(submit_db) != activation_value.get("physical_release", {}).get(
                                "observed_resource_epoch")):
                        raise HTTPException(409, "COMFY_ACTIVATION_INTENT_CHANGED")
                    prepared = replace(prepared, prompt=deepcopy(prepared.prompt))
                    persisted_graph_hash = submit_db.get(JobAttempt, attempt_id).prompt_graph_sha256
                    if (graph_hash(prepared.prompt) != prepared.prompt_graph_sha256
                            or persisted_graph_hash != prepared.prompt_graph_sha256):
                        raise HTTPException(409, "COMFY_PROMPT_GRAPH_CHANGED")
                    managed_continuation.supervisor.verify_binding(
                        managed_instance.payload.get("url", ""), managed_instance.payload.get("process"),
                    )
                    _check(submit_db, settings, job_id, attempt_id, managed_continuation.lease_id,
                           managed_continuation.instance_id, worker_id, expected_version)
            except HTTPException as exc:
                if managed_continuation is not None:
                    from shine.comfyops.models import ResourceLease
                    from shine.models import AppSetting

                    if (current and current.lease_owner == worker_id and current.state_version == expected_version
                            and current.status == "SUBMITTING"):
                        resource = submit_db.get(ResourceLease, managed_continuation.lease_id)
                        if resource and resource.owner == "h3:" + job_id:
                            resource.status = "RECONCILE_REQUIRED"
                        activation = submit_db.get(AppSetting, "renderer-activation:" + attempt_id)
                        if activation and activation.value.get("stage") == "CONFIRMED":
                            activation.value = {**activation.value, "stage": "RECONCILE_REQUIRED",
                                                "last_confirmed_stage": "CONFIRMED", "reason": str(exc.detail)}
                        current.failure_code = "COMFY_ACTIVATION_RECONCILIATION_REQUIRED"
                        current.lease_owner, current.lease_expires_at = None, None
                        try_transition(current, "NEEDS_REVIEW")
                        add_audit(submit_db, "comfy-worker", "COMFY_SUBMIT_GUARD_BLOCKED", "job", current.id,
                                  {"attempt_id": attempt_id, "reason": str(exc.detail), "resubmitted": False},
                                  project_id=current.project_id)
                    submit_db.commit()
                    return job_id
                current.failure_code = str(exc.detail)
                current.lease_owner = None
                current.lease_expires_at = None
                submit_db.get(JobAttempt, attempt_id).status = "FAILED"
                transition(current, "NEEDS_REVIEW")
                submit_db.commit()
                return job_id
            submit_db.commit()
        # The external submission uploads reference bytes and waits for the
        # renderer to accept the prompt. Holding the SQLite writer transaction
        # across that call starves the managed heartbeat that keeps this claim
        # alive, so it is deliberately issued after the guard commits.
        from shine.foundation.h3 import prepare_renderer_unet_family, record_renderer_unet_family

        prepare_renderer_unet_family(client, request.generation_mode.value)
        submission: ComfySubmission = service.submit_prepared(prepared, request)
        record_renderer_unet_family(client, request.generation_mode.value)
    except ComfySubmissionUncertain as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = exc.code
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "ACK_UNCERTAIN"
            attempt.failure_code = exc.code
            attempt.reconciliation_state = "submission_unknown"
            transition(job, "NEEDS_REVIEW")
            db.add(
                ExternalJobReconciliation(
                    job_id=job.id,
                    provider_job_id=None,
                    action="submit_uncertain",
                    result="requires_reconciliation",
                    evidence={"code": exc.code},
                )
            )
            add_audit(
                db,
                "orchestrator",
                "SUBMISSION_REQUIRES_RECONCILIATION",
                "job",
                job.id,
                {"resubmitted": False},
                project_id=job.project_id,
            )
        return job_id
    except ComfyError as exc:
        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=expected_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            job.failure_code = exc.code
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = exc.code
            attempt.reconciliation_state = "rejected_before_queue"
            transition(job, "REPAIR_PENDING")
            add_audit(
                db,
                "comfy-worker",
                "COMFY_SUBMIT_FAILED",
                "job",
                job.id,
                {"code": exc.code, "details": exc.details},
                project_id=job.project_id,
            )
        return job_id

    with session_factory.begin() as db:
        guarded = _guard_claimed_job(
            db,
            job_id=job_id,
            expected_state_version=expected_version,
            worker_id=worker_id,
            attempt_id=attempt_id,
            settings=settings,
        )
        if guarded is None:
            # The external acknowledgement is evidence even if another worker
            # now owns the claim; never overwrite its job/attempt state.
            if db.get(Job, job_id):
                db.add(ExternalJobReconciliation(
                    job_id=job_id, provider_job_id=submission.prompt_id,
                    action="ack_after_claim_lost", result="requires_reconciliation",
                    evidence={"attempt_id": attempt_id, "prompt_graph_sha256": submission.prompt_graph_sha256,
                              "resubmitted": False},
                ))
            return job_id
        job, attempt = guarded
        job.provider_job_id = submission.prompt_id
        job.heartbeat_at = utcnow()
        job.compiled_prompt_sha256 = job.request.get("prompt_sha256")
        attempt.provider_job_id = submission.prompt_id
        attempt.prompt_graph_sha256 = submission.prompt_graph_sha256
        attempt.submit_ack_at = utcnow()
        attempt.status = "ACKNOWLEDGED"
        transition(job, "RUNNING")
        ack_state_version = job.state_version
        add_audit(
            db,
            "comfy-worker",
            "COMFY_ACKNOWLEDGED",
            "job",
            job.id,
            {
                "prompt_id": submission.prompt_id,
                "workflow_hash": submission.workflow_hash,
                "uploaded_references": submission.uploaded_references,
            },
            project_id=job.project_id,
        )
    if managed_guard is not None:
        managed_guard.check()
    if not heartbeat(session_factory, worker_id, current_job_id=job_id, phase="rendering",
                     expected_state_version=ack_state_version, attempt_id=attempt_id,
                     lease_seconds=settings.worker_lease_seconds):
        return job_id
    deadline = time.monotonic() + max(60, int(settings.comfy_render_timeout_seconds))
    missing_since: float | None = None
    while True:
        if managed_guard is not None:
            managed_guard.check()
        result = service.poll(submission.prompt_id)
        if result.status == "not_found":
            # ComfyUI removes a finished prompt from the queue before its history
            # record becomes readable, so a single observation of "no record"
            # is not proof that the external task is gone. Keep reconciling for a
            # short grace window before declaring the submission lost.
            if missing_since is None:
                missing_since = time.monotonic()
            elif time.monotonic() - missing_since >= EXTERNAL_MISSING_GRACE_SECONDS:
                break
        elif result.status not in {"running", "pending"}:
            break
        else:
            missing_since = None
        if not heartbeat(session_factory, worker_id, current_job_id=job_id, phase="rendering",
                         expected_state_version=ack_state_version, attempt_id=attempt_id,
                         lease_seconds=settings.worker_lease_seconds):
            return job_id
        if time.monotonic() >= deadline:
            result = ComfyResult(status="timeout", error_code="COMFY_TIMEOUT")
            break
        time.sleep(1.0)
    if result.status in {"running", "pending"}:
        # Still in flight: the attempt keeps its lease and the loop waits.
        # A timeout is different - it means this worker stopped watching, and
        # it must not be reported as if the shot had finished.
        with session_factory.begin() as db:
            job = db.get(Job, job_id)
            if (
                job
                and job.status == "RUNNING"
                and job.lease_owner == worker_id
                and job.state_version == ack_state_version
            ):
                job.heartbeat_at = utcnow()
                job.lease_expires_at = utcnow() + timedelta(seconds=settings.worker_lease_seconds)
                add_audit(
                    db,
                    "comfy-worker",
                    "COMFY_RENDER_STILL_RUNNING",
                    "job",
                    job.id,
                    {"prompt_id": submission.prompt_id},
                    project_id=job.project_id,
                )
        return job_id
    if result.status != "completed":
        from shine.foundation.h3 import is_cuda_oom_error

        can_oom_fallback = (
            result.status == "failed"
            and request.strategy is not None
            and settings.h3_oom_low_vram_retry_enabled
            and low_vram_decision is not None
            and not low_vram_decision.enabled
            and not prior_oom_fallback
            and is_cuda_oom_error(result.error_details, result.error)
        )
        if can_oom_fallback:
            if managed_guard is not None:
                managed_guard.stop()
            scheduled = False
            with session_factory.begin() as db:
                guarded = _guard_claimed_job(
                    db,
                    job_id=job_id,
                    expected_state_version=ack_state_version,
                    worker_id=worker_id,
                    attempt_id=attempt_id,
                    allowed_status=("RUNNING", "QC_PENDING"),
                    settings=settings,
                )
                if guarded is None:
                    return job_id
                job, attempt = guarded
                if job.status == "RUNNING":
                    transition(job, "QC_PENDING")
                transition(job, "REPAIR_PENDING")
                attempt.status = "FAILED"
                attempt.failure_code = "COMFY_CUDA_OOM"
                attempt.reconciliation_state = "oom_low_vram_retry"
                new_request = dict(job.request or {})
                new_request["idempotency_key"] = uuid4().hex
                job.request = new_request
                job.provider_job_id = None
                job.failure_code = None
                job.lease_owner = None
                job.lease_expires_at = None
                job.pending_repair_context = {
                    "attempt_kind": "oom_low_vram",
                    "parent_attempt_id": attempt_id,
                    "force_low_vram_attention": True,
                    "reason": "COMFY_CUDA_OOM",
                }
                transition(job, "QUEUED")
                add_audit(
                    db,
                    "comfy-worker",
                    "H3_OOM_LOW_VRAM_FALLBACK_SCHEDULED",
                    "job",
                    job.id,
                    {
                        "attempt_id": attempt_id,
                        "estimated_attention_seq_len": (
                            low_vram_decision.estimate.total_tokens
                            if low_vram_decision.estimate is not None
                            else None
                        ),
                        "low_vram_attention_threshold": low_vram_decision.threshold,
                        "oom_error": (result.error or "")[:300],
                        "error_details": result.error_details,
                    },
                    project_id=job.project_id,
                )
                scheduled = True
            if scheduled and managed_continuation is not None:
                supervisor = getattr(managed_continuation, "supervisor", None)
                lease_id = getattr(managed_continuation, "lease_id", None)
                stopped = False
                if supervisor is not None:
                    try:
                        supervisor.stop_after_drain()
                        stopped = True
                    except Exception:
                        try:
                            supervisor.stop_closed()
                            stopped = True
                        except Exception:
                            stopped = False
                if stopped and lease_id:
                    from shine.comfyops.scheduler import ResourceScheduler

                    with session_factory.begin() as rel_db:
                        ResourceScheduler().release(rel_db, lease_id, "h3:" + job_id, reconciled=True)
            return job_id

        with session_factory.begin() as db:
            guarded = _guard_claimed_job(
                db,
                job_id=job_id,
                expected_state_version=ack_state_version,
                worker_id=worker_id,
                attempt_id=attempt_id,
                allowed_status=("RUNNING", "QC_PENDING"),
                settings=settings,
            )
            if guarded is None:
                return job_id
            job, attempt = guarded
            if job.status == "RUNNING":
                transition(job, "QC_PENDING")
            job.failure_code = result.error_code or "COMFY_JOB_NOT_FOUND"
            job.lease_owner = None
            job.lease_expires_at = None
            attempt.status = "FAILED"
            attempt.failure_code = job.failure_code
            attempt.reconciliation_state = result.status
            transition(job, "NEEDS_REVIEW")
            db.add(
                ExternalJobReconciliation(
                    job_id=job.id,
                    provider_job_id=submission.prompt_id,
                    action="poll_after_ack",
                    result=result.status,
                    evidence={
                        "output": result.output_filename,
                        "error_code": result.error_code,
                        "error": (result.error or "")[:300] if result.error else None,
                    },
                )
            )
            add_audit(
                db,
                "comfy-worker",
                "COMFY_OUTPUT_RECONCILIATION_REQUIRED",
                "job",
                job.id,
                {
                    "result": result.status,
                    "error_code": result.error_code,
                    "error": (result.error or "")[:300] if result.error else None,
                },
                project_id=job.project_id,
            )
        return job_id

    if managed_guard is not None:
        managed_guard.stop()
    return _finalize_comfy_attempt(
        session_factory,
        job_id=job_id,
        attempt_id=attempt_id,
        expected_state_version=ack_state_version,
        worker_id=worker_id,
        settings=settings,
        service=service,
        prompt_id=submission.prompt_id,
        semantic_reviewer=semantic_reviewer,
        asr_reviewer=asr_reviewer,
        managed_handoff=managed_continuation.next if managed_continuation else None,
    )


def _take_recovery_lease(db: Session, job: Job, worker_id: str, settings: Settings) -> int | None:
    """Only one worker may take over an expired job.

    Returns the new ``state_version`` of the job when the lease was taken.
    """
    now = utcnow()
    expires = now + timedelta(seconds=settings.worker_lease_seconds)
    result = db.execute(
        update(Job)
        .where(
            Job.id == job.id,
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at < now,
        )
        .values(
            lease_owner=worker_id,
            lease_expires_at=expires,
            heartbeat_at=now,
            state_version=job.state_version + 1,
        ),
        execution_options={"synchronize_session": False},
    )
    if result.rowcount != 1:
        return None
    job.lease_owner = worker_id
    job.lease_expires_at = expires
    job.heartbeat_at = now
    job.state_version = job.state_version + 1
    return job.state_version


def _claim_uncertain_job(db: Session, job: Job, worker_id: str, settings: Settings) -> int | None:
    """Claim a job whose submission outcome is unknown.

    The conditional update is a compare-and-set on the job status, so only one
    worker can ever reconcile a given uncertain submission.
    """
    now = utcnow()
    expires = now + timedelta(seconds=settings.worker_lease_seconds)
    result = db.execute(
        update(Job)
        .where(
            Job.id == job.id,
            Job.status == "NEEDS_REVIEW",
            Job.failure_code == "COMFY_SUBMISSION_OUTCOME_UNKNOWN",
        )
        .values(
            status="RUNNING",
            lease_owner=worker_id,
            lease_expires_at=expires,
            heartbeat_at=now,
            state_version=job.state_version + 1,
        ),
        execution_options={"synchronize_session": False},
    )
    if result.rowcount != 1:
        return None
    job.status = "RUNNING"
    job.lease_owner = worker_id
    job.lease_expires_at = expires
    job.heartbeat_at = now
    job.state_version = job.state_version + 1
    return job.state_version


def _claim_stranded_job(db: Session, job: Job, worker_id: str, settings: Settings) -> int | None:
    """Claim a job whose external outcome became unknown after the worker stopped.

    A job can reach ``NEEDS_REVIEW`` with ``COMFY_JOB_NOT_FOUND`` while its
    ComfyUI task actually completed: the worker observed the queue/history gap
    that ComfyUI opens between finishing a prompt and publishing its history
    record. Such a job must be reconciled against the external history rather
    than discarded or resubmitted. The compare-and-set keeps this exclusive to
    one worker.
    """
    now = utcnow()
    expires = now + timedelta(seconds=settings.worker_lease_seconds)
    result = db.execute(
        update(Job)
        .where(
            Job.id == job.id,
            Job.status == "NEEDS_REVIEW",
            Job.failure_code.in_(list(RECONCILABLE_FAILURE_CODES)),
            Job.provider_job_id.is_not(None),
        )
        .values(
            lease_owner=worker_id,
            lease_expires_at=expires,
            heartbeat_at=now,
            state_version=job.state_version + 1,
        ),
        execution_options={"synchronize_session": False},
    )
    if result.rowcount != 1:
        return None
    job.lease_owner = worker_id
    job.lease_expires_at = expires
    job.heartbeat_at = now
    job.state_version = job.state_version + 1
    return job.state_version


def _activation_owned_alive(db, job, attempt, value: dict) -> bool:
    """Whether the renderer recorded by this activation is still ours.

    An activation journal that was confirmed before the worker lost its lease
    can leave an already-submitted prompt whose outcome is unknown. The
    external task may be read from ComfyUI history only when the recorded
    renderer process is provably the same live process inside the same named
    job object; otherwise the journal must stay a reconciliation blocker.
    """
    from shine.comfyops.handoff_startup import STARTUP_PREFIX
    from shine.comfyops.installer import process_identity
    from shine.comfyops.owned_process import inspect_named_group
    from shine.models import AppSetting

    if (not attempt or not job.provider_job_id
            or value.get("stage") != "RECONCILE_REQUIRED"
            or value.get("last_confirmed_stage") != "CONFIRMED"
            or value.get("job_id") != job.id or value.get("attempt_id") != attempt.id):
        return False
    startup = db.get(AppSetting, STARTUP_PREFIX + str(value.get("instance_id") or ""))
    record = startup.value if startup is not None and isinstance(startup.value, dict) else {}
    process = record.get("process") or {}
    pid, birth, job_name = process.get("pid"), process.get("birth"), process.get("job_name")
    if (record.get("lease_id") != value.get("lease_id")
            or type(pid) is not int or pid <= 0
            or not isinstance(birth, str) or not birth or not isinstance(job_name, str) or not job_name):
        return False
    try:
        if process_identity(pid) != birth:
            return False
        return bool(inspect_named_group(job_name, pid, birth))
    except (OSError, ValueError):
        return False


def _live_handoff_reservation(db, job, lease, now):
    from shine.comfyops.installer import process_identity
    from shine.models import AppSetting

    row = db.get(AppSetting, "handoff-reservation:" + job.id) if job else None
    value = row.value if row and isinstance(row.value, dict) else {}
    if (not job or job.status != "QUEUED" or not lease or lease.status != "ACTIVE"
            or lease.owner != "h3:" + job.id or lease.expires_at <= now or value.get("stage") != "RESERVED"
            or value.get("job_id") != job.id or value.get("lease_id") != lease.id
            or type(value.get("worker_pid")) is not int or not value.get("worker_birth")):
        return False
    try:
        return process_identity(value["worker_pid"]) == value["worker_birth"]
    except (OSError, ValueError):
        return False


def recover_expired_jobs(
    session_factory,
    worker_id: str,
    *,
    settings: Settings | None = None,
    comfy_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
) -> int:
    """Resolve expired external submissions conservatively; never resubmit blindly."""
    settings = settings or Settings.from_env()
    from shine.comfyops.handoff_startup import (
        reconcile_dead_renderer_leases,
        reconcile_managed_startups,
        reconcile_stopped_handoffs,
    )

    # An interrupted managed startup is reconciled before any other job may
    # claim the GPU: only a provably owned process may be stopped.
    reconcile_managed_startups(session_factory, settings)
    # A handoff that failed after its renderer stopped must not block the GPU
    # forever; only a provably dead renderer and a free port may release it.
    reconcile_stopped_handoffs(session_factory)
    # The same proof releases the exclusive lease of a renderer that died with
    # its worker: the lease is a claim on a live process, and a process that
    # has really exited holds nothing.
    reconcile_dead_renderer_leases(session_factory, settings)
    with session_factory.begin() as db:
        now = utcnow()
        job_ids = list(
            db.scalars(
                select(Job.id).where(
                    (
                        Job.status.in_(list(ACTIVE_STATUSES))
                        & Job.lease_expires_at.is_not(None)
                        & (Job.lease_expires_at < now)
                    )
                    | ((Job.status == "NEEDS_REVIEW") & (Job.failure_code == "COMFY_SUBMISSION_OUTCOME_UNKNOWN"))
                    | (
                        (Job.status == "NEEDS_REVIEW")
                        & (Job.failure_code.in_(list(RECONCILABLE_FAILURE_CODES)))
                        & Job.provider_job_id.is_not(None)
                    )
                )
            ).all()
        )
        from shine.comfyops.models import ResourceLease
        from shine.models import AppSetting

        for row in db.scalars(select(AppSetting).where(AppSetting.key.like("handoff-reservation:%"))):
            value = row.value if isinstance(row.value, dict) else {}
            reservation_job_id = row.key.removeprefix("handoff-reservation:")
            job = db.get(Job, reservation_job_id)
            if not job or job.status != "QUEUED":
                continue
            lease = db.get(ResourceLease, value.get("lease_id")) if value.get("lease_id") else None
            if not _live_handoff_reservation(db, job, lease, now):
                job_ids.append(job.id)
    recovered = 0
    for job_id in job_ids:
        from shine.comfyops.models import ResourceLease

        with session_factory() as check_db:
            candidate = check_db.get(Job, job_id)
            if (
                candidate
                and candidate.failure_code == "QC_RECHECK_REQUESTED"
                and check_db.scalar(
                    select(ResourceLease.id)
                    .where(
                        ResourceLease.status.in_(["ACTIVE", "RECONCILE_REQUIRED"]),
                        ResourceLease.owner != "h3:" + job_id,
                    )
                    .limit(1)
                )
            ):
                continue
        recovered += _recover_one_job(
            session_factory,
            worker_id,
            job_id,
            settings=settings,
            comfy_client=comfy_client,
            semantic_reviewer=semantic_reviewer,
            asr_reviewer=asr_reviewer,
        )
    from shine.comfyops.models import ResourceLease

    with session_factory.begin() as db:
        # An exclusive GPU lease blocks every later job until it is released.
        # A lease whose job already finished must be reconciled against the
        # renderer's real memory state, even when the job itself needs no
        # further recovery, otherwise one stale lease deadlocks the queue.
        release_client = comfy_client or _renderer_client(settings, max_retries=0)
        leases = list(
            db.scalars(select(ResourceLease).where(ResourceLease.status.in_(["ACTIVE", "RECONCILE_REQUIRED"])))
        )
        for lease in leases:
            if lease.status == "RECONCILE_REQUIRED":
                # Requires explicit physical reconciliation, not an HTTP unload
                # retry.  A renderer that has really exited holds nothing, so
                # its lease may still be released.
                _release_dead_renderer_lease(db, lease)
                continue
            owner_job_id = lease.owner.removeprefix("h3:")
            job = db.get(Job, owner_job_id)
            if lease.owner.startswith("h3:"):
                # The lease can remain live after the shot passes, throughout
                # keeper renewal or continuation. Only its expiry makes it stale.
                if lease.expires_at <= utcnow():
                    if not _release_dead_renderer_lease(db, lease):
                        lease.status = "RECONCILE_REQUIRED"
                continue  # Renderer unload alone cannot establish physical process release.
            if job is not None and job.status in ACTIVE_STATUSES:
                continue
            attempt = _latest_attempt(db, owner_job_id) if job is not None else None
            if attempt is None or attempt.status != "COMPLETED":
                continue
            try:
                release_client.free_models()
            except ComfyUIError as exc:
                if "INSTANCE_BUSY" in str(getattr(exc, "detail", "") or ""):
                    # The renderer is busy with another task; keep the lease
                    # and try again later instead of declaring a release.
                    continue
                lease.status = "RECONCILE_REQUIRED"
            except Exception:
                lease.status = "RECONCILE_REQUIRED"
            else:
                lease.status = "RELEASED"
    return recovered


def _block_interrupted_handoff(session_factory, job_id):
    """Preserve unresolved process side effects before any renderer recovery call.

    Returns True only when this call really recorded a new conclusion (journal
    stage, lease state or job state changed).  Re-asserting an already-recorded
    block is a check, not progress: counting it as recovery would let one
    human-pending job own every tick and starve the series executor forever.
    """
    from sqlalchemy import text

    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.models import AppSetting

    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        job = db.get(Job, job_id)
        if not job or (job.lease_expires_at and job.lease_expires_at > utcnow()):
            return False
        attempt = _latest_attempt(db, job_id)
        journal = db.get(AppSetting, "handoff:" + attempt.id) if attempt else None
        activation, reservation = False, False
        if not journal and attempt:
            journal = db.get(AppSetting, "renderer-activation:" + attempt.id)
            activation = journal is not None
        if not journal:
            journal = db.get(AppSetting, "handoff-reservation:" + job_id)
            reservation = journal is not None
        if not journal:
            return False
        raw_value = journal.value
        value = raw_value if isinstance(raw_value, dict) else {"original_value": raw_value}
        binding_mismatch = value.get("job_id") != job_id
        if not reservation and (binding_mismatch or not attempt or value.get("attempt_id") != attempt.id):
            raise HTTPException(409, "HANDOFF_INTENT_BINDING_CHANGED")
        if activation and _activation_owned_alive(db, job, attempt, value):
            # The confirmed renderer is still the same live, owned process.
            # The only unresolved side effect is the external prompt, which
            # recovery may read from history and adopt without resubmitting.
            return False
        lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job_id))
        lease_mismatch = reservation and value.get("lease_id") != (lease.id if lease else None)
        if reservation and not lease_mismatch and _live_handoff_reservation(db, job, lease, utcnow()):
            return False
        changed = False
        if lease is None:
            lease = ResourceScheduler().enqueue(db, "h3:" + job_id, 16384, True, 100)
            changed = True
        if lease.status != "RELEASED":
            # A lease that was already released cannot be un-released: the GPU
            # it protected is free, and the job is blocked for the human only.
            if lease.status != "RECONCILE_REQUIRED":
                changed = True
            lease.status = "RECONCILE_REQUIRED"
        if value.get("stage") != "RECONCILE_REQUIRED" or binding_mismatch or lease_mismatch:
            journal.value = {**value, "stage": "RECONCILE_REQUIRED", "last_confirmed_stage": value.get("stage"),
                             "reason": ("RESERVATION_JOB_BINDING_CHANGED" if binding_mismatch else
                                        "RESERVATION_LEASE_BINDING_CHANGED" if lease_mismatch else
                                        "WORKER_LEASE_EXPIRED_DURING_HANDOFF"),
                             **({"recovery_job_id": job_id} if binding_mismatch else {}),
                             **({"recovery_lease_id": lease.id} if lease_mismatch else {})}
            changed = True
        failure_code = ("COMFY_ACTIVATION_RECONCILIATION_REQUIRED" if activation
                        else "COMFY_HANDOFF_RECONCILIATION_REQUIRED")
        if job.status != "NEEDS_REVIEW":
            try_transition(job, "NEEDS_REVIEW")
            changed = True
        if job.failure_code != failure_code or job.lease_owner is not None or job.lease_expires_at is not None:
            changed = True
        job.failure_code = failure_code
        job.lease_owner = None
        job.lease_expires_at = None
        if changed:
            add_audit(db, "orchestrator", "COMFY_HANDOFF_RECOVERY_BLOCKED", "job", job.id,
                      {"attempt_id": attempt.id if attempt else None, "last_stage": value.get("stage"),
                       "resubmitted": False},
                      project_id=job.project_id)
        return changed


def _handoff_decision_pending(session_factory, job_id) -> bool:
    """Whether the interrupted-handoff block is already the recorded conclusion.

    Such a job waits for the human decision (abandon / retake), not for another
    recovery pass.  This only reads what ``_block_interrupted_handoff`` wrote;
    it never decides a new state.  A renderer that is still the same live owned
    process is NOT pending: recovery may still read its history and adopt.
    """
    from shine.comfyops.models import ResourceLease
    from shine.models import AppSetting

    with session_factory() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "NEEDS_REVIEW":
            return False
        if job.failure_code not in ("COMFY_ACTIVATION_RECONCILIATION_REQUIRED",
                                    "COMFY_HANDOFF_RECONCILIATION_REQUIRED"):
            return False
        if job.lease_expires_at and job.lease_expires_at > utcnow():
            return False
        attempt = _latest_attempt(db, job_id)
        journal = db.get(AppSetting, "handoff:" + attempt.id) if attempt else None
        activation, reservation = False, False
        if not journal and attempt:
            journal = db.get(AppSetting, "renderer-activation:" + attempt.id)
            activation = journal is not None
        if not journal:
            journal = db.get(AppSetting, "handoff-reservation:" + job_id)
            reservation = journal is not None
        if journal is None or not isinstance(journal.value, dict):
            return False
        value = journal.value
        if value.get("stage") != "RECONCILE_REQUIRED" or value.get("job_id") != job_id:
            return False
        if not reservation and (not attempt or value.get("attempt_id") != attempt.id):
            return False
        lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job_id))
        if reservation:
            if value.get("lease_id") != (lease.id if lease else None):
                return False
            if _live_handoff_reservation(db, job, lease, utcnow()):
                return False
        if activation and attempt and _activation_owned_alive(db, job, attempt, value):
            return False
        return True


def _handoff_state(session_factory, job_id) -> str:
    """Whether the last handoff of this job was interrupted, reconciled or absent.

    A handoff that was already reconciled is finished: the recovery of that
    attempt happened, and the job waits for the human.  A handoff that was
    interrupted is the signature of a worker that died mid-handoff, and that
    is the case the stored artifact may resolve.
    """
    from shine.models import AppSetting

    with session_factory() as db:
        attempt = _latest_attempt(db, job_id)
        if attempt is None:
            return "NONE"
        journal = db.get(AppSetting, "handoff:" + attempt.id)
        if journal is None or not isinstance(journal.value, dict):
            return "NONE"
        return "RECONCILED" if journal.value.get("stage") == "RECONCILE_COMPLETE" else "UNRESOLVED"


def _recover_one_job(
    session_factory,
    worker_id: str,
    job_id: str,
    *,
    settings: Settings,
    comfy_client,
    semantic_reviewer=None,
    asr_reviewer=None,
) -> int:
    with session_factory() as check_db:
        candidate = check_db.get(Job, job_id)
        candidate_attempt = _latest_attempt(check_db, job_id) if candidate is not None else None
        persisted = _persisted_render_artifact(check_db, candidate, candidate_attempt)
    if _handoff_state(session_factory, job_id) == "RECONCILED":
        # The handoff of this attempt was already reconciled, so its outcome is
        # history and the recovery does not rewrite it.  The one exception is a
        # render whose bytes are already stored and whose quality gates never
        # ran: there is no conclusion to protect, so the gates may continue on
        # the stored bytes.
        if (persisted is None or candidate is None
                or candidate.status in {"PASSED", "FAILED", "CANCELLED"}):
            return 0
    if persisted is None and _block_interrupted_handoff(session_factory, job_id):
        # An interrupted handoff hides an external side effect that only the
        # human may resolve.  A render whose bytes are already stored is not
        # such a case: its outcome is known, so the quality gates continue.
        return 1
    if persisted is None and _handoff_decision_pending(session_factory, job_id):
        # The block is already the recorded conclusion; the job waits for the
        # human, not for another recovery pass.  Counting a re-check as progress
        # would starve the series/run executors on every tick.
        return 0
    finalize: dict[str, Any] | None = None
    with session_factory.begin() as db:
        job = db.get(Job, job_id)
        if job is None:
            return 0
        attempt = _latest_attempt(db, job.id)
        from shine.comfyops.preproduction import enforce_job

        try:
            enforce_job(db, job, settings)
        except HTTPException as exc:
            if job.status != "NEEDS_REVIEW":
                try_transition(job, "NEEDS_REVIEW")
            job.failure_code = str(exc.detail)
            job.lease_owner = None
            job.lease_expires_at = None
            if attempt:
                attempt.status = "NEEDS_REVIEW"
            return 1
        if not _shot_is_current(db, job):
            _discard_stale_result(db, job, attempt, reason="SHOT_REVISION_SUPERSEDED", worker_id=worker_id)
            return 1
        if job.failure_code == "QC_RECHECK_REQUESTED":
            # This is an explicitly requested review of a collected artifact,
            # not reconciliation of an uncertain submission. ComfyUI history
            # may have disappeared after an intentional process restart.
            from shine.models import AppSetting
            from shine.operator_review import context

            pin = db.get(AppSetting, "qc-recheck:" + job.id)
            try:
                _, checked_attempt, artifact, _, _, _ = context(db, settings, job.id)
                binding = pin.value if pin else {}
                if (not binding.get("request_id") or binding.get("attempt_id") != checked_attempt.id
                        or binding.get("artifact_id") != artifact.id
                        or binding.get("artifact_sha256") != artifact.sha256):
                    raise ValueError("recheck binding changed")
            except (HTTPException, ValueError):
                job.failure_code = "QC_RECHECK_INPUT_CHANGED"
                add_audit(db, "orchestrator", "QC_RECHECK_INPUT_CHANGED", "job", job.id,
                          {"render_resubmission": False}, project_id=job.project_id)
                return 1
            if _claim_stranded_job(db, job, worker_id, settings) is None:
                return 0
            transition(job, "RUNNING")
            client = comfy_client or _renderer_client(settings)
            from shine.media.output_layout import output_root

            finalize = {
                "job_id": job.id,
                "attempt_id": checked_attempt.id,
                "expected_state_version": job.state_version,
                "prompt_id": job.provider_job_id,
                "service": ComfyUIRenderService(client, output_root(db, settings)),
            }
        elif job.provider == "tela" and (
            job.provider_job_id
            or job.failure_code in {"TELA_SUBMISSION_OUTCOME_UNKNOWN", "TELA_WORKER_EXCEPTION_WITH_EXTERNAL"}
            or (attempt is not None and attempt.prompt_graph_sha256)
        ):
            handled, finalize = _recover_tela_job(
                db,
                job,
                attempt,
                worker_id=worker_id,
                settings=settings,
            )
            if handled and finalize is None:
                return 1
        elif job.provider == "comfyui" and (
            job.provider_job_id
            or job.failure_code == "COMFY_SUBMISSION_OUTCOME_UNKNOWN"
            or (attempt is not None and attempt.prompt_graph_sha256)
        ):
            handled, finalize = _recover_comfy_job(
                db,
                job,
                attempt,
                worker_id=worker_id,
                settings=settings,
                comfy_client=comfy_client,
            )
            if handled and finalize is None:
                return 1
        elif job.status == "SUBMITTING" or not job.provider_job_id:
            if job.status != "NEEDS_REVIEW":
                transition(job, "NEEDS_REVIEW")
            job.failure_code = "SUBMISSION_OUTCOME_UNKNOWN"
            if attempt:
                attempt.status = "ACK_UNCERTAIN"
                attempt.failure_code = job.failure_code
            add_audit(
                db,
                "orchestrator",
                "SUBMISSION_REQUIRES_RECONCILIATION",
                "job",
                job.id,
                {"resubmitted": False},
                project_id=job.project_id,
            )
            return 1
        elif job.status == "RUNNING":
            transition(job, "QC_PENDING")
            if attempt:
                attempt.status = "ACKNOWLEDGED"
            job.lease_owner = None
            job.lease_expires_at = None
            job.heartbeat_at = utcnow()
            if job.status == "QC_PENDING":
                if not attempt:
                    transition(job, "NEEDS_REVIEW")
                    job.failure_code = "ATTEMPT_RECORD_MISSING"
                else:
                    report = {
                        "simulated": True,
                        "video_created": False,
                        "artifact_kind": "none",
                        "recovered_after_acknowledged_submission": True,
                    }
                    _record_mock_qc(db, job, attempt, report)
                    job.last_qc_result = "passed"
                    job.quality_verification = VERIFICATION_MOCK
                    transition(job, "PASSED")
                    add_audit(
                        db,
                        "mock-worker",
                        "MOCK_QC_PASSED",
                        "job",
                        job.id,
                        report,
                        project_id=job.project_id,
                    )
            return 1
    if finalize:
        service = finalize.pop("service")
        _finalize_comfy_attempt(
            session_factory,
            worker_id=worker_id,
            settings=settings,
            service=service,
            semantic_reviewer=semantic_reviewer,
            asr_reviewer=asr_reviewer,
            **finalize,
        )
        return 1
    return 0


def _release_dead_renderer_lease(db: Session, lease) -> bool:
    """Release an exclusive lease whose renderer is provably gone.

    The lease is a claim on a live renderer.  When the recorded process has
    really exited and nothing answers on its loopback port any more, the claim
    holds nothing and the lease may be released.  A renderer that cannot be
    proved gone keeps its lease for reconciliation.
    """
    from shine.comfyops.handoff_startup import release_dead_renderer_lease

    return release_dead_renderer_lease(db, lease)


def _persisted_render_artifact(
    db: Session, job: Job, attempt: JobAttempt | None
) -> MediaArtifact | None:
    """The collected bytes of a render that already finished, when they are provably ours.

    A worker that is lost after the external render completed but before the
    quality gates ran leaves the downloaded bytes behind in the database.  That
    artifact is the authoritative result of the render; the external history is
    only corroboration, because a restarted or dead renderer has usually lost
    it.  Those bytes may only be used again when the whole identity chain
    still agrees:

    * the artifact belongs to this attempt and this job,
    * the attempt recorded the same output digest,
    * the attempt recorded the prompt graph hash of the submitted render,
    * the job, the attempt and the artifact agree on the external prompt id.
    """
    from shine.schemas import is_real_render_provider

    if job is None or attempt is None or not is_real_render_provider(job.provider):
        return None
    prompt_id = job.provider_job_id
    if not prompt_id or not attempt.prompt_graph_sha256 or attempt.provider_job_id != prompt_id:
        return None
    if not job.artifact_id:
        return None
    artifact = db.get(MediaArtifact, job.artifact_id)
    if artifact is None:
        return None
    if (
        artifact.job_id != job.id
        or artifact.attempt_id != attempt.id
        or artifact.project_id != job.project_id
        or artifact.is_mock
        or not artifact.sha256
        or artifact.sha256 != attempt.output_sha256
        or (artifact.provenance or {}).get("prompt_id") != prompt_id
    ):
        return None
    return artifact


def _recover_from_persisted_artifact(
    db: Session,
    job: Job,
    attempt: JobAttempt,
    *,
    artifact: MediaArtifact,
    worker_id: str,
    settings: Settings,
    comfy_client,
    contact_renderer: bool = True,
) -> tuple[bool, dict[str, Any] | None]:
    """Continue the quality gates from the bytes the lost worker already stored.

    The renderer may be gone and its history may be empty, but the render
    itself succeeded: its output was downloaded, hashed and stored before the
    worker was lost.  Recovery therefore re-runs the deterministic technical QC
    and the five named gates on those bytes and never resubmits the prompt.
    """
    if job.status == "NEEDS_REVIEW":
        if job.failure_code not in RECONCILABLE_FAILURE_CODES:
            # A different blocker keeps the job with the human who must look at
            # it; this path never overrides an unrelated decision.
            return False, None
        if _claim_stranded_job(db, job, worker_id, settings) is None:
            return False, None
        transition(job, "RUNNING")
    elif job.status in set(ACTIVE_STATUSES):
        if _take_recovery_lease(db, job, worker_id, settings) is None:
            return False, None
    else:
        return False, None
    if job.status == "RUNNING":
        transition(job, "QC_PENDING")
    state_version = job.state_version
    # The stored bytes are verified *before* anything claims that they were
    # adopted.  A file that changed after it was written is not the render the
    # attempt recorded, so it must not leave an adoption record behind that
    # would stop a later recovery from looking at this attempt again.
    from shine.media.artifacts import safe_asset_path
    from shine.media.output_layout import output_root

    try:
        stored = safe_asset_path(output_root(db, settings), str(artifact.storage_path))
        if stored.stat().st_size != int(artifact.byte_size) or _file_digest(stored) != artifact.sha256:
            raise ValueError("artifact changed")
    except (OSError, ValueError, HTTPException):
        job.failure_code = "ARTIFACT_HASH_MISMATCH"
        job.lease_owner = None
        job.lease_expires_at = None
        if job.status not in {"NEEDS_REVIEW", "FAILED"}:
            try_transition(job, "NEEDS_REVIEW")
        attempt.status = "FAILED"
        attempt.failure_code = "ARTIFACT_HASH_MISMATCH"
        add_audit(
            db,
            "orchestrator",
            "PERSISTED_ARTIFACT_BYTES_CHANGED",
            "job",
            job.id,
            {"artifact_id": artifact.id, "artifact_sha256": artifact.sha256, "resubmitted": False},
            project_id=job.project_id,
        )
        return False, None
    attempt.reconciliation_state = "adopted_persisted_artifact"
    attempt.reconciled_at = utcnow()
    from shine.models import AppSetting

    journal = db.get(AppSetting, "handoff:" + attempt.id)
    if journal is not None and isinstance(journal.value, dict) and journal.value.get("stage") not in {
        "RECONCILE_COMPLETE",
    }:
        journal.value = {
            **journal.value,
            "stage": "RECONCILE_COMPLETE",
            "last_confirmed_stage": journal.value.get("stage"),
            "reason": "OUTPUT_ALREADY_PERSISTED",
            "reconciled_at": utcnow().isoformat(),
        }
    db.add(
        ExternalJobReconciliation(
            job_id=job.id,
            provider_job_id=job.provider_job_id,
            action="recover_persisted_artifact",
            result="artifact_persisted",
            evidence={
                "artifact_id": artifact.id,
                "artifact_sha256": artifact.sha256,
                "prompt_graph_sha256": attempt.prompt_graph_sha256,
                "resubmitted": False,
            },
        )
    )
    add_audit(
        db,
        "orchestrator",
        "COMFY_RECONCILED_PERSISTED_ARTIFACT",
        "job",
        job.id,
        {
            "artifact_id": artifact.id,
            "artifact_sha256": artifact.sha256,
            "prompt_graph_sha256": attempt.prompt_graph_sha256,
            "resubmitted": False,
        },
        project_id=job.project_id,
    )
    # The stored bytes are authoritative: a backend that is not ComfyUI must
    # never be contacted to continue the gates on them.
    service = None
    if contact_renderer:
        client = comfy_client or _renderer_client(settings)
        service = ComfyUIRenderService(client, output_root(db, settings))
    return True, {
        "job_id": job.id,
        "attempt_id": attempt.id,
        "expected_state_version": state_version,
        "prompt_id": job.provider_job_id,
        "service": service,
    }


def _recover_comfy_job(
    db: Session,
    job: Job,
    attempt: JobAttempt | None,
    *,
    worker_id: str,
    settings: Settings,
    comfy_client,
) -> tuple[bool, dict[str, Any] | None]:
    """Reconcile an external ComfyUI task and decide what happens next.

    Returns ``(handled, finalisation_descriptor)``. The caller commits this
    transaction before the descriptor is executed, so the finalisation can
    open its own transaction.
    """

    persisted = _persisted_render_artifact(db, job, attempt)
    if persisted is not None and attempt is not None:
        # The render already finished and its bytes are stored.  The external
        # history is only corroboration here, so the renderer is not contacted
        # at all and the prompt is never submitted again.
        return _recover_from_persisted_artifact(
            db,
            job,
            attempt,
            artifact=persisted,
            worker_id=worker_id,
            settings=settings,
            comfy_client=comfy_client,
        )

    client = comfy_client or _renderer_client(settings)
    from shine.media.output_layout import output_root

    service = ComfyUIRenderService(client, output_root(db, settings))
    prompt_id = job.provider_job_id or (attempt.provider_job_id if attempt else None)
    graph_hash = attempt.prompt_graph_sha256 if attempt else None
    uncertain = job.failure_code == "COMFY_SUBMISSION_OUTCOME_UNKNOWN"
    if uncertain:
        claimed = _claim_uncertain_job(db, job, worker_id, settings)
        if claimed is None:
            return False, None
        job.failure_code = None
    found_id, status = service.find_submission(
        prompt_id=prompt_id,
        prompt_graph_sha256=graph_hash,
        idempotency_key=(job.request or {}).get("idempotency_key") or job.idempotency_key,
    )
    job.heartbeat_at = utcnow()
    if status in {"running", "pending"}:
        job.lease_expires_at = utcnow() + timedelta(seconds=settings.worker_lease_seconds)
        db.add(
            ExternalJobReconciliation(
                job_id=job.id,
                provider_job_id=found_id or prompt_id,
                action="recover_running",
                result=status,
                evidence={"prompt_id": found_id or prompt_id},
            )
        )
        add_audit(
            db,
            "orchestrator",
            "COMFY_RECONCILED_RUNNING",
            "job",
            job.id,
            {"status": status, "prompt_id": found_id or prompt_id},
            project_id=job.project_id,
        )
        return True, None
    if status == "completed" and found_id:
        if attempt is None:
            job.failure_code = "ATTEMPT_RECORD_MISSING"
            try_transition(job, "NEEDS_REVIEW")
            return True, None
        if not uncertain:
            if job.status == "NEEDS_REVIEW" and job.failure_code in RECONCILABLE_FAILURE_CODES:
                # The job was stranded by the queue/history completion window.
                # Re-open it so the collected media can flow into QC.
                if _claim_stranded_job(db, job, worker_id, settings) is None:
                    return False, None
                if job.status == "NEEDS_REVIEW":
                    transition(job, "RUNNING")
            elif _take_recovery_lease(db, job, worker_id, settings) is None:
                return False, None
        attempt.provider_job_id = found_id
        attempt.reconciliation_state = "history_found"
        attempt.reconciled_at = utcnow()
        if job.status == "SUBMITTING":
            transition(job, "RUNNING")
        if job.status == "RUNNING":
            transition(job, "QC_PENDING")
        state_version = job.state_version
        db.add(
            ExternalJobReconciliation(
                job_id=job.id,
                provider_job_id=found_id,
                action="recover_history",
                result=status,
                evidence={"prompt_id": found_id},
            )
        )
        add_audit(
            db,
            "orchestrator",
            "COMFY_RECONCILED_HISTORY",
            "job",
            job.id,
            {"status": status, "prompt_id": found_id},
            project_id=job.project_id,
        )
        return True, {
            "job_id": job.id,
            "attempt_id": attempt.id,
            "expected_state_version": state_version,
            "prompt_id": found_id,
            "service": service,
        }
    if status == "completed_without_output":
        job.failure_code = "COMFY_OUTPUT_MISSING"
        job.lease_owner = None
        job.lease_expires_at = None
        if job.status in set(ACTIVE_STATUSES):
            transition(job, "NEEDS_REVIEW")
        if attempt:
            attempt.reconciliation_state = "completed_without_output"
            attempt.reconciled_at = utcnow()
        db.add(
            ExternalJobReconciliation(
                job_id=job.id,
                provider_job_id=found_id or prompt_id,
                action="recover_without_output",
                result=status,
                evidence={},
            )
        )
        return True, None
    if status.startswith("unavailable:"):
        job.failure_code = "RECONCILIATION_UNAVAILABLE"
        job.lease_owner = None
        job.lease_expires_at = None
        if job.status in set(ACTIVE_STATUSES):
            transition(job, "NEEDS_REVIEW")
        if attempt:
            attempt.status = "ACK_UNCERTAIN"
            attempt.failure_code = job.failure_code
        db.add(
            ExternalJobReconciliation(
                job_id=job.id,
                provider_job_id=prompt_id,
                action="recover_unavailable",
                result=status,
                evidence={"resubmitted": False},
            )
        )
        return True, None
    # not_found: the external job may never have been created or history was cleared.
    job.failure_code = "EXTERNAL_JOB_NOT_FOUND"
    job.lease_owner = None
    job.lease_expires_at = None
    if job.status in set(ACTIVE_STATUSES):
        transition(job, "NEEDS_REVIEW")
    if attempt:
        attempt.status = "ACK_UNCERTAIN"
        attempt.failure_code = job.failure_code
        attempt.reconciliation_state = "not_found"
        attempt.reconciled_at = utcnow()
    db.add(
        ExternalJobReconciliation(
            job_id=job.id,
            provider_job_id=prompt_id,
            action="recover_not_found",
            result="not_found",
            evidence={"resubmitted": False},
        )
    )
    add_audit(
        db,
        "orchestrator",
        "COMFY_RECONCILIATION_UNCERTAIN",
        "job",
        job.id,
        {"resubmitted": False},
        project_id=job.project_id,
    )
    return True, None


def _recover_tela_job(
    db: Session,
    job: Job,
    attempt: JobAttempt | None,
    *,
    worker_id: str,
    settings: Settings,
) -> tuple[bool, dict[str, Any] | None]:
    """Reconcile an acknowledged Tela submission by its frozen provider.

    A real Tela take is only ever settled with real bytes and the real quality
    gates.  When those bytes are already stored the gates continue on them; when
    they are not, recovery cannot prove the original instance or task, so the
    acknowledged submission stays UNKNOWN for a human.  It is never resubmitted
    and never settled with a mock report.
    """
    persisted = _persisted_render_artifact(db, job, attempt)
    if persisted is not None and attempt is not None:
        return _recover_from_persisted_artifact(
            db,
            job,
            attempt,
            artifact=persisted,
            worker_id=worker_id,
            settings=settings,
            comfy_client=None,
            contact_renderer=False,
        )
    job.failure_code = "TELA_RECOVERY_RECONCILIATION_REQUIRED"
    job.lease_owner = None
    job.lease_expires_at = None
    if job.status in set(ACTIVE_STATUSES):
        transition(job, "NEEDS_REVIEW")
    if attempt is not None:
        attempt.status = "ACK_UNCERTAIN"
        attempt.failure_code = job.failure_code
        attempt.reconciliation_state = "submission_unknown"
        attempt.reconciled_at = utcnow()
    db.add(
        ExternalJobReconciliation(
            job_id=job.id,
            provider_job_id=job.provider_job_id,
            action="recover_tela_unproven",
            result="unconfirmed",
            evidence={"resubmitted": False},
        )
    )
    add_audit(
        db,
        "orchestrator",
        "TELA_RECONCILIATION_UNCERTAIN",
        "job",
        job.id,
        {"resubmitted": False, "reason": job.failure_code},
        project_id=job.project_id,
    )
    return True, None


def run_configured_series_once(
    session_factory,
    worker_id,
    *,
    settings,
    comfy_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
):
    """The resident Worker's production entry for real H3 renders.

    This is the scheduling entry the Web workbench actually reaches: a person
    creates a production series in the browser, and the resident Worker claims
    it, drives every shot of it behind one managed renderer, and releases the
    renderer and the exclusive GPU lease exactly once at the end.

    It returns ``None`` when this worker must not run a managed production
    right now — mock mode, offline simulation, no managed recipe, no reviewer
    route, or nothing claimable — so the caller falls back to the ordinary
    single-shot path instead of silently doing nothing.
    """
    from shine.comfyops.production_series import (
        claim_series,
        reconcile_series,
        run_production_series,
    )

    if settings.render_provider != "comfyui" or settings.offline_simulation:
        return None
    try:
        recipe = _managed_recipe(settings)
    except HTTPException:
        recipe = None
    review_configs = {}
    if recipe is not None:
        try:
            review_configs = _managed_review_specs(recipe, semantic_reviewer, asr_reviewer)
        except HTTPException:
            recipe = None
    reconcile_series(session_factory, worker_id)
    claim_providers = None if recipe is not None else ("tela",)
    series = claim_series(session_factory, worker_id, providers=claim_providers)
    if series is not None:
        logger.info("production_series_claimed series_id=%s provider=%s worker_id=%s",
                    series.id, series.provider, worker_id)
        result = run_production_series(
            session_factory, worker_id, series.id,
            settings=settings, recipe=recipe, review_configs=review_configs,
            comfy_client=comfy_client,
            semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
        )
        logger.info("production_series_finished series_id=%s result=%s", series.id, result.get("status"))
        return result.get("status")
    if recipe is None:
        return None
    # No series is waiting: the ordinary queue still owns real H3 work.  It is
    # driven behind the same managed renderer, and the renderer is released at
    # the end instead of being held forever after the first shot.
    from shine.worker import _run_managed_loop

    shots = _run_managed_loop(
        session_factory, worker_id,
        settings=settings, recipe=recipe, review_configs=review_configs, max_shots=8,
        comfy_service=None, comfy_client=comfy_client,
        semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
        first_job_id=None, next_job_id=None, exclude_series_jobs=True,
    )
    if not shots:
        return None
    logger.info("production_queue_finished worker_id=%s shots=%s", worker_id, len(shots))
    return "queue"


#: How many consecutive ticks the text-only queues may own before the
#: real H3 queue is served again.  A long outline must not starve a render.
TEXT_PREPARATION_BURST = 3
_text_preparation_ticks = 0


def _advance_text_preparation(session_factory, settings, worker_id) -> bool:
    """Advance the durable text queues; they never touch the video runtime.

    The script and long-story queues are text-only work.  They used to be
    reachable only through the "the video runtime is not active" branch, so a
    workbench with a valid, activated runtime never advanced them and the
    outline sat at its first unit forever.  They are bounded here so that a
    long outline cannot starve real H3 work.
    """
    global _text_preparation_ticks
    from shine.director.creative import run_pending_creative_task
    from shine.materialprep.story import run_pending_story_task

    if run_pending_creative_task(session_factory, settings, worker_id,
                                 heartbeat_fn=lambda: heartbeat(session_factory, worker_id,
                                                                phase="creative_script")):
        _text_preparation_ticks += 1
        return True
    if run_pending_story_task(session_factory, settings, worker_id,
                              heartbeat_fn=lambda: heartbeat(session_factory, worker_id,
                                                             phase="story_preparation")):
        _text_preparation_ticks += 1
        return True
    from shine.director.pipeline import run_pending_pipeline_task

    if run_pending_pipeline_task(session_factory, settings, worker_id,
                                 gateway=_text_gateway(settings)):
        _text_preparation_ticks += 1
        return True
    _text_preparation_ticks = 0
    return False


def _text_gateway(settings):
    """The gateway the text queues run through (creative.py's own builder)."""
    from shine.director.creative import _gateway

    return _gateway(settings)


def _advance_task_grants(session_factory, settings, worker_id) -> str | None:
    """Drive one authorized copilot task by ONE bounded model turn per tick.

    The grant's transcript, step ledger and pending original task live in the
    grant row (V3.1).  A closed page or an API restart therefore loses nothing:
    this tick reconnects to the same grant, the same original tasks and the
    same budget.  A delegated original task is waited on by readback inside the
    loop; a step-budget yield is NOT a pause — the next tick continues.
    """
    from sqlalchemy import select

    from shine.copilot import task_grant as grant_contract
    from shine.copilot import tool_loop, tool_registry
    from shine.support import grants as grant_service
    from shine.support.models import SupportDelegation

    with session_factory() as db:
        rows = db.scalars(
            select(SupportDelegation)
            .where(
                SupportDelegation.grant_id.is_not(None),
                SupportDelegation.status.in_(["RUNNING", "PAUSED"]),
            )
            .order_by(SupportDelegation.updated_at.asc())
        ).all()
        candidate: tuple[str, dict] | None = None
        for row in rows:
            grant = (row.payload or {}).get("grant") or {}
            status = grant_contract.grant_status(grant, now=utcnow())
            if status in {"AUTHORIZED", "RUNNING", "WAITING_EXECUTOR"}:
                candidate = (str(row.grant_id), grant)
                break
    if candidate is None:
        return None
    grant_id, grant = candidate
    try:
        with session_factory() as db:
            result = tool_loop.advance(
                db,
                settings,
                grant_id=grant_id,
                objective=str(grant.get("objective") or ""),
                tools=tool_registry.grant_tool_specs(grant),
                actor=str(grant.get("actor_id") or "local-user"),
                session_id=str(grant.get("session_id") or "") or None,
                gateway=_text_gateway(settings),
                max_steps=1,
                owner=f"worker:{worker_id}",
            )
    except Exception as exc:  # noqa: BLE001 - a grant step must not kill the tick
        logger.warning("task_grant_step_failed grant=%s error=%s", grant_id, type(exc).__name__)
        return None
    if result.stop_reason in {"STEP_BUDGET_EXHAUSTED", "WALL_CLOCK_EXHAUSTED",
                              "ORIGINAL_TASK_PENDING", "LOOP_ALREADY_RUNNING"}:
        # Still the same live task: a yield is not a pause.  WAITING_EXECUTOR
        # is the loop's own named state for a delegated original task.
        if result.status == "WAITING_EXECUTOR":
            try:
                with session_factory() as db:
                    grant_service.set_status(db, grant_id, "WAITING_EXECUTOR")
            except Exception:  # noqa: BLE001
                pass
        return f"grant:{grant_id}:waiting"
    try:
        with session_factory() as db:
            grant_service.set_status(db, grant_id, result.status, reason=result.stop_reason)
    except Exception:  # noqa: BLE001 - a concurrent revoke wins; report the real state
        pass
    return f"grant:{grant_id}:{result.status}"


def _reconcile_pre_runtime_control_and_leases(session_factory, settings, worker_id: str) -> None:
    """Execute control-plane intents and reconcile dead-process leases before ``resolve_runtime``.

    When ``ACTIVE_RUNTIME_CONFIGURATION_CHANGED`` blocks H3 video execution,
    ``resolve_runtime`` raises before ``_run_configured_once``.  Keeping control
    operations and dead-renderer lease reconciliation ahead of that gate breaks
    the deadlock where a stale ``ACTIVE`` lease or pending release intent could
    never clear while configuration was invalid, and ``require_idle_configuration``
    refused to regenerate configuration while that lease remained.

    This pre-runtime block is the *single* place a tick advances control
    operations: ``_run_configured_once`` no longer calls it again behind the
    runtime gate, so one responsibility runs exactly once per tick.  The same
    storage-migration guard that precedes the in-runtime call applies here, so
    a migration window stays quiet on both sides of the gate.
    """
    try:
        from shine.media.output_layout import storage_migration_active

        with session_factory() as guard_db:
            if storage_migration_active(guard_db):
                return
    except Exception:  # noqa: BLE001 - an unreadable guard defers to the next beat
        logger.warning("pre_runtime_storage_migration_guard_unreadable")
        return
    try:
        from shine.runtime_orchestrator.executor import advance_control_operations

        advance_control_operations(
            session_factory,
            settings,
            worker_id=worker_id,
            worker_birth=_worker_birth(),
        )
    except Exception:  # noqa: BLE001 - control-plane tick must never kill worker loop
        logger.exception("pre_runtime_control_operations_failed")

    try:
        from shine.comfyops.models import ResourceLease
        from shine.models import AppSetting

        with session_factory() as check_db:
            has_open_lease = bool(
                check_db.scalar(
                    select(ResourceLease.id)
                    .where(ResourceLease.status.in_(["ACTIVE", "RECONCILE_REQUIRED"]))
                    .limit(1)
                )
            )
            has_unstopped_startup = False
            for row in check_db.scalars(
                select(AppSetting).where(
                    AppSetting.key.like("renderer-startup:%")
                    | AppSetting.key.like("review-startup:%")
                )
            ).all():
                stage = (row.value or {}).get("stage") if isinstance(row.value, dict) else None
                if stage not in {"STOPPED", "RECONCILE_COMPLETE", "RELEASED", "FAILED"}:
                    has_unstopped_startup = True
                    break
        if not has_open_lease and not has_unstopped_startup:
            return
        from shine.comfyops.handoff_startup import (
            reconcile_dead_renderer_leases,
            reconcile_managed_startups,
            reconcile_stopped_handoffs,
        )

        reconcile_managed_startups(session_factory, settings)
        reconcile_stopped_handoffs(session_factory)
        if has_open_lease:
            reconcile_dead_renderer_leases(session_factory, settings)
            if not settings.offline_simulation:
                from shine.quality.advisory_queue import reconcile_review_leases

                reconcile_review_leases(session_factory, settings)
    except Exception as exc:  # noqa: BLE001 - reconciliation failure must not kill setup tick
        logger.warning("pre_runtime_lease_reconciliation_failed error=%s", type(exc).__name__)


def run_configured_once(session_factory, provider, worker_id, *, settings, comfy_client=None):
    global _text_preparation_ticks
    from shine.comfyops.runtime_configuration import resolve_runtime
    from shine.comfyops.setup_preparation import read_task, validation_delegated

    # The supervisor may stop us at any point after accepting this handoff.
    # Keep the acknowledged VALIDATE window free of new work until it returns.
    with session_factory() as db:
        if validation_delegated(read_task(db)):
            return "setup:VALIDATE:delegated"
    _reconcile_pre_runtime_control_and_leases(session_factory, settings, worker_id)

    # A setup-type installation is durable work that does not need the video
    # runtime: the new-machine flow installs the renderer before any runtime
    # exists.  It is served before the other queues so a long film run never
    # starves the installer - but only the production-critical bytes own the
    # tick.  A plan that moves nothing but the optional review models (画面审片 /
    # 语音核对) is advisory: it keeps running in the background and must not
    # starve work that can actually advance.
    try:
        from shine.comfyops.installation_worker import run_pending_installation

        served: dict = {}
        installation = run_pending_installation(session_factory, worker_id,
                                                settings=settings, detail=served)
    except Exception as exc:  # noqa: BLE001 - the installation queue must not kill the tick
        logger.warning("installation_step_failed error=%s", type(exc).__name__)
        installation = None
        served = {}
    if installation and not served.get("review_only"):
        return f"installation:{installation}"

    # An authorized preparation that is still unfinished is durable work: the
    # recipe, the image binding, the project profiles and the service contract
    # are advanced here, one step per tick, so closing the page never leaves
    # the machine half-configured.  It runs after the installation queue (the
    # bytes come first) and before the video runtime check, because a fresh
    # machine has no runtime yet - that is exactly when it matters.
    try:
        from shine.comfyops.setup_preparation import advance as advance_setup

        setup_step = advance_setup(session_factory, settings, worker_id)
    except Exception as exc:  # noqa: BLE001 - a setup step must not kill the tick
        logger.warning("setup_preparation_step_failed error=%s", type(exc).__name__)
        setup_step = None
    # A step that merely waits on bytes (a download, a queued sample render)
    # has not consumed the tick: the queues below can still make progress.  Only
    # a step that really advanced, or a failure, owns the rest of this tick.
    if setup_step and not setup_step.endswith(":waiting"):
        return setup_step

    # An authorized copilot task is durable work too: one bounded model turn
    # per tick reconnects to the same grant after a closed page or a restart.
    # It runs before the video-runtime gate on purpose — a task repairing a
    # blocked runtime must be reachable exactly while the runtime is blocked.
    try:
        grant_step = _advance_task_grants(session_factory, settings, worker_id)
    except Exception as exc:  # noqa: BLE001 - a grant step must not kill the tick
        logger.warning("task_grant_step_failed error=%s", type(exc).__name__)
        grant_step = None
    if grant_step and not grant_step.endswith(":waiting"):
        return grant_step

    # Text preparation is durable work that does not use or validate the video
    # runtime.  It is bounded so that a long outline cannot starve the H3 queue.
    # The bound must stay a bound and never become a freeze: the counter is only
    # reset inside the block it guards, so a counter that reaches the limit kept
    # every text queue - the outline, the global blueprint and the per-scene
    # scripts - blocked forever, and a queued blueprint simply sat there.
    # Yielding one tick to the H3 queue and breaking the streak keeps the H3
    # queue fair while the text queues stay reachable.
    if _text_preparation_ticks < TEXT_PREPARATION_BURST:
        if _advance_text_preparation(session_factory, settings, worker_id):
            return "text-preparation"
    else:
        _text_preparation_ticks = 0

    # MV lyrics alignment & singer analysis is pre-runtime bounded work: it must stay
    # reachable even without an active H3 video runtime, while yielding after one bounded
    # stage/chunk so H3 and other queues are never starved.
    try:
        from shine.mv.audio_analysis import advance_mv_audio_analysis

        mv_audio_step = advance_mv_audio_analysis(session_factory, settings, worker_id)
    except Exception as exc:  # noqa: BLE001 - audio analysis must not kill the tick
        logger.warning("mv_audio_analysis_step_failed error=%s", type(exc).__name__)
        mv_audio_step = None
    if mv_audio_step:
        return mv_audio_step

    # A queued resource deep-scan is read-only directory work: advance one
    # bounded batch per tick so a closed page never stops the scan.  It runs
    # after the text queues on purpose - it is background work and must not take
    # four ticks in a row from a text task that could have finished.  The burst
    # window above still lets it advance one batch whenever a long text run
    # yields, so it can never be starved completely.
    try:
        from shine.comfyops.resource_discovery import advance_scan, read_state

        with session_factory() as db:
            scan_status = read_state(db)["scan"].get("status")
        if scan_status in {"QUEUED", "RUNNING"}:
            with session_factory() as db:
                advanced = advance_scan(db, budget_s=1.5)
            if advanced.get("status") in {"QUEUED", "RUNNING"}:
                return "resource-scan"
    except Exception as exc:  # noqa: BLE001 - a scan batch must not kill the tick
        logger.warning("resource_scan_step_failed error=%s", type(exc).__name__)
    try:
        with session_factory() as runtime_db:
            current = resolve_runtime(runtime_db, settings)
    except HTTPException as exc:
        if not str(exc.detail).startswith("ACTIVE_RUNTIME_"):
            raise
        # A blocked video runtime must never starve the text queues: the
        # burst counter only resets inside the burst itself, so a runtime
        # failure between two bursts would freeze the counter above the
        # limit forever and a running outline would stall mid-run.
        _text_preparation_ticks = 0
        if setup_step in {"setup:IMAGE_SAMPLES:waiting", "setup:IMAGE_EDIT_SAMPLES:waiting"}:
            # Only this task's own sample batch runs here: the runtime gate is
            # down for video, and an unscoped claim would execute whatever
            # unrelated production item happened to be oldest.
            from shine.asset_center.execution import run_one_pending_job
            from shine.materialprep.execution import run_pending_image_items

            with session_factory() as setup_db:
                setup_result = (read_task(setup_db).get("result") or {})
            sample_run_id = setup_result.get("image_sample_run_id")
            if sample_run_id:
                images = run_pending_image_items(
                    session_factory, settings, worker_id, limit=1, run_id=str(sample_run_id))
                if images:
                    return f"material-image:{images}"
            scoped_library_ids = [
                tid
                for key in ("image_sample_tasks", "image_edit_validation")
                for ids in (setup_result.get(key) or {}).values()
                for tid in (ids if isinstance(ids, list) else [])
                if tid
            ]
            if scoped_library_ids:
                images = run_one_pending_job(
                    session_factory, settings, worker_id, task_ids=scoped_library_ids)
                if images:
                    return f"library-image-validation:{images}"
        raise
    if current != settings:
        # No inherited client may point at an old port after activation. Use a
        # scoped client for this iteration, keeping explicit injected clients
        # on the unchanged legacy/test path.
        current_client = _renderer_client(current)
        return _run_configured_once(session_factory, provider, worker_id,
                                    settings=current, comfy_client=current_client)
    return _run_configured_once(session_factory, provider, worker_id, settings=settings, comfy_client=comfy_client)


def _advance_production_runs(session_factory, worker_id: str, *, settings) -> RunAdvanceSummary:
    """One short whole-film run step inside the resident Worker's own loop.

    The run layer never gets a second controller: this is the same tick that
    drives series, deliveries and the ordinary queue, and it only decides which
    batch may become claimable.  It is skipped entirely when real H3 cannot be
    run right now, so a run never dispatches work this machine cannot finish.

    The result separates "inspected" from "really changed".  A run that only
    checked its own state has not earned the tick, so the Worker keeps going
    and the run's own series, its episode assemblies and the ordinary queue
    still get their turn.
    """
    from shine.production.runner import RunAdvanceSummary, advance_runs

    if settings.render_provider != "comfyui" or settings.offline_simulation:
        return RunAdvanceSummary()
    has_comfy_recipe = False
    try:
        has_comfy_recipe = _managed_recipe(settings) is not None
    except HTTPException:
        has_comfy_recipe = False
    if not has_comfy_recipe:
        from shine.tela.binding import tela_machine_readiness

        with session_factory() as db:
            tela_ready = bool(
                (tela_machine_readiness(db, settings).get("capabilities") or {})
                .get("ref2va_independent", {})
                .get("available")
            )
        if not tela_ready:
            return RunAdvanceSummary()

    try:
        return advance_runs(session_factory, worker_id=worker_id, settings=settings, limit=1)
    except Exception as exc:  # noqa: BLE001 - the run layer is not the Worker's liveness
        logger.warning("production_run_step_failed error=%s", type(exc).__name__)
        return RunAdvanceSummary()


def _run_configured_once(session_factory, provider, worker_id, *, settings, comfy_client=None):
    from shine.media.output_layout import storage_migration_active
    from shine.quality.runtime import configured_reviewers

    with session_factory() as migration_db:
        if storage_migration_active(migration_db):
            # The output root is being switched; claiming work here would
            # produce bytes with nowhere agreed to put them.
            return "storage-migration"
    # Lifecycle control intents (start/stop/probe/release from the unified
    # control plane) were already advanced exactly once by the pre-runtime
    # block in ``run_configured_once``; re-running them here would execute one
    # responsibility twice per tick.
    semantic, asr = configured_reviewers(session_factory, settings)
    if settings.render_provider == "comfyui" and not settings.offline_simulation:
        from shine.quality.advisory_queue import reconcile_review_leases

        reconcile_review_leases(session_factory, settings)
    recovered = recover_expired_jobs(
        session_factory,
        worker_id,
        settings=settings,
        comfy_client=comfy_client,
        semantic_reviewer=semantic,
        asr_reviewer=asr,
    )
    if recovered:
        return "reconciled"
    run_step = _advance_production_runs(session_factory, worker_id, settings=settings)
    if run_step.progressed:
        # Only a run that really changed something owns the tick.  A run that
        # merely inspected its state falls through, so the series executor, the
        # episode assembly and the ordinary queue are never starved by a run
        # that keeps reporting the same pending work as if it were progress.
        return f"run:{run_step.progressed}"
    from shine.media.delivery_engine import run_pending_deliveries
    from shine.media.output_layout import output_root

    with session_factory() as root_db:
        delivery_root = output_root(root_db, settings)
    delivered = run_pending_deliveries(
        session_factory, settings=settings, asset_root=delivery_root, worker_id=worker_id
    )
    if delivered:
        return f"delivery:{delivered}"
    series = run_configured_series_once(
        session_factory,
        worker_id,
        settings=settings,
        comfy_client=comfy_client,
        semantic_reviewer=semantic,
        asr_reviewer=asr,
    )
    if series is not None:
        return f"series:{series}"
    from shine.mv.worker import recover_mv_interrupted_runs, run_mv_production_once

    if recover_mv_interrupted_runs(session_factory, worker_id):
        return "mv-reconciled"
    mv_ran = run_mv_production_once(
        session_factory,
        worker_id,
        settings=settings,
        heartbeat_fn=lambda: heartbeat(session_factory, worker_id, phase="mv_production"),
    )
    if mv_ran is not None:
        return mv_ran
    from shine.director.creative import run_pending_creative_task
    from shine.materialprep.execution import run_pending_image_items
    from shine.materialprep.story import run_pending_story_task

    if run_pending_creative_task(session_factory, settings, worker_id,
                                 heartbeat_fn=lambda: heartbeat(session_factory, worker_id,
                                                                phase="creative_script")):
        return "creative-script"
    if run_pending_story_task(session_factory, settings, worker_id,
                              heartbeat_fn=lambda: heartbeat(session_factory, worker_id,
                                                             phase="story_preparation")):
        return "story-preparation"

    # Material images run after every real H3 series and queued shot, and each
    # item takes and releases the shared exclusive lease on its own, so video
    # production keeps priority and a long batch cannot hold the GPU.
    images = run_pending_image_items(session_factory, settings, worker_id, limit=1)
    if images:
        return f"material-image:{images}"
    if settings.render_provider == "comfyui" and not settings.offline_simulation:
        # The RelayVSR post-production stage runs after H3 series are done
        # (items exist only for finished episodes), on the same lease table:
        # one item per tick, re-queued while the GPU is busy.
        from shine.comfyops.relay_stage import run_pending_relay_items

        relay = run_pending_relay_items(
            session_factory, settings=settings, worker_id=worker_id, limit=1)
        if relay:
            return f"relay-upscale:{relay}"
        from shine.quality.advisory_queue import run_pending_advisory_reviews

        # Advisory reviews run only here: after every real H3 series and queued
        # shot is done, so they never hold the renderer or the GPU lease.
        reviewed = run_pending_advisory_reviews(
            session_factory,
            worker_id,
            settings=settings,
            semantic_reviewer=semantic,
            asr_reviewer=asr,
        )
        if reviewed:
            return f"advisory:{reviewed}"
    return run_one(
        session_factory,
        provider,
        worker_id,
        settings=settings,
        comfy_client=comfy_client,
        semantic_reviewer=semantic,
        asr_reviewer=asr,
    )


def _keep_heartbeat(session_factory, worker_id: str, stop: threading.Event, interval: float = 10.0) -> None:
    """Keep the Worker's liveness signal alive while a long task runs.

    A busy Worker is not an absent one.  The tick writes its own heartbeat when
    it is idle, but a render can hold the tick for minutes, and a workbench
    that reports an offline Worker during a render cannot tell a running
    Worker from a dead one.
    """
    while not stop.wait(interval):
        try:
            heartbeat(session_factory, worker_id, status="online")
        except Exception as exc:  # noqa: BLE001 - the liveness thread must never die
            logger.warning('worker_heartbeat_deferred error=%s', type(exc).__name__)


def serve(poll_seconds: float = 0.5) -> None:
    settings = Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    worker_id = f"worker-{uuid4().hex[:12]}"
    provider = MockH3Provider()
    comfy_client = None
    if settings.render_provider == "comfyui":

        comfy_client = _renderer_client(settings)
    heartbeat(session_factory, worker_id, status="online", phase="starting")
    # A long render holds the Worker inside one tick for minutes.  The liveness
    # signal must keep flowing while it works, otherwise the workbench reports
    # "the background service is offline" exactly when the Worker is busy
    # producing something.
    stop_beat = threading.Event()
    beat_thread = threading.Thread(
        target=_keep_heartbeat, args=(session_factory, worker_id, stop_beat),
        name="shine-worker-heartbeat", daemon=True)
    beat_thread.start()
    try:
        while True:
            try:
                claimed = run_configured_once(
                    session_factory,
                    provider,
                    worker_id,
                    settings=settings,
                    comfy_client=comfy_client,
                )
            except HTTPException as exc:
                if not str(exc.detail).startswith('ACTIVE_RUNTIME_'):
                    raise
                logger.error('worker_configuration_blocked code=%s', exc.detail)
                heartbeat(session_factory, worker_id, status='online', phase='configuration_blocked',
                          error=str(exc.detail))
                time.sleep(poll_seconds)
                continue
            if claimed is None:
                heartbeat(session_factory, worker_id, status="online", phase="idle")
                time.sleep(poll_seconds)
            else:
                # Busy is not idle: the heartbeat still has to be written.
                heartbeat(session_factory, worker_id, status="online", phase=claimed)
    except KeyboardInterrupt:
        stop_beat.set()
        heartbeat(session_factory, worker_id, status="stopped", phase="stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Run Shine's standalone local worker")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job and exit")
    args = parser.parse_args()
    if not args.once:
        serve()
        return
    settings = Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    worker_id = f"worker-{uuid4().hex[:12]}"
    provider = MockH3Provider()
    comfy_client = None
    if settings.render_provider == "comfyui":

        comfy_client = _renderer_client(settings)
    heartbeat(session_factory, worker_id, status="online", phase="starting")
    run_configured_once(session_factory, provider, worker_id, settings=settings, comfy_client=comfy_client)
    heartbeat(session_factory, worker_id, status="stopped", phase="stopped")


if __name__ == "__main__":
    main()
