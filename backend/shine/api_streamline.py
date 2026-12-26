"""Director-mode streamline endpoints: the convergent ①–④ path.

These routes compose the existing versioned services into the single-click
path a non-expert walks.  They persist intent and read ledgers; the resident
Worker performs every model call and render.  Expert mode keeps its own
entrances unchanged.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import select, text

from shine.api_common import DBSession, app_settings
from shine.api_loras import resolve_image_style_request
from shine.api_operator import Operator
from shine.config import Settings
from shine.director import streamline
from shine.director.contracts import DEFAULT_TOLERANCE_SECONDS
from shine.materialprep.contracts import ImageLoraSelection, ImageStyleRequest
from shine.models import AgentArtifact, utcnow
from shine.schemas import DEFAULT_MAX_SHOT_SECONDS, APIModel
from shine.services import add_audit, require_project

router = APIRouter(prefix="/api/v1", tags=["director streamline"])
SettingsDep = Annotated[Settings, Depends(app_settings)]


# ---------------------------------------------------------------------------
# ① Editable outline
# ---------------------------------------------------------------------------


class OutlineRevisionBody(APIModel):
    expected_sha256: str = Field(min_length=64, max_length=64)
    markdown: str = Field(min_length=1, max_length=60000)


@router.get("/projects/{project_id}/director/outline")
def director_outline(project_id: str, db: DBSession, artifact_id: str | None = None) -> dict[str, Any]:
    """The current outline as an editable body, with questions as hints.

    ``artifact_id`` reads one specific version (for the version history);
    without it the newest non-stale outline wins.  The response always carries
    the version chain of the same document so the workbench can show which
    version is confirmed, which is a fresh draft and which was invalidated.
    """
    from shine.api_director import _confirmed_outline

    require_project(db, project_id)
    if artifact_id is not None:
        row = db.get(AgentArtifact, artifact_id)
        if row is None or row.project_id != project_id or row.kind != "StoryOutline":
            raise HTTPException(404, "STORY_OUTLINE_NOT_FOUND")
    else:
        # Prefer the newest non-stale outline (a fresh edit before confirmation),
        # falling back to the confirmed one.
        row = db.scalars(select(AgentArtifact).where(
            AgentArtifact.project_id == project_id, AgentArtifact.kind == "StoryOutline",
            AgentArtifact.stale.is_(False),
        ).order_by(AgentArtifact.created_at.desc())).first()
    confirmed = _confirmed_outline(db, project_id)
    if row is None:
        return {"artifact_id": None, "markdown": "", "questions": [], "confirmed": False,
                "versions": []}
    version_rows = db.scalars(select(AgentArtifact).where(
        AgentArtifact.project_id == project_id, AgentArtifact.kind == "StoryOutline",
        AgentArtifact.payload_json["document_id"].as_string() == row.payload_json.get("document_id"),
    ).order_by(AgentArtifact.created_at.desc()).limit(30)).all()
    return {
        "artifact_id": row.id,
        "sha256": row.sha256,
        "markdown": streamline.outline_to_markdown(row.payload_json),
        "payload": row.payload_json,
        "questions": list(row.payload_json.get("questions") or []),
        "user_edited": bool(row.payload_json.get("user_edited")),
        "approved": bool(row.approved_at),
        "confirmed": bool(confirmed and confirmed.id == row.id),
        "confirmed_artifact_id": confirmed.id if confirmed else None,
        "versions": [
            {"artifact_id": v.id, "sha256": v.sha256, "created_at": v.created_at.isoformat(),
             "approved": bool(v.approved_at), "stale": bool(v.stale),
             "user_edited": bool(v.payload_json.get("user_edited")),
             "revision_of": v.payload_json.get("revision_of"),
             "confirmed": bool(confirmed and confirmed.id == v.id)}
            for v in version_rows
        ],
    }


@router.post("/projects/{project_id}/director/outline/revision", status_code=201)
def revise_outline(project_id: str, body: OutlineRevisionBody, actor: Operator, db: DBSession) -> dict:
    require_project(db, project_id)
    artifact_id = _outline_by_sha(db, project_id, body.expected_sha256)
    row = db.get(AgentArtifact, artifact_id) if artifact_id else None
    if row is None:
        raise HTTPException(409, "STORY_OUTLINE_CHANGED")
    revision = streamline.revise_outline(db, project_id, row, body.markdown, actor=actor)
    db.commit()
    db.refresh(revision)
    return {"artifact_id": revision.id, "sha256": revision.sha256,
            "markdown": streamline.outline_to_markdown(revision.payload_json),
            "questions": list(revision.payload_json.get("questions") or [])}


def _outline_by_sha(db, project_id: str, sha256: str):
    rows = db.scalars(select(AgentArtifact).where(
        AgentArtifact.project_id == project_id, AgentArtifact.kind == "StoryOutline",
        AgentArtifact.sha256 == sha256, AgentArtifact.stale.is_(False),
    ).order_by(AgentArtifact.created_at.desc())).all()
    return rows[0].id if rows else None


class OutlineConfirmBody(APIModel):
    artifact_id: str = Field(min_length=1, max_length=36)
    expected_sha256: str = Field(min_length=64, max_length=64)


@router.post("/projects/{project_id}/director/outline/confirm")
def confirm_outline(project_id: str, body: OutlineConfirmBody, actor: Operator, db: DBSession) -> dict:
    require_project(db, project_id)
    result = streamline.confirm_outline_director(
        db, project_id, body.artifact_id, body.expected_sha256, actor=actor)
    db.commit()
    return result


# ---------------------------------------------------------------------------
# ② Storyboard book: four settings -> preview -> one paired confirmation
# ---------------------------------------------------------------------------


class StoryboardBookBody(APIModel):
    episode_count: int = Field(ge=1, le=200)
    target_seconds: int = Field(default=60, ge=8, le=3600)
    tolerance_seconds: int = Field(default=DEFAULT_TOLERANCE_SECONDS, ge=0, le=900)
    # The person's own per-shot ceiling.  A book that does not name one starts
    # from the same default the workbench shows; an explicit null keeps the
    # style's current value.  New books cap at DEFAULT_MAX_SHOT_SECONDS (10 s)
    # for local VRAM safety; frozen 10-15 s historical styles still load.
    max_shot_seconds: float | None = Field(
        default=DEFAULT_MAX_SHOT_SECONDS, ge=4.0, le=DEFAULT_MAX_SHOT_SECONDS,
    )


@router.get("/projects/{project_id}/director/storyboard-book")
def get_storyboard_book(project_id: str, db: DBSession) -> dict[str, Any] | None:
    require_project(db, project_id)
    return streamline.latest_storyboard_book(db, project_id)


@router.post("/projects/{project_id}/director/storyboard-book", status_code=201)
def generate_storyboard_book(project_id: str, body: StoryboardBookBody, actor: Operator,
                             db: DBSession) -> dict:
    row = streamline.create_storyboard_book(db, project_id, actor=actor, **body.model_dump())
    db.commit()
    db.refresh(row)
    return {"plan_version": row.version, "plan_sha256": row.sha256,
            "status": row.status,
            "preview": streamline.storyboard_book_preview(db, project_id, row.payload)}


class StoryboardBookConfirmBody(APIModel):
    plan_version: int = Field(ge=1)
    expected_sha256: str = Field(min_length=64, max_length=64)
    style: dict[str, Any] | None = None
    #: Explicit acceptance of a planned duration outside the target window.
    acknowledge_deviation: bool = False


@router.post("/projects/{project_id}/director/storyboard-book/confirm")
def confirm_storyboard_book(project_id: str, body: StoryboardBookConfirmBody, actor: Operator,
                            db: DBSession) -> dict:
    require_project(db, project_id)
    result = streamline.confirm_storyboard_book(
        db, project_id, version=body.plan_version, expected_sha256=body.expected_sha256,
        style=body.style, actor=actor, acknowledge_deviation=body.acknowledge_deviation)
    db.commit()
    return result


# ---------------------------------------------------------------------------
# ③ One generation, per-episode table and confirmation
# ---------------------------------------------------------------------------


class DirectorStoryboardBody(APIModel):
    plan_version: int | None = None


@router.post("/projects/{project_id}/director/storyboard/generate", status_code=202)
def generate_director_storyboard(project_id: str, body: DirectorStoryboardBody, actor: Operator,
                                 db: DBSession) -> dict:
    require_project(db, project_id)
    result = streamline.queue_director_storyboard(db, project_id, actor=actor,
                                                  plan_version=body.plan_version)
    db.commit()
    return result


@router.get("/projects/{project_id}/director/storyboard/state")
def director_storyboard_state(project_id: str, db: DBSession) -> dict:
    require_project(db, project_id)
    return streamline.director_storyboard_state(db, project_id)


@router.get("/projects/{project_id}/director/storyboard/episodes/{episode_id}/shots")
def episode_shots(project_id: str, episode_id: str, db: DBSession) -> dict:
    require_project(db, project_id)
    return streamline.episode_shot_table(db, project_id, episode_id)


class EpisodeRetryBody(APIModel):
    expected_state_version: int = Field(ge=0)


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/retry", status_code=202)
def retry_episode(project_id: str, episode_id: str, body: EpisodeRetryBody, actor: Operator,
                  db: DBSession) -> dict:
    """Re-queue one blocked episode of the director storyboard run."""
    require_project(db, project_id)
    return streamline.retry_director_episode(
        db, project_id, episode_id, expected_state_version=body.expected_state_version, actor=actor)


class ShotRowEditBody(APIModel):
    """One editable fact of a landed shot row (streamline plan §6.1).

    The editorial length and the cut/continue relation are the director's
    own decisions; everything structural (cast, bindings, style) stays with
    the landing gates.
    """

    expected_revision: int = Field(ge=1)
    duration_target_s: float | None = Field(default=None, ge=4, le=15)
    #: ``cut`` starts an independent shot (a new group), ``last_frame`` continues the previous
    #: tail (``continuous``, or ``internal_cut`` behind an in-shot cut's pre-roll), and
    #: ``same_scene_cut`` keeps the same-scene anchor cut the person chose.
    continuity_mode: Literal["cut", "last_frame", "same_scene_cut"] | None = None
    continuity_boundary_kind: Literal["continuous", "internal_cut", "independent"] | None = None
    pre_roll_s: float | None = Field(default=None, ge=0.0, le=3.0)
    continuity_note: str | None = Field(default=None, max_length=500)
    anchor_shot_id: str | None = Field(default=None, max_length=64)
    carry_prev_tail: bool | None = None
    opening_placements: dict[str, Literal["reference", "guide_frame_0"] | None] | None = None


@router.patch("/projects/{project_id}/director/storyboard/shots/{shot_id}")
def edit_shot_row(project_id: str, shot_id: str, body: ShotRowEditBody, actor: Operator,
                  db: DBSession) -> dict:
    result = streamline.revise_director_shot(
        db,
        project_id,
        shot_id,
        expected_revision=body.expected_revision,
        duration_target_s=body.duration_target_s,
        continuity_mode=body.continuity_mode,
        continuity_boundary_kind=body.continuity_boundary_kind,
        pre_roll_s=body.pre_roll_s,
        continuity_note=body.continuity_note,
        anchor_shot_id=body.anchor_shot_id,
        carry_prev_tail=body.carry_prev_tail,
        opening_placements=body.opening_placements,
        actor=actor,
    )
    if result.get("changed"):
        db.commit()
    return {
        "shot_id": result["shot_id"],
        "revision": result["revision"],
        "changed": result["changed"],
        "invalidated_job_ids": result.get("invalidated_job_ids", []),
        "opening_guide_slot": result.get("opening_guide_slot"),
        "opening_guide_blockers": result.get("opening_guide_blockers") or [],
    }


class StoryboardBoundaryOpeningBody(APIModel):
    asset_id: str = Field(min_length=1, max_length=64)
    placement: Literal["reference", "guide_frame_0", "remove"]


class StoryboardBoundaryChangeItem(APIModel):
    """One row of a grouped-continuity batch.

    ``boundary`` is the person's intent for the relation to the previous shot:
    ``independent`` starts a new group from this shot's own references, ``continue``
    reads the previous tail with no pre-roll, ``internal_cut`` reads it behind an
    in-shot cut's pre-roll, ``same_scene_cut`` keeps the same-scene anchor cut, and
    ``unchanged`` touches nothing on the row.
    """

    shot_id: str = Field(min_length=1, max_length=64)
    boundary: Literal["unchanged", "independent", "continue", "internal_cut", "same_scene_cut"] = "unchanged"
    pre_roll_s: float | None = Field(default=None, ge=0.0, le=3.0)
    anchor_shot_id: str | None = Field(default=None, max_length=64)
    carry_prev_tail: bool | None = None
    reason: str = Field(default="", max_length=300)
    opening: StoryboardBoundaryOpeningBody | None = None


class StoryboardBoundaryBatchBody(APIModel):
    base_revision: str | None = Field(default=None, max_length=64)
    changes: list[StoryboardBoundaryChangeItem] = Field(default_factory=list, max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=120)


class StoryboardBoundarySuggestBody(APIModel):
    group_size: int = Field(default=2, ge=1, le=12)


def _boundary_change_dicts(body: StoryboardBoundaryBatchBody) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for item in body.changes:
        data = item.model_dump()
        opening = data.pop("opening", None)
        if opening is not None and opening.get("placement") != "reference":
            data["opening_placements"] = {str(opening["asset_id"]): opening["placement"]}
        changes.append(data)
    return changes


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/boundaries/suggest")
def suggest_storyboard_boundaries(
    project_id: str, episode_id: str, body: StoryboardBoundarySuggestBody, db: DBSession,
) -> dict:
    """Propose an even grouping; nothing is written until the person applies it."""
    require_project(db, project_id)
    from shine.director.grouped_continuity import suggest_7stage_boundary_grouping

    return suggest_7stage_boundary_grouping(db, project_id, episode_id, group_size=body.group_size)


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/boundaries/preview")
def preview_storyboard_boundaries(
    project_id: str, episode_id: str, body: StoryboardBoundaryBatchBody, db: DBSession,
) -> dict:
    """The exact result of a batch, computed by the real write path and rolled back."""
    require_project(db, project_id)
    from shine.director.grouped_continuity import preview_7stage_boundary_changes

    return preview_7stage_boundary_changes(
        db, project_id, episode_id,
        changes=_boundary_change_dicts(body), base_revision=body.base_revision,
    )


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/boundaries/apply")
def apply_storyboard_boundaries(
    project_id: str, episode_id: str, body: StoryboardBoundaryBatchBody,
    actor: Operator, db: DBSession,
) -> dict:
    """Apply a whole batch in one transaction, or write nothing and name every conflict."""
    require_project(db, project_id)
    from shine.director.grouped_continuity import apply_7stage_boundary_changes

    result = apply_7stage_boundary_changes(
        db, project_id, episode_id, actor=actor,
        changes=_boundary_change_dicts(body), base_revision=body.base_revision,
        idempotency_key=body.idempotency_key,
    )
    db.commit()
    return result


class ShotPromptBody(APIModel):
    """The prompt a person wrote for this shot.

    ``freeze`` makes it the submitted text.  The official H3 guidance is
    reviewed as warnings; nothing here refuses a save because of style.
    """

    prompt: str = Field(min_length=1, max_length=12000)
    mode: str = Field(min_length=1, max_length=16)
    freeze: bool = False
    expected_revision: int | None = Field(default=None, ge=1)


@router.get("/projects/{project_id}/director/storyboard/shots/{shot_id}/prompt")
def shot_prompt(project_id: str, shot_id: str, db: DBSession,
                compiler: int = 0) -> dict:
    """The compiled preview, the current frozen revision, and advisory findings."""
    from shine.director.prompt_revisions import shot_prompt_view
    from shine.models import Shot

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    payload = shot_prompt_view(db, project, shot, compiler_preview=bool(compiler))
    db.rollback()
    return payload


@router.post("/projects/{project_id}/director/storyboard/shots/{shot_id}/prompt", status_code=201)
def save_shot_prompt(project_id: str, shot_id: str, body: ShotPromptBody, actor: Operator,
                     db: DBSession) -> dict:
    from shine.director.prompt_revisions import save_shot_prompt as save_prompt
    from shine.models import Shot

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    result = save_prompt(
        db, project, shot, prompt=body.prompt, mode=body.mode, freeze=body.freeze,
        expected_revision=body.expected_revision, actor=actor,
    )
    db.commit()
    db.refresh(shot)
    return {**result, "shot_id": shot.id, "shot_revision": shot.revision}


@router.post("/projects/{project_id}/director/storyboard/shots/{shot_id}/prompt/unfreeze")
def unfreeze_shot_prompt(project_id: str, shot_id: str, actor: Operator, db: DBSession) -> dict:
    from shine.director.prompt_revisions import unfreeze_shot_prompt as unfreeze
    from shine.models import Shot

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    result = unfreeze(db, project, shot, actor=actor)
    db.commit()
    return result


class ShotGenerationModeBody(APIModel):
    generation_mode_override: Literal["auto", "Ref2VA", "I2VA", "L2VA", "FL2VA"] | None = None
    motion_lora_preset: str | None = Field(default=None, max_length=80)
    tail_continuity_mode: Literal["auto", "next_first_frame", "off"] | None = None


@router.put("/projects/{project_id}/director/storyboard/shots/{shot_id}/generation-mode")
def update_shot_generation_mode(
    project_id: str,
    shot_id: str,
    body: ShotGenerationModeBody,
    actor: Operator,
    db: DBSession,
) -> dict:
    """Update a shot's generation-mode override and tail continuity without new DB tables."""
    from shine.director.prompt_revisions import shot_prompt_view
    from shine.models import Shot
    from shine.schemas import ShotSpec

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    spec = ShotSpec.model_validate(shot.spec)
    updates: dict[str, Any] = {}
    if body.motion_lora_preset is not None:
        from shine.comfyops.loras import validate_motion_lora_preset

        try:
            next_preset = validate_motion_lora_preset(body.motion_lora_preset)
            if next_preset != spec.motion_lora_preset:
                updates["motion_lora_preset"] = next_preset
        except ValueError as exc:
            raise HTTPException(422, "MOTION_LORA_PRESET_UNKNOWN") from exc
    if body.generation_mode_override is not None:
        next_override = None if body.generation_mode_override == "auto" else body.generation_mode_override
        if spec.generation_mode_override != next_override:
            updates["generation_mode_override"] = next_override
    if body.tail_continuity_mode is not None:
        next_tail = None if body.tail_continuity_mode == "auto" else body.tail_continuity_mode
        if spec.tail_continuity_mode != next_tail:
            updates["tail_continuity_mode"] = next_tail
    if updates:
        updated = spec.model_copy(update=updates)
        shot.spec = updated.model_dump(mode="json")
        shot.revision += 1
        add_audit(
            db,
            actor,
            "SHOT_GENERATION_MODE_UPDATED",
            "shot",
            shot.id,
            {
                "generation_mode_override": updated.generation_mode_override or "auto",
                "motion_lora_preset": updated.motion_lora_preset,
                "tail_continuity_mode": updated.tail_continuity_mode or "auto",
                "revision": shot.revision,
            },
            project_id=project.id,
        )
        db.commit()
        db.refresh(shot)
    payload = shot_prompt_view(db, project, shot)
    db.rollback()
    return payload


class RequestedAssetBody(APIModel):
    """A material the person says this shot must contain."""

    family: Literal["character", "scene", "prop"]
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=600)
    carrier: Literal["object", "paper", "screen"] | None = None


@router.post("/projects/{project_id}/director/storyboard/shots/{shot_id}/requested-assets", status_code=201)
def add_requested_asset(project_id: str, shot_id: str, body: RequestedAssetBody,
                        actor: Operator, db: DBSession) -> dict:
    """Record the requirement, then queue one bounded rewrite of this shot."""
    from shine.director.shot_revision import add_requested_asset as add_asset
    from shine.models import Shot

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    result = add_asset(db, project, shot, body.model_dump(mode="json"), actor=actor)
    db.commit()
    return result


class SubtitleLineBody(APIModel):
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=200)


class ShotSubtitleBody(APIModel):
    """Lines relative to this shot; they compile into the external subtitle track."""

    lines: list[SubtitleLineBody] = Field(default_factory=list, max_length=12)
    freeze: bool = False


@router.get("/projects/{project_id}/director/storyboard/episodes/{episode_id}/subtitles")
def episode_shot_subtitles(project_id: str, episode_id: str, db: DBSession) -> dict:
    from shine.director.subtitles import episode_shot_subtitles as view

    project = require_project(db, project_id)
    return view(db, project, episode_id)


@router.put("/projects/{project_id}/director/storyboard/shots/{shot_id}/subtitles")
def save_shot_subtitles(project_id: str, shot_id: str, body: ShotSubtitleBody,
                        actor: Operator, db: DBSession) -> dict:
    from shine.director.subtitles import save_shot_subtitle_lines
    from shine.models import Shot

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    result = save_shot_subtitle_lines(
        db, project, shot, [line.model_dump(mode="json") for line in body.lines],
        freeze=body.freeze, actor=actor,
    )
    db.commit()
    return result


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/subtitles/compile", status_code=201)
def compile_episode_subtitles(project_id: str, episode_id: str, actor: Operator,
                              db: DBSession) -> dict:
    from shine.director.subtitles import compile_episode_subtitle_track

    project = require_project(db, project_id)
    result = compile_episode_subtitle_track(db, project, episode_id, actor=actor)
    db.commit()
    return result


class EpisodeConfirmBody(APIModel):
    expected_state_version: int | None = None
    #: Explicit acceptance of a landed episode total outside the target window.
    acknowledge_duration_deviation: bool = False


@router.post("/projects/{project_id}/director/storyboard/episodes/{episode_id}/confirm")
def confirm_episode(project_id: str, episode_id: str, actor: Operator, db: DBSession,
                    body: EpisodeConfirmBody | None = None) -> dict:
    require_project(db, project_id)
    result = streamline.confirm_episode_shots(
        db, project_id, episode_id, actor=actor,
        acknowledge_duration_deviation=(body.acknowledge_duration_deviation if body else False))
    db.commit()
    return result


# ---------------------------------------------------------------------------
# ④ Shot-driven material list (selection/generation reuse the material centre)
# ---------------------------------------------------------------------------


class ShotMaterialsBody(APIModel):
    episode_ids: list[str] | None = Field(default=None, max_length=200)


@router.post("/projects/{project_id}/director/materials/derive")
def derive_materials(project_id: str, body: ShotMaterialsBody, actor: Operator, db: DBSession) -> dict:
    require_project(db, project_id)
    result = streamline.derive_shot_materials(db, project_id, episode_ids=body.episode_ids, actor=actor)
    db.commit()
    return result


# ---------------------------------------------------------------------------
# Unified read-only overview (V2 §5): one projection, project and episode grain
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/director/overview")
def director_overview(project_id: str, db: DBSession, package_id: str | None = None,
                      run_id: str | None = None) -> dict:
    """The only progress aggregate the director page reads.

    Read-only and derived from the real ledgers: a reload returns the same
    answer, and one pending episode never becomes a global stop.
    """
    from shine.director.overview import build_overview

    project = require_project(db, project_id)
    return build_overview(db, project, package_id=package_id, run_id=run_id)


@router.get("/projects/{project_id}/director/episodes/{episode_id}/overview")
def director_episode_overview(project_id: str, episode_id: str, db: DBSession,
                              package_id: str | None = None, run_id: str | None = None) -> dict:
    from shine.director.overview import build_episode_overview

    project = require_project(db, project_id)
    return build_episode_overview(db, project, episode_id, package_id=package_id, run_id=run_id)

# ---------------------------------------------------------------------------
# ⑤⑥ One explicit shoot action (V2 §8): the only main CTA of production
# ---------------------------------------------------------------------------


class ShootBody(APIModel):
    episode_ids: list[str] = Field(min_length=1, max_length=200)
    workflow_profile_id: str | None = Field(default=None, max_length=36)
    #: The dynamic per-shot round's production strategy (model variant,
    #: accelerator, optional second pass / RelayVSR X2).  Mutually exclusive
    #: with ``workflow_profile_id``.
    strategy: dict | None = None
    #: ⑤ 唯一画幅/分辨率控制节点产出的 OutputSpec（宽高/fps/片段长度）。
    output: dict | None = None
    confirm_only: bool = False
    #: 默认 ComfyUI；显式选择 Tela 时冻结本机支持的 Ref2VA 原生协议。
    provider: Literal["comfyui", "tela"] = "comfyui"


@router.post("/projects/{project_id}/director/production/start", status_code=201)
def start_director_production(project_id: str, body: ShootBody, request: Request,
                              actor: Operator, db: DBSession) -> dict:
    """Confirm the selected episodes' package and optionally start the real run.

    This is the only main production action in director mode.  It reuses the
    package and Run engines: the same selection replays the same run, an
    unfinished episode is a named per-episode refusal, and nothing is silently
    switched to a mock renderer.
    """
    # Serialize snapshot lookup and creation across confirmation and one-click
    # start so two concurrent submissions can reuse the same confirmed package.
    db.execute(text("BEGIN IMMEDIATE"))
    project = require_project(db, project_id)
    result = streamline.start_director_production(
        db, project,
        settings=request.app.state.settings,
        episode_ids=body.episode_ids,
        workflow_profile_id=body.workflow_profile_id,
        strategy=body.strategy,
        output=body.output,
        confirm_only=body.confirm_only,
        actor=actor,
        provider=body.provider,
    )
    db.commit()
    return result


# ---------------------------------------------------------------------------
# ④ One material hand-off (V2 §7.3): confirm the decisions and queue the
#    selected candidates under a deterministic request identity
# ---------------------------------------------------------------------------


class MaterialDecisionBody(APIModel):
    requirement_id: str = Field(min_length=1, max_length=36)
    strategy: str = Field(pattern="^(reuse_master|generate|upload|skip|omit_prop)$")
    entity_id: str | None = Field(default=None, max_length=100)
    asset_id: str | None = Field(default=None, max_length=36)


class MaterialCommitBody(ImageStyleRequest):
    plan_revision_id: str = Field(min_length=1, max_length=36)
    expected_snapshot: str = Field(min_length=64, max_length=64)
    decisions: list[MaterialDecisionBody] = Field(min_length=1, max_length=200)
    queue_generation: bool = True
    character_sheet_mode: bool = False
    scene_sheet_mode: bool = False
    image_engine: Literal["qwen_image_2_1", "moss_krea2"] = "qwen_image_2_1"
    engine_params: dict[str, Any] = Field(default_factory=dict)
    notes: str = Field(default="", max_length=600)


@router.post("/projects/{project_id}/director/materials/commit", status_code=201)
def commit_director_materials(project_id: str, body: MaterialCommitBody, actor: Operator,
                              db: DBSession, settings: SettingsDep) -> dict:
    """Record the decisions and queue exactly the selected candidates, once.

    The request identity is derived from what the person confirmed (plan
    revision + the exact decision set), never from a clock.  Confirmation,
    generation batch and commit receipt are written in ONE SQLite transaction:
    an interruption before that commit leaves nothing behind, so the same
    request resubmits cleanly instead of hitting a half-applied
    ``MATERIAL_PLAN_STALE``; a lost response after the commit replays the same
    receipt.  At most one batch is ever generated for the intent.
    """
    from shine.comfy.workflow import graph_hash
    from shine.materialprep import service
    from shine.materialprep.contracts import MaterialConfirmation
    from shine.materialprep.models import MaterialItem
    from shine.services import add_audit

    image_style = (resolve_image_style_request(db, settings, body)
                   if body.queue_generation and body.image_engine != "moss_krea2"
                   and any(row.strategy == "generate" for row in body.decisions) else {})
    require_project(db, project_id)
    decision_rows = sorted(
        ({"requirement_id": row.requirement_id, "strategy": row.strategy,
          "entity_id": row.entity_id, "asset_id": row.asset_id} for row in body.decisions),
        key=lambda row: row["requirement_id"],
    )
    request_key = "director-materials:" + graph_hash({
        "project": project_id,
        "plan_revision_id": body.plan_revision_id,
        "expected_snapshot": body.expected_snapshot,
        "decisions": decision_rows,
        **({"character_sheet_mode": True} if body.queue_generation and body.character_sheet_mode else {}),
        **({"scene_sheet_mode": True} if body.queue_generation and body.scene_sheet_mode else {}),
        **({"image_engine": body.image_engine, "engine_params": body.engine_params}
           if body.queue_generation and body.image_engine != "qwen_image_2_1" else {}),
        **image_style,
    })
    receipt = _material_receipt(db, project_id, request_key)
    if receipt is not None:
        # 回执命中：确认与批次都已存在，但“回绑镜头”是幂等收尾，补做一次，
        # 让早期只写了需求、没绑镜头的确认也能被这次重放修好。
        _bind_adopted_masters(db, project_id, receipt["confirmation"]["plan_revision_id"], actor)
        db.commit()
        return {**receipt, "replayed": True}

    confirmation_body = MaterialConfirmation.model_validate({
        "plan_revision_id": body.plan_revision_id,
        "expected_snapshot": body.expected_snapshot,
        "decisions": [
            {"requirement_id": row["requirement_id"], "strategy": row["strategy"],
             "entity_id": row["entity_id"], "asset_id": row["asset_id"]}
            for row in decision_rows
        ],
        "notes": body.notes,
    })
    try:
        confirmation = service.confirm(db, actor, project_id, confirmation_body, commit=False)
        generate_ids = [row["requirement_id"] for row in confirmation["decisions"]
                        if row["strategy"] == "generate"]
        # 唯一台账裁决：已有 rev=1 MaterialItem 的需求已入过首轮队列，重复确认决策或
        # 仅上传/调整部分项后再提交时，只把尚未入过首轮队列的 generate 项送去 create_batch，
        # 避免 create_batch 因 MATERIAL_NOTHING_TO_GENERATE 回滚整次 confirm。
        already_queued = set(db.scalars(select(MaterialItem.requirement_id).where(
            MaterialItem.project_id == project_id,
            MaterialItem.requirement_id.in_(generate_ids),
            MaterialItem.generation_revision == 1,
        )).all()) if body.queue_generation and generate_ids else set()
        pending_generate_ids = [rid for rid in generate_ids if rid not in already_queued]
        batch = None
        if body.queue_generation and pending_generate_ids:
            batch = service.create_batch(
                db,
                project_id,
                confirmation_id=confirmation["confirmation_id"],
                confirmation_hash=confirmation["confirmation_hash"],
                requirement_ids=pending_generate_ids,
                idempotency_key=request_key + ":" + graph_hash(sorted(pending_generate_ids)),
                rights_id=None,
                commit=False,
                image_style=image_style,
                character_sheet_mode=body.character_sheet_mode,
                scene_sheet_mode=body.scene_sheet_mode,
                image_engine=body.image_engine,
                engine_params=body.engine_params,
                settings=settings,
            )
        result = {
            "confirmation": confirmation,
            "generate_count": len(pending_generate_ids),
            "batch": batch,
            "batch_error": None,
            "request_key": request_key,
            "replayed": False,
        }
        # service.confirm already adopted the masters into the shots (the one
        # executor); quote its count rather than binding a second time.
        bound_shots = confirmation.get("bound_shots", 0)
        add_audit(db, actor, "DIRECTOR_MATERIALS_COMMITTED", "preproduction_plan",
                  confirmation["plan_revision_id"],
                  {"request_key": request_key,
                   "bound_shot_count": bound_shots,
                   "confirmation_id": confirmation["confirmation_id"],
                   "confirmation_hash": confirmation["confirmation_hash"],
                   "generate_count": len(pending_generate_ids),
                   "batch": ({k: batch.get(k) for k in ("run_id", "item_count", "status") if k in batch}
                             if batch else None)},
                  project_id=project_id)
        db.commit()
    except HTTPException:
        # One transaction: a refused batch rolls the confirmation back too, so
        # the person retries the whole intent against an unchanged plan rather
        # than a half-committed revision that no decision can match.
        db.rollback()
        raise
    return result


def _bind_adopted_masters(db, project_id: str, plan_id: str, actor: str) -> int:
    """Idempotent repair of the shot hand-off for a replayed confirmation.

    The binding itself lives in the one confirmation executor
    (``service.confirm`` → ``bind_adopted_masters_to_shots``); this only re-runs
    it so an early receipt that wrote requirements but not shot bindings is
    repaired on replay.
    """
    from shine.materialprep.service import bind_adopted_masters_to_shots

    return bind_adopted_masters_to_shots(db, project_id, plan_id, actor)


def _material_receipt(db, project_id: str, request_key: str) -> dict | None:
    """The receipt of this exact commit, when it already happened.

    A lost HTTP answer must not turn into a second confirmation or a second
    image batch.  The audit row is the existing ledger for that intent; reading
    it needs no new table and no second state machine.
    """
    from shine.models import AuditEvent

    rows = db.scalars(select(AuditEvent).where(
        AuditEvent.project_id == project_id,
        AuditEvent.event_type == "DIRECTOR_MATERIALS_COMMITTED",
    ).order_by(AuditEvent.created_at.desc()).limit(40)).all()
    for row in rows:
        payload = dict(row.payload or {})
        if payload.get("request_key") == request_key:
            return {
                "confirmation": {
                    "plan_revision_id": row.entity_id,
                    "confirmation_id": payload.get("confirmation_id"),
                    "confirmation_hash": payload.get("confirmation_hash"),
                    "decisions": [],
                    "status": "CONFIRMED",
                },
                "generate_count": payload.get("generate_count") or 0,
                "batch": payload.get("batch"),
                "batch_error": payload.get("batch_error"),
                "request_key": request_key,
            }
    return None


class MaterialPromptBody(APIModel):
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = Field(default="", max_length=1200)


def _qwen_prompt_warnings(prompt: str, negative_prompt: str) -> list[str]:
    """Advisory findings for a hand-written image prompt (the standard is guidance)."""
    import re

    from shine.materialprep import qwen_image_standard as standard
    from shine.materialprep.image_prompts import (
        MAX_COMPOSED_NEGATIVE_CHARS,
        MAX_COMPOSED_PROMPT_CHARS,
    )

    warnings: list[str] = []
    slogan_hit = [
        slogan for slogan in standard.QUALITY_SLOGANS
        if re.search(r"(?i)\b" + re.escape(slogan) + r"\b", prompt)
    ]
    if slogan_hit:
        warnings.append("提示词包含质量口号（无画面信息）：" + "、".join(slogan_hit[:6]))
    if not standard.is_prompt_language(prompt):
        warnings.append("提示词含中文；Qwen-Image-2.1 按英文自然句读图，中文通常会被削弱")
    if len(prompt) > MAX_COMPOSED_PROMPT_CHARS:
        warnings.append(f"提示词 {len(prompt)} 字符，超过建议上限 {MAX_COMPOSED_PROMPT_CHARS}")
    if len(negative_prompt) > MAX_COMPOSED_NEGATIVE_CHARS:
        warnings.append(f"负向提示词 {len(negative_prompt)} 字符，超过建议上限 {MAX_COMPOSED_NEGATIVE_CHARS}")
    if not prompt.strip().endswith((".", "!", "?")):
        warnings.append("建议用完整句子收尾；Qwen-Image-2.1 按自然句理解画面")
    return warnings


def _requirement_or_404(db, project_id: str, requirement_id: str):
    from shine.comfyops.models import AssetRequirement

    row = db.get(AssetRequirement, requirement_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(404, "MATERIAL_REQUIREMENT_NOT_FOUND")
    return row


def _composed_requirement_prompt(db, requirement, *, image_style: dict | None = None) -> dict:
    """The prompt the renderer would use now, plus the reason it is unavailable.

    The preview and the render share one composer, so what the person edits is
    what the renderer sends.
    """
    from shine.comfyops.loras import image_style_payload
    from shine.comfyops.models import PreProductionPlan
    from shine.materialprep.brief import context_for_item, current_compiled_brief
    from shine.materialprep.contracts import MaterialImageBrief, MaterialVisualDirection
    from shine.materialprep.models import MaterialItem
    from shine.materialprep.prompt_source import (
        PromptSourceError,
        apply_image_style,
        compose_requirement_prompt,
        frozen_prompt,
        project_visual_facts,
    )

    payload = dict(requirement.payload or {})
    item = db.scalars(select(MaterialItem).where(
        MaterialItem.project_id == requirement.project_id,
        MaterialItem.requirement_id == requirement.id,
    ).order_by(MaterialItem.created_at.desc())).first()
    frozen = frozen_prompt(payload)
    compiled_brief = current_compiled_brief(db, requirement)
    item_brief = (item.payload or {}).get("brief") if item is not None else None
    brief_raw = compiled_brief or item_brief or payload.get("brief")
    plan = db.get(PreProductionPlan, requirement.plan_id) if requirement.plan_id else None
    direction = MaterialVisualDirection.model_validate(
        (plan.payload or {}).get("visual_direction") or {} if plan is not None else {})
    facts = project_visual_facts(db, requirement.project_id,
                                 document_id=(plan.payload or {}).get("document_id") if plan else None)
    recorded_style = image_style_payload(item.payload or {}) if item else {}
    style = image_style or {}
    try:
        args = dict(
            family=str(payload.get("family") or ""),
            brief=MaterialImageBrief.model_validate(brief_raw) if brief_raw else None,
            visual_direction=direction,
            requirement_name=str(payload.get("entity_id") or ""),
            carrier=payload.get("carrier"),
            film_style=facts["film_style"],
            description=str(payload.get("description") or ""),
            manual=frozen,
            world_note=facts["world"],
            world_source=str(facts.get("world_source") or ""),
            style_snapshot=facts.get("snapshot"),
            director_style_binding=facts.get("director_style_binding"),
        )
        base = compose_requirement_prompt(**args, image_style=style, include_triggers=False)
        composed = apply_image_style(base, style)
    except PromptSourceError as exc:
        code = "MATERIAL_BRIEF_NOT_GENERATED" if exc.code == "MATERIAL_BRIEF_MISSING" else exc.code
        return {"prompt": "", "negative_prompt": "", "blocked": code}
    except ValueError:
        return {"prompt": "", "negative_prompt": "", "blocked": "MATERIAL_BRIEF_INVALID"}
    # The next automatic producer answer can change when the active style or
    # script basis changes. A frozen manual prompt has no such dependency.
    draft = not frozen and not compiled_brief and bool(item and (
        style != recorded_style or item.payload.get("brief_basis") != context_for_item(db, item)["brief_basis"]
    ))
    return {"prompt": composed.prompt, "negative_prompt": composed.negative_prompt, "blocked": None,
            "prompt_sha256": composed.sha256, "preview_uses_saved_brief": draft,
            "reparser_meta": compiled_brief.get("reparser_meta") if compiled_brief else None,
            **({"editor_prompt": base.prompt, "editor_negative_prompt": base.negative_prompt,
                "style_preset": style.get("style_preset"),
                "style_loras": style.get("style_loras", [])} if style else {})}


@router.get("/projects/{project_id}/director/materials/requirements/{requirement_id}/prompt")
def material_requirement_prompt(project_id: str, requirement_id: str, db: DBSession, settings: SettingsDep,
                                style_preset: Annotated[str | None, Query(max_length=64)] = None,
                                style_loras: Annotated[str | None, Query(max_length=3000)] = None) -> dict:
    """The frozen prompt, or the prompt the current brief would compose."""
    from shine.materialprep import qwen_image_standard as standard

    image_style = None
    if style_preset is not None or style_loras is not None:
        try:
            selection = TypeAdapter(list[ImageLoraSelection]).validate_json(style_loras or "[]")
            body = ImageStyleRequest(style_preset=style_preset, style_loras=selection)
        except ValidationError as exc:
            raise HTTPException(422, {
                "code": "IMAGE_LORA_SELECTION_INVALID", "message": "生图 LoRA 选择格式不合法。",
            }) from exc
        image_style = resolve_image_style_request(db, settings, body)
    require_project(db, project_id)
    requirement = _requirement_or_404(db, project_id, requirement_id)
    payload = dict(requirement.payload or {})
    frozen = dict(payload.get("manual_prompt") or {})
    preview = _composed_requirement_prompt(db, requirement, image_style=image_style)
    prompt, negative = preview["prompt"], preview["negative_prompt"]
    if frozen.get("prompt"):
        source = "frozen"
    elif prompt:
        source = "composed"
    else:
        source = "empty"
    return {
        "requirement_id": requirement.id,
        "family": payload.get("family"),
        "entity_id": payload.get("entity_id"),
        "description": payload.get("description") or "",
        **preview,
        "source": source,
        "frozen": ({
            "sha256": frozen.get("sha256"),
            "frozen_at": frozen.get("frozen_at"),
            "frozen_by": frozen.get("frozen_by"),
            "chars": len(frozen.get("prompt") or ""),
        } if frozen.get("prompt") else None),
        "warnings": _qwen_prompt_warnings(preview.get("editor_prompt", prompt),
                                         preview.get("editor_negative_prompt", negative)) if prompt else [],
        "standard": {
            "standard_id": standard.STANDARD_ID,
            "standard_version": standard.STANDARD_VERSION,
            "layer_order": list(standard.LAYER_ORDER),
            "quality_slogans": list(standard.QUALITY_SLOGANS),
        },
    }


@router.put("/projects/{project_id}/director/materials/requirements/{requirement_id}/prompt")
def freeze_material_requirement_prompt(project_id: str, requirement_id: str,
                                       body: MaterialPromptBody, actor: Operator,
                                       db: DBSession) -> dict:
    """Freeze a hand-written prompt; the worker then skips the brief and uses it."""
    import hashlib

    from shine.comfy.workflow import graph_hash
    from shine.materialprep import qwen_image_standard as standard

    require_project(db, project_id)
    requirement = _requirement_or_404(db, project_id, requirement_id)
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(422, {"code": "MATERIAL_PROMPT_EMPTY", "message": "提示词不能为空"})
    warnings = _qwen_prompt_warnings(prompt, body.negative_prompt)
    payload = dict(requirement.payload or {})
    payload["manual_prompt"] = {
        "prompt": prompt,
        "negative_prompt": body.negative_prompt.strip(),
        "sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "standard_version": standard.STANDARD_VERSION,
        "frozen_at": utcnow().isoformat() + "Z",
        "frozen_by": actor,
        "warnings": warnings,
    }
    requirement.payload = payload
    requirement.sha256 = graph_hash(payload)
    add_audit(db, actor, "MATERIAL_PROMPT_FROZEN", "asset_requirement", requirement.id,
              {"family": payload.get("family"), "entity_id": payload.get("entity_id"),
               "prompt_sha256": payload["manual_prompt"]["sha256"],
               "warnings": len(warnings)},
              project_id=project_id)
    db.commit()
    return {
        "requirement_id": requirement.id,
        "prompt": prompt,
        "negative_prompt": payload["manual_prompt"]["negative_prompt"],
        "frozen": payload["manual_prompt"],
        "warnings": warnings,
    }


@router.delete("/projects/{project_id}/director/materials/requirements/{requirement_id}/prompt")
def unfreeze_material_requirement_prompt(project_id: str, requirement_id: str,
                                         actor: Operator, db: DBSession) -> dict:
    """Return this requirement to the producer's brief."""
    from shine.comfy.workflow import graph_hash

    require_project(db, project_id)
    requirement = _requirement_or_404(db, project_id, requirement_id)
    payload = dict(requirement.payload or {})
    removed = payload.pop("manual_prompt", None)
    if removed is not None:
        requirement.payload = payload
        requirement.sha256 = graph_hash(payload)
        add_audit(db, actor, "MATERIAL_PROMPT_UNFROZEN", "asset_requirement", requirement.id,
                  {"prompt_sha256": removed.get("sha256")}, project_id=project_id)
    db.commit()
    return {"requirement_id": requirement.id, "unfrozen": removed is not None}


@router.get("/projects/{project_id}/director/materials/requirements")
def director_material_requirements(project_id: str, db: DBSession, settings: SettingsDep,
                                   episode_ids: str | None = None) -> dict:
    """The current requirement list with its real use, without re-deriving it.

    Reading never buys a model call: it answers with the stored ledger rows and
    their shot usage.  The plan is only created by the explicit derive action.
    """
    from shine.comfyops.models import AssetRequirement
    from shine.comfyops.preproduction import current_material_plan
    from shine.materialprep import service
    from shine.materialprep.brief import current_compiled_brief
    from shine.materialprep.service import confirmation_snapshot_hash

    require_project(db, project_id)
    plan = current_material_plan(db, project_id)
    preferences = service.get_material_preferences(db, project_id, settings=settings)
    if plan is None:
        return {"plan_revision_id": None, "expected_snapshot": None,
                "requirements": [], "preferences": preferences}
    rows = db.scalars(select(AssetRequirement).where(
        AssetRequirement.plan_id == plan.id,
        AssetRequirement.project_id == project_id,
    )).all()
    wanted = {item for item in (episode_ids or "").split(",") if item}
    requirements = []
    for row in rows:
        payload = dict(row.payload or {})
        used_episodes = list(payload.get("used_episodes") or [])
        if wanted and not wanted.intersection(used_episodes):
            continue
        # ``bound_asset_id`` is what the person actually confirmed (including a
        # freshly uploaded file); ``matched_master_id`` is only the derivation's
        # suggestion.  The confirmed binding wins, so the row's thumbnail and
        # status update the moment an upload is adopted.
        matched_id = payload.get("bound_asset_id") or payload.get("matched_master_id")
        manual_prompt = dict(payload.get("manual_prompt") or {})
        compiled_brief = current_compiled_brief(db, row)
        used_shot_ids = list(payload.get("used_shot_ids") or [])
        requirements.append({
            "requirement_id": row.id,
            "family": payload.get("family"),
            "entity_id": payload.get("entity_id"),
            "name": payload.get("entity_id"),
            "description": payload.get("description") or "",
            "critical": bool(payload.get("critical", True)),
            "optional": bool(payload.get("optional", False)),
            "user_specified": bool(payload.get("user_specified")),
            "strategy": payload.get("strategy"),
            "manual_prompt": ({
                "sha256": manual_prompt.get("sha256"),
                "chars": len(str(manual_prompt.get("prompt") or "")),
                "frozen_at": manual_prompt.get("frozen_at"),
            } if manual_prompt.get("prompt") else None),
            "reparser_meta": compiled_brief.get("reparser_meta") if compiled_brief else None,
            "variants": list(payload.get("variants") or []),
            "used_shot_ids": used_shot_ids,
            "used_shot_count": len(used_shot_ids),
            "used_episodes": used_episodes,
            "matched_master": ({"asset_id": matched_id,
                                "sha256": payload.get("bound_asset_sha256")}
                               if matched_id else None),
            "shot_binding": service.project_requirement_shot_bindings(
                db,
                project_id,
                family=payload.get("family"),
                entity_id=payload.get("entity_id"),
                current_asset_id=matched_id,
                shot_ids=used_shot_ids,
            ),
            "status": "matched" if matched_id else "missing",
        })
    return {
        "plan_revision_id": plan.id,
        "expected_snapshot": confirmation_snapshot_hash(plan),
        "requirements": requirements,
        "preferences": preferences,
    }


# ---------------------------------------------------------------------------
# Production strategy options (dynamic per-shot round): what the user may pick
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/director/strategy-options")
def director_strategy_options(project_id: str, request: Request, db: DBSession) -> dict:
    """The strategy matrix the director page renders: variants, accelerators,
    second pass, upscale - each with evidence-derived availability.

    Nothing here turns into a pass flag: an unavailable option carries its
    named blocker so the UI explains exactly what is missing instead of
    hiding the choice or substituting another quantization.
    """
    require_project(db, project_id)
    from shine.strategy import strategy_options

    return strategy_options(db, request.app.state.settings)
