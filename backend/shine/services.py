from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.h3.compiler import (
    BASE_RULE_SHA256,
    REF_RULE_SHA256,
    RULE_VERSION,
    SKILL_SHA256,
    CompiledPrompt,
    H3PromptCompiler,
    PromptCompilationError,
    validate_reference_capacity,
)
from shine.media.continuity import is_reverse_scene_view, same_scene_cut_source_intents
from shine.models import (
    Asset,
    AuditEvent,
    Job,
    JobDependency,
    Project,
    ProjectDocument,
    ProjectTerminology,
    Shot,
    ShotAssetBinding,
    StyleVersion,
    WorkflowProfile,
)
from shine.schemas import (
    ContinuityMode,
    CreateJob,
    FrameRole,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    RenderProvider,
    RenderRequest,
    RequestedAsset,
    ShotBindingInput,
    ShotSpec,
    StyleBible,
)
from shine.security import (
    MAX_REFERENCE_COUNTS,
    MAX_TOTAL_REFERENCES,
    sanitize_payload,
    sha256_bytes,
    storage_relative_path,
)

JOB_TRANSITIONS = {
    "PLANNED": {"QUEUED", "NEEDS_REVIEW", "WAITING_ASSET"},
    "WAITING_ASSET": {"PLANNED", "NEEDS_REVIEW"},
    "READY": {"QUEUED", "NEEDS_REVIEW"},
    "QUEUED": {"SUBMITTING", "NEEDS_REVIEW"},
    "SUBMITTING": {"RUNNING", "FAILED", "REPAIR_PENDING", "NEEDS_REVIEW"},
    "RUNNING": {"QC_PENDING", "FAILED", "NEEDS_REVIEW"},
    "QC_PENDING": {"PASSED", "REPAIR_PENDING", "NEEDS_REVIEW", "FAILED"},
    "PASSED": {"NEEDS_REVIEW"},
    "REPAIR_PENDING": {"READY", "FAILED", "NEEDS_REVIEW", "QUEUED"},
    # NEEDS_REVIEW may only move forward again through external
    # reconciliation, which proves that the original submission exists.
    # FAILED is reachable only through an explicit local-user abandon decision.
    "NEEDS_REVIEW": {"RUNNING", "FAILED"},
    "FAILED": set(),
}

ACTIVE_JOB_STATUSES = {"QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING"}


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _style_has_cjk(style: StyleBible) -> bool:
    import re

    return bool(re.search(r"[一-鿿]", " ".join(str(value) for value in style.model_dump().values())))


def add_audit(
    db: Session,
    actor: str,
    event_type: str,
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any] | None = None,
    *,
    project_id: str | None = None,
) -> None:
    resolved_project = project_id or (entity_id if entity_type == "project" else None)
    db.add(
        AuditEvent(
            project_id=resolved_project,
            actor=actor,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=sanitize_payload(payload or {}),
        )
    )


def transition(job: Job, next_status: str) -> None:
    if next_status not in JOB_TRANSITIONS.get(job.status, set()):
        raise HTTPException(
            status_code=409,
            detail=f"Illegal job transition: {job.status} -> {next_status}",
        )
    job.status = next_status
    job.state_version = (job.state_version or 0) + 1


def try_transition(job: Job, next_status: str) -> bool:
    if next_status not in JOB_TRANSITIONS.get(job.status, set()):
        return False
    job.status = next_status
    job.state_version = (job.state_version or 0) + 1
    return True


def require_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


#: One hard limit for imported scripts, shared by the upload route and the
#: copilot's controlled import action.
MAX_SCRIPT_BYTES = 20 * 1024 * 1024


def canonical_project_language(value: str) -> str:
    """The project language in the one form the H3 prompt may use."""
    from shine.h3.spoken_language import SPOKEN_LANGUAGES, canonical_spoken_language

    canonical = canonical_spoken_language(value)
    if canonical is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "Project language must be written in English so it can be stated in the H3 prompt; "
                f"allowed values are {', '.join(SPOKEN_LANGUAGES)}"
            ),
        )
    return canonical


def create_project(
    db: Session,
    *,
    title: str,
    description: str = "",
    language: str = "Chinese",
    actor: str = "user",
) -> Project:
    """Create one empty project (the only executor of ``POST /projects``)."""
    project = Project(
        title=(title or "").strip(),
        description=description,
        language=canonical_project_language(language),
    )
    if not project.title:
        raise HTTPException(status_code=422, detail="Project title cannot be blank")
    db.add(project)
    db.flush()
    add_audit(db, actor, "PROJECT_CREATED", "project", project.id, project_id=project.id)
    db.commit()
    db.refresh(project)
    return project


def switch_script_basis(db, project, document, *, actor: str = "user") -> bool:
    """The single executor for switching the production basis.

    Only an already-imported document of the same project may become the basis;
    packages confirmed against the previous basis stay readable by id.
    """
    if document.project_id != project.id:
        raise ValueError("CROSS_PROJECT_DOCUMENT")
    changed = project.current_document_id != document.id
    if changed:
        previous = project.current_document_id
        project.current_document_id = document.id
        add_audit(
            db,
            actor,
            "SCRIPT_BASIS_SELECTED",
            "project_document",
            document.id,
            {"previous_document_id": previous, "sha256": document.sha256},
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
    return changed


def update_project_settings(
    db: Session,
    project: Project,
    updates: dict[str, Any],
    *,
    actor: str = "user",
) -> Project:
    """Apply user-level project settings (one executor for the PATCH route)."""
    clean = {key: value for key, value in updates.items() if value is not None}
    if "language" in clean:
        clean["language"] = canonical_project_language(clean["language"])
    for key, value in clean.items():
        setattr(project, key, value)
    add_audit(
        db,
        actor,
        "PROJECT_SETTINGS_UPDATED",
        "project",
        project.id,
        {"fields": sorted(clean)},
        project_id=project.id,
    )
    db.commit()
    db.refresh(project)
    return project


def import_project_document(
    db: Session,
    project: Project,
    *,
    filename: str,
    content: bytes,
    content_type: str | None = None,
    actor: str = "user",
) -> tuple[ProjectDocument, bool]:
    """Parse, deduplicate and store one imported document.

    This is the single executor of both the upload route and the copilot action,
    so an imported document is byte-for-byte the same fact regardless of how
    the person supplied it.  Returns ``(document, created)``.
    """
    from shine.agents.script import parse_document
    from shine.security import safe_filename

    if len(content) > MAX_SCRIPT_BYTES:
        raise HTTPException(status_code=413, detail="Script documents are limited to 20 MiB")
    leaf = safe_filename(filename)
    parsed = parse_document(leaf, content)
    digest = sha256_bytes(content)
    duplicate = db.scalar(
        select(ProjectDocument).where(
            ProjectDocument.project_id == project.id, ProjectDocument.sha256 == digest
        )
    )
    if duplicate:
        return duplicate, False
    document = ProjectDocument(
        project_id=project.id,
        filename=leaf,
        content_type=content_type or "application/octet-stream",
        sha256=digest,
        source_format=parsed.source_format,
        text=parsed.text,
        parsed=parsed.parsed or None,
    )
    db.add(document)
    db.flush()
    # The first script in an empty project is naturally its basis.  A later
    # upload only becomes a candidate; switching the production source stays
    # an explicit action.
    if not project.current_document_id:
        project.current_document_id = document.id
    add_audit(
        db,
        actor,
        "SCRIPT_DOCUMENT_IMPORTED",
        "project_document",
        document.id,
        {"source_format": parsed.source_format, "sha256": digest, "text_length": len(parsed.text)},
        project_id=project.id,
    )
    db.commit()
    db.refresh(document)
    return document, True


def require_shot(db: Session, project_id: str, shot_id: str) -> Shot:
    shot = db.get(Shot, shot_id)
    if not shot or shot.project_id != project_id:
        raise HTTPException(status_code=404, detail="Shot not found in this project")
    return shot


def store_asset_file(root: Path, digest: str, content: bytes) -> str:
    relative = storage_relative_path(digest)
    target = root / relative
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            temporary = target.with_name(f"{target.name}.{uuid4().hex}.partial")
            try:
                temporary.write_bytes(content)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            raise HTTPException(status_code=507, detail="Local storage is full") from exc
        raise HTTPException(status_code=500, detail="Unable to store the uploaded asset") from exc
    return relative


def update_style_draft(
    db: Session,
    project: Project,
    style: StyleBible,
    *,
    preserve_director_style: bool = False,
) -> None:
    project.style_draft = style.model_dump(mode="json")
    if preserve_director_style and project.director_style_draft:
        from shine.director_styles.service import validate_binding

        binding = deepcopy(project.director_style_draft)
        entry, resolution = validate_binding(binding)
        payload = style.model_dump(mode="json")
        binding["style_bible_snapshot"] = payload
        binding["style_bible_sha256"] = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        binding["profile_snapshot"] = entry.profile.model_dump(mode="json")
        binding["preview_resolution"] = resolution.model_dump(mode="json")
        project.director_style_draft = binding
    else:
        project.director_style_draft = None
    add_audit(db, "user", "STYLE_DRAFT_UPDATED", "project", project.id, project_id=project.id)


def _style_hash(snapshot: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json(snapshot).encode("utf-8"))


def freeze_style(
    db: Session, project: Project, *, approval_note: str = "", actor: str = "user"
) -> tuple[StyleVersion, dict[str, Any]]:
    if not project.style_draft:
        raise HTTPException(status_code=409, detail="Save all seven style dimensions before freezing")
    snapshot = StyleBible.model_validate(project.style_draft).model_dump(mode="json")
    digest = _style_hash(snapshot)
    style_binding = deepcopy(project.director_style_draft)
    if style_binding:
        from shine.director_styles.service import validate_binding

        validate_binding(style_binding, expected_style=snapshot)
    previous_id = project.frozen_style_version_id
    previous = db.get(StyleVersion, previous_id) if previous_id else None
    if (previous and previous.sha256 == digest
            and (previous.director_style_binding or None) == (style_binding or None)):
        raise HTTPException(status_code=409, detail="The style draft is identical to the current frozen version")
    version_number = max((row.version for row in project.style_versions), default=0) + 1
    frozen = StyleVersion(
        project_id=project.id,
        version=version_number,
        snapshot=snapshot,
        sha256=digest,
        director_style_binding=style_binding,
        approved_by=actor,
        approval_note=approval_note,
    )
    db.add(frozen)
    db.flush()
    project.frozen_style_version_id = frozen.id
    add_audit(
        db,
        actor,
        "STYLE_FROZEN",
        "style_version",
        frozen.id,
        {
            "sha256": digest,
            "version": version_number,
            "previous_version_id": previous_id,
            "director_style": (
                {
                    "profile_id": style_binding.get("profile_id"),
                    "profile_version": style_binding.get("profile_version"),
                    "profile_sha256": style_binding.get("profile_sha256"),
                    "resolution_sha256": style_binding.get("resolution_sha256"),
                }
                if style_binding else None
            ),
        },
        project_id=project.id,
    )
    impact = analyze_style_impact(db, project, previous_id=previous_id, new_version_id=frozen.id)
    return frozen, impact


def analyze_style_impact(
    db: Session, project: Project, *, previous_id: str | None, new_version_id: str
) -> dict[str, Any]:
    affected_shots = [
        shot
        for shot in db.scalars(select(Shot).where(Shot.project_id == project.id)).all()
        if (shot.spec.get("style_version_id") or "") != new_version_id
    ]
    if previous_id is None:
        return {"previous_style_version_id": None, "affected_shot_ids": [], "invalidated_job_ids": []}
    invalidated: list[str] = []
    for job in db.scalars(select(Job).where(Job.project_id == project.id)).all():
        if job.style_version_id != previous_id:
            continue
        if job.status in {"PASSED", "FAILED", "NEEDS_REVIEW"}:
            continue
        job.stale = True
        job.failure_code = "STYLE_VERSION_SUPERSEDED"
        if try_transition(job, "NEEDS_REVIEW"):
            invalidated.append(job.id)
            add_audit(
                db,
                "orchestrator",
                "JOB_STYLE_SUPERSEDED",
                "job",
                job.id,
                {"previous_version_id": previous_id, "new_version_id": new_version_id},
                project_id=project.id,
            )
    if affected_shots:
        add_audit(
            db,
            "orchestrator",
            "STYLE_IMPACT_ANALYZED",
            "project",
            project.id,
            {
                "affected_shot_count": len(affected_shots),
                "invalidated_job_count": len(invalidated),
            },
            project_id=project.id,
        )
    return {
        "previous_style_version_id": previous_id,
        "affected_shot_ids": sorted(shot.id for shot in affected_shots),
        "invalidated_job_ids": sorted(invalidated),
    }


def validate_shot_style(
    db: Session,
    project_id: str,
    spec: ShotSpec,
    *,
    existing_style_version_id: str | None = None,
    require_current: bool = False,
) -> StyleVersion:
    if not spec.style_version_id:
        raise HTTPException(status_code=422, detail="A shot must reference a frozen style version")
    style = db.get(StyleVersion, spec.style_version_id)
    if not style or style.project_id != project_id:
        raise HTTPException(status_code=422, detail="Shot must reference a frozen style version in this project")
    project = require_project(db, project_id)
    if require_current and style.id != project.frozen_style_version_id and style.id != existing_style_version_id:
        raise HTTPException(
            status_code=422,
            detail="New shots must use the project's current frozen Style Bible; revise the shot to adopt it",
        )
    return style


def _use_as_for_kind(kind: str) -> str:
    return {"image": "picture", "video": "video", "audio": "audio"}[kind]


def _expected_kind(use_as: str) -> str:
    return "image" if use_as in {"subject", "picture"} else use_as


def _validate_binding_inputs(db: Session, project: Project, bindings: list[ShotBindingInput]) -> dict[str, Asset]:
    if len(bindings) > MAX_TOTAL_REFERENCES:
        raise HTTPException(status_code=422, detail="A shot may bind at most 12 reference files")
    asset_ids = [binding.asset_id for binding in bindings]
    if len(set(asset_ids)) != len(asset_ids):
        raise HTTPException(status_code=422, detail="Each asset may appear only once in a shot's bindings")
    assets = (
        {
            asset.id: asset
            for asset in db.scalars(select(Asset).where(Asset.project_id == project.id, Asset.id.in_(asset_ids))).all()
        }
        if asset_ids
        else {}
    )
    if len(assets) != len(asset_ids):
        raise HTTPException(status_code=422, detail="Every bound asset must belong to this project")
    counts = {kind: 0 for kind in MAX_REFERENCE_COUNTS}
    for binding in bindings:
        asset = assets[binding.asset_id]
        if not asset.approved or not asset.locked:
            raise HTTPException(status_code=409, detail="Shot bindings must use user-approved and locked assets")
        if asset.kind != _expected_kind(binding.use_as.value):
            raise HTTPException(status_code=422, detail=f"Binding {binding.asset_id} has an incompatible media type")
        if binding.frame_role and binding.use_as.value != "picture":
            raise HTTPException(status_code=422, detail="Only picture references can carry a frame role")
        counts[asset.kind] += 1
        if counts[asset.kind] > MAX_REFERENCE_COUNTS[asset.kind]:
            raise HTTPException(
                status_code=422,
                detail=f"H3 input limit exceeded for {asset.kind} references (max {MAX_REFERENCE_COUNTS[asset.kind]})",
            )
    return assets


def bindings_unchanged(shot: Shot, planned: list[ShotBindingInput]) -> bool:
    """Whether the planned bindings are the ones the shot already carries.

    A submission that only uses the existing bindings must not rewrite
    them: the shot keeps its own history instead of losing it to a start
    request that changed nothing.
    """
    current = sorted(
        (row.asset_id, row.use_as, row.role, row.frame_role)
        for row in shot.bindings
    )
    proposed = sorted(
        (row.asset_id,
         row.use_as.value if hasattr(row.use_as, "value") else row.use_as,
         row.role,
         row.frame_role.value if hasattr(row.frame_role, "value") else row.frame_role)
        for row in planned
    )
    return current == proposed


def _declared_cast_roles(shot: Shot, bindings: list[ShotBindingInput],
                         assets: dict[str, Any]) -> dict[str, str]:
    """Which declared character each bound master plays in this shot.

    A shot names a performer the way the script does ("程岩"); the approved
    master is labelled with the fuller identity ("程岩（罗兰·温布顿）").  The
    binding is the one place both identities meet, so it records the name the
    shot declared - that is what lets the H3 label rule resolve a subject for
    every person the shot says it shows.

    Only an unambiguous claim counts.  A name that could belong to two masters,
    or a master two names could claim, stays unassigned rather than binding the
    wrong face.
    """
    try:
        declared = list(ShotSpec.model_validate(shot.spec).characters)
    except ValueError:
        return {}
    if not declared:
        return {}
    subjects = [(binding.asset_id, assets[binding.asset_id].entity_id or "")
                for binding in bindings
                if binding.use_as.value == "subject" and binding.asset_id in assets]
    best: dict[str, tuple[int, int, str]] = {}
    for name in declared:
        exact = [asset_id for asset_id, entity in subjects if entity == name]
        candidates = exact or [
            asset_id for asset_id, entity in subjects
            if entity and name and (name in entity or entity in name)
        ]
        if len(candidates) != 1:
            continue
        rank = (2 if exact else 1, len(name), name)
        asset_id = candidates[0]
        if asset_id not in best or rank > best[asset_id]:
            best[asset_id] = rank
    return {asset_id: rank[2] for asset_id, rank in best.items()}


def set_shot_bindings(
    db: Session, project: Project, shot: Shot, bindings: list[ShotBindingInput], *,
    actor: str = "user", bump_revision: bool = True, mark_explicit: bool | None = None,
) -> list[ShotAssetBinding]:
    assets = _validate_binding_inputs(db, project, bindings)
    cast_roles = _declared_cast_roles(shot, bindings, assets)
    required = set(ShotSpec.model_validate(shot.spec).required_asset_ids)
    if not required.issubset(set(assets)):
        raise HTTPException(status_code=422, detail="Bindings are missing assets required by the shot")
    for existing in list(shot.bindings):
        db.delete(existing)
    db.flush()
    rows: list[ShotAssetBinding] = []
    for index, binding in enumerate(sorted(bindings, key=lambda item: (item.ordinal, item.asset_id))):
        row = ShotAssetBinding(
            shot_id=shot.id,
            asset_id=binding.asset_id,
            use_as=binding.use_as.value,
            # An explicit role always wins; the cast name only fills the gap.
            role=binding.role or cast_roles.get(binding.asset_id),
            frame_role=binding.frame_role.value if binding.frame_role else None,
            ordinal=index,
        )
        db.add(row)
        rows.append(row)
    # The shot's own declaration follows what is bound to it.  A shot that names
    # three people used to keep `required_asset_ids` holding only the plate, so
    # the H3 compiler built a reference manifest with one slot and the label rule
    # refused the shot at production time - long after everything looked fine.
    # Binding IS the request: exactly these assets, nothing from another shot.
    spec_payload = dict(shot.spec or {})
    explicit_ids = set(spec_payload.get("explicit_reference_asset_ids") or [])
    record_explicit = (actor in {"user", "local-user"}) if mark_explicit is None else mark_explicit
    if record_explicit:
        explicit_ids = set(assets)
    explicit_ids.intersection_update(assets)
    explicit = [row.asset_id for row in rows if row.asset_id in explicit_ids]
    explicit_changed = explicit != list(spec_payload.get("explicit_reference_asset_ids") or [])
    if explicit:
        spec_payload["explicit_reference_asset_ids"] = explicit
    else:
        spec_payload.pop("explicit_reference_asset_ids", None)
    declared = list(spec_payload.get("required_asset_ids") or [])
    merged = list(dict.fromkeys([*declared, *[asset_id for asset_id in assets]]))
    if merged != declared or explicit_changed:
        spec_payload["required_asset_ids"] = merged
        shot.spec = spec_payload
        if bump_revision:
            shot.revision = (shot.revision or 1) + 1
    add_audit(
        db,
        actor,
        "SHOT_BINDINGS_UPDATED",
        "shot",
        shot.id,
        {"binding_count": len(rows), "asset_ids": sorted(assets), "declared": merged},
        project_id=project.id,
    )
    return rows


def binding_inputs_for_asset_ids(db: Session, project: Project, asset_ids: list[str]) -> list[ShotBindingInput]:
    if not asset_ids:
        return []
    assets = {
        asset.id: asset
        for asset in db.scalars(select(Asset).where(Asset.project_id == project.id, Asset.id.in_(asset_ids))).all()
    }
    if len(assets) != len(set(asset_ids)):
        raise HTTPException(status_code=422, detail="Every required asset must belong to this project")
    return [
        ShotBindingInput(asset_id=asset_id, use_as=ReferenceUse(_use_as_for_kind(assets[asset_id].kind)))
        for asset_id in asset_ids
    ]


def _binding_rows(db: Session, shot: Shot) -> list[ShotAssetBinding]:
    return list(
        db.scalars(
            select(ShotAssetBinding).where(ShotAssetBinding.shot_id == shot.id).order_by(ShotAssetBinding.ordinal)
        ).all()
    )


#: The order in which reference families reach the renderer.  H3 presents all
#: images in one sequence, so a static workflow profile maps its slots only if
#: the references arrive in this family order.  The manifest, the slot numbering
#: and the compiled ``<Picture i>`` indexes all derive from this one constant.
REFERENCE_FAMILY_ORDER = {"subject": 0, "picture": 1, "video": 2, "audio": 3}
# A shot that continues the previous one (``last_frame`` / ``hard_frame_anchor``) binds no picture
# and takes no reference slot: it holds that take's own final latent rows (``RenderRequest.hold_latent``).
CONTINUITY_REFERENCE_USE = {
    "video_reference": ReferenceUse.VIDEO,
    "audio_reference": ReferenceUse.AUDIO,
}
SAME_SCENE_REFERENCE_USE = {"scene_anchor": ReferenceUse.PICTURE, "prev_tail": ReferenceUse.VIDEO}


def complete_character_bindings(
    db: Session, project_id: str, characters: list[str], bindings: list[ShotBindingInput],
) -> list[ShotBindingInput]:
    """Fill missing subject slots from the current project's approved masters."""
    from shine.asset_identity import character_reference_matches, resolve_character_asset, split_character_names
    from shine.comfyops.assets import rights_status
    from shine.comfyops.models import AssetRequirement
    from shine.comfyops.preproduction import current_material_plan

    if not characters:
        return bindings
    candidates = db.scalars(select(Asset).where(
        Asset.project_id == project_id, Asset.kind == "image", Asset.role == "character",
        Asset.approved.is_(True), Asset.locked.is_(True),
    ))
    masters = {
        asset.id: asset for asset in candidates
        if not (asset.provenance or {}).get("offline_only") and not (asset.provenance or {}).get("is_mock")
    }
    identities = [{"id": asset.id, "kind": asset.kind, "role": asset.role, "entity_id": asset.entity_id}
                  for asset in masters.values()]
    plan = current_material_plan(db, project_id)
    requirements = list(db.scalars(select(AssetRequirement).where(
        AssetRequirement.plan_id == plan.id,
        AssetRequirement.payload["family"].as_string() == "character",
    ))) if plan else []
    selection = {row.payload["entity_id"]: row.payload for row in requirements
                 if row.payload.get("entity_id") and row.payload.get("bound_asset_id")}
    result = [binding.model_copy() for binding in bindings]
    by_asset = {binding.asset_id: binding for binding in result}
    cast = dict.fromkeys(name for entry in characters for name in split_character_names(entry))
    for name in cast:
        if any(binding.use_as.value == "subject" and (
            binding.role == name or binding.asset_id == name
            or (binding.asset_id in masters
                and character_reference_matches(name, masters[binding.asset_id].entity_id))
        ) for binding in result):
            continue
        pinned = selection.get(name)
        if pinned is None:
            matched_keys = [key for key in selection if character_reference_matches(name, key)]
            if len(matched_keys) == 1:
                pinned = selection[matched_keys[0]]
        if pinned:
            asset = masters.get(pinned["bound_asset_id"])
            expected_entity = pinned.get("canonical_entity_id") or name
            if (asset is None or not character_reference_matches(asset.entity_id, expected_entity)
                    or pinned.get("bound_asset_sha256") not in (None, asset.sha256)):
                continue
        else:
            exact = [row for row in identities if row["entity_id"] == name]
            match = resolve_character_asset(name, identities if name in masters else exact or identities)
            asset = masters[match["id"]] if match else None
        if asset is None or not rights_status(db, project_id, (asset.provenance or {}).get("rights_id"))["approved"]:
            continue
        existing = by_asset.get(asset.id)
        role = name if len(name) <= 64 else None
        if existing:
            if existing.use_as.value == "subject" and not existing.role:
                existing.role = role
            continue
        if len(result) >= MAX_TOTAL_REFERENCES:
            break
        binding = ShotBindingInput(asset_id=asset.id, use_as="subject", role=role, ordinal=len(result))
        result.append(binding)
        by_asset[asset.id] = binding
    return result


def complete_location_binding(
    db: Session, project_id: str, location: str | None, bindings: list[ShotBindingInput],
) -> tuple[list[ShotBindingInput], RequestedAsset | None]:
    """Bind the approved, locked scene master of the location a shot declares.

    The same rule as the character path, for the place: only a confirmed master
    is ever bound, and a shot the material stage has not answered yet still
    lands.  A shot carries at most one scene picture (the material stage's own
    rule), so a scene picture that is already bound is kept and nothing is
    added.  When no confirmed master answers the location, the location is
    returned as a scene request for the material stage instead of a binding.

    Returns the bindings and the request, if any.
    """
    from shine.asset_identity import character_reference_key
    from shine.comfyops.assets import rights_status

    result = [binding.model_copy() for binding in bindings]
    location = (location or "").strip()
    if not location:
        return result, None
    key = character_reference_key(location)
    filtered: list[ShotBindingInput] = []
    images = 0
    for binding in result:
        if binding.use_as.value == "picture":
            asset = db.get(Asset, binding.asset_id)
            if asset is not None and asset.role == "scene":
                if character_reference_key(asset.entity_id or "") == key:
                    return result, None
                # A scene master from a different place must not spoof this
                # shot's location or suppress its RequestedAsset gap.
                continue
        filtered.append(binding)
        if binding.use_as.value in {"subject", "picture"}:
            images += 1
    result = filtered
    for index, binding in enumerate(result):
        binding.ordinal = index
    masters = [asset for asset in db.scalars(select(Asset).where(
        Asset.project_id == project_id, Asset.kind == "image", Asset.role == "scene",
        Asset.approved.is_(True), Asset.locked.is_(True),
    )) if character_reference_key(asset.entity_id or "") == key
        and not (asset.provenance or {}).get("offline_only") and not (asset.provenance or {}).get("is_mock")]
    # The last confirmed master of a place wins, as it does for a character.
    master = max(masters, key=lambda asset: asset.created_at) if masters else None
    # Adding the place must never push the shot past a renderer limit: a shot
    # that is already full keeps its cast and asks the material stage instead.
    fits = images < MAX_REFERENCE_COUNTS["image"] and len(result) < MAX_TOTAL_REFERENCES
    if (master is not None and fits
            and rights_status(db, project_id, (master.provenance or {}).get("rights_id"))["approved"]):
        result.append(ShotBindingInput(asset_id=master.id, use_as="picture", ordinal=len(result)))
        return result, None
    return result, RequestedAsset(family="scene", name=location[:80])


_PROP_BILINGUAL_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("陌刀", ("modao", "mo-dao", "mo dao", "long-handled blade", "long-hafted blade", "tang broadsword")),
    ("长刀", ("long blade", "broadsword", "modao", "saber", "sabre")),
    ("战刀", ("war blade", "broadsword", "saber", "sabre")),
    ("长剑", ("longsword", "sword")),
    ("怀表", ("pocket watch", "brass watch", "watch")),
    ("钥匙", ("silver key", "rusty key", "iron key", "key")),
    ("提灯", ("lantern",)),
    ("灯笼", ("lantern",)),
    ("油灯", ("oil lamp", "lamp", "kerosene lamp")),
    ("灯盏", ("oil lamp", "lamp")),
    ("烛台", ("candlestick", "candle holder", "candle")),
    ("长矛", ("spear", "halberd")),
    ("长枪", ("spear", "lance")),
    ("弓", ("bow",)),
    ("盾", ("shield",)),
    ("匕首", ("dagger",)),
    ("玉佩", ("jade pendant", "pendant")),
    ("令牌", ("token", "command tablet")),
    ("书信", ("letter",)),
)


def _prop_match_terms(asset: Asset, requirement_payload: dict | None = None) -> list[str]:
    """Collect safe match terms (original entity_id + English aliases) for one approved prop master."""
    terms: list[str] = []
    entity = str(asset.entity_id or "").strip()
    if entity:
        terms.append(entity)
    if isinstance(requirement_payload, dict):
        for key in ("canonical_entity_id", "entity_id", "name"):
            val = str(requirement_payload.get(key) or "").strip()
            if val and val not in terms:
                terms.append(val)
    # Match distinctive bilingual aliases when the prop's Chinese entity_id contains them.
    for zh_key, en_aliases in _PROP_BILINGUAL_ALIASES:
        if zh_key in entity:
            if len(zh_key) >= 2 and zh_key not in terms:
                terms.append(zh_key)
            for alias in en_aliases:
                if alias not in terms:
                    terms.append(alias)
    # Also inspect explicit English alias recorded in provenance brief if concise.
    prov = asset.provenance if isinstance(asset.provenance, dict) else {}
    raw_alias = str(prov.get("entity_en") or prov.get("prop_en") or "").strip()
    if raw_alias and raw_alias not in terms:
        terms.append(raw_alias)
    return terms


def _prop_term_in_text(term: str, lowered_text: str, raw_text: str) -> bool:
    clean = term.strip()
    if not clean:
        return False
    if re.search(r"[\u3400-\u9fff]", clean):
        return clean in raw_text
    if len(clean) < 3:
        return False
    return re.search(r"(?<!\w)" + re.escape(clean.lower()) + r"(?!\w)", lowered_text) is not None


def complete_prop_bindings(
    db: Session,
    project_id: str,
    prop_cues: list[str],
    bindings: list[ShotBindingInput],
) -> list[ShotBindingInput]:
    """Auto-bind approved, locked core prop masters referenced in a shot's blocking or visual prose.

    Mirrors ``complete_character_bindings`` and ``complete_location_binding``:
    never invents assets, respects H3's image/total reference caps, and prevents
    core weapons/objects from drifting when the director omits their UUIDs on later shots.
    """
    from shine.comfyops.assets import rights_status
    from shine.comfyops.models import AssetRequirement
    from shine.comfyops.preproduction import current_material_plan

    cues = [str(item).strip() for item in prop_cues if str(item or "").strip()]
    if not cues:
        return bindings
    raw_text = " ".join(cues)
    lowered_text = raw_text.lower()

    candidates = [
        asset
        for asset in db.scalars(select(Asset).where(
            Asset.project_id == project_id,
            Asset.kind == "image",
            Asset.role == "prop",
            Asset.approved.is_(True),
            Asset.locked.is_(True),
        ))
        if not (asset.provenance or {}).get("offline_only") and not (asset.provenance or {}).get("is_mock")
    ]
    if not candidates:
        return bindings

    plan = current_material_plan(db, project_id)
    req_by_asset: dict[str, dict] = {}
    if plan:
        for row in db.scalars(select(AssetRequirement).where(
            AssetRequirement.plan_id == plan.id,
            AssetRequirement.payload["family"].as_string() == "prop",
        )):
            payload = row.payload if isinstance(row.payload, dict) else {}
            bound_id = str(payload.get("bound_asset_id") or "").strip()
            if bound_id:
                req_by_asset[bound_id] = payload

    # Keep the latest approved master per entity_id (matching complete_location_binding).
    latest_by_entity: dict[str, Asset] = {}
    for asset in candidates:
        key = str(asset.entity_id or asset.id).strip()
        prev = latest_by_entity.get(key)
        if prev is None or asset.created_at > prev.created_at:
            latest_by_entity[key] = asset

    result = [binding.model_copy() for binding in bindings]
    bound_ids = {binding.asset_id for binding in result}
    images = sum(1 for binding in result if binding.use_as.value in {"subject", "picture"})

    for asset in latest_by_entity.values():
        if asset.id in bound_ids:
            continue
        if images >= MAX_REFERENCE_COUNTS["image"] or len(result) >= MAX_TOTAL_REFERENCES:
            break
        if not rights_status(db, project_id, (asset.provenance or {}).get("rights_id"))["approved"]:
            continue
        terms = _prop_match_terms(asset, req_by_asset.get(asset.id))
        if not any(_prop_term_in_text(term, lowered_text, raw_text) for term in terms):
            continue
        role = str(asset.entity_id or "").strip()[:64] or None
        result.append(ShotBindingInput(asset_id=asset.id, use_as="picture", role=role, ordinal=len(result)))
        bound_ids.add(asset.id)
        images += 1
    return result


def protected_shot_ids(db: Session, project_id: str, shot_ids: list[str]) -> set[str]:
    """The shots that must not be revised right now.

    One protection rule shared by every executor that writes shot bindings: a
    shot frozen into a confirmed package, owned by a live shoot, or holding an
    unreconciled unknown submission is left alone.  A material re-confirmation
    and a start admission therefore protect the same versions, instead of each
    inventing its own guard.
    """
    from shine.comfyops.ownership import shot_ownership
    from shine.director.package import latest_package, package_episodes

    wanted = set(shot_ids)
    if not wanted:
        return set()
    package = latest_package(db, project_id)
    frozen = {
        entry["shot_id"] for episode in package_episodes(db, package.id)
        for entry in (episode.manifest or {}).get("shots", [])
    } if package and package.status == "CONFIRMED" and not package.stale else set()
    busy = set(shot_ownership(db, project_id, shot_ids))
    busy.update(db.scalars(select(Job.shot_id).where(
        Job.project_id == project_id, Job.shot_id.in_(shot_ids),
        Job.status == "NEEDS_REVIEW", Job.failure_code.in_(UNKNOWN_SUBMISSION_CODES),
    )))
    return (frozen & wanted) | busy


def apply_missing_character_bindings(db: Session, project: Project, shots: list[Shot], *, actor: str) -> None:
    """Persist new subject bindings only on shots that can still be revised."""
    protected = protected_shot_ids(db, project.id, [shot.id for shot in shots])
    for shot in shots:
        if shot.id in protected:
            continue
        spec = ShotSpec.model_validate(shot.spec)
        current = [ShotBindingInput(asset_id=row.asset_id, use_as=row.use_as, role=row.role,
                                    frame_role=row.frame_role, ordinal=row.ordinal)
                   for row in _binding_rows(db, shot)]
        from shine.asset_identity import shot_visible_characters

        completed = complete_character_bindings(db, project.id, shot_visible_characters(spec), current)
        if completed == current:
            continue
        revise_shot_record(db, project, shot, spec=spec, bindings=completed, actor=actor, mark_explicit=False)
        db.flush()
        db.expire(shot, ["bindings"])


def order_bindings_for_cast(
    bindings: list[ShotBindingInput], characters: list[str], assets: dict[str, Asset],
) -> list[ShotBindingInput]:
    """Order references the way the shot describes its cast.

    H3 receives the reference images as one flat sequence, and the compiled
    prompt tells it that "<Subject 1> is the first described person".  That is
    only true when the subject slots follow the shot's own character order, not
    the order the director happened to list the assets in.  Reordering happens
    at request time, so a shot applied by an older build is fixed as well.
    """
    from shine.asset_identity import character_reference_matches, split_character_names

    rank: dict[str, int] = {}
    for entry in characters:
        for name in split_character_names(entry):
            rank.setdefault(name, len(rank))

    def subject_rank(binding: ShotBindingInput) -> int:
        if binding.role in rank:
            return rank[binding.role]
        if binding.asset_id in rank:
            return rank[binding.asset_id]
        asset = assets.get(binding.asset_id)
        if asset is None:
            return len(rank)
        for name, index in rank.items():
            if asset.entity_id == name or character_reference_matches(name, asset.entity_id):
                return index
        return len(rank)

    ordered = sorted(
        bindings,
        key=lambda item: (
            REFERENCE_FAMILY_ORDER.get(item.use_as.value, 9),
            subject_rank(item) if item.use_as.value == "subject" else item.ordinal,
            item.ordinal,
        ),
    )
    for index, binding in enumerate(ordered):
        binding.ordinal = index
    return ordered


logger = logging.getLogger(__name__)

SCENE_ANGLE_CANONICAL: tuple[str, ...] = ("front", "left", "right", "reverse")
CROSS_ANGLE_CAMERA_MOVES: frozenset[str] = frozenset({"pan", "track", "orbit", "whip_pan", "crane"})
_CROSS_ANGLE_PROSE_RE = re.compile(
    r"\b(?:pan|track|dolly|trucking|orbit|arc|whip|crane|jib)\b",
    flags=re.IGNORECASE,
)


def _extract_shot_camera_and_context(
    shot_spec: ShotSpec | Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    if shot_spec is None:
        return {}, "", []
    if isinstance(shot_spec, ShotSpec):
        camera = dict(shot_spec.camera or {})
        raw_mot = getattr(shot_spec, "transition_motivation", None)
        motivation = raw_mot.value if raw_mot is not None else ""
        placements = (
            [p.model_dump(mode="json") for p in shot_spec.blocking.placements]
            if shot_spec.blocking and shot_spec.blocking.placements
            else []
        )
        return camera, motivation, placements
    if isinstance(shot_spec, Mapping):
        camera = dict(shot_spec.get("camera") or {}) if isinstance(shot_spec.get("camera"), Mapping) else {}
        continuity = shot_spec.get("continuity") if isinstance(shot_spec.get("continuity"), Mapping) else {}
        motivation = str(
            continuity.get("transition_motivation")
            or shot_spec.get("transition_motivation")
            or ""
        ).strip().lower()
        blocking = shot_spec.get("blocking") if isinstance(shot_spec.get("blocking"), Mapping) else {}
        raw_placements = blocking.get("placements") or []
        placements = [dict(p) for p in raw_placements if isinstance(p, Mapping)]
        return camera, motivation, placements
    return {}, "", []


def _infer_default_scene_angle(
    views: Mapping[str, Mapping[str, Any]],
    *,
    motivation: str,
    placements: list[dict[str, Any]],
) -> str:
    facings = [str(p.get("facing") or "").strip().lower() for p in placements if str(p.get("facing") or "").strip()]
    if motivation == "shot_reverse_shot" and "reverse" in views:
        if len(facings) == 1 and facings[0] in {"facing_left", "three_quarter_left", "back_to_camera"}:
            return "reverse"
    if len(facings) == 1 and facings[0] == "back_to_camera" and "reverse" in views:
        return "reverse"
    if "front" in views:
        return "front"
    return next(iter(views))


def _view_file_readable(asset_root: Path | None, storage_path: str) -> bool:
    if asset_root is None:
        return True
    from shine.media.artifacts import safe_asset_path

    try:
        path = safe_asset_path(asset_root, storage_path)
        with path.open("rb") as stream:
            return bool(stream.read(1))
    except (OSError, ValueError, HTTPException):
        return False


def _is_same_scene_cut(shot_spec: ShotSpec | Mapping[str, Any] | None) -> bool:
    if isinstance(shot_spec, ShotSpec):
        return shot_spec.continuity.mode.value == "same_scene_cut"
    if isinstance(shot_spec, Mapping):
        raw = shot_spec.get("continuity")
        return isinstance(raw, Mapping) and str(raw.get("mode") or "").strip().lower() == "same_scene_cut"
    return False


class SceneAnglePlateError(ValueError):
    """Raised when a required directional scene plate is missing or unreadable."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def for_shot(self, shot_id: str) -> HTTPException:
        return HTTPException(
            status_code=409,
            detail={"code": self.code, "message": self.message, "shot_id": shot_id, **self.details},
        )


def resolve_scene_angle_views(
    asset: Asset,
    shot_spec: ShotSpec | Mapping[str, Any] | None = None,
    *,
    extra_image_slots: int = 0,
    extra_total_slots: int = 0,
    asset_root: Path | None = None,
    same_scene_cut: bool = False,
) -> list[dict[str, Any]]:
    """Deterministically expand a 4-view scene master asset into 1 or 2 full-size angle views.

    Returns an empty list when the asset has no valid ``provenance["scene_sheet"]["views"]``
    (preserving 100% passthrough compatibility for legacy single-image scenes), or for a
    non-reverse, non-same_scene_cut shot when the opening angle file is missing on disk.
    For ``same_scene_cut`` or reverse/OTS shots backed by a scene sheet, a missing or
    unreadable target angle plate raises :class:`SceneAnglePlateError` instead of falling
    back to the front view or composite sheet master.
    """
    from shine.asset_center.scene_sheet import scene_sheet_views_from_provenance

    provenance = getattr(asset, "provenance", None)
    has_scene_sheet = isinstance(provenance, Mapping) and isinstance(provenance.get("scene_sheet"), Mapping)
    camera, motivation, placements = _extract_shot_camera_and_context(shot_spec)
    reverse_shot = is_reverse_scene_view(camera)
    strict_plate = same_scene_cut or reverse_shot
    raw_angle = str(camera.get("scene_angle") or "").strip().lower()
    views = scene_sheet_views_from_provenance(provenance)
    if not views:
        if has_scene_sheet and strict_plate:
            raise SceneAnglePlateError(
                "SCENE_ANGLE_VIEW_MISSING",
                "场景四视图缺少可用的方向空景板",
                details={"asset_id": getattr(asset, "id", None),
                         "angle": raw_angle or ("reverse" if reverse_shot else None), "available_angles": []},
            )
        return []

    if raw_angle:
        if raw_angle in views:
            opening_angle = raw_angle
        elif strict_plate:
            raise SceneAnglePlateError(
                "SCENE_ANGLE_VIEW_MISSING",
                f"场景空景板缺少镜头所需的 {raw_angle} 视角，拒绝回退到其他方向或场景主图",
                details={
                    "asset_id": getattr(asset, "id", None),
                    "angle": raw_angle,
                    "available_angles": sorted(views),
                },
            )
        else:
            opening_angle = _infer_default_scene_angle(views, motivation=motivation, placements=placements)
    elif reverse_shot:
        if "reverse" in views:
            opening_angle = "reverse"
        else:
            raise SceneAnglePlateError(
                "SCENE_ANGLE_VIEW_MISSING",
                "反打/过肩镜头缺少 reverse 方向空景板，拒绝送入正面图或场景主图",
                details={
                    "asset_id": getattr(asset, "id", None),
                    "angle": "reverse",
                    "available_angles": sorted(views),
                },
            )
    else:
        opening_angle = _infer_default_scene_angle(views, motivation=motivation, placements=placements)

    opening_view = views.get(opening_angle)
    if not opening_view or not _view_file_readable(asset_root, opening_view["storage_path"]):
        if strict_plate:
            raise SceneAnglePlateError(
                "SCENE_ANGLE_VIEW_UNREADABLE",
                f"镜头所需的 {opening_angle} 方向空景板文件缺失或不可读，拒绝回退到场景主图",
                details={
                    "asset_id": getattr(asset, "id", None),
                    "angle": opening_angle,
                    "storage_path": opening_view.get("storage_path") if opening_view else None,
                    "available_angles": sorted(views),
                },
            )
        logger.warning(
            "Scene sheet opening angle file missing or unreadable; falling back to master asset",
            extra={"asset_id": getattr(asset, "id", None), "angle": opening_angle},
        )
        return []

    raw_end = str(camera.get("scene_angle_end") or "").strip().lower()
    move = str(camera.get("move") or "").strip().lower()
    movement_prose = str(camera.get("movement") or "")
    is_cross_angle_move = (
        move in CROSS_ANGLE_CAMERA_MOVES
        if move
        else bool(_CROSS_ANGLE_PROSE_RE.search(movement_prose))
    )
    wants_dual = (
        not same_scene_cut
        and bool(raw_end)
        and raw_end != opening_angle
        and raw_end in views
        and is_cross_angle_move
        and extra_image_slots >= 1
        and extra_total_slots >= 1
    )
    if wants_dual:
        ending_view = views[raw_end]
        if _view_file_readable(asset_root, ending_view["storage_path"]):
            return [
                {
                    "role": f"scene_angle_opening:{opening_angle}",
                    "angle": opening_angle,
                    "storage_path": opening_view["storage_path"],
                    "sha256": opening_view["sha256"],
                },
                {
                    "role": f"scene_angle_ending:{raw_end}",
                    "angle": raw_end,
                    "storage_path": ending_view["storage_path"],
                    "sha256": ending_view["sha256"],
                },
            ]
        logger.warning(
            "Scene sheet ending angle file missing or unreadable; downgrading to opening view only",
            extra={"asset_id": getattr(asset, "id", None), "angle_end": raw_end},
        )

    return [
        {
            "role": f"scene_angle:{opening_angle}",
            "angle": opening_angle,
            "storage_path": opening_view["storage_path"],
            "sha256": opening_view["sha256"],
        }
    ]


def _prop_is_active_in_shot(
    asset: Asset,
    binding: ShotBindingInput,
    shot_spec: ShotSpec | Mapping[str, Any] | None,
) -> bool:
    """Return True only when a bound prop master is visibly held, interacted with, or named in this shot.

    Pure environmental props (absent from blocking props/prop_anchors/focus_subject/
    visual_description/timeline, or explicitly marked ``concealed`` without being
    drawn/focused) are excluded from the shot's Ref2VA ``reference_manifest`` so the
    renderer relies on the 4-view scene plate instead of floating ungrounded props.
    """
    if shot_spec is None:
        return True
    terms = _prop_match_terms(asset)
    role_text = str(binding.role or "").strip()
    if role_text and role_text.lower() not in {"prop", "continuity_derivative"}:
        if role_text not in terms:
            terms.append(role_text)
        for zh_key, en_aliases in _PROP_BILINGUAL_ALIASES:
            if zh_key in role_text:
                if len(zh_key) >= 2 and zh_key not in terms:
                    terms.append(zh_key)
                for alias in en_aliases:
                    if alias not in terms:
                        terms.append(alias)
    if not terms:
        return True

    if isinstance(shot_spec, ShotSpec):
        camera = dict(shot_spec.camera or {})
        placements = (
            [p.model_dump(mode="json") for p in shot_spec.blocking.placements]
            if shot_spec.blocking and shot_spec.blocking.placements
            else []
        )
        visual_chunks = [
            str(shot_spec.story_beat or ""),
            *(str(getattr(c, "visual_description", "") or "") for c in (shot_spec.internal_cuts or ())),
        ]
        timeline_chunks = [str(getattr(w, "action", "") or "") for w in (shot_spec.timeline or ())]
        prop_anchors = dict(getattr(shot_spec, "prop_anchors", None) or {})
    elif isinstance(shot_spec, Mapping):
        camera = dict(shot_spec.get("camera") or {}) if isinstance(shot_spec.get("camera"), Mapping) else {}
        blocking = shot_spec.get("blocking") if isinstance(shot_spec.get("blocking"), Mapping) else {}
        placements = [dict(p) for p in (blocking.get("placements") or []) if isinstance(p, Mapping)]
        visual_chunks = [
            str(shot_spec.get("visual_description") or ""),
            str(shot_spec.get("story_beat") or ""),
            *(
                str(c.get("visual_description") or "")
                for c in (shot_spec.get("internal_cuts") or [])
                if isinstance(c, Mapping)
            ),
        ]
        timeline_chunks = [
            str(w.get("action") or "")
            for w in (shot_spec.get("timeline") or [])
            if isinstance(w, Mapping)
        ]
        raw_pa = shot_spec.get("prop_anchors")
        prop_anchors = dict(raw_pa) if isinstance(raw_pa, Mapping) else {}
    else:
        return True

    focus_subject = str(camera.get("focus_subject") or "").strip()
    if not placements and not any(c.strip() for c in timeline_chunks) and not focus_subject and not prop_anchors:
        # Legacy pre-V4 ShotSpec without blocking/timeline/focus/prop_anchors:
        # keep bound prop references compatible with historical shots and tests.
        return True

    for pl in placements:
        prop_state = str(pl.get("prop_state") or "").strip().lower()
        if prop_state == "concealed":
            continue
        pl_props_text = " ".join(str(p).strip() for p in (pl.get("props") or []) if str(p or "").strip())
        if pl_props_text:
            pl_lower = pl_props_text.lower()
            if any(_prop_term_in_text(term, pl_lower, pl_props_text) for term in terms):
                return True

    candidate_chunks: list[str] = [
        str(camera.get("focus_subject") or ""),
        *visual_chunks,
        *timeline_chunks,
    ]
    for pa_key, pa_val in prop_anchors.items():
        val_low = str(pa_val or "").strip().lower()
        if val_low not in {"concealed", "hidden"}:
            candidate_chunks.append(str(pa_key or ""))
    raw_text = " ".join(chunk for chunk in candidate_chunks if chunk.strip())
    if not raw_text:
        return False
    lowered_text = raw_text.lower()
    return any(_prop_term_in_text(term, lowered_text, raw_text) for term in terms)


def _has_structured_character_scope(shot_spec: ShotSpec | Mapping[str, Any] | None) -> bool:
    """Whether ``shot_spec`` declares explicit structured on-screen visibility facts."""
    if shot_spec is None:
        return False

    def val(obj: Any, key: str, default: Any = None) -> Any:
        return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)

    if val(shot_spec, "blocking") is not None:
        return True
    cuts = val(shot_spec, "internal_cuts", []) or []
    if any(val(cut, "characters") is not None for cut in cuts):
        return True
    timeline = val(shot_spec, "timeline", []) or []
    return bool(timeline) and all(val(beat, "subjects") is not None for beat in timeline)


def scope_spec_characters_for_manifest(
    spec: ShotSpec,
    manifest: Sequence[ReferenceManifestItem],
) -> ShotSpec:
    """Align compile-time ``spec.characters`` with structured on-screen visibility.

    Leaves DB rows and historical frozen requests untouched. Keeps narrators,
    visible on-screen characters, and any explicitly bound subjects in ``manifest``
    so the immutable 2.23.0 compiler never rejects an un-frozen legacy shot whose
    redundant off-screen character binding was pruned by ``build_reference_manifest``.
    """
    if not spec.characters or not _has_structured_character_scope(spec):
        return spec
    from shine.asset_identity import character_reference_matches, shot_visible_characters, split_character_names
    from shine.h3.narrator import is_narrator_speaker

    visible = shot_visible_characters(spec)
    explicit_ids = set(spec.explicit_reference_asset_ids or [])
    explicit_subject_refs = [
        ref
        for item in manifest
        if item.use_as == ReferenceUse.SUBJECT and item.asset_id in explicit_ids
        for ref in (str(item.entity_id or "").strip(), str(item.role or "").strip())
        if ref
    ]
    declared = list(dict.fromkeys(
        name for entry in spec.characters for name in split_character_names(entry)
    ))
    scoped = [
        name for name in declared
        if is_narrator_speaker(name)
        or any(character_reference_matches(name, vis) for vis in visible)
        or any(character_reference_matches(name, ref) for ref in explicit_subject_refs)
    ]
    if len(scoped) == len(declared):
        return spec
    return spec.model_copy(update={"characters": scoped})


def build_reference_manifest(
    bindings: list[ShotBindingInput],
    assets: dict[str, Asset],
    *,
    shot_spec: ShotSpec | Mapping[str, Any] | None = None,
    asset_root: Path | None = None,
    pending_references: tuple[ReferenceUse, ...] = (),
) -> list[ReferenceManifestItem]:
    """Build the deterministic, request-local H3 label manifest.

    Official Ref2VA presentation numbers every reference image as ``<Picture i>``
    in request order, so standalone picture labels use the shared image position
    rather than a picture-only counter; subject labels keep their own sequence
    and cite their picture slot inside the compiled prompt.

    The family order is fixed here, not left to the order in which the user
    happened to bind the assets: the workflow maps ``reference_subject_1`` to
    the first image input and ``reference_picture_1`` to a later one, so a
    picture bound before a subject would otherwise make ``<Picture 1>`` point at
    the wrong file - the render would use somebody else's face.

    For 4-view scene masters carrying ``provenance["scene_sheet"]["views"]``,
    ``resolve_scene_angle_views()`` expands the binding into 1 or 2 full-size
    single-angle plates while staying strictly within ``MAX_IMAGES`` and
    ``MAX_TOTAL_REFERENCES``. A same-scene cut reserves only the photographed
    slots selected for that shot, and picks one opening view of the approved scene.
    """
    ordered = sorted(
        bindings,
        key=lambda item: (REFERENCE_FAMILY_ORDER.get(item.use_as.value, 9), item.ordinal, item.asset_id),
    )
    explicit_ids = (
        set(shot_spec.explicit_reference_asset_ids) if isinstance(shot_spec, ShotSpec)
        else set(shot_spec.get("explicit_reference_asset_ids") or []) if isinstance(shot_spec, Mapping) else set()
    )
    from shine.asset_identity import character_reference_matches, shot_visible_characters

    has_structured_scope = _has_structured_character_scope(shot_spec)
    visible_characters = shot_visible_characters(shot_spec) if shot_spec is not None else []

    def _binding_char_refs(item: ShotBindingInput, item_asset: Asset) -> tuple[str, ...]:
        refs: list[str] = []
        for raw in (getattr(item_asset, "entity_id", None), item.role):
            text = str(raw or "").strip()
            if text and text not in refs:
                refs.append(text)
        return tuple(refs)

    prune_offscreen_subjects = has_structured_scope or (
        bool(visible_characters)
        and all(
            any(
                b.use_as.value == "subject"
                and getattr(assets[b.asset_id], "role", None) == "character"
                and any(character_reference_matches(name, ref) for ref in _binding_char_refs(b, assets[b.asset_id]))
                for b in ordered
            )
            for name in visible_characters
        )
    )
    filtered: list[ShotBindingInput] = []
    for binding in ordered:
        asset = assets[binding.asset_id]
        if (
            binding.use_as.value == "picture"
            and getattr(asset, "role", None) == "prop"
            and binding.role != "continuity_derivative"
            and binding.frame_role is None
            and binding.asset_id not in explicit_ids
            and not _prop_is_active_in_shot(asset, binding, shot_spec)
        ):
            continue
        if (
            prune_offscreen_subjects
            and binding.use_as.value == "subject"
            and getattr(asset, "role", None) == "character"
            and binding.role != "continuity_derivative"
            and binding.frame_role is None
            and binding.asset_id not in explicit_ids
        ):
            char_refs = _binding_char_refs(binding, asset)
            if char_refs and not any(
                character_reference_matches(name, ref) for name in visible_characters for ref in char_refs
            ):
                continue
        filtered.append(binding)
    ordered = filtered
    max_images = MAX_REFERENCE_COUNTS["image"]
    pending_cont_images = pending_references.count(ReferenceUse.PICTURE)
    same_scene_cut = _is_same_scene_cut(shot_spec)
    has_scene_anchor = same_scene_cut and (
        bool(pending_references) or any(binding.role == "continuity_derivative" for binding in ordered)
    )

    current_images = sum(1 for b in ordered if b.use_as.value in {"subject", "picture"}) + pending_cont_images
    current_total = len(ordered) + len(pending_references)
    scene_plates_emitted = 0
    opening_guides_emitted = 0

    label_counts = {"subject": 0, "video": 0, "audio": 0}
    image_position = 0
    manifest: list[ReferenceManifestItem] = []
    open_placements = (
        getattr(shot_spec, "opening_placements", None)
        if isinstance(shot_spec, ShotSpec)
        else (shot_spec.get("opening_placements") if isinstance(shot_spec, Mapping) else None)
    ) or {}
    for binding in ordered:
        asset = assets[binding.asset_id]
        use_as = binding.use_as.value
        is_scene_plate = (
            use_as == "picture"
            and getattr(asset, "role", None) == "scene"
            and binding.role != "continuity_derivative"
            and binding.frame_role is None
            # A picture the person named as the frame-0 guide is their opening frame, not a spare
            # plate to prune on a tight budget or to fan out into extra angle views.
            and open_placements.get(asset.id) != "guide_frame_0"
        )
        if is_scene_plate and has_scene_anchor:
            # The photographed view can stand in for the empty plate on a tight budget; an opening
            # guide already sent counts as the one picture standing beside it.
            if (scene_plates_emitted + opening_guides_emitted) >= 1 and current_images > 1:
                current_images -= 1
                current_total -= 1
                continue
            if (
                current_images > 1
                and (current_total >= MAX_TOTAL_REFERENCES - 1 or current_images > max_images)
            ):
                current_images -= 1
                current_total -= 1
                continue
        if is_scene_plate:
            expanded = resolve_scene_angle_views(
                asset,
                shot_spec,
                extra_image_slots=max(0, max_images - current_images),
                extra_total_slots=max(0, MAX_TOTAL_REFERENCES - current_total),
                asset_root=asset_root,
                same_scene_cut=same_scene_cut,
            )
            if expanded:
                if len(expanded) > 1:
                    delta = len(expanded) - 1
                    current_images += delta
                    current_total += delta
                for view_item in expanded:
                    image_position += 1
                    scene_plates_emitted += 1
                    manifest.append(
                        ReferenceManifestItem(
                            label=f"<Picture {image_position}>",
                            asset_id=asset.id,
                            sha256=view_item["sha256"],
                            storage_key=view_item["storage_path"],
                            content_type=asset.content_type,
                            use_as=binding.use_as,
                            role=view_item["role"],
                            frame_role=binding.frame_role,
                            ordinal=binding.ordinal,
                            duration_s=asset.duration_s,
                            entity_id=asset.entity_id,
                            asset_role=getattr(asset, "role", None),
                            opening_placement=(
                                open_placements.get(asset.id)
                                if str(getattr(binding.use_as, "value", binding.use_as)) in {"subject", "picture"}
                                else None
                            ),
                        )
                    )
                continue
            scene_plates_emitted += 1

        if use_as in {"subject", "picture"}:
            image_position += 1
        if use_as == "picture" and open_placements.get(asset.id) == "guide_frame_0":
            opening_guides_emitted += 1
        if use_as == "picture":
            label = f"<Picture {image_position}>"
        else:
            label_counts[use_as] += 1
            label_name = {
                "subject": "Subject",
                "video": "Video",
                "audio": "Audio",
            }[use_as]
            label = f"<{label_name} {label_counts[use_as]}>"
        from shine.materialprep.catalog import normalize_layout_regions

        asset_regions = normalize_layout_regions(getattr(asset, "provenance", None))
        manifest.append(
            ReferenceManifestItem(
                label=label,
                asset_id=asset.id,
                sha256=asset.sha256,
                storage_key=asset.storage_path,
                content_type=asset.content_type,
                use_as=binding.use_as,
                role=binding.role,
                frame_role=binding.frame_role,
                ordinal=binding.ordinal,
                duration_s=asset.duration_s,
                entity_id=asset.entity_id,
                asset_role=getattr(asset, "role", None),
                layout_regions=asset_regions or None,
                opening_placement=(
                    open_placements.get(asset.id) if use_as in {"subject", "picture"} else None
                ),
            )
        )
    return manifest


def manifest_from_shot_bindings(
    db: Session,
    shot: Shot,
    *,
    asset_root: Path | None = None,
    spec: ShotSpec | None = None,
    pending_references: tuple[ReferenceUse, ...] | None = None,
) -> list[ReferenceManifestItem]:
    """Rebuild the manifest from the shot's saved, authoritative bindings."""
    rows = _binding_rows(db, shot)
    if not rows:
        return []
    assets = {
        asset.id: asset for asset in db.scalars(select(Asset).where(Asset.id.in_([row.asset_id for row in rows]))).all()
    }
    bindings = [
        ShotBindingInput(
            asset_id=row.asset_id,
            use_as=row.use_as,
            role=row.role,
            frame_role=row.frame_role,
            ordinal=row.ordinal,
        )
        for row in rows
    ]
    shot_spec: ShotSpec | Mapping[str, Any] | None = spec
    if spec is None and isinstance(shot.spec, Mapping):
        try:
            shot_spec = ShotSpec.model_validate(shot.spec)
        except Exception:
            shot_spec = shot.spec
    if pending_references is None:
        pending_references = (
            tuple(SAME_SCENE_REFERENCE_USE[intent.role_slot]
                  for intent in same_scene_cut_source_intents(db, shot.project_id, shot_spec))
            if isinstance(shot_spec, ShotSpec) else ()
        )
    return build_reference_manifest(
        bindings, assets, shot_spec=shot_spec, asset_root=asset_root, pending_references=pending_references,
    )


def validate_shot_reference_capacity(
    db: Session, shot: Shot, *, spec: ShotSpec, asset_root: Path | None = None,
    preceding_shot_id: str | None = None,
) -> None:
    """Check the real bindings plus the slots for media the Worker will derive."""
    from shine.h3.mode_policy import HELD_TAIL_MODES

    mode = spec.continuity.mode.value
    if mode == "same_scene_cut":
        pending = tuple(SAME_SCENE_REFERENCE_USE[intent.role_slot] for intent in same_scene_cut_source_intents(
            db, shot.project_id, spec, preceding_shot_id=preceding_shot_id,
        ))
    elif mode in CONTINUITY_REFERENCE_USE:
        pending = (CONTINUITY_REFERENCE_USE[mode],)
    elif mode in HELD_TAIL_MODES:
        # A shot that continues the previous one occupies one reference slot for that
        # continuation, exactly as any other reference does: the take is anchored on the previous
        # take's own rows, so the shot's own references share the model's input budget with it.
        pending = (ReferenceUse.PICTURE,)
    else:
        pending = ()
    manifest = manifest_from_shot_bindings(
        db, shot, asset_root=asset_root, spec=spec, pending_references=pending,
    )
    validate_reference_capacity(manifest, pending)


def reference_limit_message(error: PromptCompilationError, mode: ContinuityMode) -> str:
    family = error.details["family"]
    unit = {"image": "张参考图", "video": "段参考视频", "audio": "段参考音频", "total": "份参考素材"}[family]
    actual, limit, reserved = (error.details[key] for key in ("actual", "limit", "reserved"))
    source = ""
    if reserved:
        source = (f"原有 {actual - reserved} {unit}，接拍还会加上上一镜的末帧。"
                  if mode in {ContinuityMode.LAST_FRAME, ContinuityMode.HARD_FRAME_ANCHOR}
                  else f"原有 {actual - reserved} {unit}，衔接需要再占 {reserved} 个参考位。")
    return f"{source}这一镜共需 {actual} {unit}，H3 每镜最多支持 {limit} {unit}。"


def reference_manifest_identity_sha256(
    manifest: Sequence[ReferenceManifestItem],
) -> str:
    """Deterministic digest of a shot's non-continuity reference manifest items.

    Excludes runtime-derived ``continuity_derivative`` items so the digest frozen
    at director-package build time matches the digest verified when the Worker
    later creates the shot's Job after predecessor media is derived.
    """
    rows = []
    for item in manifest:
        if item.role == "continuity_derivative":
            continue
        row: dict[str, Any] = {
            "asset_id": item.asset_id,
            "use_as": item.use_as.value,
            "role": item.role,
            "frame_role": item.frame_role.value if item.frame_role else None,
            "sha256": item.sha256,
        }
        if item.opening_placement == "guide_frame_0":
            row["opening_placement"] = "guide_frame_0"
        rows.append(row)
    return hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()


def extract_shot_mode_inputs(
    db: Session | None,
    shot: Shot,
    spec: ShotSpec,
    manifest: Sequence[ReferenceManifestItem],
    *,
    previous_shot_id_override: str | None = None,
    has_continuity_source_override: bool | None = None,
    ordered_shot_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Extract the single authoritative set of inputs for ``resolve_shot_generation_mode``.

    Shared by ``services.make_render_request`` and ``director/package.py`` so
    package-time freezing and single-shot request creation inspect identical facts.
    """
    from shine.asset_identity import shot_visible_characters

    visible_characters = shot_visible_characters(spec)
    pictures_in_manifest = [item for item in manifest if item.use_as == ReferenceUse.PICTURE]
    subjects_in_manifest = [item for item in manifest if item.use_as == ReferenceUse.SUBJECT]
    has_audio_ref = any(item.use_as == ReferenceUse.AUDIO for item in manifest)
    has_video_ref = any(item.use_as == ReferenceUse.VIDEO for item in manifest)
    scene_pics = [
        item
        for item in pictures_in_manifest
        if item.role != "continuity_derivative"
        and (
            item.asset_role in {"scene", "location"}
            or item.role in {"location", "scene", "environment"}
        )
    ]
    first_pic = next(
        (
            item
            for item in pictures_in_manifest
            if item.role != "continuity_derivative" and item.frame_role == FrameRole.FIRST
        ),
        None,
    )
    last_pic = next(
        (
            item
            for item in pictures_in_manifest
            if item.role != "continuity_derivative" and item.frame_role == FrameRole.LAST
        ),
        None,
    )
    cont_pic = next(
        (
            item
            for item in pictures_in_manifest
            if item.role == "continuity_derivative" and item.frame_role != FrameRole.LAST
        ),
        None,
    )
    next_cont_pic = next(
        (
            item
            for item in pictures_in_manifest
            if item.role == "continuity_derivative" and item.frame_role == FrameRole.LAST
        ),
        None,
    )

    prev_visible_chars: list[str] | None = None
    if spec.continuity.mode.value in {"last_frame", "hard_frame_anchor"} and db is not None:
        prev_shot_obj = None
        target_prev_shot_id = spec.continuity.previous_shot_id or previous_shot_id_override
        if target_prev_shot_id:
            prev_shot_obj = db.get(Shot, target_prev_shot_id)
        elif spec.continuity.previous_job_id:
            prev_job_obj = db.get(Job, spec.continuity.previous_job_id)
            if prev_job_obj is not None:
                prev_shot_obj = db.get(Shot, prev_job_obj.shot_id)
        if prev_shot_obj is not None and isinstance(prev_shot_obj.spec, dict):
            prev_visible_chars = shot_visible_characters(prev_shot_obj.spec)

    next_first_job = None
    next_first_info: dict[str, Any] = {
        "has_next_shot": False,
        "available": False,
        "shot_id": None,
        "shot_code": None,
        "job_id": None,
        "reason_code": "NO_NEXT_SHOT",
        "message": None,
    }
    if db is not None:
        from shine.media.continuity import resolve_next_first_frame_source

        next_first_job, next_first_info = resolve_next_first_frame_source(
            db, shot.project_id, shot, ordered_shot_ids=ordered_shot_ids
        )
        if spec.continuity.next_job_id and (next_first_job is None or next_first_job.id != spec.continuity.next_job_id):
            explicit_next_job = db.get(Job, spec.continuity.next_job_id)
            if (
                explicit_next_job is not None
                and explicit_next_job.project_id == shot.project_id
                and explicit_next_job.status == "PASSED"
                and not explicit_next_job.stale
            ):
                next_shot_obj = db.get(Shot, explicit_next_job.shot_id)
                next_label = str(getattr(next_shot_obj, "name", "") or explicit_next_job.shot_id)
                next_first_job = explicit_next_job
                next_first_info = {
                    "has_next_shot": True,
                    "available": True,
                    "shot_id": explicit_next_job.shot_id,
                    "shot_code": next_label,
                    "job_id": explicit_next_job.id,
                    "reason_code": None,
                    "message": None,
                }

    explicitly_empty = (
        not visible_characters
        and (
            (spec.blocking is not None and len(spec.blocking.placements) == 0)
            or (bool(spec.timeline) and all(b.subjects is not None and len(b.subjects) == 0 for b in spec.timeline))
            or len(spec.characters) == 0
        )
    )
    has_continuity_source = (
        bool(has_continuity_source_override)
        if has_continuity_source_override is not None
        else bool(cont_pic is not None or spec.continuity.previous_job_id or spec.continuity.previous_shot_id)
    )
    has_next_first_frame_source = bool(next_cont_pic is not None or next_first_job is not None)
    first_frame_asset_id = (
        first_pic.asset_id
        if first_pic is not None
        else (
            scene_pics[0].asset_id
            if len(scene_pics) == 1
            else (pictures_in_manifest[0].asset_id if pictures_in_manifest else None)
        )
    )
    own_pictures = [item for item in pictures_in_manifest if item.role != "continuity_derivative"]
    return {
        "visible_subjects": visible_characters,
        "explicitly_empty": explicitly_empty,
        "has_audio_reference": has_audio_ref,
        "has_video_reference": has_video_ref,
        "subject_count": len(subjects_in_manifest),
        # The shot's own pictures: a continuity derivative is not a picture this shot binds, so it
        # must not change what the mode router sees.
        "picture_count": len(own_pictures),
        "scene_picture_count": len(scene_pics),
        "first_frame_bound": first_pic is not None,
        "last_frame_bound": last_pic is not None,
        "continuity_mode": spec.continuity.mode.value,
        "continuity_boundary_kind": spec.continuity.boundary_kind,
        "has_continuity_source": has_continuity_source,
        "tail_continuity_mode": spec.tail_continuity_mode or "auto",
        "has_next_first_frame_source": has_next_first_frame_source,
        "next_shot_code": next_first_info.get("shot_code"),
        "next_first_frame_source": next_first_info,
        "next_first_frame_job_id": (
            next_first_job.id if next_first_job is not None else spec.continuity.next_job_id
        ),
        "previous_visible_subjects": prev_visible_chars,
        "first_frame_asset_id": first_frame_asset_id,
        "last_frame_asset_id": last_pic.asset_id if last_pic is not None else None,
        "_pictures_in_manifest": pictures_in_manifest,
        "_scene_pics": scene_pics,
        "_first_pic": first_pic,
        "_last_pic": last_pic,
        "_cont_pic": cont_pic,
        "_next_cont_pic": next_cont_pic,
    }


def project_fl2va_manifest(
    mode: GenerationMode,
    *,
    uses_continuity_first_frame: bool,
    shot_id: str,
    pictures_in_manifest: Sequence[ReferenceManifestItem],
    scene_pics: Sequence[ReferenceManifestItem],
    first_pic: ReferenceManifestItem | None,
    last_pic: ReferenceManifestItem | None,
    cont_pic: ReferenceManifestItem | None,
    uses_continuity_last_frame: bool = False,
    next_cont_pic: ReferenceManifestItem | None = None,
    allow_pending_continuity_last_frame: bool = False,
    next_first_frame_job_id: str | None = None,
) -> list[ReferenceManifestItem]:
    """Deterministically project a shot's references onto its keyframe slots.

    I2VA takes a first frame, L2VA a last frame, FL2VA both.  A keyframe mode never takes a
    reference picture as a keyframe: only an explicitly bound frame role or the continuity
    derivative counts.
    """
    if mode == GenerationMode.L2VA:
        if uses_continuity_last_frame:
            chosen_last = next_cont_pic
            if chosen_last is None and allow_pending_continuity_last_frame:
                chosen_last = ReferenceManifestItem(
                    label="<Picture 1>",
                    asset_id=f"pending_next_first_frame:{next_first_frame_job_id or shot_id}",
                    use_as=ReferenceUse.PICTURE,
                    role="continuity_derivative",
                    frame_role=FrameRole.LAST,
                    sha256="0" * 64,
                    storage_key="",
                    content_type="image/png",
                )
        else:
            chosen_last = last_pic
        if chosen_last is None:
            raise HTTPException(status_code=422, detail={
                "code": "FL2VA_FRAME_SLOT_MISSING",
                "message": "尾帧模式需要一张尾帧图片（FrameRole.LAST 或后一镜首帧）。",
                "shot_id": shot_id,
            })
        return [chosen_last.model_copy(
            update={"label": "<Picture 1>", "use_as": ReferenceUse.PICTURE, "frame_role": FrameRole.LAST}
        )]
    chosen_first = (
        cont_pic
        if (uses_continuity_first_frame and cont_pic is not None)
        else (
            first_pic
            or (scene_pics[0] if scene_pics else None)
            or (pictures_in_manifest[0] if pictures_in_manifest else None)
        )
    )
    if chosen_first is None:
        raise HTTPException(status_code=422, detail={
            "code": "FL2VA_FRAME_SLOT_MISSING",
            "message": f"{mode.value} 缺少可用首帧参考图。",
            "shot_id": shot_id,
        })
    projected: list[ReferenceManifestItem] = [
        chosen_first.model_copy(
            update={"label": "<Picture 1>", "use_as": ReferenceUse.PICTURE, "frame_role": FrameRole.FIRST}
        )
    ]
    if mode == GenerationMode.FL2VA:
        if uses_continuity_last_frame:
            chosen_last = next_cont_pic
            if chosen_last is None and allow_pending_continuity_last_frame:
                chosen_last = ReferenceManifestItem(
                    label="<Picture 2>",
                    asset_id=f"pending_next_first_frame:{next_first_frame_job_id or shot_id}",
                    use_as=ReferenceUse.PICTURE,
                    role="continuity_derivative",
                    frame_role=FrameRole.LAST,
                    sha256="0" * 64,
                    storage_key="",
                    content_type="image/png",
                )
        else:
            chosen_last = last_pic
        if chosen_last is None or chosen_last.asset_id == chosen_first.asset_id:
            raise HTTPException(status_code=422, detail={
                "code": "FL2VA_FRAME_SLOT_MISSING",
                "message": "FL2VA 首尾帧模式需要一张独立的尾帧图片（FrameRole.LAST）。",
                "shot_id": shot_id,
            })
        projected.append(
            chosen_last.model_copy(
                update={"label": "<Picture 2>", "use_as": ReferenceUse.PICTURE, "frame_role": FrameRole.LAST}
            )
        )
    return projected


#: What a person can do when a continued shot cannot take the previous take's tail.
_TAIL_REFUSALS = {
    "CONTINUITY_SOURCE_TAIL_MISSING": "上一镜成片没有可接拍的尾段潜变量，无法钉住续写；请重拍上一镜后再接拍。",
    "CONTINUITY_SOURCE_TAIL_INVALID": "上一镜的尾段潜变量与台账记录不一致，拒绝接拍；请重拍上一镜。",
    "CONTINUITY_SOURCE_KEYFRAME_MODE": (
        "上一镜按 I2VA/L2VA/FL2VA（关键帧模式）拍摄，没有接拍所需的尾段潜变量；"
        "请把上一镜改为 Ref2VA 重拍，或把本镜改为硬切。"
    ),
}


def continuity_refusal(
    code: str, *, shot_id: str | None = None, source_job_id: str | None = None,
) -> Any:
    """A refusal about a take's tail in words: the code alone does not say what to do next."""
    message = _TAIL_REFUSALS.get(code)
    if message is None:
        return code
    return {"code": code, "message": message, "shot_id": shot_id, "source_job_id": source_job_id}


def _shot_is_continued_from(db: Session, project_id: str, shot: Shot) -> bool:
    """Whether a shot of the project continues from this one and will hold this take's tail.

    Read off the other shots' plans, so a take keeps its tail exactly when a later shot needs it.
    A shot nobody continues from renders the graph it always rendered.
    """
    from sqlalchemy import select

    from shine.h3.mode_policy import HELD_TAIL_MODES

    for other in db.scalars(select(Shot).where(Shot.project_id == project_id, Shot.id != shot.id)):
        try:
            plan = ShotSpec.model_validate(other.spec) if isinstance(other.spec, dict) else None
        except ValueError:
            continue
        if (
            plan is not None
            and plan.continuity.mode.value in HELD_TAIL_MODES
            and plan.continuity.previous_shot_id == shot.id
        ):
            return True
    return False


def _held_tail_reference(
    db: Session, project: Project, shot: Shot, source_job_id: str, artifact_id: str | None,
) -> dict[str, Any]:
    """The previous take's own final latent rows a continued shot holds, as its request names them.

    They are a ``latent_tail`` derivative of the source take and never a picture: the shot binds
    no label and no reference slot for them.  A repair or a resumed Worker reuses the derivative
    that already exists for this source and never derives a second copy of the same bytes.
    """
    from shine.comfy.latent_tail import TAIL_LATENT_FRAMES
    from shine.media.continuity import LATENT_TAIL_MODE, find_continuity_artifact, load_continuity_reference

    if artifact_id is None:
        existing = find_continuity_artifact(db, project.id, source_job_id, LATENT_TAIL_MODE)
        if existing is None:
            raise HTTPException(409, detail={
                "code": "CONTINUITY_TAIL_REQUIRED",
                "message": "上一镜成片还没有可接拍的尾段潜变量；接拍在连续制作里由上一镜通过后自动准备。",
                "shot_id": shot.id,
                "source_job_id": source_job_id,
            })
        artifact_id = existing.id
    try:
        ref = load_continuity_reference(db, project.id, artifact_id, source_job_id, LATENT_TAIL_MODE)
    except ValueError as exc:
        raise HTTPException(409, continuity_refusal(
            str(exc), shot_id=shot.id, source_job_id=source_job_id,
        )) from exc
    return {
        "artifact_id": ref.id, "source_job_id": source_job_id,
        "sha256": ref.sha256, "frames": TAIL_LATENT_FRAMES,
    }


def make_render_request(
    db: Session,
    project: Project,
    shot: Shot,
    body: CreateJob,
    *,
    spec: ShotSpec | None = None,
    continuity_artifact_id: str | None = None,
    continuity_artifact_ids: Mapping[str, str] | None = None,
    offline: bool = False,
    idempotency_key: str | None = None,
    ignore_manual_prompt: bool = False,
    require_ref2va: bool | None = None,
    enforce_rulepack: bool = True,
    settings: Any = None,
    frozen_generation: Mapping[str, Any] | None = None,
    frozen_tela_runtime: Mapping[str, Any] | None = None,
    frozen_tail_required: bool | None = None,
) -> tuple[RenderRequest, list[Asset], dict[str, Any]]:
    if not project.frozen_style_version_id:
        raise HTTPException(status_code=409, detail="Freeze the Style Bible before creating a render job")
    spec = spec or ShotSpec.model_validate(shot.spec)
    tela_runtime: dict[str, Any] | None = None
    frozen_output_width = body.output.width if body.output else None
    frozen_output_height = body.output.height if body.output else None
    style = validate_shot_style(db, project.id, spec, require_current=True)
    strategy = None
    base_strategy = None
    strategy_projection = None
    strategy_payload = body.strategy
    from shine.schemas import is_real_render_provider

    if is_real_render_provider(body.provider) and not body.workflow_profile_id and strategy_payload is None:
        from shine.strategy import DEFAULT_STRATEGY

        strategy_payload = DEFAULT_STRATEGY
    resolved_loras = ()
    if strategy_payload is not None:
        from shine.strategy import GenerationStrategy

        if body.workflow_profile_id:
            # A strategy job compiles its own per-shot graph; binding a static
            # profile at the same time would reintroduce the single-profile
            # coupling this path exists to remove.
            raise HTTPException(422, detail={
                "code": "STRATEGY_PROFILE_EXCLUSIVE",
                "message": "生产策略与静态生成方案不能同时指定。",
            })
        try:
            base_strategy = GenerationStrategy.model_validate(strategy_payload)
        except ValueError as exc:
            raise HTTPException(422, detail={
                "code": "STRATEGY_INVALID",
                "message": "生产策略合同不合法。",
                "details": str(exc)[:500],
            }) from exc

    stored = _binding_rows(db, shot)
    requested = body.references
    if requested is not None:
        requested_inputs = [
            ShotBindingInput(
                asset_id=ref.asset_id,
                use_as=ref.use_as,
                role=ref.role,
                frame_role=ref.frame_role,
                ordinal=index,
            )
            for index, ref in enumerate(requested)
        ]
        if stored:
            stored_set = {(row.asset_id, row.use_as) for row in stored}
            requested_set = {(row.asset_id, row.use_as.value) for row in requested_inputs}
            if stored_set != requested_set:
                raise HTTPException(
                    status_code=409,
                    detail="Job references must match this shot's saved bindings to prevent cross-shot asset drift",
                )
        bindings = requested_inputs
    else:
        bindings = [
            ShotBindingInput(
                asset_id=row.asset_id,
                use_as=row.use_as,
                role=row.role,
                frame_role=row.frame_role,
                ordinal=row.ordinal,
            )
            for row in stored
        ]
    assets = _validate_binding_inputs(db, project, bindings)
    if not set(spec.required_asset_ids).issubset(assets):
        raise HTTPException(status_code=422, detail="Render references are missing assets required by the shot")

    # The subject slots must follow the cast order the shot's own description
    # uses; otherwise <Subject 1> can name a different performer than the first
    # person the prompt describes, and the renderer hands one face to another.
    bindings = order_bindings_for_cast(bindings, list(spec.characters), assets)
    # A shot that continues the previous one opens on that take's held tail, so its whole timeline
    # sits behind it on the model's clock (t_model = t_plan + P + H).  One converter: the compiler,
    # the manual-prompt editor, the seam trim and the subtitles all read the timeline it returns.
    # An isolated simulation holds nothing and keeps the plan's own timeline.
    if not offline:
        from shine.director.contracts import request_shot_spec

        spec = request_shot_spec(spec)
    hold_latent: dict[str, Any] | None = None
    real_take = is_real_render_provider(body.provider) and not offline
    # The confirmed package already resolved which take a later pin will use,
    # even when the editable shot did not name a source. Only standalone or
    # legacy requests fall back to explicit saved-shot source IDs.
    save_tail = False
    if body.provider == RenderProvider.TELA or (real_take and base_strategy is not None):
        save_tail = (
            frozen_tail_required if frozen_tail_required is not None
            else _shot_is_continued_from(db, project.id, shot)
        )
    tail_inputs: dict[str, Any] = {}
    same_scene_intents = same_scene_cut_source_intents(db, project.id, spec)
    if real_take and spec.continuity.mode.value != "cut":
        from shine.h3.mode_policy import HELD_TAIL_MODES
        from shine.media.continuity import find_continuity_artifact, load_continuity_reference

        mode = spec.continuity.mode.value
        if mode == "same_scene_cut":
            if same_scene_intents:
                # Pinned loaders use previous_job_id when verifying derivatives.
                spec = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={
                    "anchor_job_id": same_scene_intents[0].job_id,
                    "previous_job_id": same_scene_intents[-1].job_id,
                })})
            provided_ids = dict(continuity_artifact_ids or {})
            if continuity_artifact_id and "scene_anchor" not in provided_ids:
                provided_ids["scene_anchor"] = continuity_artifact_id
            for intent in same_scene_intents:
                role_slot, src_job_id = intent.role_slot, intent.job_id
                if not src_job_id:
                    raise HTTPException(409, "CONTINUITY_SOURCE_REQUIRED")
                art_id = provided_ids.get(role_slot)
                if art_id is None:
                    existing = find_continuity_artifact(
                        db,
                        project.id,
                        src_job_id,
                        mode,
                        start_s=spec.continuity.reference_start_s if role_slot == "scene_anchor" else None,
                        end_s=spec.continuity.reference_end_s if role_slot == "scene_anchor" else None,
                        role_slot=role_slot,
                    )
                    if existing is None:
                        raise HTTPException(409, "CONTINUITY_DERIVATIVE_REQUIRED")
                    art_id = existing.id
                try:
                    ref = load_continuity_reference(
                        db, project.id, art_id, src_job_id, mode, role_slot=role_slot,
                    )
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if role_slot == "scene_anchor":
                    lineage = ref.provenance
                    for field, key in ((spec.continuity.reference_start_s, "start_s"),
                                       (spec.continuity.reference_end_s, "end_s")):
                        if field is not None and field != lineage.get(key):
                            raise HTTPException(409, "CONTINUITY_REFERENCE_WINDOW_CHANGED")
                assets[ref.id] = ref
                bindings.append(ShotBindingInput(
                    asset_id=ref.id,
                    use_as=SAME_SCENE_REFERENCE_USE[role_slot],
                    role="continuity_derivative",
                    frame_role=None,
                    ordinal=len(bindings),
                ))
        else:
            source_job_id = spec.continuity.previous_job_id
            if not source_job_id:
                raise HTTPException(409, "CONTINUITY_SOURCE_REQUIRED")
            if mode in HELD_TAIL_MODES:
                # The shot continues the previous one: it holds that take's own final latent rows.
                # They are not a picture, so they take no label and no reference slot here.
                hold_latent = _held_tail_reference(
                    db, project, shot, source_job_id, continuity_artifact_id,
                )
            else:
                artifact_id = continuity_artifact_id
                if artifact_id is None:
                    # A repair or a resumed Worker reuses the derivative that already
                    # exists for this source; it never derives a second copy of the
                    # same bytes, and it never renders without a real reference.
                    existing = find_continuity_artifact(
                        db, project.id, source_job_id, mode,
                        start_s=spec.continuity.reference_start_s,
                        end_s=spec.continuity.reference_end_s,
                    )
                    if existing is None:
                        raise HTTPException(409, "CONTINUITY_DERIVATIVE_REQUIRED")
                    artifact_id = existing.id
                try:
                    ref = load_continuity_reference(db, project.id, artifact_id, source_job_id, mode)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                lineage = ref.provenance
                for field, key in ((spec.continuity.reference_start_s, "start_s"),
                                   (spec.continuity.reference_end_s, "end_s")):
                    if field is not None and field != lineage.get(key):
                        raise HTTPException(409, "CONTINUITY_REFERENCE_WINDOW_CHANGED")
                family = CONTINUITY_REFERENCE_USE.get(mode)
                if not family:
                    raise HTTPException(409, "CONTINUITY_MODE_UNSUPPORTED")
                assets[ref.id] = ref
                bindings.append(ShotBindingInput(
                    asset_id=ref.id, use_as=family, role="continuity_derivative",
                    frame_role=None,
                    ordinal=len(bindings),
                ))
    next_source_job_id = spec.continuity.next_job_id
    next_art_id_hint = (continuity_artifact_ids or {}).get("next_first_frame")
    if (next_source_job_id or next_art_id_hint) and body.provider == RenderProvider.COMFYUI and not offline:
        from shine.media.continuity import find_continuity_artifact, load_continuity_reference

        if not next_source_job_id:
            raise HTTPException(409, "CONTINUITY_SOURCE_REQUIRED")
        next_art_id = next_art_id_hint
        if next_art_id is None:
            existing_next = find_continuity_artifact(db, project.id, next_source_job_id, "next_first_frame")
            if existing_next is None:
                raise HTTPException(409, "CONTINUITY_DERIVATIVE_REQUIRED")
            next_art_id = existing_next.id
        try:
            next_ref = load_continuity_reference(db, project.id, next_art_id, next_source_job_id, "next_first_frame")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        assets[next_ref.id] = next_ref
        bindings.append(ShotBindingInput(
            asset_id=next_ref.id,
            use_as=ReferenceUse.PICTURE,
            role="continuity_derivative",
            frame_role=FrameRole.LAST,
            ordinal=len(bindings),
        ))
    ordered = sorted(bindings, key=lambda item: (item.ordinal, item.asset_id))
    asset_root = None
    if settings is not None:
        from shine.media.output_layout import output_root

        asset_root = output_root(db, settings)
    try:
        manifest = build_reference_manifest(
            ordered, assets, shot_spec=spec, asset_root=asset_root,
            pending_references=tuple(SAME_SCENE_REFERENCE_USE[intent.role_slot] for intent in same_scene_intents)
            if offline or body.provider != RenderProvider.COMFYUI else (),
        )
    except SceneAnglePlateError as exc:
        raise exc.for_shot(shot.id) from exc
    profile = None
    compiled_strategy_graph = None
    if body.workflow_profile_id:
        profile = db.get(WorkflowProfile, body.workflow_profile_id)
        if not profile or (profile.project_id and profile.project_id != project.id):
            raise HTTPException(status_code=404, detail="Workflow profile not found for this project")
    from shine.comfyops.setup_summary import fl2va_machine_readiness
    from shine.h3.mode_policy import ModePolicyError, ModeResolution, is_keyframe_mode, resolve_shot_generation_mode

    mode_inputs = extract_shot_mode_inputs(db, shot, spec, manifest)
    visible_characters: list[str] = mode_inputs["visible_subjects"]
    pictures_in_manifest: list[ReferenceManifestItem] = mode_inputs["_pictures_in_manifest"]
    scene_pics: list[ReferenceManifestItem] = mode_inputs["_scene_pics"]
    first_pic: ReferenceManifestItem | None = mode_inputs["_first_pic"]
    last_pic: ReferenceManifestItem | None = mode_inputs["_last_pic"]
    cont_pic: ReferenceManifestItem | None = mode_inputs["_cont_pic"]
    next_cont_pic: ReferenceManifestItem | None = mode_inputs["_next_cont_pic"]

    strict_mode = (
        body.provider != RenderProvider.MOCK
        if require_ref2va is None
        else require_ref2va
    )
    mode_resolution: ModeResolution | None = None
    mode_warning_lines: list[str] = []

    if frozen_generation is not None:
        # Package-dispatched request: honour the frozen per-shot generation contract
        # verbatim and never re-run automatic mode routing.
        from shine.comfyops.loras import StyleLoraError, evaluate_style_lora_selection
        from shine.strategy import (
            GenerationStrategy,
            ShotStrategyProjection,
            StyleLoraConfig,
            strategy_blockers,
        )

        frozen_ref_sha = frozen_generation.get("reference_manifest_sha256")
        frozen_mode_raw = str(frozen_generation.get("mode") or "")
        if (
            frozen_ref_sha
            and is_keyframe_mode(frozen_mode_raw)
            and reference_manifest_identity_sha256(manifest) != frozen_ref_sha
        ):
            raise HTTPException(409, detail={
                "code": "FROZEN_REFERENCE_MANIFEST_DRIFT",
                "message": "镜头当前参考绑定与导演包冻结的逐镜参考清单不一致，拒绝执行。",
                "shot_id": shot.id,
            })
        raw_res = frozen_generation.get("mode_resolution")
        if not isinstance(raw_res, Mapping):
            raise HTTPException(409, detail={
                "code": "SHOT_GENERATION_CONTRACT_INVALID",
                "message": "导演包冻结的逐镜模式裁决缺失或无效。",
                "shot_id": shot.id,
            })
        try:
            frozen_mode = GenerationMode(str(frozen_generation.get("mode") or raw_res.get("mode") or ""))
        except ValueError as exc:
            raise HTTPException(409, detail={
                "code": "SHOT_GENERATION_CONTRACT_INVALID",
                "message": "导演包冻结的逐镜模式无效。",
                "shot_id": shot.id,
            }) from exc
        mode_resolution = ModeResolution(
            mode=frozen_mode,
            source="explicit" if raw_res.get("source") == "explicit" else "auto",
            reason_code=str(raw_res.get("reason_code") or "FROZEN_PACKAGE_ROUTE"),
            reason=str(raw_res.get("reason") or ""),
            ignores_audio_references=bool(raw_res.get("ignores_audio_references", False)),
            ignores_subject_references=bool(raw_res.get("ignores_subject_references", False)),
            warning=str(raw_res["warning"]) if raw_res.get("warning") else None,
            first_frame_asset_id=str(raw_res["first_frame_asset_id"]) if raw_res.get("first_frame_asset_id") else None,
            last_frame_asset_id=str(raw_res["last_frame_asset_id"]) if raw_res.get("last_frame_asset_id") else None,
            uses_continuity_first_frame=bool(raw_res.get("uses_continuity_first_frame", False)),
            uses_continuity_last_frame=bool(raw_res.get("uses_continuity_last_frame", False)),
            holds_tail_latent=bool(raw_res.get("holds_tail_latent", False)),
            blocked_code=str(raw_res["blocked_code"]) if raw_res.get("blocked_code") else None,
            blocked_message=str(raw_res["blocked_message"]) if raw_res.get("blocked_message") else None,
        )
        from shine.director.contracts import shot_holds_tail

        if shot_holds_tail(spec) and (
            frozen_mode != GenerationMode.REF2VA or not mode_resolution.holds_tail_latent
        ):
            # The package froze the retired route (the previous shot's final frame as a first-frame
            # picture).  A frozen contract is honoured verbatim or not executed at all.
            raise HTTPException(409, detail={
                "code": "CONTINUITY_ROUTE_RETIRED",
                "message": "导演包冻结的接拍方式（把上一镜末帧当首帧重画）已被钉住续写取代，请重新生成导演包。",
                "shot_id": shot.id,
            })
        if mode_resolution.warning:
            mode_warning_lines.append(mode_resolution.warning)
        if mode_resolution.blocked_code and is_real_render_provider(body.provider):
            status = 409 if mode_resolution.blocked_code == "STRATEGY_BLOCKED" else 422
            raise HTTPException(status_code=status, detail={
                "code": mode_resolution.blocked_code,
                "message": mode_resolution.blocked_message or "导演包冻结的模式不可用。",
                "mode": mode_resolution.mode.value,
                "mode_resolution": mode_resolution.to_dict(),
                "shot_id": shot.id,
            })
        frozen_eff_payload = frozen_generation.get("effective_strategy")
        if frozen_eff_payload is not None:
            try:
                strategy = GenerationStrategy.model_validate(frozen_eff_payload)
            except ValueError as exc:
                raise HTTPException(409, detail={
                    "code": "SHOT_GENERATION_CONTRACT_INVALID",
                    "message": "导演包冻结的逐镜有效策略不合法。",
                    "shot_id": shot.id,
                }) from exc
            expected_sha = frozen_generation.get("effective_strategy_sha256")
            if expected_sha and strategy.strategy_sha256() != expected_sha:
                raise HTTPException(409, detail={
                    "code": "SHOT_GENERATION_CONTRACT_TAMPERED",
                    "message": "导演包冻结的逐镜有效策略哈希不一致，拒绝执行。",
                    "shot_id": shot.id,
                })
            if strategy.generation_mode != mode_resolution.mode.value:
                raise HTTPException(409, detail={
                    "code": "SHOT_GENERATION_CONTRACT_INVALID",
                    "message": "导演包冻结的逐镜模式与有效策略不一致。",
                    "shot_id": shot.id,
                })
            excluded_list = tuple(
                dict(item)
                for item in (frozen_generation.get("excluded_features") or ())
                if isinstance(item, Mapping)
            )
            warning_list = tuple(
                str(item)
                for item in (frozen_generation.get("warnings") or ())
                if str(item).strip()
            )
            if warning_list:
                mode_warning_lines.extend(warning_list)
            if strategy.style_loras:
                try:
                    resolved_loras = evaluate_style_lora_selection(
                        db,
                        settings,
                        strategy.style_loras,
                        variant_id=strategy.model_variant_id,
                    )
                except StyleLoraError as exc:
                    raise HTTPException(exc.http_status, detail={
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    }) from exc
                strategy = strategy.model_copy(
                    update={"style_loras": [StyleLoraConfig(**spec.canonical_dict()) for spec in resolved_loras]}
                )
            # Editing/preview uses the mock request's typed compiler contract;
            # machine execution dependencies belong to real H3 admission.
            if body.provider == RenderProvider.TELA:
                from shine.strategy import render_backend_blockers

                shot_label = shot.name or shot.id
                blockers = render_backend_blockers(
                    "tela",
                    strategy,
                    db,
                    settings,
                    shots_needing_continuity=[shot_label] if spec.continuity.mode.value != "cut" else None,
                    shots_needing_tail_save=[shot_label] if save_tail else None,
                    shots_non_ref2va=[shot_label] if strategy.generation_mode != "Ref2VA" else None,
                    shots_with_motion_loras=(
                        [shot_label]
                        if ((frozen_generation or {}).get("motion_lora_resolution") or {}).get("motion_loras")
                        else None
                    ),
                )
            else:
                blockers = strategy_blockers(strategy, db, settings) if body.provider == RenderProvider.COMFYUI else []
            if blockers:
                raise HTTPException(409, detail={
                    "code": "STRATEGY_BLOCKED",
                    "message": "导演包冻结的逐镜生产策略在本机不可用，不会替换成其他方案。",
                    "blockers": blockers,
                    "generation_mode": strategy.generation_mode,
                    "shot_id": shot.id,
                })
            strategy_projection = ShotStrategyProjection(
                mode=strategy.generation_mode,
                effective_strategy=strategy,
                effective_strategy_sha256=strategy.strategy_sha256(),
                variant_id=strategy.model_variant_id,
                accelerator_id=strategy.accelerator_id,
                excluded_features=excluded_list,
                warnings=warning_list,
            )
    else:
        explicit_mode_choice = (
            body.generation_mode
            or spec.generation_mode_override
            or (
                base_strategy.generation_mode
                if base_strategy is not None and base_strategy.generation_mode != "Ref2VA"
                else None
            )
        )
        fl2va_ready = False
        if db is not None:
            try:
                fl2va_ready = bool(
                    fl2va_machine_readiness(
                        db,
                        settings,
                        accelerator_id=(
                            base_strategy.effective_fl2va_accelerator_id()
                            if base_strategy is not None
                            else None
                        ),
                    ).get("available")
                )
            except Exception:  # noqa: BLE001 - unreadable optional setup stays False
                fl2va_ready = False

        if manifest or explicit_mode_choice:
            try:
                mode_resolution = resolve_shot_generation_mode(
                    explicit_mode=explicit_mode_choice,
                    fl2va_ready=fl2va_ready,
                    visible_subjects=mode_inputs["visible_subjects"],
                    explicitly_empty=mode_inputs["explicitly_empty"],
                    has_audio_reference=mode_inputs["has_audio_reference"],
                    has_video_reference=mode_inputs["has_video_reference"],
                    subject_count=mode_inputs["subject_count"],
                    picture_count=mode_inputs["picture_count"],
                    scene_picture_count=mode_inputs["scene_picture_count"],
                    first_frame_bound=mode_inputs["first_frame_bound"],
                    last_frame_bound=mode_inputs["last_frame_bound"],
                    continuity_mode=mode_inputs["continuity_mode"],
                    continuity_boundary_kind=mode_inputs["continuity_boundary_kind"],
                    has_continuity_source=mode_inputs["has_continuity_source"],
                    tail_continuity_mode=mode_inputs["tail_continuity_mode"],
                    has_next_first_frame_source=mode_inputs["has_next_first_frame_source"],
                    next_shot_code=mode_inputs["next_shot_code"],
                    previous_visible_subjects=mode_inputs["previous_visible_subjects"],
                    first_frame_asset_id=mode_inputs["first_frame_asset_id"],
                    last_frame_asset_id=mode_inputs["last_frame_asset_id"],
                )
            except ModePolicyError as exc:
                if strict_mode:
                    raise HTTPException(status_code=422, detail={
                        "code": exc.code,
                        "message": str(exc),
                        "inferred_mode": exc.actual,
                        "required_mode": "Ref2VA",
                        "shot_id": shot.id,
                        "action": "BIND_SUBJECT_REFERENCE",
                    }) from exc
        if mode_resolution is not None and mode_resolution.warning:
            mode_warning_lines.append(mode_resolution.warning)
        if (
            mode_resolution is not None
            and mode_resolution.blocked_code
            and (is_real_render_provider(body.provider) or (strict_mode and mode_resolution.source == "explicit"))
        ):
            status = 409 if mode_resolution.blocked_code == "STRATEGY_BLOCKED" else 422
            raise HTTPException(status_code=status, detail={
                "code": mode_resolution.blocked_code,
                "message": mode_resolution.blocked_message or "FL2VA 模式不可用。",
                "mode": mode_resolution.mode.value,
                "mode_resolution": mode_resolution.to_dict(),
                "shot_id": shot.id,
            })

        if base_strategy is not None:
            from shine.comfyops.loras import (
                StyleLoraError,
                evaluate_style_lora_selection,
                has_specialized_motion_lora_intent,
            )
            from shine.strategy import (
                ShotStrategyProjection,
                StyleLoraConfig,
                project_strategy_for_shot_mode,
                strategy_blockers,
            )

            target_mode = (
                mode_resolution.mode.value
                if mode_resolution is not None and mode_resolution.mode.value in {"Ref2VA", "I2VA", "L2VA", "FL2VA"}
                else base_strategy.generation_mode
            )
            strategy_projection = project_strategy_for_shot_mode(
                base_strategy,
                target_mode,  # type: ignore[arg-type]
                has_motion_lora_intent=has_specialized_motion_lora_intent(
                    spec.camera, explicit_preset=spec.motion_lora_preset,
                ),
            )
            strategy = strategy_projection.effective_strategy
            if strategy_projection.warnings:
                mode_warning_lines.extend(strategy_projection.warnings)
            if strategy.style_loras:
                try:
                    resolved_loras = evaluate_style_lora_selection(
                        db,
                        settings,
                        strategy.style_loras,
                        variant_id=strategy.model_variant_id,
                    )
                except StyleLoraError as exc:
                    raise HTTPException(exc.http_status, detail={
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    }) from exc
                strategy = strategy.model_copy(
                    update={"style_loras": [StyleLoraConfig(**spec.canonical_dict()) for spec in resolved_loras]}
                )
                strategy_projection = ShotStrategyProjection(
                    mode=strategy_projection.mode,
                    effective_strategy=strategy,
                    effective_strategy_sha256=strategy.strategy_sha256(),
                    variant_id=strategy.model_variant_id,
                    accelerator_id=strategy.accelerator_id,
                    excluded_features=strategy_projection.excluded_features,
                    warnings=strategy_projection.warnings,
                )
            if body.provider == RenderProvider.TELA:
                from shine.strategy import render_backend_blockers

                shot_label = shot.name or shot.id
                has_motion = has_specialized_motion_lora_intent(
                    spec.camera, explicit_preset=spec.motion_lora_preset,
                )
                blockers = render_backend_blockers(
                    "tela",
                    strategy,
                    db,
                    settings,
                    shots_needing_continuity=[shot_label] if spec.continuity.mode.value != "cut" else None,
                    shots_needing_tail_save=[shot_label] if save_tail else None,
                    shots_non_ref2va=[shot_label] if strategy.generation_mode != "Ref2VA" else None,
                    shots_with_motion_loras=[shot_label] if has_motion else None,
                )
            else:
                blockers = strategy_blockers(strategy, db, settings) if body.provider == RenderProvider.COMFYUI else []
            if blockers:
                raise HTTPException(409, detail={
                    "code": "STRATEGY_BLOCKED",
                    "message": "所选生产策略在本机不可用，不会替换成其他方案。",
                    "blockers": blockers,
                    "generation_mode": strategy.generation_mode,
                    "shot_id": shot.id,
                })

    resolved_is_fl2va = (
        mode_resolution is not None
        and is_keyframe_mode(mode_resolution.mode)
        and bool(manifest)
    )
    if resolved_is_fl2va:
        manifest = project_fl2va_manifest(
            mode_resolution.mode,
            uses_continuity_first_frame=mode_resolution.uses_continuity_first_frame,
            uses_continuity_last_frame=mode_resolution.uses_continuity_last_frame,
            shot_id=shot.id,
            pictures_in_manifest=pictures_in_manifest,
            scene_pics=scene_pics,
            first_pic=first_pic,
            last_pic=last_pic,
            cont_pic=cont_pic,
            next_cont_pic=next_cont_pic,
            allow_pending_continuity_last_frame=(not is_real_render_provider(body.provider) or offline),
            next_first_frame_job_id=mode_inputs.get("next_first_frame_job_id"),
        )

    if (not resolved_is_fl2va
            and ((profile is not None and profile.mode.lower() == "ref2va") or strategy is not None)
            and visible_characters
            and not any(item.use_as == ReferenceUse.SUBJECT for item in manifest)):
        raise HTTPException(status_code=422, detail={
            "code": "H3_CHARACTER_REFERENCE_MISSING",
            "message": "这一镜点名了人物，但没有任何人物主体参考",
            "shot_id": shot.id,
            "characters": list(spec.characters),
            "action": "BIND_SUBJECT_REFERENCE",
        })
    mode_hint = (
        mode_resolution.mode
        if (
            mode_resolution is not None
            and (
                resolved_is_fl2va
                or mode_resolution.source == "explicit"
                or strict_mode
                or strategy is not None
                or (profile is not None and profile.mode.lower() == "ref2va")
            )
        )
        else body.generation_mode
    )
    if (mode_hint is None
            and (strategy is not None or (profile is not None and profile.mode.lower() == "ref2va"))
            and len(manifest) == 1 and manifest[0].use_as == ReferenceUse.PICTURE
            and manifest[0].frame_role is None):
        # An ordinary reference picture stays a reference when the caller
        # selected Ref2VA. Unprofiled requests still infer I2VA as before.
        mode_hint = GenerationMode.REF2VA

    from shine.h3.rulebook import H3RulebookRegistry

    registry = H3RulebookRegistry()
    try:
        pack = registry.for_project(db, project.id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    style_model = StyleBible.model_validate(style.snapshot)
    if spec.prompt_style is None and _style_has_cjk(style_model):
        # Direct shots and crew shots use the same English projection. The
        # stored render request keeps the exact per-shot projection for replay.
        from shine.director_styles.service import default_english_style_bible

        spec = spec.model_copy(update={"prompt_style": default_english_style_bible(style_model)})
    spec = scope_spec_characters_for_manifest(spec, manifest)
    compiler = H3PromptCompiler()
    try:
        if hold_latent is not None:
            validate_reference_capacity(manifest, (ReferenceUse.PICTURE,))
        compiled: CompiledPrompt = compiler.compile(
            spec=spec,
            style=style_model,
            manifest=manifest,
            project_language=project.language,
            mode_hint=mode_hint,
        )
    except PromptCompilationError as exc:
        if pack:
            raise HTTPException(
                status_code=422, detail={
                    **registry.compilation_failure(pack, exc).model_dump(mode="json"),
                    "code": exc.code, "message": str(exc), "details": exc.details,
                },
            ) from exc
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "details": exc.details},
        ) from exc

    # A frozen, hand-written prompt replaces the compiled one verbatim.  The
    # resolver is the one place that decides this, so the package readiness
    # check and this render path can never disagree about what is submitted.
    # The project's mode rule is checked first: a T2VA request is refused
    # regardless of which prompt text it would carry.
    strict_mode = (body.provider != RenderProvider.MOCK
                   if require_ref2va is None else require_ref2va)
    if strict_mode:
        from shine.h3.mode_policy import MODE_POLICY_MESSAGE, ModePolicyError, require_project_mode

        try:
            require_project_mode(compiled.mode)
        except ModePolicyError as exc:
            raise HTTPException(status_code=422, detail={
                "code": exc.code,
                "message": MODE_POLICY_MESSAGE,
                "inferred_mode": exc.actual,
                "required_mode": "Ref2VA",
                "shot_id": shot.id,
                "action": "BIND_SUBJECT_REFERENCE",
            }) from exc

    from shine.director.prompt_revisions import resolve_manual_prompt

    resolution = resolve_manual_prompt(
        db, shot, compiled=compiled, manifest=manifest, spec=spec,
        ignore_manual=ignore_manual_prompt,
    )
    manual_warnings = list(resolution.warnings)
    manual_status = resolution.status
    if resolution.manual:
        compiled = CompiledPrompt(
            mode=compiled.mode,
            compiler_version=resolution.source,
            rule_version=RULE_VERSION,
            skill_sha256=SKILL_SHA256,
            base_rule_sha256=BASE_RULE_SHA256,
            ref_rule_sha256=REF_RULE_SHA256,
            sections=dict(resolution.sections),
            prompt=resolution.prompt,
            prompt_sha256=resolution.prompt_sha256,
            labels={item.label: item.asset_id for item in manifest},
            warnings=manual_warnings,
        )

    if resolved_loras:
        from shine.foundation.h3 import apply_style_lora_triggers

        triggered_prompt = apply_style_lora_triggers(compiled.prompt, resolved_loras)
        if triggered_prompt != compiled.prompt:
            compiled = compiled.model_copy(
                update={
                    "prompt": triggered_prompt,
                    "prompt_sha256": hashlib.sha256(triggered_prompt.encode("utf-8")).hexdigest(),
                }
            )

    workflow_hash = None
    transfer_warning_lines: list[str] = []
    if profile is not None:
        if profile.mode.lower() != compiled.mode.value.lower():
            raise HTTPException(status_code=422, detail="Workflow profile does not support the compiled H3 mode")
        # A reference the profile has no slot for would be silently dropped by
        # the submitted graph.  The single-shot job refuses it here, exactly as
        # the run dispatcher and the package readiness do, so "startable" and
        # "this shot can be queued" are the same statement.
        from shine.comfy.provider import ComfyPendingWorkflowMapping, validate_reference_slots

        try:
            validate_reference_slots(profile.parameter_map or {}, manifest)
        except ComfyPendingWorkflowMapping as exc:
            raise HTTPException(status_code=422, detail={
                "code": "PENDING_WORKFLOW_MAPPING",
                "message": "生成方案没有为这些参考素材声明落点",
                "details": exc.details,
            }) from exc
        workflow_hash = profile.graph_sha256
        from shine.comfy.capabilities import HARD, VIDEO, continuity_capability, profile_metadata

        # A requested output size only reaches the renderer through an explicit
        # logical mapping.  Refusing here keeps the user's choice honest: the
        # job either renders at the size they asked for or it does not start.
        if body.output is not None and body.output.width is not None:
            unmapped = [
                name for name in ("width", "height")
                if name not in (profile.parameter_map or {})
            ]
            if unmapped:
                raise HTTPException(status_code=422, detail={
                    "code": "WORKFLOW_SIZE_NOT_MAPPED",
                    "message": "The selected workflow profile cannot apply the requested output size",
                    "details": {
                        "missing_parameters": unmapped,
                        "mapped_parameters": sorted(profile.parameter_map or {}),
                    },
                })
        if hold_latent and "hold_latent" not in (profile.parameter_map or {}):
            # A registered static graph either holds the previous take's tail or cannot continue a
            # shot at all.  It never renders a continuation without the held rows.
            raise HTTPException(status_code=422, detail={
                "code": "PENDING_HARD_CONTINUITY_TEST",
                "message": "登记的生成方案没有保留上一镜尾段的节点，无法钉住续写；请改用逐镜编译的生产策略。",
                "requested_continuity": HARD,
            })
        capability = continuity_capability(spec.continuity.mode.value)
        capabilities = profile_metadata(profile.graph, profile.mode, profile.parameter_map, profile.media_transfers)
        if capability and capability not in capabilities["continuity_modes"]:
            code = "PENDING_HARD_CONTINUITY_TEST" if capability == HARD else "PENDING_WORKFLOW_MAPPING"
            if capability == VIDEO:
                code = "SUPPORTED_NODE_UNVERIFIED_TRANSFER"
            raise HTTPException(status_code=422, detail={"code": code, "requested_continuity": capability})
        # The other direction matters too: a profile that declares a media
        # transfer while the request binds no reference of that family.  This
        # no longer refuses the render: the submitted graph deterministically
        # prunes the unused loader, so the shot still renders.  It is surfaced
        # as a warning ("voice is optional - H3 speaks a dialogue line
        # natively"), and the user decides from the warning whether to bind a
        # reference first.  A reference the profile has no slot for is still a
        # hard refusal above: that would silently drop a user-approved asset.
        from shine.comfy.provider import collect_unbound_transfer_families, unbound_transfer_family_warning

        transfer_warnings = collect_unbound_transfer_families(profile.media_transfers, manifest, assets)
        transfer_warning_lines = [unbound_transfer_family_warning(family) for family in transfer_warnings]

    from shine.comfyops.loras import project_h3_motion_loras

    motion_resolution = (
        dict(frozen_generation.get("motion_lora_resolution") or {
            "preset": "none", "resolved_preset": None, "motion_loras": [], "fallback_reason": None,
        })
        if frozen_generation
        else project_h3_motion_loras(
            spec.camera, explicit_preset=spec.motion_lora_preset, generation_mode=compiled.mode.value,
            variant_id=strategy.model_variant_id if strategy is not None else "h3-ref2va-int8-convrot",
            style_loras=strategy.style_lora_specs() if strategy else (),
            db=db, settings=settings,
        )
    )
    from shine.foundation.h3 import (
        ref2va_guide_slot_blockers,
        requested_guide_asset_ids,
        resolve_ref2va_first_frame_guide_slot,
    )

    mode_for_guide = compiled.mode.value
    guide_blockers = ref2va_guide_slot_blockers(
        manifest,
        generation_mode=mode_for_guide,
        holds_tail=hold_latent is not None,
        accelerator_id=(
            strategy.accelerator_id
            if strategy is not None and body.provider == RenderProvider.COMFYUI
            else None
        ),
        requested_guide_asset_ids=requested_guide_asset_ids(spec),
    )
    if guide_blockers:
        raise HTTPException(409, detail={
            "code": "STRATEGY_BLOCKED",
            "message": guide_blockers[0]["message"],
            "blockers": guide_blockers,
            "shot_id": shot.id,
            "shot_code": shot.name,
        })
    unified_guide_slot = resolve_ref2va_first_frame_guide_slot(
        manifest,
        spec.continuity.mode.value,
        generation_mode=mode_for_guide,
        holds_tail=hold_latent is not None,
    )
    if strategy is not None and body.provider == RenderProvider.COMFYUI:
        # Per-shot dynamic compilation preflight: build this shot's graph now
        # so the request carries its real execution identity (graph hash and
        # checkpoint) and every named refusal (limits, unverified recipes,
        # video references without a proven loader) fires at request time -
        # the Worker re-compiles the same deterministic graph before submit.
        from shine.comfy.graph_compiler import MotionLoraSpec
        from shine.foundation.h3 import (
            DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD,
            GraphCompileError,
            H3ExecutionError,
            compile_h3_graph,
            decide_low_vram_attention,
            low_vram_threshold_from_env,
            render_reference_counts,
            request_tail_inputs,
        )
        from shine.strategy import shot_reference_capability_blockers

        shot_mode = compiled.mode.value
        is_fl2va_graph = is_keyframe_mode(shot_mode)
        counts = render_reference_counts(manifest)
        guide_slot = None if is_fl2va_graph else unified_guide_slot
        ref_blockers = (
            []
            if is_fl2va_graph
            else shot_reference_capability_blockers(
                db,
                settings,
                audio_count=counts["audio_count"],
                video_count=counts["video_count"],
            )
        )
        if ref_blockers:
            raise HTTPException(409, detail={
                "code": "STRATEGY_BLOCKED",
                "message": ref_blockers[0]["message"],
                "blockers": ref_blockers,
            })
        low_vram_threshold = (
            int(getattr(settings, "h3_low_vram_attention_token_threshold", DEFAULT_LOW_VRAM_ATTENTION_TOKEN_THRESHOLD))
            if settings is not None
            else low_vram_threshold_from_env()
        )
        low_vram_decision = decide_low_vram_attention(
            width=body.output.width if body.output else None,
            height=body.output.height if body.output else None,
            duration_s=spec.duration_target_s,
            guide_frame_count=(
                counts["image_count"] if is_fl2va_graph else (1 if guide_slot is not None else 0)
            ),
            threshold=low_vram_threshold,
            **counts,
        )
        # A continued shot holds the previous take's own final rows, and a take writes its own
        # rows only when a later shot continues from it.  The frame count comes from the request's
        # own length in one place, so this preflight and the Worker compile one graph.
        tail_inputs = request_tail_inputs(
            tail_latent=real_take and not is_fl2va_graph and save_tail,
            hold_latent=hold_latent is not None,
            duration_s=spec.duration_target_s,
        )
        try:
            motion_loras = tuple(
                MotionLoraSpec(**item) for item in motion_resolution["motion_loras"]
            ) if not offline and not is_fl2va_graph else ()
            compiled_strategy_graph = compile_h3_graph(
                generation_mode=shot_mode,
                variant_id=strategy.model_variant_id,
                accelerator_id=strategy.accelerator_id,
                second_pass=None if is_fl2va_graph else strategy.second_pass_spec(),
                first_frame_guide_slot=guide_slot,
                low_vram_attention=low_vram_decision.enabled,
                low_vram_decision=low_vram_decision,
                style_loras=resolved_loras,
                motion_loras=motion_loras,
                **counts,
                **tail_inputs,
            )
        except (GraphCompileError, H3ExecutionError) as exc:
            raise HTTPException(422, detail={
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }) from exc
        workflow_hash = compiled_strategy_graph.graph_sha256
    elif body.provider == RenderProvider.TELA:
        from shine.comfy.vram_guard import align_h3_frame_count
        from shine.strategy import DEFAULT_STRATEGY, render_backend_blockers

        shot_mode = compiled.mode.value
        shot_label = shot.name or shot.id
        tela_strat = (
            strategy if strategy is not None else DEFAULT_STRATEGY.model_copy(update={"accelerator_id": "native20"})
        )
        tela_frame_pin = (
            resolve_ref2va_first_frame_guide_slot(
                manifest, spec.continuity.mode.value,
                generation_mode=shot_mode, holds_tail=hold_latent is not None,
            )
            if shot_mode == "Ref2VA" and hold_latent is None else None
        )
        tela_blockers = render_backend_blockers(
            "tela",
            tela_strat,
            db,
            settings,
            shots_needing_continuity=[shot_label] if spec.continuity.mode.value != "cut" else None,
            shots_needing_tail_save=[shot_label] if save_tail else None,
            shots_needing_frame_guide=[shot_label] if tela_frame_pin is not None else None,
            shots_non_ref2va=[shot_label] if shot_mode != "Ref2VA" else None,
            shots_with_motion_loras=[shot_label] if motion_resolution.get("motion_loras") else None,
            frozen_tela_runtime=frozen_tela_runtime,
        )
        if tela_blockers:
            raise HTTPException(409, detail={
                "code": "STRATEGY_BLOCKED",
                "message": tela_blockers[0]["message"],
                "blockers": tela_blockers,
                "generation_mode": shot_mode,
                "shot_id": shot.id,
            })
        out_w = body.output.width if body.output else 672
        out_h = body.output.height if body.output else 384
        out_fps = body.output.fps if body.output else 24
        # A Tela take always freezes the size it will really request.
        frozen_output_width, frozen_output_height = out_w, out_h
        if frozen_tela_runtime:
            # A retake keeps the runtime its source task froze; a rebind only
            # reaches new plans.
            tela_runtime = {str(key): value for key, value in dict(frozen_tela_runtime).items()}
        else:
            from shine.tela.binding import preferred_frozen_h3_runtime, tela_machine_readiness

            tela_runtime = preferred_frozen_h3_runtime(tela_machine_readiness(db, settings))
        from shine.tela.mie_graph import MIE_TELA_PROTOCOL, compile_mie_ref2va_graph

        if tela_runtime.get("protocol") == MIE_TELA_PROTOCOL:
            from shine.comfy.client import ComfyWorkflowError
            from shine.foundation.h3 import (
                render_reference_counts,
                request_tail_inputs,
            )

            tail_inputs = request_tail_inputs(
                tail_latent=real_take and save_tail,
                hold_latent=hold_latent is not None, duration_s=spec.duration_target_s,
            )
            try:
                compiled_strategy_graph = compile_mie_ref2va_graph(
                    tela_runtime, **render_reference_counts(manifest),
                    render_frames=align_h3_frame_count(spec.duration_target_s),
                    hold_tail=hold_latent is not None, save_tail=bool(tail_inputs.get("tail_latent")),
                    frame_pin=tela_frame_pin,
                    fps=float(out_fps),
                )
            except ComfyWorkflowError as exc:
                raise HTTPException(409, {"code": exc.details.get("code"), "message": str(exc)}) from exc
            if any(row.use_as.value == "video" and row.soundtrack for row in manifest):
                raise HTTPException(409, {"code": "TELA_MIE_VIDEO_SOUNDTRACK_UNSUPPORTED",
                                          "message": "Tela 不使用参考视频的内嵌音轨；请另绑声音参考或选 ComfyUI。"})
            workflow_hash = compiled_strategy_graph.graph_sha256
        else:
            workflow_hash = _digest({
                "schema": "tela-h3-ref2va-v1",
                "mode": shot_mode,
                "variant": strategy.model_variant_id if strategy is not None else "h3-ref2va-int8-convrot",
                "accelerator": strategy.accelerator_id if strategy is not None else "native20",
                "width": out_w,
                "height": out_h,
                "fps": out_fps,
                "frames": align_h3_frame_count(spec.duration_target_s),
                "runtime": tela_runtime,
            })

    from shine.comfy.vram_guard import nominal_frame_count as _nominal_frames

    # The least a take of this request may carry: the frames its frozen duration and
    # frame rate imply.  A renderer that pads to the H3 grid carries more, never fewer.
    expected_frames = _nominal_frames(
        spec.duration_target_s, fps=float(body.output.fps if body.output else 24)
    )

    render_request = RenderRequest(
        model_checkpoint_id=(
            compiled_strategy_graph.checkpoint_id if compiled_strategy_graph is not None
            else profile.checkpoint_id if profile is not None
            else "MiniMax-H3-Base"
        ),
        strategy=strategy.model_dump() if strategy is not None else None,
        mode_resolution=mode_resolution.to_dict() if mode_resolution is not None else None,
        excluded_features=(
            [dict(item) for item in strategy_projection.excluded_features]
            if strategy_projection is not None
            else []
        ),
        motion_loras=list(compiled_strategy_graph.motion_loras) if compiled_strategy_graph is not None else [],
        project_language=project.language,
        idempotency_key=idempotency_key or uuid4().hex,
        shot_id=shot.id,
        shot_revision=shot.revision,
        style_version_id=style.id,
        style_hash=style.sha256,
        provider=body.provider.value,
        generation_mode=compiled.mode,
        reference_manifest=manifest,
        shot_spec=spec,
        style_snapshot=StyleBible.model_validate(style.snapshot),
        compiled_prompt=compiled.prompt,
        compiled_prompt_sections=compiled.sections,
        prompt_sha256=compiled.prompt_sha256,
        prompt_skill_hash=compiled.skill_sha256,
        compiler_version=compiled.compiler_version,
        rule_version=compiled.rule_version,
        manual_prompt=resolution.manual,
        manual_prompt_revision_id=resolution.revision_id,
        manual_prompt_warnings=manual_warnings,
        workflow_profile_hash=workflow_hash,
        expected_duration_s=spec.duration_target_s,
        expected_frames=expected_frames,
        tela_runtime=tela_runtime,
        output_width=frozen_output_width,
        output_height=frozen_output_height,
        self_review_scope=body.self_review_scope,
        basic_review_resolution=body.basic_review_resolution,
        tail_latent=bool(tail_inputs.get("tail_latent")),
        hold_latent=hold_latent,
    )
    if not resolution.manual:
        from shine.h3.compiler import COMPILER_VERSION as _ACTIVE_COMPILER_VERSION

        if (
            render_request.compiler_version != _ACTIVE_COMPILER_VERSION
            or compiled.compiler_version != _ACTIVE_COMPILER_VERSION
        ):
            raise HTTPException(
                status_code=500,
                detail={
                    "code": "COMPILER_VERSION_MISMATCH",
                    "message": "新任务的编译器版本标签必须与当前编译器实际产物一致。",
                    "expected": _ACTIVE_COMPILER_VERSION,
                    "actual": render_request.compiler_version,
                },
            )
    # V1.1 projects explicitly freeze their rule pack. Legacy jobs retain the
    # original pinned compiler and are never silently enrolled in a new policy.
    rule_validation_meta: dict[str, Any] | None = None
    rule_warning_lines: list[str] = []
    if pack and enforce_rulepack:
        render_request = render_request.model_copy(update={"rulepack_id": pack.id, "rulepack_hash": pack.sha256})
        report = registry.validate(render_request, pack)
        if not report.passed:
            raise HTTPException(status_code=422, detail=report.model_dump(mode="json"))
        rule_validation_meta = {**report.model_dump(mode="json"), "rulepack_locked": True, "next_step": None}
    elif not enforce_rulepack:
        from shine.h3.rulebook import summarize_rule_report

        eval_pack = pack or registry.builtin_pack()
        eval_request = render_request.model_copy(
            update={"rulepack_id": eval_pack.id, "rulepack_hash": eval_pack.sha256}
        )
        report = registry.validate(eval_request, eval_pack)
        dumped = report.model_dump(mode="json")
        summary = summarize_rule_report(dumped) if not report.passed else None
        rule_validation_meta = {
            **dumped,
            "rulepack_locked": pack is not None,
            "next_step": summary["next_step"] if summary else None,
        }
        if summary:
            rule_warning_lines.append(summary["message"])
    if not stored and bindings:
        # A request may not create shot bindings as a side effect.  The
        # reference set a shot renders with is an explicit, auditable decision;
        # otherwise one API call silently rewrites what every later take of
        # this shot will use, and a retry looks identical to a new shot.
        raise HTTPException(status_code=409, detail={
            "code": "SHOT_BINDINGS_REQUIRED",
            "message": "这个镜头还没有保存的参考绑定；先明确保存绑定，再创建任务",
            "shot_id": shot.id,
            "action": f"PUT /api/v1/shots/{shot.id}/bindings",
            "references": [
                {
                    "asset_id": item.asset_id,
                    "use_as": item.use_as.value,
                    "role": item.role,
                    "frame_role": item.frame_role.value if item.frame_role else None,
                    "ordinal": item.ordinal,
                }
                for item in bindings
            ],
        })
    stale_warning = [manual_status] if manual_status else []
    compiler_meta = {
        "mode": compiled.mode.value,
        "mode_resolution": mode_resolution.to_dict() if mode_resolution is not None else None,
        "next_first_frame_source": mode_inputs.get("next_first_frame_source"),
        "excluded_features": (
            [dict(item) for item in strategy_projection.excluded_features]
            if strategy_projection is not None
            else []
        ),
        "strategy_projection": (
            strategy_projection.to_dict() if strategy_projection is not None else None
        ),
        "motion_lora_resolution": motion_resolution,
        "warnings": [
            *compiled.warnings,
            *mode_warning_lines,
            *transfer_warning_lines,
            *stale_warning,
            *rule_warning_lines,
        ],
        "labels": compiled.labels,
        "rule_version": compiled.rule_version,
        "rule_validation": rule_validation_meta,
        "source": resolution.source,
        "manual_prompt": resolution.manual,
        "manual_status": manual_status,
        "manual_prompt_revision_id": resolution.revision_id,
    }
    return render_request, list(assets.values()), compiler_meta


def dependencies_for_new_job(
    db: Session, project_id: str, dependency_ids: list[str], *, kinds: dict[str, str] | None = None
) -> tuple[list[Job], str]:
    if len(set(dependency_ids)) != len(dependency_ids):
        raise HTTPException(status_code=422, detail="Job dependencies must be unique")
    parents = list(db.scalars(select(Job).where(Job.id.in_(dependency_ids))).all()) if dependency_ids else []
    if len(parents) != len(dependency_ids) or any(parent.project_id != project_id for parent in parents):
        raise HTTPException(status_code=422, detail="Job dependencies must belong to this project")
    if any(parent.status in {"FAILED", "NEEDS_REVIEW"} or parent.stale for parent in parents):
        raise HTTPException(status_code=409, detail="A dependency is blocked or stale")
    status = "QUEUED" if all(parent.status == "PASSED" for parent in parents) else "PLANNED"
    return parents, status


def project_terminology_hint(db: Session, project_id: str) -> str:
    """The script's terminology, as the hint the ASR model is given.

    The newest revision is the one that is used.  A project without a table
    produces no hint at all, which is exactly what the recognizer expects.
    The table is a hint and never a proof: it does not change any transcript.
    """
    from shine.quality.terminology import TerminologyError, parse_table

    row = db.scalar(
        select(ProjectTerminology)
        .where(ProjectTerminology.project_id == project_id)
        .order_by(ProjectTerminology.revision.desc())
        .limit(1)
    )
    if row is None:
        return ""
    try:
        table = parse_table(list(row.terms or []), row.notes or "")
    except TerminologyError:
        # A malformed table must not silently become a wrong hint.
        return ""
    return table.hint()


def save_project_terminology(
    db: Session,
    project: Project,
    *,
    terms: list[dict[str, Any]],
    notes: str = "",
    created_by: str,
    source: str = "human",
) -> ProjectTerminology:
    """Store a new revision of the script's terminology.

    Every revision is kept.  A production that already ran keeps the table it
    actually used, so the evidence of a run never changes afterwards.
    """
    from shine.quality.terminology import TerminologyError, parse_table

    # The rows arrive from an API model, so they may still be model instances
    # rather than plain dicts.  Normalise them here: a caller that forgets to
    # dump them must not surface as a confusing "row invalid" 422 for every
    # single row it sends.
    normalised: list[dict[str, Any]] = []
    for term in terms:
        if isinstance(term, dict):
            normalised.append(term)
        elif hasattr(term, "model_dump"):
            normalised.append(term.model_dump())
        else:
            raise HTTPException(status_code=422, detail="TERMINOLOGY_ROW_INVALID")
    try:
        table = parse_table(normalised, notes)
    except TerminologyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    current = db.scalar(
        select(ProjectTerminology)
        .where(ProjectTerminology.project_id == project.id)
        .order_by(ProjectTerminology.revision.desc())
        .limit(1)
    )
    revision = (current.revision + 1) if current else 1
    row = ProjectTerminology(
        project_id=project.id,
        revision=revision,
        terms=[{"canonical": term.canonical, "aliases": list(term.aliases)} for term in table.terms],
        notes=table.notes,
        sha256=table.sha256(),
        source=source,
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    return row


def _validate_continuity_source_job(
    db: Session,
    project_id: str,
    job_id: str,
    *,
    expected_shot_id: str | None,
    provider: RenderProvider,
) -> Job:
    source = db.get(Job, job_id)
    if not source or source.project_id != project_id:
        raise HTTPException(status_code=422, detail="Continuity source job must belong to this project")
    if expected_shot_id and source.shot_id != expected_shot_id:
        raise HTTPException(status_code=422, detail="Continuity source job does not match the previous shot")
    if source.status != "PASSED" or source.stale:
        raise HTTPException(status_code=409, detail="Continuity requires a passed, non-stale source job")
    source_shot = db.get(Shot, source.shot_id)
    if not source_shot or source.shot_revision != source_shot.revision:
        raise HTTPException(status_code=409, detail="Continuity source job is stale after a shot revision")
    if provider == RenderProvider.COMFYUI and not source.artifact_id:
        raise HTTPException(
            status_code=409,
            detail="ComfyUI continuity requires a real approved artifact from the source job",
        )
    return source


def resolve_continuity_sources(
    db: Session,
    project_id: str,
    spec: ShotSpec,
    *,
    provider: RenderProvider,
) -> list[tuple[str, str]]:
    """Resolve all continuity dependency jobs for a shot as ``[(job_id, dep_kind), ...]``."""
    continuity = spec.continuity
    mode = continuity.mode.value
    deps: list[tuple[str, str]] = []
    if mode == "same_scene_cut":
        for intent in same_scene_cut_source_intents(db, project_id, spec):
            if not intent.job_id:
                raise HTTPException(409, "CONTINUITY_SOURCE_REQUIRED")
            source = _validate_continuity_source_job(
                db, project_id, intent.job_id, expected_shot_id=intent.shot_id, provider=provider,
            )
            deps.append((source.id, f"continuity:same_scene_cut:{intent.role_slot}"))
    elif mode != "cut":
        previous_job_id = continuity.previous_job_id
        if not previous_job_id:
            raise HTTPException(status_code=422, detail="Continuity modes require a previous_job_id")
        previous = _validate_continuity_source_job(
            db,
            project_id,
            previous_job_id,
            expected_shot_id=continuity.previous_shot_id,
            provider=provider,
        )
        deps.append((previous.id, f"continuity:{mode}"))
    if continuity.next_job_id:
        nxt = _validate_continuity_source_job(
            db,
            project_id,
            continuity.next_job_id,
            expected_shot_id=continuity.next_shot_id,
            provider=provider,
        )
        if nxt.id not in {d[0] for d in deps}:
            deps.append((nxt.id, "continuity:next_first_frame"))
    return deps


def resolve_continuity_source(
    db: Session,
    project_id: str,
    spec: ShotSpec,
    *,
    provider: RenderProvider,
) -> tuple[str | None, str]:
    """Resolve the primary continuity source job of a shot against the current ledger.

    A non-cut shot may only consume a job of the same project that has already
    passed, is not stale, still matches the current shot revision and — for a
    real ComfyUI render — owns a real approved artifact.  Nothing here is
    inferred: an unresolvable source is a hard error, never a silent cut.
    """
    sources = resolve_continuity_sources(db, project_id, spec, provider=provider)
    if not sources:
        return None, "cut"
    return sources[0]


UNKNOWN_SUBMISSION_CODES = frozenset({
    "COMFY_SUBMISSION_OUTCOME_UNKNOWN",
    "COMFY_WORKER_EXCEPTION_WITH_EXTERNAL",
    "TELA_SUBMISSION_OUTCOME_UNKNOWN",
    "TELA_WORKER_EXCEPTION_WITH_EXTERNAL",
    "SUBMISSION_OUTCOME_UNKNOWN",
})
"""A job whose external outcome is unknown owns its shot until reconciled."""


def _digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def job_request_identity(project_id: str, shot: Shot, body: CreateJob) -> str:
    """What the caller asked for, independent of when they asked it."""
    return _digest({
        "project": project_id,
        "shot": shot.id,
        "shot_revision": shot.revision,
        "provider": body.provider.value,
        "generation_mode": body.generation_mode.value if body.generation_mode else None,
        "workflow_profile_id": body.workflow_profile_id,
        "references": (
            [
                {
                    "asset_id": row.asset_id,
                    "use_as": row.use_as.value,
                    "role": row.role,
                    "frame_role": row.frame_role.value if row.frame_role else None,
                }
                for row in body.references
            ] if body.references is not None else None
        ),
        "output": body.output.model_dump(mode="json") if body.output else None,
        "self_review_scope": body.self_review_scope,
        "depends_on": sorted(body.depends_on),
    })


#: The refusals that belong to the whole batch, not to one shot.
BATCH_LEVEL_CODES = frozenset({
    "WORKFLOW_SIZE_NOT_MAPPED",
    "WORKFLOW_PROFILE_NOT_FOUND",
    "STRATEGY_BLOCKED",
    "STRATEGY_INVALID",
    "STRATEGY_PROFILE_EXCLUSIVE",
})
"""A profile that cannot apply the requested size - or a strategy this
machine cannot execute at all - refuses every shot equally."""


def shot_static_blockers(
    db: Session,
    project: Project,
    shot: Shot,
    *,
    body: CreateJob,
    spec: ShotSpec | None = None,
    asset_root: Path | None = None,
) -> list[dict[str, Any]]:
    """The static verdict on one shot: can this shot be rendered at all?

    These are the facts the single-shot Job entry decides: the material is
    an approved master, the shot's own requirement is bound, the compiler
    can build the prompt, and the workflow declares a slot for every
    reference.  The batch entry needs the same verdict for *every* shot it
    will produce, not only for the first one: a batch that would fail on
    its second shot has to say so before it writes anything.

    A dynamic continuity reference is not one of these facts: that shot
    waits for the real predecessor, and the Worker resolves it.
    """
    spec = spec or ShotSpec.model_validate(shot.spec)
    if spec.continuity.mode.value == "same_scene_cut" or is_reverse_scene_view(spec.camera):
        # The plate already belongs to the shot; a deferred continuity job
        # can wait for its predecessor, but cannot defer this static verdict.
        try:
            manifest_from_shot_bindings(db, shot, asset_root=asset_root)
        except SceneAnglePlateError as exc:
            raise exc.for_shot(shot.id) from exc
    if spec.continuity.mode.value != "cut":
        return []
    try:
        make_render_request(db, project, shot, body, spec=spec)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code") or "SHOT_NOT_EXECUTABLE")
            message = str(detail.get("message") or code)
            extra = {key: value for key, value in detail.items()
                     if key not in {"code", "message"}}
        else:
            code, message, extra = "SHOT_NOT_EXECUTABLE", str(detail), {}
        if code in BATCH_LEVEL_CODES:
            # A refusal that belongs to the whole batch - the profile cannot
            # apply the requested size, for instance - keeps its own code and
            # status instead of being reported as one broken shot.
            raise
        return [{
            "shot_id": shot.id,
            "shot_name": shot.name,
            "code": code,
            "message": message,
            **extra,
        }]
    return []


def create_render_job(
    db: Session,
    project: Project,
    shot: Shot,
    body: CreateJob,
    *,
    settings,
    offline: bool = False,
    spec: ShotSpec | None = None,
    depends_on: list[str] | None = None,
    continuity_artifact_id: str | None = None,
    continuity_artifact_ids: Mapping[str, str] | None = None,
    series_item_id: str | None = None,
    frozen_generation: Mapping[str, Any] | None = None,
    frozen_tela_runtime: Mapping[str, Any] | None = None,
    frozen_tail_required: bool | None = None,
) -> tuple[Job, dict[str, Any]]:
    """Create one render job for a shot, with every production gate applied.

    This is the single job-creation path.  The HTTP API and the resident
    Worker both call it, so a job queued by the Worker obeys exactly the same
    asset, style, dependency and pre-production rules as a job queued by a
    person in the Web workbench.

    A caller that supplies ``request_key`` gets exactly one receipt per
    distinct request: the retry replays it, a different request under the same
    key is refused.  An unreconciled uncertain submission blocks a *new*
    attempt for the same shot until a person resolves it.
    """
    spec = spec or ShotSpec.model_validate(shot.spec)
    request_digest = job_request_identity(project.id, shot, body)
    if body.request_key:
        # 64 hex characters: the column is String(64), and the digest already
        # scopes the key by project and shot.
        idempotency_key = _digest({
            "project": project.id, "shot": shot.id, "key": body.request_key,
        })
        existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.project_id != project.id or existing.shot_id != shot.id:
                raise HTTPException(409, "JOB_IDEMPOTENCY_SCOPE_CONFLICT")
            if (existing.request_fingerprint or "") != request_digest:
                raise HTTPException(409, {
                    "code": "JOB_REQUEST_CONFLICT",
                    "message": "同一个请求编号被用于了不同的拍摄请求",
                    "job_id": existing.id,
                })
            return existing, {"warnings": [], "replayed": True}
    else:
        idempotency_key = uuid4().hex
    from shine.schemas import is_real_render_provider

    if is_real_render_provider(body.provider):
        uncertain = db.scalars(
            select(Job).where(
                Job.project_id == project.id,
                Job.shot_id == shot.id,
                # ``stale`` marks a take out of the current cut; it does not
                # prove that an external submission never happened.  A revised
                # shot still has to reconcile its unknown request before a new
                # one may be sent (J10).
                Job.status == "NEEDS_REVIEW",
                Job.failure_code.in_(sorted(UNKNOWN_SUBMISSION_CODES)),
            ).order_by(Job.created_at.desc())
        ).first()
        if uncertain is not None:
            raise HTTPException(409, {
                "code": "SHOT_SUBMISSION_OUTCOME_UNKNOWN",
                "message": "这个镜头上一次外部提交的结果还没核对，先对账再决定是否重拍",
                "shot_id": shot.id,
                "job_id": uncertain.id,
                "action": "核对这次提交的结果，或在确认后显式重拍",
            })
    # One authoritative answer for every entry that may start a shoot: the
    # single-shot job, the production series and the run dispatch all ask
    # it here.  A shot that is reserved by a live series counts even while
    # its job does not exist yet, and an independent request is pointed at
    # the task that owns the shot instead of starting a second one.
    # The internal dispatch of a series passes the item it owns, so it may
    # create the job of the shot it already reserved.
    if series_item_id is None:
        from shine.comfyops.ownership import ownership_refusal, shot_ownership

        owner = shot_ownership(db, project.id, [shot.id]).get(shot.id)
        if owner is not None:
            raise HTTPException(409, ownership_refusal(shot.id, owner))
    else:
        from shine.comfyops.ownership import LIVE_SERIES_STATUSES
        from shine.models import ProductionSeries, ProductionSeriesItem

        item = db.get(ProductionSeriesItem, series_item_id)
        series = db.get(ProductionSeries, item.series_id) if item is not None else None
        if (
            item is None
            or item.shot_id != shot.id
            or series is None
            or series.status not in LIVE_SERIES_STATUSES
        ):
            raise HTTPException(409, {
                "code": "SERIES_ITEM_OWNERSHIP_LOST",
                "message": "这个镜头的拍摄归属已经不在本次连续制作里",
                "shot_id": shot.id,
            })
        if frozen_tail_required is None and is_real_render_provider(body.provider) and not offline:
            from shine.director.package import frozen_package_for_series, frozen_package_tail_source_ids

            package, _ = frozen_package_for_series(db, series.id)
            if package is not None:
                sources = frozen_package_tail_source_ids(db, package)
                if sources is not None:
                    frozen_tail_required = shot.id in sources
    if is_real_render_provider(body.provider) and not offline:
        for binding in shot.bindings:
            if (binding.asset.provenance or {}).get("offline_only"):
                raise HTTPException(409, "MOCK_ASSET_NOT_PRODUCTION")
        # The single job funnel applies the same production gate as the series
        # entry, so the HTTP API cannot be used to queue a candidate variant
        # that this machine cannot really execute.  A request without a
        # profile keeps its historic refusal from the request builder.
        if body.workflow_profile_id:
            from shine.comfyops.profile_gate import require_production_ready
            from shine.models import WorkflowProfile

            profile = db.get(WorkflowProfile, body.workflow_profile_id)
            # A profile that does not exist keeps its historic refusal from the
            # request builder; the gate only speaks about profiles that are
            # really there.
            if profile is not None:
                require_production_ready(
                    db, settings, project.id, profile,
                    output=body.output.model_dump(mode="json") if body.output else None,
                )

    dependency_ids = list(depends_on if depends_on is not None else body.depends_on)
    dependency_kinds = {dependency_id: "explicit" for dependency_id in dependency_ids}
    for source_job_id, continuity_kind in resolve_continuity_sources(
        db, project.id, spec, provider=body.provider,
    ):
        if source_job_id not in dependency_ids:
            dependency_ids.append(source_job_id)
        dependency_kinds[source_job_id] = continuity_kind

    request_data, _assets, compiler_meta = make_render_request(
        db, project, shot, body, spec=spec,
        continuity_artifact_id=continuity_artifact_id,
        continuity_artifact_ids=continuity_artifact_ids,
        offline=offline,
        idempotency_key=idempotency_key, settings=settings,
        frozen_generation=frozen_generation,
        frozen_tela_runtime=frozen_tela_runtime,
        frozen_tail_required=frozen_tail_required,
    )
    if is_real_render_provider(body.provider):
        from shine.quality.input_assessment import assessment_for_request

        assessment = assessment_for_request(
            db, project.id, request_data, select_latest=True, offline=offline,
        )
        if assessment:
            request_data = request_data.model_copy(update={
                "style_input_assessment_id": assessment.id,
                "style_input_assessment_sha256": assessment.sha256,
            })
    from shine.comfyops.preproduction import enforce
    from shine.media.output_layout import output_root

    preproduction_hash = enforce(
        db,
        project.id,
        render_request=request_data,
        offline=(body.provider == RenderProvider.MOCK or offline),
        data_dir=output_root(db, settings),
        workflow_profile_id=body.workflow_profile_id if body.provider == RenderProvider.COMFYUI else None,
    )
    parents, initial_status = dependencies_for_new_job(db, project.id, dependency_ids)
    job = Job(
        project_id=project.id,
        shot_id=shot.id,
        shot_revision=shot.revision,
        style_version_id=request_data.style_version_id,
        preproduction_manifest_hash=preproduction_hash,
        request=request_data.model_dump(mode="json"),
        # The identity of the ask lives beside the compiled request, never
        # inside it: the Worker validates that payload as a RenderRequest.
        request_fingerprint=request_digest,
        idempotency_key=idempotency_key,
        status=initial_status,
        provider=body.provider.value,
        mock_scenario=body.mock_scenario.value,
        generation_mode=request_data.generation_mode.value,
        workflow_profile_id=body.workflow_profile_id,
        compiled_prompt_sha256=request_data.prompt_sha256,
        max_semantic_retries=(
            body.max_semantic_retries if body.max_semantic_retries is not None else 2
        ),
        auto_repair=body.auto_repair,
    )
    db.add(job)
    db.flush()
    for parent in parents:
        db.add(
            JobDependency(
                parent_job_id=parent.id,
                child_job_id=job.id,
                kind=dependency_kinds.get(parent.id, "explicit"),
            )
        )
    add_audit(
        db,
        "user",
        "MOCK_JOB_CREATED" if body.provider == RenderProvider.MOCK else "COMFY_JOB_CREATED",
        "job",
        job.id,
        {
            "provider": body.provider.value,
            "mode": request_data.generation_mode.value,
            "dependency_count": len(parents),
            "preproduction_manifest_hash": preproduction_hash,
            "style_hash": request_data.style_hash,
            "prompt_sha256": request_data.prompt_sha256,
            "warnings": compiler_meta.get("warnings", []),
        },
        project_id=project.id,
    )
    return job, compiler_meta


def mark_stale_descendants(db: Session, starting_job_ids: list[str], *, project_id: str | None = None) -> set[str]:
    """Mark only jobs that consume revised upstream work; independent shots remain untouched."""
    affected: set[str] = set()
    frontier = list(starting_job_ids)
    while frontier:
        parent_id = frontier.pop()
        child_ids = db.scalars(select(JobDependency.child_job_id).where(JobDependency.parent_job_id == parent_id)).all()
        for child_id in child_ids:
            if child_id in affected:
                continue
            affected.add(child_id)
            frontier.append(child_id)
    for job_id in affected:
        job = db.get(Job, job_id)
        if not job:
            continue
        job.stale = True
        job.failure_code = "DEPENDENCY_INVALIDATED"
        if job.status in {"PLANNED", "READY", "QUEUED", "PASSED", "REPAIR_PENDING", "WAITING_ASSET"}:
            try_transition(job, "NEEDS_REVIEW")
        add_audit(
            db,
            "orchestrator",
            "JOB_DEPENDENCY_INVALIDATED",
            "job",
            job.id,
            project_id=project_id or job.project_id,
        )
    return affected


def validate_reference_durations(manifest: list[ReferenceManifestItem]) -> None:
    from shine.foundation.h3_references import ReferenceDurationError, validate_reference_media_durations

    try:
        validate_reference_media_durations((item.label, item.use_as.value, item.duration_s) for item in manifest)
    except ReferenceDurationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def create_shot_record(
    db: Session,
    project: Project,
    *,
    name: str,
    spec: ShotSpec,
    bindings: list[ShotBindingInput] | None = None,
    actor: str = "user",
) -> Shot:
    if not project.frozen_style_version_id:
        raise HTTPException(status_code=409, detail="Freeze the Style Bible before creating production shots")
    if not spec.style_version_id:
        spec = spec.model_copy(update={"style_version_id": project.frozen_style_version_id})
    # A manually written shot has the same frozen Style Bible as the AI
    # storyboard shots but no English style wording of its own. Inherit the
    # exact English rendition already accepted for this style version instead
    # of leaking the Chinese Style Bible text into the H3 prompt.
    inherited_from = None
    if spec.prompt_style is None:
        for candidate in db.scalars(
            select(Shot).where(Shot.project_id == project.id).order_by(Shot.created_at.desc())
        ).all():
            try:
                prior = ShotSpec.model_validate(candidate.spec)
            except ValueError:
                continue
            if prior.style_version_id == spec.style_version_id and prior.prompt_style is not None:
                spec = spec.model_copy(update={"prompt_style": prior.prompt_style})
                inherited_from = candidate.id
                break
    validate_shot_style(db, project.id, spec, require_current=True)
    binding_inputs = list(bindings or [])
    if not binding_inputs and spec.required_asset_ids:
        binding_inputs = binding_inputs_for_asset_ids(db, project, spec.required_asset_ids)
    if spec.required_asset_ids:
        required = list(
            db.scalars(
                select(Asset).where(
                    Asset.project_id == project.id,
                    Asset.id.in_(spec.required_asset_ids),
                    Asset.approved.is_(True),
                    Asset.locked.is_(True),
                )
            ).all()
        )
        if len(required) != len(set(spec.required_asset_ids)):
            raise HTTPException(status_code=409, detail="Shot requires user-approved, locked assets")
    if binding_inputs:
        bound = _validate_binding_inputs(db, project, binding_inputs)
        if not set(spec.required_asset_ids).issubset(bound):
            raise HTTPException(status_code=422, detail="Shot bindings are missing assets required by the shot")
    shot = Shot(project_id=project.id, name=name, spec=spec.model_dump(mode="json"))
    db.add(shot)
    db.flush()
    if binding_inputs:
        # Initial bindings and their intent belong to revision 1. They are not
        # an edit of an already existing shot or a reason to retire a take.
        set_shot_bindings(db, project, shot, binding_inputs, actor=actor, bump_revision=False)
    add_audit(
        db,
        actor,
        "SHOT_CREATED",
        "shot",
        shot.id,
        {
            "revision": shot.revision,
            "binding_count": len(binding_inputs),
            "prompt_style_inherited_from": inherited_from,
        },
        project_id=project.id,
    )
    return shot


def bump_shot_revision(
    db: Session,
    project: Project,
    shot: Shot,
    *,
    actor: str = "user",
    event_type: str = "SHOT_REVISED",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Start a new shot revision and retire every take of the previous one.

    The revision counter is what jobs compare against, so anything that changes
    what the shot *is* — its spec, or a person's frozen prompt — must go through
    this one place.  Takes are marked stale rather than deleted, and an unknown
    external outcome keeps its own code for reconciliation.
    """
    old_jobs = list(db.scalars(select(Job).where(Job.shot_id == shot.id)).all())
    old_ids = [job.id for job in old_jobs]
    shot.revision += 1
    for job in old_jobs:
        job.stale = True
        if job.failure_code in UNKNOWN_SUBMISSION_CODES:
            # Revision and reconciliation are two different facts.  The take is
            # out of the current cut, but what the provider received is still
            # unknown and keeps its own code until a person reconciles it.
            continue
        job.failure_code = "SHOT_REVISION_REPLACED"
        if job.status not in {"FAILED", "NEEDS_REVIEW"}:
            try_transition(job, "NEEDS_REVIEW")
    affected = mark_stale_descendants(db, old_ids, project_id=project.id)
    add_audit(
        db,
        actor,
        event_type,
        "shot",
        shot.id,
        {"revision": shot.revision, "invalidated_job_ids": sorted(affected), **(payload or {})},
        project_id=project.id,
    )
    return {
        "id": shot.id,
        "revision": shot.revision,
        "invalidated_job_ids": sorted(affected),
        "stale_source_job_ids": old_ids,
    }


def revise_shot_record(
    db: Session,
    project: Project,
    shot: Shot,
    *,
    spec: ShotSpec,
    bindings: list[ShotBindingInput] | None = None,
    actor: str = "user",
    mark_explicit: bool | None = None,
) -> dict[str, Any]:
    # Older editors and automatic acting revisions do not know this optional
    # intent key. They must not turn an explicit binding back into a candidate.
    if "explicit_reference_asset_ids" not in spec.model_fields_set:
        explicit = (shot.spec or {}).get("explicit_reference_asset_ids")
        if explicit:
            spec = spec.model_copy(update={"explicit_reference_asset_ids": list(explicit)})
    # Only the prior style identity is needed here. An explicit correction can repair
    # an older shot with an out-of-bounds visual window; do not re-validate the stale row.
    previous_style_id = shot.spec.get("style_version_id")
    if not spec.style_version_id:
        spec = spec.model_copy(update={"style_version_id": previous_style_id or project.frozen_style_version_id})
    validate_shot_style(db, project.id, spec, existing_style_version_id=previous_style_id)
    if spec.required_asset_ids:
        approved_count = len(
            db.scalars(
                select(Asset.id).where(
                    Asset.project_id == project.id,
                    Asset.id.in_(spec.required_asset_ids),
                    Asset.approved.is_(True),
                    Asset.locked.is_(True),
                )
            ).all()
        )
        if approved_count != len(set(spec.required_asset_ids)):
            raise HTTPException(status_code=409, detail="Shot requires user-approved, locked assets")
    shot.spec = spec.model_dump(mode="json")
    bumped = bump_shot_revision(db, project, shot, actor=actor, event_type="SHOT_REVISED")
    if bindings is not None:
        set_shot_bindings(db, project, shot, bindings, actor=actor, bump_revision=False, mark_explicit=mark_explicit)
    return {
        "id": shot.id,
        "revision": bumped["revision"],
        "invalidated_job_ids": bumped["invalidated_job_ids"],
        "stale_source_job_ids": bumped["stale_source_job_ids"],
        "spec": shot.spec,
    }


def apply_shot_continuity(
    db: Session, shot: Shot, mode: ContinuityMode | str, reference_start_s: float | None,
    reference_end_s: float | None, notes: str, actor: str, *, predecessor: str | None,
) -> bool:
    """Record the user-approved transition used when the next request is created.

    One normalizer for the boundary and one converter for the clock: a relation that
    drops a planned pre-roll takes the dialogue, staging and cuts back with it, so a
    row never keeps a ``pre_roll_s`` its new mode forbids (the next ``ShotSpec`` read
    would refuse the whole row). The shot revision is deliberately left alone: this
    entry is also the pre-submit recovery path, which re-creates the unsubmitted take
    of the revision it already checked.
    """
    from shine.director.contracts import apply_continuity_boundary_to_spec
    from shine.foundation.grouped_continuity import (
        BOUNDARY_CONTINUE,
        BOUNDARY_INDEPENDENT,
        BOUNDARY_SAME_SCENE_CUT,
        BOUNDARY_UNCHANGED,
    )
    from shine.h3.grouped_boundary import continuity_equivalent, normalize_7stage_continuity

    mode = ContinuityMode(mode)
    if mode != ContinuityMode.CUT and predecessor is None:
        raise HTTPException(422, detail={
            "code": "SHOT_CONTINUITY_NEEDS_PREDECESSOR",
            "message": f"「{shot.name}」是项目的第一个镜头，前面没有可承接的成片；第一镜只能独立开场。",
        })
    spec = ShotSpec.model_validate(shot.spec)
    cur_cont = spec.continuity
    intent = {
        ContinuityMode.CUT: BOUNDARY_INDEPENDENT,
        ContinuityMode.LAST_FRAME: BOUNDARY_CONTINUE,
        ContinuityMode.SAME_SCENE_CUT: BOUNDARY_SAME_SCENE_CUT,
    }.get(mode, BOUNDARY_UNCHANGED)
    if intent == BOUNDARY_CONTINUE:
        # Keep the shot's own planned boundary and technical pre-roll: this entry changes
        # the relation, it does not re-plan the cut.
        cur_kind = cur_cont.boundary_kind or (
            "internal_cut" if cur_cont.mode == ContinuityMode.LAST_FRAME and cur_cont.pre_roll_s
            else "continuous"
        )
        keep_kind: str | None = cur_kind
        keep_preroll = cur_cont.pre_roll_s
        keep_mode = None
    else:
        keep_kind = None
        keep_preroll = None
        keep_mode = mode if intent == BOUNDARY_UNCHANGED else None
    continuity = normalize_7stage_continuity(
        cur_cont, intent=intent, mode=keep_mode, boundary_kind=keep_kind, pre_roll_s=keep_preroll,
        previous_shot_id=predecessor, notes=notes,
    ).model_copy(update={
        "reference_start_s": reference_start_s,
        "reference_end_s": reference_end_s,
    })
    continuity = type(continuity).model_validate(continuity.model_dump())
    if continuity_equivalent(continuity, cur_cont):
        return False
    shot.spec = apply_continuity_boundary_to_spec(spec, continuity).model_dump(mode="json")
    add_audit(db, actor, "SHOT_CONTINUITY_SET", "shot", shot.id,
              {"mode": mode.value, "reference_start_s": reference_start_s, "reference_end_s": reference_end_s},
              project_id=shot.project_id)
    return True


def job_fingerprint(request: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(request).encode("utf-8")).hexdigest()


def adopt_project_asset_to_shots(
    db: Session,
    settings: Any,
    *,
    project_id: str,
    idempotency_key: str,
    shot_ids: list[str],
    project_asset_id: str | None = None,
    library_version_id: str | None = None,
    role: str | None = None,
    entity_id: str | None = None,
    allow_revise_frozen: bool = True,
    expected_shot_revisions: dict[str, int] | None = None,
    confirmed: bool = True,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Adopt a project Asset (or library version) into explicit shots (D12 swap)."""
    from shine.api_asset_center import AdoptionRequest, adopt_into_shots

    revs = dict(expected_shot_revisions or {})
    for sid in shot_ids:
        if sid not in revs:
            shot = db.get(Shot, sid)
            if shot is None or shot.project_id != project_id:
                raise HTTPException(404, {"code": "SHOT_NOT_FOUND", "shot_id": sid})
            revs[sid] = shot.revision
    body = AdoptionRequest(
        project_id=project_id,
        library_version_id=library_version_id,
        project_asset_id=project_asset_id,
        shot_ids=shot_ids,
        role=role,
        entity_id=entity_id,
        expected_shot_revisions=revs,
        idempotency_key=idempotency_key,
        confirmed=confirmed,
        allow_revise_frozen=allow_revise_frozen,
    )
    return adopt_into_shots(body, actor, settings, db)


def queue_asset_center_image_jobs(
    db: Session,
    settings: Any,
    *,
    idempotency_key: str,
    mode: str,
    prompt: str = "",
    negative_prompt: str = "",
    category: str = "other",
    project_id: str | None = None,
    title: str = "",
    character_sheet: bool = False,
    character_sheet_note: str = "",
    style_preset: str | None = None,
    style_loras: list[dict[str, Any]] | None = None,
    candidate_count: int = 1,
    seed: int | None = None,
    references: list[dict[str, Any]] | None = None,
    output: dict[str, Any] | None = None,
    target_asset_id: str | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Queue asset-center image generation via the single `_queue_image_jobs` executor."""
    from shine.api_asset_center import ImageJobRequest, _queue_image_jobs

    req = ImageJobRequest(
        idempotency_key=idempotency_key,
        title=title,
        mode=mode,
        prompt=prompt,
        negative_prompt=negative_prompt,
        references=references or [],
        output=output or {"width": 1024, "height": 1024},
        seed=seed,
        candidate_count=candidate_count,
        category=category,
        project_id=project_id,
        target_asset_id=target_asset_id,
        character_sheet=character_sheet,
        character_sheet_note=character_sheet_note,
        style_preset=style_preset,
        style_loras=style_loras,
    )
    return _queue_image_jobs(req, settings, db)


def queue_asset_center_character_sheet(
    db: Session,
    settings: Any,
    *,
    idempotency_key: str,
    references: list[dict[str, Any]],
    character_sheet_note: str = "",
    category: str = "character",
    project_id: str | None = None,
    title: str = "",
    seed: int | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Queue a 16:9 three-view character sheet generation via asset center."""
    return queue_asset_center_image_jobs(
        db,
        settings,
        idempotency_key=idempotency_key,
        mode="I2I",
        prompt="",
        category=category,
        project_id=project_id,
        title=title,
        character_sheet=True,
        character_sheet_note=character_sheet_note,
        references=references,
        seed=seed,
        actor=actor,
    )


def promote_asset_center_version(
    db: Session,
    settings: Any,
    *,
    version_id: str,
    evidence: str = "copilot_confirmed",
    actor: str = "local-user",
) -> dict[str, Any]:
    """Promote an asset-center LibraryVersion through the original promotion executor."""
    from shine.api_asset_center import LibraryVersion, PromoteVersion, promote_version
    from shine.asset_center import service as ac_service

    row = db.get(LibraryVersion, version_id)
    if row is None:
        raise HTTPException(404, {"code": "LIBRARY_VERSION_NOT_FOUND", "message": "素材版本不存在"})
    if row.status != "READY_FOR_REVIEW" or row.is_mock:
        raise HTTPException(
            409, {"code": "LIBRARY_VERSION_NOT_REVIEWABLE", "message": "技术审核未通过或结果来自模拟执行"}
        )
    ac_service.require_version_rights(db, row)
    issued = ac_service.issue_grant(db, actor, "library_promote", row)
    body = PromoteVersion(grant_id=issued["grant_id"], snapshot=issued["snapshot"], evidence=evidence)
    return promote_version(version_id, body, actor, settings, db)


def assign_asset_center_version(
    db: Session,
    settings: Any,
    *,
    project_id: str,
    library_version_id: str,
    role: str,
    idempotency_key: str,
    entity_id: str | None = None,
    usage_scope: str = "local",
    actor: str = "local-user",
) -> dict[str, Any]:
    """Assign a promoted LibraryVersion into a project via the asset-center executor."""
    from shine.api_asset_center import Assignment, assign_library_version

    body = Assignment(
        project_id=project_id,
        library_version_id=library_version_id,
        role=role,
        entity_id=entity_id,
        usage_scope=usage_scope,
        idempotency_key=idempotency_key,
        confirmed=True,
    )
    return assign_library_version(body, actor, settings, db)


def rerender_shot_segment(
    db: Session,
    settings: Any,
    *,
    project_id: str,
    shot_id: str,
    source_job_id: str,
    expected_shot_revision: int | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Re-render one shot segment via the exact generation-segment executor."""
    from shine.api_segments import SegmentAction, regenerate

    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    revision = expected_shot_revision if expected_shot_revision is not None else shot.revision

    class _MinimalRequest:
        class app:
            class state:
                pass

    req = _MinimalRequest()
    req.app.state.settings = settings
    body = SegmentAction(source_job_id=source_job_id, expected_shot_revision=revision)
    if db.in_transaction():
        db.commit()
    return regenerate(project_id, shot_id, body, actor, req, db)


def assemble_series_delivery(
    db: Session,
    *,
    project_id: str,
    series_id: str,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Assemble final delivery for a completed series via the delivery executor."""
    from shine.api_delivery import assemble_completed_series

    return assemble_completed_series(project_id, series_id, actor, db)
