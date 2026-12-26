"""Manual4 Stage 3 manual H3 prompt management and reference manifest integrity."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.foundation.h3_audio import (
    ensure_narrator_contract,
    has_narrator_contract,
    has_narrator_dialogue,
    sanitize_h3_camera_and_motion_text,
    strip_h3_markdown_formatting,
)
from shine.foundation.h3_references import video_reference_purpose
from shine.manual4.contracts.schemas import canonical_digest
from shine.manual4.contracts.video_reference import (
    video_reference_has_audio as _video_reference_has_audio,
)
from shine.manual4.contracts.video_reference import (
    video_reference_soundtrack_enabled as _video_reference_soundtrack_enabled,
)
from shine.manual4.h3.spec_review import (
    REF_SECTION_ORDER,
    evaluate_prompt_reference_alignment,
    review_h3_prompt,
    split_h3_sections,
)
from shine.manual4.storage.db import begin_m4_write
from shine.manual4.storage.models import (
    M4AssetVersion,
    M4AuditEvent,
    M4ManualPromptRevision,
    M4Project,
    M4Shot,
    M4ShotAssetBinding,
    M4StoryboardRevision,
    m4_utcnow,
)
from shine.manual4.storyboard.parser import canonical_entity_key


def _canonical_sha(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _binding_family_rank(link: M4ShotAssetBinding, asset: M4AssetVersion) -> int:
    """H3 Ref2VA reference slot order: characters (<Subject>) -> other images (<Picture>) -> video -> audio."""
    if link.use_as == "audio":
        return 3
    if link.use_as == "video":
        return 2
    if asset.family == "character":
        return 0
    return 1


def _asset_requested_rank(shot: M4Shot | None, asset: M4AssetVersion, role_label: str) -> int:
    req_assets = list(getattr(shot, "requested_assets", None) or [])
    if not req_assets:
        return 0
    exact_rank: dict[tuple[str, str], int] = {}
    name_rank: dict[tuple[str, str], int] = {}
    bare_rank: dict[str, int] = {}
    for idx, item in enumerate(req_assets):
        if not isinstance(item, dict):
            continue
        fam = str(item.get("family") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        var = str(item.get("variant") or "").strip()
        if not name:
            continue
        exact_rank.setdefault((fam, canonical_entity_key(name, var)), idx)
        name_rank.setdefault((fam, canonical_entity_key(name, "")), idx)
        bare_rank.setdefault(canonical_entity_key(name, ""), idx)

    fam = str(asset.family or "").strip().lower()
    exact_key = (fam, canonical_entity_key(asset.entity_name, asset.variant_name))
    if exact_key in exact_rank:
        return exact_rank[exact_key]
    base_key = (fam, canonical_entity_key(asset.entity_name, ""))
    if base_key in name_rank:
        return name_rank[base_key]
    # A video reference must never be reordered by an unrelated character/prop
    # name that happens to match its label; its order is the binding order.
    if fam == "reference_video":
        return len(req_assets)
    role_base = canonical_entity_key(role_label or asset.entity_name, "")
    if role_base in bare_rank:
        return bare_rank[role_base]
    return len(req_assets)


def order_m4_shot_bindings(
    links: list[M4ShotAssetBinding],
    assets_by_id: dict[str, M4AssetVersion],
    shot: M4Shot | None = None,
) -> list[M4ShotAssetBinding]:
    """Single authoritative binding order matching H3 Ref2VA slot presentation.

    Characters (<Subject 1..N>) always precede non-character images (<Picture>),
    and characters follow the shot's storyboard cast order rather than arbitrary
    promotion/upload order so Shot 1 and later shots bind the exact right face.
    """
    def _sort_key(link: M4ShotAssetBinding) -> tuple[int, int, int, str]:
        asset = assets_by_id.get(link.asset_version_id)
        if asset is None:
            return (9, 0, link.ordinal, link.asset_version_id)
        return (
            _binding_family_rank(link, asset),
            _asset_requested_rank(shot, asset, link.role_label),
            link.ordinal,
            asset.id,
        )

    return sorted(links, key=_sort_key)


def video_reference_soundtrack_enabled(asset: M4AssetVersion) -> bool:
    """Whether this video version's own soundtrack is fed to H3 as an audio reference.

    Only an explicit "keep the original sound" derivation counts. Uploaded,
    library-adopted and reused-shot videos never feed their embedded audio.
    """
    return _video_reference_soundtrack_enabled(asset)


def video_reference_has_audio(asset: M4AssetVersion) -> bool | None:
    return _video_reference_has_audio(asset)


def label_ordered_m4_bindings(
    ordered_links: list[M4ShotAssetBinding],
    assets_by_id: dict[str, M4AssetVersion],
) -> list[tuple[M4ShotAssetBinding, M4AssetVersion, str, int | None, str | None]]:
    """Assign deterministic H3 labels (<Subject 1..>, <Picture k>, <Video k>, <Audio k>).

    The native H3 node presents references as images, then each video (its own
    soundtrack labelled right before the video), then standalone audio. A kept
    soundtrack therefore takes an ``<Audio j>`` label and every standalone audio
    label after it shifts by the number of kept soundtracks.
    """
    labeled: list[tuple[M4ShotAssetBinding, M4AssetVersion, str, int | None, str | None]] = []
    subject_idx = 0
    img_idx = 0
    aud_idx = 0
    vid_idx = 0
    soundtrack_total = 0
    soundtrack_idx = 0
    for link in ordered_links:
        asset = assets_by_id.get(link.asset_version_id)
        if asset is None or asset.status != "promoted":
            continue
        if link.use_as == "video" and video_reference_soundtrack_enabled(asset):
            soundtrack_total += 1
    for link in ordered_links:
        asset = assets_by_id.get(link.asset_version_id)
        if asset is None or asset.status != "promoted":
            continue
        if link.use_as == "audio":
            aud_idx += 1
            labeled.append((link, asset, f"<Audio {soundtrack_total + aud_idx}>", None, None))
        elif link.use_as == "video":
            vid_idx += 1
            audio_label: str | None = None
            if video_reference_soundtrack_enabled(asset):
                soundtrack_idx += 1
                audio_label = f"<Audio {soundtrack_idx}>"
            labeled.append((link, asset, f"<Video {vid_idx}>", None, audio_label))
        else:
            img_idx += 1
            if asset.family == "character":
                subject_idx += 1
                h3_label = f"<Subject {subject_idx}>"
            else:
                h3_label = f"<Picture {img_idx}>"
            labeled.append((link, asset, h3_label, img_idx, None))
    return labeled


def _resolve_m4_same_scene_source_shots(
    m4_db: Session,
    shot: M4Shot,
) -> list[tuple[str, M4Shot]]:
    """Resolve ``[(role_slot, source_shot), ...]`` for a ``same_scene_cut`` M4Shot."""
    if shot.continuity_mode != "same_scene_cut":
        return []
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
    raw_anchor = str(getattr(shot, "anchor_shot_id", None) or "").strip()
    if raw_anchor:
        cand = m4_db.get(M4Shot, raw_anchor)
        if (
            cand is not None
            and cand.storyboard_revision_id == shot.storyboard_revision_id
            and cand.episode_id == shot.episode_id
            and cand.shot_no < shot.shot_no
        ):
            anchor_shot = cand
    if anchor_shot is None:
        anchor_shot = prev_shot
    if anchor_shot is None:
        return []
    sources: list[tuple[str, M4Shot]] = [("scene_anchor", anchor_shot)]
    if (
        bool(getattr(shot, "carry_prev_tail", False))
        and prev_shot is not None
        and prev_shot.id != anchor_shot.id
    ):
        sources.append(("prev_tail", prev_shot))
    return sources


def shot_continuity_virtual_slot_counts(m4_db: Session, shot: M4Shot) -> dict[str, int]:
    """Virtual image/video slots reserved by ``same_scene_cut`` on this shot."""
    counts = {"image": 0, "video": 0, "audio": 0}
    for role_slot, _src in _resolve_m4_same_scene_source_shots(m4_db, shot):
        if role_slot == "scene_anchor":
            counts["image"] += 1
        else:
            counts["video"] += 1
    return counts


def build_shot_reference_manifest(m4_db: Session, shot: M4Shot) -> list[dict[str, Any]]:
    links = m4_db.scalars(
        select(M4ShotAssetBinding)
        .where(M4ShotAssetBinding.shot_id == shot.id)
        .order_by(M4ShotAssetBinding.ordinal)
    ).all()
    assets = (
        {
            a.id: a
            for a in m4_db.scalars(
                select(M4AssetVersion).where(M4AssetVersion.id.in_([link.asset_version_id for link in links]))
            ).all()
        }
        if links
        else {}
    )
    ordered_links = order_m4_shot_bindings(links, assets, shot) if links else []
    manifest: list[dict[str, Any]] = []
    for link, asset, h3_label, image_slot, audio_label in label_ordered_m4_bindings(ordered_links, assets):
        entry: dict[str, Any] = {
            "asset_version_id": asset.id,
            "sha256": asset.sha256,
            "content_type": asset.content_type,
            "family": asset.family,
            "entity_name": asset.entity_name,
            "use_as": link.use_as,
            "role_label": link.role_label or asset.entity_name,
            "ordinal": link.ordinal,
            "h3_label": h3_label,
            "image_slot": image_slot,
            "storage_path": asset.storage_path,
            "media_url": f"/api/v1/manual4/projects/{shot.project_id}/assets/{asset.id}/media",
            "is_mock": bool(asset.is_mock),
        }
        if asset.duration_s is not None:
            entry["duration_s"] = asset.duration_s
        if asset.family == "reference_video":
            purpose = video_reference_purpose(
                None if link.role_label == asset.entity_name else link.role_label, asset.provenance,
            )
            if purpose:
                entry["reference_purpose"] = purpose
            has_audio = video_reference_has_audio(asset)
            if has_audio is not None:
                entry["has_audio"] = has_audio
            if audio_label:
                entry["soundtrack"] = True
                entry["audio_label"] = audio_label
            clip = asset.provenance.get("video_clip") if isinstance(asset.provenance, dict) else None
            if isinstance(clip, dict):
                entry["video_clip"] = {
                    key: clip.get(key)
                    for key in ("source_asset_version_id", "start_s", "end_s", "keep_audio", "trimmed")
                    if clip.get(key) is not None
                }
        manifest.append(entry)
    if shot.continuity_mode == "same_scene_cut":
        img_idx = sum(1 for item in manifest if item.get("use_as") == "image")
        vid_idx = sum(1 for item in manifest if item.get("use_as") == "video")
        next_ord = max((int(item.get("ordinal") or 0) for item in manifest), default=-1) + 1
        for role_slot, src_shot in _resolve_m4_same_scene_source_shots(m4_db, shot):
            if role_slot == "scene_anchor":
                img_idx += 1
                manifest.append(
                    {
                        "asset_version_id": f"continuity:{role_slot}:{src_shot.id}",
                        "sha256": f"continuity:{role_slot}:{src_shot.id}:r{src_shot.revision}",
                        "content_type": "image/png",
                        "family": "continuity",
                        "entity_name": f"same_scene_cut_{role_slot}",
                        "use_as": "image",
                        "role_label": f"同场景定场静帧锚点({src_shot.shot_code})",
                        "role_slot": role_slot,
                        "source_shot_id": src_shot.id,
                        "source_shot_code": src_shot.shot_code,
                        "ordinal": next_ord,
                        "h3_label": f"<Picture {img_idx}>",
                        "image_slot": img_idx,
                        "storage_path": "",
                        "media_url": None,
                        "is_mock": False,
                        "is_continuity_slot": True,
                    }
                )
            else:
                vid_idx += 1
                manifest.append(
                    {
                        "asset_version_id": f"continuity:{role_slot}:{src_shot.id}",
                        "sha256": f"continuity:{role_slot}:{src_shot.id}:r{src_shot.revision}",
                        "content_type": "video/mp4",
                        "family": "continuity",
                        "entity_name": f"same_scene_cut_{role_slot}",
                        "use_as": "video",
                        "role_label": f"上一镜尾段空间更新({src_shot.shot_code})",
                        "role_slot": role_slot,
                        "source_shot_id": src_shot.id,
                        "source_shot_code": src_shot.shot_code,
                        "ordinal": next_ord,
                        "h3_label": f"<Video {vid_idx}>",
                        "image_slot": None,
                        "storage_path": "",
                        "media_url": None,
                        "is_mock": False,
                        "is_continuity_slot": True,
                    }
                )
            next_ord += 1
    return manifest


def shot_continuity_guide_slot(
    m4_db: Session,
    shot: M4Shot,
    manifest: list[dict[str, Any]],
) -> int | None:
    """The ``<Picture N>`` slot of a continued opening, which no shot has any more.

    A ``last_frame`` shot used to carry the previous shot's final frame as one more picture.
    It now holds that shot's own final latent rows instead, so nothing is added to the pictures
    and no label in the prompt names the previous shot.
    """
    return None


def manifest_digest(manifest: list[dict[str, Any]]) -> str:
    stable = [
        {
            "asset_version_id": m["asset_version_id"],
            "sha256": m["sha256"],
            "use_as": m["use_as"],
            "role_label": m["role_label"],
            "h3_label": m.get("h3_label", ""),
            "ordinal": m["ordinal"],
        }
        for m in manifest
    ]
    return _canonical_sha(stable)


def validate_frozen_prompt_for_shot(
    m4_db: Session,
    shot: M4Shot,
    prompt_row: M4ManualPromptRevision | None,
) -> tuple[bool, str | None]:
    if prompt_row is None:
        return False, "M4_PROMPT_NOT_FROZEN"
    if prompt_row.status == "INVALIDATED":
        return False, prompt_row.invalidated_reason or "M4_MANUAL_PROMPT_INVALIDATED"
    if prompt_row.status != "FROZEN":
        return False, "M4_PROMPT_NOT_FROZEN"
    if prompt_row.shot_revision != shot.revision:
        return False, "M4_SHOT_REVISION_CHANGED"
    if abs(float(prompt_row.target_seconds) - float(shot.target_seconds)) > 1e-6:
        return False, "M4_DURATION_CHANGED"
    manifest = build_shot_reference_manifest(m4_db, shot)
    links = m4_db.scalars(
        select(M4ShotAssetBinding)
        .where(M4ShotAssetBinding.shot_id == shot.id)
        .order_by(M4ShotAssetBinding.ordinal)
    ).all()
    asset_ids = [link.asset_version_id for link in links]
    assets_by_id = (
        {
            a.id: a
            for a in m4_db.scalars(select(M4AssetVersion).where(M4AssetVersion.id.in_(asset_ids))).all()
        }
        if asset_ids
        else {}
    )
    from shine.manual4.status.readiness import evaluate_shot_ref2va_bindings

    ok_ref, ref_code, _ = evaluate_shot_ref2va_bindings(
        links,
        assets_by_id,
        virtual_slots=shot_continuity_virtual_slot_counts(m4_db, shot),
    )
    if not ok_ref:
        return False, (
            "M4_PROJECT_REQUIRES_REF2VA"
            if ref_code in {"PROJECT_REQUIRES_REF2VA", "M4_SHOT_REQUIRES_REF2VA_REFERENCE"}
            else (ref_code or "M4_PROJECT_REQUIRES_REF2VA")
        )
    if prompt_row.reference_manifest_sha256 != manifest_digest(manifest):
        return False, "M4_REFERENCE_MANIFEST_CHANGED"
    if has_narrator_dialogue(shot.dialogue) and not has_narrator_contract(prompt_row.prompt_text):
        return False, "M4_NARRATOR_CONTRACT_REQUIRED"
    return True, None


def _get_confirmed_shot(m4_db: Session, project: M4Project, shot_id: str) -> tuple[M4StoryboardRevision, M4Shot]:
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(409, {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先确认①人工分镜计划。"})
    shot = m4_db.get(M4Shot, shot_id)
    if shot is None or shot.project_id != project.id or shot.storyboard_revision_id != confirmed.id:
        raise HTTPException(404, {"code": "M4_SHOT_NOT_FOUND", "message": "当前分镜版本中未找到该镜头。"})
    return confirmed, shot


_SPATIAL_CUE = re.compile(
    r"\b(?:left|right|toward|across|along|behind|beside|foreground|background|doorway|in front of)\b"
    r"|左|右|朝|沿着|穿过|面向|背后|身旁|前景|后景|门口",
    re.I,
)
_PHYSICAL_CUE = re.compile(
    r"\b(?:walk|step|turn|lift|lower|reach|hold|stop|lean|settle|open|close|shift|move|push|pull|"
    r"cross|sit|stand|look|glance|run)(?:s|ed|ing)?\b|走|迈|转|抬|放下|伸|握|停|靠|推|拉|坐|站|看|跑",
    re.I,
)
_D_BLOCK_RE = re.compile(r"<\s*d\s*>.*?<\s*/\s*d\s*>", flags=re.I | re.S)


def classify_m4_prompt_completeness(prompt_text: str) -> Literal["A", "B", "C"]:
    """Decide what an explicitly requested Stage 3 preview may suggest."""
    sections = split_h3_sections(prompt_text)
    populated = {name for name, body in sections.items() if body.strip()}
    visual = _D_BLOCK_RE.sub("", sections.get("detailed_description", "")).strip()
    if "overall_soundscape" in populated and (
        (_SPATIAL_CUE.search(visual) and _PHYSICAL_CUE.search(visual))
        or (len(visual) >= 180 and set(REF_SECTION_ORDER).issubset(sections))
    ):
        return "A"
    if populated == {"detailed_description"} and 0 < len(visual) <= 160:
        sentences = [part for part in re.split(r"[!?。！？\n]+|\.(?!\d)", visual) if part.strip()]
        if 1 <= len(sentences) <= 2:
            return "C"
    return "B"


def preview_prompt_draft(
    m4_db: Session, project: M4Project, shot_id: str, *, prompt_text: str,
) -> dict[str, Any]:
    """Return an editable-by-confirmation proposal without creating a revision."""
    _confirmed, shot = _get_confirmed_shot(m4_db, project, shot_id)
    if not prompt_text.strip():
        raise HTTPException(422, {"code": "M4_PROMPT_EMPTY", "message": "请先填写镜头提示词。"})
    tier = classify_m4_prompt_completeness(prompt_text)
    manifest = build_shot_reference_manifest(m4_db, shot)
    sections = split_h3_sections(prompt_text)
    suggestions: dict[str, str] = {}
    if tier == "A":
        sections = {name: strip_h3_markdown_formatting(body) for name, body in sections.items()}
        sections["detailed_description"] = sanitize_h3_camera_and_motion_text(
            sections["detailed_description"], preserve_prose=True,
        )
    else:
        if tier == "C":
            detail_body = sections["detailed_description"].strip("\r\n")
            suggestions["detailed_description"] = (
                "A single continuous full-frame cinematic medium shot set in one unified scene, "
                "framing the action in a single natural environment. "
                + detail_body
                + "\nKeep the described positions or movement readable against a fixed landmark. "
                "Establish the opening physical state, show the stated change within the shot, "
                "then let the resulting state settle."
            )
            if manifest:
                subject_lines = [
                    f"{item['h3_label']} is shown in <Picture {item['image_slot']}>."
                    for item in manifest
                    if item["use_as"] == "image"
                    and item["h3_label"].startswith("<Subject ")
                    and item["h3_label"] in detail_body
                ]
                if subject_lines:
                    suggestions["subject_definitions"] = "\n".join(subject_lines)
                labels = ", ".join(item["h3_label"] for item in manifest)
                suggestions["summary"] = (
                    f"[reference generation] Single continuous full-frame shot using reference labels: {labels}."
                )
                suggestions["retention_analysis"] = (
                    "Retain the bound subject's face and outfit from the reference image "
                    "within one unified full-frame scene."
                )
        if not sections.get("overall_soundscape", "").strip():
            suggestions["overall_soundscape"] = (
                "Use the pictured location's ambience and time the foley to the visible actions."
            )
        if tier == "B" and manifest:
            if not sections.get("subject_definitions", "").strip():
                suggestions["subject_definitions"] = "\n".join(
                    f"{item['h3_label']} is shown in <Picture {item['image_slot']}>."
                    for item in manifest if item["use_as"] == "image" and item["h3_label"].startswith("<Subject ")
                )
            if not sections.get("summary", "").strip():
                labels = ", ".join(item["h3_label"] for item in manifest)
                suggestions["summary"] = f"[reference generation] Reference labels used: {labels}."
            if not sections.get("retention_analysis", "").strip():
                suggestions["retention_analysis"] = "Keep the identities and objects assigned to the bound references."
    if not sections.get("non_diegetic_music", "").strip():
        suggestions["non_diegetic_music"] = "N/A"
    sections.update(suggestions)
    text = "\n\n".join(f"{name}:\n{sections.get(name, '')}" for name in REF_SECTION_ORDER)
    text, _narrator_appended = ensure_narrator_contract(text, shot.dialogue)
    guide_slot = shot_continuity_guide_slot(m4_db, shot, manifest)
    return {
        "tier": tier,
        "prompt_text": text,
        "warnings": review_h3_prompt(
            text,
            dialogue=shot.dialogue,
            duration_s=shot.target_seconds,
            reference_manifest=manifest,
            continuity_guide_slot=guide_slot,
        ),
        "reference_alignment": evaluate_prompt_reference_alignment(
            text,
            manifest,
            mode="Ref2VA",
            continuity_guide_slot=guide_slot,
        ),
    }


def save_prompt_draft(
    m4_db: Session,
    project: M4Project,
    shot_id: str,
    *,
    actor: str,
    prompt_text: str,
    new_revision: bool = False,
) -> dict[str, Any]:
    _confirmed, shot = _get_confirmed_shot(m4_db, project, shot_id)
    text = prompt_text
    manifest = build_shot_reference_manifest(m4_db, shot)
    guide_slot = shot_continuity_guide_slot(m4_db, shot, manifest)
    warnings = review_h3_prompt(
        text,
        mode="Ref2VA",
        dialogue=shot.dialogue,
        duration_s=shot.target_seconds,
        reference_manifest=manifest,
        continuity_guide_slot=guide_slot,
    )

    draft = m4_db.scalar(
        select(M4ManualPromptRevision)
        .where(M4ManualPromptRevision.shot_id == shot.id, M4ManualPromptRevision.status == "DRAFT")
        .order_by(M4ManualPromptRevision.revision.desc())
        .limit(1)
    )
    now = m4_utcnow()
    p_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    m_sha = manifest_digest(manifest)
    if new_revision and draft is not None:
        if (draft.prompt_sha256, draft.shot_revision, draft.reference_manifest_sha256) == (p_sha, shot.revision, m_sha):
            return _serialize_prompt(draft)
        draft.status = "SUPERSEDED"
        draft.updated_at = now
        draft = None
    if draft is None:
        latest_rev = m4_db.scalar(
            select(M4ManualPromptRevision.revision)
            .where(M4ManualPromptRevision.shot_id == shot.id)
            .order_by(M4ManualPromptRevision.revision.desc())
            .limit(1)
        )
        draft = M4ManualPromptRevision(
            project_id=project.id,
            shot_id=shot.id,
            revision=int(latest_rev or 0) + 1,
            status="DRAFT",
            prompt_text=text,
            prompt_sha256=p_sha,
            shot_revision=shot.revision,
            target_seconds=shot.target_seconds,
            generation_mode="Ref2VA",
            reference_manifest=manifest,
            reference_manifest_sha256=m_sha,
            warnings=warnings,
        )
        m4_db.add(draft)
        m4_db.flush()
    else:
        draft.prompt_text = text
        draft.prompt_sha256 = p_sha
        draft.shot_revision = shot.revision
        draft.target_seconds = shot.target_seconds
        draft.reference_manifest = manifest
        draft.reference_manifest_sha256 = m_sha
        draft.warnings = warnings
        draft.updated_at = now

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_PROMPT_DRAFT_SAVED",
            entity_type="m4_manual_prompt_revision",
            entity_id=draft.id,
            payload={"shot_code": shot.shot_code, "revision": draft.revision, "prompt_sha256": p_sha},
        )
    )
    return _serialize_prompt(draft)


def freeze_prompt(
    m4_db: Session,
    project: M4Project,
    shot_id: str,
    *,
    actor: str,
    prompt_text: str | None = None,
) -> dict[str, Any]:
    _confirmed, shot = _get_confirmed_shot(m4_db, project, shot_id)
    links = m4_db.scalars(
        select(M4ShotAssetBinding)
        .where(M4ShotAssetBinding.shot_id == shot.id)
        .order_by(M4ShotAssetBinding.ordinal)
    ).all()
    asset_ids = [link.asset_version_id for link in links]
    assets_by_id = (
        {
            a.id: a
            for a in m4_db.scalars(select(M4AssetVersion).where(M4AssetVersion.id.in_(asset_ids))).all()
        }
        if asset_ids
        else {}
    )
    from shine.manual4.status.readiness import evaluate_shot_ref2va_bindings

    ok_ref, ref_code, ref_msg = evaluate_shot_ref2va_bindings(
        links,
        assets_by_id,
        virtual_slots=shot_continuity_virtual_slot_counts(m4_db, shot),
    )
    if not ok_ref:
        err_code = (
            "M4_PROJECT_REQUIRES_REF2VA"
            if ref_code in {"PROJECT_REQUIRES_REF2VA", "M4_SHOT_REQUIRES_REF2VA_REFERENCE"}
            else (ref_code or "M4_PROJECT_REQUIRES_REF2VA")
        )
        raise HTTPException(
            409,
            {
                "code": err_code,
                "message": f"镜头 {shot.shot_code}：{ref_msg}",
            },
        )
    manifest = build_shot_reference_manifest(m4_db, shot)

    if prompt_text is not None:
        text = prompt_text
    else:
        draft = m4_db.scalar(
            select(M4ManualPromptRevision)
            .where(M4ManualPromptRevision.shot_id == shot.id, M4ManualPromptRevision.status == "DRAFT")
            .order_by(M4ManualPromptRevision.revision.desc())
            .limit(1)
        )
        text = draft.prompt_text if draft else ""

    if not text.strip():
        raise HTTPException(422, {"code": "M4_PROMPT_EMPTY", "message": "人工 H3 提示词不能为空，请填写后冻结。"})

    text, narrator_contract_appended = ensure_narrator_contract(text, shot.dialogue)

    guide_slot = shot_continuity_guide_slot(m4_db, shot, manifest)
    warnings = review_h3_prompt(
        text,
        mode="Ref2VA",
        dialogue=shot.dialogue,
        duration_s=shot.target_seconds,
        reference_manifest=manifest,
        continuity_guide_slot=guide_slot,
    )

    now = m4_utcnow()
    for prior in m4_db.scalars(
        select(M4ManualPromptRevision).where(
            M4ManualPromptRevision.shot_id == shot.id,
            M4ManualPromptRevision.status.in_(["FROZEN", "DRAFT"]),
        )
    ).all():
        prior.status = "SUPERSEDED"
        prior.updated_at = now

    latest_rev = m4_db.scalar(
        select(M4ManualPromptRevision.revision)
        .where(M4ManualPromptRevision.shot_id == shot.id)
        .order_by(M4ManualPromptRevision.revision.desc())
        .limit(1)
    )
    p_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    m_sha = manifest_digest(manifest)
    frozen = M4ManualPromptRevision(
        project_id=project.id,
        shot_id=shot.id,
        revision=int(latest_rev or 0) + 1,
        status="FROZEN",
        prompt_text=text,
        prompt_sha256=p_sha,
        shot_revision=shot.revision,
        target_seconds=shot.target_seconds,
        generation_mode="Ref2VA",
        reference_manifest=manifest,
        reference_manifest_sha256=m_sha,
        warnings=warnings,
        frozen_by=actor,
        frozen_at=now,
    )
    m4_db.add(frozen)
    m4_db.flush()

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_PROMPT_FROZEN",
            entity_type="m4_manual_prompt_revision",
            entity_id=frozen.id,
            payload={
                "shot_code": shot.shot_code,
                "revision": frozen.revision,
                "prompt_sha256": p_sha,
                "reference_manifest_sha256": m_sha,
                "narrator_contract_appended": narrator_contract_appended,
            },
        )
    )
    return _serialize_prompt(frozen)


def batch_freeze_prompts(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Batch freeze shots that have entered prompt text, delegating each item to freeze_prompt."""
    if not items:
        raise HTTPException(
            422,
            {"code": "M4_PROMPT_BATCH_EMPTY", "message": "当前没有可批量冻结的已填提示词镜头。"},
        )

    deduped: list[tuple[str, str | None]] = []
    seen_ids: set[str] = set()
    for item in items:
        sid = str(item.get("shot_id") or "").strip()
        if not sid or sid in seen_ids:
            continue
        seen_ids.add(sid)
        raw_text = item.get("prompt_text")
        deduped.append((sid, str(raw_text) if raw_text is not None else None))

    if not deduped:
        raise HTTPException(
            422,
            {"code": "M4_PROMPT_BATCH_EMPTY", "message": "当前没有可批量冻结的已填提示词镜头。"},
        )

    begin_m4_write(m4_db)
    shots_by_id = {
        s.id: s
        for s in m4_db.scalars(
            select(M4Shot).where(M4Shot.project_id == project.id, M4Shot.id.in_(list(seen_ids)))
        ).all()
    }

    frozen_shot_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for shot_id, prompt_text in deduped:
        shot_row = shots_by_id.get(shot_id)
        shot_code = shot_row.shot_code if shot_row is not None else shot_id[:8]
        try:
            with m4_db.begin_nested():
                freeze_prompt(m4_db, project, shot_id, actor=actor, prompt_text=prompt_text)
            frozen_shot_ids.append(shot_id)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            code = str(detail.get("code") or "M4_PROMPT_BATCH_ERROR")
            msg = str(detail.get("message") or str(exc.detail))
            if code == "M4_PROMPT_EMPTY":
                skipped.append({"shot_id": shot_id, "shot_code": shot_code, "code": code, "reason": msg})
            else:
                errors.append({"shot_id": shot_id, "shot_code": shot_code, "code": code, "message": msg})

    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_PROMPT_BATCH_FROZEN",
            entity_type="m4_project",
            entity_id=project.id,
            payload={
                "requested": len(deduped),
                "frozen": len(frozen_shot_ids),
                "skipped": len(skipped),
                "errors": len(errors),
            },
        )
    )
    return {
        "frozen_shot_ids": frozen_shot_ids,
        "skipped": skipped,
        "errors": errors,
    }


def apply_bulk_prompt_import(
    m4_db: Session,
    project: M4Project,
    *,
    actor: str,
    items: list[dict[str, Any]],
    extractor: str | None = None,
) -> dict[str, Any]:
    """Single authoritative bulk prompt importer: re-checks ±2s mismatch and delegates to save_prompt_draft."""
    from shine.manual4.prompts.bulk_import import evaluate_prompt_duration_mismatch

    if not items:
        raise HTTPException(
            422,
            {"code": "M4_PROMPT_BATCH_EMPTY", "message": "当前没有可批量导入的提示词项。"},
        )

    begin_m4_write(m4_db)
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(
            409,
            {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先确认①人工分镜计划。"},
        )

    requested_items: list[tuple[str, dict[str, Any]]] = []
    for item in items:
        shot_id = str(item.get("shot_id") or "").strip()
        if shot_id:
            requested_items.append((shot_id, item))

    if not requested_items:
        raise HTTPException(
            422,
            {"code": "M4_PROMPT_BATCH_EMPTY", "message": "当前没有可批量导入的提示词项。"},
        )

    shots_by_id = {
        s.id: s
        for s in m4_db.scalars(
            select(M4Shot).where(
                M4Shot.project_id == project.id,
                M4Shot.storyboard_revision_id == confirmed.id,
                M4Shot.id.in_({shot_id for shot_id, _ in requested_items}),
            )
        ).all()
    }

    applied_shot_ids: list[str] = []
    blocked: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    audit = M4AuditEvent(
        project_id=project.id,
        actor=actor,
        stage="production",
        event_type="M4_PROMPT_BULK_IMPORTED",
        entity_type="m4_project",
        entity_id=project.id,
        payload={},
    )
    # The first write starts the outer SQLite transaction before any per-shot savepoint.
    m4_db.add(audit)
    m4_db.flush()

    seen_ids: set[str] = set()
    for shot_id, item in requested_items:
        shot_row = shots_by_id.get(shot_id)
        if shot_id in seen_ids:
            skipped.append(
                {
                    "shot_id": shot_id,
                    "shot_code": shot_row.shot_code if shot_row is not None else shot_id[:8],
                    "code": "M4_PROMPT_DUPLICATE_SHOT",
                    "reason": "同一批次中存在重复目标镜头，已保留首条并跳过此项。",
                }
            )
            continue
        seen_ids.add(shot_id)
        if shot_row is None:
            errors.append(
                {
                    "shot_id": shot_id,
                    "shot_code": shot_id[:8],
                    "code": "M4_SHOT_NOT_FOUND",
                    "message": "当前分镜版本中未找到该镜头。",
                }
            )
            continue

        prompt_text = str(item.get("prompt_text") or "")
        if not prompt_text.strip():
            skipped.append(
                {
                    "shot_id": shot_id,
                    "shot_code": shot_row.shot_code,
                    "code": "M4_PROMPT_EMPTY",
                    "reason": "提示词为空，已跳过。",
                }
            )
            continue

        seconds = item.get("parsed_seconds")
        parsed_seconds = float(seconds) if seconds not in (None, "") else None
        duration_check = evaluate_prompt_duration_mismatch(parsed_seconds, float(shot_row.target_seconds))
        if duration_check["blocking"]:
            blocked.append(
                {
                    "shot_id": shot_id,
                    "shot_code": shot_row.shot_code,
                    "code": duration_check["code"],
                    "message": duration_check["message"],
                    "parsed_seconds": parsed_seconds,
                    "planned_seconds": float(shot_row.target_seconds),
                    "delta_seconds": duration_check["delta_seconds"],
                    "duration_check": duration_check,
                }
            )
            continue

        try:
            with m4_db.begin_nested():
                save_prompt_draft(m4_db, project, shot_id, actor=actor, prompt_text=prompt_text)
            applied_shot_ids.append(shot_id)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            errors.append(
                {
                    "shot_id": shot_id,
                    "shot_code": shot_row.shot_code,
                    "code": str(detail.get("code") or "M4_PROMPT_BULK_ERROR"),
                    "message": str(detail.get("message") or str(exc.detail)),
                }
            )

    audit.payload = {
        "requested": len(requested_items),
        "applied": len(applied_shot_ids),
        "blocked": len(blocked),
        "skipped": len(skipped),
        "errors": len(errors),
        "extractor": extractor or "deterministic",
    }
    return {
        "applied_shot_ids": applied_shot_ids,
        "blocked": blocked,
        "skipped": skipped,
        "errors": errors,
    }


def update_shot_render_options(
    m4_db: Session,
    project: M4Project,
    shot_id: str,
    *,
    actor: str,
    aspect_ratio: str | None = None,
    continuity_mode: str | None = None,
    anchor_shot_id: str | None = None,
    carry_prev_tail: bool | None = None,
    blocking_anchor: str | None = None,
    generation_mode_override: str | None = None,
    motion_lora_preset: str | None = None,
    frame_roles: dict[str, str | None] | None = None,
    tail_continuity_mode: str | None = None,
) -> dict[str, Any]:
    _confirmed, shot = _get_confirmed_shot(m4_db, project, shot_id)
    prev_ar = shot.aspect_ratio
    prev_cm = shot.continuity_mode
    prev_anchor = shot.anchor_shot_id
    prev_carry = bool(shot.carry_prev_tail)
    prev_blocking = str(shot.blocking_anchor or "")
    span = dict(shot.source_span or {}) if isinstance(shot.source_span, dict) else {}
    prev_mode_override = str(span.get("generation_mode_override") or "auto")
    prev_frame_roles = dict(span.get("frame_roles") or {}) if isinstance(span.get("frame_roles"), dict) else {}
    prev_tail_cm = str(span.get("tail_continuity_mode") or "auto")
    if aspect_ratio is not None:
        ar = aspect_ratio.strip()
        if ar not in {"16:9", "9:16"}:
            raise HTTPException(422, {"code": "M4_ASPECT_RATIO_INVALID", "message": f"不支持的画幅：{ar}"})
        shot.aspect_ratio = ar
    if continuity_mode is not None:
        cm = continuity_mode.strip().lower()
        if cm not in {"cut", "same_scene_cut", "last_frame"}:
            raise HTTPException(422, {"code": "M4_CONTINUITY_MODE_INVALID", "message": f"不支持的衔接方式：{cm}"})
        shot.continuity_mode = cm
    if anchor_shot_id is not None:
        cleaned_anchor = anchor_shot_id.strip() or None
        if cleaned_anchor is not None:
            anchor_row = m4_db.get(M4Shot, cleaned_anchor)
            if (
                anchor_row is None
                or anchor_row.project_id != project.id
                or anchor_row.storyboard_revision_id != shot.storyboard_revision_id
                or anchor_row.episode_id != shot.episode_id
                or anchor_row.shot_no >= shot.shot_no
            ):
                raise HTTPException(
                    422,
                    {"code": "M4_ANCHOR_SHOT_INVALID", "message": "定场锚点镜必须为同集前序镜头。"},
                )
        shot.anchor_shot_id = cleaned_anchor
    if carry_prev_tail is not None:
        shot.carry_prev_tail = bool(carry_prev_tail)
    if blocking_anchor is not None:
        shot.blocking_anchor = blocking_anchor.strip()[:240]
    # Invariant: anchor_shot_id / carry_prev_tail belong only to same_scene_cut. An independent cut
    # (or pinned last_frame continuation) must never retain a stale establishing anchor or carry flag.
    if shot.continuity_mode != "same_scene_cut":
        shot.anchor_shot_id = None
        shot.carry_prev_tail = False
    span_changed = False
    if motion_lora_preset is not None:
        from shine.manual4.comfy.h3_adapter import validate_motion_lora_preset

        try:
            validate_motion_lora_preset(motion_lora_preset)
        except ValueError as exc:
            raise HTTPException(
                422, {"code": "MOTION_LORA_PRESET_UNKNOWN", "message": "未知的 Motion LoRA 预设。"},
            ) from exc
        if motion_lora_preset != str(span.get("motion_lora_preset") or "auto"):
            span_changed = True
        if motion_lora_preset == "auto":
            span.pop("motion_lora_preset", None)
        else:
            span["motion_lora_preset"] = motion_lora_preset
    if generation_mode_override is not None:
        norm_mode = generation_mode_override.strip()
        if norm_mode not in {"auto", "Ref2VA", "I2VA", "L2VA", "FL2VA"}:
            raise HTTPException(
                422,
                {"code": "M4_GENERATION_MODE_INVALID", "message": f"不支持的生成模式：{norm_mode}"},
            )
        if norm_mode == "auto":
            span.pop("generation_mode_override", None)
        else:
            span["generation_mode_override"] = norm_mode
        if norm_mode != prev_mode_override:
            span_changed = True
    if frame_roles is not None:
        cleaned_roles: dict[str, str] = {}
        for asset_ver_id, role in frame_roles.items():
            if not role:
                continue
            r_norm = str(role).strip()
            if r_norm not in {"first_frame", "last_frame"}:
                raise HTTPException(
                    422,
                    {"code": "M4_FRAME_ROLE_INVALID", "message": f"不支持的关键帧槽位：{r_norm}"},
                )
            cleaned_roles[str(asset_ver_id)] = r_norm
        if cleaned_roles:
            span["frame_roles"] = cleaned_roles
        else:
            span.pop("frame_roles", None)
        if cleaned_roles != prev_frame_roles:
            span_changed = True
    if tail_continuity_mode is not None:
        norm_tail_cm = tail_continuity_mode.strip().lower()
        if norm_tail_cm not in {"auto", "next_first_frame", "off"}:
            raise HTTPException(
                422,
                {"code": "M4_TAIL_CONTINUITY_INVALID", "message": f"不支持的尾帧衔接方式：{norm_tail_cm}"},
            )
        if norm_tail_cm == "auto":
            span.pop("tail_continuity_mode", None)
        else:
            span["tail_continuity_mode"] = norm_tail_cm
        if norm_tail_cm != prev_tail_cm:
            span_changed = True
    if span_changed:
        shot.source_span = span
        shot.updated_at = m4_utcnow()

    changed = (
        (shot.aspect_ratio != prev_ar)
        or (shot.continuity_mode != prev_cm)
        or (shot.anchor_shot_id != prev_anchor)
        or (bool(shot.carry_prev_tail) != prev_carry)
        or (str(shot.blocking_anchor or "") != prev_blocking)
    )
    invalidated_count = 0
    if changed:
        shot.revision += 1
        shot_sha_payload: dict[str, Any] = {
            "target_seconds": round(float(shot.target_seconds), 4),
            "summary": str(shot.summary or ""),
            "dialogue": list(shot.dialogue or []),
            "requested_assets": list(shot.requested_assets or []),
            "aspect_ratio": str(shot.aspect_ratio or "16:9"),
            "continuity_mode": str(shot.continuity_mode or "cut"),
        }
        if shot.anchor_shot_id:
            shot_sha_payload["anchor_shot_id"] = shot.anchor_shot_id
        if shot.carry_prev_tail:
            shot_sha_payload["carry_prev_tail"] = True
        if str(shot.blocking_anchor or "").strip():
            shot_sha_payload["blocking_anchor"] = str(shot.blocking_anchor).strip()
        shot.content_sha256 = _canonical_sha(shot_sha_payload)
        for pr in m4_db.scalars(
            select(M4ManualPromptRevision).where(
                M4ManualPromptRevision.shot_id == shot.id,
                M4ManualPromptRevision.status == "FROZEN",
            )
        ).all():
            pr.status = "INVALIDATED"
            pr.invalidated_reason = "M4_SHOT_OPTIONS_CHANGED"
            pr.updated_at = m4_utcnow()
            invalidated_count += 1

        # Sync confirmed & any open draft storyboard payloads so Stage 1 and Stage 3 share one truth
        rev_rows = m4_db.scalars(
            select(M4StoryboardRevision).where(
                M4StoryboardRevision.project_id == project.id,
                M4StoryboardRevision.status.in_(["CONFIRMED", "DRAFT"]),
            )
        ).all()
        for rev_row in rev_rows:
            if not isinstance(rev_row.payload, dict) or not isinstance(rev_row.payload.get("episodes"), list):
                continue
            payload_copy = dict(rev_row.payload)
            touched = False
            new_eps: list[dict[str, Any]] = []
            for ep in payload_copy["episodes"]:
                ep_copy = dict(ep)
                new_shots: list[dict[str, Any]] = []
                for psh in ep_copy.get("shots") or []:
                    sh_copy = dict(psh)
                    if sh_copy.get("shot_code") == shot.shot_code:
                        sh_copy["aspect_ratio"] = shot.aspect_ratio
                        sh_copy["continuity_mode"] = shot.continuity_mode
                        if shot.anchor_shot_id:
                            sh_copy["anchor_shot_id"] = shot.anchor_shot_id
                        else:
                            sh_copy.pop("anchor_shot_id", None)
                        if shot.carry_prev_tail:
                            sh_copy["carry_prev_tail"] = True
                        else:
                            sh_copy.pop("carry_prev_tail", None)
                        if str(shot.blocking_anchor or "").strip():
                            sh_copy["blocking_anchor"] = str(shot.blocking_anchor).strip()
                        else:
                            sh_copy.pop("blocking_anchor", None)
                        touched = True
                    new_shots.append(sh_copy)
                ep_copy["shots"] = new_shots
                new_eps.append(ep_copy)
            if touched:
                payload_copy["episodes"] = new_eps
                rev_row.payload = payload_copy
                rev_row.summary_sha256 = canonical_digest(payload_copy)
                rev_row.updated_at = m4_utcnow()

    shot.updated_at = m4_utcnow()
    m4_db.add(
        M4AuditEvent(
            project_id=project.id,
            actor=actor,
            stage="production",
            event_type="M4_SHOT_OPTIONS_UPDATED",
            entity_type="m4_shot",
            entity_id=shot.id,
            payload={
                "aspect_ratio": shot.aspect_ratio,
                "continuity_mode": shot.continuity_mode,
                "tail_continuity_mode": str(span.get("tail_continuity_mode") or "auto"),
                "motion_lora_preset": str(span.get("motion_lora_preset") or "auto"),
                "anchor_shot_id": shot.anchor_shot_id,
                "carry_prev_tail": bool(shot.carry_prev_tail),
                "blocking_anchor": str(shot.blocking_anchor or ""),
                "shot_revision": shot.revision,
                "invalidated_prompts": invalidated_count,
            },
        )
    )
    return {
        "shot_id": shot.id,
        "shot_code": shot.shot_code,
        "shot_revision": shot.revision,
        "aspect_ratio": shot.aspect_ratio,
        "continuity_mode": shot.continuity_mode,
        "tail_continuity_mode": str(span.get("tail_continuity_mode") or "auto"),
        "motion_lora_preset": str(span.get("motion_lora_preset") or "auto"),
        "anchor_shot_id": shot.anchor_shot_id,
        "carry_prev_tail": bool(shot.carry_prev_tail),
        "blocking_anchor": str(shot.blocking_anchor or ""),
    }


def stage1_shot_payload_map(confirmed: M4StoryboardRevision | None) -> dict[str, dict[str, Any]]:
    """Index Stage 1 confirmed payload shot dicts by shot_code."""
    if confirmed is None or not isinstance(confirmed.payload, dict):
        return {}
    by_code: dict[str, dict[str, Any]] = {}
    for ep in confirmed.payload.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        for sh in ep.get("shots") or []:
            if not isinstance(sh, dict):
                continue
            code = str(sh.get("shot_code") or "").strip()
            if code:
                by_code[code] = sh
    return by_code


def resolve_stage1_seed_prompt(
    shot_payload: dict[str, Any] | None,
    shot_row: M4Shot,
) -> tuple[str, str]:
    """Single adjudicator for Stage 1 -> Stage 3 initial prompt pass-through.

    Returns ``(prompt_text, origin_or_skip_reason)``:
    - ``source_prompt``: verbatim Stage 1 H3 prompt text (highest priority)
    - ``verbatim_unverified``: Stage 1 prompt failed verbatim check -> never silently prefill
    - ``storyboard_summary``: Stage 1 shot description/prompt text when no H3 source prompt exists
    - ``empty``: nothing to prefill
    """
    payload = shot_payload or {}
    raw_src = str(payload.get("source_prompt_text") or "").strip()
    if raw_src:
        if payload.get("source_prompt_verbatim_verified", True) is False:
            return "", "verbatim_unverified"
        return raw_src, "source_prompt"
    summary = str(shot_row.summary or "").strip()
    if summary:
        return summary, "storyboard_summary"
    return "", "empty"


def ensure_stage1_prompt_drafts(
    m4_db: Session,
    project: M4Project,
    confirmed: M4StoryboardRevision,
    shots: list[M4Shot],
    *,
    actor: str,
    shot_payload_by_code: dict[str, dict[str, Any]] | None = None,
    allow_summary_fallback: bool = True,
    preserve_invalidated: bool = True,
) -> tuple[list[str], list[dict[str, str]]]:
    """Single executor that passes Stage 1 prompt text into Stage 3 DRAFT revisions.

    Never overwrites existing DRAFT/FROZEN (or INVALIDATED when ``preserve_invalidated``)
    revisions and never auto-freezes prompts. Reused by both Stage 1 confirm and Stage 3
    state hydration so existing confirmed projects inherit the exact same behavior.
    """
    if not shots:
        return [], []
    payload_map = (
        shot_payload_by_code
        if shot_payload_by_code is not None
        else stage1_shot_payload_map(confirmed)
    )
    existing_statuses = ["DRAFT", "FROZEN", "INVALIDATED"] if preserve_invalidated else ["DRAFT", "FROZEN"]
    shot_ids = [sh.id for sh in shots]
    existing_prompt_shots = set(
        m4_db.scalars(
            select(M4ManualPromptRevision.shot_id).where(
                M4ManualPromptRevision.shot_id.in_(shot_ids),
                M4ManualPromptRevision.status.in_(existing_statuses),
            )
        ).all()
    )

    prefilled: list[str] = []
    skipped: list[dict[str, str]] = []
    for sh_row in shots:
        sh_payload = payload_map.get(sh_row.shot_code)
        seed_text, origin = resolve_stage1_seed_prompt(sh_payload, sh_row)
        if origin == "storyboard_summary" and not allow_summary_fallback:
            continue
        if sh_row.id in existing_prompt_shots:
            if origin == "source_prompt" or (origin == "storyboard_summary" and allow_summary_fallback):
                skipped.append({"shot_code": sh_row.shot_code, "reason": "existing_prompt_preserved"})
            continue
        if origin == "verbatim_unverified":
            skipped.append({"shot_code": sh_row.shot_code, "reason": "verbatim_unverified"})
            continue
        if not seed_text:
            continue
        save_prompt_draft(
            m4_db,
            project,
            sh_row.id,
            actor=actor,
            prompt_text=seed_text,
        )
        prefilled.append(sh_row.shot_code)
    return prefilled, skipped


def _serialize_prompt(row: M4ManualPromptRevision) -> dict[str, Any]:
    return {
        "id": row.id,
        "shot_id": row.shot_id,
        "revision": row.revision,
        "status": row.status,
        "prompt_text": row.prompt_text,
        "prompt_sha256": row.prompt_sha256,
        "shot_revision": row.shot_revision,
        "target_seconds": row.target_seconds,
        "generation_mode": row.generation_mode,
        "reference_manifest": row.reference_manifest,
        "reference_manifest_sha256": row.reference_manifest_sha256,
        "warnings": row.warnings,
        "frozen_by": row.frozen_by,
        "frozen_at": row.frozen_at,
        "invalidated_reason": row.invalidated_reason,
        "updated_at": row.updated_at,
    }
