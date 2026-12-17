"""The RelayVSR X2 post-production stage: one work ledger, one scheduler.

This module is the execution chain of the RelayVSR upscale stage, driven by
the resident Worker through the same ``ResourceLease`` admission as every
other model stage (``resource_slot("RELAYVSR", ...)``) - there is no second
queue, no second scheduler and no sidecar process.  Items are created only
after a run's episode has all its H3 shots really passed (the H3 lease is
therefore already released), which is the two-stage handover the plan
requires: H3 first, Relay after, never both resident.

Discipline kept from the rest of the pipeline:

* the submit intent (``intent_sha256``) persists BEFORE ``/prompt`` and the
  external ``prompt_id`` right after it; an UNKNOWN outcome is a permanent
  fact (``external_outcome='UNKNOWN'``) that only reconciliation may settle;
* the source artifact's bytes are re-verified before the stage runs and the
  upscaled output must satisfy the 2x/fps/duration contract or the item goes
  to NEEDS_REVIEW - never a silent 1.5x;
* the source audio track is muxed back losslessly (``-c:v copy -c:a copy``)
  because the Relay graph deliberately renders video only;
* the readiness gate re-checks the live renderer before anything is
  submitted: when the native node contract is missing every item
  fails with the named backend blocker instead of pretending to run.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.comfyops import relayvsr
from shine.comfyops.scheduler import resource_slot
from shine.models import Job, MediaArtifact, PostEnhancementOrder, RelayUpscaleItem, utcnow
from shine.security import sha256_bytes

#: Item states.  ``SUBMIT_INTENT``/``RUNNING`` are live; ``NEEDS_REVIEW``
#: covers QC failures and UNKNOWN external outcomes - both wait for the
#: operator, never an automatic resubmission.
RELAY_ITEM_LIVE_STATUSES = ("PENDING", "SUBMIT_INTENT", "RUNNING")
RELAY_ITEM_TERMINAL_STATUSES = ("PASSED", "FAILED", "NEEDS_REVIEW", "CANCELLED")

CLAIM_LEASE_SECONDS = 900
HEARTBEAT_SECONDS = 300


def _run_strategy(package_manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    return ((package_manifest or {}).get("binding") or {}).get("strategy")


def run_upscale_enabled(package_manifest: dict[str, Any] | None) -> bool:
    strategy = _run_strategy(package_manifest)
    if not strategy:
        return False
    upscale = strategy.get("upscale") or {}
    return bool(upscale.get("enabled"))


def enqueue_relay_items_for_episode(db: Session, run, episode, passed_jobs: dict[str, Job]) -> int:
    """Create the episode's upscale items, idempotently, from passed jobs.

    Called from the run coordinator right before an episode delivery would
    be queued.  Only shots whose job really passed (with a real artifact)
    get an item; ``(project_id, job_id, stage)`` is unique so a re-advance
    never duplicates the work.
    """
    created = 0
    for shot_id in episode.shot_ids:
        job = passed_jobs.get(shot_id)
        if job is None or not job.artifact_id:
            continue
        existing = db.scalar(
            select(RelayUpscaleItem.id).where(
                RelayUpscaleItem.project_id == run.project_id,
                RelayUpscaleItem.job_id == job.id,
                RelayUpscaleItem.stage == "relayvsr_x2",
            )
        )
        if existing:
            continue
        artifact = db.get(MediaArtifact, job.artifact_id)
        if artifact is None or artifact.is_mock:
            continue
        db.add(
            RelayUpscaleItem(
                project_id=run.project_id,
                run_id=run.id,
                series_id=None,
                job_id=job.id,
                shot_id=shot_id,
                stage="relayvsr_x2",
                source_artifact_id=artifact.id,
                source_sha256=artifact.sha256,
                status="PENDING",
                payload={"engine": "relayvsr", "variant": "x2", "detail": 1.0},
            )
        )
        db.flush()  # the unique key must see this transaction's own rows
        created += 1
    return created


def episode_relay_items_unfinished(db: Session, run_id: str, episode) -> int:
    """How many of this episode's upscale items are not terminal yet.

    The episode delivery waits for the upscale stage when the run's frozen
    strategy enabled it: assembling before the upscale finishes would
    silently deliver the un-upscaled clip as the final one.
    """
    shot_ids = list(episode.shot_ids or [])
    if not shot_ids:
        return 0
    jobs = db.scalars(select(Job).where(Job.shot_id.in_(shot_ids), Job.status == "PASSED", Job.stale.is_(False))).all()
    if not jobs:
        return 0
    job_ids = [job.id for job in jobs]
    return len(
        db.scalars(
            select(RelayUpscaleItem.id).where(
                RelayUpscaleItem.run_id == run_id,
                RelayUpscaleItem.job_id.in_(job_ids),
                RelayUpscaleItem.status.in_(RELAY_ITEM_LIVE_STATUSES),
            )
        ).all()
    )


def episode_relay_gate(db: Session, run_id: str, episode, passed_jobs: dict[str, Job]) -> dict[str, Any]:
    """Single verdict for whether an upscale-enabled episode is ready to assemble.

    Never allows a failed or review-pending upscale item to be silently skipped
    in favor of the un-upscaled 1x clip: either every current shot has a
    verified 2x artifact, or the episode waits (PENDING) / blocks by name.
    """
    shot_ids = list(episode.shot_ids or [])
    if not shot_ids:
        return {"ready": True, "status": "PASSED"}
    items = db.scalars(
        select(RelayUpscaleItem).where(
            RelayUpscaleItem.run_id == run_id,
            RelayUpscaleItem.stage == "relayvsr_x2",
        )
    ).all()
    by_job = {row.job_id: row for row in items}
    for shot_id in shot_ids:
        job = passed_jobs.get(shot_id)
        if job is None:
            return {"ready": False, "status": "PENDING"}
        item = by_job.get(job.id)
        if item is None or item.status in RELAY_ITEM_LIVE_STATUSES:
            return {"ready": False, "status": "PENDING"}
        if item.status != "PASSED" or relay_artifact_for_job(db, job.id) is None:
            return {
                "ready": False,
                "status": "BLOCKED",
                "code": item.error_code or f"RELAY_UPSCALE_{item.status}",
                "shot_id": shot_id,
            }
    return {"ready": True, "status": "PASSED"}


def relay_artifact_for_job(db: Session, job_id: str) -> MediaArtifact | None:
    """The passed upscale artifact of a job, or None.

    The delivery EDL prefers this artifact when the strategy enabled the
    upscale: it is the same shot's approved highest stage.
    """
    item = db.scalar(
        select(RelayUpscaleItem)
        .where(
            RelayUpscaleItem.order_id.is_(None),
            RelayUpscaleItem.job_id == job_id,
            RelayUpscaleItem.status == "PASSED",
        )
        .order_by(RelayUpscaleItem.updated_at.desc())
    )
    if item is None or not item.output_artifact_id:
        return None
    artifact = db.get(MediaArtifact, item.output_artifact_id)
    if artifact is None or artifact.is_mock or artifact.sha256 != (item.output_sha256 or ""):
        return None
    return artifact


def claim_relay_item(db: Session, worker_id: str) -> RelayUpscaleItem | None:
    """Lease one unit. An interrupted external call is never submitted a second time."""
    from uuid import uuid4

    from sqlalchemy import update

    now = utcnow()
    for stale in db.scalars(
        select(RelayUpscaleItem).where(
            RelayUpscaleItem.order_id.is_not(None),
            RelayUpscaleItem.status.in_(("RUNNING", "SUBMIT_INTENT")),
            RelayUpscaleItem.lease_expires_at <= now,
        )
    ):
        where = (
            RelayUpscaleItem.id == stale.id,
            RelayUpscaleItem.lease_owner == stale.lease_owner,
            RelayUpscaleItem.lease_expires_at <= now,
            RelayUpscaleItem.state_version == stale.state_version,
        )
        db.execute(
            update(RelayUpscaleItem)
            .where(*where)
            .values(status="PENDING", lease_owner=None, lease_expires_at=None, state_version=stale.state_version + 1)
            .execution_options(synchronize_session=False)
        )
    item = db.scalar(
        select(RelayUpscaleItem.id)
        .where(RelayUpscaleItem.status == "PENDING")
        .order_by(RelayUpscaleItem.created_at, RelayUpscaleItem.id)
        .limit(1)
    )
    if item is None:
        return None
    result = db.execute(
        update(RelayUpscaleItem)
        .where(RelayUpscaleItem.id == item, RelayUpscaleItem.status == "PENDING")
        .values(
            status="RUNNING",
            worker_id=worker_id,
            state_version=RelayUpscaleItem.state_version + 1,
            lease_owner=f"relayvsr:{uuid4()}",
            lease_expires_at=now + timedelta(seconds=CLAIM_LEASE_SECONDS),
            heartbeat_at=now,
        )
    )
    if result.rowcount == 1:
        return db.get(RelayUpscaleItem, item, populate_existing=True)
    return None


def _fail_item(
    db: Session, item: RelayUpscaleItem, code: str, details: dict | None = None, *, needs_review: bool = True
) -> None:
    item.status = "NEEDS_REVIEW" if needs_review else "FAILED"
    item.state_version += 1
    item.error_code = code
    item.lease_owner = None
    item.lease_expires_at = None
    if details:
        item.payload = {**(item.payload or {}), "last_error": details}


def _persist_intent(db: Session, item: RelayUpscaleItem, intent: str) -> None:
    item.intent_sha256 = intent
    item.status = "SUBMIT_INTENT"
    item.state_version += 1
    item.heartbeat_at = utcnow()


def _record_prompt_id(db: Session, item: RelayUpscaleItem, prompt_id: str) -> None:
    item.prompt_id = prompt_id
    item.external_outcome = "SENT"
    item.state_version += 1
    item.heartbeat_at = utcnow()


def _record_unknown(db: Session, item: RelayUpscaleItem, reason: str) -> None:
    item.external_outcome = "UNKNOWN"
    item.state_version += 1
    item.payload = {**(item.payload or {}), "unknown_reason": reason}
    _fail_item(db, item, "RELAY_SUBMISSION_OUTCOME_UNKNOWN")


def _resolve_ffmpeg(settings) -> str:
    """The configured FFmpeg binary, with the bundled fallback of last resort."""
    import shutil

    configured = settings.ffmpeg_path or "ffmpeg"
    found = shutil.which(configured) if configured else None
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - the binary is optional
        return configured


class _ClaimLost(Exception):
    pass


def _owned(db, item_id, token):
    from sqlalchemy import update

    now = utcnow()
    result = db.execute(
        update(RelayUpscaleItem)
        .where(
            RelayUpscaleItem.id == item_id,
            RelayUpscaleItem.lease_owner == token,
            RelayUpscaleItem.status.in_(("RUNNING", "SUBMIT_INTENT")),
            RelayUpscaleItem.lease_expires_at > now,
        )
        .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=CLAIM_LEASE_SECONDS))
    )
    if result.rowcount != 1:
        raise _ClaimLost
    return db.get(RelayUpscaleItem, item_id, populate_existing=True)


def _complete(item):
    item.status = "PASSED"
    item.lease_owner = item.lease_expires_at = None
    item.state_version += 1


def _close_segment(factory, settings, root, item, order, work, heartbeat):
    from shine.media.artifacts import safe_asset_path
    from shine.media.post_media import finish, items_for, product_dir, require

    with factory.begin() as db:
        row = _owned(db, item.id, item.lease_owner)
        current = db.get(PostEnhancementOrder, order.id)
        if current.cancelled_at:
            _fail_item(db, row, "POST_CANCELLED", needs_review=False)
            row.status = "CANCELLED"
            return
        items = items_for(db, order.id)
        next_row = next((x for x in items if x.status == "WAITING"), None)
        if next_row:
            _complete(row)
            next_row.status = "PENDING"
            return
        if any(x.status != "PASSED" and x.id != item.id for x in items):
            raise RuntimeError("POST_INCOMPLETE")
    result, receipt = finish(settings, root, order, items, work, heartbeat)
    with factory.begin() as db:
        row = _owned(db, item.id, item.lease_owner)
        current = db.get(PostEnhancementOrder, order.id)
        if current.cancelled_at:
            row.status = "CANCELLED"
            row.lease_owner = row.lease_expires_at = None
            return
        target = safe_asset_path(product_dir(settings, order), receipt["name"])
        if target.exists():
            require(
                relayvsr.source_digest(target) == receipt["sha256"], "POST_OUTPUT_CONFLICT", "高清文件冲突，未覆盖。"
            )
        else:
            result.replace(target)
        current.receipt = receipt
        _complete(row)


def _execute_item(session_factory, settings, item, worker_id, client, asset_root, work):
    """One slot around a single Relay submission, not around the full reel."""
    from shine.comfy.client import ComfySubmissionUncertain
    from shine.comfy.provider import reconcile_submission
    from shine.foundation.h3 import extract_video_output, run_relayvsr_x2_upscale
    from shine.media.artifacts import safe_asset_path, store_artifact
    from shine.media.post_media import contract, identity, recipe_digest, require, segment_input, segment_path
    from shine.services import add_audit

    item_id, token, project_id = item.id, item.lease_owner, item.project_id

    def owned(db):
        return _owned(db, item_id, token)

    def heartbeat():
        with session_factory.begin() as db:
            owned(db)

    def intent(evidence):
        with session_factory.begin() as db:
            row = owned(db)
            if row.order_id and db.get(PostEnhancementOrder, row.order_id).cancelled_at:
                raise RuntimeError("POST_CANCELLED")
            _persist_intent(db, row, evidence["intent_sha256"])
            row.payload = {**row.payload, "submission": evidence}
            add_audit(
                db, worker_id, "RELAY_SUBMIT_INTENT", "relay_upscale_item", item_id, evidence, project_id=project_id
            )

    def submitted(prompt_id):
        with session_factory.begin() as db:
            _record_prompt_id(db, owned(db), prompt_id)

    with session_factory() as db:
        order = db.get(PostEnhancementOrder, item.order_id) if item.order_id else None
        if not item.order_id:
            artifact = db.get(MediaArtifact, item.source_artifact_id or "")
            require(
                artifact and artifact.project_id == project_id and not artifact.is_mock,
                "RELAY_SOURCE_ARTIFACT_MISSING",
                "原始镜头不存在。",
            )
            source_path = safe_asset_path(asset_root, artifact.storage_path)
            require(
                source_path.is_file() and relayvsr.source_digest(source_path) == item.source_sha256,
                "RELAY_SOURCE_HASH_MISMATCH",
                "原始镜头已变更。",
            )
    if item.order_id:
        require(
            order and order.project_id == project_id and order.identity == identity(order.plan),
            "POST_SOURCE_CHANGED",
            "原版身份或冻结计划已变更。",
        )
        if order.cancelled_at:
            raise RuntimeError("POST_CANCELLED")
        if item.output_sha256:
            _close_segment(session_factory, settings, asset_root, item, order, work, heartbeat)
            return item_id
        fps = order.plan["video"]["fps"]
        order_backend = order.plan.get("backend", "comfyui")
        if order_backend == "tela":
            from shine.tela.binding import tela_machine_readiness

            with session_factory() as ro_db:
                tela_readiness = tela_machine_readiness(ro_db, settings)
            expected_recipe = recipe_digest(fps[0] / fps[1], backend="tela", tela_readiness=tela_readiness)
        else:
            expected_recipe = recipe_digest(fps[0] / fps[1])
        require(
            order.plan["recipe"] == expected_recipe,
            "POST_RECIPE_CHANGED",
            "高清配方已升级，请从原版创建新任务。",
        )
        source_path = segment_input(settings, asset_root, order, item.ordinal, work)
    source_bytes = source_path.read_bytes()
    heartbeat()

    def _requeue_busy(reason):
        with session_factory.begin() as db:
            row = owned(db)
            cancelled = row.order_id and db.get(PostEnhancementOrder, row.order_id).cancelled_at
            row.status = "CANCELLED" if cancelled else "PENDING"
            row.state_version += 1
            row.lease_owner = row.lease_expires_at = None
            row.payload = {**row.payload, "last_requeue": reason[:200]}

    renderer_stopped = True

    def require_confirmed_cleanup():
        if not renderer_stopped:
            raise RuntimeError("RELAY_RENDERER_STOP_UNVERIFIED")

    try:
        slot = resource_slot(
            session_factory, "RELAYVSR", 8192, wait_seconds=0, release_models=require_confirmed_cleanup
        )
        slot.__enter__()
    except Exception as exc:  # GPU busy is a re-queue, not a failure.
        message = str(getattr(exc, "detail", "") or exc)
        if "GPU_BUSY" in message or "RECONCILE" in message:
            _requeue_busy(message)
            return None
        raise

    started_managed_instance: str | None = None
    tela_ctx = None
    active_client = client
    order_backend = order.plan.get("backend", "comfyui") if order else "comfyui"
    try:
        if order and order_backend == "tela":
            from shine.tela.client import TelaClient
            from shine.tela.executor import reconcile_tela_video_job, run_tela_relayvsr_x2
            from shine.tela.managed_server import managed_tela_server

            def _is_cancelled() -> bool:
                with session_factory() as check_db:
                    cur = check_db.get(PostEnhancementOrder, order.id)
                    return bool(cur and cur.cancelled_at)

            if isinstance(active_client, TelaClient):
                prior = item.payload.get("submission") or {}
                if item.intent_sha256:
                    rendered, evidence = reconcile_tela_video_job(
                        active_client,
                        video_id=item.prompt_id,
                        expected_instance_startup_id=prior.get("instance_startup_id"),
                        current_instance_startup_id=prior.get("instance_startup_id"),
                        work_dir=work,
                        on_heartbeat=heartbeat,
                    )
                    submitted(evidence["tela_video_id"])
                else:
                    rendered, evidence = run_tela_relayvsr_x2(
                        active_client,
                        source_bytes,
                        work_dir=work,
                        idempotency_key=token,
                        instance_startup_id="injected-tela-client",
                        config_sha256=str(order.plan.get("recipe") or ""),
                        detail=float(item.payload.get("detail", 1.0)),
                        on_before_submit=intent,
                        on_submitted=submitted,
                        on_heartbeat=heartbeat,
                        should_cancel=_is_cancelled,
                    )
            else:
                tela_ctx = managed_tela_server(
                    session_factory,
                    settings,
                    purpose="tela_upscale",
                    owner=f"relay-tela:{item_id[:12]}",
                    acquire_lease=False,
                    on_heartbeat=heartbeat,
                )
                # The instance stays alive through the publish below, so the remote
                # copy can be deleted only after the local artifact is durable.
                tela_inst = tela_ctx.__enter__()
                from shine.tela.managed_server import assert_instance_ownership

                assert_instance_ownership(session_factory, tela_inst)
                if item.intent_sha256:
                    prior = item.payload.get("submission") or {}
                    rendered, evidence = reconcile_tela_video_job(
                        tela_inst.client,
                        video_id=item.prompt_id,
                        expected_instance_startup_id=prior.get("instance_startup_id"),
                        current_instance_startup_id=tela_inst.startup_id,
                        work_dir=work,
                        on_heartbeat=heartbeat,
                    )
                    submitted(evidence["tela_video_id"])
                else:
                    rendered, evidence = run_tela_relayvsr_x2(
                        tela_inst.client,
                        source_bytes,
                        work_dir=work,
                        idempotency_key=token,
                        instance_startup_id=tela_inst.startup_id,
                        config_sha256=tela_inst.config_sha256,
                        detail=float(item.payload.get("detail", 1.0)),
                        on_before_submit=intent,
                        on_submitted=submitted,
                        on_heartbeat=heartbeat,
                        should_cancel=_is_cancelled,
                    )
        else:
            if active_client is None:
                from shine.comfy.client import ComfyUIClient
                from shine.comfyops.managed_recipe import recipe_path

                if recipe_path(settings).is_file():
                    from fastapi import HTTPException

                    from shine.comfyops.image_renderer import (
                        ensure_image_renderer,
                        load_image_recipe,
                    )

                    try:
                        recipe = load_image_recipe(settings)
                        instance_id = str((recipe.get("renderer") or {}).get("instance_id") or "")
                        started = ensure_image_renderer(
                            session_factory,
                            settings,
                            instance_id=instance_id,
                        )
                    except HTTPException as exc:
                        code = (
                            exc.detail
                            if isinstance(exc.detail, str)
                            else str((exc.detail or {}).get("code", "RELAY_RENDERER_UNAVAILABLE"))
                        )
                        if code in {
                            "IMAGE_RENDERER_INSTALLATION_BUSY_H3",
                            "IMAGE_RENDERER_INSTALLATION_UNCERTAIN",
                            "IMAGE_RENDERER_START_IN_PROGRESS",
                            "IMAGE_RENDERER_GPU_LEASE_ACTIVE",
                            "GPU_BUSY_RETRY_OR_QUEUE",
                        }:
                            _requeue_busy(code)
                            return None
                        with session_factory.begin() as fail_db:
                            row = owned(fail_db)
                            _fail_item(fail_db, row, code, needs_review=not bool(row.order_id))
                            row.payload = {**row.payload, "message": "运行环境暂不可用，请检查基础配置后重试。"}
                        return item_id
                    if started.get("adopted_live"):
                        with session_factory.begin() as fail_db:
                            _fail_item(fail_db, owned(fail_db), "RELAY_EXTERNAL_RENDERER_PROTECTED")
                        return item_id
                    started_managed_instance = instance_id
                    active_client = ComfyUIClient(started["base_url"], max_retries=0, trust_env=False)
                else:
                    from shine.worker import _renderer_client

                    active_client = _renderer_client(settings, max_retries=0)

            # The same submission/reconciliation implementation as synchronous M4.
            if item.intent_sha256:
                prior = item.payload.get("submission") or {}
                pid, state, record = reconcile_submission(
                    active_client,
                    prompt_id=item.prompt_id,
                    prompt_graph_sha256=prior.get("prompt_graph_sha256"),
                    idempotency_key=prior.get("idempotency_key"),
                )
                if state == "failed":
                    raise RuntimeError("RELAY_RENDER_FAILED")
                if state != "completed" or not record or not pid:
                    raise ComfySubmissionUncertain("请核对原请求，未重新提交。")
                submitted(pid)
                filename, subfolder, kind = extract_video_output(record)
                rendered = active_client.view(filename, subfolder=subfolder, file_type=kind)
                evidence = {**prior, "prompt_id": pid}
            else:
                rendered, evidence = run_relayvsr_x2_upscale(
                    active_client,
                    source_bytes,
                    work_dir=work,
                    idempotency_key=token,
                    on_before_submit=intent,
                    on_submitted=submitted,
                    on_heartbeat=heartbeat,
                    ffmpeg_path=_resolve_ffmpeg(settings),
                    ffprobe_path=settings.ffprobe_path or "ffprobe",
                    release_h3=False,
                    video_only=bool(order),
                    detail_override=float(item.payload.get("detail", 1.0)),
                )
        if order:
            video = order.plan["video"]
            start, end = order.plan["segments"][item.ordinal]
            raw = work / "upscaled.mp4"
            raw.write_bytes(rendered)
            actual = contract(raw, settings, video, end - start, video["width"] * 2, video["height"] * 2)
            with session_factory.begin() as db:
                target = owned(db)
                raw.replace(segment_path(settings, order, item))
                target.output_sha256 = sha256_bytes(rendered)
                target.output_width = actual["width"]
                target.output_height = actual["height"]
                target.source_width = video["width"]
                target.source_height = video["height"]
                target.source_fps = video["fps"][0] / video["fps"][1]
                target.source_duration_s = (end - start) / target.source_fps
                target.payload = {**target.payload, "frames": end - start}
            _close_segment(session_factory, settings, asset_root, item, order, work, heartbeat)
        else:
            storage_path, digest, size = store_artifact(
                asset_root,
                project_id,
                item.job_id,
                rendered,
                "video/mp4",
                filename=f"{item.shot_id or item.job_id}-relayvsr-x2.mp4",
                subdir="shots",
            )
            with session_factory.begin() as db:
                target = owned(db)
                artifact_row = MediaArtifact(
                    project_id=project_id,
                    job_id=item.job_id,
                    attempt_id=None,
                    artifact_kind="video",
                    storage_path=storage_path,
                    sha256=digest,
                    byte_size=size,
                    content_type="video/mp4",
                    is_mock=False,
                    provenance={**evidence, "source_artifact_id": target.source_artifact_id},
                )
                db.add(artifact_row)
                db.flush()
                target.output_artifact_id = artifact_row.id
                target.output_sha256 = digest
                for field in (
                    "source_width",
                    "source_height",
                    "source_duration_s",
                    "source_fps",
                    "output_width",
                    "output_height",
                ):
                    setattr(target, field, evidence.get(field))
                _complete(target)
                add_audit(
                    db,
                    worker_id,
                    "RELAY_STAGE_PASSED",
                    "relay_upscale_item",
                    item_id,
                    {
                        "artifact_id": artifact_row.id,
                        "sha256": digest,
                        "width": target.output_width,
                        "height": target.output_height,
                    },
                    project_id=project_id,
                )
        # The remote copy goes only now: the local bytes, their SHA and the receipt
        # are durable, and the instance that still holds the copy is alive.
        _cleanup_tela_remote_after_publish(session_factory, active_client, item_id)
    finally:
        if tela_ctx is not None:
            try:
                tela_ctx.__exit__(None, None, None)
            except Exception:  # noqa: BLE001 - stop failure stays in the startup record
                pass
        if started_managed_instance:
            try:
                from shine.comfyops.image_renderer import stop_image_renderer

                stopped = stop_image_renderer(
                    session_factory,
                    settings,
                    instance_id=started_managed_instance,
                    actor=worker_id,
                )
                renderer_stopped = stopped.get("status") == "STOPPED"
            except Exception:  # noqa: BLE001 - stop failure stays in startup record for reconciliation
                renderer_stopped = False
        try:
            slot.__exit__(None, None, None)
        except Exception:  # noqa: BLE001 - release failure is reconciliation work
            pass

    return item_id


def _cleanup_tela_remote_after_publish(session_factory, client, item_id: str) -> None:
    """Delete the remote Tela copy only after the item's bytes, SHA and receipt are durable."""
    from shine.tela.client import TelaClient

    if not isinstance(client, TelaClient):
        return
    with session_factory() as db:
        row = db.get(RelayUpscaleItem, item_id)
        video_id = row.prompt_id if row is not None else None
        durable = bool(row and row.output_sha256 and video_id)
    if not durable or not video_id:
        return
    from shine.tela.executor import cleanup_remote_video

    cleanup_remote_video(client, video_id)


def _run_claim(session_factory, settings, item, worker_id, client, root):
    import tempfile

    from shine.comfy.client import ComfySubmissionUncertain
    from shine.foundation.h3 import H3ExecutionError
    from shine.media.post_media import PostError, product_dir
    from shine.services import add_audit
    from shine.tela.client import TelaSubmissionUncertain

    try:
        parent = settings.data_dir
        if item.order_id:
            with session_factory() as db:
                order = db.get(PostEnhancementOrder, item.order_id)
                if not order:
                    return item.id
                parent = product_dir(settings, order)
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent, prefix="relay-") as tmp:
            return _execute_item(session_factory, settings, item, worker_id, client, root, Path(tmp))
    except _ClaimLost:
        return item.id
    except Exception as exc:
        try:
            with session_factory.begin() as db:
                row = _owned(db, item.id, item.lease_owner)
                if isinstance(exc, ComfySubmissionUncertain | TelaSubmissionUncertain):
                    _record_unknown(db, row, str(exc)[:200])
                    message = "请核对原任务；提交结果未知，不会重复发起。"
                else:
                    code = getattr(exc, "code", None) or (
                        "POST_IO_FAILED" if isinstance(exc, OSError) else "RELAY_EXECUTION_FAILED"
                    )
                    blockers = exc.details.get("blockers") if isinstance(exc, H3ExecutionError) else None
                    details = {"blockers": blockers[:5]} if blockers else None
                    _fail_item(db, row, str(code)[:64], details, needs_review=not bool(row.order_id))
                    if details:
                        add_audit(
                            db, worker_id, "RELAY_STAGE_BACKEND_UNAVAILABLE",
                            "relay_upscale_item", row.id, details, project_id=row.project_id,
                        )
                    message = (
                        str(exc) if isinstance(exc, PostError) else "高清处理未完成，原版仍可使用。请核对运行记录。"
                    )
                    if row.order_id and db.get(PostEnhancementOrder, row.order_id).cancelled_at:
                        row.status = "CANCELLED"
                row.payload = {**row.payload, "message": message, "diagnostic": str(exc)[:450]}
        except _ClaimLost:
            pass
        return item.id


def _output_file(record: dict) -> dict | None:
    """The upscaled artifact of one history record, through the single output reader.

    Kept as a named seam for the stage's call site, but the decision itself
    lives in ``comfy.provider.find_output`` so the 7-stage and the 4-stage
    relay paths cannot disagree about which file a history record produced.
    """
    from shine.comfy.provider import find_output

    return find_output(record, ("gifs", "videos", "images"))


def run_pending_relay_items(
    session_factory, *, settings, worker_id: str, comfy_client=None, asset_root: Path | None = None, limit: int = 1
) -> int:
    """Drive pending upscale items in one bounded Worker round.

    One call claims at most ``limit`` items.  A busy GPU re-queues the item
    for the next round instead of failing it; every terminal transition is
    recorded on the item itself with its evidence.
    """
    client = comfy_client
    from shine.media.output_layout import output_root

    with session_factory() as db:
        root = asset_root or output_root(db, settings)
    processed = 0
    while processed < limit:
        with session_factory.begin() as db:
            item = claim_relay_item(db, worker_id)
            if item is None:
                break
            db.expunge(item)
        result = _run_claim(session_factory, settings, item, worker_id, client, root)
        if result is not None:
            processed += 1
        else:
            break  # busy slot - return the tick to the scheduler
    return processed
