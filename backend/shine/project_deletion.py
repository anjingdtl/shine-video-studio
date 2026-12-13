"""Deleting a work and releasing its locks: one verdict, one lock-release executor, one delete executor.

A *work* is one ``projects`` row together with everything that hangs off it in
``shine.db``, its mirror in ``manual4.sqlite`` and the files its ledger rows name.

* :func:`project_locks` is the single verdict for "which tasks, delegations,
  runs or leases of this work are currently holding a lock".  Both the batch
  lock-release action and deletion preview read it; nothing in the browser
  invents a second lock check.
* :func:`release_project_locks` is the single executor for releasing a work's
  process/task locks (settling stuck/pending/running tasks so LLM routing and
  provider reconfiguration are immediately unblocked, cancelling active series
  and runs, revoking active Copilot delegations, closing verified owned stacks
  and retiring project GPU leases).
* :func:`deletion_blockers` checks only system-level physical barriers that
  cannot be abandoned with the work (an active output-directory migration).
  Project-level pending/uncertain/deadlocked tasks no longer block deletion;
  :func:`delete_project` releases them through the same lock-release executor
  before removing the work's rows and files.
* A preview (:func:`preview_project_deletion`) runs the very same deletion and
  rolls it back.  What it reports is therefore what the real run does, never an
  estimate written beside it.
* A managed stack is closed through ``release_managed_processes_guarded``, the
  evidence-checked path the monitor's close button uses.  A stack whose
  ownership cannot be proven (``UNVERIFIED``) or whose state cannot be read is
  still refused and never blind-killed.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from shine.asset_center.models import LibraryVersion
from shine.comfyops.models import (
    AssetRequirement,
    CandidateAsset,
    InstallationPlan,
    PreProductionPlan,
    ResourceLease,
    VoiceProfile,
    VoiceRender,
)
from shine.literary.models import (
    LiteraryUnit,
    LLMCallAttempt,
    StoryMemoryFact,
    StoryMemoryRevision,
    StoryMemorySnapshot,
)
from shine.materialprep import states as material_states
from shine.materialprep.models import MaterialImageAttempt, MaterialItem, MaterialRun
from shine.media.delivery_models import DeliveryOrder
from shine.models import (
    AgentArtifact,
    AgentTaskRecord,
    AppSetting,
    ExternalJobReconciliation,
    Job,
    JobAttempt,
    MaterialTextConsent,
    ProductionSeries,
    ProductionSeriesItem,
    Project,
    ProjectRuleLock,
    RelayUpscaleItem,
    utcnow,
)
from shine.production.models import (
    ProductionRun,
    ProductionRunBatch,
    ProductionRunEpisode,
    ProductionRunEvent,
)
from shine.services import add_audit
from shine.support.models import CopilotMemory, SupportDelegation, SupportSession

#: Tables that name the work but whose foreign key does not cascade with it.
#: They are deleted explicitly, a child always before the row it points to: a
#: material item names an agent artifact, an artifact names an agent task, a
#: requirement names a plan.  Everything else cascades from the ``projects`` row.
#: ``tests/test_project_deletion.py`` refuses any table with a ``project_id``
#: column that is neither listed here nor cascades nor is deliberately kept.
_EXPLICIT_DELETE_ORDER = (
    # A run points at a director package version with RESTRICT, so runs and
    # their rows go before the cascade reaches the package.
    ProductionRunEpisode,
    ProductionRunEvent,
    ProductionRun,
    MaterialImageAttempt,
    MaterialItem,
    MaterialRun,
    AssetRequirement,
    AgentArtifact,
    AgentTaskRecord,
    PreProductionPlan,
    CandidateAsset,
    VoiceRender,
    VoiceProfile,
    MaterialTextConsent,
    ProjectRuleLock,
    LLMCallAttempt,
    StoryMemoryRevision,
    StoryMemoryFact,
    StoryMemorySnapshot,
    LiteraryUnit,
)

#: Rows that keep naming a deleted work on purpose.  They are a ledger, not
#: work in progress, and a ledger is never rewritten - the audit trail first.
_KEPT_WITH_PROJECT_ID = frozenset({"audit_events", "support_sessions", "support_actions", "support_reports"})

#: A record that only remembers which work asked for it.  It survives the work
#: and becomes machine-level itself, so its installation history stays readable.
_DETACHED_WITH_PROJECT_ID = frozenset({"installation_plans"})

#: A whole-film run that is queued or paused holds nothing.  Every other active
#: state is a Worker advancing it or waiting for its owner to reach a safe point.
_RUN_IDLE_STATUSES = frozenset({"QUEUED", "PAUSED"})

#: Text tasks a Worker holds, or that wait for a lower-level executor.
_TASK_EXECUTING_STATUSES = frozenset({"RUNNING", "WAITING_EXECUTOR", "RECONCILING"})

#: JobAttempt statuses considered already terminal.
_JOB_ATTEMPT_TERMINAL = frozenset({"COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED", "ABANDONED"})

#: M4JobAttempt statuses considered already terminal.
_M4_ATTEMPT_TERMINAL = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})

#: Reconciliation conclusions after which the person has been told what happened
#: to the request.  ``UNCONFIRMABLE`` is not one of them: it asks to be looked at.
_TASK_SETTLED_OUTCOMES = frozenset({
    "NOT_SENT_PROVEN", "RESULT_ADOPTED", "RESPONSE_RECEIVED_NO_ANSWER",
    "UNKNOWN_REQUIRES_NEW_ATTEMPT", "USER_AUTHORIZED_NEW_REQUEST", "RETRIES_EXHAUSTED",
})

#: Four-stage runs and jobs that are queued, paused or finished.  The four-stage
#: line keeps no constants for these, so anything unlisted - including a state
#: added later - keeps the work undeletable until it is classified here.
_M4_RUN_IDLE_STATUSES = frozenset({"QUEUED", "PENDING", "PAUSED", "COMPLETED", "FAILED", "CANCELLED"})
_M4_JOB_IDLE_STATUSES = frozenset({"QUEUED", "PASSED", "FAILED", "BLOCKED", "CANCELLED"})
_MV_RUN_IDLE_STATUSES = frozenset({"QUEUED", "PENDING", "PAUSED", "COMPLETED", "FAILED", "CANCELLED"})
_MV_JOB_IDLE_STATUSES = frozenset({"QUEUED", "PASSED", "FAILED", "BLOCKED", "CANCELLED"})


class DeletionRefused(Exception):
    """The work may not be deleted right now; ``blockers`` say why and where."""

    def __init__(self, blockers: list[dict[str, Any]]):
        super().__init__("PROJECT_DELETION_BLOCKED")
        self.blockers = blockers


def _blocker(code: str, message: str, where: str) -> dict[str, Any]:
    return {"code": code, "message": message, "where": where}


def _not_found(project_id: str) -> dict[str, Any]:
    return {"project_id": project_id, "title": None, "deletable": False, "deleted": False,
            "blockers": [_blocker("PROJECT_NOT_FOUND", "这部作品已经不存在。", "")]}


# ---------------------------------------------------------------------------
# the verdict


def _task_outcome_open(trace: Any, send_outcome_unknown) -> bool:
    """A text task whose provider may have answered, and nobody has decided yet."""
    trace = trace if isinstance(trace, dict) else {}
    decided = trace.get("reconciliation")
    outcome = decided.get("outcome") if isinstance(decided, dict) else None
    if outcome in _TASK_SETTLED_OUTCOMES:
        return False
    return bool(send_outcome_unknown(trace)) or trace.get("external_outcome") == "SENDING"


def _job_outcome_open_count(db: Session, project_id: str) -> int:
    """Jobs whose external request may still be awaiting a decision.

    Two layers record that: the attempt's reconciliation state, and - for a job
    that already failed or was cancelled - the ledger's own "is this submission
    settled" rule.  Both are the rules the release path already reads.
    """
    from shine.comfyops.renderer_release import UNRESOLVED_ATTEMPT_STATES
    from shine.production.runner import _job_submission_settled

    open_attempts = db.scalar(
        select(func.count()).select_from(JobAttempt).join(Job, Job.id == JobAttempt.job_id).where(
            Job.project_id == project_id,
            func.lower(JobAttempt.reconciliation_state).in_(UNRESOLVED_ATTEMPT_STATES),
        )
    ) or 0
    settled_failures = sum(
        1 for job in db.scalars(select(Job).where(
            Job.project_id == project_id, Job.status.in_(("FAILED", "CANCELLED")),
        )) if not _job_submission_settled(db, job)
    )
    return int(open_attempts) + settled_failures


def _project_leases(db: Session, project_id: str, m4: Session | None) -> list[ResourceLease]:
    """GPU leases that belong to this work.

    A lease carries no project.  It is found by the id a row of this work holds,
    or by the id of one of its jobs and items embedded in the owner's name.
    """
    lease_ids: set[str] = set()
    from shine.mv.models import MVProductionRun

    for model in (ProductionSeries, MaterialItem, MaterialImageAttempt, MVProductionRun):
        lease_ids.update(db.scalars(
            select(model.lease_id).where(model.project_id == project_id, model.lease_id.is_not(None))
        ).all())
    if m4 is not None:
        from shine.manual4.storage.models import M4ProductionRun

        lease_ids.update(m4.scalars(
            select(M4ProductionRun.lease_id).where(
                M4ProductionRun.project_id == project_id, M4ProductionRun.lease_id.is_not(None)
            )
        ).all())
    owners: list[str] = [f"h3:{job_id}" for job_id in
                         db.scalars(select(Job.id).where(Job.project_id == project_id)).all()]
    # An MV lease is owned per acquisition attempt (``mv:<run_id>:<attempt>``); runs from
    # before that held the bare ``mv:<run_id>``.
    for mv_run_id in db.scalars(
        select(MVProductionRun.id).where(MVProductionRun.project_id == project_id)
    ).all():
        owners.extend((f"mv:{mv_run_id}", f"mv:{mv_run_id}:%"))
    for mv_task_id in db.scalars(
        select(AgentTaskRecord.id).where(
            AgentTaskRecord.project_id == project_id,
            AgentTaskRecord.role_id == "mv_audio_analysis",
        )
    ).all():
        owners.append(f"mv-audio:{mv_task_id}:%")
    owners.extend(f"image:{item_id}:%" for item_id in
                  db.scalars(select(MaterialItem.id).where(MaterialItem.project_id == project_id)).all())
    owners.extend(f"relayvsr:{item_id}" for item_id in
                  db.scalars(select(RelayUpscaleItem.id).where(RelayUpscaleItem.project_id == project_id)).all())
    conditions: list[Any] = []
    if lease_ids:
        conditions.append(ResourceLease.id.in_(tuple(lease_ids)))
    conditions.extend(ResourceLease.owner.like(owner) for owner in owners)
    if not conditions:
        return []
    return list(db.scalars(select(ResourceLease).where(or_(*conditions))).all())


def _m4_blockers(m4: Session, project_id: str) -> list[dict[str, Any]]:
    from shine.manual4.storage.models import M4Job, M4ProductionRun

    runs = m4.scalars(select(M4ProductionRun).where(M4ProductionRun.project_id == project_id)).all()
    jobs = m4.scalars(select(M4Job).where(M4Job.project_id == project_id)).all()
    busy = [run for run in runs if run.status not in _M4_RUN_IDLE_STATUSES]
    busy += [job for job in jobs if job.status not in _M4_JOB_IDLE_STATUSES]
    if busy:
        return [_blocker(
            "M4_PRODUCTION_IN_FLIGHT",
            f"这部作品有 {len(busy)} 项自主制片任务正在执行或等待核对，不能中断。",
            "H3 自主制片",
        )]
    return []


def project_locks(db: Session, project_id: str, *, m4: Session | None = None) -> list[dict[str, Any]]:
    """Every active, pending, uncertain or deadlocked task/lease lock owned by this work.

    Read-only.  Both ``release_project_locks`` and ``preview_project_deletion``
    read this single inventory.  Includes all ``LIVE_ROUTE_CHANGE_STATUSES``
    from ``shine.api_llm`` so releasing these locks always unblocks LLM
    reconfiguration as well.
    """
    from shine.api_llm import LIVE_ROUTE_CHANGE_STATUSES
    from shine.comfyops.relay_stage import RELAY_ITEM_LIVE_STATUSES
    from shine.comfyops.renderer_release import IN_FLIGHT_JOB_STATUSES, UNRESOLVED_ATTEMPT_STATES
    from shine.director.pipeline import _send_outcome_unknown
    from shine.production.models import ACTIVE_RUN_STATUSES
    from shine.production.runner import _series_has_inflight_work

    locks: list[dict[str, Any]] = []
    now = utcnow()

    def count(stmt) -> int:
        return int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    running = count(select(Job.id).where(
        Job.project_id == project_id, Job.status.in_(IN_FLIGHT_JOB_STATUSES)))
    if running:
        locks.append(_blocker(
            "JOB_IN_FLIGHT", f"有 {running} 个镜头任务正在生成。", "视频生产"))

    review = count(select(Job.id).where(Job.project_id == project_id, Job.status == "NEEDS_REVIEW"))
    if review:
        locks.append(_blocker(
            "JOB_NEEDS_REVIEW", f"有 {review} 个镜头任务在等待核对结果。", "视频生产 · 待核对任务"))

    outcome_open = _job_outcome_open_count(db, project_id)
    if outcome_open:
        locks.append(_blocker(
            "JOB_OUTCOME_UNKNOWN", f"有 {outcome_open} 次渲染的提交结果尚未核实。",
            "视频生产 · 待核对任务"))

    series = sum(
        1 for row in db.scalars(select(ProductionSeries).where(
            ProductionSeries.project_id == project_id,
            ProductionSeries.status.not_in(("COMPLETED", "FAILED", "CANCELLED")),
        )) if _series_has_inflight_work(db, row)
    )
    if series:
        locks.append(_blocker("SERIES_IN_FLIGHT", f"有 {series} 个拍摄序列正在出片或等待收尾。", "视频生产"))

    runs = count(select(ProductionRun.id).where(
        ProductionRun.project_id == project_id,
        or_(
            ProductionRun.status.in_(tuple(s for s in ACTIVE_RUN_STATUSES if s not in _RUN_IDLE_STATUSES)),
            (ProductionRun.claim_owner.is_not(None)) & (ProductionRun.claim_expires_at > now),
        ),
    ))
    if runs:
        locks.append(_blocker("RUN_IN_FLIGHT", f"有 {runs} 个整片生产正在推进。", "视频生产"))

    items = count(select(MaterialItem.id).where(
        MaterialItem.project_id == project_id,
        MaterialItem.status.not_in(tuple(material_states.ITEM_TERMINAL)),
        or_(
            MaterialItem.status.not_in(tuple(material_states.ITEM_CLAIMABLE)),
            MaterialItem.lease_expires_at > now,
        ),
    ))
    if items:
        locks.append(_blocker("MATERIAL_IN_FLIGHT", f"有 {items} 项素材正在生成或等待显卡。", "拍摄素材准备"))

    attempts = count(select(MaterialImageAttempt.id).where(
        MaterialImageAttempt.project_id == project_id,
        or_(
            MaterialImageAttempt.active_intent_key.is_not(None),
            MaterialImageAttempt.external_outcome == material_states.OUTCOME_UNKNOWN,
            func.lower(MaterialImageAttempt.reconciliation_state).in_(UNRESOLVED_ATTEMPT_STATES),
            MaterialImageAttempt.status.not_in(tuple(material_states.ATTEMPT_TERMINAL)),
        ),
    ))
    if attempts:
        locks.append(_blocker(
            "MATERIAL_OUTCOME_UNKNOWN", f"有 {attempts} 次素材生成的提交结果尚未核实。", "拍摄素材准备"))

    tasks_executing = tasks_open = tasks_queued = 0
    for status, trace in db.execute(select(AgentTaskRecord.status, AgentTaskRecord.trace).where(
        AgentTaskRecord.project_id == project_id
    )).all():
        if status in _TASK_EXECUTING_STATUSES:
            tasks_executing += 1
        elif status == "NEEDS_REVIEW" or _task_outcome_open(trace, _send_outcome_unknown):
            tasks_open += 1
        elif status in LIVE_ROUTE_CHANGE_STATUSES:
            tasks_queued += 1
    if tasks_executing:
        locks.append(_blocker(
            "TEXT_TASK_IN_FLIGHT", f"有 {tasks_executing} 项剧本或分镜任务正在执行。", "AI 导演"))
    if tasks_open:
        locks.append(_blocker(
            "TEXT_TASK_OUTCOME_UNKNOWN", f"有 {tasks_open} 项剧本或分镜任务的请求结果尚未核实或待核对。", "AI 导演"))
    if tasks_queued:
        locks.append(_blocker(
            "TEXT_TASK_QUEUED", f"有 {tasks_queued} 项剧本或分镜任务正在排队（会锁定 LLM 配置）。", "AI 导演"))

    calls = count(select(LLMCallAttempt.id).where(
        LLMCallAttempt.project_id == project_id,
        or_(
            LLMCallAttempt.status == "SENDING",
            (LLMCallAttempt.status == "FINISHED") & (LLMCallAttempt.external_outcome == "UNKNOWN"),
        ),
    ))
    if calls:
        locks.append(_blocker("LLM_CALL_IN_FLIGHT", f"有 {calls} 次模型请求正在等待答复或尚未核实。", "AI 导演"))

    assembling = count(select(DeliveryOrder.id).where(
        DeliveryOrder.project_id == project_id, DeliveryOrder.status == "ASSEMBLING"))
    if assembling:
        locks.append(_blocker("DELIVERY_IN_FLIGHT", f"有 {assembling} 个成片正在装配。", "后期成片"))

    relay = count(select(RelayUpscaleItem.id).where(
        RelayUpscaleItem.project_id == project_id,
        or_(
            RelayUpscaleItem.status.in_(tuple(s for s in RELAY_ITEM_LIVE_STATUSES if s != "PENDING")),
            RelayUpscaleItem.external_outcome == "UNKNOWN",
        ),
    ))
    if relay:
        locks.append(_blocker("RELAY_IN_FLIGHT", f"有 {relay} 个镜头正在放大或等待核对。", "后期成片"))

    delegations = count(select(SupportDelegation.id).join(
        SupportSession, SupportSession.id == SupportDelegation.session_id
    ).where(
        SupportSession.project_id == project_id,
        SupportDelegation.status.in_(("RUNNING", "PAUSED")),
    ))
    if delegations:
        locks.append(_blocker(
            "COPILOT_DELEGATION_ACTIVE", f"AI 管家有 {delegations} 项任务正在这部作品上执行或暂停。", "AI 管家"))

    leases = _project_leases(db, project_id, m4)
    blocking = [lease for lease in leases if lease.status in ("ACTIVE", "RECONCILE_REQUIRED")]
    if blocking:
        locks.append(_blocker(
            "GPU_LEASE_ACTIVE", f"这部作品占着 {len(blocking)} 个显卡租约。",
            "左侧「后台」控制窗"))
    waiting = [lease for lease in leases if lease.status == "WAITING" and lease.expires_at > now]
    if waiting:
        locks.append(_blocker(
            "GPU_LEASE_WAITING",
            f"有 {len(waiting)} 项任务正在排队等待显卡。",
            "左侧「后台」控制窗"))

    if m4 is not None:
        locks.extend(_m4_blockers(m4, project_id))

    from shine.mv.models import MVProductionRun, MVRenderJob

    mv_runs_busy = count(select(MVProductionRun.id).where(
        MVProductionRun.project_id == project_id,
        MVProductionRun.status.not_in(tuple(_MV_RUN_IDLE_STATUSES)),
    ))
    mv_jobs_busy = count(select(MVRenderJob.id).where(
        MVRenderJob.project_id == project_id,
        MVRenderJob.status.not_in(tuple(_MV_JOB_IDLE_STATUSES)),
    ))
    if mv_runs_busy or mv_jobs_busy:
        locks.append(_blocker(
            "MV_PRODUCTION_IN_FLIGHT",
            f"这部 MV 作品有 {mv_runs_busy + mv_jobs_busy} 项制片任务正在执行或等待核对。",
            "MV 独立制片",
        ))
    return locks


def deletion_blockers(db: Session, project_id: str, *, m4: Session | None = None) -> list[dict[str, Any]]:
    """System-level barriers that stop this work from being deleted right now.

    Read-only.  Project-level task, review, delegation and lease locks are no
    longer barriers to deletion: :func:`delete_project` releases them through
    the single lock-release executor before removing the work.  Only an active
    machine-wide storage migration blocks deletion here.
    """
    from shine.media.output_layout import storage_migration_active

    if storage_migration_active(db):
        return [_blocker("STORAGE_MIGRATION_IN_PROGRESS", "输出目录正在迁移，等迁移结束后再删除。", "设置 · 输出目录")]
    return []


# ---------------------------------------------------------------------------
# managed stacks


def _project_stacks(db: Session, project_id: str) -> list[dict[str, Any]] | None:
    """Managed renderer and review records whose job belongs to this work.

    A renderer this work started stays resident after its job ends.  It is
    exactly the "stack still running" that keeps the memory busy while the work
    looks idle, so it is closed before the work goes.  Records that serve no job
    (the image runtime, a reviewer) belong to the machine, not to a work.

    ``None`` means the records could not be read.  An unreadable list is not an
    empty one.
    """
    from shine.comfyops.renderer_release import describe_managed_processes

    try:
        described = describe_managed_processes(db)
    except Exception:  # noqa: BLE001 - an unreadable record must not read as "nothing is running"
        return None
    stacks = []
    for row in described:
        job_id = row.get("job_id")
        job = db.get(Job, job_id) if job_id else None
        if job is not None and job.project_id == project_id:
            stacks.append({**row, "target_id": f"{row['kind']}:{row['id']}"})
    return stacks


def _stacks_to_close(stacks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from shine.workstacks import RENDERER_LABELS

    return [{"target_id": row["target_id"], "label": RENDERER_LABELS.get(row["kind"], row["kind"])}
            for row in stacks if row["state"] not in {"STOPPED", "UNVERIFIED"}]


def _stack_blockers(stacks: list[dict[str, Any]] | None, *, released: bool) -> list[dict[str, Any]]:
    """Why a stack of this work still stands.

    Before the release, a stack whose ownership cannot be proven already
    blocks: the release refuses it by design.  After the release, anything that
    is not stopped blocks, whatever the reason.
    """
    if stacks is None:
        return [_blocker("STACK_STATE_UNKNOWN", "读不到本机后台进程的状态，不能当作没有在运行。", "左侧「后台」控制窗")]
    open_stacks = [row for row in stacks if row["state"] != "STOPPED"]
    if not open_stacks:
        return []
    if released:
        return [_blocker(
            "STACK_NOT_RELEASED",
            f"有 {len(open_stacks)} 个后台进程没能关闭（可能在出片，或无法确认归属）。",
            "左侧「后台」控制窗")]
    unverified = [row for row in open_stacks if row["state"] == "UNVERIFIED"]
    if unverified:
        return [_blocker(
            "STACK_UNVERIFIED",
            f"有 {len(unverified)} 个后台进程无法确认属于本工作台，不能关闭，也不能越过。",
            "左侧「后台」控制窗")]
    return []


# ---------------------------------------------------------------------------
# files


def _prune_empty_dirs(start: Path, root: Path, work_folder: Path | None) -> None:
    """Remove folders that became empty, never above the work's own folder.

    The output root's other direct children - ``素材中心``, ``comfyops``, the
    machine-level folders the default root shares its space with - are never
    touched, and a link is never followed or removed.
    """
    current = start
    while current != root:
        if current.parent == root and (work_folder is None or current != work_folder):
            return
        if current.is_symlink() or current.is_junction():
            return
        try:
            current.rmdir()
        except OSError:
            return
        if current.parent == root:
            return
        current = current.parent


def _folder_of(db: Session, project: Project) -> str | None:
    """The work's folder below the output root, named after its title.

    It depends on which other works share that title, so it is read while the
    work and its namesakes still exist.
    """
    from shine.media.output_layout import project_folder_name

    try:
        return str(project_folder_name(db, project))
    except Exception:  # noqa: BLE001 - an unnamed folder is simply never pruned
        return None


def _size_files(root: Path, relatives: list[str]) -> list[tuple[str, int]]:
    """The files that really exist below the output root, with their size."""
    from shine.media.artifacts import safe_asset_path

    sized: list[tuple[str, int]] = []
    for relative in relatives:
        try:
            safe_asset_path(root, relative)
            path = root / relative
            if path.is_file():
                sized.append((relative, path.stat().st_size))
        except (HTTPException, OSError):
            continue
    return sized


def _remove_files(root: Path, sized: list[tuple[str, int]], work_folder: Path | None,
                  *, still_referenced: set[str]) -> dict[str, Any]:
    """Delete the ledger's orphaned files.  Runs after the ledger committed."""
    from shine.media.artifacts import safe_asset_path

    deleted = kept = 0
    freed = 0
    leftover: list[str] = []
    for relative, size in sized:
        if relative in still_referenced:
            kept += 1
            continue
        try:
            safe_asset_path(root, relative)
            path = root / relative
            if path.is_file():
                # Unlink the named path, not its resolved target: a link inside
                # the work must go, the file it points at must stay.
                path.unlink()
            else:
                continue
        except (HTTPException, OSError):
            leftover.append(relative)
            continue
        deleted += 1
        freed += size
        _prune_empty_dirs(path.parent, root, work_folder)
    return {"files_deleted": deleted, "bytes_freed": freed, "files_kept_shared": kept, "leftover": leftover}


def _remove_named_dirs(dirs: list[Path]) -> list[str]:
    """Remove folders whose *name is the work's own id*.  Such a folder cannot
    hold anything that belongs to another work or to the machine."""
    leftover: list[str] = []
    for path in dirs:
        if not path.exists():
            continue
        try:
            shutil.rmtree(path)
        except OSError:
            leftover.append(str(path))
    return leftover


def _named_dirs(root: Path, data_dir: Path, m4_root: Path | None, project_id: str) -> list[Path]:
    dirs = [
        root / "artifacts" / project_id,
        Path(data_dir) / "evidence" / project_id,
        Path(data_dir) / "mv" / project_id,
        Path(data_dir) / "post-enhancement" / project_id,
    ]
    if m4_root is not None:
        dirs.append(Path(m4_root) / "projects" / project_id)
    return dirs


# ---------------------------------------------------------------------------
# the lock-release executor


def _settle_app_setting_stage(
    db: Session, key: str, *, reason: str, now_iso: str, only_reconcile_required: bool,
) -> None:
    row = db.get(AppSetting, key)
    if row is None or not isinstance(row.value, dict):
        return
    stage = row.value.get("stage")
    if only_reconcile_required:
        if stage != "RECONCILE_REQUIRED":
            return
    elif stage == "RECONCILE_COMPLETE":
        return
    row.value = {
        **row.value,
        "stage": "RECONCILE_COMPLETE",
        "last_confirmed_stage": stage,
        "reason": reason,
        "reconciled_at": now_iso,
    }


def _release_project_locks_in_session(
    db: Session,
    project_id: str,
    *,
    m4: Session | None,
    actor: str,
    reason: str,
    skip_lease_ids: set[str] | frozenset[str] = frozenset(),
    skip_all_leases: bool = False,
) -> dict[str, int]:
    """Release every task, run, delegation and lease lock of one work inside an open transaction.

    This is the single lock-release write path shared by ``release_project_locks``
    and ``delete_project`` (and rolled back during ``preview_project_deletion``).
    It never invents ``NOT_SENT_PROVEN`` for unknown requests: every abandoned
    item preserves its history and records an explicit user-initiated release.
    """
    from shine.api_llm import LIVE_ROUTE_CHANGE_STATUSES
    from shine.comfyops.production_series import cancel_orders_for_series, cancel_series_in_session
    from shine.comfyops.relay_stage import RELAY_ITEM_LIVE_STATUSES
    from shine.comfyops.renderer_release import IN_FLIGHT_JOB_STATUSES, UNRESOLVED_ATTEMPT_STATES
    from shine.comfyops.scheduler import ResourceScheduler
    from shine.director.pipeline import _send_outcome_unknown
    from shine.literary import ledger as literary_ledger
    from shine.production.models import ACTIVE_RUN_STATUSES
    from shine.production.runner import _job_submission_settled, _series_has_inflight_work
    from shine.support import grants as support_grants

    now = utcnow()
    now_iso = now.isoformat()
    task_lock_statuses = LIVE_ROUTE_CHANGE_STATUSES | _TASK_EXECUTING_STATUSES
    counts: dict[str, int] = {
        "text_tasks": 0,
        "llm_calls": 0,
        "jobs": 0,
        "job_attempts": 0,
        "series": 0,
        "runs": 0,
        "materials": 0,
        "deliveries": 0,
        "relays": 0,
        "delegations": 0,
        "m4_items": 0,
        "mv_items": 0,
        "leases": 0,
    }

    # 1. Text / agent tasks (also unblocks LLM profile & agent-route edits).
    for task in db.scalars(select(AgentTaskRecord).where(AgentTaskRecord.project_id == project_id)).all():
        open_outcome = _task_outcome_open(task.trace, _send_outcome_unknown)
        if task.status not in task_lock_statuses and not open_outcome:
            continue
        prior = task.status
        trace = dict(task.trace or {})
        if task.role_id == "mv_audio_analysis":
            from shine.mv.audio_analysis import stop_mv_audio_child_for_task

            trace["stop_evidence"] = stop_mv_audio_child_for_task(trace)
            trace["cancel_requested"] = True
        trace["reconciliation"] = {
            "outcome": "UNKNOWN_REQUIRES_NEW_ATTEMPT",
            "reason": reason,
            "actor": actor,
            "decided_at": now_iso,
            "prior_status": prior,
        }
        task.trace = trace
        if task.status in task_lock_statuses:
            task.status = "ABANDONED"
        task.lease_owner = None
        task.lease_expires_at = None
        task.state_version = int(task.state_version or 0) + 1
        counts["text_tasks"] += 1

    # 2. Literary LLM call ledger rows stuck in SENDING or unresolved UNKNOWN.
    for call in db.scalars(select(LLMCallAttempt).where(
        LLMCallAttempt.project_id == project_id,
        or_(
            LLMCallAttempt.status == "SENDING",
            (LLMCallAttempt.status == "FINISHED") & (LLMCallAttempt.external_outcome == "UNKNOWN"),
        ),
    )).all():
        if call.finished_at is None:
            call.finished_at = now
        literary_ledger.reconcile(db, call.id, outcome="abandoned", evidence=reason, actor=actor)
        counts["llm_calls"] += 1

    # 3. Render jobs, attempts and handoff journals.
    jobs = db.scalars(select(Job).where(Job.project_id == project_id)).all()
    job_ids = [job.id for job in jobs]
    if job_ids:
        for attempt in db.scalars(select(JobAttempt).where(JobAttempt.job_id.in_(tuple(job_ids)))).all():
            unresolved = (attempt.reconciliation_state or "").lower() in UNRESOLVED_ATTEMPT_STATES
            non_terminal = attempt.status not in _JOB_ATTEMPT_TERMINAL
            if unresolved or non_terminal:
                attempt.reconciliation_state = "abandoned"
                attempt.reconciled_at = now
                if non_terminal:
                    attempt.status = "FAILED"
                    attempt.failure_code = attempt.failure_code or reason
                counts["job_attempts"] += 1
            _settle_app_setting_stage(db, f"handoff:{attempt.id}", reason=reason, now_iso=now_iso,
                                      only_reconcile_required=True)
            _settle_app_setting_stage(db, f"renderer-activation:{attempt.id}", reason=reason, now_iso=now_iso,
                                      only_reconcile_required=True)
    for job in jobs:
        _settle_app_setting_stage(db, f"handoff-reservation:{job.id}", reason=reason, now_iso=now_iso,
                                  only_reconcile_required=False)
        locked = (
            job.status in IN_FLIGHT_JOB_STATUSES
            or job.status == "NEEDS_REVIEW"
            or bool(job.lease_owner or job.lease_expires_at)
            or (job.status in {"FAILED", "CANCELLED"} and not _job_submission_settled(db, job))
        )
        if not locked:
            continue
        job.lease_owner = None
        job.lease_expires_at = None
        if job.status in IN_FLIGHT_JOB_STATUSES or job.status == "NEEDS_REVIEW":
            job.status = "FAILED"
            job.failure_code = reason
            job.state_version = int(job.state_version or 0) + 1
        db.add(ExternalJobReconciliation(
            job_id=job.id,
            provider_job_id=job.provider_job_id,
            action="user_abandon",
            result="abandoned",
            evidence={"resubmitted": False, "reason": reason, "actor": actor},
        ))
        counts["jobs"] += 1

    # 4. Production series: pre-submit queued series still use cancel_series_in_session
    #    so NOT_SENT_PROVEN pre-submit lease evidence is preserved.
    for series in db.scalars(select(ProductionSeries).where(
        ProductionSeries.project_id == project_id,
        ProductionSeries.status.not_in(("COMPLETED", "FAILED", "CANCELLED")),
    )).all():
        if not _series_has_inflight_work(db, series):
            cancel_series_in_session(db, series.id, reason=reason, actor=actor)
        else:
            series.status = "CANCELLED"
            series.failure_code = reason
            series.worker_id = None
            series.lease_expires_at = None
            series.finalization_state = "RELEASED"
            series.finished_at = series.finished_at or now
            series.state_version = int(series.state_version or 0) + 1
            for item in db.scalars(select(ProductionSeriesItem).where(
                ProductionSeriesItem.series_id == series.id,
            )).all():
                if item.status not in {"PASSED", "FAILED", "CANCELLED"}:
                    item.status = "CANCELLED"
                    item.failure_code = reason
                if item.job_id:
                    series_job = db.get(Job, item.job_id)
                    if series_job is not None and series_job.status == "QUEUED":
                        series_job.stale = True
                        series_job.status = "CANCELLED"
                        series_job.failure_code = reason
            cancel_orders_for_series(db, series.id)
        counts["series"] += 1

    # 5. Whole-film production runs.
    for run in db.scalars(select(ProductionRun).where(
        ProductionRun.project_id == project_id,
        or_(
            ProductionRun.status.in_(tuple(s for s in ACTIVE_RUN_STATUSES if s not in _RUN_IDLE_STATUSES)),
            ProductionRun.claim_owner.is_not(None),
            ProductionRun.claim_expires_at.is_not(None),
        ),
    )).all():
        run.status = "CANCELLED"
        run.claim_owner = None
        run.claim_expires_at = None
        run.control_reason = reason
        run.finished_at = run.finished_at or now
        run.state_version = int(run.state_version or 0) + 1
        counts["runs"] += 1

    # 6. Material preparation attempts, items and runs.
    for attempt in db.scalars(select(MaterialImageAttempt).where(
        MaterialImageAttempt.project_id == project_id,
        or_(
            MaterialImageAttempt.active_intent_key.is_not(None),
            MaterialImageAttempt.external_outcome == material_states.OUTCOME_UNKNOWN,
            func.lower(MaterialImageAttempt.reconciliation_state).in_(UNRESOLVED_ATTEMPT_STATES),
            MaterialImageAttempt.status.not_in(tuple(material_states.ATTEMPT_TERMINAL)),
        ),
    )).all():
        attempt.payload = {
            **(attempt.payload or {}),
            "lock_released": {
                "actor": actor,
                "at": now_iso,
                "previous_outcome": attempt.external_outcome,
                "previous_status": attempt.status,
                "reason": reason,
            },
        }
        attempt.active_intent_key = None
        attempt.external_outcome = material_states.OUTCOME_FAILED
        attempt.reconciliation_state = material_states.RECONCILE_COMPLETE
        if attempt.status not in material_states.ATTEMPT_TERMINAL or attempt.status == material_states.ATTEMPT_UNKNOWN:
            attempt.status = material_states.ATTEMPT_FAILED
        attempt.error_code = attempt.error_code or reason
        counts["materials"] += 1

    settled_item_statuses = (
        material_states.ITEM_CANDIDATE_READY,
        material_states.ITEM_FAILED,
        material_states.ITEM_CANCELLED,
    )
    for item in db.scalars(select(MaterialItem).where(
        MaterialItem.project_id == project_id,
        or_(
            MaterialItem.status.not_in(settled_item_statuses),
            MaterialItem.worker_id.is_not(None),
            MaterialItem.lease_owner.is_not(None),
            MaterialItem.lease_expires_at.is_not(None),
        ),
    )).all():
        if item.status not in settled_item_statuses:
            item.status = (
                material_states.ITEM_FAILED
                if item.status == material_states.ITEM_NEEDS_REVIEW
                else material_states.ITEM_CANCELLED
            )
            item.error_code = reason
        item.worker_id = None
        item.lease_owner = None
        item.lease_expires_at = None
        item.state_version = int(item.state_version or 0) + 1
        counts["materials"] += 1

    for mat_run in db.scalars(select(MaterialRun).where(
        MaterialRun.project_id == project_id,
        MaterialRun.status.not_in((
            material_states.RUN_COMPLETED,
            material_states.RUN_PARTIAL_FAILED,
            material_states.RUN_CANCELLED,
        )),
    )).all():
        mat_run.status = material_states.RUN_CANCELLED
        mat_run.cancel_requested = True
        mat_run.state_version = int(mat_run.state_version or 0) + 1
        counts["materials"] += 1

    # 7. Auto-delivery orders actively assembling.
    for order in db.scalars(select(DeliveryOrder).where(
        DeliveryOrder.project_id == project_id,
        DeliveryOrder.status == "ASSEMBLING",
    )).all():
        order.status = "CANCELLED"
        order.worker_id = None
        order.failure_code = reason
        order.state_version = int(order.state_version or 0) + 1
        counts["deliveries"] += 1

    # 8. RelayVSR upscale items in flight or unknown.
    for relay_item in db.scalars(select(RelayUpscaleItem).where(
        RelayUpscaleItem.project_id == project_id,
        or_(
            RelayUpscaleItem.status.in_(tuple(s for s in RELAY_ITEM_LIVE_STATUSES if s != "PENDING")),
            RelayUpscaleItem.external_outcome == "UNKNOWN",
            RelayUpscaleItem.lease_owner.is_not(None),
            RelayUpscaleItem.lease_expires_at.is_not(None),
        ),
    )).all():
        relay_item.payload = {
            **(relay_item.payload or {}),
            "lock_released": {
                "actor": actor,
                "at": now_iso,
                "previous_outcome": relay_item.external_outcome,
                "previous_status": relay_item.status,
                "reason": reason,
            },
        }
        relay_item.status = "FAILED"
        relay_item.external_outcome = "FAILED"
        relay_item.worker_id = None
        relay_item.lease_owner = None
        relay_item.lease_expires_at = None
        relay_item.error_code = reason
        relay_item.state_version = int(relay_item.state_version or 0) + 1
        counts["relays"] += 1

    # 9. Copilot delegations via the single grant writer.
    for delegation in db.scalars(select(SupportDelegation).join(
        SupportSession, SupportSession.id == SupportDelegation.session_id,
    ).where(
        SupportSession.project_id == project_id,
        SupportDelegation.status.in_(("RUNNING", "PAUSED")),
    )).all():
        if support_grants.revoke_in_session(delegation, actor=actor, reason=reason):
            counts["delegations"] += 1

    # 10. Manual4 production runs and jobs.
    if m4 is not None:
        from shine.manual4.storage.models import M4Job, M4JobAttempt, M4ProductionRun

        for m4_run in m4.scalars(select(M4ProductionRun).where(M4ProductionRun.project_id == project_id)).all():
            if m4_run.status not in _M4_RUN_IDLE_STATUSES or m4_run.worker_id or m4_run.lease_owner:
                if m4_run.status not in _M4_RUN_IDLE_STATUSES:
                    m4_run.status = "CANCELLED"
                m4_run.worker_id = None
                m4_run.lease_owner = None
                m4_run.error_code = reason
                counts["m4_items"] += 1
        m4_jobs = m4.scalars(select(M4Job).where(M4Job.project_id == project_id)).all()
        m4_job_ids = [job.id for job in m4_jobs]
        for m4_job in m4_jobs:
            if m4_job.status not in _M4_JOB_IDLE_STATUSES:
                m4_job.status = "CANCELLED"
                m4_job.failure_code = reason
                m4_job.state_version = int(m4_job.state_version or 0) + 1
                counts["m4_items"] += 1
        if m4_job_ids:
            for m4_attempt in m4.scalars(select(M4JobAttempt).where(
                M4JobAttempt.job_id.in_(tuple(m4_job_ids)),
                M4JobAttempt.status.not_in(tuple(_M4_ATTEMPT_TERMINAL)),
            )).all():
                m4_attempt.status = "FAILED"
                m4_attempt.error_code = reason
                counts["m4_items"] += 1

    # 10b. MV Studio production runs, jobs, and attempts.
    from shine.mv.models import MVJobAttempt, MVProductionRun, MVRenderJob

    for mv_run in db.scalars(select(MVProductionRun).where(MVProductionRun.project_id == project_id)).all():
        if mv_run.status not in _MV_RUN_IDLE_STATUSES or mv_run.worker_id or mv_run.lease_owner:
            if mv_run.status not in _MV_RUN_IDLE_STATUSES:
                mv_run.status = "CANCELLED"
            mv_run.worker_id = None
            mv_run.lease_owner = None
            mv_run.error_code = reason
            mv_run.updated_at = now
            counts["mv_items"] += 1
    mv_jobs = db.scalars(select(MVRenderJob).where(MVRenderJob.project_id == project_id)).all()
    mv_job_ids = [job.id for job in mv_jobs]
    for mv_job in mv_jobs:
        if mv_job.status not in _MV_JOB_IDLE_STATUSES:
            mv_job.status = "CANCELLED"
            mv_job.failure_code = reason
            mv_job.state_version = int(mv_job.state_version or 0) + 1
            mv_job.updated_at = now
            counts["mv_items"] += 1
    if mv_job_ids:
        for mv_att in db.scalars(select(MVJobAttempt).where(
            MVJobAttempt.job_id.in_(tuple(mv_job_ids)),
            MVJobAttempt.status.not_in(tuple(_M4_ATTEMPT_TERMINAL)),
        )).all():
            mv_att.status = "FAILED"
            mv_att.error_code = reason
            mv_att.updated_at = now
            counts["mv_items"] += 1

    # 11. Project GPU leases not held by an unstopped managed stack.
    if not skip_all_leases:
        for lease in _project_leases(db, project_id, m4):
            if lease.status != "RELEASED" and lease.id not in skip_lease_ids:
                ResourceScheduler().release(db, lease.id, lease.owner, reconciled=True)
                counts["leases"] += 1

    db.flush()
    if m4 is not None:
        m4.flush()
    return counts


def _open_stack_lease_ids(stacks: list[dict[str, Any]] | None) -> tuple[set[str], bool]:
    """Lease ids still bound to a non-stopped managed stack, plus whether stacks were unreadable."""
    if stacks is None:
        return set(), True
    ids = {
        str(row["lease_id"])
        for row in stacks
        if row.get("state") != "STOPPED" and row.get("lease_id")
    }
    return ids, False


def release_project_locks(
    factory,
    project_id: str,
    *,
    actor: str,
    m4_factory=None,
    reason: str = "PROJECT_LOCKS_RELEASED",
    stack_reason_prefix: str = "project_release_locks",
    emit_audit: bool = True,
) -> dict[str, Any]:
    """Release all stuck/pending/active locks of one work without deleting it.

    Order:
    1. Settle DB task/job/attempt/series/run/delegation locks first so
       ``release_managed_processes_guarded`` is not blocked by stale in-flight
       or unresolved attempt states on this work.
    2. Close verified owned managed stacks belonging to this work through the
       single guarded release path (never blind-killing ``UNVERIFIED`` stacks).
    3. Retire any remaining project GPU leases not bound to a still-open stack,
       and record one ``PROJECT_LOCKS_RELEASED`` audit entry.
    """
    from shine.comfyops.scheduler import ResourceScheduler

    with factory() as db:
        project = db.get(Project, project_id)
        if project is None:
            return {
                "project_id": project_id,
                "title": None,
                "released": False,
                "already_idle": False,
                "released_count": 0,
                "counts": {},
                "stacks_closed": [],
                "blockers": _not_found(project_id)["blockers"],
            }
        title = project.title
        needs_m4 = _needs_m4(db, project_id)
        if needs_m4 and m4_factory is None:
            return {
                "project_id": project_id,
                "title": title,
                "released": False,
                "already_idle": False,
                "released_count": 0,
                "counts": {},
                "stacks_closed": [],
                "blockers": _m4_unavailable(project_id, title)["blockers"],
            }
        stacks = _project_stacks(db, project_id)
        to_close = _stacks_to_close(stacks) if stacks is not None else []
        skip_lease_ids, skip_all_leases = _open_stack_lease_ids(stacks)

    # 1. Settle DB locks (holding off leases bound to open managed stacks).
    with factory() as db:
        with _optional_session(m4_factory if needs_m4 else None) as m4:
            if needs_m4 and m4 is None:
                return {
                    "project_id": project_id,
                    "title": title,
                    "released": False,
                    "already_idle": False,
                    "released_count": 0,
                    "counts": {},
                    "stacks_closed": [],
                    "blockers": _m4_unavailable(project_id, title)["blockers"],
                }
            _open_write(db)
            _open_write(m4)
            counts = _release_project_locks_in_session(
                db, project_id, m4=m4, actor=actor, reason=reason,
                skip_lease_ids=skip_lease_ids, skip_all_leases=skip_all_leases,
            )
            db.commit()
            if m4 is not None:
                m4.commit()

    # 2. Close verified owned stacks through the single guarded release path.
    closed: list[str] = []
    release_error: dict[str, Any] | None = None
    if to_close:
        from shine.comfyops.renderer_release import release_managed_processes_guarded

        try:
            report = release_managed_processes_guarded(
                factory, actor=actor, reason=f"{stack_reason_prefix}:{project_id}",
                only={row["target_id"] for row in to_close},
            )
            closed = [f"{row.get('kind')}:{row.get('id')}" for row in report.get("stopped", [])]
        except Exception as exc:  # noqa: BLE001 - report release failure honestly
            release_error = _blocker(
                "STACK_RELEASE_FAILED", f"关闭后台进程时出错（{type(exc).__name__}）。",
                "左侧「后台」控制窗",
            )

    # 3. Re-check stacks (if we closed any), retire remaining safe leases, write audit.
    with factory() as db:
        with _optional_session(m4_factory if needs_m4 else None) as m4:
            after_stacks = _project_stacks(db, project_id) if to_close else stacks
            remaining_skip_ids, remaining_skip_all = _open_stack_lease_ids(after_stacks)
            extra_leases = 0
            if not remaining_skip_all and (to_close or skip_lease_ids):
                _open_write(db)
                for lease in _project_leases(db, project_id, m4):
                    if lease.status != "RELEASED" and lease.id not in remaining_skip_ids:
                        ResourceScheduler().release(db, lease.id, lease.owner, reconciled=True)
                        extra_leases += 1
                counts["leases"] += extra_leases
                db.commit()

            total_released = sum(counts.values())
            blockers = ([release_error] if release_error is not None else []) + _stack_blockers(
                after_stacks, released=bool(to_close),
            )
            if emit_audit and (total_released > 0 or closed):
                add_audit(
                    db, actor, "PROJECT_LOCKS_RELEASED", "project", project_id,
                    {
                        "title": title,
                        "reason": reason,
                        "counts": counts,
                        "total_released": total_released,
                        "stacks_closed": closed,
                        "remaining_blockers": [item["code"] for item in blockers],
                    },
                    project_id=project_id,
                )
                db.commit()

    return {
        "project_id": project_id,
        "title": title,
        "released": not bool(blockers),
        "already_idle": total_released == 0 and not closed and not blockers,
        "released_count": total_released,
        "counts": counts,
        "stacks_closed": closed,
        "blockers": blockers,
    }


# ---------------------------------------------------------------------------
# the delete executor


def _delete_rows(db: Session, project: Project, m4: Session | None, *, actor: str) -> dict[str, Any]:
    """Delete every row of the work in ``shine.db``.  The caller owns the transaction."""
    from shine.media.output_layout import _referenced_paths
    from shine.support.memory.index import drop_memory_index

    project_id = project.id
    before = _referenced_paths(db)
    named = _referenced_paths(db, project_id)
    work_folder = _folder_of(db, project)

    # Release any remaining project locks/series/leases through the single lock
    # executor before deleting rows.  Queued pre-submit series still run through
    # cancel_series_in_session so NOT_SENT_PROVEN lease evidence is preserved.
    series_ids = db.scalars(
        select(ProductionSeries.id).where(ProductionSeries.project_id == project_id)).all()
    lock_counts = _release_project_locks_in_session(
        db, project_id, m4=m4, actor=actor, reason="PROJECT_DELETED",
    )

    if series_ids:
        db.execute(delete(AppSetting).where(AppSetting.key.in_(
            tuple(f"assembly-selection:{series_id}" for series_id in series_ids))))

    run_ids = db.scalars(select(ProductionRun.id).where(ProductionRun.project_id == project_id)).all()
    memory_ids = db.scalars(select(CopilotMemory.id).where(CopilotMemory.project_id == project_id)).all()

    # The lock-release path changed rows through the ORM.  Write those changes
    # out before the Core deletes remove the same rows, or the commit would try
    # to update rows that are gone.
    db.flush()

    db.execute(delete(ProductionRunEpisode).where(ProductionRunEpisode.project_id == project_id))
    if run_ids:
        db.execute(delete(ProductionRunBatch).where(ProductionRunBatch.run_id.in_(tuple(run_ids))))
    for model in _EXPLICIT_DELETE_ORDER:
        db.execute(delete(model).where(model.project_id == project_id))
    db.execute(update(InstallationPlan).where(InstallationPlan.project_id == project_id).values(project_id=None))

    # ``DELETE FROM projects`` cascades to every table whose foreign key says so.
    db.execute(delete(Project).where(Project.id == project_id))

    # The memory index is maintained by hand, so it is cleared by hand too.
    for memory_id in memory_ids:
        drop_memory_index(db, memory_id)

    after = _referenced_paths(db)
    return {
        # Named before, named by nobody after: the work's own files.
        "orphaned": sorted(before - after),
        # The work named these too, but somebody else still does.  They stay.
        "shared": sorted(named & after),
        "work_folder": work_folder,
        "series_cancelled": lock_counts["series"],
        "leases_retired": lock_counts["leases"],
        "locks_released": lock_counts,
    }


def _m4_delete_rows(m4: Session, project_id: str, *, actor: str) -> None:
    """Delete the work's mirror in ``manual4.sqlite`` and keep its audit trail."""
    from shine.manual4.storage.models import M4AuditEvent, M4ProductionRun, M4Project

    if m4.scalar(select(func.count()).select_from(M4Project).where(M4Project.id == project_id)) == 0:
        return
    # A run points at an execution snapshot with RESTRICT, so runs go first;
    # everything else cascades from the project row.
    m4.execute(delete(M4ProductionRun).where(M4ProductionRun.project_id == project_id))
    m4.execute(delete(M4Project).where(M4Project.id == project_id))
    m4.add(M4AuditEvent(
        project_id=project_id,
        actor=actor,
        stage="platform",
        event_type="M4_PROJECT_DELETED",
        entity_type="m4_project",
        entity_id=project_id,
        payload={"workflow_kind": "manual4"},
    ))


def _delete_in_transaction(db: Session, project_id: str, *, m4: Session | None, actor: str,
                           root: Path, stacks_closed: list[str]) -> dict[str, Any]:
    """Verdict and deletion under the write lock, so nothing slips in between.

    Neither transaction is committed here.  The preview rolls both back; the
    real run commits them.
    """
    from shine.platform_projects import get_workflow_kind_if_known

    blockers = deletion_blockers(db, project_id, m4=m4)
    if blockers:
        raise DeletionRefused(blockers)
    project = db.get(Project, project_id)
    if project is None:
        raise DeletionRefused(_not_found(project_id)["blockers"])
    kind = get_workflow_kind_if_known(db, project_id)
    title = project.title
    library_sourced = int(db.scalar(select(func.count()).select_from(LibraryVersion).where(
        LibraryVersion.provenance["source_project_id"].as_string() == project_id)) or 0)

    plan = _delete_rows(db, project, m4, actor=actor)
    if m4 is not None:
        _m4_delete_rows(m4, project_id, actor=actor)
    sized = _size_files(root, plan["orphaned"])
    shared = _size_files(root, plan["shared"])
    add_audit(db, actor, "PROJECT_DELETED", "project", project_id, {
        "title": title,
        "workflow_kind": kind,
        "series_cancelled": plan["series_cancelled"],
        "leases_retired": plan["leases_retired"],
        "locks_released": plan["locks_released"],
        "stacks_closed": stacks_closed,
        "library_versions_sourced": library_sourced,
        "files": len(sized),
        "bytes": sum(size for _relative, size in sized),
        "shared_files_kept": len(shared),
    })
    return {**plan, "title": title, "workflow_kind": kind, "sized": sized, "sized_shared": shared,
            "library_versions_sourced": library_sourced}


@contextmanager
def _optional_session(factory) -> Iterator[Session | None]:
    if factory is None:
        yield None
        return
    with factory() as session:
        yield session


def _open_write(session: Session | None) -> None:
    """Start the one write transaction of one database, after any earlier read."""
    if session is None:
        return
    session.rollback()
    session.execute(text("BEGIN IMMEDIATE"))
    session.expire_all()


def _needs_m4(db: Session, project_id: str) -> bool:
    from shine.platform_projects import WORKFLOW_MANUAL4, get_workflow_kind_if_known

    return get_workflow_kind_if_known(db, project_id) == WORKFLOW_MANUAL4


def _m4_unavailable(project_id: str, title: str | None) -> dict[str, Any]:
    return {"project_id": project_id, "title": title, "deletable": False, "deleted": False,
            "blockers": [_blocker(
                "M4_SUBSYSTEM_UNAVAILABLE", "四阶数据库没有打开，无法连同它的镜像数据一起删除。",
                "H3 自主制片")]}


def preview_project_deletion(factory, project_id: str, *, root: Path, m4_factory=None) -> dict[str, Any]:
    """What deleting this work would do, computed by doing it and rolling back.

    Nothing is closed and nothing is committed, so the machine is left exactly
    as it was.  Project-level pending/active locks are reported in
    ``locks_to_release`` and no longer block deletion; only system-level
    barriers (storage migration, unverified stacks) return ``deletable=False``.
    """
    with factory() as db:
        project = db.get(Project, project_id)
        if project is None:
            return _not_found(project_id)
        title = project.title
        needs_m4 = _needs_m4(db, project_id)
        with _optional_session(m4_factory if needs_m4 else None) as m4:
            if needs_m4 and m4 is None:
                return _m4_unavailable(project_id, title)
            stacks = _project_stacks(db, project_id)
            locks = project_locks(db, project_id, m4=m4)
            blockers = deletion_blockers(db, project_id, m4=m4) + _stack_blockers(stacks, released=False)
            if blockers:
                return {
                    "project_id": project_id,
                    "title": title,
                    "deletable": False,
                    "blockers": blockers,
                    "locks_to_release": locks,
                }
            to_close = _stacks_to_close(stacks)
            try:
                _open_write(db)
                _open_write(m4)
                plan = _delete_in_transaction(
                    db, project_id, m4=m4, actor="deletion-preview", root=Path(root),
                    stacks_closed=[row["target_id"] for row in to_close])
            except DeletionRefused as exc:
                return {
                    "project_id": project_id,
                    "title": title,
                    "deletable": False,
                    "blockers": exc.blockers,
                    "locks_to_release": locks,
                }
            finally:
                db.rollback()
                if m4 is not None:
                    m4.rollback()
    return {
        "project_id": project_id,
        "title": title,
        "workflow_kind": plan["workflow_kind"],
        "deletable": True,
        "blockers": [],
        "locks_to_release": locks,
        "stacks_to_close": to_close,
        "file_count": len(plan["sized"]),
        "byte_size": sum(size for _relative, size in plan["sized"]),
        # Files the work named that another work or the material centre still
        # uses.  They are reported so nobody is surprised that they remain.
        "shared_file_count": len(plan["sized_shared"]),
        "shared_byte_size": sum(size for _relative, size in plan["sized_shared"]),
        "library_versions_sourced": plan["library_versions_sourced"],
    }


def delete_project(factory, project_id: str, *, actor: str, root: Path, data_dir: Path,
                   m4_root: Path | None = None, m4_factory=None) -> dict[str, Any]:
    """Delete one work: release its locks, close its stacks, remove its rows, then its files.

    The ledger commits before any file is removed.  An interruption can
    therefore only leave files that no ledger names any more - never a ledger
    that names a file which is gone.
    """
    root = Path(root)
    with factory() as db:
        project = db.get(Project, project_id)
        if project is None:
            return _not_found(project_id)
        title = project.title
        needs_m4 = _needs_m4(db, project_id)
        with _optional_session(m4_factory if needs_m4 else None) as m4:
            if needs_m4 and m4 is None:
                return _m4_unavailable(project_id, title)
            stacks = _project_stacks(db, project_id)
            blockers = deletion_blockers(db, project_id, m4=m4) + _stack_blockers(stacks, released=False)
            if blockers:
                return {"project_id": project_id, "title": title, "deleted": False, "deletable": False,
                        "blockers": blockers}
            to_close = _stacks_to_close(stacks)
            open_lease_ids, _ = _open_stack_lease_ids(stacks)

    def refused(reasons: list[dict[str, Any]]) -> dict[str, Any]:
        return {"project_id": project_id, "title": title, "deleted": False, "deletable": False,
                "blockers": reasons}

    # 1. Close the work's stacks.  When stacks are open, settle DB job/attempt
    #    locks first so the guarded release path is not blocked by stale
    #    in-flight/unknown records belonging to this very work.
    closed: list[str] = []
    if to_close:
        with factory() as db:
            with _optional_session(m4_factory if needs_m4 else None) as m4:
                if needs_m4 and m4 is None:
                    return _m4_unavailable(project_id, title)
                _open_write(db)
                _open_write(m4)
                _release_project_locks_in_session(
                    db, project_id, m4=m4, actor=actor, reason="PROJECT_DELETED",
                    skip_lease_ids=open_lease_ids,
                )
                db.commit()
                if m4 is not None:
                    m4.commit()

        from shine.comfyops.renderer_release import release_managed_processes_guarded

        try:
            report = release_managed_processes_guarded(
                factory, actor=actor, reason=f"project_delete:{project_id}",
                only={row["target_id"] for row in to_close})
        except Exception as exc:  # noqa: BLE001 - a failed release is a refusal, never a reason to go on
            return refused([_blocker(
                "STACK_RELEASE_FAILED", f"关闭后台进程时出错（{type(exc).__name__}），作品没有被删除。",
                "左侧「后台」控制窗")])
        closed = [f"{row.get('kind')}:{row.get('id')}" for row in report.get("stopped", [])]

    # 2. Verdict again under the write lock, then release remaining locks, delete and commit.
    mirror_left = False
    with factory() as db:
        with _optional_session(m4_factory if needs_m4 else None) as m4:
            if needs_m4 and m4 is None:
                return _m4_unavailable(project_id, title)
            after = _project_stacks(db, project_id) if to_close else stacks
            reasons = deletion_blockers(db, project_id, m4=m4) + _stack_blockers(after, released=bool(to_close))
            if reasons:
                return refused(reasons)
            try:
                _open_write(db)
                _open_write(m4)
                plan = _delete_in_transaction(db, project_id, m4=m4, actor=actor, root=root,
                                              stacks_closed=closed)
                db.commit()
            except DeletionRefused as exc:
                return refused(exc.blockers)
            if m4 is not None:
                try:
                    m4.commit()
                except Exception:  # noqa: BLE001 - the mirror is reported as left over, never hidden
                    mirror_left = True

    # 3. Files, after the ledger committed.  A path another ledger row has
    #    named in the meantime is kept, exactly like a shared file.
    from shine.media.output_layout import _referenced_paths

    with factory() as db:
        still_referenced = _referenced_paths(db)
    work_folder = root / plan["work_folder"] if plan["work_folder"] is not None else None
    files = _remove_files(root, plan["sized"], work_folder, still_referenced=still_referenced)
    leftover = files["leftover"] + _remove_named_dirs(_named_dirs(
        root, Path(data_dir), Path(m4_root) if m4_root is not None else None, project_id))
    return {
        "project_id": project_id,
        "title": title,
        "deleted": True,
        "deletable": True,
        "blockers": [],
        "stacks_closed": closed,
        "files_deleted": files["files_deleted"],
        "bytes_freed": files["bytes_freed"],
        # Kept because somebody else uses the file: known before the commit,
        # plus any path another ledger row named again before the file went.
        "files_kept_shared": len(plan["sized_shared"]) + files["files_kept_shared"],
        "leftover": leftover,
        "mirror_leftover": mirror_left,
    }
