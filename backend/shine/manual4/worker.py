"""Dedicated resident worker for Manual4 Ref2VA production runs.

Isolation & Single-Executor invariants:
* Claims exclusively from ``manual4.sqlite`` (``m4_production_runs`` / ``m4_jobs``).
* Never reads or writes seven-stage ``jobs``, ``job_attempts``, or ``production_series``.
* Holds ONE platform GPU lease (``platform_gpu``) and ONE managed ComfyUI runtime
  (port 8198+, ``<m4_root>/comfy-runtime/``) across an entire ``M4ProductionRun``
  series, releasing both cleanly once the run finishes.
* Persists submit intent BEFORE calling ``/prompt`` and marks uncertain HTTP
  submissions ``NEEDS_REVIEW`` without blind re-submission.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from shine.config import Settings
from shine.foundation.h3 import (
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    TAIL_LATENT_CONTENT_TYPE,
    ComfyH3Executor,
    ComfySubmissionUncertain,
    GraphCompileError,
    H3ExecutionError,
    H3ExecutionRequest,
    H3ReferenceInput,
    MotionLoraSpec,
    SecondPassConfig,
    StyleLoraError,
    StyleLoraSpec,
    apply_motion_lora_triggers,
    apply_style_lora_triggers,
    comfy_history_error_code,
    compile_h3_graph,
    decide_low_vram_attention,
    enforce_h3_render_audio_contract,
    evaluate_h3_technical_qc,
    evaluate_style_lora_selection,
    extract_comfy_history_error,
    extract_comfy_prompt_texts,
    extract_continuity_still_frame,
    extract_continuity_video_segment,
    extract_first_frame_png,
    extract_video_output,
    format_comfy_history_error,
    low_vram_threshold_from_env,
    nominal_frame_count,
    reconcile_submission,
    recover_relayvsr_x2_output,
    run_relayvsr_x2_upscale,
    tail_latent_upload_name,
    verify_frozen_motion_loras,
)
from shine.foundation.materials import resolve_library_version_file
from shine.manual4.comfy.managed_instance import managed_m4_comfyui, reconcile_m4_renderer
from shine.manual4.delivery.technical_qc import M4TechnicalExpectations, run_m4_technical_qc
from shine.manual4.production.service import cancel_queued_m4_jobs
from shine.manual4.prompts.service import validate_frozen_prompt_for_shot
from shine.manual4.storage.db import (
    begin_m4_write,
    make_m4_engine,
    make_m4_session_factory,
    manual4_data_root,
    manual4_database_url,
)
from shine.manual4.storage.files import safe_m4_filename, safe_m4_path, sha256_bytes, store_m4_bytes
from shine.manual4.storage.migrations import MANUAL4_RUNTIME_VERSION, ensure_m4_schema
from shine.manual4.storage.models import (
    M4_CLAIMED_RUN_STATUSES,
    M4_IN_FLIGHT_JOB_STATUSES,
    M4AuditEvent,
    M4ExecutionSnapshot,
    M4Job,
    M4JobAttempt,
    M4ManualPromptRevision,
    M4ProductionRun,
    M4Shot,
    M4WorkerInstance,
    m4_utcnow,
)

logger = logging.getLogger("shine.manual4.worker")
_RELAY_INTENT_EVENT = "M4_RELAY_SUBMIT_INTENT"
_RELAY_ACK_EVENT = "M4_RELAY_SUBMITTED"


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, OperationalError):
        return False
    msg = str(exc).lower()
    return "database is locked" in msg or "database is busy" in msg


def _with_sqlite_retry[T](
    fn: Callable[[], T],
    *,
    label: str,
    max_attempts: int = 5,
    backoff_s: float = 0.25,
) -> T:
    for attempt in range(max_attempts):
        try:
            return fn()
        except OperationalError as exc:
            if not _is_sqlite_lock_error(exc) or attempt + 1 >= max_attempts:
                raise
            logger.warning("%s sqlite_locked attempt=%s/%s", label, attempt + 1, max_attempts)
            time.sleep(backoff_s * (attempt + 1))
    raise RuntimeError("unreachable")


def register_m4_worker(m4_factory: sessionmaker, worker_id: str, *, status: str = "IDLE") -> None:
    def _write() -> None:
        now = m4_utcnow()
        with m4_factory.begin() as db:
            begin_m4_write(db)
            row = db.get(M4WorkerInstance, worker_id)
            if row is None:
                row = M4WorkerInstance(
                    worker_id=worker_id,
                    pid=os.getpid(),
                    version=MANUAL4_RUNTIME_VERSION,
                    status=status,
                    last_heartbeat_at=now,
                )
                db.add(row)
            else:
                row.pid = os.getpid()
                row.version = MANUAL4_RUNTIME_VERSION
                row.status = status
                row.last_heartbeat_at = now

    _with_sqlite_retry(_write, label=f"register_m4_worker:{worker_id}")


def heartbeat_m4_worker(
    m4_factory: sessionmaker,
    worker_id: str,
    *,
    status: str | None = None,
    current_run_id: str | None = None,
) -> None:
    def _write() -> None:
        now = m4_utcnow()
        with m4_factory.begin() as db:
            begin_m4_write(db)
            row = db.get(M4WorkerInstance, worker_id)
            if row is not None:
                row.last_heartbeat_at = now
                if status is not None:
                    row.status = status
                row.current_run_id = current_run_id

    try:
        _with_sqlite_retry(_write, label=f"heartbeat_m4_worker:{worker_id}", max_attempts=4, backoff_s=0.2)
    except OperationalError as exc:
        if _is_sqlite_lock_error(exc):
            logger.warning("m4_worker_heartbeat_deferred worker_id=%s status=%s", worker_id, status)
            return
        raise


def _resolve_manifest_ref_path(
    m4_root: Path,
    item: dict[str, Any],
    *,
    platform_factory: sessionmaker | None = None,
    settings: Any = None,
) -> Path:
    storage_path = str(item.get("storage_path") or "")
    if storage_path.startswith("library:"):
        version_id = storage_path.split(":", 1)[1]
        if platform_factory is None or settings is None:
            raise H3ExecutionError("M4_LIBRARY_CONTEXT_MISSING", "缺少公共素材库会话上下文，无法解析引用路径。")
        with platform_factory() as p_db:
            path, _ct, _sha = resolve_library_version_file(
                p_db,
                settings,
                version_id,
                expected_sha256=item.get("sha256"),
            )
            return path
    return safe_m4_path(m4_root, storage_path)


def _qc_status_for(qc: dict[str, Any]) -> str:
    res = str(qc.get("result") or "failed").lower()
    if res == "passed":
        return "PASSED"
    if res == "needs_review":
        return "NEEDS_REVIEW"
    return "FAILED"


def _attempt_idempotency_key(job_key: str, attempt_no: int) -> str:
    return f"{job_key}:attempt:{attempt_no}"


def _settle_run(
    db, run: M4ProductionRun, jobs: list[M4Job], *,
    recovering: bool = False, confirmed_cancelled_job_id: str | None = None,
) -> None:
    """Settle one owned run after its renderer context exits; missing outcomes stay reviewable."""
    now = m4_utcnow()
    if run.status == "CANCEL_REQUESTED":
        cancel_queued_m4_jobs(jobs, now)
    for job in jobs:
        if job.status not in M4_IN_FLIGHT_JOB_STATUSES:
            continue
        if run.status == "CANCEL_REQUESTED" and job.id == confirmed_cancelled_job_id:
            # The same live submission acknowledged cancellation (or never sent),
            # and the managed renderer context has already proven safe exit.
            job.status = "CANCELLED"
            job.failure_code = None
            job.failure_detail = None
            job.state_version += 1
            job.updated_at = now
            for attempt in db.scalars(select(M4JobAttempt).where(
                M4JobAttempt.job_id == job.id,
                M4JobAttempt.status.in_(("SUBMITTING", "RUNNING")),
            )):
                attempt.status = "CANCELLED"
                attempt.error_code = None
                attempt.error_detail = None
                attempt.updated_at = now
            continue
        job.status = "NEEDS_REVIEW"
        job.failure_code = job.failure_code or "M4_WORKER_CRASHED_IN_FLIGHT"
        job.failure_detail = job.failure_detail or "Worker 在任务执行期间退出，已挂起等待对账，禁止自动重投。"
        job.state_version += 1
        job.updated_at = now
        for attempt in db.scalars(select(M4JobAttempt).where(
            M4JobAttempt.job_id == job.id,
            M4JobAttempt.status.in_(("SUBMITTING", "RUNNING")),
        )):
            attempt.status = "NEEDS_REVIEW"
            attempt.error_code = job.failure_code
            attempt.updated_at = now

    has_queued = any(job.status == "QUEUED" for job in jobs)
    if any(job.status == "NEEDS_REVIEW" for job in jobs):
        run.status = "NEEDS_REVIEW"
    elif run.status == "CANCEL_REQUESTED":
        run.status = "CANCELLED"
    elif jobs and all(job.status == "PASSED" for job in jobs):
        run.status = "COMPLETED"
    elif run.status == "PAUSE_REQUESTED" and has_queued:
        run.status = "PAUSED"
    elif recovering and has_queued:
        run.status = "PENDING"
    elif run.error_code or any(job.status in {"FAILED", "BLOCKED"} for job in jobs) or not has_queued:
        run.status = "FAILED"
    else:
        run.status = "PAUSED"

    if run.status != "NEEDS_REVIEW":
        run.worker_id = None
        run.lease_id = None
        run.lease_owner = None
    run.updated_at = now


def _relay_submission_evidence(db, attempt_id: str) -> dict[str, Any]:
    events = dict(db.execute(select(M4AuditEvent.event_type, M4AuditEvent.payload).where(
        M4AuditEvent.entity_type == "m4_job_attempt",
        M4AuditEvent.entity_id == attempt_id,
        M4AuditEvent.event_type.in_((_RELAY_INTENT_EVENT, _RELAY_ACK_EVENT)),
    )).all())
    intent = events.get(_RELAY_INTENT_EVENT)
    return {**intent, **events.get(_RELAY_ACK_EVENT, {})} if intent else {}


def reconcile_stalled_m4_runs(
    m4_factory: sessionmaker,
    *,
    stale_seconds: int = 120,
    comfy_client: Any = None,
    m4_root: Path | None = None,
    settings: Any = None,
) -> int:
    """Recover runs left behind by crashed Manual4 workers without blind resubmits.

    When a ComfyUI client is reachable, attempts in ``SUBMITTING``/``RUNNING`` are
    reconciled against ``/history`` and ``/queue`` by ``(prompt_id, prompt_graph_sha256)``
    before escalating unresolved ones to ``NEEDS_REVIEW``.
    """
    recovered = 0
    cutoff = m4_utcnow() - timedelta(seconds=stale_seconds)
    pending_reconcile: list[
        tuple[str, str, str, str, str | None, str | None, str, int, float, dict[str, Any], dict[str, Any]]
    ] = []

    with m4_factory.begin() as db:
        begin_m4_write(db)
        active_runs = db.scalars(
            select(M4ProductionRun).where(M4ProductionRun.status.in_(M4_CLAIMED_RUN_STATUSES))
        ).all()
        for run in active_runs:
            worker = db.get(M4WorkerInstance, run.worker_id) if run.worker_id else None
            is_stale = (
                worker is None
                or worker.status == "OFFLINE"
                or worker.last_heartbeat_at < cutoff
                or (worker.current_run_id != run.id and run.updated_at < cutoff)
            )
            if not is_stale:
                continue
            snap = db.get(M4ExecutionSnapshot, run.execution_snapshot_id)
            snap_by_shot = {str(it["shot_id"]): it for it in (snap.items_json if snap else [])}
            requires_relay = bool(((snap.config_json or {}).get("upscale") or {}).get("enabled")) if snap else False
            jobs = db.scalars(
                select(M4Job).where(M4Job.run_id == run.id).order_by(M4Job.ordinal)
            ).all()
            pending_before = len(pending_reconcile)
            for job in jobs:
                if job.status in M4_IN_FLIGHT_JOB_STATUSES:
                    latest_att = db.scalar(
                        select(M4JobAttempt)
                        .where(
                            M4JobAttempt.job_id == job.id,
                            M4JobAttempt.status.in_(["SUBMITTING", "RUNNING"]),
                        )
                        .order_by(M4JobAttempt.attempt_no.desc())
                        .limit(1)
                    )
                    relay = _relay_submission_evidence(db, latest_att.id) if requires_relay and latest_att else {}
                    if requires_relay and not (relay and comfy_client is not None):
                        job.failure_code = "M4_RELAY_RESULT_UNCONFIRMED"
                        job.failure_detail = "RelayVSR 2X 输出尚未结清，请核对超分回执。"
                        continue
                    if (
                        comfy_client is not None
                        and latest_att is not None
                        and (latest_att.prompt_id or latest_att.prompt_graph_sha256)
                    ):
                        pending_reconcile.append(
                            (
                                run.id,
                                run.project_id,
                                job.id,
                                latest_att.id,
                                latest_att.prompt_id,
                                latest_att.prompt_graph_sha256,
                                job.idempotency_key,
                                latest_att.attempt_no,
                                float(job.target_seconds),
                                snap_by_shot.get(job.shot_id) or {},
                                relay,
                            )
                        )
            if len(pending_reconcile) == pending_before:
                _settle_run(db, run, list(jobs), recovering=True)
                recovered += 1

    # Reconcile in-flight submissions outside DB transaction against ComfyUI /history & /queue
    touched_runs: set[str] = set()
    for (
        run_id,
        proj_id,
        job_id,
        att_id,
        pid,
        gsha,
        job_key,
        attempt_no,
        dur_s,
        snap_item,
        relay,
    ) in pending_reconcile:
        touched_runs.add(run_id)
        matched_id, state, rec = reconcile_submission(
            comfy_client,
            prompt_id=relay.get("prompt_id") if relay else pid,
            prompt_graph_sha256=relay.get("prompt_graph_sha256") if relay else gsha,
            idempotency_key=relay.get("idempotency_key") if relay else _attempt_idempotency_key(job_key, attempt_no),
            legacy_job_id=job_id if not relay and attempt_no == 1 else None,
        )
        if state == "completed" and rec is not None and m4_root is not None:
            try:
                source_rec = rec
                if relay:
                    _, source_state, source_rec = reconcile_submission(
                        comfy_client, prompt_id=pid, prompt_graph_sha256=gsha,
                        idempotency_key=_attempt_idempotency_key(job_key, attempt_no),
                    )
                    if source_state != "completed" or source_rec is None:
                        raise H3ExecutionError("RELAY_SOURCE_ARTIFACT_MISSING", "无法核对超分所用的 H3 原始视频。")
                fname, sub, ftype = extract_video_output(source_rec)
                out_name = safe_m4_filename(fname)
                out_bytes = comfy_client.view(fname, subfolder=sub, file_type=ftype)
                references = snap_item.get("reference_manifest") or []
                ffmpeg = getattr(settings, "ffmpeg_path", "ffmpeg") or "ffmpeg"
                ffprobe = getattr(settings, "ffprobe_path", "ffprobe") or "ffprobe"
                out_bytes = enforce_h3_render_audio_contract(
                    out_bytes,
                    prompt_text=snap_item.get("prompt_text") or extract_comfy_prompt_texts(source_rec.get("prompt")),
                    dialogue=list(snap_item.get("dialogue") or []),
                    references=references,
                    ffmpeg_path=ffmpeg,
                )
                upscale_provenance = None
                if relay:
                    out_bytes, upscale_provenance = recover_relayvsr_x2_output(
                        comfy_client, rec, out_bytes, evidence={**relay, "prompt_id": matched_id},
                        work_dir=m4_root, ffmpeg_path=ffmpeg, ffprobe_path=ffprobe,
                    )
                    out_name = safe_m4_filename(f"{Path(out_name).stem}-relayvsr-x2.mp4")
                rel_out, out_sha, abs_out = store_m4_bytes(m4_root, proj_id, "renders", out_name, out_bytes)
                hold_frames = int(snap_item.get("latent_hold_frames") or 0)
                recovered_seconds = dur_s + hold_frames / 24.0
                qc = evaluate_h3_technical_qc(
                    abs_out,
                    duration_s=dur_s,
                    expect_audio=any(ref.get("use_as") == "audio" for ref in references),
                    expected_width=snap_item.get("width"),
                    expected_height=snap_item.get("height"),
                    expected_frames=nominal_frame_count(recovered_seconds),
                    ffprobe_path=ffprobe,
                    ffmpeg_path=ffmpeg,
                )
                if upscale_provenance is not None:
                    qc["upscale"] = upscale_provenance
                j_status = _qc_status_for(qc)
            except Exception as exc:
                with m4_factory.begin() as db:
                    j = db.get(M4Job, job_id)
                    a = db.get(M4JobAttempt, att_id)
                    if j:
                        j.status = "NEEDS_REVIEW"
                        j.failure_code = "M4_RECONCILE_FETCH_FAILED"
                        j.failure_detail = str(exc)[:400]
                        j.state_version += 1
                        j.updated_at = m4_utcnow()
                    if a:
                        if not relay:
                            a.prompt_id = a.prompt_id or matched_id
                        a.status = "NEEDS_REVIEW"
                        a.error_code = "M4_RECONCILE_FETCH_FAILED"
                        a.updated_at = m4_utcnow()
                continue

            with m4_factory.begin() as db:
                j = db.get(M4Job, job_id)
                a = db.get(M4JobAttempt, att_id)
                if j:
                    j.status = j_status
                    j.output_storage_path = rel_out
                    j.output_sha256 = out_sha
                    j.output_bytes = len(out_bytes)
                    j.measured_duration_s = qc["duration_s"]
                    j.measured_width = qc["width"]
                    j.measured_height = qc["height"]
                    j.measured_fps = qc["fps"]
                    j.qc_result = qc
                    j.failure_code = None if j_status == "PASSED" else f"M4_TECHNICAL_QC_{j_status}"
                    j.state_version += 1
                    j.updated_at = m4_utcnow()
                if a:
                    if not relay:
                        a.prompt_id = a.prompt_id or matched_id
                    a.output_filename = out_name
                    a.output_sha256 = out_sha
                    a.output_bytes = len(out_bytes)
                    a.status = j_status
                    a.updated_at = m4_utcnow()
            continue

        with m4_factory.begin() as db:
            j = db.get(M4Job, job_id)
            a = db.get(M4JobAttempt, att_id)
            if state == "failed":
                error_info = extract_comfy_history_error(rec)
                code = comfy_history_error_code(error_info)
                if j:
                    j.status = "FAILED"
                    j.failure_code = code
                    j.failure_detail = format_comfy_history_error(error_info)
                    j.state_version += 1
                    j.updated_at = m4_utcnow()
                if a:
                    if not relay:
                        a.prompt_id = a.prompt_id or matched_id
                    a.status = "FAILED"
                    a.error_code = code
                    a.updated_at = m4_utcnow()
            else:
                if j:
                    j.status = "NEEDS_REVIEW"
                    j.failure_code = "M4_RELAY_RESULT_UNCONFIRMED" if relay else (
                        "M4_COMFY_STILL_ACTIVE" if state in {"running", "pending"} else "M4_WORKER_CRASHED_IN_FLIGHT"
                    )
                    j.state_version += 1
                    j.updated_at = m4_utcnow()
                if a:
                    if not relay:
                        a.prompt_id = a.prompt_id or matched_id
                    a.status = "NEEDS_REVIEW"
                    a.error_code = j.failure_code if j else "M4_WORKER_CRASHED_IN_FLIGHT"
                    a.updated_at = m4_utcnow()

    for run_id in touched_runs:
        with m4_factory.begin() as db:
            begin_m4_write(db)
            run = db.get(M4ProductionRun, run_id)
            if run is None or run.status not in M4_CLAIMED_RUN_STATUSES:
                continue
            jobs = db.scalars(select(M4Job).where(M4Job.run_id == run_id)).all()
            _settle_run(db, run, list(jobs), recovering=True)
            recovered += 1
    return recovered


def _claim_next_run(m4_factory: sessionmaker, worker_id: str) -> str | None:
    now = m4_utcnow()
    with m4_factory.begin() as db:
        begin_m4_write(db)
        candidate_id = db.scalar(
            select(M4ProductionRun.id)
            .where(M4ProductionRun.status == "PENDING")
            .order_by(M4ProductionRun.created_at.asc())
            .limit(1)
        )
        if candidate_id is None:
            return None
        res = db.execute(
            update(M4ProductionRun)
            .where(M4ProductionRun.id == candidate_id, M4ProductionRun.status == "PENDING")
            .values(
                status="RUNNING",
                worker_id=worker_id,
                lease_owner=f"m4-worker-{worker_id}",
                updated_at=now,
            )
        )
        if res.rowcount != 1:
            return None
        return candidate_id


def _load_run_context(
    m4_factory: sessionmaker,
    run_id: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str]]:
    with m4_factory() as db:
        run = db.get(M4ProductionRun, run_id)
        if run is None:
            raise RuntimeError(f"M4ProductionRun {run_id} disappeared")
        snap = db.get(M4ExecutionSnapshot, run.execution_snapshot_id)
        if snap is None:
            raise RuntimeError(f"M4ExecutionSnapshot {run.execution_snapshot_id} missing")
        queued_job_ids = db.scalars(
            select(M4Job.id)
            .where(M4Job.run_id == run_id, M4Job.status == "QUEUED")
            .order_by(M4Job.ordinal.asc())
        ).all()
        items_by_shot = {str(item["shot_id"]): item for item in snap.items_json}
        return (
            {
                "id": run.id,
                "project_id": run.project_id,
                "provider": run.provider,
                "execution_generation": int(getattr(run, "execution_generation", 1) or 1),
                "config": snap.config_json,
            },
            items_by_shot,
            list(queued_job_ids),
        )


def _fail_job_precheck(
    m4_factory: sessionmaker,
    job_id: str,
    *,
    expected_state_ver: int,
    status: str,
    code: str,
    detail: str,
) -> str:
    with m4_factory.begin() as db:
        job = db.get(M4Job, job_id)
        if job and job.state_version == expected_state_ver:
            job.status = status
            job.failure_code = code
            job.failure_detail = detail
            job.state_version += 1
            job.updated_at = m4_utcnow()
    return status


def _shift_dialogue(dialogue: Any, seconds: float) -> list[dict[str, Any]]:
    """The shot's dialogue on the model's timeline: ``seconds`` later than on the shot's own.

    A take that continues the previous shot opens with that shot's held tail, so everything the
    shot says starts after it.  Lines without numeric bounds are passed through unchanged.
    """
    if not seconds:
        return list(dialogue or [])
    shifted: list[dict[str, Any]] = []
    for line in dialogue or []:
        if not isinstance(line, dict):
            continue
        start, end = line.get("start_s"), line.get("end_s")
        if isinstance(start, int | float) and isinstance(end, int | float):
            line = {**line, "start_s": float(start) + seconds, "end_s": float(end) + seconds}
        shifted.append(line)
    return shifted


def _execute_single_job(
    m4_factory: sessionmaker,
    m4_root: Path,
    run_info: dict[str, Any],
    job_id: str,
    snap_item: dict[str, Any],
    *,
    worker_id: str,
    comfy_client: Any = None,
    object_info: dict[str, Any] | None = None,
    video_stub: Any = None,
    tela_instance: Any = None,
    tela_client: Any = None,
    platform_factory: sessionmaker | None = None,
    settings: Any = None,
) -> str:
    # 1. Verify frozen prompt + reference integrity + continuity dependency BEFORE I/O or renderer
    prev_tail_rel: str | None = None
    prev_tail_sha: str | None = None
    hold_overlap_frames = 0
    next_video_rel: str | None = None
    next_output_sha: str | None = None
    same_scene_sources: list[tuple[str, str, str]] = []
    exec_gen = int(run_info.get("execution_generation", 2) or 2)
    with m4_factory.begin() as db:
        run = db.get(M4ProductionRun, run_info["id"])
        job = db.get(M4Job, job_id)
        if run is None or job is None or job.status != "QUEUED":
            return "SKIPPED"
        if run.status in {"PAUSED", "PAUSE_REQUESTED", "CANCELLED", "CANCEL_REQUESTED"}:
            return "STOPPED"

        exec_gen = int(getattr(job, "execution_generation", exec_gen) or exec_gen)
        expected_state_ver = job.state_version
        prompt_text = str(snap_item["prompt_text"])
        shot = db.get(M4Shot, job.shot_id)
        prompt_row = db.get(M4ManualPromptRevision, job.prompt_revision_id) if job.prompt_revision_id else None
        ok, err_code = validate_frozen_prompt_for_shot(db, shot, prompt_row) if shot else (False, "M4_SHOT_NOT_FOUND")
        raw_style_loras = list((run_info.get("config") or {}).get("style_loras") or [])
        expected_effective_sha = (
            sha256_bytes(apply_motion_lora_triggers(
                apply_style_lora_triggers(prompt_row.prompt_text, raw_style_loras),
                snap_item.get("motion_loras") or [],
            ).encode())
            if prompt_row is not None
            else ""
        )
        actual_snap_sha = sha256_bytes(prompt_text.encode())
        if (
            not ok
            or prompt_row is None
            or expected_effective_sha != job.prompt_sha256
            or actual_snap_sha != job.prompt_sha256
        ):
            job.status = "FAILED"
            job.failure_code = (
                err_code
                if (not ok and err_code)
                else (
                    "M4_MANUAL_PROMPT_SHA_MISMATCH"
                    if actual_snap_sha != job.prompt_sha256
                    else "M4_MANUAL_PROMPT_INVALIDATED"
                )
            )
            job.failure_detail = "排片提交后分镜、参考素材或人工提示词发生变更，拒绝使用旧文本继续出片。"
            job.state_version += 1
            job.updated_at = m4_utcnow()
            return "FAILED"

        if job.continuity_mode == "last_frame" and job.previous_job_id:
            prev_job = db.get(M4Job, job.previous_job_id)
            if prev_job is None or prev_job.status != "PASSED":
                job.status = "BLOCKED"
                job.failure_code = "M4_CONTINUITY_SOURCE_NOT_PASSED"
                job.failure_detail = "前一衔接镜头未通过质检，禁止推测或强行衔接。"
                job.state_version += 1
                job.updated_at = m4_utcnow()
                return "BLOCKED"
            # The continuation holds the previous take's own final latent rows.  A take rendered
            # before tails were kept has none, and its pixels are never re-drawn in their place.
            prev_tail_rel = prev_job.tail_latent_path
            prev_tail_sha = prev_job.tail_latent_sha256
            if video_stub is None and (not prev_tail_rel or not prev_tail_sha):
                job.status = "BLOCKED"
                job.failure_code = "M4_CONTINUITY_SOURCE_TAIL_MISSING"
                job.failure_detail = "上一镜成片没有可用的尾段潜变量（由旧版本渲染），无法钉住续写；请重拍上一镜。"
                job.state_version += 1
                job.updated_at = m4_utcnow()
                return "BLOCKED"
        elif job.continuity_mode == "same_scene_cut":
            eff_anchor_id = getattr(job, "anchor_job_id", None) or job.previous_job_id
            if eff_anchor_id:
                anchor_job = db.get(M4Job, eff_anchor_id)
                if (
                    anchor_job is None
                    or anchor_job.status != "PASSED"
                    or not anchor_job.output_storage_path
                    or not anchor_job.output_sha256
                ):
                    job.status = "BLOCKED"
                    job.failure_code = "M4_CONTINUITY_SOURCE_NOT_PASSED"
                    job.failure_detail = "同场景定场镜未通过质检，禁止退化为无参考切镜。"
                    job.state_version += 1
                    job.updated_at = m4_utcnow()
                    return "BLOCKED"
                same_scene_sources.append(
                    ("scene_anchor", anchor_job.output_storage_path, anchor_job.output_sha256)
                )
            if (
                bool(snap_item.get("carry_prev_tail"))
                and job.previous_job_id
                and job.previous_job_id != eff_anchor_id
            ):
                prev_tail_job = db.get(M4Job, job.previous_job_id)
                if (
                    prev_tail_job is None
                    or prev_tail_job.status != "PASSED"
                    or not prev_tail_job.output_storage_path
                    or not prev_tail_job.output_sha256
                ):
                    job.status = "BLOCKED"
                    job.failure_code = "M4_CONTINUITY_SOURCE_NOT_PASSED"
                    job.failure_detail = "上一镜未通过质检，无法提取 carry_prev_tail 空间更新片段。"
                    job.state_version += 1
                    job.updated_at = m4_utcnow()
                    return "BLOCKED"
                same_scene_sources.append(
                    ("prev_tail", prev_tail_job.output_storage_path, prev_tail_job.output_sha256)
                )

        if bool(snap_item.get("uses_continuity_last_frame")):
            next_job_id = str(snap_item.get("next_first_frame_job_id") or "").strip()
            next_job = db.get(M4Job, next_job_id) if next_job_id else None
            if (
                next_job is None
                or next_job.status != "PASSED"
                or not next_job.output_storage_path
                or not next_job.output_sha256
            ):
                job.status = "BLOCKED"
                job.failure_code = "M4_NEXT_CONTINUITY_SOURCE_NOT_PASSED"
                job.failure_detail = "后一衔接镜头未通过质检，禁止推测或强行提取首帧作为尾帧。"
                job.state_version += 1
                job.updated_at = m4_utcnow()
                return "BLOCKED"
            next_video_rel = next_job.output_storage_path
            next_output_sha = next_job.output_sha256

        cfg = run_info["config"]
        try:
            sp_spec = SecondPassConfig.model_validate(cfg.get("second_pass") or {}).to_spec()
        except ValueError as exc:
            job.status = "BLOCKED"
            job.failure_code = "STRATEGY_CONTRACT_INVALID"
            job.failure_detail = str(exc)[:400]
            job.state_version += 1
            job.updated_at = m4_utcnow()
            return "BLOCKED"
        ref_items = list(snap_item.get("reference_manifest") or [])
        img_items = [r for r in ref_items if r["use_as"] == "image" and not r.get("is_continuity_slot")]
        aud_items = [r for r in ref_items if r["use_as"] == "audio"]
        vid_items = [r for r in ref_items if r["use_as"] == "video" and not r.get("is_continuity_slot")]
        attempt_no_base = int(job.attempt_count)
        idempotency_key = _attempt_idempotency_key(job.idempotency_key, attempt_no_base + 1)
        target_seconds = float(snap_item["target_seconds"])
        hold_overlap_frames = int(getattr(job, "hold_overlap_frames", 0) or 0)
        width = int(snap_item["width"])
        height = int(snap_item["height"])
        seed = int(snap_item["seed"])
        variant_id = str(cfg.get("variant_id", "h3-ref2va-int8-convrot"))
        accelerator_id = str(cfg.get("accelerator_id", "pdd8"))
        raw_style_loras = list(cfg.get("style_loras") or [])
        raw_upscale = cfg.get("upscale")
        upscale_cfg = (
            dict(raw_upscale)
            if isinstance(raw_upscale, dict) and raw_upscale.get("enabled")
            else None
        )

    # The held head comes first on the model's timeline: the take is that much longer, and the
    # shot's own speech starts that much later.
    hold_seconds = hold_overlap_frames / 24.0
    render_seconds = target_seconds + hold_seconds

    # 2. Disk I/O, SHA checks & FFmpeg continuity extraction OUTSIDE any SQLite transaction
    h3_refs: list[H3ReferenceInput] = []
    ref_files_to_upload: list[tuple[str, str, bytes, str]] = []
    continuity_ref_item: dict[str, Any] | None = None
    next_first_h3_ref: H3ReferenceInput | None = None
    continuity_image_items: list[dict[str, Any]] = []
    continuity_video_items: list[dict[str, Any]] = []
    try:
        for idx, item in enumerate(img_items):
            p = _resolve_manifest_ref_path(m4_root, item, platform_factory=platform_factory, settings=settings)
            if not p.is_file():
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_FILE_MISSING",
                    detail=f"参考素材文件丢失：{item.get('role_label')}",
                )
            raw = p.read_bytes()
            if sha256_bytes(raw) != item["sha256"]:
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_SHA_MISMATCH",
                    detail=f"参考素材字节校验不一致：{item.get('role_label')}",
                )
            ext = (p.suffix or ".png").lower()
            upload_name = f"shine_m4_{str(item['sha256'])[:16]}{ext}"
            h3_refs.append(
                H3ReferenceInput(
                    family="image",
                    path=p,
                    filename=upload_name,
                    content_type=str(item.get("content_type") or "image/png"),
                    sha256=str(item["sha256"]),
                    role_label=str(item.get("role_label") or ""),
                )
            )
            ref_files_to_upload.append(
                (f"reference_image_{idx + 1}", upload_name, raw, item["content_type"])
            )

        hold_latent_ref: H3ReferenceInput | None = None
        if prev_tail_rel is not None and prev_tail_sha is not None:
            # The previous take's final rows exactly as they were sampled: nothing is extracted
            # or encoded again, so the join adds no generation to the chain.
            tail_path = safe_m4_path(m4_root, prev_tail_rel)
            if not tail_path.is_file() or sha256_bytes(tail_path.read_bytes()) != prev_tail_sha:
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_CONTINUITY_SOURCE_SHA_MISMATCH",
                    detail="上一镜的尾段潜变量缺失或校验和变化，拒绝接拍。",
                )
            hold_latent_ref = H3ReferenceInput(
                family="latent",
                path=tail_path,
                filename=tail_latent_upload_name(job.previous_job_id or job_id),
                content_type=TAIL_LATENT_CONTENT_TYPE,
                sha256=prev_tail_sha,
                role_label="tail_latent",
            )

        if next_video_rel is not None and next_output_sha is not None:
            next_video_path = safe_m4_path(m4_root, next_video_rel)
            if not next_video_path.is_file() or sha256_bytes(next_video_path.read_bytes()) != next_output_sha:
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_CONTINUITY_SOURCE_SHA_MISMATCH",
                    detail="后一衔接成片缺失或校验和变化，拒绝提取首帧作为尾帧。",
                )
            next_frame_png = safe_m4_path(
                m4_root, f"projects/{run_info['project_id']}/continuity/c_{job_id}_next_first.png"
            )
            ffmpeg_bin = (getattr(settings, "ffmpeg_path", "ffmpeg") if settings else None) or "ffmpeg"
            extract_first_frame_png(next_video_path, next_frame_png, ffmpeg_path=ffmpeg_bin)
            raw_next_frame = next_frame_png.read_bytes()
            next_frame_sha = sha256_bytes(raw_next_frame)
            next_first_h3_ref = H3ReferenceInput(
                family="image",
                path=next_frame_png,
                filename=next_frame_png.name,
                content_type="image/png",
                sha256=next_frame_sha,
                role_label="next_first_frame_continuity",
            )
            ref_files_to_upload.append(
                ("next_first_frame_continuity", next_frame_png.name, raw_next_frame, "image/png")
            )

        for idx, item in enumerate(aud_items):
            p = _resolve_manifest_ref_path(m4_root, item, platform_factory=platform_factory, settings=settings)
            if not p.is_file():
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_AUDIO_INVALID",
                    detail=f"参考音频文件缺失：{item.get('role_label')}",
                )
            raw_aud = p.read_bytes()
            if sha256_bytes(raw_aud) != item["sha256"]:
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_AUDIO_INVALID",
                    detail=f"参考音频哈希不匹配：{item.get('role_label')}",
                )
            aud_ext = (p.suffix or ".wav").lower()
            aud_upload_name = f"shine_m4_{str(item['sha256'])[:16]}{aud_ext}"
            h3_refs.append(
                H3ReferenceInput(
                    family="audio",
                    path=p,
                    filename=aud_upload_name,
                    content_type=str(item.get("content_type") or "audio/wav"),
                    sha256=str(item["sha256"]),
                    role_label=str(item.get("role_label") or ""),
                    duration_s=item.get("duration_s"),
                )
            )
            ref_files_to_upload.append(
                (f"reference_audio_{idx + 1}", aud_upload_name, raw_aud, item["content_type"])
            )

        for idx, item in enumerate(vid_items):
            p = _resolve_manifest_ref_path(m4_root, item, platform_factory=platform_factory, settings=settings)
            if not p.is_file():
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_FILE_MISSING",
                    detail=f"参考视频文件丢失：{item.get('role_label')}",
                )
            raw_vid = p.read_bytes()
            if sha256_bytes(raw_vid) != item["sha256"]:
                return _fail_job_precheck(
                    m4_factory,
                    job_id,
                    expected_state_ver=expected_state_ver,
                    status="FAILED",
                    code="M4_REFERENCE_SHA_MISMATCH",
                    detail=f"参考视频字节校验不一致：{item.get('role_label')}",
                )
            vid_ext = (p.suffix or ".mp4").lower()
            vid_upload_name = f"shine_m4_{str(item['sha256'])[:16]}{vid_ext}"
            h3_refs.append(
                H3ReferenceInput(
                    family="video", path=p, filename=vid_upload_name,
                    content_type=str(item.get("content_type") or "video/mp4"), sha256=str(item["sha256"]),
                    role_label=str(item.get("role_label") or ""),
                    duration_s=item.get("duration_s"),
                    soundtrack=bool(item.get("soundtrack")),
                )
            )
            ref_files_to_upload.append(
                (f"reference_video_{idx + 1}", vid_upload_name, raw_vid, item["content_type"])
            )

        if same_scene_sources:
            ffmpeg_bin = (getattr(settings, "ffmpeg_path", "ffmpeg") if settings else None) or "ffmpeg"
            ffprobe_bin = (getattr(settings, "ffprobe_path", "ffprobe") if settings else None) or "ffprobe"
            img_offset = 1 if continuity_ref_item is not None else 0
            vid_offset = 0
            for role_slot, src_rel, src_sha in same_scene_sources:
                src_video_path = safe_m4_path(m4_root, src_rel)
                if not src_video_path.is_file() or sha256_bytes(src_video_path.read_bytes()) != src_sha:
                    return _fail_job_precheck(
                        m4_factory,
                        job_id,
                        expected_state_ver=expected_state_ver,
                        status="FAILED",
                        code="M4_CONTINUITY_SOURCE_SHA_MISMATCH",
                        detail="同场景参考成片缺失或校验和变化，拒绝切镜派生。",
                    )
                if role_slot == "scene_anchor":
                    still_png = safe_m4_path(
                        m4_root, f"projects/{run_info['project_id']}/continuity/c_{job_id}_{role_slot}.png"
                    )
                    _, _sample_t = extract_continuity_still_frame(
                        src_video_path,
                        still_png,
                        ffmpeg_path=ffmpeg_bin,
                        ffprobe_path=ffprobe_bin,
                    )
                    raw_still = still_png.read_bytes()
                    still_sha = sha256_bytes(raw_still)
                    img_offset += 1
                    img_slot = len(img_items) + img_offset
                    h3_refs.append(
                        H3ReferenceInput(
                            family="image",
                            path=still_png,
                            filename=still_png.name,
                            content_type="image/png",
                            sha256=still_sha,
                            role_label=f"same_scene_cut_{role_slot}",
                        )
                    )
                    ref_files_to_upload.append(
                        (f"reference_image_{img_slot}", still_png.name, raw_still, "image/png")
                    )
                    continuity_image_items.append(
                        {
                            "use_as": "image",
                            "family": "continuity",
                            "role_label": f"same_scene_cut_{role_slot}",
                            "role_slot": role_slot,
                            "entity_name": f"same_scene_cut_{role_slot}",
                            "h3_label": f"<Picture {img_slot}>",
                            "image_slot": img_slot,
                            "sha256": still_sha,
                        }
                    )
                else:
                    seg_mp4 = safe_m4_path(
                        m4_root, f"projects/{run_info['project_id']}/continuity/c_{job_id}_{role_slot}.mp4"
                    )
                    _, _start_s, _end_s, seg_dur = extract_continuity_video_segment(
                        src_video_path,
                        seg_mp4,
                        role_slot=role_slot,
                        ffmpeg_path=ffmpeg_bin,
                        ffprobe_path=ffprobe_bin,
                    )
                    raw_seg = seg_mp4.read_bytes()
                    seg_sha = sha256_bytes(raw_seg)
                    vid_offset += 1
                    vid_slot = len(vid_items) + vid_offset
                    h3_refs.append(
                        H3ReferenceInput(
                            family="video",
                            path=seg_mp4,
                            filename=seg_mp4.name,
                            content_type="video/mp4",
                            sha256=seg_sha,
                            role_label=f"same_scene_cut_{role_slot}",
                            duration_s=seg_dur,
                        )
                    )
                    ref_files_to_upload.append(
                        (f"reference_video_{vid_slot}", seg_mp4.name, raw_seg, "video/mp4")
                    )
                    continuity_video_items.append(
                        {
                            "use_as": "video",
                            "family": "continuity",
                            "role_label": f"same_scene_cut_{role_slot}",
                            "role_slot": role_slot,
                            "entity_name": f"same_scene_cut_{role_slot}",
                            "h3_label": f"<Video {vid_slot}>",
                            "image_slot": None,
                            "sha256": seg_sha,
                            "duration_s": seg_dur,
                        }
                    )

        low_vram_threshold = (
            int(settings.h3_low_vram_attention_token_threshold)
            if settings is not None and hasattr(settings, "h3_low_vram_attention_token_threshold")
            else low_vram_threshold_from_env()
        )
        oom_retry_enabled = (
            bool(settings.h3_oom_low_vram_retry_enabled)
            if settings is not None and hasattr(settings, "h3_oom_low_vram_retry_enabled")
            else os.getenv("SHINE_H3_OOM_LOW_VRAM_RETRY", "1").strip().lower() not in {"0", "false", "no", "off"}
        )

        shot_generation_mode = str(snap_item.get("generation_mode") or "Ref2VA").strip()
        is_fl2va_shot = shot_generation_mode in {"I2VA", "FL2VA", "L2VA"}
        eff_variant_id = str(snap_item.get("variant_id") or (FL2VA_VARIANT_ID if is_fl2va_shot else variant_id))
        eff_accelerator_id = str(
            snap_item.get("accelerator_id") or (FL2VA_DEFAULT_ACCELERATOR_ID if is_fl2va_shot else accelerator_id)
        )
        shot_second_pass_spec = (
            None
            if (is_fl2va_shot or snap_item.get("second_pass_applied") is False)
            else sp_spec
        )
        raw_frame_roles = snap_item.get("frame_roles")
        shot_frame_roles = dict(raw_frame_roles) if isinstance(raw_frame_roles, dict) else {}
        uses_continuity_first = bool(snap_item.get("uses_continuity_first_frame"))
        uses_continuity_last = bool(snap_item.get("uses_continuity_last_frame"))

        resolved_loras: tuple[StyleLoraSpec, ...] = ()
        motion_loras = tuple(MotionLoraSpec(**item) for item in (snap_item.get("motion_loras") or []))
        if motion_loras and video_stub is None:
            if object_info is None and comfy_client is not None:
                object_info = comfy_client.object_info()
            if platform_factory is None or settings is None:
                raise H3ExecutionError("LORA_NOT_VISIBLE_IN_COMFYUI", "无法核对冻结的 Motion LoRA 文件身份。")
            with platform_factory() as pdb:
                verify_frozen_motion_loras(pdb, settings, motion_loras, object_info=object_info or {})
        if raw_style_loras:
            if video_stub is None and comfy_client is not None and object_info is None:
                object_info = comfy_client.object_info()
            if platform_factory is not None:
                with platform_factory() as pdb:
                    resolved_loras = evaluate_style_lora_selection(
                        pdb,
                        settings,
                        raw_style_loras,
                        variant_id=eff_variant_id,
                        object_info=object_info,
                    )
            else:
                resolved_loras = tuple(
                    StyleLoraSpec(
                        lora_id=str(item.get("lora_id") or ""),
                        lora_name=str(item.get("lora_name") or ""),
                        sha256=str(item.get("sha256") or "").lower(),
                        strength_model=float(item.get("strength_model", 0.65)),
                        trigger_word=str(item.get("trigger_word") or ""),
                    )
                    for item in raw_style_loras
                )

        # Opening-image anchors are explicit frozen slots, not inferred from older notes.
        # A raw-tail continuation never has an opening-image slot.
        guide_slot = snap_item.get("first_frame_guide_slot")
        total_vid_count = len(vid_items) + len(continuity_video_items)
        user_video_soundtracks = tuple(
            idx for idx, item in enumerate(vid_items) if item.get("soundtrack")
        )
        if video_stub is not None:
            stub_img_count = (
                (2 if shot_generation_mode == "FL2VA" else 1)
                if is_fl2va_shot
                else (len(img_items) + len(continuity_image_items))
            )
            stub_decision = decide_low_vram_attention(
                width=width,
                height=height,
                duration_s=render_seconds,
                image_count=stub_img_count,
                audio_count=0 if is_fl2va_shot else len(aud_items) + len(user_video_soundtracks),
                video_count=0 if is_fl2va_shot else total_vid_count,
                guide_frame_count=stub_img_count if is_fl2va_shot else (1 if guide_slot is not None else 0),
                threshold=low_vram_threshold,
            )
            compiled = compile_h3_graph(
                generation_mode=shot_generation_mode,
                variant_id=eff_variant_id,
                accelerator_id=eff_accelerator_id,
                second_pass=shot_second_pass_spec,
                image_count=stub_img_count,
                audio_count=0 if is_fl2va_shot else len(aud_items),
                video_count=0 if is_fl2va_shot else total_vid_count,
                video_soundtracks=() if is_fl2va_shot else user_video_soundtracks,
                first_frame_guide_slot=guide_slot,
                object_info=object_info,
                low_vram_attention=stub_decision.enabled,
                low_vram_decision=stub_decision,
                style_loras=resolved_loras,
                motion_loras=motion_loras,
            )
    except (H3ExecutionError, GraphCompileError, StyleLoraError) as exc:
        return _fail_job_precheck(
            m4_factory,
            job_id,
            expected_state_ver=expected_state_ver,
            status="FAILED",
            code=getattr(exc, "code", "M4_H3_PRECHECK_FAILED"),
            detail=str(exc)[:400],
        )

    # 3. Execute external call OUTSIDE SQLite write transaction, persisting intent right before /prompt
    attempt_id: str | None = None
    out_bytes = b""
    tail_bytes: bytes | None = None
    tail_sha: str | None = None
    out_filename = f"{snap_item['shot_code']}.mp4"
    is_mock_run = video_stub is not None
    prompt_id = ""
    submitted_graph_sha = ""
    oom_fallback_triggered = False
    low_vram_attention_used: bool | None = None
    upscale_provenance: dict[str, Any] | None = None
    relay_intent_persisted = False
    relay_prompt_id = ""

    def _persist_submit_intent(graph_sha: str, _graph: dict[str, Any] | None = None) -> None:
        nonlocal attempt_id, expected_state_ver, submitted_graph_sha
        submitted_graph_sha = graph_sha
        with m4_factory.begin() as db:
            begin_m4_write(db)
            run = db.get(M4ProductionRun, run_info["id"])
            if (
                run is None or run.worker_id != worker_id or run.status not in M4_CLAIMED_RUN_STATUSES
                or (attempt_id is None and run.status in {"PAUSE_REQUESTED", "CANCEL_REQUESTED"})
            ):
                raise H3ExecutionError("M4_RUN_STOPPED", "排片暂停或取消，当前镜尚未提交。")
            j_row = db.get(M4Job, job_id)
            if j_row is None or j_row.state_version != expected_state_ver:
                raise H3ExecutionError("M4_STATE_CONFLICT", "任务状态已被并发修改，中止提交。")
            attempt_no = int(j_row.attempt_count) + 1
            if attempt_id is not None:
                prev_att = db.get(M4JobAttempt, attempt_id)
                if prev_att is not None:
                    prev_att.status = "FAILED"
                    prev_att.error_code = "M4_CUDA_OOM_RETRYING"
                    prev_att.error_detail = "ComfyUI 显存不足 (CUDA OOM)，自动启用 MiniMaxLowVRAMAttention 重试"
                    prev_att.updated_at = m4_utcnow()
                db.add(
                    M4AuditEvent(
                        project_id=run_info["project_id"],
                        actor=f"m4-worker-{worker_id}",
                        stage="production",
                        event_type="M4_H3_OOM_LOW_VRAM_FALLBACK_SCHEDULED",
                        entity_type="m4_job",
                        entity_id=job_id,
                        payload={
                            "shot_code": snap_item["shot_code"],
                            "failed_attempt_id": attempt_id,
                            "next_attempt_no": attempt_no,
                            "fallback_graph_sha256": graph_sha,
                        },
                    )
                )
            att = M4JobAttempt(
                job_id=job_id,
                attempt_no=attempt_no,
                execution_generation=exec_gen,
                status="SUBMITTING",
                prompt_graph_sha256=graph_sha,
                submit_intent_at=m4_utcnow(),
            )
            db.add(att)
            db.flush()
            attempt_id = att.id
            j_row.attempt_count = attempt_no
            j_row.status = "SUBMITTING"
            j_row.state_version += 1
            j_row.updated_at = m4_utcnow()
            expected_state_ver = j_row.state_version

    def _persist_submitted(pid: str) -> None:
        nonlocal expected_state_ver, prompt_id
        prompt_id = pid
        with m4_factory.begin() as db:
            j_row = db.get(M4Job, job_id)
            a_row = db.get(M4JobAttempt, attempt_id) if attempt_id else None
            if j_row and j_row.state_version == expected_state_ver:
                j_row.status = "RUNNING"
                j_row.state_version += 1
                j_row.updated_at = m4_utcnow()
                expected_state_ver = j_row.state_version
            if a_row:
                a_row.prompt_id = pid
                a_row.prompt_graph_sha256 = submitted_graph_sha
                a_row.submit_ack_at = m4_utcnow()
                a_row.status = "RUNNING"
                a_row.updated_at = m4_utcnow()

    def _record_relay_event(event_type: str, evidence: dict[str, Any]) -> None:
        with m4_factory.begin() as db:
            begin_m4_write(db)
            run = db.get(M4ProductionRun, run_info["id"])
            job = db.get(M4Job, job_id)
            if (run is None or run.worker_id != worker_id or run.status not in M4_CLAIMED_RUN_STATUSES
                    or job is None or job.state_version != expected_state_ver or attempt_id is None):
                raise H3ExecutionError("M4_STATE_CONFLICT", "任务状态已变更，无法记录超分回执。")
            db.add(M4AuditEvent(
                project_id=run_info["project_id"], actor=f"m4-worker-{worker_id}", stage="production",
                event_type=event_type, entity_type="m4_job_attempt", entity_id=attempt_id, payload=evidence,
            ))

    def _persist_relay_intent(evidence: dict[str, Any]) -> None:
        nonlocal relay_intent_persisted
        _record_relay_event(_RELAY_INTENT_EVENT, evidence)
        relay_intent_persisted = True

    def _persist_relay_ack(pid: str) -> None:
        nonlocal relay_prompt_id
        relay_prompt_id = pid
        _record_relay_event(_RELAY_ACK_EVENT, {"prompt_id": pid})

    try:
        if video_stub is not None:
            _persist_submit_intent(compiled.graph_sha256)
            stub_res = video_stub(
                job_id=job_id,
                shot_code=snap_item["shot_code"],
                prompt_text=prompt_text,
                duration_s=render_seconds,
                width=width,
                height=height,
                seed=seed,
                references=ref_files_to_upload,
                has_continuity_frame=False,
            )
            out_bytes = stub_res["bytes"] if isinstance(stub_res, dict) else bytes(stub_res)
            is_mock_run = bool(stub_res.get("is_mock", True)) if isinstance(stub_res, dict) else True
            if isinstance(stub_res, dict) and stub_res.get("filename"):
                out_filename = safe_m4_filename(str(stub_res["filename"]))
            default_pid = f"stub-{uuid4().hex[:12]}"
            prompt_id = str(stub_res.get("prompt_id") or default_pid) if isinstance(stub_res, dict) else default_pid
        else:
            if run_info.get("provider") != "tela" and comfy_client is None:
                raise H3ExecutionError("M4_COMFY_CLIENT_UNAVAILABLE", "ComfyUI 客户端不可用。")
            eff_refs = h3_refs
            eff_last_frame_ref: H3ReferenceInput | None = None
            if is_fl2va_shot:
                img_h3_refs = [r for r in h3_refs if r.family == "image"]
                cont_h3_ref = next((r for r in img_h3_refs if r.role_label == "last_frame_continuity"), None)
                ref_by_ver: dict[str, H3ReferenceInput] = {}
                for item, ref_obj in zip(img_items, img_h3_refs[: len(img_items)], strict=False):
                    ver_id = str(item.get("asset_version_id") or "")
                    if ver_id:
                        ref_by_ver[ver_id] = ref_obj
                first_ver_id = next((k for k, v in shot_frame_roles.items() if v == "first_frame"), None)
                # A pure empty shot can already have an exact first image chosen by the
                # automatic mode policy. Use that frozen choice, never the first upload.
                # Authored roles still win, including for legacy snapshots.
                frozen_mode = snap_item.get("mode_resolution")
                if (
                    first_ver_id is None
                    and isinstance(frozen_mode, dict)
                    and frozen_mode.get("source") == "auto"
                    and frozen_mode.get("mode") == shot_generation_mode
                ):
                    first_ver_id = str(frozen_mode.get("first_frame_asset_id") or "") or None
                last_ver_id = next((k for k, v in shot_frame_roles.items() if v == "last_frame"), None)
                if uses_continuity_last and next_first_h3_ref is not None:
                    eff_last_frame_ref = next_first_h3_ref
                elif last_ver_id:
                    eff_last_frame_ref = ref_by_ver.get(last_ver_id)
                if shot_generation_mode == "L2VA":
                    # A keyframe mode never takes a reference picture as a keyframe: this take only
                    # has to end on the given picture, so it carries no first frame at all.
                    if eff_last_frame_ref is None:
                        raise H3ExecutionError("FL2VA_FRAME_SLOT_MISSING", "尾帧模式缺少尾帧图片。")
                    eff_refs = []
                else:
                    chosen_first_ref = (
                        cont_h3_ref
                        if (uses_continuity_first and cont_h3_ref is not None)
                        else (ref_by_ver.get(first_ver_id) if first_ver_id else None)
                    )
                    if chosen_first_ref is None:
                        raise H3ExecutionError(
                            "FL2VA_FRAME_SLOT_MISSING", f"{shot_generation_mode} 缺少可用首帧图片。",
                        )
                    eff_refs = [chosen_first_ref]
                    if shot_generation_mode == "FL2VA" and eff_last_frame_ref is None:
                        raise H3ExecutionError("FL2VA_FRAME_SLOT_MISSING", "FL2VA 缺少尾帧图片。")
            from shine.foundation.h3 import MIE_TELA_PROTOCOL

            frozen_runtime = snap_item.get("tela_runtime") or {}
            mie = frozen_runtime.get("protocol") == MIE_TELA_PROTOCOL
            h3_req = H3ExecutionRequest(
                tela_runtime=frozen_runtime if mie else None,
                generation_mode=shot_generation_mode,  # type: ignore[arg-type]
                last_frame_reference=eff_last_frame_ref,
                prompt_text=prompt_text,
                prompt_sha256=str(snap_item["prompt_sha256"]),
                duration_s=render_seconds,
                width=width,
                height=height,
                seed=seed,
                references=eff_refs,
                hold_latent=hold_latent_ref,
                tail_latent=bool(snap_item.get("tail_latent")),
                variant_id=eff_variant_id,
                accelerator_id=eff_accelerator_id,
                second_pass=shot_second_pass_spec,
                idempotency_key=idempotency_key,
                recipe_sha256=snap_item.get("recipe_sha256"),
                extra_data={"shine_line": "manual4", "job_id": job_id, "run_id": run_info["id"]},
                dialogue=_shift_dialogue(snap_item.get("dialogue"), hold_seconds),
                reference_manifest=[
                    *[r for r in ref_items if not r.get("is_continuity_slot")],
                    *([continuity_ref_item] if continuity_ref_item else []),
                    *continuity_image_items,
                    *continuity_video_items,
                ],
                normalize_audio_prompt=True,
                ffmpeg_path=(getattr(settings, "ffmpeg_path", "ffmpeg") if settings else None) or "ffmpeg",
                low_vram_attention_token_threshold=low_vram_threshold,
                retry_on_oom_with_low_vram=oom_retry_enabled,
                first_frame_guide_slot=guide_slot,
                style_loras=resolved_loras,
                motion_loras=motion_loras,
            )
            render_timeout_s = float(
                max(60, int(getattr(settings, "comfy_render_timeout_seconds", 3600) or 3600))
            )
            if run_info.get("provider") == "tela":
                import tempfile

                from shine.foundation.h3 import run_tela_h3_ref2va

                active_tela_client = tela_client or (tela_instance.client if tela_instance is not None else None)
                if active_tela_client is None:
                    raise H3ExecutionError("M4_TELA_CLIENT_UNAVAILABLE", "Tela 客户端不可用。")

                if frozen_runtime and tela_instance is not None:
                    from shine.foundation.h3 import h3_runtime_drift

                    live_identity = (getattr(tela_instance, "spec", None) or {}).get("model_identity") or {}
                    drift = h3_runtime_drift(frozen_runtime, live_identity)
                    if drift:
                        # The batch froze one runtime and this instance is another:
                        # the take is not submitted, and the difference is named.
                        return _fail_job_precheck(
                            m4_factory,
                            job_id,
                            expected_state_ver=expected_state_ver,
                            status="NEEDS_REVIEW",
                            code="M4_TELA_RUNTIME_CHANGED",
                            detail=(
                                "本批次冻结的 Tela 运行时与当前实例不一致（"
                                + "、".join(drift)
                                + "），拒绝改用新运行时提交。"
                            ),
                        )

                def _tela_before_submit(evidence: dict[str, Any]) -> None:
                    sha = str(evidence.get("prompt_graph_sha256") or evidence.get("intent_sha256") or "")
                    _persist_submit_intent(sha)

                def _tela_should_cancel() -> bool:
                    with m4_factory() as cdb:
                        cur = cdb.get(M4ProductionRun, run_info["id"])
                        return bool(cur and cur.status in {"CANCEL_REQUESTED", "CANCELLED"})

                if mie:
                    from shine.foundation.h3 import assert_tela_instance_ownership

                    def _mie_heartbeat() -> None:
                        assert_tela_instance_ownership(platform_factory, tela_instance)
                        heartbeat_m4_worker(m4_factory, worker_id, status="RUNNING", current_run_id=run_info["id"])

                    _mie_heartbeat()
                    receipt = ComfyH3Executor().execute(
                        active_tela_client, h3_req,
                        on_before_submit=_persist_submit_intent, on_submitted=_persist_submitted,
                        object_info=object_info, poll_timeout_s=render_timeout_s, poll_interval_s=0.5,
                        should_cancel=_tela_should_cancel, on_heartbeat=_mie_heartbeat,
                    )
                    _mie_heartbeat()
                else:
                    tela_work = m4_root / "tela-work"
                    tela_work.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=tela_work, prefix=f"job-{job_id[:8]}-") as tdir:
                        receipt = run_tela_h3_ref2va(
                            active_tela_client,
                            h3_req,
                            work_dir=Path(tdir),
                            instance_startup_id=str(getattr(tela_instance, "startup_id", "injected-tela")),
                            config_sha256=str(
                                getattr(tela_instance, "config_sha256", snap_item.get("recipe_sha256") or "")
                            ),
                            model_identity=(getattr(tela_instance, "spec", None) or {}).get("model_identity"),
                            on_before_submit=_tela_before_submit,
                            on_submitted=_persist_submitted,
                            on_heartbeat=lambda: heartbeat_m4_worker(
                                m4_factory, worker_id, status="RUNNING", current_run_id=run_info["id"]
                            ),
                            should_cancel=_tela_should_cancel,
                            timeout_s=render_timeout_s,
                        )
            else:
                if comfy_client is None:
                    raise H3ExecutionError("M4_COMFY_CLIENT_UNAVAILABLE", "ComfyUI 客户端不可用。")
                receipt = ComfyH3Executor().execute(
                    comfy_client,
                    h3_req,
                    on_before_submit=_persist_submit_intent,
                    on_submitted=_persist_submitted,
                    object_info=object_info,
                    poll_timeout_s=render_timeout_s,
                    poll_interval_s=0.5,
                )
            oom_fallback_triggered = bool(receipt.oom_fallback_triggered)
            low_vram_attention_used = receipt.low_vram_attention_used
            heartbeat_m4_worker(m4_factory, worker_id, status="RUNNING", current_run_id=run_info["id"])
            if receipt.status == "cancelled":
                return "CANCEL_ACK"
            if receipt.status == "timeout":
                pid_note = f"（prompt_id={receipt.prompt_id or prompt_id}）" if (receipt.prompt_id or prompt_id) else ""
                base_msg = receipt.error or "ComfyUI 轮询超时，需要核对队列与历史。"
                raise ComfySubmissionUncertain(f"{base_msg}{pid_note}")
            if receipt.status != "completed" or receipt.output_bytes is None:
                raise H3ExecutionError(
                    receipt.error_code or "M4_RENDER_FAILED",
                    receipt.error or "ComfyUI 执行失败。",
                )
            if oom_fallback_triggered:
                logger.info(
                    "m4_h3_oom_low_vram_fallback_succeeded job_id=%s prompt_id=%s",
                    job_id,
                    receipt.prompt_id or prompt_id,
                )
            out_filename = safe_m4_filename(receipt.output_filename or out_filename)
            out_bytes = receipt.output_bytes
            tail_bytes = receipt.tail_latent_bytes
            tail_sha = receipt.tail_latent_sha256
            prompt_id = receipt.prompt_id or prompt_id
            submitted_graph_sha = receipt.prompt_graph_sha256

        if upscale_cfg is not None:
            if is_mock_run:
                upscale_provenance = {
                    "enabled": True,
                    "stage": "relayvsr_x2",
                    "engine": str(upscale_cfg.get("engine") or "relayvsr"),
                    "variant": str(upscale_cfg.get("variant") or "x2"),
                    "quality_preset": str(upscale_cfg.get("quality_preset") or "balanced"),
                    "source_sha256": sha256_bytes(out_bytes),
                    "is_mock": True,
                }
            else:
                out_bytes, upscale_provenance = run_relayvsr_x2_upscale(
                    comfy_client,
                    out_bytes,
                    work_dir=m4_root,
                    object_info=object_info,
                    quality_preset=str(upscale_cfg.get("quality_preset") or "balanced"),
                    seed=seed,
                    idempotency_key=f"{idempotency_key}:relayvsr",
                    on_before_submit=_persist_relay_intent,
                    on_submitted=_persist_relay_ack,
                    ffmpeg_path=(getattr(settings, "ffmpeg_path", "ffmpeg") if settings else None) or "ffmpeg",
                    ffprobe_path=(getattr(settings, "ffprobe_path", "ffprobe") if settings else None) or "ffprobe",
                    poll_timeout_s=float(
                        max(60, int(getattr(settings, "comfy_render_timeout_seconds", 3600) or 3600))
                    ),
                    on_heartbeat=lambda: heartbeat_m4_worker(
                        m4_factory, worker_id, status="RUNNING", current_run_id=run_info["id"]
                    ),
                )
                heartbeat_m4_worker(m4_factory, worker_id, status="RUNNING", current_run_id=run_info["id"])
                stem = Path(out_filename).stem or snap_item["shot_code"]
                out_filename = safe_m4_filename(f"{stem}-relayvsr-x2.mp4")

    except ComfySubmissionUncertain as exc:
        code = "M4_RELAY_RESULT_UNCONFIRMED" if relay_intent_persisted else "M4_COMFY_SUBMISSION_OUTCOME_UNKNOWN"
        detail = f"{exc}（RelayVSR prompt_id={relay_prompt_id}）" if relay_prompt_id else str(exc)
        with m4_factory.begin() as db:
            j_row = db.get(M4Job, job_id)
            a_row = db.get(M4JobAttempt, attempt_id) if attempt_id else None
            if j_row:
                j_row.status = "NEEDS_REVIEW"
                j_row.failure_code = code
                j_row.failure_detail = detail
                j_row.state_version += 1
                j_row.updated_at = m4_utcnow()
            if a_row:
                a_row.status = "NEEDS_REVIEW"
                a_row.error_code = code
                a_row.error_detail = detail
                a_row.updated_at = m4_utcnow()
        return "NEEDS_REVIEW"
    except Exception as exc:
        from shine.foundation.h3 import TelaSubmissionUncertain

        if isinstance(exc, TelaSubmissionUncertain):
            code = "M4_TELA_SUBMISSION_OUTCOME_UNKNOWN"
            detail = str(exc)[:400]
            with m4_factory.begin() as db:
                j_row = db.get(M4Job, job_id)
                a_row = db.get(M4JobAttempt, attempt_id) if attempt_id else None
                if j_row:
                    j_row.status = "NEEDS_REVIEW"
                    j_row.failure_code = code
                    j_row.failure_detail = detail
                    j_row.state_version += 1
                    j_row.updated_at = m4_utcnow()
                if a_row:
                    a_row.status = "NEEDS_REVIEW"
                    a_row.error_code = code
                    a_row.error_detail = detail
                    a_row.updated_at = m4_utcnow()
            return "NEEDS_REVIEW"
        if isinstance(exc, H3ExecutionError) and exc.code == "M4_RUN_STOPPED":
            return "STOPPED"
        with m4_factory.begin() as db:
            j_row = db.get(M4Job, job_id)
            a_row = db.get(M4JobAttempt, attempt_id) if attempt_id else None
            if j_row:
                j_row.status = "FAILED"
                j_row.failure_code = getattr(exc, "code", "M4_RENDER_FAILED")
                j_row.failure_detail = str(exc)[:400]
                j_row.state_version += 1
                j_row.updated_at = m4_utcnow()
            if a_row:
                a_row.status = "FAILED"
                a_row.error_code = getattr(exc, "code", "M4_RENDER_FAILED")
                a_row.error_detail = str(exc)[:400]
                a_row.updated_at = m4_utcnow()
        return "FAILED"

    # 4. Store render output immutably & run Technical QC
    rel_out, out_sha, abs_out = store_m4_bytes(
        m4_root,
        run_info["project_id"],
        "renders",
        out_filename,
        out_bytes,
    )
    tail_rel: str | None = None
    if tail_bytes:
        tail_rel, tail_sha, _tail_abs = store_m4_bytes(
            m4_root,
            run_info["project_id"],
            "continuity",
            f"tail_{job_id}.latent",
            tail_bytes,
        )

    expect_audio = len(aud_items) > 0
    if is_mock_run:
        qc = run_m4_technical_qc(
            abs_out,
            expectations=M4TechnicalExpectations(
                duration_s=render_seconds,
                duration_tolerance_s=1.0,
                expect_audio=expect_audio,
                expected_fps=24.0,
                require_decodable=False,
            ),
            ffprobe_path="",
            ffmpeg_path="",
        )
    else:
        qc = evaluate_h3_technical_qc(
            abs_out,
            duration_s=render_seconds,
            duration_tolerance_s=1.0,
            expect_audio=expect_audio,
            # The same frozen contract the seven-stage path checks: the plan's
            # frame size and the frames the graph really asked the renderer for.
            expected_width=width,
            expected_height=height,
            expected_frames=nominal_frame_count(render_seconds),
            ffprobe_path=(getattr(settings, "ffprobe_path", "ffprobe") if settings else None) or "ffprobe",
            ffmpeg_path=(getattr(settings, "ffmpeg_path", "ffmpeg") if settings else None) or "ffmpeg",
        )

    final_status = _qc_status_for(qc)
    if upscale_provenance is not None:
        qc["upscale"] = upscale_provenance
    with m4_factory.begin() as db:
        j_row = db.get(M4Job, job_id)
        a_row = db.get(M4JobAttempt, attempt_id) if attempt_id else None
        if j_row:
            j_row.status = final_status
            j_row.output_storage_path = rel_out
            j_row.output_sha256 = out_sha
            j_row.output_bytes = len(out_bytes)
            j_row.measured_duration_s = qc["duration_s"]
            j_row.measured_width = qc["width"]
            j_row.measured_height = qc["height"]
            j_row.measured_fps = qc["fps"]
            j_row.qc_result = qc
            if tail_rel:
                j_row.tail_latent_path = tail_rel
                j_row.tail_latent_sha256 = tail_sha
            j_row.failure_code = (
                None
                if final_status == "PASSED"
                else ("M4_TECHNICAL_QC_NEEDS_REVIEW" if final_status == "NEEDS_REVIEW" else "M4_TECHNICAL_QC_FAILED")
            )
            j_row.failure_detail = "" if final_status == "PASSED" else f"技术质检结论：{qc['result']}"
            j_row.state_version += 1
            j_row.updated_at = m4_utcnow()
        if a_row:
            a_row.prompt_id = a_row.prompt_id or prompt_id
            a_row.prompt_graph_sha256 = submitted_graph_sha
            a_row.output_filename = out_filename
            a_row.output_sha256 = out_sha
            a_row.output_bytes = len(out_bytes)
            a_row.status = final_status
            a_row.updated_at = m4_utcnow()
        db.add(
            M4AuditEvent(
                project_id=run_info["project_id"],
                actor=f"m4-worker-{worker_id}",
                stage="production",
                event_type=f"M4_JOB_{final_status}",
                entity_type="m4_job",
                entity_id=job_id,
                payload={
                    "shot_code": snap_item["shot_code"],
                    "sha256": out_sha,
                    "is_mock": is_mock_run,
                    "oom_fallback_triggered": oom_fallback_triggered,
                    "low_vram_attention_used": low_vram_attention_used,
                    **({"tela_runtime": snap_item["tela_runtime"]} if snap_item.get("tela_runtime") else {}),
                    **({"upscale": upscale_provenance} if upscale_provenance is not None else {}),
                },
            )
        )
    return final_status


def execute_next_m4_run(
    platform_factory: sessionmaker,
    m4_factory: sessionmaker,
    settings: Any,
    m4_root: Path,
    *,
    worker_id: str,
    video_stub: Any = None,
    tela_client: Any = None,
) -> str | None:
    """Claim and run one pending M4ProductionRun end-to-end. Returns run_id or None."""
    run_id = _claim_next_run(m4_factory, worker_id)
    if run_id is None:
        return None

    run_info, items_by_shot, queued_job_ids = _load_run_context(m4_factory, run_id)
    heartbeat_m4_worker(m4_factory, worker_id, status="RUNNING", current_run_id=run_id)
    confirmed_cancelled_job_id: str | None = None

    try:
        if video_stub is not None or run_info["provider"] == "mock":
            for jid in queued_job_ids:
                with m4_factory() as db:
                    job_obj = db.get(M4Job, jid)
                    shot_id = job_obj.shot_id if job_obj else ""
                item = items_by_shot.get(shot_id)
                if item is None:
                    continue
                outcome = _execute_single_job(
                    m4_factory,
                    m4_root,
                    run_info,
                    jid,
                    item,
                    worker_id=worker_id,
                    video_stub=video_stub,
                    platform_factory=platform_factory,
                    settings=settings,
                )
                if outcome in {"STOPPED", "NEEDS_REVIEW"}:
                    break
        else:
            local_enabled = (
                getattr(settings, "render_provider", "mock") == "comfyui"
                or os.getenv("SHINE_ENABLE_LOCAL_EXECUTION", "").strip().lower() in {"1", "true", "yes"}
            )
            if not local_enabled:
                with m4_factory.begin() as db:
                    r = db.get(M4ProductionRun, run_id)
                    if r:
                        r.status = "FAILED"
                        r.error_code = "M4_LOCAL_COMFY_DISABLED"
                        r.error_detail = "本地 ComfyUI 执行未开启（SHINE_ENABLE_LOCAL_EXECUTION=0）。"
                        r.updated_at = m4_utcnow()
                return run_id

            def _on_lease(lease_id: str, lease_owner: str) -> None:
                with m4_factory.begin() as db:
                    r = db.get(M4ProductionRun, run_id)
                    if r is not None:
                        r.lease_id = lease_id
                        r.lease_owner = lease_owner
                        r.updated_at = m4_utcnow()

            def _on_hb() -> None:
                heartbeat_m4_worker(m4_factory, worker_id, status="RUNNING", current_run_id=run_id)

            if run_info["provider"] == "tela":
                from contextlib import nullcontext

                from shine.foundation.h3 import managed_tela_server

                frozen_tela = next(
                    (item.get("tela_runtime") for item in items_by_shot.values() if item.get("tela_runtime")),
                    None,
                )
                tela_ctx = (
                    nullcontext(None)
                    if tela_client is not None
                    else managed_tela_server(
                        platform_factory,
                        settings,
                        purpose="tela_h3",
                        owner=f"m4:tela-{worker_id[:16]}-{run_id[:8]}-{uuid4().hex[:8]}",
                        on_lease_acquired=_on_lease,
                        on_heartbeat=_on_hb,
                        **({"frozen_runtime": frozen_tela} if frozen_tela else {}),
                    )
                )
                cancel_receipt_job_id: str | None = None
                with tela_ctx as tela_inst:
                    for jid in queued_job_ids:
                        with m4_factory() as db:
                            job_obj = db.get(M4Job, jid)
                            shot_id = job_obj.shot_id if job_obj else ""
                        item = items_by_shot.get(shot_id)
                        if item is None:
                            continue
                        outcome = _execute_single_job(
                            m4_factory,
                            m4_root,
                            run_info,
                            jid,
                            item,
                            worker_id=worker_id,
                            tela_instance=tela_inst,
                            tela_client=tela_client,
                            platform_factory=platform_factory,
                            settings=settings,
                        )
                        if outcome == "CANCEL_ACK":
                            cancel_receipt_job_id = jid
                            break
                        if outcome in {"STOPPED", "NEEDS_REVIEW"}:
                            break
                # If shutting down the owned renderer fails, control never
                # reaches this assignment: keep the original unknown protection.
                confirmed_cancelled_job_id = cancel_receipt_job_id
            else:
                with managed_m4_comfyui(
                    platform_factory,
                    m4_factory,
                    settings,
                    m4_root,
                    owner=f"m4-worker-{worker_id[:16]}-{run_id[:8]}-{uuid4().hex[:8]}",
                    on_lease_acquired=_on_lease,
                    on_heartbeat=_on_hb,
                ) as (client, _spec):
                    object_info = client.object_info()
                    relay_enabled = bool(((run_info["config"] or {}).get("upscale") or {}).get("enabled"))
                    for index, jid in enumerate(queued_job_ids):
                        with m4_factory() as db:
                            job_obj = db.get(M4Job, jid)
                            shot_id = job_obj.shot_id if job_obj else ""
                        item = items_by_shot.get(shot_id)
                        if item is None:
                            continue
                        outcome = _execute_single_job(
                            m4_factory,
                            m4_root,
                            run_info,
                            jid,
                            item,
                            worker_id=worker_id,
                            comfy_client=client,
                            object_info=object_info,
                            platform_factory=platform_factory,
                            settings=settings,
                        )
                        if outcome in {"STOPPED", "NEEDS_REVIEW"}:
                            break
                        if relay_enabled and index + 1 < len(queued_job_ids):
                            client.free_models()
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        exc_code = getattr(exc, "code", None) or (
            detail.get("code") if isinstance(detail, dict)
            else detail if isinstance(detail, str) else None
        ) or "M4_RUN_EXECUTION_ERROR"
        with m4_factory.begin() as db:
            begin_m4_write(db)
            r = db.get(M4ProductionRun, run_id)
            if r and r.worker_id == worker_id and r.status in M4_CLAIMED_RUN_STATUSES:
                r.error_code = str(exc_code)[:120]
                detail_msg = (
                    detail.get("message")
                    if isinstance(detail, dict) and detail.get("message")
                    else exc
                )
                r.error_detail = str(detail_msg)[:400]
                r.updated_at = m4_utcnow()
    finally:
        with m4_factory.begin() as db:
            begin_m4_write(db)
            r = db.get(M4ProductionRun, run_id)
            if r and r.worker_id == worker_id and r.status in M4_CLAIMED_RUN_STATUSES:
                jobs = db.scalars(select(M4Job).where(M4Job.run_id == run_id)).all()
                _settle_run(
                    db, r, list(jobs), confirmed_cancelled_job_id=confirmed_cancelled_job_id,
                )
            if r and r.status == "FAILED":
                now = m4_utcnow()
                for qjob in db.scalars(select(M4Job).where(
                    M4Job.run_id == run_id, M4Job.status == "QUEUED",
                )).all():
                    has_attempt = db.scalar(select(M4JobAttempt.id).where(
                        M4JobAttempt.job_id == qjob.id).limit(1))
                    if has_attempt is not None:
                        continue
                    qjob.status = "FAILED"
                    qjob.failure_code = r.error_code or "M4_RUN_FAILED_BEFORE_SUBMIT"
                    qjob.failure_detail = r.error_detail or "所属批次已失败，未提交到 ComfyUI。"
                    qjob.state_version += 1
                    qjob.updated_at = now
        heartbeat_m4_worker(m4_factory, worker_id, status="IDLE", current_run_id=None)
    return run_id


def serve_worker(*, once: bool = False, poll_interval: float = 2.0, worker_id: str | None = None) -> int:
    settings = Settings.from_env()
    m4_root = manual4_data_root(settings.data_dir)
    m4_root.mkdir(parents=True, exist_ok=True)
    platform_engine = make_m4_engine(settings.database_url)
    platform_factory = make_m4_session_factory(platform_engine)
    m4_engine = make_m4_engine(manual4_database_url(settings.data_dir))
    ensure_m4_schema(m4_engine)
    m4_factory = make_m4_session_factory(m4_engine)

    wid = worker_id or f"m4-{os.getpid()}-{uuid4().hex[:6]}"
    register_m4_worker(m4_factory, wid, status="IDLE")
    reconcile_m4_renderer(platform_factory, m4_factory, settings.data_dir)
    reconcile_stalled_m4_runs(m4_factory, m4_root=m4_root, settings=settings)
    next_reconciliation = time.monotonic() + 30.0

    stopping = False

    def _handle_sig(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        while not stopping:
            try:
                handled = execute_next_m4_run(platform_factory, m4_factory, settings, m4_root, worker_id=wid)
                if once:
                    break
                if handled is None:
                    try:
                        reconcile_m4_renderer(platform_factory, m4_factory, settings.data_dir)
                    except Exception:
                        pass
                    if time.monotonic() >= next_reconciliation:
                        reconcile_stalled_m4_runs(m4_factory, m4_root=m4_root, settings=settings)
                        next_reconciliation = time.monotonic() + 30.0
                    heartbeat_m4_worker(m4_factory, wid, status="IDLE", current_run_id=None)
                    time.sleep(max(0.5, poll_interval))
            except OperationalError as exc:
                if once or not _is_sqlite_lock_error(exc):
                    raise
                logger.warning("m4_worker_tick_sqlite_locked worker_id=%s err=%s", wid, exc)
                time.sleep(max(0.5, poll_interval))
            except Exception:
                if once:
                    raise
                logger.exception("m4_worker_tick_error worker_id=%s", wid)
                time.sleep(max(1.0, poll_interval))
    finally:
        try:
            heartbeat_m4_worker(m4_factory, wid, status="OFFLINE", current_run_id=None)
        except Exception:
            logger.warning("m4_worker_offline_heartbeat_failed worker_id=%s", wid)
        m4_engine.dispose()
        platform_engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Shine Manual4 isolated Worker")
    parser.add_argument("--once", action="store_true", help="Claim and execute at most one pending run")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--worker-id", type=str, default=None)
    args = parser.parse_args()
    return serve_worker(once=args.once, poll_interval=args.poll_interval, worker_id=args.worker_id)


if __name__ == "__main__":
    raise SystemExit(main())
