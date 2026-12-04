"""The locally managed Qwen-Image-2.1 runtime binding and its readiness ladder.

Mirrors ``shine/voiceops/runtime_config.py``: one JSON file under the workbench's
own ``comfyops`` directory, written atomically, digest-addressed, and owned by
the setup capability rather than by whatever happens to be installed on the
machine.

Readiness has four layers and they are not interchangeable.  Only the fourth one
may tell a user that a family can actually be generated:

1. ``NOT_CONFIGURED``      - no binding, or the bound instance is unreachable.
2. ``FILES_VERIFIED``     - every required model file is present and its bytes
                            match the pinned SHA-256.
3. ``GRAPH_VERIFIED``     - a live ``object_info`` really declares every node
                            class and every input the API graph and the parameter
                            map use.
4. ``RENDER_VERIFIED``    - a real small-sample image was produced for THAT
                            family under the current runtime fingerprint.

Evidence is bound to ``qwen_workflow.runtime_fingerprint``.  A new graph, model
file, instance or prompt template changes the fingerprint and downgrades the
family, because an old READY says nothing about the new configuration.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from shine.comfyops.capability import image_vram_advice_for_host
from shine.materialprep import qwen_workflow
from shine.materialprep.engines import moss_krea2, qwen21
from shine.materialprep.image_prompts import template_evidence
from shine.models import utcnow

CONFIG_FILENAME = "image-runtime.json"
GRAPH_EVIDENCE_KEY = "image-graph-verification"

LAYER_NOT_CONFIGURED = "NOT_CONFIGURED"
LAYER_FILES_VERIFIED = "FILES_VERIFIED"
LAYER_GRAPH_VERIFIED = "GRAPH_VERIFIED"
LAYER_RENDER_VERIFIED = "RENDER_VERIFIED"
LAYERS = (LAYER_NOT_CONFIGURED, LAYER_FILES_VERIFIED, LAYER_GRAPH_VERIFIED, LAYER_RENDER_VERIFIED)

FAMILIES = ("character", "scene", "prop")


class ImageRuntimeConfig(BaseModel):
    """The bound instance and the fixed generation parameters.

    ``base_url`` must be loopback unless the operator explicitly allowed a remote
    renderer, because the same guard the H3 path uses applies here.
    """

    config_revision: int = 1
    instance_id: str = ""
    base_url: str = ""
    #: The installation-level identity this binding belongs to.  It is the same
    #: id the managed recipe, the H3 profiles and the service validation use, so
    #: a binding can never quietly describe another physical install.
    installation_id: str = ""
    port: int | None = None
    recipe_sha256: str = ""
    graph_sha256: str = ""
    parameter_map: dict[str, str] = Field(default_factory=dict)
    output_node_id: str = qwen_workflow.OUTPUT_NODE
    output_class_type: str = qwen_workflow.OUTPUT_CLASS_TYPE
    model_root: str = ""
    steps: int = qwen_workflow.DEFAULT_STEPS
    cfg: float = qwen_workflow.DEFAULT_CFG
    sampler_name: str = qwen_workflow.DEFAULT_SAMPLER
    scheduler: str = qwen_workflow.DEFAULT_SCHEDULER
    width: int = qwen_workflow.DEFAULT_RESOLUTION
    height: int = qwen_workflow.DEFAULT_RESOLUTION
    model_files: list[dict[str, Any]] = Field(default_factory=list)
    # Digests of the model files as they were last verified, with the size and
    # modification time they were verified at. The weights here are 16 GiB, so
    # re-hashing them on every readiness read would make the setup card and the
    # Worker unusable. A changed size or a touched file is re-hashed.
    verified_files: list[dict[str, Any]] = Field(default_factory=list)
    bound_at: str = ""


def config_path(settings) -> Path:
    return Path(settings.comfyops_dir) / CONFIG_FILENAME


def load_config(settings) -> ImageRuntimeConfig:
    path = config_path(settings)
    if not path.is_file():
        return ImageRuntimeConfig()
    try:
        return ImageRuntimeConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, OSError):
        # An unreadable binding is "not configured", never a silent default that
        # could point at a different renderer.
        return ImageRuntimeConfig()


def save_config(settings, config: ImageRuntimeConfig) -> Path:
    path = config_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = config.model_dump(mode="json")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(path)
    return path


def config_digest(settings) -> str:
    path = config_path(settings)
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_model_files(config: ImageRuntimeConfig, *, settings=None) -> dict[str, Any]:
    """Hash every required model file against its pinned digest.

    A file that is present but wrong is worse than a missing one: it would render
    something the audit does not describe.  Hashing multi-GB files is expensive,
    so a digest that was already computed for the current size and modification
    time is reused.  The reuse is reported as such: a cached record carries
    "cached": true and the time it was verified, and any change of size or
    modification time forces a real re-hash.
    """
    from shine.comfyops.adoption import runtime_root
    from shine.comfyops.existing_installation import declared_model_family_roots, model_sources

    root = Path(config.model_root) if config.model_root else None
    extra = (runtime_root(settings, root.parent, config.instance_id) / "shine-node-paths.yaml"
             if settings is not None and root is not None else None)
    declared = declared_model_family_roots(root.parent, extra_config=extra) if root is not None else {}
    entries = config.model_files or [dict(entry) for entry in qwen_workflow.MODEL_FILES]
    cached = {entry.get("filename"): entry for entry in (config.verified_files or [])}
    checked, problems = [], []
    for entry in entries:
        if not entry.get("required", True):
            continue
        filename = entry.get("filename") or ""
        record = {"role": entry.get("role"), "filename": filename, "expected_sha256": entry.get("sha256")}
        if root is None:
            problems.append({**record, "code": "IMAGE_MODEL_ROOT_NOT_CONFIGURED"})
            checked.append(record)
            continue
        paths = model_sources(root, entry.get("folder") or "", Path(filename), declared)
        path = next(iter(paths), root / (entry.get("folder") or "") / filename)
        if not path.is_file():
            problems.append({**record, "code": "IMAGE_MODEL_FILE_MISSING", "path_present": False})
        else:
            stat = path.stat()
            if entry.get("bytes") and stat.st_size != entry["bytes"]:
                problems.append({**record, "code": "IMAGE_MODEL_SIZE_MISMATCH", "actual_bytes": stat.st_size})
            else:
                previous = cached.get(filename)
                reusable = (
                    previous
                    and previous.get("sha256")
                    and previous.get("path") == str(path)
                    and previous.get("size") == stat.st_size
                    and previous.get("mtime_ns") == stat.st_mtime_ns
                )
                if reusable:
                    record["actual_sha256"] = previous["sha256"]
                    record["cached"] = True
                    record["verified_at"] = previous.get("verified_at")
                else:
                    digest = hashlib.sha256()
                    with path.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    record["actual_sha256"] = digest.hexdigest()
                    record["cached"] = False
                    record["verified_at"] = utcnow().isoformat()
                    record["size"] = stat.st_size
                    record["mtime_ns"] = stat.st_mtime_ns
                    record["path"] = str(path)
                if entry.get("sha256") and record["actual_sha256"] != entry["sha256"]:
                    problems.append({**record, "code": "IMAGE_MODEL_HASH_MISMATCH"})
        checked.append(record)
    return {"files": checked, "problems": problems, "complete": not problems}


def persist_verification(settings, config: ImageRuntimeConfig, result: dict[str, Any]) -> None:
    """Store the digests that were just computed, so the next read is cheap.

    Only a real hash is stored.  A cached record keeps the size and modification
    time it was taken at, so a changed file is detected and re-hashed instead of
    being trusted.
    """
    fresh = [
        {
            "filename": record.get("filename"),
            "sha256": record.get("actual_sha256"),
            "size": record.get("size"),
            "mtime_ns": record.get("mtime_ns"),
            "path": record.get("path"),
            "verified_at": record.get("verified_at"),
        }
        for record in (result.get("files") or [])
        if record.get("actual_sha256") and not record.get("cached")
    ]
    if not fresh:
        return
    merged = {entry.get("filename"): entry for entry in (config.verified_files or [])}
    for entry in fresh:
        merged[entry["filename"]] = entry
    config.verified_files = list(merged.values())
    save_config(settings, config)


def verify_graph_against_object_info(object_info: dict[str, Any]) -> dict[str, Any]:
    """Prove the pinned graph and parameter map against a live renderer."""
    from shine.comfy.workflow import validate_against_object_info, validate_graph

    graph = qwen_workflow.base_graph()
    validate_graph(graph, required_nodes=qwen_workflow.REQUIRED_NODES)
    report = validate_against_object_info(graph, qwen_workflow.PARAMETER_MAP, object_info)
    output_spec = (object_info.get(qwen_workflow.OUTPUT_CLASS_TYPE) or {})
    report["output_node_class_present"] = bool(output_spec)
    report["complete"] = not report["missing_nodes"] and not report["missing_inputs"] and report[
        "output_node_class_present"
    ]
    return report


def record_graph_verification(db, settings, config: ImageRuntimeConfig,
                              graph_report: dict[str, Any], *, source: str) -> None:
    """Persist one live graph verification as durable evidence.

    The graph layer used to live only in the moment of a live probe: once the
    renderer stopped, every reader fell back to "not verified" and the setup
    card regressed to "cannot run" on a machine that had just proven itself.
    This is the single write point for that fact; it is bound to the runtime
    fingerprint, so a rebind, a model change or a template change invalidates
    it honestly.  Only a complete verification is evidence.
    """
    from shine.models import AppSetting

    if not graph_report or not graph_report.get("complete"):
        return
    fingerprint = current_fingerprint(config)
    row = db.get(AppSetting, GRAPH_EVIDENCE_KEY)
    existing = row.value if row is not None and isinstance(row.value, dict) else {}
    if existing.get("fingerprint") == fingerprint and existing.get("complete"):
        return
    value = {
        "fingerprint": fingerprint,
        "instance_id": config.instance_id,
        "recipe_sha256": config.recipe_sha256,
        "graph_sha256": config.graph_sha256 or qwen_workflow.BASE_GRAPH_SHA256,
        "complete": True,
        "missing_nodes": [],
        "missing_inputs": [],
        "output_node_class_present": True,
        "source": source,
        "verified_at": utcnow().isoformat(),
    }
    if row is None:
        db.add(AppSetting(key=GRAPH_EVIDENCE_KEY, value=value))
    else:
        row.value = value
    db.commit()


def persisted_graph_verification(db, settings, config: ImageRuntimeConfig) -> dict[str, Any] | None:
    """The durable graph fact for this exact fingerprint, or None."""
    from shine.models import AppSetting

    row = db.get(AppSetting, GRAPH_EVIDENCE_KEY)
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    if not value.get("complete"):
        return None
    if value.get("fingerprint") != current_fingerprint(config):
        return None
    return value


def current_fingerprint(config: ImageRuntimeConfig, *, graph_report: dict[str, Any] | None = None) -> str:
    """The identity readiness evidence is bound to.

    Only the configuration is identity. Whether the bound renderer answered the
    ``object_info`` probe a moment ago is readiness - a layer above this hash -
    and must never leak into it: a single unreachable probe would otherwise
    rewrite the fingerprint and silently invalidate every family that was
    already rendered for real.
    """
    del graph_report  # kept in the signature for callers that just probed; not identity
    prompt_template = template_evidence()
    return qwen21.runtime_fingerprint(
        graph_sha256=config.graph_sha256 or qwen_workflow.BASE_GRAPH_SHA256,
        model_files=[
            {
                "role": entry.get("role"),
                "filename": entry.get("filename"),
                "bytes": entry.get("bytes"),
                "sha256": entry.get("actual_sha256") or entry.get("sha256"),
            }
            for entry in (config.model_files or [dict(e) for e in qwen_workflow.MODEL_FILES])
            if entry.get("required", True)
        ],
        instance_identity={
            "instance_id": config.instance_id,
            "base_url": config.base_url,
        },
        prompt_template_version=prompt_template["template_version"],
        prompt_template_sha256=qwen_workflow.graph_hash(prompt_template),
    )


def render_verified_families(db, fingerprint: str) -> dict[str, str]:
    """Families with a real successful sample under this exact fingerprint.

    There are two doors into a real sample and they must agree: the material
    queue's validation batch and the asset centre's "run one local validation"
    task. Both render through the same bound renderer and record the same
    fingerprint, so both count - otherwise a user who validated in one place
    would still be refused in the other with no way out.
    """
    from sqlalchemy import select

    from shine.materialprep.models import MaterialImageAttempt, MaterialItem, MaterialRun

    verified: dict[str, str] = {}
    attempts = db.scalars(
        select(MaterialImageAttempt).where(
            MaterialImageAttempt.status == "SUCCEEDED",
            MaterialImageAttempt.runtime_fingerprint == fingerprint,
        )
    ).all()
    for attempt in attempts:
        if not attempt.candidate_id:
            continue
        if (attempt.payload or {}).get("renderer_owned") is not True:
            continue
        item = db.get(MaterialItem, attempt.item_id)
        run = db.get(MaterialRun, attempt.run_id)
        if item is None or run is None:
            continue
        if (run.payload or {}).get("kind") != "validation":
            continue
        family = (item.payload or {}).get("family")
        if family in FAMILIES and family not in verified:
            verified[family] = attempt.id

    for family, task_id in _library_validation_families(db, fingerprint).items():
        verified.setdefault(family, task_id)
    return verified


def _library_validation_families(db, fingerprint: str) -> dict[str, str]:
    """Validation samples the asset centre produced under this fingerprint.

    The rule for "this task really wrote bytes" lives in
    ``shine.asset_center.evidence`` so both workspaces read the same evidence.
    """
    from shine.asset_center.evidence import validated_families

    return validated_families(db, fingerprint)


def _renderer_state(db, settings, instance_id: str) -> dict[str, Any]:
    """The state of the managed renderer that would serve this runtime.

    The renderer is the workbench's own process: it is started here, proved to
    be ours, and released again by the same path that closes the rest of the
    local backends.
    """
    if not instance_id:
        return {"state": "NOT_BOUND", "instance_id": "", "port": None, "pid": None}
    from shine.comfyops.image_renderer import image_renderer_state

    return image_renderer_state(db, settings, instance_id)


def _renderer_blocker(db, settings, instance_id: str, *, state: str | None = None) -> dict[str, Any] | None:
    """The named blocker of a renderer that cannot serve this runtime.

    ``None`` when the renderer was never started, is running, or cannot be
    proven either way: an unproven state is a refusal to guess, not a crash.
    """
    if not instance_id:
        return None
    from shine.comfyops.image_renderer import renderer_blocker

    return renderer_blocker(db, settings, instance_id=instance_id, state=state)


def image_binding_state(
    settings,
    *,
    config: ImageRuntimeConfig | None = None,
    recipe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single decision point for whether the image binding matches the recipe on disk."""
    from shine.comfyops.image_renderer import image_recipe_state

    cfg = config if config is not None else load_config(settings)
    rec = recipe if recipe is not None else image_recipe_state(settings)
    configured = bool(cfg.base_url and cfg.instance_id)
    if not configured:
        state = "NOT_BOUND"
    elif rec["state"] != "READY":
        state = "PENDING_RECIPE"
    elif rec.get("instance_id") and rec["instance_id"] != cfg.instance_id:
        state = "PENDING_RECIPE"
    elif rec.get("port") and cfg.port and int(rec["port"]) != int(cfg.port):
        state = "PENDING_RECIPE"
    elif cfg.recipe_sha256 and rec.get("recipe_sha256") != cfg.recipe_sha256:
        state = "PENDING_RECIPE"
    else:
        state = "READY"
    return {
        "configured": configured,
        "binding_state": state,
        "config": cfg,
        "recipe": rec,
    }


def align_bound_recipe(
    settings,
    *,
    instance_id: str,
    port: int,
) -> bool:
    """Keep an already-bound image runtime on this installation aligned with its shared recipe."""
    from shine.comfyops.image_renderer import image_recipe_state

    recipe = image_recipe_state(settings)
    if recipe["state"] != "READY" or recipe.get("instance_id") != instance_id or recipe.get("port") != port:
        return False
    recipe_sha256 = recipe["recipe_sha256"]
    config = load_config(settings)
    if not config.base_url or config.instance_id != instance_id:
        return False
    if config.port and int(config.port) != int(port):
        return False
    if config.recipe_sha256 == recipe_sha256:
        return False
    updated = config.model_copy(
        update={
            "config_revision": config.config_revision + 1,
            "recipe_sha256": recipe_sha256,
            "bound_at": utcnow().isoformat(),
        }
    )
    save_config(settings, updated)
    return True


def moss_model_names(
    settings, config: ImageRuntimeConfig, mode: str, params: dict,
) -> tuple[dict[str, str], str]:
    """Resolve ComfyUI loader relative filenames for one MOSS/Krea2 mode without re-auditing hashes.

    Checks declared model directories only to discover subfolder placement (for
    example ``Qwen/qwen_image_vae.safetensors``); falls back to the pinned
    filename and lets ComfyUI report any genuinely missing weight at run time.
    """
    from shine.comfyops.adoption import runtime_root
    from shine.comfyops.existing_installation import declared_model_family_roots, model_sources

    catalog = moss_krea2.manifest()
    components = moss_krea2.required_components(catalog, mode, params)
    model_root = getattr(config, "model_root", "")
    root = Path(model_root) if model_root else None
    declared: dict[str, list[Path]] = {}
    if root is not None and getattr(config, "instance_id", None):
        try:
            declared = declared_model_family_roots(
                root.parent,
                extra_config=runtime_root(settings, root.parent, config.instance_id) / "shine-node-paths.yaml",
            )
        except Exception:  # noqa: BLE001 - path lookup falls back to catalog defaults
            declared = {}
    names: dict[str, str] = {}
    for comp in components:
        role = comp["role"]
        folder = comp["destination_family"]
        filename = comp["files"][0]["relative_path"]
        chosen = filename
        if root is not None:
            candidates = [filename, f"Qwen/{filename}"] if role == "krea_vae" else [filename]
            for cand in candidates:
                if model_sources(root, folder, Path(cand), declared):
                    chosen = str(Path(cand))
                    break
        names[role] = chosen
    graphs = moss_krea2.contract_graphs(mode, names, params)
    fingerprint = moss_krea2.runtime_fingerprint(config, catalog, components, graphs)
    return names, fingerprint


def moss_runtime_evidence(
    db, settings, config: ImageRuntimeConfig, *, params: dict, object_info: dict | None,
) -> dict[str, dict[str, Any]]:
    """Inspect the selected MOSS/Krea graphs and their files on the shared binding."""
    from sqlalchemy.dialects.sqlite import insert

    from shine.comfyops.adoption import runtime_root
    from shine.comfyops.existing_installation import declared_model_family_roots, model_sources
    from shine.comfyops.verification_receipts import file_digest
    from shine.models import AppSetting

    catalog = moss_krea2.manifest()
    binding = image_binding_state(settings, config=config)
    model_root = getattr(config, "model_root", "")
    blocker = None
    if not model_root or not binding["configured"]:
        blocker = "IMAGE_RUNTIME_NOT_BOUND"
    elif binding["binding_state"] != "READY":
        blocker = "IMAGE_RENDERER_RECIPE_MISSING"

    root = Path(model_root)
    declared = (
        declared_model_family_roots(root.parent, extra_config=(
            runtime_root(settings, root.parent, config.instance_id) / "shine-node-paths.yaml"
        )) if blocker is None else {}
    )
    cache_dir = Path(settings.comfyops_dir) / "model-verification"
    verified: dict[str, tuple[str, dict | None]] = {}

    def check(component: dict) -> tuple[str, dict | None]:
        entry, = component["files"]
        role, folder = component["role"], component["destination_family"]
        filename = entry["relative_path"]
        detail = {"role": role, "filename": filename}
        if component["status"] != "READY" or not entry["size"] or len(entry["sha256"]) != 64:
            return filename, {**detail, "code": "IMAGE_MODEL_PIN_PENDING_LOCAL_VERIFICATION"}
        # The shared Qwen VAE is also distributed inside a Qwen subfolder.
        candidates = [filename, f"Qwen/{filename}"] if role == "krea_vae" else [filename]
        for name in candidates:
            paths = model_sources(root, folder, Path(name), declared)
            if not paths:
                continue
            # ComfyUI resolves a loader name to one file. Refuse duplicate
            # candidates whose search precedence cannot be proven from /object_info.
            if len(paths) != 1:
                return name, {**detail, "code": "IMAGE_MODEL_PATH_AMBIGUOUS"}
            proof = file_digest(paths[0], entry["sha256"], entry["size"], cache_dir=cache_dir)
            return str(Path(name)), None if proof["verified"] else {
                **detail, "code": "IMAGE_MODEL_BYTES_NOT_VERIFIED", "reason": proof.get("reason"),
            }
        return filename, {**detail, "code": "IMAGE_MODEL_FILE_MISSING"}

    reports = {}
    for mode in moss_krea2.SPEC.supported_modes:
        components = moss_krea2.required_components(catalog, mode, params)
        problems = [{"code": blocker}] if blocker else []
        names = {row["role"]: row["files"][0]["relative_path"] for row in components}
        if blocker is None:
            for row in components:
                role = row["role"]
                if role not in verified:
                    verified[role] = check(row)
                names[role], problem = verified[role]
                if problem:
                    problems.append(problem)
        graphs = moss_krea2.contract_graphs(mode, names, params)
        fingerprint = moss_krea2.runtime_fingerprint(config, catalog, components, graphs) if model_root else None
        layer = LAYER_NOT_CONFIGURED if problems else LAYER_FILES_VERIFIED
        graph_report = None
        if layer == LAYER_FILES_VERIFIED:
            key = f"image-graph:{fingerprint}"
            previous = db.get(AppSetting, key)
            if object_info is not None:
                stages = {stage.key: moss_krea2.verify_graph(stage, graph, object_info) for stage, graph in graphs}
                graph_report = {"stages": stages, "complete": all(row["complete"] for row in stages.values())}
                if graph_report["complete"]:
                    if previous is None:
                        db.execute(insert(AppSetting).values(key=key, value=graph_report).on_conflict_do_nothing())
                elif previous is not None:
                    db.delete(previous)
            elif previous is not None:
                graph_report = previous.value
            if graph_report and graph_report["complete"]:
                layer = LAYER_GRAPH_VERIFIED
            else:
                problems.append({"code": "IMAGE_GRAPH_NOT_VERIFIED", **(graph_report or {})})
        reports[mode] = {"layer": layer, "fingerprint": fingerprint, "names": names,
                         "blockers": problems, "graph_report": graph_report}
    return reports


def readiness(db, settings, *, object_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """The four-layer report the setup card and the generate gate both read.

    ``configured`` keeps its historic, narrow meaning - a binding was saved.
    A saved binding is *not* a runnable renderer: the managed recipe is a
    separate fact, and only ``binding_state == "READY"`` may tell a person the
    image capability can actually start.  That distinction is what used to make
    ``IMAGE_RENDERER_RECIPE_MISSING`` show up after a page had already said the
    capability was configured.
    """
    binding = image_binding_state(settings)
    config = binding["config"]
    configured = binding["configured"]
    recipe = binding["recipe"]
    binding_state = binding["binding_state"]
    files = verify_model_files(config, settings=settings) if config.model_root else {
        "files": [], "problems": [], "complete": False}
    if config.model_root:
        # Store what was just hashed, so the next read does not hash 16 GiB again.
        persist_verification(settings, config, files)
    graph_report = verify_graph_against_object_info(object_info) if object_info else None
    if graph_report is not None and graph_report.get("complete"):
        record_graph_verification(db, settings, config, graph_report, source="live_probe")
    elif graph_report is None:
        # No live probe right now: the durable fact from the last live
        # verification under this exact fingerprint is the same answer.
        persisted = persisted_graph_verification(db, settings, config)
        if persisted is not None:
            graph_report = {**persisted, "persisted": True}
    fingerprint = current_fingerprint(config, graph_report=graph_report)
    renderer = _renderer_state(db, settings, config.instance_id)
    renderer_blocker = _renderer_blocker(db, settings, config.instance_id, state=renderer.get("state"))

    layer = LAYER_NOT_CONFIGURED
    blockers: list[dict[str, Any]] = []
    if not configured:
        blockers.append({"code": "IMAGE_RUNTIME_NOT_BOUND", "layer": LAYER_NOT_CONFIGURED})
    elif binding_state == "PENDING_RECIPE":
        blockers.append({"code": "IMAGE_RENDERER_RECIPE_MISSING", "layer": LAYER_NOT_CONFIGURED,
                         "auto_recovery": "PREPARE_ENVIRONMENT"})
    elif not files["complete"]:
        layer = LAYER_NOT_CONFIGURED
        blockers.extend(files["problems"])
    else:
        layer = LAYER_FILES_VERIFIED
        # A historical IMAGE_RENDERER_RECIPE_MISMATCH from before the recipe
        # was aligned no longer applies once binding_state == "READY".
        effective_renderer_blocker = (
            None
            if (renderer_blocker is not None
                and binding_state == "READY"
                and renderer_blocker.get("code") == "IMAGE_RENDERER_RECIPE_MISMATCH")
            else renderer_blocker
        )
        if effective_renderer_blocker is not None:
            # A renderer that is gone has its own cause.  Reporting it as an
            # unverified graph would hide the reason the picture cannot be
            # rendered and send the person to the wrong place.
            blockers.append({"code": effective_renderer_blocker["code"], "layer": LAYER_GRAPH_VERIFIED,
                             **{key: value for key, value in effective_renderer_blocker.items() if key != "code"}})
        elif graph_report is None:
            blockers.append({"code": "IMAGE_GRAPH_NOT_VERIFIED", "layer": LAYER_GRAPH_VERIFIED})
        elif not graph_report["complete"]:
            blockers.append({"code": "IMAGE_GRAPH_NOT_VERIFIED", **graph_report})
        else:
            layer = LAYER_GRAPH_VERIFIED

    from shine.asset_center.character_sheet import project_character_sheet_lora
    from shine.asset_center.scene_sheet import project_scene_sheet_lora

    verified = render_verified_families(db, fingerprint) if layer == LAYER_GRAPH_VERIFIED else {}
    families = {
        family: {
            "layer": LAYER_RENDER_VERIFIED if family in verified else layer,
            "evidence_attempt_id": verified.get(family),
            "can_generate": family in verified,
        }
        for family in FAMILIES
    }
    character_sheet_lora = project_character_sheet_lora(
        db, settings, object_info=object_info, probe_comfy=False
    )
    scene_sheet_lora = project_scene_sheet_lora(
        db, settings, object_info=object_info, probe_comfy=False
    )
    return {
        "configured": configured,
        "runnable": binding_state == "READY" and layer != LAYER_NOT_CONFIGURED,
        "binding_state": binding_state,
        "recipe": recipe,
        "layer": layer,
        "families": families,
        "character_sheet_lora": character_sheet_lora,
        "scene_sheet_lora": scene_sheet_lora,
        "renderer": renderer,
        "fingerprint": fingerprint,
        "config_revision": config.config_revision,
        "config_digest": config_digest(settings),
        "graph_sha256": config.graph_sha256 or qwen_workflow.BASE_GRAPH_SHA256,
        "output_node_id": config.output_node_id,
        "output_class_type": config.output_class_type,
        "model_files": files["files"],
        "graph_report": graph_report,
        "prompt_template": template_evidence(),
        "blockers": blockers,
        # The setup card states the four layers; the card's own VRAM class and
        # the advice for it belong in the same answer.  ``verified`` is empty
        # unless the runtime reached GRAPH_VERIFIED, so the advice then says
        # honestly that the small samples have not passed on this machine.
        "vram_advice": image_vram_advice_for_host(
            settings, runtime_verified=all(family in verified for family in FAMILIES),
        ),
        "license": {
            "name": "Qwen RESEARCH LICENSE AGREEMENT",
            "release_date": "2026-09-20",
            "scope": "NON_COMMERCIAL_RESEARCH_OR_EVALUATION_ONLY",
            "note": (
                "第 1.i 条将非商业用途限定为研究或评估；第 2.b 条要求商业使用另行取得许可。"
                "素材晋升不产生任何商业授权。"
            ),
        },
        "upstream": {
            "template_repository": qwen_workflow.TEMPLATE_REPOSITORY,
            "template_commit": qwen_workflow.TEMPLATE_COMMIT,
            "template_sha256": qwen_workflow.TEMPLATE_SHA256,
            "model_repository": qwen_workflow.MODEL_REPOSITORY,
            "model_revision": qwen_workflow.MODEL_REVISION,
            "required_bytes": qwen_workflow.REQUIRED_MODEL_BYTES,
        },
    }
