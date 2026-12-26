"""Explicit re-takes of real H3 outputs on the existing series/job ledger."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from sqlalchemy import select, text

from shine.api_common import DBSession
from shine.api_operator import Operator
from shine.comfyops.models import ResourceLease
from shine.comfyops.production_series import create_series
from shine.comfyops.runtime_configuration import resolve_runtime
from shine.h3.rulebook import digest
from shine.models import (
    AgentTaskRecord,
    AppSetting,
    AuditEvent,
    ExternalJobReconciliation,
    Job,
    JobAttempt,
    JobDependency,
    MediaArtifact,
    ProductionSeries,
    ProductionSeriesItem,
    Shot,
    utcnow,
)
from shine.production.models import ProductionRun, ProductionRunBatch, ProductionRunEpisode
from shine.schemas import APIModel, CreateJob, RenderProvider, RenderRequest
from shine.services import add_audit, mark_stale_descendants, require_project

router = APIRouter(prefix="/api/v1", tags=["generation segments"])
ROLE = "segment_regenerate"
ASSEMBLY_ROLE = "segment_assembly"


class SegmentAction(APIModel):
    source_job_id: str
    expected_shot_revision: int = Field(ge=1)


def _records(db, project_id, role=ROLE):
    return list(db.scalars(
        select(AgentTaskRecord)
        .where(AgentTaskRecord.project_id == project_id, AgentTaskRecord.role_id == role)
        .order_by(AgentTaskRecord.created_at.desc(), AgentTaskRecord.id.desc())
    ))


def _replacement_job_and_series(db, record):
    """Resolve replacement job even when deferred (last_frame retake creates job on Worker)."""
    if not record:
        return None, None
    trace = record.trace or {}
    series = db.get(ProductionSeries, trace["series_id"]) if trace.get("series_id") else None
    job_id = trace.get("job_id")
    if not job_id and series is not None and series.items:
        job_id = series.items[0].job_id or series.current_job_id
    job = db.get(Job, job_id) if job_id else None
    return job, series


def _root(db, project_id, series_id=None):
    excluded = {r.trace.get("series_id") for role in (ROLE, ASSEMBLY_ROLE)
                for r in _records(db, project_id, role)}
    roots = list(db.scalars(select(ProductionSeries).where(ProductionSeries.project_id == project_id)
                           .order_by(ProductionSeries.created_at.desc())))
    root = next((r for r in roots if r.id not in excluded and (not series_id or r.id == series_id)), None)
    if root is None:
        raise HTTPException(404, "GENERATION_SERIES_NOT_FOUND")
    return root


def _selection(db, root):
    row = db.get(AppSetting, f"assembly-selection:{root.id}")
    return dict(row.value) if row else {i.shot_id: i.job_id for i in root.items}


def accepted_job(db, job, data_dir=None):
    """The one verdict for "this take may enter the assembly".

    Same definition the run delivery uses: a real, technically passed take
    (PASSED already implies the deterministic gates passed under policy).
    Artistic acceptance is a separate ledger (delivery acceptances) and never
    gates assembly — requiring the final gate here would lock every retake on
    machines whose human review is still pending, while auto-delivery assembles
    the very same takes.  Shared by the assembly selection and the long-script
    section continuity state, so both read the same fact.
    """
    from shine.schemas import is_real_render_provider

    if (
        not job
        or job.status != "PASSED"
        or job.stale
        or not is_real_render_provider(job.provider)
        or not job.artifact_id
    ):
        return False
    artifact = db.get(MediaArtifact, job.artifact_id)
    latest = max(job.attempts, key=lambda a: a.attempt_no, default=None)
    valid = bool(latest and artifact and not artifact.is_mock
                and artifact.job_id == job.id
                and artifact.project_id == job.project_id and artifact.attempt_id == latest.id
                and artifact.sha256 == latest.output_sha256)
    if valid and data_dir:
        import hashlib

        from shine.media.artifacts import safe_asset_path
        try:
            content = safe_asset_path(data_dir, artifact.storage_path).read_bytes()
            valid = hashlib.sha256(content).hexdigest() == artifact.sha256
        except (OSError, ValueError):
            valid = False
    return valid


def _impact(db, source_job_id):
    seen, todo = set(), [source_job_id]
    while todo:
        children = db.scalars(select(JobDependency.child_job_id).where(JobDependency.parent_job_id == todo.pop()))
        for child in children:
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return sorted(seen)


def _proven_pre_submit_mapping_failure(db, job):
    """A mapping rejection is ignorable only with the same proof used by Run recovery."""
    if (job.status != "NEEDS_REVIEW" or job.provider != "comfyui"
            or job.failure_code != "PENDING_WORKFLOW_MAPPING" or job.artifact_id or job.provider_job_id):
        return False
    attempts = list(db.scalars(select(JobAttempt).where(JobAttempt.job_id == job.id)).all())
    if not attempts or any(
        attempt.status != "FAILED" or attempt.failure_code != "PENDING_WORKFLOW_MAPPING"
        or attempt.provider_job_id or attempt.submit_ack_at or attempt.prompt_graph_sha256
        or attempt.output_path or attempt.output_sha256 or attempt.output_bytes
        or db.get(AppSetting, "renderer-activation:" + attempt.id) is not None
        for attempt in attempts
    ):
        return False
    mapping_proof = db.scalar(select(AuditEvent.id).where(
        AuditEvent.project_id == job.project_id,
        AuditEvent.entity_type == "job",
        AuditEvent.entity_id == job.id,
        AuditEvent.event_type == "COMFY_WORKFLOW_MAPPING_PENDING",
    ).limit(1))
    submitted = db.scalar(select(AuditEvent.id).where(
        AuditEvent.project_id == job.project_id,
        AuditEvent.entity_type == "job",
        AuditEvent.entity_id == job.id,
        AuditEvent.event_type == "COMFY_SUBMIT_INTENT",
    ).limit(1))
    artifact = db.scalar(select(MediaArtifact.id).where(MediaArtifact.job_id == job.id).limit(1))
    leases = list(db.scalars(select(ResourceLease).where(ResourceLease.owner == "h3:" + job.id)).all())
    return bool(mapping_proof and not submitted and not artifact
                and all(lease.status in {"RELEASED", "WAITING"} for lease in leases))


def _same_render_binding(source: dict, retake: dict, key: str) -> bool:
    """A retake keeps every render binding of its source.

    The H3 workflow graph is the one binding with two legal forms: a
    dynamic-strategy shot compiles with ``MiniMaxLowVRAMAttention`` mounted or
    not, and the two share one recipe (the high-watermark gate is a lossless
    VRAM switch, not a workflow change).  Every other binding is compared
    verbatim.
    """
    if key != "workflow_profile_hash" or source.get(key) == retake.get(key):
        return source.get(key) == retake.get(key)
    from shine.foundation.h3 import (
        low_vram_attention_form_of_graph,
        render_reference_counts,
        request_tail_inputs,
        resolve_ref2va_first_frame_guide_slot,
    )
    from shine.schemas import ReferenceManifestItem
    from shine.strategy import GenerationStrategy

    def form_of(request: dict) -> bool | None:
        """Which LowVRAM form this request's own hash is, on the graph it was really compiled with.

        The tail inputs and the first-frame guide are part of that graph: a take that holds or
        saves a tail, or carries a guide, must be resolved with them or its hash is not found
        and a legal retake would read as a changed render binding.
        """
        parsed = RenderRequest.model_validate(request)
        items = [ReferenceManifestItem.model_validate(item) for item in request.get("reference_manifest") or []]
        counts = render_reference_counts(items)
        shot_mode = parsed.generation_mode.value
        holds_tail = parsed.hold_latent is not None
        guide = (
            None if shot_mode in {"I2VA", "L2VA", "FL2VA"}
            else resolve_ref2va_first_frame_guide_slot(
                items, parsed.shot_spec.continuity.mode.value,
                generation_mode=shot_mode, holds_tail=holds_tail,
            )
        )
        return low_vram_attention_form_of_graph(
            request.get(key),
            generation_mode=shot_mode,
            variant_id=strategy.model_variant_id,
            accelerator_id=strategy.accelerator_id,
            second_pass=None if shot_mode in {"I2VA", "L2VA", "FL2VA"} else strategy.second_pass_spec(),
            first_frame_guide_slot=guide,
            style_loras=strategy.style_lora_specs(),
            motion_loras=parsed.motion_loras if request.get("motion_loras") else (),
            **counts,
            **request_tail_inputs(
                tail_latent=bool(parsed.tail_latent), hold_latent=holds_tail,
                duration_s=parsed.expected_duration_s,
            ),
        )

    try:
        strategy = GenerationStrategy.model_validate(retake.get("strategy"))
        forms = [form_of(request) for request in (source, retake)]
    except ValueError:
        return False
    return None not in forms


def _blocker(db, job, shot):
    if not job:
        return "GENERATION_NOT_STARTED"
    # A user revision retires the previous take (stale + NEEDS_REVIEW) but its
    # produced artifact stays the source for retaking the revised shot — the
    # same entry serves "passed but unsatisfactory" and "revised, shoot again".
    revision_retired = bool(
        shot and job.stale and job.shot_revision < shot.revision
        and job.failure_code == "SHOT_REVISION_REPLACED" and job.artifact_id
    )
    if not shot or ((job.shot_revision != shot.revision or job.stale) and not revision_retired):
        return "SHOT_REVISION_REPLACED"
    # A user-closed abandon settles the external question: the shot may be
    # retaken with a fresh request, never a resubmission of the old prompt.
    abandoned_settled = (job.status == "FAILED"
                         and job.failure_code == "USER_ABANDONED_UNRECONCILED")
    if job.status != "PASSED" and not revision_retired and not abandoned_settled:
        return "GENERATION_RUNNING_OR_RECONCILIATION_REQUIRED"
    unresolved = db.scalars(select(Job).where(
        Job.shot_id == job.shot_id,
        Job.id != job.id,
        Job.status.in_(["QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING", "NEEDS_REVIEW"]),
        Job.stale.is_(False),
    )).all()
    if any(not _proven_pre_submit_mapping_failure(db, candidate) for candidate in unresolved):
        return "GENERATION_RUNNING_OR_RECONCILIATION_REQUIRED"
    # 重拍入口只负责将新任务排入队列，GPU 独占仲裁由 ResourceScheduler 与 Worker
    # 作为唯一执行者统一把守；用户暂停中片、或另一镜头尚待对账，都不阻断对已通过镜头排拍重做。
    return None


def _editorial_cuts(db, shot_id):
    from shine.models import AgentArtifact

    for receipt in db.scalars(select(AppSetting).where(AppSetting.key.like("film-apply:%"))):
        ids = receipt.value.get("shot_ids", [])
        if shot_id not in ids:
            continue
        camera = db.get(AgentArtifact, receipt.value.get("source_artifact_id"))
        if not camera or camera.sha256 != digest(camera.payload_json):
            continue
        index = ids.index(shot_id)
        camera_shots = camera.payload_json.get("shots", [])
        if index >= len(camera_shots):
            continue
        intent_id = camera_shots[index].get("intent_id")
        for parent_id in camera.input_revision_ids:
            direction = db.get(AgentArtifact, parent_id)
            if direction and direction.kind == "DirectorialPlan" and direction.sha256 == digest(direction.payload_json):
                intent = next((s for s in direction.payload_json.get("shots", []) if s.get("id") == intent_id), None)
                return intent.get("cuts", []) if intent else []
    return []


def _segment_row(db, project_id, shot_id, position, *, root=None, episode_position=None,
                 episode_title=None, batch_status=None):
    shot = db.get(Shot, shot_id)
    item = next((row for row in root.items if row.shot_id == shot_id), None) if root else None
    chosen = _selection(db, root) if root else {}
    job = db.get(Job, chosen.get(shot_id)) if chosen.get(shot_id) else None
    records = _records(db, project_id)
    replacement = next((r for r in records if job and r.trace.get("source_job_id") == job.id), None)
    pending, pending_series = _replacement_job_and_series(db, replacement)
    if replacement and pending is not None and pending.id == job.id:
        replacement, pending, pending_series = None, None, None
    attempt = max(job.attempts, key=lambda a: a.attempt_no, default=None) if job else None
    spec = job.request.get("shot_spec", {}) if job else (shot.spec if shot else {})
    reason = _blocker(db, job, shot) if job else ("GENERATION_NOT_STARTED" if shot else "SHOT_NOT_FOUND")
    if replacement:
        reason = "RETAKE_AWAITS_SELECTION_OR_REVIEW"
    # The post-production upscale stage of this shot, when the run's strategy
    # enabled it: the segment card shows the stage chain honestly.
    upscale = None
    if job:
        from shine.models import RelayUpscaleItem

        row = db.scalar(select(RelayUpscaleItem).where(
            RelayUpscaleItem.job_id == job.id,
            RelayUpscaleItem.stage == "relayvsr_x2",
        ).order_by(RelayUpscaleItem.updated_at.desc()))
        if row is not None:
            upscale = {
                "status": row.status,
                "output_artifact_id": row.output_artifact_id,
                "error_code": row.error_code,
            }
    def _calc_elapsed(target_job: Job | None) -> int | None:
        if not target_job or target_job.status not in {"PASSED", "FAILED", "NEEDS_REVIEW", "BLOCKED"}:
            return None
        latest_att = max(target_job.attempts, key=lambda a: a.attempt_no, default=None)
        start_ts = (
            (latest_att.submit_intent_at or getattr(latest_att, "started_at", None) or target_job.created_at)
            if latest_att
            else target_job.created_at
        )
        end_ts = target_job.updated_at
        if start_ts is None or end_ts is None:
            return None
        return max(0, round((end_ts - start_ts).total_seconds()))

    return {
        "shot_id": shot_id,
        "position": position,
        "episode_position": episode_position,
        "episode_title": episode_title,
        "series_id": root.id if root else None,
        "story_beat": spec.get("story_beat"),
        "duration_s": spec.get("duration_target_s"),
        "editorial_cuts": _editorial_cuts(db, shot_id),
        "shot_revision": shot.revision if shot else None,
        "job_id": job.id if job else None,
        "attempt_no": attempt.attempt_no if attempt else None,
        "status": job.status if job else (item.status if item else batch_status or "PLANNED"),
        "artifact_id": job.artifact_id if job else None,
        "elapsed_seconds": _calc_elapsed(job),
        "upscale": upscale,
        "blocker": reason,
        "can_regenerate": reason is None,
        "dependent_job_ids": _impact(db, job.id) if job else [],
        "replacement_job_id": pending.id if pending else None,
        "replacement_series_id": pending_series.id if replacement and pending_series else None,
        "replacement_status": (
            pending.status if pending
            else (pending_series.status if replacement and pending_series else None)
        ),
        "replacement_elapsed_seconds": _calc_elapsed(pending),
        # 重拍进度读既有 attempt 台账，不另建状态；页面据此画进度条。
        "replacement_progress": (max(pending.attempts, key=lambda a: a.attempt_no).progress
                                 if pending and pending.attempts else None),
        "can_select_replacement": accepted_job(db, pending),
    }


def _run_segments(db, run):
    episodes = list(db.scalars(select(ProductionRunEpisode).where(
        ProductionRunEpisode.run_id == run.id).order_by(ProductionRunEpisode.position)).all())
    batches = list(db.scalars(select(ProductionRunBatch).where(
        ProductionRunBatch.run_id == run.id).order_by(ProductionRunBatch.position)).all())
    batch_for_shot = {}
    for batch in batches:
        for shot_id in batch.shot_ids:
            batch_for_shot.setdefault(shot_id, batch)
    series_by_id = {series.id: series for series in db.scalars(select(ProductionSeries).where(
        ProductionSeries.id.in_([batch.series_id for batch in batches if batch.series_id]))).all()}

    rows = []
    for episode_position, episode in enumerate(episodes, start=1):
        for shot_id in episode.shot_ids:
            batch = batch_for_shot.get(shot_id)
            root = series_by_id.get(batch.series_id) if batch and batch.series_id else None
            rows.append(_segment_row(db, run.project_id, shot_id, len(rows) + 1, root=root,
                episode_position=episode_position, episode_title=episode.title,
                batch_status=batch.status if batch else ("QUEUED" if run.status in {
                    "QUEUED", "RUNNING", "PAUSED", "PAUSE_REQUESTED", "RECONCILING"} else "PLANNED")))
    return rows


@router.get("/projects/{project_id}/generation-segments")
def segments(project_id: str, db: DBSession, series_id: str | None = None, run_id: str | None = None):
    require_project(db, project_id)
    if series_id:
        try:
            root = _root(db, project_id, series_id)
        except HTTPException as exc:
            if exc.status_code == 404:
                return {"series_id": None, "run_id": None, "segments": []}
            raise
        rows = [_segment_row(db, project_id, item.shot_id, item.position + 1, root=root,
                             batch_status=item.status) for item in root.items]
        return {"series_id": root.id, "run_id": None, "segments": rows}

    if run_id:
        run = db.get(ProductionRun, run_id)
        if not run or run.project_id != project_id:
            raise HTTPException(404, "PRODUCTION_RUN_NOT_FOUND")
    else:
        run = db.scalars(select(ProductionRun).where(ProductionRun.project_id == project_id)
                         .order_by(ProductionRun.created_at.desc()).limit(1)).first()
    if run:
        return {"series_id": None, "run_id": run.id, "segments": _run_segments(db, run)}

    try:
        root = _root(db, project_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"series_id": None, "run_id": None, "segments": []}
        raise
    rows = [_segment_row(db, project_id, item.shot_id, item.position + 1, root=root,
                         batch_status=item.status) for item in root.items]
    return {"series_id": root.id, "run_id": None, "segments": rows}


def _record(db, project_id, role, identity, payload):
    row = AgentTaskRecord(project_id=project_id, role_id=role, input_hash=identity, request_identity=identity,
                          asset_manifest_hash=identity, rulepack_id="local-production-action", rulepack_hash=identity,
                          model_profile_id="local-production-service", model_id="H3PromptCompiler",
                          schema_version="1.0", status="COMPLETED", trace=payload)
    db.add(row)
    return row


@router.post("/projects/{project_id}/generation-segments/{shot_id}/regenerate", status_code=202)
def regenerate(project_id: str, shot_id: str, body: SegmentAction, actor: Operator, request: Request, db: DBSession):
    db.execute(text("BEGIN IMMEDIATE"))
    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    source = db.get(Job, body.source_job_id)
    identity = digest({"project": project_id, "shot": shot_id, "source": body.source_job_id,
                       "revision": body.expected_shot_revision, "action": ROLE})
    prior = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == identity))
    if prior:
        return {**prior.trace, "replayed": True}
    from shine.schemas import is_real_render_provider

    if (
        not source
        or source.project_id != project_id
        or source.shot_id != shot_id
        or not is_real_render_provider(source.provider)
    ):
        raise HTTPException(409, "GENERATION_SOURCE_INVALID")
    if not shot or shot.revision != body.expected_shot_revision:
        raise HTTPException(409, "SHOT_REVISION_REPLACED")
    reason = _blocker(db, source, shot)
    if reason:
        raise HTTPException(409, reason)
    prior_unresolved = db.scalars(select(Job).where(
        Job.shot_id == shot_id,
        Job.id != source.id,
        Job.status.in_(["QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING", "NEEDS_REVIEW"]),
        Job.stale.is_(False),
    )).all()
    for historical in prior_unresolved:
        if not _proven_pre_submit_mapping_failure(db, historical):
            continue
        reconciled = db.scalar(select(ExternalJobReconciliation.id).where(
            ExternalJobReconciliation.job_id == historical.id,
            ExternalJobReconciliation.result == "NOT_SENT_PROVEN",
        ).limit(1))
        if reconciled:
            continue
        evidence = {
            "failure_code": "PENDING_WORKFLOW_MAPPING",
            "attempt_ids": [attempt.id for attempt in historical.attempts],
            "mapping_event": "COMFY_WORKFLOW_MAPPING_PENDING",
            "comfy_submit_intent": False,
            "external_submission": "NOT_SENT_PROVEN",
            "resubmitted": False,
        }
        db.add(ExternalJobReconciliation(
            job_id=historical.id,
            provider_job_id=None,
            action="pre_submit_workflow_mapping",
            result="NOT_SENT_PROVEN",
            evidence=evidence,
        ))
        add_audit(db, actor, "JOB_EXTERNAL_OUTCOME_NOT_SENT_PROVEN", "job", historical.id,
                  evidence, project_id=project_id)
    spec = RenderRequest.model_validate(source.request)
    output = {"width": spec.output_width, "height": spec.output_height, "fps": 24} if spec.output_width else None
    series, job = create_series(db, project, [shot], body=CreateJob(
        # The retake runs on the backend its source task really executed on:
        # a Tela take is never silently re-shot on ComfyUI.
        shot_id=shot.id, provider=RenderProvider(source.provider),
        workflow_profile_id=source.workflow_profile_id,
        generation_mode=source.generation_mode, self_review_scope=spec.self_review_scope,
        basic_review_resolution=spec.basic_review_resolution, output=output,
        # Run-dispatched jobs carry a dynamic strategy instead of a static
        # profile; the retake must inherit the same execution identity.
        strategy=source.request.get("strategy"),
    ), settings=resolve_runtime(db, request.app.state.settings),
        offline=request.app.state.settings.offline_simulation,
        # The source task froze the Tela runtime it ran on; the retake keeps it,
        # so a rebind only reaches new plans.
        frozen_tela_runtime=spec.tela_runtime if source.provider == RenderProvider.TELA.value else None)
    binding_keys = ("style_version_id", "style_hash", "rulepack_id", "rulepack_hash", "prompt_skill_hash",
                    "workflow_profile_hash", "model_checkpoint_id", "reference_manifest", "shot_spec", "motion_loras")
    retired = bool(shot and source.shot_revision < shot.revision)
    if job is not None:
        # 修订重拍允许同时修正镜头规格与角色绑定（如剔除未出场角色）；同修订重拍仍锁死全套绑定。
        keys = [k for k in binding_keys if not (retired and k in {"shot_spec", "reference_manifest"})]
        if any(not _same_render_binding(source.request, job.request, k) for k in keys):
            raise HTTPException(409, "GENERATION_RENDER_BINDINGS_CHANGED")
        job.request_revision = source.request_revision + 1
    elif not retired:
        # A retake of a continuation shot waits for its source media, so the
        # Worker creates the job.  The masters it will use are compared here.
        source_masters = [r for r in (source.request.get("reference_manifest") or [])
                          if r.get("role") != "continuity_derivative"]
        if {(r.get("asset_id"), r.get("use_as")) for r in source_masters} != {
            (row.asset_id, row.use_as) for row in shot.bindings
        }:
            raise HTTPException(409, "GENERATION_RENDER_BINDINGS_CHANGED")
    payload = {"source_job_id": source.id, "job_id": job.id if job else None,
               "pending_job": job is None, "series_id": series.id,
               "shot_revision": shot.revision, "dependent_job_ids": _impact(db, source.id),
               "automatic_assembly": False}
    _record(db, project_id, ROLE, identity, payload)
    add_audit(db, actor, "GENERATION_SEGMENT_RETAKE_REQUESTED", "job",
               job.id if job else series.id, payload, project_id=project_id)
    db.commit()
    return {**payload, "replayed": False}


class SelectSegment(APIModel):
    source_job_id: str
    replacement_job_id: str


@router.post("/projects/{project_id}/generation-segments/{series_id}/select", status_code=202)
def select_replacement(project_id: str, series_id: str, body: SelectSegment, actor: Operator,
                       request: Request, db: DBSession):
    db.execute(text("BEGIN IMMEDIATE"))
    root = _root(db, project_id, series_id)
    identity = digest({"root": root.id, "source": body.source_job_id, "replacement": body.replacement_job_id})
    prior = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == identity))
    if prior:
        return {**prior.trace, "replayed": True}
    replacement = db.get(Job, body.replacement_job_id)
    recorded = next(
        (
            r for r in _records(db, project_id)
            if r.trace.get("source_job_id") == body.source_job_id
            and (
                (rep_job := _replacement_job_and_series(db, r)[0]) is not None
                and rep_job.id == body.replacement_job_id
            )
        ),
        None,
    )
    from shine.media.output_layout import output_root_for_request

    data_dir = output_root_for_request(request, db)
    if not recorded or not accepted_job(db, replacement, data_dir):
        raise HTTPException(409, "GENERATION_REPLACEMENT_NOT_ACCEPTED")
    from shine.media.video_layout import move_adoption, revert_file_moves

    # Move the files before the selection is recorded: the old adopted take
    # goes to history and the replacement into the adopted folder.  A locked
    # or unverifiable file leaves the bytes where they are; the ledger
    # selection still proceeds, so production is never blocked by a cosmetic
    # folder move.
    asset_root = output_root_for_request(request, db)
    moves: list[tuple[str, str]] = []
    try:
        moves = move_adoption(db, asset_root, shot_id=replacement.shot_id,
                              replacement_job_id=replacement.id)
    except (OSError, ValueError):
        moves = []
    try:
        chosen = _selection(db, root)
        if chosen.get(replacement.shot_id) != body.source_job_id:
            raise HTTPException(409, "GENERATION_ASSEMBLY_SELECTION_STALE")
        chosen[replacement.shot_id] = replacement.id
        affected = sorted(mark_stale_descendants(db, [body.source_job_id], project_id=project_id))
        key = f"assembly-selection:{root.id}"
        setting = db.get(AppSetting, key)
        if setting:
            setting.value = chosen
        else:
            db.add(AppSetting(key=key, value=chosen))
        ready = all(accepted_job(db, db.get(Job, chosen.get(i.shot_id)), data_dir) for i in root.items)
        batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.series_id == root.id))
        assembly_id = None
        delivery_order_id = None
        delivery_version = None
        delivery_run_id = None
        if batch is not None:
            run = db.get(ProductionRun, batch.run_id)
            episode = db.get(ProductionRunEpisode, batch.episode_row_id)
            if run is not None and episode is not None:
                from shine.media.delivery_models import DeliveryOrder
                from shine.production.runner import _ensure_episode_delivery, episode_current_jobs

                current_jobs = episode_current_jobs(db, run, episode)
                ready = all(
                    accepted_job(db, current_jobs.get(sid), data_dir)
                    for sid in (episode.shot_ids or [])
                )
                if root.status == "NEEDS_REVIEW" and all(
                    accepted_job(db, db.get(Job, chosen.get(i.shot_id)), data_dir) for i in root.items
                ):
                    for original in root.items:
                        original.job_id = chosen[original.shot_id]
                        original.status = "PASSED"
                        original.failure_code = None
                if ready:
                    order_id, created = _ensure_episode_delivery(db, run, episode)
                    if order_id:
                        order = db.get(DeliveryOrder, order_id)
                        if order is not None:
                            if created:
                                order.origin = "segment_revision"
                            delivery_order_id = order.id
                            delivery_version = order.version
                            delivery_run_id = run.id
        elif ready:
            # A run-owned root that waits for the human (NEEDS_REVIEW) is
            # resolved by the explicit complete selection: point its items at
            # the chosen takes so the existing resume/reconcile executors can
            # finish the series, its batch and the run.  The old jobs stay in
            # the ledger as history; nothing is resubmitted.
            if root.status == "NEEDS_REVIEW":
                for original in root.items:
                    original.job_id = chosen[original.shot_id]
                    original.status = "PASSED"
                    original.failure_code = None
            assembled = ProductionSeries(project_id=project_id, status="COMPLETED", provider="comfyui",
                shot_count=len(root.items), completed_count=len(root.items), finalization_state="RELEASED",
                workflow_profile_id=root.workflow_profile_id, generation_mode=root.generation_mode,
                output_spec=root.output_spec, edit_intent_artifact_id=root.edit_intent_artifact_id,
                finished_at=utcnow())
            db.add(assembled)
            db.flush()
            for original in root.items:
                db.add(ProductionSeriesItem(
                    series_id=assembled.id, shot_id=original.shot_id, position=original.position,
                    job_id=chosen[original.shot_id], status="PASSED", continuity_mode=original.continuity_mode))
            db.flush()
            from shine.media.delivery_engine import enqueue_auto_delivery
            order = enqueue_auto_delivery(db, assembled)
            if order:
                order.origin = "segment_revision"
                order.version = 2 + sum(r.trace.get("root_series_id") == root.id
                                        for r in _records(db, project_id, ASSEMBLY_ROLE))
                delivery_order_id = order.id
                delivery_version = order.version
            assembly_id = assembled.id
        payload = {
            "series_id": assembly_id,
            "root_series_id": root.id,
            "selection": chosen,
            "invalidated_job_ids": affected,
            "assembly_pending_review": not ready,
            **({"delivery_order_id": delivery_order_id, "delivery_version": delivery_version}
               if delivery_order_id else {}),
            **({"run_id": delivery_run_id} if delivery_run_id else {}),
        }
        _record(db, project_id, ASSEMBLY_ROLE, identity, payload)
        add_audit(db, actor, "GENERATION_ASSEMBLY_VERSION_SELECTED", "production_series", root.id,
                  payload, project_id=project_id)
        db.commit()
    except Exception:
        db.rollback()
        revert_file_moves(asset_root, moves)
        raise
    return {**payload, "replayed": False}
