"""Manual4 Stage 2 material requirements, generation, upload, promotion and shot bindings."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shine.foundation.director_styles import (
    build_director_style_binding,
    build_neutral_film_type_binding,
    compose_material_image_prompt,
    list_director_styles,
    summarize_director_style,
)
from shine.foundation.h3 import MAX_AUDIO_SLOTS, MAX_IMAGE_SLOTS, MAX_TOTAL_SLOTS, MAX_VIDEO_SLOTS
from shine.foundation.h3_references import video_reference_purpose
from shine.foundation.material_prompt_reparser import prompt_anchors, reparser_metadata, valid_reparsed_prose
from shine.foundation.materials import (
    LIBRARY_IMAGE_RETRYABLE_STATUSES,
    authorize_library_version_for_project,
    backfill_m4_asset_to_library,
    enqueue_library_image_generation,
    get_library_task_status,
    normalize_image_engine_prefs,
    promote_library_version,
    register_uploaded_media_to_library,
    resolve_library_version_file,
    search_library_assets,
)
from shine.manual4.comfy.image_workflow import (
    DEFAULT_RESOLUTION,
    DEFAULT_STEPS,
    MODEL_FAMILY,
)
from shine.manual4.materials.probe import probe_file
from shine.manual4.materials.prompt_compiler import (
    compile_m4_material_visual_prompt,
    m4_prompt_evidence,
    reparse_m4_prompt,
)
from shine.manual4.materials.video_clip import (
    VIDEO_CLIP_TOOL_VERSION,
    resolve_video_clip_window,
    run_video_clip_derivation,
    verify_video_clip_output,
    video_clip_needs_derivation,
    video_clip_variant_label,
)
from shine.manual4.prompts.service import (
    build_shot_reference_manifest,
    label_ordered_m4_bindings,
    manifest_digest,
    order_m4_shot_bindings,
    shot_continuity_virtual_slot_counts,
)
from shine.manual4.status.readiness import evaluate_m4_readiness, evaluate_shot_ref2va_bindings
from shine.manual4.storage.db import begin_m4_write
from shine.manual4.storage.files import (
    ALLOWED_M4_EXTENSIONS,
    safe_m4_filename,
    safe_m4_path,
    sha256_bytes,
    store_m4_bytes,
    verify_m4_media_bytes,
)
from shine.manual4.storage.models import (
    M4AssetVersion,
    M4AuditEvent,
    M4Job,
    M4ManualPromptRevision,
    M4MaterialRequirement,
    M4Project,
    M4SchemaMeta,
    M4Shot,
    M4ShotAssetBinding,
    M4StoryboardRevision,
    m4_utcnow,
)
from shine.manual4.storyboard.parser import (
    canonical_entity_key,
    coalesce_broken_bracket_assets,
    normalize_requested_asset,
    unify_storyboard_entity_variants,
)
from shine.platform_projects import LLMError, classify_external_outcome, complete_platform_llm_json

VALID_FAMILIES = {"character", "scene", "prop", "voice", "reference_video"}
VALID_SOURCE_CHOICES = {"", "generate", "import_center", "upload", "reuse", "decline"}
DEFAULT_IMAGE_EXT = ".png"


def _effective_source_choice(
    req: M4MaterialRequirement,
    candidates: list[dict[str, Any]],
    bound_asset: dict[str, Any] | None,
) -> str:
    """Single authoritative projection of a requirement's material source choice."""
    if req.user_declined or req.status == "declined":
        return "decline"
    stored = str(getattr(req, "source_choice", "") or "").strip().lower()
    if stored in VALID_SOURCE_CHOICES and stored:
        return stored
    if req.pending_task_id:
        return "generate"
    if bound_asset is not None:
        sk = str(bound_asset.get("source_kind") or "")
        if sk == "library_adopt":
            return "import_center"
        if sk == "upload":
            return "upload"
        if sk in {"qwen_t2i", "moss_krea2_t2i", "mock_t2i"}:
            return "generate"
    if candidates:
        sk = str(candidates[0].get("source_kind") or "")
        if sk in {"qwen_t2i", "moss_krea2_t2i", "mock_t2i"}:
            return "generate"
        if sk == "upload":
            return "upload"
        if sk == "library_adopt":
            return "import_center"
    return ""


def _image_engine_meta_key(project_id: str) -> str:
    return f"project_image_engine:{project_id}"


def get_m4_project_image_engine_prefs(m4_db: Session, project_id: str) -> dict[str, Any]:
    """Single authoritative reader for a Manual4 project's selected image generation engine."""
    row = m4_db.get(M4SchemaMeta, _image_engine_meta_key(project_id))
    val = dict(row.value or {}) if row is not None and isinstance(row.value, dict) else {}
    engine, params = normalize_image_engine_prefs(
        val.get("image_engine"),
        val.get("engine_params") if isinstance(val.get("engine_params"), dict) else None,
    )
    return {"image_engine": engine, "engine_params": params}


def set_m4_project_image_engine_prefs(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    image_engine: str,
    engine_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a Manual4 project's image workflow choice + parameters."""
    begin_m4_write(m4_db)
    engine, params = normalize_image_engine_prefs(image_engine, engine_params)
    key = _image_engine_meta_key(project.id)
    row = m4_db.get(M4SchemaMeta, key)
    payload = {"image_engine": engine, "engine_params": params}
    if row is None:
        row = M4SchemaMeta(key=key, value=payload)
        m4_db.add(row)
    else:
        row.value = payload
        row.updated_at = m4_utcnow()
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_IMAGE_ENGINE_PREFS_UPDATED",
            entity_type="m4_project",
            entity_id=project.id,
            payload=payload,
        )
    )
    return payload


def _derive_unique_seed(m4_db: Session, project_id: str, req_id: str) -> int:
    attempt_idx = int(
        m4_db.scalar(
            select(func.count(M4AssetVersion.id)).where(
                M4AssetVersion.project_id == project_id,
                M4AssetVersion.requirement_id == req_id,
            )
        )
        or 0
    ) + 1
    digest = hashlib.sha256(f"{project_id}:{req_id}:attempt:{attempt_idx}".encode()).digest()
    return (int.from_bytes(digest[:4], "big") % 2_000_000_000) + 1


def _canonical_key(entity_name: str, variant_name: str = "") -> str:
    return canonical_entity_key(entity_name, variant_name)


def _media_kind_for(family: str, filename: str, requested_kind: str | None = None) -> str:
    if requested_kind:
        kind = requested_kind.strip().lower()
        if kind not in ALLOWED_M4_EXTENSIONS:
            raise HTTPException(422, {"code": "M4_MEDIA_KIND_INVALID", "message": f"不支持的素材类型：{kind}"})
        return kind
    suffix = PurePosixPath((filename or "").replace("\\", "/")).suffix.lower()
    for kind, exts in ALLOWED_M4_EXTENSIONS.items():
        if suffix in exts:
            return kind
    if family == "voice":
        return "audio"
    if family == "reference_video":
        return "video"
    return "image"


def _use_as_for_asset(asset: M4AssetVersion) -> str:
    if asset.content_type.startswith("audio/") or asset.family == "voice":
        return "audio"
    if asset.content_type.startswith("video/") or asset.family == "reference_video":
        return "video"
    return "image"


def _serialize_asset(asset: M4AssetVersion) -> dict[str, Any]:
    prov = asset.provenance if isinstance(asset.provenance, dict) else {}
    raw_elapsed = prov.get("elapsed_seconds")
    elapsed_seconds = (
        max(0, round(float(raw_elapsed))) if isinstance(raw_elapsed, int | float) else None
    )
    sheet_mode: str | None = None
    if (
        prov.get("character_sheet_mode")
        or prov.get("pipeline") == "t2i_to_character_sheet_v2"
        or prov.get("character_sheet")
    ):
        sheet_mode = "character_sheet"
    elif (
        prov.get("scene_sheet_mode")
        or prov.get("pipeline") == "t2i_to_scene_sheet_v1"
        or prov.get("scene_sheet")
    ):
        sheet_mode = "scene_sheet"
    return {
        "id": asset.id,
        "project_id": asset.project_id,
        "requirement_id": asset.requirement_id,
        "family": asset.family,
        "entity_name": asset.entity_name,
        "variant_name": asset.variant_name,
        "source_kind": asset.source_kind,
        "filename": asset.filename,
        "content_type": asset.content_type,
        "sha256": asset.sha256,
        "byte_size": asset.byte_size,
        "width": asset.width,
        "height": asset.height,
        "duration_s": asset.duration_s,
        "elapsed_seconds": elapsed_seconds,
        "sheet_mode": sheet_mode,
        "status": asset.status,
        "is_mock": bool(asset.is_mock),
        "library_asset_id": asset.library_asset_id,
        "library_version_id": asset.library_version_id,
        "library_rights_id": asset.library_rights_id,
        "rights_status": asset.rights_status,
        "library_task_id": asset.library_task_id,
        "provenance": asset.provenance,
        "promoted_by": asset.promoted_by,
        "promoted_at": asset.promoted_at,
        "created_at": asset.created_at,
        "media_url": f"/api/v1/manual4/projects/{asset.project_id}/assets/{asset.id}/media",
    }


def _invalidate_frozen_prompts_for_shots(m4_db: Session, shot_ids: list[str], reason: str) -> list[str]:
    if not shot_ids:
        return []
    invalidated: list[str] = []
    rows = m4_db.scalars(
        select(M4ManualPromptRevision).where(
            M4ManualPromptRevision.shot_id.in_(shot_ids),
            M4ManualPromptRevision.status == "FROZEN",
        )
    ).all()
    now = m4_utcnow()
    for row in rows:
        row.status = "INVALIDATED"
        row.invalidated_reason = reason
        row.updated_at = now
        invalidated.append(row.shot_id)
    return invalidated


def _count_slot_usage(links: list[M4ShotAssetBinding]) -> dict[str, int]:
    counts = {"image": 0, "video": 0, "audio": 0}
    for link in links:
        key = link.use_as if link.use_as in counts else "image"
        counts[key] += 1
    return counts


def _enforce_slot_caps(
    counts: dict[str, int],
    *,
    virtual_slots: dict[str, int] | None = None,
) -> None:
    extra_img = int((virtual_slots or {}).get("image") or 0)
    extra_vid = int((virtual_slots or {}).get("video") or 0)
    eff_img = counts["image"] + extra_img
    eff_vid = counts["video"] + extra_vid
    eff_aud = counts["audio"]
    cont_note = "（含同场景连续性虚拟槽位）" if (extra_img or extra_vid) else ""
    if eff_img > MAX_IMAGE_SLOTS:
        raise HTTPException(
            422,
            {
                "code": "M4_REF2VA_SLOT_LIMIT_EXCEEDED",
                "message": f"单镜图片参考槽位超过 H3 上限{cont_note}（{eff_img}/{MAX_IMAGE_SLOTS}）。",
            },
        )
    if eff_vid > MAX_VIDEO_SLOTS:
        raise HTTPException(
            422,
            {
                "code": "M4_REF2VA_SLOT_LIMIT_EXCEEDED",
                "message": f"单镜视频参考槽位超过 H3 上限{cont_note}（{eff_vid}/{MAX_VIDEO_SLOTS}）。",
            },
        )
    if eff_aud > MAX_AUDIO_SLOTS:
        raise HTTPException(
            422,
            {
                "code": "M4_REF2VA_SLOT_LIMIT_EXCEEDED",
                "message": f"单镜音频参考槽位超过 H3 上限（{eff_aud}/{MAX_AUDIO_SLOTS}）。",
            },
        )
    total = eff_img + eff_vid + eff_aud
    if total > MAX_TOTAL_SLOTS:
        raise HTTPException(
            422,
            {
                "code": "M4_REF2VA_SLOT_LIMIT_EXCEEDED",
                "message": f"单镜总参考槽位超过 H3 上限{cont_note}（{total}/{MAX_TOTAL_SLOTS}）。",
            },
        )


def _bind_asset_to_shots(
    m4_db: Session,
    project: M4Project,
    asset: M4AssetVersion,
    shot_ids: list[str],
    *,
    role_label: str,
) -> list[str]:
    if not shot_ids:
        return []
    use_as = _use_as_for_asset(asset)
    changed_shots: list[str] = []
    valid_shots = {
        s.id: s
        for s in m4_db.scalars(select(M4Shot).where(M4Shot.project_id == project.id, M4Shot.id.in_(shot_ids))).all()
    }
    for shot_id in shot_ids:
        if shot_id not in valid_shots:
            continue
        existing = m4_db.scalars(
            select(M4ShotAssetBinding)
            .where(M4ShotAssetBinding.shot_id == shot_id)
            .order_by(M4ShotAssetBinding.ordinal)
        ).all()
        if any(link.asset_version_id == asset.id for link in existing):
            continue
        counts = _count_slot_usage(existing)
        counts[use_as] = counts.get(use_as, 0) + 1
        _enforce_slot_caps(
            counts,
            virtual_slots=shot_continuity_virtual_slot_counts(m4_db, valid_shots[shot_id]),
        )
        next_ord = (max((link.ordinal for link in existing), default=-1) + 1)
        new_link = M4ShotAssetBinding(
            project_id=project.id,
            shot_id=shot_id,
            asset_version_id=asset.id,
            use_as=use_as,
            role_label=role_label,
            ordinal=next_ord,
        )
        m4_db.add(new_link)
        m4_db.flush()
        all_links = [*existing, new_link]
        all_asset_ids = [lnk.asset_version_id for lnk in all_links]
        assets_map = {
            a.id: a
            for a in m4_db.scalars(select(M4AssetVersion).where(M4AssetVersion.id.in_(all_asset_ids))).all()
        }
        for idx, lnk in enumerate(order_m4_shot_bindings(all_links, assets_map, valid_shots[shot_id])):
            lnk.ordinal = idx
        changed_shots.append(shot_id)
    if changed_shots:
        _invalidate_frozen_prompts_for_shots(m4_db, changed_shots, "M4_REFERENCE_MANIFEST_CHANGED")
    return changed_shots


def sync_m4_material_tasks(
    m4_db: Session,
    platform_db: Session | None,
    settings: Any,
    project: M4Project,
    *,
    task_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Sync LibraryRenderTask outcomes from the public Asset Center into M4 candidates idempotently."""
    if platform_db is None or settings is None:
        return {}
    reqs = m4_db.scalars(
        select(M4MaterialRequirement).where(
            M4MaterialRequirement.project_id == project.id,
            M4MaterialRequirement.pending_task_id.is_not(None),
        )
    ).all()
    task_map: dict[str, dict[str, Any]] = {}
    targets: list[tuple[M4MaterialRequirement | None, str]] = [
        (r, str(r.pending_task_id)) for r in reqs if r.pending_task_id
    ]
    if task_id and all(tid != task_id for _, tid in targets):
        matched_req = m4_db.scalar(
            select(M4MaterialRequirement)
            .where(
                M4MaterialRequirement.project_id == project.id,
                M4MaterialRequirement.pending_task_id == task_id,
            )
            .limit(1)
        )
        targets.append((matched_req, task_id))

    for req, tid in targets:
        try:
            task_info = get_library_task_status(platform_db, settings, tid)
        except HTTPException as exc:
            if exc.status_code == 404 and req is not None:
                req.pending_task_id = None
                req.updated_at = m4_utcnow()
            continue
        task_map[tid] = task_info
        status = task_info["status"]
        vref = task_info.get("version_ref")
        if status == "CANDIDATE_READY" and vref and req is not None:
            existing = m4_db.scalar(
                select(M4AssetVersion)
                .where(
                    M4AssetVersion.project_id == project.id,
                    M4AssetVersion.library_version_id == vref["library_version_id"],
                )
                .limit(1)
            )
            if existing is None:
                byte_size = 0
                try:
                    resolved_path, _ct, _sha = resolve_library_version_file(
                        platform_db,
                        settings,
                        vref["library_version_id"],
                        expected_sha256=vref["content_sha256"],
                    )
                    byte_size = resolved_path.stat().st_size
                except Exception:
                    byte_size = 0
                existing = M4AssetVersion(
                    project_id=project.id,
                    requirement_id=req.id,
                    family=req.family,
                    entity_name=req.entity_name,
                    variant_name=req.variant_name,
                    source_kind=(
                        "mock_t2i"
                        if vref.get("is_mock")
                        else (
                            "moss_krea2_t2i"
                            if (task_info.get("image_engine") == "moss_krea2"
                                or (vref.get("provenance") or {}).get("image_engine") == "moss_krea2")
                            else "qwen_t2i"
                        )
                    ),
                    filename=vref["filename"],
                    content_type=vref["content_type"],
                    sha256=vref["content_sha256"],
                    byte_size=byte_size,
                    storage_path=f"library:{vref['library_version_id']}",
                    width=vref.get("width"),
                    height=vref.get("height"),
                    duration_s=vref.get("duration_s"),
                    status="candidate",
                    is_mock=bool(vref.get("is_mock")),
                    library_asset_id=vref["library_asset_id"],
                    library_version_id=vref["library_version_id"],
                    library_rights_id=vref["rights_id"],
                    rights_status=vref["rights_status"],
                    library_task_id=tid,
                    provenance={
                        **(vref.get("provenance") or {}),
                        **(
                            {"elapsed_seconds": task_info["elapsed_seconds"]}
                            if isinstance(task_info.get("elapsed_seconds"), int | float)
                            and "elapsed_seconds" not in (vref.get("provenance") or {})
                            else {}
                        ),
                        "library_version_id": vref["library_version_id"],
                        "library_task_id": tid,
                        "provider": "public-asset-center",
                    },
                )
                m4_db.add(existing)
                m4_db.flush()
                m4_db.add(
                    M4AuditEvent(
                        project_id=project.id,
                        actor="worker",
                        stage="materials",
                        event_type="M4_ASSET_GENERATED",
                        entity_type="m4_asset_version",
                        entity_id=existing.id,
                        payload={
                            "requirement_id": req.id,
                            "library_version_id": vref["library_version_id"],
                            "library_task_id": tid,
                            "sha256": existing.sha256,
                            "is_mock": bool(existing.is_mock),
                        },
                    )
                )
            req.pending_task_id = None
            if not req.user_declined and req.status == "missing":
                req.status = "candidate"
            req.updated_at = m4_utcnow()
        elif (
            req is not None
            and status in LIBRARY_IMAGE_RETRYABLE_STATUSES
            and task_info.get("external_outcome") != "UNKNOWN"
        ):
            req.pending_task_id = None
            req.updated_at = m4_utcnow()
    return task_map


def reconcile_m4_confirmed_entities(m4_db: Session, project: M4Project) -> bool:
    """Reconcile historical imports with entity names that were split at brackets."""
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        return False

    shots = m4_db.scalars(
        select(M4Shot)
        .where(M4Shot.storyboard_revision_id == confirmed.id)
        .order_by(M4Shot.episode_id, M4Shot.shot_no)
    ).all()
    if not shots:
        return False

    reqs = m4_db.scalars(
        select(M4MaterialRequirement)
        .where(M4MaterialRequirement.storyboard_revision_id == confirmed.id)
        .order_by(M4MaterialRequirement.created_at)
    ).all()

    def _has_broken_bracket(text: str) -> bool:
        t = str(text or "")
        return any(ch in t for ch in ("(", "（", "[", "【", ")", "）", "]", "】"))

    shot_payloads: dict[str, dict[str, Any]] = {}
    pseudo_ep = {"shots": []}
    needs_work = False
    for sh in shots:
        orig_assets = [dict(a) for a in (sh.requested_assets or []) if isinstance(a, dict)]
        if any(_has_broken_bracket(a.get("name", "")) for a in orig_assets):
            needs_work = True
        entry = {"shot_id": sh.id, "requested_assets": [dict(a) for a in orig_assets]}
        shot_payloads[sh.id] = entry
        pseudo_ep["shots"].append(entry)

    if not needs_work and not any(_has_broken_bracket(r.entity_name) for r in reqs):
        return False

    unified_desc = unify_storyboard_entity_variants([pseudo_ep], merge_prose=False)

    # Build authoritative entity -> (entity_name, variant_name, shot_ids) map from unified shots
    needed_entities: dict[tuple[str, str], dict[str, Any]] = {}
    for sh in shots:
        new_assets = shot_payloads[sh.id]["requested_assets"]
        if new_assets != list(sh.requested_assets or []):
            sh.requested_assets = new_assets
            sh.updated_at = m4_utcnow()
        for asset in new_assets:
            ckey = _canonical_key(asset["name"], asset.get("variant", ""))
            rec = needed_entities.setdefault(
                (asset["family"], ckey),
                {
                    "family": asset["family"],
                    "entity_name": asset["name"],
                    "variant_name": asset.get("variant", ""),
                    "canonical_key": ckey,
                    "shot_ids": [],
                },
            )
            if sh.id not in rec["shot_ids"]:
                rec["shot_ids"].append(sh.id)

    # Also update confirmed.payload if episodes/shots match
    if isinstance(confirmed.payload, dict) and isinstance(confirmed.payload.get("episodes"), list):
        p_copy = dict(confirmed.payload)
        p_eps = []
        by_code = {sh.shot_code: sh.requested_assets for sh in shots}
        for ep in p_copy["episodes"]:
            ep_copy = dict(ep)
            ep_shots = []
            for psh in ep_copy.get("shots") or []:
                sc = psh.get("shot_code")
                sh_copy = dict(psh)
                if sc in by_code:
                    sh_copy["requested_assets"] = by_code[sc]
                ep_shots.append(sh_copy)
            ep_copy["shots"] = ep_shots
            p_eps.append(ep_copy)
        p_copy["episodes"] = p_eps
        confirmed.payload = p_copy

    reqs_by_id = {r.id: r for r in reqs}
    surviving_by_key: dict[tuple[str, str], M4MaterialRequirement] = {}
    # Prefer existing canonical requirements first (especially ones that already have promoted assets)
    for r in reqs:
        key = (r.family, r.canonical_key)
        if key in needed_entities and not _has_broken_bracket(r.entity_name):
            cur = surviving_by_key.get(key)
            if cur is None or (r.bound_asset_version_id and not cur.bound_asset_version_id):
                surviving_by_key[key] = r

    for key, spec_entry in needed_entities.items():
        desc_note = unified_desc.get((key[0], _canonical_key(spec_entry["entity_name"], "")), "")
        surv = surviving_by_key.get(key)
        if surv is not None:
            surv.entity_name = spec_entry["entity_name"]
            surv.variant_name = spec_entry["variant_name"]
            surv.shot_ids = list(spec_entry["shot_ids"])
            if desc_note and not surv.description:
                surv.description = desc_note
            surv.updated_at = m4_utcnow()
        else:
            # Reuse a split requirement whose normalized base matches, or create canonical row
            matched_old: M4MaterialRequirement | None = None
            for r in reqs:
                if r.id in {s.id for s in surviving_by_key.values()}:
                    continue
                norm_r = normalize_requested_asset(r.family, r.entity_name, r.variant_name)
                if norm_r and (
                    norm_r["family"] == key[0]
                    and _canonical_key(norm_r["name"], "") == _canonical_key(spec_entry["entity_name"], "")
                ):
                    matched_old = r
                    break
            if matched_old is not None:
                matched_old.entity_name = spec_entry["entity_name"]
                matched_old.variant_name = spec_entry["variant_name"]
                matched_old.canonical_key = spec_entry["canonical_key"]
                matched_old.shot_ids = list(spec_entry["shot_ids"])
                if desc_note and not matched_old.description:
                    matched_old.description = desc_note
                matched_old.updated_at = m4_utcnow()
                surviving_by_key[key] = matched_old
            else:
                new_req = M4MaterialRequirement(
                    project_id=project.id,
                    storyboard_revision_id=confirmed.id,
                    family=spec_entry["family"],
                    entity_name=spec_entry["entity_name"],
                    variant_name=spec_entry["variant_name"],
                    canonical_key=spec_entry["canonical_key"],
                    description=desc_note,
                    shot_ids=list(spec_entry["shot_ids"]),
                    status="missing",
                )
                m4_db.add(new_req)
                m4_db.flush()
                surviving_by_key[key] = new_req

    surviving_ids = {s.id for s in surviving_by_key.values()}
    surviving_by_id = {s.id: s for s in surviving_by_key.values()}
    surviving_bound_asset_ids = {
        s.bound_asset_version_id for s in surviving_by_key.values() if s.bound_asset_version_id
    }
    orphan_reqs = [
        r
        for r in reqs
        if r.id not in surviving_ids
        and (_has_broken_bracket(r.entity_name) or (r.family, r.canonical_key) in surviving_by_key)
    ]
    broken_asset_ids: set[str] = set()
    all_assets = m4_db.scalars(
        select(M4AssetVersion).where(M4AssetVersion.project_id == project.id)
    ).all()
    for ast in all_assets:
        if ast.id in surviving_bound_asset_ids:
            continue
        owner_surv = surviving_by_id.get(ast.requirement_id) if ast.requirement_id else None
        if owner_surv is not None and ast.entity_name == owner_surv.entity_name:
            continue
        if _has_broken_bracket(ast.entity_name) or (
            ast.requirement_id and ast.requirement_id not in surviving_ids and ast.status != "promoted"
        ):
            # Mark assets originating from orphan split fragments (e.g., 探险装）, 林风（男主)
            norm_ast = normalize_requested_asset(ast.family, ast.entity_name, ast.variant_name)
            ast_bkey = (
                (norm_ast["family"], _canonical_key(norm_ast["name"], ""))
                if norm_ast
                else (ast.family, _canonical_key(ast.entity_name, ""))
            )
            if _has_broken_bracket(ast.entity_name) or ast_bkey not in needed_entities:
                broken_asset_ids.add(ast.id)

    for orphan in orphan_reqs:
        m4_db.delete(orphan)
    m4_db.flush()

    # Reconcile shot bindings so every shot binds the surviving canonical assets in cast order
    assets_by_id = {a.id: a for a in all_assets}
    affected_shots: list[M4Shot] = []
    for sh in shots:
        sh_links = m4_db.scalars(
            select(M4ShotAssetBinding)
            .where(M4ShotAssetBinding.shot_id == sh.id)
            .order_by(M4ShotAssetBinding.ordinal)
        ).all()
        changed_this_shot = False
        deleted_any = False
        kept_asset_ids: set[str] = set()
        for lnk in list(sh_links):
            if lnk.asset_version_id in broken_asset_ids:
                m4_db.delete(lnk)
                changed_this_shot = True
                deleted_any = True
            else:
                kept_asset_ids.add(lnk.asset_version_id)
        if deleted_any:
            m4_db.flush()

        for req_item in sh.requested_assets or []:
            k = (req_item["family"], _canonical_key(req_item["name"], req_item.get("variant", "")))
            surv = surviving_by_key.get(k)
            if surv and surv.bound_asset_version_id and surv.bound_asset_version_id not in kept_asset_ids:
                bound_ast = assets_by_id.get(surv.bound_asset_version_id)
                if bound_ast and bound_ast.status == "promoted":
                    new_lnk = M4ShotAssetBinding(
                        project_id=project.id,
                        shot_id=sh.id,
                        asset_version_id=bound_ast.id,
                        use_as=_use_as_for_asset(bound_ast),
                        role_label=surv.entity_name,
                        ordinal=999,
                    )
                    m4_db.add(new_lnk)
                    kept_asset_ids.add(bound_ast.id)
                    changed_this_shot = True
        if changed_this_shot:
            m4_db.flush()
            fresh_links = m4_db.scalars(
                select(M4ShotAssetBinding)
                .where(M4ShotAssetBinding.shot_id == sh.id)
                .order_by(M4ShotAssetBinding.ordinal)
            ).all()
            for idx, lnk in enumerate(order_m4_shot_bindings(fresh_links, assets_by_id, sh)):
                lnk.ordinal = idx
            affected_shots.append(sh)

    if affected_shots:
        _invalidate_frozen_prompts_for_shots(
            m4_db,
            [s.id for s in affected_shots],
            "M4_REFERENCE_MANIFEST_CHANGED",
        )
        broken_names = [
            ast.entity_name
            for ast in all_assets
            if ast.id in broken_asset_ids and ast.entity_name
        ]
        for sh in affected_shots:
            new_manifest = build_shot_reference_manifest(m4_db, sh)
            new_m_sha = manifest_digest(new_manifest)
            new_assign_line = ", ".join(f"{m['h3_label']}={m['role_label']}" for m in new_manifest)
            new_subject_count = sum(1 for m in new_manifest if str(m.get("h3_label") or "").startswith("<Subject "))
            prompt_rows = m4_db.scalars(
                select(M4ManualPromptRevision).where(
                    M4ManualPromptRevision.shot_id == sh.id,
                    M4ManualPromptRevision.status.in_(["DRAFT", "INVALIDATED"]),
                )
            ).all()
            for pr in prompt_rows:
                updated_text = pr.prompt_text or ""
                if new_assign_line:
                    lines = updated_text.splitlines()
                    rewritten: list[str] = []
                    for ln in lines:
                        ln_subjects = ln.count("<Subject ")
                        has_stale = ln_subjects != new_subject_count or any(
                            bn in ln for bn in broken_names
                        )
                        is_assign_line = ln.lstrip().startswith("<Subject 1>=") or (
                            "<Subject " in ln and "=" in ln and has_stale
                        )
                        if is_assign_line and has_stale:
                            rewritten.append(new_assign_line)
                        else:
                            rewritten.append(ln)
                    updated_text = "\n".join(rewritten)
                if updated_text != pr.prompt_text or pr.status == "DRAFT":
                    pr.prompt_text = updated_text
                    pr.prompt_sha256 = hashlib.sha256(updated_text.encode("utf-8")).hexdigest()
                    pr.reference_manifest = new_manifest
                    pr.reference_manifest_sha256 = new_m_sha
                    pr.updated_at = m4_utcnow()
    _ = coalesce_broken_bracket_assets, reqs_by_id
    m4_db.flush()
    return True


def get_materials_state(
    m4_db: Session,
    project: M4Project,
    *,
    platform_db: Session | None = None,
    settings: Any = None,
) -> dict[str, Any]:
    reconcile_m4_confirmed_entities(m4_db, project)
    task_map = sync_m4_material_tasks(m4_db, platform_db, settings, project)
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    assets = m4_db.scalars(
        select(M4AssetVersion)
        .where(M4AssetVersion.project_id == project.id)
        .order_by(M4AssetVersion.created_at.desc())
    ).all()
    asset_map = {a.id: _serialize_asset(a) for a in assets}
    promoted_assets = [asset_map[a.id] for a in assets if a.status == "promoted"]

    requirements_data: list[dict[str, Any]] = []
    shots_data: list[dict[str, Any]] = []
    if confirmed is not None:
        reqs = m4_db.scalars(
            select(M4MaterialRequirement)
            .where(M4MaterialRequirement.storyboard_revision_id == confirmed.id)
            .order_by(M4MaterialRequirement.family, M4MaterialRequirement.entity_name)
        ).all()
        for req in reqs:
            candidates = [
                asset_map[a.id]
                for a in assets
                if a.requirement_id == req.id
                or (a.family == req.family and _canonical_key(a.entity_name, a.variant_name) == req.canonical_key)
            ]
            reusable = [a for a in promoted_assets if a["family"] == req.family]
            bound_asset = asset_map.get(req.bound_asset_version_id) if req.bound_asset_version_id else None
            requirements_data.append(
                {
                    "id": req.id,
                    "project_id": req.project_id,
                    "storyboard_revision_id": req.storyboard_revision_id,
                    "family": req.family,
                    "entity_name": req.entity_name,
                    "variant_name": req.variant_name,
                    "canonical_key": req.canonical_key,
                    "description": req.description,
                    "compiled_prompt": current_m4_compiled_prompt(m4_db, project, req),
                    "shot_ids": req.shot_ids,
                    "status": req.status,
                    "bound_asset_version_id": req.bound_asset_version_id,
                    "pending_task_id": req.pending_task_id,
                    "pending_task": task_map.get(req.pending_task_id) if req.pending_task_id else None,
                    "source_choice": _effective_source_choice(req, candidates, bound_asset),
                    "user_declined": bool(req.user_declined),
                    "bound_asset": bound_asset,
                    "candidates": candidates,
                    "reusable_assets": reusable,
                }
            )

        shots = m4_db.scalars(
            select(M4Shot)
            .where(M4Shot.storyboard_revision_id == confirmed.id)
            .order_by(M4Shot.episode_id, M4Shot.shot_no)
        ).all()
        shot_ids = [s.id for s in shots]
        links_by_shot: dict[str, list[M4ShotAssetBinding]] = {}
        if shot_ids:
            for link in m4_db.scalars(
                select(M4ShotAssetBinding)
                .where(M4ShotAssetBinding.shot_id.in_(shot_ids))
                .order_by(M4ShotAssetBinding.ordinal)
            ).all():
                links_by_shot.setdefault(link.shot_id, []).append(link)
        raw_asset_by_id = {a.id: a for a in assets}
        for sh in shots:
            sh_links = order_m4_shot_bindings(links_by_shot.get(sh.id, []), raw_asset_by_id, sh)
            ok_ref, ref_code, ref_msg = evaluate_shot_ref2va_bindings(
                sh_links,
                raw_asset_by_id,
                virtual_slots=shot_continuity_virtual_slot_counts(m4_db, sh),
            )
            label_by_link_id = {
                lnk.id: h3_label
                for lnk, _ast, h3_label, _slot, _audio_label in label_ordered_m4_bindings(sh_links, raw_asset_by_id)
            }
            serialized_links = [
                {
                    "id": link.id,
                    "asset_version_id": link.asset_version_id,
                    "use_as": link.use_as,
                    "role_label": link.role_label,
                    "ordinal": link.ordinal,
                    "h3_label": label_by_link_id.get(link.id),
                    "asset": asset_map.get(link.asset_version_id),
                }
                for link in sh_links
                if link.asset_version_id in asset_map
            ]
            shots_data.append(
                {
                    "id": sh.id,
                    "episode_id": sh.episode_id,
                    "shot_no": sh.shot_no,
                    "shot_code": sh.shot_code,
                    "revision": sh.revision,
                    "target_seconds": sh.target_seconds,
                    "summary": sh.summary,
                    "requested_assets": sh.requested_assets,
                    "bindings": serialized_links,
                    "reference_manifest_sha256": manifest_digest(build_shot_reference_manifest(m4_db, sh)),
                    "ref2va_ready": ok_ref,
                    "ref2va_blocker": {"code": ref_code, "message": ref_msg} if not ok_ref else None,
                }
            )

    verdict = evaluate_m4_readiness(m4_db, project)
    engine_prefs = get_m4_project_image_engine_prefs(m4_db, project.id)
    return {
        "confirmed_revision": {
            "id": confirmed.id,
            "revision": confirmed.revision,
        }
        if confirmed
        else None,
        "director_style": summarize_director_style(project.director_style_binding),
        "available_director_styles": list_director_styles(),
        "image_engine": engine_prefs["image_engine"],
        "engine_params": engine_prefs["engine_params"],
        "slot_limits": {
            "image": MAX_IMAGE_SLOTS,
            "audio": MAX_AUDIO_SLOTS,
            "video": MAX_VIDEO_SLOTS,
            "total": MAX_TOTAL_SLOTS,
        },
        "requirements": requirements_data,
        "assets": [asset_map[a.id] for a in assets],
        "shots": shots_data,
        "readiness": verdict.model_dump(),
    }


def create_m4_material_requirement(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    family: str,
    entity_name: str,
    variant_name: str = "",
    description: str = "",
    shot_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Create (or restore if previously declined) a material requirement on the confirmed storyboard."""
    fam = (family or "").strip().lower()
    if fam not in VALID_FAMILIES:
        raise HTTPException(422, {"code": "M4_ASSET_FAMILY_INVALID", "message": f"不支持的素材分类：{fam}"})
    clean_name = " ".join((entity_name or "").strip().split())
    clean_variant = " ".join((variant_name or "").strip().split())
    clean_desc = (description or "").strip()[:1000]
    if not clean_name:
        raise HTTPException(422, {"code": "M4_ASSET_ENTITY_NAME_REQUIRED", "message": "素材名称不能为空。"})

    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(
            409,
            {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先在①人工分镜书确认并冻结分镜计划后再新增素材。"},
        )

    valid_shot_rows = m4_db.scalars(
        select(M4Shot.id).where(
            M4Shot.project_id == project.id,
            M4Shot.storyboard_revision_id == confirmed.id,
        )
    ).all()
    valid_shot_set = set(valid_shot_rows)
    clean_shot_ids: list[str] = []
    for sid in shot_ids or []:
        s = str(sid or "").strip()
        if s and s in valid_shot_set and s not in clean_shot_ids:
            clean_shot_ids.append(s)

    ckey = _canonical_key(clean_name, clean_variant)
    existing = m4_db.scalar(
        select(M4MaterialRequirement)
        .where(
            M4MaterialRequirement.storyboard_revision_id == confirmed.id,
            M4MaterialRequirement.family == fam,
            M4MaterialRequirement.canonical_key == ckey,
        )
        .limit(1)
    )
    if existing is not None:
        if not existing.user_declined and existing.status != "declined":
            raise HTTPException(
                409,
                {
                    "code": "M4_REQUIREMENT_ALREADY_EXISTS",
                    "message": f"素材「{clean_name}」已在当前清单中，无需重复添加。",
                },
            )
        existing.user_declined = False
        existing.source_choice = ""
        if clean_desc:
            existing.description = clean_desc
        if clean_shot_ids:
            merged_shots = list(existing.shot_ids or [])
            for sid in clean_shot_ids:
                if sid not in merged_shots:
                    merged_shots.append(sid)
            existing.shot_ids = merged_shots
        if existing.bound_asset_version_id:
            existing.status = "bound"
        else:
            has_cand = m4_db.scalar(
                select(M4AssetVersion.id)
                .where(
                    M4AssetVersion.project_id == project.id,
                    M4AssetVersion.requirement_id == existing.id,
                )
                .limit(1)
            )
            existing.status = "candidate" if has_cand else "missing"
        existing.updated_at = m4_utcnow()
        m4_db.add(
            M4AuditEvent(
                project_id=project.id,
                actor=actor,
                stage="materials",
                event_type="M4_MATERIAL_REQUIREMENT_RESTORED",
                entity_type="m4_material_requirement",
                entity_id=existing.id,
                payload={"family": fam, "entity_name": clean_name, "shot_ids": existing.shot_ids},
            )
        )
        return {"requirement_id": existing.id, "restored": True}

    req = M4MaterialRequirement(
        project_id=project.id,
        storyboard_revision_id=confirmed.id,
        family=fam,
        entity_name=clean_name,
        variant_name=clean_variant,
        canonical_key=ckey,
        description=clean_desc,
        shot_ids=clean_shot_ids,
        status="missing",
    )
    m4_db.add(req)
    m4_db.flush()
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_MATERIAL_REQUIREMENT_CREATED",
            entity_type="m4_material_requirement",
            entity_id=req.id,
            payload={
                "family": fam,
                "entity_name": clean_name,
                "variant_name": clean_variant,
                "shot_ids": clean_shot_ids,
            },
        )
    )
    return {"requirement_id": req.id, "restored": False}


def set_m4_project_director_style(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    profile_id: str | None,
    strength: str = "balanced",
    film_type: str | None = None,
) -> dict[str, Any]:
    """Bind or clear the shared platform director style and film type on an M4 project."""
    clean_id = str(profile_id or "").strip()
    clean_film_type = str(film_type or "").strip().lower() or None
    if not clean_id:
        if clean_film_type:
            binding = build_neutral_film_type_binding(clean_film_type)
            project.director_style_binding = binding
            project.updated_at = m4_utcnow()
            summary = summarize_director_style(binding)
            m4_db.add(
                M4AuditEvent(
                    project_id=project.id,
                    actor=actor,
                    stage="materials",
                    event_type="M4_DIRECTOR_STYLE_UPDATED",
                    entity_type="m4_project",
                    entity_id=project.id,
                    payload={"profile_id": "", "film_type": clean_film_type},
                )
            )
            return {"director_style": summary}
        project.director_style_binding = None
        project.updated_at = m4_utcnow()
        m4_db.add(
            M4AuditEvent(
                project_id=project.id,
                actor=actor,
                stage="materials",
                event_type="M4_DIRECTOR_STYLE_CLEARED",
                entity_type="m4_project",
                entity_id=project.id,
                payload={},
            )
        )
        return {"director_style": None}

    binding = build_director_style_binding(clean_id, strength=strength, film_type=clean_film_type)
    project.director_style_binding = binding
    project.updated_at = m4_utcnow()
    summary = summarize_director_style(binding)
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_DIRECTOR_STYLE_UPDATED",
            entity_type="m4_project",
            entity_id=project.id,
            payload={
                "profile_id": binding["profile_id"],
                "profile_version": binding["profile_version"],
                "strength": binding["strength"],
                "film_type": (binding.get("style_bible_snapshot") or {}).get("film_type"),
                "resolution_sha256": binding["resolution_sha256"],
            },
        )
    )
    return {"director_style": summary}


def upload_m4_asset(
    m4_db: Session,
    project: M4Project,
    m4_root: Path,
    *,
    actor: str,
    family: str,
    entity_name: str,
    variant_name: str = "",
    requirement_id: str | None = None,
    filename: str,
    content: bytes,
    kind: str | None = None,
    platform_db: Session | None = None,
    settings: Any = None,
) -> dict[str, Any]:
    fam = (family or "").strip().lower()
    if fam not in VALID_FAMILIES:
        raise HTTPException(422, {"code": "M4_ASSET_FAMILY_INVALID", "message": f"不支持的素材分类：{fam}"})
    clean_name = (entity_name or "").strip()
    if not clean_name:
        raise HTTPException(422, {"code": "M4_ASSET_ENTITY_NAME_REQUIRED", "message": "素材实体名称不能为空。"})

    req: M4MaterialRequirement | None = None
    if requirement_id:
        req = m4_db.get(M4MaterialRequirement, requirement_id)
        if req is None or req.project_id != project.id:
            raise HTTPException(404, {"code": "M4_REQUIREMENT_NOT_FOUND", "message": "目标素材需求不存在。"})

    safe_name = safe_m4_filename(filename)
    media_kind = _media_kind_for(fam, safe_name, kind)
    content_type = verify_m4_media_bytes(media_kind, safe_name, content)
    video_info = None
    if media_kind == "video":
        # Probe the incoming bytes before any storage or library write, so a file
        # without a decodable picture track fails without leaving bytes behind.
        m4_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="m4-upload-probe-", dir=m4_root) as probe_dir:
            probe_target = Path(probe_dir) / safe_name
            probe_target.write_bytes(content)
            video_info = probe_file(probe_target, content_type=content_type)
        if video_info.has_video is False:
            raise HTTPException(
                422,
                {
                    "code": "M4_VIDEO_STREAM_MISSING",
                    "message": "该文件不包含可解码的视频画面轨，无法作为视频参考。",
                },
            )
    rel_path, digest, target = store_m4_bytes(m4_root, project.id, "assets", safe_name, content)
    info = video_info if video_info is not None else probe_file(target, content_type=content_type)

    lib_asset_id: str | None = None
    lib_version_id: str | None = None
    lib_rights_id: str | None = None
    rights_status = "local_unlinked"
    if platform_db is not None and settings is not None:
        lib_ref = register_uploaded_media_to_library(
            platform_db,
            settings,
            project_id=project.id,
            actor=actor,
            content=content,
            filename=safe_name,
            media_kind=media_kind,
            family=fam,
            title=f"{clean_name}" + (f" ({variant_name.strip()})" if variant_name.strip() else ""),
        )
        lib_asset_id = lib_ref.library_asset_id
        lib_version_id = lib_ref.library_version_id
        lib_rights_id = lib_ref.rights_id
        rights_status = lib_ref.rights_status

    asset = M4AssetVersion(
        project_id=project.id,
        requirement_id=req.id if req else None,
        family=fam,
        entity_name=clean_name,
        variant_name=(variant_name or "").strip(),
        source_kind="upload",
        filename=safe_name,
        content_type=content_type,
        sha256=digest,
        byte_size=len(content),
        storage_path=rel_path,
        width=info.width,
        height=info.height,
        duration_s=info.duration_s,
        status="candidate",
        is_mock=False,
        library_asset_id=lib_asset_id,
        library_version_id=lib_version_id,
        library_rights_id=lib_rights_id,
        rights_status=rights_status,
        provenance={
            "upload_filename": safe_name,
            "media_kind": media_kind,
            "probe_tool": info.tool,
            "decoded": info.decoded,
            **({"has_audio": bool(info.has_audio)} if media_kind == "video" and info.has_audio is not None else {}),
            **({"library_version_id": lib_version_id} if lib_version_id else {}),
        },
    )
    m4_db.add(asset)
    m4_db.flush()

    if req is not None:
        req.source_choice = "upload"
        req.user_declined = False
        if req.status in {"missing", "declined"}:
            req.status = "candidate"
        req.updated_at = m4_utcnow()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_ASSET_UPLOADED",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={
                "family": fam,
                "entity_name": clean_name,
                "sha256": digest,
                "requirement_id": req.id if req else None,
            },
        )
    )
    return _serialize_asset(asset)


def current_m4_compiled_prompt(m4_db, project, req) -> dict | None:
    saved = req.compiled_prompt_json
    if saved and (saved.get("user_edited") or saved.get("basis") == m4_prompt_evidence(m4_db, project, req)[1]):
        return saved
    return None


def _m4_image_requirements(m4_db, project, requirement_ids: list[str] | None) -> list[M4MaterialRequirement]:
    current_revision = select(M4StoryboardRevision.id).where(
        M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED",
    ).order_by(M4StoryboardRevision.revision.desc()).limit(1).scalar_subquery()
    rows = m4_db.scalars(select(M4MaterialRequirement).where(
        M4MaterialRequirement.project_id == project.id,
        M4MaterialRequirement.storyboard_revision_id == current_revision,
        M4MaterialRequirement.family.in_(("character", "scene", "prop")),
        M4MaterialRequirement.user_declined.is_(False),
    ).order_by(M4MaterialRequirement.id)).all()
    selected = set(requirement_ids or [])
    if selected - {row.id for row in rows}:
        raise HTTPException(422, {"code": "M4_REQUIREMENT_NOT_ELIGIBLE", "message": "所选需求不属于当前图片素材清单。"})
    return [row for row in rows if not selected or row.id in selected]


def compile_m4_material_prompts(
    m4_db, project, requirement_ids, *, actor, force: bool, connection, mock_responder,
) -> list[dict]:
    project_id = project.id
    ids = [row.id for row in _m4_image_requirements(m4_db, project, requirement_ids)]
    results = []
    for req_id in ids:
        begin_m4_write(m4_db)
        req = _m4_image_requirements(m4_db, project, [req_id])[0]
        original = req.compiled_prompt_json
        bundle, basis = m4_prompt_evidence(m4_db, project, req)
        result = {"requirement_id": req_id}
        if original and not force:
            if original.get("user_edited") or original.get("basis") == basis:
                results.append({**result, "status": "manual_locked" if original.get("user_edited") else "reused"})
                m4_db.rollback()
                continue
        prior = m4_db.scalar(select(M4AuditEvent).where(
            M4AuditEvent.project_id == project_id, M4AuditEvent.entity_id == req_id,
            M4AuditEvent.event_type == "M4_MATERIAL_PROMPT_COMPILE",
            M4AuditEvent.payload["basis"].as_string() == basis,
            M4AuditEvent.payload["outcome"].as_string().in_(("RUNNING", "UNKNOWN")),
        ).limit(1))
        if prior is not None or not (connection or mock_responder):
            code = "MATERIAL_PROMPT_REQUEST_UNSETTLED" if prior else "LLM_NOT_CONFIGURED"
            results.append({**result, "status": "failed", "code": code})
            m4_db.rollback()
            continue
        event = M4AuditEvent(
            project_id=project_id, actor=actor, stage="materials", event_type="M4_MATERIAL_PROMPT_COMPILE",
            entity_type="m4_material_requirement", entity_id=req_id, payload={"basis": basis, "outcome": "RUNNING"},
        )
        m4_db.add(event)
        m4_db.flush()
        event_id = event.id
        m4_db.commit()

        def call(system, context):
            if mock_responder:
                return mock_responder(system, context)
            return complete_platform_llm_json(connection, system, context)

        try:
            parsed, corrected = reparse_m4_prompt(bundle, call)
        except (ValidationError, LLMError) as exc:
            external = classify_external_outcome(exc) if isinstance(exc, LLMError) else "RESPONSE_RECEIVED"
            code = exc.code if isinstance(exc, LLMError) else "SCHEMA_VALIDATION_FAILED"
            event = m4_db.get(M4AuditEvent, event_id)
            event.payload = {"basis": basis, "outcome": external, "code": code}
            m4_db.commit()
            results.append({**result, "status": "failed", "code": code})
            continue

        begin_m4_write(m4_db)
        m4_db.refresh(project)
        req = m4_db.get(M4MaterialRequirement, req_id, populate_existing=True)
        event = m4_db.get(M4AuditEvent, event_id)
        if req is None or req.compiled_prompt_json != original or m4_prompt_evidence(m4_db, project, req)[1] != basis:
            code = "MATERIAL_PROMPT_EVIDENCE_CHANGED"
            event.payload = {"basis": basis, "outcome": "RESPONSE_RECEIVED", "code": code}
            m4_db.commit()
            results.append({**result, "status": "failed", "code": code})
            continue
        composed = compose_material_image_prompt(
            req.family, subject=req.entity_name, variant=req.variant_name, description=req.description,
            user_prompt=parsed.appearance_en, binding=project.director_style_binding,
            negative_prompt=", ".join(parsed.avoid_en), subject_mode=parsed.subject_mode,
            must_keep=prompt_anchors(parsed),
        )
        meta = {**reparser_metadata(bundle, parsed), "correction_used": corrected, "is_mock": bool(mock_responder)}
        req.compiled_prompt_json = {
            **composed, "basis": basis, "reparser_meta": meta, "user_edited": False,
            "appearance": parsed.appearance_en, "compiler_model": (connection or {}).get("model"),
        }
        event.payload = {"basis": basis, "outcome": "SUCCEEDED", "prompt_sha256": composed["prompt_sha256"]}
        m4_db.commit()
        results.append({**result, "status": "compiled", "reparser_meta": meta})
    return results


def edit_m4_compiled_prompt(m4_db, project, req_id, *, prompt, negative_prompt, expected_sha256, actor) -> dict:
    begin_m4_write(m4_db)
    req = _m4_image_requirements(m4_db, project, [req_id])[0]
    existing = req.compiled_prompt_json or {}
    if not existing or existing.get("prompt_sha256") != expected_sha256:
        raise HTTPException(409, {"code": "MATERIAL_PROMPT_EVIDENCE_CHANGED", "message": "提示词已变更，请重新读取。"})
    prompt, negative_prompt = prompt.strip(), negative_prompt.strip()
    if not prompt or not all(map(valid_reparsed_prose, (prompt, negative_prompt))):
        raise HTTPException(422, {"code": "MATERIAL_PROMPT_INVALID", "message": "请填写英文提示词，去掉画质口号。"})
    digest = hashlib.sha256((prompt + "\n" + negative_prompt).encode("utf-8")).hexdigest()
    req.compiled_prompt_json = {
        **existing, "prompt": prompt, "negative_prompt": negative_prompt, "prompt_sha256": digest, "user_edited": True,
    }
    m4_db.add(M4AuditEvent(
        project_id=project.id, actor=actor, stage="materials", event_type="M4_MATERIAL_PROMPT_EDITED",
        entity_type="m4_material_requirement", entity_id=req.id,
        payload={"previous_sha256": expected_sha256, "prompt_sha256": digest},
    ))
    m4_db.commit()
    return req.compiled_prompt_json


def select_or_generate_material(
    m4_db: Session,
    platform_factory: Any,
    m4_factory: Any,
    settings: Any,
    m4_root: Path,
    project: M4Project,
    req_id: str,
    *,
    actor: str,
    mode: str = "generate",
    source_choice: str | None = None,
    asset_version_id: str | None = None,
    prompt: str = "",
    width: int = DEFAULT_RESOLUTION,
    height: int = DEFAULT_RESOLUTION,
    seed: int | None = None,
    steps: int = DEFAULT_STEPS,
    character_sheet_mode: bool = False,
    scene_sheet_mode: bool = False,
    image_engine: str | None = None,
    engine_params: dict[str, Any] | None = None,
    use_llm_prompt: bool = True,
    llm_connection: dict[str, Any] | None = None,
    llm_mock_responder: Any = None,
    llm_resolver=None,
    image_provider: Any = None,
    platform_db: Session | None = None,
) -> dict[str, Any]:
    op_mode = (mode or "generate").strip().lower()
    if op_mode == "generate" and asset_version_id is None and image_provider is None:
        begin_m4_write(m4_db)
    req = m4_db.get(M4MaterialRequirement, req_id)
    if req is None or req.project_id != project.id:
        raise HTTPException(404, {"code": "M4_REQUIREMENT_NOT_FOUND", "message": "素材需求不存在。"})

    if op_mode == "set_source":
        choice = str(source_choice or "").strip().lower()
        if choice not in VALID_SOURCE_CHOICES:
            raise HTTPException(422, {"code": "M4_SOURCE_CHOICE_INVALID", "message": f"不支持的素材来源：{choice}"})
        if choice == "decline":
            return decline_m4_requirement(m4_db, project, req.id, actor=actor, reason="用户明确跳过该素材需求")
        if choice == "generate" and req.family in {"voice", "reference_video"}:
            raise HTTPException(
                422,
                {
                    "code": "M4_GENERATE_ONLY_SUPPORTS_IMAGE",
                    "message": "音频/视频参考素材暂不支持图像生成，请直接上传或复用。",
                },
            )
        req.source_choice = choice
        if req.user_declined or req.status == "declined":
            req.user_declined = False
            if req.bound_asset_version_id:
                req.status = "bound"
            else:
                has_cand = m4_db.scalar(
                    select(M4AssetVersion.id)
                    .where(
                        M4AssetVersion.project_id == project.id,
                        M4AssetVersion.requirement_id == req.id,
                    )
                    .limit(1)
                )
                req.status = "candidate" if has_cand else "missing"
        req.updated_at = m4_utcnow()
        m4_db.add(
            M4AuditEvent(
                project_id=project.id,
                actor=actor,
                stage="materials",
                event_type="M4_MATERIAL_SOURCE_SET",
                entity_type="m4_material_requirement",
                entity_id=req.id,
                payload={"source_choice": choice},
            )
        )
        return {"mode": "set_source", "requirement_id": req.id, "source_choice": choice}

    if op_mode == "reuse" or asset_version_id:
        if not asset_version_id:
            raise HTTPException(422, {"code": "M4_REUSE_ASSET_REQUIRED", "message": "复用模式必须指定已有已晋升素材。"})
        asset = m4_db.get(M4AssetVersion, asset_version_id)
        if asset is None or asset.project_id != project.id:
            raise HTTPException(404, {"code": "M4_ASSET_NOT_FOUND", "message": "要复用的素材不存在。"})
        if asset.status != "promoted":
            raise HTTPException(
                409,
                {"code": "M4_REUSE_REQUIRES_PROMOTED", "message": "仅允许复用已晋升为主素材的版本。"},
            )

        old_bound = req.bound_asset_version_id
        req.bound_asset_version_id = asset.id
        req.status = "bound"
        req.source_choice = "reuse"
        req.user_declined = False
        req.updated_at = m4_utcnow()

        if old_bound and old_bound != asset.id and req.shot_ids:
            for link in m4_db.scalars(
                select(M4ShotAssetBinding).where(
                    M4ShotAssetBinding.shot_id.in_(req.shot_ids),
                    M4ShotAssetBinding.asset_version_id == old_bound,
                )
            ).all():
                m4_db.delete(link)
            m4_db.flush()

        role_label = f"{req.entity_name}" + (f"（{req.variant_name}）" if req.variant_name else "")
        _bind_asset_to_shots(m4_db, project, asset, list(req.shot_ids or []), role_label=role_label)
        m4_db.add(
            M4AuditEvent(
                project_id=project.id,
                actor=actor,
                stage="materials",
                event_type="M4_MATERIAL_REUSED",
                entity_type="m4_material_requirement",
                entity_id=req.id,
                payload={"asset_version_id": asset.id, "sha256": asset.sha256},
            )
        )
        return {"mode": "reuse", "requirement_id": req.id, "asset": _serialize_asset(asset)}

    if op_mode != "generate":
        raise HTTPException(422, {"code": "M4_MATERIAL_MODE_INVALID", "message": f"不支持的素材操作模式：{op_mode}"})
    if req.family in {"voice", "reference_video"}:
        raise HTTPException(
            422,
            {
                "code": "M4_GENERATE_ONLY_SUPPORTS_IMAGE",
                "message": "音频/视频参考素材暂不支持图像生成，请直接上传或复用。",
            },
        )

    persisted_prefs = get_m4_project_image_engine_prefs(m4_db, project.id)
    resolved_engine, resolved_params = normalize_image_engine_prefs(
        image_engine if image_engine is not None else persisted_prefs["image_engine"],
        engine_params if engine_params is not None else persisted_prefs["engine_params"],
    )
    resolved_seed = _derive_unique_seed(m4_db, project.id, req.id) if seed is None else int(seed)

    req.source_choice = "generate"
    if req.user_declined or req.status == "declined":
        req.user_declined = False
        req.status = "missing"
        req.updated_at = m4_utcnow()

    saved = current_m4_compiled_prompt(m4_db, project, req) if not (prompt or "").strip() else None
    if saved:
        composed = saved
        compiled = {**saved, "compiler_mode": "user_edited" if saved.get("user_edited") else "deep_reparse"}
    else:
        if llm_resolver is not None and use_llm_prompt:
            llm_connection, llm_mock_responder = llm_resolver()
        compiled = compile_m4_material_visual_prompt(
            m4_db, project, req, user_prompt=prompt or "", use_llm=use_llm_prompt,
            llm_connection=llm_connection, llm_mock_responder=llm_mock_responder,
        )
        composed = compose_material_image_prompt(
            req.family, subject=req.entity_name, variant=req.variant_name, description=req.description,
            user_prompt=compiled["appearance"], binding=project.director_style_binding,
            negative_prompt=", ".join(compiled["avoid"]), subject_mode=compiled["subject_mode"],
        )
    effective_prompt = composed["prompt"]
    effective_negative_prompt = composed["negative_prompt"]
    template_version = composed["template_version"]
    director_style_meta = composed["director_style"]
    is_mock = False
    use_char_sheet = bool(character_sheet_mode and req.family == "character")
    use_scene_sheet = bool(scene_sheet_mode and req.family == "scene")
    provenance: dict[str, Any] = {
        "model_family": MODEL_FAMILY,
        "image_engine": resolved_engine,
        **({"engine_params": resolved_params} if resolved_engine == "moss_krea2" else {}),
        "prompt": effective_prompt,
        "negative_prompt": effective_negative_prompt,
        "prompt_template_version": template_version,
        "prompt_compiler": compiled["compiler_mode"],
        "compiled_appearance": compiled["appearance"],
        **({"reparser_meta": compiled["reparser_meta"]} if compiled.get("reparser_meta") else {}),
        **({"prompt_compiler_model": compiled["compiler_model"]} if compiled.get("compiler_model") else {}),
        **({"prompt_compiler_warning": compiled["compiler_warning"]} if compiled.get("compiler_warning") else {}),
        **({"subject_mode": composed.get("subject_mode")} if composed.get("subject_mode") else {}),
        "width": width,
        "height": height,
        "seed": resolved_seed,
        "steps": steps,
        **({"character_sheet_mode": True} if use_char_sheet else {}),
        **({"scene_sheet_mode": True} if use_scene_sheet else {}),
        **({"director_style": director_style_meta} if director_style_meta else {}),
    }
    filename = f"{req.family}_{req.id[:8]}_s{resolved_seed}{DEFAULT_IMAGE_EXT}"

    if image_provider is not None:
        started_mono = time.monotonic()
        raw_out = image_provider(
            prompt=effective_prompt,
            width=width,
            height=height,
            seed=resolved_seed,
            steps=steps,
            requirement=req,
        )
        provenance["elapsed_seconds"] = max(0, round(time.monotonic() - started_mono))
        content_bytes = raw_out["bytes"] if isinstance(raw_out, dict) else bytes(raw_out)
        is_mock = bool(raw_out.get("is_mock", True)) if isinstance(raw_out, dict) else True
        if isinstance(raw_out, dict) and raw_out.get("filename"):
            filename = safe_m4_filename(str(raw_out["filename"]))
        if isinstance(raw_out, dict) and isinstance(raw_out.get("elapsed_seconds"), int | float):
            provenance["elapsed_seconds"] = max(0, round(float(raw_out["elapsed_seconds"])))
        provenance["provider"] = (
            str(raw_out.get("provider", "test-provider")) if isinstance(raw_out, dict) else "test-provider"
        )
    else:
        style_sig = (director_style_meta or {}).get("resolution_sha256", "")
        sheet_sig = "cs" if use_char_sheet else ("ss" if use_scene_sheet else "single")
        engine_sig = ""
        if resolved_engine != "qwen_image_2_1":
            params_json = json.dumps(resolved_params or {}, sort_keys=True, separators=(",", ":"))
            engine_sig = f"|{resolved_engine}|{params_json}"
        req_hash = hashlib.sha256(
            (
                f"{project.id}|{req.id}|{template_version}|{effective_prompt}|"
                f"{effective_negative_prompt}|{style_sig}|{sheet_sig}|{int(width)}|{int(height)}|{int(resolved_seed)}"
                f"{engine_sig}"
            ).encode()
        ).hexdigest()[:24]
        idem_key = f"m4-mat-{req.id[:12]}-{req_hash}"
        title = f"{req.entity_name}" + (f" ({req.variant_name})" if req.variant_name else "")

        def _queue_on(p_db: Session) -> dict[str, Any]:
            t = enqueue_library_image_generation(
                p_db,
                settings,
                project_id=project.id,
                actor=actor,
                family=req.family,
                title=title,
                prompt=effective_prompt,
                negative_prompt=effective_negative_prompt,
                prompt_template_version=template_version,
                width=width,
                height=height,
                seed=resolved_seed,
                idempotency_key=idem_key,
                director_style=director_style_meta,
                pending_task_id=req.pending_task_id,
                character_sheet_mode=use_char_sheet,
                scene_sheet_mode=use_scene_sheet,
                image_engine=resolved_engine,
                engine_params=resolved_params,
            )
            req.pending_task_id = t["task_id"]
            req.updated_at = m4_utcnow()
            task_map = sync_m4_material_tasks(m4_db, p_db, settings, project, task_id=t["task_id"])
            latest_task = task_map.get(t["task_id"], t)
            return latest_task

        if platform_db is not None:
            task = _queue_on(platform_db)
        else:
            with platform_factory() as own_p_db:
                task = _queue_on(own_p_db)
                own_p_db.commit()

        if task.get("status") in LIBRARY_IMAGE_RETRYABLE_STATUSES:
            err_code = str(task.get("error_code") or task.get("status") or "M4_MATERIAL_TASK_FAILED")
            engine_display = "MOSS + Krea 2" if resolved_engine == "moss_krea2" else "Qwen-Image 2.1"
            raise HTTPException(
                409,
                {
                    "code": err_code,
                    "message": (
                        f"本机 {engine_display} 出图环境尚未准备好（{err_code}），"
                        "请先在「基础配置」完成出图整备。"
                        if err_code in {"M4_MOSS_KREA2_NOT_READY", "M4_QWEN_IMAGE_NOT_READY", "BLOCKED_CAPABILITY"}
                        else f"素材生图任务未能启动或已失败（{err_code}）。"
                    ),
                },
            )

        synced_asset: M4AssetVersion | None = None
        if task.get("result_version_id"):
            synced_asset = m4_db.scalar(
                select(M4AssetVersion)
                .where(
                    M4AssetVersion.project_id == project.id,
                    M4AssetVersion.library_version_id == task["result_version_id"],
                )
                .limit(1)
            )
        m4_db.add(
            M4AuditEvent(
                project_id=project.id,
                actor=actor,
                stage="materials",
                event_type="M4_ASSET_GENERATION_QUEUED",
                entity_type="m4_material_requirement",
                entity_id=req.id,
                payload={
                    "task_id": task["task_id"],
                    "status": task["status"],
                    "seed": resolved_seed,
                    "image_engine": resolved_engine,
                    "prompt_compiler": compiled["compiler_mode"],
                },
            )
        )
        return {
            "mode": "generate",
            "status": task["status"],
            "task_id": task["task_id"],
            "requirement_id": req.id,
            "prompt_compiler": compiled["compiler_mode"],
            "prompt_compiler_warning": compiled.get("compiler_warning"),
            "asset": _serialize_asset(synced_asset) if synced_asset else None,
            "task": task,
        }

    content_type = verify_m4_media_bytes("image", filename, content_bytes)
    rel_path, digest, target = store_m4_bytes(m4_root, project.id, "assets", filename, content_bytes)
    info = probe_file(target, content_type=content_type)

    asset = M4AssetVersion(
        project_id=project.id,
        requirement_id=req.id,
        family=req.family,
        entity_name=req.entity_name,
        variant_name=req.variant_name,
        source_kind="mock_t2i" if is_mock else ("moss_krea2_t2i" if resolved_engine == "moss_krea2" else "qwen_t2i"),
        filename=filename,
        content_type=content_type,
        sha256=digest,
        byte_size=len(content_bytes),
        storage_path=rel_path,
        width=info.width,
        height=info.height,
        duration_s=info.duration_s,
        status="candidate",
        is_mock=is_mock,
        provenance=provenance,
    )
    m4_db.add(asset)
    m4_db.flush()

    if not req.user_declined and req.status == "missing":
        req.status = "candidate"
        req.updated_at = m4_utcnow()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_ASSET_GENERATED",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={"requirement_id": req.id, "sha256": digest, "is_mock": is_mock},
        )
    )
    return {"mode": "generate", "requirement_id": req.id, "asset": _serialize_asset(asset)}


def promote_m4_asset(
    m4_db: Session,
    project: M4Project,
    asset_id: str,
    *,
    actor: str,
    requirement_id: str | None = None,
    platform_db: Session | None = None,
    settings: Any = None,
) -> dict[str, Any]:
    asset = m4_db.get(M4AssetVersion, asset_id)
    if asset is None or asset.project_id != project.id:
        raise HTTPException(404, {"code": "M4_ASSET_NOT_FOUND", "message": "待晋升素材不存在。"})

    if asset.library_version_id and platform_db is not None and settings is not None:
        lib_ref = promote_library_version(
            platform_db,
            settings,
            asset.library_version_id,
            actor=actor,
            project_id=project.id,
        )
        asset.library_asset_id = lib_ref.library_asset_id
        asset.library_rights_id = lib_ref.rights_id
        asset.rights_status = lib_ref.rights_status

    asset.status = "promoted"
    asset.promoted_by = actor
    asset.promoted_at = m4_utcnow()

    target_req_id = requirement_id or asset.requirement_id
    bound_req: M4MaterialRequirement | None = None
    bound_shots: list[str] = []
    if target_req_id:
        req = m4_db.get(M4MaterialRequirement, target_req_id)
        confirmed = m4_db.scalar(
            select(M4StoryboardRevision)
            .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
            .order_by(M4StoryboardRevision.revision.desc())
            .limit(1)
        )
        if req is not None and req.project_id == project.id:
            old_bound = req.bound_asset_version_id
            req.bound_asset_version_id = asset.id
            req.status = "bound"
            req.user_declined = False
            req.updated_at = m4_utcnow()
            bound_req = req
            if confirmed is not None and req.storyboard_revision_id == confirmed.id:
                if old_bound and old_bound != asset.id and req.shot_ids:
                    for link in m4_db.scalars(
                        select(M4ShotAssetBinding).where(
                            M4ShotAssetBinding.shot_id.in_(req.shot_ids),
                            M4ShotAssetBinding.asset_version_id == old_bound,
                        )
                    ).all():
                        m4_db.delete(link)
                    m4_db.flush()
                role_label = f"{req.entity_name}" + (f"（{req.variant_name}）" if req.variant_name else "")
                bound_shots = _bind_asset_to_shots(
                    m4_db, project, asset, list(req.shot_ids or []), role_label=role_label
                )

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_ASSET_PROMOTED",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={
                "requirement_id": bound_req.id if bound_req else None,
                "bound_shots": bound_shots,
                "sha256": asset.sha256,
            },
        )
    )
    return {
        "asset": _serialize_asset(asset),
        "requirement_id": bound_req.id if bound_req else None,
        "bound_shots": bound_shots,
    }


def decline_m4_requirement(
    m4_db: Session,
    project: M4Project,
    req_id: str,
    *,
    actor: str,
    reason: str = "",
) -> dict[str, Any]:
    req = m4_db.get(M4MaterialRequirement, req_id)
    if req is None or req.project_id != project.id:
        raise HTTPException(404, {"code": "M4_REQUIREMENT_NOT_FOUND", "message": "素材需求不存在。"})

    old_bound = req.bound_asset_version_id
    removed_shots: list[str] = []
    if old_bound and req.shot_ids:
        for link in m4_db.scalars(
            select(M4ShotAssetBinding).where(
                M4ShotAssetBinding.shot_id.in_(req.shot_ids),
                M4ShotAssetBinding.asset_version_id == old_bound,
            )
        ).all():
            removed_shots.append(link.shot_id)
            m4_db.delete(link)
        m4_db.flush()
        if removed_shots:
            _invalidate_frozen_prompts_for_shots(m4_db, removed_shots, "M4_REFERENCE_MANIFEST_CHANGED")

    req.bound_asset_version_id = None
    req.source_choice = "decline"
    req.user_declined = True
    req.status = "declined"
    req.updated_at = m4_utcnow()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_MATERIAL_DECLINED",
            entity_type="m4_material_requirement",
            entity_id=req.id,
            payload={"reason": reason, "removed_shots": removed_shots},
        )
    )
    return {"requirement_id": req.id, "status": req.status, "user_declined": True}


def batch_operate_m4_requirements(
    m4_db: Session,
    platform_factory: Any,
    m4_factory: Any,
    settings: Any,
    m4_root: Path,
    project: M4Project,
    *,
    actor: str,
    action: str,
    requirement_ids: list[str],
    prompts_by_req: dict[str, str] | None = None,
    reason: str = "",
    character_sheet_mode: bool = False,
    scene_sheet_mode: bool = False,
    image_engine: str | None = None,
    engine_params: dict[str, Any] | None = None,
    use_llm_prompt: bool = True,
    llm_connection: dict[str, Any] | None = None,
    llm_mock_responder: Any = None,
    llm_resolver=None,
    image_provider: Any = None,
    platform_db: Session | None = None,
) -> dict[str, Any]:
    """Batch executor over selected M4MaterialRequirements; delegates to single-item executors."""
    act = (action or "").strip().lower()
    if act not in {"generate", "promote_latest", "decline"}:
        raise HTTPException(
            422,
            {"code": "M4_MATERIAL_BATCH_ACTION_INVALID", "message": f"不支持的批量操作：{action}"},
        )
    ordered_ids: list[str] = []
    seen: set[str] = set()
    for rid in requirement_ids:
        clean_id = str(rid or "").strip()
        if clean_id and clean_id not in seen:
            seen.add(clean_id)
            ordered_ids.append(clean_id)
    if not ordered_ids:
        raise HTTPException(
            422,
            {"code": "M4_MATERIAL_BATCH_EMPTY", "message": "请至少勾选 1 项素材需求。"},
        )

    begin_m4_write(m4_db)
    reqs = {
        r.id: r
        for r in m4_db.scalars(
            select(M4MaterialRequirement).where(
                M4MaterialRequirement.project_id == project.id,
                M4MaterialRequirement.id.in_(ordered_ids),
            )
        ).all()
    }
    all_candidates: list[M4AssetVersion] = []
    if act == "promote_latest":
        all_candidates = m4_db.scalars(
            select(M4AssetVersion)
            .where(
                M4AssetVersion.project_id == project.id,
                M4AssetVersion.status != "promoted",
            )
            .order_by(M4AssetVersion.created_at.desc())
        ).all()

    applied_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for rid in ordered_ids:
        req = reqs.get(rid)
        if req is None:
            skipped.append({"requirement_id": rid, "reason": "素材需求不存在"})
            continue

        if act == "generate":
            if req.family in {"voice", "reference_video"}:
                skipped.append(
                    {
                        "requirement_id": req.id,
                        "entity_name": req.entity_name,
                        "reason": "音频/视频参考不支持图像生图",
                    }
                )
                continue
            pending_task_id = req.pending_task_id
            try:
                with m4_db.begin_nested():
                    result = select_or_generate_material(
                        m4_db,
                        platform_factory,
                        m4_factory,
                        settings,
                        m4_root,
                        project,
                        req.id,
                        actor=actor,
                        mode="generate",
                        prompt=(prompts_by_req or {}).get(req.id, ""),
                        character_sheet_mode=character_sheet_mode,
                        scene_sheet_mode=scene_sheet_mode,
                        image_engine=image_engine,
                        engine_params=engine_params,
                        use_llm_prompt=use_llm_prompt,
                        llm_connection=llm_connection,
                        llm_mock_responder=llm_mock_responder,
                        llm_resolver=llm_resolver,
                        image_provider=image_provider,
                        platform_db=platform_db,
                    )
                if pending_task_id and result.get("task_id") == pending_task_id and not result.get("asset"):
                    skipped.append(
                        {
                            "requirement_id": req.id,
                            "entity_name": req.entity_name,
                            "reason": "已有在途生图任务",
                        }
                    )
                else:
                    applied_ids.append(req.id)
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                errors.append(
                    {
                        "requirement_id": req.id,
                        "entity_name": req.entity_name,
                        "code": detail.get("code", "M4_BATCH_ERROR"),
                        "message": detail.get("message", str(exc.detail)),
                    }
                )
        elif act == "promote_latest":
            cand = next(
                (
                    a
                    for a in all_candidates
                    if a.requirement_id == req.id
                    or (a.family == req.family and _canonical_key(a.entity_name, a.variant_name) == req.canonical_key)
                ),
                None,
            )
            if cand is None:
                skipped.append(
                    {
                        "requirement_id": req.id,
                        "entity_name": req.entity_name,
                        "reason": "暂无可晋升的候选素材",
                    }
                )
                continue
            try:
                with m4_db.begin_nested():
                    promote_m4_asset(
                        m4_db,
                        project,
                        cand.id,
                        actor=actor,
                        requirement_id=req.id,
                        platform_db=platform_db,
                        settings=settings,
                    )
                applied_ids.append(req.id)
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                errors.append(
                    {
                        "requirement_id": req.id,
                        "entity_name": req.entity_name,
                        "code": detail.get("code", "M4_BATCH_ERROR"),
                        "message": detail.get("message", str(exc.detail)),
                    }
                )
        elif act == "decline":
            if req.user_declined and req.status == "declined":
                skipped.append(
                    {
                        "requirement_id": req.id,
                        "entity_name": req.entity_name,
                        "reason": "已标记放弃",
                    }
                )
                continue
            with m4_db.begin_nested():
                decline_m4_requirement(
                    m4_db,
                    project,
                    req.id,
                    actor=actor,
                    reason=reason or "批量明确放弃该素材需求",
                )
            applied_ids.append(req.id)

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_MATERIAL_BATCH_OPERATED",
            entity_type="m4_project",
            entity_id=project.id,
            payload={
                "action": act,
                "requested": len(ordered_ids),
                "applied": len(applied_ids),
                "skipped": len(skipped),
                "errors": len(errors),
            },
        )
    )
    return {
        "action": act,
        "applied_ids": applied_ids,
        "skipped": skipped,
        "errors": errors,
    }


def put_shot_bindings(
    m4_db: Session,
    project: M4Project,
    shot_id: str,
    *,
    actor: str,
    bindings: list[dict[str, Any]],
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    shot = m4_db.get(M4Shot, shot_id)
    if (
        shot is None
        or shot.project_id != project.id
        or confirmed is None
        or shot.storyboard_revision_id != confirmed.id
    ):
        raise HTTPException(404, {"code": "M4_SHOT_NOT_FOUND", "message": "当前已确认分镜中未找到该镜头。"})
    if expected_manifest_sha256:
        current_sha = manifest_digest(build_shot_reference_manifest(m4_db, shot))
        if current_sha != expected_manifest_sha256.strip().lower():
            raise HTTPException(
                409,
                {
                    "code": "M4_BINDINGS_CONFLICT",
                    "message": "该镜头的参考绑定已被其他操作更新，请刷新核对后重试。",
                    "current_manifest_sha256": current_sha,
                },
            )

    seen_assets: set[str] = set()
    normalized: list[tuple[M4AssetVersion, str, str]] = []
    counts = {"image": 0, "video": 0, "audio": 0}
    for item in bindings:
        asset_id = str(item.get("asset_version_id") or "").strip()
        if not asset_id:
            raise HTTPException(422, {"code": "M4_BINDING_ASSET_REQUIRED", "message": "绑定项缺少 asset_version_id。"})
        if asset_id in seen_assets:
            raise HTTPException(422, {"code": "M4_DUPLICATE_SHOT_BINDING", "message": "同一镜头不可重复绑定同一素材。"})
        seen_assets.add(asset_id)

        asset = m4_db.get(M4AssetVersion, asset_id)
        if asset is None or asset.project_id != project.id:
            raise HTTPException(404, {"code": "M4_ASSET_NOT_FOUND", "message": f"素材不存在：{asset_id}"})
        if asset.status != "promoted":
            raise HTTPException(
                409,
                {
                    "code": "M4_BINDING_REQUIRES_PROMOTED_ASSET",
                    "message": f"素材「{asset.entity_name}」尚未晋升为主素材，不能绑定到镜头。",
                },
            )
        use_as = str(item.get("use_as") or "").strip().lower() or _use_as_for_asset(asset)
        if use_as not in counts:
            raise HTTPException(422, {"code": "M4_BINDING_USE_AS_INVALID", "message": f"不支持的参考角色：{use_as}"})
        counts[use_as] += 1
        default_label = (
            f"{asset.entity_name}（{asset.variant_name}）"
            if getattr(asset, "variant_name", "")
            else asset.entity_name
        )
        role_label = str(item.get("role_label") or default_label).strip()
        normalized.append((asset, use_as, role_label))

    _enforce_slot_caps(counts, virtual_slots=shot_continuity_virtual_slot_counts(m4_db, shot))

    assets_by_id = {a.id: a for a, _u, _r in normalized}
    draft_links = [
        M4ShotAssetBinding(
            project_id=project.id,
            shot_id=shot.id,
            asset_version_id=asset.id,
            use_as=use_as,
            role_label=role_label,
            ordinal=idx,
        )
        for idx, (asset, use_as, role_label) in enumerate(normalized)
    ]
    ordered_draft_links = order_m4_shot_bindings(draft_links, assets_by_id, shot)

    prior_links = m4_db.scalars(
        select(M4ShotAssetBinding)
        .where(M4ShotAssetBinding.shot_id == shot.id)
        .order_by(M4ShotAssetBinding.ordinal)
    ).all()
    prior_sig = [(link.asset_version_id, link.use_as, link.role_label) for link in prior_links]
    next_sig = [(lnk.asset_version_id, lnk.use_as, lnk.role_label) for lnk in ordered_draft_links]

    for link in prior_links:
        m4_db.delete(link)
    m4_db.flush()

    created: list[dict[str, Any]] = []
    for idx, lnk in enumerate(ordered_draft_links):
        row = M4ShotAssetBinding(
            project_id=project.id,
            shot_id=shot.id,
            asset_version_id=lnk.asset_version_id,
            use_as=lnk.use_as,
            role_label=lnk.role_label,
            ordinal=idx,
        )
        m4_db.add(row)
        created.append(
            {
                "asset_version_id": lnk.asset_version_id,
                "use_as": lnk.use_as,
                "role_label": lnk.role_label,
                "ordinal": idx,
            }
        )

    if prior_sig != next_sig:
        _invalidate_frozen_prompts_for_shots(m4_db, [shot.id], "M4_REFERENCE_MANIFEST_CHANGED")
        # A picture that is no longer bound must not keep a keyframe / first-frame role: the role
        # would otherwise point at an image the request no longer uploads.
        span = dict(shot.source_span or {}) if isinstance(shot.source_span, dict) else {}
        roles = dict(span.get("frame_roles") or {}) if isinstance(span.get("frame_roles"), dict) else {}
        bound_ids = {str(item["asset_version_id"]) for item in created}
        stale_roles = [vid for vid in roles if vid not in bound_ids]
        if stale_roles:
            for vid in stale_roles:
                roles.pop(vid, None)
            if roles:
                span["frame_roles"] = roles
            else:
                span.pop("frame_roles", None)
            shot.source_span = span
            shot.updated_at = m4_utcnow()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_SHOT_BINDINGS_UPDATED",
            entity_type="m4_shot",
            entity_id=shot.id,
            payload={"shot_code": shot.shot_code, "count": len(created)},
        )
    )
    return {"shot_id": shot.id, "shot_code": shot.shot_code, "bindings": created}


def search_m4_library_assets(
    platform_db: Session,
    settings: Any,
    *,
    project: M4Project,
    kind: str | None = None,
    category: str | None = None,
    query: str = "",
    limit: int = 60,
) -> dict[str, Any]:
    items = search_library_assets(
        platform_db,
        settings,
        project_id=project.id,
        kind=kind,
        category=category,
        query=query,
        limit=limit,
        include_other_projects=True,
    )
    return {"items": items, "total": len(items)}


def adopt_library_version_for_m4(
    m4_db: Session,
    platform_db: Session,
    settings: Any,
    project: M4Project,
    *,
    actor: str,
    version_id: str,
    requirement_id: str | None = None,
    shot_ids: list[str] | None = None,
    role_label: str = "",
    family: str | None = None,
) -> dict[str, Any]:
    """Explicitly adopt a PROMOTED non-mock Public Asset Center version into this M4 project.

    Authorizes rights for this project on ``LibraryRights`` and creates an independent M4 asset
    reference + M4 shot bindings without writing any director7 ``LibraryProjectLink`` or
    ``shot_asset_bindings`` rows.
    """
    lib_ref = authorize_library_version_for_project(
        platform_db,
        settings,
        version_id,
        project_id=project.id,
        actor=actor,
    )
    resolved_path, content_type, digest = resolve_library_version_file(
        platform_db,
        settings,
        version_id,
        expected_sha256=lib_ref.content_sha256,
    )
    req: M4MaterialRequirement | None = None
    if requirement_id:
        req = m4_db.get(M4MaterialRequirement, requirement_id)
        if req is None or req.project_id != project.id:
            raise HTTPException(404, {"code": "M4_REQUIREMENT_NOT_FOUND", "message": "目标素材需求不存在。"})

    eff_family = (family or (req.family if req else None) or lib_ref.category or "character").strip().lower()
    if eff_family not in VALID_FAMILIES:
        eff_family = {"audio": "voice", "video": "reference_video"}.get(lib_ref.media_kind, "prop")
    eff_name = (req.entity_name if req else "") or Path(lib_ref.filename).stem or "library-asset"
    purpose = video_reference_purpose(provenance=lib_ref.provenance) if lib_ref.media_kind == "video" else None
    adopted_has_audio: bool | None = None
    if lib_ref.media_kind == "video":
        raw_has_audio = (lib_ref.provenance or {}).get("has_audio")
        if isinstance(raw_has_audio, bool):
            adopted_has_audio = raw_has_audio
        else:
            probed = probe_file(resolved_path, content_type=content_type, **_probe_settings(settings))
            if probed.has_audio is not None:
                adopted_has_audio = bool(probed.has_audio)

    asset = m4_db.scalar(
        select(M4AssetVersion)
        .where(
            M4AssetVersion.project_id == project.id,
            M4AssetVersion.library_version_id == lib_ref.library_version_id,
        )
        .limit(1)
    )
    if asset is None:
        asset = M4AssetVersion(
            project_id=project.id,
            requirement_id=req.id if req else None,
            family=eff_family,
            entity_name=eff_name,
            variant_name=req.variant_name if req else "",
            source_kind="library_adopt",
            filename=lib_ref.filename,
            content_type=content_type,
            sha256=digest,
            byte_size=resolved_path.stat().st_size,
            storage_path=f"library:{lib_ref.library_version_id}",
            width=lib_ref.width,
            height=lib_ref.height,
            duration_s=lib_ref.duration_s,
            status="promoted",
            is_mock=False,
            library_asset_id=lib_ref.library_asset_id,
            library_version_id=lib_ref.library_version_id,
            library_rights_id=lib_ref.rights_id,
            rights_status=lib_ref.rights_status,
            promoted_by=actor,
            promoted_at=m4_utcnow(),
            provenance={
                "adopted_from_library": True,
                **({"reference_purpose": purpose} if purpose else {}),
                **({"has_audio": adopted_has_audio} if adopted_has_audio is not None else {}),
                "library_asset_id": lib_ref.library_asset_id,
                "library_version_id": lib_ref.library_version_id,
                "rights_snapshot_hash": lib_ref.rights_snapshot_hash,
            },
        )
        m4_db.add(asset)
        m4_db.flush()
    else:
        asset.library_asset_id = lib_ref.library_asset_id
        asset.library_rights_id = lib_ref.rights_id
        asset.rights_status = lib_ref.rights_status
        asset.status = "promoted"
        if adopted_has_audio is not None:
            asset.provenance = {**(asset.provenance or {}), "has_audio": adopted_has_audio}
        if not asset.promoted_by:
            asset.promoted_by = actor
            asset.promoted_at = m4_utcnow()

    bound_shots: list[str] = []
    if req is not None:
        old_bound = req.bound_asset_version_id
        req.bound_asset_version_id = asset.id
        req.status = "bound"
        req.source_choice = "import_center"
        req.user_declined = False
        req.updated_at = m4_utcnow()
        confirmed = m4_db.scalar(
            select(M4StoryboardRevision)
            .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
            .order_by(M4StoryboardRevision.revision.desc())
            .limit(1)
        )
        if confirmed is not None and req.storyboard_revision_id == confirmed.id:
            if old_bound and old_bound != asset.id and req.shot_ids:
                for link in m4_db.scalars(
                    select(M4ShotAssetBinding).where(
                        M4ShotAssetBinding.shot_id.in_(req.shot_ids),
                        M4ShotAssetBinding.asset_version_id == old_bound,
                    )
                ).all():
                    m4_db.delete(link)
                m4_db.flush()
            rlabel = role_label.strip() or (
                f"{req.entity_name}" + (f"（{req.variant_name}）" if req.variant_name else "")
            )
            bound_shots = _bind_asset_to_shots(
                m4_db, project, asset, list(shot_ids or req.shot_ids or []), role_label=rlabel
            )
    elif shot_ids:
        bound_shots = _bind_asset_to_shots(
            m4_db,
            project,
            asset,
            list(shot_ids),
            role_label=role_label.strip() or eff_name,
        )

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_LIBRARY_VERSION_ADOPTED",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={
                "library_version_id": lib_ref.library_version_id,
                "library_asset_id": lib_ref.library_asset_id,
                "rights_snapshot_hash": lib_ref.rights_snapshot_hash,
                "requirement_id": req.id if req else None,
                "bound_shots": bound_shots,
            },
        )
    )
    return {
        "asset": _serialize_asset(asset),
        "requirement_id": req.id if req else None,
        "bound_shots": bound_shots,
    }


def _is_video_asset(asset: M4AssetVersion) -> bool:
    return asset.family == "reference_video" or str(asset.content_type or "").startswith("video/")


def _probe_settings(settings: Any) -> dict[str, str]:
    return {
        "ffprobe_path": str(getattr(settings, "ffprobe_path", "ffprobe") or "ffprobe"),
        "ffmpeg_path": str(getattr(settings, "ffmpeg_path", "ffmpeg") or "ffmpeg"),
    }


def _register_video_asset_version(
    m4_db: Session,
    project: M4Project,
    m4_root: Path,
    *,
    actor: str,
    entity_name: str,
    variant_name: str,
    requirement_id: str | None,
    filename: str,
    content: bytes,
    source_kind: str,
    provenance: dict[str, Any],
    platform_db: Session | None,
    settings: Any,
    derived_from_version_id: str | None = None,
) -> M4AssetVersion:
    """Store immutable video bytes, register them in the public library, and add one M4 version."""
    safe_name = safe_m4_filename(filename)
    content_type = verify_m4_media_bytes("video", safe_name, content)
    rel_path, digest, target = store_m4_bytes(m4_root, project.id, "assets", safe_name, content)
    info = probe_file(target, content_type=content_type, **_probe_settings(settings))
    if info.has_video is False:
        raise HTTPException(
            422,
            {
                "code": "M4_VIDEO_STREAM_MISSING",
                "message": "该文件不包含可解码的视频画面轨，无法作为视频参考。",
            },
        )
    lib_asset_id: str | None = None
    lib_version_id: str | None = None
    lib_rights_id: str | None = None
    rights_status = "local_unlinked"
    if platform_db is not None and settings is not None:
        lib_ref = register_uploaded_media_to_library(
            platform_db,
            settings,
            project_id=project.id,
            actor=actor,
            content=content,
            filename=safe_name,
            media_kind="video",
            family="reference_video",
            title=f"{entity_name}" + (f" ({variant_name})" if variant_name else ""),
            derived_from_version_id=derived_from_version_id,
            derivation=provenance.get("video_clip") if derived_from_version_id else None,
        )
        lib_asset_id = lib_ref.library_asset_id
        lib_version_id = lib_ref.library_version_id
        lib_rights_id = lib_ref.rights_id
        rights_status = lib_ref.rights_status
    asset = M4AssetVersion(
        project_id=project.id,
        requirement_id=requirement_id,
        family="reference_video",
        entity_name=entity_name,
        variant_name=variant_name,
        source_kind=source_kind,
        filename=safe_name,
        content_type=content_type,
        sha256=digest,
        byte_size=len(content),
        storage_path=rel_path,
        width=info.width,
        height=info.height,
        duration_s=info.duration_s,
        status="candidate",
        is_mock=False,
        library_asset_id=lib_asset_id,
        library_version_id=lib_version_id,
        library_rights_id=lib_rights_id,
        rights_status=rights_status,
        provenance={
            **provenance,
            "media_kind": "video",
            "probe_tool": info.tool,
            "decoded": info.decoded,
            **({"has_audio": bool(info.has_audio)} if info.has_audio is not None else {}),
            **({"library_version_id": lib_version_id} if lib_version_id else {}),
        },
    )
    m4_db.add(asset)
    m4_db.flush()
    return asset


def derive_m4_video_clip(
    m4_db: Session,
    platform_db: Session | None,
    settings: Any,
    m4_root: Path,
    project: M4Project,
    asset_id: str,
    *,
    actor: str,
    start_s: float | None = None,
    end_s: float | None = None,
    keep_audio: bool = False,
) -> dict[str, Any]:
    """Produce one immutable video-reference version from an existing video asset.

    The source file is never modified. A source without an audio track that is
    used whole is returned as-is (no copied bytes); an identical earlier
    derivation of the same source/window/audio policy is reused.
    """
    source = m4_db.get(M4AssetVersion, asset_id)
    if source is None or source.project_id != project.id:
        raise HTTPException(404, {"code": "M4_ASSET_NOT_FOUND", "message": "待裁剪的视频素材不存在。"})
    if not _is_video_asset(source):
        raise HTTPException(
            422,
            {"code": "M4_VIDEO_CLIP_SOURCE_INVALID", "message": "只有视频素材可以裁剪片段。"},
        )
    if source.is_mock:
        raise HTTPException(
            409,
            {"code": "M4_VIDEO_CLIP_SOURCE_MOCK", "message": "Mock 素材不得派生视频参考。"},
        )
    source_path, _source_ct = resolve_m4_asset_file(
        m4_db, m4_root, project, source.id, platform_db=platform_db, settings=settings
    )
    probe_kwargs = _probe_settings(settings)
    source_info = probe_file(source_path, content_type=source.content_type, **probe_kwargs)
    duration = source_info.duration_s if source_info.duration_s is not None else source.duration_s
    has_audio = bool(source_info.has_audio)
    window = resolve_video_clip_window(duration, start_s, end_s)
    if not video_clip_needs_derivation(
        duration_s=duration, has_audio=has_audio, window=window
    ):
        return {"asset": _serialize_asset(source), "reused_source": True, "reused_existing": False}

    kept_soundtrack = bool(keep_audio and has_audio)
    for row in m4_db.scalars(
        select(M4AssetVersion).where(
            M4AssetVersion.project_id == project.id,
            M4AssetVersion.source_kind == "video_clip",
        )
    ).all():
        clip = (row.provenance or {}).get("video_clip") if isinstance(row.provenance, dict) else None
        if not isinstance(clip, dict):
            continue
        if (
            clip.get("tool") == VIDEO_CLIP_TOOL_VERSION
            and clip.get("source_sha256") == source.sha256
            and clip.get("start_s") == window.start_s
            and clip.get("end_s") == window.end_s
            and bool(clip.get("keep_audio")) == kept_soundtrack
        ):
            return {"asset": _serialize_asset(row), "reused_source": False, "reused_existing": True}

    m4_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="m4-video-clip-", dir=m4_root) as tmp_dir:
        out_path = Path(tmp_dir) / "derived.mp4"
        clip_result = run_video_clip_derivation(
            src=source_path,
            dst=out_path,
            window=window,
            duration_s=float(duration or 0.0),
            has_audio=has_audio,
            keep_audio=keep_audio,
            ffmpeg_path=probe_kwargs["ffmpeg_path"],
        )
        out_info = probe_file(out_path, content_type="video/mp4", **probe_kwargs)
        verify_video_clip_output(
            window=window,
            expect_audio=kept_soundtrack,
            measured_duration_s=out_info.duration_s,
            measured_has_audio=out_info.has_audio,
        )
        content = out_path.read_bytes()

    stem = PurePosixPath(source.filename.replace("\\", "/")).stem or "video"
    tag = f"{int(round(window.start_s * 1000)):06d}-{int(round(window.end_s * 1000)):06d}"
    audio_tag = "sound" if kept_soundtrack else "mute"
    asset = _register_video_asset_version(
        m4_db,
        project,
        m4_root,
        actor=actor,
        entity_name=source.entity_name,
        variant_name=video_clip_variant_label(window, keep_audio=kept_soundtrack)[:120],
        requirement_id=source.requirement_id,
        filename=f"{stem[:80]}-clip-{tag}-{audio_tag}.mp4",
        content=content,
        source_kind="video_clip",
        provenance={
            "video_clip": {
                **clip_result,
                "source_asset_version_id": source.id,
                "source_sha256": source.sha256,
                **(
                    {"source_library_version_id": source.library_version_id}
                    if source.library_version_id
                    else {}
                ),
            }
        },
        platform_db=platform_db,
        settings=settings,
        derived_from_version_id=source.library_version_id,
    )
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_VIDEO_CLIP_DERIVED",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={
                "source_asset_version_id": source.id,
                "source_sha256": source.sha256,
                "sha256": asset.sha256,
                "start_s": window.start_s,
                "end_s": window.end_s,
                "keep_audio": kept_soundtrack,
            },
        )
    )
    return {"asset": _serialize_asset(asset), "reused_source": False, "reused_existing": False}


def adopt_m4_job_output_as_reference(
    m4_db: Session,
    platform_db: Session | None,
    settings: Any,
    m4_root: Path,
    project: M4Project,
    job_id: str,
    *,
    actor: str,
) -> dict[str, Any]:
    """Adopt one real passed shot output as a reusable video-reference version.

    The original render artifact stays where it is; the adopted bytes are a new
    immutable version with the job/shot/SHA provenance that produced them.
    """
    job = m4_db.get(M4Job, job_id)
    if job is None or job.project_id != project.id:
        raise HTTPException(404, {"code": "M4_JOB_NOT_FOUND", "message": "目标镜头任务不存在。"})
    if job.status != "PASSED" or not job.output_storage_path or not job.output_sha256:
        raise HTTPException(
            409,
            {
                "code": "M4_JOB_OUTPUT_NOT_PASSED",
                "message": "只有已通过质检并落盘的成片才能作为视频参考。",
            },
        )
    if str(job.provider or "").strip().lower() == "mock":
        raise HTTPException(
            409,
            {"code": "M4_JOB_OUTPUT_MOCK_FORBIDDEN", "message": "Mock 产物不得作为视频参考。"},
        )
    out_path = safe_m4_path(m4_root, job.output_storage_path)
    if not out_path.is_file():
        raise HTTPException(409, {"code": "M4_JOB_OUTPUT_FILE_MISSING", "message": "成片文件缺失，无法采用。"})
    content = out_path.read_bytes()
    digest = sha256_bytes(content)
    if digest != job.output_sha256:
        raise HTTPException(
            409,
            {"code": "M4_JOB_OUTPUT_SHA_MISMATCH", "message": "成片字节校验不一致，拒绝采用。"},
        )
    shot = m4_db.get(M4Shot, job.shot_id)
    shot_code = str(shot.shot_code) if shot is not None else "shot"

    for row in m4_db.scalars(
        select(M4AssetVersion).where(
            M4AssetVersion.project_id == project.id,
            M4AssetVersion.source_kind == "job_output_reuse",
        )
    ).all():
        if isinstance(row.provenance, dict) and row.provenance.get("reused_job_id") == job.id:
            if row.status != "promoted":
                promote_m4_asset(
                    m4_db, project, row.id, actor=actor, platform_db=platform_db, settings=settings
                )
            return {"asset": _serialize_asset(row), "reused_existing": True}

    suffix = PurePosixPath(out_path.name.replace("\\", "/")).suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm"}:
        suffix = ".mp4"
    asset = _register_video_asset_version(
        m4_db,
        project,
        m4_root,
        actor=actor,
        entity_name=f"{shot_code} 成片",
        variant_name="复用已生成镜头",
        requirement_id=None,
        filename=f"{shot_code}-job-{job.id[:8]}{suffix}",
        content=content,
        source_kind="job_output_reuse",
        provenance={
            "reused_job_id": job.id,
            "reused_shot_id": job.shot_id,
            "reused_shot_code": shot_code,
            "reused_output_sha256": job.output_sha256,
        },
        platform_db=platform_db,
        settings=settings,
    )
    promote_m4_asset(m4_db, project, asset.id, actor=actor, platform_db=platform_db, settings=settings)
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="materials",
            event_type="M4_JOB_OUTPUT_ADOPTED_AS_REFERENCE",
            entity_type="m4_asset_version",
            entity_id=asset.id,
            payload={
                "job_id": job.id,
                "shot_id": job.shot_id,
                "shot_code": shot_code,
                "output_sha256": job.output_sha256,
                "sha256": asset.sha256,
            },
        )
    )
    return {"asset": _serialize_asset(asset), "reused_existing": False}


def backfill_m4_project_assets(
    m4_db: Session,
    platform_db: Session,
    settings: Any,
    m4_root: Path,
    project: M4Project,
    *,
    actor: str = "migration",
) -> dict[str, Any]:
    """Losslessly backfill legacy M4AssetVersion files into the Public Asset Center."""
    assets = m4_db.scalars(
        select(M4AssetVersion)
        .where(M4AssetVersion.project_id == project.id)
        .order_by(M4AssetVersion.created_at.asc())
    ).all()
    migrated = 0
    skipped_video = 0
    items: list[dict[str, Any]] = []
    for asset in assets:
        if asset.storage_path.startswith("library:"):
            continue
        abs_path = safe_m4_path(m4_root, asset.storage_path)
        ref = backfill_m4_asset_to_library(
            platform_db,
            settings,
            m4_asset_id=asset.id,
            project_id=project.id,
            family=asset.family,
            entity_name=asset.entity_name,
            filename=asset.filename,
            content_type=asset.content_type,
            sha256=asset.sha256,
            abs_file_path=abs_path,
            status=asset.status,
            is_mock=bool(asset.is_mock),
            provenance=dict(asset.provenance or {}),
            existing_library_version_id=asset.library_version_id,
            actor=actor,
        )
        asset.library_asset_id = ref.library_asset_id
        asset.library_version_id = ref.library_version_id
        asset.library_rights_id = ref.rights_id
        asset.rights_status = ref.rights_status
        migrated += 1
        items.append(
            {
                "m4_asset_version_id": asset.id,
                "library_version_id": ref.library_version_id,
                "library_status": ref.status,
                "rights_status": ref.rights_status,
                "sha256": asset.sha256,
                "is_mock": bool(asset.is_mock),
            }
        )
    return {
        "total": len(assets),
        "migrated": migrated,
        "skipped_video": skipped_video,
        "items": items,
    }


def resolve_m4_asset_file(
    m4_db: Session,
    m4_root: Path,
    project: M4Project,
    asset_id: str,
    *,
    platform_db: Session | None = None,
    settings: Any = None,
) -> tuple[Path, str]:
    asset = m4_db.get(M4AssetVersion, asset_id)
    if asset is None or asset.project_id != project.id:
        raise HTTPException(404, {"code": "M4_ASSET_NOT_FOUND", "message": "素材不存在。"})
    if asset.storage_path.startswith("library:"):
        version_id = asset.library_version_id or asset.storage_path.split(":", 1)[1]
        if platform_db is None or settings is None:
            raise HTTPException(503, {"code": "M4_LIBRARY_CONTEXT_MISSING", "message": "缺少公共素材库上下文。"})
        path, content_type, _sha = resolve_library_version_file(
            platform_db,
            settings,
            version_id,
            expected_sha256=asset.sha256,
        )
        return path, content_type
    path = safe_m4_path(m4_root, asset.storage_path)
    if not path.is_file():
        raise HTTPException(404, {"code": "M4_ASSET_FILE_MISSING", "message": "素材文件缺失。"})
    return path, asset.content_type
