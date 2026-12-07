"""Resident loopback supervisor: the work stack's lifecycle owner.

The web page is served by the API it would restart, so a dead backend cannot be
revived through any API call. This small resident process, started by the
launcher and recorded OUTSIDE ``run/processes.json`` (so ``stop_shine.py`` never
kills it mid-restart), owns the stack's lifecycle actions:

* ``POST /restart-stack`` — identity-verified stop + idempotent start (unchanged);
* ``POST /presence`` — the page reports it is open; a closed tab stops pinging;
* ``GET /lifecycle`` — presence, policy and last stop, for the page to display;
* ``POST /stop-stack`` — explicit exit: stop the stack and release the backends;
* ``POST /stop-worker`` / ``POST /start-worker`` — worker-level control so service
  re-validation can reach its "API alive, Worker stopped" precondition;
* a watchdog that auto-stops the stack once the page has been closed and the
  machine is idle past a grace period. Live production is never interrupted:
  while work exists the watchdog waits, and a stack that never saw a page
  (headless / script usage) is never auto-stopped.

Safety contract:
  * binds 127.0.0.1 only; a cross-site ``Origin`` is refused, so a remote page
    cannot trigger any action (the local-action marker alone is not enough);
  * every mutating endpoint requires the same-origin ``x-shine-local-action``
    marker used by the rest of the personal-desktop workbench;
  * explicit stop/worker-stop halt the recorded Workers and owned renderers;
    unknown submissions keep their identities for reconciliation. Restart and
    unattended idle shutdown still wait for the existing idle verdict;
  * stop and start reuse the identity-verified ``stop_shine.py`` and the
    idempotent ``start_shine.ps1``; no PID-only kill is introduced here;
  * a full stop also finishes this supervisor (same venv, same site-packages),
    through ``stop_shine.py``'s verified stop; stops this process initiates
    carry ``SHINE_STOP_KEEP_SUPERVISOR=1`` so a restart never kills itself.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PORT = 8790
DEFAULT_IDLE_SHUTDOWN_MINUTES = 5


def _source_identity() -> dict:
    """Which code this supervisor runs — the same fact the launcher records."""
    try:
        from shine.source_identity import source_identity

        return source_identity(REPO_ROOT)
    except Exception:  # noqa: BLE001 - an unreadable identity stays unknown
        return {"kind": "unknown", "digest": "", "display": "unknown"}
WATCHDOG_TICK_SECONDS = 20
RESTART_STALE_AFTER_SECONDS = 900.0
"""A restart that has not reported back for this long is treated as dead.

The page has no other way to clear a stuck restart, so an abandoned attempt
must not keep refusing every later one.
"""

_STATE = {
    "phase": "idle",  # idle | stopping | starting | ready | failed | refused
    "detail": "",
    "started_at": None,
    "finished_at": None,
}
_LOCK = threading.Lock()
_PRESENCE = {"last_seen": None, "ever_seen": False}
_VALIDATE_BUSY = threading.Lock()
_WORKER_HELD_STOP = False
_LAST_STOP: dict | None = None

MANAGED_WORKERS = (
    ("worker", "shine.worker"),
    ("worker-m4", "shine.manual4.worker"),
)


def _loopback_origin(origin: str | None) -> bool:
    if not origin:
        return True  # non-browser caller (curl / tests)
    parsed = urlparse(origin)
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _m4_session_factory(data_dir: Path):
    """Single Manual4 DB opener for supervisor blockers and offline sync."""
    from shine.manual4.storage.db import make_m4_engine, make_m4_session_factory, manual4_database_url

    m4_url = manual4_database_url(data_dir)
    if not os.getenv("SHINE_MANUAL4_DATABASE_URL", "").strip() and not (data_dir / "manual4.sqlite").is_file():
        return None
    engine = make_m4_engine(m4_url)
    return engine, make_m4_session_factory(engine)


def _settings(data_dir: Path):
    from shine.config import Settings
    return Settings(
        data_dir=data_dir,
        database_url=os.getenv("SHINE_DATABASE_URL")
        or f"sqlite:///{(data_dir / 'shine.db').as_posix()}",
    )


def _idle_blocker(data_dir: Path) -> str | None:
    """The product idle gate; returns a named code when live work exists."""
    from shine.comfyops.runtime_configuration import require_idle_configuration
    from shine.db import make_engine, make_session_factory
    from fastapi import HTTPException

    engine = make_engine(_settings(data_dir).database_url)
    factory = make_session_factory(engine)
    try:
        with factory() as db:
            require_idle_configuration(db)
        return None
    except HTTPException as exc:
        return str(exc.detail)
    finally:
        engine.dispose()


def _stack_blockers(data_dir: Path) -> list[str]:
    """Everything that means the stack still has work to do.

    The union of the configuration idle gate (leases / active jobs / live
    series / installing attempts), the media work blockers (jobs / series /
    runs / library tasks), creative script tasks and pending deliveries.
    """
    from sqlalchemy import func, select
    from shine.comfyops.runtime_configuration import require_idle_configuration
    from shine.db import make_engine, make_session_factory
    from shine.media.output_layout import active_work_blockers
    from shine.models import AgentTaskRecord
    from shine.media.delivery_models import DeliveryOrder
    from fastapi import HTTPException

    blockers: list[str] = []
    engine = make_engine(_settings(data_dir).database_url)
    factory = make_session_factory(engine)
    try:
        with factory() as db:
            try:
                require_idle_configuration(db)
            except HTTPException as exc:
                blockers.append(str(exc.detail))
            blockers.extend(active_work_blockers(db))
            from shine.director.creative import SCRIPT_TASK_ROLE_ID
            creative = db.scalar(
                select(func.count(AgentTaskRecord.id)).where(
                    AgentTaskRecord.status.in_(["QUEUED", "RUNNING"]),
                    AgentTaskRecord.role_id.in_([SCRIPT_TASK_ROLE_ID, "creative_brief_authoring"]),
                )) or 0
            if creative:
                blockers.append(f"{creative} 个创意剧本任务待执行或正在生成")
            deliveries = db.scalar(
                select(func.count(DeliveryOrder.id)).where(
                    DeliveryOrder.status.in_(["PENDING", "ASSEMBLING"]))) or 0
            if deliveries:
                blockers.append(f"{deliveries} 个成片交付待装配")
    finally:
        engine.dispose()

    m4_pair = _m4_session_factory(data_dir)
    if m4_pair is not None:
        from shine.manual4.storage.models import M4Job, M4ProductionRun

        m4_engine, m4_factory = m4_pair
        try:
            with m4_factory() as m4_db:
                m4_runs = m4_db.scalar(
                    select(func.count(M4ProductionRun.id)).where(
                        M4ProductionRun.status.in_(["PENDING", "CLAIMED", "RUNNING", "PAUSE_REQUESTED"])
                    )
                ) or 0
                if m4_runs:
                    blockers.append(f"{m4_runs} 个四阶排片批次待执行或正在生成")
                m4_jobs = m4_db.scalar(
                    select(func.count(M4Job.id)).where(
                        M4Job.status.in_(["SUBMITTING", "RUNNING", "QC_PENDING"])
                    )
                ) or 0
                if m4_jobs and not m4_runs:
                    blockers.append(f"{m4_jobs} 个四阶镜头任务正在执行")
        except Exception:  # noqa: BLE001 - optional M4 database may not have tables yet
            pass
        finally:
            m4_engine.dispose()
    return blockers


def auto_stop_decision(*, now: float, last_seen: float | None, ever_seen: bool,
                       minutes: float, stack_running: bool,
                       blockers: list[str]) -> tuple[bool, str]:
    """Pure watchdog decision; kept separate so it is unit-testable."""
    if minutes <= 0:
        return False, "自动退出已关闭"
    if not ever_seen or last_seen is None:
        return False, "页面从未打开（无头/脚本用法不自动退出）"
    if not stack_running:
        return False, "工作栈不在运行"
    if blockers:
        return False, "有活工作：" + "；".join(blockers)
    if now - last_seen < minutes * 60:
        return False, "关页宽限期内"
    return True, "页面已关闭且空闲超过宽限期"


def _run_stop(data_dir: Path, kind: str) -> None:
    global _LAST_STOP, _WORKER_HELD_STOP
    with _LOCK:
        _WORKER_HELD_STOP = True
        _STATE.update(phase="stopping", detail="正在停止工作栈…", started_at=time.time(), finished_at=None)
    try:
        if kind == "manual":
            code, payload = _stop_worker(data_dir)
            if code != 200 and payload.get("code") not in {"STACK_NOT_RUNNING", "WORKER_NOT_RECORDED"}:
                raise RuntimeError(payload.get("detail") or payload.get("code"))
            release_report = _release_backends(data_dir, interrupt=True)
        else:
            release_report = {"refused": []}
        stop = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "stop_shine.py"),
             "--data-dir", str(data_dir)],
            capture_output=True, text=True, timeout=180,
            env={**os.environ, "SHINE_STARTUP_GUARD_HELD": "0",
                 "SHINE_STOP_KEEP_SUPERVISOR": "1"},
        )
        if stop.returncode != 0:
            with _LOCK:
                _LAST_STOP = {"at": time.time(), "kind": kind,
                              "detail": f"停止未完全收尾（exit {stop.returncode}）",
                              "ok": False}
            return
        release = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "release_residual_backends.py"),
             "--data-dir", str(data_dir)],
            capture_output=True, text=True, timeout=300,
        )
        with _LOCK:
            _LAST_STOP = {
                "at": time.time(), "kind": kind,
                "ok": release.returncode == 0 and not release_report["refused"],
                "detail": "后台已停止；在途提交记录保留，重新启动后按原记录对账。"
                if release.returncode == 0 and not release_report["refused"] else
                "工作栈已停止；部分后台归属或外部结果待核对，未强行关闭，不能确认显存全部释放。",
            }
    except Exception as exc:  # noqa: BLE001 - surfaced, never silent
        with _LOCK:
            _LAST_STOP = {"at": time.time(), "kind": kind, "ok": False,
                          "detail": f"停止异常：{exc}"}
    finally:
        with _LOCK:
            _STATE.update(phase="idle" if _LAST_STOP and _LAST_STOP.get("ok") else "failed",
                          finished_at=time.time())


def _release_backends(data_dir: Path, *, interrupt: bool) -> dict:
    """Both pipelines use the existing guarded release and lifecycle executors."""
    from shine.comfyops.renderer_release import release_managed_processes_guarded
    from shine.db import make_engine, make_session_factory

    if not (data_dir / "shine.db").is_file():
        return {"stopped": [], "refused": []}
    engine = make_engine(_settings(data_dir).database_url)
    try:
        return release_managed_processes_guarded(
            make_session_factory(engine), actor="local-user", reason="supervisor:manual_stop",
            interrupt=interrupt,
        )
    finally:
        engine.dispose()


def heal_stopped_workers(data_dir: Path) -> bool:
    """Restart any recorded worker ('worker' or 'worker-m4') that exited unexpectedly.

    Returns True when a heal attempt ran. Respects explicit stack/worker stops
    and ongoing service validation so it never fights operator control.
    """
    with _LOCK:
        if _STATE["phase"] in ("stopping", "starting") or _WORKER_HELD_STOP:
            return False
    if _VALIDATE_BUSY.locked():
        return False
    manifest = _read_manifest(data_dir)
    if not _stack_live(manifest):
        return False
    recorded = _recorded_worker_names(manifest)
    if any(_worker_state(manifest, name) == "stopped" for name in recorded):
        _start_worker(data_dir)
        return True
    return False


def _watchdog(data_dir: Path, minutes: float) -> None:
    while True:
        time.sleep(WATCHDOG_TICK_SECONDS)
        try:
            with _LOCK:
                busy_restart = _STATE["phase"] in ("stopping", "starting")
                presence = dict(_PRESENCE)
            if busy_restart:
                continue
            heal_stopped_workers(data_dir)
            stack_running = _stack_live(_read_manifest(data_dir))
            blockers = _stack_blockers(data_dir) if stack_running else []
            stop, reason = auto_stop_decision(
                now=time.time(), last_seen=presence["last_seen"],
                ever_seen=presence["ever_seen"], minutes=minutes,
                stack_running=stack_running, blockers=blockers)
            if stop:
                _run_stop(data_dir, "auto")
        except Exception:  # noqa: BLE001 - the watchdog must never die
            continue


def _run_restart(data_dir: Path, api_port: int, web_port: int) -> None:
    log_dir = data_dir / "run" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    try:
        with _LOCK:
            _STATE.update(phase="stopping", detail="身份核验停止旧栈…",
                          started_at=time.time(), finished_at=None)
        # The launcher and the stopper must never write into a pipe this
        # process reads: the stack they start inherits the pipe handle and
        # keeps it open for as long as it runs, so reading the pipe would wait
        # for the whole stack - the restart then never reports a result and
        # every later restart is refused as "already in progress".  Their
        # output goes to files, where an inherited handle costs nothing.
        with (log_dir / "restart.stop.log").open("w", encoding="utf-8") as stop_out, \
                (log_dir / "restart.start.log").open("w", encoding="utf-8") as start_out:
            stop = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "stop_shine.py"),
                 "--data-dir", str(data_dir)],
                stdout=stop_out, stderr=subprocess.STDOUT, timeout=180,
                env={**os.environ, "SHINE_STARTUP_GUARD_HELD": "0",
                     "SHINE_STOP_KEEP_SUPERVISOR": "1"},
            )
            if stop.returncode not in (0, 1):
                # 1 = unresolved identities retained for reconciliation; still
                # proceed only when nothing is left running, otherwise surface
                # the refusal.
                with _LOCK:
                    _STATE.update(phase="failed",
                                  detail=f"停止未完全收尾（exit {stop.returncode}），"
                                         f"详见 {log_dir / 'restart.stop.log'}")
                return
            with _LOCK:
                _STATE.update(phase="starting", detail="幂等启动新栈…")
            launcher = REPO_ROOT / "scripts" / "start_shine.ps1"
            start = subprocess.run(
                ["pwsh", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(launcher),
                 "-ApiPort", str(api_port), "-WebPort", str(web_port)],
                stdout=start_out, stderr=subprocess.STDOUT, timeout=600,
                env={**os.environ, "SHINE_DATA_DIR": str(data_dir),
                     # The launcher's residual reconcile must not finish the
                     # supervisor that is driving this very restart.
                     "SHINE_STOP_KEEP_SUPERVISOR": "1"},
            )
        ok = start.returncode == 0
        with _LOCK:
            _STATE.update(
                phase="ready" if ok else "failed",
                detail=("后台已重启。" if ok else
                        f"启动失败（exit {start.returncode}），"
                        f"详见 {log_dir / 'restart.start.log'}"),
                finished_at=time.time(),
            )
    except subprocess.TimeoutExpired:
        with _LOCK:
            _STATE.update(
                phase="failed",
                detail=f"重启超时，详见 {log_dir / 'restart.start.log'}",
                finished_at=time.time(),
            )
    except Exception as exc:  # noqa: BLE001 - surfaced to the page, never silent
        with _LOCK:
            _STATE.update(phase="failed", detail=f"重启异常：{exc}", finished_at=time.time())


def _read_manifest(data_dir: Path) -> dict | None:
    path = data_dir / "run" / "processes.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _stack_live(manifest: dict | None) -> bool:
    """One liveness verdict: the recorded API listener must still be the same process.

    A manifest alone is history. A supervisor whose stack died must withdraw
    its claim on the machine's entry ports instead of advertising them forever.
    """
    from shine.comfyops.installer import process_identity
    if not manifest:
        return False
    entry = next((row for row in manifest.get("processes", []) if row.get("name") == "api"), None)
    if not entry:
        return False
    listener = entry.get("listener_pid")
    birth = next((owner.get("birth") for owner in entry.get("owners", [])
                  if owner.get("pid") == listener), None)
    if not listener or not birth:
        return False
    try:
        return process_identity(listener) == birth
    except (OSError, ValueError):
        return False


def _recorded_worker_names(manifest: dict | None) -> list[str]:
    if not manifest:
        return []
    present = {row.get("name") for row in manifest.get("processes", []) if row.get("name")}
    return [name for name, _mod in MANAGED_WORKERS if name in present]


def _worker_state(manifest: dict | None, worker_name: str = "worker") -> str:
    from shine.comfyops.installer import process_identity
    if not manifest:
        return "absent"
    entry = next((row for row in manifest.get("processes", [])
                  if row.get("name") == worker_name), None)
    if not entry:
        return "absent"
    state = "stopped"
    for owner in entry.get("owners", []):
        try:
            current = process_identity(owner.get("pid"))
        except (OSError, ValueError):
            return "unknown"
        if current is not None and current == owner.get("birth"):
            return "running"
        if current is not None:
            state = "unknown"
    return state


def _stop_worker(data_dir: Path) -> tuple[int, dict]:
    global _WORKER_HELD_STOP
    import stop_shine
    with _LOCK:
        _WORKER_HELD_STOP = True
    guard = stop_shine._acquire_startup_guard(data_dir)
    try:
        manifest = _read_manifest(data_dir)
        if not manifest:
            return 409, {"code": "STACK_NOT_RUNNING"}
        managed_names = {name for name, _mod in MANAGED_WORKERS}
        entries = [row for row in manifest.get("processes", [])
                   if row.get("name") in managed_names]
        if not entries:
            return 409, {"code": "WORKER_NOT_RECORDED"}
        # Use the same identity-verified stop path for all recorded worker entries.
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8", dir=data_dir / "run") as handle:
            json.dump({"processes": entries}, handle)
            temp_path = Path(handle.name)
        try:
            result = stop_shine.stop_manifest(temp_path)
        finally:
            temp_path.unlink(missing_ok=True)
        if result != 0:
            return 409, {"code": "WORKER_STOP_UNRESOLVED",
                         "detail": "Worker 进程身份无法核验，未强行终止；请走对账。"}
        _mark_worker_stopped(data_dir)
    finally:
        stop_shine._release_startup_guard(guard)
    return 200, {"status": "STOPPED",
                 "detail": "Worker 已停止，后台记录已同步为离线，可以继续服务核验。"}


def _mark_worker_stopped(data_dir: Path) -> None:
    """Record the stopped Workers as offline right away.

    The worker process is gone, but its last heartbeat stays inside the
    offline window, so the backend keeps counting it as online for another
    half minute: a service validation retried in that window is refused with
    "stop the Worker first" although it already is.  The record is the
    worker's own state, so the one that stopped it writes it down.
    """
    from sqlalchemy import select

    from shine.db import make_engine, make_session_factory
    from shine.models import WorkerInstance

    engine = make_engine(_settings(data_dir).database_url)
    factory = make_session_factory(engine)

    try:
        with factory.begin() as db:
            for row in db.scalars(select(WorkerInstance)).all():
                if row.status != "stopped":
                    row.status = "stopped"
    except Exception:  # noqa: BLE001 - the heartbeat still expires on its own
        pass
    finally:
        engine.dispose()

    m4_pair = _m4_session_factory(data_dir)
    if m4_pair is not None:
        from shine.manual4.storage.models import M4WorkerInstance

        m4_engine, m4_factory = m4_pair
        try:
            with m4_factory.begin() as m4_db:
                for row in m4_db.scalars(select(M4WorkerInstance)).all():
                    if row.status != "OFFLINE":
                        row.status = "OFFLINE"
                        row.current_run_id = None
        except Exception:  # noqa: BLE001 - best-effort sync on stop
            pass
        finally:
            m4_engine.dispose()


def _birth_to_iso(birth: str | None) -> str | None:
    """Convert a Windows FILETIME UTC birth string into an ISO 8601 timestamp."""
    if not birth:
        return None
    try:
        ticks = int(birth)
    except (TypeError, ValueError):
        return None
    unix_s = (ticks - 116444736000000000) / 10_000_000
    return datetime.fromtimestamp(unix_s, tz=timezone.utc).astimezone().isoformat()


def _start_worker(data_dir: Path, *, automatic: bool = False, stop_marker: dict | None = None) -> tuple[int, dict]:
    global _WORKER_HELD_STOP
    import stop_shine
    import shine_processes
    from shine.comfyops.installer import process_identity
    # Read the record, start and record the Worker under the same guard as a
    # whole-stack stop. A concurrent stop must see the new Worker or finish
    # before this request reads the manifest.
    guard = stop_shine._acquire_startup_guard(data_dir)
    try:
        with _LOCK:
            if _STATE["phase"] in {"stopping", "starting"}:
                return 409, {"code": "SUPERVISOR_RESTART_IN_PROGRESS"}
            if automatic and _LAST_STOP is not stop_marker:
                return 409, {"code": "WORKER_STOP_REQUESTED"}
            _WORKER_HELD_STOP = False
        manifest = _read_manifest(data_dir)
        if not manifest:
            return 409, {"code": "STACK_NOT_RUNNING"}
        recorded = set(_recorded_worker_names(manifest))
        targets = [(n, m) for n, m in MANAGED_WORKERS if n in recorded] or [("worker", "shine.worker")]
        states = {n: _worker_state(manifest, n) for n, _m in targets}
        if any(s == "unknown" for s in states.values()):
            return 409, {"code": "WORKER_STATE_UNVERIFIED"}
        to_start = [(n, m) for n, m in targets if states[n] != "running"]
        if not to_start:
            return 409, {"code": "WORKER_ALREADY_RUNNING"}
        log_dir = data_dir / "run" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "SHINE_DATA_DIR": str(data_dir), "PYTHONUNBUFFERED": "1"}
        if manifest.get("database_url"):
            env["SHINE_DATABASE_URL"] = manifest["database_url"]
        if manifest.get("render_provider"):
            env["SHINE_RENDER_PROVIDER"] = manifest["render_provider"]
        launched: list[tuple[str, str, subprocess.Popen]] = []
        for worker_name, module_name in to_start:
            with (log_dir / f"{worker_name}.out.log").open("ab") as out, \
                    (log_dir / f"{worker_name}.err.log").open("ab") as err:
                proc = subprocess.Popen(
                    [sys.executable, "-m", module_name], cwd=str(REPO_ROOT), env=env,
                    stdout=out, stderr=err,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            launched.append((worker_name, module_name, proc))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and all(p.poll() is None for _, _, p in launched):
            time.sleep(0.1)
        for worker_name, _module_name, proc in launched:
            if proc.poll() is not None:
                return 409, {"code": "WORKER_START_FAILED",
                             "detail": f"{worker_name} 启动后立即退出，见 run/logs/{worker_name}.err.log。"}
        pids: dict[str, int] = {}
        for worker_name, module_name, proc in launched:
            birth = process_identity(proc.pid)
            owners = shine_processes.snapshot(proc.pid, birth)
            entry = next((row for row in manifest.get("processes", [])
                          if row.get("name") == worker_name), None)
            if entry is None:
                entry = {"name": worker_name}
                manifest.setdefault("processes", []).append(entry)
            entry.update(
                pid=proc.pid,
                birth=birth,
                start_time=_birth_to_iso(birth),
                owners=owners,
                command=f"{sys.executable} -m {module_name}",
            )
            pids[worker_name] = proc.pid
        path = data_dir / "run" / "processes.json"
        tmp = path.with_suffix(f".new-{os.getpid()}")
        tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        stop_shine._release_startup_guard(guard)
    first_pid = next(iter(pids.values()))
    return 200, {"status": "RUNNING", "pid": first_pid, "workers": pids}


def _validate_services_background(data_dir: Path, delegation: dict | None = None) -> dict:
    """Validate and activate the runtime while the Worker is stopped.

    The preparation task runs *inside* the Worker, but service validation
    requires the Worker offline (so nothing else drives the GPU).  The Worker
    therefore cannot stop itself: the supervisor does it.  Order: stop Worker →
    clear the task lease → validate + activate → record the VALIDATE step →
    restart Worker.  The restarted Worker resumes the task at the next step.

    R5 INV-10/P0-2：委托携带原任务/认领与候选配方身份；任何外部调用在
    SQLite 写事务之外，晚到成功或失败回写都受相同身份栅栏约束，绝不清理
    新 Worker 租约、标记新任务失败或激活已过期配置。
    """
    from sqlalchemy import text

    from shine.comfyops.runtime_configuration import (
        CANDIDATE_KEY,
        RuntimeConfigurationBusy,
        activate_runtime,
        require_idle_configuration,
        runtime_report,
    )
    from shine.comfyops.service_validation import validate_services
    from shine.comfyops.setup_preparation import TASK_KEY
    from shine.db import make_engine, make_session_factory
    from shine.models import AppSetting, utcnow

    with _LOCK:
        stop_before_validation = _LAST_STOP

    def restore_worker() -> None:
        # A user's stop during validation takes precedence over automatic restoration.
        with _LOCK:
            if _LAST_STOP is not stop_before_validation or _STATE["phase"] == "stopping":
                return
        _start_worker(data_dir, automatic=True, stop_marker=stop_before_validation)

    # The Worker is at its VALIDATE checkpoint for a fenced delegation. A
    # standalone request can arrive mid-tick and keeps the worker-stop guard.
    delegated_info = dict(delegation) if isinstance(delegation, dict) else {}
    if not all(delegated_info.get(key) for key in ("task_id", "claim_token", "recipe_sha256")):
        blockers = _stack_blockers(data_dir)
        if blockers:
            return {"status": "FAILED", "code": "STACK_BUSY", "blockers": blockers}
    settings = _settings(data_dir)
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)

    with factory() as db:
        task_row = db.get(AppSetting, TASK_KEY)
        initial_task = dict(task_row.value) if task_row is not None and isinstance(task_row.value, dict) else {}
        initial_report = runtime_report(db, settings)
    initial_candidate = initial_report.get("candidate") or {}
    expected_task_id = (
        delegated_info["task_id"] if delegated_info.get("task_id") is not None
        else (initial_task.get("task_id") if initial_task.get("status") in {"QUEUED", "RUNNING"} else None)
    )
    has_delegated_claim = "claim_token" in delegated_info and delegated_info.get("claim_token") is not None
    expected_claim_token = (
        delegated_info.get("claim_token") if has_delegated_claim
        else (initial_task.get("claim_token") if expected_task_id == initial_task.get("task_id") else None)
    )
    expected_recipe_sha256 = delegated_info.get("recipe_sha256") or initial_candidate.get("recipe_sha256")

    def _delegation_matches(current: dict) -> bool:
        if expected_claim_token is None:
            return True
        if current.get("claim_token") == expected_claim_token:
            return True
        delegated = current.get("validation_delegation")
        return (
            current.get("claim_token") is None
            and isinstance(delegated, dict)
            and delegated.get("claim_token") == expected_claim_token
        )

    def _task_and_candidate_valid(db) -> bool:
        cand = db.get(AppSetting, CANDIDATE_KEY)
        cand_sha = ((cand.value.get("identity") or {}).get("recipe_sha256")
                    if cand is not None and isinstance(cand.value, dict) else None)
        if expected_recipe_sha256 and cand_sha != expected_recipe_sha256:
            return False
        row = db.get(AppSetting, TASK_KEY)
        current = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
        if expected_task_id is None:
            return current.get("status") not in {"QUEUED", "RUNNING"}
        if current.get("task_id") != expected_task_id:
            return False
        if current.get("status") in {"CANCELLED", "SUPERSEDED", "DONE", "FAILED"}:
            return False
        if has_delegated_claim and current.get("current") != "VALIDATE":
            return False
        if not _delegation_matches(current):
            return False
        return True

    def _claim_guard(db) -> None:
        if not _task_and_candidate_valid(db):
            raise RuntimeError("SUPERVISOR_TASK_OR_CANDIDATE_SUPERSEDED")

    def mark_task(step_status: str, code: str | None, detail: str) -> None:
        with factory.begin() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(AppSetting, TASK_KEY)
            if row is None or not isinstance(row.value, dict):
                return
            task = dict(row.value)
            if task.get("task_id") != expected_task_id:
                return
            if task.get("status") in {"CANCELLED", "SUPERSEDED", "DONE", "FAILED"}:
                return
            if not _delegation_matches(task):
                return
            task["lease_owner"] = None
            task["lease_expires_at"] = None
            task["claim_token"] = None
            task.pop("validation_delegation", None)
            task["message"] = detail
            for step in task.get("steps", []):
                if step.get("id") == "VALIDATE":
                    step["status"] = step_status
                    step["code"] = code
                    step["detail"] = detail
            if step_status == "FAILED":
                task["status"] = "FAILED"
                task["error"] = code
            elif step_status == "DONE" and all(
                step.get("status") in {"DONE", "SKIPPED"} for step in task.get("steps", [])
            ):
                task["status"] = "DONE"
                task["current"] = None
            task["updated_at"] = utcnow().isoformat()
            row.value = task

    try:
        try:
            with factory() as db:
                if not _task_and_candidate_valid(db):
                    return {"status": "STALE", "code": "TASK_SUPERSEDED"}
                require_idle_configuration(db)
        except RuntimeConfigurationBusy as exc:
            mark_task("PENDING", exc.detail, exc.wait_message)
            return {"status": "WAITING", "code": exc.detail}
        code, payload = _stop_worker(data_dir)
        if code != 200:
            code = payload.get("code", "WORKER_STOP_FAILED")
            detail = payload.get("detail", "Worker 未能停止，未进行核验。")
            mark_task("FAILED", code, detail)
            return {"status": "FAILED", "code": code, "detail": detail}
        with factory() as db:
            if not _task_and_candidate_valid(db):
                restore_worker()
                return {"status": "STALE", "code": "TASK_SUPERSEDED"}
            report = runtime_report(db, settings)
        candidate = report.get("candidate") or {}
        recipe_sha256 = candidate.get("recipe_sha256")
        project_id = candidate.get("project_id")
        if not recipe_sha256:
            mark_task("FAILED", "GENERATE_RUNTIME_CONFIGURATION_FIRST", "还没有可核验的运行配置。")
            restore_worker()
            return {"status": "FAILED", "code": "GENERATE_RUNTIME_CONFIGURATION_FIRST"}
        try:
            with factory() as db:
                validated = validate_services(db, settings, project_id, recipe_sha256,
                                              actor="supervisor:setup")
            if validated.get("status") != "READY":
                detail = "服务核验没有通过：" + str(validated.get("status"))
                mark_task("FAILED", str(validated.get("status") or "SERVICE_VALIDATION_FAILED"), detail)
                return {"status": "FAILED", "code": validated.get("status"), "detail": detail}
            with factory() as db:
                if not _task_and_candidate_valid(db):
                    return {"status": "STALE", "code": "TASK_SUPERSEDED"}
                activate_runtime(db, settings, project_id, recipe_sha256, "supervisor:setup",
                                 claim_guard=_claim_guard)
            mark_task("DONE", None,
                      "Ref2VA 运行合同已核验并激活，Worker 已自动恢复。")
            return {"status": "READY"}
        except RuntimeConfigurationBusy as exc:
            mark_task("PENDING", exc.detail, exc.wait_message)
            return {"status": "WAITING", "code": exc.detail}
        except Exception as exc:  # noqa: BLE001 - the named refusal is the answer
            if str(exc) == "SUPERVISOR_TASK_OR_CANDIDATE_SUPERSEDED":
                return {"status": "STALE", "code": "TASK_SUPERSEDED"}
            detail = str(getattr(exc, "detail", exc))[:300]
            mark_task("FAILED", "SERVICE_VALIDATION_FAILED", detail)
            return {"status": "FAILED", "code": "SERVICE_VALIDATION_FAILED", "detail": detail}
        finally:
            restore_worker()
    finally:
        engine.dispose()


class Handler(BaseHTTPRequestHandler):
    server_version = "ShineSupervisor/1.1"
    data_dir: Path
    api_port: int
    web_port: int
    idle_minutes: float

    def log_message(self, *args):  # quiet by default
        pass

    def _send(self, code: int, payload: dict, origin: str | None = None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if origin and _loopback_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _origin(self) -> str | None:
        return self.headers.get("Origin")

    def _stack_ports(self) -> tuple[int, int]:
        manifest = _read_manifest(self.data_dir) or {}
        return manifest.get("api_port") or self.api_port, manifest.get("web_port") or self.web_port

    def _refused_origin(self, origin: str | None) -> bool:
        if not _loopback_origin(origin):
            self._send(403, {"code": "SUPERVISOR_CROSS_ORIGIN_REFUSED"})
            return True
        return False

    def _refused_marker(self, origin: str | None) -> bool:
        if self.headers.get("x-shine-local-action") != "1":
            self._send(403, {"code": "SUPERVISOR_LOCAL_ACTION_REQUIRED"}, origin)
            return True
        return False

    def do_OPTIONS(self):
        origin = self._origin()
        if self._refused_origin(origin):
            return
        self.send_response(204)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-shine-local-action")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        origin = self._origin()
        if self._refused_origin(origin):
            return
        path = urlparse(self.path).path
        if path == "/health":
            live = _stack_live(_read_manifest(self.data_dir))
            api_port, web_port = self._stack_ports() if live else (None, None)
            self._send(200, {"status": "ok", "role": "supervisor",
                             "pid": os.getpid(),
                             "repo_root": str(REPO_ROOT),
                             "data_dir": str(self.data_dir),
                             "source_identity": getattr(self, "source_identity", None),
                             "stack": "up" if live else "down",
                             "api_port": api_port, "web_port": web_port}, origin)
        elif path == "/restart-status":
            with _LOCK:
                self._send(200, dict(_STATE), origin)
        elif path == "/lifecycle":
            with _LOCK:
                presence = dict(_PRESENCE)
                last_stop = dict(_LAST_STOP) if _LAST_STOP else None
            manifest = _read_manifest(self.data_dir)
            self._send(200, {
                "idle_shutdown_minutes": self.idle_minutes,
                "ever_seen": presence["ever_seen"],
                "last_seen_age_s": (time.time() - presence["last_seen"])
                if presence["last_seen"] else None,
                "stack_running": _stack_live(manifest),
                "worker": _worker_state(manifest),
                "worker_m4": _worker_state(manifest, "worker-m4"),
                "last_stop": last_stop,
                "phase": _STATE["phase"],
            }, origin)
        else:
            self._send(404, {"code": "SUPERVISOR_UNKNOWN_PATH"}, origin)

    def do_POST(self):
        origin = self._origin()
        if self._refused_origin(origin):
            return
        path = urlparse(self.path).path
        if path == "/presence":
            if self._refused_marker(origin):
                return
            with _LOCK:
                _PRESENCE.update(last_seen=time.time(), ever_seen=True)
            self._send(200, {"status": "ok"}, origin)
            return
        if path == "/stop-stack":
            if self._refused_marker(origin):
                return
            with _LOCK:
                if _STATE["phase"] in {"stopping", "starting"}:
                    self._send(409, {"code": "SUPERVISOR_RESTART_IN_PROGRESS"}, origin)
                    return
                _STATE.update(phase="stopping", started_at=time.time(), finished_at=None)
            threading.Thread(target=_run_stop, args=(self.data_dir, "manual"),
                             daemon=True).start()
            self._send(202, {"status": "STOPPING"}, origin)
            return
        if path == "/stop-worker":
            if self._refused_marker(origin):
                return
            global _LAST_STOP
            with _LOCK:
                _LAST_STOP = {"at": time.time(), "kind": "worker", "ok": False, "detail": "正在停止 Worker…"}
            code, payload = _stop_worker(self.data_dir)
            release_ok = code == 200
            if code == 200:
                try:
                    report = _release_backends(self.data_dir, interrupt=True)
                    payload["detail"] = (
                        "Worker 已停止；部分后台归属或外部结果待核对，详见后台列表。"
                        if report["refused"] else
                        "Worker 与受管渲染器已停止，在途提交记录保留供恢复时对账。"
                    )
                    payload["refused"] = report["refused"]
                    release_ok = not report["refused"]
                except Exception as exc:  # noqa: BLE001 - the Worker is stopped even if release failed
                    release_ok = False
                    payload["detail"] = f"Worker 已停止；后台释放未完成：{type(exc).__name__}。"
            with _LOCK:
                _LAST_STOP = {"at": time.time(), "kind": "worker", "ok": release_ok,
                              "detail": payload.get("detail") or payload.get("code", "")}
            self._send(code, payload, origin)
            return
        if path == "/start-worker":
            if self._refused_marker(origin):
                return
            code, payload = _start_worker(self.data_dir)
            self._send(code, payload, origin)
            return
        if path == "/validate-services":
            if self._refused_marker(origin):
                return
            # Long operation (stops Worker, starts renderer, reads nodes,
            # restarts Worker). Run off the request thread; the caller is the
            # Worker itself, which is about to be stopped, so it only needs the
            # acceptance receipt. A second call while one is running is refused.
            if not _VALIDATE_BUSY.acquire(blocking=False):
                self._send(409, {"code": "VALIDATION_IN_PROGRESS"}, origin)
                return
            delegation = None
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            if length > 0:
                try:
                    parsed = json.loads(self.rfile.read(min(length, 65536)).decode("utf-8"))
                    if isinstance(parsed, dict):
                        delegation = parsed
                except ValueError:
                    delegation = None

            def _run() -> None:
                try:
                    _validate_services_background(self.data_dir, delegation=delegation)
                finally:
                    _VALIDATE_BUSY.release()

            threading.Thread(target=_run, daemon=True).start()
            self._send(202, {"status": "VALIDATING",
                             "detail": "已委托监督进程：短暂停止 Worker、核验并激活、自动恢复 Worker。"},
                       origin)
            return
        if path != "/restart-stack":
            self._send(404, {"code": "SUPERVISOR_UNKNOWN_PATH"}, origin)
            return
        if self._refused_marker(origin):
            return
        with _LOCK:
            if _STATE["phase"] in ("stopping", "starting"):
                started_at = _STATE.get("started_at")
                age = time.time() - float(started_at) if started_at else None
                if age is not None and age > RESTART_STALE_AFTER_SECONDS:
                    # A restart that never reported back must not lock the
                    # button forever: the operator has no way to clear it, so
                    # the stale attempt is abandoned and a new one is allowed.
                    _STATE.update(phase="failed",
                                  detail=f"上一次重启已停滞 {int(age)} 秒，已作废并重新开始",
                                  finished_at=time.time())
                else:
                    self._send(409, {"code": "SUPERVISOR_RESTART_IN_PROGRESS"}, origin)
                    return
        blocker = _idle_blocker(self.data_dir)
        if blocker:
            with _LOCK:
                _STATE.update(phase="refused", detail=blocker, finished_at=time.time())
            self._send(409, {"code": "STACK_BUSY", "detail": blocker}, origin)
            return
        threading.Thread(
            target=_run_restart, args=(self.data_dir, *self._stack_ports()),
            daemon=True,
        ).start()
        self._send(202, {"status": "RESTARTING"}, origin)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("SHINE_DATA_DIR", str(REPO_ROOT / ".local-data")))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SHINE_SUPERVISOR_PORT", DEFAULT_PORT)))
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--web-port", type=int, default=5173)
    parser.add_argument("--idle-shutdown-minutes", type=float,
                        default=float(os.environ.get("SHINE_IDLE_SHUTDOWN_MINUTES",
                                                     DEFAULT_IDLE_SHUTDOWN_MINUTES)))
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    (data_dir / "run").mkdir(parents=True, exist_ok=True)

    Handler.data_dir = data_dir
    Handler.api_port = args.api_port
    Handler.web_port = args.web_port
    Handler.idle_minutes = args.idle_shutdown_minutes
    Handler.source_identity = _source_identity()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    # Recorded outside processes.json so a restart never kills the supervisor
    # mid-flight; a full stop finishes it through stop_shine.py's verified stop
    # (birth identity here, health proof for legacy records).
    from shine.comfyops.installer import process_identity

    (data_dir / "run" / "supervisor.json").write_text(
        json.dumps({"pid": os.getpid(), "birth": process_identity(os.getpid()),
                    "port": args.port, "data_dir": str(data_dir),
                    "repo_root": str(REPO_ROOT),
                    "source_identity": Handler.source_identity}, indent=2),
        encoding="utf-8",
    )
    threading.Thread(target=_watchdog, args=(data_dir, args.idle_shutdown_minutes),
                     daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
