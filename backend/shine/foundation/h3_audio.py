"""Single authoritative H3 spoken-language & non-vocal audio contract.

Shared across both Manual4 and Director7 pipelines under the Three Principles
(一套事实、一个裁决、一个执行者):

* Truth / Adjudicator: ``has_authorized_h3_speech`` is the sole decision point
  determining whether an H3 render is authorized to emit vocal speech.
* Execution (Pre-submit): ``ensure_h3_execution_prompt_contract`` normalizes
  ``<d>[Language] ...</d>`` tags, injects missing timed dialogue blocks from
  structured script dialogue, anchors ``<Subject k>`` to its presentation
  ``<Picture i>`` slot, and attaches the official ``overall_soundscape`` /
  ``non_diegetic_music`` audio contract.
* Execution (Post-render): ``enforce_h3_render_audio_contract`` keeps real H3
  audio untouched on authorized spoken shots, and deterministically replaces
  unconditioned H3 vocal hallucinations with a stereo silent AAC track on
  dialogue-free renders without re-encoding video frames.  The one exception is
  a request whose frozen prompt carries the 2.9.0 diegetic soundscape contract:
  that prompt asked H3 for a full non-vocal soundscape, so its own track is the
  product and is kept.
* Truth (Foley): ``sanitize_foley_sfx_text`` is the one cleaner for a timeline
  window's ``sfx`` / ``world_reaction`` text; the compiler and the acting pass
  both read it, so no vocal cue reaches H3 through a window.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shine.h3.narrator import narrator_sentence
from shine.script_labels import is_narrator_speaker

_D_BLOCK_RE = re.compile(r"<d\s*>(.*?)</d\s*>", flags=re.IGNORECASE | re.DOTALL)
_D_TAG_PRESENT_RE = re.compile(r"<\s*d\s*>.*?<\s*/\s*d\s*>", flags=re.IGNORECASE | re.DOTALL)
_LANG_TAG_PREFIX_RE = re.compile(r"^\s*\[([^\[\]]{1,32})\]\s*(.*)$", flags=re.DOTALL)
_OUTER_QUOTES_CHARS = '"\'“”‘’「」『』《》'

_LANG_ALIASES: dict[str, str] = {
    "chinese": "Chinese",
    "mandarin": "Chinese",
    "putonghua": "Chinese",
    "中文": "Chinese",
    "汉语": "Chinese",
    "普通话": "Chinese",
    "国语": "Chinese",
    "english": "English",
    "英文": "English",
    "英语": "English",
    "japanese": "Japanese",
    "日语": "Japanese",
    "korean": "Korean",
    "韩语": "Korean",
    "cantonese": "Cantonese",
    "粤语": "Cantonese",
    "french": "French",
    "法语": "French",
    "german": "German",
    "德语": "German",
    "spanish": "Spanish",
    "西班牙语": "Spanish",
}

_SILENT_STYLE_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b180-degree\s+dialogue\s+axis\b", flags=re.IGNORECASE), "180-degree interaction axis"),
    (re.compile(r"\bdialogue\s+(?:axis|line)\b", flags=re.IGNORECASE), "eyeline axis"),
    (re.compile(r"\bdialogue\s+breaths?\b", flags=re.IGNORECASE), "silent reaction beats"),
    (
        re.compile(r"\bdialogue\s+(?:beats?|boundaries|turns?|exchanges?)\b", flags=re.IGNORECASE),
        "action and reaction beats",
    ),
    (re.compile(r"\b(?:during|for|after|between)\s+dialogue\b", flags=re.IGNORECASE), "during silent interaction"),
    (re.compile(r"\b(?:dialogue|spoken\s+lines?|vocals?)\b", flags=re.IGNORECASE), "silent reaction"),
)


def canonical_h3_language(language: str | None) -> str:
    """Return canonical ASCII English language name for MiniMax-H3 prompt contracts."""
    raw = (language or "").strip()
    if not raw:
        return "Chinese"
    mapped = _LANG_ALIASES.get(raw.casefold()) or _LANG_ALIASES.get(raw)
    if mapped:
        return mapped
    return raw if raw.isascii() else "Chinese"


def sanitize_h3_dialogue_text(text: str) -> str:
    """Clean spoken line text inside ``<d>[Language] ...</d>`` per official H3 guide.

    * Strips wrapping quotation marks that confuse TTS phonemizers.
    * Normalizes ellipses (``……`` / ``...``) into a pause comma ``，`` (official ref-en §5.4).
    * Removes stray trailing commas directly before ``</d>``.
    """
    cleaned = " ".join(str(text or "").split()).strip()
    while len(cleaned) >= 2 and cleaned[0] in _OUTER_QUOTES_CHARS and cleaned[-1] in _OUTER_QUOTES_CHARS:
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.strip(_OUTER_QUOTES_CHARS).strip()
    cleaned = re.sub(r"…+|\.{3,}", "，", cleaned)
    cleaned = re.sub(r"[，,]{2,}", "，", cleaned)
    cleaned = re.sub(r"[，,]\s*$", "", cleaned).strip()
    return cleaned


# The compiler and both advisory editors interpret the same physical <d> blocks.
# This only reads the prompt. It never reformats user text or changes subtitle rows.
@dataclass(frozen=True)
class H3Dialogue:
    speaker: str
    language: str
    parts: tuple[str, ...]
    truncated: bool = False

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def marked_part(self, index: int) -> str:
        prefix = "<scenetrans>" if index else ""
        suffix = "<scenetrans>" if index + 1 < len(self.parts) else ("<cutoff>" if self.truncated else "")
        return prefix + self.parts[index] + suffix


_QUOTED_OR_SPOKEN = re.compile(
    r'<d\s*>.*?</d\s*>|"[^"]*"|“[^”]*”|「[^」]*」|『[^』]*』', re.I | re.S,
)
_VOCAL_ID = re.compile(r"\((S\d+(?:,\s*S\d+)*)\)")
_DIALOGUE_LANGUAGE = re.compile(r"^\s*\[([^\[\]]{1,64})\][ \t]?")
_NATIVE_MARKER = re.compile(r"</?(?:scenetrans|cutoff)\s*>", re.I)
# Never eat a preceding cut's 'At ...' when the dialogue starts at that same timestamp.
_TIMED_LINE = re.compile(
    r"At \d{2}:\d{2}\.\d{3}, (?:(?!At \d{2}:|\[Shot \d+\]|<d>)[^\n])*?"
    r"\(S\d+(?:,\s*S\d+)*(?:;[^)\n]*)?\)(?:(?!At \d{2}:|\[Shot \d+\]|<d>)[^\n])*?<d>.*?</d>",
    flags=re.S | re.I,
)


def visual_h3_timeline(text: str) -> str:
    """Leave only visual timecodes, even for compound speech and off-screen delivery."""
    return _QUOTED_TEXT_RE.sub("", _D_TAG_PRESENT_RE.sub("", _TIMED_LINE.sub("", text)))


def read_h3_dialogue(text: str, *, strict: bool = False) -> list[H3Dialogue] | None:
    """Reassemble spoken lines, or return None for unpaired/inconsistent marks.

    Preserve word-boundary spaces: an English cut can be immediately before or
    after a space. Manual text need not supply a request-local speaker mapping.
    """
    # Reserved connection marks cannot float between spoken blocks. Printed
    # text in quotes is visual content, not a request to connect two voices.
    if _NATIVE_MARKER.search(_QUOTED_OR_SPOKEN.sub("", text)):
        return None
    if not strict:
        text = _QUOTED_OR_SPOKEN.sub(lambda m: m[0] if m[0].startswith("<") else "", text)
    tags = re.findall(r"</?d\s*>", text, flags=re.I)
    if not strict:
        tags = [re.sub(r"\s+", "", t.lower()) for t in tags]
    if tags != ["<d>", "</d>"] * (len(tags) // 2):
        return None
    lines: list[H3Dialogue] = []
    continuing = False
    end = 0
    for match in _D_BLOCK_RE.finditer(text):
        prefix = text[end:match.start()]
        end = match.end()
        speakers = _VOCAL_ID.findall(prefix)
        speaker = "".join(speakers[-1].split()) if speakers else ""
        body = match.group(1)
        label = _DIALOGUE_LANGUAGE.match(body)
        language = label[1] if label else ""
        if label:
            body = body[label.end():]
        if strict and not (speaker and language):
            return None
        incoming = body.startswith("<scenetrans>")
        outgoing = body.endswith("<scenetrans>")
        truncated = body.endswith("<cutoff>")
        part = body.removeprefix("<scenetrans>").removesuffix("<scenetrans>" if outgoing else "<cutoff>")
        if incoming != continuing or not part.strip() or _NATIVE_MARKER.search(part):
            return None
        if incoming:
            previous = lines.pop()
            if previous.language != language or (previous.speaker and speaker and previous.speaker != speaker):
                return None
            if strict and not re.search(r"(?m)^\[Shot \d+\]", prefix):
                return None
            lines.append(H3Dialogue(previous.speaker or speaker, language, (*previous.parts, part), truncated))
        else:
            if lines and lines[-1].truncated:
                return None
            lines.append(H3Dialogue(speaker, language, (part,), truncated))
        continuing = outgoing
    if continuing or len(tags) != 2 * sum(len(row.parts) for row in lines):
        return None
    return lines


def review_dialogue_lines(text: str, rows: list[dict[str, Any]]) -> tuple[int, int | None]:
    """Return missing logical rows and logical count for existing advisory findings."""
    lines = read_h3_dialogue(text)
    if lines is None:
        return 0, None
    available = [line.text.strip() for line in lines]
    missing = 0
    for row in rows:
        raw = str(row.get("text") or "").strip()
        if not raw:
            continue
        target = raw if raw in available else sanitize_h3_dialogue_text(raw) or raw
        if target in available:
            available.remove(target)
        else:
            missing += 1
    return missing, len(lines)


def sanitize_non_vocal_style_text(text: str) -> str:
    """Remove vocal/dialogue priming vocabulary from style instructions on silent shots."""
    out = str(text or "").strip()
    if not out:
        return ""
    for pattern, repl in _SILENT_STYLE_SUBS:
        out = pattern.sub(repl, out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


_PERFORMANCE_DIRECTIVE_RE = re.compile(
    r"\b(?:"
    r"(?:do not|does not|don['’]t|doesn['’]t|never|not yet)\s+"
    r"(?:speak(?:s|ing)?|talk(?:s|ing)?|mov(?:e|es|ing)|paus(?:e|es|ing)|"
    r"say(?:s|ing)?(?:\s+(?:anything|a word|it|the line))?)(?:\s+(?:again|yet))?"
    r"|without\s+(?:pausing|speaking|talking|saying\s+(?:anything|a word))"
    r"|(?:(?:say|speak|deliver)\s+(?:it|(?:the|this)\s+(?:(?:whole|entire)\s+)?"
    r"(?:line|sentence|dialogue))\s+)?in one breath(?!\s+of\b)"
    r")\b",
    flags=re.IGNORECASE,
)


def sanitize_positive_performance_text(text: str) -> str:
    """Drop spoken-direction phrases from visual prose while keeping physical performance."""
    cleaned = " ".join(str(text or "").split())
    cleaned, removed = _PERFORMANCE_DIRECTIVE_RE.subn("", cleaned)
    if not removed:
        return cleaned
    cleaned = re.sub(r"(?:^|\s+)\b(?:and|or|but|while)\s*(?=[,;.!?]|$)", "", cleaned, flags=re.I)
    cleaned = re.sub(r"([,;])(?:\s*[,;])+", r"\1", cleaned)
    cleaned = re.sub(r"[,;]\s*([.!?])", r"\1", cleaned)
    cleaned = re.sub(r"([.!?])\s+[.!?](?=\s|$)", r"\1", cleaned)
    cleaned = re.sub(r"\s+([,;.!?])", r"\1", cleaned)
    return " ".join(cleaned.split()).strip(" ,;:").lstrip(".!? ")


# --- H3 camera/motion positive sanitizer & antipitfall findings (compiler 2.14.0) ---

#: Replacement-style negations that specify a concrete positive alternative and
#: must never be rewritten or flagged as bare negations.
_REPLACEMENT_NEGATION_RE = re.compile(
    r"\b(?:instead\s+of|rather\s+than|replac(?:es|ing))\s+[^,.;!?\n]+",
    flags=re.IGNORECASE,
)
_MASK_PLACEHOLDER_RE = re.compile(r"\x01(\d+)\x01")

_CAMERA_POSITIVE_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(?:the\s+)?camera\s+stays\s+in\s+place\b", flags=re.IGNORECASE),
        "camera position stays locked at a single point",
    ),
    (
        re.compile(r"\bstays\s+in\s+place\b", flags=re.IGNORECASE),
        "stays locked at a single point",
    ),
    (
        re.compile(r"\b(?:the\s+)?camera\s+does\s+not\s+turn\b", flags=re.IGNORECASE),
        "camera heading stays locked in one direction",
    ),
    (
        re.compile(r"\bdoes\s+not\s+turn\b", flags=re.IGNORECASE),
        "heading stays locked in one direction",
    ),
    (
        re.compile(r"\b(?:the\s+)?camera\s+does\s+not\s+move\b", flags=re.IGNORECASE),
        "camera position stays locked at a single point",
    ),
    (
        re.compile(r"\bdoes\s+not\s+move\b", flags=re.IGNORECASE),
        "position stays locked at a single point",
    ),
    (
        re.compile(r"\bwith\s+no\s+shak(?:e|ing)\b", flags=re.IGNORECASE),
        "with smooth steady motion",
    ),
    (
        re.compile(r"\bwithout\s+shak(?:e|ing)\b", flags=re.IGNORECASE),
        "with smooth steady motion",
    ),
    (
        re.compile(r"\bno\s+shak(?:e|ing)\b", flags=re.IGNORECASE),
        "smooth steady motion",
    ),
    (
        re.compile(
            r"\b(?:the\s+)?focal\s+length\s+(?:stays\s+the\s+same|does\s+not\s+change|remains\s+unchanged)\b",
            flags=re.IGNORECASE,
        ),
        "focal length stays locked at one setting",
    ),
    (
        re.compile(r"\bfrozen\s+still\b", flags=re.IGNORECASE),
        "held completely steady",
    ),
)

_ANTIPITFALL_MARKDOWN_RE = re.compile(r"\*\*|^\s*#{1,6}\s+", flags=re.MULTILINE)
_ANTIPITFALL_CROSS_BATCH_RE = re.compile(
    r"承接上一段|承接上一镜|延续上一段|延续上一镜|接着上一段|接着上一镜|为下一段|为下一镜|如上所述|"
    r"\b(?:previous\s+shot|previous\s+clip|continuing\s+from\s+the\s+previous|"
    r"from\s+the\s+last\s+clip|for\s+the\s+next\s+clip|leave\s+room\s+for\s+the\s+next)\b",
    flags=re.IGNORECASE,
)
_ANTIPITFALL_CONSTANT_OR_BARE_NEG_RE = re.compile(
    r"\b(?:"
    r"stays\s+in\s+place|does\s+not\s+turn|does\s+not\s+move|"
    r"with\s+no\s+shak(?:e|ing)|without\s+shak(?:e|ing)|no\s+shak(?:e|ing)|"
    r"focal\s+length\s+(?:stays\s+the\s+same|does\s+not\s+change|remains\s+unchanged)|"
    r"frozen\s+still|"
    r"there\s+(?:is|are)\s+no\s+\w+|no\s+(?:pedestrians|bystanders|people|clouds|wind|one\s+in)\b|"
    r"not\s+holding\b|holds\s+nothing\b|without\s+holding\b|never\s+moves?\b"
    r")",
    flags=re.IGNORECASE,
)
_ANTIPITFALL_INTERNAL_TOKEN_RE = re.compile(
    r"(?:\bfinal\s+version\b|(?<![-\w])v\d+(?:\.\d+){0,2}\b|\bdraft\s*v?\d+\b|定稿|最终版|终版)",
    flags=re.IGNORECASE,
)
_SUBJECT_TAG_RE = re.compile(r"<Subject \d+>")
_QUOTED_TEXT_RE = re.compile(r"\"[^\"]*\"|\u201c[^\u201d]*\u201d|「[^」]*」|『[^』]*』", flags=re.S)
_OFFSCREEN_VOICE_RE = re.compile(r"\boff[ -]screen\s+(?:narrator|voice[ -]?over)\b|画外音|旁白", re.I)
_CLOSED_LIPS_RE = re.compile(
    r"\b(?:lips?|mouths?)\s+(?:(?:remain|stay|press)(?:s)?\s+|(?:is|are|pressed)\s+)?"
    r"(?:completely\s+|firmly\s+)?closed\b"
    r"|\b(?:lips?|mouths?)\s+(?:remain|stay)(?:s)?\s+(?:sealed|shut)\b|闭嘴|闭唇",
    re.I,
)
_SENTENCE_BOUNDARY_RE = re.compile(r"[!?。！？\n]+|(?<!\d)\.|\.(?!\d)")
_SOUNDSCAPE_SECTION_STRIP_RE = re.compile(
    r"(?is)\b(?:overall_soundscape|non_diegetic_music)\s*:.*$"
)


def _match_case_replacement(match: re.Match[str], replacement: str) -> str:
    matched = match.group(0)
    if matched and matched[0].isupper() and replacement and replacement[0].islower():
        return replacement[0].upper() + replacement[1:]
    return replacement


def sanitize_h3_camera_and_motion_text(text: str, *, preserve_prose: bool = False) -> str:
    """Rewrite H3 camera constant-state disclaimers & bare negations into positive prose.

    Replacement-style negations (``instead of ...``, ``rather than ...``,
    ``replaces ...``) are masked before rewriting and restored verbatim.
    """
    raw = str(text or "")
    if not raw.strip():
        return raw if preserve_prose else raw.strip()
    protected: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x01{len(protected) - 1}\x01"

    working = raw.replace("\x01", "")
    if preserve_prose:
        working = _D_TAG_PRESENT_RE.sub(_mask, working)
        working = _QUOTED_TEXT_RE.sub(_mask, working)
    working = _REPLACEMENT_NEGATION_RE.sub(_mask, working)

    def _rewrite(match: re.Match[str], replacement: str) -> str:
        if preserve_prose:
            # Manual prose may describe a still actor as well as a still camera.
            phrase = match.group().lower()
            camera_context = re.split(r"[.!?;\n]", match.string[:match.start()])[-1]
            if not ("camera" in phrase or "focal" in phrase
                    or ("shak" in phrase and re.match(r"\s*(?:the\s+)?camera\b", camera_context, re.I))):
                return match.group()
        return _match_case_replacement(match, replacement)

    for pattern, repl in _CAMERA_POSITIVE_SUBS:
        working = pattern.sub(lambda m, r=repl: _rewrite(m, r), working)
    working = _MASK_PLACEHOLDER_RE.sub(lambda m: protected[int(m.group(1))], working)
    if preserve_prose:
        return working
    working = re.sub(r"[ \t]{2,}", " ", working)
    return working.strip()


def strip_h3_markdown_formatting(text: str) -> str:
    """Strip Markdown bold markers (``**``) outside ``<d>...</d>`` dialogue spans."""
    raw = str(text or "")
    if "**" not in raw:
        return raw
    protected: list[str] = []

    def _mask_d(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x01{len(protected) - 1}\x01"

    working = _D_TAG_PRESENT_RE.sub(_mask_d, raw.replace("\x01", ""))
    working = re.sub(r"\*\*(.*?)\*\*", r"\1", working, flags=re.S)
    working = working.replace("**", "")
    return _MASK_PLACEHOLDER_RE.sub(lambda m: protected[int(m.group(1))], working)


def find_h3_antipitfall_findings(
    prompt: str,
    sections: dict[str, str] | None,
    *,
    mode: str,
) -> list[dict[str, str]]:
    """Single authoritative H3 antipitfall detector shared by spec_review and compiler tests.

    Returns advisory warning payloads (code, field, message) for:
    - ``H3_FORMATTING``: Markdown ``**`` or heading markers in prompt prose.
    - ``H3_SELF_CONTAINED``: Cross-batch lazy references (e.g. ``previous shot``, ``承接上一段``).
    - ``H3_NEGATION``: Bare negations / camera constant-state disclaimers (allowing replacement negations).
    - ``H3_SUBJECT_BACKREF``: Defined ``<Subject N>`` in ``subject_definitions`` missing from ``detailed_description``.
    - ``H3_INTERNAL_TOKEN``: Internal versioning/status tokens (``final version``, ``v2``, ``定稿``).
    - ``H3_VOICEOVER_LIPS``: Off-screen speech without a nearby closed-mouth picture cue.
    """
    findings: list[dict[str, str]] = []
    text = (prompt or "").strip()
    if not text:
        return findings

    sec = dict(sections or {})
    non_dialogue_prompt = _D_TAG_PRESENT_RE.sub("", text)

    md_hit = _ANTIPITFALL_MARKDOWN_RE.search(non_dialogue_prompt)
    if md_hit:
        findings.append({
            "code": "H3_FORMATTING",
            "field": "prompt",
            "message": (
                f"提示词包含 Markdown 装饰符号（{md_hit.group(0).strip() or '**'}），"
                "请使用纯文本句子避免干扰 H3 解析"
            ),
        })

    cross_hit = _ANTIPITFALL_CROSS_BATCH_RE.search(non_dialogue_prompt)
    if cross_hit:
        findings.append({
            "code": "H3_SELF_CONTAINED",
            "field": "prompt",
            "message": f"提示词包含跨段回指措辞（{cross_hit.group(0)}）；每个镜头提示词应自含当前起手姿态与物理状态",
        })

    visual_body = (
        str(sec.get("detailed_description") or sec.get("integrated_multimodal_description") or "").strip()
        or _SOUNDSCAPE_SECTION_STRIP_RE.sub("", text).strip()
    )
    visual_scrubbed = _QUOTED_TEXT_RE.sub("", _D_TAG_PRESENT_RE.sub("", visual_body))
    visual_without_replacements = _REPLACEMENT_NEGATION_RE.sub("", visual_scrubbed)
    neg_hit = _ANTIPITFALL_CONSTANT_OR_BARE_NEG_RE.search(visual_without_replacements)
    if neg_hit:
        findings.append({
            "code": "H3_NEGATION",
            "field": "prompt",
            "message": (
                f"画面或镜头描述含裸否定/恒定陈述（{neg_hit.group(0)}）；"
                "建议改写为正向锁定或可见状态描写（替换式否定除外）"
            ),
        })

    if str(mode or "").lower() == "ref2va":
        subj_defs = str(sec.get("subject_definitions") or "")
        detail = str(sec.get("detailed_description") or "")
        if subj_defs and detail:
            defined_subjects = list(dict.fromkeys(_SUBJECT_TAG_RE.findall(subj_defs)))
            missing_subjects = [lbl for lbl in defined_subjects if lbl not in detail]
            if missing_subjects:
                findings.append({
                    "code": "H3_SUBJECT_BACKREF",
                    "field": "detailed_description",
                    "message": (
                        "已在 subject_definitions 定义但在正文 detailed_description 漏回指的角色标签："
                        + "、".join(missing_subjects)
                    ),
                })

    token_scope = "\n".join(
        part
        for part in (
            str(sec.get("subject_definitions") or ""),
            visual_body,
        )
        if part
    ) or non_dialogue_prompt
    token_hit = _ANTIPITFALL_INTERNAL_TOKEN_RE.search(_D_TAG_PRESENT_RE.sub("", token_scope))
    if token_hit:
        findings.append({
            "code": "H3_INTERNAL_TOKEN",
            "field": "subject_definitions",
            "message": f"提示词混入内部状态或版本词（{token_hit.group(0)}），请移除避免干扰 H3 识别参考主体",
        })

    sentences = _SENTENCE_BOUNDARY_RE.split(_QUOTED_TEXT_RE.sub("", non_dialogue_prompt))
    for index, sentence in enumerate(sentences):
        if _OFFSCREEN_VOICE_RE.search(sentence) and not any(
            _CLOSED_LIPS_RE.search(neighbor) for neighbor in sentences[max(0, index - 1):index + 2]
        ):
            findings.append({
                "code": "H3_VOICEOVER_LIPS",
                "field": "prompt",
                "message": "旁白或画外音期间，建议注明画内演员保持闭嘴，例如 while keeping lips closed。",
            })
            break

    return findings


# --- Foley / world-reaction sanitizer (H3PromptCompiler 2.9.0) -------------------

#: Human speech, narration, singing and vocalisation cues.  A Foley note that
#: carries one tells H3 to voice a shot whose contract says it has no dialogue.
_VOCAL_CUE_RE = re.compile(
    r"\b(?:"
    r"narrat\w*|voice[\s-]?overs?|voices?|dialog(?:ue)?s?|monologues?|speech|speaks?|speaking|spoken|"
    r"talks?|talking|talked|says?|saying|said|exclaim\w*|tells?|telling|told|"
    r"whispers?|whispering|whispered|mutters?|muttering|mumbles?|mumbling|"
    r"sings?|singing|sang|sung|songs?|lyrics?|librettos?|arias?|hymns?|chants?|chanting|chorus(?:es)?|"
    r"vocals?|vocally|hums?|humming|hummed|recit\w*|commentary|subtitles?|"
    r"languages?|mandarin|cantonese|chinese|english|words?|"
    r"shouts?|shouting|shouted|yells?|yelling|yelled|holler\w*|whoops?|whooping|cheer\w*|uproar|clamou?r(?:s|ing)?|"
    r"babbl\w*|"
    r"cr(?:y|ies|ying)|screams?|screaming|screamed|roars?|roaring|roared|"
    r"bellows?|bellowing|bellowed|wails?|wailing|wailed|moans?|moaning|moaned|"
    r"grunts?|grunting|grunted|groans?|groaning|groaned|"
    r"sobs?|sobbing|sobbed|weeps?|weeping|wept|laughs?|laughing|laughter|chuckles?|giggles?|"
    r"murmurs?|murmuring"
    r")\b",
    flags=re.IGNORECASE,
)

#: Animal and physical sound that borrows a vocal verb.  These phrases are masked
#: before the vocal cues are read and restored afterwards, so ``horses neighing``,
#: ``howling desert wind`` and ``the roar of ten thousand hooves`` survive intact.
_PROTECTED_SOUND_RE = re.compile(
    r"\b(?:"
    # Wind that borrows a vocal verb, in either order.
    r"(?:howl|scream|shriek|whistle|moan|wail|whisper|hum|sigh|sing|roar|growl|sob|groan|keen)"
    r"(?:s|ing)?\s+(?:\w+\s+){0,2}?(?:wind|gale|storm|blizzard|breeze)\b"
    r"|(?:wind|gale|storm|blizzard|breeze|draft)s?\s+"
    r"(?:howl|scream|shriek|whistle|moan|wail|whisper|hum|sigh|sing|roar|groan|cry|sob|keen)(?:s|ing)?\b"
    # A massed, mechanical or natural roar.
    r"|roar(?:s|ing)?\s+of\s+(?:the\s+)?(?:\w+\s+){0,3}?"
    r"(?:hooves|horses'? hooves|thunder|wind|fire|flames?|engines?|cannon|guns?|surf|rapids|waterfalls?|rain|"
    r"rivers?|wheels?|chains?|metal|steel|horns?|trumpets?|bugles?|drums?|lions?|tigers?|bears?|dragons?|beasts?)\b"
    r"|roaring\s+(?:\w+\s+){0,2}?"
    r"(?:hooves|thunder|wind|fire|flames?|engines?|cannon|guns?|surf|rapids|waterfalls?|rain|rivers?|wheels?|chains?)\b"
    # Timber, leather and metal that groans or moans.
    r"|(?:groan|moan)(?:s|ing)?\s+of\s+(?:the\s+)?(?:\w+\s+){0,1}?"
    r"(?:wood|timbers?|ice|leather|metal|steel|hull|ship|axles?|carts?|wagons?|ropes?|beams?|planks?|stone|gates?|doors?)\b"
    r"|(?:wood|timbers?|ice|leather|metal|steel|hull|ship|axles?|carts?|wagons?|ropes?|beams?|planks?|floorboards?|"
    r"gates?|doors?|saddle|bowstave)\s+(?:groan|moan|creak)(?:s|ing)?\b"
    r"|(?:groaning|moaning|creaking)\s+(?:\w+\s+){0,1}?"
    r"(?:wood|timbers?|ice|leather|metal|steel|hull|ship|axles?|carts?|wagons?|ropes?|beams?|planks?|stone|saddles?|bowstave|gates?)\b"
    # Animal cries and bellows.
    r"|(?:cr(?:y|ies)|shrieks?|screams?|wails?|call(?:s|ing)?|screech(?:es|ing)?)\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?"
    r"(?:hawks?|eagles?|gulls?|owls?|wolves|wolf|crows?|ravens?|herons?|cranes?|foxes|dogs?|jackals?|coyotes?|elk|deer|"
    r"stags?|bulls?|ox(?:en)?|cows?|horses?|stallions?|mares?|falcons?|kites|kestrels?|buzzards?|vultures?|loons?|"
    r"curlews?|lapwings?|nightingales?|larks?|cuckoos?|grouse|timbers?|wood|hinges?|metal|steel)\b"
    r"|(?:screaming|shrieking|howling|wailing|screeching|trumpeting|bugling|bellowing|braying)\s+(?:\w+\s+){0,1}?"
    r"(?:hawks?|eagles?|gulls?|owls?|wolves|wolf|crows?|ravens?|foxes|dogs?|jackals?|coyotes?|elephants?|elk|stags?)\b"
    r"|(?:bulls?|ox(?:en)?|cows?|yaks?|bison|stags?|bull elk|lions?|tigers?|bears?|dragons?|beasts?)\s+"
    r"(?:bellows?|bellowing|roars?|roaring|howls?|snarls?|growls?)\b"
    r"|bellow(?:s|ing)?\s+of\s+(?:the\s+)?(?:bulls?|ox(?:en)?|cows?|yaks?|bison|stags?)\b"
    # Sirens, pipes and shells that wail or scream.
    r"|(?:wail|wailing|scream|screaming|shriek|shrieking|moan|moaning|howl|howling)\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?"
    r"(?:sirens?|whistles?|pipes?|bagpipes?|shells?|bombs?|flutes?|horns?|steel|blades?|arrows?)\b"
    r"|(?:sirens?|alarms?|whistles?|pipes?|bagpipes?|flutes?|shells?|bombs?)\s+"
    r"(?:wail|scream|shriek|moan|cry|howl|keen|whine)(?:s|ing)?\b"
    # Steel, arrows and the like that sing, hum or scream.
    r"|(?:singing|humming|whistling|screaming|howling|shrieking|moaning|whispering)\s+"
    r"(?:steel|blades?|swords?|saber|sabres?|arrows?|spears?|bullets?|axes?|metal|iron|hinges?|brakes|tyres?|tires?|bowstrings?)\b"
    r"|(?:steel|blade|blades|sword|swords|arrow|arrows|metal|iron|hinge|hinges|bowstring|string)\s+"
    r"(?:sings?|singing|hums?|humming|whistles?|shrieks?|screams?|moans?|groans?|cr(?:y|ies))\b"
    r"|song\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?(?:steel|wind|blades?|swords?|iron|arrows?|birds?|nightingales?|larks?|cicadas?|crickets)\b"
    r"|chorus\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?"
    r"(?:horns?|drums?|steel|blades?|swords?|thunder|birds?|cicadas?|crickets|frogs|bells?|trumpets?|bugles?|arrows?|hooves)\b"
    # Water and insects that murmur, hum or babble; matter that whispers.
    r"|(?:murmur|murmuring|babble|babbling|whisper|whispering)\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?"
    r"(?:brook|stream|water|waters|river|insects?|bees?|flies|crickets|cicadas?|sand|dust|leaves|grass|rain|silk|banners?|flags?|steel)\b"
    r"|(?:murmuring|babbling|humming|whispering)\s+(?:brook|stream|water|river|insects?|bees?|flies|crickets|cicadas|wind)\b"
    r"|hum(?:s|ming)?\s+of\s+(?:the\s+)?(?:\w+\s+){0,2}?(?:insects?|bees?|flies|crickets|cicadas?|wind|engines?|bowstrings?|strings?)\b"
    # A voice that is not a person's.
    r"|voice\s+of\s+(?:the\s+)?(?:thunder|storm|wind|steel)\b"
    r")\b",
    flags=re.IGNORECASE,
)

#: The separators a sound list is built from: list punctuation and the
#: conjunctions that join one sound to the next.  A conjunction counts only as
#: its own word, so the ``over`` of ``voice-over`` never splits a cue in two.
_FOLEY_SEPARATOR_RE = re.compile(
    r"(\s*(?:,|;|\.(?=\s|$))\s*|\s+(?:and|as|while|when|with|over|under|beneath)\s+)"
)
_FOLEY_DANGLING_TAIL_RE = re.compile(
    r"(?:\s+(?:and|as|while|when|with|over|under|beneath)|\s*[,;.])+\s*$", re.IGNORECASE
)
_FOLEY_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


def sanitize_foley_sfx_text(text: str) -> str:
    """Drop human-speech, narration and vocalisation cues from a Foley or world note.

    A window's ``sfx`` carries physical sound: impacts, steel, hooves, wind.  When
    a voice, a spoken word or a narration cue slips in, H3 reads it as an
    instruction to speak on a shot whose contract says it has no dialogue.  Only
    the clause carrying the vocal cue is dropped.  Animal and physical sound that
    borrows a vocal verb (``horses neighing``, ``howling desert wind``, ``the roar
    of ten thousand hooves``) is kept, and a note with no vocal cue is returned
    unchanged apart from whitespace.
    """
    cleaned = " ".join(str(text or "").replace("\x00", "").split())
    if not cleaned or not _VOCAL_CUE_RE.search(cleaned):
        return cleaned
    kept_phrases: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        kept_phrases.append(match.group(0))
        return f"\x00{len(kept_phrases) - 1}\x00"

    parts = _FOLEY_SEPARATOR_RE.split(_PROTECTED_SOUND_RE.sub(_mask, cleaned))
    kept = [index for index in range(0, len(parts), 2) if not _VOCAL_CUE_RE.search(parts[index])]
    if len(kept) * 2 - 1 == len(parts):
        return cleaned
    rebuilt: list[str] = []
    for position, index in enumerate(kept):
        segment = parts[index].strip()
        if not segment:
            continue
        if rebuilt:
            # Neighbours that were already adjacent keep their own separator.
            rebuilt.append(parts[index - 1].strip() if kept[position - 1] == index - 2 else ",")
        rebuilt.append(segment)
    joined = _FOLEY_PLACEHOLDER_RE.sub(lambda match: kept_phrases[int(match.group(1))], " ".join(rebuilt))
    joined = _FOLEY_DANGLING_TAIL_RE.sub("", joined)
    joined = re.sub(r"\s+([,;.])", r"\1", joined)
    return " ".join(joined.split()).strip()


#: H3PromptCompiler 2.9.0 opens the ``overall_soundscape`` of every dialogue-free
#: shot with this sentence.  It is the one place a frozen request states that its
#: soundtrack is a soundscape H3 was asked to generate, with zero spoken dialogue.
DIEGETIC_SOUNDSCAPE_CONTRACT = "Full, dynamic diegetic soundscape throughout"
_DIEGETIC_SOUNDSCAPE_CONTRACT_RE = re.compile(re.escape(DIEGETIC_SOUNDSCAPE_CONTRACT))


def has_diegetic_soundscape_contract(prompt_text: str) -> bool:
    """Whether a frozen prompt carries the 2.9.0 diegetic soundscape contract.

    Read from the prompt text itself, so the answer follows the request's own
    frozen bytes and no second flag has to travel beside it.
    """
    return bool(_DIEGETIC_SOUNDSCAPE_CONTRACT_RE.search(prompt_text or ""))


def _has_non_empty_dialogue(dialogue: Iterable[Any] | None) -> bool:
    for item in dialogue or ():
        if isinstance(item, dict):
            txt = str(item.get("text") or "").strip()
        else:
            txt = str(getattr(item, "text", "") or "").strip()
        if txt:
            return True
    return False


def has_authorized_h3_speech(
    prompt_text: str,
    *,
    dialogue: Iterable[Any] | None = None,
    references: Iterable[Any] | None = None,
) -> bool:
    """Single authoritative adjudicator: is this shot authorized to emit speech?

    Wait-free rule: H3 emits valid Chinese speech ONLY when timed ``<d>...</d>``
    tokens or structured script dialogue lines are present.  An audio reference on
    a dialogue-free shot is ambience only (never speech).  Without ``<d>...</d>``
    any speech H3 hallucinates is unconditioned foreign-language gibberish.
    """
    _ = references
    if _has_non_empty_dialogue(dialogue):
        return True
    return bool(_D_TAG_PRESENT_RE.search(prompt_text or ""))


_OVERALL_SOUNDSCAPE_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?(?:overall_soundscape|non_diegetic_music)(?:\*\*)?[ \t]*[:：]"
)


def _dialogue_speaker(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("speaker") or item.get("speaker_id") or "")
    return str(getattr(item, "speaker", None) or getattr(item, "speaker_id", None) or "")


def has_narrator_dialogue(dialogue: Iterable[Any] | None) -> bool:
    """Single adjudicator: whether structured dialogue contains an off-screen narrator."""
    return any(is_narrator_speaker(_dialogue_speaker(row)) for row in (dialogue or ()))


def has_narrator_contract(prompt_text: str) -> bool:
    """Whether ``prompt_text`` already carries the canonical ``narrator_sentence()``."""
    return narrator_sentence() in (prompt_text or "")


def ensure_narrator_contract(prompt_text: str, dialogue: Iterable[Any] | None) -> tuple[str, bool]:
    """Ensure a narrated shot's prompt carries ``narrator_sentence()`` without altering non-narrator shots.

    Non-narrator shots and prompts that already include ``narrator_sentence()`` are returned
    byte-for-byte unchanged.
    """
    if not prompt_text or not has_narrator_dialogue(dialogue) or has_narrator_contract(prompt_text):
        return prompt_text, False
    sentence = narrator_sentence()
    match = _OVERALL_SOUNDSCAPE_HEADING_RE.search(prompt_text)
    if match is not None:
        before = prompt_text[: match.start()].rstrip()
        after = prompt_text[match.start() :]
        updated = f"{before}\n\n{sentence}\n\n{after}" if before else f"{sentence}\n\n{after}"
        return updated, True
    return f"{prompt_text.rstrip()}\n\n{sentence}", True


def _match_speaker_label(speaker: str, references: list[dict[str, Any]]) -> str:
    if is_narrator_speaker(speaker):
        return "An off-screen narrator"
    sp = (speaker or "").strip().casefold()
    subjects = [
        r
        for r in references
        if str(r.get("use_as") or "") in {"subject", "image"}
        and str(r.get("h3_label") or "").startswith("<Subject")
    ]
    if not subjects:
        return "The speaker"
    if sp:
        for ref in subjects:
            for cand in (ref.get("role_label"), ref.get("entity_name"), ref.get("h3_label")):
                c = str(cand or "").strip().casefold()
                if c and (c == sp or sp in c or c in sp):
                    return str(ref["h3_label"])
    return str(subjects[0]["h3_label"])


def ensure_h3_execution_prompt_contract(
    prompt_text: str,
    *,
    references: list[dict[str, Any]] | None = None,
    dialogue: list[dict[str, Any]] | None = None,
    project_language: str = "Chinese",
) -> str:
    """Enforce MiniMax-H3 `<d>[Language]` tags, `<Picture i>` anchoring, and soundscape contract."""
    text = (prompt_text or "").strip()
    if not text:
        return text

    lang = canonical_h3_language(project_language)
    refs = list(references or [])
    dlg_lines = [
        d for d in (dialogue or [])
        if isinstance(d, dict) and str(d.get("text") or "").strip()
    ]

    # 1. Normalize existing <d>...</d> blocks to carry canonical [<Language>] and clean text
    def _rewrite_d(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        m_lang = _LANG_TAG_PREFIX_RE.match(inner)
        if m_lang:
            d_lang = canonical_h3_language(m_lang.group(1))
            d_body = sanitize_h3_dialogue_text(m_lang.group(2))
        else:
            d_lang = lang
            d_body = sanitize_h3_dialogue_text(inner)
        if not d_body:
            return ""
        return f"<d>[{d_lang}] {d_body}</d>"

    text = _D_BLOCK_RE.sub(_rewrite_d, text).strip()
    existing_d_count = len(_D_TAG_PRESENT_RE.findall(text))

    blocks_to_append: list[str] = []

    # 2. If script has dialogue lines missing from <d> tags in manual prompt, inject them
    if dlg_lines and existing_d_count < len(dlg_lines):
        injected_lines: list[str] = []
        for idx, line in enumerate(dlg_lines[existing_d_count:], start=existing_d_count + 1):
            sp_label = _match_speaker_label(str(line.get("speaker") or ""), refs)
            spoken_txt = sanitize_h3_dialogue_text(str(line.get("text") or ""))
            if not spoken_txt:
                continue
            injected_lines.append(
                f"{sp_label} (S{idx}) says in Mandarin {lang}: <d>[{lang}] {spoken_txt}</d>"
            )
        if injected_lines:
            blocks_to_append.append("Dialogue timing:\n" + "\n".join(injected_lines))

    # 3. Anchor <Subject k> -> <Picture i> and last_frame continuity <Picture N> -> 0.00s opening frame
    subj_mappings: list[str] = []
    continuity_headers: list[str] = []
    continuity_retentions: list[str] = []
    img_counter = 0
    for ref in refs:
        use_as = str(ref.get("use_as") or "").lower()
        is_image_ref = use_as in {"subject", "picture", "image"} or str(
            ref.get("h3_label") or ""
        ).startswith(("<Subject ", "<Picture "))
        slot = ref.get("image_slot")
        if is_image_ref:
            img_counter += 1
            eff_slot = int(slot) if slot else img_counter
        else:
            eff_slot = int(slot) if slot else None
        h3_label = str(ref.get("h3_label") or "")
        is_continuity = (
            ref.get("role_label") == "last_frame_continuity"
            or ref.get("entity_name") == "last_frame_continuity"
            or ref.get("frame_role") == "first_frame"
        )
        if is_continuity and eff_slot:
            cont_label = f"<Picture {eff_slot}>"
            if cont_label not in text:
                continuity_headers.append(
                    f"For the target video, at 0.00 seconds into the target video, {cont_label} "
                    "(from [Shot 1], the preceding shot's final frame) is fully referenced as the opening frame."
                )
                subj_mappings.append(
                    f"{cont_label} is the first_frame continuity reference (the preceding shot's final frame) "
                    f"for [Shot 1]; anchor frame 0.00s to {cont_label}, preserving its camera angle, composition, "
                    "lighting, and subject placement before evolving smoothly into this shot's action."
                )
                continuity_retentions.append(
                    f"{cont_label} ([Shot 1] first_frame frame): fully_preserved - start directly from "
                    f"{cont_label} at 0.00 seconds and continue the motion and scene seamlessly without a hard cut."
                )
            continue
        if h3_label.startswith("<Subject ") and eff_slot:
            expected_token = f"<Picture {eff_slot}>"
            if expected_token not in text and h3_label in text:
                subj_mappings.append(
                    f"{h3_label} corresponds to the performer shown in {expected_token}; "
                    "preserve this exact face and outfit."
                )
    prefix_blocks: list[str] = []
    if continuity_headers:
        prefix_blocks.extend(continuity_headers)
    if subj_mappings:
        prefix_blocks.append("subject_slot_alignment:\n" + " ".join(subj_mappings))
    if continuity_retentions:
        prefix_blocks.append("continuity_retention:\n" + "\n".join(continuity_retentions))
    if prefix_blocks:
        text = "\n\n".join(prefix_blocks) + "\n\n" + text

    # 4. Append missing official soundscape & non_diegetic_music sections
    has_speech = has_authorized_h3_speech(
        text + ("\n" + "\n".join(blocks_to_append) if blocks_to_append else ""),
        dialogue=dlg_lines,
        references=refs,
    )
    has_soundscape = bool(re.search(r"(?im)^(?:\[?\s*overall[ _]soundscape\s*\]?\s*:?|overall_soundscape:)", text))
    has_music = bool(re.search(r"(?im)^(?:\[?\s*non[ _-]diegetic[ _]music\s*\]?\s*:?|non_diegetic_music:)", text))

    if not has_soundscape:
        if has_speech:
            blocks_to_append.append(
                "overall_soundscape:\n"
                f"Every voice in this shot speaks {lang}. The only words heard are the explicitly tagged "
                f"<d>[{lang}]</d> dialogue lines of this shot, delivered in standard Mandarin {lang} "
                "exactly as written; all other sound stays non-vocal."
            )
        else:
            blocks_to_append.append(
                "overall_soundscape:\n"
                "This shot has no dialogue: performers act with closed mouths and the soundtrack is "
                f"entirely non-vocal. The scene takes place in a {lang}-language world, and every sound stays wordless."
            )

    if not has_music:
        blocks_to_append.append("non_diegetic_music:\nInstrumental only.")

    if blocks_to_append:
        return text + "\n\n" + "\n\n".join(blocks_to_append)
    return text


def extract_comfy_prompt_texts(raw_prompt_entry: Any) -> str:
    """Extract prompt string(s) embedded in a ComfyUI ``/history`` prompt record."""
    graph: Any = raw_prompt_entry
    if isinstance(raw_prompt_entry, list | tuple) and len(raw_prompt_entry) >= 3:
        graph = raw_prompt_entry[2]
    if not isinstance(graph, dict):
        return ""
    texts: list[str] = []
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key in ("prompt", "positive_prompt", "text"):
            val = inputs.get(key)
            if isinstance(val, str) and val.strip():
                texts.append(val.strip())
    return "\n".join(texts)


def enforce_h3_render_audio_contract(
    mp4_bytes: bytes,
    *,
    prompt_text: str,
    dialogue: Iterable[Any] | None = None,
    references: Iterable[Any] | None = None,
    ffmpeg_path: str = "ffmpeg",
) -> bytes:
    """Single audio enforcement boundary for completed real H3 renders.

    * Authorized speech present (``<d>...</d>`` or script dialogue): keep H3's real
      synthesized Chinese dialogue track untouched.
    * Dialogue-free shot whose frozen prompt carries the 2.9.0 diegetic soundscape
      contract: keep H3's own track.  The prompt asked for full physical Foley and
      ambience with zero spoken dialogue; replacing the track with silence would
      delete every impact, hoofbeat and gust the shot asked for.
    * Any other dialogue-free shot: strip H3's unconditioned vocal hallucination by
      replacing the audio stream with clean 48 kHz stereo silent AAC while
      stream-copying the video frames lossless (``-c:v copy``).
    """
    if not mp4_bytes:
        return mp4_bytes
    if has_authorized_h3_speech(prompt_text, dialogue=dialogue, references=references):
        return mp4_bytes
    if has_diegetic_soundscape_contract(prompt_text):
        return mp4_bytes
    # Ignore tiny/synthetic offline unit test stubs (e.g. make_mp4_fixture or b"video-bytes")
    if len(mp4_bytes) < 4096 or b"ftyp" not in mp4_bytes[:64]:
        return mp4_bytes
    executable = shutil.which(ffmpeg_path or "ffmpeg")
    if not executable:
        return mp4_bytes

    try:
        with tempfile.TemporaryDirectory(prefix="shine-h3-audio-") as tmpdir:
            src = Path(tmpdir) / "in.mp4"
            dst = Path(tmpdir) / "out.mp4"
            src.write_bytes(mp4_bytes)
            cmd = [
                executable,
                "-nostdin",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(src),
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-shortest",
                "-movflags",
                "+faststart",
                str(dst),
            ]
            completed = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
            if completed.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
                return dst.read_bytes()
    except Exception:  # noqa: BLE001
        return mp4_bytes
    return mp4_bytes
