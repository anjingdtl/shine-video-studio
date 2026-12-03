"""Derive a bounded continuity reference from immutable rendered bytes.

This module does not create or approve an Asset.  Its caller must persist the
returned bytes as a MediaArtifact with the source job and hash in its lineage.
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
        if lineage.get("source") != _source_identity(db, project_id, source_job_id):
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
            "video_reference": "video/mp4",
            "audio_reference": "audio/wav",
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


_REVERSE_VIEW = re.compile(r"\b(?:reverse[- ](?:angle|shot|focus)|over[-_ ](?:the[-_ ])?shoulder|ots)\b", re.I)
_CHANGED_HEIGHT = re.compile(r"\b(?:low[- ]angle|high[- ]angle|ground[- ]level|overhead)\b", re.I)
_SHOT_SCALE = {
    "ews": "wide", "extreme wide": "wide", "ws": "wide", "wide": "wide",
    "mws": "wide", "medium wide": "wide", "full": "wide", "long": "wide",
    "ms": "medium", "medium": "medium", "mid": "medium",
    "mcu": "medium close", "medium close": "medium close", "medium close up": "medium close",
    "cu": "close", "close up": "close", "close": "close", "ecu": "close", "extreme close up": "close",
    "insert": "close", "detail": "close",
}


def is_reverse_scene_view(camera: Mapping[str, str]) -> bool:
    return (
        camera.get("scene_angle", "").lower() == "reverse"
        or camera.get("camera_setup", "").lower() in {"reverse_focus", "ots_focus"}
        or camera.get("angle", "").strip().lower() == "reverse"
        or bool(_REVERSE_VIEW.search(" ".join(camera.get(key, "") for key in ("angle", "composition", "shot_size"))))
    )


def _shot_scale(camera: Mapping[str, str]) -> str | None:
    normalized = " ".join(re.sub(r"[\s_-]+", " ", camera.get("shot_size", "").lower()).split())
    return _SHOT_SCALE.get(normalized.removesuffix(" shot"))


def _camera_height(camera: Mapping[str, str]) -> str:
    height = camera.get("camera_height", "").lower().replace("_", " ")
    if height:
        return height
    described = _CHANGED_HEIGHT.search(camera.get("angle", ""))
    return described[0].lower().replace("-", " ") if described else "eye level"


def same_scene_cut_needs_scene_plate(
    camera: Mapping[str, str], anchor_camera: Mapping[str, str], *, anchor_has_extra_performers: bool,
) -> bool:
    """Keep a populated anchor only for framing compatible with the established view."""
    opening = camera.get("scene_angle", "")
    anchor_view = anchor_camera.get("scene_angle", "")
    setup = camera.get("camera_setup", "")
    scale, anchor_scale = _shot_scale(camera), _shot_scale(anchor_camera)
    if (
        is_reverse_scene_view(camera)
        or setup in {"flank_axis_two_shot", "dynamic_orbit", "insert_detail"}
        or _camera_height(camera) != _camera_height(anchor_camera)
        or (opening and anchor_view and opening != anchor_view)
    ):
        return True
    # A single may otherwise inherit the establishing shot's other performers.
    if scale == "medium close" and anchor_has_extra_performers:
        return True
    return scale in {"medium", "close"} and scale != anchor_scale


def _tail_matches_opening(camera: Mapping[str, str], previous_camera: Mapping[str, str]) -> bool:
    if not camera and not previous_camera:
        # Legacy explicitly authored continuity before structured camera data.
        return True
    opening = camera.get("scene_angle", "")
    tail_view = previous_camera.get("scene_angle_end") or previous_camera.get("scene_angle")
    scale = _shot_scale(camera)
    return bool(
        opening and opening == tail_view and scale and scale == _shot_scale(previous_camera)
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
    if same_scene_cut_needs_scene_plate(
        spec.camera, anchor_spec.get("camera") or {},
        anchor_has_extra_performers=bool(cast_keys(anchor_spec.get("characters") or []) - cast_keys(spec.characters)),
    ):
        return []

    sources = [ContinuitySourceIntent("scene_anchor", anchor_shot_id, anchor_job_id)]
    if not continuity.carry_prev_tail or not previous_shot_id or previous_shot_id == anchor_shot_id:
        return sources
    if not _tail_matches_opening(spec.camera, shot_spec(previous_shot_id).get("camera") or {}):
        # The prior take changed blocking. Its camera would pull the opening
        # off angle, and the older anchor would rewind the performers' poses.
        return []
    if not continuity.previous_job_id or continuity.previous_job_id != anchor_job_id:
        sources.append(ContinuitySourceIntent("prev_tail", previous_shot_id, continuity.previous_job_id))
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


def _source_identity(db, project_id: str, job_id: str) -> dict:
    """Read the complete source identity; a stale or mock render is never eligible."""
    from shine.models import Job, JobAttempt, MediaArtifact, Shot

    job = db.get(Job, job_id)
    shot = db.get(Shot, job.shot_id) if job else None
    artifact = db.get(MediaArtifact, job.artifact_id) if job and job.artifact_id else None
    attempt = db.get(JobAttempt, artifact.attempt_id) if artifact and artifact.attempt_id else None
    if (
        job is None
        or job.project_id != project_id
        or job.provider != "comfyui"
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
        identity = _source_identity(db, project_id, job_id)
        ensure_storage_writable(db)
        root = output_root(db, settings)
        job = db.get(Job, job_id)
        project = db.get(Project, project_id)
        if project is None:
            raise ValueError("CONTINUITY_PROJECT_MISSING")
        label = shot_label(db, job) if job is not None else "镜号未登记"
        if mode == "same_scene_cut":
            mode_type = "video/mp4" if effective_role_slot == "prev_tail" else "image/png"
        else:
            mode_type = {
                "last_frame": "image/png",
                "hard_frame_anchor": "image/png",
                "video_reference": "video/mp4",
                "audio_reference": "audio/wav",
            }.get(mode, "")
        type_label = type_for_artifact("continuity", mode_type)
        directory = project_type_dir(db, project, type_label, subdir="连续性")
        project_label = project_folder_name(db, project)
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
        if _source_identity(db, project_id, job_id) != identity:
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
    if mode not in {"last_frame", "hard_frame_anchor", "video_reference", "same_scene_cut", "audio_reference"}:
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
    frame = mode in {"last_frame", "hard_frame_anchor"}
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
        if frame:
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
