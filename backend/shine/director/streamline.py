"""The director-mode streamline: one editable outline, one storyboard book,
one per-episode shot table, one shot-driven material list.

This layer never invents a second execution engine.  It composes the existing
versioned artifacts, the episode-plan contract, the five-role crew chain, the
apply-camera landing gate, the material centre and the director package into a
path a non-expert can walk: import -> edit outline -> confirm -> four settings ->
storyboard book -> confirm -> generate -> per-episode confirm -> materials ->
package -> produce -> deliver.  Expert mode keeps every original entrance.

Design rules carried over from the build plan:

* the user's confirmed text is the downstream content authority; a model never
  rewrites an already-confirmed outline;
* questions are hints shown beside the body, not a mandatory second gate;
* episode count is the priority, seconds are a target with a visible deviation;
* a bad answer keeps its usable content; only the affected unit pauses;
* an UNKNOWN provider outcome is reconciled, never blindly replayed.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select, text

from shine.agents import continuity_engine
from shine.h3.rulebook import digest
from shine.models import (
    AgentArtifact,
    AgentTaskRecord,
    ProjectDocument,
    Shot,
    WorkflowProfile,
    utcnow,
)
from shine.schemas import DEFAULT_MAX_SHOT_SECONDS
from shine.services import add_audit, require_project

logger = logging.getLogger(__name__)

DIRECTOR_STORYBOARD_RUN = "director_storyboard_run"
#: The outline body is simple Markdown with these fixed anchors.  The round trip
#: is deterministic: rendering then parsing returns the same structure, so a
#: user who edits nothing produces a byte-identical payload projection.
OUTLINE_SUMMARY_HEADING = "## 故事梗概"
OUTLINE_CHARACTERS_HEADING = "## 登场人物"
OUTLINE_STORY_LINE_HEADING = "## 故事主线"
OUTLINE_TIMELINE_HEADING = "## 时间线"
OUTLINE_RELATIONSHIPS_HEADING = "## 人物关系"
OUTLINE_QUESTIONS_HEADING = "## 悬念与疑问（提示，可保留）"


# ---------------------------------------------------------------------------
# ① Editable outline: a deterministic Markdown projection of the payload
# ---------------------------------------------------------------------------


def _bullet_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items if str(item).strip())


def outline_to_markdown(payload: dict[str, Any]) -> str:
    """Render the confirmed-outline structure as the editable body."""
    parts = [OUTLINE_SUMMARY_HEADING, "", str(payload.get("summary") or "").strip(), ""]
    characters = list(payload.get("characters") or [])
    if characters:
        lines = []
        for c in characters:
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            intro = str(c.get("introduction") or "").strip()
            lines.append(f"- {name}：{intro}" if intro else f"- {name}")
        parts += [OUTLINE_CHARACTERS_HEADING, "", "\n".join(lines), ""]
    for heading, key in (
        (OUTLINE_STORY_LINE_HEADING, "story_line"),
        (OUTLINE_TIMELINE_HEADING, "timeline"),
        (OUTLINE_RELATIONSHIPS_HEADING, "relationships"),
        (OUTLINE_QUESTIONS_HEADING, "questions"),
    ):
        parts += [heading, "", _bullet_list(list(payload.get(key) or [])), ""]
    return "\n".join(parts).strip() + "\n"


def _split_bullets(block: str) -> list[str]:
    items = []
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        stripped = re.sub(r"^[-*•]\s+", "", stripped)
        stripped = re.sub(r"^\d+[.)、]\s+", "", stripped)
        if stripped:
            items.append(stripped)
    return items


def markdown_to_outline(markdown: str, base: dict[str, Any]) -> dict[str, Any]:
    """Parse the edited body back into the outline structure.

    Only the six anchored sections are read; everything else in the payload
    (document provenance, production sections, locked facts, leaf artifacts)
    is carried over untouched.  A missing anchor keeps the base value, so
    deleting a heading never silently erases confirmed content.  Editing the
    登场人物 anchor rewrites introductions but keeps each named character's
    entity_id / stable_identity from the base.
    """
    text = markdown or ""
    headings = [
        OUTLINE_SUMMARY_HEADING,
        OUTLINE_CHARACTERS_HEADING,
        OUTLINE_STORY_LINE_HEADING,
        OUTLINE_TIMELINE_HEADING,
        OUTLINE_RELATIONSHIPS_HEADING,
        OUTLINE_QUESTIONS_HEADING,
    ]
    positions = []
    for heading in headings:
        match = re.search(r"^" + re.escape(heading) + r"\s*$", text, flags=re.MULTILINE)
        positions.append((heading, match.start() if match else None, match.end() if match else None))
    blocks: dict[str, str] = {}
    ordered = [(h, s, e) for h, s, e in positions if s is not None]
    ordered.sort(key=lambda item: item[1])
    for index, (heading, _start, end) in enumerate(ordered):
        next_start = ordered[index + 1][1] if index + 1 < len(ordered) else len(text)
        blocks[heading] = text[end:next_start]
    payload = dict(base)
    if OUTLINE_SUMMARY_HEADING in blocks:
        payload["summary"] = blocks[OUTLINE_SUMMARY_HEADING].strip()
    if OUTLINE_CHARACTERS_HEADING in blocks:
        base_chars = {str(c.get("name")): c for c in (base.get("characters") or []) if c.get("name")}
        parsed = []
        for item in _split_bullets(blocks[OUTLINE_CHARACTERS_HEADING]):
            name, sep, intro = item.partition("：")
            if not sep:
                name, sep, intro = item.partition(":")
            name = name.strip()
            if not name:
                continue
            prior = base_chars.get(name, {})
            entry = {**prior, "name": name, "entity_id": prior.get("entity_id") or name,
                     "introduction": intro.strip()}
            parsed.append(entry)
        payload["characters"] = parsed
    for heading, key in (
        (OUTLINE_STORY_LINE_HEADING, "story_line"),
        (OUTLINE_TIMELINE_HEADING, "timeline"),
        (OUTLINE_RELATIONSHIPS_HEADING, "relationships"),
        (OUTLINE_QUESTIONS_HEADING, "questions"),
    ):
        if heading in blocks:
            payload[key] = _split_bullets(blocks[heading])
    return payload


def revise_outline(db, project_id: str, artifact: AgentArtifact, markdown: str, *, actor: str) -> AgentArtifact:
    """Create a new outline revision from the user's edited body.

    The new artifact keeps the document provenance and the source-derived
    production sections; only the narrative projection changes.  It is marked
    user-edited and links the revision it came from, so the version chain and
    the downstream invalidation semantics stay exactly as the expert path's.
    """
    base = dict(artifact.payload_json)
    payload = markdown_to_outline(markdown, base)
    if not str(payload.get("summary") or "").strip():
        raise HTTPException(422, "OUTLINE_BODY_EMPTY")
    # Bound the lists to the contract the merge step enforces.
    for key, limit in (("story_line", 12), ("timeline", 16), ("relationships", 24), ("questions", 12)):
        payload[key] = [str(item)[:300] for item in (payload.get(key) or [])][:limit]
    payload["summary"] = str(payload["summary"])[:1200]
    payload["user_edited"] = True
    payload["revision_of"] = artifact.id
    payload["edited_at"] = utcnow().isoformat()
    revision = AgentArtifact(
        project_id=project_id,
        kind="StoryOutline",
        schema_version=artifact.schema_version,
        payload_json=payload,
        sha256=digest(payload),
        producer_role="local-user",
        source_task_id=artifact.source_task_id,
        input_revision_ids=[artifact.id],
    )
    db.add(revision)
    db.flush()
    add_audit(db, actor, "STORY_OUTLINE_EDITED", "agent_artifact", revision.id,
              {"revision_of": artifact.id, "sha256": revision.sha256}, project_id=project_id)
    return revision


def confirm_outline_director(db, project_id: str, artifact_id: str, expected_sha256: str, *, actor: str) -> dict:
    """One-click director confirmation of the (possibly edited) outline.

    Questions are hints here: the person sees them beside the body and the
    single confirmation acknowledges the exact list shown, recorded in the
    audit.  The shared confirmation function still owns the sha gate, the
    document check and the downstream invalidation, so expert and director
    entrances can never diverge on what "confirmed" means.
    """
    from shine.materialprep.story import confirm_outline_artifact

    row = db.get(AgentArtifact, artifact_id)
    if row is None or row.project_id != project_id or row.kind != "StoryOutline":
        raise HTTPException(404, "STORY_OUTLINE_NOT_FOUND")
    questions = list(row.payload_json.get("questions") or [])
    acknowledge = digest({"artifact": row.id, "questions": questions}) if questions else None
    return confirm_outline_artifact(
        db, project_id, row,
        expected_sha256=expected_sha256,
        acknowledge_questions_sha256=acknowledge,
        actor=actor,
        select_as_basis=True,
    )


# ---------------------------------------------------------------------------
# ② Storyboard book: a readable view of the episode plan + paired style confirm
# ---------------------------------------------------------------------------


def _section_beats_view(db, project_id: str, section: dict[str, Any]) -> dict[str, Any]:
    """Beats / key dialogue for one section, from a confirmed scene script when
    one exists, otherwise an honest empty view (the outline still names it)."""
    view = {
        "production_section_id": section["production_section_id"],
        "order": section.get("order"),
        "title": section.get("title") or "",
        "estimated_seconds": float(section.get("estimated_duration_s") or 0.0),
        "beats": [],
        "dialogue": [],
        "source": "outline_section",
    }
    # A four-stage scene script, when present, carries the real beats/dialogue.
    scripts = db.scalars(select(AgentArtifact).where(
        AgentArtifact.project_id == project_id,
        AgentArtifact.kind == "FourStageSceneScript",
        AgentArtifact.stale.is_(False),
    )).all()
    for script in scripts:
        payload = script.payload_json or {}
        if payload.get("section_id") != section["production_section_id"]:
            continue
        view["source"] = "scene_script"
        view["beats"] = list(payload.get("beats") or [])[:40]
        dialogue = []
        for beat in payload.get("beats") or []:
            for line in beat.get("dialogue") or []:
                dialogue.append({"speaker": line.get("speaker_id"), "text": line.get("text")})
        view["dialogue"] = dialogue[:60]
        break
    return view


def _plan_duration_deviations(payload) -> list[dict[str, Any]]:
    """The same plan estimate verdict at preview and at explicit confirmation."""
    from shine.director.contracts import duration_target_verdict

    deviations = []
    for episode in payload.episodes:
        verdict = duration_target_verdict(
            float(episode.planned_seconds), float(payload.target_seconds),
            float(payload.tolerance_seconds))
        if verdict:
            deviations.append({"episode_id": episode.episode_id, **verdict})
    return deviations


def storyboard_book_preview(db, project_id: str, plan_payload: dict[str, Any]) -> dict[str, Any]:
    """The readable storyboard book: episodes -> sections -> beats/dialogue."""
    from shine.director.contracts import (
        EpisodePlanPayload,
        derive_episode_plan_from_sections,
        episode_video_seconds,
    )
    from shine.materialprep.story import section_storyboard_shot_ids

    payload = EpisodePlanPayload.model_validate(plan_payload)
    outline = _confirmed_outline_for_plan(db, project_id, payload)
    all_sections = sorted(
        list((outline.payload_json or {}).get("production_sections") or []),
        key=lambda row: int(row.get("order") or 0),
    ) if outline else []
    sections_by_id = {
        str(row["production_section_id"]): row
        for row in all_sections
    }
    episodes = []
    total = 0.0
    covered_rows: list[dict[str, Any]] = []
    for episode in payload.episodes:
        section_views = []
        landed_ids: list[str] = []
        for sid in episode.section_ids:
            if sid in sections_by_id:
                covered_rows.append(sections_by_id[sid])
                section_views.append(_section_beats_view(db, project_id, sections_by_id[sid]))
            resolved = section_storyboard_shot_ids(db, project_id, sid)
            if not resolved.get("merged_into"):
                landed_ids.extend(str(shot_id) for shot_id in resolved["shot_ids"])
        landed_shots = [shot for shot in (db.get(Shot, sid) for sid in dict.fromkeys(landed_ids))
                        if shot is not None]
        # 每集展示的是视频计划（落镜时长之和；未拆镜时为目标秒数）。
        # 场景覆盖秒数只进头部总时长/覆盖标识，不再冒充每集计划。
        video_seconds = episode_video_seconds(landed_shots, target_seconds=payload.target_seconds)
        total += video_seconds
        episodes.append({
            "episode_id": episode.episode_id,
            "order": episode.order,
            "title": episode.title,
            "planned_seconds": video_seconds,
            "deviation_seconds": round(video_seconds - payload.target_seconds, 3),
            "boundary_note": episode.boundary_note,
            "section_count": len(episode.section_ids),
            "sections": section_views,
        })
    total_outline_seconds = round(
        sum(float(row.get("estimated_duration_s") or 0.0) for row in all_sections), 1
    )
    covered_seconds = round(
        sum(float(row.get("estimated_duration_s") or 0.0) for row in covered_rows), 1
    )
    covered_scope = None
    if covered_rows:
        cov_from = covered_rows[0]
        cov_to = covered_rows[-1]
        cov_from_order = int(cov_from.get("order") or 1)
        cov_to_order = int(cov_to.get("order") or cov_from_order)
        cov_from_title = str(cov_from.get("title") or f"第 {cov_from_order} 场")
        cov_to_title = str(cov_to.get("title") or f"第 {cov_to_order} 场")
        coverage_pct = (
            round(min(100.0, covered_seconds / total_outline_seconds * 100))
            if total_outline_seconds > 0
            else (round(len(covered_rows) / len(all_sections) * 100) if all_sections else 100)
        )
        covered_scope = {
            "covered_section_count": len(covered_rows),
            "total_section_count": len(all_sections),
            "from_order": cov_from_order,
            "to_order": cov_to_order,
            "from_title": cov_from_title,
            "to_title": cov_to_title,
            "covered_seconds": covered_seconds,
            "total_outline_seconds": total_outline_seconds,
            "coverage_percent": coverage_pct,
            "note": (
                f"本次 {len(episodes)} 集覆盖大纲第 {cov_from_order} 场「{cov_from_title}」"
                f"至第 {cov_to_order} 场「{cov_to_title}」"
                f"（共 {len(covered_rows)}/{len(all_sections)} 场，"
                f"原文预计约 {round(covered_seconds)} / {round(total_outline_seconds)} 秒，占 {coverage_pct}%）。"
            ),
        }
    out_ids = list(payload.out_of_scope_section_ids)
    out_rows = [sections_by_id[sid] for sid in out_ids if sid in sections_by_id]
    out_of_scope = None
    if out_ids:
        orders = [int(row.get("order") or 0) for row in out_rows]
        first = out_rows[0].get("title") if out_rows else None
        last = out_rows[-1].get("title") if out_rows else None
        remaining_seconds = round(
            sum(float(row.get("estimated_duration_s") or 0.0) for row in out_rows), 1
        )
        # Use the exact same packing verdict to estimate how many more episodes
        # the remaining out-of-scope sections require at the user's target length.
        estimated_remaining_episodes = (
            len(
                derive_episode_plan_from_sections(
                    out_rows,
                    target_seconds=payload.target_seconds,
                    tolerance_seconds=payload.tolerance_seconds,
                ).episodes
            )
            if out_rows
            else 0
        )
        estimated_total_episodes = len(episodes) + estimated_remaining_episodes
        covered_tail = (
            f"当前 {len(episodes)} 集覆盖至第 {covered_scope['to_order']} 场「{covered_scope['to_title']}」；"
            if covered_scope
            else ""
        )
        out_range = (
            f"（第 {min(orders)} 场「{first}」至第 {max(orders)} 场「{last}」，预计约 {round(remaining_seconds)} 秒）"
            if orders
            else ""
        )
        remaining_hint = (
            f"按每集 {payload.target_seconds} 秒预计后续还需约 {estimated_remaining_episodes} 集"
            f"（全剧共约 {estimated_total_episodes} 集），"
            if estimated_remaining_episodes > 0
            else ""
        )
        out_of_scope = {
            "count": len(out_ids),
            "from_order": min(orders) if orders else None,
            "to_order": max(orders) if orders else None,
            "from_title": first,
            "to_title": last,
            "remaining_seconds": remaining_seconds,
            "estimated_remaining_episodes": estimated_remaining_episodes,
            "estimated_total_episodes": estimated_total_episodes,
            "note": (
                f"{covered_tail}后续另有 {len(out_ids)} 场不在本次 {len(episodes)} 集范围内"
                f"{out_range}；{remaining_hint}可先拍本次计划，后续再由你决定是否继续或调整集数。"
            ),
        }
    scope_warning = None
    max_budget = len(episodes) * (payload.target_seconds + payload.tolerance_seconds)
    if not out_ids and covered_seconds > max_budget and len(episodes) > 0:
        est_eps = max(len(episodes), round(covered_seconds / max(1, payload.target_seconds)))
        scope_warning = (
            f"当前大纲已拆场次较少（共 {len(all_sections)} 场），所覆盖原文按字数约 {round(covered_seconds)} 秒"
            f"（按每集 {payload.target_seconds} 秒全篇约需 {est_eps} 集），已超出本次 {len(episodes)} 集的总时长窗口；"
            f"第③步拆镜时仍会严格按每集 {payload.target_seconds} 秒目标控制成片范围。"
        )
    source = payload.source or {}
    max_shot_seconds = source.get("max_shot_seconds")
    return {
        "mode": payload.mode,
        "target_seconds": payload.target_seconds,
        "tolerance_seconds": payload.tolerance_seconds,
        "max_shot_seconds": float(max_shot_seconds) if max_shot_seconds is not None else None,
        "episode_count": len(episodes),
        "total_planned_seconds": round(total, 3),
        "confirmation_deviations": _plan_duration_deviations(payload),
        "episodes": episodes,
        "covered_scope": covered_scope,
        "out_of_scope": out_of_scope,
        "scope_warning": scope_warning,
    }


def create_storyboard_book(
    db, project_id: str, *, episode_count: int, target_seconds: int,
    tolerance_seconds: int, max_shot_seconds: float | None, actor: str,
):
    """Persist the editable episode plan for the director page and Copilot."""
    from shine.api_director import _confirmed_outline, _outline_sections, _section_plan_problems
    from shine.director.contracts import derive_episode_plan_by_count, digest_of
    from shine.director.models import DirectorEpisodePlan

    require_project(db, project_id)
    outline = _confirmed_outline(db, project_id)
    if outline is None:
        raise HTTPException(422, {"code": "SCRIPT_OUTLINE_NOT_CONFIRMED",
                                  "message": "先确认大纲，再生成分镜书"})
    sections = _outline_sections(outline)
    if not sections:
        raise HTTPException(422, "SCRIPT_OUTLINE_HAS_NO_SECTIONS")
    source_meta: dict[str, Any] = {
        "outline_artifact_id": outline.id,
        "outline_sha256": outline.sha256,
    }
    if max_shot_seconds is not None:
        source_meta["max_shot_seconds"] = float(max_shot_seconds)
    try:
        payload = derive_episode_plan_by_count(
            sections, episode_count=episode_count,
            target_seconds=target_seconds, tolerance_seconds=tolerance_seconds,
            source=source_meta,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "EPISODE_COUNT_EXCEEDS_SECTIONS":
            raise HTTPException(422, {
                "code": code,
                "message": (
                    f"当前已确认大纲共 {len(sections)} 个场次/章节，每集至少需要 1 个场次，"
                    f"无法划分为 {episode_count} 集；请将集数设为不超过 {len(sections)}，"
                    "或在剧本中补充「第N场」标题后重新提取大纲。"
                ),
                "problems": [code],
            }) from exc
        raise HTTPException(422, {"code": "EPISODE_PLAN_INVALID", "problems": [code[:400]]}) from exc
    problems = _section_plan_problems(db, project_id, payload)
    if problems:
        raise HTTPException(422, {"code": "EPISODE_PLAN_COVERAGE_INVALID", "problems": problems})
    previous = db.scalars(select(DirectorEpisodePlan).where(
        DirectorEpisodePlan.project_id == project_id)).all()

    row = DirectorEpisodePlan(
        project_id=project_id, version=max((p.version for p in previous), default=0) + 1,
        status="DRAFT", target_seconds=payload.target_seconds,
        tolerance_seconds=payload.tolerance_seconds,
        payload=payload.model_dump(mode="json"),
        sha256=digest_of(payload.model_dump(mode="json")),
        source="script_sections_by_count", created_by=actor,
    )
    db.add(row)
    db.flush()
    add_audit(db, actor, "STORYBOARD_BOOK_GENERATED", "director_episode_plan", row.id,
              {"version": row.version, "episode_count": episode_count,
               "target_seconds": target_seconds,
               **({"max_shot_seconds": float(max_shot_seconds)}
                  if max_shot_seconds is not None else {})},
              project_id=project_id)
    return row


def latest_storyboard_book(db, project_id: str) -> dict[str, Any] | None:
    """Return the latest active storyboard book (newest draft ahead of confirmed, or confirmed)."""
    from shine.director.models import DirectorEpisodePlan

    rows = db.scalars(
        select(DirectorEpisodePlan)
        .where(DirectorEpisodePlan.project_id == project_id)
        .order_by(DirectorEpisodePlan.version.desc())
    ).all()
    if not rows:
        return None
    confirmed = next((row for row in rows if row.status == "CONFIRMED"), None)
    latest_draft = next((row for row in rows if row.status == "DRAFT"), None)
    target = (
        latest_draft
        if latest_draft is not None and (confirmed is None or latest_draft.version > confirmed.version)
        else (confirmed or latest_draft)
    )
    if target is None:
        return None
    return {
        "plan_version": target.version,
        "plan_sha256": target.sha256,
        "status": target.status,
        "preview": storyboard_book_preview(db, project_id, target.payload),
    }


def _confirmed_outline_for_plan(db, project_id: str, payload):
    from shine.api_director import _confirmed_outline

    source = payload.source or {}
    if source.get("outline_artifact_id"):
        row = db.get(AgentArtifact, source["outline_artifact_id"])
        if row is not None and row.project_id == project_id:
            return row
    return _confirmed_outline(db, project_id)


def confirm_storyboard_book(
    db, project_id: str, *, version: int, expected_sha256: str,
    style: dict[str, Any] | None, actor: str, acknowledge_deviation: bool = False,
) -> dict[str, Any]:
    """Confirm the episode plan and freeze the chosen style as one decision.

    Both halves run in the caller's single transaction: a style failure rolls
    the plan confirmation back, so the workbench never lands a confirmed plan
    against an unfrozen style.  The style half reuses the director-style draft
    adoption and the existing freeze service; the plan half reuses the existing
    coverage-checked confirmation.
    """
    from shine.director.contracts import EpisodePlanPayload
    from shine.director.models import DirectorEpisodePlan

    project = require_project(db, project_id)
    row = db.scalars(select(DirectorEpisodePlan).where(
        DirectorEpisodePlan.project_id == project_id, DirectorEpisodePlan.version == version,
    )).first()
    if row is None:
        raise HTTPException(404, "EPISODE_PLAN_NOT_FOUND")
    if expected_sha256 and row.sha256 != expected_sha256:
        raise HTTPException(409, "EPISODE_PLAN_CHANGED")
    style_result = None
    if style:
        style = dict(style)
        book_ceiling = (row.payload.get("source") or {}).get("max_shot_seconds")
        if style.get("max_shot_seconds") is None and book_ceiling is not None:
            # The book the person is confirming states its per-shot ceiling.  The
            # frozen style's setting is that same number, not a second one the
            # confirm body has to repeat; a body that names its own value wins.
            style["max_shot_seconds"] = float(book_ceiling)
        style_result = _apply_and_freeze_style(db, project, style, actor=actor)
    # Reuse the expert confirmation logic (coverage + supersede + audit).
    from shine.api_director import _section_plan_problems

    payload = EpisodePlanPayload.model_validate(row.payload)
    # Never trust a preview for authorization; recheck the hash-bound payload here.
    deviations = _plan_duration_deviations(payload)
    if deviations and not acknowledge_deviation:
        raise HTTPException(409, {"code": "EPISODE_PLAN_DURATION_DEVIATION",
                                  "message": "计划时长超出目标容差窗：请调整分集/目标，或显式确认接受偏差",
                                  "deviations": deviations[:50]})
    if payload.mode == "sections":
        problems = _section_plan_problems(db, project_id, payload)
    else:
        from shine.director.contracts import validate_episode_coverage

        shots = list(db.scalars(select(Shot).where(Shot.project_id == project_id)).all())
        problems = validate_episode_coverage(payload, [shot.id for shot in shots])
    if problems:
        raise HTTPException(409, {"code": "EPISODE_PLAN_COVERAGE_INVALID", "problems": problems})
    superseded = 0
    for other in db.scalars(select(DirectorEpisodePlan).where(
        DirectorEpisodePlan.project_id == project_id,
        DirectorEpisodePlan.status == "CONFIRMED",
        DirectorEpisodePlan.id != row.id,
    )).all():
        other.status = "SUPERSEDED"
        superseded += 1
    row.status = "CONFIRMED"
    row.confirmed_by = actor
    row.confirmed_at = utcnow()
    add_audit(db, actor, "EPISODE_PLAN_CONFIRMED", "director_episode_plan", row.id,
              {"version": row.version, "sha256": row.sha256, "superseded": superseded,
               "streamline": True, "style_frozen": bool(style_result),
               "deviation_acknowledged": bool(deviations and acknowledge_deviation)},
              project_id=project_id)
    return {"plan_version": row.version, "plan_sha256": row.sha256,
            "style": style_result, "superseded": superseded}


def _apply_and_freeze_style(db, project, style: dict[str, Any], *, actor: str) -> dict[str, Any]:
    """Adopt optional legacy director template or neutral StyleBible + film type, then freeze it.

    New creations default to native Cinema Skills without a famous-director
    template (``profile_id`` omitted or empty), preserving FilmType and the
    seven-field frozen StyleBible contract. Explicit legacy ``profile_id``
    selections remain supported for historical compatibility.
    """
    from shine.director_styles.catalog import DirectorStyleCatalog, DirectorStyleCatalogError
    from shine.director_styles.service import (
        default_style_bible_for_film_type,
        make_binding,
        register_profile_revision,
    )
    from shine.models import StyleVersion
    from shine.schemas import STYLE_BIBLE_FIELDS, FilmType, StyleBible
    from shine.services import freeze_style, update_style_draft

    profile_id = str(style.get("profile_id") or "").strip() or None
    strength = style.get("strength") or "balanced"
    if strength not in {"subtle", "balanced", "strong"}:
        raise HTTPException(422, "STYLE_STRENGTH_INVALID")
    film_type = style.get("film_type")
    dialogue_ratio = style.get("dialogue_ratio_percent")
    narration_level = style.get("narration_level")
    max_shot_seconds = style.get("max_shot_seconds")
    if max_shot_seconds is not None:
        ceiling = float(max_shot_seconds)
        if ceiling < 4.0 or ceiling > DEFAULT_MAX_SHOT_SECONDS:
            raise HTTPException(422, {
                "code": "MAX_SHOT_SECONDS_OUT_OF_RANGE",
                "message": f"单镜秒数上限必须在 4–{int(DEFAULT_MAX_SHOT_SECONDS)} 秒之间",
            })
    dimensions = style.get("dimensions")
    entry = None
    if profile_id:
        try:
            entry = DirectorStyleCatalog().get(profile_id, style.get("profile_version"))
        except DirectorStyleCatalogError as exc:
            raise HTTPException(404, str(exc)) from exc
    frozen_current = (
        db.get(StyleVersion, project.frozen_style_version_id)
        if project.frozen_style_version_id else None
    )
    current = project.style_draft or (frozen_current.snapshot if frozen_current else {}) or {}
    updates: dict[str, Any] = {
        "dialogue_ratio_percent": dialogue_ratio if dialogue_ratio is not None
        else current.get("dialogue_ratio_percent"),
        # Narration is a storyboard-style decision: it tells the crew how much
        # voice-over the episode may use.  It is guidance, not a render gate.
        "narration_level": narration_level if narration_level in {"none", "low", "high"}
        else current.get("narration_level"),
        "max_shot_seconds": max_shot_seconds if max_shot_seconds is not None
        else current.get("max_shot_seconds"),
        "film_type": FilmType(film_type) if film_type else (
            FilmType(current["film_type"]) if current.get("film_type") else None),
    }
    if isinstance(dimensions, dict):
        for field in STYLE_BIBLE_FIELDS:
            if field in dimensions:
                value = str(dimensions[field] or "").strip()
                if not value:
                    raise HTTPException(422, {
                        "code": "STYLE_DIMENSION_EMPTY",
                        "message": f"风格维度「{field}」不能为空",
                    })
                updates[field] = value
    if entry is not None:
        base_fields = entry.profile.style_bible.model_dump(mode="json")
        style_bible = StyleBible.model_validate({**base_fields, **updates})
        register_profile_revision(db, entry)
        update_style_draft(db, project, style_bible, preserve_director_style=False)
        project.director_style_draft = make_binding(entry, strength, style_bible)
        add_audit(db, actor, "DIRECTOR_STYLE_DRAFT_APPLIED", "project", project.id,
                  {"profile_id": entry.profile.id, "strength": strength,
                   "film_type": film_type, "streamline": True}, project_id=project.id)
    else:
        has_current_seven = all(str(current.get(field) or "").strip() for field in STYLE_BIBLE_FIELDS)
        base_bible = (
            {field: str(current[field]).strip() for field in STYLE_BIBLE_FIELDS}
            if has_current_seven
            else default_style_bible_for_film_type(updates.get("film_type")).model_dump(mode="json")
        )
        style_bible = StyleBible.model_validate({**base_bible, **updates})
        update_style_draft(db, project, style_bible, preserve_director_style=False)
    try:
        frozen, impact = freeze_style(db, project, approval_note="streamline storyboard book", actor=actor)
    except HTTPException as exc:
        # Identical to the current frozen version: the book confirmation still
        # succeeds; the style is already frozen exactly as chosen.
        if exc.status_code == 409 and "identical" in str(exc.detail):
            frozen = db.get(StyleVersion, project.frozen_style_version_id)
            impact = {"affected_shots": [], "noop": True}
        else:
            raise
    # One executor for "shots execute the frozen style": a book confirmation
    # must never leave shots pointing at a superseded style, including the
    # identical-style path (the recovery for shots landed under an old freeze).
    from shine.api_freezes import apply_frozen_style_to_shots

    revised = apply_frozen_style_to_shots(
        db, project, actor=actor, reason="streamline storyboard book")
    return {"style_version_id": frozen.id, "sha256": frozen.sha256,
            "film_type": (frozen.snapshot or {}).get("film_type"),
            "impact": impact, "revised_shot_ids": revised}


# ---------------------------------------------------------------------------
# ③ One background storyboard run, per-episode landing and confirmation
# ---------------------------------------------------------------------------



def ensure_project_rulepack(db, project_id: str) -> str | None:
    """Pin the built-in H3 rule pack on first use in the director path.

    The rule pack is not a creative decision: it is one immutable built-in
    version the compiler always follows, and a project can only ever pin it
    once.  Making a non-expert discover a "freeze the rule pack first" error at
    the storyboard step is exactly the kind of cross-stage stop the V2 plan
    removes, so the director path pins it here, once, and records the pin in the
    project's own ledger.  An existing lock is never replaced.
    """
    from shine.h3.rulebook import H3RulebookRegistry

    registry = H3RulebookRegistry(None)
    try:
        existing = registry.for_project(db, project_id)
    except ValueError:
        # An invalid/tampered pin is not silently replaced: the compiler gate
        # must still refuse it, and the person sees the real diagnosis.
        return None
    if existing is not None:
        return existing.id
    try:
        lock = registry.lock(db, project_id)
    except ValueError:
        return None
    add_audit(db, "local-user", "PROJECT_RULEPACK_PINNED", "project", project_id,
              {"rulepack_id": lock.rulepack_id, "sha256": lock.rulepack_hash,
               "streamline": True}, project_id=project_id)
    return lock.rulepack_id


def queue_director_storyboard(db, project_id: str, *, actor: str, plan_version: int | None = None) -> dict:
    """Queue one durable run that storyboards every section of the confirmed
    episode plan, in script order, landing each unit's shots before the next.

    Idempotent: the same plan + style + asset manifest reuses a live run instead
    of queueing a second one.  The resident Worker advances it one unit per tick,
    so a closed browser never stops it and a crash resumes at the first
    unfinished unit.
    """
    from shine.agents.film import asset_context
    from shine.api_director import _confirmed_outline
    from shine.director.contracts import EpisodePlanPayload
    from shine.materialprep import story
    from shine.materialprep.source_spans import merge_non_narrative_fragments

    project = require_project(db, project_id)
    if not project.frozen_style_version_id:
        raise HTTPException(409, "STORYBOARD_STYLE_NOT_FROZEN")
    # The built-in rule pack is pinned here rather than left as a surprise
    # refusal inside the five-role chain (FREEZE_PROJECT_RULEPACK_FIRST).
    ensure_project_rulepack(db, project_id)
    outline = _confirmed_outline(db, project_id)
    if outline is None:
        raise HTTPException(409, "SCRIPT_OUTLINE_NOT_CONFIRMED")
    plan = _latest_plan(db, project_id, plan_version)
    if plan is None or plan.status != "CONFIRMED":
        raise HTTPException(409, "EPISODE_PLAN_NOT_CONFIRMED")
    payload = EpisodePlanPayload.model_validate(plan.payload)
    if payload.mode != "sections":
        raise HTTPException(409, "EPISODE_PLAN_NOT_SCRIPT_FIRST")
    document = db.get(ProjectDocument, outline.payload_json["document_id"])
    if document is None or document.sha256 != outline.payload_json["document_sha256"]:
        raise HTTPException(409, "STORY_DOCUMENT_CHANGED")
    sections_by_id = {str(s["production_section_id"]): s
                      for s in outline.payload_json["production_sections"]}
    asset_hash = digest(asset_context(db, project_id))
    units = []
    for episode in payload.episodes:
        # One unit is one whole scene.  The novel's prose is never sliced into
        # fixed-length pieces on its way to the storyboard: a scene is adapted
        # as a whole by the drama layer and shot as a whole, however long the
        # novel made it.  Only the title-only / empty fragments are merged into
        # an adjacent narrative one: a bare volume or chapter heading is not a
        # creation unit.  Merging stays inside the episode (never across a
        # frozen episode boundary) and keeps the source coverage exact.
        fragments = []
        for section_id in episode.section_ids:
            section = sections_by_id.get(section_id)
            if section is None:
                raise HTTPException(409, "EPISODE_PLAN_SECTION_UNKNOWN")
            fragments.append({
                "episode_id": episode.episode_id,
                "production_section_id": section_id,
                "section_order": section.get("order"),
                "start_offset": section["start_offset"],
                "end_offset": section["end_offset"],
                "text": document.text[section["start_offset"]:section["end_offset"]],
            })
        for merged in merge_non_narrative_fragments(fragments):
            units.append({
                "episode_id": merged["episode_id"],
                "production_section_id": merged["production_section_id"],
                "section_order": merged["section_order"],
                "start_offset": merged["start_offset"],
                "end_offset": merged["end_offset"],
                "merged_section_ids": merged.get("merged_section_ids", []),
                **({"non_narrative": True} if merged.get("non_narrative") else {}),
            })
    # Creative-input selection (plan P0-A): a confirmed scene script that provably
    # covers a whole section is preferred over the raw slice; everything else keeps
    # the raw source.  Only adopted units gain fields, so a project without scene
    # scripts keeps a byte-identical unit list (and request identity).
    for unit in units:
        section = sections_by_id.get(unit["production_section_id"])
        if section is None:
            continue
        selection = select_unit_creative_input(
            db, project_id, document=document, section=section, unit=unit)
        if selection["source"] == "confirmed_scene_script":
            unit["creative_text"] = selection["text"]
            unit["creative_source"] = selection["source"]
            unit["script_artifact_id"] = selection["script_artifact_id"]
            unit["script_sha256"] = selection["script_sha256"]
    # The episode plan's target_seconds reaches the crew as the length each
    # scene is WRITTEN to: the drama layer shares an episode's seconds among
    # its scenes by dramatic weight (``literary.drama.scene_budgets``).  It is
    # never a landing gate: nothing is skipped or cut because an episode's
    # landed seconds reached the goal, so a story is never cut off half-way.
    identity = digest({"tool": DIRECTOR_STORYBOARD_RUN, "outline": outline.sha256,
                       "plan": plan.sha256, "units": units,
                       "style": project.frozen_style_version_id, "assets": asset_hash})
    old = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == identity))
    if old and old.status in story.REUSABLE_TASK_STATUSES:
        return {"task_id": old.id, "status": old.status, "replayed": True}
    retained = retained_storyboard_episodes(db, project_id, plan.version, project.frozen_style_version_id)
    units = [unit for unit in units if unit["episode_id"] not in retained]
    row = AgentTaskRecord(
        project_id=project_id, role_id=DIRECTOR_STORYBOARD_RUN, request_identity=identity,
        input_hash=identity, asset_manifest_hash=asset_hash,
        style_version_id=project.frozen_style_version_id,
        rulepack_id=story.VERSION, rulepack_hash=digest(story.VERSION),
        model_profile_id="crew-role-routing", model_id="existing-film-crew",
        schema_version="1.0", status="QUEUED",
        trace={"document_id": document.id, "document_sha256": document.sha256,
               "outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
               "plan_version": plan.version, "plan_sha256": plan.sha256,
               "target_seconds": payload.target_seconds,
               "tolerance_seconds": payload.tolerance_seconds,
               "style_version_id": project.frozen_style_version_id, "asset_manifest_hash": asset_hash,
               "locked_facts": outline.payload_json.get("locked_facts", []),
               "stage": "STORYBOARD", "units": units, "cursor": 0, "results": [],
               "creative_scripts_adopted": sum("script_artifact_id" in unit for unit in units),
               "blocked_episodes": {}, "automatic_replay": False},
    )
    db.add(row)
    db.flush()
    add_audit(db, actor, "DIRECTOR_STORYBOARD_QUEUED", "agent_task", row.id,
              {"plan_version": plan.version, "units": len(units),
               "episodes": len(payload.episodes)}, project_id=project_id)
    return {"task_id": row.id, "status": row.status, "replayed": False}


def _latest_plan(db, project_id: str, version: int | None = None):
    from shine.director.models import DirectorEpisodePlan

    query = select(DirectorEpisodePlan).where(DirectorEpisodePlan.project_id == project_id)
    if version is not None:
        return db.scalars(query.where(DirectorEpisodePlan.version == version)).first()
    rows = db.scalars(query.order_by(DirectorEpisodePlan.version.desc())).all()
    confirmed = [row for row in rows if row.status == "CONFIRMED"]
    return confirmed[0] if confirmed else (rows[0] if rows else None)


def retained_storyboard_episodes(db, project_id: str, plan_version: int | None,
                                 style_version_id: str | None, *, episode_id: str | None = None) -> set[str]:
    """Episodes already confirmed on the plan and style this run starts from."""
    if plan_version is None or style_version_id is None:
        return set()
    plan = _latest_plan(db, project_id, plan_version)
    if plan is None or plan.status not in {"CONFIRMED", "SUPERSEDED"}:
        return set()
    approved = {
        episode["episode_id"]: episode["shot_ids"] for episode in (plan.payload or {}).get("episodes", [])
        if episode.get("shot_ids") and (episode_id is None or episode.get("episode_id") == episode_id)
    }
    if not approved:
        return set()
    shot_ids = {shot_id for ids in approved.values() for shot_id in ids}
    same_style = set(db.scalars(select(Shot.id).where(
        Shot.project_id == project_id,
        Shot.id.in_(shot_ids),
        Shot.spec["style_version_id"].as_string() == style_version_id,
    )))
    return {episode_id for episode_id, ids in approved.items() if same_style.issuperset(ids)}


def _carryover_facts(db, project_id: str, prior_section_id: str | None) -> list[str]:
    """Deterministic carry-over from the prior section's *applied* shots.

    This is storyboard-level continuity (what the last shots show and who is in
    them), derived from real landed shots — never an invented end state and
    never a claim that a prior render happened.  The first section has none.
    """
    if not prior_section_id:
        return []
    from shine.materialprep.story import section_storyboard_shot_ids

    resolved = section_storyboard_shot_ids(db, project_id, prior_section_id)
    shot_ids = resolved.get("shot_ids") or []
    if not shot_ids:
        return []
    facts = []
    last = db.get(Shot, shot_ids[-1])
    if last is not None and last.project_id == project_id:
        spec = last.spec or {}
        beat = str(spec.get("story_beat") or "").strip()
        if beat:
            facts.append("上一场最后一个镜头的画面：" + beat[:400])
        cast = list(spec.get("characters") or [])
        if cast:
            facts.append("上一场结尾在场的人物：" + "、".join(cast))
        dialogue = spec.get("dialogue") or []
        if dialogue:
            last_line = dialogue[-1]
            facts.append(f"上一场最后一句台词（{last_line.get('speaker_id')}）：{last_line.get('text')}")
    return facts


def select_unit_creative_input(db, project_id: str, *, document, section: dict, unit: dict) -> dict:
    """Read-only selection of one storyboard unit's creative text (plan P0-A).

    Confirmed scene script preferred, raw source fallback.  A
    ``FourStageSceneScript`` is adopted only when the existing confirmation
    reader (``current_scene_script``) names it, it is not stale, it derives from
    the SAME master document (identity + sha), and its source span provably
    equals this section's slice of that document.  The original offsets stay the
    immutable source evidence; the adopted script's identity is returned so the
    request identity can pin it.

    A unit that is only a sub-slice of its section (or a merge of several
    sections) never takes the whole-scene script: it falls back to the raw source
    so a whole scene is not fed to every fragment.  No guessed slicing.  This
    function never writes, approves or creates anything.
    """
    from shine.director.pipeline import confirmed_scene_script_for_section, scene_script_creative_text

    raw = document.text[unit["start_offset"]:unit["end_offset"]]
    result = {
        "text": raw,
        "source": "raw_document",
        "script_artifact_id": None,
        "script_sha256": None,
        "diagnostics": [],
    }
    whole_section = (
        unit["start_offset"] == section["start_offset"]
        and unit["end_offset"] == section["end_offset"]
        and not unit.get("merged_section_ids")
    )
    if not whole_section:
        result["diagnostics"].append("UNIT_NOT_WHOLE_SECTION_RAW_FALLBACK")
        return result
    script = confirmed_scene_script_for_section(db, project_id, document, section)
    if script is None:
        result["diagnostics"].append("NO_MATCHING_CONFIRMED_SCENE_SCRIPT_RAW_FALLBACK")
        return result
    # Provable lineage: same master document, same section source span, confirmed
    # and current.  Adopt the creative text (never the frozen outline/episode
    # facts, which remain authoritative elsewhere).
    result.update(
        text=scene_script_creative_text(script, section),
        source="confirmed_scene_script",
        script_artifact_id=script.id,
        script_sha256=script.sha256,
    )
    return result


def _fault_code(exc: Exception) -> str:
    """The named code of a unit fault, never the exception class name.

    A gate refuses with a structured detail - ``{"code": "..."}`` - and
    reporting ``HTTPException`` would hand the person a name that says nothing
    about what refused or what to do.  An unnamed fault still falls back to its
    class name, so the field is never empty.
    """
    if isinstance(exc, HTTPException):
        if isinstance(exc.detail, str):
            return exc.detail
        if isinstance(exc.detail, dict):
            if isinstance(exc.detail.get("code"), str):
                return exc.detail["code"]
            violations = exc.detail.get("violations")
            if isinstance(violations, list) and violations and isinstance(violations[0], dict):
                rule_id = violations[0].get("rule_id")
                if isinstance(rule_id, str) and rule_id:
                    return rule_id
    return type(exc).__name__


def run_pending_director_storyboard(factory, settings, worker_id, *, gateway=None, heartbeat_fn=None):
    """Advance one director storyboard unit per tick (claim -> crew -> land)."""
    from datetime import timedelta

    from shine.llm.gateway import LLMGateway
    from shine.llm.secrets import SecretStore
    from shine.materialprep.story import _finish_step, _renew_story_claim

    gateway = gateway or LLMGateway(SecretStore(settings.secret_store_dir or settings.data_dir / "secrets"))
    now = utcnow()
    with factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        row = db.scalar(select(AgentTaskRecord).where(
            AgentTaskRecord.role_id == DIRECTOR_STORYBOARD_RUN,
            AgentTaskRecord.status.in_(["QUEUED", "RUNNING"]),
        ).order_by(AgentTaskRecord.created_at).limit(1))
        if row is None:
            return False
        if row.status == "RUNNING" and row.lease_expires_at and row.lease_expires_at > now:
            return False
        row.status = "RUNNING"
        row.lease_owner = worker_id
        row.lease_expires_at = now + timedelta(seconds=120)
        row.state_version += 1
        task_id, version, project_id = row.id, row.state_version, row.project_id
        state = dict(row.trace)
        retained = retained_storyboard_episodes(db, project_id, state.get("plan_version"), row.style_version_id)
        if retained:
            state["blocked_episodes"] = {episode_id: marker for episode_id, marker
                                         in state.get("blocked_episodes", {}).items() if episode_id not in retained}
    with _renew_story_claim(factory, task_id, version, worker_id, heartbeat_fn):
        try:
            _advance_director_unit(factory, settings, gateway, task_id, version,
                                   worker_id, project_id, state, retained)
        except Exception as exc:  # noqa: BLE001 - a unit fault must not kill the worker
            logger.exception("director_storyboard_fault task=%s", task_id)
            code = _fault_code(exc)
            cursor = int(state.get("cursor") or 0)
            units = state.get("units") or []
            # A gate refusal (e.g. STORYBOARD_UNKNOWN_REQUIRES_RECONCILIATION)
            # must keep the current episode's blocked marker: losing it would
            # strand the run in NEEDS_REVIEW with no episode entry left for the
            # panel's retry / reconcile buttons.  The refusal itself is named on
            # the marker, so the panel shows a reason and not an empty callout.
            blocked = {**state.get("blocked_episodes", {})}
            if cursor < len(units):
                blocked[units[cursor]["episode_id"]] = {
                    "unit_index": cursor, "status": "NEEDS_REVIEW",
                    "failed_role": state.get("failed_role"),
                    "failed_task_id": state.get("failed_task_id"),
                    "rejections": [{"role": state.get("failed_role") or "director_storyboard",
                                    "code": code}]}
            _finish_step(factory, task_id, version, worker_id,
                         {**state, "blocked_episodes": blocked,
                          "failed_unit_index": cursor if cursor < len(units) else state.get("failed_unit_index")},
                         "NEEDS_REVIEW", str(code)[:64])
    return True


def _advance_director_unit(factory, settings, gateway, task_id, version, worker_id, project_id, state, retained):
    from types import SimpleNamespace

    from shine.api_film import ApplyCamera, StoryboardRequest, apply_camera, generate_storyboard
    from shine.materialprep import story, text_consent
    from shine.materialprep.story import _finish_step
    from shine.models import Project

    units = state["units"]
    blocked = state.get("blocked_episodes", {})
    applied_offsets = {(r.get("unit") or {}).get("start_offset") for r in state.get("results", [])}

    def next_pending_index(start: int) -> int:
        # Retrying can rewind across landed units and episodes this run already
        # inherited from the confirmed plan. Only unfinished units need the crew.
        return next((index for index in range(start, len(units))
                     if units[index]["episode_id"] not in blocked
                     and units[index]["episode_id"] not in retained
                     and units[index]["start_offset"] not in applied_offsets), len(units))

    cursor = next_pending_index(state.get("cursor", 0))
    state["cursor"] = cursor
    if cursor >= len(units):
        status = "NEEDS_REVIEW" if blocked else "SUCCEEDED"
        _finish_step(factory, task_id, version, worker_id, {**state, "cursor": cursor}, status,
                     "DIRECTOR_STORYBOARD_EPISODE_BLOCKED" if blocked else None)
        return
    unit = units[cursor]
    request_like = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))
    with factory() as db:
        project = db.get(Project, project_id)
        if (project.frozen_style_version_id != state["style_version_id"]
                or digest(_asset_context(db, project_id)) != state["asset_manifest_hash"]):
            raise HTTPException(409, "STORY_FROZEN_CONTRACT_CHANGED")
        outline = db.get(AgentArtifact, state["outline_artifact_id"])
        if not outline or not outline.approved_at or outline.stale or outline.sha256 != state["outline_sha256"]:
            raise HTTPException(409, "STORY_OUTLINE_NOT_CONFIRMED")
        document = db.get(ProjectDocument, state["document_id"])
        dramatize = not unit.get("script_artifact_id")
        consent_roles = (
            ("scriptwriter", "director")
            if dramatize
            else ("scriptwriter", "director", "cinematographer", "continuity_supervisor", "editor")
        )
        for role in consent_roles:
            profile = gateway.profile_for_role(db, role)
            if not text_consent.allowed(db, project_id, document, role, profile):
                raise HTTPException(409, "REMOTE_AGENT_CONSENT_REQUIRED")
        prior_section = _prior_section_id(state, cursor)
        facts = _carryover_facts(db, project_id, prior_section)
        predecessor = _episode_predecessor(state, unit)
        # A retry resumes the failed unit from its failed role: the resume
        # steps and the one-call replay authorisation are scoped to exactly
        # that unit (``failed_unit_index``), never to the whole run — a later
        # unit of another episode must start its own chain from the top.  The
        # authorisation releases exactly one decided, answered refusal; an
        # UNKNOWN outcome never gets this: it has no replacement path but
        # reconciliation.
        retrying = state.get("failed_unit_index") == cursor
        pending = state.get("pending_landing") or {}
        landing_retry = bool(retrying and pending.get("unit_index") == cursor
                             and isinstance(pending.get("result"), dict))
        if dramatize and not retrying and not landing_retry:
            arch = story.current_architecture(db, project_id, outline.sha256, state["plan_sha256"])
            if arch is not None:
                prefetch_concurrent_episode_drama_scenes(
                    factory,
                    settings,
                    gateway,
                    project_id=project_id,
                    state=state,
                    episode_id=unit["episode_id"],
                    architecture=arch,
                    outline=outline,
                    document=document,
                )
        authorize = None
        lesson: dict | None = None
        if retrying and state.get("failed_task_id"):
            failed = db.get(AgentTaskRecord, state["failed_task_id"])
            failed_trace = (failed.trace or {}) if failed is not None else {}
            reconciliation = (failed_trace.get("reconciliation") or {}).get("outcome")
            authorized_unknown = (
                failed is not None
                and failed.status == "SUPERSEDED"
                and reconciliation in {"USER_AUTHORIZED_NEW_REQUEST", "NOT_SENT_PROVEN"}
            )
            if failed is None or (failed.status == "SUPERSEDED" and not authorized_unknown):
                # The pointer names a request an earlier retry already replaced:
                # its successor is the current truth, so there is no open
                # refusal to replay and no unknown outcome to reconcile.  Live
                # evidence (2026-11-15, scene 2): after a landing fault the run
                # kept this predecessor and every retry died on the replay gate
                # against a record it had superseded itself.  An UNKNOWN task
                # superseded by USER_AUTHORIZED_NEW_REQUEST is NOT obsolete: it
                # preserves failed_role and resume_steps so the retry continues
                # from the failed role instead of restarting from scriptwriter.
                state = {**state, "failed_task_id": None, "failed_role": None}
                failed = None
                failed_trace = {}
                reconciliation = None
            if failed_trace.get("rejection_reason_code"):
                from shine.agents.execution import retry_lesson_from_trace

                # The refusal's name is prompt guidance, never an authorisation:
                # every retry carries it so its first call does not buy the same
                # refusal again.  Mock lanes are included — a mock retry that
                # repeats a refusal is just as wasteful as a real one.
                lesson = retry_lesson_from_trace(failed_trace)
            # A real provider's decided refusal needs the one-call replay
            # authorisation; a mock record never replays through that gate
            # (the API boundary refuses mock targets by design).
            if failed is not None and failed_trace.get("is_mock") is not True:
                # A received response is a decided refusal even when the fault
                # was post-processing (e.g. a validation error): the durable
                # received_result_sha256 proves the answer arrived, so one new
                # call buys a new answer, never a duplicate.  A task without it
                # stays UNKNOWN and keeps the reconciliation gate.
                answered_refusal = (
                    failed_trace.get("external_outcome") == "RESPONSE_RECEIVED"
                    or bool(failed_trace.get("received_result_sha256"))
                )
                if answered_refusal and failed.status in {"REJECTED", "FAILED"}:
                    authorize = state["failed_task_id"]
                elif reconciliation == "USER_AUTHORIZED_NEW_REQUEST":
                    # This can only narrow the crew retry budget. The reconciled
                    # row has already released its request identity.
                    lesson = {**(lesson or {}), "reconciliation_outcome": reconciliation}
                elif reconciliation == "NOT_SENT_PROVEN":
                    authorize = None
                else:
                    # An unreconciled UNKNOWN has no replacement path here:
                    # reconcile first, then decide. Never a silent new call.
                    raise HTTPException(
                        409, "STORYBOARD_UNKNOWN_REQUIRES_RECONCILIATION")
        continuity_issues = [
            str(item).strip()
            for item in ((state.get("last_blocked_result") or {}).get("continuity_issues") or [])
            if str(item).strip()
        ]
        if retrying and lesson is None and continuity_issues:
            lesson = {"rejection_reason_code": "CONTINUITY_CONFLICT",
                      "continuity_issues": continuity_issues[:3]}
        effective_start_role = state.get("failed_role") if retrying else None
        effective_resume_steps = dict(state.get("resume_steps") or {}) if retrying else {}
        if (retrying and effective_start_role is None and continuity_issues
                and effective_resume_steps.get("scriptwriter")):
            effective_start_role = "director"
            effective_resume_steps = {"scriptwriter": effective_resume_steps["scriptwriter"]}
        try:
            result = (pending["result"] if landing_retry else
                      generate_storyboard(project_id, StoryboardRequest(
                # A unit that already has a confirmed scene script is shot from
                # that script; every other unit of the director lane is the
                # novel's own prose, which the drama layer adapts first.
                text=unit.get("creative_text") or document.text[unit["start_offset"]:unit["end_offset"]],
                locked_story_facts=state["locked_facts"], allow_remote_text=True,
                start_role=effective_start_role,
                resume_steps=effective_resume_steps,
                authorize_replay_task_id=authorize,
                retry_lesson=lesson,
                dramatize=not unit.get("script_artifact_id"),
                production_context={
                    "outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
                    "plan_sha256": state["plan_sha256"],
                    "production_section_id": unit["production_section_id"], "source_offsets": unit,
                    # Where the previous scene of this episode left its people:
                    # the writer's entry bridge picks it up.  None at an
                    # episode's first scene.
                    "previous_scene_artifact_id": _previous_scene_artifact(state, unit),
                    **({"creative_source": unit["creative_source"],
                        "script_artifact_id": unit["script_artifact_id"],
                        "script_sha256": unit["script_sha256"]} if unit.get("script_artifact_id") else {}),
                    "story_line": outline.payload_json.get("story_line", []),
                    "timeline": outline.payload_json.get("timeline", []),
                    "characters": outline.payload_json.get("characters", []),
                    "continuity_facts": facts,
                    "continuity_predecessor": bool(predecessor),
                    **({"previous_shot_id": predecessor} if predecessor else {}),
                    "continuity": {"basis": "user_supplied_unverified"},
                    "previous_render_status": "PENDING_SERVER_VERIFICATION"},
                consent_document_id=document.id, consent_document_sha256=document.sha256,
            ), request_like, db, gateway))
        except HTTPException as exc:
            # A gate refusal (consent, frozen contract, unreconciled UNKNOWN)
            # must keep the episode's blocked marker: losing it would strand
            # the run in NEEDS_REVIEW with no retry entry left.
            blocked = {**state.get("blocked_episodes", {}),
                       unit["episode_id"]: {"unit_index": cursor, "status": "NEEDS_REVIEW",
                                            "failed_role": state.get("failed_role"),
                                            "failed_task_id": state.get("failed_task_id"),
                                            "rejections": []}}
            state = {**state, "blocked_episodes": blocked, "cursor": cursor,
                     "failed_unit_index": cursor}
            _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW",
                         str(exc.detail))
            return
    if result["status"] != "PROPOSED":
        # Pause this episode; keep every other episode's landed shots.  The
        # failed role and resume steps travel with the task so a retry continues
        # from the failed role, never re-buying the successful ones.
        rejections = list(result.get("rejections") or [])
        failed_role = result.get("failed_role")
        resume_steps = dict(result.get("resume_steps", {}) or {})
        issues = [str(item).strip() for item in (result.get("continuity_issues") or []) if str(item).strip()]
        if not rejections and issues:
            rejections = [{
                "role": "director",
                "code": "CONTINUITY_CONFLICT",
                "rejection_reason_code": "CONTINUITY_CONFLICT",
                "message": issues[0][:240],
            }]
            failed_role = "director"
            resume_steps = ({"scriptwriter": resume_steps["scriptwriter"]}
                            if "scriptwriter" in resume_steps else {})
        failed_task_id = next((str(item.get("task_id")) for item in rejections
                               if isinstance(item, dict) and item.get("task_id")), None)
        blocked = {**state.get("blocked_episodes", {}),
                   unit["episode_id"]: {"unit_index": cursor, "status": result["status"],
                                        "failed_role": failed_role,
                                        "failed_task_id": failed_task_id,
                                        "resume_steps": resume_steps,
                                        "last_blocked_result": result,
                                        "rejections": rejections}}
        next_cursor = next_pending_index(cursor + 1)
        state = {**state, "blocked_episodes": blocked, "cursor": next_cursor,
                 "failed_unit_index": cursor,
                 "failed_role": failed_role,
                 "failed_task_id": failed_task_id,
                 "resume_steps": resume_steps,
                 "last_blocked_result": result}
        if next_cursor >= len(units):
            _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW",
                         "DIRECTOR_STORYBOARD_EPISODE_BLOCKED")
        else:
            _finish_step(factory, task_id, version, worker_id, state, "QUEUED")
        return
    # Land the shots through the same gate the expert apply uses.
    steps = result["steps"]
    if "scene_board" in steps:
        apply_id = steps["scene_board"]["artifact_id"]
        apply_body = ApplyCamera(
            name_prefix=f"导演分镜-{unit['episode_id']}",
            # Same episode only: the first unit of an episode passes None
            # and opens on a cut.
            previous_shot_id=_episode_predecessor(state, unit),
        )
    else:
        apply_id = steps["cinematographer"]["artifact_id"]
        apply_body = ApplyCamera(
            continuity_artifact_id=steps["continuity_supervisor"]["artifact_id"],
            arbitration_artifact_id=(steps.get("director_arbitration") or {}).get("artifact_id"),
            name_prefix=f"导演分镜-{unit['episode_id']}",
            # Same episode only: the first unit of an episode passes None
            # and opens on a cut.
            previous_shot_id=_episode_predecessor(state, unit),
        )
    try:
        with factory() as db:
            applied = apply_camera(project_id, apply_id, apply_body, db)
    except Exception as exc:  # noqa: BLE001 - a landing gate must keep the finished chain
        code = _fault_code(exc)
        logger.exception("director_storyboard_landing_fault task=%s code=%s", task_id, code)
        # The crew chain already succeeded, so this unit's reason is the landing
        # gate itself: no crew failure stays behind as the retry's reason, and a
        # retry reuses the five finished artifacts instead of buying them again.
        # Keeping the old crew refusal here deadlocked the live scene-2 retry:
        # its replay gate read a record the retry itself had superseded.
        blocked = {**blocked, unit["episode_id"]: {
            "unit_index": cursor, "status": "NEEDS_REVIEW",
            "failed_role": None, "failed_task_id": None,
            "rejections": [{"role": "landing", "code": code}]}}
        resume = {role: step["artifact_id"] for role, step in steps.items()
                  if isinstance(step, dict) and isinstance(step.get("artifact_id"), str)}
        # A second landing refusal of the same chain means the finished artifacts
        # no longer satisfy the gate (they went stale or the contract moved):
        # the next retry asks the crew again instead of re-landing a refused
        # plan forever.
        keep_chain = not landing_retry
        _finish_step(factory, task_id, version, worker_id,
                     {**state, "cursor": cursor, "blocked_episodes": blocked,
                      "failed_unit_index": cursor, "failed_role": None,
                      "failed_task_id": None,
                      "resume_steps": resume if keep_chain else {},
                      "pending_landing": ({"unit_index": cursor, "result": result}
                                          if keep_chain else None)},
                     "NEEDS_REVIEW", code[:64])
        return
    state = {**state, "cursor": cursor + 1, "failed_unit_index": None,
             "failed_role": None, "failed_task_id": None,
             "resume_steps": {}, "pending_landing": None,
             "results": [*state.get("results", []),
                         {"unit": unit, "storyboard": result, "apply": applied}]}
    _finish_step(factory, task_id, version, worker_id, state)
    # Confirm only after the landed unit is durable in the run trace: the episode
    # coverage gate reads its shots from that trace, not from this local state.
    _auto_confirm_completed_episode(factory, project_id, state, unit["episode_id"])


def _auto_confirm_completed_episode(factory, project_id: str, state: dict, episode_id: str) -> None:
    """Materialise an episode into the confirmed plan once all its units landed.

    The person already confirmed the episode plan and the frozen style before this
    run was queued; landing the shots and writing them into that confirmed plan is
    the authorised continuation, not a new creative decision.  Doing it here removes
    the per-episode manual click while keeping the same coverage gate, the same
    audit trail and the same idempotent reuse of landed shots.  A confirmation that
    cannot pass (a real coverage gap) is recorded and left for the person — it never
    kills the run or re-buys a landed unit.
    """
    units = state.get("units", [])
    episode_units = [u for u in units if u.get("episode_id") == episode_id]
    if not episode_units:
        return
    applied_offsets = {(r.get("unit") or {}).get("start_offset")
                       for r in state.get("results", [])}
    if not all(u.get("start_offset") in applied_offsets for u in episode_units):
        return
    try:
        with factory.begin() as db:
            plan = _latest_plan(db, project_id)
            if plan is None or plan.status != "CONFIRMED":
                return
            episode = next((e for e in (plan.payload or {}).get("episodes", [])
                            if e.get("episode_id") == episode_id), None)
            if episode is None or episode.get("shot_ids"):
                # Already materialised (or absent): nothing to confirm again.
                return
            # Auto-confirm is the authorised continuation of a plan the person
            # already confirmed.  The episode is confirmed whole: every scene
            # that landed is in it.  A total outside the target window is
            # accepted as the deviation the drama layer and the storyboard
            # produced, and recorded as such — the story is never cut to make
            # the number.
            confirm_episode_shots(db, project_id, episode_id, actor="local-user",
                                  acknowledge_duration_deviation=True)
    except HTTPException as exc:
        logger.warning("director_auto_confirm_blocked project=%s episode=%s detail=%s",
                       project_id, episode_id, exc.detail)
    except Exception:  # noqa: BLE001 - an auto-confirm fault must not kill the run
        logger.exception("director_auto_confirm_failed project=%s episode=%s",
                         project_id, episode_id)


def _asset_context(db, project_id):
    from shine.agents.film import asset_context

    return asset_context(db, project_id)


def _prior_section_id(state, cursor) -> str | None:
    """The production section immediately before this unit, inside the same episode.

    Continuity never crosses an episode: the first unit of an episode carries
    nothing over from the previous episode's last scene, so its shots open on
    their own facts instead of another episode's cast and closing line.
    """
    unit = state["units"][cursor]
    prior = None
    for earlier in state["units"][:cursor]:
        if earlier.get("episode_id") != unit.get("episode_id"):
            continue
        if prior is None or (earlier.get("section_order") or 0) > (prior.get("section_order") or 0):
            prior = earlier
    return prior["production_section_id"] if prior else None


def _previous_unit_result(state: dict, unit: dict) -> dict | None:
    """The run's record of the unit before this one inside the same episode.

    It reads the run's own ledger of landed units, never another episode: the
    first unit of an episode has none, so nothing of the previous episode —
    a shot to continue or a scene to bridge from — is carried into this one.
    """
    for result in reversed(state.get("results") or []):
        landed = result.get("unit") or {}
        if landed.get("episode_id") != unit.get("episode_id"):
            continue
        if (landed.get("production_section_id") == unit.get("production_section_id")
                and landed.get("start_offset") == unit.get("start_offset")):
            # The unit asking is never its own predecessor.
            continue
        return result
    return None


def _episode_predecessor(state: dict, unit: dict) -> str | None:
    """The last shot the previous unit of this episode landed, if any.

    This is the only source of a plan's ``previous_shot_id``.
    """
    result = _previous_unit_result(state, unit)
    shot_ids = ((result or {}).get("apply") or {}).get("shot_ids") or []
    return shot_ids[-1] if shot_ids else None


def _previous_scene_artifact(state: dict, unit: dict) -> str | None:
    """The drama scene script the previous scene of this episode was shot from.

    The writer of a scene that continues the previous one needs to know where
    that scene left its people; the ledger's own scene script is that fact.
    """
    result = _previous_unit_result(state, unit) or {}
    return (((result.get("storyboard") or {}).get("steps") or {}).get("drama_scene") or {}).get("artifact_id")


def prefetch_concurrent_episode_drama_scenes(
    factory,
    settings,
    gateway,
    *,
    project_id: str,
    state: dict,
    episode_id: str,
    architecture: AgentArtifact,
    outline: AgentArtifact,
    document: ProjectDocument,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Draft non-continuous scenes in one episode concurrently using expected_exit_state contracts.

    Continuous scenes wait for their real predecessor; local GPU scriptwriter routes
    remain strictly serial to honor the single active GPU lease invariant.
    """
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from shine.agents.film import FilmAgentDispatcher
    from shine.agents.film_contracts import FilmRunRequest
    from shine.literary import drama
    from shine.materialprep import story
    from shine.media.output_layout import output_root_for_request
    from shine.models import Project
    from shine.security import is_loopback_url

    ep_units = [
        u for u in (state.get("units") or [])
        if u.get("episode_id") == episode_id and not u.get("script_artifact_id")
    ]
    if len(ep_units) < 2:
        return {"dispatched": 0, "skipped": "too_few_units"}
    ep_units.sort(key=lambda u: (u.get("section_order") or 0))
    unit_by_sid = {str(u["production_section_id"]): u for u in ep_units}
    waves = drama.plan_episode_drama_batches(
        (architecture.payload_json or {}).get("scene_slots") or [],
        [str(u["production_section_id"]) for u in ep_units],
    )
    if not waves:
        return {"dispatched": 0, "skipped": "empty_waves"}

    with factory() as db:
        project = db.get(Project, project_id)
        if project is None:
            return {"dispatched": 0, "skipped": "project_missing"}
        profile = gateway.profile_for_role(db, "scriptwriter")
        is_local_gpu = profile.kind == "ollama" or (
            profile.kind != "mock" and is_loopback_url(profile.base_url)
        )
        if is_local_gpu:
            return {"dispatched": 0, "skipped": "local_gpu_exclusive"}
        style_version_id = project.frozen_style_version_id

        def _exists(sid: str) -> bool:
            u = unit_by_sid[sid]
            return story.drama_scene_for(
                db,
                project_id,
                outline_sha256=outline.sha256,
                architecture_sha256=architecture.sha256,
                production_section_id=sid,
                source_offsets=u,
                style_version_id=style_version_id,
            ) is not None

        target_wave: list[str] = []
        for wave in waves:
            missing = [sid for sid in wave if not _exists(sid)]
            if missing:
                if len(missing) >= 2:
                    target_wave = missing
                break
        if len(target_wave) < 2:
            return {"dispatched": 0, "skipped": "no_concurrent_wave"}

    slots_by_id = {
        str(s.get("production_section_id")): s
        for s in ((architecture.payload_json or {}).get("scene_slots") or [])
        if isinstance(s, dict) and s.get("production_section_id")
    }
    # Only non-continuous scenes (or wave head scene 0) are eligible for concurrent dispatch.
    ready_sids = [
        sid for sid in target_wave
        if sid == ep_units[0]["production_section_id"]
        or (slots_by_id.get(sid) or {}).get("transition_from_prev") != "continuous_time"
    ]
    if len(ready_sids) < 2:
        return {"dispatched": 0, "skipped": "insufficient_non_continuous"}

    locked_facts = list(state.get("locked_facts") or [])
    request_like = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

    def _run_one(sid: str) -> tuple[str, str | None, str | None]:
        u = unit_by_sid[sid]
        raw_text = u.get("creative_text") or document.text[u["start_offset"]:u["end_offset"]]
        try:
            with factory() as worker_db:
                base_ctx = {
                    "outline_artifact_id": outline.id,
                    "outline_sha256": outline.sha256,
                    "plan_sha256": state["plan_sha256"],
                    "production_section_id": sid,
                    "source_offsets": u,
                    "architecture_artifact_id": architecture.id,
                    "architecture_sha256": architecture.sha256,
                    "story_line": (outline.payload_json or {}).get("story_line", []),
                    "timeline": (outline.payload_json or {}).get("timeline", []),
                    "characters": (outline.payload_json or {}).get("characters", []),
                }
                prod_ctx = story.verified_production_context(
                    worker_db,
                    project_id,
                    raw_text,
                    base_ctx,
                    require_architecture=True,
                )
                step_sha = digest({
                    "step": "drama_scene",
                    "production_context": prod_ctx,
                    "locked_story_facts": locked_facts,
                })
                dispatcher = FilmAgentDispatcher(
                    gateway,
                    settings.data_dir,
                    asset_root=output_root_for_request(request_like, worker_db),
                )
                artifact = dispatcher.run(
                    worker_db,
                    project_id,
                    "scriptwriter",
                    FilmRunRequest(
                        brief=raw_text,
                        locked_story_facts=locked_facts,
                        tool="drama_scene",
                        allow_remote_text=True,
                        production_context=prod_ctx,
                        consent_document_id=document.id,
                        consent_document_sha256=document.sha256,
                    ),
                    storyboard_request_sha256=step_sha,
                )
                return sid, artifact.id, None
        except Exception as exc:  # noqa: BLE001 - isolate per-scene failure
            return sid, None, str(exc)

    completed: dict[str, str] = {}
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(ready_sids))) as pool:
        futures = [pool.submit(_run_one, sid) for sid in ready_sids]
        for fut in futures:
            sid, art_id, err = fut.result()
            if art_id:
                completed[sid] = art_id
            elif err:
                errors[sid] = err
    return {"dispatched": len(ready_sids), "completed": completed, "errors": errors}


CREW_ROLE_LABELS = {
    "series_architecture": "集纲架构", "drama_scene": "戏剧改编", "scene_board": "场景导演",
    "scriptwriter": "编剧", "director": "导演", "cinematographer": "摄影",
    "continuity_supervisor": "场记", "editor": "剪辑", "editor_edit_intent": "剪辑",
    "director_arbitration": "导演裁定", "landing": "落镜",
}
RECONCILIATION_CODES = {
    "AGENT_REQUEST_RECONCILIATION_REQUIRED",
    "AGENT_UNKNOWN_OUTCOME_REQUIRES_RECONCILIATION",
    "STORYBOARD_UNKNOWN_REQUIRES_RECONCILIATION",
}
_REFUSAL_LABELS = {
    "STAGE_C_REPAIR_SHOT_MISSING": "模型返修时漏回了指定镜头的补丁",
    "STAGE_C_REPAIR_PATCH_INVALID": "模型返修返回的补丁不符合这一镜的契约",
    "UNAPPROVED_ASSET_OR_UNKNOWN_BEAT": "镜头引用了未批准的主素材，或剧本里不存在的情节拍",
    "CHARACTER_MASTER_BINDING_REQUIRED": "人物还没有绑定已确认的主素材",
    "VISUAL_TEXT_MUST_BE_PROMPT_LANGUAGE": "画面描述里混入了中文，需要按提示词语言重写",
    "DIALOGUE_NOT_IN_USER_SCRIPT": "对白不是剧本原文，需要按原文重写",
    "ARBITRATION_ISSUE_COVERAGE": "导演裁定没有对场记提出的每个问题逐一作答，重试会要求覆盖全部问题",
    "ARBITRATION_UNKNOWN_RULE": "导演裁定引用了规则包里不存在的规则",
    "NARRATOR_NOT_LISTED_IN_BEAT": "旁白说话方没有列入该情节拍的人物",
    "SHOT_DURATION_OVER_LIMIT": "镜头时长超出 H3 单镜上限",
    "SHOT_LOCATION_UNKNOWN": "镜头的地点不在已登记的场景里",
    "SHOT_DIALOGUE_LONGER_THAN_SHOT": "这一镜的台词比镜头还长，按原速说不完",
    "SHOT_CONTINUITY_PREDECESSOR_UNKNOWN": "接拍依赖的上一镜不存在或不属于本作品",
    "UNAPPROVED_VOICE": "镜头引用了未批准的音色",
    "EDL_SOURCE_NOT_PASSED_OR_INVALID_RANGE": "剪辑引用的源镜头未通过或入出点无效",
    # The drama layer's own verdicts: the retry is told the same reason.
    "STORY_PLAN_NOT_CONFIRMED": "分集计划不是已确认的那一版，需要先在分镜书里确认",
    "STORY_ARCHITECTURE_MISSING": "这份分集计划还没有集纲架构",
    "STORYBOARD_DRAMA_SCENE_MISSING": "这一场还没有改编剧本",
    "STORY_ARCHITECTURE_SUPERSEDED": "集纲架构已过期（大纲或分集计划变了），需要重新生成分镜",
    "STORY_ARCHITECTURE_REQUIRED": "这一场缺少集纲架构，无法改编",
    "STORY_PREVIOUS_SCENE_SUPERSEDED": "本集上一场的改编剧本已失效，需要先重做上一场",
    "ARCHITECTURE_LOCATIONS_MISSING": "集纲架构没有登记任何场景",
    "ARCHITECTURE_LOCATION_REPEATED": "集纲架构把同一个地点登记了两次",
    "ARCHITECTURE_EPISODE_REPEATED": "集纲架构把同一集列了两次",
    "ARCHITECTURE_EPISODE_COVERAGE": "集纲架构没有逐集覆盖已确认的分集计划",
    "ARCHITECTURE_SCENE_COVERAGE": "集纲架构没有给每一场各排一个场次槽位",
    "ARCHITECTURE_LOCATION_UNKNOWN": "集纲架构把某一场排在了没登记的地点",
    "ARCHITECTURE_TRANSITION_UNKNOWN": "集纲架构用了合同之外的场间转场方式",
    "DRAMA_LOCATION_MISSING": "改编剧本没有写明场景地点",
    "DRAMA_LOCATION_UNKNOWN": "改编剧本把这一场放在了没登记的地点",
    "DRAMA_BEATS_MISSING": "改编剧本没有任何戏剧动作拍",
    "DRAMA_ENTRY_BRIDGE_MISSING": "非开场转场的戏没有写明开场衔接动作或时空落点",
    "DRAMA_ACTION_MISSING": "改编剧本里有动作拍没有可拍摄的动作",
    "DRAMA_LINE_EMPTY": "改编剧本里有空的台词",
    "DRAMA_LINE_TOO_LONG": "有一句台词太长，按正常语速一个镜头说不完，需要拆句",
    "DRAMA_BEAT_SPEECH_TOO_LONG": "一个动作拍的台词太多，一个镜头装不下，需要拆到别的动作拍",
    "DRAMA_VISIBLE_CHARACTER_OMITTED": "改编剧本的画面动作里写到了角色，但没有把该角色列入本拍出场人物",
    "DRAMA_NARRATION_FORBIDDEN": "当前设置为无旁白模式，但改编剧本里写了画外旁白",
    "DRAMA_NARRATION_RATIO_EXCEEDED": "少旁白模式下旁白条数或字数占比超标（需控制在 ≤ 2 句且 ≤ 全场说话总字数的 35%）",
    "DRAMA_DIALOGUE_TOO_SPARSE": "本场对白过稀或单句过碎，不足以支撑角色交锋与剧情推进",
    "DRAMA_UNFILMABLE_ON_SCREEN_TEXT": "画面动作里写了难以直出的大段题字、书页字或字幕，需要改为可拍动作或画外旁白",
    "DRAMA_STATIC_PINGPONG": "连续多拍同角色原地短句站桩对白且无动作推进，需要合并交锋拍或补足调度",
    "DRAMA_STAGING_ISOLATION_CONFLICT": (
        "私密隔离或仅观众可见的戏拍把未涉事目标写成了当面同框直视，需要修正站位遮挡或隔离"
    ),
    "DRAMA_PUBLIC_REVEAL_NO_REACTION": "公开揭示异常或真相后缺少目击者的可见生理或动作反应拍",
}


def _rejection_reason_label(rejection: dict, *, http_status: int | None = None) -> str:
    code = rejection.get("rejection_reason_code") or rejection.get("code") or ""
    if code == "LLM_FORMAT":
        return ("模型输出被截断，格式解析失败（LLM_FORMAT）"
                if rejection.get("provider_finish_reason") == "length"
                else "模型返回的格式无法解析（LLM_FORMAT）")
    if code == "SCHEMA_VALIDATION_FAILED":
        paths = list(dict.fromkeys(
            str(item.get("path")).strip()
            for item in (rejection.get("schema_errors") or [])
            if isinstance(item, dict) and str(item.get("path") or "").strip()
        ))[:3]
        if paths:
            return f"返回结构不符合分镜契约（字段：{', '.join(paths)}）（SCHEMA_VALIDATION_FAILED）"
        return "返回结构不符合分镜契约，缺少必填字段或枚举值不合法（SCHEMA_VALIDATION_FAILED）"
    if code == "LLM_SERVER":
        if type(http_status) is int and 500 <= http_status < 600:
            return f"模型服务返回 HTTP {http_status}，结果未知（{code}）"
        return "模型服务出现错误，结果未知（LLM_SERVER）"
    if (code in {"LLM_TIMEOUT", "LLM_CONNECTION"}
            and rejection.get("external_outcome") == "UNKNOWN"):
        timeout = rejection.get("network_timeout_s")
        if isinstance(timeout, int | float) and not isinstance(timeout, bool) and timeout > 0:
            return f"模型超过 {round(timeout)} 秒无回应，结果未知（{code}）"
    if code in RECONCILIATION_CODES:
        return "上一次同输入请求中断，结果未知，需要先核对"
    if code == "CONTINUITY_CONFLICT":
        detail = str(rejection.get("message") or "").strip()
        return f"连续性矛盾需要重排：{detail}（{code}）" if detail else f"连续性矛盾需要重排（{code}）"
    label = _REFUSAL_LABELS.get(code) or continuity_engine.refusal_label(code)
    return f"{label}（{code}）" if label else (code or "分镜被拒绝")


def episode_scene_facts(db, project_id: str, episode: dict, section_index: dict) -> list[dict]:
    """The one 集→场→镜 join: scene membership/order from the confirmed plan,
    scene identity from the outline, shots from the section apply ledger.

    The shot table, the journey and the run-state projection all read this same
    join; run units only overlay execution progress, never define membership.
    """
    from shine.materialprep.story import section_storyboard_shot_ids

    scenes = []
    for section_id in episode.get("section_ids") or []:
        section = section_index.get(section_id) or {}
        resolved = section_storyboard_shot_ids(db, project_id, section_id)
        base = {"production_section_id": section_id,
                "section_order": section.get("order"),
                "section_title": section.get("title")}
        if resolved.get("merged_into"):
            scenes.append({**base, "state": "MERGED", "shot_count": 0, "shot_ids": [],
                           "merged_into": resolved["merged_into"]})
            continue
        shot_ids = list(resolved["shot_ids"])
        scenes.append({**base, "state": "APPLIED" if shot_ids else "PENDING",
                       "shot_count": len(shot_ids), "shot_ids": shot_ids})
    return scenes


def _episode_blocker_view(db, project_id: str, episode: dict, entry: dict) -> dict:
    """One server-side sentence + reconcile target for a blocked episode.

    The panel callout and the journey rail both display this same projection;
    neither derives its own scene/role/reason text any more.
    """
    rejection = (entry.get("rejections") or [{}])[0]
    code = rejection.get("rejection_reason_code") or rejection.get("code") or ""
    role = rejection.get("role") or entry.get("failed_role") or ""
    units = episode.get("units") or []
    blocked_unit = next((u for u in units if u["index"] == entry.get("unit_index")), None)
    if blocked_unit is None:
        blocked_unit = next((u for u in units if u["state"] == "BLOCKED"), None)
    order = (blocked_unit or {}).get("section_order")
    if order is None and blocked_unit is not None:
        order = blocked_unit["index"] + 1
    raw_title = ((blocked_unit or {}).get("section_title") or "").strip()
    title = (raw_title if order is None else
             re.sub(rf"^第\s*{order}\s*场[：:·,，、]?", "", raw_title))
    # 粒度是镜：按同一份 集→场→镜 join 的顺序，被挡场次之后的下一镜位；
    # 场次只作括号里的上下文。没有 join（legacy）时退回已落镜数+1。
    blocked_sid = (blocked_unit or {}).get("production_section_id")
    scenes = episode.get("sections") or []
    next_shot = 0
    for sec in scenes:
        next_shot += sec.get("shot_count") or 0
        if sec.get("production_section_id") == blocked_sid:
            break
    next_shot = next_shot + 1 if scenes else len(episode.get("shot_ids") or []) + 1
    where = f"第 {next_shot} 镜"
    if order is not None:
        where += f"（第 {order} 场" + (f"：{title}" if title else "") + "）"
    role_label = CREW_ROLE_LABELS.get(role, role or "分镜工种")
    uncertain = code in RECONCILIATION_CODES or rejection.get("external_outcome") == "UNKNOWN"
    landing = role == "landing"
    tail = (" 这次请求的结果不确定，不会自动重发；点「核对这次请求并重试」先核对，"
            "仍未知时由你的点击授权一次新请求。" if uncertain else
            " 不会自动重发；重试只复用这一场已完成的工种结果重新落镜，已落镜的场次保留。" if landing else
            " 不会自动重发；重试只从这一场重新发起一次模型请求，已落镜的场次保留。")
    holder_id = (rejection.get("blocking_task") or {}).get("task_id")
    if not holder_id and uncertain:
        # Any uncertain refusal names the record that holds the unknown outcome:
        # the pre-check reconciliation codes AND a plain provider failure
        # (LLM_CONNECTION/LLM_TIMEOUT with an unknown outcome).  Without this a
        # dropped-stream block left reconcile_task_id unset, so the rail button
        # fell back to the failed task with version 0 and the reconcile endpoint
        # refused it as FILM_AGENT_TASK_STATE_CHANGED (live 2026-11-21).  The
        # reconcile endpoint re-verdicts before any release.
        holder_id = rejection.get("task_id")
        if not holder_id:
            from shine.api_film import storyboard_step_role

            # The drama steps are answered by the writer's own route.
            holder = db.scalars(select(AgentTaskRecord).where(
                AgentTaskRecord.project_id == project_id,
                AgentTaskRecord.role_id == storyboard_step_role(role),
                AgentTaskRecord.status.in_(["RUNNING", "NEEDS_REVIEW", "RECONCILING"]),
            ).order_by(AgentTaskRecord.created_at.desc())).first()
            holder_id = holder.id if holder else None
    holder = db.get(AgentTaskRecord, holder_id) if holder_id else None
    http_status = None
    if holder is not None and holder.project_id == project_id and holder.id == rejection.get("task_id"):
        http_status = (holder.trace or {}).get("http_status")
    reason = _rejection_reason_label(rejection, http_status=http_status)
    return {**entry,
            "summary": f"卡在{where}：{role_label} · {reason}。{tail}",
            "uncertain": uncertain,
            "reconcile_task_id": holder.id if holder else None,
            "reconcile_state_version": holder.state_version if holder else 0}


def director_storyboard_state(db, project_id: str) -> dict[str, Any]:
    """Per-episode progress of the newest director storyboard run."""
    row = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == DIRECTOR_STORYBOARD_RUN,
    ).order_by(AgentTaskRecord.created_at.desc())).first()
    if row is None:
        # Manually landed shots have a confirmed plan but no storyboard task.
        # Use the same membership as episode_shot_table, without inventing a run.
        plan = _latest_plan(db, project_id)
        payload = plan.payload if plan is not None and plan.status == "CONFIRMED" else {}
        manual_episodes = []
        if payload.get("mode") == "shots":
            for order, episode in enumerate(payload.get("episodes", []), start=1):
                if episode.get("shot_ids"):
                    manual_episodes.append({
                        "episode_id": episode["episode_id"], "order": order,
                        "units": [], "sections": [], "shot_ids": episode["shot_ids"],
                        "status": "APPLIED", "blocker": None,
                    })
        return {"task_id": None, "status": None, "episodes": manual_episodes,
                "stale_for_basis": False, "basis_changed_reason": None}
    project = require_project(db, project_id)
    trace = row.trace or {}
    units = trace.get("units", [])
    results = {(r.get("unit") or {}).get("start_offset"): r for r in trace.get("results", [])}
    blocked = trace.get("blocked_episodes", {})
    retained = retained_storyboard_episodes(db, project_id, trace.get("plan_version"), row.style_version_id)
    # Name each unit's script section so a blocked episode tells the person
    # which scene is stuck, not only that the episode failed.  The units were
    # built from the confirmed outline's production sections, so that same
    # payload is the authoritative name map (order + title travel together).
    section_index: dict[str, dict] = {}
    if trace.get("outline_artifact_id"):
        outline = db.get(AgentArtifact, trace["outline_artifact_id"])
        if outline is not None:
            section_index = {str(s["production_section_id"]): s
                             for s in (outline.payload_json or {}).get("production_sections", [])}
    # Unit views: execution progress only.  Which 场/镜 belong to an episode is
    # NOT decided here — the plan + section apply ledger own that join.
    unit_views: dict[str, list[dict]] = {}
    for index, unit in enumerate(units):
        if unit["episode_id"] in retained:
            continue
        result = results.get(unit["start_offset"])
        applied = (result or {}).get("apply") or {}
        section = section_index.get(unit["production_section_id"])
        unit_views.setdefault(unit["episode_id"], []).append({
            "index": index, "production_section_id": unit["production_section_id"],
            "start_offset": unit["start_offset"],
            # Only the unit that actually failed is BLOCKED; the episode's other
            # unattempted units are queued behind it, not failed themselves.
            "state": "APPLIED" if result else (
                "BLOCKED" if blocked.get(unit["episode_id"], {}).get("unit_index") == index
                else "PENDING"),
            "shot_count": len(applied.get("shot_ids", [])),
            "material_notices": applied.get("material_notices", []),
            **({"section_order": section["order"], "section_title": section["title"]}
               if section is not None else {}),
        })
    episodes: list[dict] = []
    plan = _latest_plan(db, project_id)
    plan_payload = (plan.payload or {}) if plan is not None else {}
    if plan is not None and plan_payload.get("mode") == "sections":
        for order, episode in enumerate(plan_payload.get("episodes", []), start=1):
            episode_id = episode.get("episode_id")
            scenes = episode_scene_facts(db, project_id, episode, section_index)
            ep_units = unit_views.get(episode_id, [])
            marker = None if episode_id in retained else blocked.get(episode_id)
            for sec in scenes:
                if sec["state"] == "MERGED":
                    continue
                sec_units = [u for u in ep_units
                             if u["production_section_id"] == sec["production_section_id"]]
                if marker is not None and any(
                        u["index"] == marker.get("unit_index") for u in sec_units):
                    sec["state"] = "BLOCKED"
                elif sec["shot_count"] and sec_units and all(
                        u["state"] == "APPLIED" for u in sec_units):
                    sec["state"] = "APPLIED"
                elif sec["shot_count"] or any(u["state"] == "APPLIED" for u in sec_units):
                    sec["state"] = "IN_PROGRESS"
                elif row.status in {"QUEUED", "RUNNING"} and sec_units and any(
                        u["index"] == trace.get("cursor") for u in sec_units):
                    sec["state"] = "IN_PROGRESS"
            shot_ids = [sid for sec in scenes for sid in sec["shot_ids"]]
            active = [sec for sec in scenes if sec["state"] != "MERGED"]
            pending_count = sum(1 for sec in active if not sec["shot_count"])
            # An episode is APPLIED only when every one of its scenes landed
            # shots.  There is no "reached the target, stop here": a half-shot
            # episode is in progress, never complete.
            if marker is not None:
                status = "BLOCKED"
            elif active and all(sec["shot_count"] for sec in active):
                status = "APPLIED"
            elif shot_ids:
                status = "IN_PROGRESS"
            else:
                status = "PENDING"
            episodes.append({
                "episode_id": episode_id, "order": order,
                "units": ep_units, "shot_ids": shot_ids, "status": status,
                "blocker": marker, "sections": scenes,
                "landed_shot_count": len(shot_ids),
                "pending_section_count": pending_count,
            })
    else:
        # Legacy shots-mode runs: the trace is the only membership evidence.
        for episode_id, ep_units in unit_views.items():
            episodes.append({
                "episode_id": episode_id, "order": len(episodes) + 1,
                "units": ep_units,
                "shot_ids": [sid for u in ep_units for sid in
                             ((results.get(u["start_offset"]) or {}).get("apply") or {}).get("shot_ids", [])],
                "status": "BLOCKED" if episode_id in blocked else "PENDING",
                "blocker": blocked.get(episode_id), "sections": [],
            })
    for ep in episodes:
        if ep["status"] == "BLOCKED" and ep.get("blocker"):
            ep["blocker"] = _episode_blocker_view(db, project_id, ep, ep["blocker"])
        elif ep["status"] == "PENDING" and ep["units"] and all(
                u["state"] == "APPLIED" for u in ep["units"]):
            ep["status"] = "APPLIED"
    style_changed = bool(
        project.frozen_style_version_id
        and row.style_version_id
        and project.frozen_style_version_id != row.style_version_id
    )
    plan_changed = bool(
        plan is not None
        and plan.status == "CONFIRMED"
        and not any((ep.get("shot_ids") or []) for ep in (plan_payload.get("episodes") or []))
        and plan.sha256 != trace.get("plan_sha256")
    )
    stale_for_basis = style_changed or plan_changed
    basis_changed_reason = (
        "STYLE_UPDATED" if style_changed else "PLAN_UPDATED" if plan_changed else None
    )
    return {"task_id": row.id, "status": row.status, "state_version": row.state_version,
            "error_code": row.error_code, "cursor": trace.get("cursor", 0),
            "total_units": len(units), "episodes": episodes,
            # The document this run reads.  A consent block names the scope that
            # must be agreed to, and that scope is per document, so the page
            # needs the id to offer the agreement instead of only the refusal.
            "document_id": trace.get("document_id"),
            "stale_for_basis": stale_for_basis,
            "basis_changed_reason": basis_changed_reason}


def retry_director_episode(db, project_id: str, episode_id: str, *, expected_state_version: int,
                           actor: str) -> dict[str, Any]:
    """Re-queue one blocked episode of the director storyboard run.

    A blocked episode paused its units and the run went on with the other
    episodes; the person fixes the cause (re-freezes the style, reconciles an
    UNKNOWN provider outcome, edits the section) and retries exactly that
    episode.  The rewind is fenced on the task's ``state_version`` the caller
    read, so a run that moved on underneath is a named conflict instead of a
    silent overwrite.  Successful episodes' units are never revisited: their
    cursor positions are already past them and landing is idempotent anyway.
    """
    from sqlalchemy import update

    require_project(db, project_id)
    # A retry is the person saying "continue": the same first-use pin applies,
    # so an old refusal cannot repeat forever because of a missing rule pack.
    ensure_project_rulepack(db, project_id)
    row = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == DIRECTOR_STORYBOARD_RUN,
    ).order_by(AgentTaskRecord.created_at.desc())).first()
    if row is None:
        raise HTTPException(404, "DIRECTOR_STORYBOARD_RUN_NOT_FOUND")
    trace = row.trace or {}
    blocked = dict(trace.get("blocked_episodes") or {})
    retained = retained_storyboard_episodes(db, project_id, trace.get("plan_version"), row.style_version_id)
    if episode_id not in blocked or episode_id in retained:
        raise HTTPException(409, {"code": "EPISODE_NOT_BLOCKED",
                                  "message": "这一集当前没有被阻塞", "episode_id": episode_id})
    if row.status not in {"NEEDS_REVIEW", "QUEUED", "PAUSED"}:
        raise HTTPException(409, {"code": "DIRECTOR_STORYBOARD_NOT_RETRIABLE",
                                  "message": f"任务状态 {row.status} 不能重试", "task_status": row.status})
    if expected_state_version != row.state_version:
        raise HTTPException(409, {"code": "DIRECTOR_STORYBOARD_CHANGED",
                                  "message": "任务已更新，请刷新后重试",
                                  "current_state_version": row.state_version})
    units = trace.get("units") or []
    episode_units = [index for index, unit in enumerate(units)
                     if unit.get("episode_id") == episode_id]
    if not episode_units:
        raise HTTPException(409, "EPISODE_NOT_IN_RUN")
    # Rewind to the unit that actually failed (the blocked entry records it);
    # the units of this episode that already landed keep their shots.
    blocked_entry = blocked.pop(episode_id)
    failed_unit = blocked_entry.get("unit_index")
    rewind_to = failed_unit if failed_unit in episode_units else episode_units[0]
    cursor = min(int(trace.get("cursor") or 0), rewind_to)
    # Restore THIS blocked episode's own retry context (other episodes running
    # afterward clear or overwrite the top-level fields on trace).
    resumed_role = blocked_entry.get("failed_role")
    resumed_task_id = blocked_entry.get("failed_task_id")
    resumed_steps = dict(blocked_entry.get("resume_steps") or {})
    new_trace = {
        **trace,
        "blocked_episodes": blocked,
        "cursor": cursor,
        "failed_unit_index": rewind_to,
        "failed_role": resumed_role,
        "failed_task_id": resumed_task_id,
        "resume_steps": resumed_steps,
        **({"last_blocked_result": blocked_entry["last_blocked_result"]}
           if "last_blocked_result" in blocked_entry else {}),
        "retry_episode": episode_id,
        "retried_at": utcnow().isoformat(),
    }
    changed = db.execute(update(AgentTaskRecord).where(
        AgentTaskRecord.id == row.id,
        AgentTaskRecord.state_version == expected_state_version,
        AgentTaskRecord.status.in_(["NEEDS_REVIEW", "QUEUED", "PAUSED"]),
    ).values(trace=new_trace, status="QUEUED", error_code=None,
             state_version=expected_state_version + 1)).rowcount
    if not changed:
        raise HTTPException(409, {"code": "DIRECTOR_STORYBOARD_CHANGED",
                                  "message": "任务已更新，请刷新后重试"})
    add_audit(db, actor, "DIRECTOR_STORYBOARD_EPISODE_RETRIED", "agent_task", row.id,
              {"episode_id": episode_id, "rewind_to": rewind_to,
               "resume_from_role": resumed_role}, project_id=project_id)
    db.commit()
    db.refresh(row)
    return {"task_id": row.id, "status": row.status, "episode_id": episode_id,
            "state_version": row.state_version, "rewound_to_unit": rewind_to}


# ---------------------------------------------------------------------------
# ③ Per-episode confirmation and the editable shot table
# ---------------------------------------------------------------------------


def confirm_episode_shots(db, project_id: str, episode_id: str, *, actor: str,
                          acknowledge_duration_deviation: bool = False) -> dict[str, Any]:
    """Land one episode's storyboarded sections into the confirmed plan.

    Only the target episode's sections must be applied; other episodes keep
    whatever mapping they already had (empty if still pending).  The result is a
    new plan version, confirmed through the same coverage gate, so a ready
    episode can move to materials/package while another episode stays pending.
    Re-confirming an already-landed episode reuses its shots — it never adds
    duplicates.

    The episode is confirmed whole.  Every one of its sections must have landed
    its shots, and every landed shot goes into the episode; a total outside the
    target window is a deviation the person accepts by name, never a reason to
    leave the shots that do not fit out of the episode.
    """
    from shine.director.contracts import EpisodePlanPayload
    from shine.director.models import DirectorEpisodePlan
    from shine.materialprep.story import section_storyboard_shot_ids

    require_project(db, project_id)
    plan = _latest_plan(db, project_id)
    if plan is None:
        raise HTTPException(409, "EPISODE_PLAN_NOT_CONFIRMED")
    payload = EpisodePlanPayload.model_validate(plan.payload)
    if payload.mode != "sections":
        raise HTTPException(409, "EPISODE_PLAN_NOT_SCRIPT_FIRST")
    target = next((e for e in payload.episodes if e.episode_id == episode_id), None)
    if target is None:
        raise HTTPException(404, "EPISODE_NOT_IN_PLAN")
    pending = []
    shot_ids: list[str] = []
    for section_id in target.section_ids:
        resolved = section_storyboard_shot_ids(db, project_id, section_id)
        if resolved.get("merged_into"):
            # A bare title merged into a narrative neighbour is satisfied by the
            # merge; it owns no shots and must not block the episode or duplicate
            # the owner's shots.
            continue
        if resolved["missing"] or not resolved["shot_ids"]:
            pending.append({"section_id": section_id,
                            "missing": resolved["missing"] or [{"reason": "SECTION_HAS_NO_SHOTS"}]})
        shot_ids.extend(resolved["shot_ids"])
    # The landed total is checked against the same target window the plan was
    # confirmed under, so the person sees a real deviation by name.
    from shine.director.contracts import duration_target_verdict, planned_seconds
    from shine.models import Shot

    ordered_shots = [db.get(Shot, sid) for sid in shot_ids]
    ordered_shots = [s for s in ordered_shots if s is not None and s.project_id == project_id]
    actual_total = sum(planned_seconds(s) for s in ordered_shots)
    duration_verdict = duration_target_verdict(
        actual_total, float(payload.target_seconds), float(payload.tolerance_seconds))
    if pending:
        raise HTTPException(409, {"code": "EPISODE_SECTION_NOT_STORYBOARDED",
                                  "message": "本集还有场次没有拆成镜头", "episode_id": episode_id,
                                  "pending": pending[:50]})
    from shine.agents.continuity_engine import check_continuation_opening

    for idx in range(1, len(ordered_shots)):
        prev_spec = ordered_shots[idx - 1].spec or {}
        cur_shot = ordered_shots[idx]
        cur_spec = cur_shot.spec or {}
        cur_mode = ((cur_spec.get("continuity") or {}).get("mode")) or "cut"
        opening_conflicts = check_continuation_opening(
            prev_spec, cur_spec, mode=str(cur_mode), shot_id=cur_shot.id
        )
        if opening_conflicts:
            raise HTTPException(409, {
                "code": "CONTINUATION_OPENING_CONFLICT",
                "message": (
                    "接拍镜头的起手姿态与上一镜末帧或首个动作自相矛盾，"
                    "请先修订镜头起手状态或改为切镜（CUT）后再确认。"
                ),
                "episode_id": episode_id,
                "details": opening_conflicts,
            })
    # The episode is confirmed whole: every one of its sections has landed and
    # every landed shot goes into it.  The landed total is still checked
    # against the target window the plan was confirmed under, but a total
    # outside it is a deviation the person accepts by name (or repairs by
    # changing shot durations) — never repaired by keeping only the shots that
    # fit and leaving the rest of the story out of the episode.
    if duration_verdict and not acknowledge_duration_deviation:
        raise HTTPException(409, {**duration_verdict,
                                  "code": "EPISODE_DURATION_OUT_OF_TARGET",
                                  "message": "本集落镜总时长超出目标容差窗：用「改时长」调整镜头，或显式确认接受偏差",
                                  "episode_id": episode_id})
    out_of_scope = list(payload.out_of_scope_section_ids)
    kept_sections = list(target.section_ids)
    episodes = []
    for episode in payload.episodes:
        if episode.episode_id == episode_id:
            episodes.append({**episode.model_dump(mode="json"), "shot_ids": shot_ids,
                             "section_ids": kept_sections})
        else:
            episodes.append(episode.model_dump(mode="json"))
    materialized = EpisodePlanPayload.model_validate({
        **payload.model_dump(mode="json"), "episodes": episodes,
        "out_of_scope_section_ids": out_of_scope})
    from shine.api_director import _section_plan_problems

    problems = _section_plan_problems(db, project_id, materialized)
    if problems:
        raise HTTPException(409, {"code": "EPISODE_PLAN_COVERAGE_INVALID", "problems": problems})
    previous = db.scalars(select(DirectorEpisodePlan).where(
        DirectorEpisodePlan.project_id == project_id)).all()
    new_row = DirectorEpisodePlan(
        project_id=project_id,
        version=max((p.version for p in previous), default=0) + 1,
        status="DRAFT",
        target_seconds=materialized.target_seconds,
        tolerance_seconds=materialized.tolerance_seconds,
        payload=materialized.model_dump(mode="json"),
        sha256=digest_of_payload(materialized.model_dump(mode="json")),
        source="script_sections_materialized",
        created_by=actor,
    )
    db.add(new_row)
    db.flush()
    for other in previous:
        if other.status == "CONFIRMED" and other.id != new_row.id:
            other.status = "SUPERSEDED"
    new_row.status = "CONFIRMED"
    new_row.confirmed_by = actor
    new_row.confirmed_at = utcnow()
    add_audit(db, actor, "EPISODE_SHOTS_CONFIRMED", "director_episode_plan", new_row.id,
              {"episode_id": episode_id, "version": new_row.version,
               "shots": len(shot_ids), "streamline": True,
               "actual_seconds": round(actual_total, 1),
               "out_of_scope_sections": len(out_of_scope),
               "duration_acknowledged": bool(duration_verdict and acknowledge_duration_deviation)},
              project_id=project_id)
    return {"plan_version": new_row.version, "plan_sha256": new_row.sha256,
            "episode_id": episode_id, "shot_ids": shot_ids}


def digest_of_payload(payload: dict[str, Any]) -> str:
    from shine.director.contracts import digest_of

    return digest_of(payload)


_CUT_MARKER = re.compile(r"At 00:(\d+\.\d+), hard cut\.\s*")


def episode_of_shot(db, project_id: str, shot_id: str) -> str:
    """Which episode owns this shot, read from the confirmed episode plan.

    The shot table and the subtitle ledger both need this answer.  Deriving it
    once from the plan keeps them from disagreeing about which episode a shot
    belongs to.
    """
    from shine.director.contracts import EpisodePlanPayload
    from shine.materialprep.story import section_storyboard_shot_ids

    plan = _latest_plan(db, project_id)
    if plan is None:
        return "unassigned"
    payload = EpisodePlanPayload.model_validate(plan.payload)
    for episode in payload.episodes:
        if shot_id in (episode.shot_ids or []):
            return episode.episode_id
    for episode in payload.episodes:
        for section_id in episode.section_ids:
            if shot_id in section_storyboard_shot_ids(db, project_id, section_id)["shot_ids"]:
                return episode.episode_id
    return "unassigned"


def _manifest_field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _opening_workshop_facts(spec: dict[str, Any]) -> list[str]:
    """Read already-frozen opening facts. No next-cut actors, after-state or reconstructed pose."""
    def line(label, values):
        return label + "：" + "，".join(str(s) for s in values if s) if any(values) else ""

    continuity = spec.get("continuity") or {}
    world, env = spec.get("world") or {}, spec.get("environment") or {}
    camera, blocking = spec.get("camera") or {}, spec.get("blocking") or {}
    rows = [line("站位", [continuity.get("blocking_anchor")]), line("空间地标", world.get("landmarks") or []),
            line("尺度与景深", [world.get("scale"), env.get("depth")]),
            line("机位", [camera.get(k) for k in ("shot_size", "camera_setup", "composition", "camera_height")]),
            line("光源", [env.get("light") or camera.get("lighting")])]
    actors = {a.get("character"): a for a in world.get("actors") or []}
    for placed in blocking.get("placements") or []:
        name = placed.get("character")
        if not name:
            continue
        physical = actors.get(name) or {}
        values = [physical.get("position") or physical.get("region_id"), placed.get("zone"),
                  placed.get("posture") or physical.get("posture"), placed.get("facing"), placed.get("gaze_target"),
                  *(placed.get("props") or [])]
        rows.append(line(name, values))
    opening_beat = next(iter(spec.get("timeline") or []), {})
    rows.append(line("起步", [opening_beat.get("action"), opening_beat.get("expression")]))
    return [row for row in rows if row]


def opening_guide_view(db: Any, shot: Any, spec: Any = None) -> dict[str, Any]:
    """Where a shot's explicit first-frame guide sits, and every named reason it cannot be honoured.

    Only an explicit ``guide_frame_0`` placement produces a guide or a blocker; an ordinary
    reference never does. A pure read: it binds nothing and drops no picture. "Reads the previous
    tail" is answered by the plan itself (``shot_holds_tail``), the same verdict the request uses.
    ``pictures`` lists the shot's real bound pictures in their image-slot order, so the table can
    show each picture's opening use from the same manifest the request will upload.
    """
    from pathlib import PurePath

    from shine.asset_center.scene_sheet import find_scene_sheet_view_by_sha
    from shine.director.contracts import shot_holds_tail
    from shine.foundation.h3 import (
        manifest_bound_pictures,
        ref2va_guide_slot_blockers,
        requested_guide_asset_ids,
        resolve_ref2va_first_frame_guide_slot,
    )
    from shine.schemas import ShotSpec
    from shine.services import manifest_from_shot_bindings

    plan = spec if spec is not None else ShotSpec.model_validate(shot.spec)
    override = str(plan.generation_mode_override or "auto")
    generation_mode = override if override in {"Ref2VA", "I2VA", "L2VA", "FL2VA"} else "Ref2VA"
    holds_tail = shot_holds_tail(plan)
    from shine.models import Asset

    manifest = manifest_from_shot_bindings(db, shot, spec=plan)
    bound = manifest_bound_pictures(manifest)
    ids = [_manifest_field(item, "asset_id") for _, item, _ in bound]
    # Read references only in this shot's project; never infer library ownership from similar bytes.
    originals = {asset.id: asset for asset in db.scalars(
        select(Asset).where(Asset.project_id == shot.project_id, Asset.id.in_(ids))
    )} if ids else {}
    pictures = []
    for slot, item, placement in bound:
        original = originals.get(_manifest_field(item, "asset_id"))
        provenance = (original.provenance or {}) if original else {}
        view = find_scene_sheet_view_by_sha(provenance, _manifest_field(item, "sha256") or "")
        library_version = provenance.get("library_version_id") if (
            provenance.get("source") == "shine_assets_library" and
            provenance.get("library_sha256") == _manifest_field(item, "sha256")
        ) else None
        frame_role = _manifest_field(item, "frame_role")
        pictures.append({
            "asset_id": _manifest_field(item, "asset_id"),
            "slot": slot,
            "label": str(_manifest_field(item, "label") or ""),
            "filename": PurePath(str(_manifest_field(item, "storage_key") or "").replace("\\", "/")).name,
            "role": _manifest_field(item, "role"),
            "frame_role": getattr(frame_role, "value", frame_role),
            "opening_placement": placement or "reference",
            "reference_family": _manifest_field(item, "asset_role"),
            "sha256": _manifest_field(item, "sha256"),
            "library_version_id": library_version,
            "scene_view_sha256": view[1]["sha256"] if view else None,
            "width": view[1]["width"] if view else original.width if original else None,
            "height": view[1]["height"] if view else original.height if original else None,
        })
    return {
        "slot": resolve_ref2va_first_frame_guide_slot(
            manifest, plan.continuity.mode.value, generation_mode=generation_mode, holds_tail=holds_tail,
        ),
        "blockers": ref2va_guide_slot_blockers(
            manifest, generation_mode=generation_mode, holds_tail=holds_tail,
            requested_guide_asset_ids=requested_guide_asset_ids(plan),
        ),
        "pictures": pictures,
    }


def episode_shot_table(db, project_id: str, episode_id: str) -> dict[str, Any]:
    """The editable shot table of one episode, read from the landed shots.

    Each row separates the editorial facts (成片秒数, 镜间切开/接拍) from the
    intra-shot cut points (镜内切点) and the H3 generation segment length.  In
    the current landing model one shot is one 4–15s H3 generation segment; the
    internal cut points live inside that segment, so the generation length and
    the editorial length are reported separately even when they coincide.
    """
    from shine.materialprep.story import section_storyboard_shot_ids

    plan = _latest_plan(db, project_id)
    shot_ids: list[str] = []
    section_of: dict[str, str] = {}
    confirmed_shot_ids: list[str] = []
    confirmed_version: int | None = None
    if plan is not None:
        from shine.director.contracts import EpisodePlanPayload

        payload = EpisodePlanPayload.model_validate(plan.payload)
        target = next((e for e in payload.episodes if e.episode_id == episode_id), None)
        if target is not None:
            confirmed_shot_ids = list(target.shot_ids or [])
            if plan.status == "CONFIRMED":
                confirmed_version = plan.version
            # The table is the LIVE storyboard: the newest applied shots of each
            # section, the same source confirmation reads. The confirmed plan's
            # shot_ids are a frozen production snapshot, not the current
            # storyboard fact; preferring them hid every re-run's new shots
            # behind the old confirmed set (live 2026-11-16: v6/17 stayed on
            # screen after a fresh six-shot run, so re-running looked like it
            # only piled records up instead of replacing the failed scenes).
            for section_id in target.section_ids:
                resolved = section_storyboard_shot_ids(db, project_id, section_id)
                if resolved.get("merged_into"):
                    continue
                for sid in resolved["shot_ids"]:
                    shot_ids.append(sid)
                    section_of[sid] = section_id
            if not shot_ids and confirmed_shot_ids:
                # No run evidence for any section yet (legacy plan): the frozen
                # snapshot is the only readable fact.
                shot_ids = list(confirmed_shot_ids)
    from shine.director.models import ShotPromptRevision, ShotSubtitle
    from shine.director.prompt_revisions import manual_status_for

    frozen_prompts = {
        row.shot_id: row for row in db.scalars(select(ShotPromptRevision).where(
            ShotPromptRevision.shot_id.in_(shot_ids),
            ShotPromptRevision.status == "FROZEN",
        ).order_by(ShotPromptRevision.revision.desc())).all()
    } if shot_ids else {}
    subtitles = {
        row.shot_id: row for row in db.scalars(select(ShotSubtitle).where(
            ShotSubtitle.shot_id.in_(shot_ids))).all()
    } if shot_ids else {}
    rows = []
    total = 0.0
    for position, shot_id in enumerate(shot_ids):
        shot = db.get(Shot, shot_id)
        if shot is None or shot.project_id != project_id:
            continue
        spec = shot.spec or {}
        prompt_row = frozen_prompts.get(shot.id)
        # A frozen prompt is only "in effect" while it still describes this
        # shot.  The table must not claim 人工冻结 over text that will not be
        # submitted.
        prompt_status = "compiled"
        prompt_reason = None
        if prompt_row is not None:
            prompt_reason = manual_status_for(db, shot, prompt_row)
            prompt_status = "frozen" if prompt_reason is None else "inactive"
        subtitle_row = subtitles.get(shot.id)
        requested = list(spec.get("requested_assets") or [])
        beat = str(spec.get("story_beat") or "")
        structured_cuts = spec.get("internal_cuts") or []
        if structured_cuts:
            cuts = [{"start_s": float(c["start_s"]), "beat_id": c.get("beat_id", ""),
                     "visual_description": c.get("visual_description", "")} for c in structured_cuts]
        else:
            # Old shots landed before the structured field: parse the historical
            # flattened markers so their cut table still displays.
            cuts = [{"start_s": float(m.group(1))} for m in _CUT_MARKER.finditer(beat)]
        from shine.director.contracts import (
            generation_seconds,
            planned_seconds,
            shot_boundary_kind,
            shot_pre_roll_seconds,
        )

        duration = generation_seconds(shot)
        pre_roll = shot_pre_roll_seconds(shot)
        editorial_s = planned_seconds(shot)
        boundary_kind = shot_boundary_kind(shot)
        total += editorial_s
        continuity = spec.get("continuity") or {}
        # The guide, its blockers and the bound pictures all come from the one manifest the request
        # uploads; a bad row yields an empty view instead of taking the table down (the batch names it).
        row_guide_info: tuple[int | None, list[dict[str, Any]], list[dict[str, Any]]] = (None, [], [])
        try:
            guide = opening_guide_view(db, shot)
            row_guide_info = (guide["slot"], guide["blockers"], guide["pictures"])
        except Exception:  # noqa: BLE001
            row_guide_info = (None, [], [])
        rows.append({
            "shot_id": shot.id,
            "position": position + 1,
            "name": shot.name,
            "revision": shot.revision,
            "section_id": section_of.get(shot.id),
            "story_beat": beat,
            "characters": list(spec.get("characters") or []),
            "dialogue": list(spec.get("dialogue") or []),
            "duration_target_s": duration,
            "editorial_seconds": editorial_s,
            "pre_roll_s": pre_roll,
            "h3_segment_count": 1,
            "h3_generation_seconds": duration,
            "internal_cuts": cuts,
            "continuity_mode": continuity.get("mode") or "cut",
            "continuity_boundary_kind": boundary_kind,
            "continuity_note": str(continuity.get("notes") or "").strip(),
            "previous_shot_id": continuity.get("previous_shot_id"),
            "opening_placements": dict(spec.get("opening_placements") or {}),
            "opening_guide_slot": row_guide_info[0],
            "opening_guide_blockers": row_guide_info[1],
            "bound_pictures": row_guide_info[2],
            "opening_workshop_facts": _opening_workshop_facts(spec),
            **(
                {"anchor_shot_id": continuity.get("anchor_shot_id")}
                if continuity.get("anchor_shot_id")
                else {}
            ),
            **(
                {"carry_prev_tail": True}
                if continuity.get("carry_prev_tail")
                else {}
            ),
            **(
                {"blocking_anchor": continuity.get("blocking_anchor")}
                if str(continuity.get("blocking_anchor") or "").strip()
                else {}
            ),
            "required_asset_ids": list(spec.get("required_asset_ids") or []),
            "requested_assets": requested,
            "prompt": {
                "status": prompt_status,
                "reason": prompt_reason,
                "revision": prompt_row.revision if prompt_row is not None else None,
                "mode": prompt_row.mode if prompt_row is not None else None,
                "chars": len(prompt_row.prompt) if prompt_row is not None else None,
                "frozen_at": (prompt_row.frozen_at.isoformat() + "Z"
                              if prompt_row is not None and prompt_row.frozen_at else None),
            },
            "subtitle": {
                "status": subtitle_row.status if subtitle_row is not None else "EMPTY",
                "revision": subtitle_row.revision if subtitle_row is not None else 0,
                "line_count": len(subtitle_row.lines or []) if subtitle_row is not None else 0,
            },
        })
    from shine.foundation.grouped_continuity import boundary_revision_digest, derive_group_projection

    group_proj = derive_group_projection(
        [
            {
                "shot_key": r["shot_id"],
                "shot_code": str(r["position"]),
                "reads_tail": r["continuity_mode"] in {"last_frame", "hard_frame_anchor"},
                "has_source": r["position"] > 1,
                "uses_prev_still": r["continuity_mode"] == "same_scene_cut",
                "uses_prev_video": bool(r.get("carry_prev_tail")),
                "source_kind": (
                    "same_scene_anchor_and_tail"
                    if r["continuity_mode"] == "same_scene_cut" and r.get("carry_prev_tail")
                    else "same_scene_anchor" if r["continuity_mode"] == "same_scene_cut"
                    else "video_context" if r["continuity_mode"] == "video_reference"
                    else ""
                ),
                "opening_note": "引导第 0 帧" if r.get("opening_guide_slot") is not None else "",
            }
            for r in rows
        ]
    )
    for r, g in zip(rows, group_proj, strict=True):
        r["continuity_group"] = g
    boundary_token = boundary_revision_digest(
        [
            {
                "shot_id": r["shot_id"],
                "revision": r["revision"],
                "mode": r["continuity_mode"],
                "kind": r["continuity_boundary_kind"],
                "p": r["pre_roll_s"],
                "prev": r["previous_shot_id"],
                "open": r.get("opening_placements") or {},
            }
            for r in rows
        ]
    )
    live_ids = [row["shot_id"] for row in rows]
    # ③ inherits ②'s confirmed duration goal: the same verdict function the
    # confirmation gate uses, so the table can never show a bare total that
    # silently disagrees with the storyboard book.
    from shine.director.contracts import duration_target_verdict, planned_seconds

    target = float(plan.target_seconds) if plan is not None else None
    tolerance = float(plan.tolerance_seconds) if plan is not None else None
    verdict = (duration_target_verdict(total, target, tolerance)
               if target is not None and rows else None)
    confirmed_seconds = None
    if confirmed_shot_ids:
        confirmed_seconds = round(sum(
            planned_seconds(s) for s in
            (db.get(Shot, sid) for sid in confirmed_shot_ids)
            if s is not None and s.project_id == project_id), 1)
    # An episode is confirmed as exactly the shots that were live when it was
    # confirmed.  Any difference — a retake that replaced a shot, or a re-run
    # that landed more — is a new storyboard the person has not confirmed.
    stale = bool(confirmed_version is not None and confirmed_shot_ids
                 and live_ids != confirmed_shot_ids)
    return {"episode_id": episode_id, "shots": rows,
            "boundary_revision": boundary_token,
            "total_editorial_seconds": round(total, 3), "shot_count": len(rows),
            "target_seconds": target, "tolerance_seconds": tolerance,
            "duration_verdict": verdict,
            "confirmed_shot_ids": confirmed_shot_ids,
            "confirmed_version": confirmed_version,
            "confirmed_seconds": confirmed_seconds,
            "confirmation_stale": stale}


# ---------------------------------------------------------------------------
# ④ Shot-driven, deduplicated material list
# ---------------------------------------------------------------------------


def _frozen_material_prompts(db, project_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Every frozen hand-written prompt of this project, keyed by identity.

    A re-derived list opens a new plan revision, and a new revision has new
    requirement rows.  The person's own words must travel with the item they
    wrote them for, or a second derivation would silently reset them to the
    model's description.
    """
    from shine.comfyops.models import AssetRequirement

    carried: dict[tuple[str, str], dict[str, Any]] = {}
    for row in db.scalars(select(AssetRequirement).where(
            AssetRequirement.project_id == project_id).order_by(
            AssetRequirement.created_at.desc())).all():
        payload = dict(row.payload or {})
        frozen = payload.get("manual_prompt")
        if not isinstance(frozen, dict) or not frozen.get("prompt"):
            continue
        key = (str(payload.get("family") or ""), str(payload.get("entity_id") or ""))
        carried.setdefault(key, frozen)
    return carried


def _confirmed_material_bindings(db, project_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    """The asset each confirmed requirement already adopted, keyed by identity.

    A re-derived list is a new revision with new rows.  The upload a person
    made and the choice they confirmed are facts about *them*, not about the
    revision, so they travel with the item instead of being dropped by a fresh
    row.
    """
    from shine.comfyops.models import AssetRequirement

    carried: dict[tuple[str, str], dict[str, Any]] = {}
    decided: set[tuple[str, str]] = set()
    for row in db.scalars(select(AssetRequirement).where(
            AssetRequirement.project_id == project_id,
            AssetRequirement.status == "CONFIRMED",
    ).order_by(AssetRequirement.created_at.desc())).all():
        payload = dict(row.payload or {})
        key = (str(payload.get("family") or ""), str(payload.get("entity_id") or ""))
        # 最新一次决定为准：取消采用（改回生成/上传）后，旧修订里的绑定
        # 不得复活——否则取消永远生效不了。
        if key in decided:
            continue
        decided.add(key)
        carried[key] = {
            "strategy": payload.get("strategy"),
            "confirmed_by": payload.get("confirmed_by"),
            "bound_asset_id": payload.get("bound_asset_id"),
            "bound_asset_sha256": payload.get("bound_asset_sha256"),
        }
    return carried


def derive_shot_materials(db, project_id: str, *, episode_ids: list[str] | None = None,
                          actor: str = "local-user") -> dict[str, Any]:
    """Build the material requirement list from the *confirmed shots*.

    The list is a projection of what the shots already carry (their cast, their
    speaker tags, the references they promised by id, the masters they are
    already bound to) plus the entity catalogue when one exists.  It never
    re-reads the novel: the confirmed design is the only authority, and the
    same confirmed shots always produce the same list.

    Required and optional are different gates.  A character subject is required
    whenever the bound renderer declares a subject slot; a scene or prop plate is
    required only when a shot promised that exact asset by id.  Everything else
    is a suggestion the person may skip, and skipping it never blocks a render.
    """
    from shine.api_director import _confirmed_outline
    from shine.director import requirements as requirement_source
    from shine.materialprep import service
    from shine.materialprep.service import confirmation_snapshot_hash

    project = require_project(db, project_id)
    outline = _confirmed_outline(db, project_id)
    if outline is None:
        raise HTTPException(409, "SCRIPT_OUTLINE_NOT_CONFIRMED")
    document = db.get(ProjectDocument, outline.payload_json["document_id"])
    if document is None:
        raise HTTPException(409, "MATERIAL_DOCUMENT_NOT_FOUND")

    derived = requirement_source.derive(db, project, episode_ids=episode_ids)
    if not derived["preparations"]:
        raise HTTPException(409, "MATERIAL_NO_REQUIREMENTS")
    # A hand-written prompt and an adopted upload are the person's own work.
    # A re-derived list opens a new plan revision with new requirement rows, so
    # both travel over by identity instead of being dropped by a fresh row.
    carried_prompts = _frozen_material_prompts(db, project_id)
    carried_bindings = _confirmed_material_bindings(db, project_id)
    plan_row, replayed = service.create_draft_plan(
        db, project, document, derived["preparations"], actor=actor)

    from shine.comfy.workflow import graph_hash
    from shine.comfyops.models import AssetRequirement

    usage = {(row["family"], row["entity_id"]): row for row in derived["requirements"]}
    requirements_view = []
    shot_ids_seen: set[str] = set()
    for row in db.scalars(select(AssetRequirement).where(
            AssetRequirement.plan_id == plan_row.id, AssetRequirement.project_id == project_id)):
        payload = dict(row.payload or {})
        identity = (payload.get("family"), payload.get("entity_id"))
        carried = carried_prompts.get(identity)
        if carried and not payload.get("manual_prompt"):
            payload["manual_prompt"] = carried
        adopted = carried_bindings.get(identity)
        if adopted:
            if adopted.get("bound_asset_id") and not payload.get("bound_asset_id"):
                payload.update({k: adopted[k] for k in ("bound_asset_id", "bound_asset_sha256")})
            if adopted.get("confirmed_by"):
                payload["strategy"] = adopted.get("strategy") or payload.get("strategy")
                payload["confirmed_by"] = adopted["confirmed_by"]
        if payload != dict(row.payload or {}):
            row.payload = payload
            row.sha256 = graph_hash(payload)
        evidence = usage.get(identity) or {}
        shot_ids = sorted(set(evidence.get("shot_ids") or []))
        episodes_used = sorted(evidence.get("used_episodes") or [])
        critical = bool(evidence.get("critical", payload.get("critical", True)))
        # 已确认的决定是用户的事实；推导的 strategy 只是未决定行的建议，
        # 不得把「取消采用改回生成」翻回「复用」。
        strategy = (payload.get("strategy") if payload.get("confirmed_by")
                    else (evidence.get("strategy") or payload.get("strategy")))
        matched_id = evidence.get("matched_master_id")
        user_specified = bool(evidence.get("user_specified") or payload.get("user_specified"))
        shot_ids_seen.update(shot_ids)
        if (payload.get("used_shot_ids") != shot_ids
                or payload.get("used_episodes") != episodes_used
                or payload.get("critical") != critical
                or payload.get("optional") != (not critical)
                or payload.get("strategy") != strategy
                or payload.get("matched_master_id") != matched_id
                or bool(payload.get("user_specified")) != user_specified):
            row.payload = {
                **payload,
                "used_shot_ids": shot_ids,
                "used_episodes": episodes_used,
                "critical": critical,
                "optional": not critical,
                "strategy": strategy,
                "matched_master_id": matched_id,
                "user_specified": user_specified,
                "variants": list(evidence.get("variants") or payload.get("variants") or []),
            }
            row.sha256 = graph_hash(row.payload)
        # The view reads the persisted row, so the answer the derive endpoint
        # gives is the same one the requirements endpoint will give later.
        payload = dict(row.payload or {})
        requirements_view.append({
            "requirement_id": row.id,
            "family": payload.get("family"),
            "entity_id": payload.get("entity_id"),
            "name": payload.get("entity_id"),
            "description": payload.get("description") or "",
            "critical": critical,
            "optional": not critical,
            "cited_by_shot": bool(evidence.get("cited_by_shot")),
            "user_specified": bool(payload.get("user_specified")),
            "manual_prompt": ({
                "sha256": (payload.get("manual_prompt") or {}).get("sha256"),
                "chars": len(str((payload.get("manual_prompt") or {}).get("prompt") or "")),
                "frozen_at": (payload.get("manual_prompt") or {}).get("frozen_at"),
            } if (payload.get("manual_prompt") or {}).get("prompt") else None),
            "variants": list(evidence.get("variants") or []),
            "used_shot_ids": shot_ids,
            "used_shot_count": len(shot_ids),
            "used_episodes": episodes_used,
            "matched_master": ({"asset_id": matched_id,
                                "sha256": evidence.get("matched_master_sha256")}
                               if matched_id else None),
            "status": "matched" if matched_id else "missing",
            "strategy": strategy,
        })
    return {
        "plan_revision_id": plan_row.id,
        "replayed": replayed,
        "expected_snapshot": confirmation_snapshot_hash(plan_row),
        "requirements": requirements_view,
        "shot_count": len(shot_ids_seen),
        "capacity": derived["capacity"],
        "profile": derived["profile"],
        "catalog_present": derived["catalog_present"],
    }


# ---------------------------------------------------------------------------
# ⑤⑥ One shoot action: freeze the selected episodes, then start the real run
# ---------------------------------------------------------------------------


def start_director_production(
    db, project, *, settings, episode_ids: list[str], workflow_profile_id: str | None = None,
    strategy: dict | None = None,
    output: dict | None = None,
    confirm_only: bool = False,
    actor: str = "local-user",
    provider: str = "comfyui",
) -> dict[str, Any]:
    """Freeze the chosen episodes and optionally start their production run.

    It composes the existing services rather than owning a second production
    engine: readiness is read from the real ledger, a package covering exactly
    the selected episodes is built and confirmed when one does not exist, and
    the existing Run engine starts it with a deterministic request key.  A
    replay of the same selection returns the same run instead of starting a
    second one, and an unfinished episode never drags a ready one down.

    ``strategy`` is the dynamic per-shot round's user choice (model variant,
    accelerator, optional second pass / RelayVSR X2).  With a strategy the
    package freezes the strategy contract instead of one static profile and
    every shot compiles its own graph; the legacy ``workflow_profile_id``
    path stays byte-for-byte for existing callers.
    """
    from shine.comfy.workflow import graph_hash
    from shine.director.overview import build_overview
    from shine.director.package import (
        build_package,
        confirm_package,
        package_episodes,
    )
    from shine.media.output_layout import output_root
    from shine.production import runner as run_engine

    project_id = project.id
    asset_root = output_root(db, settings)
    requested = list(dict.fromkeys(str(item) for item in (episode_ids or []) if str(item).strip()))
    if not requested:
        raise HTTPException(422, {"code": "EPISODE_SCOPE_REQUIRED",
                                  "message": "先选择要拍摄的集"})
    overview = build_overview(db, project)
    known = {row["episode_id"]: row for row in overview["episodes"]}
    unknown = [item for item in requested if item not in known]
    if unknown:
        raise HTTPException(404, {"code": "EPISODE_NOT_IN_PLAN",
                                  "message": "选择的集不在当前分集方案里",
                                  "episode_ids": unknown})
    blocked = [
        {"episode_id": item,
         "state": known[item]["state"],
         "blockers": known[item].get("next_action"),
         "episode_blockers": [b for b in (known[item].get("package") or {}).get("blockers", [])][:5]}
        for item in requested
        if known[item]["state"] not in {"READY_TO_SHOOT", "READY_TO_PACKAGE", "SHOOTING",
                                        "REVIEW_READY", "DELIVERED"}
    ]
    if blocked:
        raise HTTPException(409, {
            "code": "EPISODE_NOT_SHOOTABLE",
            "message": "选中的集里还有没准备好的；先处理这些集，其他集不受影响",
            "episodes": blocked,
        })

    ensure_project_rulepack(db, project_id)
    # 画幅/分辨率的唯一赋值口：⑤ 的控制节点产出 OutputSpec，冻结进导演包，
    # 派发时 series 读同一份 binding.output；这里不另存第二份事实。
    output_payload = None
    if output is not None:
        from shine.schemas import OutputSpec

        try:
            output_payload = OutputSpec.model_validate(output).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(422, {"code": "OUTPUT_SPEC_INVALID",
                                      "message": str(exc)[:400]}) from exc
    strategy_sha = None
    if strategy is not None:
        from shine.strategy import GenerationStrategy

        try:
            strategy_contract = GenerationStrategy.model_validate(strategy)
        except ValueError as exc:
            raise HTTPException(422, {"code": "STRATEGY_INVALID",
                                      "message": "生产策略合同不合法。",
                                      "details": str(exc)[:400]}) from exc
        strategy = strategy_contract.model_dump(mode="json")
        strategy_sha = strategy_contract.strategy_sha256()
        if workflow_profile_id:
            raise HTTPException(422, {"code": "STRATEGY_PROFILE_EXCLUSIVE",
                                      "message": "生产策略与静态生成方案不能同时指定。"})
    provider_norm = (provider or "comfyui").strip().lower()
    if provider_norm not in {"comfyui", "tela"}:
        raise HTTPException(422, {"code": "INVALID_RENDER_PROVIDER", "message": f"不支持的执行后端：{provider}"})
    package = _package_for_selection(
        db, project_id, requested, strategy_sha=strategy_sha,
        workflow_profile_id=workflow_profile_id, output=output_payload,
        provider=provider_norm,
    )
    if package is None and strategy is None and not workflow_profile_id:
        from shine.strategy import DEFAULT_STRATEGY

        strategy = DEFAULT_STRATEGY.model_dump(mode="json")
        package = _package_for_selection(
            db, project_id, requested, strategy_sha=DEFAULT_STRATEGY.strategy_sha256(), output=output_payload,
            provider=provider_norm,
        )
    built = False
    if package is None:
        if strategy is not None:
            package = build_package(
                db, project,
                strategy=strategy,
                episode_ids=requested,
                generation_mode=None,
                output=output_payload,
                policy=None,
                created_by=actor,
                settings=settings,
                provider=provider_norm,
            )
        else:
            profile = db.get(WorkflowProfile, workflow_profile_id)
            # A profile registered for the whole machine has no project owner; a
            # project-owned profile must belong to this project.
            if profile is None or (profile.project_id and profile.project_id != project_id):
                raise HTTPException(404, {"code": "WORKFLOW_PROFILE_NOT_FOUND",
                                          "message": "选择的生成方案不属于这个作品"})
            package = build_package(
                db, project,
                workflow_profile_id=profile.id,
                episode_ids=requested,
                generation_mode=profile.mode,
                output=output_payload,
                policy=None,
                created_by=actor,
                settings=settings,
            )
        built = True
    if built or confirm_only:
        confirm_package(db, package, actor=actor, asset_root=asset_root)

    receipt = {
        "package_id": package.id,
        "package_revision": package.revision,
        "package_built": built,
        "episode_ids": requested,
        "episodes": [
            {"episode_id": row.episode_id, "position": row.position, "shot_count": row.shot_count}
            for row in package_episodes(db, package.id)
        ],
    }
    if confirm_only:
        return {**receipt, "run_id": None, "run_status": None, "created": False}

    from shine.production.models import TERMINAL_RUN_STATUSES, ProductionRun

    base_key = "director:" + graph_hash({
        "project": project_id,
        "package": package.manifest_sha256,
        "episodes": sorted(requested),
    })
    # 任务复用看状态，不把已取消/已失败/已完成的旧运行原样返还：
    # 同配置仍在推进或待核对的运行保持幂等复用；全部终结后递增 attempt 发起新运行，
    # 旧运行的 idempotency_key 保持历史不变。
    prior_runs = list(db.scalars(
        select(ProductionRun).where(
            ProductionRun.project_id == project_id,
            or_(
                ProductionRun.idempotency_key == base_key,
                ProductionRun.idempotency_key.like(f"{base_key}:a%"),
            ),
        ).order_by(ProductionRun.created_at.desc())
    ).all())
    reusable = next(
        (row for row in prior_runs if row.status not in TERMINAL_RUN_STATUSES),
        None,
    )
    request_key = (
        reusable.idempotency_key
        if reusable is not None
        else (base_key if not prior_runs else f"{base_key}:a{len(prior_runs) + 1}")
    )
    run, created = run_engine.create_run(
        db, package, episode_ids=requested, idempotency_key=request_key, actor=actor, asset_root=asset_root)
    add_audit(db, actor, "DIRECTOR_PRODUCTION_STARTED", "production_run", run.id,
              {"package_id": package.id, "revision": package.revision,
               "episode_ids": requested, "created": created,
               "package_built": built, "streamline": True}, project_id=project_id)
    return {
        **receipt,
        "run_id": run.id,
        "run_status": run.status,
        "created": created,
    }


def revise_director_shot(
    db: Any,
    project_id: str,
    shot_id: str,
    *,
    expected_revision: int | None = None,
    duration_target_s: float | None = None,
    continuity_mode: str | None = None,
    continuity_boundary_kind: str | None = None,
    pre_roll_s: float | None = None,
    continuity_note: str | None = None,
    anchor_shot_id: str | None = None,
    carry_prev_tail: bool | None = None,
    blocking_anchor: str | None = None,
    story_beat: str | None = None,
    opening_placements: dict[str, str | None] | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Authoritative single executor for revising a landed shot row."""
    from shine.agents.continuity_engine import check_continuation_opening
    from shine.director.contracts import (
        DEFAULT_INTERNAL_CUT_PREROLL_S,
        apply_continuity_boundary_to_spec,
        shorten_visual_timeline,
    )
    from shine.foundation.grouped_continuity import normalize_opening_placement
    from shine.h3.grouped_boundary import continuity_equivalent, normalize_7stage_continuity
    from shine.models import Shot, StyleVersion
    from shine.schemas import ContinuityMode, ContinuitySettings, ShotSpec
    from shine.services import require_project, revise_shot_record

    project = require_project(db, project_id)
    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(404, "SHOT_NOT_FOUND")
    if expected_revision is not None and shot.revision != expected_revision:
        raise HTTPException(
            409,
            {"code": "SHOT_REVISION_CHANGED", "message": "镜头已更新，请刷新", "current_revision": shot.revision},
        )
    raw = shot.spec
    if duration_target_s is not None and raw.get("timeline"):
        # Old edits changed only the outer duration. Recover the original visual clock
        # on an explicit re-save, never on read, retry or historical graph replay.
        last_end = raw["timeline"][-1]["end_s"]
        if last_end > raw["duration_target_s"]:
            raw = {**raw, "duration_target_s": last_end}
    spec = ShotSpec.model_validate(raw)
    frozen_style = (
        db.get(StyleVersion, project.frozen_style_version_id)
        if project.frozen_style_version_id
        else None
    )
    max_shot_s = (
        float(frozen_style.snapshot["max_shot_seconds"])
        if frozen_style and isinstance(frozen_style.snapshot, dict)
        and frozen_style.snapshot.get("max_shot_seconds") is not None
        else 15.0
    )
    update: dict[str, Any] = {}
    if duration_target_s is not None:
        if any(line.end_s > duration_target_s for line in spec.dialogue):
            raise HTTPException(
                422,
                {"code": "SHOT_DURATION_BELOW_DIALOGUE", "message": "成片秒数装不下这一镜的台词"},
            )
        if float(duration_target_s) != float(spec.duration_target_s):
            # Re-saving the same seconds is a no-op: it must not bump the revision
            # and invalidate takes that are still valid.
            update["duration_target_s"] = duration_target_s
            update.update(shorten_visual_timeline(spec, duration_target_s))
    boundary_args_given = any(
        x is not None
        for x in (continuity_mode, continuity_boundary_kind, pre_roll_s, anchor_shot_id, carry_prev_tail)
    )
    adj_prev_id: str | None = None
    if boundary_args_given:
        episode_id = episode_of_shot(db, project_id, shot.id)
        if episode_id != "unassigned":
            ordered_ids = episode_shot_table(db, project_id, episode_id).get("shots") or []
            shot_ids = [
                str(row.get("shot_id") or row.get("id") or "")
                for row in ordered_ids
                if isinstance(row, dict)
            ]
            if shot.id in shot_ids:
                idx = shot_ids.index(shot.id)
                if idx > 0:
                    adj_prev_id = shot_ids[idx - 1]

    try:
        target_cont = spec.continuity
        if continuity_mode is not None:
            target_mode = ContinuityMode(str(continuity_mode).strip())
        else:
            target_mode = spec.continuity.mode
    except ValueError as exc:
        raise HTTPException(
            422, {"code": "CONTINUITY_MODE_INVALID", "message": f"不支持的衔接方式：{continuity_mode}"},
        ) from exc

    if continuity_mode is not None or continuity_boundary_kind is not None or pre_roll_s is not None:
        try:
            if target_mode == ContinuityMode.CUT:
                target_cont = normalize_7stage_continuity(
                    spec.continuity, intent="independent",
                    notes=continuity_note, blocking_anchor=blocking_anchor,
                )
            elif target_mode == ContinuityMode.LAST_FRAME:
                explicit_kind = (
                    continuity_boundary_kind
                    if continuity_boundary_kind in {"continuous", "internal_cut"}
                    else None
                )
                cur_kind = (
                    spec.continuity.boundary_kind
                    if spec.continuity.mode == ContinuityMode.LAST_FRAME
                    and spec.continuity.boundary_kind in {"continuous", "internal_cut"}
                    else None
                )
                kind_for_continue = (
                    explicit_kind or cur_kind or ("internal_cut" if (pre_roll_s or 0) > 0 else "continuous")
                )
                bound_prev = adj_prev_id or spec.continuity.previous_shot_id
                prev_spec = None
                if bound_prev:
                    prev_row = db.get(Shot, bound_prev)
                    if prev_row is not None and isinstance(prev_row.spec, dict):
                        prev_spec = dict(prev_row.spec)
                if kind_for_continue != "internal_cut":
                    conflicts = check_continuation_opening(
                        prev_spec,
                        spec.model_dump(mode="json"),
                        mode="last_frame",
                        shot_id=shot.id,
                    )
                    if conflicts:
                        raise HTTPException(
                            409, {"code": "CONTINUATION_OPENING_CONFLICT", "conflicts": conflicts},
                        )
                target_cont = normalize_7stage_continuity(
                    spec.continuity, intent="continue", boundary_kind=kind_for_continue,
                    pre_roll_s=pre_roll_s, previous_shot_id=bound_prev,
                    notes=continuity_note, blocking_anchor=blocking_anchor,
                    default_internal_cut_preroll_s=DEFAULT_INTERNAL_CUT_PREROLL_S,
                )
            elif target_mode == ContinuityMode.SAME_SCENE_CUT:
                target_cont = normalize_7stage_continuity(
                    spec.continuity, intent="same_scene_cut",
                    previous_shot_id=adj_prev_id or spec.continuity.previous_shot_id,
                    anchor_shot_id=(anchor_shot_id if anchor_shot_id is not None else spec.continuity.anchor_shot_id),
                    carry_prev_tail=carry_prev_tail,
                    notes=continuity_note, blocking_anchor=blocking_anchor,
                )
            else:
                cont_data = spec.continuity.model_dump()
                cont_data["mode"] = target_mode
                cont_data["held_tail_frames"] = None
                if target_mode != ContinuityMode.LAST_FRAME:
                    cont_data["pre_roll_s"] = None
                    cont_data["boundary_kind"] = None
                cont_data["previous_job_id"] = None
                if continuity_note is not None:
                    cont_data["notes"] = continuity_note.strip()[:500]
                if blocking_anchor is not None:
                    cont_data["blocking_anchor"] = blocking_anchor.strip()[:240]
                target_cont = ContinuitySettings.model_validate(cont_data)
        except ValueError as exc:
            raise HTTPException(
                422, {"code": "SHOT_CONTINUITY_INVALID", "message": f"边界参数组合不合法：{exc}"},
            ) from exc

        base_for_retime = spec.model_copy(update=update) if update else spec
        try:
            retimed = apply_continuity_boundary_to_spec(
                base_for_retime, target_cont, max_shot_seconds=max_shot_s,
                default_internal_cut_preroll_s=DEFAULT_INTERNAL_CUT_PREROLL_S,
            )
        except ValueError as exc:
            raise HTTPException(
                422,
                {"code": "SHOT_PREROLL_RETIME_OUT_OF_RANGE", "message": f"调整预卷后物理时长超出允许范围：{exc}"},
            ) from exc
        for fname in ("duration_target_s", "dialogue", "timeline", "internal_cuts", "blocking"):
            if getattr(retimed, fname) != getattr(spec, fname) or fname in update:
                update[fname] = getattr(retimed, fname)
        # The same boundary spelled the same way it already was is not an edit of the shot.
        if not continuity_equivalent(retimed.continuity, spec.continuity):
            update["continuity"] = retimed.continuity
    else:
        # Note / blocking text only (plus same_scene anchor tweaks when already same_scene_cut).
        if any(x is not None for x in (continuity_note, blocking_anchor, anchor_shot_id, carry_prev_tail)):
            allow_anchor = spec.continuity.mode == ContinuityMode.SAME_SCENE_CUT
            try:
                nc = normalize_7stage_continuity(
                    spec.continuity,
                    intent="unchanged",
                    anchor_shot_id=(anchor_shot_id if allow_anchor else None),
                    carry_prev_tail=(carry_prev_tail if allow_anchor else None),
                    blocking_anchor=blocking_anchor,
                    notes=continuity_note,
                )
            except ValueError as exc:
                raise HTTPException(422, {"code": "SHOT_CONTINUITY_INVALID", "message": str(exc)}) from exc
            if not continuity_equivalent(nc, spec.continuity):
                update["continuity"] = nc

    if opening_placements is not None:
        next_open = dict(spec.opening_placements or {})
        try:
            for aid, raw_place in opening_placements.items():
                key = str(aid or "").strip()
                if not key:
                    continue
                place_norm = normalize_opening_placement(raw_place)
                if place_norm in (None, "remove", "reference"):
                    next_open.pop(key, None)
                else:
                    next_open[key] = place_norm
        except ValueError as exc:
            raise HTTPException(422, {"code": "OPENING_PLACEMENT_INVALID", "message": str(exc)}) from exc
        wanted_guides = sorted(a for a, place in next_open.items() if place == "guide_frame_0")
        if wanted_guides:
            # A guide must be a picture this shot really holds: a placement naming an unbound asset
            # would be a fact nothing uploads, so the one write entry refuses it by name.
            from shine.foundation.h3 import manifest_bound_pictures
            from shine.services import manifest_from_shot_bindings

            bound = {
                _manifest_field(item, "asset_id")
                for _slot, item, _place in manifest_bound_pictures(
                    manifest_from_shot_bindings(db, shot, spec=spec)
                )
            }
            unbound = [a for a in wanted_guides if a not in bound]
            if unbound:
                raise HTTPException(422, {
                    "code": "OPENING_ASSET_NOT_BOUND",
                    "message": "第 0 帧引导图必须是本镜已绑定的图片；请先在素材清单里采纳这张图，再来指定用途。",
                    "asset_ids": unbound,
                })
        if next_open != (spec.opening_placements or {}):
            update["opening_placements"] = next_open

    if story_beat is not None and story_beat.strip():
        if story_beat.strip() != str(spec.story_beat or "").strip():
            update["story_beat"] = story_beat.strip()
    if not update:
        existing_guide = opening_guide_view(db, shot, spec) if spec.opening_placements else {}
        return {
            "shot_id": shot.id,
            "revision": shot.revision,
            "changed": False,
            "invalidated_job_ids": [],
            "opening_guide_slot": existing_guide.get("slot"),
            "opening_guide_blockers": existing_guide.get("blockers") or [],
        }
    edited = spec.model_copy(update=update)
    try:
        edited = ShotSpec.model_validate(edited.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(
            422,
            {"code": "SHOT_DURATION_OUT_OF_RANGE", "message": f"时长或边界无法容纳预卷、对白或表演时序：{exc}"},
        ) from exc
    result = revise_shot_record(db, project, shot, spec=edited, actor=actor)
    guide: dict[str, Any] = {"slot": None, "blockers": []}
    if edited.opening_placements:
        try:
            guide = opening_guide_view(db, shot, edited)
        except Exception:  # noqa: BLE001 - the edit is valid; the table and the request name a bad guide
            guide = {"slot": None, "blockers": []}
    return {
        "shot_id": shot.id,
        "revision": result["revision"],
        "changed": True,
        "invalidated_job_ids": result["invalidated_job_ids"],
        "opening_guide_slot": guide.get("slot"),
        "opening_guide_blockers": guide.get("blockers") or [],
    }


def _package_for_selection(db, project_id: str, episode_ids: list[str], *, strategy_sha: str | None = None,
                           workflow_profile_id: str | None = None, output: dict | None = None,
                           provider: str = "comfyui"):
    """A confirmed, non-stale package whose scope - strategy - and frame match.

    A package only replays when it was frozen for the same production
    strategy: reusing a profile package for a strategy shoot (or the
    reverse) would silently render under a different execution contract the
    user never confirmed.  The output frame is part of that contract: a
    changed orientation/resolution must build a new package, never replay
    the old frame.
    """
    from shine.director.models import DirectorPackageEpisode, DirectorPackageVersion
    from shine.director.package import package_readiness
    from shine.schemas import OutputSpec

    def norm(value) -> dict | None:
        try:
            return OutputSpec.model_validate(value or {}).model_dump(mode="json")
        except ValueError:
            return None

    wanted = set(episode_ids)
    wanted_output = norm(output)
    rows = db.scalars(select(DirectorPackageVersion).where(
        DirectorPackageVersion.project_id == project_id,
        DirectorPackageVersion.status == "CONFIRMED",
        DirectorPackageVersion.stale.is_(False),
    ).order_by(DirectorPackageVersion.revision.desc())).all()
    for package in rows:
        covered = set(db.scalars(select(DirectorPackageEpisode.episode_id).where(
            DirectorPackageEpisode.package_id == package.id)).all())
        if covered != wanted:
            continue
        binding = (package.manifest or {}).get("binding") or {}
        if str(binding.get("provider") or "comfyui") != provider:
            continue
        if binding.get("strategy_sha256") != strategy_sha:
            continue
        if workflow_profile_id and binding.get("workflow_profile_id") != workflow_profile_id:
            continue
        if norm(binding.get("output")) != wanted_output:
            continue
        # 若镜头修订/绑定等已导致该冻结包不再可启动，不能复用旧包去重放旧的 CANCELLED 运行，
        # 而是让单入口重新打包并确认最新镜头快照。
        if not package_readiness(db, package).get("startable"):
            continue
        return package
    return None
