"""Mirrored advisory review of a hand-written H3 prompt (from shine/h3/spec_review.py).

Every finding is advisory-only (non-blocking). Manual prompt text and
reference bindings remain authoritative.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from shine.foundation.h3_audio import find_h3_antipitfall_findings

BASE_SECTION_ORDER = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
REF_SECTION_ORDER = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
LABEL_PATTERN = re.compile(r"<(Subject|Picture|Video|Audio) (\d+)>")
NARRATOR_SPEAKER_NAMES = {"旁白", "画外音", "narrator", "voiceover", "voice-over", "vo"}

_CJK = re.compile(r"[\u3400-\u9fff]")
_QUOTED_OR_DIALOGUE = re.compile(
    r"<\s*d\s*>.*?<\s*/\s*d\s*>|\"[^\"]*\"|\u201c[^\u201d]*\u201d|「[^」]*」|『[^』]*』",
    re.I | re.S,
)
_SUBJECT_PICTURE = re.compile(r"(?m)^[ \t]*(<Subject \d+>)[^<.\r\n]*(<Picture \d+>)")
_TIMESTAMP = re.compile(r"At (\d{2}):(\d{2}\.\d{3})")
MAX_PROMPT_CHARS = 12000


def _finding(code: str, message: str, *, field: str = "prompt") -> dict[str, Any]:
    return {
        "code": code,
        "severity": "warning",
        "field": field,
        "message": message,
    }


def _is_narrator(speaker: str) -> bool:
    return (speaker or "").strip().lower() in NARRATOR_SPEAKER_NAMES


def section_order_for(mode: str = "Ref2VA") -> tuple[str, ...]:
    return REF_SECTION_ORDER if str(mode).lower() == "ref2va" else BASE_SECTION_ORDER


def split_h3_sections(prompt: str, mode: str = "Ref2VA") -> dict[str, str]:
    order = section_order_for(mode)
    text = prompt or ""
    if not text.strip():
        return {}
    pattern = re.compile(
        r"^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?(" + "|".join(order)
        + r")(?:\*\*)?[ \t]*[:：](?:\*\*)?[ \t]*(?:\r?\n)?",
        re.I | re.M,
    )
    # Preserve offsets and skip anything that looks like a header inside verbatim speech.
    structural_text = _QUOTED_OR_DIALOGUE.sub(lambda match: "\0" * len(match.group()), text)
    matches = list(pattern.finditer(structural_text))
    primary = order[3] if order is REF_SECTION_ORDER else order[0]
    if not matches:
        return {primary: text}
    sections: dict[str, str] = {}
    preamble = text[:matches[0].start()].rstrip("\r\n")
    if preamble.strip():
        sections[primary] = preamble
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        name = match.group(1).lower()
        body = text[start:end].strip("\r\n")
        if name in sections and sections[name]:
            sections[name] += "\n\n" + body
        else:
            sections[name] = body
    return sections


def evaluate_prompt_reference_alignment(
    prompt: str,
    reference_manifest: list[dict[str, Any]] | None,
    *,
    mode: str = "Ref2VA",
    defined_labels: set[str] | None = None,
    continuity_guide_slot: int | None = None,
    continuity_video_labels: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Single authoritative prompt <-> bound reference manifest alignment adjudicator.

    Pure derived projection from ``(prompt, reference_manifest)`` — never stores
    separate sync state in SQLite. Reused by ``review_h3_prompt``, Stage 3
    production state, bulk prompt import preview, and execution snapshot preview.
    """
    text = (prompt or "").strip()
    manifest = list(reference_manifest or ())
    if not text:
        return {
            "status": "empty",
            "referenced_labels": [],
            "matched": [],
            "unresolved_labels": [],
            "slot_mismatches": [],
            "unreferenced_bindings": [],
        }

    descriptive = _QUOTED_OR_DIALOGUE.sub("", text)
    referenced_labels = list(dict.fromkeys(m.group(0) for m in LABEL_PATTERN.finditer(descriptive)))

    if reference_manifest is None:
        if defined_labels is None:
            return {
                "status": "aligned",
                "referenced_labels": referenced_labels,
                "matched": [],
                "unresolved_labels": [],
                "slot_mismatches": [],
                "unreferenced_bindings": [],
            }
        known = set(defined_labels)
        unresolved = [lbl for lbl in referenced_labels if lbl not in known]
        return {
            "status": "mismatch" if unresolved else "aligned",
            "referenced_labels": referenced_labels,
            "matched": [{"label": lbl, "h3_label": lbl} for lbl in referenced_labels if lbl in known],
            "unresolved_labels": unresolved,
            "slot_mismatches": [],
            "unreferenced_bindings": [],
        }

    by_label: dict[str, dict[str, Any]] = {}
    by_picture_alias: dict[str, dict[str, Any]] = {}
    pictures_by_subject: dict[str, str] = {}
    for item in manifest:
        lbl = str(item.get("h3_label") or "")
        if lbl:
            by_label[lbl] = item
        soundtrack_lbl = str(item.get("audio_label") or "")
        if soundtrack_lbl:
            by_label.setdefault(soundtrack_lbl, item)
        slot = item.get("image_slot")
        if slot:
            pic_lbl = f"<Picture {slot}>"
            by_picture_alias.setdefault(pic_lbl, item)
            if lbl.startswith("<Subject "):
                pictures_by_subject[lbl] = pic_lbl

    continuity_label = f"<Picture {continuity_guide_slot}>" if continuity_guide_slot else None
    extra_video_labels = {
        str(lbl).strip() for lbl in (continuity_video_labels or ()) if str(lbl).strip()
    }

    matched: list[dict[str, Any]] = []
    unresolved_labels: list[str] = []
    referenced_asset_keys: set[tuple[str, int | None]] = set()
    for lbl in referenced_labels:
        item = by_label.get(lbl) or by_picture_alias.get(lbl)
        if item is not None:
            referenced_asset_keys.add((str(item.get("h3_label") or ""), item.get("image_slot")))
            matched.append(
                {
                    "label": lbl,
                    "h3_label": str(item.get("h3_label") or lbl),
                    "image_slot": item.get("image_slot"),
                    "asset_version_id": item.get("asset_version_id"),
                    "family": item.get("family"),
                    "entity_name": item.get("entity_name"),
                    "role_label": item.get("role_label") or item.get("entity_name") or "",
                    "use_as": item.get("use_as"),
                }
            )
        elif continuity_label and lbl == continuity_label:
            matched.append(
                {
                    "label": lbl,
                    "h3_label": continuity_label,
                    "image_slot": continuity_guide_slot,
                    "asset_version_id": None,
                    "family": "continuity",
                    "entity_name": "last_frame_continuity",
                    "role_label": "上一镜尾帧延续",
                    "use_as": "image",
                }
            )
        elif lbl in extra_video_labels:
            matched.append(
                {
                    "label": lbl,
                    "h3_label": lbl,
                    "image_slot": None,
                    "asset_version_id": None,
                    "family": "continuity",
                    "entity_name": "same_scene_cut_continuity",
                    "role_label": "同场景视觉记忆视频",
                    "use_as": "video",
                }
            )
        else:
            unresolved_labels.append(lbl)

    sections = split_h3_sections(text, mode)
    definitions = _QUOTED_OR_DIALOGUE.sub("", sections.get("subject_definitions", ""))
    slot_mismatches: list[dict[str, Any]] = []
    for subject, picture in _SUBJECT_PICTURE.findall(definitions):
        expected = pictures_by_subject.get(subject)
        if expected and picture != expected:
            slot_mismatches.append(
                {
                    "subject_label": subject,
                    "prompt_picture_label": picture,
                    "expected_picture_label": expected,
                    "message": f"{subject} 绑定到 {expected}，请核对原文中的 {picture}。",
                }
            )

    unreferenced_bindings: list[dict[str, Any]] = []
    for item in manifest:
        key = (str(item.get("h3_label") or ""), item.get("image_slot"))
        if key not in referenced_asset_keys:
            unreferenced_bindings.append(
                {
                    "h3_label": str(item.get("h3_label") or ""),
                    "image_slot": item.get("image_slot"),
                    "asset_version_id": item.get("asset_version_id"),
                    "family": item.get("family"),
                    "entity_name": item.get("entity_name"),
                    "role_label": item.get("role_label") or item.get("entity_name") or "",
                    "use_as": item.get("use_as"),
                }
            )

    if unresolved_labels or slot_mismatches:
        status = "mismatch"
    elif unreferenced_bindings:
        status = "partial"
    else:
        status = "aligned"

    return {
        "status": status,
        "referenced_labels": referenced_labels,
        "matched": matched,
        "unresolved_labels": unresolved_labels,
        "slot_mismatches": slot_mismatches,
        "unreferenced_bindings": unreferenced_bindings,
    }


def review_h3_prompt(
    prompt: str,
    *,
    mode: str = "Ref2VA",
    dialogue: Iterable[Any] = (),
    duration_s: float | None = None,
    defined_labels: set[str] | None = None,
    reference_manifest: list[dict[str, Any]] | None = None,
    continuity_guide_slot: int | None = None,
    continuity_video_labels: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    text = (prompt or "").strip()
    if not text:
        return [_finding("H3_EMPTY", "提示词为空；冻结前请填写这一镜的 H3 描述。")]

    if len(text) > MAX_PROMPT_CHARS:
        findings.append(
            _finding(
                "H3_LIMITS",
                f"提示词长度 {len(text)} 字符超过建议上限 {MAX_PROMPT_CHARS}，过长部分可能被忽略。",
            )
        )

    order = section_order_for(mode)
    sections = split_h3_sections(text, mode)
    if len(sections) <= 1 and order[0] not in sections:
        findings.append(
            _finding(
                "H3_SECTIONS",
                "未检测到完整 H3 官方 section 标题（如 subject_definitions:），仅供格式参考。",
            )
        )
    else:
        missing = [name for name in order if not str(sections.get(name) or "").strip()]
        if missing:
            findings.append(_finding("H3_SECTIONS", "缺少建议 section：" + "、".join(missing)))

    descriptive = _QUOTED_OR_DIALOGUE.sub("", text)
    if _CJK.search(descriptive):
        findings.append(
            _finding(
                "H3_ENGLISH",
                "对白/引号外出现中文描述；H3 官方建议主体与镜头描述用英文，台词保留原语种。",
            )
        )

    rows = [dict(row) for row in (dialogue or ()) if isinstance(row, dict)]
    missing_lines = [str(row.get("text") or "") for row in rows if row.get("text") and str(row["text"]) not in text]
    if missing_lines:
        findings.append(
            _finding(
                "H3_DIALOGUE",
                f"分镜中有 {len(missing_lines)} 句台词未包含在提示词内。",
                field="dialogue",
            )
        )
    if rows:
        tag_count = len(re.findall(r"</?d\s*>", text, flags=re.I))
        if tag_count != 2 * len(rows):
            findings.append(
                _finding(
                    "H3_DIALOGUE",
                    f"对白标签 <d></d> 数量（{tag_count}）与台词数（{len(rows)}）不一致。",
                    field="dialogue",
                )
            )
        if any(_is_narrator(str(row.get("speaker") or "")) for row in rows) and (
            "off-screen narrator" not in text.casefold()
        ):
            findings.append(
                _finding(
                    "H3_NARRATOR",
                    "包含旁白台词，建议注明 off-screen narrator 不入镜。",
                    field="dialogue",
                )
            )

    if duration_s is not None:
        if not 4.0 <= float(duration_s) <= 15.0:
            findings.append(_finding("H3_LIMITS", "H3 单镜时长通常为 4–15 秒。"))
        visual = re.sub(
            r"At \d{2}:\d{2}\.\d{3}, [^\n]*?\([^)]*\)(?:,\s*(?:in|with) [^\n]*?)?\s+(?:says|speaks):\s*<d>.*?</d>",
            "",
            text,
            flags=re.S,
        )
        times = [int(m) * 60 + float(s) for m, s in _TIMESTAMP.findall(visual)]
        if times:
            if times != sorted(times) or len(set(times)) != len(times):
                findings.append(_finding("H3_TIMING", "镜内时间戳未严格递增。"))
            if any(t <= 0 or t >= float(duration_s) for t in times):
                findings.append(_finding("H3_TIMING", "有时间戳超出了当前镜时长。"))

    if reference_manifest is not None or defined_labels is not None:
        alignment = evaluate_prompt_reference_alignment(
            text,
            reference_manifest,
            mode=mode,
            defined_labels=defined_labels,
            continuity_guide_slot=continuity_guide_slot,
            continuity_video_labels=continuity_video_labels,
        )
        if alignment["unresolved_labels"]:
            findings.append(
                _finding("H3_LABELS", "引用了未绑定参考标签：" + "、".join(sorted(alignment["unresolved_labels"])))
            )
        for mismatch in alignment["slot_mismatches"]:
            findings.append(
                _finding(
                    "H3_LABELS",
                    mismatch["message"],
                    field="subject_definitions",
                )
            )
        if alignment["referenced_labels"] and alignment["unreferenced_bindings"]:
            unused_desc = "、".join(
                f"{item['h3_label']}({item['role_label']})"
                for item in alignment["unreferenced_bindings"]
            )
            findings.append(
                _finding(
                    "H3_UNUSED_BINDING",
                    f"已绑定但提示词未引用的参考素材：{unused_desc}",
                    field="references",
                )
            )

    for row in find_h3_antipitfall_findings(text, sections, mode=mode):
        findings.append(_finding(row["code"], row["message"], field=row["field"]))

    return findings
