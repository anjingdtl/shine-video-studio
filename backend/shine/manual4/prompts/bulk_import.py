"""Manual4 Stage 3 bulk H3 prompt parsing, duration mismatch adjudication & verbatim checks."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.manual4.comfy.client import is_loopback_url
from shine.manual4.h3.spec_review import review_h3_prompt
from shine.manual4.prompts.service import build_shot_reference_manifest
from shine.manual4.storage.models import (
    M4EpisodePlan,
    M4ManualPromptRevision,
    M4Project,
    M4Shot,
    M4StoryboardRevision,
)
from shine.manual4.storyboard.parser import (
    MAX_CHUNK_CHARS,
    M4ParsedDocument,
    M4ParseError,
    chunk_storyboard_text,
    match_episode_heading,
    match_shot_heading,
    parse_m4_document,
)
from shine.platform_projects import chat_completions_url

M4_PROMPT_DURATION_TOLERANCE_S = 2.0

_BRACKET_DURATION_LEAD_RE = re.compile(
    r"^\s*[（(\[【]\s*(?:(?:时长|秒数|duration)\s*[:：]?\s*)?(\d+(?:\.\d+)?)\s*(?:s|sec|秒)\s*[)）\]】]",
    re.IGNORECASE,
)
_FIELD_DURATION_LEAD_RE = re.compile(
    r"^\s*(?:[-—|·,，]\s*)?(?:时长|秒数|duration)\s*[:：]\s*(\d+(?:\.\d+)?)\s*(?:s|sec|秒)?(?=$|[\s:：\-—|（(\[【*,，])",
    re.IGNORECASE,
)
_BARE_DURATION_LEAD_RE = re.compile(
    r"^\s*(?:[-—|·,，]\s*)?(\d+(?:\.\d+)?)\s*(?:s|sec|秒)(?=$|[\s:：\-—|（(\[【*,，])",
    re.IGNORECASE,
)
_PURE_DURATION_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*)?(?:时长|秒数|duration)(?:\*\*)?\s*[:：]\s*(\d+(?:\.\d+)?)\s*(?:s|sec|秒)?\s*$"
    r"|^\s*[（(\[【]\s*(?:(?:时长|秒数|duration)\s*[:：]?\s*)?(\d+(?:\.\d+)?)\s*(?:s|sec|秒)\s*[)）\]】]\s*$",
    re.IGNORECASE,
)


def evaluate_prompt_duration_mismatch(
    parsed_seconds: float | None,
    planned_seconds: float,
    *,
    tolerance_s: float = M4_PROMPT_DURATION_TOLERANCE_S,
) -> dict[str, Any]:
    """Single authoritative adjudicator for ±2s prompt duration mismatch."""
    planned = float(planned_seconds)
    if parsed_seconds is None:
        return {
            "status": "unlabeled",
            "delta_seconds": None,
            "blocking": False,
            "code": None,
            "message": f"提示词未标注时长，沿用预订时长 {planned:g}s。",
        }

    parsed = float(parsed_seconds)
    delta = round(parsed - planned, 2)
    abs_delta = abs(parsed - planned)
    if abs_delta <= 1e-6:
        return {
            "status": "exact",
            "delta_seconds": 0.0,
            "blocking": False,
            "code": None,
            "message": f"提示词时长 {parsed:g}s 与预订时长 {planned:g}s 一致。",
        }
    if abs_delta <= float(tolerance_s) + 1e-6:
        sign = "+" if delta > 0 else ""
        return {
            "status": "within_tolerance",
            "delta_seconds": delta,
            "blocking": False,
            "code": None,
            "message": (
                f"提示词标注 {parsed:g}s，与预订 {planned:g}s 偏差 "
                f"{sign}{delta:g}s（在 ±{tolerance_s:g}s 容差内，允许填入）。"
            ),
        }
    sign = "+" if delta > 0 else ""
    return {
        "status": "mismatch",
        "delta_seconds": delta,
        "blocking": True,
        "code": "M4_PROMPT_DURATION_MISMATCH",
        "message": (
            f"设置与提示词不符：提示词标注 {parsed:g}s 与预订时长 {planned:g}s 不符"
            f"（偏差 {sign}{delta:g}s，超过 ±{tolerance_s:g}s），请回 ① 人工分镜调整该镜时长，或手动修改本镜提示词。"
        ),
    }


def _normalize_ws(text: str) -> str:
    return " ".join((text or "").split())


def verify_prompt_verbatim(prompt_text: str, source_text: str) -> bool:
    """Verify prompt_text comes verbatim from source_text (ignoring whitespace normalization)."""
    norm_prompt = _normalize_ws(prompt_text)
    if not norm_prompt:
        return False
    norm_source = _normalize_ws(source_text)
    if norm_prompt in norm_source:
        return True
    lines = [_normalize_ws(line) for line in (prompt_text or "").splitlines() if _normalize_ws(line)]
    if not lines:
        return False
    matched_chars = 0
    cursor = 0
    for line in lines:
        pos = norm_source.find(line, cursor)
        if pos == -1:
            pos = norm_source.find(line)
        if pos != -1:
            matched_chars += len(line)
            cursor = pos + len(line)
    total_chars = sum(len(line) for line in lines)
    return total_chars > 0 and (matched_chars / total_chars) >= 0.95


def _peel_header_duration_and_tail(rest: str) -> tuple[float | None, str]:
    parsed_seconds: float | None = None
    cur = re.sub(r"^\s*\*\*", "", rest or "")

    for _ in range(3):
        cur = re.sub(r"^\s*\*\*", "", cur)
        m_br = _BRACKET_DURATION_LEAD_RE.match(cur)
        if m_br:
            if parsed_seconds is None:
                parsed_seconds = float(m_br.group(1))
            cur = cur[m_br.end() :]
            continue
        m_fd = _FIELD_DURATION_LEAD_RE.match(cur)
        if m_fd:
            if parsed_seconds is None:
                parsed_seconds = float(m_fd.group(1))
            cur = cur[m_fd.end() :]
            continue
        m_bare = _BARE_DURATION_LEAD_RE.match(cur)
        if m_bare:
            if parsed_seconds is None:
                parsed_seconds = float(m_bare.group(1))
            cur = cur[m_bare.end() :]
            continue
        break

    cur = re.sub(r"^\s*\*\*", "", cur)
    cur = re.sub(r"^\s*[:：\-—|]+\s*", "", cur)

    if parsed_seconds is None:
        m_br2 = _BRACKET_DURATION_LEAD_RE.match(cur)
        if m_br2:
            parsed_seconds = float(m_br2.group(1))
            cur = re.sub(r"^\s*[:：\-—|]+\s*", "", cur[m_br2.end() :])
        else:
            m_fd2 = _FIELD_DURATION_LEAD_RE.match(cur)
            if m_fd2:
                parsed_seconds = float(m_fd2.group(1))
                cur = re.sub(r"^\s*[:：\-—|]+\s*", "", cur[m_fd2.end() :])

    return parsed_seconds, cur.strip()


def split_prompts_deterministic(text: str) -> list[dict[str, Any]]:
    """Deterministically split a bulk prompt document by shot headers and extract header durations."""
    normalized = re.sub(r"\r\n?", "\n", text or "")
    if not normalized.strip():
        return []

    segments: list[dict[str, Any]] = []
    current_ep_no: int | None = None
    current: dict[str, Any] | None = None

    def _flush() -> None:
        nonlocal current
        if current is None:
            return
        body = "\n".join(current.pop("_lines", [])).strip()
        current["prompt_text"] = body
        if body:
            segments.append(current)
        current = None

    for raw_line in normalized.split("\n"):
        stripped = raw_line.strip()

        if shot_heading := match_shot_heading(stripped):
            _flush()
            ep_no, shot_no, details = shot_heading
            if ep_no is not None:
                current_ep_no = ep_no
            parsed_seconds, tail = _peel_header_duration_and_tail(details)
            current = {
                "shot_code_hint": f"ep{current_ep_no:02d}-s{shot_no:02d}"
                if current_ep_no is not None
                else None,
                "episode_no": current_ep_no,
                "shot_no": shot_no,
                "parsed_seconds": parsed_seconds,
                "_lines": [tail] if tail else [],
            }
            continue

        if episode_heading := match_episode_heading(stripped):
            _flush()
            current_ep_no = episode_heading[0]
            continue

        if current is None:
            continue

        if not current["_lines"] and stripped:
            m_dur_line = _PURE_DURATION_LINE_RE.match(stripped)
            if m_dur_line:
                if current["parsed_seconds"] is None:
                    val = m_dur_line.group(1) or m_dur_line.group(2)
                    if val:
                        current["parsed_seconds"] = float(val)
                continue

        if not current["_lines"] and not stripped:
            continue
        current["_lines"].append(raw_line.rstrip())

    _flush()
    return segments


def _extract_structured_json_segments(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    raw_list = parsed.get("segments") or parsed.get("prompts")
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        pt = str(item.get("prompt_text") or item.get("prompt") or item.get("text") or "").strip()
        if not pt:
            continue
        ps = item.get("parsed_seconds")
        out.append(
            {
                "shot_code_hint": str(item.get("shot_code_hint") or item.get("shot_code") or "").strip() or None,
                "episode_no": int(item["episode_no"]) if item.get("episode_no") is not None else None,
                "shot_no": int(item["shot_no"]) if item.get("shot_no") is not None else None,
                "parsed_seconds": float(ps) if ps not in (None, "") else None,
                "prompt_text": pt,
            }
        )
    return out


def _llm_split_chunk(
    chunk_text: str,
    *,
    llm_connection: dict[str, Any] | None,
    mock_responder: Any = None,
) -> list[dict[str, Any]]:
    try:
        if mock_responder is not None:
            raw = mock_responder(chunk_text)
        elif llm_connection is not None:
            raw = _request_llm_split_content(chunk_text, llm_connection)
        else:
            return []
        if isinstance(raw, str):
            start, end = raw.find("{"), raw.rfind("}")
            json_slice = raw[start : end + 1] if 0 <= start < end else raw
            raw = json.loads(json_slice)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            502,
            {
                "code": "M4_LLM_EXTRACT_FAILED",
                "message": "辅助切段模型返回了无法解析的 JSON，请重试或改用规则切段。",
            },
        ) from exc

    if isinstance(raw, dict) and isinstance(raw.get("segments"), list):
        return list(raw["segments"])
    return []


def _request_llm_split_content(chunk_text: str, llm_connection: dict[str, Any]) -> str | None:
    logger = logging.getLogger("shine.manual4.prompts")
    base_url = str(llm_connection.get("base_url") or "").rstrip("/")
    model = str(llm_connection.get("model") or "")
    api_key = llm_connection.get("api_key") or ""
    timeout_s = float(llm_connection.get("timeout_s") or 60)
    if not base_url or not model:
        return None
    endpoint = str(llm_connection.get("chat_url") or chat_completions_url(base_url))
    trust_env = not is_loopback_url(endpoint)

    system_prompt = (
        "Split the user's multi-shot H3 prompt text into ordered shot segments and return STRICT JSON only:\n"
        '{"segments":[{"shot_code_hint":"ep01-s01 or null","episode_no":1,"shot_no":1,'
        '"parsed_seconds":6.0,"prompt_text":"VERBATIM prompt text without shot header"}]}\n'
        "Rules:\n"
        "1. NEVER rewrite, translate, polish, summarize, or omit any part of the user's prompt_text. "
        "Keep every <Subject k>, <Picture k>, <d>...</d>, [cut], timestamps, and original wording verbatim.\n"
        "2. Only extract parsed_seconds if the shot explicitly states a shot duration in its header/metadata; "
        "if absent, parsed_seconds MUST be null. NEVER guess or invent durations.\n"
        "3. If episode_no or shot_no is absent, set it to null."
    )
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": chunk_text},
        ],
    }

    resp = None
    last_exc: httpx.HTTPError | None = None
    for attempt in range(2):
        try:
            resp = httpx.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=timeout_s,
                trust_env=trust_env,
            )
            if resp.status_code in {429, 502, 503} and attempt == 0:
                logger.warning(
                    "M4 bulk prompt LLM transient status=%s endpoint=%s; retrying once",
                    resp.status_code,
                    endpoint,
                )
                time.sleep(0.5)
                continue
            resp.raise_for_status()
            last_exc = None
            break
        except httpx.HTTPError as exc:
            last_exc = exc
            if isinstance(exc, httpx.TransportError) and attempt == 0:
                logger.warning(
                    "M4 bulk prompt LLM transport error=%s endpoint=%s; retrying once",
                    type(exc).__name__,
                    endpoint,
                )
                time.sleep(0.5)
                continue
            status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            detail_label = f"{type(exc).__name__} (HTTP {status_code})" if status_code else type(exc).__name__
            raise HTTPException(
                502,
                {
                    "code": "M4_LLM_EXTRACT_FAILED",
                    "message": f"辅助切段模型调用失败：{detail_label}",
                    "status_code": status_code,
                },
            ) from exc

    if last_exc is not None or resp is None:  # pragma: no cover - defensive guard
        raise HTTPException(
            502,
            {"code": "M4_LLM_EXTRACT_FAILED", "message": "辅助切段模型调用失败"},
        )
    return str(resp.json()["choices"][0]["message"]["content"] or "")


def _llm_split_text(
    text: str,
    *,
    llm_connection: dict[str, Any] | None,
    mock_responder: Any = None,
) -> list[dict[str, Any]]:
    chunks = chunk_storyboard_text(text, max_chunk_chars=MAX_CHUNK_CHARS)
    merged: list[dict[str, Any]] = []
    for ch in chunks:
        for raw_seg in _llm_split_chunk(
            ch.text,
            llm_connection=llm_connection,
            mock_responder=mock_responder,
        ):
            if not isinstance(raw_seg, dict):
                continue
            prompt_text = str(raw_seg.get("prompt_text") or "").strip()
            if not prompt_text:
                continue
            ps_raw = raw_seg.get("parsed_seconds")
            parsed_seconds: float | None = None
            if ps_raw not in (None, ""):
                try:
                    parsed_seconds = float(ps_raw)
                except (TypeError, ValueError):
                    parsed_seconds = None
            ep_raw = raw_seg.get("episode_no")
            sh_raw = raw_seg.get("shot_no")
            merged.append(
                {
                    "shot_code_hint": str(raw_seg.get("shot_code_hint") or raw_seg.get("shot_code") or "").strip()
                    or None,
                    "episode_no": int(ep_raw) if ep_raw not in (None, "") else None,
                    "shot_no": int(sh_raw) if sh_raw not in (None, "") else None,
                    "parsed_seconds": parsed_seconds,
                    "prompt_text": prompt_text,
                }
            )
    return merged


def split_prompt_document(
    parsed: M4ParsedDocument,
    *,
    use_llm: bool = False,
    force_llm: bool = False,
    llm_connection: dict[str, Any] | None = None,
    mock_responder: Any = None,
) -> tuple[list[dict[str, Any]], str]:
    """Return (segments, extractor_name) without modifying prompt text.

    extractor_name in {"structured_json", "deterministic", "llm_assisted"}.
    Each segment contains:
      index, episode_no, shot_no, shot_code, shot_code_hint, parsed_seconds,
      prompt_text, verbatim_verified
    """
    extractor = "deterministic"
    raw_segments = split_prompts_deterministic(parsed.text)
    if not raw_segments and parsed.parsed:
        raw_segments = _extract_structured_json_segments(parsed.parsed)
        if raw_segments:
            extractor = "structured_json"

    if use_llm and (force_llm or not raw_segments):
        if llm_connection is None and mock_responder is None:
            raise HTTPException(
                422,
                {"code": "M4_LLM_PROFILE_REQUIRED", "message": "启用 LLM 辅助切段时请选择一个可用模型配置。"},
            )
        llm_segments = _llm_split_text(
            parsed.text,
            llm_connection=llm_connection,
            mock_responder=mock_responder,
        )
        if llm_segments or force_llm:
            raw_segments = llm_segments
            extractor = "llm_assisted"

    segments: list[dict[str, Any]] = []
    for seg in raw_segments:
        prompt_text = str(seg.get("prompt_text") or "").strip()
        if not prompt_text:
            continue
        ep_raw = seg.get("episode_no")
        sh_raw = seg.get("shot_no")
        ep_no = int(ep_raw) if ep_raw is not None else None
        sh_no = int(sh_raw) if sh_raw is not None else None
        shot_code_hint = str(seg.get("shot_code_hint") or "").strip() or None
        shot_code = shot_code_hint
        if not shot_code and ep_no is not None and sh_no is not None:
            shot_code = f"ep{ep_no:02d}-s{sh_no:02d}"
        verbatim_ok = (
            True
            if extractor == "structured_json"
            else verify_prompt_verbatim(prompt_text, parsed.text)
        )
        segments.append(
            {
                "index": len(segments),
                "episode_no": ep_no,
                "shot_no": sh_no,
                "shot_code": shot_code,
                "shot_code_hint": shot_code_hint,
                "parsed_seconds": seg.get("parsed_seconds"),
                "prompt_text": prompt_text,
                "verbatim_verified": verbatim_ok,
            }
        )
    return segments, extractor


def parse_bulk_prompts_for_project(
    m4_db: Session,
    project: M4Project,
    *,
    filename: str,
    content: bytes,
    episode_id: str | None = None,
    use_llm: bool = False,
    force_llm: bool = False,
    llm_connection: dict[str, Any] | None = None,
    mock_responder: Any = None,
) -> dict[str, Any]:
    """Statelessly parse and match bulk H3 prompt text against confirmed storyboard shots."""
    confirmed = m4_db.scalar(
        select(M4StoryboardRevision)
        .where(M4StoryboardRevision.project_id == project.id, M4StoryboardRevision.status == "CONFIRMED")
        .order_by(M4StoryboardRevision.revision.desc())
        .limit(1)
    )
    if confirmed is None:
        raise HTTPException(
            409,
            {"code": "M4_STORYBOARD_NOT_CONFIRMED", "message": "请先确认①人工分镜计划后再批量导入提示词。"},
        )

    episodes = m4_db.scalars(
        select(M4EpisodePlan)
        .where(M4EpisodePlan.storyboard_revision_id == confirmed.id)
        .order_by(M4EpisodePlan.episode_no)
    ).all()
    if episode_id:
        episodes = [ep for ep in episodes if ep.id == episode_id]
        if not episodes:
            raise HTTPException(404, {"code": "M4_EPISODE_NOT_FOUND", "message": "未找到指定的分集。"})

    ep_no_by_id = {ep.id: int(ep.episode_no) for ep in episodes}
    ep_ids = [ep.id for ep in episodes]
    raw_shots = (
        m4_db.scalars(
            select(M4Shot)
            .where(
                M4Shot.storyboard_revision_id == confirmed.id,
                M4Shot.episode_id.in_(ep_ids),
            )
        ).all()
        if ep_ids
        else []
    )
    target_shots = sorted(
        [(ep_no_by_id[sh.episode_id], sh) for sh in raw_shots],
        key=lambda pair: (pair[0], int(pair[1].shot_no)),
    )

    try:
        parsed_doc = parse_m4_document(filename, content)
    except M4ParseError as exc:
        raise HTTPException(422, {"code": exc.code, "message": exc.message}) from exc

    segments, extractor = split_prompt_document(
        parsed_doc,
        use_llm=use_llm,
        force_llm=force_llm,
        llm_connection=llm_connection,
        mock_responder=mock_responder,
    )

    # Load active prompt status per target shot (read-only)
    target_shot_ids = [sh.id for _, sh in target_shots]
    active_status_by_shot: dict[str, str] = {}
    if target_shot_ids:
        prompt_rows = m4_db.scalars(
            select(M4ManualPromptRevision)
            .where(M4ManualPromptRevision.shot_id.in_(target_shot_ids))
            .order_by(M4ManualPromptRevision.revision.desc())
        ).all()
        grouped: dict[str, list[M4ManualPromptRevision]] = {}
        for pr in prompt_rows:
            grouped.setdefault(pr.shot_id, []).append(pr)
        for sid, revs in grouped.items():
            frozen = next((r for r in revs if r.status == "FROZEN"), None)
            draft = next((r for r in revs if r.status == "DRAFT"), None)
            invalidated = next((r for r in revs if r.status == "INVALIDATED"), None)
            active = frozen or draft or invalidated
            if active is not None:
                active_status_by_shot[sid] = active.status

    # Match segments to target shots: shot_code -> (episode_no, shot_no) -> positional
    used_shot_ids: set[str] = set()
    assignments: dict[int, tuple[M4Shot, str]] = {}
    shots_by_code = {sh.shot_code.strip().casefold(): sh for _, sh in target_shots}
    single_ep_mode = len(episodes) == 1

    for idx, seg in enumerate(segments):
        hint = str(seg.get("shot_code_hint") or "").strip().casefold()
        if hint and hint in shots_by_code:
            cand = shots_by_code[hint]
            if cand.id not in used_shot_ids:
                assignments[idx] = (cand, "shot_code")
                used_shot_ids.add(cand.id)

    for idx, seg in enumerate(segments):
        if idx in assignments:
            continue
        seg_sh_no = seg.get("shot_no")
        if seg_sh_no is None:
            continue
        seg_ep_no = seg.get("episode_no")
        matched_cand: M4Shot | None = None
        for ep_no, sh in target_shots:
            if sh.id in used_shot_ids:
                continue
            if int(sh.shot_no) != int(seg_sh_no):
                continue
            if single_ep_mode:
                if seg_ep_no is None or int(seg_ep_no) == int(ep_no):
                    matched_cand = sh
                    break
            elif seg_ep_no is not None and int(seg_ep_no) == int(ep_no):
                matched_cand = sh
                break
        if matched_cand is not None:
            assignments[idx] = (matched_cand, "shot_no")
            used_shot_ids.add(matched_cand.id)

    for idx, seg in enumerate(segments):
        if idx in assignments:
            continue
        if seg.get("shot_code_hint") is not None or seg.get("shot_no") is not None:
            continue
        next_shot = next((sh for _, sh in target_shots if sh.id not in used_shot_ids), None)
        if next_shot is not None:
            assignments[idx] = (next_shot, "positional")
            used_shot_ids.add(next_shot.id)

    preview_segments: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments):
        prompt_text = str(seg.get("prompt_text") or "").strip()
        parsed_seconds = seg.get("parsed_seconds")
        shot, match_mode = assignments.get(idx, (None, "unmatched"))
        verbatim_ok = bool(seg.get("verbatim_verified"))

        if shot is not None:
            planned_seconds: float | None = float(shot.target_seconds)
            duration_check = evaluate_prompt_duration_mismatch(parsed_seconds, planned_seconds)
            manifest = build_shot_reference_manifest(m4_db, shot)
            labels = {m["h3_label"] for m in manifest} | {
                f"<Picture {m['image_slot']}>" for m in manifest if m.get("image_slot")
            }
            h3_warnings = review_h3_prompt(
                prompt_text,
                mode="Ref2VA",
                dialogue=shot.dialogue,
                duration_s=shot.target_seconds,
                defined_labels=labels,
            )
            existing_status = active_status_by_shot.get(shot.id)
            will_overwrite = existing_status in {"DRAFT", "FROZEN", "INVALIDATED"}
        else:
            planned_seconds = None
            duration_check = None
            h3_warnings = review_h3_prompt(prompt_text, mode="Ref2VA")
            existing_status = None
            will_overwrite = False

        preview_segments.append(
            {
                "segment_index": idx,
                "matched_shot_id": shot.id if shot is not None else None,
                "matched_shot_code": shot.shot_code if shot is not None else None,
                "match_mode": match_mode,
                "planned_seconds": planned_seconds,
                "parsed_seconds": parsed_seconds,
                "duration_check": duration_check,
                "prompt_text": prompt_text,
                "existing_prompt_status": existing_status,
                "will_overwrite_existing": will_overwrite,
                "verbatim_verified": verbatim_ok,
                "h3_warnings": h3_warnings,
            }
        )

    matched_count = sum(1 for item in preview_segments if item["matched_shot_id"] is not None)
    unmatched_count = len(preview_segments) - matched_count
    mismatch_count = sum(
        1
        for item in preview_segments
        if item["duration_check"] is not None and bool(item["duration_check"]["blocking"])
    )
    missing_shot_codes = [sh.shot_code for _, sh in target_shots if sh.id not in used_shot_ids]

    return {
        "source_filename": parsed_doc.filename,
        "segments": preview_segments,
        "summary": {
            "extractor": extractor,
            "total_segments": len(preview_segments),
            "matched_count": matched_count,
            "unmatched_count": unmatched_count,
            "mismatch_count": mismatch_count,
            "missing_shot_codes": missing_shot_codes,
        },
    }
