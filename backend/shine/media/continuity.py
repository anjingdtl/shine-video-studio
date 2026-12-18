"""Derive a bounded continuity reference from immutable rendered bytes.

This module does not create or approve an Asset.  Its caller must persist the
returned bytes as a MediaArtifact with the source job and hash in its lineage.

One continuity reference is not derived from pixels at all: ``latent_tail`` is the source
take's own final latent rows, kept as they were sampled.  The shot that continues from it holds
them, and the join adds no generation to the chain; re-drawing the final frame from a picture
is what made a chain drift one step per shot (measured 2026-12-10/11).
"""

from __future__ import annotations

import hashlib
import math
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from shine.comfy.latent_tail import TAIL_LATENT_FRAMES, TAIL_LATENT_ROWS, is_tail_latent
from shine.media.probe import probe_file


@dataclass(frozen=True)
class ContinuityMedia:
    content: bytes
    content_type: str
    source_sha256: str
    start_s: float | None
    end_s: float | None
    duration_s: float | None


@dataclass(frozen=True)
class ContinuityReference:
    """A derived artifact, deliberately distinct from a user-approved Asset."""

    id: str
    project_id: str
    filename: str
    content_type: str
    storage_path: str
    sha256: str
    byte_size: int
    duration_s: float | None
    provenance: dict
    entity_id: str | None = None


def load_continuity_reference(
    db,
    project_id: str,
    artifact_id: str,
    source_job_id: str,
    mode: str,
    *,
    role_slot: str | None = None,
):
    from shine.models import MediaArtifact

    artifact = db.get(MediaArtifact, artifact_id)
    lineage = artifact.provenance if artifact and isinstance(artifact.provenance, dict) else {}
    if (
        artifact is None
        or artifact.project_id != project_id
        or artifact.artifact_kind != "continuity"
        or artifact.is_mock
        or lineage.get("kind") != "continuity_derivative_v1"
        or lineage.get("mode") != mode
    ):
        raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    if role_slot is not None and lineage.get("role_slot") != role_slot:
        raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    if artifact.job_id == source_job_id:
        if lineage.get("source") != _source_identity(db, project_id, source_job_id, mode=mode):
            raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    elif mode == "same_scene_cut" and role_slot is None and lineage.get("role_slot") == "scene_anchor":
        # Pinned worker/preproduction loaders pass continuity.previous_job_id for every
        # derivative; when carry_prev_tail=True, <Video 1> (scene_anchor) comes from the
        # establishing anchor job while previous_job_id names the preceding shot's job.
        # Verify BOTH the artifact's own anchor source identity and source_job_id.
        if (
            not artifact.job_id
            or lineage.get("source") != _source_identity(db, project_id, artifact.job_id)
            or _source_identity(db, project_id, source_job_id) is None
        ):
            raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    else:
        raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    if mode == "same_scene_cut":
        effective_slot = role_slot or lineage.get("role_slot") or "scene_anchor"
        if effective_slot == "prev_tail":
            valid_types = {"video/mp4"}
        else:
            valid_types = {"image/png", "video/mp4"}
        if artifact.content_type not in valid_types:
            raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    else:
        expected_type = {
            "last_frame": "image/png",
            "hard_frame_anchor": "image/png",
            "next_first_frame": "image/png",
            "video_reference": "video/mp4",
            "audio_reference": "audio/wav",
            LATENT_TAIL_MODE: LATENT_TAIL_CONTENT_TYPE,
        }.get(mode)
        if not expected_type or artifact.content_type != expected_type:
            raise ValueError("CONTINUITY_DERIVATIVE_INVALID")
    return ContinuityReference(
        id=artifact.id,
        project_id=artifact.project_id,
        filename=Path(artifact.storage_path).name,
        content_type=artifact.content_type,
        storage_path=artifact.storage_path,
        sha256=artifact.sha256,
        byte_size=artifact.byte_size,
        duration_s=lineage.get("duration_s"),
        provenance=lineage,
    )


def _latest_passed_job_for_shot(db, project_id: str, shot_id: str):
    from sqlalchemy import select

    from shine.models import Job, Shot

    rows = list(db.scalars(
        select(Job)
        .where(
            Job.project_id == project_id,
            Job.shot_id == shot_id,
            Job.status == "PASSED",
            Job.stale.is_(False),
        )
        .order_by(Job.created_at.desc())
    ))
    for job in rows:
        shot = db.get(Shot, job.shot_id)
        if shot is not None and job.shot_revision == shot.revision:
            return job
    return None


def resolve_next_first_frame_source(
    db,
    project_id: str,
    shot,
    *,
    ordered_shot_ids: list[str] | None = None,
) -> tuple[object | None, dict[str, object]]:
    """Single 7-stage adjudicator for the succeeding shot's verified PASSED job."""
    from sqlalchemy import select

    from shine.director.contracts import shot_order
    from shine.models import Job, MediaArtifact, Shot

    ids = list(ordered_shot_ids or [])
    if not ids or shot.id not in ids:
        from shine.director.models import DirectorEpisodePlan

        plan = db.scalars(
            select(DirectorEpisodePlan)
            .where(DirectorEpisodePlan.project_id == project_id)
            .order_by(DirectorEpisodePlan.version.desc())
            .limit(1)
        ).first()
        if plan is not None and isinstance(plan.payload, dict):
            for ep in plan.payload.get("episodes") or []:
                ep_ids = list(ep.get("shot_ids") or []) if isinstance(ep, dict) else []
                if shot.id in ep_ids:
                    ids = ep_ids
                    break
        if not ids or shot.id not in ids:
            all_shots = shot_order(
                db.scalars(select(Shot).where(Shot.project_id == project_id)).all()
            )
            ids = [s.id for s in all_shots]

    next_shot = None
    if shot.id in ids:
        idx = ids.index(shot.id)
        if idx + 1 < len(ids):
            next_shot = db.get(Shot, ids[idx + 1])
    if next_shot is None or next_shot.project_id != project_id:
        return None, {
            "has_next_shot": False,
            "available": False,
            "shot_id": None,
            "shot_code": None,
            "job_id": None,
            "reason_code": "NO_NEXT_SHOT",
            "message": "本镜为当前序列最后一镜，无后一镜可接续首帧。",
        }

    next_label = str(getattr(next_shot, "name", "") or next_shot.id)
    rows = list(
        db.scalars(
            select(Job)
            .where(
                Job.project_id == project_id,
                Job.shot_id == next_shot.id,
                Job.status == "PASSED",
            )
            .order_by(Job.created_at.desc())
        )
    )
    fresh_real: list[Job] = []
    fresh_mock: list[Job] = []
    has_any_passed = False
    for job in rows:
        art = db.get(MediaArtifact, job.artifact_id) if job.artifact_id else None
        if art is not None and art.artifact_kind == "video":
            has_any_passed = True
        if job.stale or job.shot_revision != next_shot.revision:
            continue
        if job.provider == "comfyui":
            try:
                _source_identity(db, project_id, job.id)
            except ValueError:
                continue
            fresh_real.append(job)
        elif art is not None and art.artifact_kind == "video":
            fresh_mock.append(job)

    chosen = fresh_real[0] if fresh_real else (fresh_mock[0] if fresh_mock else None)
    if chosen is not None:
        return chosen, {
            "has_next_shot": True,
            "available": True,
            "shot_id": next_shot.id,
            "shot_code": next_label,
            "job_id": chosen.id,
            "reason_code": None,
            "message": None,
        }
    if has_any_passed:
        return None, {
            "has_next_shot": True,
            "available": False,
            "shot_id": next_shot.id,
            "shot_code": next_label,
            "job_id": None,
            "reason_code": "NEXT_CONTINUITY_SOURCE_STALE",
            "message": (
                f"后一镜「{next_label}」已有旧版成片，但镜头或提示词已改动尚未重拍，"
                "请先重新出片后再接续其首帧。"
            ),
        }
    return None, {
        "has_next_shot": True,
        "available": False,
        "shot_id": next_shot.id,
        "shot_code": next_label,
        "job_id": None,
        "reason_code": "NEXT_CONTINUITY_SOURCE_MISSING",
        "message": f"后一镜「{next_label}」尚未产出匹配当前版本的通过成片，暂无法提取其首帧作为尾帧。",
    }


def _verified_explicit_job(db, project_id: str, job_id: str, *, require_passed: bool = False):
    from shine.models import Job, Shot

    job = db.get(Job, job_id)
    if job is None or job.project_id != project_id:
        raise ValueError("CONTINUITY_SOURCE_NOT_VERIFIED")
    if require_passed:
        shot = db.get(Shot, job.shot_id)
        if job.status != "PASSED" or job.stale or shot is None or job.shot_revision != shot.revision:
            raise ValueError("CONTINUITY_SOURCE_NOT_VERIFIED")
    return job


@dataclass(frozen=True)
class ContinuitySourceIntent:
    role_slot: str
    shot_id: str | None
    job_id: str | None


_REVERSE_VIEW = re.compile(
    r"\b(?:reverse[-_ ]?(?:angle|shot|focus|ots)|180(?:°|[- ]?deg(?:ree)?)?[- ]?reverse"
    r"|over[-_ ]?(?:the[-_ ])?shoulder|ots|counter[-_ ]?shot)\b",
    re.I,
)
_CHANGED_HEIGHT = re.compile(
    r"\b(?:low[-_ ]?angle|high[-_ ]?angle|ground[-_ ]?level|overhead"
    r"|bird'?s[- ]?eye|worm'?s[- ]?eye|dutch[-_ ]?angle)\b",
    re.I,
)
_SHOT_SCALE = {
    "ews": "wide", "extreme wide": "wide", "ws": "wide", "wide": "wide",
    "wide establishing": "wide", "establishing": "wide", "establishing wide": "wide",
    "mws": "wide", "medium wide": "wide", "full": "wide", "long": "wide",
    "ms": "medium", "medium": "medium", "mid": "medium",
    "medium two": "medium", "two": "medium",
    "mcu": "medium close", "medium close": "medium close", "medium close up": "medium close",
    "cu": "close", "close up": "close", "closeup": "close", "close": "close",
    "ecu": "close", "extreme close up": "close", "extreme closeup": "close",
    "insert": "close", "detail": "close",
}
_SCALE_IN_PROSE = (
    (
        re.compile(r"\b(?:extreme[-_ ]?close[-_ ]?up|extreme[-_ ]?closeup|ecu|insert|detail[-_ ]?shot)\b", re.I),
        "close",
    ),
    (re.compile(r"\b(?:medium[-_ ]?close[-_ ]?up|medium[-_ ]?close|mcu)\b", re.I), "medium close"),
    (re.compile(r"\b(?:close[-_ ]?up|closeup|\bcu\b)\b", re.I), "close"),
    (
        re.compile(
            r"\b(?:extreme[-_ ]?wide|medium[-_ ]?wide|wide[-_ ]?establishing|wide[-_ ]?shot"
            r"|establishing[-_ ]?wide|full[-_ ]?shot|long[-_ ]?shot|\bmws\b|\bews\b|\bws\b)\b",
            re.I,
        ),
        "wide",
    ),
    (
        re.compile(r"\b(?:medium[-_ ]?two[-_ ]?shot|medium[-_ ]?shot|mid[-_ ]?shot|two[-_ ]?shot|\bms\b)\b", re.I),
        "medium",
    ),
)
_POSTURE_BUCKETS = (
    ("seated", re.compile(r"\b(?:seat(?:ed|ing)?|sit(?:s|ting)?|sat|chair)\b", re.I)),
    (
        "standing",
        re.compile(
            r"\b(?:stand(?:s|ing)?|stood|walk(?:s|ing)?|step(?:s|ping)?|pace|pacing"
            r"|stride|striding|cross(?:es|ing)?|rise|rising|rose|upright)\b",
            re.I,
        ),
    ),
    ("kneeling", re.compile(r"\b(?:kneel(?:s|ing)?|knelt|crouch(?:es|ing)?|squat(?:s|ting)?)\b", re.I)),
    ("lying", re.compile(r"\b(?:ly(?:ing)?|lie(?:s)?|lain|reclin(?:e|ed|ing)|prone|supine)\b", re.I)),
)


def _cam_text(camera: Mapping[str, object], key: str) -> str:
    return str(camera.get(key) or "").strip().lower()


def _normalize_token(raw: object) -> str:
    return " ".join(re.sub(r"[\s_-]+", " ", str(raw or "").lower()).split())


def is_reverse_scene_view(camera: Mapping[str, str]) -> bool:
    prose = " ".join(str(camera.get(key) or "") for key in ("angle", "composition", "shot_size"))
    return (
        _cam_text(camera, "scene_angle") == "reverse"
        or _cam_text(camera, "camera_setup") in {"reverse_focus", "ots_focus"}
        or _cam_text(camera, "angle") == "reverse"
        or bool(_REVERSE_VIEW.search(prose))
    )


def shot_framing_scale(camera: Mapping[str, str]) -> str | None:
    """Read the opening framing scale from the recorded camera direction."""
    raw_size = str(camera.get("shot_size") or "")
    if raw_size.strip():
        stripped = re.sub(r"\([^)]*\)", " ", raw_size)
        normalized = _normalize_token(stripped)
        scale = _SHOT_SCALE.get(normalized.removesuffix(" shot").strip())
        if scale:
            return scale
        for pattern, candidate in _SCALE_IN_PROSE:
            if pattern.search(raw_size):
                return candidate
    composition = str(camera.get("composition") or "")
    if composition.strip():
        for pattern, candidate in _SCALE_IN_PROSE:
            if pattern.search(composition):
                return candidate
    return None


def _camera_height(camera: Mapping[str, str]) -> str:
    height = _normalize_token(camera.get("camera_height"))
    if height:
        return height
    described = _CHANGED_HEIGHT.search(" ".join(str(camera.get(key) or "") for key in ("angle", "composition")))
    return _normalize_token(described[0]) if described else "eye level"


def _posture_bucket(text: object) -> str | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    for bucket, pattern in _POSTURE_BUCKETS:
        if pattern.search(raw):
            return bucket
    return None


def _blocking_placements_map(spec_like: object) -> dict[str, tuple[str, str | None]]:
    from shine.asset_identity import character_reference_key

    blocking = getattr(spec_like, "blocking", None) if not isinstance(spec_like, Mapping) else spec_like.get("blocking")
    if blocking is None:
        return {}
    raw_placements = (
        blocking.get("placements") if isinstance(blocking, Mapping) else getattr(blocking, "placements", None)
    ) or []
    result: dict[str, tuple[str, str | None]] = {}
    for item in raw_placements:
        if isinstance(item, Mapping):
            name = item.get("character")
            zone = item.get("zone")
            posture = item.get("posture")
        else:
            name = getattr(item, "character", None)
            zone = getattr(item, "zone", None)
            posture = getattr(item, "posture", None)
        key = character_reference_key(str(name or ""))
        if not key:
            continue
        zone_val = zone.value if hasattr(zone, "value") else str(zone or "")
        result[key] = (zone_val.strip().lower(), _posture_bucket(posture))
    return result


def _frozen_spec(spec_like: object) -> Mapping[str, object] | None:
    """A shot's spec as a mapping, whichever way it was handed over."""
    if isinstance(spec_like, Mapping):
        return spec_like
    if hasattr(spec_like, "model_dump"):
        dumped = spec_like.model_dump(mode="json")
        return dumped if isinstance(dumped, Mapping) else None
    return None


def _stated_performers(spec_like: object, *, through_s: float) -> dict[str, tuple[str, str, str, str]] | None:
    """Where every named performer is in the world, as the shot froze it.

    Read the opening or a sampled point using the same reduction as the
    continuity engine. Historical shots without a world have no such facts.
    """
    from shine.agents import continuity_engine as engine
    from shine.asset_identity import character_reference_key

    spec = _frozen_spec(spec_like)
    world = spec.get("world") if spec is not None else None
    if not isinstance(world, Mapping):
        return None
    states = engine.previous_actor_states(dict(spec), through_s=through_s)
    if not states:
        return None
    return {
        character_reference_key(name): (state.region_id, state.position, state.posture, state.prop_state)
        for name, state in states.items()
    }


def _performers_moved_from_anchor(spec: object, anchor_spec: Mapping[str, object]) -> bool | None:
    """Compare the new opening to the point photographed by the scene anchor.

    Read off the world each shot froze, never off where the camera found
    people: a reverse angle swaps screen left and right without moving a soul,
    and a performer may cross the room inside one frame zone.  Only a fact both
    shots state is compared, and a shot that froze no world answers nothing.
    """
    from shine.agents import continuity_engine as engine
    from shine.asset_identity import character_reference_key
    from shine.foundation.h3 import same_scene_cut_anchor_timestamp

    opening = _stated_performers(spec, through_s=0.0)
    duration = anchor_spec.get("duration_target_s")
    if opening is None or not isinstance(duration, int | float) or duration <= 0:
        return None
    requested = getattr(getattr(spec, "continuity", None), "reference_start_s", None)
    timestamp = min(requested, duration) if requested is not None else None
    at = same_scene_cut_anchor_timestamp(duration, timestamp_s=timestamp)
    anchored = _stated_performers(anchor_spec, through_s=at)
    if anchored is None:
        return None
    shared = set(opening) & set(anchored)
    tokens = anchor_spec.get("character_tokens") or {}
    for change in engine._sorted_state_changes(dict(anchor_spec)):
        subject = engine._declared_name(change.get("subject"), tokens)
        if character_reference_key(subject) in shared and float(change["start_s"]) <= at < float(change["end_s"]):
            return True
    for key in shared:
        for now, before in zip(opening[key], anchored[key], strict=True):
            if now and before and now != before:
                return True
    return False


def _blocking_changed_from_anchor(spec: object, anchor_spec: Mapping[str, object]) -> bool:
    stated = _performers_moved_from_anchor(spec, anchor_spec)
    if stated is not None:
        return stated
    # A shot that froze no world is read as it always was: by frame zone and posture.
    cur_map = _blocking_placements_map(spec)
    anc_map = _blocking_placements_map(anchor_spec)
    if cur_map and anc_map:
        for key in set(cur_map) & set(anc_map):
            cur_zone, cur_posture = cur_map[key]
            anc_zone, anc_posture = anc_map[key]
            if cur_zone and anc_zone and cur_zone != anc_zone:
                return True
            if cur_posture and anc_posture and cur_posture != anc_posture:
                return True
    return False


def same_scene_cut_needs_scene_plate(
    camera: Mapping[str, str],
    anchor_camera: Mapping[str, str],
    *,
    anchor_has_extra_performers: bool,
    blocking_changed: bool = False,
) -> bool:
    """Keep a populated anchor only for framing compatible with the established view."""
    opening = _cam_text(camera, "scene_angle")
    anchor_view = _cam_text(anchor_camera, "scene_angle")
    setup = _cam_text(camera, "camera_setup")
    scale, anchor_scale = shot_framing_scale(camera), shot_framing_scale(anchor_camera)
    if (
        is_reverse_scene_view(camera)
        or setup in {"flank_axis_two_shot", "dynamic_orbit", "insert_detail"}
        or _camera_height(camera) != _camera_height(anchor_camera)
        or (opening and anchor_view and opening != anchor_view)
        or (opening and not anchor_view and opening != "front")
        or (anchor_view and not opening and anchor_view != "front")
        or anchor_has_extra_performers
        or blocking_changed
    ):
        return True
    has_camera_data = any(str(v or "").strip() for v in camera.values())
    if not opening and scale is None and (anchor_view or anchor_scale) and has_camera_data:
        return True
    if scale is not None and anchor_scale is not None and scale != anchor_scale:
        return True
    return scale in {"medium", "close"} and scale != anchor_scale


def _tail_matches_opening(camera: Mapping[str, str], previous_camera: Mapping[str, str]) -> bool:
    if not camera and not previous_camera:
        # Legacy explicitly authored continuity before structured camera data.
        return True
    opening = _cam_text(camera, "scene_angle")
    tail_view = _cam_text(previous_camera, "scene_angle_end") or _cam_text(previous_camera, "scene_angle")
    scale = shot_framing_scale(camera)
    return bool(
        opening and opening == tail_view and scale and scale == shot_framing_scale(previous_camera)
        and _camera_height(camera) == _camera_height(previous_camera)
    )


def same_scene_cut_source_intents(
    db, project_id: str, spec, *, preceding_shot_id: str | None = None,
) -> list[ContinuitySourceIntent]:
    """Read the photographed references needed by the saved shot's opening composition."""
    from shine.asset_identity import character_reference_key, split_character_names
    from shine.models import Job, Shot

    continuity = spec.continuity
    if continuity.mode.value != "same_scene_cut":
        return []

    def job_shot_id(job_id):
        job = db.get(Job, job_id) if job_id else None
        return job.shot_id if job is not None and job.project_id == project_id else None

    def shot_spec(shot_id):
        shot = db.get(Shot, shot_id) if shot_id else None
        if shot is None or shot.project_id != project_id:
            return {}
        return shot.spec or {}

    def cast_keys(characters):
        return {character_reference_key(name) for entry in characters for name in split_character_names(entry)}

    previous_shot_id = continuity.previous_shot_id or job_shot_id(continuity.previous_job_id) or preceding_shot_id
    anchor_shot_id = continuity.anchor_shot_id or job_shot_id(continuity.anchor_job_id) or previous_shot_id
    anchor_job_id = continuity.anchor_job_id
    if anchor_job_id is None and anchor_shot_id == previous_shot_id:
        anchor_job_id = continuity.previous_job_id
    anchor_spec = shot_spec(anchor_shot_id)
    blocking_changed = _blocking_changed_from_anchor(spec, anchor_spec)
    if same_scene_cut_needs_scene_plate(
        spec.camera, anchor_spec.get("camera") or {},
        anchor_has_extra_performers=bool(cast_keys(anchor_spec.get("characters") or []) - cast_keys(spec.characters)),
        blocking_changed=blocking_changed and not continuity.carry_prev_tail,
    ):
        return []

    sources = [ContinuitySourceIntent("scene_anchor", anchor_shot_id, anchor_job_id)]
    if not continuity.carry_prev_tail or not previous_shot_id:
        return [] if blocking_changed else sources
    if previous_shot_id == anchor_shot_id and not blocking_changed:
        return sources
    if not _tail_matches_opening(spec.camera, shot_spec(previous_shot_id).get("camera") or {}):
        # The prior take changed blocking. Its camera would pull the opening
        # off angle, and the older anchor would rewind the performers' poses.
        return []
    tail_job_id = continuity.previous_job_id or (anchor_job_id if previous_shot_id == anchor_shot_id else None)
    distinct_tail = not continuity.previous_job_id or continuity.previous_job_id != anchor_job_id
    if previous_shot_id == anchor_shot_id or distinct_tail:
        sources.append(ContinuitySourceIntent("prev_tail", previous_shot_id, tail_job_id))
    return sources


def continuity_source_jobs(db, project_id: str, spec) -> list[tuple[str, object]]:
    """Resolve all continuity source jobs for a shot as ``[(role_slot, Job), ...]``.

    - ``cut``: ``[]``.
    - ``same_scene_cut``: the compatible photographed references, if needed.
    - Other continuity modes: ``[("primary", job)]`` when resolved, else ``[]``.
    """
    continuity = spec.continuity
    mode = continuity.mode.value
    if mode == "cut":
        return []
    if mode == "same_scene_cut":
        result = []
        for intent in same_scene_cut_source_intents(db, project_id, spec):
            job = None
            if intent.job_id:
                job = _verified_explicit_job(db, project_id, intent.job_id, require_passed=True)
                if intent.shot_id and job.shot_id != intent.shot_id:
                    raise ValueError("CONTINUITY_SOURCE_NOT_VERIFIED")
            elif intent.shot_id:
                job = _latest_passed_job_for_shot(db, project_id, intent.shot_id)
            if job is None:
                break
            result.append((intent.role_slot, job))
        return result

    if continuity.previous_job_id:
        return [("primary", _verified_explicit_job(db, project_id, continuity.previous_job_id))]
    if not continuity.previous_shot_id:
        return []
    job = _latest_passed_job_for_shot(db, project_id, continuity.previous_shot_id)
    return [("primary", job)] if job is not None else []


def continuity_source_job(db, project_id: str, spec):
    """The primary job that really produced this shot's continuity source.

    The stored spec carries the *intent*; the ledger carries the fact.  A
    source is only a source when it really passed, belongs to this project
    and still matches the current shot revision.
    """
    sources = continuity_source_jobs(db, project_id, spec)
    return sources[0][1] if sources else None


def find_continuity_artifact(
    db,
    project_id: str,
    source_job_id: str,
    mode: str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    role_slot: str | None = None,
):
    """An already derived reference of this exact source and window.

    A repair or a restarted Worker must not derive a second copy of the same
    bytes; the derivative is content addressed and reusable as long as its
    lineage still names the same source.
    """
    from sqlalchemy import select

    from shine.models import MediaArtifact

    rows = db.scalars(
        select(MediaArtifact).where(
            MediaArtifact.project_id == project_id,
            MediaArtifact.job_id == source_job_id,
            MediaArtifact.artifact_kind == "continuity",
            MediaArtifact.is_mock.is_(False),
        )
    ).all()
    for artifact in rows:
        lineage = artifact.provenance if isinstance(artifact.provenance, dict) else {}
        if lineage.get("kind") != "continuity_derivative_v1" or lineage.get("mode") != mode:
            continue
        if role_slot is not None and lineage.get("role_slot") != role_slot:
            continue
        if start_s is not None and lineage.get("start_s") != start_s:
            continue
        if end_s is not None and lineage.get("end_s") != end_s:
            continue
        return artifact
    return None


#: The derivative that is the source take's own final latent rows (what a continued shot holds).
LATENT_TAIL_MODE = "latent_tail"
LATENT_TAIL_CONTENT_TYPE = "application/x-safetensors"


def _read_tail_latent(path: Path, expected_sha256: str, source_sha256: str) -> ContinuityMedia:
    """The source take's tail from the ledger's own path, checked against the ledger's digest.

    The file is not derived here and never re-encoded: it is what the renderer saved, and a file
    that is not exactly the held rows is refused rather than trimmed to size.
    """
    if not path.is_file():
        raise ValueError("CONTINUITY_SOURCE_TAIL_MISSING")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256 or not is_tail_latent(path):
        raise ValueError("CONTINUITY_SOURCE_TAIL_INVALID")
    return ContinuityMedia(
        content,
        LATENT_TAIL_CONTENT_TYPE,
        source_sha256,
        None,
        None,
        None,
    )


def _source_identity(db, project_id: str, job_id: str, *, mode: str | None = None) -> dict:
    """Read the complete source identity; a stale or mock render is never eligible."""
    from shine.models import Job, JobAttempt, MediaArtifact, Shot
    from shine.tela.mie_graph import MIE_TELA_PROTOCOL, is_mie_tela_protocol

    job = db.get(Job, job_id)
    request = job.request if job is not None and isinstance(job.request, dict) else {}
    runtime = request.get("tela_runtime")
    # Only the frozen Mie native-tail route writes a verified Tela continuation source.
    # Standalone Tela HTTP and pixel derivatives retain their previous capability boundary.
    mie_tail = (
        mode == LATENT_TAIL_MODE
        and job is not None
        and job.provider == "tela"
        and request.get("tail_latent") is True
        and is_mie_tela_protocol(runtime)
    )
    shot = db.get(Shot, job.shot_id) if job else None
    artifact = db.get(MediaArtifact, job.artifact_id) if job and job.artifact_id else None
    attempt = db.get(JobAttempt, artifact.attempt_id) if artifact and artifact.attempt_id else None
    if (
        job is None
        or job.project_id != project_id
        or (job.provider != "comfyui" and not mie_tail)
        or job.status != "PASSED"
        or job.stale
        or shot is None
        or shot.revision != job.shot_revision
        or artifact is None
        or artifact.project_id != project_id
        or artifact.job_id != job.id
        or artifact.artifact_kind != "video"
        or artifact.is_mock
        or attempt is None
        or attempt.job_id != job.id
        or attempt.output_sha256 != artifact.sha256
        or attempt.output_bytes != artifact.byte_size
    ):
        raise ValueError("CONTINUITY_SOURCE_NOT_VERIFIED")
    return {
        "project_id": project_id,
        "job_id": job.id,
        "shot_id": job.shot_id,
        "shot_revision": job.shot_revision,
        "artifact_id": artifact.id,
        "attempt_id": attempt.id,
        "sha256": artifact.sha256,
        "storage_path": artifact.storage_path,
        **({
            "provider": job.provider,
            "renderer_protocol": MIE_TELA_PROTOCOL,
            "tail_sha256": job.tail_latent_sha256,
        } if mie_tail else {}),
    }


def prepare_continuity_artifact(
    session_factory,
    settings,
    project_id: str,
    job_id: str,
    mode: str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    role_slot: str | None = None,
) -> str:
    """Store a provenance-bound derivative without holding a DB write lock during FFmpeg.

    Recheck the source in the committing transaction.  Orphaned content-addressed
    bytes are harmless if the source changes before that transaction commits.
    """
    from sqlalchemy import select, text

    from shine.media.artifacts import safe_asset_path, store_artifact
    from shine.media.output_layout import (
        ensure_storage_writable,
        output_root,
        project_folder_name,
        project_type_dir,
        type_for_artifact,
    )
    from shine.media.output_names import typed_filename
    from shine.media.video_naming import shot_label
    from shine.models import Job, MediaArtifact, Project

    effective_role_slot = (
        (role_slot or "scene_anchor").strip().lower()
        if mode == "same_scene_cut"
        else (role_slot.strip().lower() if role_slot else None)
    )
    with session_factory() as db:
        identity = _source_identity(db, project_id, job_id, mode=mode)
        ensure_storage_writable(db)
        root = output_root(db, settings)
        job = db.get(Job, job_id)
        project = db.get(Project, project_id)
        if project is None:
            raise ValueError("CONTINUITY_PROJECT_MISSING")
        label = shot_label(db, job) if job is not None else "镜号未登记"
        tail_relative: str | None = None
        tail_sha256: str | None = None
        if mode == LATENT_TAIL_MODE:
            # The source take's own tail, exactly as the renderer saved it when it rendered.
            tail_relative = job.tail_latent_path if job is not None else None
            tail_sha256 = job.tail_latent_sha256 if job is not None else None
            if not tail_relative or not tail_sha256:
                # A keyframe-mode take (I2VA / FL2VA) is sampled by another graph and keeps no
                # tail.  That is a choice about the previous shot, not a stale file: say so.
                if str(getattr(job, "generation_mode", "") or "") in {"I2VA", "FL2VA"}:
                    raise ValueError("CONTINUITY_SOURCE_KEYFRAME_MODE")
                raise ValueError("CONTINUITY_SOURCE_TAIL_MISSING")
        if mode == "same_scene_cut":
            mode_type = "video/mp4" if effective_role_slot == "prev_tail" else "image/png"
        else:
            mode_type = {
                "last_frame": "image/png",
                "hard_frame_anchor": "image/png",
                "next_first_frame": "image/png",
                "video_reference": "video/mp4",
                "audio_reference": "audio/wav",
                LATENT_TAIL_MODE: LATENT_TAIL_CONTENT_TYPE,
            }.get(mode, "")
        type_label = type_for_artifact("continuity", mode_type)
        directory = project_type_dir(db, project, type_label, subdir="连续性")
        project_label = project_folder_name(db, project)
    if mode == LATENT_TAIL_MODE:
        media = _read_tail_latent(
            Path(settings.data_dir) / str(tail_relative), str(tail_sha256), identity["sha256"],
        )
    else:
        media = derive_continuity_media(
            safe_asset_path(root, identity["storage_path"]),
            identity["sha256"],
            mode,
            start_s=start_s,
            end_s=end_s,
            role_slot=effective_role_slot,
            ffmpeg_path=settings.ffmpeg_path,
            ffprobe_path=settings.ffprobe_path,
        )
    lineage = {
        "kind": "continuity_derivative_v1",
        "source": identity,
        "mode": mode,
        "start_s": media.start_s,
        "end_s": media.end_s,
        "duration_s": media.duration_s,
        **({"role_slot": effective_role_slot} if effective_role_slot else {}),
        **(
            {"frames": TAIL_LATENT_FRAMES, "rows": TAIL_LATENT_ROWS}
            if mode == LATENT_TAIL_MODE
            else {}
        ),
    }
    from shine.media.artifacts import artifact_suffix

    slot_tag = f"_{effective_role_slot}" if effective_role_slot else ""
    name = typed_filename(
        project_label, type_label, f"连续性_{mode}{slot_tag}_{label}", artifact_suffix(media.content_type)
    )
    path, digest, size = store_artifact(
        root, project_id, job_id, media.content, media.content_type,
        filename=name, directory=directory,
    )
    with session_factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        if _source_identity(db, project_id, job_id, mode=mode) != identity:
            raise ValueError("CONTINUITY_SOURCE_CHANGED")
        existing = db.scalars(
            select(MediaArtifact).where(
                MediaArtifact.project_id == project_id,
                MediaArtifact.job_id == job_id,
                MediaArtifact.artifact_kind == "continuity",
                MediaArtifact.sha256 == digest,
            )
        ).all()
        for artifact in existing:
            if artifact.provenance == lineage and artifact.byte_size == size:
                return artifact.id
        artifact = MediaArtifact(
            project_id=project_id,
            job_id=job_id,
            attempt_id=identity["attempt_id"],
            artifact_kind="continuity",
            storage_path=path,
            sha256=digest,
            byte_size=size,
            content_type=media.content_type,
            is_mock=False,
            provenance=lineage,
        )
        db.add(artifact)
        db.flush()
        return artifact.id


def derive_continuity_media(
    source: Path,
    expected_sha256: str,
    mode: str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    role_slot: str | None = None,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> ContinuityMedia:
    """Verify the source and extract a frame, video segment, or audio segment.

    The window is explicit in the result. H3 audio/video references must be
    between 2 and 15 seconds; invalid windows are refused, never truncated.
    """
    if mode not in {
        "last_frame",
        "hard_frame_anchor",
        "next_first_frame",
        "video_reference",
        "same_scene_cut",
        "audio_reference",
    }:
        raise ValueError("CONTINUITY_MODE_UNSUPPORTED")
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg or not shutil.which(ffprobe_path):
        raise ValueError("CONTINUITY_MEDIA_TOOLS_UNAVAILABLE")
    if not source.is_file():
        raise ValueError("CONTINUITY_SOURCE_MISSING")
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != expected_sha256:
        raise ValueError("CONTINUITY_SOURCE_HASH_MISMATCH")
    info = probe_file(source, ffprobe_path=ffprobe_path, ffmpeg_path=ffmpeg_path)
    if info.tool != "ffprobe" or not info.duration_s or not math.isfinite(info.duration_s):
        raise ValueError("CONTINUITY_SOURCE_PROBE_FAILED")
    first_frame = mode == "next_first_frame"
    frame = mode in {"last_frame", "hard_frame_anchor", "next_first_frame"}
    still_anchor = mode == "same_scene_cut" and (role_slot or "scene_anchor") == "scene_anchor"
    video_ref = mode == "video_reference" or (mode == "same_scene_cut" and not still_anchor)
    if (frame or still_anchor or video_ref) and not info.has_video:
        raise ValueError("CONTINUITY_SOURCE_VIDEO_MISSING")
    if mode == "audio_reference" and not info.has_audio:
        raise ValueError("CONTINUITY_SOURCE_AUDIO_MISSING")
    if frame:
        if start_s is not None or end_s is not None:
            raise ValueError("CONTINUITY_FRAME_WINDOW_UNSUPPORTED")
        start, end = None, None
    elif still_anchor:
        from shine.foundation.h3 import same_scene_cut_anchor_timestamp

        start = same_scene_cut_anchor_timestamp(info.duration_s, timestamp_s=start_s)
        end = None
    elif mode == "same_scene_cut":
        from shine.foundation.h3 import same_scene_cut_window

        start, end = same_scene_cut_window(
            info.duration_s,
            role_slot=role_slot or "prev_tail",
            start_s=start_s,
            end_s=end_s,
        )
    else:
        end = info.duration_s if end_s is None else end_s
        start = max(0.0, end - 15.0) if start_s is None else start_s
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end > info.duration_s + 0.001
            or not 2 <= end - start <= 15
        ):
            raise ValueError("CONTINUITY_REFERENCE_WINDOW_INVALID")

    with tempfile.TemporaryDirectory(prefix="shine-continuity-") as folder:
        target = Path(folder) / (
            "frame.png" if (frame or still_anchor) else "clip.mp4" if video_ref else "audio.wav"
        )
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        if first_frame:
            command += ["-i", str(source), "-frames:v", "1", str(target)]
        elif frame:
            # Reverse decoding gives the last actual frame, even with variable FPS.
            command += ["-sseof", "-1", "-i", str(source), "-vf", "reverse", "-frames:v", "1", str(target)]
        elif still_anchor:
            command += ["-ss", str(start), "-i", str(source), "-frames:v", "1", str(target)]
        else:
            command += ["-ss", str(start), "-i", str(source), "-t", str(end - start)]
            if video_ref:
                command += ["-map", "0:v:0", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(target)]
            else:
                command += ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", str(target)]
        try:
            result = subprocess.run(command, capture_output=True, timeout=180, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("CONTINUITY_EXTRACTION_FAILED") from exc
        if result.returncode or not target.is_file() or not target.stat().st_size:
            raise ValueError("CONTINUITY_EXTRACTION_FAILED")
        content = target.read_bytes()
    # Catch source replacement during extraction as well as before it.
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("CONTINUITY_SOURCE_HASH_MISMATCH")
    return ContinuityMedia(
        content,
        "image/png" if (frame or still_anchor) else "video/mp4" if video_ref else "audio/wav",
        digest,
        start,
        end,
        None if (frame or still_anchor) else round(end - start, 3),
    )
