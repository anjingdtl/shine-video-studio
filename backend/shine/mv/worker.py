"""MV production handler executed inside Shine's sole resident Worker.

Single-executor guarantees:
- Claims one ``MVProductionRun`` at a time inside ``shine.db`` and settles it in exactly one
  place (``_settle_mv_run``) - the same function that closes a run a dead Worker left behind.
- Holds ONE shared exclusive GPU lease (``mv:<run_id>:<attempt>``) and ONE managed ComfyUI
  process across all queued jobs of the run, releasing both cleanly when done.
- Persists submit intent + ``prompt_graph_sha256`` BEFORE calling ``/prompt``, persists
  ``prompt_id`` immediately after the ACK, and parks an uncertain outcome at ``NEEDS_REVIEW``
  with its identity kept, never resubmitting it.
- Waits for a busy GPU by handing the run back to the queue: waiting is neither a failure
  nor a pause, and the Worker's own poll cadence claims the run again.
- Only settles a run it still owns, so a run the user resumed or cancelled meanwhile is
  never overwritten by a stale settlement.
- Adopts a finished take only through the single candidate adjudication in ``shine.mv.service``.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select, text
from sqlalchemy.orm import sessionmaker

from shine.comfy.client import ComfySubmissionUncertain
from shine.comfy.vram_guard import video_latent_frames
from shine.config import Settings
from shine.foundation.h3 import (
    H3ExecutionError,
    H3ReferenceInput,
    MotionLoraSpec,
    StyleLoraError,
    StyleLoraSpec,
    evaluate_style_lora_selection,
    extract_continuity_video_segment,
    extract_last_frame_png,
    verify_frozen_motion_loras,
)
from shine.models import utcnow
from shine.mv import MV_RETIRED_CONTINUITY_MESSAGE, MV_RETIRED_CONTINUITY_MODES
from shine.mv.driver import MVNativeDriver, MVSegmentRenderSpec
from shine.mv.managed_renderer import managed_mv_comfyui
from shine.mv.models import (
    MV_CLAIMED_RUN_STATUSES,
    MV_IN_FLIGHT_JOB_STATUSES,
    MVJobAttempt,
    MVProductionRun,
    MVRenderJob,
)
from shine.mv.service import (
    adopt_passed_candidate,
    continuity_source_problem,
    mv_project_root,
)
from shine.mv.timeline import (
    MV_LATENT_HOLD_FRAMES,
    MVRenderWindowPlan,
    MVTimelineError,
    latent_tail_rows,
)
from shine.platform_gpu import inspect_gpu_status
from shine.services import add_audit

logger = logging.getLogger("shine.mv.worker")

# Refusals that mean "the GPU ledger is not clear yet", as opposed to a blocked runtime.
_GPU_WAIT_CODES = {"GPU_BUSY_OTHER_LINE", "GPU_RECONCILE_REQUIRED"}


def _settle_in_flight_job(db, job: MVRenderJob, now) -> None:
    """Close a job found ``SUBMITTING``/``RUNNING`` when its Worker lets go of the run.

    The submit intent is written before ``/prompt`` is ever called, so an attempt with
    neither an intent nor an external id provably never left this machine and is simply
    queued again.  Anything past that boundary may be running in ComfyUI: it is parked for
    review with its identity kept, never resubmitted.
    """
    attempts = db.scalars(
        select(MVJobAttempt).where(
            MVJobAttempt.job_id == job.id, MVJobAttempt.status.in_(MV_IN_FLIGHT_JOB_STATUSES)
        )
    ).all()
    if not job.provider_job_id and not any(
        attempt.submit_intent_at is not None or attempt.prompt_id for attempt in attempts
    ):
        for attempt in attempts:
            attempt.status = "FAILED"
            attempt.error_code = "MV_ATTEMPT_INTERRUPTED_BEFORE_SUBMIT"
            attempt.error_detail = "Worker 在落盘提交意图前中断，请求从未发送到 ComfyUI。"
            attempt.updated_at = now
        job.status = "QUEUED"
        job.state_version += 1
        job.updated_at = now
        return
    for attempt in attempts:
        attempt.status = "NEEDS_REVIEW"
        attempt.error_code = attempt.error_code or "MV_WORKER_INTERRUPTED_IN_FLIGHT"
        attempt.updated_at = now
    job.status = "NEEDS_REVIEW"
    job.failure_code = job.failure_code or "MV_WORKER_INTERRUPTED_IN_FLIGHT"
    job.failure_detail = job.failure_detail or (
        "Worker 在 MV 任务执行期间中断，外部结果未知；已挂起等待核对，禁止自动重投。"
    )
    job.state_version += 1
    job.updated_at = now


def _settle_mv_run(
    db, run: MVProductionRun, jobs: list[MVRenderJob], *, recovering: bool = False
) -> None:
    """The one settlement of an MV run.

    Applies control requests at a job boundary, keeps unsettled work reviewable, and decides
    the run's status from its jobs.  The Worker's own ``finally`` and crash recovery both
    come here, so a run that finished normally and a run a dead Worker left behind are
    closed by the same rules.
    """
    now = utcnow()
    for job in jobs:
        if job.status in MV_IN_FLIGHT_JOB_STATUSES:
            _settle_in_flight_job(db, job, now)
    if run.status == "CANCEL_REQUESTED":
        for job in jobs:
            if job.status == "QUEUED":
                job.status = "CANCELLED"
                job.state_version += 1
                job.updated_at = now

    has_queued = any(job.status == "QUEUED" for job in jobs)
    if any(job.status == "NEEDS_REVIEW" for job in jobs):
        # An unknown submission outranks a pause or a cancel: it stays until the user decides.
        run.status = "NEEDS_REVIEW"
    elif run.status == "CANCEL_REQUESTED":
        run.status = "CANCELLED"
    elif jobs and all(job.status == "PASSED" for job in jobs):
        run.status = "COMPLETED"
    elif run.status == "PAUSE_REQUESTED" and has_queued:
        run.status = "PAUSED"
    elif has_queued and (recovering or run.status == "QUEUED"):
        # Already back in the queue (resumed by the user, or recovered after a crash): the next
        # claim resumes at the first unfinished job.  Nothing here may turn it into a pause.
        run.status = "QUEUED"
    elif run.error_code or any(job.status in {"FAILED", "BLOCKED"} for job in jobs) or not has_queued:
        run.status = "FAILED"
        # A failed run never submits what it had left queued: those jobs are closed as never
        # sent, instead of showing as waiting forever inside a batch that will not continue.
        for job in jobs:
            if job.status == "QUEUED":
                job.status = "FAILED"
                job.failure_code = run.error_code or "MV_RUN_FAILED_BEFORE_SUBMIT"
                job.failure_detail = "所属批次已失败，未提交到 ComfyUI。"
                job.state_version += 1
                job.updated_at = now
        # A run that failed because one of its jobs did says so for the same reason.
        failed = next((job for job in jobs if job.status == "FAILED"), None)
        run.error_code = run.error_code or (failed.failure_code if failed is not None else None)
        run.error_detail = run.error_detail or (failed.failure_detail if failed is not None else None)
    else:
        run.status = "PAUSED"

    # Nobody drives a settled batch.  A run parked for review keeps only the lease it held, as
    # the evidence the release decision checks; the physical lease itself is released by the
    # managed renderer when the Worker leaves it.
    run.worker_id = None
    if run.status != "NEEDS_REVIEW":
        run.lease_id = None
        run.lease_owner = None
    run.updated_at = now


def _ordered_jobs(db, run_id: str) -> list[MVRenderJob]:
    return list(
        db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)).all()
    )


def recover_mv_interrupted_runs(session_factory: sessionmaker, worker_id: str) -> int:
    """Settle runs a Worker is no longer driving, without ever resubmitting.

    This Worker is the only MV executor, so a run still claimed by another worker id - or one
    that still carries a ``SUBMITTING``/``RUNNING`` job - was left behind by a Worker that
    went away.  Its in-flight jobs are parked for review unless provably unsubmitted, and the
    run then goes through the same settlement as a run that has just finished.
    """
    not_mine = or_(MVProductionRun.worker_id.is_(None), MVProductionRun.worker_id != worker_id)
    claimed_elsewhere = select(MVProductionRun.id).where(
        MVProductionRun.status.in_(MV_CLAIMED_RUN_STATUSES), not_mine
    )
    stranded = (
        select(MVRenderJob.run_id)
        .join(MVProductionRun, MVRenderJob.run_id == MVProductionRun.id)
        .where(MVRenderJob.status.in_(MV_IN_FLIGHT_JOB_STATUSES), not_mine)
    )
    with session_factory() as db:
        run_ids = list(db.scalars(claimed_elsewhere.union(stranded)).all())
    if not run_ids:
        return 0

    recovered = 0
    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        for run_id in run_ids:
            run = db.get(MVProductionRun, run_id)
            if run is None:
                continue
            _settle_mv_run(db, run, _ordered_jobs(db, run.id), recovering=True)
            recovered += 1
    return recovered


def _claim_mv_run(session_factory: sessionmaker, worker_id: str) -> tuple[str, str] | None:
    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        run = db.scalar(
            select(MVProductionRun)
            .where(MVProductionRun.status.in_(("QUEUED", "PENDING")))
            .order_by(MVProductionRun.created_at)
            .limit(1)
        )
        if run is None:
            return None
        run.status = "RUNNING"
        run.worker_id = worker_id
        run.updated_at = utcnow()
        return run.id, run.project_id


def _held_tail_latent(settings: Settings, src_job: MVRenderJob) -> H3ReferenceInput:
    """The upstream take's own final latent rows, exactly as its renderer saved them."""
    rel = src_job.tail_latent_path
    path = (settings.data_dir / rel).resolve() if rel else None
    if path is None or not path.is_file():
        raise H3ExecutionError(
            "MV_HOLD_SOURCE_LATENT_MISSING",
            "上游任务没有保存尾段潜变量（它早于钉住续写功能渲染，或渲染器未保存），无法原样续写。请重拍上游段。",
        )
    if (
        not src_job.tail_latent_sha256
        or latent_tail_rows(path) != video_latent_frames(MV_LATENT_HOLD_FRAMES)
    ):
        raise H3ExecutionError(
            "MV_HOLD_SOURCE_LATENT_INVALID",
            "上游任务的尾段潜变量与钉住续写需要的不一致，无法原样续写。请重拍上游段。",
        )
    return H3ReferenceInput(
        family="latent",
        path=path,
        # One name per project, replaced by every take: the renderer offers no way to delete an
        # upload, and a name per take would leave one file in its input root for every join.
        filename=f"shine_mv_hold_{src_job.project_id[:8]}.latent",
        content_type="application/octet-stream",
        sha256=str(src_job.tail_latent_sha256),
        role_label="Previous Segment Tail Latent",
    )


def _build_job_references(
    db,
    settings: Settings,
    job: MVRenderJob,
) -> tuple[list[H3ReferenceInput], int | None, Path | None, H3ReferenceInput | None]:
    """Assemble the references plus whatever the continuity mode takes from the upstream take.

    The last element is the ``latent_hold`` tail: the upstream take's own final latent rows, kept
    as they were sampled, so the take continues after them instead of drawing them again.
    """
    refs: list[H3ReferenceInput] = []
    if str(job.continuity_mode or "") in MV_RETIRED_CONTINUITY_MODES:
        # A job frozen under a retired strategy is never re-interpreted as "independent":
        # silently rendering it as a plain cut would be exactly the downgrade the retirement
        # forbids.  It stops here by name and has to be re-shot on the current engine.
        raise H3ExecutionError("MV_CONTINUITY_RETIRED", MV_RETIRED_CONTINUITY_MESSAGE)
    for item in job.reference_manifest_json or []:
        path = Path(str(item["path"]))
        refs.append(
            H3ReferenceInput(
                family=str(item.get("family") or "image"),
                path=path,
                filename=str(item.get("filename") or path.name),
                content_type=str(item.get("content_type") or "image/png"),
                sha256=str(item.get("sha256") or ""),
                role_label=str(item.get("name") or item.get("role") or ""),
            )
        )

    first_frame_guide_slot: int | None = None
    prev_video_path: Path | None = None
    hold_latent: H3ReferenceInput | None = None
    if job.continuity_mode != "independent" and job.continuity_source_job_id:
        # The upstream take must still sit on its segment in the current timeline.
        problem = continuity_source_problem(db, job)
        if problem is not None:
            raise H3ExecutionError(
                "MV_CONTINUITY_SOURCE_UNAVAILABLE",
                f"第 {job.ordinal} 段无法提取接续参考：{problem}",
            )
        src_job = db.get(MVRenderJob, job.continuity_source_job_id)
        assert src_job is not None and src_job.trimmed_video_path is not None
        src_video = (settings.data_dir / src_job.trimmed_video_path).resolve()
        prev_video_path = src_video
        cont_dir = mv_project_root(settings, job.project_id) / "continuity" / job.id
        if job.continuity_mode == "latent_hold":
            hold_latent = _held_tail_latent(settings, src_job)
        # Both derivatives go to H3 exactly as the upstream take ended.  The guide exists so the
        # opening frame equals the upstream's real final frame; shifting it toward any other
        # exposure turns the cut it is meant to hide into a visible brightness step (measured
        # 2026-12-10: pulling an 80-luma final frame to the chain root's 59-luma mean put a
        # -24 luma step on the cut).
        if job.continuity_mode == "internal_cut":
            tail_png = cont_dir / f"tail_from_{src_job.id[:8]}.png"
            extract_last_frame_png(src_video, tail_png, ffmpeg_path=settings.ffmpeg_path)
            tail_sha = hashlib.sha256(tail_png.read_bytes()).hexdigest()
            refs.append(
                H3ReferenceInput(
                    family="image",
                    path=tail_png,
                    filename=tail_png.name,
                    content_type="image/png",
                    sha256=tail_sha,
                    role_label="Previous Segment Final Frame",
                )
            )
            first_frame_guide_slot = sum(1 for r in refs if r.family == "image")
        if job.continuity_mode == "video_context":
            ctx_mp4 = cont_dir / f"ctx_from_{src_job.id[:8]}.mp4"
            extract_continuity_video_segment(
                src_video,
                ctx_mp4,
                role_slot="prev_tail",
                ffmpeg_path=settings.ffmpeg_path,
                ffprobe_path=settings.ffprobe_path,
            )
            ctx_sha = hashlib.sha256(ctx_mp4.read_bytes()).hexdigest()
            refs.append(
                H3ReferenceInput(
                    family="video",
                    path=ctx_mp4,
                    filename=ctx_mp4.name,
                    content_type="video/mp4",
                    sha256=ctx_sha,
                    role_label="Previous Segment Context Clip",
                    soundtrack=False,
                )
            )
    return refs, first_frame_guide_slot, prev_video_path, hold_latent


def _record_run_settled(db, run: MVProductionRun, jobs: list[MVRenderJob]) -> None:
    add_audit(
        db,
        "mv-worker",
        "MV_PRODUCTION_RUN_SETTLED",
        "mv_production_run",
        run.id,
        {
            "status": run.status,
            "passed": sum(1 for j in jobs if j.status == "PASSED"),
            "needs_review": sum(1 for j in jobs if j.status == "NEEDS_REVIEW"),
            "total": len(jobs),
        },
        project_id=run.project_id,
    )


def _gpu_ledger_busy(session_factory: sessionmaker, data_dir: Path) -> bool:
    """Read-only look at the one GPU ledger, taken before a run is claimed for it.

    A run claimed while the GPU is held would only be handed straight back to the queue, and
    every refused admission leaves a released lease row in the ledger all three lines share.  So
    the Worker reads that ledger first and claims only when it is free; admission itself stays
    the single arbiter and still decides the race it may lose.  A lease waiting for
    reconciliation counts as held: it is cleared by the Worker's own reconciliation tick or by
    the one release action, and an MV run never fails merely because it waited.
    """
    return bool(inspect_gpu_status(session_factory, data_dir)["busy"])


def run_mv_production_once(
    session_factory: sessionmaker,
    worker_id: str,
    *,
    settings: Settings,
    comfy_client=None,
    heartbeat_fn=None,
) -> str | None:
    """Claim and execute at most one queued MVProductionRun inside Shine's resident Worker.

    Returns ``None`` when there was nothing to run or when the run went back to the queue to
    wait for the GPU: the Worker's own poll cadance then decides when to look again, so a
    waiting run is never spun on and never settled as if it had paused.
    """

    if settings.render_provider != "comfyui" or settings.offline_simulation:
        return None

    if _gpu_ledger_busy(session_factory, settings.data_dir):
        return None

    claimed = _claim_mv_run(session_factory, worker_id)
    if claimed is None:
        return None
    run_id, project_id = claimed

    def _owned(db) -> MVProductionRun | None:
        """The run, only while this Worker still holds it and the user has not closed it."""
        run = db.get(MVProductionRun, run_id)
        if run is None or run.worker_id != worker_id or run.status in {"CANCELLED", "PAUSED"}:
            return None
        return run

    def _run_with_client(client, *, tela_instance=None) -> None:
        from shine.tela.binding import h3_runtime_drift
        from shine.tela.managed_server import assert_instance_ownership

        driver = MVNativeDriver()
        while True:
            with session_factory() as db:
                run = db.get(MVProductionRun, run_id)
                if run is None or run.status in {"PAUSE_REQUESTED", "CANCEL_REQUESTED", "CANCELLED", "PAUSED"}:
                    break
                next_job = db.scalar(
                    select(MVRenderJob)
                    .where(MVRenderJob.run_id == run_id, MVRenderJob.status == "QUEUED")
                    .order_by(MVRenderJob.ordinal)
                    .limit(1)
                )
                if next_job is None:
                    break
                job_id = next_job.id

            # Claim job & build spec
            attempt_id = ""
            with session_factory.begin() as db:
                db.execute(text("BEGIN IMMEDIATE"))
                job = db.get(MVRenderJob, job_id)
                if job is None or job.status != "QUEUED":
                    continue
                job.status = "SUBMITTING"
                job.attempt_count += 1
                job.state_version += 1
                job.updated_at = utcnow()
                att = MVJobAttempt(
                    job_id=job.id,
                    project_id=job.project_id,
                    attempt_no=job.attempt_count,
                    idempotency_key=f"{job.idempotency_key}:attempt:{job.attempt_count}",
                    status="SUBMITTING",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                db.add(att)
                db.flush()
                attempt_id = att.id

                try:
                    refs, guide_slot, prev_video_path, hold_latent = _build_job_references(db, settings, job)
                except H3ExecutionError as exc:
                    job.status = "FAILED"
                    job.failure_code = exc.code
                    job.failure_detail = exc.message
                    job.state_version += 1
                    job.updated_at = utcnow()
                    att.status = "FAILED"
                    att.error_code = exc.code
                    att.error_detail = exc.message
                    att.updated_at = utcnow()
                    continue

                window_plan = MVRenderWindowPlan(
                    target_frames=job.target_frames,
                    render_frames=job.render_frames,
                    trim_start_frame=job.trim_start_frame,
                    trim_frame_count=job.trim_frame_count,
                    pad_audio_frames=job.pad_audio_frames,
                    fps_num=job.fps_num,
                    fps_den=job.fps_den,
                    render_duration_s=job.render_frames * job.fps_den / float(job.fps_num),
                    target_duration_s=job.target_frames * job.fps_den / float(job.fps_num),
                )
                driving_abs = (settings.data_dir / job.driving_audio_path).resolve() if job.driving_audio_path else None
                planned_pre_roll_s = (
                    round(job.trim_start_frame * job.fps_den / float(job.fps_num), 3)
                    if job.continuity_mode == "internal_cut" and job.trim_start_frame > 0
                    else 0.0
                )
                frozen = job.production_facts_json or {}
                frozen_loras = frozen.get("frozen_loras") or {}
                frozen_motion = frozen_loras.get("motion_lora_resolution") or {}
                spec = MVSegmentRenderSpec(
                    tela_runtime=frozen.get("tela_runtime"),
                    tela_recipe_sha256=frozen.get("tela_recipe_sha256"),
                    workflow_recipe_sha256=job.workflow_recipe_sha256,

                    style_loras=tuple(StyleLoraSpec(**item) for item in frozen_loras.get("style_loras", ())),
                    motion_loras=tuple(MotionLoraSpec(**item) for item in frozen_motion.get("motion_loras", ())),
                    prompt_text=job.prompt_text,
                    prompt_sha256=job.prompt_sha256,
                    window_plan=window_plan,
                    width=job.width,
                    height=job.height,
                    seed=job.seed,
                    references=refs,
                    audio_lock_mode=job.audio_lock_mode,
                    driving_audio_path=driving_abs,
                    driving_audio_sha256=job.driving_audio_sha256,
                    first_frame_guide_slot=guide_slot,
                    continuity_mode=job.continuity_mode,
                    prev_video_path=prev_video_path,
                    planned_pre_roll_s=planned_pre_roll_s,
                    hold_latent=hold_latent,
                    job_id=job.id,
                    variant_id=job.variant_id,
                    accelerator_id=job.accelerator_id,
                    idempotency_key=att.idempotency_key,
                    extra_data={"shine_line": "mv", "mv_run_id": run_id, "mv_job_id": job.id},
                    ffmpeg_path=settings.ffmpeg_path,
                    ffprobe_path=settings.ffprobe_path,
                )
                cand_dir = mv_project_root(settings, job.project_id) / "candidates" / job.id
                raw_out = cand_dir / "raw_h3.mp4"
                trimmed_out = cand_dir / f"{job.segment_key}_{job.target_frames}f_video_only.mp4"

            def _on_before_submit(
                graph_sha: str,
                recipe_sha: str,
                _graph: dict[str, Any],
                *,
                _job_id: str = job_id,
                _attempt_id: str = attempt_id,
            ) -> None:
                now_i = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, _job_id)
                    a = db.get(MVJobAttempt, _attempt_id)
                    if j is not None:
                        j.prompt_graph_sha256 = graph_sha
                        j.workflow_recipe_sha256 = recipe_sha
                        j.updated_at = now_i
                    if a is not None:
                        a.prompt_graph_sha256 = graph_sha
                        a.workflow_recipe_sha256 = recipe_sha
                        a.submit_intent_at = now_i
                        a.updated_at = now_i

            def _on_submitted(
                prompt_id: str,
                *,
                _job_id: str = job_id,
                _attempt_id: str = attempt_id,
            ) -> None:
                now_s = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, _job_id)
                    a = db.get(MVJobAttempt, _attempt_id)
                    if j is not None:
                        j.status = "RUNNING"
                        j.provider_job_id = prompt_id
                        j.state_version += 1
                        j.updated_at = now_s
                    if a is not None:
                        a.status = "RUNNING"
                        a.prompt_id = prompt_id
                        a.submitted_at = now_s
                        a.updated_at = now_s

            def _finish(
                status: str,
                code: str | None,
                detail: str | None,
                *,
                _job_id: str = job_id,
                _attempt_id: str = attempt_id,
            ) -> None:
                now_x = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, _job_id)
                    a = db.get(MVJobAttempt, _attempt_id)
                    if j is not None:
                        j.status = status
                        j.failure_code = code
                        j.failure_detail = detail
                        j.state_version += 1
                        j.updated_at = now_x
                    if a is not None:
                        a.status = status
                        a.error_code = code
                        a.error_detail = detail
                        a.updated_at = now_x

            def _fail_from_worker_error(
                exc: Exception, *, _job_id: str = job_id, _attempt_id: str = attempt_id
            ) -> str:
                now_x = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, _job_id)
                    a = db.get(MVJobAttempt, _attempt_id)
                    sent = bool(j is not None and j.provider_job_id) or bool(
                        a is not None and (a.submit_intent_at is not None or a.prompt_id)
                    )
                    reason = f"{type(exc).__name__}: {exc}"
                    if sent:
                        status = "NEEDS_REVIEW"
                        detail = (
                            "任务执行期间发生内部错误，该任务已提交到 ComfyUI 的结果尚未可靠入账，"
                            f"需人工核对（不会自动重投）：{reason}"
                        )
                    else:
                        status = "FAILED"
                        detail = f"提交到 ComfyUI 之前发生内部错误：{reason}"
                    if j is not None:
                        j.status = status
                        j.failure_code = "MV_RUN_INTERNAL_ERROR"
                        j.failure_detail = detail
                        j.state_version += 1
                        j.updated_at = now_x
                    if a is not None:
                        a.status = status
                        a.error_code = "MV_RUN_INTERNAL_ERROR"
                        a.error_detail = detail
                        a.updated_at = now_x
                return status

            def _still_owns_mie() -> None:
                assert_instance_ownership(session_factory, tela_instance)
                if heartbeat_fn is not None:
                    heartbeat_fn()

            def _mie_cancelled() -> bool:
                with session_factory() as db:
                    current = db.get(MVProductionRun, run_id)
                    return bool(current and current.status in {"CANCEL_REQUESTED", "CANCELLED"})

            try:
                execution_options = {}
                if spec.tela_runtime or tela_instance is not None:
                    live = (getattr(tela_instance, "spec", None) or {}).get("model_identity")
                    drift = h3_runtime_drift(spec.tela_runtime, live)
                    if not tela_instance or drift:
                        raise H3ExecutionError("TELA_MIE_RUNTIME_DRIFT", "本段冻结的 Tela 与实际受管实例不同。",
                                               {"drift": drift})
                    _still_owns_mie()
                    execution_options["should_cancel"] = _mie_cancelled
                if spec.style_loras or spec.motion_loras:
                    # File identity and live visibility only. Never re-run the preset selector here.
                    info = client.object_info()
                    with session_factory() as db:
                        if spec.style_loras:
                            live = evaluate_style_lora_selection(
                                db, settings, spec.style_loras, variant_id=spec.variant_id, object_info=info,
                            )
                            # Like Manual4, resolve only the visible alias of the exact frozen SHA.
                            spec = replace(spec, style_loras=live)
                        if spec.motion_loras:
                            verify_frozen_motion_loras(db, settings, spec.motion_loras, object_info=info)
                    execution_options["object_info"] = info
                receipt = driver.execute(
                    client,
                    spec,
                    raw_output_path=raw_out,
                    trimmed_output_path=trimmed_out,
                    on_before_submit=_on_before_submit,
                    on_submitted=_on_submitted,
                    on_heartbeat=_still_owns_mie if tela_instance is not None else heartbeat_fn,
                    poll_timeout_s=window_plan.poll_timeout_s,
                    **execution_options,
                )
            except ComfySubmissionUncertain as exc:
                # The ACK could not be recovered by identity: the prompt may or may not be
                # queued.  Keep its identity, never resubmit, and stop here - later jobs may
                # be continuations of this one.
                _finish("NEEDS_REVIEW", "COMFY_SUBMISSION_UNCERTAIN", str(exc))
                break
            except (H3ExecutionError, MVTimelineError, StyleLoraError) as exc:
                _finish("FAILED", str(exc.code), exc.message)
                continue
            except Exception as exc:  # noqa: BLE001
                # The Worker itself failed on this job.  Past the submit boundary the prompt may
                # be running in ComfyUI: the take is parked for review with its identity and the
                # real error, never left ``RUNNING`` as if the Worker had died and never resent.
                # Before that boundary it provably never left this machine and has simply failed.
                if _fail_from_worker_error(exc) == "NEEDS_REVIEW":
                    break
                continue

            if receipt.status == "cancelled":
                _finish("CANCELLED", "RUN_CANCELLED", "已请求停止本段；受管渲染器释放后结算。")
                break
            if tela_instance is not None:
                _still_owns_mie()
            now_f = utcnow()
            job_status = ""
            try:
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, job_id)
                    a = db.get(MVJobAttempt, attempt_id)
                    if j is None:
                        break
                        j.provider_job_id = receipt.prompt_id or j.provider_job_id
                    j.prompt_graph_sha256 = receipt.prompt_graph_sha256 or j.prompt_graph_sha256
                    j.workflow_recipe_sha256 = receipt.workflow_recipe_sha256 or j.workflow_recipe_sha256
                    j.elapsed_seconds = receipt.elapsed_seconds
                    j.state_version += 1
                    j.updated_at = now_f
                    if receipt.status == "completed" and receipt.trimmed_video_path is not None:
                        j.status = "PASSED"
                        j.raw_video_path = (
                            receipt.raw_video_path.relative_to(settings.data_dir).as_posix()
                            if receipt.raw_video_path
                            else None
                        )
                        j.raw_video_sha256 = receipt.raw_video_sha256
                        j.trimmed_video_path = receipt.trimmed_video_path.relative_to(settings.data_dir).as_posix()
                        j.trimmed_video_sha256 = receipt.trimmed_video_sha256
                        if receipt.tail_latent_path is not None and receipt.tail_latent_path.is_file():
                            j.tail_latent_path = receipt.tail_latent_path.relative_to(settings.data_dir).as_posix()
                            j.tail_latent_sha256 = receipt.tail_latent_sha256
                        j.measured_frames = receipt.measured_frames
                        j.measured_width = receipt.measured_width
                        j.measured_height = receipt.measured_height
                        j.measured_fps = receipt.measured_fps
                        j.measured_duration_s = receipt.measured_duration_s
                        j.failure_code = None
                        j.failure_detail = None
                        if receipt.seam_analysis:
                            # Advisory review evidence only.  ``trim_start_frame`` is the frozen
                            # audio<->frame mapping of the request and is never rewritten here.
                            j.seam_analysis_json = receipt.seam_analysis
                            logger.info(
                                "mv_internal_cut_seam job_id=%s status=%s detected_frame=%s residual_frames=%s",
                                j.id,
                                receipt.seam_analysis.get("preroll_status"),
                                receipt.seam_analysis.get("detected_cut_frame"),
                                receipt.seam_analysis.get("preroll_residual_frames"),
                            )
                        if a is not None:
                            a.status = "SUCCEEDED"
                            a.updated_at = now_f
                    elif receipt.status == "timeout":
                        j.status = "NEEDS_REVIEW"
                        j.failure_code = receipt.error_code or "COMFY_RENDER_TIMEOUT"
                        j.failure_detail = receipt.error
                        if a is not None:
                            a.status = "NEEDS_REVIEW"
                            a.error_code = j.failure_code
                            a.error_detail = j.failure_detail
                            a.updated_at = now_f
                    else:
                        j.status = "FAILED"
                        j.failure_code = receipt.error_code or "MV_RENDER_FAILED"
                        j.failure_detail = receipt.error
                        if a is not None:
                            a.status = "FAILED"
                            a.error_code = j.failure_code
                            a.error_detail = j.failure_detail
                            a.updated_at = now_f
                    # First-candidate adoption goes through the single candidate adjudication:
                    # it fills a selection that is empty or no longer usable, and never
                    # replaces a take that is still current.
                    if j.status == "PASSED":
                        adopt_passed_candidate(db, j)
                    job_status = j.status
                if job_status == "NEEDS_REVIEW":
                    # Later jobs may continue from this one; leave them queued for the review.
                    break
            except Exception as exc:  # noqa: BLE001
                if _fail_from_worker_error(exc) == "NEEDS_REVIEW":
                    break
                continue

    try:
        with session_factory() as db:
            next_job = db.scalar(
                select(MVRenderJob)
                .where(MVRenderJob.run_id == run_id, MVRenderJob.status == "QUEUED")
                .order_by(MVRenderJob.ordinal).limit(1)
            )
            tela_runtime = (next_job.production_facts_json or {}).get("tela_runtime") if next_job else None
        # A resumed run whose jobs all finished settles below without booting a renderer.
        if next_job is not None:
            def _on_lease(lease_id: str, owner: str) -> None:
                with session_factory.begin() as db:
                    r = db.get(MVProductionRun, run_id)
                    if r is not None:
                        r.lease_id = lease_id
                        r.lease_owner = owner
                        r.updated_at = utcnow()

            # A new acquisition attempt needs a unique owner, as in the other lines.
            lease_owner = f"mv:{run_id}:{uuid4().hex[:8]}"
            if tela_runtime is not None:
                from shine.tela.managed_server import managed_tela_server

                with managed_tela_server(
                    session_factory, settings, purpose="tela_h3", owner=lease_owner,
                    on_lease_acquired=_on_lease, on_heartbeat=heartbeat_fn, frozen_runtime=tela_runtime,
                ) as instance:
                    _run_with_client(instance.client, tela_instance=instance)
            elif comfy_client is not None:
                _run_with_client(comfy_client)
            else:
                with managed_mv_comfyui(
                    session_factory, settings, settings.data_dir / "mv" / "_runtime",
                    owner=lease_owner, on_lease_acquired=_on_lease, on_heartbeat=heartbeat_fn,
                ) as (managed_client, _spec, _lease_id):
                    _run_with_client(managed_client)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": str(exc.detail), "message": str(exc.detail)}
        code = str(detail.get("code") or "MV_RUNTIME_BLOCKED")
        with session_factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            run = _owned(db)
            if run is not None:
                if code in _GPU_WAIT_CODES and run.status == "RUNNING":
                    # Waiting for the GPU is neither a failure nor a pause: hand the run back
                    # to the queue and let the Worker's own poll cadance claim it again.  A
                    # lease awaiting reconciliation is cleared by the reconciliation tick.
                    run.status = "QUEUED"
                    run.worker_id = None
                    run.error_code = None
                    run.updated_at = utcnow()
                elif code not in _GPU_WAIT_CODES:
                    run.error_code = code
                    run.error_detail = str(detail.get("message") or code)
                    run.updated_at = utcnow()
                # A GPU-busy refusal on a run the user just paused or cancelled is left as it
                # is, so the settlement below applies the user's request.
    except Exception as exc:  # noqa: BLE001
        logger.exception("mv_run_unhandled_error run_id=%s", run_id)
        with session_factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            run = _owned(db)
            if run is not None:
                run.error_code = "MV_RUN_INTERNAL_ERROR"
                run.error_detail = f"{type(exc).__name__}: {exc}"
                run.updated_at = utcnow()
    finally:
        settled = False
        with session_factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            run = _owned(db)
            if run is not None:
                jobs = _ordered_jobs(db, run_id)
                _settle_mv_run(db, run, jobs)
                _record_run_settled(db, run, jobs)
                settled = True
    return f"mv-run:{run_id}" if settled else None
