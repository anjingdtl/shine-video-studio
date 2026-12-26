"""Manual4 Stage 3 production scheduling, immutable execution snapshots, and job control."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.foundation.grouped_continuity import (
    boundary_revision_digest,
    derive_group_projection,
)
from shine.foundation.h3 import (
    LMS_SECOND_PASS_RECIPE,
    MAX_AUDIO_SLOTS,
    MAX_IMAGE_SLOTS,
    MAX_TOTAL_SLOTS,
    MAX_VIDEO_SLOTS,
    TAIL_LATENT_FRAMES,
    SecondPassConfig,
    hold_render_frames,
)
from shine.manual4.comfy.h3_adapter import (
    ACCELERATORS,
    GenerationStrategy,
    M4GraphCompileError,
    MotionLoraSpec,
    StyleLoraError,
    StyleLoraSpec,
    UpscaleConfig,
    apply_motion_lora_triggers,
    apply_style_lora_triggers,
    compile_m4_h3_workflow,
    evaluate_style_lora_selection,
    fl2va_machine_readiness_for_platform,
    has_specialized_motion_lora_intent,
    project_h3_motion_loras,
    project_strategy_for_shot_mode,
    resolve_shot_generation_mode,
    verified_variants_catalog,
)
from shine.manual4.h3.output_frame import frame_options, frame_size
from shine.manual4.h3.spec_review import evaluate_prompt_reference_alignment, review_h3_prompt
from shine.manual4.materials.service import _serialize_asset, reconcile_m4_confirmed_entities
from shine.manual4.prompts.service import (
    _serialize_prompt,
    build_shot_reference_manifest,
    ensure_stage1_prompt_drafts,
    manifest_digest,
    resolve_stage1_seed_prompt,
    shot_continuity_guide_slot,
    stage1_shot_payload_map,
    validate_frozen_prompt_for_shot,
)
from shine.manual4.status.readiness import evaluate_m4_readiness
from shine.manual4.storage.db import begin_m4_write
from shine.manual4.storage.models import (
    M4_ACTIVE_RUN_STATUSES,
    M4_IN_FLIGHT_JOB_STATUSES,
    M4AssetVersion,
    M4AuditEvent,
    M4EpisodePlan,
    M4ExecutionSnapshot,
    M4Job,
    M4JobAttempt,
    M4ManualPromptRevision,
    M4ProductionRun,
    M4Project,
    M4Shot,
    M4StoryboardRevision,
    m4_utcnow,
)


def _canonical_sha(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _job_elapsed_seconds(job: M4Job, attempts: list[M4JobAttempt] | None = None) -> int | None:
    if job.status not in {"PASSED", "FAILED", "NEEDS_REVIEW", "BLOCKED"}:
        return None
    if attempts:
        latest_att = attempts[-1]
        start = latest_att.submit_intent_at or latest_att.created_at or job.created_at
        end = latest_att.updated_at or job.updated_at
    else:
        start = job.created_at
        end = job.updated_at
    if start is None or end is None:
        return None
    return max(0, round((end - start).total_seconds()))


def _serialize_job(
    job: M4Job, attempts: list[M4JobAttempt] | None = None, *, execution: dict | None = None,
) -> dict[str, Any]:
    return {
        "id": job.id,
        "run_id": job.run_id,
        "episode_id": job.episode_id,
        "shot_id": job.shot_id,
        "shot_revision": job.shot_revision,
        "ordinal": job.ordinal,
        "idempotency_key": job.idempotency_key,
        "prompt_revision_id": job.prompt_revision_id,
        "prompt_sha256": job.prompt_sha256,
        "reference_manifest_sha256": job.reference_manifest_sha256,
        "target_seconds": job.target_seconds,
        "continuity_mode": job.continuity_mode,
        "previous_job_id": job.previous_job_id,
        "anchor_job_id": getattr(job, "anchor_job_id", None),
        "execution_generation": int(getattr(job, "execution_generation", 1) or 1),
        "provider": job.provider,
        "status": job.status,
        "state_version": job.state_version,
        "attempt_count": job.attempt_count,
        "output_storage_path": job.output_storage_path,
        "output_sha256": job.output_sha256,
        "output_bytes": job.output_bytes,
        "measured_duration_s": job.measured_duration_s,
        "measured_width": job.measured_width,
        "measured_height": job.measured_height,
        "measured_fps": job.measured_fps,
        "qc_result": job.qc_result,
        "failure_code": job.failure_code,
        "failure_detail": job.failure_detail,
        "elapsed_seconds": _job_elapsed_seconds(job, attempts),
        "execution": {
            key: execution.get(key)
            for key in ("generation_mode", "variant_id", "accelerator_id", "effective_strategy_sha256",
                        "motion_loras", "motion_lora_resolution", "motion_lora_preset")
        } if execution else None,
        "media_url": (
            f"/api/v1/manual4/projects/{job.project_id}/jobs/{job.id}/media"
            if job.output_storage_path
            else None
        ),
        "attempts": [
            {
                "id": a.id,
                "attempt_no": a.attempt_no,
                "status": a.status,
                "prompt_id": a.prompt_id,
                "prompt_graph_sha256": a.prompt_graph_sha256,
                "error_code": a.error_code,
                "error_detail": a.error_detail,
                "created_at": a.created_at,
            }
            for a in (attempts or [])
        ],
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }


def _serialize_run(
    run: M4ProductionRun,
    jobs: list[dict[str, Any]],
    *,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": run.id,
        "project_id": run.project_id,
        "storyboard_revision_id": getattr(run, "storyboard_revision_id", None),
        "execution_generation": int(getattr(run, "execution_generation", 1) or 1),
        "execution_snapshot_id": run.execution_snapshot_id,
        "idempotency_key": run.idempotency_key,
        "scope_kind": run.scope_kind,
        "scope_target_ids": run.scope_target_ids,
        "provider": run.provider,
        "config": config,
        "status": run.status,
        "worker_id": run.worker_id,
        "lease_id": run.lease_id,
        "lease_owner": run.lease_owner,
        "error_code": run.error_code,
        "error_detail": run.error_detail,
        "jobs": jobs,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
    }


def _m4_shot_mode_settings(shot: M4Shot) -> tuple[str | None, dict[str, str], str]:
    span = shot.source_span if isinstance(shot.source_span, dict) else {}
    raw_override = str(span.get("generation_mode_override") or "").strip()
    override = raw_override if raw_override in {"Ref2VA", "I2VA", "L2VA", "FL2VA"} else None
    raw_roles = span.get("frame_roles") if isinstance(span.get("frame_roles"), dict) else {}
    frame_roles = {
        str(k): str(v)
        for k, v in raw_roles.items()
        if str(v) in {"first_frame", "last_frame"}
    }
    raw_tail_cm = str(span.get("tail_continuity_mode") or "auto").strip().lower()
    tail_cm = raw_tail_cm if raw_tail_cm in {"auto", "next_first_frame", "off"} else "auto"
    return override, frame_roles, tail_cm


def _m4_motion_settings(shot: M4Shot, payload: dict | None = None) -> tuple[Any, str]:
    span = shot.source_span if isinstance(shot.source_span, dict) else {}
    metadata = {**(payload or {}), **span}
    camera = metadata.get("camera")
    intent = {**metadata, **camera} if isinstance(camera, dict) else camera or metadata
    return intent, str(span.get("motion_lora_preset") or "auto")


def _m4_visible_characters(shot: M4Shot, manifest: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for item in manifest:
        if item.get("use_as") == "image" and str(item.get("family") or "").lower() == "character":
            label = str(item.get("entity_name") or item.get("role_label") or "").strip()
            if label and label not in names:
                names.append(label)
    for req in (shot.requested_assets or []):
        if isinstance(req, dict) and str(req.get("family") or "").lower() == "character":
            label = str(req.get("entity_name") or req.get("name") or "").strip()
            if label and label not in names:
                names.append(label)
    return names


def resolve_m4_opening_guide(
    manifest: list[dict[str, Any]],
    frame_roles: dict[str, str] | None,
    *,
    mode: str,
    holds_tail: bool,
) -> dict[str, Any]:
    """Resolve a user-bound opening first-frame guide once for state, preview and freeze.

    ``slot`` is 1-based in the worker's real image upload order (non-continuity ``use_as == "image"``
    entries of the frozen manifest, identical to ``image_slot`` and ``reference_image_N``). The
    image stays in Ref2VA ``ref_images`` too, so ``<Subject k>`` / ``<Picture k>`` labels never shift.
    Multiple images competing for ``first_frame`` in a non-holding Ref2VA shot yield a named conflict
    instead of silently picking the first one. FL2VA-family modes keep native keyframe semantics
    (``MiniMaxH3ImageToVideo``), never Ref2VA AddGuide mixing.
    """
    roles = frame_roles if isinstance(frame_roles, dict) else {}
    images = [m for m in manifest if m.get("use_as") == "image" and not m.get("is_continuity_slot")]
    candidates: list[dict[str, Any]] = []
    for slot, item in enumerate(images, 1):
        vid = str(item.get("asset_version_id") or "")
        if roles.get(vid) == "first_frame":
            candidates.append(
                {
                    "slot": slot,
                    "asset_version_id": vid,
                    "h3_label": item.get("h3_label"),
                    "image_slot": item.get("image_slot"),
                }
            )
    # An explicit first-frame intent whose picture is no longer bound is named, never dropped:
    # the person asked for a guide and would otherwise get an unguided take with no word about it.
    bound_ids = {str(m.get("asset_version_id") or "") for m in images}
    unbound_first = sorted(
        vid for vid, role in roles.items() if role == "first_frame" and vid and vid not in bound_ids
    )
    slot_out: int | None = None
    conflict: dict[str, Any] | None = None
    suppressed_reason: str | None = None
    if not candidates and unbound_first and mode == "Ref2VA":
        conflict = {
            "code": "M4_GUIDE_ASSET_UNBOUND",
            "message": "指定为首帧引导的图片已不在本镜的绑定图片里：请重新绑定这张图，或清掉它的首帧用途。",
            "missing_asset_version_ids": unbound_first,
        }
    if candidates:
        if mode == "Ref2VA" and not holds_tail:
            if len(candidates) == 1:
                slot_out = int(candidates[0]["slot"])
            else:
                conflict = {
                    "code": "M4_GUIDE_MULTIPLE_CANDIDATES",
                    "message": "多张图片同时标记为首帧引导，请只保留一张引导图，或把其余改为普通参考。",
                    "candidates": candidates,
                }
        elif holds_tail:
            suppressed_reason = "latent_hold"
        else:
            suppressed_reason = f"native_mode:{mode}"
    return {
        "slot": slot_out,
        "asset_version_id": candidates[0]["asset_version_id"] if slot_out is not None else None,
        "placement": "guide_frame_0" if slot_out is not None else "reference",
        "requested_placement": "guide_frame_0" if candidates else "reference",
        "h3_label": candidates[0]["h3_label"] if slot_out is not None else None,
        "first_frame_candidates": candidates,
        "conflict": conflict,
        "suppressed_reason": suppressed_reason,
    }


def _explicit_ref2va_first_frame_slot(
    manifest: list[dict[str, Any]], frame_roles: dict[str, str], *, mode: str, holds_tail: bool,
) -> int | None:
    """Resolve a user-bound opening image in the worker's frozen image upload order."""
    return resolve_m4_opening_guide(manifest, frame_roles, mode=mode, holds_tail=holds_tail)["slot"]


def m4_boundary_token_entries(shots: list[M4Shot]) -> list[dict[str, Any]]:
    """Effective ordered boundary facts hashed into ``boundary_revision``."""
    entries: list[dict[str, Any]] = []
    for s in shots:
        override, frame_roles, _tail_cm = _m4_shot_mode_settings(s)
        entries.append(
            {
                "id": s.id,
                "shot_code": s.shot_code,
                "episode_id": s.episode_id,
                "shot_no": s.shot_no,
                "revision": s.revision,
                "continuity_mode": s.continuity_mode,
                "anchor_shot_id": s.anchor_shot_id,
                "carry_prev_tail": bool(s.carry_prev_tail),
                "generation_mode_override": override,
                "frame_roles": frame_roles,
            }
        )
    return entries


def m4_boundary_revision(shots: list[M4Shot]) -> str:
    return boundary_revision_digest(m4_boundary_token_entries(shots))


def _resolve_m4_shot_mode(
    shot: M4Shot,
    manifest: list[dict[str, Any]],
    *,
    prev_shot: M4Shot | None,
    prev_manifest: list[dict[str, Any]] | None,
    has_continuity_source: bool,
    fl2va_ready: bool,
    has_next_first_frame_source: bool = False,
    next_shot_code: str | None = None,
):
    override, frame_roles, tail_cm = _m4_shot_mode_settings(shot)
    img_items = [m for m in manifest if m.get("use_as") == "image"]
    aud_items = [m for m in manifest if m.get("use_as") == "audio"]
    vid_items = [m for m in manifest if m.get("use_as") == "video"]
    char_imgs = [m for m in img_items if str(m.get("family") or "").lower() == "character"]
    scene_imgs = [m for m in img_items if str(m.get("family") or "").lower() in {"scene", "location"}]
    first_id = next(
        (
            str(m.get("asset_version_id"))
            for m in img_items
            if frame_roles.get(str(m.get("asset_version_id"))) == "first_frame"
        ),
        None,
    )
    last_id = next(
        (
            str(m.get("asset_version_id"))
            for m in img_items
            if frame_roles.get(str(m.get("asset_version_id"))) == "last_frame"
        ),
        None,
    )
    visible = _m4_visible_characters(shot, manifest)
    prev_visible = (
        _m4_visible_characters(prev_shot, prev_manifest or [])
        if prev_shot is not None
        else None
    )
    fallback_first_id = (
        str(scene_imgs[0].get("asset_version_id"))
        if len(scene_imgs) == 1
        else (str(img_items[0].get("asset_version_id")) if img_items else None)
    )
    resolution = resolve_shot_generation_mode(
        explicit_mode=override,
        fl2va_ready=fl2va_ready,
        visible_subjects=visible,
        explicitly_empty=(len(visible) == 0),
        has_audio_reference=bool(aud_items),
        has_video_reference=bool(vid_items),
        subject_count=len(char_imgs),
        picture_count=len([
            m for m in img_items
            if str(m.get("family") or "").lower() != "continuity" and m not in char_imgs
        ]),
        scene_picture_count=len(scene_imgs),
        first_frame_bound=first_id is not None,
        last_frame_bound=last_id is not None,
        continuity_mode=shot.continuity_mode,
        has_continuity_source=has_continuity_source,
        tail_continuity_mode=tail_cm,
        has_next_first_frame_source=has_next_first_frame_source,
        next_shot_code=next_shot_code,
        previous_visible_subjects=prev_visible,
        first_frame_asset_id=first_id or fallback_first_id,
        last_frame_asset_id=last_id,
    )
    return resolution, override or "auto", frame_roles, tail_cm


def get_production_state(
    m4_db: Session,
    project: M4Project,
    *,
    platform_db: Session | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    reconcile_m4_confirmed_entities(m4_db, project)
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    episodes_data: list[dict[str, Any]] = []
    if confirmed is not None:
        episodes = m4_db.scalars(
            select(M4EpisodePlan)
            .where(M4EpisodePlan.storyboard_revision_id == confirmed.id)
            .order_by(M4EpisodePlan.episode_no)
        ).all()
        shots = m4_db.scalars(
            select(M4Shot)
            .where(M4Shot.storyboard_revision_id == confirmed.id)
            .order_by(M4Shot.episode_id, M4Shot.shot_no)
        ).all()
        stage1_payload_map = stage1_shot_payload_map(confirmed)
        ensure_stage1_prompt_drafts(
            m4_db,
            project,
            confirmed,
            shots,
            actor="stage1-sync",
            shot_payload_by_code=stage1_payload_map,
            allow_summary_fallback=False,
            preserve_invalidated=True,
        )
        shot_ids = [s.id for s in shots]
        prompts_by_shot: dict[str, list[M4ManualPromptRevision]] = {}
        latest_job_by_shot: dict[str, M4Job] = {}
        if shot_ids:
            for pr in m4_db.scalars(
                select(M4ManualPromptRevision)
                .where(M4ManualPromptRevision.shot_id.in_(shot_ids))
                .order_by(M4ManualPromptRevision.revision.desc())
            ).all():
                prompts_by_shot.setdefault(pr.shot_id, []).append(pr)
            for job in m4_db.scalars(
                select(M4Job)
                .where(M4Job.project_id == project.id, M4Job.shot_id.in_(shot_ids))
                .order_by(M4Job.created_at.desc(), M4Job.ordinal.desc())
            ).all():
                latest_job_by_shot.setdefault(job.shot_id, job)

        latest_job_attempts: dict[str, list[M4JobAttempt]] = {}
        execution_by_run: dict[str, dict[str, dict]] = {}
        if latest_job_by_shot:
            latest_run_ids = {job.run_id for job in latest_job_by_shot.values()}
            for run_id, items in m4_db.execute(
                select(M4ProductionRun.id, M4ExecutionSnapshot.items_json)
                .join(M4ExecutionSnapshot, M4ExecutionSnapshot.id == M4ProductionRun.execution_snapshot_id)
                .where(M4ProductionRun.id.in_(latest_run_ids))
            ):
                execution_by_run[run_id] = {item["shot_id"]: item for item in (items or [])}
            lj_ids = [j.id for j in latest_job_by_shot.values()]
            for att in m4_db.scalars(
                select(M4JobAttempt)
                .where(M4JobAttempt.job_id.in_(lj_ids))
                .order_by(M4JobAttempt.attempt_no.asc())
            ).all():
                latest_job_attempts.setdefault(att.job_id, []).append(att)

        fl2va_readiness = fl2va_machine_readiness_for_platform(platform_db, settings)
        fl2va_ready = bool(fl2va_readiness.get("available"))
        shots_by_ep: dict[str, list[dict[str, Any]]] = {}
        manifest_by_shot_id: dict[str, list[dict[str, Any]]] = {}
        prev_shot_by_ep: dict[str, M4Shot] = {}
        next_shot_by_id: dict[str, M4Shot | None] = {}
        for idx_s, s_row in enumerate(shots):
            next_shot_by_id[s_row.id] = (
                shots[idx_s + 1]
                if idx_s + 1 < len(shots) and shots[idx_s + 1].episode_id == s_row.episode_id
                else None
            )
        for sh in shots:
            manifest = build_shot_reference_manifest(m4_db, sh)
            manifest_by_shot_id[sh.id] = manifest
            prev_sh = prev_shot_by_ep.get(sh.episode_id)
            prev_shot_by_ep[sh.episode_id] = sh
            next_sh = next_shot_by_id.get(sh.id)
            next_first_job, next_first_info = resolve_m4_next_first_frame_source(
                m4_db, sh, next_shot=next_sh
            )
            mode_res, mode_override, frame_roles, tail_cm = _resolve_m4_shot_mode(
                sh,
                manifest,
                prev_shot=prev_sh,
                prev_manifest=manifest_by_shot_id.get(prev_sh.id) if prev_sh else None,
                has_continuity_source=(sh.continuity_mode == "last_frame" and prev_sh is not None),
                fl2va_ready=fl2va_ready,
                has_next_first_frame_source=(next_first_job is not None),
                next_shot_code=(next_sh.shot_code if next_sh is not None else None),
            )
            guide_slot = shot_continuity_guide_slot(m4_db, sh, manifest)
            opening_guide = resolve_m4_opening_guide(
                manifest,
                frame_roles,
                mode=mode_res.mode.value,
                holds_tail=bool(mode_res.holds_tail_latent),
            )
            revs = prompts_by_shot.get(sh.id, [])
            frozen = next((r for r in revs if r.status == "FROZEN"), None)
            draft = next((r for r in revs if r.status == "DRAFT"), None)
            invalidated = next((r for r in revs if r.status == "INVALIDATED"), None)
            active_prompt = frozen or draft or invalidated
            editing_prompt = draft or active_prompt
            live_alignment = evaluate_prompt_reference_alignment(
                editing_prompt.prompt_text if editing_prompt else "",
                manifest,
                mode="Ref2VA",
                continuity_guide_slot=guide_slot,
            )

            def _with_live_warnings(
                row: M4ManualPromptRevision | None,
                *,
                _sh: M4Shot = sh,
                _manifest: list[dict[str, Any]] = manifest,
                _guide_slot: int | None = guide_slot,
            ) -> dict[str, Any] | None:
                if row is None:
                    return None
                data = _serialize_prompt(row)
                data["warnings"] = review_h3_prompt(
                    row.prompt_text,
                    mode="Ref2VA",
                    dialogue=_sh.dialogue,
                    duration_s=_sh.target_seconds,
                    reference_manifest=_manifest,
                    continuity_guide_slot=_guide_slot,
                )
                return data

            valid_frozen, invalid_reason = validate_frozen_prompt_for_shot(m4_db, sh, frozen or invalidated)
            lj = latest_job_by_shot.get(sh.id)
            seed_text, seed_origin = resolve_stage1_seed_prompt(stage1_payload_map.get(sh.shot_code), sh)
            is_fl2va_preview = mode_res.mode.value in {"I2VA", "L2VA", "FL2VA"}
            projection = project_strategy_for_shot_mode(GenerationStrategy(), mode_res.mode.value)
            motion_intent, motion_preset = _m4_motion_settings(sh, stage1_payload_map.get(sh.shot_code))
            shots_by_ep.setdefault(sh.episode_id, []).append(
                {
                    "id": sh.id,
                    "episode_id": sh.episode_id,
                    "shot_no": sh.shot_no,
                    "shot_code": sh.shot_code,
                    "revision": sh.revision,
                    "target_seconds": sh.target_seconds,
                    "summary": sh.summary,
                    "dialogue": sh.dialogue,
                    "aspect_ratio": sh.aspect_ratio,
                    "continuity_mode": sh.continuity_mode,
                    "tail_continuity_mode": tail_cm,
                    "next_first_frame_source": next_first_info,
                    "generation_mode_override": mode_override,
                    "motion_lora_preset": motion_preset,
                    "motion_lora_resolution": project_h3_motion_loras(
                        motion_intent, explicit_preset=motion_preset, generation_mode=mode_res.mode.value,
                        db=platform_db, settings=settings,
                    ),
                    "resolved_generation_mode": mode_res.mode.value,
                    "mode_resolution": mode_res.to_dict(),
                    "effective_variant_id": projection.variant_id if is_fl2va_preview else None,
                    "effective_accelerator_id": projection.accelerator_id if is_fl2va_preview else None,
                    "second_pass_supported": not is_fl2va_preview,
                    "frame_roles": frame_roles,
                    "anchor_shot_id": sh.anchor_shot_id,
                    "carry_prev_tail": bool(sh.carry_prev_tail),
                    "blocking_anchor": str(sh.blocking_anchor or ""),
                    "first_frame_guide_slot": opening_guide["slot"],
                    "opening_guide": opening_guide,
                    "latent_hold_frames": int(TAIL_LATENT_FRAMES if mode_res.holds_tail_latent else 0),
                    "pre_roll_s": 0.0,
                    "stage1_source_prompt": seed_text or None,
                    "stage1_prompt_origin": (
                        seed_origin if seed_origin in {"source_prompt", "storyboard_summary"} else None
                    ),
                    "reference_manifest": manifest,
                    "reference_manifest_sha256": manifest_digest(manifest),
                    "prompt_reference_alignment": live_alignment,
                    "frozen_prompt": _with_live_warnings(frozen),
                    "draft_prompt": _with_live_warnings(draft),
                    "active_prompt": _with_live_warnings(active_prompt),
                    "prompt_valid_for_run": valid_frozen,
                    "prompt_invalid_reason": invalid_reason,
                    "latest_job": _serialize_job(
                        lj, latest_job_attempts.get(lj.id, []),
                        execution=execution_by_run.get(lj.run_id, {}).get(lj.shot_id),
                    ) if lj else None,
                }
            )
        for ep in episodes:
            ep_shot_dicts = shots_by_ep.get(ep.id, [])
            proj = derive_group_projection(
                [
                    {
                        "shot_key": d["id"],
                        "shot_code": d["shot_code"],
                        "reads_tail": bool(d["latent_hold_frames"]),
                        "has_source": bool(d["latent_hold_frames"]),
                        "uses_prev_still": d["continuity_mode"] == "same_scene_cut",
                        "uses_prev_video": bool(d["continuity_mode"] == "same_scene_cut" and d["carry_prev_tail"]),
                        "source_kind": (
                            "same_scene_anchor_and_tail"
                            if d["continuity_mode"] == "same_scene_cut" and d["carry_prev_tail"]
                            else "same_scene_anchor" if d["continuity_mode"] == "same_scene_cut" else ""
                        ),
                        "opening_note": "引导第 0 帧" if d.get("first_frame_guide_slot") is not None else "",
                    }
                    for d in ep_shot_dicts
                ]
            )
            for d, g in zip(ep_shot_dicts, proj, strict=True):
                d["continuity_group"] = g
            episodes_data.append(
                {
                    "id": ep.id,
                    "episode_no": ep.episode_no,
                    "episode_code": ep.episode_code,
                    "title": ep.title,
                    "planned_total_seconds": ep.planned_total_seconds,
                    "shots": ep_shot_dicts,
                }
            )

    runs = m4_db.scalars(
        select(M4ProductionRun)
        .where(M4ProductionRun.project_id == project.id)
        .order_by(M4ProductionRun.created_at.desc())
        .limit(10)
    ).all()
    run_ids = [r.id for r in runs]
    snap_config_by_id: dict[str, dict[str, Any]] = {}
    snap_items_by_id: dict[str, dict[str, dict]] = {}
    snap_ids = [r.execution_snapshot_id for r in runs if r.execution_snapshot_id]
    if snap_ids:
        for snap in m4_db.scalars(
            select(M4ExecutionSnapshot).where(M4ExecutionSnapshot.id.in_(snap_ids))
        ).all():
            snap_config_by_id[snap.id] = dict(snap.config_json or {})
            snap_items_by_id[snap.id] = {item["shot_id"]: item for item in (snap.items_json or [])}
    snapshot_id_by_run = {run.id: run.execution_snapshot_id for run in runs}
    jobs_by_run: dict[str, list[dict[str, Any]]] = {}
    if run_ids:
        jobs = m4_db.scalars(
            select(M4Job).where(M4Job.run_id.in_(run_ids)).order_by(M4Job.ordinal.asc())
        ).all()
        job_ids = [j.id for j in jobs]
        attempts_by_job: dict[str, list[M4JobAttempt]] = {}
        if job_ids:
            for att in m4_db.scalars(
                select(M4JobAttempt)
                .where(M4JobAttempt.job_id.in_(job_ids))
                .order_by(M4JobAttempt.attempt_no.asc())
            ).all():
                attempts_by_job.setdefault(att.job_id, []).append(att)
        for j in jobs:
            jobs_by_run.setdefault(j.run_id, []).append(_serialize_job(
                j, attempts_by_job.get(j.id, []),
                execution=snap_items_by_id.get(snapshot_id_by_run.get(j.run_id), {}).get(j.shot_id),
            ))

    verdict = evaluate_m4_readiness(m4_db, project)
    from shine.foundation.environment import h3_strategy_options

    opts = h3_strategy_options(platform_db, settings)
    acc_by_id = {row["accelerator_id"]: row for row in (opts.get("accelerators") or [])}
    accelerators_out = []
    for k, v in ACCELERATORS.items():
        live_acc = acc_by_id.get(k) or {}
        accelerators_out.append({
            "id": k,
            **v,
            "verified": live_acc.get("verified", v.get("requires_pdd") is not None),
            "unverified_reason": live_acc.get("unverified_reason"),
            "blockers": live_acc.get("blockers") or [],
            **{key: live_acc[key] for key in ("providers", "variant_ids", "note") if key in live_acc},
        })
    promoted_assets = [
        _serialize_asset(a)
        for a in m4_db.scalars(
            select(M4AssetVersion)
            .where(M4AssetVersion.project_id == project.id, M4AssetVersion.status == "promoted")
            .order_by(M4AssetVersion.created_at.desc())
        ).all()
    ]
    return {
        "confirmed_revision": {"id": confirmed.id, "revision": confirmed.revision} if confirmed else None,
        "boundary_revision": m4_boundary_revision(list(shots)) if confirmed else None,
        "promoted_assets": promoted_assets,
        "episodes": episodes_data,
        "runs": [
            _serialize_run(
                r,
                jobs_by_run.get(r.id, []),
                config=snap_config_by_id.get(r.execution_snapshot_id),
            )
            for r in runs
        ],
        "options": {
            "variants": verified_variants_catalog(),
            "accelerators": accelerators_out,
            "render_backends": opts.get("render_backends") or [],
            "fl2va": opts.get("fl2va"),
            "second_pass": opts.get("second_pass"),
            "upscale": opts.get("upscale") or [],
            "reference_loaders": opts.get("reference_loaders"),
            "optional_capabilities": opts.get("optional_capabilities"),
            "frames": frame_options(),
        },
        "slot_limits": {
            "image": MAX_IMAGE_SLOTS,
            "audio": MAX_AUDIO_SLOTS,
            "video": MAX_VIDEO_SLOTS,
            "total": MAX_TOTAL_SLOTS,
        },
        "readiness": verdict.model_dump(),
    }


def _latest_matching_passed_m4_job(m4_db: Session, target_shot: M4Shot) -> M4Job | None:
    target_prompt = m4_db.scalar(
        select(M4ManualPromptRevision)
        .where(
            M4ManualPromptRevision.shot_id == target_shot.id,
            M4ManualPromptRevision.status == "FROZEN",
        )
        .order_by(M4ManualPromptRevision.revision.desc())
        .limit(1)
    )
    ok_prompt, _ = validate_frozen_prompt_for_shot(m4_db, target_shot, target_prompt)
    target_manifest_sha = manifest_digest(build_shot_reference_manifest(m4_db, target_shot))
    candidates = m4_db.scalars(
        select(M4Job)
        .where(
            M4Job.shot_id == target_shot.id,
            M4Job.status == "PASSED",
            M4Job.shot_revision == target_shot.revision,
        )
        .order_by(M4Job.created_at.desc())
    ).all()
    for cand in candidates:
        if (
            ok_prompt
            and target_prompt is not None
            and (cand.prompt_sha256 == target_prompt.prompt_sha256 or cand.prompt_revision_id == target_prompt.id)
            and cand.reference_manifest_sha256 == target_manifest_sha
            and cand.output_storage_path
        ):
            return cand
    return None


def resolve_m4_same_scene_cut_sources(
    m4_db: Session,
    shot: M4Shot,
    *,
    explicit_anchor_job_id: str | None = None,
    explicit_previous_job_id: str | None = None,
) -> tuple[M4Job | None, M4Job | None]:
    """Resolve ``(anchor_job, prev_tail_job)`` for a ``same_scene_cut`` M4Shot."""
    if shot.continuity_mode != "same_scene_cut":
        return None, None
    prev_shot = m4_db.scalar(
        select(M4Shot)
        .where(
            M4Shot.storyboard_revision_id == shot.storyboard_revision_id,
            M4Shot.episode_id == shot.episode_id,
            M4Shot.shot_no < shot.shot_no,
        )
        .order_by(M4Shot.shot_no.desc())
        .limit(1)
    )
    anchor_shot: M4Shot | None = None
    if shot.anchor_shot_id:
        cand = m4_db.get(M4Shot, shot.anchor_shot_id)
        if (
            cand is None
            or cand.storyboard_revision_id != shot.storyboard_revision_id
            or cand.episode_id != shot.episode_id
            or cand.shot_no >= shot.shot_no
        ):
            raise HTTPException(
                409,
                {
                    "code": "M4_CONTINUITY_SOURCE_INVALID",
                    "message": "指定的同场景定场锚点镜无效或不是同集前序镜头。",
                },
            )
        anchor_shot = cand
    else:
        anchor_shot = prev_shot
    if anchor_shot is None:
        return None, None

    if explicit_anchor_job_id is not None:
        anchor_job = m4_db.get(M4Job, explicit_anchor_job_id)
        if (
            anchor_job is None
            or anchor_job.project_id != shot.project_id
            or anchor_job.episode_id != shot.episode_id
            or anchor_job.status != "PASSED"
            or not anchor_job.output_storage_path
        ):
            raise HTTPException(
                409,
                {
                    "code": "M4_CONTINUITY_SOURCE_INVALID",
                    "message": "指定的同场景定场源任务无效、非同一集或未通过质检。",
                },
            )
    else:
        anchor_job = _latest_matching_passed_m4_job(m4_db, anchor_shot)
        if anchor_job is None:
            raise HTTPException(
                409,
                {
                    "code": "M4_CONTINUITY_SOURCE_MISSING",
                    "message": (
                        f"同场景定场镜 {anchor_shot.shot_code} 尚未产出匹配当前版本的通过成片，"
                        "无法按 same_scene_cut 切镜。"
                    ),
                },
            )

    prev_tail_job: M4Job | None = None
    if shot.carry_prev_tail and prev_shot is not None and prev_shot.id != anchor_shot.id:
        if explicit_previous_job_id is not None and explicit_previous_job_id != anchor_job.id:
            prev_tail_job = m4_db.get(M4Job, explicit_previous_job_id)
            if (
                prev_tail_job is None
                or prev_tail_job.project_id != shot.project_id
                or prev_tail_job.episode_id != shot.episode_id
                or prev_tail_job.status != "PASSED"
                or not prev_tail_job.output_storage_path
            ):
                raise HTTPException(
                    409,
                    {
                        "code": "M4_CONTINUITY_SOURCE_INVALID",
                        "message": "指定的上一镜尾段源任务无效、非同一集或未通过质检。",
                    },
                )
        else:
            prev_tail_job = _latest_matching_passed_m4_job(m4_db, prev_shot)
            if prev_tail_job is None:
                raise HTTPException(
                    409,
                    {
                        "code": "M4_CONTINUITY_SOURCE_MISSING",
                        "message": (
                            f"上一镜 {prev_shot.shot_code} 尚未产出匹配当前版本的通过成片，"
                            "无法为 carry_prev_tail=true 派生尾段参考。"
                        ),
                    },
                )
    return anchor_job, prev_tail_job


def resolve_m4_continuity_source_job(
    m4_db: Session,
    shot: M4Shot,
    *,
    explicit_previous_job_id: str | None = None,
) -> M4Job | None:
    """Single adjudicator for the verified preceding job backing a ``last_frame`` shot.

    Returns ``None`` when ``continuity_mode != 'last_frame'`` or when the shot
    is the first shot of its episode.  Raises ``M4_CONTINUITY_SOURCE_INVALID`` or
    ``M4_CONTINUITY_SOURCE_MISSING`` when a prior shot exists in the episode but
    has no current matching PASSED output yet.
    """
    if shot.continuity_mode != "last_frame":
        return None
    if explicit_previous_job_id is not None:
        explicit_prev = m4_db.get(M4Job, explicit_previous_job_id)
        if (
            explicit_prev is None
            or explicit_prev.project_id != shot.project_id
            or explicit_prev.episode_id != shot.episode_id
            or explicit_prev.status != "PASSED"
            or not explicit_prev.output_storage_path
        ):
            raise HTTPException(
                409,
                {
                    "code": "M4_CONTINUITY_SOURCE_INVALID",
                    "message": "指定的续帧源任务无效、非同一集或未通过质检。",
                },
            )
        return explicit_prev

    prev_shot = m4_db.scalar(
        select(M4Shot)
        .where(
            M4Shot.storyboard_revision_id == shot.storyboard_revision_id,
            M4Shot.episode_id == shot.episode_id,
            M4Shot.shot_no < shot.shot_no,
        )
        .order_by(M4Shot.shot_no.desc())
        .limit(1)
    )
    if prev_shot is None:
        return None

    prev_prompt = m4_db.scalar(
        select(M4ManualPromptRevision)
        .where(
            M4ManualPromptRevision.shot_id == prev_shot.id,
            M4ManualPromptRevision.status == "FROZEN",
        )
        .order_by(M4ManualPromptRevision.revision.desc())
        .limit(1)
    )
    ok_prev_prompt, _ = validate_frozen_prompt_for_shot(m4_db, prev_shot, prev_prompt)
    prev_manifest_sha = manifest_digest(build_shot_reference_manifest(m4_db, prev_shot))
    candidates = m4_db.scalars(
        select(M4Job)
        .where(
            M4Job.shot_id == prev_shot.id,
            M4Job.status == "PASSED",
            M4Job.shot_revision == prev_shot.revision,
        )
        .order_by(M4Job.created_at.desc())
    ).all()
    for cand in candidates:
        if (
            ok_prev_prompt
            and prev_prompt is not None
            and (cand.prompt_sha256 == prev_prompt.prompt_sha256 or cand.prompt_revision_id == prev_prompt.id)
            and cand.reference_manifest_sha256 == prev_manifest_sha
            and cand.output_storage_path
        ):
            return cand

    raise HTTPException(
        409,
        {
            "code": "M4_CONTINUITY_SOURCE_MISSING",
            "message": (
                f"上一镜 {prev_shot.shot_code} 尚未产出匹配当前版本的通过成片，"
                "无法按 last_frame 续帧。"
            ),
        },
    )


def resolve_m4_next_first_frame_source(
    m4_db: Session,
    shot: M4Shot,
    *,
    next_shot: M4Shot | None = None,
) -> tuple[M4Job | None, dict[str, Any]]:
    """Single adjudicator for the verified succeeding shot's PASSED job backing FL2VA last-frame bridging."""
    if next_shot is None:
        next_shot = m4_db.scalar(
            select(M4Shot)
            .where(
                M4Shot.storyboard_revision_id == shot.storyboard_revision_id,
                M4Shot.episode_id == shot.episode_id,
                M4Shot.shot_no > shot.shot_no,
            )
            .order_by(M4Shot.shot_no.asc())
            .limit(1)
        )
    if next_shot is None:
        return None, {
            "has_next_shot": False,
            "available": False,
            "shot_id": None,
            "shot_code": None,
            "job_id": None,
            "reason_code": "NO_NEXT_SHOT",
            "message": "本镜为本集最后一镜，无后一镜可接续首帧。",
        }

    next_prompt = m4_db.scalar(
        select(M4ManualPromptRevision)
        .where(
            M4ManualPromptRevision.shot_id == next_shot.id,
            M4ManualPromptRevision.status == "FROZEN",
        )
        .order_by(M4ManualPromptRevision.revision.desc())
        .limit(1)
    )
    ok_next_prompt, _ = validate_frozen_prompt_for_shot(m4_db, next_shot, next_prompt)
    next_manifest_sha = manifest_digest(build_shot_reference_manifest(m4_db, next_shot))
    candidates = m4_db.scalars(
        select(M4Job)
        .where(
            M4Job.shot_id == next_shot.id,
            M4Job.status == "PASSED",
        )
        .order_by(M4Job.created_at.desc())
    ).all()
    fresh: list[M4Job] = []
    has_any_passed = False
    for cand in candidates:
        if cand.output_storage_path and cand.output_sha256:
            has_any_passed = True
        if (
            ok_next_prompt
            and next_prompt is not None
            and cand.shot_revision == next_shot.revision
            and (cand.prompt_sha256 == next_prompt.prompt_sha256 or cand.prompt_revision_id == next_prompt.id)
            and cand.reference_manifest_sha256 == next_manifest_sha
            and cand.output_storage_path
            and cand.output_sha256
        ):
            fresh.append(cand)
    if fresh:
        fresh.sort(key=lambda j: (1 if j.provider != "mock" else 0, j.created_at), reverse=True)
        chosen = fresh[0]
        return chosen, {
            "has_next_shot": True,
            "available": True,
            "shot_id": next_shot.id,
            "shot_code": next_shot.shot_code,
            "job_id": chosen.id,
            "reason_code": None,
            "message": None,
        }
    if has_any_passed:
        return None, {
            "has_next_shot": True,
            "available": False,
            "shot_id": next_shot.id,
            "shot_code": next_shot.shot_code,
            "job_id": None,
            "reason_code": "M4_NEXT_CONTINUITY_SOURCE_STALE",
            "message": (
                f"后一镜 {next_shot.shot_code} 已有旧版成片，但分镜/提示词已改动尚未重拍，"
                "请先重新出片后再接续其首帧。"
            ),
        }
    return None, {
        "has_next_shot": True,
        "available": False,
        "shot_id": next_shot.id,
        "shot_code": next_shot.shot_code,
        "job_id": None,
        "reason_code": "M4_NEXT_CONTINUITY_SOURCE_MISSING",
        "message": f"后一镜 {next_shot.shot_code} 尚未产出匹配当前版本的通过成片，暂无法提取其首帧作为尾帧。",
    }


def _resolve_scope_shots(
    m4_db: Session,
    project: M4Project,
    confirmed: M4StoryboardRevision,
    scope_kind: str,
    scope_target_ids: list[str] | None,
) -> list[M4Shot]:
    all_episodes = m4_db.scalars(
        select(M4EpisodePlan)
        .where(M4EpisodePlan.storyboard_revision_id == confirmed.id)
        .order_by(M4EpisodePlan.episode_no)
    ).all()
    ep_order = {ep.id: ep.episode_no for ep in all_episodes}
    all_shots = m4_db.scalars(
        select(M4Shot).where(M4Shot.storyboard_revision_id == confirmed.id)
    ).all()
    all_shots = sorted(all_shots, key=lambda s: (ep_order.get(s.episode_id, 0), s.shot_no))

    sk = (scope_kind or "project").strip().lower()
    targets = [str(t) for t in (scope_target_ids or []) if str(t).strip()]
    if sk == "project":
        selected = all_shots
    elif sk == "episode":
        if not targets:
            raise HTTPException(422, {"code": "M4_SCOPE_TARGETS_REQUIRED", "message": "按集开拍必须指定集 ID。"})
        target_set = set(targets)
        selected = [s for s in all_shots if s.episode_id in target_set]
    elif sk == "shot":
        if not targets:
            raise HTTPException(422, {"code": "M4_SCOPE_TARGETS_REQUIRED", "message": "按镜开拍必须指定镜头 ID。"})
        target_set = set(targets)
        selected = [s for s in all_shots if s.id in target_set]
    else:
        raise HTTPException(422, {"code": "M4_SCOPE_KIND_INVALID", "message": f"不支持的排片范围：{sk}"})

    if not selected:
        raise HTTPException(404, {"code": "M4_SCOPE_EMPTY", "message": "指定范围内没有任何有效镜头。"})
    return selected


def _normalize_upscale_config(upscale: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(upscale, dict) or not upscale.get("enabled"):
        return None
    preset = str(upscale.get("quality_preset") or "balanced").strip().lower()
    if preset not in {"balanced", "quality", "fast"}:
        preset = "balanced"
    return {
        "enabled": True,
        "engine": str(upscale.get("engine") or "relayvsr").strip().lower(),
        "variant": str(upscale.get("variant") or "x2").strip().lower(),
        "quality_preset": preset,
    }


def _build_snapshot_payload(
    m4_db: Session,
    project: M4Project,
    *,
    scope_kind: str,
    scope_target_ids: list[str] | None,
    variant_id: str,
    accelerator_id: str,
    resolution_scale: float,
    second_pass: dict[str, Any] | None,
    upscale: dict[str, Any] | None = None,
    seed: int,
    provider: str,
    style_loras: list[dict[str, Any]] | None = None,
    previous_passed_job_id: str | None = None,
    platform_db: Session | None = None,
    settings: Any | None = None,
) -> tuple[M4StoryboardRevision, dict[str, Any], list[dict[str, Any]], str]:
    provider = str(provider or "comfyui").strip().lower()
    if provider not in {"comfyui", "tela", "mock"}:
        raise HTTPException(
            422,
            {"code": "RENDER_PROVIDER_UNSUPPORTED", "message": f"不支持的执行后端：{provider}（可选 comfyui/tela）。"},
        )

    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(409, {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先在①确认分镜计划。"})

    raw_loras = list(style_loras or [])
    selected_shots = _resolve_scope_shots(m4_db, project, confirmed, scope_kind, scope_target_ids)
    # Build authoritative immediate-predecessor map within each episode so non-contiguous
    # multi-shot selections (e.g. shots 1 & 3) resolve last_frame from the true prior shot.
    all_confirmed_shots = m4_db.scalars(
        select(M4Shot)
        .where(M4Shot.storyboard_revision_id == confirmed.id)
        .order_by(M4Shot.episode_id, M4Shot.shot_no)
    ).all()
    prev_shot_id_in_ep: dict[str, str | None] = {}
    next_shot_by_id: dict[str, M4Shot | None] = {}
    last_by_ep: dict[str, str] = {}
    for idx_c, csh in enumerate(all_confirmed_shots):
        prev_shot_id_in_ep[csh.id] = last_by_ep.get(csh.episode_id)
        last_by_ep[csh.episode_id] = csh.id
        next_shot_by_id[csh.id] = (
            all_confirmed_shots[idx_c + 1]
            if idx_c + 1 < len(all_confirmed_shots) and all_confirmed_shots[idx_c + 1].episode_id == csh.episode_id
            else None
        )
    group_by_shot_id: dict[str, dict[str, Any]] = {}
    by_ep_for_group: dict[str, list[M4Shot]] = {}
    for csh in all_confirmed_shots:
        by_ep_for_group.setdefault(csh.episode_id, []).append(csh)
    for ep_rows in by_ep_for_group.values():
        proj = derive_group_projection(
            [
                {
                    "shot_key": s.id,
                    "shot_code": s.shot_code,
                    "reads_tail": s.continuity_mode == "last_frame",
                    "has_source": idx_e > 0,
                    "uses_prev_still": s.continuity_mode == "same_scene_cut",
                    "uses_prev_video": bool(s.continuity_mode == "same_scene_cut" and s.carry_prev_tail),
                    "source_kind": (
                        "same_scene_anchor_and_tail"
                        if s.continuity_mode == "same_scene_cut" and s.carry_prev_tail
                        else "same_scene_anchor" if s.continuity_mode == "same_scene_cut" else ""
                    ),
                }
                for idx_e, s in enumerate(ep_rows)
            ]
        )
        for s, g in zip(ep_rows, proj, strict=True):
            group_by_shot_id[s.id] = g

    normalized_upscale = _normalize_upscale_config(upscale)
    try:
        second_pass_config = SecondPassConfig.model_validate(second_pass or {})
        base_strategy = GenerationStrategy(
            generation_mode="Ref2VA",
            model_variant_id=variant_id,
            accelerator_id=accelerator_id,
            second_pass=second_pass_config,
            upscale=UpscaleConfig.model_validate(normalized_upscale) if normalized_upscale else UpscaleConfig(),
        )
    except ValueError as exc:
        raise HTTPException(422, {"code": "STRATEGY_INVALID", "message": str(exc)[:500]}) from exc
    sp_spec = second_pass_config.to_spec()
    if sp_spec and sp_spec.recipe_id == LMS_SECOND_PASS_RECIPE:
        second_pass = second_pass_config.model_dump(mode="json")

    fl2va_ready_now = (
        bool(fl2va_machine_readiness_for_platform(platform_db, settings).get("available"))
        if platform_db is not None
        else False
    )
    resolved_loras_by_variant: dict[str, tuple[StyleLoraSpec, ...]] = {}
    projected_strategies_for_gate: dict[str, tuple[str, dict[str, Any], tuple[StyleLoraSpec, ...]]] = {}
    resolved_loras: tuple[StyleLoraSpec, ...] = ()
    tela_readiness: dict[str, Any] | None = None
    frozen_tela_runtime: dict[str, Any] | None = None
    if provider == "tela" and platform_db is not None:
        from shine.foundation.h3 import preferred_frozen_h3_runtime, tela_machine_readiness

        tela_readiness = tela_machine_readiness(platform_db, settings)
        # The batch is the plan: it freezes the program, version, weights and
        # effective recipe its shots must execute on, so a rebind only reaches
        # batches created after it.
        frozen_tela_runtime = preferred_frozen_h3_runtime(tela_readiness)
    from shine.foundation.h3 import MIE_TELA_PROTOCOL

    mie = (frozen_tela_runtime or {}).get("protocol") == MIE_TELA_PROTOCOL
    tela_shots_needing_continuity: list[str] = []
    tela_shots_needing_frame_guide: list[str] = []
    tela_shots_needing_tail_save: list[str] = []
    tela_shots_non_ref2va: list[str] = []
    tela_shots_with_motion_loras: list[str] = []

    items: list[dict[str, Any]] = []
    for idx, sh in enumerate(selected_shots):
        latest_prompt = m4_db.scalar(
            select(M4ManualPromptRevision)
            .where(
                M4ManualPromptRevision.shot_id == sh.id,
                M4ManualPromptRevision.status.in_(["FROZEN", "INVALIDATED"]),
            )
            .order_by(M4ManualPromptRevision.revision.desc())
            .limit(1)
        )
        ok, err_code = validate_frozen_prompt_for_shot(m4_db, sh, latest_prompt)
        invalid_codes = {
            "M4_DURATION_CHANGED",
            "M4_REFERENCE_MANIFEST_CHANGED",
            "M4_SHOT_REVISION_CHANGED",
            "M4_MANUAL_PROMPT_INVALIDATED",
        }
        if not ok or latest_prompt is None:
            if err_code == "M4_NARRATOR_CONTRACT_REQUIRED":
                raise HTTPException(
                    409,
                    {
                        "code": "M4_MANUAL_PROMPT_INVALIDATED",
                        "shot_id": sh.id,
                        "shot_code": sh.shot_code,
                        "reason": err_code,
                        "message": (
                            f"镜头 {sh.shot_code} 包含旁白台词，但当前已冻结提示词缺少画外音合同句（{err_code}），"
                            "请重新冻结以写入合同句后再排片，严禁静默改写已冻结文本。"
                        ),
                    },
                )
            if err_code in invalid_codes:
                raise HTTPException(
                    409,
                    {
                        "code": "M4_MANUAL_PROMPT_INVALIDATED",
                        "shot_id": sh.id,
                        "shot_code": sh.shot_code,
                        "reason": err_code,
                        "message": (
                            f"镜头 {sh.shot_code} 的人工 H3 提示词已失效（{err_code}），"
                            "请人工修订并重新冻结，严禁自动回退模板。"
                        ),
                    },
                )
            if err_code == "M4_PROJECT_REQUIRES_REF2VA":
                raise HTTPException(
                    409,
                    {
                        "code": "M4_PROJECT_REQUIRES_REF2VA",
                        "shot_id": sh.id,
                        "shot_code": sh.shot_code,
                        "message": f"镜头 {sh.shot_code} 缺少合法 Ref2VA 参考图绑定。",
                    },
                )
            raise HTTPException(
                409,
                {
                    "code": "M4_PROMPT_NOT_FROZEN",
                    "shot_id": sh.id,
                    "shot_code": sh.shot_code,
                    "message": f"镜头 {sh.shot_code} 尚未冻结人工 H3 提示词。",
                },
            )

        manifest = build_shot_reference_manifest(m4_db, sh)
        img_count = sum(1 for m in manifest if m["use_as"] == "image")
        aud_count = sum(1 for m in manifest if m["use_as"] == "audio")
        vid_count = sum(1 for m in manifest if m["use_as"] == "video")
        true_prev_shot_id = prev_shot_id_in_ep.get(sh.id)
        in_batch_prev = (
            idx > 0
            and true_prev_shot_id is not None
            and selected_shots[idx - 1].id == true_prev_shot_id
        )
        prior_batch_shot_ids = {s.id for s in selected_shots[:idx]}
        resolved_prev_job_id: str | None = None
        resolved_anchor_job_id: str | None = None
        in_batch_anchor_shot_id: str | None = None
        if sh.continuity_mode == "last_frame" and not in_batch_prev:
            resolved_prev_job = resolve_m4_continuity_source_job(
                m4_db,
                sh,
                explicit_previous_job_id=previous_passed_job_id if idx == 0 else None,
            )
            resolved_prev_job_id = resolved_prev_job.id if resolved_prev_job else None
        elif sh.continuity_mode == "same_scene_cut":
            eff_anchor_shot_id = sh.anchor_shot_id or true_prev_shot_id
            if eff_anchor_shot_id and eff_anchor_shot_id in prior_batch_shot_ids:
                in_batch_anchor_shot_id = eff_anchor_shot_id
            elif eff_anchor_shot_id:
                anchor_job, _prev_tail = resolve_m4_same_scene_cut_sources(
                    m4_db,
                    sh,
                    explicit_anchor_job_id=previous_passed_job_id if idx == 0 and not sh.carry_prev_tail else None,
                )
                resolved_anchor_job_id = anchor_job.id if anchor_job else None
            if sh.carry_prev_tail and true_prev_shot_id and true_prev_shot_id != eff_anchor_shot_id:
                if not in_batch_prev:
                    _anchor_job, prev_tail_job = resolve_m4_same_scene_cut_sources(
                        m4_db,
                        sh,
                        explicit_previous_job_id=previous_passed_job_id if idx == 0 else None,
                    )
                    resolved_prev_job_id = prev_tail_job.id if prev_tail_job else None
                    if resolved_anchor_job_id is None and _anchor_job is not None and in_batch_anchor_shot_id is None:
                        resolved_anchor_job_id = _anchor_job.id

        has_continuity_source = sh.continuity_mode == "last_frame" and (
            in_batch_prev or resolved_prev_job_id is not None
        )
        prev_sh_obj = m4_db.get(M4Shot, true_prev_shot_id) if true_prev_shot_id else None
        prev_sh_manifest = build_shot_reference_manifest(m4_db, prev_sh_obj) if prev_sh_obj is not None else None
        next_sh_obj = next_shot_by_id.get(sh.id)
        next_first_job, _next_first_info = resolve_m4_next_first_frame_source(
            m4_db, sh, next_shot=next_sh_obj
        )
        mode_res, _mode_override, frame_roles, tail_cm = _resolve_m4_shot_mode(
            sh,
            manifest,
            prev_shot=prev_sh_obj,
            prev_manifest=prev_sh_manifest,
            has_continuity_source=has_continuity_source,
            fl2va_ready=fl2va_ready_now,
            has_next_first_frame_source=(next_first_job is not None),
            next_shot_code=(next_sh_obj.shot_code if next_sh_obj is not None else None),
        )
        if mode_res.blocked_code and provider in {"comfyui", "tela"}:
            status = 409 if mode_res.blocked_code == "STRATEGY_BLOCKED" else 422
            raise HTTPException(
                status,
                {
                    "code": mode_res.blocked_code,
                    "shot_id": sh.id,
                    "shot_code": sh.shot_code,
                    "message": mode_res.blocked_message or f"镜头 {sh.shot_code} FL2VA 模式不可用。",
                    "mode_resolution": mode_res.to_dict(),
                },
            )
        shot_mode = mode_res.mode.value
        is_fl2va_shot = shot_mode in {"I2VA", "L2VA", "FL2VA"}
        # Shared projection semantics with 7-stage: second_pass / LMS is Ref2VA-only
        # and is excluded per-shot on I2VA/FL2VA with explicit reasons rather than
        # blocking the whole batch.
        motion_intent, motion_preset = _m4_motion_settings(sh, stage1_shot_payload_map(confirmed).get(sh.shot_code))
        projection = project_strategy_for_shot_mode(
            base_strategy, shot_mode,  # type: ignore[arg-type]
            has_motion_lora_intent=has_specialized_motion_lora_intent(motion_intent, explicit_preset=motion_preset),
        )
        eff_strategy = projection.effective_strategy
        eff_variant_id = projection.variant_id
        eff_accelerator_id = projection.accelerator_id
        eff_sp_spec = eff_strategy.second_pass_spec()
        shot_resolved_loras: tuple[StyleLoraSpec, ...] = ()
        if raw_loras:
            if eff_variant_id in resolved_loras_by_variant:
                shot_resolved_loras = resolved_loras_by_variant[eff_variant_id]
            elif platform_db is not None:
                try:
                    shot_resolved_loras = evaluate_style_lora_selection(
                        platform_db,
                        settings,
                        raw_loras,
                        variant_id=eff_variant_id,
                    )
                except StyleLoraError as exc:
                    raise HTTPException(
                        exc.http_status,
                        {
                            "code": exc.code,
                            "message": exc.message,
                            "details": exc.details,
                            "shot_id": sh.id,
                            "shot_code": sh.shot_code,
                            "generation_mode": shot_mode,
                        },
                    ) from exc
                resolved_loras_by_variant[eff_variant_id] = shot_resolved_loras
            else:
                if eff_variant_id != "h3-ref2va-int8-convrot":
                    raise HTTPException(
                        409,
                        {
                            "code": "VARIANT_LORA_UNSUPPORTED",
                            "message": f"模型变体 {eff_variant_id} 暂不支持挂载风格 LoRA（V1 仅在 INT8 主线启用）。",
                            "details": {"variant_id": eff_variant_id},
                            "shot_id": sh.id,
                            "shot_code": sh.shot_code,
                            "generation_mode": shot_mode,
                        },
                    )
                shot_resolved_loras = tuple(
                    StyleLoraSpec(
                        lora_id=str(item.get("lora_id") or ""),
                        lora_name=str(item.get("lora_name") or ""),
                        sha256=str(item.get("sha256") or "").lower(),
                        strength_model=float(item.get("strength_model", 0.65)),
                        trigger_word=str(item.get("trigger_word") or ""),
                    )
                    for item in raw_loras
                )
                resolved_loras_by_variant[eff_variant_id] = shot_resolved_loras
            if not resolved_loras:
                resolved_loras = shot_resolved_loras

        motion_resolution = project_h3_motion_loras(
            motion_intent, explicit_preset=motion_preset, generation_mode=shot_mode,
            variant_id=eff_variant_id, db=platform_db, settings=settings, style_loras=shot_resolved_loras,
        )
        motion_loras = tuple(MotionLoraSpec(**item) for item in motion_resolution["motion_loras"])

        # Freeze the identity of the strategy that actually compiled the graph,
        # including the target-variant LoRAs resolved above.
        if shot_resolved_loras:
            eff_strategy = GenerationStrategy.model_validate({
                **eff_strategy.model_dump(mode="json"),
                "style_loras": [spec.canonical_dict() for spec in shot_resolved_loras],
            })
        effective_strategy_sha256 = eff_strategy.strategy_sha256()
        projected_strategies_for_gate.setdefault(
            effective_strategy_sha256,
            (shot_mode, eff_strategy.model_dump(mode="json"), shot_resolved_loras),
        )
        # A shot that continues the previous one holds that shot's own final latent rows: no
        # picture slot is added, and its render carries the held head before its own seconds.
        # A real Ref2VA take writes its own rows only when the next shot continues from it, so a
        # shot nobody continues from renders the graph it always rendered.
        hold_frames = TAIL_LATENT_FRAMES if mode_res.holds_tail_latent else 0
        continued_from = next_sh_obj is not None and next_sh_obj.continuity_mode in {"last_frame", "latent_hold"}
        needs_tail_save = not is_fl2va_shot and bool(continued_from)
        needs_continuity_input = bool(
            hold_frames > 0
            or has_continuity_source
            or mode_res.uses_continuity_first_frame
            or mode_res.uses_continuity_last_frame
            or (sh.continuity_mode and sh.continuity_mode != "cut")
        )
        if is_fl2va_shot:
            tela_shots_non_ref2va.append(sh.shot_code)
        if needs_tail_save:
            tela_shots_needing_tail_save.append(sh.shot_code)
        if needs_continuity_input:
            tela_shots_needing_continuity.append(sh.shot_code)
        if motion_loras:
            tela_shots_with_motion_loras.append(sh.shot_code)

        opening_guide = resolve_m4_opening_guide(
            manifest, frame_roles, mode=shot_mode, holds_tail=bool(hold_frames),
        )
        if opening_guide["conflict"] is not None:
            raise HTTPException(
                422,
                {
                    **opening_guide["conflict"],
                    "shot_id": sh.id,
                    "shot_code": sh.shot_code,
                },
            )
        guide_slot = opening_guide["slot"]
        if guide_slot is not None and str(eff_accelerator_id or "") == "pika6":
            raise HTTPException(
                422,
                {
                    "code": "PIKA_REF2VA_UNSUPPORTED",
                    "shot_id": sh.id,
                    "shot_code": sh.shot_code,
                    "message": (
                        f"镜头 {sh.shot_code} 的 Pika 6步只开放普通图片参考及钉住续写，不支持额外指定首帧引导；"
                        "请将首帧改为普通参考，或改用 PDD8 / native20。"
                    ),
                    "options": ["use_reference", "switch_accelerator_pdd8", "switch_accelerator_native20"],
                },
            )
        if guide_slot is not None:
            tela_shots_needing_frame_guide.append(sh.shot_code)
        tail_inputs: dict[str, Any] = {
            "tail_latent": (provider == "comfyui" or mie) and needs_tail_save,
            **(
                {
                    "hold_latent_frames": hold_frames,
                    "render_frames": hold_render_frames(round(float(sh.target_seconds) * 24)),
                }
                if hold_frames
                else {}
            ),
        }
        user_video_slots = [
            idx
            for idx, item in enumerate(
                [m for m in manifest if m["use_as"] == "video" and not m.get("is_continuity_slot")]
            )
            if item.get("soundtrack")
        ]
        # The worker hands the executor user videos first, then continuity segments;
        # the compiler wires ref_video_audio_N for exactly these user-video slots.
        video_soundtracks = (
            () if is_fl2va_shot else tuple(user_video_slots)
        )
        width, height = frame_size(sh.aspect_ratio, resolution_scale)
        if mie and not is_fl2va_shot:
            from shine.foundation.h3 import ComfyWorkflowError, align_h3_frame_count, compile_mie_ref2va_graph

            if video_soundtracks:
                raise HTTPException(409, {
                    "code": "TELA_MIE_VIDEO_SOUNDTRACK_UNSUPPORTED",
                    "message": "Tela 不使用参考视频的内嵌音轨；请另绑声音参考或选 ComfyUI。",
                    "shot_code": sh.shot_code,
                })
            try:
                compiled = compile_mie_ref2va_graph(
                    frozen_tela_runtime or {},
                    image_count=img_count, audio_count=aud_count, video_count=vid_count,
                    render_frames=(tail_inputs.get("render_frames") or align_h3_frame_count(float(sh.target_seconds))),
                    save_tail=bool(tail_inputs["tail_latent"]), hold_tail=bool(hold_frames), frame_pin=guide_slot,
                )
            except ComfyWorkflowError as exc:
                raise HTTPException(409, {
                    "code": exc.details.get("code"), "message": str(exc), "shot_code": sh.shot_code,
                }) from exc
            recipe_sha = compiled.recipe_sha256
        elif provider == "tela":
            from shine.foundation.h3 import align_h3_frame_count

            tela_binary = (tela_readiness or {}).get("binary") or {}
            tela_h3_w = ((tela_readiness or {}).get("reused_weights") or {}).get("h3") or {}
            recipe_sha = _canonical_sha({
                "compiler": "shine.tela.ref2va.v1",
                "backend": "tela",
                "mode": shot_mode,
                "variant_id": eff_variant_id,
                "accelerator_id": eff_accelerator_id,
                "tela_version": tela_binary.get("version") or "unknown",
                "tela_binary_sha256": tela_binary.get("binary_sha256") or "",
                "dit_sha256": (tela_h3_w.get("dit") or {}).get("expected_sha256") or "",
                "text_sha256": (tela_h3_w.get("text_encoder") or {}).get("expected_sha256") or "",
                "video_vae_sha256": (tela_h3_w.get("video_vae") or {}).get("expected_sha256") or "",
                "audio_vae_sha256": (tela_h3_w.get("audio_vae") or {}).get("expected_sha256") or "",
                "width": width,
                "height": height,
                "frames": align_h3_frame_count(float(sh.target_seconds)),
                "sampler": "euler",
                "steps": 20,
                "cfg": 1.0,
                "shift": "12/3",
                "audio": "generate",
                "image_count": img_count,
                "audio_count": aud_count,
                "video_count": vid_count,
                "video_soundtracks": list(video_soundtracks),
            })
        else:
            try:
                compiled = compile_m4_h3_workflow(
                    generation_mode=shot_mode,
                    variant_id=eff_variant_id,
                    accelerator_id=eff_accelerator_id,
                    second_pass=eff_sp_spec,
                    aspect_ratio=sh.aspect_ratio,
                    resolution_scale=resolution_scale,
                    image_count=(2 if shot_mode == "FL2VA" else 1) if is_fl2va_shot else img_count,
                    audio_count=0 if is_fl2va_shot else aud_count,
                    video_count=0 if is_fl2va_shot else vid_count,
                    video_soundtracks=video_soundtracks,
                    first_frame_guide_slot=guide_slot,
                    style_loras=shot_resolved_loras,
                    motion_loras=motion_loras,
                    **tail_inputs,
                )
            except M4GraphCompileError as exc:
                raise HTTPException(422, {"code": exc.code, "message": exc.message, "shot_code": sh.shot_code}) from exc
            recipe_sha = compiled.recipe_sha256

        if platform_db is not None and provider == "comfyui" and not is_fl2va_shot:
            from shine.foundation.environment import h3_shot_reference_blockers

            ref_blockers = h3_shot_reference_blockers(
                platform_db,
                settings,
                audio_count=aud_count,
                video_count=vid_count,
            )
            if ref_blockers:
                raise HTTPException(
                    409,
                    {
                        "code": ref_blockers[0]["code"],
                        "shot_id": sh.id,
                        "shot_code": sh.shot_code,
                        "message": f"镜头 {sh.shot_code}：{ref_blockers[0]['message']}",
                        "blockers": ref_blockers,
                    },
                )

        effective_prompt_text = apply_style_lora_triggers(latest_prompt.prompt_text, shot_resolved_loras)
        effective_prompt_text = apply_motion_lora_triggers(effective_prompt_text, motion_loras)
        effective_prompt_sha = hashlib.sha256(effective_prompt_text.encode("utf-8")).hexdigest()
        snap_alignment = evaluate_prompt_reference_alignment(
            latest_prompt.prompt_text,
            manifest,
            mode=shot_mode,
            continuity_guide_slot=None,
        )
        items.append(
            {
                "ordinal": idx,
                "episode_id": sh.episode_id,
                "shot_id": sh.id,
                "shot_code": sh.shot_code,
                "shot_revision": sh.revision,
                "target_seconds": float(sh.target_seconds),
                "aspect_ratio": sh.aspect_ratio,
                "width": width,
                "height": height,
                "continuity_mode": sh.continuity_mode,
                "generation_mode": shot_mode,
                "motion_lora_preset": motion_preset,
                "motion_lora_resolution": motion_resolution,
                "motion_loras": [spec.canonical_dict() for spec in motion_loras],
                "variant_id": eff_variant_id,
                "accelerator_id": eff_accelerator_id,
                "effective_strategy_sha256": effective_strategy_sha256,
                "second_pass_applied": bool(eff_sp_spec is not None),
                "excluded_features": [dict(x) for x in projection.excluded_features],
                "strategy_warnings": list(projection.warnings),
                "frame_roles": frame_roles,
                **({"first_frame_guide_slot": guide_slot} if guide_slot is not None else {}),
                "opening_guide": {**opening_guide, "slot": guide_slot},
                "continuity_group": group_by_shot_id.get(sh.id),
                "tail_continuity_mode": tail_cm,
                "uses_continuity_first_frame": bool(mode_res.uses_continuity_first_frame),
                "uses_continuity_last_frame": bool(mode_res.uses_continuity_last_frame),
                "latent_hold_frames": hold_frames,
                "tail_latent": tail_inputs["tail_latent"],
                "next_first_frame_job_id": (
                    next_first_job.id if mode_res.uses_continuity_last_frame and next_first_job is not None else None
                ),
                "next_first_frame_shot_code": (
                    next_sh_obj.shot_code if mode_res.uses_continuity_last_frame and next_sh_obj is not None else None
                ),
                "mode_resolution": mode_res.to_dict(),
                "anchor_shot_id": sh.anchor_shot_id,
                "carry_prev_tail": bool(sh.carry_prev_tail),
                "blocking_anchor": str(sh.blocking_anchor or ""),
                "prompt_revision_id": latest_prompt.id,
                "prompt_text": effective_prompt_text,
                "prompt_sha256": effective_prompt_sha,
                "source_prompt_sha256": latest_prompt.prompt_sha256,
                "prompt_excerpt": effective_prompt_text[:120],
                "dialogue": list(sh.dialogue or []),
                "reference_manifest": manifest,
                "reference_manifest_sha256": latest_prompt.reference_manifest_sha256,
                "prompt_reference_alignment": snap_alignment,
                "recipe_sha256": recipe_sha,
                **({"tela_runtime": frozen_tela_runtime} if frozen_tela_runtime is not None else {}),
                "seed": int(seed) + idx,
                "_in_batch_prev": in_batch_prev,
                "_resolved_prev_job_id": resolved_prev_job_id,
                "_in_batch_anchor_shot_id": in_batch_anchor_shot_id,
                "_resolved_anchor_job_id": resolved_anchor_job_id,
            }
        )

    if provider == "tela":
        from shine.foundation.h3 import render_backend_blockers

        tela_strategy = base_strategy.model_copy(
            update={"style_loras": [spec.canonical_dict() for spec in resolved_loras]} if resolved_loras else {}
        )
        tela_blockers = render_backend_blockers(
            "tela",
            tela_strategy,
            platform_db,
            settings,
            shots_needing_continuity=tela_shots_needing_continuity,
            shots_needing_frame_guide=tela_shots_needing_frame_guide,
            shots_needing_tail_save=tela_shots_needing_tail_save,
            shots_non_ref2va=tela_shots_non_ref2va,
            shots_with_motion_loras=tela_shots_with_motion_loras,
            frozen_tela_runtime=frozen_tela_runtime,
        )
        if tela_blockers:
            raise HTTPException(
                409,
                {
                    "code": "STRATEGY_BLOCKED",
                    "provider": "tela",
                    "message": str(
                        tela_blockers[0].get("message") or "当前批次不满足 Tela 独立 Ref2VA 条件，请选择 ComfyUI。"
                    ),
                    "blockers": tela_blockers,
                },
            )

    if platform_db is not None and provider == "comfyui":
        from shine.foundation.environment import h3_strategy_blockers

        for _sha, (gate_mode, eff_payload, gate_loras) in projected_strategies_for_gate.items():
            try:
                live_blockers = h3_strategy_blockers(
                    generation_mode=gate_mode,
                    variant_id=str(eff_payload["model_variant_id"]),
                    accelerator_id=str(eff_payload["accelerator_id"]),
                    second_pass=eff_payload.get("second_pass"),
                    upscale=normalized_upscale,
                    style_loras=[spec.canonical_dict() for spec in gate_loras] if gate_loras else None,
                    db=platform_db,
                    settings=settings,
                )
            except ValueError as exc:
                raise HTTPException(
                    422,
                    {"code": "STRATEGY_INVALID", "message": "生产策略合同不合法。", "details": str(exc)[:500]},
                ) from exc
            if live_blockers:
                first_msg = str(
                    live_blockers[0].get("detail")
                    or live_blockers[0].get("message")
                    or "所选生产策略在本机不可用，不会替换成其他方案。"
                )
                raise HTTPException(
                    409,
                    {
                        "code": "STRATEGY_BLOCKED",
                        "message": first_msg,
                        "generation_mode": gate_mode,
                        "blockers": live_blockers,
                    },
                )

    config_json: dict[str, Any] = {
        "variant_id": variant_id,
        "accelerator_id": accelerator_id,
        "resolution_scale": float(resolution_scale),
        "second_pass": second_pass if sp_spec else None,
        "seed": int(seed),
        "provider": provider,
    }
    if normalized_upscale is not None:
        config_json["upscale"] = normalized_upscale
    if sp_spec and sp_spec.recipe_id == LMS_SECOND_PASS_RECIPE:
        config_json["second_pass_contract"] = sp_spec.canonical_dict()
    if resolved_loras:
        config_json["style_loras"] = [spec.canonical_dict() for spec in resolved_loras]
    snap_sha = _canonical_sha(
        {
            "storyboard_revision_id": confirmed.id,
            "scope_kind": scope_kind,
            "scope_target_ids": [sh.id for sh in selected_shots],
            "config": config_json,
            "items": [
                {
                    "shot_id": i["shot_id"],
                    "shot_revision": i["shot_revision"],
                    "generation_mode": i["generation_mode"],
                    "variant_id": i["variant_id"],
                    "accelerator_id": i["accelerator_id"],
                    "effective_strategy_sha256": i["effective_strategy_sha256"],
                    "prompt_sha256": i["prompt_sha256"],
                    "reference_manifest_sha256": i["reference_manifest_sha256"],
                    "recipe_sha256": i["recipe_sha256"],
                    "uses_continuity_last_frame": bool(i.get("uses_continuity_last_frame")),
                    "latent_hold_frames": i.get("latent_hold_frames", 0),
                    "tail_latent": bool(i.get("tail_latent")),
                    "next_first_frame_job_id": i.get("next_first_frame_job_id"),
                }
                for i in items
            ],
        }
    )
    return confirmed, config_json, items, snap_sha


def preview_execution_snapshot(
    m4_db: Session,
    project: M4Project,
    *,
    scope_kind: str = "project",
    scope_target_ids: list[str] | None = None,
    variant_id: str = "h3-ref2va-int8-convrot",
    accelerator_id: str = "pdd8",
    resolution_scale: float = 1.0,
    second_pass: dict[str, Any] | None = None,
    upscale: dict[str, Any] | None = None,
    seed: int = 77,
    provider: str = "comfyui",
    style_loras: list[dict[str, Any]] | None = None,
    platform_db: Session | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    confirmed, config_json, items, snap_sha = _build_snapshot_payload(
        m4_db,
        project,
        scope_kind=scope_kind,
        scope_target_ids=scope_target_ids,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        resolution_scale=resolution_scale,
        second_pass=second_pass,
        upscale=upscale,
        seed=seed,
        provider=provider,
        style_loras=style_loras,
        platform_db=platform_db,
        settings=settings,
    )
    return {
        "storyboard_revision_id": confirmed.id,
        "scope_kind": scope_kind,
        "snapshot_sha256": snap_sha,
        "config": config_json,
        "items": [{k: v for k, v in it.items() if not k.startswith("_")} for it in items],
    }


def _require_no_other_active_run(m4_db: Session, project_id: str, *, run_id: str | None = None) -> None:
    active_run = m4_db.scalar(select(M4ProductionRun).where(
        M4ProductionRun.project_id == project_id,
        M4ProductionRun.id != run_id,
        M4ProductionRun.status.in_(M4_ACTIVE_RUN_STATUSES),
    ).limit(1))
    if active_run is not None:
        raise HTTPException(409, {
            "code": "M4_RUN_ALREADY_ACTIVE",
            "run_id": active_run.id,
            "message": f"项目已有正在执行的排片批次（{active_run.status}），请先等待完成或暂停/取消。",
        })


def cancel_queued_m4_jobs(jobs: list[M4Job], now) -> None:
    for job in jobs:
        if job.status == "QUEUED":
            job.status = "CANCELLED"
            job.state_version += 1
            job.updated_at = now


def create_production_run(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    scope_kind: str = "project",
    scope_target_ids: list[str] | None = None,
    variant_id: str = "h3-ref2va-int8-convrot",
    accelerator_id: str = "pdd8",
    resolution_scale: float = 1.0,
    second_pass: dict[str, Any] | None = None,
    upscale: dict[str, Any] | None = None,
    seed: int = 77,
    provider: str = "comfyui",
    idempotency_key: str | None = None,
    style_loras: list[dict[str, Any]] | None = None,
    previous_passed_job_id: str | None = None,
    platform_db: Session | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    begin_m4_write(m4_db)
    confirmed, config_json, items, snap_sha = _build_snapshot_payload(
        m4_db,
        project,
        scope_kind=scope_kind,
        scope_target_ids=scope_target_ids,
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        resolution_scale=resolution_scale,
        second_pass=second_pass,
        upscale=upscale,
        seed=seed,
        provider=provider,
        style_loras=style_loras,
        previous_passed_job_id=previous_passed_job_id,
        platform_db=platform_db,
        settings=settings,
    )

    raw_idem = (idempotency_key or "").strip()
    if raw_idem:
        idem = raw_idem
        existing = m4_db.scalar(
            select(M4ProductionRun).where(
                M4ProductionRun.project_id == project.id,
                M4ProductionRun.idempotency_key == idem,
            )
        )
        if existing is not None:
            jobs = m4_db.scalars(select(M4Job).where(M4Job.run_id == existing.id).order_by(M4Job.ordinal)).all()
            return _serialize_run(existing, [_serialize_job(j) for j in jobs])
    else:
        base_idem = f"m4run:{project.id}:{snap_sha[:24]}"
        existing_live = m4_db.scalar(
            select(M4ProductionRun).where(
                M4ProductionRun.project_id == project.id,
                M4ProductionRun.status.in_((*M4_ACTIVE_RUN_STATUSES, "PAUSED")),
                M4ProductionRun.idempotency_key.startswith(base_idem),
            ).order_by(M4ProductionRun.created_at.desc()).limit(1)
        )
        if existing_live is not None:
            jobs = m4_db.scalars(
                select(M4Job).where(M4Job.run_id == existing_live.id).order_by(M4Job.ordinal)
            ).all()
            return _serialize_run(existing_live, [_serialize_job(j) for j in jobs])
        idem = f"{base_idem}:{uuid4().hex[:8]}"

    _require_no_other_active_run(m4_db, project.id)
    unresolved = m4_db.execute(
        select(M4Job.id, M4Shot.shot_code)
        .join(M4Shot, M4Job.shot_id == M4Shot.id)
        .where(
            M4Job.project_id == project.id,
            M4Job.status == "NEEDS_REVIEW",
            M4Shot.shot_code.in_({item["shot_code"] for item in items}),
        )
        .limit(1)
    ).first()
    if unresolved is not None:
        raise HTTPException(409, {
            "code": "M4_SHOT_NEEDS_REVIEW",
            "message": f"镜头 {unresolved.shot_code} 有待核对任务，请先在③排片详情处理。",
            "job_id": unresolved.id,
        })

    clean_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]
    snapshot = M4ExecutionSnapshot(
        project_id=project.id,
        storyboard_revision_id=confirmed.id,
        snapshot_sha256=snap_sha,
        config_json=config_json,
        items_json=clean_items,
        created_by=actor,
    )
    m4_db.add(snapshot)
    m4_db.flush()

    run = M4ProductionRun(
        project_id=project.id,
        storyboard_revision_id=confirmed.id,
        execution_snapshot_id=snapshot.id,
        idempotency_key=idem,
        scope_kind=scope_kind,
        scope_target_ids=list(scope_target_ids or []),
        provider=provider,
        execution_generation=2,
        status="PENDING",
    )
    m4_db.add(run)
    m4_db.flush()

    prev_job_id: str | None = None
    job_id_by_shot_id: dict[str, str] = {}
    created_jobs: list[M4Job] = []
    for item_idx, item in enumerate(items):
        job_idem = f"{run.id}:s{item['shot_id']}:o{item['ordinal']}"
        eff_anchor_job_id: str | None = None
        if item["continuity_mode"] == "last_frame":
            if item.get("_in_batch_prev"):
                eff_prev_job_id = prev_job_id
            elif item_idx == 0:
                eff_prev_job_id = previous_passed_job_id or item.get("_resolved_prev_job_id")
            else:
                eff_prev_job_id = item.get("_resolved_prev_job_id")
        elif item["continuity_mode"] == "same_scene_cut":
            in_batch_anchor_sid = item.get("_in_batch_anchor_shot_id")
            eff_anchor_job_id = (
                job_id_by_shot_id.get(in_batch_anchor_sid)
                if in_batch_anchor_sid
                else item.get("_resolved_anchor_job_id")
            )
            if item.get("carry_prev_tail"):
                if item.get("_in_batch_prev"):
                    eff_prev_job_id = prev_job_id
                else:
                    eff_prev_job_id = item.get("_resolved_prev_job_id") or eff_anchor_job_id
            else:
                eff_prev_job_id = eff_anchor_job_id
        else:
            eff_prev_job_id = None
        job = M4Job(
            project_id=project.id,
            run_id=run.id,
            episode_id=item["episode_id"],
            shot_id=item["shot_id"],
            shot_revision=item["shot_revision"],
            ordinal=item["ordinal"],
            idempotency_key=job_idem,
            prompt_revision_id=item["prompt_revision_id"],
            prompt_sha256=item["prompt_sha256"],
            reference_manifest_sha256=item["reference_manifest_sha256"],
            target_seconds=item["target_seconds"],
            continuity_mode=item["continuity_mode"],
            previous_job_id=eff_prev_job_id,
            anchor_job_id=eff_anchor_job_id,
            provider=provider,
            execution_generation=2,
            hold_overlap_frames=int(item.get("latent_hold_frames") or 0),
            status="QUEUED",
            state_version=1,
        )
        m4_db.add(job)
        m4_db.flush()
        created_jobs.append(job)
        prev_job_id = job.id
        job_id_by_shot_id[item["shot_id"]] = job.id

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_RUN_CREATED",
            entity_type="m4_production_run",
            entity_id=run.id,
            payload={
                "snapshot_id": snapshot.id,
                "snapshot_sha256": snap_sha,
                "jobs_count": len(created_jobs),
                "scope_kind": scope_kind,
            },
        )
    )
    return _serialize_run(run, [_serialize_job(j) for j in created_jobs])


def evaluate_shot_retake_eligibility(
    m4_db: Session,
    shot: M4Shot,
    *,
    active_run: M4ProductionRun | None,
    latest_job: M4Job | None,
    prompt_row: M4ManualPromptRevision | None,
) -> tuple[bool, dict[str, str] | None]:
    """Single server-side adjudicator for whether a shot may start a single-shot retake."""
    if active_run is not None:
        return False, {
            "code": "M4_RUN_ALREADY_ACTIVE",
            "message": f"当前已有排片批次正在执行（{active_run.status}），请等待完成或到③暂停/取消后再重制。",
        }
    if latest_job is not None and latest_job.status == "NEEDS_REVIEW":
        return False, {
            "code": "M4_SHOT_NEEDS_REVIEW",
            "message": "该镜存在待人工核对的外部提交（UNKNOWN），请先到③完成对账，不能盲目重发。",
        }
    if latest_job is not None and latest_job.status in ("QUEUED", *M4_IN_FLIGHT_JOB_STATUSES):
        return False, {
            "code": "M4_RETAKE_IN_PROGRESS",
            "message": f"该镜已有任务正在推进（{latest_job.status}），请等待当前重制完成。",
        }
    valid_frozen, invalid_reason = validate_frozen_prompt_for_shot(m4_db, shot, prompt_row)
    if not valid_frozen:
        return False, {
            "code": invalid_reason or "M4_PROMPT_NOT_FROZEN",
            "message": "该镜提示词未冻结或参考绑定已变更，请先到③核对并冻结后再重制。",
        }
    return True, None


def create_retake_job_run(
    m4_db: Session,
    project: M4Project,
    shot_id: str,
    *,
    actor: str,
    variant_id: str = "h3-ref2va-int8-convrot",
    accelerator_id: str = "pdd8",
    resolution_scale: float = 1.0,
    second_pass: dict[str, Any] | None = None,
    upscale: dict[str, Any] | None = None,
    seed: int = 99,
    provider: str = "comfyui",
    style_loras: list[dict[str, Any]] | None = None,
    previous_passed_job_id: str | None = None,
    platform_db: Session | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    """Schedule a single-shot retake run, preserving all historical passed jobs & artifacts."""
    begin_m4_write(m4_db)
    shot = m4_db.get(M4Shot, shot_id)
    if shot is None or shot.project_id != project.id:
        raise HTTPException(404, {"code": "M4_SHOT_NOT_FOUND", "message": "镜头不存在。"})

    if shot.continuity_mode == "same_scene_cut":
        anchor_job, prev_tail_job = resolve_m4_same_scene_cut_sources(
            m4_db,
            shot,
            explicit_previous_job_id=previous_passed_job_id if shot.carry_prev_tail else None,
            explicit_anchor_job_id=previous_passed_job_id if not shot.carry_prev_tail else None,
        )
        prev_passed_id = (prev_tail_job or anchor_job).id if (prev_tail_job or anchor_job) is not None else None
    else:
        prev_job = resolve_m4_continuity_source_job(
            m4_db,
            shot,
            explicit_previous_job_id=previous_passed_job_id,
        )
        prev_passed_id = prev_job.id if prev_job is not None else None

    unique_key = f"retake:{project.id}:{shot_id}:{m4_utcnow().isoformat()}"
    return create_production_run(
        m4_db,
        project,
        actor=actor,
        scope_kind="shot",
        scope_target_ids=[shot_id],
        variant_id=variant_id,
        accelerator_id=accelerator_id,
        resolution_scale=resolution_scale,
        second_pass=second_pass,
        upscale=upscale,
        seed=seed,
        provider=provider,
        idempotency_key=unique_key,
        style_loras=style_loras,
        previous_passed_job_id=prev_passed_id,
        platform_db=platform_db,
        settings=settings,
    )


def control_production_run(
    m4_db: Session,
    project: M4Project,
    run_id: str,
    *,
    actor: str,
    action: str,
) -> dict[str, Any]:
    begin_m4_write(m4_db)
    run = m4_db.get(M4ProductionRun, run_id)
    if run is None or run.project_id != project.id:
        raise HTTPException(404, {"code": "M4_RUN_NOT_FOUND", "message": "排片批次不存在。"})
    act = (action or "").strip().lower()
    now = m4_utcnow()
    jobs = m4_db.scalars(select(M4Job).where(M4Job.run_id == run.id).order_by(M4Job.ordinal)).all()
    has_inflight = any(job.status in M4_IN_FLIGHT_JOB_STATUSES for job in jobs)
    has_unresolved = any(job.status == "NEEDS_REVIEW" for job in jobs)
    if act == "pause":
        if run.status in {"PAUSED", "PAUSE_REQUESTED"}:
            pass
        elif run.status in {"CLAIMED", "RUNNING"}:
            # 正在执行中：先置为 PAUSE_REQUESTED，等当前镜安全落盘后再由 Worker 收口为 PAUSED
            run.status = "PAUSE_REQUESTED"
        elif run.status == "PENDING":
            run.status = "PAUSED"
        else:
            raise HTTPException(409, {"code": "M4_RUN_CANNOT_PAUSE", "message": f"状态 {run.status} 不可暂停。"})
    elif act == "resume":
        if has_unresolved:
            raise HTTPException(409, {
                "code": "M4_RUN_NEEDS_REVIEW", "message": "批次存在待核对镜头，请先完成人工对账后再继续。",
            })
        if run.status not in {"PAUSED", "PAUSE_REQUESTED"}:
            raise HTTPException(409, {
                "code": "M4_RUN_CANNOT_RESUME", "message": "仅 PAUSED 或暂停中状态可恢复继续跑。",
            })
        _require_no_other_active_run(m4_db, project.id, run_id=run.id)
        if has_inflight or (run.status == "PAUSE_REQUESTED" and run.worker_id):
            run.status = "RUNNING"
        else:
            run.status = "PENDING"
            run.worker_id = None
            run.lease_id = None
            run.lease_owner = None
    elif act == "cancel":
        if run.status in {"COMPLETED", "CANCELLED"}:
            raise HTTPException(409, {"code": "M4_RUN_ALREADY_TERMINAL", "message": "批次已结束。"})
        cancel_queued_m4_jobs(jobs, now)
        if run.status in {"CLAIMED", "RUNNING", "PAUSE_REQUESTED", "CANCEL_REQUESTED"} or has_inflight:
            run.status = "CANCEL_REQUESTED"
        elif has_unresolved:
            run.status = "NEEDS_REVIEW"
        else:
            run.status = "CANCELLED"
            run.worker_id = None
            run.lease_id = None
            run.lease_owner = None
    else:
        raise HTTPException(422, {"code": "M4_RUN_ACTION_INVALID", "message": f"不支持的批次控制动作：{act}"})
    run.updated_at = now
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type=f"M4_RUN_{act.upper()}",
            entity_type="m4_production_run",
            entity_id=run.id,
            payload={"status": run.status},
        )
    )
    job_ids = [j.id for j in jobs]
    attempts_by_job: dict[str, list[M4JobAttempt]] = {}
    if job_ids:
        for att in m4_db.scalars(
            select(M4JobAttempt)
            .where(M4JobAttempt.job_id.in_(job_ids))
            .order_by(M4JobAttempt.attempt_no.asc())
        ).all():
            attempts_by_job.setdefault(att.job_id, []).append(att)
    return _serialize_run(run, [_serialize_job(j, attempts_by_job.get(j.id, [])) for j in jobs])


def reconcile_m4_job(
    m4_db: Session,
    project: M4Project,
    job_id: str,
    *,
    actor: str,
    decision: str,
) -> dict[str, Any]:
    """Explicit reconciliation of a NEEDS_REVIEW job (never blind-resubmit without operator choice)."""
    begin_m4_write(m4_db)
    job = m4_db.get(M4Job, job_id)
    if job is None or job.project_id != project.id:
        raise HTTPException(404, {"code": "M4_JOB_NOT_FOUND", "message": "镜头任务不存在。"})
    if job.status != "NEEDS_REVIEW":
        raise HTTPException(
            409,
            {"code": "M4_JOB_NOT_NEEDS_REVIEW", "message": f"当前任务状态为 {job.status}，无需对账。"},
        )

    dec = (decision or "").strip().lower()
    now = m4_utcnow()
    run = m4_db.get(M4ProductionRun, job.run_id)
    if dec == "requeue":
        _require_no_other_active_run(m4_db, project.id, run_id=job.run_id)
        job.status = "QUEUED"
        job.failure_code = None
        job.failure_detail = ""
        job.state_version += 1
        job.updated_at = now
        if run is not None and run.status in {"FAILED", "NEEDS_REVIEW", "PAUSED"}:
            run.status = "PENDING"
            run.updated_at = now
    elif dec == "mark_failed":
        job.status = "FAILED"
        job.state_version += 1
        job.updated_at = now
        if run is not None and run.status in {"NEEDS_REVIEW", "PAUSED"}:
            siblings = m4_db.scalars(select(M4Job).where(M4Job.run_id == run.id)).all()
            if not any(s.status == "NEEDS_REVIEW" for s in siblings):
                cancel_queued_m4_jobs(siblings, now)
                run.status = "FAILED"
                run.updated_at = now
    else:
        raise HTTPException(
            422,
            {"code": "M4_RECONCILE_DECISION_INVALID", "message": "仅支持 requeue 或 mark_failed。"},
        )

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_JOB_RECONCILED",
            entity_type="m4_job",
            entity_id=job.id,
            payload={"decision": dec, "new_status": job.status},
        )
    )
    attempts = m4_db.scalars(
        select(M4JobAttempt)
        .where(M4JobAttempt.job_id == job.id)
        .order_by(M4JobAttempt.attempt_no.asc())
    ).all()
    return _serialize_job(job, attempts)
