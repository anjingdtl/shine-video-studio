"""Build, inspect, confirm and invalidate the immutable director package.

The package is a *snapshot of identities*, never a copy of the assets: it stores
ids, revisions and hashes of objects that already exist under their own
governance.  It cannot approve an asset, freeze a style or apply a professional
proposal — those are user actions and stay outside this module.
"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.director.basis import (
    current_script_basis,
    plan_basis_blockers,
)
from shine.director.basis import (
    outline_for_document as _outline_for_document,
)
from shine.director.contracts import (
    EpisodePlanPayload,
    PackagePolicyContract,
    continuity_mode,
    digest_of,
    planned_seconds,
    scope_digest,
    shot_order,
    validate_episode_coverage,
)
from shine.director.models import (
    DirectorEpisodePlan,
    DirectorPackageEpisode,
    DirectorPackageVersion,
)
from shine.models import (
    AgentArtifact,
    Asset,
    Project,
    Shot,
    StyleVersion,
    WorkflowProfile,
    utcnow,
)
from shine.schemas import GenerationMode, ShotSpec

PACKAGE_SCHEMA_VERSION = "1.0"
SHOT_GENERATION_ROUTE_SCHEMA_VERSION = "1"
DEFAULT_POLICY: dict[str, Any] = {
    "auto_repair": True,
    "max_repairs_per_shot": 2,
    "batch_shot_limit": 6,
    "split_continuity": True,
    "stop_on_blocker": False,
    "deliver_partial_episode": False,
}
"""The default execution policy a package freezes.

Values are recorded, not guessed at run time: a run executes the policy it
started with even if the project default changes later.
"""


def _style_snapshot(db: Session, project: Project) -> dict[str, Any] | None:
    from shine.director_styles.service import binding_summary

    if not project.frozen_style_version_id:
        return None
    style = db.get(StyleVersion, project.frozen_style_version_id)
    if style is None or style.project_id != project.id:
        return None
    return {
        "style_version_id": style.id,
        "version": style.version,
        "sha256": style.sha256,
        "director_style": binding_summary(style.director_style_binding),
    }


def _script_ref(db: Session, project: Project) -> dict[str, Any]:
    """The confirmed script identity, when the project has one.

    A project may legitimately have no imported document (ideas entered directly
    in the storyboard).  The package records ``None`` rather than inventing a
    script version.

    The outline is resolved *through* the current basis document, never by
    recency alone: an outline built from an older script must not be attached
    to a newer upload.
    """
    basis = current_script_basis(db, project)
    document = basis["document"]
    outline = _outline_for_document(db, project.id, document) if document is not None else None
    return {
        "document_id": document.id if document else None,
        "document_sha256": document.sha256 if document else None,
        "outline_artifact_id": outline.id if outline else None,
        "outline_sha256": outline.sha256 if outline else None,
        "outline_confirmed": bool(outline and outline.approved_at),
        "basis_explicit": basis["explicit"],
    }


def _binding_ref(db: Session, project_id: str) -> dict[str, Any] | None:
    from shine.comfyops.preproduction import current_plan

    plan = current_plan(db, project_id)
    if plan is None:
        return None
    return {"plan_id": plan.id, "status": plan.status, "sha256": plan.sha256}


def _shot_manifest(
    db: Session,
    shot: Shot,
    *,
    generation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = ShotSpec.model_validate(shot.spec)
    bindings = []
    for link in sorted(shot.bindings, key=lambda row: row.ordinal):
        asset = db.get(Asset, link.asset_id)
        bindings.append(
            {
                "asset_id": link.asset_id,
                "use_as": link.use_as,
                "role": link.role,
                "frame_role": link.frame_role,
                "ordinal": link.ordinal,
                "sha256": asset.sha256 if asset else None,
                "approved": bool(asset and asset.approved),
                "locked": bool(asset and asset.locked),
                "is_master": bool(asset and asset.approved and asset.locked),
            }
        )
    payload: dict[str, Any] = {
        "shot_id": shot.id,
        "revision": shot.revision,
        "name": shot.name,
        "spec_sha256": digest_of(shot.spec),
        "duration_target_s": spec.duration_target_s,
        "style_version_id": spec.style_version_id,
        "director_style_resolution_sha256": spec.director_style_resolution_sha256,
        "director_style_technique_ids": spec.director_style_technique_ids,
        "continuity_mode": continuity_mode(shot),
        "characters": list(spec.characters),
        "dialogue_line_count": len(spec.dialogue),
        "bindings": bindings,
    }
    if generation is not None:
        payload["generation"] = generation
    return payload


def _build_shot_generation_snapshot(
    db: Session,
    shot: Shot,
    *,
    ep_shot_ids: list[str],
    base_strategy: Any | None,
    binding_generation_mode: str | None,
    fl2va_ready: bool,
    asset_root: Any | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    """Freeze one shot's authoritative generation mode and projected effective strategy.

    Calls the project's single mode router (``resolve_shot_generation_mode``)
    and single strategy projector (``project_strategy_for_shot_mode``) using
    the exact reference manifest and continuity dependency facts of this shot.
    Never fabricates predecessor media bytes during package build.
    """
    from shine.asset_identity import shot_visible_characters
    from shine.comfyops.loras import has_specialized_motion_lora_intent, project_h3_motion_loras
    from shine.director.contracts import shot_continuity_dependency_ids
    from shine.h3.mode_policy import ModePolicyError, ModeResolution, resolve_shot_generation_mode
    from shine.schemas import ShotBindingInput
    from shine.services import (
        SceneAnglePlateError,
        build_reference_manifest,
        extract_shot_mode_inputs,
        order_bindings_for_cast,
        reference_manifest_identity_sha256,
    )
    from shine.strategy import project_strategy_for_shot_mode

    spec = ShotSpec.model_validate(shot.spec)
    assets: dict[str, Asset] = {}
    bindings: list[ShotBindingInput] = []
    for link in sorted(shot.bindings, key=lambda row: row.ordinal):
        asset = db.get(Asset, link.asset_id)
        if asset is None:
            continue
        assets[asset.id] = asset
        bindings.append(ShotBindingInput(
            asset_id=asset.id,
            use_as=link.use_as,
            role=link.role,
            frame_role=link.frame_role,
            ordinal=link.ordinal,
        ))
    ordered = order_bindings_for_cast(bindings, shot_visible_characters(spec), assets)
    reference_manifest = []
    try:
        reference_manifest = build_reference_manifest(
            ordered, assets, shot_spec=spec, asset_root=asset_root,
        )
    except SceneAnglePlateError:
        reference_manifest = []

    dep_ids: list[str] = []
    prev_shot_id_override: str | None = None
    has_continuity_override: bool | None = None
    if spec.continuity.mode.value != "cut":
        dep_ids = [
            dep for dep in shot_continuity_dependency_ids(shot, ep_shot_ids, db=db) if dep
        ]
        if spec.continuity.mode.value in {"last_frame", "hard_frame_anchor"}:
            prev_shot_id_override = spec.continuity.previous_shot_id or (dep_ids[-1] if dep_ids else None)
            has_continuity_override = bool(
                dep_ids or spec.continuity.previous_job_id or spec.continuity.previous_shot_id
            )

    mode_inputs = extract_shot_mode_inputs(
        db,
        shot,
        spec,
        reference_manifest,
        previous_shot_id_override=prev_shot_id_override,
        has_continuity_source_override=has_continuity_override,
        ordered_shot_ids=ep_shot_ids,
    )
    explicit_mode = (
        spec.generation_mode_override
        or binding_generation_mode
        or (
            base_strategy.generation_mode
            if base_strategy is not None and base_strategy.generation_mode != "Ref2VA"
            else None
        )
    )
    try:
        mode_resolution = resolve_shot_generation_mode(
            explicit_mode=explicit_mode,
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
        mode_resolution = ModeResolution(
            mode=GenerationMode.REF2VA,
            source="explicit" if explicit_mode else "auto",
            reason_code="PROJECT_REQUIRES_REF2VA",
            reason=str(exc),
            blocked_code=exc.code,
            blocked_message=str(exc),
        )

    projection = None
    if base_strategy is not None and mode_resolution.mode.value in {"Ref2VA", "I2VA", "L2VA", "FL2VA"}:
        projection = project_strategy_for_shot_mode(
            base_strategy,
            mode_resolution.mode.value,  # type: ignore[arg-type]
            has_motion_lora_intent=has_specialized_motion_lora_intent(
                spec.camera, explicit_preset=spec.motion_lora_preset,
            ),
        )

    from shine.foundation.h3 import resolve_ref2va_first_frame_guide_slot

    snap_guide_slot = (
        resolve_ref2va_first_frame_guide_slot(
            reference_manifest,
            spec.continuity.mode.value,
            generation_mode=mode_resolution.mode.value,
            holds_tail=bool(mode_resolution.holds_tail_latent),
        )
        if mode_resolution.mode.value == "Ref2VA" else None
    )
    return {
        "route_schema_version": SHOT_GENERATION_ROUTE_SCHEMA_VERSION,
        "mode": mode_resolution.mode.value,
        **({"first_frame_guide_slot": snap_guide_slot} if snap_guide_slot is not None else {}),
        "mode_resolution": mode_resolution.to_dict(),
        "effective_strategy": (
            projection.effective_strategy.model_dump(mode="json") if projection is not None else None
        ),
        "effective_strategy_sha256": (
            projection.effective_strategy_sha256 if projection is not None else None
        ),
        "variant_id": projection.variant_id if projection is not None else None,
        "accelerator_id": projection.accelerator_id if projection is not None else None,
        "excluded_features": (
            [dict(item) for item in projection.excluded_features] if projection is not None else []
        ),
        "warnings": list(projection.warnings) if projection is not None else [],
        "motion_lora_resolution": project_h3_motion_loras(
            spec.camera, explicit_preset=spec.motion_lora_preset,
            generation_mode=mode_resolution.mode.value,
            variant_id=projection.variant_id if projection is not None else "h3-ref2va-int8-convrot",
            style_loras=projection.effective_strategy.style_lora_specs() if projection else (),
            db=db, settings=settings,
        ),
        "reference_manifest_sha256": reference_manifest_identity_sha256(reference_manifest),
        "continuity_source_shot_ids": dep_ids,
        "next_first_frame_job_id": (
            mode_inputs.get("next_first_frame_job_id") if mode_resolution.uses_continuity_last_frame else None
        ),
    }


def package_has_frozen_shot_generations(package: DirectorPackageVersion) -> bool:
    """Return True when this package was built with the per-shot generation contract."""
    manifest = package.manifest or {}
    return str(manifest.get("shot_generation_schema_version") or "") == SHOT_GENERATION_ROUTE_SCHEMA_VERSION


def frozen_package_tail_source_ids(
    db: Session, package: DirectorPackageVersion,
) -> frozenset[str] | None:
    """The source takes the confirmed package already says a later shot will hold.

    Keep this a projection of the frozen dependency, not a second read of
    the editable shot plan. In particular a pin may omit its source ID if
    the confirmed episode order already resolved it. None means legacy.
    """
    if not package_has_frozen_shot_generations(package):
        return None
    sources: set[str] = set()
    for episode in package_episodes(db, package.id):
        for entry in episode_manifest(episode).get("shots", []):
            generation = entry.get("generation") or {}
            if (generation.get("mode_resolution") or {}).get("holds_tail_latent"):
                sources.update(shot_id for shot_id in generation.get("continuity_source_shot_ids", []) if shot_id)
    return frozenset(sources)


def frozen_shot_generation_for_package(
    db: Session,
    package: DirectorPackageVersion,
    shot_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Single accessor returning ``(generation_snapshot, is_legacy_package)`` for one shot."""
    is_legacy = not package_has_frozen_shot_generations(package)
    for ep in package_episodes(db, package.id):
        ep_manifest = episode_manifest(ep)
        for entry in ep_manifest.get("shots", []):
            if entry.get("shot_id") == shot_id:
                gen = entry.get("generation")
                if isinstance(gen, dict):
                    return gen, False
                return None, is_legacy
    return None, is_legacy


def frozen_package_for_series(
    db: Session, series_id: str,
) -> tuple[DirectorPackageVersion | None, str | None]:
    """The existing Batch -> Run -> Package link; unattached series have no package."""
    from shine.production.models import ProductionRun, ProductionRunBatch

    batch = db.scalar(select(ProductionRunBatch).where(ProductionRunBatch.series_id == series_id))
    run = db.get(ProductionRun, batch.run_id) if batch is not None else None
    if run is None:
        return None, None
    return db.get(DirectorPackageVersion, run.package_id), run.package_id


def frozen_shot_generation_for_series(
    db: Session,
    series_id: str,
    shot_id: str,
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Return (generation snapshot, is legacy or standalone, package id)."""
    package, package_id = frozen_package_for_series(db, series_id)
    if package is None:
        return None, package_id is None, package_id
    gen, is_legacy = frozen_shot_generation_for_package(db, package, shot_id)
    return gen, is_legacy, package.id


def latest_confirmed_plan(db: Session, project_id: str) -> DirectorEpisodePlan | None:
    return db.scalars(
        select(DirectorEpisodePlan)
        .where(DirectorEpisodePlan.project_id == project_id, DirectorEpisodePlan.status == "CONFIRMED")
        .order_by(DirectorEpisodePlan.version.desc())
    ).first()


def validate_policy(policy: dict[str, Any] | None) -> PackagePolicyContract:
    """Validate a package policy at the boundary where it enters a freeze.

    An immutable package must not be able to freeze a policy it can never
    execute: unknown keys, wrong types and out-of-range values are refused
    here with a readable reason, not discovered by the Worker mid-run.
    """
    from pydantic import ValidationError

    try:
        return PackagePolicyContract.model_validate(policy or {})
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ()))
            problems.append(f"{location or 'policy'}: {error.get('msg', 'invalid')}")
        raise HTTPException(422, {
            "code": "DIRECTOR_PACKAGE_POLICY_INVALID",
            "problems": problems[:20],
        }) from exc


def latest_package(db: Session, project_id: str) -> DirectorPackageVersion | None:
    return db.scalars(
        select(DirectorPackageVersion)
        .where(DirectorPackageVersion.project_id == project_id)
        .order_by(DirectorPackageVersion.revision.desc())
    ).first()



def build_package(
    db: Session,
    project: Project,
    *,
    workflow_profile_id: str | None = None,
    plan: DirectorEpisodePlan | None = None,
    scope_shot_ids: list[str] | None = None,
    episode_ids: list[str] | None = None,
    generation_mode: str | None = None,
    output: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    creative_lineage: dict[str, Any] | None = None,
    created_by: str = "user",
    settings=None,
    strategy: dict[str, Any] | None = None,
    provider: str = "comfyui",
) -> DirectorPackageVersion:
    """Snapshot the current confirmed project state into a new package revision.

    An incomplete package is still built so the person can see what is missing.
    The package reads the shot bindings the material confirmation flow already
    wrote; it never re-derives or auto-fills cast slots at packaging time, so a
    master the person swapped (A→B) is not silently re-added by a second chain.

    ``episode_ids`` scopes the package to a subset of the plan's episodes
    (streamline plan §9): a project whose second episode is still being fixed
    may package and shoot its finished first episode.  Every *selected*
    episode must be fully materialised; unselected episodes and their shots
    are simply not part of this package's frozen scope.

    ``creative_lineage`` is the four-stage pipeline's contract: when supplied,
    the package pins the exact scene scripts, blueprint and episode contracts
    it was built from, so a later upstream edit is detected by
    :func:`package_readiness` before a run starts or a batch is dispatched.
    """
    plan = plan or latest_confirmed_plan(db, project.id)
    if plan is None:
        raise HTTPException(409, "DIRECTOR_EPISODE_PLAN_NOT_CONFIRMED")

    shots = list(db.scalars(select(Shot).where(Shot.project_id == project.id)))
    if not shots:
        raise HTTPException(422, "DIRECTOR_PACKAGE_REQUIRES_SHOTS")
    by_id = {shot.id: shot for shot in shots}
    # A volume-scoped build validates coverage against the scope it was
    # handed, never against the whole project's shots.
    coverage_scope = list(scope_shot_ids or by_id.keys())
    plan_payload = EpisodePlanPayload.model_validate(plan.payload)
    basis_problems = plan_basis_blockers(db, project, plan_payload)
    if basis_problems:
        raise HTTPException(409, {
            "code": basis_problems[0]["code"],
            "message": basis_problems[0]["message"],
            "blockers": basis_problems,
        })
    selected_episodes = plan_payload.episodes
    if episode_ids is not None:
        known = {episode.episode_id for episode in plan_payload.episodes}
        unknown = [episode_id for episode_id in episode_ids if episode_id not in known]
        if unknown:
            raise HTTPException(409, {"code": "PACKAGE_EPISODE_NOT_IN_PLAN",
                                      "message": "指定的集不在当前分集方案里", "unknown": unknown})
        selected_episodes = [e for e in plan_payload.episodes if e.episode_id in set(episode_ids)]
        if not selected_episodes:
            raise HTTPException(422, "PACKAGE_EPISODE_SCOPE_EMPTY")
    if plan_payload.mode == "sections":
        # A script-first plan names its scope by sections; it may only be
        # packaged once every *selected* episode was materialised into the
        # shots its sections really produced.  Shots outside the scope are not
        # part of this production, so only unknown or missing plan shots are
        # refused.
        unmaterialized = [e.episode_id for e in selected_episodes if not e.shot_ids]
        if unmaterialized:
            raise HTTPException(409, {
                "code": "EPISODE_PLAN_NOT_MATERIALIZED",
                "message": "所选范围内这些集还没有全部拆成镜头："
                           + "、".join(unmaterialized[:10]),
                "episodes": unmaterialized,
            })
        scoped_order = [shot_id for e in selected_episodes for shot_id in e.shot_ids]
        unknown = [shot_id for shot_id in scoped_order if shot_id not in by_id]
        problems = (["PLAN_REFERENCES_UNKNOWN_SHOTS:" + ",".join(unknown)[:400]] if unknown else [])
    else:
        problems = validate_episode_coverage(plan_payload, coverage_scope)
    if problems:
        raise HTTPException(409, {"code": "DIRECTOR_EPISODE_PLAN_STALE", "problems": problems})

    provider_norm = (provider or "comfyui").strip().lower()
    if provider_norm not in {"comfyui", "tela"}:
        raise HTTPException(422, {"code": "INVALID_RENDER_PROVIDER", "message": f"不支持的执行后端：{provider}"})
    if provider_norm == "tela" and strategy is None:
        raise HTTPException(409, {
            "code": "STRATEGY_BLOCKED",
            "message": "Tela 后端只接受动态 Ref2VA 配方，不执行 ComfyUI 静态工作流方案。",
        })

    frozen_tela_runtime = None
    if provider_norm == "tela" and settings is not None:
        from shine.tela.binding import preferred_frozen_h3_runtime, tela_machine_readiness

        frozen_tela_runtime = preferred_frozen_h3_runtime(tela_machine_readiness(db, settings))
    profile = None
    strategy_contract = None
    if strategy is not None:
        # The dynamic per-shot round: the package freezes the user's strategy
        # template (variant / accelerator / second pass / upscale) plus each
        # shot's projected effective strategy; every shot compiles its own graph.
        from shine.strategy import GenerationStrategy

        if workflow_profile_id:
            raise HTTPException(422, {
                "code": "STRATEGY_PROFILE_EXCLUSIVE",
                "message": "生产策略与静态生成方案不能同时冻结。",
            })
        try:
            strategy_contract = GenerationStrategy.model_validate(strategy)
        except ValueError as exc:
            raise HTTPException(422, detail={
                "code": "STRATEGY_INVALID",
                "message": "生产策略合同不合法。",
                "details": str(exc)[:500],
            }) from exc
    else:
        if not workflow_profile_id:
            raise HTTPException(404, "WORKFLOW_PROFILE_NOT_FOUND")
        profile = db.get(WorkflowProfile, workflow_profile_id)
        if profile is None or (profile.project_id not in (None, project.id)):
            raise HTTPException(404, "WORKFLOW_PROFILE_NOT_FOUND")

        # A candidate variant may only be packaged when this project really owns
        # it and this machine really checked it.  The package pins exactly one
        # identity, so a profile that cannot run here never reaches a package and
        # can never be silently replaced by the INT8 baseline.
        from shine.comfyops.profile_gate import profile_blockers, size_blockers

        # The package promises what the run will really do, so it reads the same
        # facts: the live machine (when the caller can provide it) and the output
        # size this package freezes.  A size the profile cannot map is refused
        # here, at the same boundary that names it later, instead of confirming a
        # package that the first batch dispatch would refuse (J09).
        gate_blockers = profile_blockers(
            db, settings, project.id, profile,
            require_runtime=settings is not None,
        )
        gate_blockers.extend(size_blockers(profile, output))
        if gate_blockers:
            first = gate_blockers[0]
            raise HTTPException(422 if first["code"] == "WORKFLOW_SIZE_NOT_MAPPED" else 409, {
                "code": first["code"],
                "message": first["message"],
                "blockers": gate_blockers,
                "details": {
                    "missing_parameters": first.get("missing_parameters") or [],
                    "mapped_parameters": first.get("mapped_parameters") or [],
                } if first["code"] == "WORKFLOW_SIZE_NOT_MAPPED" else None,
            })

    style = _style_snapshot(db, project)
    resolved_policy = {**DEFAULT_POLICY, **validate_policy(policy).model_dump(mode="json")}

    revision = (db.scalars(
        select(DirectorPackageVersion.revision)
        .where(DirectorPackageVersion.project_id == project.id)
        .order_by(DirectorPackageVersion.revision.desc())
        .limit(1)
    ).first() or 0) + 1

    # Read local FL2VA availability once for the entire package build so every
    # shot in this package revision is routed under one consistent snapshot.
    fl2va_ready = False
    if strategy_contract is not None:
        from shine.comfyops.setup_summary import fl2va_machine_readiness

        try:
            fl2va_ready = bool(
                fl2va_machine_readiness(
                    db,
                    settings,
                    accelerator_id=strategy_contract.effective_fl2va_accelerator_id(),
                ).get("available")
            )
        except Exception:  # noqa: BLE001 - unreadable optional setup stays False
            fl2va_ready = False

    from shine.media.output_layout import configured_output_root
    from shine.media.output_layout import output_root as _resolve_output_root

    pkg_asset_root = (
        _resolve_output_root(db, settings)
        if settings is not None
        else configured_output_root(db, None)
    )
    effective_binding_mode = (
        generation_mode
        if strategy_contract is None
        else (generation_mode if generation_mode and generation_mode != "Ref2VA" else None)
    )

    episodes: list[dict[str, Any]] = []
    for planned in selected_episodes:
        ep_shot_ids = list(planned.shot_ids)
        manifest_shots = []
        for shot_id in ep_shot_ids:
            shot_row = by_id[shot_id]
            gen_snapshot = (
                _build_shot_generation_snapshot(
                    db,
                    shot_row,
                    ep_shot_ids=ep_shot_ids,
                    base_strategy=strategy_contract,
                    binding_generation_mode=effective_binding_mode,
                    fl2va_ready=fl2va_ready,
                    asset_root=pkg_asset_root,
                    settings=settings,
                )
                if strategy_contract is not None
                else None
            )
            manifest_shots.append(_shot_manifest(db, shot_row, generation=gen_snapshot))
        episode_entry: dict[str, Any] = {
            "episode_id": planned.episode_id,
            "position": planned.order,
            "title": planned.title,
            "planned_seconds": planned.planned_seconds,
            "boundary_note": planned.boundary_note,
            "shots": manifest_shots,
        }
        if planned.section_ids:
            # The script range this episode covers: source section -> episode
            # -> shots, so coverage can be audited back to the original text.
            episode_entry["section_ids"] = list(planned.section_ids)
        if planned.episode_script_id:
            # Which confirmed contract produced this episode.  A delivery
            # whose episodes carry no contract was cut by the server, not
            # confirmed by the person, and the manifest has to say so.
            episode_entry["episode_script_id"] = planned.episode_script_id
            episode_entry["episode_script_sha256"] = planned.episode_script_sha256
        episodes.append(episode_entry)

    # Validate each projected effective strategy AFTER per-shot mode resolution.
    # Explicit per-shot mode_resolution.blocked_code (e.g. user forced I2VA/FL2VA
    # while local FL2VA is missing) is kept in the DRAFT package so package_readiness
    # reports the exact per-shot blocker; template/target-variant strategy blockers
    # (unaccepted candidate variant, unavailable upscale, incompatible style LoRA,
    # unavailable Ref2VA LMS) refuse here by name without silent substitution.
    if strategy_contract is not None:
        from shine.comfyops.loras import StyleLoraError, evaluate_style_lora_selection
        from shine.strategy import (
            GenerationStrategy,
            StyleLoraConfig,
            render_backend_blockers,
            strategy_blockers,
        )

        # Name both producer and consumer if the selected engine lacks true raw-tail continuity.
        continued_predecessor_ids: set[str] = set()
        if provider_norm == "tela":
            for episode in episodes:
                ep_shots = episode["shots"]
                for idx_s, s_entry in enumerate(ep_shots):
                    s_mode = str(s_entry.get("continuity_mode") or "cut")
                    if s_mode != "cut":
                        s_row = by_id.get(s_entry["shot_id"])
                        if s_row is not None:
                            s_spec = ShotSpec.model_validate(s_row.spec)
                            if s_spec.continuity.previous_shot_id:
                                continued_predecessor_ids.add(s_spec.continuity.previous_shot_id)
                            elif idx_s > 0:
                                continued_predecessor_ids.add(ep_shots[idx_s - 1]["shot_id"])

        normalized_base_loras: list[StyleLoraConfig] | None = None
        checked_shas: set[str] = set()
        tela_blockers: list[dict[str, Any]] = []
        for episode in episodes:
            for shot_entry in episode["shots"]:
                gen = shot_entry.get("generation") or {}
                mode_res = gen.get("mode_resolution") or {}
                if mode_res.get("blocked_code"):
                    continue
                raw_eff = gen.get("effective_strategy")
                if raw_eff is None:
                    continue
                eff_strategy = GenerationStrategy.model_validate(raw_eff)
                if provider_norm == "tela":
                    shot_mode_val = str(gen.get("mode") or eff_strategy.generation_mode or "Ref2VA")
                    cont_mode = str(shot_entry.get("continuity_mode") or "cut")
                    motion_list = ((gen.get("motion_lora_resolution") or {}).get("motion_loras") or [])
                    shot_label = str(shot_entry.get("name") or shot_entry.get("shot_id") or "")
                    shot_tela_blockers = render_backend_blockers(
                        "tela",
                        eff_strategy,
                        db,
                        settings,
                        shots_needing_continuity=[shot_label] if cont_mode != "cut" else None,
                        shots_needing_tail_save=(
                            [shot_label] if shot_entry.get("shot_id") in continued_predecessor_ids else None
                        ),
                        shots_non_ref2va=[shot_label] if shot_mode_val != "Ref2VA" else None,
                        shots_with_motion_loras=[shot_label] if motion_list else None,
                        frozen_tela_runtime=frozen_tela_runtime,
                    )
                    tela_blockers.extend(shot_tela_blockers)
                    continue
                if eff_strategy.style_loras:
                    try:
                        resolved_loras = evaluate_style_lora_selection(
                            db,
                            settings,
                            eff_strategy.style_loras,
                            variant_id=eff_strategy.model_variant_id,
                        )
                    except StyleLoraError as exc:
                        raise HTTPException(exc.http_status, {
                            "code": exc.code,
                            "message": exc.message,
                            "details": exc.details,
                            "shot_id": shot_entry.get("shot_id"),
                            "generation_mode": eff_strategy.generation_mode,
                        }) from exc
                    normalized = [StyleLoraConfig(**s.canonical_dict()) for s in resolved_loras]
                    eff_strategy = eff_strategy.model_copy(update={"style_loras": normalized})
                    gen["effective_strategy"] = eff_strategy.model_dump(mode="json")
                    gen["effective_strategy_sha256"] = eff_strategy.strategy_sha256()
                    if eff_strategy.generation_mode == "Ref2VA":
                        normalized_base_loras = normalized
                eff_sha = eff_strategy.strategy_sha256()
                if eff_sha not in checked_shas:
                    checked_shas.add(eff_sha)
                    blockers = strategy_blockers(eff_strategy, db, settings)
                    if blockers:
                        raise HTTPException(409, {
                            "code": "STRATEGY_BLOCKED",
                            "message": "所选生产策略在本机不可用，不会替换成其他方案。",
                            "blockers": blockers,
                            "shot_id": shot_entry.get("shot_id"),
                            "generation_mode": eff_strategy.generation_mode,
                        })
        if provider_norm == "tela" and tela_blockers:
            raise HTTPException(409, {
                "code": "STRATEGY_BLOCKED",
                "message": tela_blockers[0]["message"],
                "blockers": tela_blockers,
            })
        if normalized_base_loras is not None:
            strategy_contract = strategy_contract.model_copy(update={"style_loras": normalized_base_loras})

    if strategy_contract is not None:
        binding = {
            "workflow_profile_id": None,
            "strategy": strategy_contract.model_dump(mode="json"),
            "strategy_sha256": strategy_contract.strategy_sha256(),
            "mode": strategy_contract.generation_mode,
            "generation_mode": effective_binding_mode,
            "output": output or {},
            **({"provider": provider_norm} if provider_norm != "comfyui" else {}),
            **({"tela_runtime": frozen_tela_runtime} if frozen_tela_runtime is not None else {}),
        }
    else:
        binding = {
            "workflow_profile_id": profile.id,
            "mode": profile.mode,
            "graph_sha256": profile.graph_sha256,
            "checkpoint_id": profile.checkpoint_id,
            "model_identity": profile.model_identity or {},
            "parameter_map": profile.parameter_map or {},
            "media_transfers": profile.media_transfers or {},
            "generation_mode": generation_mode,
            "output": output or {},
            "validated_against": profile.validated_against or {},
        }

    root = {
        "schema_version": PACKAGE_SCHEMA_VERSION,
        **(
            {"shot_generation_schema_version": SHOT_GENERATION_ROUTE_SCHEMA_VERSION}
            if strategy_contract is not None
            else {}
        ),
        "project_id": project.id,
        "revision": revision,
        "episode_plan": {
            "plan_id": plan.id,
            "version": plan.version,
            "sha256": plan.sha256,
            "target_seconds": plan_payload.target_seconds,
            "tolerance_seconds": plan_payload.tolerance_seconds,
            # The plan's own source travels into the frozen manifest: a package
            # that names B's script and A's plan is detectable after the fact,
            # not only at the moment it was built.
            "source": plan_payload.source or {},
            # A scoped build names the episodes it froze; an all-episode build
            # leaves this absent so old manifests keep their exact shape.
            **({"selected_episode_ids": [e.episode_id for e in selected_episodes]}
               if episode_ids is not None else {}),
        },
        "script": _script_ref(db, project),
        "style": style,
        "binding": binding,
        "preproduction": _binding_ref(db, project.id),
        "policy": resolved_policy,
        "episodes": [
            {
                "episode_id": episode["episode_id"],
                "position": episode["position"],
                "title": episode["title"],
                "planned_seconds": episode["planned_seconds"],
                "shot_count": len(episode["shots"]),
                "manifest_sha256": digest_of(episode),
            }
            for episode in episodes
        ],
    }
    root["scope_digest"] = scope_digest(
        project.id, episodes, style=style, binding=binding, script=root["script"]
    )
    if creative_lineage is not None:
        # The pinned creative lineage is inside the hashed root, so the
        # manifest digest covers it like every other frozen identity.
        root["creative_lineage"] = creative_lineage

    package = DirectorPackageVersion(
        project_id=project.id,
        revision=revision,
        status="DRAFT",
        manifest=root,
        scope_digest=root["scope_digest"],
        manifest_sha256=digest_of(root),
        policy_hash=digest_of(resolved_policy),
        episode_count=len(episodes),
        shot_count=sum(len(episode["shots"]) for episode in episodes),
        episode_plan_id=plan.id,
        created_by=created_by,
    )
    db.add(package)
    db.flush()
    for episode in episodes:
        db.add(
            DirectorPackageEpisode(
                package_id=package.id,
                project_id=project.id,
                episode_id=episode["episode_id"],
                position=episode["position"],
                title=episode["title"],
                manifest=episode,
                manifest_sha256=digest_of(episode),
                shot_count=len(episode["shots"]),
                planned_seconds=episode["planned_seconds"],
            )
        )
    db.flush()
    return package


def _blocker(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **extra}


#: The parts of a workflow profile that decide what the renderer actually
#: receives.  ``validated_against`` and other declaration fields are excluded:
#: they describe how the profile was qualified, not what it executes.
EXECUTION_BINDING_FIELDS = (
    "mode",
    "graph_sha256",
    "checkpoint_id",
    "model_identity",
    "parameter_map",
    "media_transfers",
)


def _profile_execution_drift(pinned: dict[str, Any], profile: WorkflowProfile) -> list[str]:
    """Fields whose in-place edit invalidates the frozen execution promise."""
    changed: list[str] = []
    for field in EXECUTION_BINDING_FIELDS:
        current = getattr(profile, field, None)
        if field in {"model_identity", "parameter_map", "media_transfers"}:
            current = current or {}
        if pinned.get(field) != current:
            changed.append(field)
    return changed


def _compiled_shot_blockers(
    db: Session, project: Project, manifest: dict[str, Any], episodes: list[Any],
    policy_warnings: list[dict[str, Any]] | None = None,
    *,
    asset_root=None,
    dispatch_shot_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Re-run the one H3 compiler over every shot this package freezes.

    A package that says ``startable`` while the same shot, profile and mode is
    refused at job creation is a lie: the person waits for a run that cannot
    start.  The readiness check therefore executes the same compiler with the
    same profile constraints the worker will use, and names the shot, the mode
    and the missing slot before anything is queued.

    A dynamic continuity reference is *dependency waiting*, not a static
    impossibility: it can only be compiled once the real predecessor passed.
    """
    from shine.comfy.capabilities import continuity_capability, profile_metadata
    from shine.h3.compiler import H3PromptCompiler, PromptCompilationError
    from shine.h3.mode_policy import MODE_POLICY_MESSAGE, ModePolicyError, require_project_mode
    from shine.media.output_layout import configured_output_root
    from shine.schemas import ShotBindingInput, StyleBible
    from shine.services import (
        SceneAnglePlateError,
        build_reference_manifest,
        extract_shot_mode_inputs,
        order_bindings_for_cast,
        project_fl2va_manifest,
        reference_limit_message,
        reference_manifest_identity_sha256,
        validate_shot_reference_capacity,
    )
    from shine.strategy import GenerationStrategy, strategy_blockers

    effective_asset_root = asset_root if asset_root is not None else configured_output_root(db, None)
    expects_frozen_generations = (
        str(manifest.get("shot_generation_schema_version") or "") == SHOT_GENERATION_ROUTE_SCHEMA_VERSION
    )

    binding = manifest.get("binding") or {}
    profile = db.get(WorkflowProfile, binding.get("workflow_profile_id") or "")
    strategy_contract = None
    if binding.get("strategy") is not None:
        try:
            strategy_contract = GenerationStrategy.model_validate(binding["strategy"])
        except ValueError:
            return [_blocker("STRATEGY_CONTRACT_INVALID", "冻结的生产策略合同无法解析，请重新生成导演包")]
    if policy_warnings is None:
        policy_warnings = []
    pinned_style = manifest.get("style") or {}
    style_row = db.get(StyleVersion, pinned_style.get("style_version_id") or "")
    if (profile is None and strategy_contract is None) or style_row is None:
        return []
    try:
        bible = StyleBible.model_validate(style_row.snapshot)
    except Exception:
        return [_blocker("STYLE_SNAPSHOT_INVALID", "冻结风格的快照无法解析，请重新冻结风格")]

    mode_hint = None
    if binding.get("generation_mode"):
        try:
            mode_hint = GenerationMode(binding["generation_mode"])
        except ValueError:
            return [_blocker("PACKAGE_GENERATION_MODE_INVALID",
                             "导演包记录的生片模式无效", mode=binding["generation_mode"])]

    effective_mode = profile.mode if profile is not None else (
        strategy_contract.generation_mode if strategy_contract is not None else None)

    compiler = H3PromptCompiler()
    problems: list[dict[str, Any]] = []
    generations_by_shot = {
        str(entry.get("shot_id") or ""): entry.get("generation")
        for episode in episodes
        for entry in (episode.manifest or {}).get("shots", [])
        if isinstance(entry.get("generation"), dict)
    }
    for episode in episodes:
        entries = (episode.manifest or {}).get("shots", [])
        ep_shot_ids = [str(entry.get("shot_id") or "") for entry in entries]
        for index, entry in enumerate(entries):
            if dispatch_shot_ids is not None and ep_shot_ids[index] not in dispatch_shot_ids:
                continue
            shot = db.get(Shot, entry.get("shot_id") or "")
            if shot is None or shot.revision != entry.get("revision"):
                continue  # already reported as SHOT_MISSING / SHOT_REVISION_CHANGED
            try:
                spec = ShotSpec.model_validate(shot.spec)
            except Exception:
                continue

            # Read the frozen per-shot generation contract without ever re-running
            # automatic mode routing.
            frozen_gen = entry.get("generation") if isinstance(entry.get("generation"), dict) else None
            if expects_frozen_generations and strategy_contract is not None and frozen_gen is None:
                problems.append(_blocker(
                    "SHOT_GENERATION_CONTRACT_MISSING",
                    f"镜头「{shot.name}」缺少冻结的逐镜生成策略合同，请重新生成导演包",
                    shot_id=shot.id,
                ))
                continue

            shot_mode_hint = mode_hint
            if frozen_gen is None and shot_mode_hint is None and strategy_contract is not None:
                shot_mode_hint = GenerationMode(strategy_contract.generation_mode)
            shot_effective_strategy = strategy_contract
            shot_mode_resolution = (
                frozen_gen.get("mode_resolution")
                if isinstance(frozen_gen, dict) and isinstance(frozen_gen.get("mode_resolution"), dict)
                else None
            )
            if frozen_gen is not None:
                raw_frozen_mode = frozen_gen.get("mode")
                if raw_frozen_mode:
                    try:
                        shot_mode_hint = GenerationMode(str(raw_frozen_mode))
                    except ValueError:
                        problems.append(_blocker(
                            "SHOT_GENERATION_CONTRACT_INVALID",
                            f"镜头「{shot.name}」冻结的生片模式无效",
                            shot_id=shot.id,
                            mode=raw_frozen_mode,
                        ))
                        continue
                if shot_mode_resolution and shot_mode_resolution.get("blocked_code"):
                    problems.append(_blocker(
                        str(shot_mode_resolution["blocked_code"]),
                        str(
                            shot_mode_resolution.get("blocked_message")
                            or f"镜头「{shot.name}」冻结的生片模式不可用"
                        ),
                        shot_id=shot.id,
                        mode=shot_mode_hint.value if shot_mode_hint else None,
                        mode_resolution=shot_mode_resolution,
                    ))
                    continue
                if strategy_contract is not None:
                    raw_eff = frozen_gen.get("effective_strategy")
                    if raw_eff is None:
                        problems.append(_blocker(
                            "SHOT_GENERATION_CONTRACT_MISSING",
                            f"镜头「{shot.name}」缺少冻结的有效生产策略，请重新生成导演包",
                            shot_id=shot.id,
                        ))
                        continue
                    try:
                        shot_effective_strategy = GenerationStrategy.model_validate(raw_eff)
                    except ValueError:
                        problems.append(_blocker(
                            "SHOT_GENERATION_CONTRACT_INVALID",
                            f"镜头「{shot.name}」冻结的有效生产策略无法解析，请重新生成导演包",
                            shot_id=shot.id,
                        ))
                        continue
                    expected_eff_sha = frozen_gen.get("effective_strategy_sha256")
                    if expected_eff_sha and shot_effective_strategy.strategy_sha256() != expected_eff_sha:
                        problems.append(_blocker(
                            "SHOT_GENERATION_CONTRACT_TAMPERED",
                            f"镜头「{shot.name}」冻结的有效生产策略哈希不一致，拒绝执行",
                            shot_id=shot.id,
                        ))
                        continue
                    if shot_mode_hint is not None and shot_effective_strategy.generation_mode != shot_mode_hint.value:
                        problems.append(_blocker(
                            "SHOT_GENERATION_CONTRACT_INVALID",
                            f"镜头「{shot.name}」冻结模式与有效策略模式不一致",
                            shot_id=shot.id,
                        ))
                        continue
                    shot_strategy_gates = strategy_blockers(shot_effective_strategy, db)
                    if shot_strategy_gates:
                        first_gate = shot_strategy_gates[0]
                        problems.append(_blocker(
                            first_gate["code"],
                            first_gate.get("message")
                            or f"镜头「{shot.name}」冻结的生产策略在本机不可用，不会替换为其他权重",
                            shot_id=shot.id,
                            generation_mode=shot_effective_strategy.generation_mode,
                            blockers=shot_strategy_gates,
                        ))
                        continue

            if spec.continuity.mode.value != "cut":
                from shine.director.contracts import shot_continuity_dependency_ids

                dep_ids = shot_continuity_dependency_ids(shot, ep_shot_ids, db=db)
                if dep_ids or spec.continuity.mode.value != "same_scene_cut":
                    from shine.director.contracts import shot_holds_tail

                    if frozen_gen is not None and shot_holds_tail(spec):
                        frozen_resolution = (
                            frozen_gen.get("mode_resolution")
                            if isinstance(frozen_gen.get("mode_resolution"), dict) else {}
                        )
                        if (str(frozen_gen.get("mode") or "") != GenerationMode.REF2VA.value
                                or not frozen_resolution.get("holds_tail_latent")):
                            problems.append(_blocker(
                                "CONTINUITY_ROUTE_RETIRED",
                                f"镜头「{shot.name}」的导演包合同还是按旧的接拍方式（把上一镜末帧当首帧重画）"
                                "冻结的，该方式已被钉住续写取代，请重新生成导演包。",
                                shot_id=shot.id,
                            ))
                            continue
                        # A continuation holds the previous take's own tail.  A shot taken in a
                        # keyframe mode keeps none, so these two frozen contracts cannot both run.
                        source_shot_id = spec.continuity.previous_shot_id or (dep_ids[-1] if dep_ids else None)
                        source_mode = str((generations_by_shot.get(source_shot_id) or {}).get("mode") or "")
                        if source_mode in {"I2VA", "L2VA", "FL2VA"}:
                            source_shot = db.get(Shot, source_shot_id)
                            source_name = getattr(source_shot, "name", None) or source_shot_id
                            problems.append(_blocker(
                                "CONTINUITY_SOURCE_KEYFRAME_MODE",
                                f"镜头「{shot.name}」接拍自「{source_name}」，但「{source_name}」按 {source_mode}"
                                "（关键帧模式）拍摄，没有接拍所需的尾段潜变量。"
                                f"请把「{source_name}」改为 Ref2VA，或把「{shot.name}」改为硬切。",
                                shot_id=shot.id,
                                source_shot_id=source_shot_id,
                            ))
                            continue
                    is_fl2va_continuity = (
                        shot_mode_hint in {GenerationMode.I2VA, GenerationMode.L2VA, GenerationMode.FL2VA}
                    )
                    if not is_fl2va_continuity:
                        try:
                            validate_shot_reference_capacity(
                                db, shot, spec=spec, asset_root=effective_asset_root,
                                preceding_shot_id=(ep_shot_ids[index - 1] if index else None),
                            )
                        except PromptCompilationError as exc:
                            problems.append(_blocker(
                                exc.code,
                                f"镜头「{shot.name}」{reference_limit_message(exc, spec.continuity.mode)}"
                                "请减少这一镜的参考素材，或调整它的接拍方式，再确认拍摄方案。",
                                shot_id=shot.id, details=exc.details,
                            ))
                            continue
                        except SceneAnglePlateError as exc:
                            problems.append(_blocker(
                                exc.code, f"镜头「{shot.name}」{exc.message}", shot_id=shot.id, **exc.details,
                            ))
                            continue
                    known_ids = [dep_id for dep_id in dep_ids if dep_id]
                    problems.append(_blocker(
                        "CONTINUITY_DEPENDENCY_WAITING",
                        f"镜头「{shot.name}」等待前序成片，属于依赖等待，不是静态缺口",
                        shot_id=shot.id,
                        dependency_only=True,
                        continuity_mode=spec.continuity.mode.value,
                        **({"depends_on_shot_ids": known_ids} if known_ids else {}),
                    ))
                    continue
            assets: dict[str, Any] = {}
            bindings = []
            for link in entry.get("bindings", []):
                asset = db.get(Asset, link.get("asset_id") or "")
                if asset is None:
                    break
                assets[asset.id] = asset
                bindings.append(ShotBindingInput(
                    asset_id=asset.id,
                    use_as=link["use_as"],
                    role=link.get("role"),
                    frame_role=link.get("frame_role"),
                    ordinal=link.get("ordinal", 0),
                ))
            if len(assets) != len(entry.get("bindings", [])):
                continue  # ASSET_MISSING already reported
            from shine.asset_identity import shot_visible_characters
            from shine.director.prompt_revisions import resolve_manual_prompt
            from shine.services import scope_spec_characters_for_manifest

            ordered = order_bindings_for_cast(bindings, shot_visible_characters(spec), assets)
            try:
                reference_manifest = build_reference_manifest(
                    ordered, assets, shot_spec=spec, asset_root=effective_asset_root,
                )
            except SceneAnglePlateError as exc:
                problems.append(_blocker(
                    exc.code,
                    f"镜头「{shot.name}」{exc.message}",
                    shot_id=shot.id,
                    **exc.details,
                ))
                continue

            if frozen_gen is not None and frozen_gen.get("reference_manifest_sha256"):
                if reference_manifest_identity_sha256(reference_manifest) != frozen_gen["reference_manifest_sha256"]:
                    problems.append(_blocker(
                        "FROZEN_REFERENCE_MANIFEST_DRIFT",
                        f"镜头「{shot.name}」的参考清单与冻结生成合同不一致，请重新生成导演包",
                        shot_id=shot.id,
                    ))
                    continue

            is_fl2va_shot = shot_mode_hint in {GenerationMode.I2VA, GenerationMode.L2VA, GenerationMode.FL2VA}
            compile_manifest = reference_manifest
            if is_fl2va_shot and reference_manifest:
                mode_inputs = extract_shot_mode_inputs(
                    db, shot, spec, reference_manifest, ordered_shot_ids=ep_shot_ids
                )
                try:
                    compile_manifest = project_fl2va_manifest(
                        shot_mode_hint,
                        uses_continuity_first_frame=bool(
                            shot_mode_resolution and shot_mode_resolution.get("uses_continuity_first_frame")
                        ),
                        uses_continuity_last_frame=bool(
                            shot_mode_resolution and shot_mode_resolution.get("uses_continuity_last_frame")
                        ),
                        shot_id=shot.id,
                        pictures_in_manifest=mode_inputs["_pictures_in_manifest"],
                        scene_pics=mode_inputs["_scene_pics"],
                        first_pic=mode_inputs["_first_pic"],
                        last_pic=mode_inputs["_last_pic"],
                        cont_pic=mode_inputs["_cont_pic"],
                        next_cont_pic=mode_inputs["_next_cont_pic"],
                        allow_pending_continuity_last_frame=True,
                        next_first_frame_job_id=mode_inputs.get("next_first_frame_job_id"),
                    )
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "FL2VA_FRAME_SLOT_MISSING"}
                    problems.append(_blocker(
                        str(detail.get("code") or "FL2VA_FRAME_SLOT_MISSING"),
                        str(detail.get("message") or f"镜头「{shot.name}」缺少 FL2VA 关键帧槽位"),
                        shot_id=shot.id,
                        mode=shot_mode_hint.value,
                    ))
                    continue

            try:
                compile_spec = scope_spec_characters_for_manifest(spec, compile_manifest)
                compiled = compiler.compile(
                    spec=compile_spec, style=bible, manifest=compile_manifest,
                    project_language=project.language, mode_hint=shot_mode_hint,
                )
            except PromptCompilationError as exc:
                message = (
                    reference_limit_message(exc, spec.continuity.mode) + "请减少这一镜的参考素材，再确认拍摄方案。"
                    if exc.code == "H3_REFERENCE_LIMIT" else f"按当前生成方案无法执行：{exc}"
                )
                problems.append(_blocker(
                    exc.code,
                    f"镜头「{shot.name}」{message}",
                    shot_id=shot.id,
                    mode=shot_mode_hint.value if shot_mode_hint else effective_mode,
                    details=exc.details,
                ))
                continue
            # Enforce the single mode policy: no text-only T2VA / unintegrated L2VA;
            # Ref2VA primary + controlled I2VA / FL2VA with real reference media.
            try:
                require_project_mode(compiled.mode)
            except ModePolicyError:
                problems.append(_blocker(
                    "PROJECT_REQUIRES_REF2VA",
                    f"镜头「{shot.name}」没有可用的参考素材。{MODE_POLICY_MESSAGE}",
                    shot_id=shot.id,
                    inferred_mode=compiled.mode.value,
                    required_mode="Ref2VA",
                ))
                continue
            resolution = resolve_manual_prompt(
                db, shot, compiled=compiled, manifest=compile_manifest, spec=spec)
            compiled_mode = compiled.mode
            if resolution.status:
                policy_warnings.append({
                    "code": resolution.status,
                    "shot_id": shot.id,
                    "message": f"镜头「{shot.name}」的人工提示词暂时不生效，已改用编译器版本",
                })
            if shot_effective_strategy is not None:
                pkg_provider = str(binding.get("provider") or "comfyui")
                if pkg_provider == "tela":
                    from shine.strategy import render_backend_blockers

                    shot_mode_str = compiled_mode.value
                    motion_list = ((frozen_gen or {}).get("motion_lora_resolution") or {}).get("motion_loras", [])
                    shot_label = shot.name or shot.id
                    tela_gates = render_backend_blockers(
                        "tela",
                        shot_effective_strategy,
                        db,
                        None,
                        shots_needing_continuity=[shot_label] if spec.continuity.mode.value != "cut" else None,
                        shots_needing_tail_save=None,
                        shots_non_ref2va=[shot_label] if shot_mode_str != "Ref2VA" else None,
                        shots_with_motion_loras=[shot_label] if motion_list else None,
                        frozen_tela_runtime=binding.get("tela_runtime"),
                    )
                    for tb in tela_gates:
                        problems.append(_blocker(
                            tb["code"],
                            tb["message"],
                            shot_id=shot.id,
                            generation_mode=shot_mode_str,
                        ))
                    continue
                # Per-shot dynamic compilation check: compile using the shot's
                # actual frozen mode & effective strategy through unified compile_h3_graph.
                from shine.foundation.h3 import (
                    GraphCompileError,
                    H3ExecutionError,
                    compile_h3_graph,
                    decide_low_vram_attention,
                    low_vram_threshold_from_env,
                    render_reference_counts,
                )
                from shine.strategy import shot_reference_capability_blockers

                shot_mode_str = compiled_mode.value
                shot_is_fl2va = shot_mode_str in {"I2VA", "L2VA", "FL2VA"}
                counts = render_reference_counts(compile_manifest)
                ref_blockers = (
                    []
                    if shot_is_fl2va
                    else shot_reference_capability_blockers(
                        db,
                        None,
                        audio_count=counts["audio_count"],
                        video_count=counts["video_count"],
                    )
                )
                for ref_blocker in ref_blockers:
                    problems.append(_blocker(
                        ref_blocker["code"],
                        f"镜头「{shot.name}」{ref_blocker['message']}",
                        shot_id=shot.id,
                        capability=ref_blocker.get("capability"),
                        causes=ref_blocker.get("causes") or [],
                    ))
                if ref_blockers:
                    continue
                from shine.foundation.h3 import (
                    ref2va_guide_slot_blockers,
                    requested_guide_asset_ids,
                    resolve_ref2va_first_frame_guide_slot,
                )

                holds_tail_ro = bool(
                    ((frozen_gen or {}).get("mode_resolution") or {}).get("holds_tail_latent")
                )
                guide_blockers_ro = ref2va_guide_slot_blockers(
                    compile_manifest,
                    generation_mode=shot_mode_str,
                    holds_tail=holds_tail_ro,
                    accelerator_id=shot_effective_strategy.accelerator_id,
                    requested_guide_asset_ids=requested_guide_asset_ids(spec),
                )
                for gb in guide_blockers_ro:
                    problems.append(_blocker(
                        gb["code"],
                        f"镜头「{shot.name}」{gb['message']}",
                        shot_id=shot.id,
                        options=gb.get("options") or [],
                        slots=gb.get("slots") or [],
                    ))
                if guide_blockers_ro:
                    continue
                guide_slot_ro = (
                    None if shot_is_fl2va else resolve_ref2va_first_frame_guide_slot(
                        compile_manifest,
                        spec.continuity.mode.value,
                        generation_mode=shot_mode_str,
                        holds_tail=holds_tail_ro,
                    )
                )
                binding_output = binding.get("output") if isinstance(binding.get("output"), dict) else {}
                low_vram_decision = decide_low_vram_attention(
                    width=binding_output.get("width"),
                    height=binding_output.get("height"),
                    duration_s=binding_output.get("clip_seconds") or spec.duration_target_s,
                    guide_frame_count=(
                        counts["image_count"] if shot_is_fl2va else (1 if guide_slot_ro is not None else 0)
                    ),
                    threshold=low_vram_threshold_from_env(),
                    **counts,
                )
                try:
                    from shine.comfy.graph_compiler import MotionLoraSpec

                    compile_h3_graph(
                        generation_mode=shot_mode_str,
                        variant_id=shot_effective_strategy.model_variant_id,
                        accelerator_id=shot_effective_strategy.accelerator_id,
                        second_pass=None if shot_is_fl2va else shot_effective_strategy.second_pass_spec(),
                        first_frame_guide_slot=guide_slot_ro,
                        low_vram_attention=low_vram_decision.enabled,
                        low_vram_decision=low_vram_decision,
                        style_loras=shot_effective_strategy.style_lora_specs(),
                        motion_loras=tuple(
                            MotionLoraSpec(**item)
                            for item in ((frozen_gen or {}).get("motion_lora_resolution") or {}).get("motion_loras", [])
                        ),
                        **counts,
                    )
                except (GraphCompileError, H3ExecutionError) as exc:
                    problems.append(_blocker(
                        exc.code,
                        f"镜头「{shot.name}」按所选生产策略无法编译执行图：{exc.message}",
                        shot_id=shot.id,
                        generation_mode=shot_mode_str,
                        details=exc.details,
                    ))
                    continue
                continue  # dynamic shots carry no static profile constraints
            if profile.mode and compiled_mode.value.lower() != profile.mode.lower():
                problems.append(_blocker(
                    "H3_MODE_REFERENCE_MISMATCH",
                    f"镜头「{shot.name}」编译出 {compiled_mode.value}，生成方案登记的是 {profile.mode}",
                    shot_id=shot.id,
                    mode=profile.mode,
                    compiled_mode=compiled_mode.value,
                ))
                continue
            try:
                from shine.comfy.provider import validate_reference_slots

                validate_reference_slots(profile.parameter_map or {}, reference_manifest)
            except Exception as exc:  # ComfyPendingWorkflowMapping
                problems.append(_blocker(
                    "PENDING_WORKFLOW_MAPPING",
                    f"镜头「{shot.name}」的参考素材在工作流里没有落点",
                    shot_id=shot.id,
                    details=getattr(exc, "details", {}),
                ))
                continue
            capability = continuity_capability(spec.continuity.mode.value)
            if capability:
                capabilities = profile_metadata(
                    profile.graph, profile.mode, profile.parameter_map, profile.media_transfers
                )
                if capability not in capabilities["continuity_modes"]:
                    problems.append(_blocker(
                        "PENDING_HARD_CONTINUITY_TEST" if capability == "hard_frame_anchor"
                        else "PENDING_WORKFLOW_MAPPING",
                        f"镜头「{shot.name}」请求的连续性能力尚未在生成方案里验证",
                        shot_id=shot.id,
                        requested_continuity=capability,
                    ))
    return problems


def _execution_fingerprint(
    manifest: dict[str, Any], policy_hash: str, project_language: str, episodes: list[Any],
    drifting_fields: list[str] | None = None,
    shot_drift: list[str] | None = None,
    binding_drift: list[str] | None = None,
) -> str:
    """The complete execution identity a package freezes.

    It covers every field that can change what lands on disk: workflow graph,
    checkpoint, model, parameter map, media transfers, the chosen mode and
    output, the style, the pre-production manifest, the policy, the project
    language and every shot's own revision and reference set.
    """
    binding = manifest.get("binding") or {}
    shots = [
        {
            "shot_id": shot.get("shot_id"),
            "revision": shot.get("revision"),
            "spec_sha256": shot.get("spec_sha256"),
            "style_version_id": shot.get("style_version_id"),
            "bindings": [
                {
                    "asset_id": link.get("asset_id"),
                    "use_as": link.get("use_as"),
                    "role": link.get("role"),
                    "frame_role": link.get("frame_role"),
                    "ordinal": link.get("ordinal"),
                    "sha256": link.get("sha256"),
                }
                for link in shot.get("bindings", [])
            ],
            **(
                {
                    "generation": {
                        "mode": (shot.get("generation") or {}).get("mode"),
                        "effective_strategy_sha256": (shot.get("generation") or {}).get("effective_strategy_sha256"),
                        "reference_manifest_sha256": (shot.get("generation") or {}).get("reference_manifest_sha256"),
                    }
                }
                if isinstance(shot.get("generation"), dict)
                else {}
            ),
        }
        for episode in episodes
        for shot in (episode.manifest or {}).get("shots", [])
    ]
    return digest_of({
        "graph": binding.get("graph_sha256"),
        "checkpoint": binding.get("checkpoint_id"),
        "model": binding.get("model_identity") or {},
        "parameter_map": binding.get("parameter_map") or {},
        "media_transfers": binding.get("media_transfers") or {},
        "profile_mode": binding.get("mode"),
        "generation_mode": binding.get("generation_mode"),
        "strategy_sha256": binding.get("strategy_sha256"),
        **({"provider": binding["provider"]} if binding.get("provider") else {}),
        "output": binding.get("output") or {},
        "style": (manifest.get("style") or {}).get("sha256"),
        "director_style": (manifest.get("style") or {}).get("director_style"),
        "preproduction": (manifest.get("preproduction") or {}).get("sha256"),
        "policy": policy_hash,
        "project_language": project_language,
        "episodes": [
            {"episode_id": row.episode_id, "position": row.position, "manifest_sha256": row.manifest_sha256}
            for row in episodes
        ],
        "shots": shots,
        # Whether the live profile still matches what was frozen is part of the
        # execution identity the workbench compares: a silent drift must change
        # the number, not only a blocker list.
        "drifting_fields": sorted(drifting_fields or []),
        "shot_drift": sorted(shot_drift or []),
        "binding_drift": sorted(binding_drift or []),
    })


def package_readiness(db: Session, package: DirectorPackageVersion, *, asset_root=None,
                      dispatch_shot_ids: set[str] | None = None) -> dict[str, Any]:
    """Everything that must be true before this package may really be started.

    The checks are read-only and repeatable.  A missing dynamic last frame is a
    *declared dependency*, not a readiness failure: the final request is built
    from the real passed predecessor at submit time by the one compiler.
    """
    project = db.get(Project, package.project_id)
    blockers: list[dict[str, Any]] = []
    manifest = package.manifest or {}

    if project is None:
        blockers.append(_blocker("PROJECT_MISSING", "作品已不存在"))
    if package.stale:
        blockers.append(_blocker("PACKAGE_STALE", package.stale_reason or "导演包已失效"))
    if package.status == "DRAFT":
        blockers.append(_blocker("PACKAGE_NOT_CONFIRMED", "导演包尚未确认"))

    # Integrity of the frozen content itself.  The pinned hashes are the whole
    # point of an immutable package: a root manifest whose bytes no longer
    # hash to the pinned value — whatever wrote it — is not the contract the
    # user confirmed, and the policy/scope hashes must agree with it too.
    if digest_of(manifest) != package.manifest_sha256:
        blockers.append(_blocker("PACKAGE_MANIFEST_TAMPERED",
                                 "导演包根清单与固定哈希不一致，拒绝执行"))
    else:
        if package.scope_digest != manifest.get("scope_digest"):
            blockers.append(_blocker("PACKAGE_SCOPE_TAMPERED",
                                     "导演包范围摘要与根清单不一致，拒绝执行"))
        if package.policy_hash != digest_of(manifest.get("policy") or {}):
            blockers.append(_blocker("PACKAGE_POLICY_TAMPERED",
                                     "导演包政策摘要与根清单不一致，拒绝执行"))

    style = manifest.get("style")
    if not style:
        blockers.append(_blocker("STYLE_NOT_FROZEN", "尚未冻结作品风格，无法开拍"))
    elif project is not None:
        pinned_style_id = style.get("style_version_id") or ""
        current = db.get(StyleVersion, pinned_style_id)
        if (project.frozen_style_version_id != pinned_style_id
                or current is None or current.sha256 != style.get("sha256")):
            blockers.append(_blocker("STYLE_SUPERSEDED", "冻结风格已变更，请重新生成导演包"))
        else:
            from shine.director_styles.service import binding_summary

            if style.get("director_style") != binding_summary(current.director_style_binding):
                blockers.append(_blocker("STYLE_PROFILE_SUPERSEDED", "导演风格来源快照已变化，请重新生成导演包"))

    script = manifest.get("script") or {}
    plan_source = ((manifest.get("episode_plan") or {}).get("source") or {})
    if (script.get("outline_artifact_id") and plan_source.get("outline_artifact_id")
            and plan_source["outline_artifact_id"] != script["outline_artifact_id"]):
        blockers.append(_blocker(
            "PACKAGE_SCRIPT_PLAN_MISMATCH",
            "导演包里的分集方案来自另一版剧本大纲，和它声明的剧本不一致；请重新生成分集与导演包",
            plan_outline_artifact_id=plan_source.get("outline_artifact_id"),
            script_outline_artifact_id=script.get("outline_artifact_id"),
        ))
    if project is not None and script.get("document_id"):
        basis = current_script_basis(db, project)
        live_document = basis["document"]
        if (
            live_document is None
            or live_document.id != script.get("document_id")
            or live_document.sha256 != script.get("document_sha256")
        ):
            # The person picked another basis (or the document bytes changed)
            # after this package was frozen: rendering it would produce a
            # superseded script under the identity that was confirmed.
            blockers.append(_blocker(
                "SCRIPT_BASIS_CHANGED",
                "这份导演包绑定的剧本已不是当前选用的剧本；请重新生成导演包",
                document_id=script.get("document_id"),
                current_document_id=live_document.id if live_document else None,
            ))
        elif script.get("outline_artifact_id"):
            frozen_outline = db.get(AgentArtifact, script["outline_artifact_id"])
            if (frozen_outline is None or frozen_outline.stale
                    or frozen_outline.sha256 != script.get("outline_sha256")):
                blockers.append(_blocker(
                    "SCRIPT_OUTLINE_CHANGED", "导演包绑定的剧本大纲已失效或变更，请重新生成导演包",
                    outline_artifact_id=script.get("outline_artifact_id"),
                ))

    binding = manifest.get("binding") or {}
    frozen_strategy = binding.get("strategy")
    profile_row = db.get(WorkflowProfile, binding.get("workflow_profile_id") or "")
    drift: list[str] = []
    if frozen_strategy is not None:
        # A strategy package has no static profile to drift: validate the
        # contract hash here. Packages with frozen per-shot generation contracts
        # check each shot's projected effective_strategy in _compiled_shot_blockers
        # so an all-FL2VA package is not blocked by a Ref2VA-only template option;
        # legacy packages without per-shot generation contracts keep template checks.
        from shine.strategy import GenerationStrategy, strategy_blockers

        try:
            strategy_contract = GenerationStrategy.model_validate(frozen_strategy)
        except ValueError:
            blockers.append(_blocker("STRATEGY_CONTRACT_INVALID", "冻结的生产策略合同无法解析，请重新生成导演包"))
        else:
            if strategy_contract.strategy_sha256() != binding.get("strategy_sha256"):
                blockers.append(_blocker("STRATEGY_CHANGED", "冻结的生产策略已被改动，请重新生成导演包"))
            if not package_has_frozen_shot_generations(package):
                pkg_provider = str(binding.get("provider") or "comfyui")
                if pkg_provider == "tela":
                    from shine.strategy import render_backend_blockers

                    strategy_gates = render_backend_blockers(
                        "tela", strategy_contract, db, None, frozen_tela_runtime=binding.get("tela_runtime"),
                    )
                else:
                    strategy_gates = strategy_blockers(strategy_contract, db)
                if strategy_gates:
                    first = strategy_gates[0]
                    blockers.append(_blocker(
                        first["code"],
                        first.get("message") or "所选生产策略在本机不可用",
                        blockers=strategy_gates,
                    ))
    elif profile_row is None:
        blockers.append(_blocker("WORKFLOW_PROFILE_MISSING", "生成方案已不存在"))
    else:
        drift = _profile_execution_drift(manifest.get("binding") or {}, profile_row)
        if drift:
            # The pin is the whole execution identity: a graph hash alone does
            # not decide what the renderer receives.  A parameter map edited in
            # place after confirmation drifts the frozen promise silently.
            blockers.append(_blocker(
                "WORKFLOW_PROFILE_CHANGED",
                "生成方案的执行身份已变更，请重新生成导演包",
                changed_fields=drift,
            ))
        elif not (profile_row.parameter_map or {}):
            blockers.append(_blocker("WORKFLOW_PARAMETER_MAP_MISSING", "生成方案未声明参数映射"))
        else:
            from shine.comfyops.profile_gate import size_blockers

            blockers.extend(size_blockers(profile_row, manifest.get("binding", {}).get("output")))

    # The frozen output is a promise about the delivered clip: it has to
    # satisfy the same H3 output contract the Series and Job entries enforce.
    # A draft may show this gap; a confirmation or a start may not.
    from shine.comfyops.profile_gate import output_contract_blockers

    blockers.extend(output_contract_blockers((manifest.get("binding") or {}).get("output")))

    from shine.comfyops.preproduction import current_plan

    plan = current_plan(db, package.project_id)
    pinned = manifest.get("preproduction") or {}
    if plan is not None and plan.status != "FROZEN":
        # The same rule ``comfyops.preproduction.enforce`` applies to every real
        # job: an analysed plan must be frozen before it may govern a render.
        # A project without a plan is a legacy project and keeps that contract;
        # the package does not invent a stricter gate than the gate itself.
        blockers.append(_blocker("PREPRODUCTION_NOT_FROZEN", "制片准备计划尚未冻结"))
    elif plan is not None and pinned.get("sha256") and plan.sha256 != pinned.get("sha256"):
        blockers.append(_blocker("PREPRODUCTION_CHANGED", "制片准备计划已变更，请重新生成导演包"))

    episodes = db.scalars(
        select(DirectorPackageEpisode)
        .where(DirectorPackageEpisode.package_id == package.id)
        .order_by(DirectorPackageEpisode.position)
    ).all()
    if not episodes:
        blockers.append(_blocker("PACKAGE_HAS_NO_EPISODES", "导演包没有分集"))
    # Static impossibility is named before anything is queued.  A dynamic
    # continuity reference stays a declared dependency instead of a refusal.
    policy_warnings: list[dict[str, Any]] = []
    compile_problems = _compiled_shot_blockers(
        db, project, manifest, episodes, policy_warnings, asset_root=asset_root,
        dispatch_shot_ids=dispatch_shot_ids,
    )
    blockers.extend(compile_problems)
    if policy_warnings and package.status != "CONFIRMED":
        # A person's frozen prompt that no longer describes this shot is a fact
        # the person must see, not a silent fallback.
        package.manifest = {**(package.manifest or {}), "prompt_policy_warnings": policy_warnings}
        package.sha256 = digest_of(package.manifest)
    lineage = manifest.get("creative_lineage") or {}
    if not lineage:
        # A four-stage delivery that predates the lineage contract cannot
        # enter new production without a re-delivery.  An ordinary director
        # package keeps its original path.
        plan_row = (db.get(DirectorEpisodePlan, package.episode_plan_id)
                    if package.episode_plan_id else None)
        if plan_row is not None and plan_row.source == "four_stage_volume":
            blockers.append(_blocker("CREATIVE_LINEAGE_MISSING",
                                     "这份四阶段交付缺少上游依据，进入新生产前请重新交付本卷"))
    else:
        from shine.director.pipeline import (
            bible_basis_blockers,
            current_bible,
            current_lineage_digest,
        )

        current = current_lineage_digest(db, package.project_id, lineage.get("volume_id") or "")
        if current is None:
            blockers.append(_blocker("CREATIVE_LINEAGE_UNREADABLE",
                                     "本卷的上游剧本已无法解析，请重新交付本卷"))
        elif current != lineage.get("sha256"):
            # An upstream scene, blueprint or episode contract changed after
            # this package was confirmed: the frozen scope no longer describes
            # the current work, so starting or dispatching it would render a
            # superseded script.  The history stays readable; only new
            # production is refused.
            blockers.append(_blocker("CREATIVE_LINEAGE_CHANGED",
                                     "上游剧本或分集契约已变更，请重新交付本卷后再开拍"))
        bible = current_bible(db, package.project_id)
        if bible is not None and bible_basis_blockers(db, package.project_id, bible):
            # The blueprint must still describe the current outlines before
            # a package built on it may be produced.
            blockers.append(_blocker("CREATIVE_BASIS_CHANGED",
                                     "上游蓝图与当前大纲已不一致，请重新生成蓝图并重新交付本卷"))
    shot_drift: list[str] = []
    binding_drift: list[str] = []
    for episode in episodes:
        if digest_of(episode.manifest) != episode.manifest_sha256:
            blockers.append(
                _blocker("EPISODE_MANIFEST_TAMPERED", f"{episode.title or episode.episode_id} 的分集清单被改动",
                         episode_id=episode.episode_id)
            )
        for shot in episode.manifest.get("shots", []):
            if dispatch_shot_ids is not None and shot.get("shot_id") not in dispatch_shot_ids:
                continue
            row = db.get(Shot, shot.get("shot_id") or "")
            if row is None:
                blockers.append(_blocker("SHOT_MISSING", f"镜头「{shot.get('name')}」已不存在",
                                         shot_id=shot.get("shot_id")))
                continue
            if row.revision != shot.get("revision"):
                shot_drift.append(row.id)
                blockers.append(_blocker("SHOT_REVISION_CHANGED", f"镜头「{row.name}」已修改",
                                         shot_id=row.id))
            current_links = sorted(
                (link.asset_id, link.use_as, link.role, link.frame_role, link.ordinal)
                for link in row.bindings
            )
            pinned_links = sorted(
                (link.get("asset_id"), link.get("use_as"), link.get("role"),
                 link.get("frame_role"), link.get("ordinal"))
                for link in shot.get("bindings", [])
            )
            if current_links != pinned_links:
                # The frozen reference set is the contract: a binding edited in
                # place (even without a revision bump by an older client) makes
                # the confirmed package describe a different film.
                binding_drift.append(row.id)
                blockers.append(_blocker(
                    "SHOT_BINDINGS_CHANGED",
                    f"镜头「{row.name}」的参考绑定与导演包不一致，请重新生成导演包",
                    shot_id=row.id,
                ))
            if style and shot.get("style_version_id") != style.get("style_version_id"):
                blockers.append(_blocker("SHOT_STYLE_MISMATCH", f"镜头「{row.name}」不执行当前冻结风格",
                                         shot_id=row.id))
            bound_characters = []
            for link in shot.get("bindings", []):
                asset = db.get(Asset, link.get("asset_id") or "")
                if asset is None:
                    blockers.append(_blocker("ASSET_MISSING", "参考素材已不存在",
                                             shot_id=shot.get("shot_id"), asset_id=link.get("asset_id")))
                elif not (asset.approved and asset.locked):
                    blockers.append(_blocker("ASSET_NOT_MASTER", f"素材「{asset.filename}」尚未确认并锁定",
                                             shot_id=shot.get("shot_id"), asset_id=asset.id))
                else:
                    from shine.comfyops.assets import rights_status

                    rights = rights_status(
                        db, package.project_id, (asset.provenance or {}).get("rights_id"))
                    if not rights["approved"]:
                        blockers.append(_blocker(
                            "ASSET_RIGHTS_NOT_APPROVED",
                            f"素材「{asset.filename}」的授权已经不在有效状态：{rights['message']}",
                            shot_id=shot.get("shot_id"), asset_id=asset.id,
                            rights_code=rights["code"],
                            action="REPLACE_WITH_AUTHORIZED_VERSION",
                        ))
                    bound_characters.append({"id": asset.id, "kind": asset.kind,
                                             "role": asset.role, "entity_id": asset.entity_id})
            # A character the shot names without a bound master is a material
            # requirement, not a production blocker: the picture is optional
            # and H3 generates it.  A reference that IS bound still has to be
            # an approved master (checked above).

    # A frozen clip length has to fit the dialogue and the internal cuts of
    # every shot it would shorten.  The Series entry refuses the same fact by
    # name, so the package and the dispatch always agree.
    frozen_clip = ((manifest.get("binding") or {}).get("output") or {}).get("clip_seconds")
    if frozen_clip:
        from shine.comfyops.production_series import clip_seconds_conflict

        for episode in episodes:
            for entry in (episode.manifest or {}).get("shots", []):
                if dispatch_shot_ids is not None and entry.get("shot_id") not in dispatch_shot_ids:
                    continue
                row = db.get(Shot, entry.get("shot_id") or "")
                if row is None:
                    continue
                try:
                    spec = ShotSpec.model_validate(row.spec)
                except Exception:
                    continue
                conflict = clip_seconds_conflict(row.name, spec, float(frozen_clip))
                if conflict is not None:
                    blockers.append(_blocker(
                        conflict["code"], conflict["message"],
                        shot_id=row.id, **conflict["details"],
                    ))

    fingerprint = _execution_fingerprint(
        manifest, package.policy_hash, project.language if project is not None else "", list(episodes),
        drifting_fields=drift, shot_drift=shot_drift, binding_drift=binding_drift,
    )
    # ``ready`` answers "is the content satisfiable right now" — everything a
    # confirmation would have to fix.  ``startable`` additionally requires the
    # user's confirmation, because a confirmed package is a separate decision
    # from a satisfiable one.  A pending continuity dependency is not a
    # readiness failure: the compiler runs it against the real predecessor.
    hard = [
        row for row in blockers
        if row["code"] != "PACKAGE_NOT_CONFIRMED" and not row.get("dependency_only")
    ]
    is_legacy_generation_contract = (
        frozen_strategy is not None and not package_has_frozen_shot_generations(package)
    )
    advisories: list[dict[str, Any]] = []
    if is_legacy_generation_contract:
        advisories.append({
            "code": "LEGACY_PACKAGE_GENERATION_CONTRACT",
            "message": "该导演包为历史版本（未冻结逐镜生成路由），继续按兼容路径执行且不改写历史清单。",
        })
    return {
        "package_id": package.id,
        "revision": package.revision,
        "status": package.status,
        "stale": package.stale,
        "scope_digest": package.scope_digest,
        "manifest_sha256": package.manifest_sha256,
        "config_fingerprint": fingerprint,
        "ready": not hard,
        "startable": not hard and not package.stale and package.status == "CONFIRMED",
        "blockers": hard,
        "pending_dependencies": [row for row in blockers if row.get("dependency_only")],
        "legacy_generation_contract": is_legacy_generation_contract,
        "advisories": advisories,
        "episode_count": len(episodes),
        "shot_count": package.shot_count,
        "checked_at": utcnow().isoformat() + "Z",
    }


def confirm_package(
    db: Session, package: DirectorPackageVersion, *, actor: str, asset_root=None,
) -> DirectorPackageVersion:
    from shine.services import add_audit

    if package.stale:
        raise HTTPException(409, "DIRECTOR_PACKAGE_STALE")
    readiness = package_readiness(db, package, asset_root=asset_root)
    if not readiness["ready"]:
        raise HTTPException(409, {
            "code": "DIRECTOR_PACKAGE_NOT_READY",
            "message": "这份导演包还没有通过预检，请先处理缺项",
            "blockers": readiness["blockers"],
        })
    if package.status == "CONFIRMED":
        return package
    package.status = "CONFIRMED"
    package.confirmed_by = actor
    package.confirmed_at = utcnow()
    add_audit(db, actor, "DIRECTOR_PACKAGE_CONFIRMED", "director_package", package.id,
              {"revision": package.revision, "manifest_sha256": package.manifest_sha256,
               "scope_digest": package.scope_digest},
              project_id=package.project_id)
    db.flush()
    return package


def mark_package_stale(db: Session, package: DirectorPackageVersion, reason: str) -> bool:
    """Invalidate a package without rewriting what was confirmed."""
    if package.stale and package.stale_reason == reason:
        return False
    package.stale = True
    package.stale_reason = reason[:200]
    return True


def package_public(
    package: DirectorPackageVersion, *, episodes: list[DirectorPackageEpisode] | None = None
) -> dict[str, Any]:
    manifest = package.manifest or {}
    return {
        "id": package.id,
        "project_id": package.project_id,
        "revision": package.revision,
        "status": package.status,
        "stale": package.stale,
        "stale_reason": package.stale_reason,
        "scope_digest": package.scope_digest,
        "manifest_sha256": package.manifest_sha256,
        "policy_hash": package.policy_hash,
        "episode_count": package.episode_count,
        "shot_count": package.shot_count,
        "episode_plan": manifest.get("episode_plan"),
        "script": manifest.get("script"),
        "style": manifest.get("style"),
        "binding": manifest.get("binding"),
        "policy": manifest.get("policy"),
        "creative_lineage": manifest.get("creative_lineage"),
        "episodes": [
            {
                "episode_id": row.episode_id,
                "position": row.position,
                "title": row.title,
                "shot_count": row.shot_count,
                "planned_seconds": row.planned_seconds,
                "manifest_sha256": row.manifest_sha256,
                "shots": [
                    {
                        "shot_id": s.get("shot_id"),
                        "name": s.get("name"),
                        "revision": s.get("revision"),
                        "continuity_mode": s.get("continuity_mode"),
                        **({"generation": s["generation"]} if isinstance(s.get("generation"), dict) else {}),
                    }
                    for s in ((row.manifest or {}).get("shots") or [])
                ],
            }
            for row in (episodes or [])
        ],
        "created_at": package.created_at.isoformat() + "Z",
        "confirmed_at": package.confirmed_at.isoformat() + "Z" if package.confirmed_at else None,
    }


def package_episodes(db: Session, package_id: str) -> list[DirectorPackageEpisode]:
    return list(db.scalars(
        select(DirectorPackageEpisode)
        .where(DirectorPackageEpisode.package_id == package_id)
        .order_by(DirectorPackageEpisode.position)
    ).all())


def episode_manifest(package_episode: DirectorPackageEpisode) -> dict[str, Any]:
    """The referenced sub-manifest, re-verified against the root's pinned hash."""
    if digest_of(package_episode.manifest) != package_episode.manifest_sha256:
        raise HTTPException(409, "DIRECTOR_EPISODE_MANIFEST_TAMPERED")
    return package_episode.manifest


def ordered_shot_ids(shots: list[Shot]) -> list[str]:
    return [shot.id for shot in shot_order(shots)]


def planned_total_seconds(shots: list[Shot]) -> float:
    return round(sum(planned_seconds(shot) for shot in shots), 3)


def hash_file_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
