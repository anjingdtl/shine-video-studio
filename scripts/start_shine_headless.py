"""Headless Linux/Colab launcher for Shine Video Studio (API + Workers + Tunnel).

No frontend/Vite server is started. Designed for remote agent invocation over
an authenticated HTTPS tunnel (e.g. Cloudflare Quick Tunnel + Bearer token)
while preserving every Shine single-authority invariant (adoption, managed
recipe, service validation, runtime activation, and verified process teardown).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)


def _has_nvidia_gpu() -> bool:
    if not shutil.which("nvidia-smi"):
        return False
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return res.returncode == 0 and bool(res.stdout.strip())
    except OSError:
        return False


def _pick_free_port(preferred: int) -> int:
    for candidate in range(preferred, min(preferred + 64, 65535)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _run_migrations(env: dict[str, str]) -> None:
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(BACKEND_DIR / "alembic.ini"), "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Alembic migration failed:\n{res.stdout}\n{res.stderr}")


def _adopted_weights_mtime_drifted(db) -> bool:
    """Return True if the active adopted instance has weight mtime_ns drift on disk.

    On Colab, the SQLite ledger persists on Google Drive while /content/ComfyUI/models
    is re-downloaded onto a fresh ephemeral VM with new mtime_ns timestamps. Detecting
    drift via fast stat() syscalls lets bootstrap re-adopt once and seal today's mtime_ns
    so uvicorn and background workers never rehash 44+ GB on startup.
    """
    from shine.comfyops.adoption import _confirmed_rows_for
    from shine.comfyops.models import ComfyInstance
    from shine.comfyops.runtime_configuration import ACTIVE_KEY
    from shine.models import AppSetting

    active = db.get(AppSetting, ACTIVE_KEY)
    if active is None or not isinstance(active.value, dict):
        return False
    identity = active.value.get("identity")
    instance_id = identity.get("instance_id") if isinstance(identity, dict) else None
    if not instance_id:
        return False
    instance = db.get(ComfyInstance, instance_id)
    if instance is None or not isinstance(instance.payload, dict):
        return False
    adoption = instance.payload.get("adoption") or {}
    for item in _confirmed_rows_for(adoption, "h3"):
        source_raw = item.get("source")
        recorded_mtime = item.get("mtime_ns")
        if not source_raw or recorded_mtime is None:
            continue
        try:
            if Path(source_raw).stat().st_mtime_ns != recorded_mtime:
                return True
        except OSError:
            return True
    return False


def _bootstrap_comfyui_runtime(
    data_dir: Path,
    comfy_root: Path,
    comfy_port: int,
    comfy_python: str | None,
    *,
    skip_service_validation: bool = False,
) -> dict[str, Any]:
    """Adopt, validate, and activate a Linux/Colab ComfyUI installation through Shine's single path."""
    os.environ["SHINE_DATA_DIR"] = str(data_dir)
    os.environ["SHINE_RUNTIME_ENV_PATH"] = str(data_dir / ".env")
    os.environ["SHINE_ENABLE_LOCAL_EXECUTION"] = "1"
    if comfy_python:
        os.environ["SHINE_COMFY_PYTHON"] = comfy_python

    from shine.comfyops import deployment
    from shine.comfyops.adoption import adopt_existing_installation
    from shine.comfyops.existing_installation import inspect, register_verified_packages, verify_models
    from shine.comfyops.runtime_configuration import activate_runtime, runtime_report
    from shine.comfyops.service_validation import validate_services
    from shine.config import Settings
    from shine.db import make_engine, make_session_factory
    from shine.services import add_audit

    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    actor = "colab-agent"
    try:
        with factory() as db:
            mtime_drifted = _adopted_weights_mtime_drifted(db)
            if not mtime_drifted:
                report = runtime_report(db, settings)
                if report.get("status") == "ACTIVE" and (skip_service_validation or report.get("services_verified")):
                    return {"status": "reused_active", "runtime": report}
            else:
                print("      Detected weight mtime_ns drift vs Drive ledger -> refreshing adoption record once.")

        catalog = deployment.load_default_catalog()
        inspected = inspect(str(comfy_root), catalog)
        snapshot = inspected["snapshot"]

        with factory() as db:
            verified = verify_models(inspected, snapshot)
            if verified.get("rejected"):
                raise RuntimeError(f"ComfyUI weight verification rejected files: {verified['rejected']}")
            add_audit(
                db,
                actor,
                "EXISTING_COMFY_INSTALLATION_VERIFIED",
                "deployment",
                inspected["catalog_id"],
                {
                    "root": inspected["root"],
                    "snapshot": snapshot,
                    "software_version_status": inspected["software"]["version_status"],
                    "verified_components": [item["component_id"] for item in verified["verified"]],
                    "rejected_components": [],
                    "verified_files": [
                        {
                            "component_id": item["component_id"],
                            "relative_path": item["relative_path"],
                            "sha256": item["sha256"],
                            "size": item["size"],
                        }
                        for item in verified["verified"]
                    ],
                    "rejected_files": [],
                    "verified_bytes": verified["verified_bytes"],
                    "copied_bytes": 0,
                },
            )
            register_verified_packages(db, verified["verified"], catalog, root=inspected["root"])
            db.commit()

            adopted = adopt_existing_installation(
                db,
                settings,
                project_id=None,
                path=str(comfy_root),
                snapshot=snapshot,
                name="shine-h3",
                port=comfy_port,
                actor=actor,
                capability="h3",
                catalog=catalog,
                inspected=inspected,
                verified=verified["verified"],
                refresh_mtimes=mtime_drifted,
            )
            instance_id = adopted["instance_id"]
            generated = deployment.generate_configuration(
                db,
                settings,
                project_id=None,
                instance_name="shine-h3",
                port=comfy_port,
                capability="h3",
                instance_id=instance_id,
            )
            recipe_sha256 = generated["recipe_sha256"]

            validation = None
            if not skip_service_validation:
                validation = validate_services(
                    db,
                    settings,
                    project_id=None,
                    recipe_sha256=recipe_sha256,
                    actor=actor,
                )
            activated = activate_runtime(
                db,
                settings,
                project_id=None,
                recipe_sha256=recipe_sha256,
                actor=actor,
            )
            return {
                "status": "activated",
                "instance_id": instance_id,
                "recipe_sha256": recipe_sha256,
                "validation": validation,
                "runtime": activated,
            }
    finally:
        engine.dispose()


def _bootstrap_tela_runtime(data_dir: Path, tela_path: Path) -> dict[str, Any]:
    """Bind external Tela binary and install pinned Mie-Tela adapter through Shine's single path."""
    os.environ["SHINE_DATA_DIR"] = str(data_dir)
    os.environ["SHINE_RUNTIME_ENV_PATH"] = str(data_dir / ".env")

    from shine.config import Settings
    from shine.db import make_engine, make_session_factory
    from shine.tela.binding import bind_tela_installation, resolve_tela_executable
    from shine.tela.mie_runtime import install_mie_package, mie_capability

    exe = resolve_tela_executable(tela_path)
    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    try:
        with factory.begin() as db:
            facts = bind_tela_installation(db, exe, actor="colab-agent")
        mie_nodes = install_mie_package(data_dir)
        cap = mie_capability(data_dir, facts)
        return {
            "executable_path": facts.get("executable_path"),
            "version": facts.get("version"),
            "abi_version": facts.get("abi_version"),
            "gpu_ok": facts.get("gpu_ok"),
            "mie_nodes": str(mie_nodes),
            "mie_status": cap.get("status"),
            "mie_blockers": cap.get("blockers") or [],
        }
    finally:
        engine.dispose()


def _wait_health(
    api_url: str,
    timeout_s: float = 120.0,
    *,
    proc: subprocess.Popen | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            tail = ""
            if log_path is not None and log_path.is_file():
                tail = "\n" + log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            raise RuntimeError(f"Shine API exited early (code={proc.returncode}){tail}")
        remaining = max(1.0, deadline - time.monotonic())
        try:
            with urllib.request.urlopen(f"{api_url}/health", timeout=min(15.0, remaining)) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Shine API failed to become healthy within {timeout_s}s: {last_err}")


def _wait_cloudflared_url(log_path: Path, proc: subprocess.Popen, timeout_s: float = 35.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
            raise RuntimeError(f"cloudflared exited early (code={proc.returncode}):\n{text[-1200:]}")
        if log_path.is_file():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            match = _TRYCLOUDFLARE_RE.search(text)
            if match:
                return match.group(0)
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for cloudflared tunnel URL (see {log_path})")


def _spawn_logged(argv: list[str], *, cwd: Path, env: dict[str, str], log_path: Path) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("ab")
    try:
        return subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"),
        )
    finally:
        log_handle.close()


def _stop_stack(data_dir: Path) -> int:
    from shine.comfyops.installer import process_identity

    state_file = data_dir / "headless_stack.json"
    if not state_file.is_file():
        print(f"[stop] No headless_stack.json in {data_dir}")
        return 0
    state = json.loads(state_file.read_text(encoding="utf-8"))
    stopped = []
    skipped = []
    for item in reversed(state.get("processes") or []):
        pid = item.get("pid")
        birth = item.get("birth")
        name = item.get("name", "unknown")
        if not isinstance(pid, int) or pid <= 0 or not birth:
            skipped.append((name, pid, "missing_identity"))
            continue
        try:
            current = process_identity(pid)
        except (OSError, ValueError):
            skipped.append((name, pid, "unverifiable"))
            continue
        if current is None:
            continue
        if current != birth:
            skipped.append((name, pid, "pid_recycled"))
            continue
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and process_identity(pid) == birth:
                time.sleep(0.2)
            if process_identity(pid) == birth and os.name != "nt":
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            stopped.append((name, pid))
        except OSError as exc:
            skipped.append((name, pid, str(exc)))
    if not skipped:
        state_file.unlink(missing_ok=True)
    print(json.dumps({"stopped": stopped, "skipped": skipped}, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start or stop headless Shine Video Studio (Linux/Colab)")
    parser.add_argument("--data-dir", required=True, help="Persistent SHINE_DATA_DIR path")
    parser.add_argument("--provider", choices=["auto", "mock", "comfyui"], default="auto")
    parser.add_argument("--comfy-root", default="", help="Path to existing ComfyUI installation")
    parser.add_argument("--comfy-port", type=int, default=8188)
    parser.add_argument("--comfy-python", default="", help="Explicit Python executable for ComfyUI")
    parser.add_argument("--tela-path", default="", help="Optional path to external Tela install dir or binary")
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--token", default="", help="Bearer API token (random 32B generated if omitted)")
    parser.add_argument("--tunnel", choices=["none", "cloudflared"], default="cloudflared")
    parser.add_argument("--no-workers", action="store_true", help="Start API only without background workers")
    parser.add_argument("--skip-service-validation", action="store_true")
    parser.add_argument("--stop", action="store_true", help="Stop an existing headless stack for --data-dir")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    if args.stop:
        return _stop_stack(data_dir)

    # Stop any previous verified stack recorded for this data_dir before starting fresh.
    if (data_dir / "headless_stack.json").is_file():
        _stop_stack(data_dir)

    comfy_root = Path(args.comfy_root).expanduser().resolve() if args.comfy_root else None
    has_gpu = _has_nvidia_gpu()
    if args.provider == "auto":
        provider = "comfyui" if (has_gpu and comfy_root and (comfy_root / "main.py").is_file()) else "mock"
    else:
        provider = args.provider

    token = args.token.strip() or os.getenv("SHINE_API_BEARER_TOKEN", "").strip() or secrets.token_urlsafe(32)
    token_sha = hashlib.sha256(token.encode("utf-8")).hexdigest()
    api_port = _pick_free_port(args.api_port)
    api_url = f"http://127.0.0.1:{api_port}"

    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(BACKEND_DIR),
        "PYTHONUNBUFFERED": "1",
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "no_proxy": "localhost,127.0.0.1,::1",
        "SHINE_DATA_DIR": str(data_dir),
        "SHINE_RUNTIME_ENV_PATH": str(data_dir / ".env"),
        "SHINE_RENDER_PROVIDER": provider,
        "SHINE_COMFYUI_URL": f"http://127.0.0.1:{args.comfy_port}",
        "SHINE_ENABLE_LOCAL_EXECUTION": "1",
        "SHINE_ALLOW_NON_LOOPBACK_API": "1",
        "SHINE_API_TOKEN_SHA256": token_sha,
        "SHINE_OPERATOR_ID": "colab-operator",
        "SHINE_OPERATOR_TOKEN_SHA256": token_sha,
    })
    if args.comfy_python:
        env["SHINE_COMFY_PYTHON"] = args.comfy_python

    print(f"[1/4] Running Alembic migrations for {data_dir} ...")
    _run_migrations(env)

    comfy_bootstrap: dict[str, Any] | None = None
    if provider == "comfyui":
        if not comfy_root or not (comfy_root / "main.py").is_file():
            raise RuntimeError("provider=comfyui requires --comfy-root pointing to a valid ComfyUI directory")
        print(f"[2/4] Adopting & activating ComfyUI at {comfy_root} (port {args.comfy_port}) ...")
        comfy_bootstrap = _bootstrap_comfyui_runtime(
            data_dir,
            comfy_root,
            args.comfy_port,
            args.comfy_python or None,
            skip_service_validation=args.skip_service_validation,
        )
        print(f"      ComfyUI runtime status: {comfy_bootstrap['status']}")
    else:
        print(f"[2/4] Provider is '{provider}' (GPU detected: {has_gpu}) — skipping ComfyUI GPU adoption.")

    tela_bootstrap: dict[str, Any] | None = None
    if args.tela_path:
        tela_target = Path(args.tela_path).expanduser().resolve()
        if tela_target.exists():
            print(f"[2b/4] Binding Tela at {tela_target} & preparing pinned Mie-Tela v0.22.0 ...")
            try:
                tela_bootstrap = _bootstrap_tela_runtime(data_dir, tela_target)
                print(
                    f"       Tela v{tela_bootstrap.get('version')} (ABI {tela_bootstrap.get('abi_version')}, "
                    f"gpu_ok={tela_bootstrap.get('gpu_ok')}, mie={tela_bootstrap.get('mie_status')})"
                )
            except Exception as exc:  # noqa: BLE001 - optional engine must not block ComfyUI startup
                print(f"       [warn] Tela bootstrap skipped/failed: {exc}")
                tela_bootstrap = {"status": "failed", "error": str(exc)}

    from shine.comfyops.installer import process_identity

    logs_dir = data_dir / "logs"
    processes: list[dict[str, Any]] = []

    print(f"[3/4] Starting Shine API on {api_url} ...")
    api_log_path = logs_dir / "api.log"
    api_proc = _spawn_logged(
        [
            sys.executable, "-m", "uvicorn", "shine.main:app",
            "--host", "127.0.0.1", "--port", str(api_port), "--no-proxy-headers",
        ],
        cwd=REPO_ROOT,
        env=env,
        log_path=api_log_path,
    )
    processes.append({"name": "api", "pid": api_proc.pid, "birth": process_identity(api_proc.pid)})
    try:
        health = _wait_health(api_url, proc=api_proc, log_path=api_log_path)
    except Exception:
        if api_proc.poll() is None:
            try:
                if os.name != "nt":
                    os.killpg(os.getpgid(api_proc.pid), signal.SIGTERM)
                else:
                    api_proc.terminate()
                api_proc.wait(timeout=5)
            except Exception:
                api_proc.kill()
        raise
    print(f"      API healthy: provider={health.get('render_provider')} schema={health.get('schema_revision')}")

    if provider == "comfyui" and not args.skip_service_validation:
        print("      Registering & validating canonical Ref2VA workflow profiles ...")
        reg_env = {**env, "SHINE_API_BEARER_TOKEN": token}
        reg = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "register_ref2va_profiles.py"), api_url],
            cwd=str(REPO_ROOT),
            env=reg_env,
            capture_output=True,
            text=True,
            check=False,
        )
        print(reg.stdout.strip())
        if reg.returncode != 0:
            print(f"      [warn] profile registration exited {reg.returncode}: {reg.stderr.strip()[:500]}")

    if not args.no_workers:
        for name, module in (("worker", "shine.worker"), ("worker-m4", "shine.manual4.worker")):
            proc = _spawn_logged(
                [sys.executable, "-m", module],
                cwd=REPO_ROOT,
                env=env,
                log_path=logs_dir / f"{name}.log",
            )
            processes.append({"name": name, "pid": proc.pid, "birth": process_identity(proc.pid)})
        print("      Background workers started (director7/mv + manual4).")

    public_url = api_url
    if args.tunnel == "cloudflared":
        cf_bin = shutil.which("cloudflared")
        if not cf_bin:
            raise RuntimeError("cloudflared binary not found on PATH (use --tunnel none or install cloudflared)")
        print("[4/4] Starting Cloudflare Quick Tunnel ...")
        cf_log = logs_dir / "cloudflared.log"
        cf_log.unlink(missing_ok=True)
        cf_proc = _spawn_logged(
            [cf_bin, "tunnel", "--url", api_url, "--no-autoupdate"],
            cwd=REPO_ROOT,
            env=env,
            log_path=cf_log,
        )
        processes.append({"name": "cloudflared", "pid": cf_proc.pid, "birth": process_identity(cf_proc.pid)})
        public_url = _wait_cloudflared_url(cf_log, cf_proc)
        print(f"      Tunnel live: {public_url}")
    else:
        print("[4/4] Tunnel disabled (--tunnel none); API listening on loopback only.")

    stack_record = {
        "data_dir": str(data_dir),
        "provider": provider,
        "has_gpu": has_gpu,
        "api_url": api_url,
        "public_url": public_url,
        "api_port": api_port,
        "comfy_root": str(comfy_root) if comfy_root else None,
        "comfy_port": args.comfy_port if provider == "comfyui" else None,
        "tela": tela_bootstrap,
        "processes": processes,
        "logs_dir": str(logs_dir),
    }
    _write_private_json(data_dir / "headless_stack.json", stack_record)
    _write_private_json(
        data_dir / "colab_connection.json",
        {
            "endpoint_url": public_url,
            "bearer_token": token,
            "provider": provider,
            "has_gpu": has_gpu,
            "api_url": api_url,
        },
    )

    print("\n" + "=" * 72)
    print("SHINE HEADLESS SERVER READY")
    print(f"  SHINE_REMOTE_URL   = {public_url}")
    print(f"  SHINE_REMOTE_TOKEN = {token}")
    print(f"  PROVIDER           = {provider} (GPU={has_gpu})")
    print(f"  DATA_DIR           = {data_dir}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
