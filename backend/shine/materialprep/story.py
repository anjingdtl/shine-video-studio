"""Long-document work units on AgentTaskRecord and the resident Worker.

Production sections are source ranges (chapters/scene groups). They are never
H3 generation segments. Model subcalls have their own durable input identity;
an expired orchestration claim cannot authorise replay of an unknown subcall.
"""

import hashlib
import logging
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread
from types import SimpleNamespace
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.exc import OperationalError

from shine.h3.rulebook import digest
from shine.llm.gateway import LLMGateway
from shine.llm.secrets import SecretStore
from shine.materialprep import scenes, text_consent
from shine.materialprep.agent_call import budget_report, call_material_agent
from shine.materialprep.source_spans import (
    HEADING,
    MAX_SCENE_CHARS,
    is_narrative_fragment,
    segment_document,
    strip_front_matter_lines,
)
from shine.models import AgentArtifact, AgentTaskRecord, Project, ProjectDocument, ProviderProfile, utcnow
from shine.schemas import APIModel
from shine.services import add_audit

OUTLINE_RUN = "story_outline_run"
#: How long a claimed unit may go without a renewal before another Worker may
#: take it over.  The renewal thread keeps this alive during a model call.
STORY_CLAIM_SECONDS = 120
SECTION_RUN = "story_section_run"
OUTLINE_TOOL = "story_outline_merge"
VERSION = "story-outline-v1"
CONTINUITY_KIND = "SectionContinuityState"


class OutlineCharacter(APIModel):
    name: str = Field(min_length=1, max_length=100)
    introduction: str = Field(default="", max_length=600)


class OutlinePart(APIModel):
    schema_version: Literal["1.0"] = "1.0"
    summary: str = Field(min_length=1, max_length=1200)
    story_line: list[Annotated[str, Field(max_length=300)]] = Field(max_length=12)
    timeline: list[Annotated[str, Field(max_length=300)]] = Field(max_length=16)
    relationships: list[Annotated[str, Field(max_length=300)]] = Field(max_length=24)
    questions: list[Annotated[str, Field(max_length=300)]] = Field(max_length=12)
    characters: list[OutlineCharacter] = Field(default_factory=list, max_length=24)


def _paragraph_section_boundaries(source: str, lines: list) -> list[int]:
    """Split headingless prose at paragraph breaks while keeping each section narrative."""
    import re

    from shine.materialprep.source_spans import is_narrative_fragment, narrative_body

    def is_prose_unit(fragment: str) -> bool:
        if not is_narrative_fragment(fragment):
            return False
        body = narrative_body(fragment)
        # Title + parenthesized attribution lines can exceed 20 chars with zero story sentences;
        # keep them merged into the opening scene unless they carry real prose or >= 40 chars.
        return len(body) >= 40 or bool(re.search(r"[。！？!?]", body))

    def select(candidates: list[int]) -> list[int]:
        selected = [0]
        for pos in candidates:
            if pos <= selected[-1]:
                continue
            if is_prose_unit(source[selected[-1]:pos]) and is_prose_unit(source[pos:]):
                selected.append(pos)
        return selected

    blank_blocks: list[int] = []
    in_block = False
    for match in lines:
        if match.group().strip():
            if not in_block:
                blank_blocks.append(match.start())
                in_block = True
        else:
            in_block = False
    chosen = select(blank_blocks)
    if len(chosen) > 1:
        return chosen
    line_starts = [match.start() for match in lines if match.group().strip()]
    return select(line_starts)


def source_sections(project_id, document):
    import re

    source = document.text or ""
    lines = list(re.finditer(r"[^\n]*\n|[^\n]+$", source))
    boundaries = [0]
    titles = {}
    for line in lines:
        if HEADING.match(line.group()) or re.match(r"\s*第[^\n]{1,20}[章节回卷]", line.group()):
            boundaries.append(line.start())
            titles[line.start()] = line.group().strip()[:100]
    if len(boundaries) == 1 and len(source) <= 45_000:
        # Untitled manuscripts exceeding a single volume (45k chars) must remain
        # one monolithic section so volume planning records an explicit hard-split cut.
        boundaries = _paragraph_section_boundaries(source, lines)
    elif titles:
        first_h = min(titles)
        if first_h > 0 and not is_narrative_fragment(source[:first_h]):
            # Non-narrative title / character / prop / setting preamble before the
            # first heading is absorbed into that opening scene instead of becoming
            # a fake "前言与人物设定" section that steals Episode 1's runtime budget.
            boundaries = [b for b in boundaries if b != first_h]
            titles[0] = titles.pop(first_h)
    boundaries = sorted({*boundaries, len(source)})
    if len(boundaries) > 2 and not titles:
        for left, right in zip(boundaries, boundaries[1:], strict=False):
            first_line = next((ln.strip() for ln in source[left:right].splitlines() if ln.strip()), "")
            if first_line:
                titles[left] = (first_line[:36] + "…") if len(first_line) > 36 else first_line
    sections = []
    for index, (left, right) in enumerate(zip(boundaries, boundaries[1:], strict=False)):
        if right <= left:
            continue
        raw_slice = source[left:right]
        drama_slice = strip_front_matter_lines(raw_slice)
        # Preserve exact raw slice length when no front-matter block was stripped,
        # only discounting non-narrative setup blocks (e.g. 【人物设定】).
        estimate_chars = (
            len(drama_slice.strip())
            if len(drama_slice) < len(raw_slice) and drama_slice.strip()
            else (right - left)
        )
        sections.append({
            "production_section_id": str(uuid5(NAMESPACE_URL,
                f"shine:{project_id}:{titles.get(left, 'preamble')}:"
                f"{sum(titles.get(other, 'preamble') == titles.get(left, 'preamble')
                       for other in boundaries[:index])}")),
            "order": index + 1, "title": titles.get(left, "前言与人物设定" if left == 0 else "生产段落"),
            "source_sha256": hashlib.sha256(source[left:right].encode()).hexdigest(),
            "start_offset": left, "end_offset": right,
            "estimated_duration_s": round(estimate_chars / 5, 1),
            "estimate_basis": "原文字数/5，仅供规划，不是 H3 时长或实测",
            "status": "OUTLINE_CONFIRMATION_REQUIRED",
        })
    return sections


#: A queued task may only be handed back when it can still move - or when
#: it already produced the answer.  A cancelled or failed attempt can never
#: continue, so returning it would make the button a dead end.
REUSABLE_TASK_STATUSES = ("QUEUED", "RUNNING", "PAUSED", "NEEDS_REVIEW", "SUCCEEDED")


def queue_outline(db, project_id, document, gateway, facts, pacing=None):
    from shine.materialprep.pacing import resolve_film_profile
    pacing = resolve_film_profile(pacing).id
    profile = gateway.profile_for_role(db, "scriptwriter")
    fingerprint = text_consent.fingerprint(profile)
    base = {"project": project_id, "document": document.id, "hash": document.sha256,
            "facts": facts, "profile": fingerprint, "tool": OUTLINE_RUN, "version": VERSION,
            "pacing": pacing}
    base_identity = digest(base)
    # Every attempt of this document is found, not only the first one: the
    # base identity travels in the trace of each attempt.
    attempts = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == OUTLINE_RUN,
        or_(AgentTaskRecord.input_hash == base_identity,
            AgentTaskRecord.trace["base_identity"].as_string() == base_identity),
    ).order_by(AgentTaskRecord.created_at.desc())).all()
    for old in attempts:
        if old.status in REUSABLE_TASK_STATUSES:
            return old
    # Every earlier attempt was cancelled or failed: none of them can move
    # again.  The next attempt gets its own identity, so the button hands back
    # work that can actually continue and the old identity stays as history.
    identity = digest({**base, "attempt": len(attempts) + 1})
    row = AgentTaskRecord(project_id=project_id, role_id=OUTLINE_RUN, request_identity=identity,
        input_hash=identity, asset_manifest_hash=identity, rulepack_id=VERSION, rulepack_hash=digest(VERSION),
        model_profile_id=profile.id, model_id=profile.model, schema_version="1.0", status="QUEUED",
        trace={"document_id": document.id, "document_sha256": document.sha256, "locked_facts": facts,
               "provider_fingerprint": fingerprint, "stage": "EXTRACT", "cursor": 0,
               "leaf_artifact_ids": [], "level": 0, "level_inputs": [], "level_outputs": [],
               "production_sections": source_sections(project_id, document), "automatic_replay": False,
               "pacing": pacing, "base_identity": base_identity})
    db.add(row)
    db.flush()
    add_audit(db, "local-user", "STORY_OUTLINE_QUEUED", "agent_task", row.id,
              {"document_sha256": document.sha256}, project_id=project_id)
    return row


#: How often one scene may be asked again after a person explicitly
#: confirmed that an unknown result may be retried.
MAX_UNKNOWN_RESENDS = 1


def unknown_resends_used(db, subtask, base_identity: str | None = None):
    """How many authorized resends this scene already spent **in this run**.

    The budget belongs to one submission attempt, not to the script forever.
    Counting it against every historical task with the same content made the
    scene permanently unretryable: once the single resend was spent, cancelling
    the task and asking again produced a new submission that was born with its
    budget already exhausted, so the only way forward was to edit the script -
    even when the failure was a network timeout that says nothing about the
    text. ``base_identity`` scopes the count to the current submission, so a
    fresh, explicit submission gets its own single resend while one submission
    can never burn a series of calls.
    """
    trace = subtask.trace or {}
    identity = AgentTaskRecord.input_hash == subtask.input_hash
    if trace.get("document_id") and trace.get("scene_key"):
        identity = or_(identity, and_(
            AgentTaskRecord.trace["document_id"].as_string() == trace["document_id"],
            AgentTaskRecord.trace["scene_key"].as_string() == trace["scene_key"],
        ))
    query = select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == subtask.project_id,
        AgentTaskRecord.role_id == subtask.role_id,
        identity,
    )
    if base_identity:
        # The authorized resend records the submission it belonged to, so the
        # budget is counted per submission and never inherited by a later one.
        query = query.where(
            AgentTaskRecord.trace["reconciliation"]["base_identity"].as_string() == base_identity
        )
    return sum(
        ((other.trace or {}).get("reconciliation") or {}).get("outcome") == "USER_AUTHORIZED_NEW_REQUEST"
        for other in db.scalars(query)
    )


def authorize_unknown_resend(db, row, subtask_id: str, actor: str, evidence: str) -> dict:
    """Let one person ask one unknown scene again, on the record.

    The old request may still own an answer upstream, so this never happens
    automatically: a person confirms, the decision is audited, and the scene
    is asked exactly once more.  The old task is retired with the honest
    reason - the answer is unknown and a person decided to ask again - and it
    is never recorded as "not sent".
    """
    blocked = list((row.trace or {}).get("blocked_subtasks") or [])
    entry = next((item for item in blocked
                  if isinstance(item, dict) and item.get("task_id") == subtask_id), None)
    if entry is None:
        raise HTTPException(409, "STORY_UNKNOWN_SUBTASK_NOT_FOUND")
    sub = db.get(AgentTaskRecord, subtask_id)
    if sub is None or sub.project_id != row.project_id:
        raise HTTPException(409, "STORY_UNKNOWN_SUBTASK_NOT_FOUND")
    # One resend per scene **per submission**: a scene must not burn a series of
    # calls, but a new submission after a cancel starts with its own single
    # resend instead of inheriting a spent budget forever.
    used = unknown_resends_used(db, sub, base_identity=(row.trace or {}).get("base_identity"))
    if used >= MAX_UNKNOWN_RESENDS:
        raise HTTPException(409, "STORY_UNKNOWN_RESEND_ALREADY_USED")
    # A subcall that a person already replaced is retired as SUPERSEDED.  It
    # must stay retryable for a later submission, otherwise the first authorized
    # resend becomes the last one forever: the scene can never be asked again
    # even though the new submission carries its own budget.
    replaced_by_decision = (((sub.trace or {}).get("reconciliation") or {}).get("outcome")
                            == "USER_AUTHORIZED_NEW_REQUEST")
    retryable = (sub.status == "NEEDS_REVIEW" or scenes.is_dead_scene_task(sub)
                 or (sub.status == "SUPERSEDED" and replaced_by_decision))
    if (row.status != "NEEDS_REVIEW" or (sub.trace or {}).get("external_outcome") != "UNKNOWN"
            or not retryable):
        raise HTTPException(409, "STORY_UNKNOWN_SUBTASK_NOT_RETRYABLE")
    previous_identity = sub.request_identity
    sub.status = "SUPERSEDED"
    sub.request_identity = None
    sub.lease_owner, sub.lease_expires_at = None, None
    sub.state_version += 1
    sub.trace = {**(sub.trace or {}), "previous_request_identity": previous_identity,
                 "reconciliation": {"outcome": "USER_AUTHORIZED_NEW_REQUEST", "attempt": used + 1,
                                    "authorized_by": actor, "evidence": evidence,
                                    "base_identity": (row.trace or {}).get("base_identity"),
                                    "checked_at": utcnow().isoformat()}}
    add_audit(db, actor, "STORY_UNKNOWN_SUBTASK_RESEND_AUTHORIZED", "agent_task", sub.id,
              {"scene_key": entry.get("scene_key"), "previous_request_identity": previous_identity,
               "external_outcome": sub.trace.get("external_outcome"), "evidence": evidence,
               "new_request_allowed": True, "automatic_replay": False},
              project_id=row.project_id)
    resolved = [{**item, "status": "RETRY_AUTHORIZED",
                 "reconciliation": "USER_AUTHORIZED_NEW_REQUEST"}
                if item.get("task_id") == subtask_id else item for item in blocked]
    row.trace = {**row.trace, "blocked_subtasks": resolved}
    row.state_version += 1
    return {"subtask_id": subtask_id, "scene_key": entry.get("scene_key"),
            "previous_request_identity": previous_identity, "attempt": used + 1,
            "resend_allowed": True}


def _extract_segment_chars(gateway, profile) -> int:
    """How much source one outline extraction may read.

    The historical window (2.7k characters) came from small-context models: at
    1M tokens a 44k-character volume fits in one request, and reading it whole
    keeps the cross-chapter continuity that seventeen separate reads lose.  The
    ceiling is measured from the same approved budget the send path uses, so a
    narrower provider gets a narrower window instead of a refusal.
    """
    from shine.literary.budget import plan_call_budget
    from shine.literary.requests import compile_request

    try:
        config = gateway.config_for(profile)
        probe = compile_request(system="outline", user='{"source_text":""}',
                                schema=OutlinePart.model_json_schema())
        budget = plan_call_budget(config, probe, purpose="scene_prep")
    except Exception:  # noqa: BLE001 - fall back to the historical window
        return (MAX_SCENE_CHARS * 2) // 3
    # One Chinese character costs about one token; 0.8 leaves room for the
    # instruction, the locked facts and the JSON envelope.
    return max(MAX_SCENE_CHARS, min(200_000, int(budget.soft_input_limit * 0.8)))


def _merge(factory, gateway, project_id, document, ids, facts, pacing=None):
    from shine.materialprep.pacing import resolve_film_profile
    film_profile = resolve_film_profile(pacing)
    pacing = film_profile.id
    with factory() as db:
        profile = gateway.profile_for_role(db, "scriptwriter")
        nodes = [db.get(AgentArtifact, key) for key in ids]
        if any(n is None or n.project_id != project_id or n.sha256 != digest(n.payload_json) for n in nodes):
            return {"status": "FAILED", "error_code": "STORY_SOURCE_ARTIFACT_CHANGED"}
        context = {"parts": [{"summary": n.payload_json.get("summary"),
                    "timeline": n.payload_json.get("timeline", []),
                    "relationships": n.payload_json.get("relationships", []),
                    "characters": [{"name": r.get("name"), "description": r.get("description", "")}
                                   for r in n.payload_json.get("requirements", [])
                                   if r.get("family") == "character"]} for n in nodes],
                   "locked_facts": facts, "pacing": pacing}
        schema = OutlinePart.model_json_schema()
        system = ("Merge only these source-backed outline parts in their order. Preserve chronology, conflicts, "
                  "relationships and locked facts; report uncertainty as questions. Do not invent scenes, "
                  "dialogue, asset IDs, production completion or H3 prompts. Return the declared shallow JSON. "
                  "For every main character that really appears, write a short introduction (identity, appearance, "
                  "temperament) grounded only in the supplied part descriptions into characters[].introduction; "
                  "never invent a biography. " + film_profile.outline_instruction)
        budget = budget_report(context, schema, system, gateway.config_for(profile), purpose="outline")
        if not budget["fits"]:
            return {"status": "FAILED", "error_code": "LLM_CONTEXT_BUDGET_EXCEEDED", "budget": budget}
        fingerprint = text_consent.fingerprint(profile)
    identity = digest({"tool": OUTLINE_TOOL, "version": VERSION, "project": project_id,
                       "document": document.sha256, "inputs": ids, "context": context, "provider": fingerprint,
                       "pacing": pacing})
    with factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        old = db.scalar(select(AgentTaskRecord).where(AgentTaskRecord.request_identity == identity))
        if old:
            artifact = db.scalar(select(AgentArtifact).where(AgentArtifact.source_task_id == old.id))
            # A merge whose worker died before the request was opened owns no
            # answer: the identity is released and the merge is asked again.
            if scenes.is_dead_scene_task(old) and scenes.retire_dead_scene_task(db, old, "outline-merge"):
                old = None
            else:
                return {"status": old.status, "task_id": old.id, "artifact_id": artifact.id if artifact else None}
        task = AgentTaskRecord(project_id=project_id, role_id="scriptwriter", input_hash=identity,
            request_identity=identity, asset_manifest_hash=identity, rulepack_id=VERSION, rulepack_hash=digest(VERSION),
            model_profile_id=profile.id, model_id=profile.model, schema_version="1.0", status="RUNNING",
            trace={"tool": OUTLINE_TOOL, "document_id": document.id, "document_sha256": document.sha256,
                   "phase": "PREPARING", "external_outcome": "UNKNOWN",
                   "budget": budget, "automatic_replay": False})
        db.add(task)
        db.flush()
        task_id = task.id
    def record_progress(phase: str) -> None:
        with factory.begin() as db:
            task = db.get(AgentTaskRecord, task_id)
            if task is not None:
                task.trace = {**task.trace, "phase": phase}

    result = call_material_agent(gateway, factory, "scriptwriter", system=system, context=context, schema=schema,
        contract=OutlinePart, on_progress=record_progress,
        project_id=project_id, task_id=task_id, purpose="outline",
        before_call=text_consent.guard(project_id, document.id, document.sha256,
                                       "scriptwriter", fingerprint, gateway))
    with factory.begin() as db:
        task = db.get(AgentTaskRecord, task_id)
        if not result.ok:
            external_outcome = result.details.get("external_outcome", "UNKNOWN")
            uncertain = result.uncertain or external_outcome == "UNKNOWN"
            task.status = "NEEDS_REVIEW" if uncertain else "FAILED"
            task.error_code = result.error_code
            task.state_version += 1
            task.trace = {**task.trace, "phase": "FAILED", "external_outcome": external_outcome,
                          "response_status": result.details.get("response_status"),
                          "provider_code": result.details.get("provider_code")}
            return {"status": task.status, "task_id": task.id, "error_code": task.error_code}
        payload = OutlinePart.model_validate(result.parsed).model_dump(mode="json")
        artifact = AgentArtifact(project_id=project_id, kind="StoryOutlinePart", schema_version="1.0",
            payload_json=payload, sha256=digest(payload), producer_role="scriptwriter", source_task_id=task_id,
            input_revision_ids=ids)
        db.add(artifact)
        db.flush()
        task.status = "SUCCEEDED"
        task.trace = {**task.trace, "external_outcome": "SUCCEEDED", "output_hash": artifact.sha256}
        return {"status": "SUCCEEDED", "task_id": task_id, "artifact_id": artifact.id}


def _finish_step(factory, task_id, version, worker_id, trace, status="QUEUED", error=None, *,
                 merge_trace=False):
    """Write the outcome of a claimed unit, fenced on owner and state version.

    ``merge_trace`` keeps the facts the claim already carried (document, shot,
    requested material) and applies ``trace`` on top.  A caller that only has a
    patch must use it, or the ledger loses the identity the patch describes.
    """
    with factory.begin() as db:
        values = {"status": status, "error_code": error, "lease_owner": None,
                  "lease_expires_at": None, "state_version": version + 1}
        if merge_trace:
            row = db.get(AgentTaskRecord, task_id)
            values["trace"] = {**((row.trace or {}) if row is not None else {}), **trace}
        else:
            values["trace"] = trace
        changed = db.execute(update(AgentTaskRecord).where(
            AgentTaskRecord.id == task_id, AgentTaskRecord.state_version == version,
            AgentTaskRecord.lease_owner == worker_id, AgentTaskRecord.status == "RUNNING",
        ).values(**values)).rowcount
        return bool(changed)


#: A material subcall records ``WAITING_PROVIDER`` immediately before it opens
#: the provider request (see ``LLMGateway.complete_for_role``). Only a durable
#: earlier phase or provider transport evidence of NOT_SENT can authorize a
#: fresh request. A missing phase is not proof.
PRE_REQUEST_PHASES = ("PREPARING", "WAITING_RESOURCE", "PREPARING_PROVIDER")

#: A reconciled blocking subcall keeps blocking while its status stays one of
#: these; anything else has a decided outcome and no longer waits on a call.
UNDECIDED_BLOCK_STATUSES = ("RUNNING", "NEEDS_REVIEW", "FAILED")

#: How many provider-proven not-sent scene subcalls may be retried before a
#: person has to look at the resource failure. Each retry gets a new identity.
MAX_SUBTASK_RETRIES = 2


def reconcile_blocked_subtasks(db, row, actor="local-user"):
    """Decide what really happened to every blocking subcall, never resend it.

    Three honest outcomes per subcall:

    ``RESULT_ADOPTED``
        A persisted, non-stale artifact exists and the parent may keep it.
    ``NOT_SENT_PROVEN``
        The subcall stopped before the provider request was opened, so no
        answer exists and none was ever bought.  The row is retired as
        ``SUPERSEDED`` so the parent may ask again with its own identity.
    ``UNCONFIRMABLE``
        The request may have been sent or returned an unusable answer. The
        block stays and the original task identity is preserved.
    """
    trace = row.trace or {}
    blocked = list(trace.get("blocked_subtasks") or [])
    if not blocked:
        # Section runs persist film-agent failures under blocked_result rather
        # than blocked_subtasks.  Reconcile those durable task ids through the
        # same proof rules so a pre-request resource failure is not mistaken
        # for a provider response that may have been lost.
        rejections = (trace.get("blocked_result") or {}).get("rejections") or []
        blocked = [
            {"task_id": item["task_id"], "role": item.get("role"), "code": item.get("code")}
            for item in rejections
            if isinstance(item, dict) and isinstance(item.get("task_id"), str) and item["task_id"]
        ]
    resolved: list[dict] = []
    outcomes: list[dict] = []
    decided_outcomes = {
        "RESULT_ADOPTED", "NOT_SENT_PROVEN", "RESPONSE_RECEIVED_NO_ANSWER", "USER_AUTHORIZED_NEW_REQUEST",
    }
    for entry in blocked:
        # A block that was already decided keeps its verdict.  Reconciling a
        # second time must never turn a released block back into an
        # unconfirmable one - that is how a task became impossible to resume.
        if isinstance(entry, dict) and entry.get("reconciliation") in decided_outcomes:
            resolved.append(entry)
            outcomes.append({"subtask_id": entry.get("task_id"), "outcome": entry.get("reconciliation")})
            continue
        if not isinstance(entry, dict) or not entry.get("task_id"):
            resolved.append({**entry, "status": "NOT_SENT", "reconciliation": "NO_SUBCALL"})
            outcomes.append({"subtask_id": None, "outcome": "NO_SUBCALL"})
            continue
        subtask_id = entry["task_id"]
        sub = db.get(AgentTaskRecord, subtask_id)
        if sub is None or sub.project_id != row.project_id:
            resolved.append({**entry, "status": "NOT_SENT", "reconciliation": "SUBTASK_RECORD_MISSING"})
            outcomes.append({"subtask_id": subtask_id, "outcome": "SUBTASK_RECORD_MISSING"})
            continue
        trace = sub.trace or {}
        artifact = db.scalar(select(AgentArtifact).where(
            AgentArtifact.source_task_id == sub.id, AgentArtifact.stale.is_(False)))
        if artifact is not None and (sub.status == "SUCCEEDED" or trace.get("external_outcome") == "SUCCEEDED"):
            resolved.append({**entry, "status": "REUSED", "artifact_id": artifact.id,
                             "reconciliation": "RESULT_ADOPTED"})
            outcomes.append({"subtask_id": sub.id, "outcome": "RESULT_ADOPTED",
                             "artifact_id": artifact.id})
            continue
        phase = trace.get("phase")
        if (artifact is None and phase in PRE_REQUEST_PHASES
                and sub.status in {"RUNNING", "NEEDS_REVIEW"}
                and trace.get("external_outcome") in {None, "UNKNOWN"}):
            sub.status = "SUPERSEDED"
            sub.error_code = None
            sub.lease_owner, sub.lease_expires_at = None, None
            # The request identity was never consumed by a provider, so it must
            # not keep the unique claim: a later request for this scene has to
            # be able to take that identity again.  The old value stays in the
            # trace as history.
            previous_identity = sub.request_identity
            sub.request_identity = None
            sub.trace = {**trace, "external_outcome": "NOT_SENT",
                         "previous_request_identity": previous_identity,
                         "reconciliation": {"outcome": "NOT_SENT_PROVEN", "last_phase": phase,
                                            "checked_at": utcnow().isoformat()}}
            resolved.append({**entry, "status": "NOT_SENT", "reconciliation": "NOT_SENT_PROVEN"})
            outcomes.append({"subtask_id": sub.id, "outcome": "NOT_SENT_PROVEN", "last_phase": phase})
            continue
        # A subcall that answered and was rejected has a decided outcome: the
        # request is finished, nothing usable came back, and asking again is a
        # new request rather than a replay of an unknown one.  It is still
        # bounded, so a scene the model can never satisfy stops and waits for a
        # person instead of burning calls.
        # The provider answered and produced no usable answer: a refusal
        # (wrong key, unknown model, rate limit) or an answer that broke the
        # contract.  The request is finished, so there is no answer that a
        # second request could duplicate.  This is neither "not sent" nor
        # "unknown" - the record keeps saying exactly what happened - and the
        # retry stays bounded, so a scene the model can never satisfy stops
        # and waits for a person instead of burning calls.
        answered = (sub.status in {"FAILED", "REJECTED"}
                    and trace.get("external_outcome") == "RESPONSE_RECEIVED")
        if answered and artifact is None:
            counts = dict((row.trace or {}).get("subtask_retries") or {})
            scene_key = entry.get("scene_key") or sub.id
            used = int(counts.get(scene_key, 0))
            if used >= MAX_SUBTASK_RETRIES:
                resolved.append({**entry, "status": "REJECTED", "reconciliation": "RETRIES_EXHAUSTED"})
                outcomes.append({"subtask_id": sub.id, "outcome": "RETRIES_EXHAUSTED",
                                 "attempts": used, "error_code": sub.error_code})
                continue
            counts[scene_key] = used + 1
            previous_identity = sub.request_identity
            sub.status = "SUPERSEDED"
            sub.request_identity = None
            sub.lease_owner, sub.lease_expires_at = None, None
            sub.trace = {**trace, "previous_request_identity": previous_identity,
                         "reconciliation": {"outcome": "RESPONSE_RECEIVED_NO_ANSWER",
                                            "attempt": used + 1, "error_code": sub.error_code,
                                            "response_status": trace.get("response_status"),
                                            "checked_at": utcnow().isoformat()}}
            resolved.append({**entry, "status": "REJECTED",
                             "reconciliation": "RESPONSE_RECEIVED_NO_ANSWER"})
            outcomes.append({"subtask_id": sub.id, "outcome": "RESPONSE_RECEIVED_NO_ANSWER",
                             "attempt": used + 1, "error_code": sub.error_code,
                             "response_status": trace.get("response_status")})
            row.trace = {**row.trace, "subtask_retries": counts}
            continue
        failed = sub.status in {"FAILED", "REJECTED"} and trace.get("external_outcome") == "NOT_SENT"
        if failed and artifact is None:
            counts = dict((row.trace or {}).get("subtask_retries") or {})
            scene_key = entry.get("scene_key") or sub.id
            used = int(counts.get(scene_key, 0))
            if used >= MAX_SUBTASK_RETRIES:
                resolved.append({**entry, "reconciliation": "RETRIES_EXHAUSTED"})
                outcomes.append({"subtask_id": sub.id, "outcome": "RETRIES_EXHAUSTED",
                                 "attempts": used, "error_code": sub.error_code})
                continue
            counts[scene_key] = used + 1
            previous_identity = sub.request_identity
            sub.status = "SUPERSEDED"
            sub.request_identity = None
            sub.lease_owner, sub.lease_expires_at = None, None
            sub.trace = {**trace, "previous_request_identity": previous_identity,
                         "reconciliation": {"outcome": "NOT_SENT_PROVEN",
                                            "attempt": used + 1, "error_code": sub.error_code,
                                            "checked_at": utcnow().isoformat()}}
            resolved.append({**entry, "status": "NOT_SENT", "reconciliation": "NOT_SENT_PROVEN"})
            outcomes.append({"subtask_id": sub.id, "outcome": "NOT_SENT_PROVEN",
                             "attempt": used + 1, "error_code": sub.error_code})
            row.trace = {**row.trace, "subtask_retries": counts}
            continue
        resolved.append({**entry, "reconciliation": "UNCONFIRMABLE"})
        outcomes.append({"subtask_id": sub.id, "outcome": "UNCONFIRMABLE", "status": sub.status,
                         "last_phase": phase, "external_outcome": trace.get("external_outcome")})
    row.trace = {**row.trace, "blocked_subtasks": resolved,
                 "reconciliation": {"checked_at": utcnow().isoformat(), "outcomes": outcomes}}
    released = _release_retired_identities(db, row.project_id)
    add_audit(db, actor, "STORY_SUBTASKS_RECONCILED", "agent_task", row.id,
              {"outcomes": outcomes, "identities_released": released}, project_id=row.project_id)
    return {"outcomes": outcomes,
            # The verdict must match the resume guard exactly, otherwise the
            # interface offers a button the server will refuse.
            "resumable": all(
                item.get("status") not in UNDECIDED_BLOCK_STATUSES
                and item.get("reconciliation") not in {"UNCONFIRMABLE", "RETRIES_EXHAUSTED"}
                for item in resolved
            ),
            "unconfirmable": [item for item in outcomes if item.get("outcome") == "UNCONFIRMABLE"],
            "identities_released": released}


def _release_retired_identities(db, project_id) -> list[str]:
    """A call that provably never left must not keep its unique identity claim.

    Retiring the row is not enough: the identity is what a later request for the
    same scene needs, and it is unique per project.  The original value stays in
    the trace, so the history still shows which identity was retired.
    """
    rows = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.status == "SUPERSEDED",
        AgentTaskRecord.request_identity.is_not(None),
    )).all()
    released = []
    for retired in rows:
        trace = retired.trace or {}
        outcome = (trace.get("reconciliation") or {}).get("outcome")
        if (trace.get("external_outcome") != "NOT_SENT"
                and outcome not in {"NOT_SENT_PROVEN", "RESPONSE_RECEIVED_NO_ANSWER"}):
            continue
        retired.trace = {**trace, "previous_request_identity": retired.request_identity}
        retired.request_identity = None
        released.append(retired.id)
    return released


@contextmanager
def _renew_story_claim(factory, task_id, version, worker_id, heartbeat_fn=None, interval=10):
    """Renew only this fenced claim; a pause or changed owner ends renewal."""
    stop = Event()

    def renew():
        try:
            with factory.begin() as db:
                changed = db.execute(update(AgentTaskRecord).where(
                    AgentTaskRecord.id == task_id, AgentTaskRecord.state_version == version,
                    AgentTaskRecord.lease_owner == worker_id, AgentTaskRecord.status == "RUNNING",
                ).values(lease_expires_at=utcnow() + timedelta(minutes=30))).rowcount
            if not changed:
                stop.set()
                return
            if heartbeat_fn:
                heartbeat_fn()
        except OperationalError:
            # A busy SQLite writer does not prove the claim was lost.
            logging.getLogger(__name__).warning("story_heartbeat_deferred database_busy")

    def loop():
        while not stop.wait(interval):
            renew()

    renew()
    thread = Thread(target=loop, name="shine-story-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


@contextmanager
def _pinned_story_provider(gateway, profile):
    """Run one unit on the profile the task was queued with.

    The route may have changed since the task was queued; that changes the next
    task, not this one.  Pinning here also keeps the consent fingerprint and the
    per-scene subcalls on the same identity, so a queued outline continues on
    its original model instead of stopping with STORY_PROVIDER_CHANGED (J05).
    """
    gateway.pin_role("scriptwriter", profile)
    try:
        yield
    finally:
        gateway.pin_role("scriptwriter", None)


def _pinned_profile(factory, task_id: str) -> tuple[ProviderProfile | None, str | None]:
    """The durable model snapshot of one task, if it can still be executed."""
    with factory() as db:
        task = db.get(AgentTaskRecord, task_id)
        if task is None:
            return None, None
        profile = db.get(ProviderProfile, task.model_profile_id) if task.model_profile_id else None
        snapshot = task.model_id
    return profile, snapshot


def run_pending_story_task(factory, settings, worker_id, *, gateway=None, heartbeat_fn=None):
    """One durable unit per tick; the director streamline run follows story tasks.

    The resident Worker already calls this entry every tick, so the streamline
    storyboard run is dispatched here instead of touching the pinned worker.
    """
    if _run_pending_story_unit(factory, settings, worker_id, gateway=gateway,
                               heartbeat_fn=heartbeat_fn):
        return True
    from shine.director.streamline import run_pending_director_storyboard

    if run_pending_director_storyboard(factory, settings, worker_id,
                                       gateway=gateway, heartbeat_fn=heartbeat_fn):
        return True
    # A person's requested material has its own one-shot rewrite queue.  It runs
    # after the storyboard chain so a whole-episode run is never interleaved with
    # a single-shot edit, and it is bounded to one shot per tick.
    from shine.director.shot_revision import run_pending_shot_revision

    return run_pending_shot_revision(factory, settings, worker_id, gateway=gateway)


def _run_pending_story_unit(factory, settings, worker_id, *, gateway=None, heartbeat_fn=None):
    """One durable unit per tick, with no database writer held over a model call."""
    gateway = gateway or LLMGateway(SecretStore(settings.secret_store_dir or settings.data_dir / "secrets"))
    now = utcnow()
    with factory.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        row = db.scalar(select(AgentTaskRecord).where(
            AgentTaskRecord.role_id.in_([OUTLINE_RUN, SECTION_RUN]),
            or_(AgentTaskRecord.status == "QUEUED",
                (AgentTaskRecord.status == "RUNNING") & (
                    AgentTaskRecord.lease_expires_at.is_(None)
                    | (AgentTaskRecord.lease_expires_at <= now)
                )),
        ).order_by(AgentTaskRecord.created_at).limit(1))
        if row is None:
            return False
        row.status = "RUNNING"
        row.lease_owner = worker_id
        # A unit is renewed every few seconds while the model call runs, so the
        # lease only has to survive a lost worker.  Thirty minutes left a person
        # watching a stalled outline with no visible progress; two minutes
        # makes the task recoverable while the renewal still protects a running
        # unit (a lost owner is fenced out by the state version).
        row.lease_expires_at = now + timedelta(seconds=STORY_CLAIM_SECONDS)
        row.state_version += 1
        task_id, version, project_id, role = row.id, row.state_version, row.project_id, row.role_id
        state = dict(row.trace)
        document = db.get(ProjectDocument, state["document_id"])
    if role == SECTION_RUN:
        # A section run is driven by the crew's per-role routing; it has no
        # single pinned profile of its own (its marker is not a provider id).
        pinned, pinned_model = None, None
    else:
        pinned, pinned_model = _pinned_profile(factory, task_id)
        if (pinned is None or not pinned.enabled or not pinned.model.strip()
                or (pinned_model and pinned.model != pinned_model)):
            # The task keeps its durable identity and its completed units; only
            # the model snapshot is unusable.  Name it instead of switching.
            _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW",
                         "STORY_PROVIDER_PIN_INVALID")
            return True
    with _pinned_story_provider(gateway, pinned), _renew_story_claim(
            factory, task_id, version, worker_id, heartbeat_fn):
        if document is None or document.project_id != project_id or document.sha256 != state["document_sha256"]:
            _finish_step(factory, task_id, version, worker_id, state, "FAILED", "STORY_DOCUMENT_CHANGED")
            return True
        try:
            if role == SECTION_RUN:
                return _run_section(factory, settings, gateway, task_id, version, worker_id,
                                     project_id, document, state)
            profile = pinned
            if profile is None or text_consent.fingerprint(profile) != state["provider_fingerprint"]:
                # The pinned profile itself was edited (endpoint, key reference
                # or options): the queued request no longer describes the same
                # provider, so it stops by name rather than silently switching.
                raise HTTPException(409, "STORY_PROVIDER_CHANGED")
            segment_chars = _extract_segment_chars(gateway, profile)
            source = segment_document(document.text, max_scene_chars=segment_chars)
            # The number of source units is part of the progress the person
            # waits for; it is recorded once and reused after a restart.
            if state.get("segment_total") != len(source):
                state["segment_total"] = len(source)
            if state["stage"] == "EXTRACT" and state["cursor"] < len(source):
                current = source[state["cursor"]]
                result = scenes.prepare_scenes(gateway, factory, project_id, document,
                    locked_story_facts=state["locked_facts"], scene_keys=[current.key],
                    segment_chars=segment_chars)
                successful = {"PREPARED", "REUSED"}
                if result.get("error_code") or any(s["status"] not in successful for s in result["scenes"]):
                    state["blocked_subtasks"] = result.get("scenes", [])
                    _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW",
                                 result.get("error_code") or "STORY_EXTRACTION_NEEDS_REVIEW")
                    return True
                state["leaf_artifact_ids"] = [*state["leaf_artifact_ids"],
                                               *(s["artifact_id"] for s in result["scenes"])]
                state["cursor"] += 1
            elif state["stage"] == "EXTRACT":
                state.update(stage="MERGE", cursor=0, level_inputs=state["leaf_artifact_ids"], level_outputs=[])
            elif (state["stage"] == "MERGE" and state["level"] == 0
                  and len(state["level_inputs"]) == 1 and not state["level_outputs"]):
                # A volume that was read in one pass already *is* the outline: the
                # single leaf carries every section, event and citation.  Asking a
                # model to merge one part into itself costs a full round trip per
                # volume and can only lose facts, so the leaf is published as the
                # final answer and the skip is recorded.
                state["level_outputs"] = list(state["level_inputs"])
                state["merge_skipped"] = "single_leaf"
            elif state["stage"] == "MERGE" and state["cursor"] < len(state["level_inputs"]):
                ids = state["level_inputs"][state["cursor"]:state["cursor"] + 3]
                merged = _merge(factory, gateway, project_id, document, ids, state["locked_facts"],
                                state.get("pacing"))
                if merged["status"] != "SUCCEEDED":
                    state["blocked_subtasks"] = [merged]
                    _finish_step(factory, task_id, version, worker_id, state,
                                 "NEEDS_REVIEW" if merged["status"] in {"RUNNING", "NEEDS_REVIEW"} else "FAILED",
                                 merged.get("error_code", "STORY_MERGE_NEEDS_REVIEW"))
                    return True
                state["level_outputs"] = [*state["level_outputs"], merged["artifact_id"]]
                state["cursor"] += len(ids)
            elif state["stage"] == "MERGE" and len(state["level_outputs"]) > 1:
                state.update(level=state["level"] + 1, cursor=0, level_inputs=state["level_outputs"], level_outputs=[])
            else:
                with factory.begin() as db:
                    # Control/version fencing also guards publication of the final artifact.
                    owner = db.get(AgentTaskRecord, task_id)
                    if owner.state_version != version or owner.lease_owner != worker_id or owner.status != "RUNNING":
                        return True
                    final = db.get(AgentArtifact, state["level_outputs"][0])
                    leaves = [db.get(AgentArtifact, key) for key in state["leaf_artifact_ids"]]
                    names = sorted({r["name"] for leaf in leaves for r in leaf.payload_json.get("requirements", [])
                                    if r.get("family") == "character"})
                    leaf_desc: dict[str, str] = {}
                    for leaf in leaves:
                        for r in leaf.payload_json.get("requirements", []):
                            if r.get("family") == "character" and r.get("description") and not leaf_desc.get(r["name"]):
                                leaf_desc[r["name"]] = r["description"]
                    merge_intro = {c.get("name"): c.get("introduction", "")
                                   for c in final.payload_json.get("characters", []) if c.get("name")}
                    from shine.materialprep.pacing import resolve_film_profile
                    film_profile = resolve_film_profile(state.get("pacing"))
                    pacing = film_profile.id
                    payload = {**final.payload_json, "document_id": document.id, "document_sha256": document.sha256,
                        "original_text_sha256": hashlib.sha256(document.text.encode()).hexdigest(),
                        "offset_unit": "unicode_codepoint",
                        "production_sections": state["production_sections"],
                        "characters": [{"name": name, "entity_id": name,
                                        "introduction": merge_intro.get(name) or leaf_desc.get(name, ""),
                                        "stable_identity": str(uuid5(NAMESPACE_URL,
                                                                     f"shine:{project_id}:character:{name}"))}
                                       for name in names],
                        "pacing": pacing, "pacing_label": film_profile.label,
                        "source_locked_facts": [{"scene_key": leaf.payload_json["scene_key"],
                                                 "locked_facts": leaf.payload_json.get("locked_facts", []),
                                                 "artifact_id": leaf.id} for leaf in leaves],
                        "locked_facts": state["locked_facts"], "leaf_artifact_ids": state["leaf_artifact_ids"],
                        "continuity_status": "PLANNING_ONLY_NO_PREVIOUS_RENDER_CLAIM"}
                    outline = AgentArtifact(project_id=project_id, kind="StoryOutline", schema_version="1.0",
                        payload_json=payload, sha256=digest(payload), producer_role="scriptwriter",
                        source_task_id=task_id, input_revision_ids=[final.id, *state["leaf_artifact_ids"]])
                    db.add(outline)
                    db.flush()
                    owner.trace = {**state, "stage": "AWAITING_OUTLINE_CONFIRMATION", "outline_artifact_id": outline.id}
                    owner.status, owner.lease_owner, owner.lease_expires_at = "SUCCEEDED", None, None
                    owner.state_version += 1
                return True
            _finish_step(factory, task_id, version, worker_id, state)
        except Exception as exc:  # keep the orchestration intent; child UNKNOWN is never replayed
            code = exc.detail if isinstance(exc, HTTPException) and isinstance(exc.detail, str) else type(exc).__name__
            _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW", str(code)[:64])
        return True


def _run_section(factory, settings, gateway, task_id, version, worker_id, project_id, document, state):
    from shine.agents.film import asset_context
    from shine.api_film import StoryboardRequest, generate_storyboard
    from shine.models import Project

    cursor = state.get("cursor", 0)
    units = state["units"]
    if cursor >= len(units):
        _finish_step(factory, task_id, version, worker_id, state,
                     "NEEDS_REVIEW" if state.get("invalidated_section_ids") else "SUCCEEDED")
        return True
    unit = units[cursor]
    if unit["production_section_id"] in state.get("invalidated_section_ids", []):
        state["cursor"] = cursor + 1
        _finish_step(factory, task_id, version, worker_id, state)
        return True
    with factory() as db:
        project = db.get(Project, project_id)
        if (project.frozen_style_version_id != state["style_version_id"]
                or digest(asset_context(db, project_id)) != state["asset_manifest_hash"]):
            raise HTTPException(409, "STORY_FROZEN_CONTRACT_CHANGED")
        outline = db.get(AgentArtifact, state["outline_artifact_id"])
        if not outline or not outline.approved_at or outline.stale or outline.sha256 != state["outline_sha256"]:
            raise HTTPException(409, "STORY_OUTLINE_NOT_CONFIRMED")
        for role in ("scriptwriter", "director", "cinematographer", "continuity_supervisor", "editor"):
            profile = gateway.profile_for_role(db, role)
            if not text_consent.allowed(db, project_id, document, role, profile):
                raise HTTPException(409, "REMOTE_AGENT_CONSENT_REQUIRED")
        result = generate_storyboard(project_id, StoryboardRequest(
            text=document.text[unit["start_offset"]:unit["end_offset"]],
            locked_story_facts=state["locked_facts"], allow_remote_text=True,
            start_role=state.get("failed_role"), resume_steps=state.get("resume_steps", {}),
            replace_interrupted_task_id=state.get("replace_interrupted_task_id"),
            production_context={"outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
                "production_section_id": unit["production_section_id"], "source_offsets": unit,
                "story_line": outline.payload_json.get("story_line", []),
                "timeline": outline.payload_json.get("timeline", []),
                "characters": outline.payload_json.get("characters", []),
                "continuity_facts": unit.get("continuity_facts", []),
                "continuity": unit.get("continuity") or {"basis": "user_supplied_unverified"},
                "previous_render_status": "PENDING_SERVER_VERIFICATION"},
            consent_document_id=document.id, consent_document_sha256=document.sha256,
        ), SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings))), db, gateway)
    # The authorization is one-shot. The Film dispatcher has its own durable
    # receipt; do not carry the parent's authorization into a later role.
    state["replace_interrupted_task_id"] = None
    if result["status"] != "PROPOSED":
        # The existing chain returns its own successful role artifacts. Resume
        # from the failed role only; unknown tasks retain the chain's guard.
        state.update(failed_role=result.get("failed_role"), resume_steps=result.get("resume_steps", {}),
                     blocked_result=result)
        _finish_step(factory, task_id, version, worker_id, state, "NEEDS_REVIEW", result["status"])
        return True
    state["results"] = [*state.get("results", []), {"unit": unit, "storyboard": result}]
    state.update(cursor=cursor + 1, failed_role=None, resume_steps={})
    _finish_step(factory, task_id, version, worker_id, state)
    return True


def _latest_section_run(db, project_id, production_section_id):
    """The newest section run that covers this section; its results are the
    current production (older runs only remain as history)."""
    rows = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id, AgentTaskRecord.role_id == SECTION_RUN)
        .order_by(AgentTaskRecord.created_at, AgentTaskRecord.id))
    return next((row for row in reversed(list(rows))
                 if any(u.get("production_section_id") == production_section_id
                        for u in row.trace.get("units", []))), None)


def _shot_state(db, project_id, shot_id, position):
    from shine.api_segments import accepted_job
    from shine.models import Asset, Job, MediaArtifact, Shot, ShotAssetBinding

    shot = db.get(Shot, shot_id)
    if shot is None or shot.project_id != project_id:
        return {"shot_id": shot_id, "position": position, "state": "SHOT_MISSING"}
    jobs = [j for j in db.scalars(select(Job).where(Job.shot_id == shot_id, Job.stale.is_(False))
            .order_by(Job.created_at, Job.id))]
    in_flight = [j.id for j in jobs
                 if j.status in {"QUEUED", "SUBMITTING", "RUNNING", "QC_PENDING", "REPAIR_PENDING", "NEEDS_REVIEW"}]
    current = jobs[-1] if jobs else None
    accepted = bool(current is not None and not in_flight and current.shot_revision == shot.revision
                    and accepted_job(db, current))
    media = db.get(MediaArtifact, current.artifact_id) if accepted else None
    row = {"shot_id": shot_id, "position": position, "name": shot.name,
           "shot_revision": shot.revision, "characters": list(shot.spec.get("characters", [])),
           "duration_s": shot.spec.get("duration_target_s"),
           "job_id": current.id if current else None,
           "state": "ACCEPTED" if accepted else ("RENDER_IN_FLIGHT" if in_flight else "NOT_ACCEPTED"),
           "artifact_id": media.id if media else None,
           "artifact_sha256": media.sha256 if media else None}
    row["assets"] = sorted({(asset.id, asset.role or "", asset.entity_id or "", asset.sha256)
                            for binding in db.scalars(select(ShotAssetBinding).where(
                                ShotAssetBinding.shot_id == shot_id))
                            if (asset := db.get(Asset, binding.asset_id)) is not None})
    return row


def _section_apply_evidence(db, project_id, production_section_id):
    """The applied shots of one section, from whichever ledger produced them.

    Three entries write storyboards now: the section runner
    (story_section_run), the four-stage per-volume draft ledger, and the
    director streamline's whole-plan run (director_storyboard_run).  All end
    in the same apply receipts, so the newer evidence wins; a section no entry
    applied stays missing instead of borrowing shots that merely exist in the
    project.
    """
    from shine.models import AppSetting

    run = _latest_section_run(db, project_id, production_section_id)
    run_shots: list[str] = []
    run_missing: list[dict] = []
    run_at = run.created_at.isoformat() if run is not None else ""
    if run is not None:
        units = [u for u in run.trace.get("units", []) if u.get("production_section_id") == production_section_id]
        results = {(r.get("unit") or {}).get("start_offset"): r for r in run.trace.get("results", [])}
        for unit in units:
            result = results.get(unit.get("start_offset"))
            camera = ((result or {}).get("storyboard") or {}).get("steps", {}).get("cinematographer") or {}
            camera_id = camera.get("artifact_id")
            receipt = db.get(AppSetting, f"film-apply:{camera_id}") if camera_id else None
            if receipt is None:
                run_missing.append({"unit_start_offset": unit.get("start_offset"), "reason": "STORYBOARD_NOT_APPLIED"})
                continue
            run_shots.extend(str(shot_id) for shot_id in receipt.value.get("shot_ids", []))
    # The director streamline's run is the third writer; it uses the same
    # unit/result shape the section runner uses, so the newest of the two
    # run-shaped ledgers wins for this section.
    from shine.director.streamline import DIRECTOR_STORYBOARD_RUN, retained_storyboard_episodes

    # A section the director run merged into a narrative neighbour (a bare
    # volume/chapter title) has no shots of its own and is satisfied by that
    # merge: it must not read as "missing" and block the episode, and it must
    # not contribute the owner's shots a second time.
    for candidate in db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == DIRECTOR_STORYBOARD_RUN,
    ).order_by(AgentTaskRecord.created_at.desc()).limit(10)).all():
        for unit in (candidate.trace or {}).get("units", []):
            if production_section_id in (unit.get("merged_section_ids") or []):
                return {"shot_ids": [], "missing": [], "run": candidate,
                        "merged_into": unit.get("production_section_id")}

    # 新任务只覆盖本次要拆的场次；存量任务误收进来的已确认集也沿用原落镜回执。
    director_runs = db.scalars(select(AgentTaskRecord).where(
        AgentTaskRecord.project_id == project_id,
        AgentTaskRecord.role_id == DIRECTOR_STORYBOARD_RUN,
    ).order_by(AgentTaskRecord.created_at.desc()).limit(10)).all()
    director_pick = None
    for candidate in director_runs:
        trace = candidate.trace or {}
        units = [u for u in trace.get("units", []) if u.get("production_section_id") == production_section_id]
        if not units:
            continue
        results = {(r.get("unit") or {}).get("start_offset"): r for r in trace.get("results", [])}
        shots: list[str] = []
        missing: list[dict] = []
        for unit in units:
            result = results.get(unit.get("start_offset"))
            applied = ((result or {}).get("apply") or {})
            shot_ids = [str(shot_id) for shot_id in applied.get("shot_ids", [])]
            if not shot_ids:
                missing.append({"unit_start_offset": unit.get("start_offset"),
                                "reason": "STORYBOARD_NOT_APPLIED"})
                continue
            shots.extend(shot_ids)
        episode_id = units[0].get("episode_id")
        if not shots and episode_id and retained_storyboard_episodes(
            db, project_id, trace.get("plan_version"), candidate.style_version_id, episode_id=episode_id,
        ):
            continue
        # This run covered the section, so its result is the current fact — even
        # when it produced zero shots (a merged title) or has not applied it yet.
        # An older run's shots for the same section are history and are never
        # borrowed back: borrowing them let a newer empty/pending section inherit
        # a previous run's whole story, duplicating it across sections (live
        # 2026-11-16). A run that never covered the section is skipped above, so
        # a partial re-run still leaves unrelated sections' history intact.
        director_pick = (candidate, shots, missing, candidate.created_at.isoformat())
        break
    if director_pick is not None and (director_pick[1] or run is None
                                      or director_pick[0].created_at > run.created_at):
        run, run_shots, run_missing, run_at = director_pick
    four_units: list[dict] = []
    for ledger in db.scalars(select(AppSetting).where(
            AppSetting.key.like(f"four-stage-storyboard-units:{project_id}:%"))).all():
        for unit in ((ledger.value or {}).get("units") or {}).values():
            if unit.get("section_id") == production_section_id:
                four_units.append(unit)
    four_units.sort(key=lambda u: (u.get("order") is None, u.get("order") or 0, u.get("chunk_index") or 1))
    four_shots: list[str] = []
    four_missing: list[dict] = []
    four_at = ""
    for unit in four_units:
        camera_id = unit.get("camera_artifact_id")
        receipt = db.get(AppSetting, f"film-apply:{camera_id}") if camera_id else None
        if receipt is None or not (receipt.value or {}).get("shot_ids"):
            four_missing.append({"unit_id": unit.get("unit_id"), "reason": "STORYBOARD_NOT_APPLIED"})
            continue
        four_shots.extend(str(shot_id) for shot_id in receipt.value.get("shot_ids", []))
        four_at = max(four_at, unit.get("updated_at") or "")
    if four_shots and (not run_shots or four_at > run_at):
        return {"shot_ids": four_shots, "missing": four_missing, "run": run}
    if run is not None:
        return {"shot_ids": run_shots, "missing": run_missing, "run": run}
    if four_units:
        return {"shot_ids": [], "missing": four_missing, "run": run}
    return {"shot_ids": [], "missing": [{"reason": "SECTION_RUN_MISSING"}], "run": run}


def section_storyboard_shot_ids(db, project_id, production_section_id):
    """The shots the newest applied storyboard of one section really created.

    Read from the section run's own results or the four-stage unit ledger,
    plus the apply receipts the storyboard apply wrote, so an episode plan
    materialises to exactly the shots the person applied for that section —
    never to shots that merely exist in the project.
    Returns ``{"shot_ids": [...], "missing": [...]}``.
    """
    evidence = _section_apply_evidence(db, project_id, production_section_id)
    return {"shot_ids": evidence["shot_ids"], "missing": evidence["missing"],
            **({"merged_into": evidence["merged_into"]} if evidence.get("merged_into") else {})}


def compute_section_continuity(db, project_id, production_section_id):
    """Derive what this section's production really ended as, from the ledger.

    A versioned end state exists only when every work unit of the section was
    storyboarded, applied and accepted under the current shot revisions; a mock
    render is never acceptance.  The payload is deterministic (no clock), so
    the same production always hashes to the same continuity identity and any
    later retake changes the hash.
    """
    evidence = _section_apply_evidence(db, project_id, production_section_id)
    if evidence["run"] is None and not evidence["shot_ids"] and all(
            item.get("reason") == "SECTION_RUN_MISSING" for item in evidence["missing"]):
        return {"schema_version": "1.0", "production_section_id": production_section_id,
                "status": "NOT_PRODUCED", "shots": [], "missing": ["SECTION_RUN_MISSING"]}
    shots, missing = [], list(evidence["missing"])
    for position, shot_id in enumerate(evidence["shot_ids"]):
        shots.append(_shot_state(db, project_id, shot_id, position))
    missing.extend({"shot_id": s["shot_id"], "reason": s["state"]} for s in shots if s["state"] != "ACCEPTED")
    verified = bool(shots) and not missing
    end_state = None
    if verified:
        last = shots[-1]
        last_seen = {}
        for shot in shots:
            for name in shot["characters"]:
                last_seen[name] = shot["shot_id"]
        assets = sorted(({"asset_id": a, "role": role, "entity_id": entity, "sha256": sha}
                         for (a, role, entity, sha) in {t for shot in shots for t in shot["assets"]}),
                        key=lambda a: a["asset_id"])
        end_state = {"last_shot_id": last["shot_id"], "last_shot_name": last["name"],
                     "last_artifact_id": last["artifact_id"], "last_artifact_sha256": last["artifact_sha256"],
                     "characters": list(last["characters"]), "characters_last_seen": last_seen,
                     "assets_used": assets}
    for shot in shots:
        shot.pop("assets", None)
    return {"schema_version": "1.0", "production_section_id": production_section_id,
            "status": "VERIFIED" if verified else "PARTIAL", "shots": shots, "missing": missing,
            "end_state": end_state}


def freeze_section_continuity(db, project_id, production_section_id):
    """Freeze a fully accepted section end state as an immutable artifact.

    Only VERIFIED states become artifacts; a partial production stays a live
    view.  A later retake derives a different payload and therefore freezes a
    new version — the previous one is never rewritten.
    """
    payload = compute_section_continuity(db, project_id, production_section_id)
    if payload["status"] != "VERIFIED":
        return None, payload
    rows = [row for row in db.scalars(select(AgentArtifact).where(
        AgentArtifact.project_id == project_id, AgentArtifact.kind == CONTINUITY_KIND))
        if row.payload_json.get("production_section_id") == production_section_id and not row.stale]
    current = digest(payload)
    if rows and max(rows, key=lambda r: r.created_at).sha256 == current:
        return max(rows, key=lambda r: r.created_at), payload
    run = _latest_section_run(db, project_id, production_section_id)
    if run is None:
        # The frozen carry-over artifact belongs to the section-run entry; the
        # four-stage ledger has no parent task to name, so it stays a live view.
        return None, payload
    artifact = AgentArtifact(project_id=project_id, kind=CONTINUITY_KIND, schema_version="1.0",
        payload_json=payload, sha256=current, producer_role="continuity_derivation",
        source_task_id=run.id, input_revision_ids=[max(rows, key=lambda r: r.created_at).id] if rows else [])
    db.add(artifact)
    db.flush()
    return artifact, payload


def prior_section_of(section, outline_sections):
    """The section whose end state this section carries over from, if any."""
    earlier = [s for s in outline_sections if s["order"] < section["order"]]
    return max(earlier, key=lambda s: s["order"]) if earlier else None


def _confirmed_outline_document(db, project_id, supplied):
    """The approved outline a context names, and the document it was read from."""
    outline = db.get(AgentArtifact, supplied.get("outline_artifact_id"))
    if (not outline or outline.project_id != project_id or outline.kind != "StoryOutline"
            or not outline.approved_at or outline.stale or outline.sha256 != supplied.get("outline_sha256")
            or outline.sha256 != digest(outline.payload_json)):
        raise ValueError("STORY_OUTLINE_NOT_CONFIRMED")
    document = db.get(ProjectDocument, outline.payload_json["document_id"])
    if document is None or document.sha256 != outline.payload_json["document_sha256"]:
        raise ValueError("STORY_SOURCE_RANGE_INVALID")
    return outline, document


def _require_current_outline(db, project_id, outline, section_ids):
    """Refuse an outline a newer confirmed one has changed for these sections."""
    from shine.models import AppSetting

    current = db.get(AppSetting, f"current-story-outline:{project_id}")
    latest = db.get(AgentArtifact, current.value.get("artifact_id")) if current else None
    if not latest or latest.id == outline.id:
        return
    latest_sections = {s["production_section_id"]: s for s in latest.payload_json["production_sections"]}
    for section_id in section_ids:
        mine = next((s for s in outline.payload_json["production_sections"]
                     if s["production_section_id"] == section_id), {})
        now = latest_sections.get(section_id)
        if (not now or now.get("source_sha256") != mine.get("source_sha256")
                or latest.payload_json["locked_facts"] != outline.payload_json["locked_facts"]):
            raise ValueError("STORY_SOURCE_SUPERSEDED")


def confirmed_plan(db, project_id, outline, supplied):
    """The episode plan a context names: confirmed by the person, built on this outline.

    The plan is looked up by the hash the run pinned, never as "the newest
    plan": landing an episode writes a new plan version, and a run keeps
    addressing the one it was queued under.

    The same content can be derived twice (a re-queued book with identical
    sections and targets), so one hash may own several rows: an untouched
    ``DRAFT`` beside the revision the person actually confirmed.  The hash
    identifies the *content*; the person's confirmation identifies the *row*.
    Answering with an arbitrary row would refuse a plan the person did confirm,
    so the confirmed row is chosen deterministically, newest revision first.
    """
    from shine.director.models import DirectorEpisodePlan

    rows = db.scalars(select(DirectorEpisodePlan).where(
        DirectorEpisodePlan.project_id == project_id,
        DirectorEpisodePlan.sha256 == supplied.get("plan_sha256"),
        DirectorEpisodePlan.status.in_({"CONFIRMED", "SUPERSEDED"}))
        .order_by(DirectorEpisodePlan.version.desc())).all()
    plan = next((row for row in rows if row.status == "CONFIRMED"), None) or (
        rows[0] if rows else None)
    payload = (plan.payload or {}) if plan is not None else {}
    if (plan is None or plan.status not in {"CONFIRMED", "SUPERSEDED"}
            or payload.get("mode") != "sections"
            or (payload.get("source") or {}).get("outline_sha256") != outline.sha256):
        raise ValueError("STORY_PLAN_NOT_CONFIRMED")
    return plan


ARCHITECTURE_KIND = "SeriesArchitecture"
DRAMA_SCENE_KIND = "DramaSceneScript"


def current_architecture(db, project_id, outline_sha256, plan_sha256):
    """The architecture an outline and plan currently have, or ``None``.

    The artifact is the only fact: it carries the hashes it was written for,
    so a run needs no pointer of its own and a retry after a crash finds the
    answer that already exists instead of buying it again.
    """
    from sqlalchemy import and_

    rows = db.scalars(select(AgentArtifact).where(and_(
        AgentArtifact.project_id == project_id, AgentArtifact.kind == ARCHITECTURE_KIND,
        AgentArtifact.stale.is_(False))).order_by(AgentArtifact.created_at.desc()))
    for row in rows:
        payload = row.payload_json or {}
        if (payload.get("outline_sha256") == outline_sha256 and payload.get("plan_sha256") == plan_sha256
                and row.sha256 == digest(payload)):
            return row
    return None


def drama_scene_for(db, project_id, *, outline_sha256, architecture_sha256, production_section_id,
                    source_offsets, style_version_id):
    """The drama scene script already written for one unit, or ``None``.

    It must still be current: not stale, written under the architecture this
    run uses, from this exact source range, and under the style version the
    project has frozen now — the narration policy a scene was written for is
    part of the frozen style.
    """
    from sqlalchemy import and_

    span = {"start_offset": source_offsets.get("start_offset"), "end_offset": source_offsets.get("end_offset")}
    merged = sorted(source_offsets.get("merged_section_ids") or [])
    rows = db.scalars(select(AgentArtifact).where(and_(
        AgentArtifact.project_id == project_id, AgentArtifact.kind == DRAMA_SCENE_KIND,
        AgentArtifact.stale.is_(False))).order_by(AgentArtifact.created_at.desc()))
    for row in rows:
        payload = row.payload_json or {}
        written = payload.get("source_offsets") or {}
        task = db.get(AgentTaskRecord, row.source_task_id)
        if (payload.get("outline_sha256") == outline_sha256
                and payload.get("architecture_sha256") == architecture_sha256
                and payload.get("production_section_id") == production_section_id
                and written.get("start_offset") == span["start_offset"]
                and written.get("end_offset") == span["end_offset"]
                and sorted(written.get("merged_section_ids") or []) == merged
                and task is not None and task.style_version_id == style_version_id
                and row.sha256 == digest(payload)):
            return row
    return None


def _verified_architecture(db, project_id, outline, supplied):
    """The architecture a context names, with the plan it ranks."""
    plan = confirmed_plan(db, project_id, outline, supplied)
    artifact = db.get(AgentArtifact, supplied.get("architecture_artifact_id"))
    payload = (artifact.payload_json or {}) if artifact is not None else {}
    if (artifact is None or artifact.project_id != project_id or artifact.kind != ARCHITECTURE_KIND
            or artifact.stale or artifact.sha256 != supplied.get("architecture_sha256")
            or artifact.sha256 != digest(payload)
            or payload.get("outline_sha256") != outline.sha256
            or payload.get("plan_sha256") != plan.sha256):
        raise ValueError("STORY_ARCHITECTURE_SUPERSEDED")
    return artifact, plan


def verified_architecture_context(db, project_id, source_text, supplied):
    """Rebuild the architect's context from confirmed facts only.

    The architect reads the whole confirmed plan, so there is no section or
    source range to check.  What is checked is that the plan is the person's
    confirmed one for this outline, and that the brief is exactly the one the
    server renders from it — a caller cannot hand the model another text.
    """
    from shine.literary.drama import architecture_brief

    outline, document = _confirmed_outline_document(db, project_id, supplied)
    plan = confirmed_plan(db, project_id, outline, supplied)
    _require_current_outline(
        db, project_id, outline,
        [section_id for episode in (plan.payload or {}).get("episodes") or []
         for section_id in episode.get("section_ids") or []])
    if source_text != architecture_brief(outline.payload_json, plan.payload, document.text):
        raise ValueError("STORY_ARCHITECTURE_BRIEF_INVALID")
    # Places an earlier architecture of this outline already registered, plus
    # confirmed locked scene masters already in the project asset library:
    # keeping their names lets the architect reuse existing scene assets when
    # a scene actually happens there instead of inventing an alias.
    registered: dict[str, dict] = {}
    for row in db.scalars(select(AgentArtifact).where(
            AgentArtifact.project_id == project_id, AgentArtifact.kind == ARCHITECTURE_KIND,
            AgentArtifact.stale.is_(False)).order_by(AgentArtifact.created_at.desc())):
        payload = row.payload_json or {}
        if payload.get("outline_sha256") == outline.sha256 and row.sha256 == digest(payload):
            for entry in payload.get("locations") or []:
                if isinstance(entry, dict) and entry.get("name"):
                    registered.setdefault(entry["name"], entry)
    from shine.models import Asset

    for asset in db.scalars(select(Asset).where(
            Asset.project_id == project_id, Asset.kind == "image", Asset.role == "scene",
            Asset.approved.is_(True), Asset.locked.is_(True)).order_by(Asset.created_at.asc())):
        provenance = asset.provenance or {}
        if provenance.get("offline_only") or provenance.get("is_mock"):
            continue
        name = (asset.entity_id or "").strip()
        if name and name not in registered:
            registered[name] = {
                "name": name,
                "description": (
                    "项目库中已存在的场景主图名称。仅当该场戏主要发生在此空间内时才复用此名称；"
                    "若关键剧情转到室外街道、雨巷等不同空间，必须另行登记新外景地点名称，"
                    "不要把室外戏硬并入室内名称。"
                ),
                "time_variants": [],
            }
    return {"outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
            "document_id": document.id, "document_sha256": document.sha256,
            "plan_sha256": plan.sha256, "plan": plan.payload,
            "registered_locations": list(registered.values())}


def verified_production_context(db, project_id, source_text, supplied, *, require_architecture=False):
    """Rebuild approved context; never trust a caller's outline or source range."""
    outline, document = _confirmed_outline_document(db, project_id, supplied)
    sections_by_id = {s["production_section_id"]: s
                      for s in outline.payload_json["production_sections"]}
    section = sections_by_id.get(supplied.get("production_section_id"))
    span = supplied.get("source_offsets") or {}
    left, right = span.get("start_offset"), span.get("end_offset")
    # A merged creation unit spans its owner section plus the title-only sections
    # it absorbed.  The valid range is the contiguous union of those sections, and
    # only a non-narrative (bare title/marker) section may be absorbed — a caller
    # cannot widen its range into another narrative section's prose.
    range_sections = [section] if section is not None else []
    for merged_id in span.get("merged_section_ids") or []:
        merged = sections_by_id.get(merged_id)
        if merged is None or is_narrative_fragment(
                document.text[merged["start_offset"]:merged["end_offset"]]):
            range_sections = []
            break
        range_sections.append(merged)
    if range_sections:
        ordered = sorted(range_sections, key=lambda s: s["start_offset"])
        contiguous = all(a["end_offset"] == b["start_offset"]
                         for a, b in zip(ordered, ordered[1:], strict=False))
        min_start = ordered[0]["start_offset"]
        max_end = ordered[-1]["end_offset"]
        covered = contiguous and sum(s["end_offset"] - s["start_offset"]
                                     for s in ordered) == max_end - min_start
    else:
        covered, min_start, max_end = False, 0, 0
    if (section is None or type(left) is not int or type(right) is not int
            or not covered or not min_start <= left < right <= max_end):
        raise ValueError("STORY_SOURCE_RANGE_INVALID")
    section_id = section["production_section_id"]
    # The drama layer (V4): a scene is adapted under the architecture that
    # ranks it, and the architecture stands on the person's confirmed plan.
    architecture = plan = None
    if supplied.get("architecture_artifact_id"):
        architecture, plan = _verified_architecture(db, project_id, outline, supplied)
    elif supplied.get("plan_sha256"):
        plan = confirmed_plan(db, project_id, outline, supplied)
    if architecture is None and require_architecture:
        raise ValueError("STORY_ARCHITECTURE_REQUIRED")
    _require_current_outline(db, project_id, outline, [section_id])
    # Creative-input selection (plan P0-A): the brief may be the raw source slice
    # OR the confirmed scene script provably adapted from that exact slice.  The
    # single lineage adjudicator decides; an unconfirmed, superseded or mismatched
    # script never widens the source range, and the raw offsets stay the immutable
    # source evidence.  A drama scene script the server itself wrote into the
    # ledger for this unit and this architecture is the third such source.
    creative_text = None
    creative_source = "raw_document"
    script_artifact_id = None
    script_sha256 = None
    if supplied.get("script_artifact_id"):
        from shine.director.pipeline import confirmed_scene_script_for_section, scene_script_creative_text

        script = confirmed_scene_script_for_section(db, project_id, document, section)
        if (script is not None and script.id == supplied.get("script_artifact_id")
                and script.sha256 == supplied.get("script_sha256")):
            creative_text = scene_script_creative_text(script, section)
            creative_source = "confirmed_scene_script"
            script_artifact_id = script.id
            script_sha256 = script.sha256
    if supplied.get("creative_source") == "drama_scene_script" and architecture is not None:
        project = db.get(Project, project_id)
        drama = drama_scene_for(
            db, project_id, outline_sha256=outline.sha256, architecture_sha256=architecture.sha256,
            production_section_id=section_id, source_offsets=span,
            style_version_id=project.frozen_style_version_id if project is not None else None)
        if (drama is not None and drama.id == supplied.get("script_artifact_id")
                and drama.sha256 == supplied.get("script_sha256")):
            creative_text = drama.payload_json["text"]
            creative_source = "drama_scene_script"
            script_artifact_id = drama.id
            script_sha256 = drama.sha256
    if (source_text.strip() != document.text[left:right].strip()
            and (creative_text is None or source_text.strip() != creative_text.strip())):
        raise ValueError("STORY_SOURCE_RANGE_INVALID")
    continuity = supplied.get("continuity") or {}
    if continuity.get("basis") == "verified_section_state":
        # The run was planned against a specific frozen end state of the prior
        # section.  If that state no longer recomputes identically (a retake
        # passed, a shot changed), the plan consumed facts that are no longer
        # true — refuse instead of silently dropping them.
        artifact = db.get(AgentArtifact, continuity.get("continuity_artifact_id"))
        live = compute_section_continuity(db, project_id, continuity.get("prior_production_section_id"))
        if (not artifact or artifact.project_id != project_id or artifact.kind != CONTINUITY_KIND
                or artifact.stale or artifact.sha256 != continuity.get("continuity_sha256")
                or artifact.sha256 != digest(artifact.payload_json)
                or live.get("status") != "VERIFIED" or digest(live) != artifact.sha256):
            raise ValueError("STORY_CONTINUITY_SUPERSEDED")
        previous_render_status, continuity_evidence = "VERIFIED_FROM_PRIOR_SECTION", {
            "basis": "verified_section_state", "continuity_artifact_id": artifact.id,
            "continuity_sha256": artifact.sha256,
            "prior_production_section_id": continuity.get("prior_production_section_id"),
            "end_state": artifact.payload_json.get("end_state")}
    else:
        # User free text remains an explicitly unverified carry-over: it may
        # guide the crew but is never evidence that a prior render happened.
        previous_render_status, continuity_evidence = "NOT_CLAIMED", {"basis": "user_supplied_unverified"}
    outline_characters = outline.payload_json.get("characters", [])
    character_tokens = [
        {
            "token": f"{{{{C{idx}}}}}",
            "character": str(ch.get("entity_id") or ch.get("name") or "").strip(),
        }
        for idx, ch in enumerate(outline_characters, start=1)
        if isinstance(ch, dict) and str(ch.get("entity_id") or ch.get("name") or "").strip()
    ]
    from shine.materialprep.pacing import resolve_film_profile

    context = {"outline_artifact_id": outline.id, "outline_sha256": outline.sha256,
               "document_id": document.id, "document_sha256": document.sha256,
               "production_section_id": section_id, "source_offsets": span,
               # The one fact every later stage reads: the film profile the
               # confirmed outline was written for.  Nothing downstream keeps a
               # second copy of it.
               "film_profile": resolve_film_profile(outline.payload_json.get("pacing")).id,
               "story_line": outline.payload_json.get("story_line", []),
               "timeline": outline.payload_json.get("timeline", []),
               "characters": outline_characters,
               "character_tokens": character_tokens,
               "locations": outline.payload_json.get("locations", []),
               "continuity_facts": supplied.get("continuity_facts", []),
               "continuity": continuity_evidence,
               # The run's own fact: an earlier unit of this episode already landed
               # shots, so this unit's first shot may continue the last of them.
               "continuity_predecessor": bool(supplied.get("continuity_predecessor")),
               **({"creative_source": creative_source, "script_artifact_id": script_artifact_id,
                   "script_sha256": script_sha256} if script_artifact_id else {}),
               "previous_render_status": previous_render_status}
    prev_shot_id = supplied.get("previous_shot_id")
    if isinstance(prev_shot_id, str) and prev_shot_id:
        from shine.models import Shot

        prev_shot = db.get(Shot, prev_shot_id)
        if prev_shot is not None and prev_shot.project_id == project_id:
            context["previous_shot_id"] = prev_shot.id
            prev_spec = prev_shot.spec or {}
            prev_blocking = prev_spec.get("blocking")
            if isinstance(prev_blocking, dict):
                context["previous_shot_blocking"] = prev_blocking
                prev_props = sorted({
                    str(prop).strip()
                    for placement in (prev_blocking.get("placements") or [])
                    if isinstance(placement, dict)
                    for prop in (placement.get("props") or [])
                    if str(prop).strip()
                })
                if prev_props:
                    context["previous_shot_props"] = prev_props
            prev_exit = str(prev_spec.get("exit_state") or "").strip()
            if prev_exit:
                context["previous_shot_exit_state"] = prev_exit[:300]
            prev_cam = prev_spec.get("camera") if isinstance(prev_spec.get("camera"), dict) else {}
            prev_env = prev_spec.get("environment") if isinstance(prev_spec.get("environment"), dict) else {}
            prev_cam_light = str(prev_cam.get("lighting") or "").strip()
            prev_env_light = str(prev_env.get("light") or "").strip()
            combined_lighting = " | ".join(part for part in (prev_cam_light, prev_env_light) if part)
            if combined_lighting:
                context["previous_shot_lighting"] = combined_lighting[:300]
            context["previous_shot"] = {
                "id": prev_shot.id,
                "location": str(prev_spec.get("location") or prev_spec.get("location_id") or ""),
                "exit_state": prev_exit,
                "blocking": prev_blocking if isinstance(prev_blocking, dict) else {},
                "timeline": list(prev_spec.get("timeline") or []),
                "camera": {
                    "lighting": prev_cam_light,
                    "shot_size": str(prev_cam.get("shot_size") or ""),
                },
                "environment": {
                    "light": prev_env_light,
                },
                # The world that shot opened on, frozen with it: with the
                # changes in its blocking it says where it left everyone, the
                # performers it kept off-screen included.
                "world": prev_spec.get("world") if isinstance(prev_spec.get("world"), dict) else None,
            }
    if plan is not None:
        context["plan_sha256"] = plan.sha256
    if supplied.get("previous_scene_artifact_id"):
        # Carried, not trusted yet: it is read from the ledger once the
        # architecture that ranks both scenes is verified below.
        context["previous_scene_artifact_id"] = supplied["previous_scene_artifact_id"]
    if architecture is not None:
        from shine.literary.drama import episode_blueprint, scene_budgets, scene_slot

        payload = architecture.payload_json
        slot = scene_slot(payload, section_id)
        episode_id = next((str(episode.get("episode_id")) for episode in (plan.payload or {}).get("episodes") or []
                           if section_id in (episode.get("section_ids") or [])), None)
        if slot is None or episode_id is None:
            # The plan moved this section after the architecture ranked it.
            raise ValueError("STORY_ARCHITECTURE_SUPERSEDED")
        budgets = scene_budgets(payload, plan.payload)
        registered = [entry for entry in payload.get("locations") or [] if isinstance(entry, dict)]
        named = {entry.get("name") for entry in registered}
        context.update({
            "architecture_artifact_id": architecture.id, "architecture_sha256": architecture.sha256,
            "episode_id": episode_id,
            "section": {"order": section.get("order"), "title": section.get("title")},
            # The scene's share of its episode's confirmed seconds, by the weight
            # the architecture gave it: what the writer aims the scene at.
            "scene_budget_seconds": budgets.get(section_id),
            "scene_slot": {**slot, "budget_seconds": budgets.get(section_id)},
            "episode_blueprint": episode_blueprint(payload, episode_id),
            "locations": [*registered, *(entry for entry in context["locations"]
                                         if not (isinstance(entry, dict) and entry.get("name") in named))],
            "registered_locations": registered,
        })
        ep_obj = next(
            (ep for ep in (plan.payload or {}).get("episodes") or []
             if str(ep.get("episode_id")) == episode_id),
            None,
        )
        ep_sections = [str(s) for s in ((ep_obj or {}).get("section_ids") or [])]
        if section_id in ep_sections:
            idx = ep_sections.index(section_id)
            prior_shots = sum(
                len(section_storyboard_shot_ids(db, project_id, prior_sid).get("shot_ids") or [])
                for prior_sid in ep_sections[:idx]
            )
            context["episode_progress"] = {
                "episode_id": episode_id,
                "scene_index": idx + 1,
                "scene_count": len(ep_sections),
                "prior_shot_count": prior_shots,
            }
            if idx > 0:
                prev_slot = scene_slot(payload, ep_sections[idx - 1])
                expected_exit = str((prev_slot or {}).get("expected_exit_state") or "").strip()
                if expected_exit:
                    context["previous_scene_expected_exit_state"] = expected_exit
        # The scene before this one in the same episode, as its own script left
        # it: read from the ledger, and only ever inside one episode.
        previous = db.get(AgentArtifact, supplied.get("previous_scene_artifact_id")) \
            if supplied.get("previous_scene_artifact_id") else None
        written = (previous.payload_json or {}) if previous is not None else {}
        beats = [beat for beat in written.get("beats") or [] if isinstance(beat, dict)]
        if previous is not None:
            if (previous.project_id != project_id or previous.kind != DRAMA_SCENE_KIND or previous.stale
                    or previous.sha256 != digest(written)
                    or written.get("architecture_sha256") != architecture.sha256
                    or written.get("episode_id") != episode_id):
                raise ValueError("STORY_PREVIOUS_SCENE_SUPERSEDED")
            context["previous_scene"] = {
                "artifact_id": previous.id, "location": written.get("location"),
                "exit_state": written.get("exit_state") or "",
                "last_action": (beats[-1].get("visible_action") if beats else "") or ""}
    return context


def select_outline_revision(db, project_id, outline):
    """Invalidate changed source sections and their actual job dependants only."""
    from shine.models import AppSetting, Job
    from shine.services import mark_stale_descendants

    key = f"current-story-outline:{project_id}"
    pointer = db.get(AppSetting, key)
    prior = db.get(AgentArtifact, pointer.value.get("artifact_id")) if pointer else None
    changed = set()
    if prior and prior.id != outline.id:
        new_sections = {s["production_section_id"]: s for s in outline.payload_json["production_sections"]}
        facts_changed = prior.payload_json["locked_facts"] != outline.payload_json["locked_facts"]
        changed = {s["production_section_id"] for s in prior.payload_json["production_sections"]
                   if facts_changed or s["production_section_id"] not in new_sections
                   or s.get("source_sha256") != new_sections[s["production_section_id"]].get("source_sha256")}
        rows = list(db.scalars(select(AgentTaskRecord).where(AgentTaskRecord.project_id == project_id)))
        for task in rows:
            context = task.trace.get("production_context") or {}
            if context.get("production_section_id") in changed:
                artifacts = db.scalars(select(AgentArtifact).where(AgentArtifact.source_task_id == task.id))
                for artifact in artifacts:
                    artifact.stale = True
                    receipt = db.get(AppSetting, f"film-apply:{artifact.id}")
                    if receipt:
                        jobs = list(db.scalars(select(Job).where(Job.shot_id.in_(receipt.value.get("shot_ids", [])))))
                        ids = [job.id for job in jobs]
                        for job in jobs:
                            job.stale, job.failure_code = True, "STORY_SOURCE_SUPERSEDED"
                        mark_stale_descendants(db, ids, project_id=project_id)
            if task.role_id == SECTION_RUN:
                affected = sorted({u["production_section_id"] for u in task.trace.get("units", [])} & changed)
                if affected:
                    task.trace = {**task.trace, "invalidated_section_ids": affected}
                    task.state_version += 1
                    if task.status == "RUNNING":
                        task.status, task.lease_owner, task.lease_expires_at = "QUEUED", None, None
                    elif task.status == "SUCCEEDED":
                        task.status, task.error_code = "NEEDS_REVIEW", "STORY_SOURCE_SUPERSEDED"
    # A changed section also invalidates the frozen end states derived from it:
    # a dependent section must not carry over from a section that no longer
    # exists in this form.
    for artifact in db.scalars(select(AgentArtifact).where(
            AgentArtifact.project_id == project_id, AgentArtifact.kind == CONTINUITY_KIND)):
        if artifact.payload_json.get("production_section_id") in changed:
            artifact.stale = True
    if pointer:
        pointer.value = {"artifact_id": outline.id, "sha256": outline.sha256}
    else:
        db.add(AppSetting(key=key, value={"artifact_id": outline.id, "sha256": outline.sha256}))
    # A document-scoped pointer records the same revision per source document,
    # so a per-volume pipeline resolves its own outline without the
    # project-level pointer colliding across volumes.  The project-level
    # pointer stays authoritative for the existing single-document flow.
    document_id = outline.payload_json.get("document_id")
    if document_id:
        doc_key = f"current-story-outline:{project_id}:{document_id}"
        db.merge(AppSetting(key=doc_key,
                            value={"artifact_id": outline.id, "sha256": outline.sha256}))
    return sorted(changed)


def approved_outline_for(db, project_id: str, document_id: str | None = None):
    """The current approved outline of a project, or ``None``.

    A long script may only be analysed scene by scene after the durable outline
    of the whole story has been confirmed: that confirmation is what ties every
    later scene call back to an approved story. The character count alone says
    nothing about whether that happened.
    """
    query = select(AgentArtifact).where(
        AgentArtifact.project_id == project_id,
        AgentArtifact.kind == "StoryOutline",
        AgentArtifact.approved_at.is_not(None),
        AgentArtifact.stale.is_(False),
    ).order_by(AgentArtifact.created_at.desc())
    rows = list(db.scalars(query.limit(20)))
    if document_id:
        for row in rows:
            if (row.payload_json or {}).get("document_id") == document_id:
                return row
    return rows[0] if rows else None


def require_story_document(db, project_id, document_id, expected_hash=None):
    document = db.get(ProjectDocument, document_id)
    if document is None or document.project_id != project_id:
        raise HTTPException(404, "MATERIAL_DOCUMENT_NOT_FOUND")
    if expected_hash is not None and document.sha256 != expected_hash:
        raise HTTPException(409, "STORY_DOCUMENT_CHANGED")
    return document


def confirm_outline_artifact(db, project_id, row, *, expected_sha256, acknowledge_questions_sha256,
                             actor, select_as_basis=False, preserve_document_errors=False) -> dict:
    """Confirm an outline revision and, for project entry points, select its document."""
    if (row is None or row.project_id != project_id or row.kind != "StoryOutline" or row.stale
            or row.sha256 != expected_sha256 or row.sha256 != digest(row.payload_json)):
        raise HTTPException(409, "STORY_OUTLINE_CHANGED")
    try:
        document = require_story_document(
            db, project_id, row.payload_json["document_id"], row.payload_json.get("document_sha256") or "",
        )
    except HTTPException as exc:
        if preserve_document_errors:
            raise
        raise HTTPException(409, "STORY_OUTLINE_CHANGED") from exc
    questions = list(row.payload_json.get("questions") or [])
    if questions:
        expected = digest({"artifact": row.id, "questions": questions})
        if acknowledge_questions_sha256 != expected:
            raise HTTPException(409, "STORY_OUTLINE_QUESTIONS_REQUIRE_FACTS")
    was_approved = bool(row.approved_at)
    if not was_approved:
        row.approved_by, row.approved_at = actor, utcnow()
    changed = select_outline_revision(db, project_id, row)
    if select_as_basis:
        project = db.get(Project, project_id)
        if project is not None and project.current_document_id != document.id:
            project.current_document_id = document.id
    if changed or not was_approved:
        add_audit(db, actor, "STORY_OUTLINE_CONFIRMED", "agent_artifact", row.id,
                  {"sha256": row.sha256, "invalidated_section_ids": changed,
                   "questions_acknowledged": questions or None}, project_id=project_id)
    return {"artifact_id": row.id, "approved": True,
            "invalidated_section_ids": sorted(changed)}
