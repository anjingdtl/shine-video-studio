"""New-machine setup API: environment probe, catalog, plan assembly, config generation, readiness.

Mutating endpoints require the loopback operator; read-only probes stay open on
loopback like the rest of the loopback-only API. Every mutation still flows
through the existing grant/approve/execute machinery - nothing here executes.
"""

from __future__ import annotations

import inspect
import threading
import zipfile
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from shine.api_common import DBSession, app_settings, secret_store
from shine.api_operator import Operator
from shine.comfyops import deployment
from shine.config import Settings
from shine.llm.secrets import SecretStore

router = APIRouter(prefix="/api/v1/setup", tags=["new-machine-setup"])
SettingsDep = Annotated[Settings, Depends(app_settings)]
_installation_verification_lock = threading.Lock()
_active_installation_verifications: set[tuple[str, str]] = set()


class InstallPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog: str = "h3-ref2va-windows-x64"
    components: list[str] = Field(min_length=1, max_length=14)
    project_id: str | None = None
    disk_free: int = Field(ge=0)
    #: The variant this plan installs.  It is normally derived from the
    #: requested components; naming it makes the binding explicit.
    variant_id: str | None = None
    #: The deployment combination the person chose on the recommendation card.
    #: It is recorded in the plan and echoed back, so the size, the components
    #: and the plan the person approves are the same facts.  Image capability
    #: is a *separate* catalog and therefore a separate companion plan: it is
    #: never silently merged into the H3 installation.
    include_image_capability: bool = False
    #: The person explicitly confirmed downloading a not-yet-accepted
    #: candidate's weights (2026-11-14 user decision).  Acceptance status and
    #: every production gate stay unchanged; BLOCKED variants never download.
    candidate_download_acknowledged: bool = False
    #: The capability the person asked to prepare.  This is a *declaration*,
    #: not a switch: the server re-derives the capability from the catalog it
    #: owns and refuses a mismatch by name, so no request can borrow another
    #: capability's admission or escape its own.
    capability: str | None = None


class ResourceResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    strategy: dict


class ResourcePlanRequest(ResourceResolveRequest):
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    # Phase A (offline resource preparation) does not require a managed ComfyUI
    # instance: a fresh machine can download and hash-verify weights before any
    # renderer exists.  When an instance is named, the plan additionally pins it
    # (phase B binding); when it is absent the plan stays instance-independent.
    instance_id: str | None = Field(default=None, max_length=96)
    source_preference: Literal["AUTO", "MIRROR_FIRST", "OFFICIAL_FIRST"] = "AUTO"
    disk_free: int = Field(ge=0)


class ResourceInventoryRequest(ResourceResolveRequest):
    instance_id: str = Field(min_length=1, max_length=96)
    snapshot_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class InstanceChainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog: str = "h3-ref2va-windows-x64"
    project_id: str
    instance_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,60}$", default="shine-h3")
    #: Omitted means "the installation this machine resolved to"; an explicit
    #: value is honoured and echoed back, so the caller can see the identity the
    #: rest of the preparation will reuse.
    port: int | None = Field(default=None, ge=1024, le=65535)
    mode: str = Field(default="local", pattern=r"^(fake|local)$")
    #: The one variant the person chose on the setup card.  When present, the
    #: plan is assembled from *that* variant's catalog and the request is
    #: refused if the named catalog belongs to another variant.
    variant_id: str | None = None


class ConfigurationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    instance_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,60}$", default="shine-h3")
    #: The port the recipe is generated for.  Omitted means "the installation
    #: this machine already resolved to" - never a silent 8188.  A caller that
    #: prepared a plan on 8189 and then generated configuration without naming
    #: the port used to get a recipe for 8188, which is exactly the identity
    #: split that produced IMAGE_RENDERER_RECIPE_MISSING on a healthy install.
    port: int | None = Field(default=None, ge=1024, le=65535)
    #: The variant whose startup contract supplies the recipe's memory floors.
    #: Omitted = the default production variant, exactly the previous behavior.
    variant_id: str | None = Field(default=None, max_length=80)
    #: ``image`` writes the same instance-bound recipe for the 素材出图 runtime.
    #: It does not create a video runtime candidate and never claims H3 is ready.
    capability: Literal["h3", "image"] = "h3"


class RuntimeActivationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    project_id: str
    recipe_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class ServiceValidationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    project_id: str
    recipe_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class ProfileRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    #: The variant whose own catalog and profiles are registered.  Omitting it
    #: keeps the ordinary path: the default catalog and the profiles it
    #: declares.  Naming a variant resolves *that* variant's catalog, so a
    #: candidate stack never borrows the default catalog's profiles.
    variant_id: str | None = None
    #: The deployment catalog the caller expects.  When it disagrees with the
    #: catalog the variant declares, the request is refused instead of
    #: falling back to either of them.
    catalog: str | None = None


class StorageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    allow_system_drive: bool = False


class RecommendationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purposes: list[str] | None = Field(default=None, max_length=4)
    reuse_installed: bool = True


class ManagedReleaseRequest(BaseModel):
    """An optional target: close exactly one work stack instead of all of them."""

    model_config = ConfigDict(extra="forbid")
    target_id: str | None = Field(default=None, max_length=200)


class ExistingInstallationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=1024)
    #: Compare the found files against this variant's own catalog instead of
    #: the default one.  This is the approved path for a candidate stack: the
    #: official weights are matched by their pinned revision, byte count and
    #: SHA-256 and then cached - never downloaded by the product.
    variant_id: str | None = None
    catalog: str | None = None


class ExistingModelImportRequest(ExistingInstallationRequest):
    snapshot: str = Field(pattern=r'^[a-f0-9]{64}$')


class ExistingInstallationAdoptRequest(ExistingModelImportRequest):
    project_id: str
    instance_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,60}$", default="shine-h3")
    port: int = Field(default=8188, ge=1024, le=65535)
    #: Which weight set this confirmation covers.  ``h3`` keeps every previous
    #: requirement; ``image`` lets an installation that only holds the Qwen
    #: weights be reused for 素材出图 without downloading a video model first.
    capability: Literal["h3", "image"] = "h3"


def _inspection_catalog(variant_id: str | None = None, catalog: str | None = None) -> dict:
    """The catalog the existing-installation path compares the found files with.

    Without a variant this is the audited default catalog, unchanged.  With a
    variant it is *that* variant's catalog, so the approved local-import path
    can verify the official W6A8 weights against their own pins instead of
    against the INT8 baseline's.
    """
    if not variant_id and not catalog:
        return deployment.load_default_catalog()
    from shine.comfyops.variant_binding import resolve_registration_target

    return resolve_registration_target(variant_id=variant_id, catalog_id=catalog, include_profiles=False).catalog


@router.get('/existing-installations')
def existing_installations(settings: SettingsDep, db: DBSession, root: str | None = None,
                           rescan: bool = False):
    """Installations this machine can use, from the durable index by default.

    Switching to the setup page must not re-walk the disk: once resources are
    indexed (or an installation registered), the persisted facts are returned.
    A bounded fresh discovery only runs on an explicit ``rescan=true`` (the
    person pressed refresh) or on a truly empty machine that has nothing
    indexed yet.  ``root`` adds a person-chosen directory to a fresh scan.
    """
    from pathlib import Path

    from shine.comfyops.existing_installation import discover
    from shine.comfyops.resource_discovery import read_state
    from shine.comfyops.setup_summary import candidate_installations

    state = read_state(db)
    indexed = state["resources"]["comfy_roots"]
    known = {str(row["root"]) for row in candidate_installations(db, settings)
             if row.get("root")}
    for row in indexed:
        if Path(row["root"]).is_dir():
            known.add(str(row["root"]))
    coverage = "PERSISTED_INDEX"
    scan_info: dict = {}
    unreadable: list = []
    if rescan or not known:
        roots = [*settings.comfy_probe_roots]
        # A stale/network path chosen earlier must not make the whole scan fail.
        if root and Path(root).is_absolute() and not root.startswith(('\\\\', '//')):
            roots.append(root)
        result = discover(roots)
        known.update(result["installations"])
        coverage = result.get("coverage", "BOUNDED_RECURSIVE_SCAN")
        scan_info = result.get("scan", {})
        unreadable = result.get("unreadable", [])
    return {
        "installations": sorted(known),
        "unreadable": unreadable,
        "coverage": coverage,
        "scan": scan_info,
        "runtime_verified": False,
        "deep_scan": {
            "status": state["scan"].get("status"),
            "indexed_comfy_roots": len(indexed),
        },
    }


class SearchDirectoryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=1024)


@router.get('/search-directories')
def search_directories(db: DBSession):
    from shine.comfyops.resource_discovery import list_directories

    return {"directories": list_directories(db)}


@router.post('/search-directories')
def add_search_directory(body: SearchDirectoryRequest, actor: Operator, db: DBSession):
    from shine.comfyops.resource_discovery import add_directory

    return add_directory(db, body.path, actor=actor)


@router.post('/search-directories/select')
def select_search_directory(actor: Operator):
    """Open the OS folder dialog; the choice is returned, never saved."""
    from shine.media.directory_picker import pick_directory

    return pick_directory(None)


@router.delete('/search-directories/{directory_id}')
def remove_search_directory(directory_id: str, actor: Operator, db: DBSession):
    from shine.comfyops.resource_discovery import remove_directory

    return remove_directory(db, directory_id, actor=actor)


@router.get('/resource-scan')
def resource_scan_report(db: DBSession):
    from shine.comfyops.resource_discovery import report

    return report(db)


@router.post('/resource-scan/start')
def resource_scan_start(actor: Operator, db: DBSession, settings: SettingsDep):
    from shine.comfyops.resource_discovery import start_scan

    return start_scan(db, actor=actor, probe_roots=settings.comfy_probe_roots)


@router.post('/resource-scan/advance')
def resource_scan_advance(actor: Operator, db: DBSession):
    """One bounded batch, for immediate feedback; the Worker also advances it."""
    from shine.comfyops.resource_discovery import advance_scan

    return advance_scan(db)


@router.post('/existing-installations/inspect')
def inspect_existing(body: ExistingInstallationRequest, actor: Operator):
    from shine.comfyops.existing_installation import inspect

    return inspect(body.path, _inspection_catalog(body.variant_id, body.catalog))


@router.post('/existing-installations/import-models')
def import_existing_models(body: ExistingModelImportRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    from shine.comfyops.existing_installation import import_models, inspect
    from shine.services import add_audit

    report = inspect(body.path, _inspection_catalog(body.variant_id, body.catalog))
    result = import_models(settings, report, body.snapshot)
    add_audit(db, actor, 'EXISTING_COMFY_MODELS_CACHED', 'deployment', report['catalog_id'],
              {'root': report['root'], 'snapshot': body.snapshot, 'reused_bytes': result['reused_bytes'],
               'imported': [{'sha256': item['sha256'], 'source': item.get('source')} for item in result['imported']],
               'rejected': [item['sha256'] for item in result['rejected']]})
    db.commit()
    return result


@router.post('/existing-installations/verify')
def verify_existing_installation(body: ExistingModelImportRequest, actor: Operator, db: DBSession):
    """Verify existing software/model identity in place without copying files."""
    from sqlalchemy import select

    from shine.comfyops.existing_installation import inspect, register_verified_packages, verify_models
    from shine.models import AuditEvent
    from shine.services import add_audit

    catalog = _inspection_catalog(body.variant_id, body.catalog)
    report = inspect(body.path, catalog)
    if body.snapshot != report['snapshot']:
        return verify_models(report, body.snapshot)  # raises the snapshot conflict before reading weights

    audits = db.scalars(select(AuditEvent).where(
        AuditEvent.event_type == 'EXISTING_COMFY_INSTALLATION_VERIFIED',
        AuditEvent.entity_type == 'deployment',
        AuditEvent.entity_id == report['catalog_id'],
    ).order_by(AuditEvent.created_at.desc()).limit(100)).all()
    for event in audits:
        payload = event.payload or {}
        # Audit sanitization redacts absolute paths. The inspection snapshot
        # includes the canonical root, so an exact snapshot still binds this
        # result to the same selected installation without storing its path.
        if payload.get('root') not in {report['root'], '[local-path]'} or payload.get('snapshot') != body.snapshot:
            continue
        verified_counts = Counter(payload.get('verified_components') or [])
        rejected_counts = Counter(payload.get('rejected_components') or [])
        if set(verified_counts) & set(rejected_counts):
            continue  # Summary evidence cannot identify mixed per-file results safely.
        verified, rejected = [], []
        for match in report['matches']:
            component = match['component_id']
            if verified_counts[component] > 0:
                verified.append({**match, 'status': 'INSTALLED_HASH_MATCH'})
                verified_counts[component] -= 1
            elif rejected_counts[component] > 0:
                rejected.append({**match, 'status': 'HASH_MISMATCH_OR_CHANGED'})
                rejected_counts[component] -= 1
            else:
                break
        if (len(verified) + len(rejected) != len(report['matches'])
                or any(verified_counts.values()) or any(rejected_counts.values())):
            continue
        verified_bytes = payload.get('verified_bytes')
        if verified_bytes != sum(row['size'] for row in verified):
            continue
        registered = register_verified_packages(db, verified, catalog, root=report['root'])
        if registered:
            add_audit(db, actor, 'EXISTING_VERIFIED_PACKAGES_REGISTERED', 'deployment', report['catalog_id'],
                      {'components': sorted(registered)})
            db.commit()
        return {
            **report,
            'status': 'INSTALLED_VERIFIED',
            'verified': verified,
            'rejected': rejected,
            'verified_bytes': verified_bytes,
            'copied_bytes': 0,
            'runtime_verified': False,
            'verification_reused': True,
            'registered_packages': sorted(registered),
        }

    key = (report['root'].casefold(), body.snapshot)
    with _installation_verification_lock:
        if key in _active_installation_verifications:
            return {**report, 'status': 'VERIFYING', 'retry_after_ms': 5000}
        _active_installation_verifications.add(key)
    try:
        result = verify_models(report, body.snapshot)
        add_audit(db, actor, 'EXISTING_COMFY_INSTALLATION_VERIFIED', 'deployment', report['catalog_id'], {
            'root': report['root'],
            'snapshot': body.snapshot,
            'software_version_status': report['software']['version_status'],
            'verified_components': [item['component_id'] for item in result['verified']],
            'rejected_components': [item['component_id'] for item in result['rejected']],
            'verified_files': [
                {'component_id': item['component_id'], 'relative_path': item['relative_path'],
                 'sha256': item['sha256'], 'size': item['size']}
                for item in result['verified']
            ],
            'rejected_files': [
                {'component_id': item['component_id'], 'relative_path': item['relative_path'],
                 'sha256': item['sha256'], 'size': item['size']}
                for item in result['rejected']
            ],
            'verified_bytes': result['verified_bytes'],
            'copied_bytes': 0,
        })
        registered = register_verified_packages(db, result['verified'], catalog, root=report['root'])
        if registered:
            add_audit(db, actor, 'EXISTING_VERIFIED_PACKAGES_REGISTERED', 'deployment', report['catalog_id'],
                      {'components': sorted(registered)})
        db.commit()
        return {**report, **result, 'verification_reused': False,
                'registered_packages': sorted(registered)}
    finally:
        with _installation_verification_lock:
            _active_installation_verifications.discard(key)


@router.post('/existing-installations/adopt')
def adopt_existing(body: ExistingInstallationAdoptRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Confirm an existing H3 install for reuse without copying or downloading it."""
    from shine.comfyops.adoption import adopt_existing_installation

    # An image-only confirmation must not be judged against the video catalogue:
    # letting the adoption layer pick by capability is what keeps a Qwen-only
    # installation reusable without a second, contradictory manifest.
    if body.catalog or body.variant_id:
        catalog = _inspection_catalog(body.variant_id, body.catalog)
    elif body.capability == 'h3':
        catalog = _inspection_catalog(None, None)
    else:
        catalog = None
    return adopt_existing_installation(
        db,
        settings,
        project_id=body.project_id,
        path=body.path,
        snapshot=body.snapshot,
        name=body.instance_name,
        port=body.port,
        actor=actor,
        capability=body.capability,
        catalog=catalog,
    )


@router.get('/storage')
def storage(settings: SettingsDep):
    from shine.comfyops.storage import storage_report
    return storage_report(settings)


@router.put('/storage')
def update_storage(body: StorageRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    from shine.comfyops.storage import configure_storage
    return configure_storage(db, settings, body.path, actor, allow_system_drive=body.allow_system_drive)


@router.get("/environment")
def environment(settings: SettingsDep, db: DBSession):
    """Read-only host report plus the classified findings and the repair plan.

    Nothing in this handler downloads, installs, edits PATH or starts a
    process.  The repair plan is assembled from the same pinned manifest the
    installer uses, so the numbers a person approves are the numbers the
    installer will fetch.
    """
    from shine.comfyops.environment_repair import build_repair_plan, managed_tool_roots, read_repair_state
    from shine.comfyops.host_env import environment_findings, probe_host_environment, setup_blockers
    from shine.comfyops.tool_inventory import inspect_packages

    roots = managed_tool_roots(settings)
    report = probe_host_environment(
        settings.data_dir, deployment_dir=settings.comfyops_dir,
        tool_paths=[str(roots["bin_root"])],
        owned_ports=_owned_ports(db),
    )
    findings = environment_findings(report)
    plan = build_repair_plan(settings, report, state=read_repair_state(db))
    pwsh_ready = bool((report.get("tools") or {}).get("pwsh", {}).get("at_floor"))
    entry = "pwsh" if pwsh_ready else "powershell.exe"
    return {
        **report,
        "blockers": setup_blockers(report),
        "findings": findings,
        "tool_packages": inspect_packages(report.get("tools") or {}),
        "repair_plan": plan,
        # PowerShell 7 may be the missing tool; the bootstrap entry must be the
        # stock Windows PowerShell 5.1 that is always present.
        "bootstrap": f"{entry} -NoProfile -ExecutionPolicy Bypass -File scripts/bootstrap.ps1",
        "advisory_reviews": deployment.advisory_review_readiness(settings),
    }


def _owned_ports(db) -> set[int]:
    """Ports recorded for Shine-managed instances; never guessed from a bind."""
    from sqlalchemy import select

    from shine.comfyops.models import ComfyInstance

    ports: set[int] = set()
    try:
        rows = db.scalars(select(ComfyInstance)).all()
    except Exception:  # noqa: BLE001 - an unreadable registry is not a free port
        return ports
    for row in rows:
        payload = row.payload if isinstance(row.payload, dict) else {}
        port = payload.get("port")
        if isinstance(port, int) and not isinstance(port, bool):
            ports.add(port)
    return ports


@router.get("/tool-repair-plan")
def tool_repair_plan(settings: SettingsDep, db: DBSession):
    """The environment repair plan, re-derived from live facts on every read."""
    from shine.comfyops.environment_repair import build_repair_plan, managed_tool_roots, read_repair_state
    from shine.comfyops.host_env import probe_host_environment

    roots = managed_tool_roots(settings)
    report = probe_host_environment(
        settings.data_dir, deployment_dir=settings.comfyops_dir,
        tool_paths=[str(roots["bin_root"])],
        owned_ports=_owned_ports(db),
    )
    return build_repair_plan(settings, report, state=read_repair_state(db))


class ToolRepairRequest(BaseModel):
    """Only the plan identity.  No command, URL, path or has argument."""

    model_config = ConfigDict(extra="forbid")
    plan_id: str = Field(pattern=r"^toolrepair-[a-f0-9]{32}$")


def _resolve_service_port(db, requested: int) -> tuple[int, dict]:
    """Re-detect the port at the moment it is about to be used.

    A port that was free when the page rendered may be taken a second later;
    the binding decision is therefore taken here, not in the browser.  A
    Shine-owned or adoptable ComfyUI keeps its port; a foreign process only
    moves this service to a verified-free alternative.
    """
    from shine.comfyops.host_env import probe_port

    state = probe_port(requested, owned_ports=_owned_ports(db))
    selected = state.get("selected")
    return (int(selected) if isinstance(selected, int) else requested), state


@router.post("/tool-repair/execute")
def execute_tool_repair(body: ToolRepairRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Run the approved bootstrap on this machine and re-probe the tools.

    Loopback operator only (the dependency enforces it), fixed argument vector,
    no shell, no administrator elevation, and the same installer the product
    already ships.  A repeated request re-reads the plan identity, so a stale
    or fabricated plan id is refused instead of executed.
    """
    import os

    from shine.comfyops.environment_repair import RepairPlanChanged, execute_repair

    if os.getenv("SHINE_ENABLE_LOCAL_EXECUTION") != "1":
        raise HTTPException(409, {
            "code": "LOCAL_EXECUTION_NOT_ENABLED",
            "message": "本机执行尚未启用；不会执行安装。"
                       "请先运行一键安装流程或在 .env 设置 SHINE_ENABLE_LOCAL_EXECUTION=1。",
        })
    # A long download must not hold the request's database transaction open.
    db.rollback()
    try:
        return execute_repair(db, settings, actor, body.plan_id)
    except RepairPlanChanged:
        raise HTTPException(409, {
            "code": "TOOL_REPAIR_PLAN_CHANGED",
            "message": "计划内容已经变化（工具已补齐或清单更新）；请重新读取计划后再确认，没有执行任何安装。",
        }) from None
    except ValueError as exc:
        raise HTTPException(409, {"code": str(exc), "message": "补装被安全策略拒绝，没有执行任何命令。"}) from None


@router.post("/deployment-recommendations")
def deployment_recommendations(body: RecommendationRequest, settings: SettingsDep, db: DBSession):
    """Recommend audited deploy combinations for this machine.

    Read-only: detection never loads a weight, starts a renderer or installs a
    package.  A combination without local measurement is reported as estimated,
    never as verified.
    """
    from shine.comfyops.host_env import probe_host_environment
    from shine.comfyops.recommendation import recommend
    from shine.models import AppSetting

    try:
        env = probe_host_environment(settings.data_dir, deployment_dir=settings.comfyops_dir)
        record = db.get(AppSetting, "deployment_validation")
        validation = dict(record.value or {}) if record else {}
        return recommend(
            env,
            purposes=body.purposes,
            validation=validation,
            reuse_root=settings.comfyops_dir if body.reuse_installed else None,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/variant-recommendations")
def variant_recommendations(settings: SettingsDep):
    """Which H3 variant fits this machine - as a candidate, never as a promise.

    Read-only.  A variant that has not passed a real acceptance is reported
    with its acceptance status, its evidence gaps and the fact that a human
    has to acknowledge it; it is never reported as production ready.
    """
    from shine.comfyops.host_env import probe_host_facts
    from shine.comfyops.recommendation import recommend_variants

    env = probe_host_facts(settings.data_dir, deployment_dir=settings.comfyops_dir)
    return recommend_variants(env)


#: Short-lived cache of the (slow) models-directory scan, keyed by root+catalog.
#: Switching pages must not re-walk the whole models tree every time; the durable
#: verification ledger is the authority and this scan is only a fallback for
#: variants the ledger has not proven yet.
_INSPECT_CACHE: dict[tuple[str, str], tuple[float, set[str]]] = {}
_INSPECT_CACHE_TTL = 120.0
_INSPECT_CACHE_LOCK = threading.Lock()
_INSPECT_COMPUTE_LOCK = threading.Lock()

#: Short-lived cache of the whole per-project availability projection. The
#: projection resolves the managed runtime identity (which revalidates the
#: adopted installation) once per variant, so computing it cold takes seconds;
#: switching pages must not repeat that every time. The key includes the
#: identity of the weight-evidence callable: if the computation itself changes
#: (a refreshed ledger reads differently, or a test substitutes it), the cached
#: projection is no longer trusted and is recomputed.
_VA_CACHE: dict[tuple[str, int], tuple[float, dict]] = {}
_VA_CACHE_TTL = 30.0
_VA_CACHE_LOCK = threading.Lock()
_VA_COMPUTE_LOCK = threading.Lock()
_VA_GENERATION = 0


def invalidate_variant_availability_cache() -> None:
    """Drop cached availability projections after the ledger changes."""
    global _VA_GENERATION
    with _VA_CACHE_LOCK:
        _VA_GENERATION += 1
        _VA_CACHE.clear()


def _cached_present_components(root: str, catalog: dict) -> set[str]:
    import time

    from shine.comfyops.existing_installation import inspect as inspect_installation

    key = (root, str(catalog.get("catalog_id") or ""))
    now = time.monotonic()
    with _INSPECT_CACHE_LOCK:
        hit = _INSPECT_CACHE.get(key)
        if hit and now - hit[0] < _INSPECT_CACHE_TTL:
            return hit[1]
    with _INSPECT_COMPUTE_LOCK:
        now = time.monotonic()
        with _INSPECT_CACHE_LOCK:
            hit = _INSPECT_CACHE.get(key)
            if hit and now - hit[0] < _INSPECT_CACHE_TTL:
                return hit[1]
        try:
            report = inspect_installation(root, catalog)
            present = {row["component_id"] for row in report.get("matches") or []}
        except Exception:  # noqa: BLE001 - an unreadable directory is a fact
            present = set()
        with _INSPECT_CACHE_LOCK:
            _INSPECT_CACHE[key] = (time.monotonic(), present)
        return present


@router.get("/variant-availability")
def variant_availability(project_id: str, settings: SettingsDep, db: DBSession):
    """本机实际准备好的 H3 方案清单：有就是有，没有就是没有。

    「导演包」的模型版本按钮直接读这一份：不再让用户判断「验收」术语，
    只回答两件事——这套权重在本机吗、现在能不能开拍。每一行仍然来自
    真实台账与磁盘事实，不会因为界面想点亮就点亮。

    「在本机」优先看已采用的 ComfyUI 安装目录里是否真的有这套文件的
    全部组件（目录事实，扫描约 0.4 秒）；台账里已经核验过的结果优先。
    """
    from shine.comfyops import variant_readiness as _vr_module
    from shine.services import require_project

    require_project(db, project_id)
    import time

    now = time.monotonic()
    cache_key = (project_id, id(_vr_module.weight_evidence))
    with _VA_CACHE_LOCK:
        hit = _VA_CACHE.get(cache_key)
        if hit and now - hit[0] < _VA_CACHE_TTL:
            return hit[1]
    with _VA_COMPUTE_LOCK:
        now = time.monotonic()
        with _VA_CACHE_LOCK:
            hit = _VA_CACHE.get(cache_key)
            if hit and now - hit[0] < _VA_CACHE_TTL:
                return hit[1]
            start_gen = _VA_GENERATION
        result = _compute_variant_availability(project_id, settings, db)
        with _VA_CACHE_LOCK:
            if _VA_GENERATION == start_gen:
                _VA_CACHE[cache_key] = (time.monotonic(), result)
        return result


def _compute_variant_availability(project_id: str, settings, db) -> dict:
    from shine.comfyops.setup_summary import resolve_installation
    from shine.comfyops.variant_binding import load_binding
    from shine.comfyops.variant_readiness import readiness as variant_readiness
    from shine.comfyops.variants import list_variant_manifests

    _selected = resolve_installation(db, settings).get("selected") or {}
    adopted_root = str(_selected["root"]) if _selected.get("adopted") and _selected.get("root") else None
    rows = []
    for manifest in list_variant_manifests():
        variant_id = str(manifest.get("variant_id") or "")
        if not variant_id:
            continue
        acceptance = str(manifest.get("acceptance_status") or "UNKNOWN")
        entry = {
            "variant_id": variant_id,
            "label": manifest.get("label") or variant_id,
            "title": manifest.get("title"),
            "acceptance_status": acceptance,
            "downloadable": bool(manifest.get("auto_download_allowed")),
            "installed": False,
            "verified": False,
            "bound": False,
            "profiles_registered": False,
            "runtime_validated": False,
            "selectable_for_preparation": False,
            "trial_ready": False,
            "production_ready": False,
            "available": False,
            "reason": "本机没有这套权重",
        }
        try:
            binding = load_binding(variant_id, fresh=True)
        except HTTPException:
            entry["reason"] = "这套方案没有可核对的部署清单"
            rows.append(entry)
            continue
        except Exception:  # noqa: BLE001 - an unreadable variant is a fact
            entry["reason"] = "这套方案的清单读不出来"
            rows.append(entry)
            continue
        try:
            readiness_report = variant_readiness(db, settings, binding, project_id)
        except Exception:  # noqa: BLE001 - the ledger may be unreadable
            readiness_report = None
        weights = (readiness_report or {}).get("weights") or []
        # The graph-derived requirement is authoritative.  A candidate manifest
        # may declare ``required_component_ids=[]`` (W6A8 does); that must never
        # be read as "nothing is required" - the weights its profile really
        # loads are the requirement.  ``bool([]) and ...`` used to make
        # ``installed`` permanently false for such variants.
        weight_ids = {str(row.get("component_id")) for row in weights}
        required_ids = weight_ids
        installed_by_evidence = bool(weights) and all(row.get("prepared") for row in weights)
        # The durable verification ledger is the authority. Only fall back to a
        # directory scan when the ledger does not already prove the weights are
        # present: inspect_installation walks the whole models tree and is far
        # too slow to run on every page switch (it timed out and made the page
        # falsely report "本机没有"). A verified ledger skips the scan entirely.
        present: set[str] = set()
        if adopted_root and not installed_by_evidence:
            present = _cached_present_components(adopted_root, binding.catalog)
        installed_by_scan = bool(required_ids) and required_ids <= present
        entry["installed"] = installed_by_scan or installed_by_evidence
        entry["verified"] = bool(weights) and all(row.get("verified") for row in weights)
        # "Bound" is a separate fact from "verified": the bytes were checked,
        # and the current instance really reads them from the registered
        # directory (an adopted external installation counts, and is labelled).
        entry["bound"] = bool(weights) and all(row.get("consumable") for row in weights)
        entry["profiles_registered"] = bool((readiness_report or {}).get("profiles_registered"))
        entry["runtime_validated"] = bool((readiness_report or {}).get("workflow_validated"))
        accepted = binding.is_accepted
        entry["selectable_for_preparation"] = True
        entry["trial_ready"] = bool(entry["installed"] and entry["verified"] and entry["bound"]
                                    and entry["profiles_registered"] and entry["runtime_validated"])
        entry["available"] = bool(accepted and entry["trial_ready"])
        facts = (readiness_report or {}).get("facts") or {}
        entry["facts"] = {
            "FILES_FOUND": bool(entry["installed"]),
            "FILES_VERIFIED": bool(entry["verified"]),
            "RESOURCE_REGISTERED": bool(entry["verified"]),
            "INSTANCE_BOUND": bool(entry["bound"]),
            "WORKFLOW_VALIDATED": bool(entry["runtime_validated"]),
            "TRIAL_READY": bool(entry["trial_ready"]),
            "PRODUCTION_READY": bool((readiness_report or {}).get("production_ready")),
            **facts,
        }
        binding = (readiness_report or {}).get("instance_binding") or {}
        entry["binding"] = {
            "instance_id": binding.get("instance_id"),
            "mode": binding.get("mode"),
            "source": binding.get("source"),
            "root": binding.get("root"),
            "evidence": sorted({str(row.get("binding_reason")) for row in weights
                                if row.get("binding_reason")}),
        }
        entry["next_step"] = (readiness_report or {}).get("next_step")
        entry["production_ready"] = bool((readiness_report or {}).get("production_ready"))
        if not entry["installed"]:
            entry["reason"] = "本机没有这套权重：可选择后下载准备"
        elif not entry["verified"]:
            entry["reason"] = "权重已就位，待逐字节核验"
        elif not entry["profiles_registered"]:
            entry["reason"] = "生成方案还没登记"
        elif not entry["runtime_validated"]:
            entry["reason"] = "还没在本机核对节点"
        elif not entry["bound"]:
            entry["reason"] = "权重已核验，但当前实例还没绑定到这些文件"
        elif not accepted:
            entry["reason"] = "候选方案：可准备资源与试镜，暂不能正式开拍"
        else:
            entry["reason"] = "本机已就绪"
        blocking = []
        if not entry["facts"].get("FILES_FOUND"):
            blocking.append({"code": "FILES_MISSING", "message": "本机没有这套权重"})
        if not entry["facts"].get("FILES_VERIFIED"):
            blocking.append({"code": "FILES_NOT_VERIFIED", "message": "权重已就位但还没有逐字节核验"})
        if not entry["facts"].get("INSTANCE_BOUND"):
            blocking.append({"code": "INSTANCE_NOT_BOUND",
                             "message": "当前 ComfyUI 实例的模型目录里读不到已核验的权重"})
        if not entry["profiles_registered"]:
            blocking.append({"code": "PROFILES_NOT_REGISTERED", "message": "生成方案还没登记到当前作品"})
        if not entry["runtime_validated"]:
            blocking.append({"code": "RUNTIME_NOT_VALIDATED", "message": "还没在本机核对节点与输入"})
        if (readiness_report or {}).get("real_render") is None:
            blocking.append({"code": "REAL_RENDER_NOT_VERIFIED", "message": "还没有用这个方案真实出片"})
        if not accepted:
            blocking.append({"code": "ACCEPTANCE_STATUS_NOT_SUPPORTED",
                             "message": f"验收状态是 {acceptance}，不能当作正式生产"})
        entry["blocking_reasons"] = blocking
        rows.append(entry)
    return {"project_id": project_id, "adopted_root": adopted_root, "variants": rows}


@router.get("/connectivity")
def connectivity():
    """Read-only upstream reachability for the deployment materials.

    The download size is not a fixed number: it depends on the selected
    variant and on the components of the plan, so the confirmation screen
    shows the complete catalog, the default production components and the
    optional advisory components as three separate sizes.
    """
    from shine.comfyops.connectivity import connectivity_blockers, probe_upstreams

    report = probe_upstreams()
    return {**report, "blockers": connectivity_blockers(report)}


class PlanConnectivityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog: str = "h3-ref2va-windows-x64"
    components: list[str] = Field(min_length=1, max_length=14)


@router.post("/connectivity/for-plan")
def connectivity_for_plan(body: PlanConnectivityRequest):
    """Plan-scoped download admission for one component closure.

    The four-site diagnostic above stays untouched; this endpoint answers a
    narrower question - "can this plan's own remaining downloads reach their
    sources".  A capability whose files only download from one host is never
    blocked because an unrelated host is down, and a blocked answer names the
    exact sources and components it blocks instead of failing the whole
    preparation.  The capability is derived from the server owned catalog,
    exactly like ``POST /install-plan`` derives it.
    """
    from shine.comfyops.capability import catalog_capability, plan_capability
    from shine.comfyops.connectivity import preflight_for_components

    raw = deployment.load_deployment_catalog(body.catalog)
    valid_ids = {c["component_id"] for c in raw["components"]}
    if not set(body.components) <= valid_ids:
        raise HTTPException(422, "CATALOG_COMPONENT_UNKNOWN")
    capability = plan_capability(catalog_capability(body.catalog, raw), raw, body.components)
    report = preflight_for_components(raw, body.components)
    return {**report, "catalog": raw["catalog_id"], "capability": capability}


@router.get("/catalog")
def catalog_summary():
    raw = deployment.load_deployment_catalog()
    return {
        "catalog_id": raw["catalog_id"],
        "catalog_version": raw["catalog_version"],
        "generated": raw["generated"],
        "platform": raw["platform"],
        "variant_id": raw.get("variant_id"),
        "total_bytes": raw["total_bytes"],
        # The three sizes are different numbers and are never written as one
        # hard-coded total: the complete catalog, the default production
        # components and the optional advisory components.
        "download_breakdown": deployment.download_breakdown(raw),
        "deferred_workflow_profiles": raw.get("deferred_workflow_profiles", []),
        "components": [
            {
                "component_id": c["component_id"], "kind": c["kind"], "revision": c["revision"],
                "license_id": c["license_id"], "usage": c["usage"], "license_url": c.get("license_url", ""),
                "destination_family": c.get("destination_family"), "role": c.get("role"),
                "files": len(c["files"]), "bytes": sum(f["size"] for f in c["files"]),
                "status": c["status"], "blocked_reason": c.get("blocked_reason", ""),
            }
            for c in raw["components"]
        ],
    }


@router.get("/renderer-log")
def renderer_log(instance_id: str, settings: SettingsDep):
    """Read-only import-log evidence for one managed renderer.

    The bootstrap writes the renderer's own stdout/stderr here; a contract
    failure or a node pack that would not import is diagnosed from this tail
    instead of guesswork. No process is started and nothing is mutated.
    """
    from shine.comfyops.service_validation import renderer_log_evidence
    if not instance_id or len(instance_id) > 64 or not all(
            ch.isalnum() or ch == "-" for ch in instance_id):
        raise HTTPException(422, "INSTANCE_ID_INVALID")
    path = settings.comfyops_dir / "logs" / f"renderer-{instance_id}.log"
    return renderer_log_evidence(str(path))


@router.get("/renderer-evidence")
def renderer_evidence(instance_id: str, settings: SettingsDep, db: DBSession):
    """Read-only crash evidence for one managed image renderer.

    A renderer that dies inside its own native stack leaves no traceback: the
    process is gone and the log stops.  This reports what is known - the
    parameters of the last start, the exit code the kernel reported and the
    tail of the renderer's log - so the cause can be compared with the last
    working start instead of guessed.  It starts nothing and stops nothing.
    """
    from shine.comfyops.image_renderer import renderer_crash_evidence

    if not instance_id or len(instance_id) > 96 or not all(
        ch.isalnum() or ch == "-" for ch in instance_id
    ):
        raise HTTPException(422, "INSTANCE_ID_INVALID")
    return renderer_crash_evidence(db, settings, instance_id=instance_id)


@router.post("/install-plan")
def install_plan(body: InstallPlanRequest, settings: SettingsDep, db: DBSession):
    """Create an install plan - after the server re-checked the hardware.

    The browser may hide a button, but the button is not the gate: the
    server runs the same qualification again for every plan, so a request
    that skips the user interface is refused in exactly the same way.

    The *capability* decides which qualification applies.  A plan that
    prepares image or review weights is never refused because the H3 video
    variant does not fit this card, and a plan that prepares the H3 weights
    never borrows the image capability's rules.  The capability comes from the
    server owned catalog, never from the request.
    """
    from shine.comfyops import variants as variant_manifests
    from shine.comfyops.capability import (
        CAPABILITY_H3,
        CAPABILITY_IMAGE,
        catalog_capability,
        plan_capability,
        runtime_advisories,
        runtime_requirements,
    )
    from shine.comfyops.host_env import probe_host_facts

    raw = deployment.load_deployment_catalog(body.catalog)
    valid_ids = {c["component_id"] for c in raw["components"]}
    if not set(body.components) <= valid_ids:
        raise HTTPException(422, "CATALOG_COMPONENT_UNKNOWN")
    capability = plan_capability(catalog_capability(body.catalog, raw), raw, body.components)
    if body.capability is not None and body.capability != capability:
        raise HTTPException(409, {
            "code": "CAPABILITY_CATALOG_MISMATCH",
            "message": "这次请求声明的能力和资源清单实际所属的能力不一致，已拒绝；"
                       "能力由服务端按清单判定，不接受前端自报。",
            "declared_capability": body.capability,
            "actual_capability": capability,
        })
    catalog_variant = str(raw.get("variant_id") or "")
    if catalog_variant and body.variant_id and body.variant_id != catalog_variant:
        raise HTTPException(409, {"code": "VARIANT_CATALOG_MISMATCH"})
    if catalog_variant and not body.variant_id:
        declared = variant_manifests.load_variant_manifest(catalog_variant)
        if not declared.get("auto_download_allowed"):
            raise HTTPException(409, "VARIANT_ID_REQUIRED")
    variant = deployment.resolve_variant(raw, body.components)
    if body.variant_id:
        from shine.comfyops.variant_binding import load_binding

        binding = load_binding(body.variant_id, fresh=True)
        if binding.catalog.get("catalog_id") != raw.get("catalog_id"):
            raise HTTPException(409, {"code": "VARIANT_CATALOG_MISMATCH"})
        try:
            variant = variant_manifests.load_variant_manifest(body.variant_id)
        except (OSError, ValueError, FileNotFoundError):
            raise HTTPException(422, "VARIANT_MANIFEST_UNKNOWN") from None
    qualification = None
    runtime_facts: dict = {}
    if capability == CAPABILITY_H3:
        if variant is not None:
            env = probe_host_facts(settings.data_dir, deployment_dir=settings.comfyops_dir)
            qualification = variant_manifests.qualify(variant_manifests.variant_requirements(variant), env)
            candidate_ack = False
            if not variant.get("auto_download_allowed"):
                acceptance = str(variant.get("acceptance_status") or "")
                if acceptance == "BLOCKED" or not body.candidate_download_acknowledged:
                    raise HTTPException(409, {
                        "code": "VARIANT_NOT_DOWNLOADABLE",
                        "message": "这个变体还没有进入自动安装路径；它的验收状态是 "
                                   + acceptance + "。候选权重可以在制作环境卡片里"
                                   "显式确认后下载（下载不等于验收）；BLOCKED 变体没有"
                                   "可核对的权重来源，不能下载。",
                        "variant_id": variant.get("variant_id"),
                        "acceptance_status": acceptance,
                    })
                candidate_ack = True
                from shine.services import add_audit

                add_audit(
                    db, "local-user", "CANDIDATE_VARIANT_DOWNLOAD_AUTHORIZED",
                    "variant", str(variant.get("variant_id")),
                    {"acceptance_status": acceptance, "catalog_id": raw.get("catalog_id")},
                    project_id=body.project_id,
                )
            if qualification["status"] != variant_manifests.STATUS_SUPPORTED:
                # A production variant is admitted only on a host that was
                # *measured* to be sufficient.  A candidate whose thresholds are
                # still unknown is the candidate's nature: the person confirmed
                # it explicitly, the preparation is allowed, and every
                # production gate stays shut.  A measured incompatibility
                # (BLOCKED) is refused in both cases.
                if qualification["status"] == variant_manifests.STATUS_BLOCKED or not candidate_ack:
                    raise HTTPException(409, {
                        "code": "HOST_NOT_QUALIFIED",
                        "message": "这台电脑没有通过这套变体的硬件资格复核；绕过界面直接调用接口也一样会被拒绝。"
                                   "这次只影响 H3 视频方案：基础工具补装和独立图片、审片权重的下载不受影响。",
                        "capability": CAPABILITY_H3,
                        "variant_id": variant.get("variant_id"),
                        "status": qualification["status"],
                        "blockers": qualification["blockers"],
                        "unknowns": qualification["unknowns"],
                    })
    else:
        # The image and review capabilities are prepared under their own rules.
        # Their runtime floors are reported, not enforced here: downloading a
        # weight is storage bound, running it is compute bound, and the runtime
        # gate stays where it belongs - at the renderer that has to load it.
        requirements = runtime_requirements(capability, raw, body.components)
        runtime_facts = {
            "requirements": requirements,
            "advisories": runtime_advisories(requirements, _host_facts(settings)),
        }
    plan = deployment.create_install_plan(db, settings, raw, body.components, body.project_id, body.disk_free,
                                          variant=variant, qualification=qualification,
                                          configuration={
                                              "h3_video": capability == CAPABILITY_H3,
                                              "image_prep": capability == CAPABILITY_IMAGE
                                              or bool(body.include_image_capability),
                                          })
    companion = []
    if body.include_image_capability:
        # Qwen Image is its own catalog with its own licence and its own disk
        # budget.  It is reported as a separate companion plan instead of being
        # folded into the H3 download, where its size would silently disappear
        # from the number the person approved.
        try:
            image_catalog = deployment.load_deployment_catalog("qwen-image-2.1-windows-x64")
            companion.append({
                "capability": "image_prep",
                "catalog": image_catalog.get("catalog_id"),
                "catalog_version": image_catalog.get("catalog_version"),
                "components": [row["component_id"] for row in image_catalog["components"]],
                "bytes": int(image_catalog.get("total_bytes") or 0),
                "file_declarations": sum(len(row.get("files", [])) for row in image_catalog["components"]),
                "install_entry": "ImageCapabilityCard",
                "note": "图片素材生成是独立能力，安装计划单独批准与执行。",
            })
        except (OSError, ValueError, FileNotFoundError):
            companion.append({"capability": "image_prep", "status": "CATALOG_UNAVAILABLE"})
    return {"plan_id": plan.id, "sha256": plan.sha256, "status": plan.status,
            "download_bytes": plan.payload["download_bytes"], "disk_required": plan.payload["disk_required"],
            "packages": [p["id"] for p in plan.payload["packages"]],
            "variant_id": (variant or {}).get("variant_id"),
            "capability": capability,
            "qualification": qualification,
            "runtime_requirements": runtime_facts.get("requirements", {}),
            "runtime_advisories": runtime_facts.get("advisories", []),
            "configuration": plan.payload.get("configuration"),
            "companion_plans": companion,
            "download_breakdown": plan.payload.get("download_breakdown")}


def _host_facts(settings: SettingsDep) -> dict:
    """The host report for advisories only - a failed probe is not a refusal.

    The advisory answers "can this machine run the capability".  A machine
    whose facts cannot be read is *unknown*, which never blocks a download and
    never reports the capability as ready.
    """
    from shine.comfyops.host_env import probe_host_facts

    try:
        return probe_host_facts(settings.data_dir, deployment_dir=settings.comfyops_dir) or {}
    except Exception:  # noqa: BLE001 - an unreadable host is unknown, not blocked
        return {}


@router.post("/instance-chain", deprecated=True)
@router.post("/next-instance-plan")
def next_instance_plan(body: InstanceChainRequest, settings: SettingsDep, db: DBSession):
    if body.variant_id:
        from shine.comfyops.variant_binding import resolve_registration_target

        raw = resolve_registration_target(
            variant_id=body.variant_id,
            catalog_id=body.catalog if body.catalog != "h3-ref2va-windows-x64" else None,
        ).catalog
    else:
        raw = deployment.load_deployment_catalog(body.catalog)
    requested_port, instance_name, _target = _runtime_target(
        db, settings, port=body.port, instance_name=body.instance_name)
    port, port_state = _resolve_service_port(db, requested_port)
    plan, action = deployment.next_instance_plan(db, settings, raw, body.project_id,
                                                 instance_name=instance_name, port=port,
                                                 mode=body.mode)
    header = {
        "requested_port": body.port,
        "port": port,
        "instance_name": instance_name,
        "port_identity": port_state.get("identity"),
        "port_selected_by_server": port != body.port,
    }
    if plan is None:
        return {"complete": True, "action": None, "next_step": "GENERATE_CONFIGURATION", **header}
    return {"complete": False, "action": action, "plan_id": plan.id, "sha256": plan.sha256,
            "tier": plan.payload["tier"], "status": plan.status, **header}


@router.post("/configuration")
def configuration(body: ConfigurationRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    from shine.comfyops.models import ComfyInstance
    from shine.comfyops.review_runtime import prepare_review_runtime
    from shine.comfyops.runtime_configuration import require_idle_configuration
    from shine.services import require_project

    require_project(db, body.project_id)
    require_idle_configuration(db)
    db.rollback()  # Wheel verification and extraction do not hold a SQLite transaction.
    port, instance_name, target = _runtime_target(
        db, settings, port=body.port, instance_name=body.instance_name)
    port, port_state = _resolve_service_port(db, port)
    target_id = (target or {}).get("instance_id") if int((target or {}).get("port") or 0) == port else None
    target_instance = db.get(ComfyInstance, target_id) if target_id else None
    target_python = (
        target_instance.payload.get("python")
        if target_instance is not None and isinstance(target_instance.payload, dict)
        else None
    )
    catalog = deployment.load_default_catalog()
    if target_python and "python_executable" in inspect.signature(prepare_review_runtime).parameters:
        runtime = prepare_review_runtime(settings, catalog, python_executable=target_python)
    else:
        runtime = prepare_review_runtime(settings, catalog)
    result = deployment.generate_configuration(
        db, settings, body.project_id, instance_name=instance_name, port=port,
        variant_id=body.variant_id, capability=body.capability,
        instance_id=target_id)
    return {**result, "review_runtime_preparation": runtime,
            "requested_port": body.port, "port": port,
            "installation_id": result.get("instance_id") or (target or {}).get("instance_id"),
            "port_identity": port_state.get("identity"),
            "port_selected_by_server": port != body.port}


def _runtime_target(db, settings, *, port: int | None, instance_name: str | None):
    """The physical installation this request is really about.

    Every step of one preparation - plan, profiles, recipe, image binding,
    service validation - resolves its port and instance name here, so one call
    cannot pick 8189 and the next fall back to the default 8188.
    """
    from shine.comfyops.setup_summary import resolve_installation

    try:
        resolved = resolve_installation(db, settings)
    except Exception:  # noqa: BLE001 - an unreadable ledger must not fabricate a target
        resolved = {"selected": None}
    selected = resolved.get("selected") or {}
    if port is None:
        candidate = selected.get("port")
        port = int(candidate) if isinstance(candidate, int) and not isinstance(candidate, bool) else 8188
    if (not instance_name or instance_name == "shine-h3") and selected.get("name"):
        instance_name = str(selected["name"])
    return int(port), instance_name or "shine-h3", selected


@router.get("/variant-startup-contract")
def variant_startup_contract(variant_id: str, settings: SettingsDep, db: DBSession):
    """Read-only startup contract of one variant: declared facts, not authority.

    An undetermined contract (unknown render-time floors) is returned as-is so
    the workbench can show exactly which upstream evidence is still missing.
    """
    from shine.comfyops.variant_recipe import build_startup_contract

    return build_startup_contract(variant_id)


@router.get("/readiness")
def readiness(settings: SettingsDep, db: DBSession):
    return deployment.deployment_readiness(db, settings)

@router.get('/runtime')
def runtime_state(settings: SettingsDep, db: DBSession):
    from shine.comfyops.runtime_configuration import runtime_report
    return runtime_report(db, settings)


@router.get('/verdict')
def setup_verdict(settings: SettingsDep, db: DBSession):
    """One answer to "can this machine make a film right now?".

    The workbench has three places that talk about the same machine: the
    top-right badge, the director's 基础配置 page and the expert's
    设置 page.  When each of them derives its own conclusion from its own
    endpoint, they disagree - one says the environment is fine while
    another says it is not - and the person is left with no way to tell
    which one to believe.

    This endpoint is the single verdict every surface reads.  It reports the
    same ``production_mode`` the badge shows, plus the one action that moves
    the machine forward, so the badge and both configuration pages cannot
    tell different stories.
    """
    from shine.production_mode import machine_verdict

    return machine_verdict(db, settings)


@router.get('/managed-processes')
def managed_processes(db: DBSession):
    """The renderers and local reviewers this workbench owns right now."""
    from shine.comfyops.renderer_release import describe_managed_processes
    return {"processes": describe_managed_processes(db)}


@router.get('/work-stacks')
def work_stacks(request: Request, db: DBSession):
    """Every background unit this machine is running, including other projects.

    Read-only: it starts nothing, stops nothing and loads no weight.  A stack
    that belongs to another project is listed too, because it is exactly what
    keeps the GPU busy while the open project looks idle.
    """
    from shine.workstacks import work_stack_snapshot

    return work_stack_snapshot(
        db, request.app.state.settings, m4_factory=getattr(request.app.state, "m4_session_factory", None),
    )


@router.get('/hardware-telemetry')
def hardware_telemetry():
    """Read-only snapshot of host CPU, RAM and GPU utilization, power and temperature."""
    from shine.hardware_telemetry import read_hardware_telemetry

    return read_hardware_telemetry()


@router.post('/managed-processes/release')
def release_managed_processes(request: Request, actor: Operator, db: DBSession,
                              body: ManagedReleaseRequest | None = None):
    """Stop the owned renderer and reviewers and give the GPU memory back.

    This is the workbench's own "close the backend" action: ComfyUI and the
    local reviewers are started by this installation, so closing the workbench
    closes them.  A process that serves a running attempt, or whose ownership
    cannot be proven, is reported and left alone.

    ``target_id`` closes exactly one stack (the monitor's own row id).  It runs
    the same evidence checks; a targeted close can never kill a busy renderer
    or a process this installation does not own.

    Under the unified control plane the release runs through the resident
    Worker so it can never race a lifecycle start; when no worker is online
    (a half-dead stack is exactly when this button matters) the API executes
    the same evidence-checked release itself as the executor of last resort.
    """
    from shine.comfyops.renderer_release import release_managed_processes_guarded as release
    from shine.runtime_orchestrator.contracts import orchestrator_enabled

    target = (body.target_id or "").strip() if body is not None else ""
    only = {target} if target else None
    if target and orchestrator_enabled() and _any_worker_online(db):
        # A targeted close is a narrow operator decision; it takes the same
        # lifecycle guards directly so it can name one stack instead of all.
        db.rollback()
        return release(request.app.state.session_factory, actor=actor,
                       reason=f"operator_release:{target}", only=only)
    if not target and orchestrator_enabled() and _any_worker_online(db):
        from uuid import uuid4

        from shine.runtime_orchestrator.api import submit_control_intent

        operation = submit_control_intent(
            request, actor,
            action="release",
            installation_id="workbench",
            idempotency_key=f"managed-release:{uuid4().hex[:12]}",
            reason="managed-processes/release",
            wait_seconds=120.0,
        )
        if operation.status == "SUCCEEDED":
            report = dict(operation.result or {})
            report.setdefault("operation_id", operation.id)
            return report
        if operation.status in ("FAILED", "REFUSED"):
            raise HTTPException(409, {
                "code": operation.failure_code or operation.status,
                "operation_id": operation.id,
            })
        raise HTTPException(409, {
            "code": "RUNTIME_OPERATION_PENDING",
            "detail": "释放意图已受理，但 Worker 尚未执行完成。",
            "operation_id": operation.id,
        })
    # End the liveness read before the guarded release opens its own write
    # transaction: the release takes every involved installation's lifecycle
    # mutex *before* it writes, so it must not inherit a transaction here.
    db.rollback()
    report = release(request.app.state.session_factory, actor=actor,
                     reason="operator_release" + (f":{target}" if target else ""),
                     only=only)
    return report


def _any_worker_online(db) -> bool:
    from shine.runtime_orchestrator.operations import any_worker_online

    return any_worker_online(db)


@router.post('/runtime/activate')
def activate_runtime(body: RuntimeActivationRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    from shine.comfyops.runtime_configuration import activate_runtime as activate
    return activate(db, settings, body.project_id, body.recipe_sha256, actor)


@router.post('/services/validate')
def validate_services(body: ServiceValidationRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Start installed services once, validate their live contracts, stop them."""
    from shine.comfyops.service_validation import validate_services as run
    return run(db, settings, body.project_id, body.recipe_sha256, actor=actor)


def _register_project_profiles(db, project_id: str, *, variant_id: str | None = None,
                                catalog: str | None = None) -> list[dict]:
    """Register this project's H3 Ref2VA workflow profiles from the canonical files.

    Idempotent per project: the default profiles are project-scoped copies, so
    a second project registers its own usable entries instead of being told
    the name was already taken by another project.  A same-name profile inside
    the same project with different graph/parameter_map/media_transfers/mode
    stays a hard conflict (PROFILE_CONTENT_CHANGED); profiles of other
    projects and historical references are never touched.
    """
    from sqlalchemy import select

    from shine.api_comfy import create_workflow_profile
    from shine.comfy.workflow import graph_hash
    from shine.comfyops.variant_binding import resolve_registration_target
    from shine.models import WorkflowProfile
    from shine.schemas import WorkflowProfileCreate

    deployment._require_project(db, project_id)
    binding = resolve_registration_target(variant_id=variant_id, catalog_id=catalog)
    registered = []
    for raw in binding.profiles:
        name = str(raw.get("name"))
        existing = db.scalar(select(WorkflowProfile).where(
            WorkflowProfile.name == name,
            WorkflowProfile.project_id == project_id,
        ))
        if existing:
            current = dict(existing.parameter_map or {})
            target = dict(raw['parameter_map'])
            # A profile registered before the output-size mapping existed only
            # differs by the two standard keys. Adopting them is a forward
            # migration of the project's own copy, audited, never a silent edit
            # of a customized mapping.
            standard_only = (
                existing.graph_sha256 == graph_hash(raw['graph'])
                and existing.mode == raw['mode']
                and (existing.media_transfers or {}) == (raw.get('media_transfers') or {})
                and {key: value for key, value in target.items() if key not in ("width", "height")} == current
                and all(key not in current and target.get(key) for key in ("width", "height"))
            )
            if standard_only:
                from shine.services import add_audit

                existing.parameter_map = target
                add_audit(
                    db, "system", "WORKFLOW_PROFILE_STANDARD_PARAMETERS", "workflow_profile",
                    existing.id,
                    {"name": name, "added": ["width", "height"], "source": "canonical_profile"},
                    project_id=project_id,
                )
                registered.append({"name": name, "profile_id": existing.id,
                                   "status": "STANDARD_PARAMETERS_UPDATED"})
                continue
            if (existing.graph_sha256 != graph_hash(raw['graph'])
                    or current != target
                    or (existing.media_transfers or {}) != (raw.get('media_transfers') or {})
                    or existing.mode != raw['mode']):
                raise HTTPException(409, 'PROFILE_CONTENT_CHANGED')
            registered.append({"name": name, "profile_id": existing.id, "status": "ALREADY_REGISTERED"})
            continue
        request = WorkflowProfileCreate(
            project_id=project_id, name=raw["name"], mode=raw["mode"],
            graph=raw["graph"], parameter_map=raw["parameter_map"],
            media_transfers=raw.get("media_transfers"), required_nodes=raw["required_nodes"],
            checkpoint_id=raw.get("checkpoint_id"),
        )
        profile = create_workflow_profile(request, None, db)
        registered.append({"name": name, "profile_id": profile.id, "status": "REGISTERED"})
    db.commit()
    return registered


@router.post("/profiles")
def profiles(body: ProfileRegistrationRequest, db: DBSession):
    """Register this project's Ref2VA workflow profiles from the canonical files.

    Without a variant the ordinary, audited default catalog is used, exactly as
    before.  With a variant that variant's own catalog and its own profiles are
    registered, so the official W6A8 candidate gets its PDD-free profile and
    never the INT8 baseline's profiles.
    """
    return {"profiles": _register_project_profiles(
        db, body.project_id, variant_id=body.variant_id, catalog=body.catalog)}


@router.post("/profiles/validate")
def validate_profiles(body: ProfileRegistrationRequest, settings: SettingsDep, db: DBSession):
    """Register this project's H3 Ref2VA profiles and verify them on the real renderer.

    Registration alone proves nothing: a profile that names a node or an input
    the installed renderer does not have only fails at render time.  The
    managed renderer is started for the check and stopped again, so the result
    states which nodes and inputs the real installation really offers.  A
    profile that cannot be validated stays unvalidated; the response reports
    the reason instead of claiming a pass.

    Every Ref2VA profile of this project is checked, not only the ones this
    call registered: the project may already carry a wider profile, and the
    production gate reads the project's own profiles.
    """
    from sqlalchemy import select

    from shine.comfyops.service_validation import validate_registered_workflow
    from shine.models import WorkflowProfile

    registered = _register_project_profiles(
        db, body.project_id, variant_id=body.variant_id, catalog=body.catalog)
    by_id = {entry["profile_id"]: entry for entry in registered}
    for profile in db.scalars(
        select(WorkflowProfile).where(WorkflowProfile.project_id == body.project_id,
                                       WorkflowProfile.mode == "Ref2VA")
    ):
        by_id.setdefault(profile.id, {"name": profile.name, "profile_id": profile.id,
                                      "status": "ALREADY_REGISTERED"})
    results = []
    for profile_id, entry in by_id.items():
        try:
            validated = validate_registered_workflow(db, settings, profile_id)
        except HTTPException as exc:
            results.append({**entry, "validated": False,
                            "code": exc.detail if isinstance(exc.detail, str) else "VALIDATION_FAILED",
                            "validated_against": None})
            continue
        results.append({**entry, "validated": True, "code": None,
                        "validated_against": validated})
    return {"profiles": results}


@router.post("/resources/resolve")
def resolve_strategy_resources(body: ResourceResolveRequest, settings: SettingsDep, db: DBSession):
    """Inspect the selected strategy; this never approves, downloads or starts anything."""
    from pydantic import ValidationError

    from shine.comfyops.resource_resolver import resolve_resources
    from shine.strategy import GenerationStrategy

    deployment._require_project(db, body.project_id)
    try:
        strategy = GenerationStrategy.model_validate(body.strategy)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False)) from exc
    return resolve_resources(db, settings, strategy)


@router.post("/resources/install-plan")
def create_resource_install_plan(body: ResourcePlanRequest, settings: SettingsDep, db: DBSession):
    """Freeze a preview into an existing approval-required installation plan."""
    from pydantic import ValidationError

    from shine.comfyops.resource_resolver import managed_installation_pin, resolve_resources
    from shine.comfyops.variant_binding import load_binding
    from shine.strategy import GenerationStrategy

    deployment._require_project(db, body.project_id)
    try:
        strategy = GenerationStrategy.model_validate(body.strategy)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False)) from exc
    preview = resolve_resources(db, settings, strategy)
    if not preview.get("download_eligible") or preview.get("snapshot_sha256") != body.snapshot_sha256:
        raise HTTPException(409, "RESOURCE_SNAPSHOT_CHANGED_OR_INELIGIBLE")
    # Phase A: no managed instance is required to prepare bytes.  When one is
    # named, pin it so phase B binding cannot drift; when absent, the plan is
    # instance-independent and activation happens later through the existing
    # lifecycle, never by downloading against a renderer that does not exist.
    identity = None
    if body.instance_id:
        try:
            identity = managed_installation_pin(db, body.instance_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    binding = load_binding(strategy.model_variant_id, fresh=True)
    context = {"schema": "shine.resource-plan.v2", "strategy": strategy.model_dump(mode="json"),
               "strategy_sha256": strategy.strategy_sha256(), "catalog_sha256": preview["catalog_sha256"],
               "manifest_sha256": preview["manifest_sha256"],
               "recipe_sha256": preview["compiled_recipe_sha256"], "snapshot_sha256": body.snapshot_sha256,
               "instance_id": body.instance_id or None, "instance_pin": identity,
               "source_preference": body.source_preference}
    plan = deployment.create_install_plan(
        db, settings, binding.catalog, [item["component_id"] for item in preview["components"]],
        body.project_id, body.disk_free, variant=binding.manifest,
        qualification={"status": "NOT_EVALUATED_FOR_DOWNLOAD"}, resource_context=context,
    )
    return {"plan_id": plan.id, "sha256": plan.sha256, "status": plan.status,
            "download_bytes": plan.payload["download_bytes"], "disk_required": plan.payload["disk_required"],
            "source_preference": body.source_preference, "production_ready": False}


@router.post("/resources/live-check")
def check_live_resources(body: ResourceInventoryRequest, settings: SettingsDep, db: DBSession):
    from pydantic import ValidationError

    from shine.comfyops.resource_diagnostics import check_owned_node_inputs
    from shine.comfyops.resource_resolver import managed_installation_pin
    from shine.strategy import GenerationStrategy

    deployment._require_project(db, body.project_id)
    try:
        strategy = GenerationStrategy.model_validate(body.strategy)
        managed_installation_pin(db, body.instance_id)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return check_owned_node_inputs(db, body.instance_id, strategy)


@router.post("/resources/inspect-local")
def inspect_local_resources(body: ResourceInventoryRequest, settings: SettingsDep, db: DBSession):
    from pydantic import ValidationError

    from shine.comfyops.resource_inventory import inspect_managed_resources
    from shine.strategy import GenerationStrategy

    deployment._require_project(db, body.project_id)
    try:
        strategy = GenerationStrategy.model_validate(body.strategy)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False)) from exc
    return inspect_managed_resources(db, settings, strategy, body.instance_id)


@router.post("/resources/import-local")
def import_local_resources(body: ResourceInventoryRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    from pydantic import ValidationError

    from shine.comfyops.resource_inventory import import_managed_resources
    from shine.services import add_audit
    from shine.strategy import GenerationStrategy

    deployment._require_project(db, body.project_id)
    if not body.snapshot_sha256:
        raise HTTPException(422, "RESOURCE_INVENTORY_SNAPSHOT_REQUIRED")
    try:
        strategy = GenerationStrategy.model_validate(body.strategy)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False)) from exc
    result = import_managed_resources(db, settings, strategy, body.instance_id, body.snapshot_sha256)
    add_audit(db, actor, "RESOURCE_LOCAL_REUSE", "project", body.project_id,
              {"instance_id": body.instance_id, "snapshot": body.snapshot_sha256,
               "imported": result["imported"], "rejected": result["rejected"],
               "reused_bytes": result["reused_bytes"]}, project_id=body.project_id)
    db.commit()
    return result


@router.get("/variant-readiness")
def variant_readiness(project_id: str, variant_id: str, settings: SettingsDep, db: DBSession):
    """How far one variant got on this machine, and the single next step.

    The five layers are the dependency order: the pinned bytes, the byte-level
    verification, the project-scoped profile, the live node check and finally a
    real shot.  The response names exactly one next step, because "almost
    ready" is not an action.
    """
    from shine.comfyops.variant_binding import load_binding
    from shine.comfyops.variant_readiness import readiness

    deployment._require_project(db, project_id)
    binding = load_binding(variant_id)
    return readiness(db, settings, binding, project_id)


@router.get("/production-gate")
def production_gate(project_id: str, profile_id: str, settings: SettingsDep, db: DBSession):
    """Whether one generation profile may be selected for production right now.

    An accepted variant keeps its historic behaviour.  A candidate variant is
    only selectable when this machine can really execute it; every reason it
    cannot is named.
    """
    from shine.comfyops.profile_gate import profile_gate_report
    from shine.models import WorkflowProfile

    deployment._require_project(db, project_id)
    profile = db.get(WorkflowProfile, profile_id)
    return profile_gate_report(db, settings, project_id, profile)


@router.get('/llm-readiness')
def text_model_readiness(db: DBSession, secrets: Annotated[SecretStore, Depends(secret_store)]):
    from shine.comfyops.llm_readiness import llm_readiness
    return llm_readiness(db, secrets=secrets)


@router.get('/voice-readiness')
def voice_model_readiness(db: DBSession, settings: SettingsDep):
    """Static voice-capability status for the new-machine setup summary."""
    from shine.comfyops.llm_readiness import voice_readiness
    return voice_readiness(db, settings)


@router.get('/voice-runtime')
def voice_runtime(settings: SettingsDep, db: DBSession):
    """The effective local voice configuration and what it can currently do."""
    from shine.comfyops.llm_readiness import voice_readiness
    from shine.voiceops.runtime_config import config_path, load_voice_config

    config = load_voice_config(settings)
    return {
        'config_path': str(config_path(settings)),
        'packages': config.routing(),
        'role_runtimes': {role: spec.model_dump(mode="json") for role, spec in config.runtimes().items()},
        'readiness': voice_readiness(db, settings),
    }


class VoiceRuntimeRequest(BaseModel):
    """Which local package serves which voice role, and how it is executed."""

    model_config = ConfigDict(extra="forbid")
    packages: dict[str, str] = Field(default_factory=dict)
    role_runtimes: dict[str, dict] = Field(default_factory=dict)


@router.post('/voice-runtime')
def configure_voice_runtime(body: VoiceRuntimeRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Pin the local voice packages and their interpreters.

    A role may only be routed to a package that is registered, hash-verified
    and declares the role's capability, and every routed role needs a runtime
    whose interpreter digest and overlay versions match that package.  The
    configuration is rejected as a whole: a half-configured voice path would
    otherwise look ready in the UI and fail on first use.
    """
    from shine.comfyops.models import ModelPackage
    from shine.services import add_audit
    from shine.voiceops.runtime_config import (
        VOICE_ROLE_CAPABILITIES,
        VOICE_ROLES,
        RoleRuntime,
        VoiceRuntimeConfig,
        check_role_runtime,
        save_voice_config,
    )

    packages = {role: identity for role, identity in body.packages.items() if role in VOICE_ROLES}
    unknown = sorted(set(body.packages) - set(VOICE_ROLES))
    if unknown:
        raise HTTPException(422, f"VOICE_ROLE_UNKNOWN: {','.join(unknown)}")
    runtimes: dict[str, RoleRuntime] = {}
    for role, spec in body.role_runtimes.items():
        if role not in VOICE_ROLES:
            raise HTTPException(422, f"VOICE_ROLE_UNKNOWN: {role}")
        try:
            runtimes[role] = RoleRuntime.model_validate(spec)
        except Exception as exc:  # noqa: BLE001 - the pydantic message names the field
            raise HTTPException(422, f"VOICE_RUNTIME_SPEC_INVALID: {role}") from exc

    for role, identity in packages.items():
        package = db.get(ModelPackage, identity)
        if package is None:
            raise HTTPException(409, f"VOICE_PACKAGE_MISSING: {role}")
        capability = VOICE_ROLE_CAPABILITIES[role]
        if capability not in (package.payload.get('capabilities') or []):
            raise HTTPException(409, f"VOICE_CAPABILITY_MISSING: {role}")
        if package.status != 'FILES_VERIFIED_PENDING_RUNTIME':
            raise HTTPException(409, f"VOICE_PACKAGE_NOT_VERIFIED: {role}")
        if role not in runtimes:
            raise HTTPException(409, f"VOICE_ROLE_RUNTIME_REQUIRED: {role}")
        problems = check_role_runtime(role, runtimes[role], package.payload)
        if problems:
            raise HTTPException(409, f"{problems[0]}: {role}")
    for role in runtimes:
        if role not in packages:
            raise HTTPException(409, f"VOICE_ROLE_RUNTIME_PACKAGES_REQUIRED: {role}")

    config = VoiceRuntimeConfig(packages=packages, role_runtimes=runtimes)
    path = save_voice_config(settings, config)
    add_audit(db, actor, 'VOICE_RUNTIME_CONFIGURED', 'voice_runtime', 'local',
              {'roles': sorted(packages), 'config_path': str(path)}, project_id=None)
    db.commit()
    from shine.comfyops.llm_readiness import voice_readiness
    return {
        'config_path': str(path),
        'packages': config.routing(),
        'role_runtimes': {role: spec.model_dump(mode="json") for role, spec in config.runtimes().items()},
        'readiness': voice_readiness(db, settings),
    }


# --- one-stop setup: summary, reconcile, prepared downloads ------------------
#
# These four routes are a facade over machinery that already exists.  They never
# download, hash a multi-GB weight synchronously, start a process or register a
# duplicate row: the facts come from the receipt/package/instance ledgers, and
# everything long belongs to the resident Worker.


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The installation the person is looking at.  Omitted = the one this
    #: machine already resolved to (never "the first entry of a scan list").
    path: str | None = Field(default=None, max_length=1024)
    project_id: str | None = None
    capability: Literal["h3", "image"] = "h3"
    #: The H3 stack the person chose; its own catalog is what gets verified.
    variant_id: str | None = Field(default=None, max_length=120)
    #: Adopt is the one confirmation that represents the instance.  Detection
    #: alone never takes ownership of an external ComfyUI.
    adopt: bool = False
    port: int | None = Field(default=None, ge=1024, le=65535)


class ManualFilesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    capability: Literal["h3", "image", "h3_lms", "h3_pika"] = "h3"


class InstallationChoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    port: int | None = Field(default=None, ge=1024, le=65535)
    project_id: str | None = None


class PrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    capabilities: list[Literal[
        "h3", "image", "moss_krea2", "moss_fast_lora", "moss_base",
        "vlm", "asr", "relayvsr", "h3_lms", "h3_pika", "image_loras", "character_sheet", "h3_motion_loras",
        "mv_audio_analysis", "mv_dance_groove", "mv_dance_beat",
    ]] = Field(
        min_length=1, max_length=13,
    )
    installation_path: str | None = Field(default=None, max_length=1024)
    port: int | None = Field(default=None, ge=1024, le=65535)
    variant_id: str | None = Field(default=None, max_length=80)
    #: Runtime contract validation starts services for a moment.  It is part of
    #: the same authorization, but a person may decline it explicitly.
    verify_runtime: bool = True
    #: Run the bounded deep scan before reconciling, so scattered resources on
    #: other drives are part of the same preparation.
    deep_scan: bool = False


class PreparePlanRequest(PrepareRequest):
    #: None = 客户端探测未知；由服务端 disk_info 做权威判定，避免「探测竞态传 0
    #: → INSUFFICIENT_DISK 假失败」把新机卡死。
    disk_free: int | None = Field(default=None, ge=0)
    include_candidate_ack: bool = False


_discovery_cache: dict[tuple[str, ...], tuple[float, list[str]]] = {}
_DISCOVERY_TTL_SECONDS = 30.0


def _discovered_roots(settings, db) -> list[str]:
    """Scan only when the ledger knows nothing, and never twice within a tick.

    A fresh machine has no instance row, so every ``GET /setup/summary`` would
    otherwise walk the configured roots again - and the page polls while a
    preparation runs.  The cache is short lived and keyed by the roots, so a
    newly copied ComfyUI still shows up within half a minute.
    """
    import time
    from pathlib import Path

    from shine.comfyops.resource_discovery import read_state
    from shine.comfyops.setup_summary import _instance_rows

    if _instance_rows(db):
        return []
    indexed = [row["root"] for row in read_state(db)["resources"]["comfy_roots"]
               if Path(row["root"]).is_dir()]
    if indexed:
        return indexed
    key = tuple(str(row) for row in settings.comfy_probe_roots)
    now = time.monotonic()
    cached = _discovery_cache.get(key)
    if cached is not None and now - cached[0] < _DISCOVERY_TTL_SECONDS:
        return list(cached[1])
    from shine.comfyops.existing_installation import discover

    try:
        found = list(discover(list(settings.comfy_probe_roots)).get("installations") or [])
    except Exception:  # noqa: BLE001 - a failed scan is "nothing found", never a fake hit
        found = []
    _discovery_cache[key] = (now, found)
    return found


@router.get("/summary")
def setup_summary(settings: SettingsDep, db: DBSession, project_id: str | None = None,
                  variant_id: str | None = None, include_mv_dance: bool = False):
    """The single read-only snapshot every setup entry point shares.

    ``GET`` performs no mutation: no file is written, no service is started and
    no package is registered.  Detection is read-only discovery of what is
    already on the machine.  ``variant_id`` scopes the h3 answer to the stack
    the person chose; an unknown variant is refused by name.
    """
    from shine.comfyops.setup_summary import summary

    return summary(db, settings, project_id=project_id, variant_id=variant_id,
                   discovered=_discovered_roots(settings, db), include_mv_dance=include_mv_dance)


@router.get("/missing-files")
def setup_missing_files(settings: SettingsDep, db: DBSession, capabilities: str | None = None):
    """Exactly the files that are absent, with their fixed source and target.

    A "missing files" list derived from a download error would be a list of what
    one host failed to serve.  This one is derived from the pinned catalogues,
    so it is the same list whether the network works or not.
    """
    from shine.comfyops.setup_summary import missing_files

    wanted = [row.strip() for row in (capabilities or "").split(",") if row.strip()]
    return missing_files(db, settings, capabilities=wanted or None)


@router.post("/reconcile")
def setup_reconcile(body: ReconcileRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Queue hash-verification (and optional adoption) on the single preparation task.

    One executor owns verification and adoption: the route validates the target
    installation and enqueues the durable ``RECONCILE`` step for the resident
    Worker instead of running a parallel synchronous write path.
    """
    from shine.comfyops.setup_preparation import enqueue
    from shine.comfyops.setup_summary import resolve_installation, resolve_setup_port

    if body.project_id:
        from shine.services import require_project

        require_project(db, body.project_id)
    discovered = [] if body.path else _discovered_roots(settings, db)
    resolved = resolve_installation(db, settings, path=body.path, discovered=discovered)
    if resolved.get("choice_required") and not body.path:
        raise HTTPException(409, "INSTALLATION_SELECTION_REQUIRED")
    selected = resolved.get("selected") or {}
    path = body.path or selected.get("root")
    if not path:
        raise HTTPException(409, {
            "code": "NO_INSTALLATION_FOUND",
            "message": "这台电脑上还没有可用的 ComfyUI 安装；先准备环境或确认已有安装。",
        })
    port = (
        resolve_setup_port(db, settings, selected, body.port)
        if body.adopt
        else (body.port or selected.get("port"))
    )
    value = enqueue(
        db,
        project_id=body.project_id,
        capabilities=[body.capability],
        installation_path=str(path),
        port=port,
        variant_id=body.variant_id,
        verify_runtime=False,
        actor=actor,
        settings=settings,
        deep_scan=False,
        adopt=body.adopt,
        reconcile_only=True,
    )
    db.commit()
    return {
        "status": value.get("status"),
        "task_id": value.get("task_id"),
        "steps": [row["id"] for row in value.get("steps") or []],
        "message": value.get("message"),
    }


@router.post("/manual-files/reconcile")
def setup_manual_files(body: ManualFilesRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Import files a person downloaded by hand, into the existing cache.

    The staging directory is fixed by the server, the SHA-256 is checked against
    the pinned catalogue and the copy lands in the content-addressed cache the
    installer already consumes.  The browser never names a path.
    """
    from shine.comfyops.setup_reconcile import manual_files_reconcile

    db.rollback()
    return manual_files_reconcile(db, settings, capability=body.capability, actor=actor)


@router.post("/installation-choice")
def setup_installation_choice(body: InstallationChoiceRequest, actor: Operator, db: DBSession):
    """Remember which ComfyUI this machine uses, so nobody is asked twice."""
    from shine.comfyops.setup_summary import record_installation_choice

    value = record_installation_choice(db, root=body.path, port=body.port, actor=actor,
                                       project_id=body.project_id)
    db.commit()
    return {"status": "CONFIRMED", **value}


def _build_prepare_plan(
    body: PreparePlanRequest,
    settings,
    db,
    *,
    discovered: list[str] | None = None,
) -> dict:
    """Single shared prepare-plan projection used by HTTP and Copilot preflight."""
    from shine.comfyops.setup_preparation import plan_prepare_downloads
    from shine.services import require_project

    if body.project_id:
        require_project(db, body.project_id)
    roots = _discovered_roots(settings, db) if discovered is None else discovered
    bundle = plan_prepare_downloads(
        db,
        settings,
        capabilities=list(body.capabilities),
        installation_path=body.installation_path,
        project_id=body.project_id,
        variant_id=body.variant_id,
        verify_runtime=body.verify_runtime,
        discovered=roots,
    )
    return {
        **bundle,
        "plans": [
            {k: v for k, v in row.items() if not k.startswith("_")}
            for row in bundle["plans"]
        ],
    }


@router.post("/prepare-plan")
def setup_prepare_plan(body: PreparePlanRequest, settings: SettingsDep, db: DBSession):
    """What this authorization would change, before anything is approved.

    It creates no plan and starts nothing: the sizes, the components, the
    sources and the side effects are computed from the same catalogues the
    installer uses, so the number a person approves is the number that will be
    fetched.  The actual download plan is still created by ``POST
    /install-plan`` - one approval entry, not two.
    """
    return _build_prepare_plan(body, settings, db)


@router.post("/prepare/execute")
def setup_prepare_execute(body: PrepareRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Queue the durable preparation the person just authorized.

    The route returns immediately: the resident Worker advances the steps, so a
    closed tab, a restart or a reboot resumes instead of restarting.
    """
    from shine.comfyops.setup_preparation import enqueue
    from shine.comfyops.setup_summary import preparation_capabilities, resolve_installation, resolve_setup_port
    from shine.services import require_project

    if body.project_id:
        require_project(db, body.project_id)
    resolved = resolve_installation(db, settings, path=body.installation_path)
    from shine.comfyops.deployment import FILES_ONLY_CAPABILITIES

    capabilities = preparation_capabilities(list(body.capabilities))
    files_only = set(capabilities).issubset(FILES_ONLY_CAPABILITIES)
    if resolved["choice_required"] and not files_only:
        raise HTTPException(409, "INSTALLATION_SELECTION_REQUIRED")
    selected = resolved["selected"] or {}
    port = None if files_only else resolve_setup_port(db, settings, selected, body.port)
    value = enqueue(db, project_id=body.project_id, capabilities=capabilities,
                    installation_path=selected.get("root"), port=port,
                    variant_id=body.variant_id, verify_runtime=body.verify_runtime, actor=actor,
                    settings=settings, deep_scan=body.deep_scan)
    db.commit()
    return {"status": value.get("status"), "task_id": value.get("task_id"),
            "steps": [row["id"] for row in value.get("steps") or []],
            "message": value.get("message")}


@router.post("/prepare/cancel")
def setup_prepare_cancel(actor: Operator, db: DBSession):
    from shine.comfyops.setup_preparation import cancel

    value = cancel(db, actor=actor)
    return {"status": value.get("status") or "IDLE", "task_id": value.get("task_id")}


class TelaBindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)


@router.get("/tela")
def setup_tela_status(settings: SettingsDep, db: DBSession):
    """Read-only status of the optional external Tela inference backend."""
    from shine.tela.binding import tela_machine_readiness

    return tela_machine_readiness(db, settings)


@router.post("/tela/bind")
def setup_tela_bind(body: TelaBindRequest, actor: Operator, settings: SettingsDep, db: DBSession):
    """Validate and bind a locally installed external Tela directory or executable."""
    from shine.services import add_audit
    from shine.tela.binding import bind_tela_installation, tela_machine_readiness

    try:
        facts = bind_tela_installation(db, body.path, actor=actor)
    except ValueError as exc:
        raw = str(exc)
        code, _, msg = raw.partition(":")
        raise HTTPException(
            409,
            {"code": code.strip() or "TELA_BIND_FAILED", "message": (msg or raw).strip()},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            409,
            {"code": "TELA_BIND_FAILED", "message": f"核验 Tela 程序失败：{str(exc)[:260]}"},
        ) from exc
    add_audit(
        db,
        actor,
        "TELA_RUNTIME_BOUND",
        "setup",
        "tela",
        {
            "version": facts.get("version"),
            "abi_version": facts.get("abi_version"),
            "binary_sha256": facts.get("binary_sha256"),
            "gpu_name": facts.get("gpu_name"),
            "gpu_ok": facts.get("gpu_ok"),
        },
    )
    db.commit()
    return tela_machine_readiness(db, settings)


@router.post("/tela/prepare-continuity")
def setup_tela_prepare_continuity(actor: Operator, settings: SettingsDep, db: DBSession):
    """Install one pinned optional local extension; never rewrite the engine binding."""
    from shine.services import add_audit
    from shine.tela.binding import read_tela_binding, tela_machine_readiness
    from shine.tela.mie_runtime import MIE_COMMIT, install_mie_package, mie_capability

    before = mie_capability(Path(settings.data_dir), read_tela_binding(db) or {})
    blockers = before.get("blockers") or []
    if blockers and blockers[0].get("code") != "TELA_MIE_PACKAGE_REQUIRED":
        raise HTTPException(409, {"code": blockers[0]["code"], "message": blockers[0]["detail"]})
    if not before.get("available"):
        try:
            install_mie_package(Path(settings.data_dir))
        except (ValueError, OSError, zipfile.BadZipFile) as exc:
            raise HTTPException(409, {
                "code": "TELA_MIE_INSTALL_FAILED",
                "message": f"Mie-Tela 整备未完成，请检查网络、权限及安装包：{str(exc)[:160]}",
            }) from exc
        add_audit(db, actor, "TELA_MIE_PACKAGE_PREPARED", "setup", "tela", {"plugin_commit": MIE_COMMIT})
        db.commit()
    return tela_machine_readiness(db, settings)


@router.delete("/tela/bind")
def setup_tela_unbind(actor: Operator, settings: SettingsDep, db: DBSession):
    """Remove the optional external Tela binding without deleting any user files."""
    from shine.services import add_audit
    from shine.tela.binding import clear_tela_binding, tela_machine_readiness

    removed = clear_tela_binding(db)
    if removed:
        add_audit(db, actor, "TELA_RUNTIME_UNBOUND", "setup", "tela", {})
        db.commit()
    return tela_machine_readiness(db, settings)
