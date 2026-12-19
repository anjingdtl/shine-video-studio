"""The whole-film run: planning, dispatch, progress and honest completion.

One resident Worker advances one run in a short transaction.  The run never
submits a render itself: it decides which *batch* may become claimable, creates
exactly one ``ProductionSeries`` for it, and then reads back what that series
really produced.  Every step is idempotent, so a crash between "series created"
and "batch remembered" cannot queue the same shots twice.

Ownership rules that this module enforces:

* An episode may only be assembled from jobs that *this run's own series items*
  produced.  A newer passed job elsewhere in the project is someone else's
  product and never fills a gap in this run.
* A run only completes when every required batch of every selected episode was
  planned, dispatched, passed and delivered — a partially dispatched plan is
  unfinished work, not a completed film.
* Every state write is fenced: a stale in-memory run object can never revive a
  run that another session already cancelled, paused or completed.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shine.comfyops.models import ResourceLease
from shine.director.contracts import digest_of, episode_video_seconds
from shine.director.models import DirectorPackageEpisode, DirectorPackageVersion
from shine.director.package import (
    episode_manifest,
    package_episodes,
    package_readiness,
)
from shine.h3.compiler import PromptCompilationError
from shine.models import (
    AppSetting,
    AuditEvent,
    ExternalJobReconciliation,
    Job,
    JobAttempt,
    MediaArtifact,
    ProductionSeries,
    ProductionSeriesItem,
    Shot,
    WorkflowProfile,
    utcnow,
)
from shine.production.models import (
    ACTIVE_RUN_STATUSES,
    ProductionRun,
    ProductionRunBatch,
    ProductionRunEpisode,
    ProductionRunEvent,
)
from shine.schemas import ContinuityMode, ShotSpec
from shine.services import SceneAnglePlateError

logger = logging.getLogger(__name__)

RUN_LEASE_SECONDS = 120
DEFAULT_BATCH_SHOT_LIMIT = 6
MAX_DISPATCHES_PER_ADVANCE = 1
"""One advance creates at most one series.

The resident Worker claims a single series, so creating more than one is pure
speculation and would only widen the window in which two series compete for the
same GPU.  The next beat creates the next batch.
"""

# The control reasons a *run* may pause its own child series.  Resume only
# undoes these: a series paused directly by its own control path stays paused
# until that path releases it.
RUN_PAUSE_REASONS = {"USER_PAUSED", "BUDGET_EXHAUSTED", "STORAGE_LOW", "TIME_WINDOW"}

# Job statuses whose external outcome may still be unknown or in flight.
INFLIGHT_JOB_STATUSES = ("SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING")

ADVANCEABLE_RUN_STATUSES = ("QUEUED", "RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED")


class RunBlocked(Exception):
    """A definite refusal to dispatch a batch; recorded, never blindly retried."""

    def __init__(self, code: str, detail: str = "", *, payload: dict[str, Any] | None = None):
        self.code = code
        self.detail = detail
        self.payload = dict(payload or {})
        super().__init__(code or detail)


# ---------------------------------------------------------------------------
# Identity and creation
# ---------------------------------------------------------------------------


def _batch_plan(
    episode: DirectorPackageEpisode, *, batch_shot_limit: int, split_continuity: bool = False,
) -> list[dict[str, Any]]:
    """Split one episode's ordered shots into dispatchable batches.

    Legacy runs retain their original chain-preserving grouping.  The opt-in
    split is for runs that can bind an earlier series' verified source media;
    persisting that choice on the run prevents a restart from changing its plan.
    """
    manifest = episode_manifest(episode)
    shots = manifest.get("shots", [])
    limit = max(1, int(batch_shot_limit))
    batches: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def close() -> None:
        nonlocal current
        if not current:
            return
        index = len(batches) + 1
        batches.append(
            {
                "batch_key": f"{episode.episode_id}-b{index:02d}",
                "position": index,
                "shot_ids": [shot["shot_id"] for shot in current],
                "input_digest": digest_of(
                    {
                        "episode_id": episode.episode_id,
                        "position": index,
                        "shots": [
                            (
                                [
                                    shot["shot_id"],
                                    shot["revision"],
                                    shot["spec_sha256"],
                                    [binding["asset_id"] for binding in shot.get("bindings", [])],
                                    {
                                        "mode": shot["generation"].get("mode"),
                                        "effective_strategy_sha256": (
                                            shot["generation"].get("effective_strategy_sha256")
                                        ),
                                        "reference_manifest_sha256": (
                                            shot["generation"].get("reference_manifest_sha256")
                                        ),
                                    },
                                ]
                                if isinstance(shot.get("generation"), dict)
                                else [
                                    shot["shot_id"],
                                    shot["revision"],
                                    shot["spec_sha256"],
                                    [binding["asset_id"] for binding in shot.get("bindings", [])],
                                ]
                            )
                            for shot in current
                        ],
                    }
                ),
            }
        )
        current = []

    for index, shot in enumerate(shots):
        current.append(shot)
        last = index == len(shots) - 1
        if last:
            break
        next_shot = shots[index + 1]
        if not split_continuity and next_shot.get("continuity_mode") != "cut":
            continue
        if len(current) >= limit:
            close()
    close()
    return batches


def create_run(
    db: Session,
    package: DirectorPackageVersion,
    *,
    episode_ids: list[str] | None = None,
    idempotency_key: str,
    actor: str = "user",
    asset_root: Path | None = None,
) -> tuple[ProductionRun, bool]:
    """Persist one whole-film run for a confirmed package, idempotently."""
    if package.status != "CONFIRMED":
        raise HTTPException(409, "DIRECTOR_PACKAGE_NOT_CONFIRMED")
    if package.stale:
        raise HTTPException(409, "DIRECTOR_PACKAGE_STALE")

    episodes = package_episodes(db, package.id)
    if not episodes:
        raise HTTPException(409, "DIRECTOR_PACKAGE_HAS_NO_EPISODES")
    by_id = {episode.episode_id: episode for episode in episodes}
    selected = [by_id[eid] for eid in (episode_ids or []) if eid in by_id]
    if episode_ids and len(selected) != len(episode_ids):
        raise HTTPException(422, "PRODUCTION_RUN_UNKNOWN_EPISODE")
    chosen = selected or episodes
    scope = {
        "episode_ids": [episode.episode_id for episode in chosen],
        "all_episodes": not episode_ids,
        "shot_count": sum(episode.shot_count for episode in chosen),
    }
    request_hash = digest_of(
        {
            "package": package.manifest_sha256,
            "scope": scope,
            "policy": package.policy_hash,
        }
    )

    existing = db.scalars(
        select(ProductionRun).where(ProductionRun.idempotency_key == idempotency_key)
    ).first()
    if existing is not None:
        if existing.project_id != package.project_id or existing.request_hash != request_hash:
            raise HTTPException(409, "PRODUCTION_RUN_IDEMPOTENCY_CONFLICT")
        return existing, False

    active = db.scalars(
        select(ProductionRun).where(
            ProductionRun.project_id == package.project_id,
            ProductionRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    ).first()
    if active is not None:
        if active.package_id == package.id and active.request_hash == request_hash:
            return active, False
        raise HTTPException(409, {
            "code": "PRODUCTION_RUN_ALREADY_ACTIVE",
            "run_id": active.id,
            "status": active.status,
        })

    readiness = package_readiness(db, package, asset_root=asset_root)
    if not readiness["startable"]:
        raise HTTPException(409, {"code": "DIRECTOR_PACKAGE_NOT_STARTABLE",
                                 "blockers": readiness["blockers"]})

    run = ProductionRun(
        project_id=package.project_id,
        package_id=package.id,
        package_revision=package.revision,
        manifest_sha256=package.manifest_sha256,
        scope_digest=package.scope_digest,
        policy_hash=package.policy_hash,
        scope=scope,
        budget={
            "max_wall_seconds": int((package.manifest.get("policy") or {}).get("max_wall_seconds", 0) or 0),
            "max_repairs": int((package.manifest.get("policy") or {}).get("max_repairs_per_shot", 2) or 0),
            "min_free_gb": float((package.manifest.get("policy") or {}).get("min_free_gb", 0) or 0),
        },
        counters={},
        status="QUEUED",
        claim_owner=None,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        started_at=None,
    )
    db.add(run)
    try:
        db.flush()
    except IntegrityError as exc:  # the partial unique index won the race
        db.rollback()
        raise HTTPException(409, "PRODUCTION_RUN_ALREADY_ACTIVE") from exc

    # A superseded NEEDS_REVIEW run may still retain unsubmitted pre-submit
    # series/jobs from episodes it never reached. Settle those non-inflight
    # series through the single series-cancel path so later episodes of the
    # new run cannot collide with dead QUEUED reservations.
    _settle_superseded_pre_submit_series(
        db, package.project_id, current_run_id=run.id, actor=actor,
    )

    for episode in chosen:
        db.add(
            ProductionRunEpisode(
                run_id=run.id,
                project_id=package.project_id,
                episode_id=episode.episode_id,
                position=episode.position,
                title=episode.title,
                manifest_sha256=episode.manifest_sha256,
                target_seconds=float((package.manifest.get("episode_plan") or {}).get("target_seconds", 0) or 0),
                planned_seconds=episode.planned_seconds,
                shot_ids=_episode_shot_ids(episode),
                status="PLANNED",
            )
        )
    _event(db, run, "RUN_CREATED", f"启动整部作品：{len(chosen)} 集 / {scope['shot_count']} 镜",
           {"package_revision": package.revision})
    db.flush()
    from shine.services import add_audit

    add_audit(db, actor, "PRODUCTION_RUN_CREATED", "production_run", run.id,
              {"package_id": package.id, "revision": package.revision,
               "episodes": scope["episode_ids"], "manifest_sha256": package.manifest_sha256},
              project_id=package.project_id)
    return run, True


def _episode_shot_ids(episode: DirectorPackageEpisode) -> list[str]:
    """The ordered shot ids of one package episode, re-verified against its hash."""
    return [shot["shot_id"] for shot in episode_manifest(episode).get("shots", [])]


def _event(db: Session, run: ProductionRun, kind: str, message: str, payload: dict | None = None) -> None:
    db.add(
        ProductionRunEvent(
            run_id=run.id,
            project_id=run.project_id,
            kind=kind,
            message=message[:2000],
            payload=payload or {},
        )
    )


# ---------------------------------------------------------------------------
# Batch bookkeeping
# ---------------------------------------------------------------------------


def _batch_rows(db: Session, run_id: str) -> list[ProductionRunBatch]:
    return list(db.scalars(
        select(ProductionRunBatch)
        .where(ProductionRunBatch.run_id == run_id)
        .order_by(ProductionRunBatch.position)
    ).all())


def _episode_rows(db: Session, run_id: str) -> list[ProductionRunEpisode]:
    return list(db.scalars(
        select(ProductionRunEpisode)
        .where(ProductionRunEpisode.run_id == run_id)
        .order_by(ProductionRunEpisode.position)
    ).all())


def _live_series(db: Session, run_id: str) -> ProductionSeries | None:
    batch = db.scalars(
        select(ProductionRunBatch)
        .join(ProductionSeries, ProductionSeries.id == ProductionRunBatch.series_id)
        .where(
            ProductionRunBatch.run_id == run_id,
            ProductionSeries.status.in_([
                "QUEUED", "RUNNING", "PAUSE_REQUESTED", "PAUSED", "CANCEL_REQUESTED",
            ]),
        )
    ).first()
    return db.get(ProductionSeries, batch.series_id) if batch and batch.series_id else None


def _sync_batch_from_series(db: Session, batch: ProductionRunBatch) -> bool:
    """Read one batch's real state back from its series. Never guesses."""
    if not batch.series_id:
        return False
    series = db.get(ProductionSeries, batch.series_id)
    if series is None:
        return False
    changed = False
    if series.status == "COMPLETED":
        if batch.status != "PASSED":
            batch.status = "PASSED"
            batch.completed_at = series.finished_at or utcnow()
            batch.failure_code = None
            changed = True
    elif series.status in {"FAILED", "CANCELLED", "NEEDS_REVIEW"}:
        # A series that needs a human decision blocks its batch: the run must
        # surface that blocker instead of spinning on a batch that will never
        # advance by itself.
        if batch.status != "BLOCKED":
            batch.status = "BLOCKED"
            batch.failure_code = series.failure_code or f"SERIES_{series.status}"
            changed = True
    elif series.status == "QUEUED":
        # A recovered or abandoned series has no worker claim yet. Keep its
        # batch in the visible queue instead of leaving a stale RUNNING label
        # from its previous owner. The run and episode may remain active while
        # this batch waits for the single series worker.
        if batch.status != "QUEUED":
            batch.status = "QUEUED"
            batch.failure_code = None
            batch.completed_at = None
            changed = True
    elif series.status in {"RUNNING", "PAUSE_REQUESTED"}:
        if batch.status != "RUNNING":
            batch.status = "RUNNING"
            changed = True
    # ``PAUSED`` and ``CANCEL_REQUESTED`` are control states, not progress: the
    # batch keeps whatever it had, so a paused run does not look like work.
    return changed


def run_owned_passed_jobs(
    db: Session,
    run_id: str,
    episodes: list[ProductionRunEpisode] | None = None,
) -> dict[str, Job]:
    """Map ``shot_id`` to the passed job *this run's own series items* produced.

    The only jobs that may fill an episode of this run are the ones reachable
    from ``episode -> batch -> series -> item -> job``.  A newer passed job that
    no series item of this run owns (an unrelated take, a manual render, a later
    project job) is somebody else's product and is never selected here.
    """
    if episodes is None:
        episodes = _episode_rows(db, run_id)
    if not episodes:
        return {}
    episode_ids = [episode.episode_id for episode in episodes]
    rows = db.execute(
        select(ProductionRunBatch, ProductionSeriesItem)
        .join(ProductionSeriesItem,
              ProductionSeriesItem.series_id == ProductionRunBatch.series_id)
        .where(
            ProductionRunBatch.run_id == run_id,
            ProductionRunBatch.episode_id.in_(episode_ids),
            ProductionRunBatch.series_id.isnot(None),
        )
        .order_by(ProductionRunBatch.position, ProductionSeriesItem.position)
    ).all()
    shot_revisions = {
        shot.id: shot.revision
        for shot in db.scalars(
            select(Shot).where(
                Shot.id.in_({item.shot_id for _batch, item in rows} or {"-"})
            )
        ).all()
    }
    passed: dict[str, Job] = {}
    for _batch, item in rows:
        if not item.job_id or item.status != "PASSED":
            continue
        job = db.get(Job, item.job_id)
        if job is None or job.status != "PASSED" or job.stale or not job.artifact_id:
            continue
        if shot_revisions.get(item.shot_id) != job.shot_revision:
            continue
        # First item wins: with the ordered query it is the earliest batch that
        # produced this shot inside this run.
        passed.setdefault(item.shot_id, job)
    return passed


def episode_current_jobs(
    db: Session, run: ProductionRun, episode: ProductionRunEpisode
) -> dict[str, Job]:
    """The current take of each shot of one episode: the run-owned passed jobs
    overlaid with the explicit assembly selection (a chosen retake).

    This is the single fact the episode EDL, its content digest and the
    delivery gate all read, so a selected retake is assembled and burned with
    subtitles exactly like the original take — never a second, divergent
    verdict.  A chosen job must still be a real, current, passed take.
    """
    from shine.models import AppSetting

    passed = run_owned_passed_jobs(db, run.id, [episode])
    shot_rev = {
        shot.id: shot.revision
        for shot in db.scalars(
            select(Shot).where(Shot.id.in_(episode.shot_ids or ["-"]))
        ).all()
    }
    for batch in _batch_rows(db, run.id):
        if batch.episode_id != episode.episode_id or not batch.series_id:
            continue
        setting = db.get(AppSetting, f"assembly-selection:{batch.series_id}")
        if setting is None:
            continue
        for shot_id, job_id in (setting.value or {}).items():
            job = db.get(Job, job_id)
            if job is None or job.status != "PASSED" or job.stale or not job.artifact_id:
                continue
            if shot_rev.get(shot_id) != job.shot_revision:
                continue
            passed[shot_id] = job
    return passed


def _job_submission_settled(db: Session, job: Job) -> bool:
    """Whether a terminal job provably has no external request still awaiting a decision.

    Settled means the ledger closed the question, not that the shot passed:
    a terminal FAILED/CANCELLED job with no live lease whose latest
    reconciliation closed the uncertainty, or one that provably never reached
    a submission boundary (no external id, no durable attempt evidence of a
    submit, no persisted submit intent).  Anything else - an acknowledged
    attempt, a persisted intent, an external id with no reconciliation - keeps
    the job uncertain, exactly as before.
    """
    if job.status not in {"FAILED", "CANCELLED"}:
        return False
    if job.lease_owner or job.lease_expires_at:
        return False
    reconciliation = db.scalar(select(ExternalJobReconciliation).where(
        ExternalJobReconciliation.job_id == job.id,
    ).order_by(ExternalJobReconciliation.created_at.desc(),
               ExternalJobReconciliation.id.desc()).limit(1))
    if reconciliation is not None:
        # A lookup miss or an unavailable provider leaves the submission open.
        # The matching external ID stays on both records as historical evidence.
        return (
            reconciliation.provider_job_id == job.provider_job_id
            and reconciliation.result in {
                "abandoned", "NOT_SENT_PROVEN", "artifact_persisted",
                "completed", "completed_without_output", "failed",
            }
        )
    if job.provider_job_id:
        return False
    if db.scalar(select(JobAttempt.id).where(
        JobAttempt.job_id == job.id,
        or_(JobAttempt.provider_job_id.is_not(None),
            JobAttempt.submit_ack_at.is_not(None),
            JobAttempt.prompt_graph_sha256.is_not(None),
            JobAttempt.output_sha256.is_not(None)),
    ).limit(1)):
        return False
    if db.scalar(select(AuditEvent.id).where(
        AuditEvent.entity_type == "job",
        AuditEvent.entity_id == job.id,
        AuditEvent.event_type == "COMFY_SUBMIT_INTENT",
    ).limit(1)):
        return False
    return True


def _series_has_unreconciled_submission(db: Session, series: ProductionSeries) -> bool:
    """Whether an unfinished item still has a possible external H3 request."""
    items = db.scalars(select(ProductionSeriesItem).where(
        ProductionSeriesItem.series_id == series.id,
    )).all()
    for item in items:
        if item.status in {"PASSED", "CANCELLED"}:
            continue
        job = db.get(Job, item.job_id) if item.job_id else None
        if job is None:
            continue
        if job.status in INFLIGHT_JOB_STATUSES or job.lease_owner or job.lease_expires_at:
            return True
        # A settled failure is history: cancelling or resuming the remaining
        # work of this series neither replays nor rewrites it (2026-11-18 P3:
        # "any attempt at all" made a paused series permanently uncancelable).
        if job.status in {"FAILED", "CANCELLED"}:
            if _job_submission_settled(db, job):
                continue
            return True
        if job.provider_job_id or db.scalar(select(JobAttempt.id).where(JobAttempt.job_id == job.id).limit(1)):
            return True
        if db.scalar(select(AuditEvent.id).where(
            AuditEvent.project_id == series.project_id,
            AuditEvent.entity_type == "job",
            AuditEvent.entity_id == job.id,
            AuditEvent.event_type == "COMFY_SUBMIT_INTENT",
        ).limit(1)):
            return True
    return False


def _series_has_inflight_work(db: Session, series: ProductionSeries | None) -> bool:
    """Whether external work may still be in flight for this series.

    A terminal series is settled.  A running / pause-finishing / reconciling
    series owns live work by definition.  A cancel-requested series whose owner
    is still alive waits for that owner; once the owner is gone it is settled
    exactly when no submitted job remains. A NEEDS_REVIEW series with a live
    renderer or unreconciled submit stays blocked. If it never acquired a
    renderer and only has queued, attempt-free jobs, it is settled and its
    WAITING reservations can be retired as NOT_SENT_PROVEN on cancellation.
    """
    if series is None or series.status in {"COMPLETED", "FAILED", "CANCELLED"}:
        return False
    if series.status in {"RUNNING", "PAUSE_REQUESTED", "RECONCILING"}:
        return True
    if series.lease_id:
        lease = db.get(ResourceLease, series.lease_id)
        if lease is None or lease.status != "RELEASED":
            return True
    if series.renderer_identity and series.finalization_state != "RELEASED":
        return True
    if series.status == "CANCEL_REQUESTED":
        owner_alive = bool(
            series.worker_id
            and series.lease_expires_at is not None
            and series.lease_expires_at > utcnow()
        )
        if owner_alive:
            return True
        return _series_has_unreconciled_submission(db, series)
    if series.status == "NEEDS_REVIEW":
        if series.finalization_state not in {"NONE", "RELEASED"}:
            return True
        return _series_has_unreconciled_submission(db, series)
    return _series_has_unreconciled_submission(db, series)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def _create_series_for_batch(
    db: Session,
    run: ProductionRun,
    batch: ProductionRunBatch,
    *,
    settings,
) -> ProductionSeries:
    from shine.comfyops.production_series import create_series
    from shine.models import Project
    from shine.schemas import CreateJob, GenerationMode, OutputSpec, RenderProvider, ShotSpec

    package = db.get(DirectorPackageVersion, run.package_id)
    manifest = package.manifest if package else {}
    binding = manifest.get("binding") or {}
    policy = manifest.get("policy") or {}
    frozen_strategy = binding.get("strategy")
    pkg_provider = str(binding.get("provider") or "comfyui")
    frozen_runtime = binding.get("tela_runtime")
    if pkg_provider == "tela" and not frozen_runtime:
        # Director packages made before native graph hosting explicitly used
        # direct HTTP. Their future series must not enroll in Mie-Tela silently.
        from shine.tela.binding import frozen_h3_runtime, tela_machine_readiness

        frozen_runtime = frozen_h3_runtime(tela_machine_readiness(db, settings))
    profile = db.get(WorkflowProfile, binding.get("workflow_profile_id") or "")
    if profile is None and frozen_strategy is None:
        raise RunBlocked("WORKFLOW_PROFILE_MISSING")

    from shine.director.package import (
        frozen_package_tail_source_ids,
        frozen_shot_generation_for_package,
        package_has_frozen_shot_generations,
    )

    frozen_generation_by_shot: dict[str, dict[str, Any]] = {}
    if package is not None and package_has_frozen_shot_generations(package):
        for shot_id in batch.shot_ids:
            gen, is_legacy = frozen_shot_generation_for_package(db, package, shot_id)
            if gen is None and not is_legacy and frozen_strategy is not None:
                raise RunBlocked("SHOT_GENERATION_CONTRACT_MISSING", shot_id)
            if gen is not None:
                frozen_generation_by_shot[shot_id] = gen

    if frozen_strategy is not None:
        # Validate the frozen contract once more at dispatch: a strategy that
        # stopped being available on this machine must not silently start a
        # run under a substituted variant. For new packages with per-shot
        # frozen contracts, check each shot's projected effective_strategy.
        from shine.strategy import GenerationStrategy, strategy_blockers

        try:
            strategy_contract = GenerationStrategy.model_validate(frozen_strategy)
        except ValueError as exc:
            raise RunBlocked("STRATEGY_CONTRACT_INVALID") from exc
        if frozen_generation_by_shot:
            checked_shas: set[str] = set()
            for shot_id, gen in frozen_generation_by_shot.items():
                mode_res = gen.get("mode_resolution") or {}
                if isinstance(mode_res, dict) and mode_res.get("blocked_code"):
                    raise RunBlocked(str(mode_res["blocked_code"]), shot_id)
                raw_eff = gen.get("effective_strategy")
                if raw_eff is None:
                    raise RunBlocked("SHOT_GENERATION_CONTRACT_MISSING", shot_id)
                try:
                    eff_contract = GenerationStrategy.model_validate(raw_eff)
                except ValueError as exc:
                    raise RunBlocked("STRATEGY_CONTRACT_INVALID", shot_id) from exc
                eff_sha = eff_contract.strategy_sha256()
                if gen.get("effective_strategy_sha256") and eff_sha != gen.get("effective_strategy_sha256"):
                    raise RunBlocked("SHOT_GENERATION_CONTRACT_TAMPERED", shot_id)
                if eff_sha not in checked_shas:
                    checked_shas.add(eff_sha)
                    if pkg_provider == "tela":
                        from shine.strategy import render_backend_blockers

                        if render_backend_blockers(
                            "tela", eff_contract, db, settings,
                            shots_non_ref2va=[shot_id] if eff_contract.generation_mode != "Ref2VA" else None,
                            frozen_tela_runtime=frozen_runtime,
                        ):
                            raise RunBlocked("STRATEGY_BLOCKED_AT_DISPATCH", shot_id) from None
                    elif strategy_blockers(eff_contract, db, settings):
                        raise RunBlocked("STRATEGY_BLOCKED_AT_DISPATCH", shot_id) from None
        elif pkg_provider == "tela":
            from shine.strategy import render_backend_blockers

            if render_backend_blockers(
                "tela", strategy_contract, db, settings,
                shots_non_ref2va=["package"] if strategy_contract.generation_mode != "Ref2VA" else None,
                frozen_tela_runtime=frozen_runtime,
            ):
                raise RunBlocked("STRATEGY_BLOCKED_AT_DISPATCH") from None
        elif strategy_blockers(strategy_contract, db, settings):
            raise RunBlocked("STRATEGY_BLOCKED_AT_DISPATCH") from None
    project = db.get(Project, run.project_id)
    if project is None:
        raise RunBlocked("PROJECT_MISSING")

    shots = {shot.id: shot for shot in db.scalars(select(Shot).where(Shot.id.in_(batch.shot_ids))).all()}
    missing = [shot_id for shot_id in batch.shot_ids if shot_id not in shots]
    if missing:
        raise RunBlocked("BATCH_SHOT_MISSING", ",".join(missing)[:200])
    in_order = [shots[shot_id] for shot_id in batch.shot_ids]

    try:
        output = OutputSpec.model_validate(binding.get("output") or {}) if binding.get("output") else None
    except Exception as exc:
        raise RunBlocked("BATCH_OUTPUT_SPEC_INVALID", str(exc)[:200]) from None
    mode = None
    if binding.get("generation_mode"):
        try:
            mode = GenerationMode(binding["generation_mode"])
        except ValueError as exc:
            raise RunBlocked("BATCH_GENERATION_MODE_INVALID", str(binding["generation_mode"])) from exc

    body = CreateJob(
        shot_id=in_order[0].id,
        provider=RenderProvider.TELA if pkg_provider == "tela" else RenderProvider.COMFYUI,
        workflow_profile_id=profile.id if profile is not None else None,
        strategy=frozen_strategy,
        generation_mode=mode,
        output=output,
        self_review_scope="full",
        # The frozen package policy reaches every job of this series — the
        # project default must not quietly widen a run's repair budget.
        max_semantic_retries=_policy_retries(policy),
        auto_repair=bool(policy.get("auto_repair", True)),
    )
    # A batch that opens with a continuation cannot create its first job
    # here: the source media belongs to an earlier series or episode, and the
    # Worker - which owns the lease and the renderer - resolves it and
    # derives the reference outside the write transaction.
    defer_first = ShotSpec.model_validate(in_order[0].spec).continuity.mode.value != "cut"
    try:
        series, _job = create_series(
            db, project, in_order, body=body, settings=settings, offline=False,
            defer_first=defer_first,
            frozen_generation_by_shot=frozen_generation_by_shot or None,
            frozen_tela_runtime=frozen_runtime,
            frozen_tail_source_ids=frozen_package_tail_source_ids(db, package) if package else None,
        )
    except HTTPException as exc:
        from shine.h3.rulebook import summarize_rule_report

        rule_summary = summarize_rule_report(exc.detail)
        if rule_summary is not None:
            payload = dict(rule_summary)
            if not defer_first and in_order:
                payload["shot_id"] = in_order[0].id
            raise RunBlocked("BATCH_DISPATCH_REFUSED", rule_summary["message"][:400], payload=payload) from None
        if isinstance(exc.detail, dict):
            refusal_code = str(exc.detail.get("code") or "").strip()
            refusal_msg = str(exc.detail.get("message") or "").strip()
            payload = {
                key: value
                for key, value in (
                    ("code", refusal_code or None),
                    ("message", refusal_msg or None),
                    ("details", exc.detail.get("details")),
                    ("shot_id", exc.detail.get("shot_id")),
                )
                if value is not None
            }
            raise RunBlocked("BATCH_DISPATCH_REFUSED", (refusal_msg or refusal_code)[:400], payload=payload) from None
        raise RunBlocked("BATCH_DISPATCH_REFUSED", str(exc.detail or "")[:400]) from None
    return series


def _policy_retries(policy: dict[str, Any]) -> int:
    """The semantic-retry budget a frozen policy grants, normalised at freeze time."""
    try:
        return max(0, min(20, int(policy.get("max_repairs_per_shot", 2))))
    except (TypeError, ValueError):
        return 2


def _dispatch_next_batch(db: Session, run: ProductionRun, *, settings) -> ProductionRunBatch | None:
    """Create at most one series for the run's next dispatchable batch."""
    if _live_series(db, run.id) is not None:
        return None
    episodes = _episode_rows(db, run.id)
    batches = _batch_rows(db, run.id)
    by_episode: dict[str, list[ProductionRunBatch]] = {}
    for batch in batches:
        by_episode.setdefault(batch.episode_id, []).append(batch)

    package = db.get(DirectorPackageVersion, run.package_id)
    if package is None:
        raise RunBlocked("PACKAGE_MISSING")
    from shine.media.output_layout import output_root

    policy = package.manifest.get("policy") or {}
    limit = int(policy.get("batch_shot_limit", DEFAULT_BATCH_SHOT_LIMIT) or DEFAULT_BATCH_SHOT_LIMIT)
    # The production strategy is frozen with the package: a restart may not
    # regroup the shots of a run that is already under way.
    split_continuity = bool(policy.get("split_continuity", False))
    package_episode_rows = {row.episode_id: row for row in package_episodes(db, package.id)}

    for episode in episodes:
        if episode.status in {"DELIVERED", "BLOCKED"}:
            continue
        existing = by_episode.get(episode.episode_id, [])
        if any(batch.status == "BLOCKED" for batch in existing):
            # A blocked batch stops this episode; other episodes may continue.
            continue
        if any(batch.status in {"QUEUED", "RUNNING"} for batch in existing):
            return None
        source_episode = package_episode_rows.get(episode.episode_id)
        if source_episode is None:
            raise RunBlocked("EPISODE_NOT_IN_PACKAGE", episode.episode_id)
        planned = _batch_plan(source_episode, batch_shot_limit=limit, split_continuity=split_continuity)
        done_keys = {batch.batch_key for batch in existing}
        remaining = [row for row in planned if row["batch_key"] not in done_keys]
        if not remaining:
            continue
        plan = remaining[0]
        # Check the frozen environment and the shots being dispatched. The
        # existing series and delivery ledger own previously dispatched shots.
        readiness = package_readiness(
            db, package, asset_root=output_root(db, settings) if settings is not None else None,
            dispatch_shot_ids=set(plan["shot_ids"]),
        )
        if not readiness["startable"]:
            blocker = next((row for row in readiness["blockers"] if not row.get("dependency_only")),
                           {"code": "PACKAGE_NOT_STARTABLE"})
            for pending in episodes:
                if pending.status not in {"DELIVERED", "BLOCKED"}:
                    pending.status = "BLOCKED"
                    pending.blocker_code = blocker["code"]
            _event(db, run, "RUN_PACKAGE_NOT_STARTABLE",
                   blocker.get("message") or "冻结的拍摄方案已不可用，请重新确认拍摄方案。",
                   {"code": blocker["code"], "blocker": blocker})
            db.flush()
            return None
        batch = ProductionRunBatch(
            run_id=run.id,
            episode_row_id=episode.id,
            episode_id=episode.episode_id,
            batch_key=plan["batch_key"],
            position=plan["position"],
            input_digest=plan["input_digest"],
            shot_ids=plan["shot_ids"],
            status="PLANNED",
        )
        db.add(batch)
        db.flush()
        try:
            series = _create_series_for_batch(db, run, batch, settings=settings)
        except RunBlocked as exc:
            batch.status = "BLOCKED"
            batch.failure_code = exc.code
            episode.status = "BLOCKED"
            episode.blocker_code = exc.code
            event_message = f"{batch.batch_key} 无法开拍：{exc.code}"
            if exc.detail:
                event_message = f"{event_message}（{exc.detail}）"
            event_payload: dict[str, Any] = {"batch_key": batch.batch_key, "detail": exc.detail}
            if exc.payload:
                event_payload.update(exc.payload)
            _event(db, run, "BATCH_BLOCKED", event_message, event_payload)
            db.flush()
            return batch
        batch.series_id = series.id
        batch.status = "QUEUED"
        batch.dispatched_at = utcnow()
        episode.status = "PRODUCING"
        run.status = "RUNNING"
        run.started_at = run.started_at or utcnow()
        _event(db, run, "BATCH_DISPATCHED", f"{batch.batch_key} 已交给制作序列",
               {"batch_key": batch.batch_key, "series_id": series.id, "shots": len(batch.shot_ids)})
        db.flush()
        return batch
    return None


# ---------------------------------------------------------------------------
# Episode delivery hand-off
# ---------------------------------------------------------------------------


def _ensure_episode_delivery(
    db: Session,
    run: ProductionRun,
    episode: ProductionRunEpisode,
) -> tuple[str | None, bool]:
    """Create the per-episode delivery order once its *whole plan* really passed.

    The second element says whether this call *created* the order.  Finding an
    order that already exists is a check, not new work: an order that is
    already PENDING, ASSEMBLING or DELIVERED is reported back to the caller so
    the run keeps pointing at it, but it must never be counted as progress.
    Re-reporting the same pending order every beat is what made the assembly
    executor look permanently starved.
    """
    from shine.media.delivery_models import DeliveryOrder
    from shine.production.episode_delivery import episode_input_digest

    package = db.get(DirectorPackageVersion, run.package_id)
    if package is None:
        return None, False
    batches = [b for b in _batch_rows(db, run.id) if b.episode_id == episode.episode_id]

    # 1. The complete planned batch set must exist and have passed.  Batches
    #    that were never dispatched are unfinished work, not history.
    source = next((row for row in package_episodes(db, package.id)
                   if row.episode_id == episode.episode_id), None)
    if source is None:
        return None, False
    policy = package.manifest.get("policy") or {}
    limit = int(policy.get("batch_shot_limit", DEFAULT_BATCH_SHOT_LIMIT) or DEFAULT_BATCH_SHOT_LIMIT)
    split_continuity = bool(policy.get("split_continuity", False))
    planned_keys = {
        row["batch_key"]
        for row in _batch_plan(source, batch_shot_limit=limit, split_continuity=split_continuity)
    }
    existing_keys = {batch.batch_key for batch in batches}
    if (planned_keys - existing_keys) or any(batch.status != "PASSED" for batch in batches):
        return None, False

    # 2. Every shot must have a current passed take (run-owned, or an explicitly
    #    selected retake).  An unrelated passed job never completes this run.
    passed = episode_current_jobs(db, run, episode)
    missing = [shot_id for shot_id in episode.shot_ids if shot_id not in passed]
    if missing:
        return None, False
    # 2b. The upscale stage runs between "all H3 shots passed" and "this
    #     episode may be assembled".  Items are created once, idempotently,
    #     and the delivery order waits until every item passes; a failed or
    #     unverified upscale blocks the episode instead of silently delivering
    #     the un-upscaled clip as the final one.
    from shine.comfyops.relay_stage import (
        enqueue_relay_items_for_episode,
        episode_relay_gate,
        run_upscale_enabled,
    )

    if run_upscale_enabled(package.manifest if package else None):
        enqueue_relay_items_for_episode(db, run, episode, passed)
        gate = episode_relay_gate(db, run.id, episode, passed)
        if not gate["ready"]:
            if gate["status"] == "BLOCKED":
                code = str(gate.get("code") or "RELAY_UPSCALE_FAILED")
                if episode.status != "BLOCKED" or episode.blocker_code != code:
                    episode.status = "BLOCKED"
                    episode.blocker_code = code
                    _event(db, run, "EPISODE_UPSCALE_BLOCKED",
                           f"{episode.title or episode.episode_id} 2X 高清超分未通过：{code}",
                           {"episode_id": episode.episode_id, "code": code, "shot_id": gate.get("shot_id")})
            return None, False
    digest = episode_input_digest(db, run, episode, batches)
    existing = db.scalars(
        select(DeliveryOrder).where(
            DeliveryOrder.scope_kind == "episode",
            DeliveryOrder.scope_id == episode.id,
        )
    ).all()
    for order in existing:
        if order.status == "ASSEMBLING":
            # A running assembly is never cancelled mid-file; a revision waits
            # for it and becomes the next version afterwards.
            episode.delivery_order_id = order.id
            return order.id, False
        if order.status == "PENDING":
            if order.input_digest == digest:
                episode.delivery_order_id = order.id
                return order.id, False
            # Queued for an earlier contract and not started: supersede it.
            order.status = "CANCELLED"
            order.failure_code = "POST_CONTRACT_REVISED"
            order.state_version += 1
            continue
        if order.status == "DELIVERED" and order.input_digest == digest:
            episode.delivery_order_id = order.id
            return order.id, False
    contract = episode.post_contract or {}
    order = DeliveryOrder(
        project_id=run.project_id,
        series_id=None,
        scope_kind="episode",
        scope_id=episode.id,
        origin="run_episode",
        version=max((row.version for row in existing), default=0) + 1,
        status="PENDING",
        input_digest=digest,
        shots_digest=digest,
        subtitle_revision=contract.get("subtitle_revision"),
        subtitle_sha256=contract.get("subtitle_sha256"),
    )
    db.add(order)
    db.flush()
    episode.delivery_order_id = order.id
    episode.status = "DELIVERING"
    _event(db, run, "EPISODE_DELIVERY_QUEUED", f"{episode.title or episode.episode_id} 开始逐集装配",
           {"episode_id": episode.episode_id, "order_id": order.id})
    return order.id, True


def _sync_episode_delivery(db: Session, run: ProductionRun, episode: ProductionRunEpisode) -> bool:
    from shine.media.delivery_models import DeliveryOrder

    if not episode.delivery_order_id:
        return False
    order = db.get(DeliveryOrder, episode.delivery_order_id)
    if order is None:
        return False
    changed = False
    if order.status == "DELIVERED" and order.artifact_id:
        artifact = db.get(MediaArtifact, order.artifact_id)
        if episode.status != "DELIVERED":
            episode.status = "DELIVERED"
            episode.delivered_artifact_id = order.artifact_id
            episode.delivered_sha256 = artifact.sha256 if artifact else None
            episode.actual_seconds = float((artifact.provenance or {}).get("duration_s") or 0.0) if artifact else None
            episode.delivered_at = order.delivered_at or utcnow()
            episode.blocker_code = None
            changed = True
    elif order.status in {"FAILED", "BLOCKED"} and episode.status != "BLOCKED":
        episode.status = "BLOCKED"
        episode.blocker_code = order.failure_code or "EPISODE_DELIVERY_FAILED"
        changed = True
    return changed


def _unblock_resolved_episodes(db: Session, run: ProductionRun) -> int:
    """Re-open episodes whose batches no longer block them.

    A blocker that a reconciliation resolved (a series that later completed, an
    operator decision) must not leave its episode blocked forever; the normal
    advance flow re-derives delivery from the real rows.
    """
    batches = _batch_rows(db, run.id)
    changed = 0
    for episode in _episode_rows(db, run.id):
        if episode.status != "BLOCKED":
            continue
        episode_batches = [batch for batch in batches if batch.episode_id == episode.episode_id]
        if not episode_batches:
            continue
        if any(batch.status == "BLOCKED" for batch in episode_batches):
            continue
        episode.status = "PRODUCING"
        episode.blocker_code = None
        changed += 1
    return changed


# ---------------------------------------------------------------------------
# Advance
# ---------------------------------------------------------------------------


def _claim_run(db: Session, run: ProductionRun, worker_id: str) -> bool:
    """Take or renew the run's advance ownership with a conditional UPDATE.

    The run claim only grants the right to *plan* work.  It never substitutes
    for the renderer lease: two claims may never produce two submissions because
    series creation itself is guarded by the existing live-shot checks.
    """
    now = utcnow()
    result = db.execute(
        update(ProductionRun)
        .where(
            ProductionRun.id == run.id,
            ProductionRun.state_version == run.state_version,
            or_(
                ProductionRun.claim_owner.is_(None),
                ProductionRun.claim_owner == worker_id,
                ProductionRun.claim_expires_at.is_(None),
                ProductionRun.claim_expires_at <= now,
            ),
        )
        .values(
            claim_owner=worker_id,
            claim_expires_at=now + timedelta(seconds=RUN_LEASE_SECONDS),
            heartbeat_at=now,
            state_version=ProductionRun.state_version + 1,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _fenced_pause(db: Session, run: ProductionRun, reason: str) -> bool:
    """Pause the run through a conditional UPDATE; a stale object can never win.

    The budget and storage guards run *before* the claim, on whatever run object
    the caller handed in — which may be arbitrarily old.  Only a conditional
    update against the row's current version may change the state, so a session
    that still remembers a live run cannot revive one that was cancelled or
    completed meanwhile.
    """
    result = db.execute(
        update(ProductionRun)
        .where(
            ProductionRun.id == run.id,
            ProductionRun.state_version == run.state_version,
            ProductionRun.status.in_(["QUEUED", "RUNNING"]),
        )
        .values(
            status="PAUSED",
            control_reason=reason,
            claim_owner=None,
            claim_expires_at=None,
            state_version=ProductionRun.state_version + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        # Somebody else already decided this run.  Discard every pending
        # change the stale object may carry and leave the decision alone.
        db.rollback()
        return False
    _pause_child_series(db, run.id, reason)
    _event(db, run, "RUN_PAUSED", _pause_message(reason))
    db.flush()
    return True


def _pause_message(reason: str) -> str:
    if reason == "BUDGET_EXHAUSTED":
        return "生产预算已用尽，等待人工确认是否继续"
    if reason == "STORAGE_LOW":
        return "磁盘空间低于预留，暂停新提交"
    return "运行暂停：不再安排新的片段，当前片段等待安全落盘"


def _pause_child_series(db: Session, run_id: str, reason: str) -> bool:
    """Propagate a run-level pause into the child series.

    A queued series has nothing in flight and pauses immediately.  A running
    series owns external work and only *requests* the pause; its worker moves it
    to PAUSED once the current shot reached a safe boundary.  Returns whether
    any child still has work in flight.
    """
    live = False
    for batch in _batch_rows(db, run_id):
        if not batch.series_id:
            continue
        series = db.get(ProductionSeries, batch.series_id)
        if series is None or series.status in {"COMPLETED", "FAILED", "CANCELLED", "NEEDS_REVIEW"}:
            continue
        if series.status in {"RUNNING", "PAUSE_REQUESTED"}:
            if series.status != "PAUSE_REQUESTED":
                series.state_version += 1
            series.status = "PAUSE_REQUESTED"
            series.control_reason = series.control_reason or reason
            live = True
        elif series.status == "QUEUED":
            series.status = "PAUSED"
            series.control_reason = reason
            series.state_version += 1
        elif series.status == "PAUSED":
            series.control_reason = series.control_reason or reason
    return live


def _has_inflight_series(db: Session, run_id: str) -> bool:
    """Whether any child series of ``run_id`` still owns inflight external work."""
    return any(
        _series_has_inflight_work(db, db.get(ProductionSeries, batch.series_id))
        for batch in _batch_rows(db, run_id) if batch.series_id
    )


def _finalize_pause(db: Session, run: ProductionRun, *, actor: str = "user") -> None:
    """Complete a pause once every child series has settled at a safe boundary."""
    episodes = _episode_rows(db, run.id)
    batches = _batch_rows(db, run.id)
    delivered = [episode for episode in episodes if episode.status == "DELIVERED"]
    blocked_batches = [batch for batch in batches if batch.status == "BLOCKED"]
    run.blocker_count = len(blocked_batches)
    run.counters = {
        **dict(run.counters or {}),
        "required_episode_count": len(episodes),
        "delivered_episode_count": len(delivered),
        "batch_count": len(batches),
        "passed_batch_count": len([batch for batch in batches if batch.status == "PASSED"]),
        "delivered_seconds": round(sum(episode.actual_seconds or 0.0 for episode in delivered), 3),
    }
    _control(run, "PAUSED", run.control_reason or "USER_PAUSED")
    run.claim_owner = None
    run.claim_expires_at = None
    _event(db, run, "RUN_PAUSED", "用户暂停：已到安全边界，受管资源已释放")
    db.flush()


def _finalize_cancel(db: Session, run: ProductionRun, *, actor: str = "user") -> None:
    """Complete a cancellation whose external work has settled."""
    from shine.comfyops.production_series import cancel_series_in_session
    from shine.media.delivery_models import DeliveryOrder

    for batch in _batch_rows(db, run.id):
        if not batch.series_id:
            continue
        series = db.get(ProductionSeries, batch.series_id)
        if series is None:
            continue
        if _series_has_inflight_work(db, series):
            return  # not settled yet; a later beat finalises
        if series.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
            cancel_series_in_session(db, series.id, reason="RUN_CANCELLED", actor=actor)
    for episode in _episode_rows(db, run.id):
        if not episode.delivery_order_id:
            continue
        order = db.get(DeliveryOrder, episode.delivery_order_id)
        if order is not None and order.status == "PENDING":
            order.status = "CANCELLED"
            order.failure_code = "RUN_CANCELLED"
            order.state_version += 1
    run.status = "CANCELLED"
    run.control_reason = run.control_reason or "USER_CANCELLED"
    run.finished_at = utcnow()
    run.claim_owner = None
    run.claim_expires_at = None
    _event(db, run, "RUN_CANCELLED", "取消收尾完成：已产出数据全部保留")
    db.flush()
    from shine.services import add_audit

    add_audit(db, actor, "PRODUCTION_RUN_CANCELLED", "production_run", run.id,
              {"delivered_episodes": (run.counters or {}).get("delivered_episode_count", 0)},
              project_id=run.project_id)


def advance_run(
    db: Session,
    run: ProductionRun,
    *,
    worker_id: str,
    settings,
) -> dict[str, Any]:
    """One bounded advance step.  Safe to call repeatedly and concurrently."""
    if run.status not in ADVANCEABLE_RUN_STATUSES:
        return {"run_id": run.id, "status": run.status, "action": "skipped"}

    if run.status == "PAUSE_REQUESTED":
        # The pause is waiting for active child series to reach a safe shot
        # boundary and release their renderer.  This beat only reconciles; it
        # never dispatches new work.  While external work is still settling it
        # reports ``pause_reconciling`` so the Worker tick proceeds to the
        # series executor in the same beat instead of starving it.
        if not _claim_run(db, run, worker_id):
            return {"run_id": run.id, "status": run.status, "action": "claimed_elsewhere"}
        db.refresh(run)
        changed = False
        for batch in _batch_rows(db, run.id):
            if _sync_batch_from_series(db, batch):
                changed = True
        if not _has_inflight_series(db, run.id):
            _finalize_pause(db, run, actor=worker_id)
            return {"run_id": run.id, "status": run.status, "action": "paused"}
        if changed:
            run.state_version += 1
        db.flush()
        return {"run_id": run.id, "status": run.status, "action": "pause_reconciling"}

    if run.status == "CANCEL_REQUESTED":
        # The cancellation is waiting for its external work to settle.  This
        # beat only reconciles; it never starts anything new.
        if not _claim_run(db, run, worker_id):
            return {"run_id": run.id, "status": run.status, "action": "claimed_elsewhere"}
        db.refresh(run)
        for batch in _batch_rows(db, run.id):
            _sync_batch_from_series(db, batch)
        if not _has_inflight_series(db, run.id):
            _finalize_cancel(db, run, actor=worker_id)
            return {"run_id": run.id, "status": run.status, "action": "cancelled"}
        db.flush()
        return {"run_id": run.id, "status": run.status, "action": "cancel_reconciling"}

    budget = run.budget or {}
    if run.started_at and budget.get("max_wall_seconds"):
        elapsed = (utcnow() - run.started_at).total_seconds()
        if elapsed > float(budget["max_wall_seconds"]):
            if not _fenced_pause(db, run, "BUDGET_EXHAUSTED"):
                return {"run_id": run.id, "status": db.get(ProductionRun, run.id).status
                        if db.get(ProductionRun, run.id) else "GONE", "action": "skipped_stale"}
            return {"run_id": run.id, "status": "PAUSED", "action": "paused"}

    min_free = float(budget.get("min_free_gb") or 0)
    if min_free:
        from shine.comfyops.storage import disk_info
        from shine.media.output_layout import output_root

        try:
            free_gb = float(disk_info(output_root(db, settings)).get("free_gb") or 0)
        except OSError:
            free_gb = None
        if free_gb is not None and free_gb < min_free:
            if not _fenced_pause(db, run, "STORAGE_LOW"):
                return {"run_id": run.id, "status": db.get(ProductionRun, run.id).status
                        if db.get(ProductionRun, run.id) else "GONE", "action": "skipped_stale"}
            return {"run_id": run.id, "status": "PAUSED", "action": "paused"}

    if not _claim_run(db, run, worker_id):
        return {"run_id": run.id, "status": run.status, "action": "claimed_elsewhere"}
    # The claim bumped state_version in SQL; re-read it so the ORM writes below
    # extend the claimed version instead of clobbering a newer one.
    db.refresh(run)

    status_before = run.status
    actions: list[str] = []
    observations: list[str] = []
    for batch in _batch_rows(db, run.id):
        if _sync_batch_from_series(db, batch):
            actions.append("batch_sync")

    # A batch that its own series could not finish blocks *its* episode, and
    # only that episode: every other episode keeps running.  A blocked batch is
    # never retried automatically — the operator decides.
    batches = _batch_rows(db, run.id)
    for batch in batches:
        if batch.status != "BLOCKED":
            continue
        episode = db.get(ProductionRunEpisode, batch.episode_row_id)
        if episode is not None and episode.status not in {"DELIVERED", "BLOCKED"}:
            episode.status = "BLOCKED"
            episode.blocker_code = batch.failure_code or "BATCH_BLOCKED"
            actions.append("episode_blocked")
    if _unblock_resolved_episodes(db, run):
        actions.append("episode_unblocked")

    episodes = _episode_rows(db, run.id)
    for episode in episodes:
        if _sync_episode_delivery(db, run, episode):
            actions.append("episode_delivery")

    for episode in episodes:
        if episode.status in {"PLANNED", "PRODUCING", "DELIVERING"}:
            order_id, created = _ensure_episode_delivery(db, run, episode)
            if created:
                actions.append("episode_queued")
            elif order_id:
                # An order that already exists is a *check*, not new work.  The
                # assembly executor still owns it, so re-reporting it here would
                # make every beat look like progress and starve that executor.
                observations.append("episode_delivery_pending")

    dispatched = _dispatch_next_batch(db, run, settings=settings)
    if dispatched is not None:
        actions.append("batch_dispatched")

    episodes = _episode_rows(db, run.id)
    batches = _batch_rows(db, run.id)
    delivered = [episode for episode in episodes if episode.status == "DELIVERED"]
    blocked_episodes = [episode for episode in episodes if episode.status == "BLOCKED"]
    blocked_batches = [batch for batch in batches if batch.status == "BLOCKED"]
    run.blocker_count = len(blocked_batches)
    run.counters = {
        **dict(run.counters or {}),
        "required_episode_count": len(episodes),
        "delivered_episode_count": len(delivered),
        "batch_count": len(batches),
        "passed_batch_count": len([batch for batch in batches if batch.status == "PASSED"]),
        "delivered_seconds": round(sum(episode.actual_seconds or 0.0 for episode in delivered), 3),
    }

    unfinished = [episode for episode in episodes if episode.status not in {"DELIVERED", "BLOCKED"}]
    if not unfinished and not blocked_episodes:
        run.status = "COMPLETED"
        run.finished_at = utcnow()
        run.claim_owner = None
        run.claim_expires_at = None
        _event(db, run, "RUN_COMPLETED",
               f"全部 {len(episodes)} 集已交付；艺术验收状态另计")
    elif not unfinished and blocked_episodes:
        run.status = "NEEDS_REVIEW"
        run.control_reason = blocked_episodes[0].blocker_code or "EPISODE_BLOCKED"
        _event(db, run, "RUN_NEEDS_REVIEW",
               f"{len(blocked_episodes)} 集有未解决阻塞，其余可运行部分已推进完毕")
    else:
        run.status = "RUNNING"
    # Real progress only: a beat that changed nothing must not move the
    # progress clock, or waiting would look like work.
    progressed = bool(actions) or run.status != status_before
    if progressed:
        run.last_progress_at = utcnow()
    run.state_version += 1
    db.flush()
    # "checked" is not "advanced".  A beat that only inspected the run and
    # found nothing to do must hand the turn to the Worker's other
    # executors, or the run's own series and its episode assemblies never
    # get a chance to run.
    return {
        "run_id": run.id,
        "status": run.status,
        "action": "advanced" if progressed else "waiting",
        "changes": sorted(set(actions)),
        "observed": sorted(set(observations)),
    }


class RunAdvanceSummary:
    """What one scheduler beat did with the whole-film run layer.

    ``checked`` counts the runs that were inspected; ``progressed`` counts only
    the ones whose durable state really changed.  The Worker decides whether
    the run layer has earned the tick from the second number: a run that only
    looked at its own state must not keep the series, the episode assembly or
    the ordinary queue from running.
    """

    __slots__ = ("checked", "progressed", "dispatched", "queued")

    def __init__(self, checked: int = 0, progressed: int = 0,
                 dispatched: int = 0, queued: int = 0) -> None:
        self.checked = checked
        self.progressed = progressed
        self.dispatched = dispatched
        self.queued = queued

    def __bool__(self) -> bool:
        return bool(self.progressed)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (f"RunAdvanceSummary(checked={self.checked}, progressed={self.progressed}, "
                f"dispatched={self.dispatched}, queued={self.queued})")


def advance_runs(session_factory, *, worker_id: str, settings, limit: int = 1) -> RunAdvanceSummary:
    """Drive at most ``limit`` runnable runs in one scheduler beat."""
    with session_factory() as db:
        candidates = db.execute(
            select(ProductionRun.id)
            .where(ProductionRun.status.in_(ADVANCEABLE_RUN_STATUSES))
            # Fairness: the run that was advanced longest ago goes first, so a
            # run with a long queue cannot starve the other runs.  ``updated_at``
            # moves on every advance because the run's own state version
            # changes, which makes this a true rotation rather than a
            # first-come-first-served queue that always picks the same row.
            .order_by(ProductionRun.updated_at.asc(), ProductionRun.created_at.asc())
            .limit(max(1, limit))
        ).all()
    checked = 0
    progressed = 0
    dispatched = 0
    queued = 0
    for (run_id,) in candidates:
        try:
            with session_factory.begin() as db:
                run = db.get(ProductionRun, run_id)
                if run is None:
                    continue
                result = advance_run(db, run, worker_id=worker_id, settings=settings)
            checked += 1
            changes = set(result.get("changes") or ())
            dispatched += 1 if "batch_dispatched" in changes else 0
            queued += 1 if "episode_queued" in changes else 0
            if result.get("action") in {"advanced", "paused", "cancelled", "cancel_reconciling"}:
                progressed += 1
        except Exception as exc:  # noqa: BLE001 - one bad run must not stop the loop
            logger.warning("production_run_advance_failed run_id=%s error=%s", run_id, type(exc).__name__)
    return RunAdvanceSummary(checked=checked, progressed=progressed,
                              dispatched=dispatched, queued=queued)


# ---------------------------------------------------------------------------
# Control
# ---------------------------------------------------------------------------


def _control(run: ProductionRun, status: str, reason: str | None) -> None:
    run.status = status
    run.control_reason = reason
    run.state_version += 1


def pause_run(session_factory, run_id: str, *, worker_id: str = "user", expected_version: int | None = None) -> str:
    with session_factory.begin() as db:
        run = db.get(ProductionRun, run_id)
        if run is None:
            return "GONE"
        if expected_version is not None and run.state_version != expected_version:
            return "STATE_VERSION_CONFLICT"
        if run.status in {"COMPLETED", "CANCELLED", "FAILED"}:
            return run.status
        if run.status in {"PAUSED", "PAUSE_REQUESTED"}:
            return run.status
        live = _pause_child_series(db, run.id, "USER_PAUSED")
        status = "PAUSE_REQUESTED" if live else "PAUSED"
        _control(run, status, "USER_PAUSED")
        _event(db, run, "RUN_PAUSED",
               "用户暂停：不再安排新的片段，当前片段等待安全落盘" if status == "PAUSE_REQUESTED"
               else "用户暂停：已到安全边界")
        db.flush()
        return run.status


def _settle_superseded_pre_submit_series(
    db: Session,
    project_id: str,
    *,
    current_run_id: str | None = None,
    actor: str = "user",
) -> int:
    """Cancel unsubmitted pre-submit series belonging to superseded NEEDS_REVIEW runs.

    Any series with live or unreconciled external work is left untouched so a
    later run still honors its shot lock until reconciled.
    """
    from shine.comfyops.production_series import cancel_series_in_session

    prior_runs = list(db.scalars(
        select(ProductionRun).where(
            ProductionRun.project_id == project_id,
            ProductionRun.status == "NEEDS_REVIEW",
        )
    ).all())
    settled = 0
    for prior in prior_runs:
        if current_run_id and prior.id == current_run_id:
            continue
        prior_settled = 0
        for batch in _batch_rows(db, prior.id):
            if not batch.series_id:
                continue
            series = db.get(ProductionSeries, batch.series_id)
            if series is None or series.status in {"COMPLETED", "FAILED", "CANCELLED"}:
                continue
            if _series_has_inflight_work(db, series):
                continue
            cancel_series_in_session(db, series.id, reason="RUN_SUPERSEDED", actor=actor)
            _sync_batch_from_series(db, batch)
            prior_settled += 1
        if prior_settled:
            _event(db, prior, "RUN_SUPERSEDED",
                   f"新的一轮制作已接管：清理 {prior_settled} 个未开拍序列的排队占用",
                   {"settled_series": prior_settled, "superseded_by_run_id": current_run_id})
            settled += prior_settled
    if settled:
        db.flush()
    return settled


def _reference_limit_recorded(series: ProductionSeries) -> bool:
    code = series.failure_code or ""
    return code in {"H3_REFERENCE_LIMIT", "CONTINUITY_REFERENCE_LIMIT_EXCEEDED"} or (
        code.startswith("SERIES_ITEM_JOB_BLOCKED:")
        and ("H3_REFERENCE_LIMIT" in code or "CONTINUITY_REFERENCE_LIMIT_EXCEEDED" in code)
    )


def _reference_capacity_issue(
    db: Session, item: ProductionSeriesItem, shot: Shot, *, mode: ContinuityMode | None = None,
) -> PromptCompilationError | SceneAnglePlateError | None:
    from shine.media.output_layout import configured_output_root
    from shine.services import validate_shot_reference_capacity

    spec = ShotSpec.model_validate(shot.spec)
    if mode is not None:
        spec = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={"mode": mode})})
    preceding = None
    if spec.continuity.mode == ContinuityMode.SAME_SCENE_CUT:
        preceding = db.scalar(select(ProductionSeriesItem.shot_id).where(
            ProductionSeriesItem.series_id == item.series_id,
            ProductionSeriesItem.position == item.position - 1,
        ))
    try:
        validate_shot_reference_capacity(
            db, shot, spec=spec, asset_root=configured_output_root(db, None), preceding_shot_id=preceding,
        )
    except (PromptCompilationError, SceneAnglePlateError) as exc:
        return exc
    return None


def _cut_fits_after_reference_limit(db, item, shot, issue) -> bool:
    return (
        isinstance(issue, PromptCompilationError)
        and ShotSpec.model_validate(shot.spec).continuity.mode == ContinuityMode.LAST_FRAME
        and _reference_capacity_issue(db, item, shot, mode=ContinuityMode.CUT) is None
    )


def _remove_picture_for_resume(db: Session, item: ProductionSeriesItem, shot: Shot, *,
                               asset_id: str, actor: str) -> None:
    from shine.schemas import ShotBindingInput
    from shine.services import reference_limit_message, require_project, revise_shot_record

    links = list(shot.bindings)
    if not any(link.asset_id == asset_id and link.use_as == "picture" for link in links):
        raise HTTPException(409, detail={
            "code": "RUN_REFERENCE_NOT_BOUND",
            "message": "所选参考图当前没有绑在这一镜。请重新选择要移除的参考图。",
        })
    spec = ShotSpec.model_validate(shot.spec)
    required_asset_ids = [ref for ref in spec.required_asset_ids if ref != asset_id]
    revise_shot_record(
        db, require_project(db, shot.project_id), shot, actor=actor,
        spec=spec.model_copy(update={"required_asset_ids": required_asset_ids}),
        bindings=[ShotBindingInput(asset_id=link.asset_id, use_as=link.use_as, role=link.role,
                                   frame_role=link.frame_role, ordinal=link.ordinal)
                  for link in links if link.asset_id != asset_id],
    )
    issue = _reference_capacity_issue(db, item, shot)
    if issue is not None:
        message = (reference_limit_message(issue, spec.continuity.mode)
                   if isinstance(issue, PromptCompilationError) else issue.message)
        raise HTTPException(409, detail={
            "code": issue.code,
            "message": f"移除这张参考图后仍无法接拍。{message} 本次移除已撤销。",
        })


def _resume_safe_pre_submit_series(
    db: Session, run: ProductionRun, *, actor: str, cut_shot_id: str | None = None,
    remove_reference: tuple[str, str] | None = None,
) -> int:
    """Reopen only run series whose failed item is proven not to have reached H3.

    This is intentionally narrower than retrying a failed render. A workflow
    slot rejection before graph preparation can be replaced only after the
    current shot bindings now fit the run's frozen profile. A series that
    could not obtain the shared GPU lease can continue only when its first
    queued job has no attempt. Any graph hash, provider id, acknowledgement,
    artifact, active lease, or unknown failure keeps the blocker intact.
    """
    from shine.comfy.client import ComfyError
    from shine.comfy.provider import collect_unbound_transfer_families, validate_reference_slots
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.ownership import shot_ownership
    from shine.models import Asset
    from shine.services import add_audit, apply_shot_continuity, manifest_from_shot_bindings

    recovered = 0
    _settle_superseded_pre_submit_series(
        db, run.project_id, current_run_id=run.id, actor=actor,
    )
    package = db.get(DirectorPackageVersion, run.package_id)
    # This path repairs a submission that was *proven never sent*.  It must not
    # be gated by the package's new-run readiness: a corrected binding is
    # exactly the drift that makes a fresh run refuse to start, while the
    # recovery only replaces an unsubmitted request.  The scope and the frozen
    # execution identity are still enforced below by ``current_bindings_are_safe``
    # and by the package's own confirmation.
    if package is None or package.stale or package.status != "CONFIRMED":
        return 0
    pinned_shots = {
        shot.get("shot_id"): shot
        for episode in package_episodes(db, package.id)
        for shot in episode_manifest(episode).get("shots", [])
    }
    binding_pin = (package.manifest or {}).get("binding") or {}

    # A superseded request was explicitly proven unsent when its immutable
    # snapshot was preserved. Its old scheduler reservation must not retain a
    # place ahead of the replacement forever; WAITING means it never owned the
    # renderer, so reconciling this reservation has no external side effect.
    superseded_events = db.scalars(select(AuditEvent).where(
        AuditEvent.project_id == run.project_id,
        AuditEvent.event_type == "RUN_JOB_SUPERSEDED_PRE_SUBMIT",
    )).all()
    for event in superseded_events:
        proof = event.payload if isinstance(event.payload, dict) else {}
        if proof.get("external_submission") != "NOT_SENT_PROVEN" or proof.get("attempt_count") != 0:
            continue
        job = db.get(Job, event.entity_id)
        if (job is None or job.project_id != run.project_id or not job.stale
                or job.status != "NEEDS_REVIEW" or job.failure_code != "RUN_BINDINGS_REVISED_BEFORE_SUBMIT"
                or job.provider_job_id or job.artifact_id
                or db.scalar(select(JobAttempt.id).where(JobAttempt.job_id == job.id).limit(1))):
            continue
        lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job.id))
        if lease is None or lease.status != "WAITING":
            continue
        lease.status = "RELEASED"
        lease.expires_at = utcnow()
        add_audit(
            db, actor, "RESOURCE_LEASE_RELEASED_PRE_SUBMIT", "resource_lease", lease.id,
            {"owner_job_id": job.id, "external_submission": "NOT_SENT_PROVEN",
             "basis_event_id": event.id},
            project_id=run.project_id,
        )

    def current_bindings_are_safe(shot: Shot, profile: WorkflowProfile | None, manifest,
                                  *, series: ProductionSeries | None = None) -> bool:
        """Allow slot recategorization only for the same pinned, locked masters."""
        if profile is not None:
            if (profile.mode != binding_pin.get("mode")
                    or (profile.parameter_map or {}) != (binding_pin.get("parameter_map") or {})
                    or (profile.media_transfers or {}) != (binding_pin.get("media_transfers") or {})):
                return False
        elif series is not None and series.generation_strategy is not None:
            if binding_pin.get("strategy_sha256"):
                from shine.strategy import GenerationStrategy, strategy_blockers

                try:
                    contract = GenerationStrategy.model_validate(series.generation_strategy)
                except ValueError:
                    return False
                if contract.strategy_sha256() != binding_pin.get("strategy_sha256"):
                    return False
                pinned_shot_entry = pinned_shots.get(shot.id) or {}
                pinned_gen = pinned_shot_entry.get("generation") if isinstance(pinned_shot_entry, dict) else None
                check_contract = contract
                if isinstance(pinned_gen, dict) and pinned_gen.get("effective_strategy") is not None:
                    try:
                        check_contract = GenerationStrategy.model_validate(pinned_gen["effective_strategy"])
                    except ValueError:
                        return False
                if strategy_blockers(check_contract, db):
                    return False
        else:
            return False
        pinned_shot = pinned_shots.get(shot.id)
        pinned_bindings = {
            str(row.get("asset_id")): row for row in (pinned_shot or {}).get("bindings", [])
        }
        # The package freezes saved shot bindings, not the projected H3 slots.
        # That projection omits off-screen people/props and may expand scene views.
        # Identity compares the same saved masters; only slot checks use the projection.
        current_assets = {row.asset_id: db.get(Asset, row.asset_id) for row in shot.bindings}
        if not pinned_bindings or set(pinned_bindings) != set(current_assets) or any(
            asset is None or asset.project_id != shot.project_id or not asset.approved or not asset.locked
            or asset.sha256 != pinned_bindings[asset_id].get("sha256")
            for asset_id, asset in current_assets.items()
        ):
            return False
        if profile is not None:
            try:
                validate_reference_slots(profile.parameter_map, manifest)
            except (ComfyError, HTTPException, ValueError):
                return False
            # An unbound declared transfer family is a warning now, not a refusal:
            # the unused loader is pruned and the shot still renders.
            collect_unbound_transfer_families(profile.media_transfers or {}, manifest, current_assets)
        return True

    edited_shot_id = remove_reference[0] if remove_reference is not None else cut_shot_id
    for batch in _batch_rows(db, run.id):
        if edited_shot_id is not None and (not batch.series_id or edited_shot_id not in batch.shot_ids):
            continue
        if batch.status == "BLOCKED" and not batch.series_id and batch.failure_code == "BATCH_DISPATCH_REFUSED":
            if shot_ownership(db, run.project_id, list(batch.shot_ids or [])):
                continue
            episode = db.get(ProductionRunEpisode, batch.episode_row_id)
            batch_key = batch.batch_key
            episode_id = batch.episode_id
            db.delete(batch)
            db.flush()
            remaining_batches = [
                row for row in _batch_rows(db, run.id) if row.episode_id == episode_id
            ]
            if episode is not None and episode.status == "BLOCKED" and not any(
                row.status == "BLOCKED" for row in remaining_batches
            ):
                episode.status = "PLANNED" if not remaining_batches else "PRODUCING"
                episode.blocker_code = None
            add_audit(
                db, actor, "PRODUCTION_BATCH_REOPENED_PRE_DISPATCH",
                "production_run", run.id,
                {"batch_key": batch_key, "reason": "BATCH_DISPATCH_REFUSED",
                 "external_submission": "NOT_SENT_PROVEN"},
                project_id=run.project_id,
            )
            recovered += 1
            continue
        if batch.status != "BLOCKED" or not batch.series_id:
            continue
        series = db.get(ProductionSeries, batch.series_id)
        if series is None or series.status != "NEEDS_REVIEW":
            continue
        if series.worker_id and series.lease_expires_at and series.lease_expires_at > utcnow():
            continue
        if series.lease_id:
            held = db.get(ResourceLease, series.lease_id)
            if held is None or held.status != "RELEASED":
                continue
        if db.scalar(select(ResourceLease.id).where(
            ResourceLease.status.in_(["ACTIVE", "RECONCILE_REQUIRED"]),
        ).limit(1)):
            continue

        items = list(db.scalars(
            select(ProductionSeriesItem)
            .where(ProductionSeriesItem.series_id == series.id)
            .order_by(ProductionSeriesItem.position)
        ).all())
        if not items:
            continue

        recovery_kind: str | None = None
        old_job_id: str | None = None
        current_item: ProductionSeriesItem | None = None
        current_job: Job | None = None
        current_manifest: list[dict[str, Any]] = []

        if series.failure_code == "SERIES_EXECUTION_FAILED:HTTPException" and edited_shot_id is None:
            blocked = next((item for item in items if item.status == "BLOCKED"), None)
            job = db.get(Job, blocked.job_id) if blocked and blocked.job_id else None
            if not blocked or not job or job.provider != "comfyui" or job.status != "NEEDS_REVIEW" \
                    or job.failure_code != "PENDING_WORKFLOW_MAPPING" or job.artifact_id or job.provider_job_id:
                continue
            attempts = list(db.scalars(
                select(JobAttempt).where(JobAttempt.job_id == job.id).order_by(JobAttempt.attempt_no)
            ).all())
            if not attempts or any(
                attempt.status != "FAILED" or attempt.failure_code != "PENDING_WORKFLOW_MAPPING"
                or attempt.provider_job_id or attempt.submit_ack_at or attempt.prompt_graph_sha256
                or attempt.output_sha256 or attempt.output_bytes
                or db.get(AppSetting, "renderer-activation:" + attempt.id) is not None
                for attempt in attempts
            ):
                continue
            has_pre_submit_proof = db.scalar(select(AuditEvent.id).where(
                AuditEvent.project_id == run.project_id,
                AuditEvent.entity_type == "job",
                AuditEvent.entity_id == job.id,
                AuditEvent.event_type == "COMFY_WORKFLOW_MAPPING_PENDING",
            ).limit(1))
            submitted = db.scalar(select(AuditEvent.id).where(
                AuditEvent.project_id == run.project_id,
                AuditEvent.entity_type == "job",
                AuditEvent.entity_id == job.id,
                AuditEvent.event_type == "COMFY_SUBMIT_INTENT",
            ).limit(1))
            if not has_pre_submit_proof or submitted or db.scalar(
                select(MediaArtifact.id).where(MediaArtifact.job_id == job.id).limit(1)
            ):
                continue

            shot = db.get(Shot, blocked.shot_id)
            profile = db.get(WorkflowProfile, series.workflow_profile_id or "") if series.workflow_profile_id else None
            if shot is None or job.shot_revision != shot.revision:
                continue
            manifest = manifest_from_shot_bindings(db, shot)
            if not current_bindings_are_safe(shot, profile, manifest, series=series):
                continue
            previous_manifest = list((job.request or {}).get("reference_manifest") or [])
            current_manifest = [row.model_dump(mode="json") for row in manifest]
            if not previous_manifest or digest_of(previous_manifest) == digest_of(current_manifest):
                continue
            recovery_kind = "PENDING_WORKFLOW_MAPPING_PROVEN_BEFORE_SUBMIT"
            old_job_id = job.id
            current_item = blocked
            current_job = None

        else:
            # Converged single verdict: ask production_series whether this
            # NEEDS_REVIEW series has settled all external uncertainty and what
            # safely remains (a mergeable completion, a queued 0-attempt shot,
            # or an uncreated PENDING shot after an abandoned/settled blocker).
            from shine.comfyops.production_series import peek_series_resume_plan, resume_series_in_session

            plan = peek_series_resume_plan(db, series)
            if not plan.get("resumable"):
                continue
            if plan.get("kind") == "COMPLETE_SERIES":
                if edited_shot_id is not None or series.finalization_state not in {"NONE", "RELEASED"}:
                    continue
                resume_series_in_session(db, series.id, actor=actor)
                batch.status = "PASSED"
                batch.failure_code = None
                batch.completed_at = series.finished_at or utcnow()
                episode = db.get(ProductionRunEpisode, batch.episode_row_id)
                if episode is not None and episode.status == "BLOCKED":
                    episode.status = "PRODUCING"
                    episode.blocker_code = None
                recovered += 1
                continue

            current_item = plan["next_item"]
            current_job = plan["next_job"]
            shot = db.get(Shot, current_item.shot_id) if current_item else None
            profile = db.get(WorkflowProfile, series.workflow_profile_id or "") if series.workflow_profile_id else None
            if current_item is None or shot is None:
                continue
            reference_refusal = not current_item.job_id and _reference_limit_recorded(series)
            if edited_shot_id is not None and (edited_shot_id != shot.id or not reference_refusal):
                continue
            manifest = manifest_from_shot_bindings(db, shot)
            if not current_bindings_are_safe(shot, profile, manifest, series=series):
                continue
            if reference_refusal:
                pinned = pinned_shots.get(shot.id) or {}
                if shot.revision != pinned.get("revision") or shot_ownership(db, run.project_id, [shot.id]):
                    continue
                issue = _reference_capacity_issue(db, current_item, shot)
                if cut_shot_id is not None:
                    if not _cut_fits_after_reference_limit(db, current_item, shot, issue):
                        continue
                    apply_shot_continuity(db, shot, ContinuityMode.CUT, None, None,
                                          "", actor, predecessor=None)
                elif remove_reference is not None:
                    if not isinstance(issue, PromptCompilationError) or issue.details.get("family") not in {
                        "image", "total",
                    }:
                        continue
                    _remove_picture_for_resume(db, current_item, shot, asset_id=remove_reference[1], actor=actor)
                elif issue is not None:
                    continue
                current_item.continuity_mode = ShotSpec.model_validate(shot.spec).continuity.mode.value

            if current_job is not None:
                if (current_job.status != "QUEUED" or current_job.provider != "comfyui"
                        or current_job.paused or current_job.stale
                        or current_job.artifact_id or current_job.provider_job_id
                        or current_job.shot_revision != shot.revision
                        or db.scalar(select(JobAttempt.id).where(JobAttempt.job_id == current_job.id).limit(1))):
                    continue
                waiting = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + current_job.id))
                if waiting is not None and waiting.status not in {"WAITING", "RELEASED"}:
                    continue
                previous_manifest = list((current_job.request or {}).get("reference_manifest") or [])
                current_manifest = [row.model_dump(mode="json") for row in manifest]
                if not previous_manifest:
                    continue
                if digest_of(previous_manifest) == digest_of(current_manifest):
                    recovery_kind = "QUEUED_JOB_WITHOUT_ATTEMPT"
                else:
                    # A queued job is an immutable request snapshot. Preserve it as
                    # stale history and let the Worker create a new job from the
                    # current bindings; no attempt means no external submission.
                    current_job.stale = True
                    current_job.failure_code = "RUN_BINDINGS_REVISED_BEFORE_SUBMIT"
                    current_job.status = "NEEDS_REVIEW"
                    current_job.state_version += 1
                    recovery_kind = "QUEUED_JOB_REPLACED_PRE_SUBMIT_BINDINGS_CHANGED"
                old_job_id = current_job.id
            else:
                # PENDING item: job was never created or submitted to H3.
                if series.failure_code == "SERIES_INCOMPLETE":
                    # Preserve historical invariant: SERIES_INCOMPLETE with a
                    # missing/non-QUEUED current job does not bypass the check
                    # unless a settled failure already closed earlier items.
                    if not plan.get("blocked_items"):
                        continue
                recovery_kind = "PENDING_ITEM_AFTER_SETTLED_FAILURE"
                old_job_id = None

        if recovery_kind in {
            "PENDING_WORKFLOW_MAPPING_PROVEN_BEFORE_SUBMIT",
            "QUEUED_JOB_REPLACED_PRE_SUBMIT_BINDINGS_CHANGED",
        }:
            # The old failed job and attempt stay as immutable history. The
            # series creates a new job from the now-correct shot bindings.
            old_lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + old_job_id))
            if old_lease is not None and old_lease.status == "WAITING":
                old_lease.status = "RELEASED"
                old_lease.expires_at = utcnow()
                from shine.services import add_audit

                add_audit(
                    db, actor, "RESOURCE_LEASE_RELEASED_PRE_SUBMIT", "resource_lease", old_lease.id,
                    {"owner_job_id": old_job_id, "external_submission": "NOT_SENT_PROVEN",
                     "recovery_kind": recovery_kind},
                    project_id=run.project_id,
                )
            current_item.job_id = None
            current_item.status = "PENDING"
            current_item.failure_code = None
            series.current_item_id = None
            series.current_job_id = None
        elif current_job is not None:
            current_item.status = "QUEUED"
            current_item.failure_code = None
            series.current_item_id = current_item.id
            series.current_job_id = current_job.id
        else:
            current_item.status = "PENDING"
            current_item.failure_code = None
            series.current_item_id = None
            series.current_job_id = None

        # Safe continuation only reopens durable queue state through the
        # single series resume executor. The resident Worker claims one series
        # at a time and alone promotes it to RUNNING after owning the lease.
        from shine.comfyops.production_series import resume_series_in_session

        resume_series_in_session(db, series.id, actor=actor)
        batch.status = "QUEUED"
        batch.failure_code = None
        episode = db.get(ProductionRunEpisode, batch.episode_row_id)
        if episode is not None:
            episode.status = "PRODUCING"
            episode.blocker_code = None
        from shine.services import add_audit

        add_audit(
            db, actor, "PRODUCTION_SERIES_RECOVERED_PRE_SUBMIT", "production_series", series.id,
            {"run_id": run.id, "batch_key": batch.batch_key, "recovery_kind": recovery_kind,
             "previous_job_id": old_job_id, "external_submission": "NOT_SENT_PROVEN",
             "old_job_preserved": True},
            project_id=run.project_id,
        )
        if recovery_kind == "QUEUED_JOB_REPLACED_PRE_SUBMIT_BINDINGS_CHANGED":
            add_audit(
                db, actor, "RUN_JOB_SUPERSEDED_PRE_SUBMIT", "job", old_job_id,
                {"series_id": series.id, "replacement_manifest_sha256": digest_of(current_manifest),
                 "external_submission": "NOT_SENT_PROVEN", "attempt_count": 0,
                 "job_preserved": True},
                project_id=run.project_id,
            )
        recovered += 1
    return recovered


def _series_blocker(db: Session, series: ProductionSeries, *, can_resume: bool) -> dict[str, Any]:
    from shine.comfyops.production_series import peek_series_resume_plan
    from shine.services import reference_limit_message

    plan = peek_series_resume_plan(db, series)
    reason = plan.get("reason")
    blocked_item = next((item for item in series.items if item.status == "BLOCKED" and item.failure_code), None)
    item = (blocked_item or plan.get("next_item") or db.get(ProductionSeriesItem, series.current_item_id or "")
            or next(iter(plan.get("blocked_items") or []), None))
    shot = db.get(Shot, item.shot_id) if item is not None else None
    where = {"shot_id": shot.id, "shot_name": shot.name} if shot is not None else {}
    if reason == "PRODUCTION_SERIES_EXTERNAL_WORK_UNRECONCILED":
        return {**where, "code": reason, "message": "仍有提交结果或渲染资源未核对，拍摄已暂停。",
                "next_step": "点「核对真实产物」尝试找回结果。结果仍未知时，可决定是否放弃那一次任务。"}
    if _reference_limit_recorded(series) and item is not None and shot is not None and not item.job_id:
        issue = _reference_capacity_issue(db, item, shot)
        if isinstance(issue, PromptCompilationError):
            can_cut = can_resume and _cut_fits_after_reference_limit(db, item, shot, issue)
            mode = ShotSpec.model_validate(shot.spec).continuity.mode
            return {**where, "code": issue.code, "message": reference_limit_message(issue, mode),
                    "details": issue.details, "cut_and_resume": can_cut,
                    "next_step": ("点「切开这一镜并继续」会用现有参考素材独立开场，保留已通过的镜头。"
                                  "如果要保留接拍，请先减少这一镜的参考素材，再确认修订后的拍摄方案。"
                                  if can_cut else "请减少这一镜的参考素材，再确认修订后的拍摄方案。")}
        if isinstance(issue, SceneAnglePlateError):
            return {**where, "code": issue.code, "message": issue.message,
                    "next_step": "补齐这一镜所需的场景角度参考图，再确认修订后的拍摄方案。"}
        return {**where, "code": "H3_REFERENCE_LIMIT", "message": "这一镜曾超出 H3 的参考数量上限。",
                "next_step": "当前引用数量已满足上限。点「继续未完成镜头」恢复拍摄。"}
    if reason == "SERIES_NO_RUNNABLE_ITEMS" and item is not None and item.job is not None:
        if item.job.failure_code == "USER_ABANDONED_UNRECONCILED":
            return {**where, "code": item.job.failure_code, "message": "这一镜上次结果已放弃，接拍的镜头正在等它。",
                    "next_step": "重拍这一镜。新版本通过后选用它，再继续未完成的镜头。"}
    event = db.scalar(select(AuditEvent).where(
        AuditEvent.entity_type == "production_series_item", AuditEvent.entity_id == item.id,
        AuditEvent.event_type == "SERIES_ITEM_JOB_BLOCKED",
    ).order_by(AuditEvent.id.desc()).limit(1)) if item is not None else None
    code = (item.failure_code if item is not None else None) or series.failure_code or "SERIES_SHOT_NEEDS_REVIEW"
    event_payload = (event.payload or {}) if event is not None else {}
    message = event_payload.get("message")
    if not isinstance(message, str) or not message or message == code:
        message = "拍摄任务遇到错误，已停在未完成的镜头。"
    details = event_payload.get("details") if isinstance(event_payload.get("details"), dict) else {}
    raw_next_step = details.get("next_step")
    next_step = (
        raw_next_step
        if isinstance(raw_next_step, str) and raw_next_step
        else "把下方错误编号和镜头名发给维护人员。已通过的镜头仍然保留。"
    )
    result: dict[str, Any] = {
        **where,
        "code": code.split(":", 1)[0],
        "message": message,
        "next_step": next_step,
    }
    if isinstance(details.get("violations"), list) and details["violations"]:
        result["violations"] = details["violations"]
    return result


def run_blockers(db: Session, run: ProductionRun, *, episodes=None, batches=None) -> list[dict[str, Any]]:
    """One projection for the run, its controls, and the two stages that show progress."""
    from shine.comfyops.ownership import shot_ownership

    episodes = _episode_rows(db, run.id) if episodes is None else episodes
    batches = _batch_rows(db, run.id) if batches is None else batches
    notices = []
    for episode in episodes:
        if episode.status != "BLOCKED":
            continue
        batch = next((row for row in batches if row.episode_row_id == episode.id and row.status == "BLOCKED"), None)
        series = db.get(ProductionSeries, batch.series_id) if batch and batch.series_id else None
        if series is not None:
            reason = _series_blocker(db, series, can_resume=run.status == "NEEDS_REVIEW")
        elif batch is not None and batch.failure_code == "BATCH_DISPATCH_REFUSED" and shot_ownership(
            db, run.project_id, list(batch.shot_ids or []),
        ):
            reason = {"code": "BATCH_DISPATCH_REFUSED", "message": "本批镜头还被另一项拍摄占用。",
                      "next_step": "等占用镜头的任务结束。若上次结果未知，先核对真实产物，再继续未完成镜头。"}
        else:
            reason = {"code": episode.blocker_code or "EPISODE_BLOCKED",
                      "message": "本集已暂停，尚未交付。",
                      "next_step": "把下方错误编号和集数发给维护人员。已通过的镜头仍然保留。"}
            event = db.scalar(select(ProductionRunEvent).where(
                ProductionRunEvent.run_id == run.id, ProductionRunEvent.kind == "RUN_PACKAGE_NOT_STARTABLE",
            ).order_by(ProductionRunEvent.id.desc()).limit(1))
            package_blocker = (event.payload or {}).get("blocker", {}) if event is not None else {}
            if package_blocker.get("code") == reason["code"] and package_blocker.get("message"):
                reason.update(message=package_blocker["message"], next_step="处理该原因后，重新确认拍摄方案。")
                if isinstance(package_blocker.get("details"), dict):
                    reason["details"] = package_blocker["details"]
                pkg_shot_id = package_blocker.get("shot_id")
                if isinstance(pkg_shot_id, str) and pkg_shot_id:
                    pkg_shot = db.get(Shot, pkg_shot_id)
                    if pkg_shot is not None:
                        reason["shot_id"] = pkg_shot.id
                        reason["shot_name"] = pkg_shot.name
            elif batch is not None:
                blocked_events = db.scalars(select(ProductionRunEvent).where(
                    ProductionRunEvent.run_id == run.id, ProductionRunEvent.kind == "BATCH_BLOCKED",
                ).order_by(ProductionRunEvent.id.desc())).all()
                matched = next(
                    (ev for ev in blocked_events if (ev.payload or {}).get("batch_key") == batch.batch_key),
                    blocked_events[0] if blocked_events else None,
                )
                ev_payload = (matched.payload or {}) if matched is not None else {}
                ev_message = ev_payload.get("message") or ev_payload.get("detail")
                if isinstance(ev_message, str) and ev_message.strip():
                    reason["code"] = str(ev_payload.get("code") or reason["code"])
                    reason["message"] = ev_message.strip()
                    if isinstance(ev_payload.get("next_step"), str) and ev_payload["next_step"].strip():
                        reason["next_step"] = ev_payload["next_step"].strip()
                    else:
                        reason["next_step"] = "处理上述原因后，重新确认拍摄方案并继续。"
                    if isinstance(ev_payload.get("violations"), list) and ev_payload["violations"]:
                        reason["violations"] = ev_payload["violations"]
                    ev_shot_id = ev_payload.get("shot_id")
                    if isinstance(ev_shot_id, str) and ev_shot_id:
                        ev_shot = db.get(Shot, ev_shot_id)
                        if ev_shot is not None:
                            reason["shot_id"] = ev_shot.id
                            reason["shot_name"] = ev_shot.name
        shot_id = reason.get("shot_id")
        position = episode.shot_ids.index(shot_id) + 1 if shot_id in episode.shot_ids else None
        title = f"第 {episode.position} 集" + (f"第 {position} 镜「{reason['shot_name']}」" if position else "")
        notices.append({**reason, "episode_id": episode.episode_id, "title": episode.title, "location": title,
                        "status": episode.status, "shot_position": position})
    return notices


def resume_run(session_factory, run_id: str, *, actor: str = "user",
               expected_version: int | None = None, cut_shot_id: str | None = None,
               remove_reference: tuple[str, str] | None = None) -> str:
    edits_shot = cut_shot_id is not None or remove_reference is not None
    with session_factory.begin() as db:
        if edits_shot and db.get_bind().dialect.name == "sqlite":
            # The explicit edit and release of the existing blocked batch commit together.
            db.execute(text("BEGIN IMMEDIATE"))
        run = db.get(ProductionRun, run_id)
        if run is None:
            return "GONE"
        if expected_version is not None and run.state_version != expected_version:
            return "STATE_VERSION_CONFLICT"
        if edits_shot and run.status != "NEEDS_REVIEW":
            return "STATE_VERSION_CONFLICT"
        if run.status not in {"PAUSED", "PAUSE_REQUESTED", "NEEDS_REVIEW"}:
            return run.status

        recovered = 0
        if run.status == "NEEDS_REVIEW":
            recovered = _resume_safe_pre_submit_series(
                db, run, actor=actor, cut_shot_id=cut_shot_id, remove_reference=remove_reference,
            )
            if edits_shot and not recovered:
                raise HTTPException(409, detail={
                    "code": "RUN_CONTINUITY_CHANGE_NOT_APPLIED",
                    "message": "当前镜头已不满足安全续拍的条件。请刷新进度，查看这次拍摄的最新状态。",
                })

        # Re-read what really happened while the run stood still: a blocker
        # that a reconciliation resolved may make the run runnable again.
        for batch in _batch_rows(db, run.id):
            _sync_batch_from_series(db, batch)
        _unblock_resolved_episodes(db, run)
        for episode in _episode_rows(db, run.id):
            _sync_episode_delivery(db, run, episode)

        if run.status == "NEEDS_REVIEW":
            episodes = _episode_rows(db, run.id)
            batches = _batch_rows(db, run.id)
            run.blocker_count = sum(1 for batch in batches if batch.status == "BLOCKED")
            still_blocked = (any(episode.status == "BLOCKED" for episode in episodes)
                             or any(batch.status == "BLOCKED" for batch in batches))
            if still_blocked and not recovered:
                return "NEEDS_REVIEW"
            _control(run, "RUNNING", None)
            message = (f"已核验并恢复 {recovered} 个未提交的制作序列；其他阻塞保持原状"
                       if still_blocked else "阻塞已解除，恢复生产")
            _event(db, run, "RUN_RESUMED", message, {"recovered_pre_submit_series": recovered})
            db.flush()
            return run.status

        # Resume only the children this run paused: a series paused by its own
        # control path keeps its pause until that path releases it.
        from shine.models import ProductionSeries as _Series

        for batch in _batch_rows(db, run.id):
            if not batch.series_id:
                continue
            series = db.get(_Series, batch.series_id)
            if series is None or series.control_reason not in RUN_PAUSE_REASONS:
                continue
            owner_alive = bool(
                series.worker_id
                and series.lease_expires_at is not None
                and series.lease_expires_at > utcnow()
            )
            if series.status == "PAUSED":
                series.status = "RUNNING" if owner_alive else "QUEUED"
                if not owner_alive:
                    series.worker_id = None
                    series.lease_expires_at = None
            elif series.status == "PAUSE_REQUESTED":
                series.status = "RUNNING"
            else:
                continue
            series.control_reason = None
            series.state_version += 1
        _control(run, "RUNNING", None)
        _event(db, run, "RUN_RESUMED", "用户恢复生产")
        db.flush()
        return run.status


def cancel_run(session_factory, run_id: str, *, actor: str = "user", expected_version: int | None = None) -> str:
    """Cancel without deleting anything and without touching foreign resources.

    Cancellation is a two-step protocol, not a fiat: series that still own
    external work are asked to stop and the run stays ``CANCEL_REQUESTED``
    until that work settled and was reconciled.  Only then does the run reach
    its terminal ``CANCELLED`` state.
    """
    from shine.comfyops.production_series import cancel_series_in_session
    from shine.media.delivery_models import DeliveryOrder

    with session_factory.begin() as db:
        run = db.get(ProductionRun, run_id)
        if run is None:
            return "GONE"
        if expected_version is not None and run.state_version != expected_version:
            return "STATE_VERSION_CONFLICT"
        if run.status in {"CANCELLED", "COMPLETED", "FAILED"}:
            return run.status
        inflight = False
        for batch in _batch_rows(db, run.id):
            if not batch.series_id:
                continue
            series = db.get(ProductionSeries, batch.series_id)
            if series is None:
                continue
            if _series_has_inflight_work(db, series):
                inflight = True
                if series.status in {"RUNNING", "PAUSE_REQUESTED", "QUEUED", "PAUSED"}:
                    # The owner observes this between shots: it finishes the
                    # current submission, releases the renderer and then the
                    # series reaches CANCELLED — never a blind stop.
                    if series.status != "CANCEL_REQUESTED":
                        series.status = "CANCEL_REQUESTED"
                        series.state_version += 1
            elif series.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
                cancel_series_in_session(db, series.id, reason="RUN_CANCELLED", actor=actor)
        for episode in _episode_rows(db, run.id):
            if not episode.delivery_order_id:
                continue
            order = db.get(DeliveryOrder, episode.delivery_order_id)
            if order is not None and order.status == "PENDING":
                order.status = "CANCELLED"
                order.failure_code = "RUN_CANCELLED"
                order.state_version += 1
        if inflight:
            _control(run, "CANCEL_REQUESTED", "USER_CANCELLED")
            _event(db, run, "RUN_CANCEL_REQUESTED",
                   "用户取消：等待已提交片段与受管资源收尾，产物全部保留")
            db.flush()
            return run.status
        _control(run, "CANCELLED", "USER_CANCELLED")
        run.finished_at = utcnow()
        run.claim_owner = None
        run.claim_expires_at = None
        _event(db, run, "RUN_CANCELLED", "用户取消：已产出数据全部保留")
        db.flush()
        from shine.services import add_audit

        add_audit(db, actor, "PRODUCTION_RUN_CANCELLED", "production_run", run.id,
                  {"delivered_episodes": (run.counters or {}).get("delivered_episode_count", 0)},
                  project_id=run.project_id)
        return run.status


def set_episode_post_contract(
    session_factory,
    run_id: str,
    episode_id: str,
    body: dict[str, Any] | None,
    *,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Revise one episode's cut/subtitle contract; re-assemble, never re-render.

    The contract is validated against the episode (its own shots, an approved
    subtitle revision) and pinned.  When the episode's takes are complete a new
    delivery version is queued from the *same* run-owned takes; an assembly
    already running is not interrupted.
    """
    from shine.media.delivery_models import DeliveryOrder
    from shine.production.episode_delivery import normalized_post_contract

    with session_factory.begin() as db:
        run = db.get(ProductionRun, run_id)
        if run is None:
            raise HTTPException(404, "PRODUCTION_RUN_NOT_FOUND")
        episode = db.scalars(
            select(ProductionRunEpisode).where(
                ProductionRunEpisode.run_id == run_id,
                ProductionRunEpisode.episode_id == episode_id,
            )
        ).first()
        if episode is None:
            raise HTTPException(404, "PRODUCTION_RUN_EPISODE_NOT_FOUND")
        if run.status in {"CANCELLED", "CANCEL_REQUESTED", "FAILED"}:
            raise HTTPException(409, f"PRODUCTION_RUN_{run.status}")
        assembling = db.scalars(
            select(DeliveryOrder).where(
                DeliveryOrder.scope_kind == "episode",
                DeliveryOrder.scope_id == episode.id,
                DeliveryOrder.status == "ASSEMBLING",
            )
        ).first()
        if assembling is not None:
            raise HTTPException(409, "EPISODE_ASSEMBLY_IN_PROGRESS")
        contract = normalized_post_contract(db, episode, body)
        previous = episode.post_contract
        episode.post_contract = contract
        db.flush()
        order_id = None
        if episode.status in {"DELIVERED", "DELIVERING", "PRODUCING", "PLANNED"}:
            order_id, _created = _ensure_episode_delivery(db, run, episode)
        _event(db, run, "EPISODE_POST_CONTRACT_REVISED",
               f"{episode.title or episode.episode_id} 更新剪辑/字幕合同；只重装配，不重拍",
               {"episode_id": episode.episode_id, "order_id": order_id})
        from shine.services import add_audit

        add_audit(db, actor, "EPISODE_POST_CONTRACT_REVISED", "production_run_episode", episode.id,
                  {"previous": previous, "contract": contract, "order_id": order_id},
                  project_id=run.project_id)
        return {"episode_id": episode.episode_id, "post_contract": contract,
                "delivery_order_id": order_id, "status": episode.status}


def _undelivered(episode: ProductionRunEpisode) -> bool:
    """An episode that never published a reel and is not a recorded blocker.

    A revision of an already-delivered reel that is being re-assembled still
    has its published version, so it does not reopen a completed run.
    """
    return episode.status not in {"DELIVERED", "BLOCKED"} and not episode.delivered_artifact_id


def reconcile_run(session_factory, run_id: str, *, worker_id: str = "user") -> dict[str, Any]:
    """Re-derive the run from its series/orders without creating new work."""
    with session_factory.begin() as db:
        run = db.get(ProductionRun, run_id)
        if run is None:
            return {"status": "GONE"}
        synced = 0
        for batch in _batch_rows(db, run.id):
            if _sync_batch_from_series(db, batch):
                synced += 1
        for episode in _episode_rows(db, run.id):
            if episode.status == "BLOCKED":
                pass  # handled by _unblock_resolved_episodes below
        synced += _unblock_resolved_episodes(db, run)
        for episode in _episode_rows(db, run.id):
            if _sync_episode_delivery(db, run, episode):
                synced += 1

        episodes = _episode_rows(db, run.id)
        batches = _batch_rows(db, run.id)
        if run.status == "PAUSE_REQUESTED" and not _has_inflight_series(db, run.id):
            _finalize_pause(db, run, actor=worker_id)
            synced += 1
        elif run.status == "CANCEL_REQUESTED" and not _has_inflight_series(db, run.id):
            _finalize_cancel(db, run, actor=worker_id)
            synced += 1
        elif run.status == "NEEDS_REVIEW" and not any(
                episode.status == "BLOCKED" for episode in episodes) and not any(
                batch.status == "BLOCKED" for batch in batches):
            _control(run, "QUEUED", None)
            _event(db, run, "RUN_UNBLOCKED", "阻塞已解除，运行回到可推进状态")
        elif run.status == "COMPLETED" and any(_undelivered(episode) for episode in episodes):
            # A completion merged before its episodes were decided is wrong, not
            # history: correct it explicitly and keep the event trail.
            _control(run, "NEEDS_REVIEW", "COMPLETION_CORRECTED")
            _event(db, run, "RUN_COMPLETION_CORRECTED",
                   "存在未交付的必需集，此前的完成结论被纠正为待复核")
            from shine.services import add_audit

            add_audit(db, worker_id, "PRODUCTION_RUN_COMPLETION_CORRECTED", "production_run", run.id,
                      {"undelivered_episodes": [
                          episode.episode_id for episode in episodes if _undelivered(episode)]},
                      project_id=run.project_id)
        run.counters = {
            **dict(run.counters or {}),
            "reconciled_at": utcnow().isoformat() + "Z",
        }
        run.state_version += 1
        _event(db, run, "RUN_RECONCILED", f"核对完成，更新 {synced} 项", {"changed": synced})
        db.flush()
        return {"status": run.status, "changed": synced}


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def _progress(run: ProductionRun, episodes: list[ProductionRunEpisode], batches: list[ProductionRunBatch],
              passed_shots: int) -> dict[str, Any]:
    required = len(episodes)
    delivered = len([episode for episode in episodes if episode.status == "DELIVERED"])
    return {
        "required_episode_count": required,
        "delivered_episode_count": delivered,
        "producing_episode_count": len([e for e in episodes if e.status in {"PRODUCING", "DELIVERING"}]),
        "blocked_episode_count": len([e for e in episodes if e.status == "BLOCKED"]),
        "batch_count": len(batches),
        "passed_batch_count": len([b for b in batches if b.status == "PASSED"]),
        "delivered_seconds": round(sum(e.actual_seconds or 0.0 for e in episodes if e.status == "DELIVERED"), 3),
        "passed_shot_count": passed_shots,
    }


def episode_public(
    db: Session, run: ProductionRun, episodes: list[ProductionRunEpisode]
) -> list[dict[str, Any]]:
    """Public shape of a bounded set of episodes, with their batches."""
    from shine.media.delivery_acceptance import acceptances_for
    from shine.media.delivery_engine import delivery_order_public
    from shine.media.delivery_models import DeliveryOrder

    batches = _batch_rows(db, run.id) if episodes else []
    passed = run_owned_passed_jobs(db, run.id, episodes)
    acceptances = acceptances_for(db, [episode.delivered_artifact_id for episode in episodes])
    orders = {
        order.id: order
        for order in db.scalars(
            select(DeliveryOrder).where(
                DeliveryOrder.id.in_([e.delivery_order_id for e in episodes if e.delivery_order_id] or ["-"])
            )
        ).all()
    }
    return [
        {
            "id": episode.id,
            "episode_id": episode.episode_id,
            "position": episode.position,
            "title": episode.title,
            "status": episode.status,
            "shot_count": len(episode.shot_ids),
            "shot_ids": list(episode.shot_ids),
            "post_contract": episode.post_contract,
            "passed_shot_count": len([shot_id for shot_id in episode.shot_ids if shot_id in passed]),
            "planned_seconds": episode_video_seconds(
                [shot for shot in (db.get(Shot, shot_id) for shot_id in episode.shot_ids or [])
                 if shot is not None],
                target_seconds=episode.planned_seconds),
            "actual_seconds": episode.actual_seconds,
            "delivery_order_id": episode.delivery_order_id,
            "delivered_artifact_id": episode.delivered_artifact_id,
            "delivered_sha256": episode.delivered_sha256,
            "acceptance": acceptances.get(episode.delivered_artifact_id),
            "assembly": delivery_order_public(orders.get(episode.delivery_order_id or "")),
            "blocker_code": episode.blocker_code,
            "delivered_at": episode.delivered_at.isoformat() + "Z" if episode.delivered_at else None,
            "batches": [
                {
                    "batch_key": batch.batch_key,
                    "status": _batch_public_status(db, batch),
                    "series_id": batch.series_id,
                    "shot_count": len(batch.shot_ids),
                    "failure_code": batch.failure_code,
                    "dispatched_at": batch.dispatched_at.isoformat() + "Z" if batch.dispatched_at else None,
                }
                for batch in batches if batch.episode_id == episode.episode_id
            ],
        }
        for episode in episodes
    ]


def _batch_public_status(db: Session, batch: ProductionRunBatch) -> str:
    """Expose the current series state even before a reconciliation beat.

    A requeued series may still have a historical RUNNING batch row until the
    next worker reconciliation. The read model must not present queued work as
    concurrently shooting while the single resident worker is busy elsewhere.
    """
    if not batch.series_id:
        return batch.status
    series = db.get(ProductionSeries, batch.series_id)
    if series is None:
        return batch.status
    if series.status == "QUEUED":
        return "QUEUED"
    if series.status in {"RUNNING", "PAUSE_REQUESTED"}:
        return "RUNNING"
    if series.status == "COMPLETED":
        return "PASSED"
    if series.status in {"FAILED", "CANCELLED", "NEEDS_REVIEW"}:
        return "BLOCKED"
    return batch.status


def run_public(db: Session, run: ProductionRun, *, include_episodes: bool = True) -> dict[str, Any]:
    episodes = _episode_rows(db, run.id)
    batches = _batch_rows(db, run.id)
    passed = run_owned_passed_jobs(db, run.id, episodes)
    payload: dict[str, Any] = {
        "id": run.id,
        "project_id": run.project_id,
        "package_id": run.package_id,
        "package_revision": run.package_revision,
        "manifest_sha256": run.manifest_sha256,
        "scope_digest": run.scope_digest,
        "status": run.status,
        "state_version": run.state_version,
        "control_reason": run.control_reason,
        "blocker_count": run.blocker_count,
        "scope": run.scope,
        "counters": run.counters,
        "progress": _progress(run, episodes, batches, len(passed)),
        "created_at": run.created_at.isoformat() + "Z",
        "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
        "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
        "last_progress_at": run.last_progress_at.isoformat() + "Z" if run.last_progress_at else None,
        "heartbeat_at": run.heartbeat_at.isoformat() + "Z" if run.heartbeat_at else None,
    }
    if include_episodes:
        payload["episodes"] = episode_public(db, run, episodes)
        payload["blockers"] = run_blockers(db, run, episodes=episodes, batches=batches)
    return payload


def run_summary(db: Session, project_id: str, *, run_id: str | None = None) -> dict[str, Any] | None:
    """One run of the project, in the small shape the journey needs.

    A journey that names its scope passes the run id it resolved; without one
    the newest run is used for a project that has no package at all.
    """
    if run_id:
        run = db.get(ProductionRun, run_id)
        if run is None or run.project_id != project_id:
            return None
    else:
        run = db.scalars(
            select(ProductionRun)
            .where(ProductionRun.project_id == project_id)
            .order_by(ProductionRun.created_at.desc())
        ).first()
    if run is None:
        return None
    episodes = _episode_rows(db, run.id)
    delivered = [episode for episode in episodes if episode.status == "DELIVERED"]
    from shine.media.delivery_acceptance import acceptances_for

    acceptances = acceptances_for(db, [episode.delivered_artifact_id for episode in delivered])
    accepted_count = sum(
        1 for episode in delivered
        if (acceptances.get(episode.delivered_artifact_id) or {}).get("decision") == "accepted"
    )
    return {
        "id": run.id,
        "status": run.status,
        "required_episode_count": len(episodes),
        "delivered_episode_count": len(delivered),
        "accepted_episode_count": accepted_count,
        "blockers": run_blockers(db, run, episodes=episodes),
        "control_reason": run.control_reason,
        "last_progress_at": run.last_progress_at.isoformat() + "Z" if run.last_progress_at else None,
    }


def run_events(db: Session, run_id: str, *, limit: int = 50, after_id: int = 0) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ProductionRunEvent)
        .where(ProductionRunEvent.run_id == run_id, ProductionRunEvent.id > after_id)
        .order_by(ProductionRunEvent.id.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "message": row.message,
            "payload": row.payload,
            "created_at": row.created_at.isoformat() + "Z",
        }
        for row in reversed(rows)
    ]


def reconcile_production_task(
    session_factory,
    db: Session,
    *,
    project_id: str | None = None,
    run_id: str | None = None,
    material_run_id: str | None = None,
    expected_state_version: int | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Reconcile a production run or material batch without blind resubmission."""
    if run_id:
        run = db.get(ProductionRun, run_id)
        if run is None:
            raise HTTPException(404, "PRODUCTION_RUN_NOT_FOUND")
        if project_id and run.project_id != project_id:
            raise HTTPException(409, "CROSS_PROJECT_REFERENCE")
        result = reconcile_run(session_factory, run_id, worker_id=actor)
        db.expire_all()
        updated = db.get(ProductionRun, run_id)
        return {
            "kind": "production_run",
            "run_id": run_id,
            "status": updated.status if updated else "GONE",
            "reconcile": result,
        }
    if material_run_id:
        from shine.materialprep import service as mat_service
        from shine.materialprep.models import MaterialRun

        mrun = db.get(MaterialRun, material_run_id)
        if mrun is None:
            raise HTTPException(404, "MATERIAL_RUN_NOT_FOUND")
        if project_id and mrun.project_id != project_id:
            raise HTTPException(409, "CROSS_PROJECT_REFERENCE")
        ver = expected_state_version if expected_state_version is not None else int(mrun.state_version or 0)
        res = mat_service.reconcile_run(db, material_run_id, ver)
        return {"kind": "material_run", "material_run_id": material_run_id, **res}
    raise HTTPException(422, "RECONCILE_TARGET_REQUIRED")


def recover_stale_run(
    session_factory,
    db: Session,
    *,
    project_id: str,
    run_id: str,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Reconcile a stale/paused production run and resume only proven pre-submit work."""
    run = db.get(ProductionRun, run_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(404, "PRODUCTION_RUN_NOT_FOUND")
    reconcile_result = reconcile_run(session_factory, run_id, worker_id=actor)
    db.expire_all()
    run = db.get(ProductionRun, run_id)
    resumed_status = run.status if run else "GONE"
    if run is not None and run.status in {"PAUSED", "NEEDS_REVIEW"}:
        resumed_status = resume_run(session_factory, run_id, actor=actor)
        db.expire_all()
    return {
        "run_id": run_id,
        "status": resumed_status,
        "reconcile": reconcile_result,
    }
