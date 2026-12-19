"""One authorized preparation, advanced by the resident Worker.

The setup page used to drive the whole chain from the browser: download, then
profiles, then recipe, then service validation, then activation.  Closing the
tab stopped it half-way, and the half-way state - a saved image binding with no
recipe, a verified weight with no instance binding - is exactly what produced
``IMAGE_RENDERER_RECIPE_MISSING`` on machines that were, in fact, ready.

This module makes that order durable.  A single task row lives in
``AppSetting``; the Worker advances exactly one step per tick, so:

* the browser is a *view*, never the executor;
* a closed tab, a restarted Worker or a reboot resumes at the first unfinished
  step instead of starting over;
* a step that cannot finish says so by name and stops, instead of silently
  leaving the next phase looking green.

It creates no second installer and no second scheduler: downloads stay with the
existing installation attempts, process control stays with
``runtime_orchestrator``, and every step calls the same function the API does.

No step runs inside an open write transaction: each handler opens the short
sessions it needs, so a slow recipe write or a renderer start never holds the
database lock that the rest of the workbench needs.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from shine.comfyops.capability import CAPABILITY_H3_LMS, H3_OPTIONAL_RECIPE_CAPABILITIES
from shine.comfyops.deployment import FILES_ONLY_CAPABILITIES, MV_DANCE_CATALOGS
from shine.materialprep.engines import moss_krea2
from shine.models import AppSetting, utcnow

logger = logging.getLogger(__name__)

TASK_KEY = "setup-preparation-task"
LEASE_SECONDS = 300

STEP_LABELS = {
    "SCAN": "深搜本机已有资源",
    "TOOL_REPAIR": "补装缺失基础工具",
    "RECONCILE": "核验并登记已有字节",
    "DOWNLOAD": "下载并安装缺失文件",
    "INSTANCE": "创建/补全本机 ComfyUI 实例",
    "TARGET": "确认本机安装与端口",
    "RECIPE": "生成受管运行配置",
    "IMAGE_BIND": "对齐出图运行时",
    "PROFILES": "采用 Ref2VA 工作流定义",
    "VALIDATE": "核对运行合同",
    "IMAGE_VERIFY": "核对出图节点",
    "IMAGE_SAMPLES": "生成三类真实出图小样",
    "IMAGE_EDIT_SAMPLES": "验证图生图与局部改图",
    "MOSS_VERIFY": "核对 MOSS + Krea 2 原生节点",
    "MOSS_SAMPLES": "生成 MOSS + Krea 2 验证小样",
    "RELAYVSR": "整备 RelayVSR 并核对核心节点",
}


IMAGE_LORA_PACK_CAPS = FILES_ONLY_CAPABILITIES
MOSS_ALL_CAPS = moss_krea2.SETUP_CAPABILITIES


def _steps_for(capabilities: list[str], *, verify_runtime: bool,
               deep_scan: bool = False, adopt: bool = True,
               reconcile_only: bool = False, run_samples: bool = False) -> list[str]:
    from shine.comfyops.setup_summary import preparation_capabilities

    capabilities = preparation_capabilities(capabilities)
    if reconcile_only or not adopt:
        return ["SCAN", "RECONCILE"] if deep_scan else ["RECONCILE"]
    steps = []
    if deep_scan:
        steps.append("SCAN")
    # 补工具是整备链的一环（与下载/实例/核验同一个后台任务），不再是页面直连
    # 的独立长请求；工具已达标时这一步如实跳过。
    if not (capabilities and set(capabilities).issubset(IMAGE_LORA_PACK_CAPS)):
        steps.append("TOOL_REPAIR")
    steps.extend(["RECONCILE", "DOWNLOAD"])
    moss_requested = bool(MOSS_ALL_CAPS.intersection(capabilities))
    if "h3" in capabilities or "image" in capabilities or moss_requested:
        steps.extend(["INSTANCE", "TARGET", "RECIPE"])
        if "image" in capabilities or moss_requested:
            steps.append("IMAGE_BIND")
        if ("h3" in capabilities or H3_OPTIONAL_RECIPE_CAPABILITIES.intersection(capabilities)) and verify_runtime:
            steps.append("VALIDATE")
        if "image" in capabilities:
            steps.append("IMAGE_VERIFY")
            if verify_runtime and run_samples:
                steps.append("IMAGE_SAMPLES")
                steps.append("IMAGE_EDIT_SAMPLES")
        if moss_requested:
            steps.append("MOSS_VERIFY")
            if verify_runtime and run_samples:
                steps.append("MOSS_SAMPLES")
    elif H3_OPTIONAL_RECIPE_CAPABILITIES.intersection(capabilities):
        steps.append("TARGET")
        if verify_runtime:
            steps.append("VALIDATE")
    if "relayvsr" in capabilities:
        steps.append("RELAYVSR")
    return steps


def enqueue(db, *, project_id: str | None, capabilities: list[str], installation_path: str | None = None,
            port: int | None = None, variant_id: str | None = None,
            verify_runtime: bool = True, actor: str = "local-user",
            settings=None, deep_scan: bool = False, adopt: bool = True,
            reconcile_only: bool = False, run_samples: bool = False) -> dict[str, Any]:
    """Freeze one authorization into a resumable task.

    Enqueuing the same request twice returns the running task instead of
    creating a second one: the physical work is the same, so the identity is.
    A task that stopped by name (FAILED, or cancelled from the page) resumes
    the *same* identity from its first unfinished step, because both the page
    and the cancel receipt promise "already completed steps are kept".  A
    different request supersedes the old one as before.
    ``project_id`` may be None: the machine can be prepared before any work
    exists; project-scoped steps then skip themselves by name.
    """
    from shine.services import add_audit

    reconcile_mode = bool(reconcile_only or not adopt)
    from shine.comfyops.setup_summary import CAPABILITY_LABELS, preparation_capabilities

    capabilities = preparation_capabilities(list(set(capabilities).intersection(CAPABILITY_LABELS)))
    if "h3" in capabilities:
        from shine.comfyops.variants import default_variant_id

        variant_id = variant_id or default_variant_id()
    else:
        variant_id = None
    existing = db.get(AppSetting, TASK_KEY)
    current = dict(existing.value) if existing is not None and isinstance(existing.value, dict) else {}
    resumable = current.get("status") in {"QUEUED", "RUNNING", "FAILED", "CANCELLED"}
    if resumable:
        cur_req = current.get("request") or {}
        cur_reconcile_mode = bool(cur_req.get("reconcile_only", not cur_req.get("adopt", True)))
        cur_samples = bool(cur_req.get("run_samples", any(
            step.get("id") in {"IMAGE_SAMPLES", "IMAGE_EDIT_SAMPLES", "MOSS_SAMPLES"}
            for step in current.get("steps") or []
        )))
        if (current.get("project_id") == project_id
                and sorted(cur_req.get("capabilities") or []) == capabilities
                and cur_req.get("variant_id") == variant_id
                and cur_req.get("port") == port
                and cur_req.get("installation_path") == installation_path
                and cur_req.get("verify_runtime", True) == verify_runtime
                and cur_samples == run_samples
                and cur_req.get("deep_scan", False) == deep_scan
                and cur_req.get("adopt", True) == adopt
                and cur_reconcile_mode == reconcile_mode
                and ("relayvsr" not in capabilities or reconcile_mode
                     or any(step.get("id") == "RELAYVSR" for step in current.get("steps") or []))
                and (not MOSS_ALL_CAPS.intersection(capabilities) or reconcile_mode
                     or any(step.get("id") == "MOSS_VERIFY" for step in current.get("steps") or []))):
            if current.get("status") in {"QUEUED", "RUNNING"}:
                return current
            return _resume_stopped_task(db, existing, current, actor=actor)
        # A different request supersedes the old one: the previous task is
        # cancelled by name so nothing later claims to be "in progress".
        current["status"] = "SUPERSEDED"
        current["message"] = "已被新的准备请求取代"
    steps = _steps_for(
        capabilities,
        verify_runtime=verify_runtime,
        deep_scan=deep_scan,
        adopt=adopt,
        reconcile_only=reconcile_mode,
        run_samples=run_samples,
    )
    if settings is not None and "INSTANCE" in steps:
        # Adopted installations are read-only. Managed installations still ask
        # the existing ladder whether an interrupted install needs finishing.
        from shine.comfyops.setup_summary import resolve_installation
        selected = (resolve_installation(db, settings, path=installation_path).get("selected") or {})
        if selected.get("instance_id") and selected.get("adopted"):
            steps = [step for step in steps if step != "INSTANCE"]
    value = {
        "version": 1,
        "task_id": "setup-" + uuid4().hex[:12],
        "project_id": project_id,
        "status": "QUEUED",
        "created_at": utcnow().isoformat(),
        "updated_at": utcnow().isoformat(),
        "lease_owner": None,
        "lease_expires_at": None,
        "current": steps[0] if steps else None,
        "message": "等待后台开始",
        "error": None,
        "request": {
            "capabilities": capabilities,
            "installation_path": installation_path,
            "port": port,
            "variant_id": variant_id,
            "verify_runtime": verify_runtime,
            "run_samples": run_samples,
            "deep_scan": deep_scan,
            "adopt": adopt,
            "reconcile_only": reconcile_mode,
        },
        "target": {},
        "downloads": {},
        "steps": [{"id": step, "label": STEP_LABELS[step], "status": "PENDING", "detail": None}
                  for step in steps],
        "result": {},
    }
    if existing is None:
        db.add(AppSetting(key=TASK_KEY, value=value))
    else:
        existing.value = value
    add_audit(db, actor, "SETUP_PREPARATION_ENQUEUED", "setup_task", value["task_id"], {
        "capabilities": capabilities, "steps": steps,
        "installation_path": installation_path, "port": port,
    }, project_id=project_id)
    db.commit()
    return value


def _resume_stopped_task(db, existing, current: dict, *, actor: str) -> dict[str, Any]:
    """Revive one stopped task under the same identity and authorization.

    Steps that already finished (DONE / SKIPPED) keep their receipts; the task
    restarts at its first unfinished step instead of from scratch, matching the
    page's「前面完成的步骤会保留」promise.  Any stale claim, lease or supervisor
    delegation from the stopped run is invalidated so a late worker write can
    neither own the revived task nor complete an outdated VALIDATE receipt.
    """
    from shine.services import add_audit

    steps = [dict(row) if isinstance(row, dict) else {"id": str(row), "status": "PENDING"}
             for row in (current.get("steps") or [])]
    # 若停在后续核验阶段的原因是缺模型文件（例如此前扫描截断跳过了下载），恢复时必须
    # 把核验与下载重新打开，不能从失败步原地打转。
    if current.get("error") in {"IMAGE_MODEL_FILE_MISSING", "IMAGE_MODEL_FILES_NOT_VERIFIED",
                                "RELAYVSR_WEIGHTS_UNAVAILABLE"}:
        reset_from = next((i for i, row in enumerate(steps) if row.get("id") in {"RECONCILE", "DOWNLOAD"}), None)
        if reset_from is not None:
            for row in steps[reset_from:]:
                row["status"] = "PENDING"
                row["detail"] = None
                row.pop("code", None)
    unfinished = next((row for row in steps if row.get("status") not in {"DONE", "SKIPPED"}), None)
    if unfinished is None:
        # Nothing is left to continue: the stopped record stays history and the
        # caller must issue a genuinely different request to start over.
        return current
    if unfinished["id"] == "DOWNLOAD":
        from shine.comfyops import installation
        from shine.comfyops.models import InstallationAttempt

        downloads = current.get("downloads") or {}
        needs_reconcile = False
        for capability, info in list(downloads.items()):
            attempt = db.get(InstallationAttempt, info.get("attempt_id")) if info.get("attempt_id") else None
            stage = (attempt.stage or attempt.status) if attempt else None
            if attempt and stage in {installation.PAUSED, installation.FAILED_RETRYABLE}:
                installation.request_resume(db, attempt)
                continue
            if stage in _DOWNLOAD_ACTIVE | _DOWNLOAD_SUCCESS:
                continue
            del downloads[capability]
            needs_reconcile = True
        current["downloads"] = downloads
        reconcile = next((row for row in steps if row["id"] == "RECONCILE"), None)
        if needs_reconcile and reconcile:
            reconcile["status"] = "PENDING"
            unfinished = reconcile
    for row in steps:
        if row.get("status") not in {"DONE", "SKIPPED"}:
            row["status"] = "PENDING"
            row["detail"] = None
    current["status"] = "QUEUED"
    current["current"] = unfinished["id"]
    current["message"] = "从上次停下的步骤继续"
    current["error"] = None
    current["updated_at"] = utcnow().isoformat()
    current["lease_owner"] = None
    current["lease_expires_at"] = None
    current["claim_token"] = None
    current.pop("validation_delegation", None)
    current["steps"] = steps
    existing.value = current
    add_audit(db, actor, "SETUP_PREPARATION_RESUMED", "setup_task", current.get("task_id"), {
        "current": current["current"],
        "finished_steps_kept": sum(1 for row in steps if row.get("status") in {"DONE", "SKIPPED"}),
    }, project_id=current.get("project_id"))
    db.commit()
    return current


def cancel(db, *, actor: str = "local-user") -> dict[str, Any]:
    from shine.services import add_audit

    row = db.get(AppSetting, TASK_KEY)
    if row is None or not isinstance(row.value, dict):
        return {"status": "IDLE"}
    value = dict(row.value)
    if value.get("status") in {"QUEUED", "RUNNING"}:
        value["status"] = "CANCELLED"
        value["message"] = "已取消；已经完成的步骤会保留"
        value["updated_at"] = utcnow().isoformat()
        value["lease_owner"] = None
        value["lease_expires_at"] = None
        value["claim_token"] = None
        row.value = value
        add_audit(db, actor, "SETUP_PREPARATION_CANCELLED", "setup_task", value.get("task_id"), {})
        db.commit()
    return value


def read_task(db) -> dict[str, Any]:
    row = db.get(AppSetting, TASK_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


# --- worker side ------------------------------------------------------------


def _live_installation_work(db, project_id: str) -> list[str]:
    """Downloads that still own the target; convergence must wait for them.

    Only work that is *still running* may hold the chain, and only work that
    the chain actually needs.  Two rules, both about not letting an
    unrelated download freeze the whole machine:

    * An attempt that already failed (``FAILED_RECONCILE_REQUIRED``) will never
      finish by itself: it waits for a person to reconcile it.  Treating it as
      live work made the whole preparation wait forever on a download that had
      already failed - the page showed "waiting for the download" while
      nothing was downloading at all.
    * The review models (画面审片 / 语音核对) are advisory.  They give
      suggestions and never gate a production, so a review download that is
      still running must not hold the H3 chain either.
    """
    from shine.comfyops.deployment import optional_only_plan
    from shine.comfyops.models import InstallationAttempt, InstallationPlan

    rows = db.scalars(select(InstallationAttempt).where(
        InstallationAttempt.status.in_(["QUEUED", "SUBMIT_INTENT", "INSTALLING"]))).all()
    live = []
    for attempt in rows:
        plan = db.get(InstallationPlan, attempt.plan_id)
        if plan is None:
            continue
        payload = plan.payload or {}
        if payload.get("project_id") not in (None, project_id):
            continue
        if optional_only_plan(payload):
            # Optional enhancement models (VLM / ASR / RelayVSR) never gate the production chain.
            continue
        live.append(attempt.id)
    return live


class ClaimLostError(RuntimeError):
    """Raised when a setup worker's claim was superseded, cancelled, or expired."""


def _claim_matches(current: dict[str, Any], value: dict[str, Any]) -> bool:
    current_token = current.get("claim_token")
    value_token = value.get("claim_token")
    if current_token is not None or value_token is not None:
        if current_token != value_token:
            return False
    current_owner = current.get("lease_owner")
    value_owner = value.get("lease_owner")
    if current_owner is not None and value_owner is not None and current_owner != value_owner:
        return False
    return True


def _assert_claim_in_tx(db, task: dict[str, Any] | None) -> None:
    if not task or not task.get("task_id"):
        return
    row = db.get(AppSetting, TASK_KEY)
    if row is None or not isinstance(row.value, dict):
        if task.get("claim_token") is not None:
            raise ClaimLostError("SETUP_TASK_SUPERSEDED")
        return
    current = dict(row.value)
    if current.get("task_id") != task.get("task_id"):
        raise ClaimLostError("SETUP_TASK_SUPERSEDED")
    if current.get("status") in {"CANCELLED", "SUPERSEDED", "DONE", "FAILED"}:
        raise ClaimLostError("SETUP_TASK_CANCELLED")
    if task.get("claim_token") is not None:
        if current.get("status") != "RUNNING" or not _claim_matches(current, task):
            raise ClaimLostError("SETUP_CLAIM_LOST")


def _assert_claim(factory, task: dict[str, Any] | None) -> None:
    if not task or not task.get("task_id"):
        return
    with factory() as db:
        _assert_claim_in_tx(db, task)


def validation_delegated(task: dict[str, Any]) -> bool:
    """The Worker has handed this pending VALIDATE step to its supervisor."""
    if task.get("status") != "RUNNING" or task.get("current") != "VALIDATE":
        return False
    delegated = task.get("validation_delegation")
    delegated_until = delegated.get("expires_at") if isinstance(delegated, dict) else None
    try:
        return isinstance(delegated_until, str) and datetime.fromisoformat(delegated_until) > utcnow()
    except ValueError:
        return False


def _claim(factory, worker_id: str) -> dict[str, Any] | None:
    try:
        with factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(AppSetting, TASK_KEY)
            if row is None or not isinstance(row.value, dict):
                return None
            value = dict(row.value)
            if value.get("status") not in {"QUEUED", "RUNNING"}:
                return None
            owner = value.get("lease_owner")
            expires = value.get("lease_expires_at")
            if owner and owner != worker_id and isinstance(expires, str):
                try:
                    if datetime.fromisoformat(expires) > utcnow():
                        return None
                except ValueError:
                    pass
            pending = next((step for step in value.get("steps") or [] if step.get("status") == "PENDING"), None)
            if validation_delegated(value):
                return None
            value.pop("validation_delegation", None)
            value["status"] = "RUNNING"
            if pending is not None:
                value["current"] = pending["id"]
                value["message"] = "正在" + STEP_LABELS[pending["id"]]
            value["lease_owner"] = worker_id
            value["lease_expires_at"] = (utcnow() + timedelta(seconds=LEASE_SECONDS)).isoformat()
            value["claim_token"] = uuid4().hex
            value["updated_at"] = utcnow().isoformat()
            row.value = value
            return value
    except OperationalError:
        return None


def _save(factory, value: dict[str, Any]) -> None:
    with factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        row = db.get(AppSetting, TASK_KEY)
        if row is None:
            return
        current = dict(row.value) if isinstance(row.value, dict) else {}
        if current.get("task_id") != value.get("task_id"):
            return  # a newer task superseded this one; never resurrect it
        if current.get("status") in {"CANCELLED", "SUPERSEDED"}:
            return
        if not _claim_matches(current, value):
            return
        value["lease_owner"] = None
        value["lease_expires_at"] = None
        value["claim_token"] = None
        value["updated_at"] = utcnow().isoformat()
        row.value = value
    # 整备每一步都可能改变权重核验/方案登记台账：让变体可用性投影立即重算，
    # 不在缓存窗口里继续报旧结论（核验完成后页面仍说「本机没有」）。
    try:
        from shine.api_setup import invalidate_variant_availability_cache

        invalidate_variant_availability_cache()
    except Exception:  # noqa: BLE001 - 缓存失效失败不影响整备本身
        pass


def advance(factory, settings, worker_id: str) -> str | None:
    """Advance the authorized preparation by exactly one step."""
    task = _claim(factory, worker_id)
    if task is None:
        return None
    steps = task.get("steps") or []
    pending = next((row for row in steps if row.get("status") == "PENDING"), None)
    if pending is None:
        task["status"] = ("DONE" if all(row.get("status") in {"DONE", "SKIPPED"} for row in steps)
                          else task.get("status"))
        task["message"] = "制作环境准备完成"
        task["current"] = None
        _save(factory, task)
        return "setup:done"
    step_id = str(pending["id"])
    task["current"] = step_id
    try:
        if step_id not in {"TARGET", "SCAN", "TOOL_REPAIR", "RECONCILE", "DOWNLOAD"}:
            with factory() as db:
                live = _live_installation_work(db, str(task.get("project_id") or ""))
            if live:
                # The bytes are still arriving; convergence must not judge them yet.
                # ``:waiting`` is the honest answer: this tick did nothing that
                # other queues must yield to (they can still make progress).
                task["message"] = "正在等待下载完成（关闭页面也会继续）"
                _save(factory, task)
                return f"setup:{step_id}:waiting"
        detail = _run_step(factory, settings, task, step_id)
        for row in steps:
            if row["id"] == step_id:
                row["status"] = detail.get("status", "DONE")
                row["detail"] = detail.get("detail")
                row["code"] = detail.get("code")
                break
        task["message"] = detail.get("detail") or ""
        if detail.get("status") == "FAILED":
            task["status"] = "FAILED"
            task["error"] = detail.get("code")
        elif all(row.get("status") in {"DONE", "SKIPPED", "FAILED"} for row in steps):
            failures = [row for row in steps if row.get("status") == "FAILED"]
            task["status"] = "DONE_WITH_WARNINGS" if failures else "DONE"
            if failures:
                task["error"] = failures[0].get("code")
            task["current"] = None
        _save(factory, task)
        if validation_delegated(task):
            return f"setup:{step_id}:delegated"
        # A step that is merely waiting on bytes has not consumed the tick:
        # the caller keeps serving the queues that can still advance.
        return f"setup:{step_id}:waiting" if detail.get("status") == "PENDING" \
            else f"setup:{step_id}"
    except ClaimLostError:
        logger.info("setup_step_claim_lost step=%s task_id=%s", step_id, task.get("task_id"))
        return f"setup:{step_id}:claim_lost"
    except Exception as exc:  # noqa: BLE001 - a failed step is evidence, not a crash
        detail_code = _code_of(exc)
        for row in steps:
            if row["id"] == step_id:
                row["status"] = "FAILED"
                row["code"] = detail_code
                row["detail"] = _message_of(exc)
                break
        task["status"] = "FAILED"
        task["error"] = detail_code
        task["message"] = _message_of(exc)
        _save(factory, task)
        logger.warning("setup_step_failed step=%s code=%s", step_id, detail_code)
        return f"setup:{step_id}:failed"


def _code_of(exc: Exception) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str):
        return detail[:120]
    if isinstance(detail, dict):
        return str(detail.get("code") or "")[:120] or type(exc).__name__
    # 安装链的拒绝是裸 ValueError，具名码就在 message 里；报类名会让页面
    # 只剩「ValueError」，人读不到原因，也挂不上恢复指引。
    message = str(exc)
    if re.fullmatch(r"[A-Z][A-Z0-9_]{3,119}", message):
        return message
    return type(exc).__name__


_DETAIL_CODE_ZH = {
    "ADOPTED_INSTALLATION_CHANGED": "当前 ComfyUI 的文件或节点发生了变化，请重新核对环境配置",
    "ADOPTED_CAPABILITY_MODEL_EVIDENCE_INCOMPLETE": "该能力的模型文件尚未完成落位核验，请点击按钮重新整备",
    "ADOPTED_H3_MODEL_EVIDENCE_INCOMPLETE": "H3 视频模型文件尚未完成核验，请重新整备",
    "ADOPTED_COMFY_FILES_CHANGED": "ComfyUI 模型文件发生了变化，请重新核对",
    "ADOPTED_COMFY_NODES_CHANGED": "ComfyUI 节点包发生了变化，请重新核对",
    "ADOPTED_COMFY_REVISION_CHANGED": "ComfyUI 版本发生了变化，请重新核对",
    "ADOPTED_COMFY_PYTHON_CHANGED": "ComfyUI 运行环境发生了变化，请重新核对",
}


def _message_of(exc: Exception) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):
        if detail.get("message"):
            return str(detail["message"])[:300]
        code = str(detail.get("code") or "")
        blockers = [str(item) for item in (detail.get("blockers") or []) if item]
        for blocker in blockers:
            if blocker in _DETAIL_CODE_ZH:
                return _DETAIL_CODE_ZH[blocker]
        if code in _DETAIL_CODE_ZH:
            return _DETAIL_CODE_ZH[code]
        if code:
            return code[:300]
    if isinstance(detail, str):
        return _DETAIL_CODE_ZH.get(detail, detail)[:300]
    return str(exc)[:300]


def _run_step(factory, settings, task: dict[str, Any], step_id: str) -> dict[str, Any]:
    _assert_claim(factory, task)
    handler = {
        "SCAN": _step_scan,
        "TOOL_REPAIR": _step_tool_repair,
        "RECONCILE": _step_reconcile,
        "DOWNLOAD": _step_download,
        "INSTANCE": _step_instance,
        "TARGET": _step_target,
        "RECIPE": _step_recipe,
        "IMAGE_BIND": _step_image_bind,
        "PROFILES": _step_profiles,
        "VALIDATE": _step_validate,
        "IMAGE_VERIFY": _step_image_verify,
        "IMAGE_SAMPLES": _step_image_samples,
        "IMAGE_EDIT_SAMPLES": _step_image_edit_samples,
        "MOSS_VERIFY": _step_moss_verify,
        "MOSS_SAMPLES": _step_moss_samples,
        "RELAYVSR": _step_relayvsr,
    }[step_id]
    return handler(factory, settings, task)


def _step_tool_repair(factory, settings, task) -> dict[str, Any]:
    """Repair missing base tools through the same installer the API uses.

    Tool supplement is one step of the single preparation task, not a separate
    page-driven long request.  Tools already at floor skip by name; a repair
    that cannot finish is named, never silently turned into "ready".
    """
    from shine.comfyops.environment_repair import (
        build_repair_plan,
        execute_repair,
        read_repair_state,
    )
    from shine.comfyops.host_env import probe_host_environment

    with factory() as db:
        report = probe_host_environment(
            Path(settings.data_dir), deployment_dir=Path(settings.comfyops_dir))
        plan = build_repair_plan(settings, report, state=read_repair_state(db))
    if not plan.get("packages"):
        return {"status": "SKIPPED", "detail": "基础工具已达标，无需补装。"}
    with factory() as db:
        db.rollback()  # 长下载不持有写事务
        try:
            result = execute_repair(db, settings, "worker:setup", plan["plan_id"], report=report)
        except Exception as exc:  # noqa: BLE001 - the named refusal is the answer
            return {"status": "FAILED", "code": _code_of(exc),
                    "detail": "基础工具补装未完成：" + _message_of(exc)}
    status = result.get("status")
    if status in {"SUCCEEDED", "ALREADY_AVAILABLE"}:
        return {"status": "DONE", "detail": "基础工具已补装并复查通过。"}
    if status == "PLAN_UNSUPPORTED":
        return {"status": "SKIPPED", "detail": "自动补装只在 Windows 本机执行；当前环境未运行安装。"}
    return {"status": "FAILED", "code": f"TOOL_REPAIR_{status}",
            "detail": result.get("message") or "基础工具补装未完成，可重试。"}


def _step_scan(factory, settings, task) -> dict[str, Any]:
    """Advance the bounded deep scan; the page closing never stops it.

    The completion verdict is single: the round this task started is DONE once
    the durable scan says DONE.  The previous shape restarted a full deep scan
    whenever it observed a finished round, while the Worker's own background
    advancer kept finishing rounds between ticks - the step livelocked at
    "scanning" and every later step (verify, bind, trial) never ran.  A finished
    round is therefore terminal for this step, and a new preparation reuses
    completed coverage instead of re-walking every drive.
    """
    from shine.comfyops import resource_discovery

    with factory() as db:
        scan = resource_discovery.read_state(db)["scan"]
        if scan.get("status") in {"QUEUED", "RUNNING"}:
            task.setdefault("result", {}).setdefault("scan_round_id", scan.get("round_id"))
            result = resource_discovery.advance_scan(db, budget_s=2.0)
            if result.get("status") in {"QUEUED", "RUNNING"}:
                return {"status": "PENDING",
                        "detail": f"正在深搜本机资源（剩余 {result.get('remaining', 0)} 批，关闭页面也会继续）。"}
            return {"status": "DONE", "detail": "本机资源深搜完成，已有文件进入候选台账。"}
        round_id = (task.get("result") or {}).get("scan_round_id")
        if round_id and round_id == scan.get("round_id"):
            return {"status": "DONE", "detail": "本轮检索已完成，进入核验。"}
        started = resource_discovery.start_scan(
            db, actor="worker:setup", probe_roots=settings.comfy_probe_roots,
            reuse_completed=True)
        task.setdefault("result", {})["scan_round_id"] = started.get("round_id")
        if started.get("status") == "IDLE":
            return {"status": "DONE", "detail": "已有检索覆盖完整，复用本轮结果，无需重搜。"}
    with factory() as db:
        result = resource_discovery.advance_scan(db, budget_s=2.0)
    if result.get("status") in {"QUEUED", "RUNNING"}:
        return {"status": "PENDING",
                "detail": f"正在深搜本机资源（剩余 {result.get('remaining', 0)} 批，关闭页面也会继续）。"}
    return {"status": "DONE", "detail": "本机资源深搜完成，已有文件进入候选台账。"}


def _accepts_kwarg(fn, name: str) -> bool:
    import inspect

    sig = inspect.signature(fn)
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _claim_guard_for(task: dict[str, Any]):
    return lambda db: _assert_claim_in_tx(db, task)


def _step_reconcile(factory, settings, task) -> dict[str, Any]:
    """Hash-verify and register the bytes this machine already has.

    Read-only against the person's own installation; adoption is the single
    authorization this preparation already carries.  A capability whose
    reconcile fails is named, but the download step may still fetch its bytes.
    """
    from shine.comfyops.setup_reconcile import reconcile_installation
    from shine.comfyops.setup_summary import resolve_installation

    request = task.get("request") or {}
    capabilities = [row for row in request.get("capabilities") or []
                    if row in {"h3", "image", *MOSS_ALL_CAPS, "relayvsr", *H3_OPTIONAL_RECIPE_CAPABILITIES,
                               "image_loras", "character_sheet", *MV_DANCE_CATALOGS}]
    if not capabilities:
        from shine.comfyops.local import reconcile_stopped_isolated_attempts

        with factory.begin() as db:
            _assert_claim_in_tx(db, task)
            reconcile_stopped_isolated_attempts(db, settings, actor="worker:setup", evidence="setup-reconcile")
        return {"status": "SKIPPED", "detail": "这次没有需要核验已有字节的能力。"}
    with factory() as db:
        resolved = resolve_installation(db, settings, path=request.get("installation_path"))
        selected = resolved.get("selected") or {}
    root = selected.get("root")
    adopt_external = bool(
        request.get("adopt", True)
        and not (selected.get("managed") and not selected.get("adopted"))
    )
    if resolved.get("choice_required") and not set(capabilities).issubset(IMAGE_LORA_PACK_CAPS):
        return {"status": "FAILED", "code": "INSTALLATION_SELECTION_REQUIRED",
                "detail": "检索发现多套 ComfyUI，请选择本次使用的安装。"}
    notes: list[str] = []
    failures = 0
    guard = _claim_guard_for(task)
    for capability in capabilities:
        with factory() as db:
            db.rollback()  # hashing and adoption own their transaction boundaries
            try:
                _assert_claim_in_tx(db, task)
                extra = {"claim_guard": guard} if _accepts_kwarg(reconcile_installation, "claim_guard") else {}
                result = reconcile_installation(
                    db, settings, path=root, project_id=task.get("project_id"),
                    capability=capability, adopt=adopt_external,
                    port=request.get("port"),
                    actor="worker:setup",
                    variant_id=request.get("variant_id") if capability == "h3" else None,
                    **extra)
                notes.append(f"{capability}:{result.get('status')}")
                if result.get("status") == "IN_PROGRESS":
                    return {"status": "PENDING", "detail": "已有核验正在进行，等待同一份结果。"}
                adoption = result.get("adoption") or {}
                if adoption and not adoption.get("instance_id"):
                    code = adoption.get("code") or adoption.get("status")
                    notes.append(f"{capability}:{code}")
                    if code == "RUNTIME_CONFIGURATION_REQUIRES_IDLE_AND_RECONCILED_WORK":
                        return {"status": "PENDING", "code": code,
                                "detail": "等待本机资源可用后，自动继续登记这套安装。"}
                    if code in {
                        "STOP_OWNED_INSTANCE_BEFORE_CONFIGURATION",
                        "PORT_OCCUPIED",
                        "INSTANCE_LIFECYCLE_LEASE_ACTIVE",
                    }:
                        failures += 1
            except ClaimLostError:
                raise
            except Exception as exc:  # noqa: BLE001 - the named refusal is evidence
                failures += 1
                notes.append(f"{capability}:{_code_of(exc)}")
    if failures == len(capabilities):
        return {"status": "FAILED", "code": "RECONCILE_FAILED", "detail": "；".join(notes)}
    return {"status": "DONE", "detail": ("已有字节核验登记：" if root else "已核验本机索引与缓存，继续实例阶梯：")
            + "；".join(notes)}


_DOWNLOAD_ACTIVE = {"QUEUED", "SUBMIT_INTENT", "INSTALLING", "DOWNLOADING", "VERIFYING",
                    "WAITING_FOR_TARGET", "RETRY_WAIT", "VALIDATING_RUNTIME_CONTRACT", "PAUSED"}
_DOWNLOAD_SUCCESS = {"FILES_VERIFIED_PENDING_RUNTIME", "RUNTIME_CONTRACT_READY"}


def _catalog_file_for(capability: str, variant_id: str | None, report: dict) -> str:
    """The catalog file stem the installer loads (not the shine-… identity)."""
    from shine.comfyops.setup_summary import CATALOG_FILE_BY_CAPABILITY

    if capability == "h3" and variant_id:
        from shine.comfyops import variants as variant_manifests
        try:
            manifest = variant_manifests.load_variant_manifest(str(variant_id))
            stem = str(manifest.get("catalog_id") or "")
            if stem:
                return stem
        except (OSError, ValueError, FileNotFoundError):
            pass
    return (report.get("catalog_file")
            or CATALOG_FILE_BY_CAPABILITY.get(capability)
            or "h3-ref2va-windows-x64")


def plan_prepare_downloads(
    db,
    settings,
    *,
    capabilities: list[str],
    installation_path: str | None = None,
    project_id: str | None = None,
    variant_id: str | None = None,
    verify_runtime: bool = True,
    discovered: list[str] | None = None,
) -> dict[str, Any]:
    """Single authoritative download & closure plan shared by preview and execution."""
    from shine.comfyops import deployment
    from shine.comfyops.setup_summary import (
        capability_report,
        preparation_capabilities,
        resolve_installation,
        runtime_closure_gap,
    )

    capabilities = preparation_capabilities(capabilities)
    resolved_kw = (
        {"discovered": discovered}
        if discovered is not None and _accepts_kwarg(resolve_installation, "discovered")
        else {}
    )
    resolved = resolve_installation(db, settings, path=installation_path, **resolved_kw)
    selected = resolved.get("selected") or {}
    gap_kw = {"capabilities": capabilities} if _accepts_kwarg(runtime_closure_gap, "capabilities") else {}
    gap = runtime_closure_gap(db, settings, selected, **gap_kw)
    reports = {
        capability: capability_report(
            db,
            settings,
            capability,
            installation=selected,
            project_id=project_id,
            variant_id=variant_id if capability == "h3" else None,
        )
        for capability in capabilities
    }
    default_catalog = deployment.load_default_catalog()
    default_cmap = deployment._component_map(default_catalog)
    plans = []
    planned_moss_components: set[str] = set()
    planned_runtime: set[str] = set()
    for capability, report in reports.items():
        raw_missing = report.get("missing_files") or []
        raw_unknown = report.get("unknown_files") or []
        unknown_cids = {row["component_id"] for row in raw_unknown}
        unknown_keys = {
            (row["component_id"], Path(str(row["relative_path"])).as_posix())
            for row in raw_unknown
        }
        # Any component containing an UNKNOWN file (including mixed components)
        # stays out of download/placement until discovery finishes, so preview
        # and execution never diverge.
        missing = [row for row in raw_missing if row["component_id"] not in unknown_cids]
        deferred_mixed = [row for row in raw_missing if row["component_id"] in unknown_cids]
        unknown = list(raw_unknown) + deferred_mixed
        unplaced = [
            item for item in (report.get("unplaced_files") or [])
            if item["component_id"] not in unknown_cids
            and (item["component_id"], Path(str(item["relative_path"])).as_posix()) not in unknown_keys
        ]
        if capability in MOSS_ALL_CAPS:
            missing = [row for row in missing if row["component_id"] not in planned_moss_components]
            unplaced = [row for row in unplaced if row["component_id"] not in planned_moss_components]
        capability_components = sorted(
            {row["component_id"] for row in missing}
            | {row["component_id"] for row in unplaced}
        )
        if capability in MOSS_ALL_CAPS:
            planned_moss_components.update(capability_components)
        closure: list[str] = []
        if not unknown:
            if capability == "h3":
                closure = sorted(set(gap.get("missing_components") or []))
            elif capability == "image" and "h3" not in capabilities:
                closure = sorted(set(gap.get("missing_components") or []))
            elif capability in MOSS_ALL_CAPS and "h3" not in capabilities and "image" not in capabilities:
                closure = sorted(set(gap.get("missing_components") or []))
        closure = sorted(set(closure) - planned_runtime)
        planned_runtime.update(closure)
        catalog_file = _catalog_file_for(capability, variant_id, report)
        catalog = deployment.load_deployment_catalog(catalog_file)
        core_files = []
        relay_probe = (capability == "relayvsr" and verify_runtime
                       and any(row.get("code") in {"RELAYVSR_RUNTIME_UNVERIFIED", "RELAYVSR_NODES_MISSING_IN_LIVE"}
                               for row in report.get("advisories") or []))
        if relay_probe and (selected.get("instance_id") or "h3" in capabilities):
            from shine.comfyops.relay_core import core_components, core_root
            from shine.comfyops.setup_summary import _verified_components
            from shine.comfyops.verification_receipts import installed_directory

            if not (core_root(settings) / "main.py").is_file():
                for component in core_components(catalog):
                    cid = component["component_id"]
                    directory = installed_directory(settings, component)
                    evidence = _verified_components(db, settings, catalog, [cid], served_roots=[str(directory)])
                    if cid not in evidence["in_place"]:
                        capability_components.append(cid)
                    if cid not in evidence["verified"]:
                        core_files.extend(component["files"])
        components = sorted(set(capability_components) | set(closure))
        cmap = {**default_cmap, **deployment._component_map(catalog)}
        missing_bytes = sum(int(row.get("size") or 0) for row in [*missing, *core_files])
        unknown_bytes = sum(int(row.get("size") or 0) for row in unknown)
        plans.append({
            "capability": capability,
            "label": report.get("label") or capability,
            "catalog": report.get("catalog"),
            "_catalog_file": catalog_file,
            "_capability_components": capability_components,
            "_closure_components": closure,
            "download_bytes": missing_bytes + sum(
                int(f.get("size") or 0)
                for cid in closure for f in cmap.get(cid, {}).get("files", [])
            ),
            "unknown_bytes": unknown_bytes,
            "unknown_files": len(unknown),
            "scan_incomplete": bool(unknown),
            "components": components,
            "files": len(missing) + len(core_files) + sum(len(cmap.get(cid, {}).get("files", [])) for cid in closure),
            "needs_download": bool(missing or closure or core_files),
            "needs_recipe": capability in {"h3", "image", *MOSS_ALL_CAPS},
            "starts_services": capability in MOSS_ALL_CAPS
            or (bool(verify_runtime) and capability == "h3") or relay_probe,
            "changes_external_installation": False,
        })
    return {
        "project_id": project_id,
        "installation": resolved,
        "runtime_gap": gap,
        "capabilities": reports,
        "plans": plans,
        "download_bytes": sum(row["download_bytes"] for row in plans),
        "will_start_gpu": any(row["starts_services"] for row in plans),
        "will_modify_user_comfyui": False,
        "authorization": {
            "summary": "本次只下载缺失的固定文件、登记已核验的本机文件并生成运行配置；"
                       "不会删除你的模型，也不会终止别人的 ComfyUI。",
            "verify_runtime": verify_runtime,
        },
    }


def _step_download(factory, settings, task) -> dict[str, Any]:
    """Fetch exactly the missing pinned files, through the existing installer.

    The plan is created by the same admission endpoint the UI uses, approved
    with this task as evidence, and executed by the resident installation
    worker.  Each tick re-reads the attempt's real stage; a finished download
    is never re-queued and a failed one is named, not silently retried forever.
    """
    from shine.comfyops.deployment import REVIEW_COMPONENTS
    from shine.comfyops.models import InstallationAttempt

    request = task.get("request") or {}
    capabilities = request.get("capabilities") or []
    review_caps = {key.lower() for key in REVIEW_COMPONENTS}
    has_base_caps = bool({"h3", "image", *MOSS_ALL_CAPS}.intersection(capabilities))
    # Combined preparation can advance the base image/H3 capability while an
    # optional image LoRA pack downloads over the network; when its bytes are
    # already verified on disk (needs_download=False), wait for local placement
    # so VALIDATE does not stop the Worker mid-copy and strand its lease.
    background_caps = set(review_caps)
    if has_base_caps:
        background_caps.update(IMAGE_LORA_PACK_CAPS)
    downloads = task.setdefault("downloads", {})

    def _is_background(cap: str, info: dict | None = None) -> bool:
        if cap in review_caps:
            return True
        if cap in IMAGE_LORA_PACK_CAPS and has_base_caps:
            if isinstance(info, dict) and "background" in info:
                return bool(info["background"])
            return True
        return False

    pending: list[str] = []
    for capability, info in list(downloads.items()):
        if info.get("done"):
            continue  # 这次授权已取回并核验过字节，不必再查安装记录
        is_bg = _is_background(capability, info)
        with factory() as db:
            attempt = db.get(InstallationAttempt, info.get("attempt_id"))
        if attempt is None:
            if is_bg:
                info.pop("attempt_id", None)
                continue
            return {"status": "FAILED", "code": "DOWNLOAD_ATTEMPT_MISSING",
                    "detail": f"{capability} 的安装尝试记录不在了，请重新发起整备。"}
        stage = attempt.stage or attempt.status
        if attempt.status in {"FAILED", "FAILED_RECONCILE_REQUIRED"} or stage in {
                "NEEDS_REVIEW", "CANCELLED", "FAILED_RETRYABLE"}:
            if is_bg:
                info["review_state"] = "failed"
                continue
            return {"status": "FAILED", "code": attempt.error_code or "DOWNLOAD_FAILED",
                    "detail": f"{capability} 下载未完成：{attempt.error_message or stage}。"
                              "已下载的字节会保留，核对后可继续。"}
        if stage in _DOWNLOAD_SUCCESS:
            info["done"] = True
            continue
        if stage in _DOWNLOAD_ACTIVE or attempt.status in _DOWNLOAD_ACTIVE:
            if is_bg:
                info["review_state"] = "running"
                continue
            pending.append(capability)
        else:
            if is_bg:
                info["review_state"] = "unknown"
                continue
            return {"status": "FAILED", "code": "DOWNLOAD_STATE_UNKNOWN",
                    "detail": f"{capability} 的安装停在未知状态 {stage}，需要核对。"}
    if pending:
        return {"status": "PENDING",
                "detail": f"正在下载并安装：{'、'.join(pending)}（关闭页面也会继续）。"}

    with factory() as db:
        plan_bundle = plan_prepare_downloads(
            db,
            settings,
            capabilities=capabilities,
            installation_path=request.get("installation_path"),
            project_id=task.get("project_id"),
            variant_id=request.get("variant_id"),
            verify_runtime=bool(request.get("verify_runtime", True)),
        )
    plans_needed: list[tuple[str, list[str], str, bool]] = []
    for plan_row in plan_bundle["plans"]:
        capability = plan_row["capability"]
        if downloads.get(capability, {}).get("done"):
            continue  # this authorization already fetched and verified the bytes
        cap_is_bg = (
            capability in review_caps
            or (capability in IMAGE_LORA_PACK_CAPS and has_base_caps and bool(plan_row.get("needs_download")))
        )
        if cap_is_bg and downloads.get(capability, {}).get("attempt_id"):
            continue
        catalog_file = plan_row["_catalog_file"]
        if capability == "h3":
            if plan_row["components"]:
                plans_needed.append(("h3", plan_row["components"], catalog_file, False))
        elif capability in {"image", *MOSS_ALL_CAPS}:
            if plan_row["_capability_components"]:
                plans_needed.append((capability, plan_row["_capability_components"], catalog_file, False))
            closure_cids = plan_row["_closure_components"]
            if closure_cids and not downloads.get("runtime", {}).get("done"):
                from shine.comfyops import deployment as _dep
                from shine.comfyops.setup_summary import _verified_components

                with factory() as db:
                    default_cat = _dep.load_default_catalog()
                    verified_rt = _verified_components(
                        db, settings, default_cat, closure_cids
                    )["verified"]
                missing_rt = sorted(cid for cid in closure_cids if cid not in verified_rt)
                if missing_rt:
                    plans_needed.append(("runtime", missing_rt, "h3-ref2va-windows-x64", False))
        else:
            if plan_row["_capability_components"]:
                plans_needed.append((capability, plan_row["_capability_components"], catalog_file, cap_is_bg))
    if not plans_needed:
        return {"status": "DONE", "detail": "固定清单的文件都已在本机，无需下载。"}

    from shine.api_setup import InstallPlanRequest, install_plan
    from shine.comfyops.instances import approve_lifecycle_plan
    from shine.comfyops.local import queue_install_attempt
    from shine.comfyops.models import InstallationPlan
    from shine.comfyops.storage import disk_info
    from shine.services import add_audit

    guard = _claim_guard_for(task)
    for capability, components, catalog_file, cap_is_bg in sorted(
        plans_needed, key=lambda row: row[0] in IMAGE_LORA_PACK_CAPS
    ):
        # create_install_plan 自己提交建计划；批准与审计必须显式提交，
        # 否则会话关闭即回滚，queue_install_attempt 读到的仍是 AWAITING_APPROVAL。
        with factory() as db:
            _assert_claim_in_tx(db, task)
            free = disk_info(settings.data_dir).get("free_bytes", 0)
            body = InstallPlanRequest(
                catalog=catalog_file,
                components=components[:14], project_id=task.get("project_id"),
                disk_free=int(free),
                variant_id=request.get("variant_id") if capability == "h3" else None,
                candidate_download_acknowledged=capability == "h3",
            )
            try:
                plan_view = install_plan(body=body, settings=settings, db=db)
            except ClaimLostError:
                raise
            except Exception as exc:  # noqa: BLE001 - admission refusal is the answer
                db.rollback()
                if cap_is_bg:
                    # 可选审片的下载被拒绝（如硬件门槛）只记录，不卡生产链。
                    downloads[capability] = {"review_state": "failed",
                                             "error_code": _code_of(exc),
                                             "background": True}
                    continue
                return {"status": "FAILED", "code": _code_of(exc),
                        "detail": f"{capability} 的安装计划被拒绝：{_message_of(exc)}"}
            plan_id = plan_view["plan_id"]
            db.execute(text("BEGIN IMMEDIATE"))
            _assert_claim_in_tx(db, task)
            row = db.get(InstallationPlan, plan_id)
            approve_lifecycle_plan(db, row, actor="worker:setup",
                                   evidence=f"setup-preparation:{task.get('task_id')}")
            add_audit(db, "worker:setup", "SETUP_PREPARATION_DOWNLOAD_APPROVED",
                      "installation_plan", plan_id,
                      {"task_id": task.get("task_id"), "capability": capability},
                      project_id=task.get("project_id"))
            db.commit()
            digest = row.sha256
        q_extra = {"claim_guard": guard} if _accepts_kwarg(queue_install_attempt, "claim_guard") else {}
        attempt_id, _reused = queue_install_attempt(
            factory, settings, plan_id, digest, "worker:setup", "LOCAL_ISOLATED", **q_extra)
        downloads[capability] = {"attempt_id": attempt_id, "plan_id": plan_id, "background": cap_is_bg}
    production_queued = [row[0] for row in plans_needed if not row[3]]
    if production_queued:
        return {"status": "PENDING",
                "detail": f"已排队安装：{'、'.join(production_queued)}（关闭页面也会继续）。"}
    return {"status": "DONE",
            "detail": "生产所需文件已就绪；所选可选权重沿用安装记录在后台继续。"}


def _step_image_samples(factory, settings, task) -> dict[str, Any]:
    """Queue the three real T2I family samples at machine level, then wait for results.

    Machine-level setup no longer skips small samples when no project exists yet:
    samples are queued through the asset-center validation ledger under the
    shared GPU lease, so ``render_verified_families`` is already satisfied before
    the user creates their first project and enters Stage 4.
    """
    from shine.comfyops.image_edit_validation import queue_image_t2i_validation, t2i_validation_state
    from shine.materialprep import runtime as image_runtime

    result = task.get("result") or {}
    sample_tasks = result.get("image_sample_tasks")
    if sample_tasks is None:
        with factory() as db:
            report = image_runtime.readiness(db, settings, object_info=None)
            fingerprint = str(report.get("fingerprint") or "")
            verified = image_runtime.render_verified_families(db, fingerprint) if fingerprint else {}
        if all(family in verified for family in image_runtime.FAMILIES):
            return {"status": "DONE", "detail": "三类真实出图小样（人物/场景/道具）在当前运行指纹下已验证通过。"}
        _assert_claim(factory, task)
        try:
            sample_tasks = queue_image_t2i_validation(
                factory, settings, task_id=str(task.get("task_id") or "")
            )
        except ClaimLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - a named refusal is the answer
            return {"status": "FAILED", "code": _code_of(exc),
                    "detail": "三类真实出图小样未能排队：" + _message_of(exc)}
        if not sample_tasks:
            return {"status": "DONE", "detail": "三类真实出图小样（人物/场景/道具）均已真实验证通过。"}
        result["image_sample_tasks"] = sample_tasks
        task["result"] = result
        return {"status": "PENDING", "detail": f"三类真实出图小样已排队（{'、'.join(sample_tasks.keys())}）。"}
    with factory() as db:
        state = t2i_validation_state(db, settings, sample_tasks)
    failed = [k for k, v in state.items() if v == "FAILED"]
    running = [k for k, v in state.items() if v not in {"READY", "FAILED"}]
    if running:
        return {"status": "PENDING",
                "detail": "三类真实出图小样进行中：" + "、".join(f"{k}:{v}" for k, v in state.items())}
    if failed:
        return {"status": "FAILED", "code": "IMAGE_SAMPLES_FAILED",
                "detail": f"出图小样未完成（未通过：{'、'.join(failed)}）。渲染器或节点合同需要在基础配置里核对。"}
    return {"status": "DONE", "detail": "三类真实出图小样（人物/场景/道具）均已真实验证通过。"}


def _step_image_edit_samples(factory, settings, task) -> dict[str, Any]:
    """Verify I2I and INPAINT through the same unified preparation.

    The asset center consumes these validation tasks directly, so the basic
    config is the single place that verifies every image mode. A mode that
    cannot render is named; it never blocks the T2I capability or H3.
    """
    from shine.comfyops.image_edit_validation import edit_validation_state, queue_image_edit_validation

    result = task.get("result") or {}
    edit_tasks = result.get("image_edit_validation")
    if edit_tasks is None:
        _assert_claim(factory, task)
        try:
            edit_tasks = queue_image_edit_validation(factory, settings, actor="worker:setup")
        except ClaimLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - a named refusal is the answer
            return {"status": "FAILED", "code": _code_of(exc),
                    "detail": "图生图/局部改图验证未能排队：" + _message_of(exc)}
        if not edit_tasks:
            return {
                "status": "DONE",
                "detail": "出图 5 种模式均已真实验证（I2I、INPAINT、MULTIREF、WARDROBE、RGBA），素材中心可直接使用。",
            }
        result["image_edit_validation"] = edit_tasks
        task["result"] = result
        return {"status": "PENDING", "detail": "图生图/局部改图/多图合成/人物穿戴/透明背景验证样例已排队。"}
    with factory() as db:
        state = edit_validation_state(db, settings, edit_tasks)
    ready = [k for k, v in state.items() if v == "READY"]
    failed = [k for k, v in state.items() if v == "FAILED"]
    running = [k for k, v in state.items() if v not in {"READY", "FAILED"}]
    if running:
        return {"status": "PENDING",
                "detail": "出图各模式验证进行中：" + "、".join(f"{k}:{v}" for k, v in state.items())}
    # Every mode reached a terminal state. The preparation completes; each mode's
    # real capability state lives in the asset-center ledger. A mode that could
    # not render is named so the person can retry it alone — it never blocks the
    # modes that did verify.
    if not failed:
        return {"status": "DONE",
                "detail": f"出图 {len(ready)} 种模式均已真实验证（{'、'.join(ready)}），素材中心可直接使用。"}
    return {"status": "DONE",
            "detail": f"已验证：{'、'.join(ready) or '无'}；未通过：{'、'.join(failed)}（可在素材中心单独重试）。"}


def _step_relayvsr(factory, settings, task) -> dict[str, Any]:
    from fastapi import HTTPException

    from shine.comfyops.relay_core import prepare_runtime
    from shine.comfyops.runtime_configuration import RuntimeConfigurationBusy
    from shine.comfyops.setup_reconcile import reconcile_installation
    from shine.comfyops.setup_summary import relayvsr_machine_readiness, resolve_installation

    request = task["request"]
    path = (task.get("target") or {}).get("root") or request.get("installation_path")
    with factory() as db:
        selected = resolve_installation(db, settings, path=path)["selected"] or {}
        report = relayvsr_machine_readiness(db, settings, installation=selected)
    if report["available"]:
        return {"status": "DONE", "detail": "本机 RelayVSR 权重和核心节点已核验。"}
    if not selected.get("instance_id"):
        raise HTTPException(409, {"code": "RELAYVSR_RUNTIME_NOT_CONFIGURED",
                                  "message": "请先确认一套供工作台使用的本机 ComfyUI。"})
    guard = _claim_guard_for(task)
    file_codes = {"RELAYVSR_WEIGHTS_UNVERIFIED", "RELAYVSR_MODEL_FILE_MISSING", "RELAYVSR_VAE_FILE_MISSING"}
    if any(row["code"] in file_codes for row in report["blockers"]):
        with factory() as db:
            result = reconcile_installation(db, settings, path=selected["root"], capability="relayvsr",
                                            actor="worker:setup", claim_guard=guard)
            if result.get("status") == "IN_PROGRESS":
                return {"status": "PENDING", "detail": "正在核验 RelayVSR 权重。"}
        with factory() as db:
            report = relayvsr_machine_readiness(db, settings, installation=selected)
        if any(row["code"] in file_codes for row in report["blockers"]):
            raise HTTPException(409, {"code": "RELAYVSR_WEIGHTS_UNAVAILABLE",
                                      "message": "当前 ComfyUI 模型目录中的 RelayVSR 权重未通过核验。"})
    if not request.get("verify_runtime", True):
        return {"status": "DONE", "detail": "RelayVSR 权重已核验并落位。"}
    if not report["available"]:
        try:
            prepare_runtime(factory, settings, instance_id=selected["instance_id"], claim_guard=guard)
        except RuntimeConfigurationBusy as exc:
            return {"status": "PENDING", "code": exc.detail, "detail": exc.wait_message}
        except HTTPException as exc:
            if exc.detail == "GPU_BUSY_RETRY_OR_QUEUE":
                return {"status": "PENDING", "code": exc.detail, "detail": "正在等显卡空闲，随后自动核验 RelayVSR。"}
            raise
    return {"status": "DONE", "detail": "RelayVSR 权重和核心节点已核验，可用于后期超分。"}


def _step_instance(factory, settings, task) -> dict[str, Any]:
    """Drive the instance ladder under the single frozen authorization.

    A machine that already has a usable installation skips the ladder entirely
    (adopted installations are never mutated here). A bare machine gets
    CREATE -> INSTALL_NODE -> BIND_MODELS, one sub-action per tick, each plan
    approved with the preparation task as evidence and executed by the same
    identity-verified executor the API uses. Bytes must be in the verified
    cache before approval, so the 30-minute execute window never burns while
    a download is still running.
    """
    from datetime import datetime as _dt

    from shine.comfyops import deployment, instances
    from shine.comfyops.installer import ControlledDownloader, PackageFile
    from shine.comfyops.models import ComfyInstance, InstallationPlan
    from shine.comfyops.setup_summary import resolve_installation
    from shine.services import add_audit

    request = task.get("request") or {}
    capabilities = request.get("capabilities") or []
    moss_only = not {"h3", "image"}.intersection(capabilities) and bool(MOSS_ALL_CAPS.intersection(capabilities))
    # 实例是本机机器级依赖：空库（还没有作品）也能创建，不必等关联作品。
    project_id = task.get("project_id")
    with factory() as db:
        resolved = resolve_installation(db, settings, path=request.get("installation_path"))
        selected = resolved.get("selected") or {}
        instance = db.get(ComfyInstance, selected["instance_id"]) if selected.get("instance_id") else None
        instance_name = (instance.payload.get("name") if instance is not None else None) or "shine-h3"
    if selected.get("adopted") and selected.get("instance_id") and not moss_only:
        return {"status": "DONE", "detail": "已有可用安装，无需创建实例。"}
    if moss_only and instance is not None and instance.payload.get("managed") and not selected.get("adopted"):
        return {"status": "DONE", "detail": "沿用受管安装，由 MOSS 核验步骤落位所选权重。"}
    if resolved.get("choice_required"):
        return {"status": "FAILED", "code": "INSTALLATION_SELECTION_REQUIRED",
                "detail": "检索发现多套 ComfyUI，请选择本次使用的安装。"}
    guard = _claim_guard_for(task)
    if selected.get("root") and (
        not selected.get("instance_id") or (moss_only and selected.get("adopted"))
    ):
        from shine.comfyops.setup_reconcile import reconcile_installation

        extra = {"claim_guard": guard} if _accepts_kwarg(reconcile_installation, "claim_guard") else {}
        for capability in capabilities:
            if capability not in {"h3", "image", *MOSS_ALL_CAPS}:
                continue
            with factory() as db:
                _assert_claim_in_tx(db, task)
                result = reconcile_installation(
                    db, settings, path=selected["root"], project_id=project_id,
                    capability=capability, adopt=True, port=request.get("port"), actor="worker:setup",
                    variant_id=request.get("variant_id") if capability == "h3" else None,
                    **extra)
            adoption = result.get("adoption") or {}
            if not adoption.get("instance_id"):
                return {"status": "FAILED", "code": adoption.get("code") or "EXISTING_MODEL_FILES_INCOMPLETE",
                        "detail": f"{capability} 安装复用未完成：{adoption.get('code') or adoption.get('status')}"}
        return {"status": "DONE", "detail": "本机已有安装已核验并绑定。"}
    port = int(selected.get("port") or request.get("port") or 8188)
    with factory() as db:
        _assert_claim_in_tx(db, task)
        instance_catalog = deployment.load_default_catalog()
        if "h3" not in capabilities and ("image" in capabilities or moss_only):
            cat_name = (deployment.IMAGE_CAPABILITY_CATALOG if "image" in capabilities
                        else deployment.MOSS_KREA2_CATALOG)
            img_cat = deployment.load_deployment_catalog(cat_name)
            runtime_only = [
                row for row in (instance_catalog.get("components") or [])
                if row.get("kind") in {"source", "wheel"}
            ]
            # MOSS weights share model directories. MOSS_VERIFY places them
            # by filename, whereas the instance ladder binds one package per family.
            img_models = [
                row for row in (img_cat.get("components") or [])
                if not moss_only and row.get("kind") == "model"
            ]
            instance_catalog = {
                "catalog_id": img_cat["catalog_id"],
                "catalog_version": img_cat["catalog_version"],
                "components": [*runtime_only, *img_models],
            }
        plan, action = deployment.next_instance_plan(
            db, settings, instance_catalog, project_id,
            instance_name=instance_name, port=port, mode="local")
    if plan is None:
        return {"status": "DONE", "detail": "实例阶梯已完成。"}
    with factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        _assert_claim_in_tx(db, task)
        row = db.get(InstallationPlan, plan.id)
        if row.status in {"INSTALLING", "NEEDS_REVIEW"}:
            return {"status": "FAILED", "code": "INSTANCE_REQUIRES_RECONCILIATION",
                    "detail": "实例操作中断待对账；请在制作环境里核对后继续，不会盲目重试。"}
        cache = Path(settings.comfyops_dir) / "isolated-packages" / ".cache"
        missing = [f["sha256"] for p in row.payload["packages"]
                   for f in p["spec"]["files"]
                   if not (cache / f["sha256"]).is_file()
                   or not ControlledDownloader.valid(cache / f["sha256"], PackageFile.model_validate(f))]
        if missing:
            return {"status": "PENDING",
                    "detail": f"等待 {len(missing)} 个文件下载完成（关闭页面也会继续）。"}
        try:
            expired = _dt.fromisoformat(row.payload.get("execute_before", "")) <= utcnow()
        except ValueError:
            expired = True
        if row.status == "AWAITING_APPROVAL" or expired:
            instances.approve_lifecycle_plan(
                db, row, actor="worker:setup",
                evidence=f"setup-preparation:{task.get('task_id')}")
            add_audit(db, "worker:setup", "SETUP_PREPARATION_INSTANCE_APPROVED",
                      "installation_plan", row.id,
                      {"task_id": task.get("task_id"), "action": action},
                      project_id=project_id)
        digest = row.sha256
    ex_extra = {"claim_guard": guard} if _accepts_kwarg(instances.execute_operation, "claim_guard") else {}
    instances.execute_operation(factory, settings, plan.id, digest, "worker:setup", **ex_extra)
    return {"status": "PENDING", "detail": f"实例操作 {action} 已执行，继续下一步阶梯。"}


def _step_target(factory, settings, task) -> dict[str, Any]:
    """Resolve the physical installation once and freeze it for every step."""
    from shine.comfyops.models import ComfyInstance
    from shine.comfyops.setup_summary import resolve_installation

    request = task.get("request") or {}
    with factory() as db:
        resolved = resolve_installation(db, settings, path=request.get("installation_path"))
        selected = resolved.get("selected") or {}
        instance_id = selected.get("instance_id")
        if not instance_id:
            return {"status": "FAILED", "code": "MANAGED_INSTANCE_REQUIRED",
                    "detail": "还没有可以使用的 ComfyUI 实例；先完成环境准备（创建或确认安装）。"}
        instance = db.get(ComfyInstance, instance_id)
        if instance is None:
            return {"status": "FAILED", "code": "COMFY_INSTANCE_NOT_FOUND",
                    "detail": "登记里的这套安装已经不在了，请重新检测。"}
        payload = instance.payload if isinstance(instance.payload, dict) else {}
        recorded_port = payload.get("port")
        requested_port = request.get("port")
        if requested_port and recorded_port and int(requested_port) != int(recorded_port):
            return {"status": "FAILED", "code": "INSTANCE_ENDPOINT_MISMATCH",
                    "detail": f"所选安装登记端口为 {recorded_port}，与请求端口 {requested_port} 不一致。"}
        port = requested_port or recorded_port
        task["target"] = {
            "instance_id": instance_id,
            "name": payload.get("name") or "shine-h3",
            "root": payload.get("root"),
            "port": int(port) if port else None,
            "adopted": bool(payload.get("adopted")),
        }
    for capability in sorted(H3_OPTIONAL_RECIPE_CAPABILITIES.intersection(request.get("capabilities") or [])):
        from shine.comfyops.setup_reconcile import reconcile_installation
        from shine.comfyops.setup_summary import CAPABILITY_LABELS, capability_report

        with factory() as db:
            result = reconcile_installation(
                db, settings, path=task["target"]["root"], capability=capability,
                actor="worker:setup", claim_guard=_claim_guard_for(task),
            )
            if result.get("status") == "IN_PROGRESS":
                return {"status": "PENDING", "detail": f"正在核验 {CAPABILITY_LABELS[capability]} 权重。"}
            report = capability_report(db, settings, capability, installation=selected, project_id=None)
        if not report["facts"].get("INSTANCE_BOUND"):
            detail = (report.get("next_step") or {}).get("reason") or report["summary"]
            code = "LMS_FILES_UNVERIFIED" if capability == CAPABILITY_H3_LMS else "PIKA_FILES_UNVERIFIED"
            return {"status": "FAILED", "code": code, "detail": detail}
    return {"status": "DONE",
            "detail": f"使用 {task['target']['root']}（端口 {task['target']['port']}）"}


def _step_recipe(factory, settings, task) -> dict[str, Any]:
    """Write the recipe for exactly the capabilities that were authorized."""
    from shine.comfyops import deployment
    from shine.comfyops.runtime_configuration import RuntimeConfigurationBusy, runtime_report
    from shine.comfyops.setup_summary import _runtime_instance_id
    from shine.comfyops.variants import default_variant_id

    target = task.get("target") or {}
    request = task.get("request") or {}
    capabilities = request.get("capabilities") or []
    if not target.get("instance_id"):
        return {"status": "FAILED", "code": "TARGET_NOT_RESOLVED", "detail": "还没有确认本机安装。"}
    # Idempotent re-run: an already active and verified contract needs no new
    # recipe. Regenerating would be refused while the owned renderer is running
    # (STOP_OWNED_INSTANCE_BEFORE_CONFIGURATION), turning a ready machine into a
    # false failure. Keep the valid recipe and move on.
    # R5 B2：「沿用」必须真的是同一套合同——同一实例、同一端点、同一变体。
    # 端口迁移或变体切换后静默沿用旧配方，会让整备链永远修不好端点/方案。
    with factory() as db:
        report = runtime_report(db, settings)
        active_instance = _runtime_instance_id(db)
        active_row = db.get(AppSetting, "deployment-runtime-active")
        active_value = active_row.value if active_row is not None and isinstance(active_row.value, dict) else {}
    active_port = None
    try:
        active_port = int(str((active_value.get("identity") or {}).get("comfyui_base_url") or "").rsplit(":", 1)[-1])
    except ValueError:
        active_port = None
    active_variant = active_value.get("variant_id")  # 旧记录无此字段 = 默认基线
    requested_variant = request.get("variant_id")
    variant_matches = (
        "h3" not in capabilities
        or requested_variant == active_variant
        or (requested_variant in {None, default_variant_id()}
            and active_variant in {None, default_variant_id()})
    )
    same_active_endpoint = (
        report.get("status") == "ACTIVE"
        and active_instance == target["instance_id"]
        and active_port is not None and target.get("port")
        and active_port == int(target["port"])
    )
    if same_active_endpoint and (
        (report.get("services_verified") and variant_matches)
        or "h3" not in capabilities
    ):
        # Ensure CANDIDATE_KEY stays aligned with the active machine recipe so
        # a new project's VALIDATE step never trips GENERATE_RUNTIME_CONFIGURATION_FIRST.
        if "h3" in capabilities:
            cand = report.get("candidate") or {}
            active_id = active_value.get("identity") or {}
            if cand.get("recipe_sha256") != active_id.get("recipe_sha256") and active_id:
                with factory.begin() as db:
                    from shine.comfyops.managed_recipe import recipe_path
                    from shine.comfyops.runtime_configuration import record_candidate

                    try:
                        record_candidate(db, settings, task.get("project_id"), recipe_path(settings),
                                         variant_id=request.get("variant_id"))
                    except Exception:  # noqa: BLE001 - best-effort sync only
                        pass
        _align_existing_image_binding(factory, settings, task)
        return {"status": "DONE", "detail": "运行合同已激活，沿用现有配置，无需重新生成。"}
    if "h3" not in capabilities:
        from shine.comfyops.image_renderer import image_recipe_state

        existing_recipe = image_recipe_state(settings)
        if (
            existing_recipe.get("state") == "READY"
            and existing_recipe.get("instance_id") == target["instance_id"]
            and (
                not target.get("port")
                or not existing_recipe.get("port")
                or int(existing_recipe["port"]) == int(target["port"])
            )
        ):
            _align_existing_image_binding(factory, settings, task)
            return {"status": "DONE", "detail": "已复用当前 ComfyUI 运行配置，无需重复生成。"}
    # Both capabilities share one physical recipe. H3 owns it when requested,
    # and the image binding consumes that exact recipe instead of rewriting it.
    capability = next((cap for cap in ("h3", "image", *moss_krea2.SETUP_VARIANT_PARAMS) if cap in capabilities), "")
    if not capability:
        return {"status": "SKIPPED", "detail": "这次没有需要生成运行配置的能力。"}
    guard = _claim_guard_for(task)
    gen_extra = {"claim_guard": guard} if _accepts_kwarg(deployment.generate_configuration, "claim_guard") else {}
    try:
        with factory() as db:
            _assert_claim_in_tx(db, task)
            result = deployment.generate_configuration(
                db, settings, task.get("project_id"), instance_name=target.get("name") or "shine-h3",
                port=int(target.get("port") or 8188), capability=capability,
                variant_id=request.get("variant_id") if capability == "h3" else None,
                instance_id=target["instance_id"], **gen_extra)
    except RuntimeConfigurationBusy as exc:
        return {"status": "PENDING", "code": exc.detail, "detail": exc.wait_message}
    task.setdefault("result", {})["recipe_sha256"] = result.get("recipe_sha256")
    _align_existing_image_binding(factory, settings, task)
    return {"status": "DONE", "detail": "共用渲染器运行配置已生成。"}


def _align_existing_image_binding(factory, settings, task) -> None:
    """Keep an already-bound image runtime on this installation aligned with its shared recipe."""
    from shine.materialprep import runtime as image_runtime

    target_id = str((task.get("target") or {}).get("instance_id") or "")
    if not target_id:
        return
    current = image_runtime.load_config(settings)
    if current.instance_id and current.instance_id == target_id:
        _step_image_bind(factory, settings, task)


def _step_image_bind(factory, settings, task) -> dict[str, Any]:
    """Point the image runtime at the recipe this task just wrote."""
    from shine.comfyops.image_renderer import image_recipe_state
    from shine.materialprep import runtime

    target = task.get("target") or {}
    recipe = image_recipe_state(settings)
    if recipe["state"] != "READY":
        return {"status": "FAILED", "code": "IMAGE_RENDERER_RECIPE_MISSING",
                "detail": "运行配置还没有生成，出图绑定暂时不能对齐。"}
    if recipe.get("instance_id") != target.get("instance_id"):
        return {"status": "FAILED", "code": "RUNTIME_INSTANCE_MISMATCH",
                "detail": "运行配置指向另一套安装；不会把出图绑定改到它上面。"}
    port = int(recipe.get("port") or target.get("port") or 0)
    root = Path(str(target.get("root") or ""))
    if not root.is_dir():
        return {"status": "FAILED", "code": "INSTANCE_ROOT_MISSING", "detail": "安装目录读不到。"}
    current = runtime.load_config(settings)
    base_url = f"http://127.0.0.1:{port}"
    model_root = str(root / "models")
    if (current.instance_id == target["instance_id"] and current.base_url == base_url
            and current.model_root == model_root and current.recipe_sha256 == recipe.get("recipe_sha256")):
        return {"status": "DONE", "detail": "出图运行时已经指向这套安装，无需改动。"}
    config = runtime.ImageRuntimeConfig(
        config_revision=current.config_revision + 1,
        instance_id=str(target["instance_id"]),
        base_url=base_url,
        installation_id=str(target["instance_id"]),
        port=port or None,
        recipe_sha256=recipe.get("recipe_sha256") or "",
        model_root=model_root,
        graph_sha256=current.graph_sha256,
        parameter_map=current.parameter_map,
        model_files=current.model_files or [dict(entry) for entry in runtime.qwen_workflow.MODEL_FILES],
        verified_files=current.verified_files,
        bound_at=utcnow().isoformat(),
    )
    _assert_claim(factory, task)
    runtime.save_config(settings, config)
    return {"status": "DONE", "detail": f"出图运行时已对齐到端口 {port}"}


def _step_profiles(factory, settings, task) -> dict[str, Any]:
    # Still dispatched for a task persisted before P1.
    return {"status": "SKIPPED", "detail": "逐镜执行图由内置 Ref2VA 工作流定义自动编译。"}


def _step_validate(factory, settings, task) -> dict[str, Any]:
    from shine.comfyops.runtime_configuration import (
        RuntimeConfigurationBusy,
        require_idle_configuration,
        runtime_report,
    )
    from shine.comfyops.setup_summary import sealed_optional_capabilities

    requested_recipes = H3_OPTIONAL_RECIPE_CAPABILITIES.intersection(
        task.get("request", {}).get("capabilities") or []
    )
    with factory() as db:
        _assert_claim_in_tx(db, task)
        report = runtime_report(db, settings)
        if report.get("status") == "ACTIVE" and report.get("services_verified"):
            optional = (sealed_optional_capabilities(db, settings) or {}) if requested_recipes else {}
            if all((optional.get(key) or {}).get("available") for key in requested_recipes):
                return {"status": "DONE", "detail": "本机 Ref2VA 运行合同已核验，无需重复启动。"}
        try:
            require_idle_configuration(db)
        except RuntimeConfigurationBusy as exc:
            return {"status": "PENDING", "code": exc.detail, "detail": exc.wait_message}
    candidate = report.get("candidate") or {}
    if not candidate.get("recipe_sha256"):
        return {"status": "FAILED", "code": "GENERATE_RUNTIME_CONFIGURATION_FIRST",
                "detail": "还没有生成这部作品的运行配置。"}
    # Service validation needs the Worker offline, but this task runs *inside*
    # the Worker. Wait if an optional LoRA background thread is actively writing
    # in this Worker so stopping the Worker never strands a 300s target lease.
    from shine.comfyops.installation_worker import has_active_background_install

    if has_active_background_install():
        return {
            "status": "PENDING",
            "code": "BACKGROUND_INSTALL_IN_PROGRESS",
            "detail": "等待后台可选包完成当前落盘后再核对运行合同。",
        }
    delegation = {
        "task_id": task.get("task_id"),
        "claim_token": task.get("claim_token"),
        "recipe_sha256": (task.get("result") or {}).get("recipe_sha256") or candidate.get("recipe_sha256"),
        "project_id": task.get("project_id"),
    }
    import inspect as _inspect
    sig = _inspect.signature(_delegate_supervisor_validation)
    delegated = (_delegate_supervisor_validation(settings, delegation)
                 if len(sig.parameters) >= 2 else _delegate_supervisor_validation(settings))
    if delegated.get("status") == "VALIDATING":
        task["validation_delegation"] = {
            "claim_token": delegation["claim_token"],
            "recipe_sha256": delegation["recipe_sha256"],
            "expires_at": (utcnow() + timedelta(seconds=600)).isoformat(),
        }
        return {"status": "PENDING",
                "detail": "已委托后台核验：会短暂停止 Worker、核对真实节点并激活，然后自动恢复 Worker。"}
    if delegated.get("status") == "IN_PROGRESS":
        return {"status": "PENDING", "detail": "后台核验正在进行，等待其完成。"}
    return {"status": "FAILED", "code": delegated.get("code") or "SUPERVISOR_UNAVAILABLE",
            "detail": delegated.get("detail") or "无法联系监督进程执行服务核验。"}


def _delegate_supervisor_validation(settings, delegation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Ask the resident supervisor to validate while the Worker is stopped."""
    import json as _json

    import httpx

    record = Path(settings.data_dir) / "run" / "supervisor.json"
    try:
        info = _json.loads(record.read_text(encoding="utf-8"))
        port = int(info["port"])
    except (OSError, ValueError, KeyError):
        return {"status": "FAILED", "code": "SUPERVISOR_NOT_RECORDED",
                "detail": "没有监督进程记录；请用启动器启动一次工作台后再整备。"}
    try:
        # Loopback only; never inherit the host proxy for a local call.
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.post(
                f"http://127.0.0.1:{port}/validate-services",
                headers={"x-shine-local-action": "1"},
                **({"json": delegation} if delegation else {}))
        if response.status_code == 202:
            return {"status": "VALIDATING"}
        if response.status_code == 409:
            body = response.json()
            if body.get("code") == "VALIDATION_IN_PROGRESS":
                return {"status": "IN_PROGRESS"}
            return {"status": "FAILED", "code": body.get("code") or "SUPERVISOR_REFUSED",
                    "detail": str(body.get("detail") or body)}
        return {"status": "FAILED", "code": "SUPERVISOR_REFUSED",
                "detail": f"监督进程返回 {response.status_code}。"}
    except Exception as exc:  # noqa: BLE001 - an unreachable supervisor is named
        return {"status": "FAILED", "code": "SUPERVISOR_UNREACHABLE",
                "detail": f"无法联系监督进程：{type(exc).__name__}。"}


def _step_image_verify(factory, settings, task) -> dict[str, Any]:
    """Prove the image graph against a live renderer, through the same start door.

    Three physical facts, one verdict: the user's own live ComfyUI on an
    adopted installation is reused read-only (never started, never stopped);
    a managed renderer already running is probed in place; otherwise the
    managed renderer is started once, probed and released.  The verification
    is persisted as durable graph evidence, so the setup card keeps reading
    "verified" after the renderer stops.  A busy GPU is a named wait, not a
    failure; a renderer that cannot be stopped keeps its lease for
    reconciliation - this step never claims it stopped.
    """
    from shine.comfy.client import ComfyUIClient
    from shine.comfyops.image_renderer import (
        image_renderer_state,
        start_image_renderer,
        stop_image_renderer,
    )
    from shine.materialprep import runtime as image_runtime

    target = task.get("target") or {}
    instance_id = str(target.get("instance_id") or "")
    if not instance_id:
        return {"status": "SKIPPED", "detail": "没有可用的实例。"}
    with factory() as db:
        state = image_renderer_state(db, settings, instance_id)
    already_running = state.get("state") == "RUNNING"
    if already_running:
        started = {"base_url": f"http://127.0.0.1:{state.get('port')}",
                   "port": state.get("port"), "reused": True}
    else:
        try:
            started = start_image_renderer(factory, settings, instance_id=instance_id, actor="worker:setup")
        except Exception as exc:  # noqa: BLE001 - the named code is the answer
            code = _code_of(exc)
            if code in {"IMAGE_RENDERER_GPU_LEASE_ACTIVE", "IMAGE_RENDERER_INSTALLATION_BUSY_H3",
                        "IMAGE_RENDERER_INSTALLATION_UNCERTAIN", "IMAGE_RENDERER_START_IN_PROGRESS"}:
                return {"status": "PENDING", "code": code,
                        "detail": "等待本机 GPU 空闲后自动继续核对出图节点。"}
            return {"status": "FAILED", "code": code,
                    "detail": "出图渲染器没能启动：" + _message_of(exc)}
    try:
        object_info = ComfyUIClient(started["base_url"], max_retries=0, trust_env=False).object_info()
        graph_report = image_runtime.verify_graph_against_object_info(object_info)
    except Exception as exc:  # noqa: BLE001 - an unreadable renderer is named
        return {"status": "FAILED", "code": _code_of(exc),
                "detail": "读不到渲染器的节点声明：" + _message_of(exc)}
    with factory() as db:
        config = image_runtime.load_config(settings)
        if config.instance_id == instance_id:
            image_runtime.record_graph_verification(
                db, settings, config, graph_report,
                source="adopted_live" if started.get("adopted_live") else "managed_startup")
    if not graph_report["complete"]:
        return {"status": "FAILED", "code": "IMAGE_GRAPH_NOT_VERIFIED",
                "detail": "本机缺少出图工作流需要的节点或输入。"}
    if started.get("adopted_live"):
        return {"status": "DONE",
                "detail": f"出图节点已在你自己的 ComfyUI 上核对（端口 {started.get('port')}，"
                          "只读复用，不启动不停止）。"}
    if already_running:
        return {"status": "DONE", "detail": "出图渲染器已在运行，节点已核对。"}
    try:
        stop_image_renderer(factory, settings, instance_id=instance_id, actor="worker:setup")
    except Exception:  # noqa: BLE001 - an unstopped renderer keeps its lease for reconciliation
        return {"status": "FAILED", "code": "IMAGE_RENDERER_STOP_UNCONFIRMED",
                "detail": "出图节点已核验，但渲染器没有确认停止；GPU 会在下次释放时处理。"}
    return {"status": "DONE",
            "detail": f"出图节点已核对（端口 {started.get('port')}），渲染器已释放显存。"}


def _step_moss_verify(factory, settings, task) -> dict[str, Any]:
    """Place verified MOSS + Krea 2 weights (and selected optional variants), then probe live native nodes."""
    from shine.comfy.client import ComfyUIClient
    from shine.comfyops import deployment
    from shine.comfyops.image_renderer import (
        image_renderer_state,
        start_image_renderer,
        stop_image_renderer,
    )
    from shine.comfyops.setup_reconcile import _place_moss_served, reconcile_installation
    from shine.materialprep import runtime as image_runtime

    request = task.get("request") or {}
    requested_moss = [c for c in (request.get("capabilities") or []) if c in MOSS_ALL_CAPS] or ["moss_krea2"]
    target = task.get("target") or {}
    instance_id = str(target.get("instance_id") or "")
    root = str(target.get("root") or "")
    if not instance_id:
        return {"status": "SKIPPED", "detail": "没有可用的实例。"}
    if root:
        catalog = deployment.load_deployment_catalog(deployment.MOSS_KREA2_CATALOG)
        for cap in requested_moss:
            with factory() as db:
                _assert_claim_in_tx(db, task)
                placed = _place_moss_served(
                    db, settings, catalog, Path(root) / "models",
                    actor="worker:setup", capability=cap,
                )
            if placed:
                with factory() as db:
                    _assert_claim_in_tx(db, task)
                    reconcile_installation(
                        db, settings, path=root, project_id=task.get("project_id"),
                        capability=cap, adopt=False, actor="worker:setup",
                        claim_guard=_claim_guard_for(task),
                    )
    with factory() as db:
        state = image_renderer_state(db, settings, instance_id)
    already_running = state.get("state") == "RUNNING"
    if already_running:
        started = {"base_url": f"http://127.0.0.1:{state.get('port')}",
                   "port": state.get("port"), "reused": True}
    else:
        try:
            started = start_image_renderer(factory, settings, instance_id=instance_id, actor="worker:setup")
        except Exception as exc:  # noqa: BLE001 - the named code is the answer
            code = _code_of(exc)
            if code in {"IMAGE_RENDERER_GPU_LEASE_ACTIVE", "IMAGE_RENDERER_INSTALLATION_BUSY_H3",
                        "IMAGE_RENDERER_INSTALLATION_UNCERTAIN", "IMAGE_RENDERER_START_IN_PROGRESS"}:
                return {"status": "PENDING", "code": code,
                        "detail": "等待本机 GPU 空闲后自动继续核对 MOSS + Krea 2 原生节点。"}
            return {"status": "FAILED", "code": code,
                    "detail": "出图渲染器没能启动：" + _message_of(exc)}
    all_blockers: list[dict[str, Any]] = []
    checked = True
    stop_failed = False
    try:
        object_info = ComfyUIClient(started["base_url"], max_retries=0, trust_env=False).object_info()
        with factory() as db:
            _assert_claim_in_tx(db, task)
            config = image_runtime.load_config(settings)
            for cap in requested_moss:
                reports = image_runtime.moss_runtime_evidence(
                    db, settings, config, params=moss_krea2.SETUP_VARIANT_PARAMS[cap], object_info=object_info,
                )
                required_reports = [reports["T2I"]]
                if cap == "moss_krea2":
                    required_reports.append(reports["I2I"])
                for report in required_reports:
                    if report["layer"] != image_runtime.LAYER_GRAPH_VERIFIED:
                        checked = False
                        all_blockers.extend(report.get("blockers") or [])
            db.commit()
    except ClaimLostError:
        raise
    except Exception as exc:  # noqa: BLE001 - the named refusal is evidence
        checked = False
        all_blockers.append({"code": _code_of(exc), "filename": _message_of(exc)})
    finally:
        if not already_running and not started.get("adopted_live"):
            try:
                stop_image_renderer(factory, settings, instance_id=instance_id, actor="worker:setup")
            except Exception:  # noqa: BLE001 - an unstopped renderer keeps its lease for reconciliation
                stop_failed = True
                logger.warning("moss_verification_renderer_stop_unconfirmed instance_id=%s", instance_id)
    if stop_failed:
        return {"status": "FAILED", "code": "IMAGE_RENDERER_STOP_UNCONFIRMED",
                "detail": "未能确认 MOSS 核验渲染器已停止，显卡租约待核对。"}
    if not checked:
        first_code = (all_blockers[0] or {}).get("code") if all_blockers else None
        code = str(first_code or "IMAGE_GRAPH_NOT_VERIFIED")
        missing = [str(row.get("filename") or row.get("code") or "") for row in all_blockers if isinstance(row, dict)]
        return {"status": "FAILED", "code": code,
                "detail": "MOSS + Krea 2 权重或原生节点未通过核对：" + ("、".join(missing) or code)}
    if started.get("adopted_live"):
        return {"status": "DONE",
                "detail": f"MOSS + Krea 2 原生节点已在你自己的 ComfyUI 上核对（端口 {started.get('port')}）。"}
    if already_running:
        return {"status": "DONE", "detail": "出图渲染器已在运行，MOSS + Krea 2 原生节点已核对。"}
    return {"status": "DONE",
            "detail": f"MOSS + Krea 2 原生节点已核对（端口 {started.get('port')}），渲染器已释放显存。"}


def _step_moss_samples(factory, settings, task) -> dict[str, Any]:
    """Queue and wait for MOSS + Krea 2 variant samples."""
    from shine.comfyops.image_edit_validation import moss_validation_state, queue_moss_validation
    from shine.comfyops.setup_summary import CAPABILITY_LABELS

    request = task.get("request") or {}
    requested_moss = [c for c in (request.get("capabilities") or []) if c in MOSS_ALL_CAPS] or ["moss_krea2"]
    result = task.get("result") or {}
    sample_tasks_by_cap = result.get("moss_sample_tasks_by_cap")
    if sample_tasks_by_cap is None and isinstance(result.get("moss_sample_tasks"), dict):
        sample_tasks_by_cap = {"moss_krea2": result["moss_sample_tasks"]}
    if sample_tasks_by_cap is None:
        _assert_claim(factory, task)
        sample_tasks_by_cap = {}
        try:
            for cap in requested_moss:
                queued = queue_moss_validation(
                    factory,
                    settings,
                    task_id=str(task.get("task_id") or ""),
                    engine_params=moss_krea2.SETUP_VARIANT_PARAMS[cap],
                    include_refine=cap == "moss_krea2",
                )
                if queued:
                    sample_tasks_by_cap[cap] = queued
        except ClaimLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - a named refusal is the answer
            return {"status": "FAILED", "code": _code_of(exc),
                    "detail": "MOSS + Krea 2 验证小样未能排队：" + _message_of(exc)}
        if not sample_tasks_by_cap:
            return {"status": "DONE", "detail": "所选 MOSS + Krea 2 能力验证小样均已通过。"}
        result["moss_sample_tasks_by_cap"] = sample_tasks_by_cap
        task["result"] = result
        summary_keys = [f"{cap}:{k}" for cap, tdict in sample_tasks_by_cap.items() for k in tdict]
        return {"status": "PENDING", "detail": f"MOSS + Krea 2 验证小样已排队（{'、'.join(summary_keys)}）。"}
    failed: list[str] = []
    running: list[str] = []
    status_notes: list[str] = []
    with factory() as db:
        for cap, tasks in sample_tasks_by_cap.items():
            params = moss_krea2.SETUP_VARIANT_PARAMS[cap]
            label = CAPABILITY_LABELS[cap]
            state = moss_validation_state(db, settings, tasks, engine_params=params)
            for k, v in state.items():
                status_notes.append(f"{label}/{k}:{v}")
                if v == "FAILED":
                    failed.append(f"{label}/{k}")
                elif v != "READY":
                    running.append(f"{label}/{k}")
    if running:
        return {"status": "PENDING",
                "detail": "MOSS + Krea 2 验证小样进行中：" + "、".join(status_notes)}
    if failed:
        return {"status": "FAILED", "code": "MOSS_SAMPLES_FAILED",
                "detail": f"MOSS + Krea 2 验证小样未通过（{'、'.join(failed)}），请在基础配置核对渲染器与权重。"}
    return {"status": "DONE", "detail": "所选 MOSS + Krea 2 能力验证小样均已通过。"}
