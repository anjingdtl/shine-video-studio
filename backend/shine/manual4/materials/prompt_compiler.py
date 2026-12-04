"""Visual prompt compiler for Manual4 Stage 2 material generation.

One authoritative visual compilation step shared across single-card generation,
custom-prompt regeneration, and batch generation:
1. Harvests source document style anchors, matching entity English anchors, and
   linked shot summaries from the project's Manual4 ledger.
2. Uses the platform's configured LLM (when enabled & consented) to understand
   Chinese entity descriptions or custom prompts and produce clean English
   visual prose with explicit ``single`` vs ``group`` classification and
   explicit gender cues (so terms like「女真」or「骑兵」never collapse into
   generic solo female portraits).
3. Feeds the compiled result through ``compose_material_image_prompt`` so
   composition framing, film type, director style, and exclusions remain
   100% deterministic and server-owned.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.foundation.director_styles import canonical_sha256, detect_character_subject_mode
from shine.foundation.material_prompt_reparser import (
    REPARSE_VERSION,
    SYSTEM_PROMPT,
    EvidenceBoundPrompt,
    MaterialPromptEvidenceBundle,
    ReparsedMaterialPrompt,
    suggest_subject_mode,
)
from shine.manual4.storage.models import (
    M4ManualPromptRevision,
    M4MaterialRequirement,
    M4Project,
    M4Shot,
    M4SourceDocument,
    M4StoryboardRevision,
)
from shine.platform_projects import LLMError, complete_platform_llm_json

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_BACKTICK_EN_RE = re.compile(r"`([^`]{12,600})`")

_COMPILE_SYSTEM_PROMPT = """You are a senior film concept artist and visual prompt compiler for AI image generation
(Qwen-Image 2.1 and MOSS-Image + Krea 2).

Your task: turn the provided material requirement (and optional user custom prompt + script/prompt source
context) into a concise, vivid, strictly ENGLISH visual appearance description.

CRITICAL RULES - NEVER VIOLATE:
1. Return ONLY a JSON object with this exact shape:
   {"appearance_en": "<pure English>", "subject_kind": "single" | "group", "avoid_en": ["<term>", ...]}
2. `appearance_en` MUST be 100% English. Zero Chinese/CJK characters.
   Never write quality slogans (masterpiece, best quality, 8k, 4k, ultra detailed, award winning).
3. Ground every detail in the source document's global style anchor, era, armor/costume/prop details,
   and exact English character/entity anchor if present in source context.
4. EXPLICIT GENDER RULE: Historical male commanders, emperors, soldiers, guards, and cavalrymen MUST
   explicitly state `male` / `man` / `men` (e.g. `a 42-year-old male Jurchen prince-general`,
   `a group of mounted male heavy cavalrymen`). NEVER misinterpret Chinese terms like 「女真」
   (Jurchen / Manchu ancestry) as female! Only use `female` / `woman` when explicitly female.
5. SINGLE vs GROUP RULE (`subject_kind`):
   - Set `"subject_kind": "group"` for armies, cavalry, infantry, squads, regiments, formations, or
     crowds (e.g. 骑兵, 铁浮屠, 背嵬军, 宋军, 金军, 甲士群像, 士兵), describing multiple warriors.
   - Set `"subject_kind": "single"` for a single named character portrait.
6. If `user_custom_prompt` is non-empty, prioritize the user's intent while keeping historical/script
   accuracy and explicit gender & group cues from context.
7. Respect family boundaries:
   - `scene`: empty environment plate, ZERO people/figures/silhouettes.
   - `prop`: standalone object study, ZERO hands/fingers/people holding or wearing it.
   - `character`: focus on appearance, face/headgear/armor/clothing/weapons/horses(if cavalry);
     leave background unspecified so the server framing layer adds the neutral backdrop."""


def _extract_doc_context(
    m4_db: Session,
    project: M4Project,
    req: M4MaterialRequirement,
) -> dict[str, Any]:
    """Read the requirement's source and the actual linked storyboard and H3 revisions."""
    rev = m4_db.get(M4StoryboardRevision, req.storyboard_revision_id)
    doc: M4SourceDocument | None = None
    if rev and rev.source_document_id:
        doc = m4_db.get(M4SourceDocument, rev.source_document_id)
    if doc is None:
        doc = m4_db.scalar(
            select(M4SourceDocument)
            .where(M4SourceDocument.project_id == project.id)
            .order_by(M4SourceDocument.created_at.desc())
            .limit(1)
        )
    doc_text = (doc.text or "") if doc is not None else ""

    linked_shots = {}
    h3_prompts = {}
    if req.shot_ids:
        rows = m4_db.scalars(
            select(M4Shot).where(
                M4Shot.project_id == project.id,
                M4Shot.storyboard_revision_id == req.storyboard_revision_id,
                M4Shot.id.in_(req.shot_ids),
            ).order_by(M4Shot.episode_id, M4Shot.shot_no, M4Shot.id).limit(10)
        ).all()
        linked_shots = {
            f"shot:{shot.shot_code}": {
                "shot_revision": shot.revision, "summary": shot.summary[:2400], "dialogue": shot.dialogue,
                "requested_assets": shot.requested_assets, "source_span": shot.source_span,
                "blocking_anchor": shot.blocking_anchor, "target_seconds": shot.target_seconds,
                "aspect_ratio": shot.aspect_ratio, "continuity_mode": shot.continuity_mode,
            } for shot in rows
        }
        codes = {shot.id: shot.shot_code for shot in rows}
        for prompt in m4_db.scalars(select(M4ManualPromptRevision).where(
            M4ManualPromptRevision.project_id == project.id,
            M4ManualPromptRevision.shot_id.in_(codes),
        ).order_by(M4ManualPromptRevision.revision.desc())):
            if prompt.prompt_text:
                h3_prompts.setdefault(f"h3:{codes[prompt.shot_id]}", prompt.prompt_text[:3200])

    global_anchors: list[str] = []
    entity_lines: list[str] = []
    direct_english_anchor = ""

    entity_tokens = [tok for tok in (req.entity_name.strip(), req.variant_name.strip()) if tok]
    if doc_text:
        lines = doc_text.splitlines()
        in_global = False
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if any(k in stripped for k in ("全局设定", "画风锚点", "人物锚点", "统一负面提示词", "角色锚点")):
                in_global = True
            elif stripped.startswith("## 第") or stripped.startswith("# 第"):
                in_global = False
            if in_global and len("\n".join(global_anchors)) < 3200:
                global_anchors.append(stripped)
            if entity_tokens and any(tok in stripped for tok in entity_tokens):
                if len(entity_lines) < 12:
                    entity_lines.append(stripped)
                if not direct_english_anchor:
                    m = _BACKTICK_EN_RE.search(stripped)
                    if m and not _CJK_RE.search(m.group(1)):
                        direct_english_anchor = m.group(1).strip()

    return {
        "global_anchors": "\n".join(global_anchors)[:3200],
        "entity_lines": "\n".join(entity_lines)[:5000],
        "direct_english_anchor": direct_english_anchor,
        "linked_shots": linked_shots,
        "h3_prompts": h3_prompts,
        "document_sha256": doc.sha256 if doc else None,
    }


def m4_prompt_evidence(m4_db, project, req) -> tuple[MaterialPromptEvidenceBundle, str]:
    ctx = _extract_doc_context(m4_db, project, req)
    bundle = MaterialPromptEvidenceBundle(
        project={"title": project.title, "language": project.language, "document_sha256": ctx["document_sha256"]},
        world_and_era=ctx["global_anchors"],
        director_style=project.director_style_binding or {},
        family=req.family,
        requirement={"name": req.entity_name, "variant": req.variant_name, "description": req.description,
                     "entity_context": ctx["entity_lines"], "source_english_anchor": ctx["direct_english_anchor"]},
        script_excerpts={"source:entity": ctx["entity_lines"]} if ctx["entity_lines"] else {},
        storyboard_excerpts=ctx["linked_shots"], h3_prompt_excerpts=ctx["h3_prompts"],
        suggested_subject_mode=suggest_subject_mode(req.family, req.entity_name, req.description),
    )
    return bundle, canonical_sha256({"version": REPARSE_VERSION, "evidence": bundle.model_dump(mode="json")})


def reparse_m4_prompt(bundle: MaterialPromptEvidenceBundle, call) -> tuple[ReparsedMaterialPrompt, bool]:
    contract = EvidenceBoundPrompt(bundle)
    context = bundle.provider_context()
    request = {**context, "output_contract": ReparsedMaterialPrompt.model_json_schema()}
    value = call(SYSTEM_PROMPT, json.dumps(request, ensure_ascii=False))
    try:
        return contract.model_validate(value), False
    except ValidationError as exc:
        errors = [{"field": ".".join(map(str, error["loc"])), "message": error["msg"]}
                  for error in exc.errors(include_url=False)]
    request["schema_errors"] = errors
    value = call(SYSTEM_PROMPT + "\nCorrect the identified fields once and return the full JSON object.",
                 json.dumps(request, ensure_ascii=False))
    return contract.model_validate(value), True


def _clean_avoid_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:16]:
        text = str(item or "").strip().strip(",")
        if text and not _CJK_RE.search(text):
            out.append(text)
    return out


def compile_m4_material_visual_prompt(
    m4_db: Session,
    project: M4Project,
    req: M4MaterialRequirement,
    *,
    user_prompt: str = "",
    use_llm: bool = True,
    llm_connection: dict[str, Any] | None = None,
    llm_mock_responder: Any = None,
) -> dict[str, Any]:
    """Compile one M4 material requirement (+ optional user prompt) into English visual specs."""
    ctx = _extract_doc_context(m4_db, project, req)
    clean_user = (user_prompt or "").strip()
    clean_subject = (req.entity_name or "").strip()
    clean_variant = (req.variant_name or "").strip()
    clean_desc = (req.description or "").strip()

    raw_fallback_parts = [p for p in (clean_subject, clean_variant, clean_desc) if p]
    raw_fallback = clean_user or ("，".join(raw_fallback_parts) or req.family)
    det_mode: Literal["single", "group"] | None = (
        detect_character_subject_mode(
            " ".join([clean_user, clean_subject, clean_variant, clean_desc, ctx["entity_lines"]])
        )
        if req.family == "character"
        else None
    )

    if use_llm and (llm_mock_responder is not None or llm_connection is not None):
        payload = {
            "project_title": project.title,
            "project_language": project.language,
            "family": req.family,
            "entity_name": clean_subject,
            "variant_name": clean_variant,
            "requirement_description": clean_desc,
            "user_custom_prompt": clean_user,
            "source_global_anchors": ctx["global_anchors"],
            "source_entity_matches": ctx["entity_lines"],
            "linked_shots": [f"{key}: {row['summary'][:240]}" for key, row in list(ctx["linked_shots"].items())[:4]],
            "suggested_subject_kind": det_mode or "single",
        }
        user_msg = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            if llm_mock_responder is not None:
                parsed = llm_mock_responder(_COMPILE_SYSTEM_PROMPT, user_msg)
            else:
                parsed = complete_platform_llm_json(
                    llm_connection or {},
                    _COMPILE_SYSTEM_PROMPT,
                    user_msg,
                )
            appearance_en = str((parsed or {}).get("appearance_en") or "").strip()
            if appearance_en and not _CJK_RE.search(appearance_en):
                raw_kind = str((parsed or {}).get("subject_kind") or "").strip().lower()
                resolved_mode: Literal["single", "group"] | None = None
                if req.family == "character":
                    if raw_kind in {"single", "group"}:
                        resolved_mode = raw_kind  # type: ignore[assignment]
                    else:
                        resolved_mode = det_mode
                return {
                    "appearance": appearance_en,
                    "subject_mode": resolved_mode,
                    "avoid": _clean_avoid_list((parsed or {}).get("avoid_en")),
                    "compiler_mode": "llm",
                    "compiler_model": str((llm_connection or {}).get("model") or "mock-llm"),
                    "compiler_warning": None,
                }
            warning = "LLM 返回描述为空或仍含中文，已回退为源文档/原始描述。"
        except (LLMError, KeyError, TypeError, ValueError) as exc:
            warning = f"LLM 视觉编译未完成（{type(exc).__name__}: {exc}），已回退为源文档/原始描述。"
    else:
        warning = None

    if not clean_user and ctx["direct_english_anchor"]:
        fallback_mode = (
            detect_character_subject_mode(
                " ".join([clean_subject, clean_variant, clean_desc, ctx["direct_english_anchor"]])
            )
            if req.family == "character"
            else None
        )
        return {
            "appearance": ctx["direct_english_anchor"],
            "subject_mode": fallback_mode,
            "avoid": [],
            "compiler_mode": "source_anchor",
            "compiler_model": None,
            "compiler_warning": warning,
        }

    return {
        "appearance": raw_fallback,
        "subject_mode": det_mode,
        "avoid": [],
        "compiler_mode": "fallback" if warning else "raw",
        "compiler_model": None,
        "compiler_warning": warning,
    }
