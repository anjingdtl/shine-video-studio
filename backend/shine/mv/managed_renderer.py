"""Managed ComfyUI renderer lifecycle for MV Studio via Shine's unified foundation.

Shares:
- ``shine.foundation.environment.resolve_shared_comfy_launch`` (single recipe/weights/nodes)
- ``shine.platform_gpu`` / ``ResourceScheduler`` exclusive GPU lease (``mv:...``)
- ``OwnedProcessGroup`` Windows Job Object (``Local\\ShineMVHandoff-*``)
- ``shine.comfy.client.ComfyUIClient`` (loopback-only, ``trust_env=False``)

Never creates a second ComfyUI install, duplicates weights, or bypasses GPU arbitration.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from shine.comfy.client import ComfyUIClient
from shine.foundation.environment import resolve_shared_comfy_launch
from shine.foundation.runtime import (
    OwnedProcessGroup,
    launch_owned_comfyui_group,
    named_group_active_processes,
    retire_idle_director7_image_renderer,
    terminate_named_group,
    verify_loopback_listener_ownership,
)
from shine.manual4.comfy.client import M4ComfyClient
from shine.platform_gpu import (
    acquire_mv_gpu_lease,
    heartbeat_mv_gpu_lease,
    release_mv_gpu_lease,
)

logger = logging.getLogger("shine.mv.comfy")
HEARTBEAT_INTERVAL_S = 15.0
MV_PREFERRED_PORT = 8208
MV_RUNTIME_STATE_FILENAME = "runtime_state.json"


def _write_runtime_state(runtime_root: Path, payload: dict[str, Any]) -> Path:
    path = runtime_root / MV_RUNTIME_STATE_FILENAME
    tmp = runtime_root / f".{MV_RUNTIME_STATE_FILENAME}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _clear_runtime_state(runtime_root: Path) -> None:
    (runtime_root / MV_RUNTIME_STATE_FILENAME).unlink(missing_ok=True)


def reconcile_mv_renderer(
    platform_factory,
    data_dir: Path,
    *,
    interrupt: bool = False,
) -> dict[str, Any]:
    """Reconcile or explicitly stop any tracked MV managed ComfyUI process group.

    Uses the recorded Windows named Job Object (``Local\\ShineMVHandoff-*``) so it
    never blind-kills unowned processes. Only releases the GPU lease once the
    process group reports zero active processes.
    """
    runtime_root = Path(data_dir) / "mv" / "_runtime"
    state_path = runtime_root / MV_RUNTIME_STATE_FILENAME
    if not state_path.is_file():
        return {"reconciled": False, "state": "absent"}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"reconciled": False, "state": "unreadable"}
    job_name = str(state.get("job_name") or "").strip()
    lease_id = str(state.get("lease_id") or "").strip()
    lease_owner = str(state.get("lease_owner") or "").strip()
    if not job_name.startswith("Local\\ShineMVHandoff-"):
        return {"reconciled": False, "state": "unverified"}

    active = named_group_active_processes(job_name)
    if active > 0 and not interrupt:
        return {"reconciled": False, "state": "active", "active_processes": active}
    if active > 0 and interrupt:
        res = terminate_named_group(job_name, timeout=15)
        active = int(res.get("active_processes", 1))
    if active == 0:
        if lease_id and lease_owner:
            release_mv_gpu_lease(
                platform_factory, Path(data_dir), lease_id=lease_id, owner=lease_owner, reconciled=True
            )
        _clear_runtime_state(runtime_root)
        return {"reconciled": True, "state": "stopped", "job_name": job_name}
    return {"reconciled": False, "state": "still_active", "active_processes": active}


@contextmanager
def managed_mv_comfyui(
    platform_factory,
    settings,
    mv_runtime_root: Path,
    *,
    owner: str,
    startup_timeout_s: float = 300.0,
    on_lease_acquired: Callable[[str, str], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
):
    """Acquire the shared exclusive GPU lease, boot managed ComfyUI once, keep alive across segments, then stop."""
    lease_owner = owner if owner.startswith("mv:") else f"mv:{owner}"
    mv_runtime_root.mkdir(parents=True, exist_ok=True)
    with platform_factory() as db:
        spec = resolve_shared_comfy_launch(
            db,
            settings,
            mv_runtime_root,
            preferred_port=MV_PREFERRED_PORT,
        )

    retire_idle_director7_image_renderer(platform_factory, settings, spec.get("instance_id"))
    lease = acquire_mv_gpu_lease(platform_factory, settings.data_dir, owner=lease_owner, budget_mb=16384)
    lease_id = lease["lease_id"]
    if on_lease_acquired is not None:
        on_lease_acquired(lease_id, lease_owner)

    port = int(spec["port"])
    url = f"http://127.0.0.1:{port}"
    token = secrets.token_urlsafe(32)
    job_name = f"Local\\ShineMVHandoff-{uuid4().hex}"
    env = {
        **spec["env_base"],
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PIP_NO_INDEX": "1",
        "UV_NO_INDEX": "1",
        "SHINE_COMFY_HANDOFF_TOKEN": token,
        "SHINE_COMFY_START_DRAINED": "1",
        "SHINE_COMFY_BOOTSTRAP_ROOT": spec["root"],
        "SHINE_COMFY_ADAPTER_FILE": str(Path(spec["adapter_dir"]) / "__init__.py"),
        "SHINE_COMFY_EXPECTED_ADAPTER_SHA256": spec["adapter_sha256"],
        "SHINE_COMFY_LOG_FILE": spec["log_file"],
    }

    stop_hb = threading.Event()

    def _pulse() -> None:
        while not stop_hb.wait(HEARTBEAT_INTERVAL_S):
            try:
                heartbeat_mv_gpu_lease(platform_factory, settings.data_dir, lease_id=lease_id, owner=lease_owner)
                if on_heartbeat is not None:
                    on_heartbeat()
            except Exception as exc:  # noqa: BLE001
                logger.warning("mv_gpu_lease_heartbeat_error lease_id=%s err=%s", lease_id, exc)
                if "LOST" in str(getattr(exc, "detail", "")):
                    stop_hb.set()

    hb_thread = threading.Thread(target=_pulse, name="shine-mv-lease-heartbeat", daemon=True)
    hb_thread.start()

    group: OwnedProcessGroup | None = None
    launched = False
    handoff_client = M4ComfyClient(url, timeout_s=30.0)
    comfy_client = ComfyUIClient(url, timeout_s=60.0)
    try:
        group, _birth = launch_owned_comfyui_group(
            spec["argv"],
            cwd=Path(spec.get("cwd", spec["root"])),
            env=env,
            pinned_files=spec["pinned_files"],
            job_name=job_name,
        )
        launched = True
        _write_runtime_state(
            mv_runtime_root,
            {
                "job_name": job_name,
                "port": port,
                "lease_id": lease_id,
                "lease_owner": lease_owner,
                "pid": getattr(group, "pid", None),
                "birth_time": _birth,
            },
        )

        deadline = time.monotonic() + startup_timeout_s
        last_failure: dict[str, str] = {}
        while time.monotonic() < deadline:
            check = "system_stats"
            try:
                handoff_client.system_stats(timeout_s=3.0)
                check = "listener_ownership"
                listener_pid = verify_loopback_listener_ownership(port, group)
                check = "handoff_resume"
                resumed = handoff_client.handoff_resume(token)
                if resumed.get("pid") != listener_pid:
                    raise ValueError("MV_COMFY_LISTENER_IDENTITY_MISMATCH")
                break
            except Exception as exc:
                if group.exit_code_if_stopped() is not None:
                    raise HTTPException(
                        500,
                        {
                            "code": "MV_COMFY_EXITED_DURING_STARTUP",
                            "message": f"MV 受管 ComfyUI 启动过程中退出，请查看日志：{spec['log_file']}",
                        },
                    ) from exc
                last_failure = {"check": check, "error": f"{type(exc).__name__}: {exc}"}
                time.sleep(0.75)
        else:
            raise HTTPException(
                504,
                {
                    "code": "MV_COMFY_STARTUP_TIMEOUT",
                    "message": "MV 受管 ComfyUI 启动超时",
                    "failed_check": last_failure.get("check"),
                    "last_error": last_failure.get("error"),
                    "log_file": spec["log_file"],
                },
            )

        yield comfy_client, spec, lease_id
    finally:
        stop_hb.set()
        hb_thread.join(timeout=5.0)
        stop_ok = False
        if not launched and group is None:
            stop_ok = True
        else:
            try:
                try:
                    handoff_client.handoff_drain(token)
                except Exception:
                    pass
                if group is not None:
                    res = group.terminate(timeout=15)
                    stop_ok = res.get("active_processes", 1) == 0
                    group.close()
                else:
                    res = terminate_named_group(job_name, timeout=10)
                    stop_ok = res.get("active_processes", 1) == 0
            except Exception:
                try:
                    stop_ok = named_group_active_processes(job_name) == 0
                except Exception:
                    stop_ok = False
        if stop_ok:
            _clear_runtime_state(mv_runtime_root)
            release_mv_gpu_lease(
                platform_factory, settings.data_dir, lease_id=lease_id, owner=lease_owner, reconciled=True
            )
        else:
            logger.error("mv_comfy_stop_unverified lease_id=%s job_name=%s", lease_id, job_name)
