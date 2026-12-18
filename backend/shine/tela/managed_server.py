"""Managed loopback ``tela serve`` lifecycle with Shine GPU lease & Job Object ownership.

Design invariants (AGENTS.md §1/§3.2, plan §3.2):
- Shares the exact same ``ResourceScheduler`` / ``resource_leases`` ledger and
  ``OwnedProcessGroup`` (``Local\\ShineTelaHandoff-*``) as ComfyUI renderers.
- Persists instance credentials via ``SecretStore`` (DPAPI on Windows), never
  plaintext tokens in SQLite or logs.
- Enforces ``TELA_OFFLINE=1``, isolated ``TELA_MODELS``/``TELA_CACHE``/
  ``TELA_SPILL_DIR``/``--work-dir``, read-only ``COMFYUI_MODELS``, and clears
  proxy/CORS/remote-token env vars.
- Exposes ``reconcile_tela_renderer`` so ``POST /api/v1/setup/managed-processes/release``
  and explicit stop-worker flows stop any owned Tela process cleanly without
  blind-killing unowned processes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from shine.comfy.client import ComfyUIClient
from shine.comfyops.installer import process_identity
from shine.comfyops.owned_process import (
    OwnedProcessGroup,
    inspect_named_group,
    named_group_active_processes,
    terminate_named_group,
)
from shine.comfyops.renderer_supervisor import (
    windows_loopback_listener_pid,
    windows_port_listeners,
)
from shine.comfyops.scheduler import ResourceScheduler
from shine.llm.secrets import SecretStore
from shine.models import AppSetting, utcnow
from shine.tela.binding import file_sha256, h3_runtime_drift, tela_machine_readiness
from shine.tela.client import TelaClient
from shine.tela.mie_graph import MIE_TELA_PROTOCOL

logger = logging.getLogger("shine.tela.managed")

TELA_STARTUP_KEY_PREFIX = "renderer-startup:tela:"
TELA_RUNTIME_STATE_FILENAME = "tela_runtime_state.json"
HEARTBEAT_INTERVAL_S = 15.0
TELA_PREFERRED_PORT_START = 8228


@dataclass(frozen=True)
class ManagedTelaInstance:
    startup_id: str
    purpose: str
    base_url: str
    port: int
    config_sha256: str
    job_name: str
    pid: int | None
    birth: str | None
    client: TelaClient | ComfyUIClient
    spec: dict[str, Any]
    #: The GPU lease this instance runs under (acquired here or borrowed by the caller).
    lease_id: str | None = None
    lease_owner: str | None = None

    @property
    def instance_startup_id(self) -> str:
        """The instance generation every attempt must freeze and reconcile against."""
        return self.startup_id


def assert_instance_ownership(platform_factory, instance: ManagedTelaInstance | None) -> None:
    """The lease is the proof that this instance may still submit and publish."""
    if instance is None or not getattr(instance, "lease_id", None):
        return
    from shine.comfyops.models import ResourceLease

    with platform_factory() as db:
        lease = db.get(ResourceLease, instance.lease_id)
    if (
        lease is None
        or lease.status != "ACTIVE"
        or lease.expires_at <= utcnow()
        or (instance.lease_owner and lease.owner != instance.lease_owner)
    ):
        raise HTTPException(
            409,
            {
                "code": "TELA_INSTANCE_OWNERSHIP_LOST",
                "message": "受管 Tela 实例的显卡租约已不属于本次运行，已停止新提交与发布。",
            },
        )


def _settle_unstarted_lease(platform_factory, scheduler, lease_id, lease_owner, acquired_here: bool) -> None:
    """A failure before any process starts must not leave an ACTIVE lease behind."""
    if not acquired_here or not lease_id:
        return
    try:
        with platform_factory.begin() as db:
            scheduler.release(db, lease_id, lease_owner)
    except Exception as exc:
        logger.warning("tela_unstarted_lease_release_failed lease_id=%s err=%s", lease_id, exc)


def _pick_free_loopback_port(preferred_start: int = TELA_PREFERRED_PORT_START) -> int:
    for candidate in range(preferred_start, preferred_start + 64):
        try:
            if windows_port_listeners(candidate):
                continue
        except Exception:
            pass
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _clean_tela_env(
    runtime_root: Path,
    *,
    comfy_models_root: str | None,
    api_key: str,
    ffmpeg_path: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.upper() in {
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "TELA_LISTEN", "TELA_CORS_ORIGIN", "TELA_API_KEY",
            "TELA_WORK_DIR", "TELA_ALLOW_LOCAL_PATHS",
            "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "CIVITAI_TOKEN",
        }:
            env.pop(key, None)
    cache_dir = runtime_root / "cache"
    spill_dir = runtime_root / "spill"
    models_dir = runtime_root / "models"
    for folder in (cache_dir, spill_dir, models_dir):
        folder.mkdir(parents=True, exist_ok=True)
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    env["no_proxy"] = "localhost,127.0.0.1,::1"
    env["TELA_OFFLINE"] = "1"
    env["TELA_CACHE"] = str(cache_dir)
    env["TELA_SPILL_DIR"] = str(spill_dir)
    env["TELA_MODELS"] = str(models_dir)
    env["TELA_API_KEY"] = api_key
    if comfy_models_root:
        env["COMFYUI_MODELS"] = str(comfy_models_root)
    if ffmpeg_path and Path(ffmpeg_path).is_file():
        env["TELA_FFMPEG"] = str(Path(ffmpeg_path).resolve())
    return env


def build_tela_serve_spec(
    readiness: dict[str, Any],
    *,
    purpose: str,
    port: int,
    work_dir: Path,
    vram_budget: str | None = None,
) -> dict[str, Any]:
    """Construct argv and canonical startup config digest for ``tela serve``.

    ``purpose`` is ``"tela_upscale"`` (M1 standalone RelayVSR X2) or
    ``"tela_h3"`` (M2/M3 independent Ref2VA).
    """
    binary = readiness.get("binary") or {}
    exe_str = str(binary.get("executable_path") or "").strip()
    if not exe_str or not Path(exe_str).is_file():
        raise HTTPException(409, {"code": "TELA_BINARY_MISSING", "message": "未找到已绑定的 Tela 可执行程序。"})
    exe_path = Path(exe_str).resolve()
    actual_sha = file_sha256(exe_path)
    pinned_sha = str(binary.get("binary_sha256") or "")
    if pinned_sha and actual_sha != pinned_sha:
        raise HTTPException(
            409,
            {
                "code": "TELA_BINARY_HASH_MISMATCH",
                "message": "已绑定的 tela.exe 文件发生变化，请在基础配置重新核验绑定。",
            },
        )

    argv: list[str] = [
        str(exe_path),
        "serve",
        "--listen",
        f"127.0.0.1:{port}",
        "--work-dir",
        str(work_dir),
        "--offline",
        "--preview",
        "off",
    ]
    model_identity: dict[str, Any] = {
        "purpose": purpose,
        "tela_version": binary.get("version") or "unknown",
        "binary_sha256": actual_sha,
    }

    if purpose == "tela_upscale":
        relay_w = (readiness.get("reused_weights") or {}).get("relayvsr") or {}
        h3_w = (readiness.get("reused_weights") or {}).get("h3") or {}
        model_info = relay_w.get("relayvsr_model")
        vae_info = relay_w.get("relayvsr_vae")
        dit_info = h3_w.get("dit")
        if (
            not model_info
            or not vae_info
            or not Path(model_info["path"]).is_file()
            or not Path(vae_info["path"]).is_file()
        ):
            raise HTTPException(
                409,
                {"code": "TELA_RELAYVSR_WEIGHTS_MISSING", "message": "缺少 RelayVSR X2 或 Flash VAE 权重文件。"},
            )
        if not dit_info or not Path(dit_info["path"]).is_file():
            raise HTTPException(
                409,
                {
                    "code": "TELA_SERVE_PRIMARY_CHECKPOINT_MISSING",
                    "message": "Tela v0.5.23 HTTP 服务启动需复用本机 H3 主权重，请确认 H3 主模型已就绪。",
                },
            )
        # `--preload-codecs off` skips 15GB text-encoder preloading (~23s startup vs ~112s)
        # while satisfying `tela serve`'s non-upscaler primary checkpoint requirement.
        argv.extend([
            "--preload-codecs", "off",
            "--checkpoint", str(Path(dit_info["path"]).resolve()),
            "--lora", "none",
        ])
        alias_roles = (readiness.get("relayvsr_alias") or {}).get("roles") or {}
        model_identity.update({
            "serve_primary_checkpoint": dit_info["filename"],
            "serve_primary_checkpoint_sha256": dit_info["expected_sha256"],
            "checkpoint": model_info["filename"],
            "checkpoint_sha256": model_info["expected_sha256"],
            "flash_vae": vae_info["filename"],
            "flash_vae_sha256": vae_info["expected_sha256"],
            "preload_codecs": "off",
            # What the alias really loads, so every attempt states its own weight files.
            "relayvsr_alias_model": (alias_roles.get("relayvsr_model") or {}).get("loaded_path") or "",
            "relayvsr_alias_vae": (alias_roles.get("relayvsr_vae") or {}).get("loaded_path") or "",
        })
    elif purpose == "tela_h3":
        h3_w = (readiness.get("reused_weights") or {}).get("h3") or {}
        required_roles = ("dit", "text_encoder", "video_vae", "audio_vae")
        for role in required_roles:
            info = h3_w.get(role)
            if not info or not Path(info["path"]).is_file():
                raise HTTPException(
                    409,
                    {"code": "TELA_H3_WEIGHTS_MISSING", "message": f"缺少 H3 Ref2VA 权重文件（{role}）。"},
                )
        text_quant = str(binary.get("text_quant") or "nvfp4a8")
        argv.extend([
            "--checkpoint", str(Path(h3_w["dit"]["path"]).resolve()),
            "--text-encoder", str(Path(h3_w["text_encoder"]["path"]).resolve()),
            "--video-vae", str(Path(h3_w["video_vae"]["path"]).resolve()),
            "--video-vae-decode", str(Path(h3_w["video_vae"]["path"]).resolve()),
            "--audio-vae", str(Path(h3_w["audio_vae"]["path"]).resolve()),
            "--quant", "dit=int8",
            "--quant", f"text={text_quant}",
            "--quant", "vae-video-enc=fp16",
            "--quant", "vae-video-dec=fp16",
            "--lora", "none",
        ])
        model_identity.update({
            "dit": h3_w["dit"]["filename"],
            "dit_sha256": h3_w["dit"]["expected_sha256"],
            "text_encoder": h3_w["text_encoder"]["filename"],
            "text_encoder_sha256": h3_w["text_encoder"]["expected_sha256"],
            "video_vae": h3_w["video_vae"]["filename"],
            "video_vae_sha256": h3_w["video_vae"]["expected_sha256"],
            "audio_vae": h3_w["audio_vae"]["filename"],
            "audio_vae_sha256": h3_w["audio_vae"]["expected_sha256"],
            "quant": {"dit": "int8", "text": text_quant, "vae_video_enc": "fp16", "vae_video_dec": "fp16"},
        })
    else:
        raise ValueError(f"Unsupported Tela serve purpose: {purpose}")

    if vram_budget:
        argv.extend(["--vram-budget", str(vram_budget)])
        model_identity["vram_budget"] = str(vram_budget)

    config_sha256 = hashlib.sha256(
        json.dumps(model_identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "argv": argv,
        "executable_path": str(exe_path),
        "binary_sha256": actual_sha,
        "cwd": str(exe_path.parent),
        "pinned_files": [str(exe_path)],
        "port": port,
        "purpose": purpose,
        "config_sha256": config_sha256,
        "model_identity": model_identity,
    }


def _runtime_state_path(data_dir: Path) -> Path:
    return Path(data_dir) / "tela-runtime" / TELA_RUNTIME_STATE_FILENAME


def _write_runtime_state(data_dir: Path, payload: dict[str, Any]) -> None:
    path = _runtime_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _clear_runtime_state(data_dir: Path) -> None:
    _runtime_state_path(data_dir).unlink(missing_ok=True)


def _upsert_startup_record(platform_factory, key: str, payload: dict[str, Any]) -> None:
    with platform_factory.begin() as db:
        row = db.get(AppSetting, key)
        if row is None:
            db.add(AppSetting(key=key, value=payload))
        else:
            row.value = payload


def _store_instance_secret(settings, purpose: str, api_key: str) -> str:
    store = SecretStore(settings.secret_store_dir or Path(settings.data_dir) / "secrets")
    profile_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"shine.tela.instance.{purpose}"))
    return store.store(profile_id, api_key)


def _instance_facts(state: dict[str, Any]) -> dict[str, Any]:
    """What can be proven about the recorded process right now.

    The same three proofs the ComfyUI renderer release uses (PID/birth identity,
    the named Job Object and the loopback port), read through this module's own
    names so every caller sees one answer.  An unreadable identity is
    uncertainty, never death.
    """
    pid, birth = state.get("pid"), state.get("birth")
    job_name = state.get("job_name")
    port = state.get("port")
    facts: dict[str, Any] = {
        "pid": pid if isinstance(pid, int) else None,
        "job_name": job_name if isinstance(job_name, str) else None,
        "alive": False,
        "identity_known": False,
        "owned": False,
        "group_members": None,
        "port_busy": None,
    }
    if not isinstance(pid, int) or pid <= 0 or not isinstance(birth, str) or not birth:
        return facts
    try:
        identity = process_identity(pid)
        facts["identity_known"] = True
    except Exception:
        identity = None
    facts["alive"] = identity == birth
    if isinstance(job_name, str) and job_name:
        if facts["alive"]:
            try:
                facts["owned"] = bool(inspect_named_group(job_name, pid, birth))
            except Exception:
                facts["owned"] = False
        try:
            facts["group_members"] = named_group_active_processes(job_name)
        except Exception:
            facts["group_members"] = None
    if isinstance(port, int) and port > 0:
        try:
            facts["port_busy"] = bool(windows_port_listeners(port))
        except Exception:
            facts["port_busy"] = None
    return facts


def _instance_state(facts: dict[str, Any]) -> str:
    if facts["alive"] and facts["owned"]:
        return "RUNNING"
    if facts["alive"]:
        # It answers, but this installation cannot prove it owns it.
        return "UNVERIFIED"
    if facts["identity_known"] is True and facts["port_busy"] is False and facts["group_members"] == 0:
        # A readable, different identity plus an empty owned group and a free
        # port prove the recorded instance is gone.  Expiry and unreadable
        # evidence never do.
        return "GONE"
    return "UNVERIFIED"


def _await_windows_exit(state: dict[str, Any], *, timeout_s: float = 5.0) -> bool:
    """Use exactly the same proof as recovery, including a readable, free port."""
    deadline = time.monotonic() + timeout_s
    while True:
        if _instance_state(_instance_facts(state)) == "GONE":
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def _mark_lease_pending(platform_factory, lease_id: str, lease_owner: str, startup_key: str) -> None:
    """Keep the claim and the identity when the process cannot be proven gone."""
    from shine.comfyops.models import ResourceLease

    if lease_id:
        try:
            with platform_factory.begin() as db:
                lease = db.get(ResourceLease, lease_id)
                if (
                    lease is not None
                    and lease.status in {"ACTIVE", "WAITING"}
                    and (not lease_owner or lease.owner == lease_owner)
                ):
                    lease.status = "RECONCILE_REQUIRED"
        except Exception as exc:
            logger.warning("tela_reconcile_lease_pending_failed lease_id=%s err=%s", lease_id, exc)
    if startup_key:
        try:
            with platform_factory.begin() as db:
                row = db.get(AppSetting, startup_key)
                if (
                    row is not None
                    and isinstance(row.value, dict)
                    and row.value.get("stage") not in {"STOPPED", "RECONCILE_REQUIRED"}
                ):
                    row.value = {
                        **row.value,
                        "stage": "RECONCILE_REQUIRED",
                        "reconcile_reason": "PROCESS_STATE_UNPROVEN",
                    }
        except Exception:
            pass


def reconcile_tela_renderer(
    platform_factory,
    data_dir: Path,
    *,
    interrupt: bool = False,
) -> dict[str, Any]:
    """Reconcile or explicitly stop any tracked managed Tela serve process group."""
    state_path = _runtime_state_path(data_dir)
    if not state_path.is_file():
        return {"reconciled": False, "state": "absent"}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {"reconciled": False, "state": "unreadable"}
    job_name = str(state.get("job_name") or "").strip()
    lease_id = str(state.get("lease_id") or "").strip()
    lease_owner = str(state.get("lease_owner") or "").strip()
    startup_key = str(state.get("startup_key") or "").strip()

    if not job_name.startswith("Local\\ShineTelaHandoff-"):
        return {"reconciled": False, "state": "unverified"}

    facts = _instance_facts(state)
    if interrupt and facts["group_members"]:
        # An explicit stop may only terminate the group this installation owns by name.
        try:
            terminate_named_group(job_name, timeout=15)
        except Exception as exc:
            logger.warning("tela_reconcile_terminate_failed job_name=%s err=%s", job_name, exc)
        facts = _instance_facts(state)

    verdict = _instance_state(facts)
    if verdict == "RUNNING":
        return {"reconciled": False, "state": "active", "active_processes": facts["group_members"] or 1}
    if verdict != "GONE":
        # Missing or contradictory evidence is not death: the identity and the
        # lease stay for a human instead of releasing a live process' claim.
        _mark_lease_pending(platform_factory, lease_id, lease_owner, startup_key)
        return {"reconciled": False, "state": "unverified", "facts": facts}

    if lease_id and lease_owner:
        try:
            with platform_factory.begin() as db:
                ResourceScheduler().release(db, lease_id, lease_owner, reconciled=True)
        except Exception as exc:
            logger.warning("tela_reconcile_lease_release_failed lease_id=%s err=%s", lease_id, exc)
            _mark_lease_pending(platform_factory, lease_id, lease_owner, startup_key)
            return {"reconciled": False, "state": "unverified", "facts": facts}
    if startup_key:
        try:
            with platform_factory.begin() as db:
                row = db.get(AppSetting, startup_key)
                if row and isinstance(row.value, dict):
                    row.value = {**row.value, "stage": "STOPPED", "stopped_at": utcnow().isoformat()}
        except Exception:
            pass
    _clear_runtime_state(data_dir)
    return {"reconciled": True, "state": "stopped", "job_name": job_name}


@contextmanager
def managed_tela_server(
    platform_factory,
    settings,
    *,
    purpose: str,
    owner: str,
    acquire_lease: bool = True,
    existing_lease_id: str | None = None,
    budget_mb: int = 16384,
    vram_budget: str | None = None,
    startup_timeout_s: float = 240.0,
    on_lease_acquired: Callable[[str, str], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    frozen_runtime: dict[str, Any] | None = None,
):
    """Start one managed loopback ``tela serve`` instance, keep alive across calls, then stop cleanly."""
    with platform_factory() as db:
        readiness = tela_machine_readiness(db, settings)
    mie = (frozen_runtime or {}).get("protocol") == MIE_TELA_PROTOCOL
    cap_key = "continuity" if mie else ("post_upscale" if purpose == "tela_upscale" else "ref2va_independent")
    cap = (readiness.get("capabilities") or {}).get(cap_key) or {}
    if not cap.get("available"):
        blockers = cap.get("blockers") or readiness.get("blockers") or []
        code = (
            str((blockers[0] or {}).get("code") or "TELA_BACKEND_UNAVAILABLE")
            if blockers
            else "TELA_BACKEND_UNAVAILABLE"
        )
        detail = (
            str((blockers[0] or {}).get("detail") or "Tela 运行环境未就绪。")
            if blockers
            else "Tela 运行环境未就绪。"
        )
        raise HTTPException(409, {"code": code, "message": detail, "blockers": blockers})

    mie_paths = {}
    if mie:
        from shine.tela.binding import frozen_h3_runtime
        from shine.tela.mie_runtime import resolve_mie_weights

        drift = h3_runtime_drift(frozen_runtime, frozen_h3_runtime(readiness, mie=True))
        if purpose != "tela_h3" or drift:
            raise HTTPException(409, {
                "code": "TELA_MIE_RUNTIME_DRIFT", "message": "已冻结的 Mie-Tela 与本机环境不同，请重新排片。",
                "drift": drift,
            })
        try:
            mie_paths = resolve_mie_weights(readiness)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, {"code": "TELA_MIE_WEIGHTS_DRIFT", "message": str(exc)}) from exc

    # Retire any idle Director7 ComfyUI image renderer before acquiring GPU.
    try:
        from shine.foundation.runtime import retire_idle_director7_image_renderer

        with platform_factory() as db:
            from shine.comfyops.setup_summary import resolve_installation

            sel = resolve_installation(db, settings).get("selected") or {}
        retire_idle_director7_image_renderer(platform_factory, settings, sel.get("instance_id"))
    except Exception:
        pass

    lease_owner = owner if ":" in owner else f"tela:{owner}"
    lease_id: str | None = existing_lease_id
    borrowed_owner: str | None = None
    if not acquire_lease and lease_id is None:
        # A caller that already holds the GPU lease (post-enhancement borrows the
        # relay slot) binds this instance to it, so its submissions and publications
        # can still prove they own the GPU.
        from shine.comfyops.scheduler import CURRENT_RESOURCE

        lease_id = CURRENT_RESOURCE.get()
    if not acquire_lease and lease_id:
        from shine.comfyops.models import ResourceLease

        with platform_factory() as db:
            row = db.get(ResourceLease, lease_id)
        borrowed_owner = row.owner if row is not None else None
    scheduler = ResourceScheduler()
    if acquire_lease:
        with platform_factory.begin() as db:
            row = scheduler.enqueue(db, lease_owner, budget_mb, True, 10)
            lease_id = row.id
        with platform_factory() as db:
            admitted = scheduler.admit(db, lease_id)
        if not admitted:
            with platform_factory.begin() as db:
                scheduler.release(db, lease_id, lease_owner)
            raise HTTPException(409, "GPU_BUSY_RETRY_OR_QUEUE")

    acquired_here = bool(acquire_lease)
    startup_key = f"{TELA_STARTUP_KEY_PREFIX}{purpose}"

    def _prelaunch(step):
        """Nothing has started yet, so any failure here must settle the lease just taken."""
        try:
            return step()
        except BaseException:
            _settle_unstarted_lease(platform_factory, scheduler, lease_id, lease_owner, acquired_here)
            raise

    if acquired_here and lease_id is not None and on_lease_acquired is not None:
        _prelaunch(lambda: on_lease_acquired(lease_id, lease_owner))

    startup_id = uuid.uuid4().hex
    port = _prelaunch(_pick_free_loopback_port)
    runtime_root = Path(settings.data_dir) / "tela-runtime"
    work_dir = runtime_root / "work" / startup_id[:12]
    _prelaunch(lambda: work_dir.mkdir(parents=True, exist_ok=True))
    log_dir = runtime_root / "logs"
    _prelaunch(lambda: log_dir.mkdir(parents=True, exist_ok=True))
    log_path = log_dir / f"tela-{purpose}-{startup_id[:8]}.log"

    api_key = secrets.token_urlsafe(32)

    def _launch_spec():
        if mie:
            from shine.tela.mie_runtime import native_mie_launch_spec

            with platform_factory() as db:
                return native_mie_launch_spec(
                    db, settings, readiness, work_dir=work_dir, port=port, paths=mie_paths, token=api_key,
                )
        return build_tela_serve_spec(
            readiness, purpose=purpose, port=port, work_dir=work_dir, vram_budget=vram_budget,
        )

    spec = _prelaunch(_launch_spec)
    if mie:
        log_path = Path(spec["log_file"])
    secret_ref = _prelaunch(lambda: _store_instance_secret(settings, purpose, api_key))
    clean = _prelaunch(lambda: _clean_tela_env(
        work_dir if mie else runtime_root,
        comfy_models_root=readiness.get("comfy_models_root"),
        api_key=api_key,
        ffmpeg_path=getattr(settings, "ffmpeg_path", None),
    ))
    env = dict(clean)
    if mie:
        # The offline controls belong to the selected native route; inheriting
        # the host's launch paths must not re-enable proxies or remote tokens.
        keep = {
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "HF_TOKEN",
            "HUGGING_FACE_HUB_TOKEN", "CIVITAI_TOKEN", "TELA_LISTEN",
            "TELA_CORS_ORIGIN", "TELA_ALLOW_LOCAL_PATHS", "TELA_WORK_DIR",
            "TELA_CUDA_DYLIB", "TELA_REMOTE_URL", "TELA_RUNTIME_BIN", "TELA_RUNTIME_TAG",
        }
        env = {
            **{key: value for key, value in spec["env_base"].items() if key.upper() not in keep
               and not key.upper().startswith("TELA_")},
            **{key: value for key, value in clean.items() if key.upper() in
               {"NO_PROXY", "TELA_OFFLINE", "TELA_CACHE", "TELA_SPILL_DIR", "TELA_MODELS", "TELA_FFMPEG"}},
            **{key: value for key, value in spec["env_base"].items() if key in {"TELA_EXECUTABLE", "TELA_HOME"}},
        }

    job_name = f"Local\\ShineTelaHandoff-{uuid.uuid4().hex}"
    base_url = f"http://127.0.0.1:{port}"
    if mie:
        from shine.manual4.comfy.client import M4ComfyClient

        handoff = _prelaunch(lambda: M4ComfyClient(base_url, timeout_s=30.0))
        client = _prelaunch(lambda: ComfyUIClient(base_url, timeout_s=60.0, trust_env=False))
    else:
        handoff = None
        client = _prelaunch(lambda: TelaClient(base_url, api_key=api_key))

    stop_hb = threading.Event()
    hb_errors: list[str] = []

    def _pulse() -> None:
        while not stop_hb.wait(HEARTBEAT_INTERVAL_S):
            try:
                if acquire_lease and lease_id:
                    with platform_factory.begin() as db:
                        scheduler.heartbeat(db, lease_id, lease_owner)
                if on_heartbeat is not None:
                    on_heartbeat()
            except Exception as exc:
                hb_errors.append(type(exc).__name__)
                logger.warning("tela_lease_heartbeat_error lease_id=%s err=%s", lease_id, exc)
                stop_hb.set()

    hb_thread = threading.Thread(target=_pulse, name="shine-tela-lease-heartbeat", daemon=True)

    group: OwnedProcessGroup | None = None
    proc: subprocess.Popen[bytes] | None = None
    log_handle = None
    pid: int | None = None
    birth: str | None = None
    stopped_cleanly = False
    ready_proven = False

    record_base: dict[str, Any] = {
        "startup_id": startup_id,
        "service_id": f"tela-{purpose}",
        "purpose": purpose,
        "engine": "tela",
        **({"protocol": MIE_TELA_PROTOCOL} if mie else {}),
        "stage": "INTENT",
        "port": port,
        "lease_id": lease_id,
        "config_sha256": spec["config_sha256"],
        "secret_ref": secret_ref,
        "log_file": str(log_path),
        "recorded_at": utcnow().isoformat(),
    }
    _prelaunch(lambda: _upsert_startup_record(platform_factory, startup_key, record_base))
    _prelaunch(hb_thread.start)

    try:
        if os.name in {"nt", "posix"}:
            group = OwnedProcessGroup.launch(
                spec["argv"],
                cwd=Path(spec["cwd"]),
                env=env,
                pinned_files=spec["pinned_files"],
                job_name=job_name,
                **({"expected_digests": spec["expected_digests"]} if mie else {}),
            )
            pid = int(group.pid)
            birth = process_identity(pid)
        else:
            log_handle = log_path.open("wb")
            proc = subprocess.Popen(
                spec["argv"],
                cwd=spec["cwd"],
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
            pid = int(proc.pid)
            birth = str(pid)

        launched_record = {
            **record_base,
            "stage": "LAUNCHED",
            "process": {"pid": pid, "birth": birth, "job_name": job_name},
        }
        _upsert_startup_record(platform_factory, startup_key, launched_record)
        _write_runtime_state(
            Path(settings.data_dir),
            {
                "startup_id": startup_id,
                "startup_key": startup_key,
                "purpose": purpose,
                "job_name": job_name,
                "pid": pid,
                "birth": birth,
                "port": port,
                "lease_id": lease_id,
                "lease_owner": lease_owner if acquire_lease else borrowed_owner,
                "config_sha256": spec["config_sha256"],
                "recorded_at": utcnow().isoformat(),
            },
        )

        # Wait until /readyz returns 200 and ownership is verified.
        deadline = time.monotonic() + startup_timeout_s
        while True:
            if group is not None:
                rc = group.exit_code_if_stopped()
                if rc is not None:
                    raise HTTPException(
                        503,
                        {"code": "TELA_START_EXITED", "message": f"Tela 服务启动失败并提前退出（exit={rc}）。"},
                    )
            elif proc is not None and proc.poll() is not None:
                raise HTTPException(
                    503,
                    {
                        "code": "TELA_START_EXITED",
                        "message": f"Tela 服务启动失败并提前退出（exit={proc.returncode}）。",
                    },
                )
            try:
                if handoff is not None:
                    handoff.system_stats(timeout_s=3.0)
                    ready = True
                else:
                    ready, _ = client.readyz()
                if ready:
                    listener_pid = None
                    if os.name in {"nt", "posix"}:
                        listener_pid = windows_loopback_listener_pid(port)
                        listener_birth = process_identity(listener_pid) if listener_pid else None
                        if not (
                            listener_pid
                            and listener_birth
                            and inspect_named_group(job_name, listener_pid, listener_birth)
                        ):
                            raise HTTPException(
                                409,
                                {
                                    "code": "TELA_LISTENER_OWNERSHIP_UNVERIFIED",
                                    "message": f"端口 {port} 上的监听进程无法证明属于本次受管 Tela 实例。",
                                },
                            )
                    if handoff is not None:
                        required = {
                            "MieTelaH3Models", "MieTelaRef2VAReferences", "MieTelaSegmentSamplerV1",
                            "MieTelaPrepareContinuation", "LatentCut", "SaveLatent",
                        }
                        if not required.issubset(client.object_info()):
                            raise HTTPException(409, {
                                "code": "TELA_MIE_HOST_INCOMPATIBLE",
                                "message": "已验证的 Mie-Tela 接续节点未在本机 H3 图宿主加载，请检查启动日志。",
                            })
                        resumed = handoff.handoff_resume(api_key)
                        if resumed.get("pid") != listener_pid:
                            raise HTTPException(409, {
                                "code": "TELA_LISTENER_OWNERSHIP_UNVERIFIED", "message": "Mie-Tela 图宿主身份不一致。",
                            })
                    break
            except HTTPException:
                raise
            except Exception:
                pass
            if time.monotonic() >= deadline:
                raise HTTPException(
                    504,
                    {"code": "TELA_START_TIMEOUT", "message": f"Tela 服务在 {int(startup_timeout_s)} 秒内未就绪。"},
                )
            time.sleep(0.5)

        running_record = {**launched_record, "stage": "RUNNING"}
        _upsert_startup_record(platform_factory, startup_key, running_record)
        ready_proven = True

        yield ManagedTelaInstance(
            startup_id=startup_id,
            purpose=purpose,
            base_url=base_url,
            port=port,
            config_sha256=spec["config_sha256"],
            job_name=job_name,
            pid=pid,
            birth=birth,
            client=client,
            spec=spec,
            lease_id=lease_id,
            lease_owner=lease_owner if acquired_here else borrowed_owner,
        )
    finally:
        stop_hb.set()
        hb_thread.join(timeout=2)
        if ready_proven:
            try:
                if handoff is not None:
                    handoff.handoff_drain(api_key)
                    client.free_models()
                else:
                    client.free_vram()
            except Exception:
                pass
        try:
            if group is not None:
                ev = group.terminate(timeout=15)
                stopped_cleanly = ev.get("active_processes") == 0
            elif proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                stopped_cleanly = proc.poll() is not None
            else:
                stopped_cleanly = True
        except Exception as exc:
            logger.warning("tela_terminate_failed job_name=%s err=%s", job_name, exc)
            stopped_cleanly = False
        finally:
            if log_handle is not None:
                try:
                    log_handle.close()
                except Exception:
                    pass

        if stopped_cleanly and os.name in {"nt", "posix"} and group is not None:
            # A terminate receipt alone does not prove this recorded instance
            # and its loopback transport are both gone.
            stopped_cleanly = _await_windows_exit({
                "pid": pid, "birth": birth, "job_name": job_name, "port": port,
            })

        effective_owner = lease_owner if acquired_here else borrowed_owner
        needs_reconcile = not stopped_cleanly or bool(hb_errors)
        if not needs_reconcile and acquired_here and lease_id:
            try:
                with platform_factory.begin() as db:
                    scheduler.release(db, lease_id, lease_owner)
            except Exception as exc:
                logger.warning("tela_lease_release_failed lease_id=%s err=%s", lease_id, exc)
                needs_reconcile = True
        if needs_reconcile:
            # A borrowed RelayVSR lease must not be released by its outer
            # owner while there is no proof our child renderer is gone.
            _mark_lease_pending(platform_factory, lease_id or "", effective_owner or "", startup_key)
        else:
            _clear_runtime_state(Path(settings.data_dir))

        try:
            _upsert_startup_record(
                platform_factory,
                startup_key,
                {
                    **record_base,
                    "stage": "RECONCILE_REQUIRED" if needs_reconcile else "STOPPED",
                    "process": {"pid": pid, "birth": birth, "job_name": job_name},
                    **({"reconcile_reason": "PROCESS_OR_LEASE_STATE_UNPROVEN"} if needs_reconcile
                       else {"stopped_at": utcnow().isoformat()}),
                },
            )
        except Exception:
            pass
