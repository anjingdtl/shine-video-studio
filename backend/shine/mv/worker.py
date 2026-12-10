"""MV production handler executed inside Shine's sole resident Worker.

Single-executor guarantees:
- Claims one ``MVProductionRun`` at a time inside ``shine.db``.
- Holds ONE shared exclusive GPU lease (``mv:<run_id>``) and ONE managed ComfyUI
  process across all queued segments of the run, releasing both cleanly when done.
- Persists submit intent + ``prompt_graph_sha256`` BEFORE calling ``/prompt``,
  persists ``prompt_id`` immediately after ACK, and transitions uncertain outcomes
  to ``NEEDS_REVIEW`` without ever blind-resubmitting.
- Automatically extracts real tail frames (or 2s video context) from passed
  upstream candidates strictly on demand when continuity is requested.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from shine.comfy.client import ComfySubmissionUncertain
from shine.config import Settings
from shine.foundation.h3 import (
    H3ExecutionError,
    H3ReferenceInput,
    extract_continuity_video_segment,
    extract_last_frame_png,
)
from shine.models import utcnow
from shine.mv.driver import MVNativeDriver, MVSegmentRenderSpec
from shine.mv.managed_renderer import managed_mv_comfyui
from shine.mv.models import (
    MV_IN_FLIGHT_JOB_STATUSES,
    MVJobAttempt,
    MVProductionRun,
    MVRenderJob,
    MVSegment,
)
from shine.mv.service import mv_project_root
from shine.mv.timeline import MVRenderWindowPlan
from shine.services import add_audit

logger = logging.getLogger("shine.mv.worker")


def recover_mv_interrupted_runs(session_factory: sessionmaker, worker_id: str) -> int:
    """Safely settle interrupted MV runs after a worker crash without blind-resubmitting."""
    recovered = 0
    now = utcnow()
    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        running = db.scalars(
            select(MVProductionRun).where(
                MVProductionRun.status.in_(("RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED")),
                MVProductionRun.worker_id != worker_id,
            )
        ).all()
        for run in running:
            jobs = db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run.id)).all()
            in_flight = [j for j in jobs if j.status in MV_IN_FLIGHT_JOB_STATUSES]
            for job in in_flight:
                job.status = "NEEDS_REVIEW"
                job.failure_code = job.failure_code or "MV_WORKER_CRASHED_IN_FLIGHT"
                job.failure_detail = (
                    job.failure_detail or "Worker 在 MV 任务执行期间退出，已挂起等待核对，禁止自动重投。"
                )
                job.state_version += 1
                job.updated_at = now
                for att in db.scalars(
                    select(MVJobAttempt).where(
                        MVJobAttempt.job_id == job.id,
                        MVJobAttempt.status.in_(("SUBMITTING", "RUNNING")),
                    )
                ).all():
                    att.status = "NEEDS_REVIEW"
                    att.error_code = job.failure_code
                    att.updated_at = now
            if any(j.status == "NEEDS_REVIEW" for j in jobs):
                run.status = "NEEDS_REVIEW"
            elif run.status == "CANCEL_REQUESTED":
                for j in jobs:
                    if j.status == "QUEUED":
                        j.status = "CANCELLED"
                        j.updated_at = now
                run.status = "CANCELLED"
            elif any(j.status == "QUEUED" for j in jobs):
                run.status = "QUEUED"
            else:
                run.status = "COMPLETED" if jobs and all(j.status == "PASSED" for j in jobs) else "FAILED"
            run.worker_id = None
            run.updated_at = now
            recovered += 1
    return recovered


def _settle_mv_run(db, run: MVProductionRun, jobs: list[MVRenderJob]) -> None:
    now = utcnow()
    if run.status == "CANCEL_REQUESTED":
        for j in jobs:
            if j.status == "QUEUED":
                j.status = "CANCELLED"
                j.state_version += 1
                j.updated_at = now
    has_queued = any(j.status == "QUEUED" for j in jobs)
    if any(j.status == "NEEDS_REVIEW" for j in jobs):
        run.status = "NEEDS_REVIEW"
    elif run.status == "CANCEL_REQUESTED":
        run.status = "CANCELLED"
    elif jobs and all(j.status == "PASSED" for j in jobs):
        run.status = "COMPLETED"
    elif run.status == "PAUSE_REQUESTED" and has_queued:
        run.status = "PAUSED"
    elif run.error_code or any(j.status in {"FAILED", "BLOCKED"} for j in jobs) or not has_queued:
        run.status = "FAILED"
    else:
        run.status = "PAUSED"
    if run.status != "NEEDS_REVIEW":
        run.worker_id = None
        run.lease_id = None
        run.lease_owner = None
    run.updated_at = now


def _build_job_references(
    db,
    settings: Settings,
    job: MVRenderJob,
) -> tuple[list[H3ReferenceInput], int | None, Path | None]:
    """Assemble hash-verified reference inputs plus optional real tail-frame / video continuity."""
    refs: list[H3ReferenceInput] = []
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
    if job.continuity_mode in {"internal_cut", "last_frame", "video_context"} and job.continuity_source_job_id:
        src_job = db.get(MVRenderJob, job.continuity_source_job_id)
        if src_job is None or src_job.status != "PASSED" or src_job.stale or not src_job.trimmed_video_path:
            raise H3ExecutionError(
                "MV_CONTINUITY_SOURCE_UNAVAILABLE",
                f"上游接续段任务 {job.continuity_source_job_id} 未通过或已过期，无法提取接续参考。",
            )
        src_video = (settings.data_dir / src_job.trimmed_video_path).resolve()
        prev_video_path = src_video
        cont_dir = mv_project_root(settings, job.project_id) / "continuity" / job.id
        if job.continuity_mode in {"internal_cut", "last_frame"}:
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
        elif job.continuity_mode == "video_context":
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
    return refs, first_frame_guide_slot, prev_video_path


def run_mv_production_once(
    session_factory: sessionmaker,
    worker_id: str,
    *,
    settings: Settings,
    comfy_client=None,
    heartbeat_fn=None,
) -> str | None:
    """Claim and execute at most one queued MVProductionRun inside Shine's resident Worker."""
    if settings.render_provider != "comfyui" or settings.offline_simulation:
        return None

    run_id: str | None = None
    project_id = ""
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
        run_id = run.id
        project_id = run.project_id

    def _run_with_client(client) -> None:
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
                    refs, guide_slot, prev_video_path = _build_job_references(db, settings, job)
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
                spec = MVSegmentRenderSpec(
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

            try:
                receipt = driver.execute(
                    client,
                    spec,
                    raw_output_path=raw_out,
                    trimmed_output_path=trimmed_out,
                    on_before_submit=_on_before_submit,
                    on_submitted=_on_submitted,
                    on_heartbeat=heartbeat_fn,
                )
            except ComfySubmissionUncertain as exc:
                now_u = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, job_id)
                    a = db.get(MVJobAttempt, attempt_id)
                    if j is not None:
                        j.status = "NEEDS_REVIEW"
                        j.failure_code = "COMFY_SUBMISSION_UNCERTAIN"
                        j.failure_detail = str(exc)
                        j.state_version += 1
                        j.updated_at = now_u
                    if a is not None:
                        a.status = "NEEDS_REVIEW"
                        a.error_code = "COMFY_SUBMISSION_UNCERTAIN"
                        a.error_detail = str(exc)
                        a.updated_at = now_u
                continue
            except H3ExecutionError as exc:
                now_e = utcnow()
                with session_factory.begin() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    j = db.get(MVRenderJob, job_id)
                    a = db.get(MVJobAttempt, attempt_id)
                    if j is not None:
                        j.status = "FAILED"
                        j.failure_code = exc.code
                        j.failure_detail = exc.message
                        j.state_version += 1
                        j.updated_at = now_e
                    if a is not None:
                        a.status = "FAILED"
                        a.error_code = exc.code
                        a.error_detail = exc.message
                        a.updated_at = now_e
                continue

            now_f = utcnow()
            with session_factory.begin() as db:
                db.execute(text("BEGIN IMMEDIATE"))
                j = db.get(MVRenderJob, job_id)
                a = db.get(MVJobAttempt, attempt_id)
                if j is None:
                    continue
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
                    j.measured_frames = receipt.measured_frames
                    j.measured_width = receipt.measured_width
                    j.measured_height = receipt.measured_height
                    j.measured_fps = receipt.measured_fps
                    j.measured_duration_s = receipt.measured_duration_s
                    j.failure_code = None
                    j.failure_detail = None
                    # Auto-adopt as active candidate ONLY if segment currently has none;
                    # never silently overwrite user's chosen version.
                    seg = db.get(MVSegment, j.segment_id)
                    if seg is not None and not seg.active_candidate_job_id:
                        seg.active_candidate_job_id = j.id
                        seg.updated_at = now_f
                    if receipt.seam_analysis:
                        eff_start = receipt.seam_analysis.get("effective_trim_start_frame")
                        if isinstance(eff_start, int):
                            j.trim_start_frame = eff_start
                        logger.info(
                            "mv_internal_cut_seam job_id=%s status=%s detected_frame=%s eff_trim=%s",
                            j.id,
                            receipt.seam_analysis.get("preroll_status"),
                            receipt.seam_analysis.get("detected_cut_frame"),
                            eff_start,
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

    try:
        if comfy_client is not None:
            _run_with_client(comfy_client)
        else:

            def _on_lease(lease_id: str, owner: str) -> None:
                with session_factory.begin() as db:
                    r = db.get(MVProductionRun, run_id)
                    if r is not None:
                        r.lease_id = lease_id
                        r.lease_owner = owner
                        r.updated_at = utcnow()

            with managed_mv_comfyui(
                session_factory,
                settings,
                settings.data_dir / "mv" / "_runtime",
                owner=f"mv:{run_id}",
                on_lease_acquired=_on_lease,
                on_heartbeat=heartbeat_fn,
            ) as (managed_client, _spec, _lease_id):
                _run_with_client(managed_client)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": str(exc.detail), "message": str(exc.detail)}
        code = str(detail.get("code") or "MV_RUNTIME_BLOCKED")
        if code == "GPU_BUSY_OTHER_LINE":
            # Waiting for GPU is not failure: re-queue cleanly
            with session_factory.begin() as db:
                r = db.get(MVProductionRun, run_id)
                if r is not None and r.status == "RUNNING":
                    r.status = "QUEUED"
                    r.worker_id = None
                    r.updated_at = utcnow()
            return f"mv-waiting-gpu:{run_id}"
        with session_factory.begin() as db:
            r = db.get(MVProductionRun, run_id)
            if r is not None:
                r.error_code = code
                r.error_detail = str(detail.get("message") or code)
                r.updated_at = utcnow()
    except Exception as exc:  # noqa: BLE001
        logger.exception("mv_run_unhandled_error run_id=%s", run_id)
        with session_factory.begin() as db:
            r = db.get(MVProductionRun, run_id)
            if r is not None:
                r.error_code = "MV_RUN_INTERNAL_ERROR"
                r.error_detail = f"{type(exc).__name__}: {exc}"
                r.updated_at = utcnow()
    finally:
        with session_factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            r = db.get(MVProductionRun, run_id)
            if r is not None:
                jobs = db.scalars(
                    select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)
                ).all()
                _settle_mv_run(db, r, jobs)
                add_audit(
                    db,
                    "mv-worker",
                    "MV_PRODUCTION_RUN_SETTLED",
                    "mv_production_run",
                    r.id,
                    {"status": r.status, "passed": sum(1 for j in jobs if j.status == "PASSED"), "total": len(jobs)},
                    project_id=project_id,
                )
    return f"mv-run:{run_id}"
