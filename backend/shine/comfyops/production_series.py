"""The resident Worker's production scheduling entry for real H3 renders.

A *production series* is one durable, ordered real-H3 run for a project.  The
resident Worker claims a series, keeps one managed renderer alive across every
shot of it, and releases the renderer and the exclusive GPU lease exactly once
at the end.  Two serial model stages therefore never overlap, and a second
Worker can never take over a run that is still alive.

The invariants this module exists to protect:

* the shot order of a series is the order the series recorded, not the order
  the global job queue happens to have;
* a dependent shot is only created after its source job has really passed, so
  a continuity source is always a real, passed, non-stale job;
* the lease release and the series state transition commit in ONE transaction,
  so a released lease can never be hidden behind a series that still claims to
  hold it;
* an external submission whose outcome is unknown is never resubmitted; it is
  recorded as needing review.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, text

from shine.comfyops.models import ResourceLease
from shine.media.continuity import same_scene_cut_source_intents
from shine.media.delivery_engine import DeliveryBlock, cancel_orders_for_series, enqueue_auto_delivery
from shine.models import (
    AppSetting,
    AuditEvent,
    Job,
    JobAttempt,
    MediaArtifact,
    ProductionSeries,
    ProductionSeriesItem,
    Project,
    Shot,
    utcnow,
)
from shine.schemas import (
    BasicReviewResolution,
    CreateJob,
    GenerationMode,
    MockScenario,
    RenderProvider,
    ShotSpec,
)

logger = logging.getLogger("shine")

SERIES_LEASE_SECONDS = 90
SERIES_HEARTBEAT_SECONDS = 10


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _items(db, series_id: str) -> list[ProductionSeriesItem]:
    return list(
        db.scalars(
            select(ProductionSeriesItem)
            .where(ProductionSeriesItem.series_id == series_id)
            .order_by(ProductionSeriesItem.position)
        ).all()
    )


def _item_public(
    item: ProductionSeriesItem, job: Job | None, *, mode: str | None = None,
) -> dict[str, Any]:
    return {
        "id": item.id,
        "shot_id": item.shot_id,
        "position": item.position,
        "status": item.status,
        "job_id": item.job_id,
        "continuity_mode": mode or item.continuity_mode,
        "failure_code": item.failure_code,
        "job_status": job.status if job is not None else None,
        "job_artifact_id": job.artifact_id if job is not None else None,
        "job_failure_code": job.failure_code if job is not None else None,
    }


def series_public(db, series: ProductionSeries) -> dict[str, Any]:
    items = _items(db, series.id)
    jobs = {
        job.id: job
        for job in db.scalars(select(Job).where(Job.id.in_([i.job_id for i in items if i.job_id]))).all()
    } if any(i.job_id for i in items) else {}
    return {
        "id": series.id,
        "project_id": series.project_id,
        "status": series.status,
        "provider": series.provider,
        "workflow_profile_id": series.workflow_profile_id,
        "generation_mode": series.generation_mode,
        "self_review_scope": series.self_review_scope,
        "output_spec": series.output_spec,
        "shot_count": series.shot_count,
        "completed_count": series.completed_count,
        "worker_id": series.worker_id,
        "lease_id": series.lease_id,
        "current_job_id": series.current_job_id,
        "state_version": series.state_version,
        "failure_code": series.failure_code,
        "finalization_state": series.finalization_state,
        "finalization_note": series.finalization_note,
        "edit_intent_artifact_id": series.edit_intent_artifact_id,
        "delivery_result": series.delivery_result,
        "created_at": series.created_at.isoformat() if series.created_at else None,
        "started_at": series.started_at.isoformat() if series.started_at else None,
        "finished_at": series.finished_at.isoformat() if series.finished_at else None,
        "items": [_item_public(item, jobs.get(item.job_id or ""), mode=_item_mode(db, item))
                  for item in items],
    }


def _continuity_mode(shot: Shot) -> str:
    try:
        return str(ShotSpec.model_validate(shot.spec).continuity.mode.value)
    except Exception:
        return "cut"


def _item_mode(db: Any, item: ProductionSeriesItem, shot: Shot | None = None) -> str:
    """The item's live relation to its predecessor, read off the shot.

    ``item.continuity_mode`` is the relation as it was when the series was built.  A person
    can still move a boundary before the take is created, so every decision about sources
    reads the shot itself; the stored copy only stands in for a shot that is gone.
    """
    if shot is None:
        shot = db.get(Shot, item.shot_id)
    if shot is None:
        return str(item.continuity_mode or "cut")
    return _continuity_mode(shot)


def _effective_spec(
    shot: Shot,
    *,
    previous_job_id: str | None,
    previous_shot_id: str | None,
    anchor_job_id: str | None = None,
    anchor_shot_id: str | None = None,
    next_job_id: str | None = None,
    next_shot_id: str | None = None,
) -> ShotSpec:
    """The shot spec with its continuity source bound to a real job.

    The stored shot spec carries the *intent* of a continuity relation.  The
    series is what knows which job really produced the previous shot, so the
    source is bound here, at job creation time, and never guessed.
    """
    spec = ShotSpec.model_validate(shot.spec)
    mode = spec.continuity.mode.value
    extra_next: dict[str, Any] = {}
    if next_job_id or next_shot_id:
        extra_next = {
            "next_job_id": next_job_id,
            "next_shot_id": next_shot_id or spec.continuity.next_shot_id,
        }
    if mode == "cut":
        if not extra_next:
            return spec
        continuity = spec.continuity.model_copy(update=extra_next)
        return spec.model_copy(update={"continuity": continuity})
    if mode == "same_scene_cut":
        continuity = spec.continuity.model_copy(update={
            "anchor_job_id": anchor_job_id,
            "anchor_shot_id": anchor_shot_id or spec.continuity.anchor_shot_id,
            "previous_job_id": previous_job_id or anchor_job_id,
            "previous_shot_id": previous_shot_id or spec.continuity.previous_shot_id,
            **extra_next,
        })
        return spec.model_copy(update={"continuity": continuity})
    continuity = spec.continuity.model_copy(update={
        "previous_job_id": previous_job_id,
        "previous_shot_id": previous_shot_id,
        **extra_next,
    })
    return spec.model_copy(update={"continuity": continuity})


def _resolve_item_next_first_frame_job(
    db,
    series: ProductionSeries,
    shot: Shot,
    frozen_gen: Mapping[str, Any] | None,
) -> Job | None:
    """Resolve the verified next-shot PASSED job when this item uses next-first-frame FL2VA."""
    from shine.media.continuity import resolve_next_first_frame_source

    spec = ShotSpec.model_validate(shot.spec)
    tail_cm = (spec.tail_continuity_mode or "auto").strip().lower()
    if frozen_gen is not None:
        raw_res = frozen_gen.get("mode_resolution") or {}
        if not bool(raw_res.get("uses_continuity_last_frame")):
            return None
        pinned_id = frozen_gen.get("next_first_frame_job_id")
        if pinned_id:
            pinned_job = db.get(Job, str(pinned_id))
            if (
                pinned_job is not None
                and pinned_job.project_id == series.project_id
                and pinned_job.status == "PASSED"
                and not pinned_job.stale
            ):
                return pinned_job
            raise HTTPException(409, "PRODUCTION_SERIES_NEXT_SOURCE_NOT_PASSED")
        nxt, _info = resolve_next_first_frame_source(db, series.project_id, shot)
        if nxt is None:
            raise HTTPException(409, "PRODUCTION_SERIES_NEXT_SOURCE_NOT_PASSED")
        return nxt

    if tail_cm == "off":
        return None
    has_bound_last = any(
        b.use_as == "picture" and b.frame_role == "last_frame"
        for b in shot.bindings
    )
    eff_explicit = series.generation_mode or spec.generation_mode_override
    wants_next = (
        (eff_explicit == "FL2VA" and (tail_cm == "next_first_frame" or not has_bound_last))
        or (eff_explicit in (None, "", "auto") and tail_cm == "next_first_frame")
    )
    if not wants_next:
        return None
    nxt, _info = resolve_next_first_frame_source(db, series.project_id, shot)
    return nxt


def _create_body(series: ProductionSeries, shot: Shot) -> CreateJob:
    resolution = None
    if series.basic_review_resolution:
        resolution = BasicReviewResolution.model_validate(series.basic_review_resolution)
    output = None
    if series.output_spec:
        from pydantic import ValidationError

        from shine.schemas import OutputSpec

        try:
            output = OutputSpec.model_validate(series.output_spec)
        except ValidationError as exc:
            # A frozen output that does not satisfy the H3 contract is named,
            # never handed to the renderer as a crash.
            raise HTTPException(422, {
                "code": "OUTPUT_SPEC_INVALID",
                "message": "这次生产的输出参数不符合 H3 的输出合同",
                "details": [f"{'.'.join(str(part) for part in error.get('loc', ()))}: "
                           f"{error.get('msg', 'invalid')}" for error in exc.errors()][:10],
            }) from exc
    return CreateJob(
        shot_id=shot.id,
        mock_scenario=MockScenario(series.mock_scenario),
        provider=RenderProvider(series.provider),
        generation_mode=GenerationMode(series.generation_mode) if series.generation_mode else None,
        workflow_profile_id=series.workflow_profile_id,
        # The frozen dynamic-compilation strategy reaches every job of the
        # series; a job with a strategy compiles its own per-shot graph and
        # never inherits the series' legacy profile binding.
        strategy=series.generation_strategy,
        self_review_scope=series.self_review_scope,
        basic_review_resolution=resolution,
        output=output,
        # The frozen repair policy of the run that owns this series reaches
        # every job, including the dependent shots the Worker queues later.
        max_semantic_retries=series.max_semantic_retries,
        auto_repair=series.auto_repair,
    )


def clip_seconds_conflict(name: str, spec, clip_seconds: float) -> dict[str, Any] | None:
    """Whether a shot's dialogue or internal cut does not fit the clip length.

    The same fact the Series entry refuses by name: a line that ends after
    the clip would be cut off, and an internal cut beyond the clip would never
    be reached.  The director package asks the same question before it
    promises a run, so both answers agree.
    """
    import re

    latest_dialogue = max((line.end_s for line in spec.dialogue), default=0.0)
    if latest_dialogue + 0.2 > clip_seconds:
        return {
            "code": "CLIP_TOO_SHORT_FOR_DIALOGUE",
            "message": f"「{name}」的对白到 {latest_dialogue:.2f} 秒，装不进 {clip_seconds:g} 秒的片段",
            "details": {"dialogue_end_s": latest_dialogue, "clip_seconds": clip_seconds},
        }
    cuts = [
        int(minute) * 60 + float(second)
        for minute, second in re.findall(r"At (\d{2}):(\d{2}\.\d{3})", spec.story_beat or "")
    ]
    if cuts and any(cut >= clip_seconds - 0.1 for cut in cuts):
        return {
            "code": "CLIP_TOO_SHORT_FOR_CUT",
            "message": f"「{name}」内部有 {max(cuts):.2f} 秒的剪辑点，装不进 {clip_seconds:g} 秒的片段",
            "details": {"latest_cut_s": max(cuts), "clip_seconds": clip_seconds},
        }
    return None


def _apply_clip_seconds(db, project: Project, shots: list[Shot], clip_seconds: float | None) -> None:
    """Apply one clip length to the shots of this run, or refuse honestly.

    The length is a real property of the delivered clip: the H3 request must
    carry the same duration as the shot spec it compiles, so the shot itself is
    revised.  A shot whose dialogue or internal cut does not fit in the chosen
    length is refused by name instead of being silently truncated.
    """
    from shine.services import revise_shot_record

    if clip_seconds is None:
        return
    for shot in shots:
        spec = ShotSpec.model_validate(shot.spec)
        if abs(spec.duration_target_s - clip_seconds) < 1e-6:
            continue
        conflict = clip_seconds_conflict(shot.name, spec, clip_seconds)
        if conflict is not None:
            raise HTTPException(422, {
                "code": conflict["code"],
                "message": conflict["message"],
                "details": {**conflict["details"], "shot_id": shot.id,
                            "shot_name": shot.name},
            })
        revise_shot_record(
            db, project, shot,
            spec=spec.model_copy(update={"duration_target_s": clip_seconds}),
            actor="user",
        )


# ---------------------------------------------------------------------------
# Creation (Web workbench)
# ---------------------------------------------------------------------------


def series_request_receipt_key(project_id: str, shot_ids: list[str], request_key: str) -> str:
    import hashlib
    import json

    return "series-request:" + hashlib.sha256(json.dumps({
        "project": project_id, "shots": shot_ids, "key": request_key,
    }, sort_keys=True).encode("utf-8")).hexdigest()


def create_series(
    db,
    project: Project,
    shots: list[Shot],
    *,
    body: CreateJob,
    settings,
    offline: bool = False,
    defer_first: bool = False,
    frozen_generation_by_shot: Mapping[str, Mapping[str, Any]] | None = None,
    frozen_tela_runtime: Mapping[str, Any] | None = None,
    frozen_tail_source_ids: frozenset[str] | None = None,
) -> tuple[ProductionSeries, Job | None]:
    """Create one production series and queue its first shot.

    The series records the whole shot order up front, so the resident Worker
    knows what the run is even if the process that created it disappears.  Only
    the first shot is queued here: a dependent shot may only be created after
    its source job really passed, which is the Worker's job, not the API's.

    A series that *opens* with a continuation has no source media yet: the
    source belongs to an earlier series or an earlier episode.  Its first job
    is therefore created by the Worker, which owns the lease, resolves the
    real source job and derives the reference outside the write transaction.
    """
    from shine.services import create_render_job

    if not shots:
        raise HTTPException(422, "PRODUCTION_SERIES_REQUIRES_SHOTS")
    if len({shot.id for shot in shots}) != len(shots):
        raise HTTPException(422, "PRODUCTION_SERIES_REQUIRES_DISTINCT_SHOTS")
    from shine.schemas import is_real_render_provider

    if not is_real_render_provider(body.provider):
        raise HTTPException(422, "PRODUCTION_SERIES_REQUIRES_COMFYUI")
    if body.generation_mode is not None:
        # Same decision point the request builder uses, asked earlier: a series
        # that names a mode this project does not render would otherwise be
        # created only to fail at its first shot.
        from shine.h3.mode_policy import (
            MODE_POLICY_MESSAGE,
            ModePolicyError,
            require_project_mode,
        )

        try:
            require_project_mode(body.generation_mode)
        except ModePolicyError as exc:
            raise HTTPException(422, {
                "code": exc.code,
                "message": MODE_POLICY_MESSAGE,
                "inferred_mode": exc.actual,
                "required_mode": "Ref2VA",
            }) from exc

    # A candidate variant may only enter a production run when this machine can
    # really execute it.  The refusal happens here - before any shot spec is
    # revised, before any binding is filled in and before anything is queued -
    # and it names its reason instead of falling back to another profile.
    if not offline and body.workflow_profile_id:
        from shine.comfyops.profile_gate import require_production_ready
        from shine.models import WorkflowProfile

        profile = db.get(WorkflowProfile, body.workflow_profile_id)
        # A profile that does not exist keeps its historic refusal from the
        # request builder; the gate only speaks about profiles that are there.
        if profile is not None:
            require_production_ready(
                db, settings, project.id, profile,
                output=body.output.model_dump(mode="json") if body.output else None,
            )
    if body.strategy is None and not body.workflow_profile_id:
        from shine.strategy import DEFAULT_STRATEGY

        body = body.model_copy(update={"strategy": DEFAULT_STRATEGY.model_dump(mode="json")})
    if body.strategy is not None:
        # The dynamic per-shot path has no static profile to gate; the strategy
        # contract is the gate (variant acceptance, accelerator verification,
        # upscale backend evidence).  It refuses by name, never substitutes.
        from shine.strategy import GenerationStrategy, strategy_blockers

        try:
            strategy = GenerationStrategy.model_validate(body.strategy)
        except ValueError as exc:
            raise HTTPException(422, detail={
                "code": "STRATEGY_INVALID",
                "message": "生产策略合同不合法。",
                "details": str(exc)[:500],
            }) from exc
        if frozen_generation_by_shot:
            # Validate each shot's frozen projected effective strategy; keep
            # series.generation_strategy as the immutable project-level template
            # so shot 1's projected strategy never pollutes subsequent shots.
            checked_shas: set[str] = set()
            for shot_row in shots:
                gen = frozen_generation_by_shot.get(shot_row.id)
                if gen is None or gen.get("effective_strategy") is None:
                    continue
                try:
                    eff = GenerationStrategy.model_validate(gen["effective_strategy"])
                except ValueError as exc:
                    raise HTTPException(422, detail={
                        "code": "STRATEGY_INVALID",
                        "message": "逐镜冻结生产策略合同不合法。",
                        "details": str(exc)[:500],
                    }) from exc
                eff_sha = eff.strategy_sha256()
                if eff_sha not in checked_shas:
                    checked_shas.add(eff_sha)
                    if body.provider == RenderProvider.TELA:
                        from shine.strategy import render_backend_blockers

                        blockers = render_backend_blockers(
                            "tela", eff, db, settings,
                            shots_non_ref2va=[shot_row.id] if eff.generation_mode != "Ref2VA" else None,
                        )
                    else:
                        blockers = strategy_blockers(eff, db, settings)
                    if blockers:
                        raise HTTPException(409, detail={
                            "code": "STRATEGY_BLOCKED",
                            "message": "所选生产策略在本机不可用，不会替换成其他方案。",
                            "blockers": blockers,
                            "shot_id": shot_row.id,
                            "generation_mode": eff.generation_mode,
                        })
        # Standalone series have no resolved per-shot contract yet. Their
        # template is not an executable strategy: make_render_request projects
        # and checks it for the first job (or the deferred continuity job).
        # Checking the Ref2VA template here incorrectly requires unused LMS/PDD
        # dependencies for shots that actually execute with FL2VA weights.
        body = body.model_copy(update={"strategy": strategy.model_dump(mode="json")})

    # Every real H3 render belongs to exactly one series.  The answer comes
    # from the same helper the single-shot entry uses, so a shot that is
    # reserved by a live series - even before its job exists - is owned by
    # that series and not by this request.
    from shine.comfyops.ownership import shot_ownership

    receipt_key = None
    if body.request_key:
        # The same request never starts a second series: the receipt points
        # at the one it already created, so a retry after a lost response
        # finds the same run instead of a second shoot of the same shots.
        receipt_key = series_request_receipt_key(project.id, [shot.id for shot in shots], body.request_key)
        prior = db.get(AppSetting, receipt_key)
        if prior is not None:
            existing = db.get(ProductionSeries, (prior.value or {}).get("series_id"))
            if existing is not None:
                job = db.get(Job, existing.current_job_id) if existing.current_job_id else None
                return existing, job

    owners = shot_ownership(db, project.id, [shot.id for shot in shots])
    if owners:
        first = next(iter(owners.values()))
        raise HTTPException(409, {
            "code": "PRODUCTION_SERIES_SHOT_ALREADY_QUEUED",
            "message": "这些镜头里至少有一个已经在一次拍摄中",
            "shot_ids": sorted(owners),
            "series_id": first.get("series_id"),
            "job_id": first.get("job_id"),
            "status": first.get("status"),
        })

    # The series is the plan, so it freezes the Tela runtime its shots execute on:
    # program, version, the weights it really loads and the effective recipe.  A
    # retake keeps the runtime its source task froze, and a rebind only reaches
    # series created after it.
    series_tela_runtime: dict[str, Any] | None = None
    if body.provider == RenderProvider.TELA:
        if frozen_tela_runtime:
            series_tela_runtime = {str(key): value for key, value in dict(frozen_tela_runtime).items()}
        else:
            from shine.tela.binding import preferred_frozen_h3_runtime, tela_machine_readiness

            readiness = tela_machine_readiness(db, settings)
            if readiness.get("bound"):
                series_tela_runtime = preferred_frozen_h3_runtime(readiness)

    # A chosen clip length is applied to the shots before anything is queued,
    # so the series never mixes a click on "6 秒" with a 4.3-second render.
    # Run inside a savepoint so a refusal from create_render_job never leaves
    # an orphaned QUEUED series owning the shot in the caller's transaction.
    with db.begin_nested():
        _apply_clip_seconds(db, project, shots, body.output.clip_seconds if body.output else None)

        series = ProductionSeries(
            project_id=project.id,
            status="QUEUED",
            provider=body.provider.value,
            workflow_profile_id=body.workflow_profile_id,
            generation_strategy=body.strategy,
            generation_mode=body.generation_mode.value if body.generation_mode else None,
            self_review_scope=body.self_review_scope,
            basic_review_resolution=(
                body.basic_review_resolution.model_dump(mode="json") if body.basic_review_resolution else None
            ),
            output_spec=body.output.model_dump(mode="json") if body.output else None,
            frozen_tela_runtime=series_tela_runtime,
            mock_scenario=body.mock_scenario.value,
            max_semantic_retries=body.max_semantic_retries,
            auto_repair=body.auto_repair,
            shot_count=len(shots),
            completed_count=0,
            finalization_state="NONE",
        )
        db.add(series)
        db.flush()
        if receipt_key is not None:
            # The receipt is the request's own identity: a retry after a lost
            # response finds this series instead of starting a second one.
            db.add(AppSetting(key=receipt_key, value={"series_id": series.id}))

        first_item: ProductionSeriesItem | None = None
        for position, shot in enumerate(shots):
            item = ProductionSeriesItem(
                series_id=series.id,
                shot_id=shot.id,
                position=position,
                status="PENDING",
                continuity_mode=_continuity_mode(shot),
            )
            db.add(item)
            db.flush()
            if first_item is None:
                first_item = item

        first_shot = shots[0]
        first_spec = ShotSpec.model_validate(first_shot.spec)
        first_frozen_generation = (
            frozen_generation_by_shot.get(first_shot.id)
            if frozen_generation_by_shot
            else None
        )
        if (
            first_spec.continuity.mode.value != "cut"
            or first_spec.generation_mode_override == "FL2VA"
            or first_spec.tail_continuity_mode == "next_first_frame"
            or series.generation_mode == "FL2VA"
            or bool(((first_frozen_generation or {}).get("mode_resolution") or {}).get("uses_continuity_last_frame"))
        ):
            # The continuation source is not bound yet; the Worker binds it to the
            # job that really produced it and derives the reference it needs.
            defer_first = True
        if defer_first:
            return series, None
        job, _meta = create_render_job(
            db, project, first_shot, body, settings=settings, offline=offline, spec=first_spec,
            series_item_id=first_item.id,
            frozen_generation=first_frozen_generation,
            frozen_tela_runtime=series_tela_runtime,
            # The first job is compiled before RunBatch is linked to this
            # series, so the run passes us its already-frozen source set.
            frozen_tail_required=(
                first_shot.id in frozen_tail_source_ids if frozen_tail_source_ids is not None else None
            ),
        )
        first_item.job_id = job.id
        first_item.status = "QUEUED"
        series.current_job_id = job.id
        series.current_item_id = first_item.id
    return series, job


# ---------------------------------------------------------------------------
# Claiming and ownership
# ---------------------------------------------------------------------------


def _series_is_stale(series: ProductionSeries, now) -> bool:
    if series.status == "QUEUED":
        return True
    if series.status != "RUNNING":
        return False
    return series.lease_expires_at is None or series.lease_expires_at <= now


def _series_lease_is_alive(db, series: ProductionSeries, now) -> bool:
    """Whether the exclusive GPU lease of the series is still active.

    The series lease proves that the owner is alive; the GPU lease proves that
    the renderer is alive.  A series whose renderer is still running must not be
    handed to another worker, even when its owner stopped renewing.
    """
    if not series.lease_id:
        return False
    from shine.comfyops.models import ResourceLease

    lease = db.get(ResourceLease, series.lease_id)
    if lease is None:
        return False
    return lease.status == "ACTIVE" and lease.expires_at is not None and lease.expires_at > now


def _series_run_is_active(db, series: ProductionSeries) -> bool:
    """Whether the whole-film run that owns this series still wants it to run.

    A series dispatched by a run is an instrument of that run: while the run is
    paused, cancelling or otherwise not producing, its series must not be
    claimed behind the run's back.  A series without a run batch (the ordinary
    single-series workflow) is always its own authority.
    """
    from shine.production.models import ProductionRun, ProductionRunBatch

    owner = db.scalars(
        select(ProductionRun.status)
        .join(ProductionRunBatch, ProductionRunBatch.run_id == ProductionRun.id)
        .where(ProductionRunBatch.series_id == series.id)
        .limit(1)
    ).first()
    if owner is None:
        return True
    return owner in ("QUEUED", "RUNNING")


def claim_series(
    session_factory,
    worker_id: str,
    *,
    lease_seconds: int = SERIES_LEASE_SECONDS,
    providers: tuple[str, ...] | None = None,
):
    """Atomically take ownership of one claimable series.

    The claim is a conditional UPDATE, so exactly one Worker can win.  A
    series whose previous owner stopped renewing is claimable again and will
    be resumed at its first unfinished shot.
    """
    from sqlalchemy import and_, or_, update

    now = utcnow()
    stale_clause = or_(
        ProductionSeries.status == "QUEUED",
        and_(
            ProductionSeries.status == "RUNNING",
            or_(
                ProductionSeries.lease_expires_at.is_(None),
                ProductionSeries.lease_expires_at <= now,
            ),
        ),
    )
    # A cheap read first: an idle worker must never take the SQLite writer.
    from shine.schemas import REAL_RENDER_PROVIDERS

    allowed_providers = sorted(providers) if providers is not None else sorted(REAL_RENDER_PROVIDERS)
    with session_factory() as db:
        rows = db.scalars(
            select(ProductionSeries)
            .where(ProductionSeries.provider.in_(allowed_providers),
                   ProductionSeries.status.in_(["QUEUED", "RUNNING"]))
            .order_by(ProductionSeries.created_at, ProductionSeries.id)
        ).all()
        target = next(
            (row for row in rows
             if _series_is_stale(row, now)
             and not _series_lease_is_alive(db, row, now)
             and _series_run_is_active(db, row)),
            None,
        )
        if target is None:
            return None
        target_id = target.id
    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        # The same guard as the cheap read: a series whose renderer still holds
        # an active GPU lease is never handed to another worker.
        live = db.get(ProductionSeries, target_id)
        if live is None or _series_lease_is_alive(db, live, now):
            return None
        result = db.execute(
            update(ProductionSeries)
            .where(ProductionSeries.id == target_id, stale_clause)
            .values(
                worker_id=worker_id,
                status="RUNNING",
                heartbeat_at=now,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                started_at=target.started_at or now,
                state_version=target.state_version + 1,
            )
        )
        if result.rowcount != 1:
            return None
        db.flush()
        return db.get(ProductionSeries, target_id)


def renew_series(session_factory, series_id: str, worker_id: str, *, lease_seconds: int = SERIES_LEASE_SECONDS) -> bool:
    """Extend the ownership proof of a running series.

    A paused series still belongs to its owner: the pause is a request that the
    owner observes between shots, not a handover.  Stopping the heartbeat here
    would let a second worker claim a series whose renderer is still running.
    """
    now = utcnow()
    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        if series is None or series.worker_id != worker_id:
            return False
        if series.status not in {"RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED"}:
            return False
        series.heartbeat_at = now
        series.lease_expires_at = now + timedelta(seconds=lease_seconds)
        return True


def record_series_lease(session_factory, series_id: str, worker_id: str, lease_id: str) -> None:
    """Persist the exclusive GPU lease that the series currently holds.

    The lease is the proof of life of a running series.  When the owning worker
    dies, a reconciliation must be able to tell "the renderer is still alive"
    from "nothing is running any more" by reading this column, so it is written
    when the lease is admitted and cleared only when the lease is released.
    """
    with session_factory.begin() as db:
        series = _owned_series(db, series_id, worker_id)
        if series is None:
            return
        series.lease_id = lease_id
        series.state_version += 1


class SeriesHeartbeat:
    """Keep the ownership proof of a running series alive.

    The series is the unit two Workers compete for, so the proof of life must
    not depend on a shot finishing.  A worker that dies stops renewing, and
    the series becomes claimable again instead of staying locked forever.
    """

    def __init__(self, factory, series_id, worker_id, *, interval=SERIES_HEARTBEAT_SECONDS,
                 lease_seconds=SERIES_LEASE_SECONDS):
        from threading import Event

        self.factory, self.series_id, self.worker_id = factory, series_id, worker_id
        self.interval, self.lease_seconds = interval, lease_seconds
        self._stop = Event()
        self._thread = None
        self.error = False

    def _pulse(self) -> bool:
        return renew_series(self.factory, self.series_id, self.worker_id, lease_seconds=self.lease_seconds)

    def _run(self):
        from sqlalchemy.exc import OperationalError

        while not self._stop.wait(self.interval):
            try:
                if not self._pulse():
                    self.error = True
                    self._stop.set()
                    return
            except Exception as exc:
                if isinstance(exc, OperationalError) and (
                    "database is locked" in str(exc).lower() or "database is busy" in str(exc).lower()
                ):
                    # Another writer briefly held SQLite. The series lease is
                    # proof of life, not a lock test; retry on the next beat.
                    logger.warning("series_heartbeat_deferred series_id=%s reason=database_locked", self.series_id)
                    continue
                self.error = True
                self._stop.set()
                return

    def __enter__(self):
        from threading import Thread

        if not self._pulse():
            raise HTTPException(409, "PRODUCTION_SERIES_CLAIM_LOST")
        self._thread = Thread(target=self._run, name="shine-production-series-heartbeat", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)


def _owned_series(db, series_id: str, worker_id: str) -> ProductionSeries | None:
    series = db.get(ProductionSeries, series_id)
    if series is None or series.worker_id != worker_id:
        return None
    return series


def _correct_completed_series_to_review(db, series, blocked_item) -> bool:
    """Undo an incorrect completion: a series with a blocked shot is not complete.

    A terminal series normally keeps its outcome, but a completion that was
    merged before its shots were decided is wrong, not history: a blocked shot
    means the run did not finish.  The correction is explicit and is only
    reported as a change when the row really changed.
    """
    failure_code = blocked_item.failure_code or "SERIES_SHOT_NEEDS_REVIEW"
    if series.status == "NEEDS_REVIEW" and series.failure_code == failure_code:
        return False
    series.status = "NEEDS_REVIEW"
    series.failure_code = failure_code
    series.finished_at = utcnow()
    series.state_version += 1
    from shine.services import add_audit

    add_audit(
        db,
        "orchestrator",
        "SERIES_COMPLETION_CORRECTED",
        "production_series",
        series.id,
        {"failure_code": failure_code, "previous_status": "COMPLETED"},
        project_id=series.project_id,
    )
    return True


def _set_series_state(db, series_id: str, worker_id: str, *, status: str, failure_code: str | None = None,
                       note: str | None = None, finalization_state: str | None = None) -> None:
    series = _owned_series(db, series_id, worker_id)
    if series is None:
        return
    if series.status in {"COMPLETED", "FAILED", "CANCELLED"} and series.status != status:
        # A terminal series keeps its outcome.  A late worker transition must
        # not rewrite a cancellation or a finished run.
        return
    series.status = status
    series.state_version += 1
    series.failure_code = failure_code
    if finalization_state is not None:
        series.finalization_state = finalization_state
    if note is not None:
        series.finalization_note = note[:2000]
    if status in {"COMPLETED", "FAILED", "CANCELLED", "NEEDS_REVIEW"}:
        series.finished_at = utcnow()


def _record_item_creation_failure(
    db, series_id: str, item_id: str, worker_id: str, error: HTTPException,
) -> ProductionSeries | None:
    """Keep the failed shot and the compiler's reason even if no job was created."""
    from shine.h3.rulebook import summarize_rule_report
    from shine.services import add_audit

    series = _owned_series(db, series_id, worker_id)
    item = db.get(ProductionSeriesItem, item_id)
    if series is None or series.status != "RUNNING" or item is None or item.series_id != series_id or item.job_id:
        return None
    rule_summary = summarize_rule_report(error.detail)
    if rule_summary is not None:
        code = rule_summary["code"]
        message: Any = rule_summary["message"]
        details: Any = {
            "rulepack_id": rule_summary.get("rulepack_id"),
            "violations": rule_summary["violations"],
            "next_step": rule_summary["next_step"],
        }
    else:
        detail = error.detail if isinstance(error.detail, dict) else {"message": error.detail}
        code = detail.get("code") or detail.get("message")
        message = detail.get("message")
        details = detail.get("details")
    if not isinstance(code, str) or not code.isupper() or len(code) > 64 or not code.replace("_", "").isalnum():
        code = "SERIES_ITEM_JOB_BLOCKED"
    item.status = "BLOCKED"
    item.failure_code = code
    _set_series_state(db, series_id, worker_id, status="NEEDS_REVIEW", failure_code=code)
    add_audit(db, worker_id, "SERIES_ITEM_JOB_BLOCKED", "production_series_item", item.id,
              {"code": code, "message": message, "details": details},
              project_id=series.project_id)
    return series


# ---------------------------------------------------------------------------
# Item progression
# ---------------------------------------------------------------------------


def _item_is_done(item: ProductionSeriesItem, job: Job | None) -> bool:
    if item.status in {"PASSED", "CANCELLED"}:
        return True
    if job is None:
        return False
    return job.status == "PASSED" and not job.stale


def _source_items(
    db,
    item: ProductionSeriesItem,
    items: list[ProductionSeriesItem],
) -> list[tuple[str, ProductionSeriesItem | None, str | None, str | None]]:
    """Resolve photographed sources as ``(role, earlier item, shot id, explicit job id)``."""
    shot = db.get(Shot, item.shot_id)
    if shot is None:
        return []
    spec = ShotSpec.model_validate(shot.spec)
    mode = spec.continuity.mode.value
    if mode == "cut":
        return []
    earlier = {row.shot_id: row for row in items if row.position < item.position}
    preceding = next((row for row in earlier.values() if row.position == item.position - 1), None)
    if mode == "same_scene_cut":
        return [
            (intent.role_slot, earlier.get(intent.shot_id), intent.shot_id, intent.job_id)
            for intent in same_scene_cut_source_intents(
                db, shot.project_id, spec, preceding_shot_id=preceding.shot_id if preceding else None,
            )
        ]
    prev_shot_id = spec.continuity.previous_shot_id or (preceding.shot_id if preceding else None)
    return [("primary", earlier.get(prev_shot_id), prev_shot_id, spec.continuity.previous_job_id)]


def _source_item(db, item: ProductionSeriesItem, items: list[ProductionSeriesItem]):
    """Resolve declared earlier shots without substituting an unrelated take."""
    deps = _source_items(db, item, items)
    return deps[0][1] if deps else None


def _run_source_job_for_shot(
    db,
    series: ProductionSeries,
    shot: Shot,
    *,
    target_shot_id: str | None = None,
    explicit_job_id: str | None = None,
) -> Job | None:
    """Resolve a prior shot only through the owning run's own completed items."""
    from shine.production.models import ProductionRunBatch, ProductionRunEpisode
    from shine.production.runner import run_owned_passed_jobs

    batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.series_id == series.id))
    if batch is None:
        return None
    episodes = list(db.scalars(
        select(ProductionRunEpisode).where(ProductionRunEpisode.run_id == batch.run_id)
        .order_by(ProductionRunEpisode.position)
    ))
    ordered = [shot_id for episode in episodes for shot_id in episode.shot_ids]
    if ordered.count(shot.id) != 1:
        raise HTTPException(409, "CONTINUITY_RUN_SHOT_AMBIGUOUS")
    position = ordered.index(shot.id)
    spec = ShotSpec.model_validate(shot.spec)
    source_shot_id = target_shot_id or spec.continuity.previous_shot_id or (ordered[position - 1] if position else None)
    if not source_shot_id or source_shot_id not in ordered[:position]:
        raise HTTPException(409, "CONTINUITY_RUN_SOURCE_NOT_PRIOR")
    source = run_owned_passed_jobs(db, batch.run_id, episodes).get(source_shot_id)
    if source is None:
        raise HTTPException(409, "CONTINUITY_RUN_SOURCE_NOT_PASSED")
    if explicit_job_id and explicit_job_id != source.id:
        raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_MISMATCH")
    return source


def _run_source_job(db, series: ProductionSeries, shot: Shot) -> Job | None:
    spec = ShotSpec.model_validate(shot.spec)
    return _run_source_job_for_shot(
        db, series, shot,
        target_shot_id=spec.continuity.previous_shot_id,
        explicit_job_id=spec.continuity.previous_job_id,
    )


def _resolve_item_sources(
    db,
    series: ProductionSeries,
    item: ProductionSeriesItem,
    shot: Shot,
) -> list[tuple[str, Job]]:
    spec = ShotSpec.model_validate(shot.spec)
    mode = spec.continuity.mode.value
    if mode != "same_scene_cut":
        return [("primary", _resolve_item_source(db, series, item, shot))]

    from shine.media.continuity import _latest_passed_job_for_shot

    items = _items(db, series.id)
    deps = _source_items(db, item, items)
    resolved: list[tuple[str, Job]] = []
    for role_slot, dep_item, dep_shot_id, explicit_job_id in deps:
        source = db.get(Job, dep_item.job_id) if dep_item and dep_item.job_id else None
        if source is None:
            source = _run_source_job_for_shot(
                db, series, shot,
                target_shot_id=dep_shot_id,
                explicit_job_id=explicit_job_id,
            )
        if source is None and explicit_job_id:
            source = db.get(Job, explicit_job_id)
        if source is None and dep_shot_id:
            source = _latest_passed_job_for_shot(db, series.project_id, dep_shot_id)
        if source is None or source.project_id != series.project_id or source.status != "PASSED" or source.stale:
            raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_NOT_PASSED")
        src_shot = db.get(Shot, source.shot_id)
        if src_shot is None or source.shot_revision != src_shot.revision:
            raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_NOT_PASSED")
        if (dep_shot_id and dep_shot_id != source.shot_id) or (explicit_job_id and explicit_job_id != source.id):
            raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_MISMATCH")
        resolved.append((role_slot, source))
    return resolved


def _resolve_item_source(db, series: ProductionSeries, item: ProductionSeriesItem, shot: Shot) -> Job:
    spec = ShotSpec.model_validate(shot.spec)
    previous_item = _source_item(db, item, _items(db, series.id))
    source = db.get(Job, previous_item.job_id) if previous_item and previous_item.job_id else None
    if source is None:
        source = _run_source_job(db, series, shot)
    if source is None and spec.continuity.previous_job_id:
        source = db.get(Job, spec.continuity.previous_job_id)
    if source is None:
        # A series that is not owned by a production run resolves its source
        # from the project ledger: the last job that really produced the
        # declared previous shot.  It is never a guess and never a mock.
        from shine.media.continuity import continuity_source_job

        try:
            source = continuity_source_job(db, series.project_id, spec)
        except ValueError:
            source = None
    if source is None or source.project_id != series.project_id or source.status != "PASSED" or source.stale:
        raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_NOT_PASSED")
    if ((spec.continuity.previous_shot_id and spec.continuity.previous_shot_id != source.shot_id)
            or (spec.continuity.previous_job_id and spec.continuity.previous_job_id != source.id)):
        raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_MISMATCH")
    return source


def _next_runnable_item(db, series_id: str) -> tuple[ProductionSeriesItem | None, Job | None]:
    """The first item of the series that can still run.

    A shot that needs review blocks only the shots that depend on it.  An
    independent shot of the same run continues, because a low-confidence
    judgement about one shot must not stop the whole production.
    """
    items = _items(db, series_id)
    for item in items:
        job = db.get(Job, item.job_id) if item.job_id else None
        if _item_is_done(item, job):
            continue
        if job is not None and job.status in {"FAILED", "NEEDS_REVIEW"}:
            item.status = "BLOCKED"
            item.failure_code = job.failure_code or "SERIES_SHOT_NEEDS_REVIEW"
            continue
        if _item_mode(db, item) != "cut":
            blocked_by_dep = False
            for _role_slot, dep_item, _dep_shot_id, _explicit_job in _source_items(db, item, items):
                if dep_item is not None:
                    source = db.get(Job, dep_item.job_id) if dep_item.job_id else None
                    if source is None or source.status != "PASSED" or source.stale:
                        item.status = "BLOCKED"
                        item.failure_code = "SERIES_SOURCE_NOT_PASSED"
                        blocked_by_dep = True
                        break
            if blocked_by_dep:
                continue
        return item, job
    return None, None


def _sync_items(db, series: ProductionSeries) -> None:
    """Refresh the item states from the real job states."""
    completed = 0
    for item in _items(db, series.id):
        job = db.get(Job, item.job_id) if item.job_id else None
        if job is None:
            continue
        if job.status == "PASSED" and not job.stale:
            item.status = "PASSED"
            item.failure_code = None
            completed += 1
        elif job.status in {"FAILED", "NEEDS_REVIEW"}:
            item.status = "BLOCKED"
            item.failure_code = job.failure_code
        elif job.status in {"QUEUED", "PLANNED", "READY"}:
            item.status = "QUEUED"
        else:
            item.status = "RUNNING"
    series.completed_count = completed


def _create_item_job(session_factory, series_id: str, item_id: str, *, settings, offline: bool = False):
    """Create the job of one series item, binding its continuity source(s).

    The source job(s) must already have passed; the dependency edges and the
    compiled prompt then reference those real jobs.
    """
    from shine.services import create_render_job

    source_slots: list[tuple[str, str]] = []
    next_first_job_id: str | None = None
    next_first_shot_id: str | None = None
    derivative_id = None
    derivative_ids: dict[str, str] = {}
    mode = "cut"
    start_s = None
    end_s = None
    with session_factory() as db:
        series = db.get(ProductionSeries, series_id)
        item = db.get(ProductionSeriesItem, item_id)
        shot = db.get(Shot, item.shot_id) if item else None
        if series is None or item is None or shot is None:
            raise HTTPException(409, "PRODUCTION_SERIES_ITEM_MISSING")
        if item.job_id:
            return item.job_id
        project_id = series.project_id
        if _item_mode(db, item, shot) != "cut":
            sources = _resolve_item_sources(db, series, item, shot)
            source_slots = [(role_slot, src.id) for role_slot, src in sources]
            spec = ShotSpec.model_validate(shot.spec)
            mode = spec.continuity.mode.value
            start_s, end_s = spec.continuity.reference_start_s, spec.continuity.reference_end_s
        from shine.director.package import frozen_shot_generation_for_series

        frozen_gen_pre, _, _ = frozen_shot_generation_for_series(db, series.id, shot.id)
        next_src = _resolve_item_next_first_frame_job(db, series, shot, frozen_gen_pre)
        if next_src is not None:
            next_first_job_id = next_src.id
            next_first_shot_id = next_src.shot_id
    if (source_slots or next_first_job_id) and not offline:
        from shine.h3.mode_policy import HELD_TAIL_MODES
        from shine.media.continuity import LATENT_TAIL_MODE, prepare_continuity_artifact
        from shine.services import continuity_refusal

        # A shot that continues the previous one takes that take's own final latent rows, never a
        # frame of it.  The other continuity modes keep deriving from the source's pixels.
        derivative_mode = LATENT_TAIL_MODE if mode in HELD_TAIL_MODES else mode
        try:
            for role_slot, src_id in source_slots:
                art_id = prepare_continuity_artifact(
                    session_factory,
                    settings,
                    project_id,
                    src_id,
                    derivative_mode,
                    start_s=start_s if role_slot in {"primary", "scene_anchor"} else None,
                    end_s=end_s if role_slot in {"primary", "scene_anchor"} else None,
                    role_slot=role_slot if mode == "same_scene_cut" else None,
                )
                derivative_ids[role_slot] = art_id
                if derivative_id is None:
                    derivative_id = art_id
            if next_first_job_id is not None:
                derivative_ids["next_first_frame"] = prepare_continuity_artifact(
                    session_factory,
                    settings,
                    project_id,
                    next_first_job_id,
                    "next_first_frame",
                )
        except ValueError as exc:
            raise HTTPException(409, continuity_refusal(str(exc))) from exc

    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        item = db.get(ProductionSeriesItem, item_id)
        if series is None or item is None:
            raise HTTPException(409, "PRODUCTION_SERIES_ITEM_MISSING")
        if item.job_id:
            return item.job_id
        project = db.get(Project, series.project_id)
        shot = db.get(Shot, item.shot_id)
        if project is None or shot is None:
            raise HTTPException(409, "PRODUCTION_SERIES_ITEM_MISSING")
        previous_job_id = None
        previous_shot_id = None
        anchor_job_id = None
        anchor_shot_id = None
        if _item_mode(db, item, shot) != "cut":
            sources = _resolve_item_sources(db, series, item, shot)
            if [(slot, src.id) for slot, src in sources] != source_slots:
                raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_CHANGED")
            by_slot = dict(sources)
            if "scene_anchor" in by_slot:
                anchor_job = by_slot["scene_anchor"]
                anchor_job_id = anchor_job.id
                anchor_shot_id = anchor_job.shot_id
                if prev_job := by_slot.get("prev_tail"):
                    previous_job_id = prev_job.id
                    previous_shot_id = prev_job.shot_id
            elif sources:
                primary_job = sources[0][1]
                previous_job_id = primary_job.id
                previous_shot_id = primary_job.shot_id
            elif item.position:
                preceding = next(row for row in _items(db, series.id) if row.position == item.position - 1)
                previous_shot_id = ShotSpec.model_validate(shot.spec).continuity.previous_shot_id or preceding.shot_id
        from shine.director.package import frozen_shot_generation_for_series

        frozen_gen, is_legacy_or_standalone, pkg_id = frozen_shot_generation_for_series(
            db, series.id, shot.id
        )
        verified_next = _resolve_item_next_first_frame_job(db, series, shot, frozen_gen)
        if (verified_next.id if verified_next is not None else None) != next_first_job_id:
            raise HTTPException(409, "PRODUCTION_SERIES_SOURCE_CHANGED")
        spec = _effective_spec(
            shot,
            previous_job_id=previous_job_id,
            previous_shot_id=previous_shot_id,
            anchor_job_id=anchor_job_id,
            anchor_shot_id=anchor_shot_id,
            next_job_id=next_first_job_id,
            next_shot_id=next_first_shot_id,
        )
        if not is_legacy_or_standalone and frozen_gen is None and series.generation_strategy is not None:
            raise HTTPException(409, {
                "code": "SHOT_GENERATION_CONTRACT_MISSING",
                "message": "导演包缺少该镜的逐镜冻结生成合同，拒绝重新自动路由。",
                "shot_id": shot.id,
                "package_id": pkg_id,
            })
        body = _create_body(series, shot)
        job, _meta = create_render_job(
            db, project, shot, body, settings=settings, offline=offline, spec=spec,
            continuity_artifact_id=derivative_id,
            continuity_artifact_ids=derivative_ids or None,
            series_item_id=item.id,
            frozen_generation=frozen_gen,
            # The series froze the Tela runtime its shots execute on; a shot the
            # Worker queues later runs on that runtime, not on the live binding.
            frozen_tela_runtime=series.frozen_tela_runtime,
        )
        item.job_id = job.id
        item.status = "QUEUED"
        series.current_job_id = job.id
        series.current_item_id = item.id
        series.state_version += 1
        return job.id


# ---------------------------------------------------------------------------
# Finalization
# ---------------------------------------------------------------------------


def record_finalization_intent(session_factory, series_id: str, worker_id: str, lease_id: str | None,
                                coordinator) -> None:
    """Persist the intent to release before any external action happens.

    After this row is written, a crash leaves a durable trace of what was
    being released, so a later reconciliation can tell "never started" from
    "started and interrupted".
    """
    identity = None
    supervisor = getattr(coordinator, "replacement", None)
    if supervisor is not None:
        identity = {
            "instance_id": getattr(supervisor, "instance_id", None),
            "url": getattr(supervisor, "_url", None),
        }
    with session_factory.begin() as db:
        series = _owned_series(db, series_id, worker_id)
        if series is None:
            return
        series.finalization_state = "FINALIZING"
        series.lease_id = lease_id or series.lease_id
        series.renderer_identity = identity
        series.state_version += 1


def mark_series_released(db, series_id: str, worker_id: str) -> None:
    """Record that the renderer and its exclusive lease are gone.

    The series status itself is decided by the caller from the real shot
    outcomes, so this only records the physical release.  Only the recorded
    owner may mark it, because clearing another worker's lease would destroy
    the proof that the renderer is still alive.
    """
    series = db.get(ProductionSeries, series_id)
    if series is None:
        return
    if series.worker_id and series.worker_id != worker_id:
        return
    series.finalization_state = "RELEASED"
    series.lease_id = None
    series.state_version += 1


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def run_production_series(
    session_factory,
    worker_id: str,
    series_id: str,
    *,
    settings,
    recipe,
    review_configs,
    max_shots: int = 16,
    comfy_service=None,
    comfy_client=None,
    semantic_reviewer=None,
    asr_reviewer=None,
    offline: bool = False,
) -> dict[str, Any]:
    """Drive one production series behind a single managed renderer.

    The first unfinished shot owns a fresh managed startup.  Every following
    shot continues the same fenced renderer through the idle keeper's lease
    transfer, so the exclusive GPU lease is never released between two shots
    of the same run.
    """
    from shine.worker import _run_managed_loop, _run_managed_tela_loop

    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        if series is None or series.worker_id != worker_id:
            return {"status": "NOT_OWNED", "shots": []}
        series_provider = str(series.provider or "comfyui")
        items = _items(db, series.id)
        if not items:
            return {"status": "EMPTY", "shots": []}

    shots: list[str] = []
    current_job_id: str | None = None

    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        _sync_items(db, series)
        item, job = _next_runnable_item(db, series_id)
        if item is None:
            blocked = [row for row in _items(db, series_id) if row.status == "BLOCKED"]
            if blocked:
                # A shot that waits for a human blocks the series.  The run is
                # not finished: it is waiting for the decision that only the
                # human may make.
                _set_series_state(db, series_id, worker_id, status="NEEDS_REVIEW",
                                  failure_code=blocked[0].failure_code or "SERIES_SHOT_NEEDS_REVIEW")
                return {"status": "NEEDS_REVIEW", "shots": shots}
            _set_series_state(db, series_id, worker_id, status="COMPLETED")
            return {"status": "COMPLETED", "shots": shots}
        if job is None:
            # The shot still needs its job; its source must have passed first.
            pass
        else:
            current_job_id = job.id

    if current_job_id is None:
        # Create the job of the first unfinished item, then run the series.
        with session_factory.begin() as db:
            series = db.get(ProductionSeries, series_id)
            _sync_items(db, series)
            item, job = _next_runnable_item(db, series_id)
            item_id = item.id
        try:
            current_job_id = _create_item_job(session_factory, series_id, item_id, settings=settings, offline=offline)
        except HTTPException as exc:
            with session_factory.begin() as db:
                series = _record_item_creation_failure(db, series_id, item_id, worker_id, exc)
                if series is not None and not series.lease_id and not series.renderer_identity:
                    # The first job never existed, so this worker did not start a renderer.
                    series.worker_id = None
                    series.lease_expires_at = None
                    series.heartbeat_at = None
            return {"status": "NEEDS_REVIEW", "shots": shots, "reason": str(exc.detail)}

    def resolve_next(previous_job_id: str) -> str | None:
        """Create and name the next shot of the series, or end the run."""
        with session_factory.begin() as db:
            series = db.get(ProductionSeries, series_id)
            if series is None or series.status != "RUNNING":
                return None
            _sync_items(db, series)
            item, job = _next_runnable_item(db, series_id)
            if item is None:
                return None
            if job is None:
                item_id = item.id
            else:
                item_id = None
        if item_id is None:
            return job.id
        try:
            return _create_item_job(session_factory, series_id, item_id, settings=settings, offline=offline)
        except HTTPException as exc:
            logger.error("production_series_item_blocked series_id=%s reason=%s", series_id, exc.detail)
            with session_factory.begin() as db:
                _record_item_creation_failure(db, series_id, item_id, worker_id, exc)
            return None

    try:
        heartbeat = SeriesHeartbeat(session_factory, series_id, worker_id)
        with heartbeat:
            if series_provider == "tela":
                from shine.tela.client import TelaClient

                shots = _run_managed_tela_loop(
                    session_factory, worker_id,
                    settings=settings, max_shots=max_shots,
                    tela_client=comfy_client if isinstance(comfy_client, TelaClient) else None,
                    semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                    first_job_id=current_job_id,
                    next_job_id=resolve_next,
                    on_shot_complete=lambda job_id, coordinator_: _after_shot(
                        session_factory, series_id, worker_id, job_id,
                    ),
                    series_id=series_id,
                )
            else:
                shots = _run_managed_loop(
                    session_factory, worker_id,
                    settings=settings, recipe=recipe, review_configs=review_configs, max_shots=max_shots,
                    comfy_service=comfy_service, comfy_client=comfy_client,
                    semantic_reviewer=semantic_reviewer, asr_reviewer=asr_reviewer,
                    first_job_id=current_job_id,
                    next_job_id=resolve_next,
                    on_shot_complete=lambda job_id, coordinator_: _after_shot(
                        session_factory, series_id, worker_id, job_id,
                    ),
                    series_id=series_id,
                )
        if heartbeat.error:
            # The ownership proof was lost while the run was going on.  The
            # shots that were produced stay, but this worker must not decide
            # the outcome of a series it no longer owns.
            with session_factory.begin() as db:
                _set_series_state(db, series_id, worker_id, status="NEEDS_REVIEW",
                                  failure_code="SERIES_OWNERSHIP_LOST")
            return {"status": "NEEDS_REVIEW", "shots": shots, "reason": "SERIES_OWNERSHIP_LOST"}
    except Exception as exc:
        # The refusal that stopped the run is the only useful thing to report:
        # "HTTPException" alone says nothing about which guard fired, and the
        # operator cannot act on it.  Keep the named code and the traceback.
        detail = getattr(exc, "detail", None)
        named = detail if isinstance(detail, str) else (detail or {}).get("code") if isinstance(detail, dict) else None
        reason = str(named or type(exc).__name__)[:120]
        from shine.comfyops.scheduler import is_resource_busy_refusal

        if is_resource_busy_refusal(exc):
            # The GPU belongs to another line right now.  Nothing failed and no
            # human decision is needed, so the series goes back to its own queue:
            # claimable again, with its unfinished shot and its queued job untouched.
            logger.info("production_series_waiting series_id=%s reason=%s", series_id, reason)
            with session_factory.begin() as db:
                series = _owned_series(db, series_id, worker_id)
                if series is not None and series.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
                    series.status = "QUEUED"
                    series.worker_id = None
                    series.lease_expires_at = None
                    series.heartbeat_at = None
                    series.failure_code = None
                    series.state_version += 1
            return {"status": "QUEUED", "shots": shots, "reason": reason}
        logger.error("production_series_failed series_id=%s error_type=%s reason=%s",
                     series_id, type(exc).__name__, reason, exc_info=True)
        with session_factory.begin() as db:
            _set_series_state(db, series_id, worker_id, status="NEEDS_REVIEW",
                              failure_code=f"SERIES_EXECUTION_FAILED:{reason}")
        return {"status": "NEEDS_REVIEW", "shots": shots, "reason": reason}

    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        _sync_items(db, series)
        if series is not None and series.status == "CANCEL_REQUESTED":
            # The run asked for a cancellation.  The current submission has
            # settled and the managed loop released the renderer, so the series
            # reaches its terminal cancellation now — never a blind stop above.
            for item in _items(db, series_id):
                if item.status in {"PENDING", "QUEUED"}:
                    item.status = "CANCELLED"
                    item.failure_code = "RUN_CANCELLED"
                    job = db.get(Job, item.job_id) if item.job_id else None
                    if job is not None and job.status == "QUEUED":
                        job.stale = True
            _set_series_state(db, series_id, worker_id, status="CANCELLED", failure_code="RUN_CANCELLED")
            cancel_orders_for_series(db, series_id)
            return {"status": "CANCELLED", "shots": shots}
        if series is not None and series.status == "PAUSE_REQUESTED":
            # The user asked for a pause.  The finished shots stay, the rest of
            # the series stays claimable, and the renderer and the lease are
            # released by the managed loop.
            _set_series_state(db, series_id, worker_id, status="PAUSED", failure_code=None)
            series.control_reason = series.control_reason or "USER_PAUSED"
            return {"status": "PAUSED", "shots": shots}
        if series is not None and series.status == "NEEDS_REVIEW":
            # A later item's creation failure was recorded inside resolve_next.
            # Keep its reason after release instead of replacing it with SERIES_INCOMPLETE.
            if series.finalization_state == "RELEASED":
                series.worker_id = None
                series.lease_expires_at = None
                series.heartbeat_at = None
            return {"status": "NEEDS_REVIEW", "shots": shots, "reason": series.failure_code}
        item, job = _next_runnable_item(db, series_id)
        blocked = [row for row in _items(db, series_id) if row.status == "BLOCKED"]
        if item is None and not blocked:
            status = "COMPLETED"
            failure_code = None
        elif item is None:
            status = "NEEDS_REVIEW"
            failure_code = blocked[0].failure_code or "SERIES_SHOT_NEEDS_REVIEW"
        else:
            status = "NEEDS_REVIEW"
            failure_code = (job.failure_code if job is not None else None) or "SERIES_INCOMPLETE"
        _set_series_state(db, series_id, worker_id, status=status, failure_code=failure_code)
        if status == "COMPLETED":
            try:
                enqueue_auto_delivery(db, series)
            except DeliveryBlock as exc:
                logger.error(
                    "auto_delivery_enqueue_blocked series_id=%s code=%s", series_id, exc.code
                )
    return {"status": status, "shots": shots}


def _after_shot(session_factory, series_id: str, worker_id: str, job_id: str) -> None:
    """Record the outcome of one finished shot on its series."""
    with session_factory.begin() as db:
        series = _owned_series(db, series_id, worker_id)
        if series is None:
            return
        _sync_items(db, series)
        series.current_job_id = job_id
        series.state_version += 1
        job = db.get(Job, job_id)
        if job is None or job.status != "PASSED" or job.stale:
            return

        # The run card derives passed shots from the ledger, so its progress
        # clock must advance when a real shot passes even though its six-shot
        # batch is still running. Otherwise the UI says "no recent progress"
        # while the counter visibly increases.
        from shine.production.models import ProductionRun, ProductionRunBatch, ProductionRunEvent

        batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.series_id == series.id))
        run = db.get(ProductionRun, batch.run_id) if batch else None
        if run is None or run.status not in {"QUEUED", "RUNNING"}:
            return
        now = utcnow()
        run.last_progress_at = now
        run.state_version += 1
        db.add(ProductionRunEvent(
            run_id=run.id,
            project_id=run.project_id,
            kind="SHOT_PASSED",
            message="真实制作镜头已通过生产门禁",
            payload={"batch_key": batch.batch_key, "series_id": series.id,
                     "shot_id": job.shot_id, "job_id": job.id},
            created_at=now,
        ))


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def reconcile_series(session_factory, worker_id: str) -> int:
    """Bring series rows that a dead worker left behind back into a known state.

    A series whose owner stopped renewing is either resumable (its unfinished
    shot can simply continue) or blocked.  It is never silently forgotten, and
    an uncertain external submission is never resubmitted by this path.
    """
    now = utcnow()
    changed = 0
    stop_plans: list[tuple[str, str, str, dict]] = []
    with session_factory.begin() as db:
        rows = db.scalars(
            select(ProductionSeries).where(
                ProductionSeries.status.in_(["RUNNING", "QUEUED", "COMPLETED"])
            )
        ).all()
        for series in rows:
            if series.status == "COMPLETED":
                # A completed series whose shots were not all decided when the
                # outcome was merged is inconsistent.  The shots have since been
                # decided, so the series is finished here: the lease it still
                # claims is gone, and its delivery may now be assembled.
                _sync_items(db, series)
                blocked = [row for row in _items(db, series.id) if row.status == "BLOCKED"]
                if blocked:
                    if _correct_completed_series_to_review(db, series, blocked[0]):
                        changed += 1
                    continue
                if series.completed_count < series.shot_count:
                    continue
                if series.finalization_state != "RELEASED" or series.lease_id:
                    series.finalization_state = "RELEASED"
                    series.lease_id = None
                    series.state_version += 1
                    changed += 1
                try:
                    enqueue_auto_delivery(db, series)
                except DeliveryBlock as exc:
                    logger.error(
                        "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                    )
                continue
            if series.status == "RUNNING" and not _series_is_stale(series, now):
                continue
            _sync_items(db, series)
            item, job = _next_runnable_item(db, series.id)
            if item is None and not [row for row in _items(db, series.id) if row.status == "BLOCKED"]:
                lease = db.get(ResourceLease, series.lease_id) if series.lease_id else None
                if lease is None or lease.status == "RELEASED":
                    # The GPU lease is already gone, so the series outcome is
                    # merged here without touching any renderer.
                    series.status = "COMPLETED"
                    series.finished_at = now
                    series.lease_id = None
                    series.finalization_state = "RELEASED"
                    series.state_version += 1
                    changed += 1
                    try:
                        enqueue_auto_delivery(db, series)
                    except DeliveryBlock as exc:
                        logger.error(
                            "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                        )
                    continue
                # The exclusive GPU lease is still held.  A series may only
                # claim "RELEASED" when that lease is really released, and the
                # release needs the renderer that owned it to be provably gone.
                record = _renderer_startup_for_lease(db, lease.id)
                if record is None:
                    continue
                stop_plans.append((series.id, lease.id, lease.owner, record))
                continue
            if series.status == "RUNNING":
                # The owner is gone.  The GPU lease is the real proof of life.
                if series.lease_id:
                    lease = db.get(ResourceLease, series.lease_id)
                    if _series_lease_is_alive(db, series, now):
                        # The renderer is still alive and fenced; leave it alone
                        # and let the lease keeper finish or reconcile it.
                        continue
                    if lease is not None and lease.status == "ACTIVE":
                        lease.status = "RECONCILE_REQUIRED"
                series.worker_id = None
                series.status = "QUEUED"
                series.state_version += 1
                changed += 1
        # A release that was interrupted between the intent and the release
        # left the series in FINALIZING.  The lease is reconciled above; the
        # series must not stay in a state that nobody reads again.
        interrupted = db.scalars(
            select(ProductionSeries).where(
                ProductionSeries.finalization_state == "FINALIZING",
                ProductionSeries.status.in_(["RUNNING", "QUEUED", "NEEDS_REVIEW"]),
            )
        ).all()
        for series in interrupted:
            if _series_lease_is_alive(db, series, now):
                continue
            series.finalization_state = "RECONCILE_REQUIRED"
            series.state_version += 1
            changed += 1
    # The renderer that owned the exclusive lease is stopped outside the
    # writer transaction, and the lease release and the series transition then
    # commit together.  A renderer that cannot be proven gone keeps its lease
    # for reconciliation instead of pretending the GPU was released.
    changed += _release_finished_series_leases(session_factory, stop_plans)
    # A series whose shots are all done but whose renderer was stranded
    # mid-handoff is finished here, outside the transaction that stops it.
    changed += reconcile_abandoned_series(session_factory)
    return changed


def _release_finished_series_leases(
    session_factory, plans: list[tuple[str, str, str, dict]]
) -> int:
    """Release the exclusive GPU lease of a finished series and close it.

    The renderer is stopped only when its process identity and named-group
    ownership still prove that it belongs to this run; a renderer that is
    already gone is confirmed by its free loopback port.  The lease release
    and the ``COMPLETED`` transition commit in one transaction, so a crash can
    never leave a released lease behind a series that still claims to hold it.
    """
    from shine.comfyops.scheduler import ResourceScheduler

    changed = 0
    for series_id, lease_id, lease_owner, record in plans:
        stopped, reason = _stop_owned_renderer(record)
        if not stopped:
            logger.warning(
                "series_lease_release_blocked series_id=%s reason=%s", series_id, reason
            )
            continue
        with session_factory.begin() as db:
            series = db.get(ProductionSeries, series_id)
            lease = db.get(ResourceLease, lease_id)
            if (
                series is None
                or series.status not in {"RUNNING", "QUEUED"}
                or lease is None
                or lease.owner != lease_owner
                or lease.status not in {"ACTIVE", "RECONCILE_REQUIRED"}
            ):
                continue
            _sync_items(db, series)
            item, _job = _next_runnable_item(db, series.id)
            blocked = [row for row in _items(db, series.id) if row.status == "BLOCKED"]
            if item is not None or blocked:
                continue
            ResourceScheduler().release(db, lease.id, lease.owner, reconciled=True)
            series.status = "COMPLETED"
            series.failure_code = None
            series.finished_at = utcnow()
            series.lease_id = None
            series.finalization_state = "RELEASED"
            series.completed_count = series.shot_count
            series.state_version += 1
            from shine.services import add_audit

            add_audit(
                db, "comfy-worker", "SERIES_RECONCILED_RELEASE", "production_series", series.id,
                {"lease_id": lease_id, "renderer_stopped": True, "resubmitted": False},
                project_id=series.project_id,
            )
            try:
                enqueue_auto_delivery(db, series)
            except DeliveryBlock as exc:
                logger.error(
                    "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                )
        changed += 1
    return changed


def _renderer_startup_for_lease(db, lease_id: str) -> dict | None:
    """The startup record that launched the renderer owning this lease."""
    from shine.comfyops.handoff_startup import startup_record_for_lease

    return startup_record_for_lease(db, lease_id)


def _stop_owned_renderer(record: dict, *, timeout_s: float = 20.0) -> tuple[bool, str]:
    """Stop a renderer only after proving it still belongs to the recorded group."""
    import time

    from shine.comfyops.installer import process_identity
    from shine.comfyops.owned_process import inspect_named_group, terminate_named_group
    from shine.comfyops.renderer_supervisor import windows_port_listeners

    process = record.get("process") or {}
    pid, birth, job_name = process.get("pid"), process.get("birth"), process.get("job_name")
    port = record.get("port")
    if (type(pid) is not int or pid <= 0 or not isinstance(birth, str) or not birth
            or not isinstance(job_name, str) or not job_name):
        return False, "RENDERER_IDENTITY_MISSING"

    def alive() -> bool:
        try:
            return process_identity(pid) == birth
        except (OSError, ValueError):
            return False

    def port_busy() -> bool:
        try:
            return bool(port) and bool(windows_port_listeners(int(port)))
        except (OSError, ValueError):
            return True

    if alive():
        try:
            owned = inspect_named_group(job_name, pid, birth)
        except OSError:
            owned = False
        if not owned:
            return False, "RENDERER_OWNERSHIP_UNVERIFIED"
        try:
            terminate_named_group(job_name)
        except Exception as exc:  # noqa: BLE001 - a failed stop keeps the lease blocked
            return False, f"RENDERER_STOP_FAILED:{type(exc).__name__}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not alive() and not port_busy():
            return True, "STOPPED"
        time.sleep(1.0)
    return False, "RENDERER_STOP_UNCONFIRMED"


def reconcile_abandoned_series(session_factory) -> int:
    """Finish a series whose shots all passed but whose renderer was stranded.

    A worker that lost its claim during a handoff can leave a series in
    ``NEEDS_REVIEW`` with an already-passed shot and a ``RECONCILE_REQUIRED``
    GPU lease. The renderer recorded by that lease is stopped only when its
    process identity and named-group ownership are still provable, and the
    lease release commits together with the series' ``COMPLETED`` transition.
    Nothing here resubmits a shot.
    """
    from shine.comfyops.models import ResourceLease
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.models import AppSetting

    now = utcnow()
    plans: list[tuple[str, str, str, dict]] = []
    completed_without_lease = 0
    with session_factory.begin() as db:
        rows = db.scalars(
            select(ProductionSeries).where(ProductionSeries.status == "NEEDS_REVIEW")
        ).all()
        for series in rows:
            if not series.lease_id:
                # The renderer and lease were already released; only the
                # outcome record was left behind by a lost ownership proof.
                _sync_items(db, series)
                item, _job = _next_runnable_item(db, series.id)
                blocked = [row for row in _items(db, series.id) if row.status == "BLOCKED"]
                if item is None and not blocked and series.finalization_state == "RELEASED":
                    series.status = "COMPLETED"
                    series.failure_code = None
                    series.finished_at = now
                    series.completed_count = series.shot_count
                    series.state_version += 1
                    from shine.services import add_audit

                    add_audit(
                        db, "comfy-worker", "SERIES_OUTCOME_RECONCILED", "production_series", series.id,
                        {"lease_id": None, "reason": "OWNERSHIP_PROOF_LOST_AFTER_RELEASE"},
                        project_id=series.project_id,
                    )
                    try:
                        enqueue_auto_delivery(db, series)
                    except DeliveryBlock as exc:
                        logger.error(
                            "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                        )
                    completed_without_lease += 1
                continue
            lease = db.get(ResourceLease, series.lease_id)
            if lease is not None and lease.status == "RELEASED":
                # The exclusive lease was already released (e.g. a user abandon
                # of an uncertain take, then an explicit complete selection):
                # the outcome may be merged without touching any renderer.
                _sync_items(db, series)
                item, _job = _next_runnable_item(db, series.id)
                blocked = [row for row in _items(db, series.id) if row.status == "BLOCKED"]
                if item is None and not blocked:
                    series.status = "COMPLETED"
                    series.failure_code = None
                    series.finished_at = now
                    series.lease_id = None
                    series.finalization_state = "RELEASED"
                    series.completed_count = series.shot_count
                    series.state_version += 1
                    from shine.services import add_audit

                    add_audit(
                        db, "comfy-worker", "SERIES_OUTCOME_RECONCILED", "production_series", series.id,
                        {"lease_id": lease.id, "reason": "LEASE_RELEASED_OUTCOME_MERGED"},
                        project_id=series.project_id,
                    )
                    try:
                        enqueue_auto_delivery(db, series)
                    except DeliveryBlock as exc:
                        logger.error(
                            "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                        )
                    completed_without_lease += 1
                continue
            if lease is None or lease.status not in {"RECONCILE_REQUIRED", "ACTIVE"}:
                continue
            if lease.status == "ACTIVE" and lease.expires_at and lease.expires_at > now:
                continue
            _sync_items(db, series)
            item, _job = _next_runnable_item(db, series.id)
            blocked = [row for row in _items(db, series.id) if row.status == "BLOCKED"]
            if item is not None or blocked:
                continue
            record = _renderer_startup_for_lease(db, lease.id)
            if record is None:
                continue
            plans.append((series.id, lease.id, lease.owner, record))

    changed = completed_without_lease
    for series_id, lease_id, lease_owner, record in plans:
        stopped, reason = _stop_owned_renderer(record)
        if not stopped:
            logger.warning("series_renderer_reconcile_blocked series_id=%s reason=%s", series_id, reason)
            continue
        with session_factory.begin() as db:
            series = db.get(ProductionSeries, series_id)
            lease = db.get(ResourceLease, lease_id)
            if (series is None or series.status != "NEEDS_REVIEW" or lease is None
                    or lease.owner != lease_owner or lease.status not in {"RECONCILE_REQUIRED", "ACTIVE"}):
                continue
            _sync_items(db, series)
            item, _job = _next_runnable_item(db, series.id)
            if item is not None or [row for row in _items(db, series.id) if row.status == "BLOCKED"]:
                continue
            ResourceScheduler().release(db, lease.id, lease.owner, reconciled=True)
            activation = None
            if series.current_job_id:
                from shine.models import JobAttempt

                attempt = db.scalar(
                    select(JobAttempt)
                    .where(JobAttempt.job_id == series.current_job_id)
                    .order_by(JobAttempt.attempt_no.desc())
                )
                if attempt is not None:
                    activation = db.get(AppSetting, "renderer-activation:" + attempt.id)
            if activation is not None and isinstance(activation.value, dict) \
                    and activation.value.get("stage") == "RECONCILE_REQUIRED":
                activation.value = {
                    **activation.value,
                    "stage": "RECONCILE_COMPLETE",
                    "last_confirmed_stage": "RECONCILE_REQUIRED",
                    "reconciled_at": utcnow().isoformat(),
                    "reconciliation": {"action": "released", "renderer_stopped": True},
                }
            series.status = "COMPLETED"
            series.failure_code = None
            series.finished_at = utcnow()
            series.lease_id = None
            series.finalization_state = "RELEASED"
            series.completed_count = series.shot_count
            series.state_version += 1
            from shine.services import add_audit

            add_audit(
                db, "comfy-worker", "SERIES_RECONCILED_RELEASE", "production_series", series.id,
                {"lease_id": lease_id, "renderer_stopped": True, "resubmitted": False},
                project_id=series.project_id,
            )
            try:
                enqueue_auto_delivery(db, series)
            except DeliveryBlock as exc:
                logger.error(
                    "auto_delivery_enqueue_blocked series_id=%s code=%s", series.id, exc.code
                )
        changed += 1
    return changed


def cancel_series_in_session(
    db, series_id: str, *, reason: str = "SERIES_CANCELLED", actor: str = "user",
) -> str:
    """Cancel a series inside an open session.

    A series that already renders cannot be cancelled by fiat: its external
    submission may still be running, and that outcome must be reconciled
    rather than guessed.  Only the shots that were never submitted are
    cancelled here.
    """
    series = db.get(ProductionSeries, series_id)
    if series is None:
        raise HTTPException(404, "Production series not found")
    if series.status in {"COMPLETED", "FAILED", "CANCELLED"}:
        return series.status
    from shine.production.runner import _series_has_inflight_work

    if _series_has_inflight_work(db, series):
        raise HTTPException(409, "PRODUCTION_SERIES_EXTERNAL_WORK_UNRECONCILED")
    series.status = "CANCELLED"
    series.failure_code = reason
    series.finished_at = utcnow()
    series.state_version += 1
    for item in _items(db, series.id):
        if item.status in {"PENDING", "QUEUED"}:
            item.status = "CANCELLED"
            item.failure_code = reason
            # A cancelled item's queued job must not stay claimable: the series
            # owns it, so the ordinary queue would otherwise render it alone.
        job = db.get(Job, item.job_id) if item.job_id else None
        if job is not None and job.status == "QUEUED":
            job.stale = True
            # A WAITING reservation has never acquired the GPU. Release it
            # only when the queued job's ledger proves there was no external
            # submit intent, attempt, prompt id or persisted artifact. This
            # clears cancelled pre-submit work from the serial queue without
            # inferring that any active model was unloaded.
            lease = db.scalar(select(ResourceLease).where(ResourceLease.owner == "h3:" + job.id))
            submit_intent = db.scalar(select(AuditEvent.id).where(
                AuditEvent.project_id == series.project_id,
                AuditEvent.entity_type == "job",
                AuditEvent.entity_id == job.id,
                AuditEvent.event_type == "COMFY_SUBMIT_INTENT",
            ).limit(1))
            attempt = db.scalar(select(JobAttempt.id).where(JobAttempt.job_id == job.id).limit(1))
            artifact = db.scalar(select(MediaArtifact.id).where(MediaArtifact.job_id == job.id).limit(1))
            not_sent_proven = (
                lease is not None and lease.status == "WAITING"
                and job.provider == "comfyui" and not job.lease_owner and not job.lease_expires_at
                and not job.provider_job_id and not job.artifact_id
                and attempt is None and artifact is None and submit_intent is None
            )
            if not_sent_proven:
                from shine.comfyops.scheduler import ResourceScheduler

                ResourceScheduler().release(db, lease.id, lease.owner)
                lease.expires_at = utcnow()
                from shine.services import add_audit

                add_audit(
                    db, actor, "RESOURCE_LEASE_RELEASED_PRE_SUBMIT", "resource_lease", lease.id,
                    {"owner_job_id": job.id, "series_id": series.id,
                     "external_submission": "NOT_SENT_PROVEN", "attempt_count": 0,
                     "reason": reason, "gpu_was_acquired": False},
                    project_id=series.project_id,
                )
    cancel_orders_for_series(db, series.id)
    return series.status


def cancel_series(session_factory, series_id: str, *, reason: str = "SERIES_CANCELLED") -> str:
    """Cancel a series that has not started rendering yet."""
    with session_factory.begin() as db:
        return cancel_series_in_session(db, series_id, reason=reason)


def pause_series(session_factory, series_id: str) -> str:
    with session_factory.begin() as db:
        series = db.get(ProductionSeries, series_id)
        if series is None:
            raise HTTPException(404, "Production series not found")
        if series.status == "RUNNING":
            # A running series owns a live renderer; pausing it must not
            # pretend the hardware was released.
            series.status = "PAUSE_REQUESTED"
        elif series.status == "QUEUED":
            series.status = "PAUSED"
        series.state_version += 1
        return series.status


def peek_series_resume_plan(db, series: ProductionSeries) -> dict[str, Any]:
    """Single read-only verdict of how a ``NEEDS_REVIEW`` series can resume.

    Returns ``{"resumable": False, "reason": ...}`` when external work is still
    unreconciled or no runnable shot remains (waiting for a retake in ⑦), or
    ``{"resumable": True, "kind": "COMPLETE_SERIES" | "REQUEUE_SERIES", ...}``
    when the series can either merge completion or safely continue at its next
    unsubmitted/runnable shot.
    """
    from shine.production.runner import _series_has_inflight_work

    if _series_has_inflight_work(db, series):
        return {"resumable": False, "reason": "PRODUCTION_SERIES_EXTERNAL_WORK_UNRECONCILED"}

    items = _items(db, series.id)
    jobs = {
        job.id: job
        for job in db.scalars(select(Job).where(Job.id.in_([i.job_id for i in items if i.job_id]))).all()
    } if any(i.job_id for i in items) else {}

    passed_item_shots: set[str] = set()
    blocked_items: list[ProductionSeriesItem] = []
    next_item: ProductionSeriesItem | None = None
    next_job: Job | None = None

    for item in items:
        job = jobs.get(item.job_id) if item.job_id else None
        if _item_is_done(item, job):
            if job is not None and job.status == "PASSED" and not job.stale:
                passed_item_shots.add(item.shot_id)
            continue
        if job is not None and job.status in {"FAILED", "NEEDS_REVIEW"}:
            blocked_items.append(item)
            continue
        if _item_mode(db, item) != "cut":
            dep_blocked = False
            for _role_slot, dep_item, _dep_shot_id, _explicit_job in _source_items(db, item, items):
                if dep_item is not None:
                    source = jobs.get(dep_item.job_id) if dep_item.job_id else None
                    if source is None or source.status != "PASSED" or source.stale:
                        blocked_items.append(item)
                        dep_blocked = True
                        break
            if dep_blocked:
                continue
        if next_item is None:
            next_item = item
            next_job = job

    if next_item is None and not blocked_items:
        return {"resumable": True, "kind": "COMPLETE_SERIES", "blocked_items": [], "next_item": None, "next_job": None}
    if next_item is None:
        return {"resumable": False, "reason": "SERIES_NO_RUNNABLE_ITEMS", "blocked_items": blocked_items,
                "next_item": None, "next_job": None}
    return {
        "resumable": True,
        "kind": "REQUEUE_SERIES",
        "blocked_items": blocked_items,
        "next_item": next_item,
        "next_job": next_job,
    }


def resume_series_in_session(db, series_id: str, *, actor: str = "user") -> str:
    """Revive a paused - or provably settled review - series at its first unfinished shot.

    A ``NEEDS_REVIEW`` series whose external questions the ledger already
    closed (settled failures, released lease, no live renderer) is waiting for
    a person, not for evidence: this explicit operator action requeues it so
    the Worker continues with the remaining shots while the settled history
    stays untouched.  Anything genuinely unresolved still refuses by name
    (2026-11-18 P5: a review series previously had no recovery path at all).
    """
    series = db.get(ProductionSeries, series_id)
    if series is None:
        raise HTTPException(404, "Production series not found")
    if series.status in {"COMPLETED", "FAILED", "CANCELLED"}:
        raise HTTPException(409, "This production series is already finished")
    if series.status not in {"PAUSED", "PAUSE_REQUESTED", "NEEDS_REVIEW"}:
        raise HTTPException(409, "This production series is not paused")
    from_status = series.status
    if series.status == "NEEDS_REVIEW":
        plan = peek_series_resume_plan(db, series)
        if plan.get("reason") == "PRODUCTION_SERIES_EXTERNAL_WORK_UNRECONCILED":
            raise HTTPException(409, "PRODUCTION_SERIES_EXTERNAL_WORK_UNRECONCILED")
        _sync_items(db, series)
        if plan.get("kind") == "COMPLETE_SERIES":
            series.status = "COMPLETED"
            series.failure_code = None
            series.finished_at = utcnow()
            series.control_reason = None
            series.lease_id = None
            series.worker_id = None
            series.lease_expires_at = None
            series.heartbeat_at = None
            series.finalization_state = "RELEASED"
            series.completed_count = series.shot_count
            series.state_version += 1
            from shine.services import add_audit

            add_audit(db, actor, "SERIES_OUTCOME_RECONCILED", "production_series", series.id,
                      {"reason": "RESUMED_WITH_ALL_ITEMS_SETTLED", "from_status": from_status},
                      project_id=series.project_id)
            return series.status
        # The dead run's bookkeeping belongs to the review record, not to the
        # revived queue entry.
        series.failure_code = None
        series.finished_at = None
        series.control_reason = None
        series.lease_id = None
        series.worker_id = None
        series.lease_expires_at = None
        series.heartbeat_at = None
        series.status = "QUEUED"
        kept_owner = False
    else:
        # A series whose owner still holds an unexpired lease is still alive:
        # its renderer may be running.  Handing it to another worker would let
        # two workers decide the same series, so the owner keeps it.
        kept_owner = bool(
            series.worker_id
            and series.lease_expires_at is not None
            and series.lease_expires_at > utcnow()
        )
        if kept_owner:
            series.status = "RUNNING"
        else:
            series.status = "QUEUED"
            series.worker_id = None
            series.lease_expires_at = None
    series.state_version += 1
    from shine.services import add_audit

    add_audit(db, actor, "PRODUCTION_SERIES_RESUMED", "production_series", series.id,
              {"kept_owner": kept_owner, "from_status": from_status},
              project_id=series.project_id)
    return series.status


def resume_series(session_factory, series_id: str) -> str:
    """Resume a paused series without taking it away from a living owner."""
    with session_factory.begin() as db:
        return resume_series_in_session(db, series_id)
