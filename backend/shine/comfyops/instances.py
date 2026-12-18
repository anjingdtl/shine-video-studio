"""Controlled instance lifecycle on the existing installation/attempt ledger.

Real subprocesses are opt-in on Windows. All filesystem, command and HTTP production
paths accept Fake runners/clients. No arbitrary command or second task store exists.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from shine.comfy.workflow import graph_hash
from shine.comfyops.installer import (
    CommandExecutor,
    durable_json,
    exclusive_file_lock,
    extract_zip,
    process_identity,
    safe_target,
)
from shine.comfyops.models import ComfyInstance, InstallationAttempt, InstallationPlan, ModelPackage, NodePackage
from shine.comfyops.runtime_dependencies import (
    dependency_commands,
    dependency_lock,
    prepare_build_directories,
    source_build_plans,
    verified_built_wheels,
)
from shine.comfyops.storage import prepare_process_environment, process_environment
from shine.http_env import build_client
from shine.models import utcnow
from shine.services import add_audit, require_project


class InstanceOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,60}$")
    action: str = Field(pattern=r"^(CREATE|INSTALL_NODE|BIND_MODELS|START|STOP|SNAPSHOT|RESTORE|ROLLBACK)$")
    mode: str = Field(default="fake", pattern=r"^(fake|local)$")
    port: int = Field(default=8190, ge=1024, le=65535)
    source_package_id: str | None = None
    package_ids: list[str] = Field(default_factory=list)
    snapshot_id: str | None = None
    model_bindings: dict[str, str] = Field(default_factory=dict)
    risk_confirmed: bool = False


def package(db, identity):
    row = db.get(ModelPackage, identity) or db.get(NodePackage, identity)
    if not row:
        raise HTTPException(409, "PACKAGE_MISSING")
    if row.payload["license_id"].lower() in {"unknown", "unverified"}:
        raise HTTPException(409, "LICENSE_NOT_APPROVED")
    if row.payload["usage"] == "commercial" and "research" in row.payload["license_id"].lower():
        raise HTTPException(409, "LICENSE_NOT_APPROVED")
    if row.status != "FILES_VERIFIED_PENDING_RUNTIME":
        raise HTTPException(409, "PACKAGE_FILES_NOT_VERIFIED")
    return row


def relocated_managed_root(instance, expected_root) -> bool:
    """Whether a managed row's recorded root differs from *expected_root* only
    because the data directory moved.

    The row still carries this workbench's own ladder shape -
    ``…/instances/<name>`` - so it is our own instance recorded under a
    previous data directory, and the current anchor says where the
    installation lives now.  Adopted (external) installations never qualify:
    their root is the user's own path and must keep matching exactly.
    """
    from pathlib import Path as _Path

    payload = instance.payload or {}
    recorded = _Path(payload.get("root", "") or "")
    if not str(recorded) or payload.get("adopted"):
        return False
    try:
        if recorded.resolve() == _Path(expected_root).resolve():
            return False  # not relocated: the ordinary exact comparison applies
    except OSError:
        return False
    return recorded.name == payload.get("name") and recorded.parent.name == "instances"


def instance_root(settings, name, mode):
    return safe_target(settings.comfyops_dir / ("fake-instances" if mode == "fake" else "instances"), name)


def instance_identity(mode, port):
    return str(uuid5(NAMESPACE_URL, f"shine-comfy-instance:{mode}:http://127.0.0.1:{port}"))


def adopted_instance_identity(root) -> str:
    """The stable identity of one *physical* external installation (R5 B1).

    A confirmed external ComfyUI is identified by its root directory, not by
    the port it happens to serve on: the port is a migratable endpoint, the
    installation is the machine fact.  Windows case semantics are applied so
    ``F:\\Comfy`` and ``f:\\comfy`` are one identity (INV-13).  Historical
    port-keyed rows keep their own ids; this identity is only used for rows
    that never had a ledger identity before, and as a lookup alias.
    """
    normalized = os.path.normcase(str(Path(root).resolve()))
    return str(uuid5(NAMESPACE_URL, f"shine-comfy-adopted:{normalized}"))


def installation_identity_matches(instance, port) -> bool:
    """One predicate for every enforcement point (R5 B1).

    A row proves it owns this endpoint either the legacy way (its id is the
    port identity and it has not moved away) or the stable way (it is an
    adopted installation whose recorded endpoint is this port).  The physical
    root is checked separately by each caller against the recipe/binding it is
    about to use.
    """
    if instance is None:
        return False
    payload = instance.payload if isinstance(instance.payload, dict) else {}
    if payload.get("adopted"):
        return payload.get("port") == port
    if instance.id == instance_identity("local", port):
        recorded = payload.get("port")
        return recorded is None or recorded == port
    return False


def find_adopted_instance(db, root, port=None):
    """The one ledger row of a physical installation, whatever port it was confirmed on.

    Lookup order: the stable root identity, then any historical adopted row
    whose root resolves to the same directory (a port-keyed legacy row keeps
    its id).  When several legacy rows share the root, the one matching the
    requested endpoint wins, then a deterministic id order — never the
    arbitrary iteration order of the table.
    """
    resolved = Path(root).resolve()
    row = db.get(ComfyInstance, adopted_instance_identity(resolved))
    if row is not None and isinstance(row.payload, dict) and row.payload.get("adopted"):
        return row
    matches = []
    for candidate in db.scalars(select(ComfyInstance)):
        payload = candidate.payload if isinstance(candidate.payload, dict) else {}
        if not payload.get("adopted") or not payload.get("root"):
            continue
        try:
            if Path(payload["root"]).resolve() == resolved:
                matches.append(candidate)
        except OSError:
            continue
    if not matches:
        return None
    if port is not None:
        for candidate in matches:
            if candidate.payload.get("port") == port:
                return candidate
    return sorted(matches, key=lambda candidate: candidate.id)[0]


def confirmation_sort_key(db, row) -> str:
    """最近一次显式确认的时间序（收编/实例操作都会留下 attempt）。

    同一端点存在多个声明时，最近一次用户确认优先；没有 attempt 的历史行
    排在最后。键是稳定字符串，与遍历顺序无关。
    """
    from shine.comfyops.models import InstallationAttempt

    payload = row.payload if row is not None and isinstance(row.payload, dict) else {}
    attempt = db.get(InstallationAttempt, payload.get("last_attempt")) if payload.get("last_attempt") else None
    created = getattr(attempt, "created_at", None)
    return created.isoformat() if created is not None else ""


def _payload_runtime_binding_sha256(instance_id: str, payload: dict, *, capability: str = "h3") -> str:
    if not isinstance(payload, dict) or not payload.get("adopted"):
        return graph_hash(payload) if isinstance(payload, dict) else ""
    adoption = payload.get("adoption") or {}
    files = [
        {
            "component_id": row.get("component_id"),
            "relative_path": row.get("relative_path"),
            "sha256": row.get("sha256"),
            "size": row.get("size"),
            "capability": row.get("capability") or capability,
        }
        for row in (adoption.get("verified_files") or [])
        if (row.get("capability") or "h3") == capability
    ]
    if capability == "h3" and not files:
        files = [
            {
                "component_id": row.get("component_id"),
                "relative_path": row.get("relative_path"),
                "sha256": row.get("sha256"),
                "size": row.get("size"),
                "capability": "h3",
            }
            for row in (adoption.get("verified_h3_files") or [])
        ]
    files.sort(key=lambda row: (str(row.get("component_id") or ""), str(row.get("relative_path") or "")))
    return graph_hash({
        "id": instance_id,
        "managed": bool(payload.get("managed")),
        "adopted": True,
        "port": payload.get("port"),
        "root": payload.get("root"),
        "python": payload.get("python"),
        "python_sha256": adoption.get("python_sha256"),
        "source_revision": adoption.get("source_revision"),
        "node_fingerprints": adoption.get("node_fingerprints") or {},
        "capability": capability,
        "files": files,
    })


def runtime_binding_sha256(instance, *, capability: str = "h3") -> str:
    """Canonical digest of the instance facts that one capability's recipe depends on.

    Adding another capability's weight evidence (e.g. Qwen Image on an
    already-adopted H3 installation) updates the instance ledger row, but does
    not invalidate the H3 recipe or service seal unless H3 weights, endpoint,
    interpreter, revision, or nodes actually changed.
    """
    payload = instance.payload if instance is not None and isinstance(instance.payload, dict) else {}
    if not payload.get("adopted"):
        return str(getattr(instance, "sha256", "") or "")
    return _payload_runtime_binding_sha256(instance.id, payload, capability=capability)


def installation_binding_matches(db, instance, expected_sha256: str | None, *, capability: str = "h3") -> bool:
    """One verdict for recipe identity, H3 startup, continuation, and resource pins.

    Accepts the current capability-scoped binding digest, the current full row
    digest, or a completed real adoption attempt's historical row digest on the
    same installation when that attempt's capability-scoped binding facts still
    equal the current installation's.
    """
    if (instance is None or not isinstance(expected_sha256, str) or not expected_sha256
            or not isinstance(instance.payload, dict)
            or instance.sha256 != graph_hash(instance.payload)):
        return False
    current_binding = runtime_binding_sha256(instance, capability=capability)
    if expected_sha256 in {instance.sha256, current_binding}:
        return True
    if not instance.payload.get("adopted") or db is None:
        return False
    rows = db.execute(
        select(InstallationAttempt, InstallationPlan)
        .join(InstallationPlan, InstallationAttempt.plan_id == InstallationPlan.id)
        .where(InstallationAttempt.status == "COMPLETED")
    ).all()
    for attempt, plan in rows:
        if (not isinstance(plan.payload, dict) or plan.sha256 != graph_hash(plan.payload)
                or plan.payload.get("instance_id") != instance.id):
            continue
        if (not isinstance(attempt.payload, dict) or attempt.sha256 != graph_hash(attempt.payload)
                or attempt.payload.get("is_mock", True)):
            continue
        result = attempt.payload.get("result")
        if not isinstance(result, dict) or not result.get("adopted"):
            continue
        if graph_hash(result) == expected_sha256:
            if _payload_runtime_binding_sha256(instance.id, result, capability=capability) == current_binding:
                return True
    return False


def find_instance_by_endpoint(db, port, *, instance_name=None):
    """The installation row a configuration request is really about (R5 B1).

    The legacy port identity is tried first; adopted rows recorded under the
    stable root identity are found by their endpoint.  A name preference
    disambiguates when several rows claim the same port; an ambiguous answer
    is None so the caller refuses by name instead of guessing.
    """
    matches = []
    legacy = db.get(ComfyInstance, instance_identity("local", port))
    if legacy is not None and installation_identity_matches(legacy, port):
        matches.append(legacy)
    for candidate in db.scalars(select(ComfyInstance)):
        payload = candidate.payload if isinstance(candidate.payload, dict) else {}
        if payload.get("adopted") and payload.get("port") == port:
            if legacy is None or candidate.id != legacy.id:
                matches.append(candidate)
    if instance_name:
        named = [row for row in matches
                 if isinstance(row.payload, dict) and row.payload.get("name") == instance_name]
        if named:
            matches = named
    if len(matches) > 1:
        # 多个行声明同一端点：最近一次显式确认优先；旧行保留历史，
        # 但其端点声明已被新确认取代。稳定 root 身份行先于历史端口行。
        def rank(row):
            payload = row.payload if isinstance(row.payload, dict) else {}
            stable = bool(payload.get("root")) and row.id == adopted_instance_identity(payload["root"])
            return (stable, confirmation_sort_key(db, row))

        matches = sorted(matches, key=rank, reverse=True)
        top, second = matches[0], matches[1]
        if rank(top) > rank(second):
            return top
        return None
    return matches[0] if len(matches) == 1 else None


def tree_manifest(root):
    if not root.is_dir():
        raise ValueError("INSTANCE_FILES_MISSING")
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("INSTANCE_SYMLINK_FORBIDDEN")
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_file():
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def plan_operation(db, settings, body):
    # 机器级实例计划允许没有关联作品（空库整备）；有作品时仍核验归属。
    if body.project_id is not None:
        require_project(db, body.project_id)
    if body.mode == 'local':
        from shine.comfyops.storage import require_storage
        require_storage(settings)
    root = instance_root(settings, body.name, body.mode)
    identity = instance_identity(body.mode, body.port)
    instance = db.get(ComfyInstance, identity)
    if instance and instance.payload.get("managed") and instance.payload.get("root") != str(root):
        raise HTTPException(409, "INSTANCE_IDENTITY_CHANGED")
    if body.action == "CREATE":
        if (instance and instance.status != "ROLLED_BACK") or root.exists() or not body.source_package_id:
            raise HTTPException(409, "INSTANCE_EXISTS_OR_SOURCE_REQUIRED")
    elif not instance or not instance.payload.get("managed"):
        raise HTTPException(409, "EXTERNAL_INSTANCE_PROTECTED")
    elif instance.payload["port"] != body.port:
        raise HTTPException(409, "INSTANCE_PORT_CHANGED")
    ids = list(
        dict.fromkeys([x for x in [body.source_package_id, *body.package_ids, *body.model_bindings.values()] if x])
    )
    packages = []
    for identity_ in ids:
        row = package(db, identity_)
        # Mutable refs, source licenses and every file digest are part of the approved plan.
        packages.append({"id": row.id, "hash": row.sha256, "spec": row.payload})
    if body.action == "INSTALL_NODE" and not body.package_ids:
        raise HTTPException(422, "NODE_PACKAGE_REQUIRED")
    for identity_ in body.model_bindings.values():
        if not db.get(ModelPackage, identity_):
            raise HTTPException(409, "MODEL_PACKAGE_REQUIRED")
    if set(body.model_bindings) - {"checkpoints", "diffusion_models", "vae", "loras", "text_encoders", "pdd_acc"}:
        raise HTTPException(422, "MODEL_BINDING_KIND_INVALID")
    if body.action == "ROLLBACK" and not body.snapshot_id:
        body = body.model_copy(update={"snapshot_id": instance.payload.get("last_attempt")})
    if body.action in {"RESTORE", "ROLLBACK"}:
        snapshot = db.get(InstallationAttempt, body.snapshot_id)
        if (
            not snapshot
            or snapshot.status not in {"SNAPSHOT", "NEEDS_REVIEW"}
            or snapshot.payload.get("instance_id") != identity
        ):
            raise HTTPException(409, "SNAPSHOT_NOT_OWNED")
    tier = "L2" if body.action == "CREATE" else "L3"
    if tier == "L3" and not body.risk_confirmed:
        raise HTTPException(409, "L3_RISK_CONFIRMATION_REQUIRED")
    python = str(Path(sys.executable).resolve())
    workspace_python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    commands = []
    builds = []
    if body.action == "CREATE":
        commands.append([python, "-m", "venv", str(root / ".venv")])
    if body.action in {"CREATE", "INSTALL_NODE"}:
        builds = source_build_plans(root, packages, settings.comfyops_dir / 'isolated-packages', uuid4().hex)
        commands.extend(dependency_commands(root, workspace_python, builds))
    if body.action == "START":
        commands.append(
            [str(workspace_python), str(root / "main.py"), "--listen", "127.0.0.1", "--port", str(body.port)]
        )
    payload = {
        "kind": "INSTANCE_LIFECYCLE",
        "operation": body.model_dump(),
        "instance_id": identity,
        "root": str(root),
        "tier": tier,
        "commands": commands,
        "command_environment": process_environment(root),
        "source_builds": builds,
        "packages": packages,
        "python": python,
        "python_sha256": hashlib.sha256(Path(python).read_bytes()).hexdigest(),
        "instance_hash": instance.sha256 if instance else None,
        "tree_hash": graph_hash(tree_manifest(root)) if root.exists() else None,
        "isolated": True,
        "executor": "FAKE_ONLY" if body.mode == "fake" else "LOCAL_ISOLATED",
    }
    row = InstallationPlan(
        project_id=body.project_id, payload=payload, sha256=graph_hash(payload), status="AWAITING_APPROVAL"
    )
    db.add(row)
    db.flush()
    add_audit(
        db,
        "comfyops",
        "INSTANCE_PLAN_CREATED",
        "installation_plan",
        row.id,
        {"tier": tier, "action": body.action, "hash": row.sha256},
        project_id=body.project_id,
    )
    return row


class ProcessRunner(CommandExecutor):
    is_mock = False
    on_started = None
    last_owner = None
    environment = None

    def child_environment(self):
        patch = dict(self.environment or {})
        if self.environment and self.environment.get('TEMP'):
            # Old approved plans may predate compiler-cache routing. Their
            # existing instance root remains the authority for safe defaults.
            patch = {**prepare_process_environment(Path(self.environment['TEMP']).parent), **patch}
        return {**os.environ, **patch}

    def run(self, args, *, cwd):
        process = subprocess.Popen(
            args, cwd=cwd, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=self.child_environment(),
        )
        self.last_owner = {"pid": process.pid, "birth": process_identity(process.pid)}
        if self.on_started:
            self.on_started(self.last_owner)
        try:
            result = process.wait(timeout=600)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("COMMAND_TIMEOUT_RECONCILIATION_REQUIRED") from exc
        if result:
            raise ValueError("CONTROLLED_COMMAND_FAILED")

    def start(self, args, *, cwd):
        process = subprocess.Popen(
            args, cwd=cwd, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=self.child_environment(),
        )
        birth = process_identity(process.pid)
        if birth is None or process.poll() is not None:
            raise ValueError("INSTANCE_START_FAILED")
        return {"pid": process.pid, "birth": birth}

    def stop(self, owner):
        pid, birth = owner["pid"], owner["birth"]
        if process_identity(pid) is None:
            return
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
            kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x101001, False, pid)
            if not handle:
                raise ValueError("OWNED_PROCESS_UNVERIFIABLE")
            try:
                times = [ctypes.c_ulonglong() for _ in range(4)]
                if (
                    not kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in times))
                    or str(times[0].value) != birth
                ):
                    raise ValueError("OWNED_PROCESS_CHANGED")
                if not kernel.TerminateProcess(handle, 0):
                    raise ValueError("OWNED_PROCESS_STOP_FAILED")
                kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                if kernel.WaitForSingleObject(handle, 5000) != 0:
                    raise ValueError("OWNED_PROCESS_STOP_OUTCOME_UNKNOWN")
            finally:
                kernel.CloseHandle(handle)
        else:
            if not hasattr(os, "pidfd_open"):
                raise ValueError("OWNED_PROCESS_STOP_UNSUPPORTED")
            fd = os.pidfd_open(pid)
            try:
                if process_identity(pid) != birth:
                    raise ValueError("OWNED_PROCESS_CHANGED")
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                import select

                poller = select.poll()
                poller.register(fd, select.POLLIN)
                if not poller.poll(5000):
                    raise ValueError("OWNED_PROCESS_STOP_OUTCOME_UNKNOWN")
            finally:
                os.close(fd)


class FakeCommandRunner:
    is_mock = True

    def __init__(self):
        self.calls = []
        self.owner = None

    def run(self, args, *, cwd):
        self.calls.append(list(args))
        if args[1:3] == ["-m", "venv"]:
            executable = Path(args[-1]) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"FAKE EXECUTABLE - NEVER EXECUTE")

    def start(self, args, *, cwd):
        self.calls.append(list(args))
        self.owner = {"pid": 99999999, "birth": "FAKE", "is_mock": True}
        return self.owner

    def stop(self, owner):
        if owner != self.owner:
            raise ValueError("OWNED_PROCESS_CHANGED")
        self.calls.append(["FAKE_STOP", str(owner["pid"])])
        self.owner = None


def health(port, http):
    base = f"http://127.0.0.1:{port}"
    stats = http.get(base + "/system_stats")
    stats.raise_for_status()
    queue = http.get(base + "/queue")
    queue.raise_for_status()
    return {"stats": stats.json(), "queue": queue.json()}


def require_idle(port, http):
    result = health(port, http)
    if result["queue"].get("queue_running") or result["queue"].get("queue_pending"):
        raise ValueError("INSTANCE_QUEUE_NOT_IDLE")
    return result


def snapshot_tree(root, directory):
    manifest = tree_manifest(root)
    shutil.copytree(root, directory, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if tree_manifest(directory) != manifest:
        raise ValueError("SNAPSHOT_CHANGED_DURING_COPY")
    return manifest


def copy_package(source, target):
    """Only content-verified package files; ZIP traversal and symlinks are denied."""
    if target.exists():
        raise ValueError("NODE_DESTINATION_EXISTS")
    target.mkdir(parents=True)
    files = list(source.iterdir())
    if len(files) == 1 and files[0].suffix == ".zip":
        extract_zip(files[0], target)
        children = list(target.iterdir())
        if len(children) == 1 and children[0].is_dir():
            nested = children[0]
            for path in list(nested.iterdir()):
                shutil.move(str(path), target / path.name)
            nested.rmdir()
    else:
        shutil.copytree(source, target, dirs_exist_ok=True)
    tree_manifest(target)


def _refuse_start_under_managed_lifecycle(factory, installation_id: str) -> None:
    """Refuse a bare-Popen START that would fight a managed renderer.

    The instance-plan START path predates the managed lifecycle: its process
    has no Job Object and no startup record, so neither the H3 nor the image
    runtime can see or release it.  Running it while a managed renderer is
    starting/running on the same installation, or while a GPU lease is held,
    is refused with a named error instead (audit R12).
    """
    from shine.runtime_orchestrator.guard import renderer_lifecycle_guard
    from shine.runtime_orchestrator.identity import installation_activity

    with renderer_lifecycle_guard(installation_id):
        with factory() as db:
            activity = installation_activity(db, installation_id)
        if activity["renderer_state"] in ("IMAGE", "H3", "UNCERTAIN_H3"):
            raise HTTPException(409, "INSTANCE_LIFECYCLE_LOCKED")
        if activity["gpu_leases"]:
            raise HTTPException(409, "INSTANCE_LIFECYCLE_LEASE_ACTIVE")


def approve_lifecycle_plan(db, plan, *, actor: str, evidence: str) -> None:
    """License checks + approval fields, shared by the API grant path and the
    authorized preparation task. The human authorization is the evidence."""
    from datetime import timedelta
    for package in plan.payload["packages"]:
        if package["spec"]["license_id"].lower() in {"unknown", "unverified"}:
            raise HTTPException(409, "LICENSE_NOT_APPROVED")
        if package["spec"]["usage"] == "commercial" and "research" in package["spec"]["license_id"].lower():
            raise HTTPException(409, "LICENSE_NOT_APPROVED")
    plan.status = "APPROVED"
    plan.payload = {
        **plan.payload,
        "approved_by": actor,
        "approval_evidence": evidence,
        "execute_before": (utcnow() + timedelta(minutes=30)).isoformat(),
    }
    plan.sha256 = graph_hash(plan.payload)


def execute_operation(factory, settings, identity, digest, actor, *, runner=None, http=None, checkpoint=None,
                      claim_guard=None):
    checkpoint = checkpoint or (lambda stage: None)
    runner = runner or ProcessRunner()
    http = http or build_client("http://127.0.0.1", 10, follow_redirects=False)
    with factory() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        if claim_guard is not None:
            claim_guard(db)
        plan = db.get(InstallationPlan, identity)
        if not plan or plan.status != "APPROVED" or plan.sha256 != digest or graph_hash(plan.payload) != digest:
            raise HTTPException(409, "INSTALL_APPROVAL_REQUIRED_OR_PLAN_HASH_CHANGED")
        payload = plan.payload
        if payload.get("kind") != "INSTANCE_LIFECYCLE" or payload.get("approved_by") != actor:
            raise HTTPException(403, "INSTANCE_OPERATION_NOT_AUTHORIZED")
        if datetime.fromisoformat(payload["execute_before"]) <= utcnow():
            raise HTTPException(409, "INSTALL_APPROVAL_EXPIRED")
        op = InstanceOperation.model_validate(payload["operation"])
        if runner.is_mock != (op.mode == "fake"):
            raise HTTPException(409, "EXECUTOR_MODE_MISMATCH")
        if not runner.is_mock and (os.name not in {"nt", "posix"} or os.getenv("SHINE_ENABLE_LOCAL_EXECUTION") != "1"):
            raise HTTPException(409, "LOCAL_EXECUTION_NOT_ENABLED")
        root = instance_root(settings, op.name, op.mode)
        if (
            str(root) != payload["root"]
            or hashlib.sha256(Path(payload["python"]).read_bytes()).hexdigest() != payload["python_sha256"]
        ):
            raise HTTPException(409, "INSTANCE_PLAN_CHANGED")
        instance = db.get(ComfyInstance, payload["instance_id"])
        if (instance.sha256 if instance else None) != payload["instance_hash"]:
            raise HTTPException(409, "INSTANCE_PLAN_CHANGED")
        for p in payload["packages"]:
            row = package(db, p["id"])
            if row.sha256 != p["hash"]:
                raise HTTPException(409, "PACKAGE_CHANGED")
        plan.status = "INSTALLING"
        attempt = InstallationAttempt(
            plan_id=identity,
            payload={
                "instance_id": payload["instance_id"],
                "plan_hash": digest,
                "owner_pid": os.getpid(),
                "owner_birth": process_identity(os.getpid()),
                "stage": "INTENT",
            },
            sha256=digest,
            status="SUBMIT_INTENT",
        )
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
        previous = dict(instance.payload) if instance else {}
        if instance is None:
            initial = {
                "managed": True,
                "name": op.name,
                "port": op.port,
                "root": str(root),
                "is_mock": runner.is_mock,
                "last_attempt": attempt_id,
            }
            instance = ComfyInstance(
                id=payload["instance_id"], payload=initial, sha256=graph_hash(initial), status="INSTALLING"
            )
            db.add(instance)
        db.commit()  # durable intent, never automatically replayed after an uncertain command
    checkpoint("INTENT")
    backup = settings.comfyops_dir / "instance-snapshots" / attempt_id
    package_root = settings.comfyops_dir / "isolated-packages"
    root.parent.mkdir(parents=True, exist_ok=True)
    snapshot = None
    command_phase = "FILES"
    result = {
        **previous,
        "managed": True,
        "name": op.name,
        "port": op.port,
        "root": str(root),
        "url": f"http://127.0.0.1:{op.port}",
        "is_mock": runner.is_mock,
    }
    runner.environment = payload.get('command_environment', process_environment(root))
    try:
        with exclusive_file_lock(root.with_suffix(".lock")):
            if root.exists() and graph_hash(tree_manifest(root)) != payload["tree_hash"]:
                raise ValueError("INSTANCE_FILES_CHANGED")
            if op.action not in {"CREATE", "ROLLBACK"}:
                if previous.get("process"):
                    require_idle(op.port, http)
                elif op.action == "START" and not runner.is_mock:
                    try:
                        health(op.port, http)
                    except httpx.ConnectError:
                        pass
                    else:
                        raise ValueError("INSTANCE_PORT_ALREADY_OCCUPIED")
                if op.action in {"INSTALL_NODE", "BIND_MODELS", "RESTORE"} and previous.get("process"):
                    raise ValueError("STOP_OWNED_INSTANCE_BEFORE_MUTATION")
                backup.parent.mkdir(parents=True, exist_ok=True)
                snapshot = snapshot_tree(root, backup)
                with factory.begin() as journal_db:
                    entry = journal_db.get(InstallationAttempt, attempt_id)
                    entry.payload = {
                        **entry.payload,
                        "snapshot_path": str(backup),
                        "files": snapshot,
                        "stage": "BACKUP_VERIFIED",
                    }
                checkpoint("BACKUP_VERIFIED")
            # Reverify installed bytes before use; filesystem corruption never borrows package status.
            for p in payload["packages"]:
                from shine.comfyops.installer import ControlledDownloader, PackageFile

                for f in p["spec"]["files"]:
                    if not ControlledDownloader.valid(
                        safe_target(package_root / p["spec"]["name"], f["relative_path"]), PackageFile.model_validate(f)
                    ):
                        raise ValueError("PACKAGE_BYTES_CHANGED")
            if op.action == "CREATE":
                source = next(p for p in payload["packages"] if p["id"] == op.source_package_id)
                copy_package(package_root / source["spec"]["name"], root)
                checkpoint("SOURCE_COPIED")
                if not (root / "main.py").is_file():
                    raise ValueError("COMFY_ENTRYPOINT_MISSING")
            if op.action == "INSTALL_NODE":
                for p in payload["packages"]:
                    if (p["id"] in op.package_ids and p['spec']['kind'] != 'wheel'
                            and not all(f["relative_path"].endswith(".whl") for f in p["spec"]["files"])):
                        copy_package(
                            package_root / p["spec"]["name"], safe_target(root / "custom_nodes", p["spec"]["name"])
                        )
                        result["node_versions"] = {
                            **result.get("node_versions", {}),
                            p["spec"]["name"]: p["spec"]["revision"],
                        }
            if op.action in {"CREATE", "INSTALL_NODE"}:
                builds = payload.get('source_builds', [])
                result["dependency_hash"] = dependency_lock(
                    root, payload["packages"], package_root, pending_builds=bool(builds),
                )
                prepare_build_directories(root, builds)
                for command in payload["commands"]:
                    # The final install sees a new hash-locked manifest containing
                    # the derived source wheels, never an unresolved source input.
                    if (builds and command[1:4] == ['-m', 'pip', 'install']
                            and ('--no-deps' not in command or '--force-reinstall' in command)):
                        built = verified_built_wheels(root, builds)
                        result['dependency_hash'] = dependency_lock(
                            root, payload['packages'], package_root, built_wheels=built,
                        )
                        result['source_builds'] = {
                            'wheels': built, 'python_sha256': payload['python_sha256'],
                            'package_hashes': {p['id']: p['hash'] for p in payload['packages']},
                            'commands': payload['commands'],
                        }
                        durable_json(root / '.shine-source-builds.json', result['source_builds'])
                    command_phase = "COMMAND_RUNNING"

                    def command_started(owner, command=command, command_phase=command_phase):
                        with factory.begin() as command_db:
                            entry = command_db.get(InstallationAttempt, attempt_id)
                            entry.payload = {
                                **entry.payload,
                                "command_owner": owner,
                                "command_phase": command_phase,
                                "argv_hash": graph_hash(command),
                            }

                    runner.on_started = command_started
                    runner.run(command, cwd=root)
                    command_phase = "COMMAND_COMPLETED"
                    checkpoint("COMMAND_COMPLETED")
            elif op.action == "BIND_MODELS":
                bindings = {}
                for kind, package_id in op.model_bindings.items():
                    p = next(p for p in payload["packages"] if p["id"] == package_id)
                    bindings[kind] = str(package_root / p["spec"]["name"])
                durable_json(root / "extra_model_paths.yaml", {"shine": bindings})  # JSON is valid YAML
                result["model_bindings"] = op.model_bindings
            elif op.action == "START":
                if previous.get("process"):
                    raise ValueError("INSTANCE_ALREADY_STARTED")
                # A bare-Popen start is invisible to the managed lifecycle
                # records (no Job Object, no startup record), so it must not
                # race a managed renderer on the same installation (audit R12).
                _refuse_start_under_managed_lifecycle(factory, identity)
                result["process"] = runner.start(payload["commands"][0], cwd=root)
                with factory.begin() as started_db:
                    started = started_db.get(InstallationAttempt, attempt_id)
                    started.payload = {**started.payload, "started_process": result["process"]}
                checkpoint("PROCESS_STARTED")
            elif op.action == "STOP":
                if not previous.get("process"):
                    raise ValueError("OWNED_PROCESS_REQUIRED")
                runner.stop(previous["process"])
                result["process"] = None
            elif op.action == "ROLLBACK":
                with factory() as recovery_db:
                    failed = recovery_db.get(InstallationAttempt, op.snapshot_id)
                    evidence = dict(failed.payload)
                    if failed.status != "NEEDS_REVIEW":
                        raise ValueError("FAILED_ATTEMPT_REQUIRED")
                    owner = evidence.get("command_owner")
                    if owner and not owner.get("is_mock") and process_identity(owner["pid"]) == owner["birth"]:
                        raise ValueError("COMMAND_OWNER_STILL_ACTIVE")
                    if not runner.is_mock and evidence.get("command_phase") == "COMMAND_RUNNING" and not owner:
                        raise ValueError("COMMAND_OWNER_UNVERIFIABLE")
                    if previous.get("process"):
                        raise ValueError("STOP_OWNED_INSTANCE_BEFORE_ROLLBACK")
                    saved_path = evidence.get("snapshot_path")
                    with factory.begin() as journal_db:
                        entry = journal_db.get(InstallationAttempt, attempt_id)
                        entry.payload = {
                            **entry.payload,
                            "snapshot_path": saved_path,
                            "files": evidence.get("files"),
                            "stage": "ROLLBACK_INTENT",
                        }
                    if saved_path:
                        saved = Path(saved_path)
                        if not saved.resolve().is_relative_to(
                            (settings.comfyops_dir / "instance-snapshots").resolve()
                        ):
                            raise ValueError("SNAPSHOT_PATH_INVALID")
                        if tree_manifest(saved) != evidence["files"]:
                            raise ValueError("SNAPSHOT_HASH_CHANGED")
                        if root.exists():
                            shutil.rmtree(root)
                        shutil.copytree(saved, root)
                    elif root.exists():
                        failed_plan = recovery_db.get(InstallationPlan, failed.plan_id)
                        if failed_plan.payload["operation"]["action"] != "CREATE":
                            raise ValueError("BACKUP_UNAVAILABLE_DO_NOT_DELETE_EXISTING_INSTANCE")
                        shutil.rmtree(root)
                    result["process"] = None
            elif op.action == "RESTORE":
                with factory() as db:
                    saved = db.get(InstallationAttempt, op.snapshot_id)
                    restore = Path(saved.payload["snapshot_path"])
                    if not restore.is_relative_to(settings.comfyops_dir / "instance-snapshots"):
                        raise ValueError("SNAPSHOT_PATH_INVALID")
                    if tree_manifest(restore) != saved.payload["files"]:
                        raise ValueError("SNAPSHOT_HASH_CHANGED")
                    replacement = root.with_name(root.name + ".restore-" + attempt_id)
                    shutil.copytree(restore, replacement)
                    old = root.with_name(root.name + ".previous-" + attempt_id)
                    with factory.begin() as journal_db:
                        entry = journal_db.get(InstallationAttempt, attempt_id)
                        entry.payload = {
                            **entry.payload,
                            "swap_paths": [str(replacement), str(old)],
                            "stage": "SWAP_INTENT",
                        }
                    checkpoint("STAGED")
                    os.replace(root, old)
                    checkpoint("OLD_RENAMED")
                    os.replace(replacement, root)
                    checkpoint("NEW_RENAMED")
                    shutil.rmtree(old)
                    checkpoint("CLEANED")
            checkpoint("FILES_COMPLETE")
            result["tree_hash"] = graph_hash(tree_manifest(root)) if root.exists() else None
            result["last_attempt"] = attempt_id
    except Exception as exc:
        # Never assume a timed-out process/command did nothing. Backup and intent remain inspectable.
        with factory.begin() as db:
            failed = db.get(InstallationAttempt, attempt_id)
            failed.status = "NEEDS_REVIEW"
            failed.payload = {
                **failed.payload,
                "error": type(exc).__name__,
                "reason": str(exc),
                "snapshot_path": str(backup) if snapshot else failed.payload.get("snapshot_path"),
                "files": snapshot if snapshot is not None else failed.payload.get("files"),
                "command_phase": command_phase,
                "command_owner": getattr(runner, "last_owner", None),
            }
            current = db.get(ComfyInstance, payload["instance_id"])
            current.payload = {**result, "last_attempt": attempt_id}
            current.sha256, current.status = graph_hash(current.payload), "NEEDS_REVIEW"
            db.get(InstallationPlan, identity).status = "NEEDS_REVIEW"
        raise
    checkpoint("BEFORE_COMMIT")
    with factory.begin() as db:
        instance = db.get(ComfyInstance, payload["instance_id"])
        if not instance:
            instance = ComfyInstance(id=payload["instance_id"], payload={}, sha256=digest, status="CREATED")
            db.add(instance)
        instance.payload, instance.sha256 = result, graph_hash(result)
        instance.status = (
            "ROLLED_BACK"
            if op.action == "ROLLBACK"
            else (
                "MOCK_VERIFIED" if runner.is_mock else "RUNNING_PENDING_HEALTH" if result.get("process") else "STOPPED"
            )
        )
        attempt = db.get(InstallationAttempt, attempt_id)
        attempt.status = "SNAPSHOT" if op.action == "SNAPSHOT" else "COMPLETED"
        attempt.payload = {
            **attempt.payload,
            "result": result,
            "snapshot_path": str(backup) if snapshot else None,
            "files": snapshot,
            "is_mock": runner.is_mock,
        }
        attempt.sha256 = graph_hash(attempt.payload)
        db.get(InstallationPlan, identity).status = instance.status
        add_audit(
            db,
            actor,
            "INSTANCE_OPERATION_COMPLETED",
            "comfy_instance",
            instance.id,
            {"action": op.action, "attempt": attempt.id, "is_mock": runner.is_mock},
            project_id=op.project_id,
        )
    checkpoint("COMMITTED")
    return attempt_id
