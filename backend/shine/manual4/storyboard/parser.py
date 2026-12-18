"""Mirrored document parser, long-text chunker and deterministic storyboard extractor.

Mirrored from:
* ``shine/agents/script.py`` (document decoding, DOCX/PDF extraction, format checks)
* ``shine/materialprep/source_spans.py`` (deterministic offset-preserving chunking)

Differences for Manual4:
* Scanned/empty PDFs are explicitly refused with ``M4_SCANNED_PDF_OCR_UNSUPPORTED``
  instead of guessing OCR.
* Deterministic parsing preserves exact user episode/shot numbers, target
  seconds, characters (including costume/appearance variants), scenes, props,
  dialogue and character offsets.
* Missing durations or duplicate/ambiguous shots are emitted as explicit
  ``ambiguities`` for human resolution — never guessed or silently rewritten.
"""

from __future__ import annotations

import io
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any
from xml.etree import ElementTree

from shine.manual4.storage.files import sha256_bytes

TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".text"}
STRUCTURED_EXTENSIONS = {".json"}
OFFICE_EXTENSIONS = {".docx", ".pdf"}
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
MAX_CHUNK_CHARS = 4000


class M4ParseError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class M4ParsedDocument:
    filename: str
    source_format: str
    text: str
    sha256: str
    byte_size: int
    title: str = ""
    parsed: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class M4TextChunk:
    chunk_index: int
    start_offset: int
    end_offset: int
    text: str


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _parse_cn_or_int(token: str) -> int | None:
    raw = (token or "").strip()
    if raw.isdecimal():
        try:
            return int(raw)
        except ValueError:
            return None
    if raw in _CN_DIGITS:
        return _CN_DIGITS[raw]
    left, ten, right = raw.partition("十")
    if ten and (not left or left in _CN_DIGITS) and (not right or right in _CN_DIGITS):
        return _CN_DIGITS.get(left, 1) * 10 + _CN_DIGITS.get(right, 0)
    return None


def _decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _docx_text(content: bytes) -> str:
    try:
        with zipfile_open(content) as archive:
            xml_bytes = archive.read("word/document.xml")
    except Exception as exc:
        raise M4ParseError("M4_DOCX_INVALID", "DOCX 文件无法读取或格式损坏") from exc
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError as exc:
        raise M4ParseError("M4_DOCX_INVALID", "DOCX 文档 XML 格式损坏") from exc
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    separators = {f"{ns}br": "\n", f"{ns}cr": "\n", f"{ns}tab": "\t"}

    def paragraph_text(paragraph: ElementTree.Element) -> str:
        return "".join(
            (node.text or "") if node.tag == f"{ns}t" else separators.get(node.tag, "")
            for node in paragraph.iter()
        ).strip()

    def blocks(element: ElementTree.Element):
        for node in element:
            if node.tag == f"{ns}p":
                yield paragraph_text(node)
            elif node.tag == f"{ns}tbl":
                rows = [
                    [
                        " ".join(paragraph_text(p) for p in cell.iter(f"{ns}p")).replace("\n", " ").replace("|", r"\|")
                        for cell in row.findall(f"{ns}tc")
                    ]
                    for row in node.findall(f"{ns}tr")
                ]
                if rows and _table_columns(rows[0]):
                    for cells in rows:
                        yield "| " + " | ".join(cells) + " |"
                    yield ""
                else:
                    yield from blocks(node)
            else:
                yield from blocks(node)

    text = "\n".join(blocks(root)).strip()
    if not text:
        raise M4ParseError("M4_DOCUMENT_EMPTY", "DOCX 文件没有可提取的文本内容")
    return text


def zipfile_open(content: bytes):
    import zipfile

    return zipfile.ZipFile(io.BytesIO(content))


def _pdf_text(content: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise M4ParseError("M4_PDF_UNAVAILABLE", "缺少 pypdf 依赖，无法解析 PDF") from exc
    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception as exc:
        raise M4ParseError("M4_PDF_INVALID", "PDF 文件无法打开或已损坏") from exc
    pages = []
    for page in reader.pages:
        try:
            pages.append((page.extract_text() or "").strip())
        except Exception:
            pages.append("")
    text = "\n".join(p for p in pages if p).strip()
    if not text:
        raise M4ParseError(
            "M4_SCANNED_PDF_OCR_UNSUPPORTED",
            "该 PDF 未提取到可用文字（疑似扫描图或纯图片 PDF）；V1 暂不支持图片 OCR，"
            "请直接粘贴文本或导入 TXT/MD/DOCX。",
        )
    return text


def parse_m4_document(filename: str, content: bytes) -> M4ParsedDocument:
    if len(content) > MAX_DOCUMENT_BYTES:
        raise M4ParseError("M4_DOCUMENT_TOO_LARGE", "分镜文档大小不能超过 20 MiB")
    if not content:
        raise M4ParseError("M4_DOCUMENT_EMPTY", "上传的分镜文档为空")
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    title = ""
    parsed: dict[str, Any] = {}
    if suffix in TEXT_EXTENSIONS:
        text = _decode_text(content)
        for line in text.splitlines():
            s = line.strip().lstrip("#").strip()
            if s:
                title = s[:160]
                break
        source_format = "markdown" if suffix in {".md", ".markdown"} else "text"
    elif suffix in STRUCTURED_EXTENSIONS:
        try:
            value = json.loads(_decode_text(content))
        except json.JSONDecodeError as exc:
            raise M4ParseError("M4_JSON_INVALID", "JSON 分镜文件格式不正确") from exc
        if not isinstance(value, dict):
            raise M4ParseError("M4_JSON_INVALID", "JSON 分镜文件必须是对象")
        parsed = value
        title = str(value.get("title", ""))[:160]
        for key in ("text", "storyboard", "script", "content", "body"):
            if isinstance(value.get(key), str) and value[key].strip():
                text = value[key].strip()
                break
        else:
            text = json.dumps(value, ensure_ascii=False, indent=2)
        source_format = "json"
    elif suffix == ".docx":
        text = _docx_text(content)
        source_format = "docx"
    elif suffix == ".pdf":
        text = _pdf_text(content)
        source_format = "pdf"
    else:
        raise M4ParseError(
            "M4_FORMAT_UNSUPPORTED",
            "仅支持 TXT、Markdown、JSON、DOCX 与含可提取文本的 PDF（不支持图片/扫描 OCR）。",
        )
    normalized = re.sub(r"\r\n?", "\n", text).strip()
    if not normalized:
        raise M4ParseError("M4_DOCUMENT_EMPTY", "分镜文档内容为空")
    if not title:
        title = normalized.splitlines()[0].strip()[:160]
    return M4ParsedDocument(
        filename=filename,
        source_format=source_format,
        text=normalized,
        sha256=sha256_bytes(normalized.encode("utf-8")),
        byte_size=len(content),
        title=title,
        parsed=parsed,
    )


_LINE_PREFIX = r"^\s*(?:#{1,6}\s*)?(?:(?:[-+•]|\*(?!\*))\s*|\d+[.)]\s+|(?:\d+|[零〇一二三四五六七八九十两]+)、\s*)?"
_HEADING_PREFIX = _LINE_PREFIX + r"(?:\*\*|__)?\s*"
_HEADING_BOUNDARY = r"(?=$|[\s:：\-–—·｜|、（(\[【*_])"
_HEADING_DELIMITERS = " \t:：-–—·｜|、"
_NUMBER = r"(?:\d+|[零〇一二三四五六七八九十两]+)"
_EPISODE_RE = re.compile(
    rf"{_HEADING_PREFIX}(?:第\s*(?P<cn>{_NUMBER})\s*集|EP(?:ISODE)?\s*(?P<en>\d+))"
    rf"{_HEADING_BOUNDARY}(?P<tail>.*)$",
    re.IGNORECASE,
)
_SHOT_RE = re.compile(
    rf"{_HEADING_PREFIX}(?:E(?:P)?\s*(?P<episode>\d+)\s*[-_]\s*S(?:HOT)?\s*(?P<combined>\d+)"
    rf"|第\s*(?P<ordinal>{_NUMBER})\s*(?:镜头?|场)|(?:分镜|镜头?)\s*(?P<cn>{_NUMBER})"
    rf"|S(?:HOT)?\s*(?P<en>\d+)){_HEADING_BOUNDARY}(?P<tail>.*)$",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(rf"{_LINE_PREFIX}(?P<label>[^:：]{{1,26}})[:：]\s*(?P<value>.*)$")
_DURATION_RE = re.compile(r"^\s*(\d+(?:[.．]\d+)?)\s*(秒钟|秒|seconds?|secs?|s)?", re.IGNORECASE)
_DURATION_RANGE_RE = re.compile(
    r"^\s*(\d+(?:[.．]\d+)?)\s*(?:秒钟|秒|seconds?|secs?|s)?\s*[–—\-~～至到]\s*"
    r"(\d+(?:[.．]\d+)?)\s*(秒钟|秒|seconds?|secs?|s)?",
    re.IGNORECASE,
)
_DURATION_BRACKET_RE = re.compile(r"[（(\[【]([^）)\]】]+)[）)\]】]")
_BRACKET_DURATION_LABEL_RE = re.compile(r"^(?:镜头时长|目标总时长|总时长|时长|target|duration)\s*", re.IGNORECASE)
_TABLE_PIPE_RE = re.compile(r"(?<!\\)\|")
_FIELD_ALIASES = {
    "episode": ("集", "集号", "集数", "分集", "episode", "episode no", "episode no."),
    "shot": ("镜号", "镜序", "镜头", "分镜", "分镜号", "镜头号", "镜头编号", "分镜编号", "shot", "shot no", "shot no."),
    "duration": ("时长", "镜头时长", "目标时长", "推荐时长", "建议时长", "秒数", "duration"),
    "episode_duration": ("总时长", "分集时长", "目标总时长", "target"),
    "summary": ("摘要", "画面", "画面描述", "画面内容", "镜头描述", "镜头内容", "内容", "description", "summary"),
    "character": ("人物", "角色", "出场人物", "出场角色", "character", "characters", "cast"),
    "scene": ("场景", "地点", "scene", "location"),
    "prop": ("道具", "物品", "prop", "props"),
    "dialogue": ("对白", "台词", "dialogue"),
}
_FIELD_KEYS = {alias: key for key, aliases in _FIELD_ALIASES.items() for alias in aliases}


def match_episode_heading(line: str) -> tuple[int, str] | None:
    match = _EPISODE_RE.match(line)
    if match:
        number = _parse_cn_or_int(match["cn"] or match["en"])
        if number is not None:
            return number, match["tail"]
    return None


def match_shot_heading(line: str) -> tuple[int | None, int, str] | None:
    match = _SHOT_RE.match(line)
    if match:
        number = _parse_cn_or_int(match["combined"] or match["ordinal"] or match["cn"] or match["en"])
        if number is not None:
            return _parse_cn_or_int(match["episode"]), number, match["tail"]
    return None


def _field_key(label: str) -> str | None:
    key = label.strip(" *_【】\t").casefold()
    key = re.sub(r"\s*[（(]\s*(?:秒|s)\s*[）)]$", "", key)
    return _FIELD_KEYS.get(key)


def _field(line: str) -> tuple[str | None, str]:
    match = _FIELD_RE.match(line)
    if not match:
        return None, line
    label = match["label"].strip()
    value = match["value"].strip()
    for marker in ("**", "__"):
        if label.startswith(marker) and not label.endswith(marker):
            value = value.removeprefix(marker).lstrip()
        if len(value) > 4 and value.startswith(marker) and value.endswith(marker):
            value = value[2:-2].strip()
    return _field_key(label), value


def _duration(value: str, *, require_unit: bool = False, allow_range: bool = False) -> tuple[float | None, str]:
    value = value.strip().removeprefix("**").removeprefix("__").lstrip()
    if allow_range:
        range_match = _DURATION_RANGE_RE.match(value)
        if range_match and (not require_unit or range_match[3]):
            suffix = value[range_match.end():]
            tail = suffix.lstrip().removeprefix("**").removeprefix("__").lstrip()
            if not tail or tail[0] in "（(，,。；;：:·|｜" or (suffix[:1].isspace() and range_match[3]):
                start_s = float(range_match[1].replace("．", "."))
                end_s = float(range_match[2].replace("．", "."))
                if math.isfinite(start_s) and math.isfinite(end_s) and end_s > start_s:
                    return round(end_s - start_s, 3), tail
                return None, value
    match = _DURATION_RE.match(value)
    if not match or (require_unit and not match[2]):
        return None, value
    tail = value[match.end():].lstrip().removeprefix("**").removeprefix("__").lstrip()
    if tail and tail[0] not in "（(，,。；;：:·|｜":
        return None, value
    seconds = float(match[1].replace("．", "."))
    return (seconds, tail) if math.isfinite(seconds) else (None, value)


def parse_shot_duration_field(line: str) -> float | None:
    key, value = _field(line)
    if key == "duration":
        seconds, tail = _duration(value)
        if not tail:
            return seconds
    return None


def _trim_heading(tail: str) -> str:
    tail = tail.strip(_HEADING_DELIMITERS)
    return tail.removeprefix("**").removeprefix("__").removesuffix("**").removesuffix("__").strip(_HEADING_DELIMITERS)


def _heading_details(tail: str, *, episode: bool = False) -> tuple[float | None, str]:
    tail = _trim_heading(tail)
    duration_keys = {"duration", "episode_duration"} if episode else {"duration"}
    for bracket in _DURATION_BRACKET_RE.finditer(tail):
        if bracket.start() != 0 and bracket.end() != len(tail):
            continue
        key, value = _field(bracket[1])
        had_label = key is not None or bool(_BRACKET_DURATION_LABEL_RE.match(value.lstrip()))
        if key is None:
            value = _BRACKET_DURATION_LABEL_RE.sub("", value.lstrip())
        seconds, extra = _duration(
            value,
            require_unit=key not in duration_keys,
            allow_range=not episode and not had_label,
        )
        if seconds is not None and not extra and (key is None or key in duration_keys):
            return seconds, _trim_heading(tail[:bracket.start()] + tail[bracket.end():])
    key, value = _field(tail)
    if key in duration_keys or not episode:
        seconds, rest = _duration(
            value if key in duration_keys else tail,
            require_unit=key not in duration_keys,
            allow_range=not episode and key not in duration_keys,
        )
        if seconds is not None:
            return seconds, _trim_heading(rest)
    return None, tail


def _table_cells(line: str) -> list[str]:
    if "\t" in line:
        return [cell.strip() for cell in line.split("\t")]
    cells = _TABLE_PIPE_RE.split(line.strip())
    if cells and not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    return [cell.strip().replace(r"\|", "|") for cell in cells]


def _table_columns(cells: list[str]) -> dict[str, int]:
    columns = {key: index for index, label in enumerate(cells) if (key := _field_key(label))}
    return columns if "shot" in columns and len(columns.keys() - {"episode", "shot"}) > 0 else {}

_QUOTE_LINE_RE = re.compile(r'^([^\s:：]{1,24})\s*[:：]\s*[「『"\u201c\u2018](.+?)[」』"\u201d\u2019]\s*$')
_INLINE_SPEAKER_QUOTE_RE = re.compile(
    r'([^\s，。；！？、:："“”「」『』]{1,12}?)'
    r'(?:低声道|低声说|轻声道|轻声说|冷声道|冷声说|沉声道|开口道|说道|喊道|问道|答道|笑道|叹道|怒道|叫道|回应|回答|开口|说|道|喊|问)\s*[:：]?\s*'
    r'[「『"\u201c](.+?)[」』"\u201d]'
)
_BARE_QUOTES_RE = re.compile(r'^[「『"\u201c\u2018]+(.+?)[」』"\u201d\u2019]+$')
_SPEECH_VERB_SUFFIX_RE = re.compile(
    r"(?:低声|轻声|冷声|沉声|大声|小声|急声|开口)?(?:说道|喊道|问道|答道|笑道|叹道|怒道|叫道|回应|回答|道|说|喊|问)$"
)


def _extract_quote_dialogue(raw: str) -> list[dict[str, str]]:
    text = (raw or "").strip()
    if not text:
        return []
    hits = [
        {"speaker": hit.group(1).strip(), "text": hit.group(2).strip()}
        for hit in _INLINE_SPEAKER_QUOTE_RE.finditer(text)
        if hit.group(2).strip()
    ]
    if hits:
        return hits
    qm = _QUOTE_LINE_RE.match(text)
    if qm:
        raw_sp = qm.group(1).strip()
        clean_sp = _SPEECH_VERB_SUFFIX_RE.sub("", raw_sp).strip() or raw_sp
        return [{"speaker": clean_sp, "text": qm.group(2).strip()}]
    return []
_VARIANT_RE = re.compile(r"^(.+?)\s*[（(\[【]([^）)\]】]+)[）)\]】]$")
_FAMILY_PREFIX_RE = re.compile(
    r"^(?:\[(?:人物|场景|道具)\]\s*|(?:人物|场景|道具|character|scene|prop)\s*[:：]\s*)",
    re.IGNORECASE,
)
_EMPTY_ENTITY_NAMES = {"无", "暂无", "none", "None", "-"}
_CHARACTER_ROLE_TAGS = {
    "女主",
    "男主",
    "主角",
    "女主角",
    "男主角",
    "配角",
    "男配",
    "女配",
    "男一",
    "女一",
    "男二",
    "女二",
    "主角一",
    "主角二",
    "反派",
    "群演",
    "龙套",
    "路人",
    "lead",
    "hero",
    "heroine",
    "male lead",
    "female lead",
    "protagonist",
}
_BRACKET_PAIRS = {"(": ")", "（": "）", "[": "]", "【": "】"}
_CLOSE_BRACKETS = set(_BRACKET_PAIRS.values())


def _bracket_balance(text: str) -> int:
    """Positive if there are unclosed opening brackets, negative if stray closing brackets."""
    depth = 0
    for ch in text or "":
        if ch in _BRACKET_PAIRS:
            depth += 1
        elif ch in _CLOSE_BRACKETS:
            depth -= 1
    return depth


def coalesce_broken_bracket_assets(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge adjacent same-family asset items split across an unclosed bracket pair.

    For example ``[{"name": "林风（男主"}, {"name": "探险装）"}]`` ->
    ``[{"name": "林风（男主，探险装）"}]``.
    """
    coalesced: list[dict[str, Any]] = []
    idx = 0
    n = len(items)
    while idx < n:
        cur = dict(items[idx] or {})
        fam = str(cur.get("family") or "").strip().lower()
        raw_name = str(cur.get("name") or "").strip()
        raw_var = str(cur.get("variant") or "").strip()
        combined = f"{raw_name}（{raw_var}）" if (raw_name and raw_var) else raw_name
        bal = _bracket_balance(combined)
        j = idx + 1
        while bal > 0 and j < n:
            nxt = dict(items[j] or {})
            nxt_fam = str(nxt.get("family") or "").strip().lower()
            if nxt_fam != fam:
                break
            nxt_name = str(nxt.get("name") or "").strip()
            nxt_var = str(nxt.get("variant") or "").strip()
            nxt_text = f"{nxt_name}（{nxt_var}）" if (nxt_name and nxt_var) else nxt_name
            if not nxt_text:
                j += 1
                continue
            combined = f"{combined}，{nxt_text}"
            bal += _bracket_balance(nxt_text)
            j += 1
            if bal <= 0:
                break
        if j > idx + 1 and bal <= 0:
            coalesced.append({"family": fam, "name": combined, "variant": ""})
            idx = j
        else:
            coalesced.append(cur)
            idx += 1
    return coalesced


_PLACEHOLDER_ENTITY_RE = re.compile(r"^<\s*(?:Subject|Picture|Video|Audio)\s+\d+\s*>$", re.IGNORECASE)
_PROSE_SEP_RE = re.compile(r"[,，;；:：.。]")


def _is_prose_variant(family: str, name: str, variant: str) -> bool:
    v = (variant or "").strip()
    if not v:
        return False
    if _PLACEHOLDER_ENTITY_RE.match((name or "").strip()):
        return True
    if len(v) > 24:
        return True
    if len(_PROSE_SEP_RE.findall(v)) >= 2:
        return True
    if family == "prop":
        return True
    if family == "scene" and (len(v) > 12 or bool(_PROSE_SEP_RE.search(v))):
        return True
    return False


def _choose_representative_description(variants: list[str]) -> str:
    cleaned = [v.strip() for v in variants if v and v.strip()]
    if not cleaned:
        return ""
    # Prefer the shortest non-trivial descriptive variant (typically the clean core visual description),
    # falling back to the first variant when all are short state labels.
    descriptive = [v for v in cleaned if len(v) >= 12]
    chosen = min(descriptive, key=len) if descriptive else cleaned[0]
    return chosen[:240]


def unify_storyboard_entity_variants(
    episodes: list[dict[str, Any]], *, merge_prose: bool = True,
) -> dict[tuple[str, str], str]:
    """Unify introductory notes and repetitive prose variants across shots.

    1. When an entity `(family, canonical_base)` appears as both a bare mention
       (`variant == ""`) and AT MOST ONE distinct non-empty variant across the
       whole storyboard, collapse it to bare and keep the note in ``description``.
    2. When an entity `(family, canonical_base)` appears with multiple distinct
       variants that are repetitive prose descriptions, H3 placeholder labels
       (e.g. ``<Subject 1>``), or multi-state props (e.g. ``oil-paper umbrella``
       folded/open), collapse them into ONE canonical entity and keep a
       representative visual description. Short distinct character costume variants
       (e.g. ``苏瑶(冲锋衣)`` vs ``苏瑶(探险装)``) remain distinct for Stage 1 review.
    """
    bare_seen: set[tuple[str, str]] = set()
    variants_by_base: dict[tuple[str, str], list[str]] = {}
    display_name_by_base: dict[tuple[str, str], str] = {}

    for ep in episodes or []:
        for sh in ep.get("shots") or []:
            coalesced = coalesce_broken_bracket_assets(list(sh.get("requested_assets") or []))
            normed_list: list[dict[str, str]] = []
            seen_in_shot: set[tuple[str, str]] = set()
            for item in coalesced:
                norm = normalize_requested_asset(
                    str(item.get("family") or ""),
                    str(item.get("name") or ""),
                    str(item.get("variant") or ""),
                )
                if norm is None:
                    continue
                skey = (norm["family"], canonical_entity_key(norm["name"], norm["variant"]))
                if skey in seen_in_shot:
                    continue
                seen_in_shot.add(skey)
                normed_list.append(norm)
                bkey = (norm["family"], canonical_entity_key(norm["name"], ""))
                display_name_by_base.setdefault(bkey, norm["name"])
                if not norm["variant"]:
                    bare_seen.add(bkey)
                else:
                    bucket = variants_by_base.setdefault(bkey, [])
                    vkey = canonical_entity_key(norm["variant"], "")
                    if not any(canonical_entity_key(v, "") == vkey for v in bucket):
                        bucket.append(norm["variant"])
            sh["requested_assets"] = normed_list

    unified_descriptions: dict[tuple[str, str], str] = {}
    to_unify: set[tuple[str, str]] = set()
    for bkey, vars_list in variants_by_base.items():
        fam, _base = bkey
        disp_name = display_name_by_base.get(bkey, "")
        if bkey in bare_seen and len(vars_list) == 1:
            to_unify.add(bkey)
            unified_descriptions[bkey] = vars_list[0]
        elif (
            merge_prose
            and (len(vars_list) >= 2 or _PLACEHOLDER_ENTITY_RE.match(disp_name))
            and all(_is_prose_variant(fam, disp_name, v) for v in vars_list)
        ):
            to_unify.add(bkey)
            unified_descriptions[bkey] = _choose_representative_description(vars_list)

    if to_unify:
        for ep in episodes or []:
            for sh in ep.get("shots") or []:
                rebuilt: list[dict[str, str]] = []
                seen: set[tuple[str, str]] = set()
                for asset in sh.get("requested_assets") or []:
                    bkey = (asset["family"], canonical_entity_key(asset["name"], ""))
                    eff = (
                        {
                            "family": asset["family"],
                            "name": display_name_by_base.get(bkey, asset["name"]),
                            "variant": "",
                        }
                        if bkey in to_unify
                        else dict(asset)
                    )
                    skey = (eff["family"], canonical_entity_key(eff["name"], eff["variant"]))
                    if skey in seen:
                        continue
                    seen.add(skey)
                    rebuilt.append(eff)
                sh["requested_assets"] = rebuilt

    return unified_descriptions


def _name_bigrams(text: str) -> set[str]:
    clean = re.sub(r"[\s_\-·()（）\[\]【】<>,，。:：;；/]+", "", (text or "").casefold())
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _names_look_similar(a: str, b: str) -> bool:
    na = re.sub(r"[\s_\-·()（）\[\]【】<>]+", "", (a or "").casefold())
    nb = re.sub(r"[\s_\-·()（）\[\]【】<>]+", "", (b or "").casefold())
    if not na or not nb or na == nb:
        return False
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 2 and shorter in longer:
        return True
    ba, bb = _name_bigrams(na), _name_bigrams(nb)
    if not ba or not bb:
        return False
    inter = len(ba & bb)
    union = len(ba | bb)
    return inter >= 2 and (inter / union) >= 0.45


def detect_duplicate_material_candidates(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Single adjudicator for suspected duplicate material definitions in Stage 1.

    Returns grouped ambiguity items (non-blocking) when the same family has:
    - multiple distinct variants of the same base entity name, or
    - distinct entity names with high lexical overlap (substring / bigram similarity).
    """
    family_labels = {"character": "人物", "scene": "场景", "prop": "道具"}
    entries_by_family: dict[str, dict[str, dict[str, Any]]] = {}
    for ep in episodes or []:
        for sh in ep.get("shots") or []:
            shot_code = str(sh.get("shot_code") or "")
            for raw in sh.get("requested_assets") or []:
                fam = str(raw.get("family") or "").strip().lower()
                name = str(raw.get("name") or "").strip()
                var = str(raw.get("variant") or "").strip()
                if fam not in family_labels or not name:
                    continue
                ckey = canonical_entity_key(name, var)
                bucket = entries_by_family.setdefault(fam, {})
                rec = bucket.setdefault(
                    ckey,
                    {
                        "family": fam,
                        "name": name,
                        "variant": var,
                        "base_key": canonical_entity_key(name, ""),
                        "shot_codes": [],
                    },
                )
                if shot_code and shot_code not in rec["shot_codes"]:
                    rec["shot_codes"].append(shot_code)

    ambiguities: list[dict[str, Any]] = []
    for fam, bucket in entries_by_family.items():
        items = list(bucket.values())
        if len(items) < 2:
            continue
        # Union-find clusters for same base_key OR similar names within the same family
        parent = list(range(len(items)))

        def _find(x: int, p: list[int] = parent) -> int:
            while p[x] != x:
                p[x] = p[p[x]]
                x = p[x]
            return x

        def _union(x: int, y: int, p: list[int] = parent) -> None:
            rx, ry = _find(x, p), _find(y, p)
            if rx != ry:
                p[ry] = rx

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if items[i]["base_key"] == items[j]["base_key"] or _names_look_similar(
                    items[i]["name"], items[j]["name"]
                ):
                    _union(i, j)

        clusters: dict[int, list[dict[str, Any]]] = {}
        for idx, item in enumerate(items):
            clusters.setdefault(_find(idx), []).append(item)

        for group in clusters.values():
            if len(group) < 2:
                continue
            labels = [
                f"{g['name']}（{g['variant']}）" if g["variant"] else g["name"]
                for g in group
            ]
            ambiguities.append(
                {
                    "code": "M4_AMBIGUITY_DUPLICATE_MATERIAL_CANDIDATES",
                    "severity": "warning",
                    "family": fam,
                    "materials": [
                        {"family": g["family"], "name": g["name"], "variant": g["variant"]} for g in group
                    ],
                    "same_base": len({g["base_key"] for g in group}) == 1,
                    "message": (
                        f"检测到疑似重复的{family_labels[fam]}素材定义：{' / '.join(labels[:5])}"
                        f"{' 等' if len(labels) > 5 else ''}，请在下方「素材定义复核与去重」中核对。"
                    ),
                }
            )
    return ambiguities


def canonical_entity_key(entity_name: str, variant_name: str = "") -> str:
    base = " ".join(str(entity_name or "").split()).casefold()
    var = " ".join(str(variant_name or "").split()).casefold()
    return f"{base}::{var}" if var else base


def _split_top_level(raw: str, seps: set[str] | None = None) -> list[str]:
    """Split on separator characters only at bracket depth 0 so e.g. '苏瑶（女主，冲锋衣）' stays intact."""
    separators = seps if seps is not None else {",", "，", "、", ";", "；"}
    parts: list[str] = []
    stack: list[str] = []
    buf: list[str] = []
    for ch in raw or "":
        if ch in _BRACKET_PAIRS:
            stack.append(_BRACKET_PAIRS[ch])
            buf.append(ch)
        elif ch in _CLOSE_BRACKETS:
            if stack and ch == stack[-1]:
                stack.pop()
            buf.append(ch)
        elif not stack and ch in separators:
            token = "".join(buf).strip()
            if token:
                parts.append(token)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_name_and_inline_variant(raw_name: str) -> tuple[str, str]:
    text = (raw_name or "").strip()
    if not text:
        return "", ""
    m = _VARIANT_RE.match(text)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # Handle unmatched opening bracket tail (e.g. '苏瑶（女主') or orphan trailing closing bracket ('冲锋衣）')
    for idx, ch in enumerate(text):
        if ch in _BRACKET_PAIRS and idx > 0:
            close_ch = _BRACKET_PAIRS[ch]
            if close_ch not in text[idx + 1 :]:
                return text[:idx].strip(), text[idx + 1 :].strip(" ()（）[]【】")
    if not any(ch in _BRACKET_PAIRS for ch in text):
        text = text.rstrip(")）]】").strip()
    return text, ""


def normalize_requested_asset(family: str, name: str, variant: str = "") -> dict[str, str] | None:
    """Normalize a requested asset entry and strip pure dramatic role tags from character variants."""
    fam = str(family or "").strip().lower()
    if fam not in {"character", "scene", "prop"}:
        return None
    raw_name = _FAMILY_PREFIX_RE.sub("", str(name or "").strip()).strip()
    if not raw_name or raw_name in _EMPTY_ENTITY_NAMES:
        return None

    clean_name, inline_var = _split_name_and_inline_variant(raw_name)
    if not clean_name or clean_name in _EMPTY_ENTITY_NAMES:
        return None

    explicit_var = str(variant or "").strip()
    if inline_var and explicit_var and inline_var != explicit_var:
        eff_variant = f"{inline_var}、{explicit_var}"
    else:
        eff_variant = explicit_var or inline_var

    if fam == "character" and eff_variant:
        sub_tokens = _split_top_level(eff_variant, {",", "，", "、", ";", "；", "/", "／", "|"})
        if any(tok.strip().casefold() in _CHARACTER_ROLE_TAGS for tok in sub_tokens):
            kept = [
                tok.strip()
                for tok in sub_tokens
                if tok.strip() and tok.strip().casefold() not in _CHARACTER_ROLE_TAGS
            ]
            eff_variant = "、".join(kept)

    return {"family": fam, "name": clean_name, "variant": eff_variant}


_FENCE_OPEN_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*$")
_FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")
_HR_LINE_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
_H3_SECTION_HEAD_RE = re.compile(
    r"^\s*(?:subject_definitions|summary|retention_analysis|detailed_description|"
    r"integrated_multimodal_description|overall_soundscape|non_diegetic_music)\s*[:：]",
    re.IGNORECASE,
)
_H3_SUBJECT_DEF_ASSIGN_RE = re.compile(
    r"^\s*(<(?:Subject|Picture)\s+\d+>)\s*(?:(?P<sep>[:：=])\s*(?P<rhs>.+)|\bis\s+(?P<desc>.+))$",
    re.IGNORECASE,
)
_H3_SHOWN_IN_TAIL_RE = re.compile(r",?\s*shown\s+in\s+<Picture \d+>\.?\s*$", re.IGNORECASE)
_H3_REF_CONFIG_LABEL_RE = re.compile(
    r"`?(<(?:Subject|Picture)\s+\d+>)`?\s*[:：=]\s*([^，,；;。\n]+)",
    re.IGNORECASE,
)
_CHAR_HINT_RE = re.compile(
    r"(?:人物|角色|主角|女主|男主|女子|男子|女孩|男孩|少女|少年|老人|孩童|青年|中年|定妆|"
    r"\b(?:woman|man|girl|boy|person|character|lady|gentleman|elder|child|protagonist|hero|heroine|figure)\b)",
    re.IGNORECASE,
)
_SCENE_HINT_RE = re.compile(
    r"(?:场景|地点|环境|背景|外景|内景|街道|长街|老街|窄巷|小巷|巷口|回廊|长廊|木廊|廊道|石桥|拱桥|桥面|桥头|河岸|河畔|岸边|码头|庭院|院落|大殿|宫殿|阁楼|亭台|房间|室内|客厅|卧室|书房|大厅|酒馆|茶馆|客栈|咖啡馆|教室|校园|办公室|医院|森林|树林|山谷|荒野|营地|广场|水乡|古镇|村庄|"
    r"\b(?:scene|setting|location|environment|background|street|alley|lane|corridor|gallery|bridge|riverbank|waterfront|courtyard|palace|hall|room|chamber|forest|woods|valley|plaza|town|village|water-town|tavern|inn|cafe|camp)\b)",
    re.IGNORECASE,
)
_PROP_HINT_RE = re.compile(
    r"(?:道具|物品|物件|油纸伞|雨伞|木簪|发簪|发钗|灯笼|提灯|长剑|佩剑|宝剑|匕首|折扇|团扇|古书|书卷|信件|卷轴|钥匙|戒指|茶杯|酒杯|酒壶|古琴|长笛|玉佩|令牌|铜镜|木梳|手提箱|皮箱|背包|拐杖|面具|蜡烛|烛台|"
    r"\b(?:prop|object|item|artifact|umbrella|hairpin|lantern|sword|blade|dagger|fan|book|letter|scroll|key|ring|cup|teacup|bowl|flute|guqin|lute|bag|suitcase|lamp|torch|candle|mask|pendant|jade|token|mirror|comb|cane|staff)\b)",
    re.IGNORECASE,
)
_HEADING_LOCATION_SUFFIX_RE = re.compile(
    r"(?:临河街道|青石街道|青石板街|雨夜窄巷|木质回廊|古镇街道|石拱桥|石桥|回廊|长廊|街道|老街|长街|窄巷|小巷|河岸|河畔|桥中|桥面|桥头|庭院|院落|大殿|宫殿|阁楼|酒馆|茶馆|客栈|码头|森林|山谷|广场|营地|教室|办公室|房间|水乡|古镇)"
)
_HEADING_ACTION_TAIL_RE = re.compile(
    r"(?:入口收伞|出口张望|收伞|撑伞|漫步|驻足|登桥|过桥|拾级登桥|回头|张望|行走|奔跑|离开|进入|重逢|对话|收尾|特写|全景|远景|近景|中景)$"
)
_EN_SCENE_PHRASE_RE = re.compile(
    r"\b(?:a|an|the)\s+((?:[a-z]+(?:-[a-z]+)?\s+){0,3}"
    r"(?:stone street|street|alley|lane|wooden corridor|corridor|stone bridge|bridge|"
    r"riverbank|waterfront|courtyard|hall|room|forest|valley|plaza|water-town|tavern|inn|cafe|camp))\b",
    re.IGNORECASE,
)
_EN_PROP_PHRASE_RE = re.compile(
    r"\b(?:holding|carrying|wearing|secured by|wielding|opening|folding|clutching|raising|using|pattering on)\s+"
    r"(?:(?:an?|the|his|her|their)\s+)?(?:(?:open|folded|closed)\s+)?"
    r"((?:[a-z]+(?:-[a-z]+)?\s+){0,2}"
    r"(?:oil-paper umbrella|umbrella|wooden hairpin|hairpin|lantern|sword|blade|dagger|fan|book|letter|scroll|"
    r"key|ring|teacup|cup|flute|guqin|bag|suitcase|lamp|torch|candle|mask|pendant|token|mirror|comb|cane|staff))\b",
    re.IGNORECASE,
)
_CN_PROP_PHRASE_RE = re.compile(
    r"(?:手持|撑着|撑起|收起|握着|拿着|拎着|提着|戴着|插着|背着|举着|递出|展开|合上)"
    r"(?:一把|一根|一只|一块|一盏|一柄|一张|一封|一本|这把|那把)?"
    r"([\u4e00-\u9fff]{1,6}(?:油纸伞|雨伞|伞|木簪|发簪|发钗|灯笼|长剑|佩剑|宝剑|匕首|折扇|团扇|古书|书卷|信件|卷轴|钥匙|戒指|茶杯|酒杯|酒壶|古琴|长笛|玉佩|令牌|铜镜|木梳|手提箱|皮箱|背包|拐杖|面具|蜡烛))"
)
_GENERIC_REF_LABELS = {"人物定妆参考图", "人物参考图", "角色参考图", "场景参考图", "道具参考图", "参考图"}
_PREAMBLE_SECTION_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|\*\*)?(?:[一二三四五六七八九十\d]+[、.)]\s*)?"
    r"(?P<head>人物设定|角色设定|出场人物|角色清单|人物表|场景设定|场景清单|场景表|地点清单|道具设定|道具清单|道具表|核心道具)"
    r"(?:\*\*)?\s*[:：]?\s*$"
)
_PREAMBLE_ITEM_RE = re.compile(
    r"^\s*(?:[-*+•]\s*|\d+[.)、]\s*)?(?:\*\*|__)?(?P<name>[^:：()（）\n]{1,28})(?:\*\*|__)?\s*[:：]\s*(?P<desc>.+)$"
)


def _classify_h3_anchor_family(label_kind: str, raw_text: str) -> str:
    kind = (label_kind or "").strip().lower()
    text = (raw_text or "").strip()
    has_char = bool(_CHAR_HINT_RE.search(text))
    has_scene = bool(_SCENE_HINT_RE.search(text))
    has_prop = bool(_PROP_HINT_RE.search(text))
    if kind == "picture":
        if has_prop and not has_scene:
            return "prop"
        if has_scene:
            return "scene"
        if has_char:
            return "character"
        return "scene"
    # <Subject N> defaults to character unless clearly describing a pure scene or prop
    if not has_char:
        if has_scene and not has_prop:
            return "scene"
        if has_prop and not has_scene:
            return "prop"
    return "character"


def _extract_preamble_catalog(preamble_text: str) -> tuple[list[dict[str, str]], dict[tuple[str, str], str]]:
    """Extract declared character/scene/prop catalog entries and visual descriptions from document preamble."""
    text = (preamble_text or "").strip()
    if not text:
        return [], {}
    entries: list[dict[str, str]] = []
    descriptions: dict[tuple[str, str], str] = {}
    seen: set[tuple[str, str]] = set()
    active_family: str | None = None

    def _push(family: str, name: str, desc: str = "") -> None:
        norm = normalize_requested_asset(family, name, "")
        if norm is None:
            return
        ckey = canonical_entity_key(norm["name"], norm["variant"])
        key = (norm["family"], ckey)
        if key not in seen:
            seen.add(key)
            entries.append(norm)
        if desc.strip():
            descriptions.setdefault((norm["family"], canonical_entity_key(norm["name"], "")), desc.strip()[:240])

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or _HR_LINE_RE.match(line):
            continue
        sec_m = _PREAMBLE_SECTION_RE.match(line)
        if sec_m:
            head = sec_m.group("head")
            if "场景" in head or "地点" in head:
                active_family = "scene"
            elif "道具" in head:
                active_family = "prop"
            else:
                active_family = "character"
            continue
        if _MD_HEADING_RE.match(line):
            active_family = None
            continue
        fkey, fval = _field(line)
        if fkey in {"character", "scene", "prop"} and fval:
            for ent in _split_entity_tokens(fval, family=fkey):
                _push(fkey, ent["name"], ent.get("variant", ""))
            continue
        if active_family:
            im = _PREAMBLE_ITEM_RE.match(line)
            if im:
                _push(active_family, im.group("name").strip(), im.group("desc").strip())
            else:
                cleaned = re.sub(r"^(?:[-*+•]\s*|\d+[.)、]\s*)", "", line).strip(" *_")
                if cleaned and len(cleaned) <= 32:
                    _push(active_family, cleaned, "")
    return entries, descriptions


def _extract_scene_hints_from_heading(heading_tail: str) -> list[dict[str, str]]:
    text = (heading_tail or "").strip()
    if not text:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    segments = re.split(r"[→\-—–/｜|、，,]+", text)
    for seg in segments:
        token = seg.strip(" ·:：()（）[]【】*")
        token = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", token).strip()
        if not token or len(token) < 2:
            continue
        if not _HEADING_LOCATION_SUFFIX_RE.search(token):
            continue
        # Strip leading verbs like "过" and trailing actions like "漫步" / "入口收伞"
        cand = re.sub(r"^(?:过|入|出|在|到|上|下|沿)", "", token).strip()
        cand = _HEADING_ACTION_TAIL_RE.sub("", cand).strip()
        if len(cand) < 2:
            m_loc = _HEADING_LOCATION_SUFFIX_RE.search(token)
            cand = m_loc.group(0) if m_loc else ""
        if cand in {"桥中", "桥面", "桥头"}:
            cand = "石桥"
        if not cand or len(cand) > 16:
            continue
        ckey = canonical_entity_key(cand, "")
        if ckey in seen:
            continue
        seen.add(ckey)
        norm = normalize_requested_asset("scene", cand, "")
        if norm is not None:
            out.append(norm)
    return out


def _extract_body_scene_and_prop_hints(prompt_text: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    text = (prompt_text or "").strip()
    if not text:
        return [], []
    scenes: list[dict[str, str]] = []
    props: list[dict[str, str]] = []
    seen_s: set[str] = set()
    seen_p: set[str] = set()

    for m in _EN_PROP_PHRASE_RE.finditer(text):
        phrase = " ".join(m.group(1).strip().split())
        if not phrase:
            continue
        ckey = canonical_entity_key(phrase, "")
        if ckey in seen_p:
            continue
        seen_p.add(ckey)
        norm = normalize_requested_asset("prop", phrase, "")
        if norm is not None:
            props.append(norm)

    for m in _CN_PROP_PHRASE_RE.finditer(text):
        phrase = m.group(1).strip()
        if not phrase:
            continue
        ckey = canonical_entity_key(phrase, "")
        if ckey in seen_p:
            continue
        seen_p.add(ckey)
        norm = normalize_requested_asset("prop", phrase, "")
        if norm is not None:
            props.append(norm)

    for m in _EN_SCENE_PHRASE_RE.finditer(text):
        phrase = " ".join(m.group(1).strip().split())
        if not phrase:
            continue
        ckey = canonical_entity_key(phrase, "")
        if ckey in seen_s:
            continue
        seen_s.add(ckey)
        norm = normalize_requested_asset("scene", phrase, "")
        if norm is not None:
            scenes.append(norm)

    return scenes, props


def _extract_outside_line_assets(outside_lines: list[str] | tuple[str, ...]) -> list[dict[str, str]]:
    assets: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in outside_lines or ():
        line = str(raw_line or "").strip()
        if not line:
            continue
        fkey, fval = _field(line)
        if fkey in {"character", "scene", "prop"} and fval:
            for ent in _split_entity_tokens(fval, family=fkey):
                item = {"family": fkey, "name": ent["name"], "variant": ent.get("variant", "")}
                dkey = (item["family"], canonical_entity_key(item["name"], item["variant"]))
                if dkey not in seen:
                    seen.add(dkey)
                    assets.append(item)
            continue
        if "参考图" in line:
            for rm in _H3_REF_CONFIG_LABEL_RE.finditer(line):
                raw_lbl = rm.group(1)
                rhs = rm.group(2).strip(" *_`。")
                if not rhs or rhs in _GENERIC_REF_LABELS:
                    continue
                lbl_kind = raw_lbl.lstrip("<").split()[0]
                fam = _classify_h3_anchor_family(lbl_kind, rhs)
                norm = normalize_requested_asset(fam, rhs, "")
                if norm is None:
                    continue
                dkey = (norm["family"], canonical_entity_key(norm["name"], norm["variant"]))
                if dkey not in seen:
                    seen.add(dkey)
                    assets.append(norm)
    return assets


def trim_trailing_md_rules(lines: list[str]) -> list[str]:
    trimmed = list(lines)
    while trimmed and (not trimmed[-1].strip() or _HR_LINE_RE.match(trimmed[-1])):
        trimmed.pop()
    return trimmed


def unwrap_fenced_h3_prompt(lines: list[str]) -> tuple[str | None, list[str]]:
    """Extract a single verbatim fenced H3 prompt block from a shot's lines.

    Returns ``(fenced_body, outside_lines)``. ``fenced_body`` is returned only
    when there is exactly one fenced block and no H3 section headers appear
    outside it, preserving verbatim substring fidelity against the source doc.
    """
    cleaned = trim_trailing_md_rules(lines)
    blocks: list[tuple[int, int]] = []
    open_idx: int | None = None
    for idx, raw in enumerate(cleaned):
        if open_idx is None:
            if _FENCE_OPEN_RE.match(raw):
                open_idx = idx
        elif _FENCE_CLOSE_RE.match(raw):
            blocks.append((open_idx, idx))
            open_idx = None
    if len(blocks) != 1:
        return None, cleaned
    start_idx, end_idx = blocks[0]
    inner_lines = cleaned[start_idx + 1 : end_idx]
    outside_lines = [
        ln
        for i, ln in enumerate(cleaned)
        if (i < start_idx or i > end_idx) and ln.strip() and not _HR_LINE_RE.match(ln)
    ]
    if any(_H3_SECTION_HEAD_RE.match(ln) for ln in outside_lines):
        return None, cleaned
    body = "\n".join(inner_lines).strip()
    if not body:
        return None, cleaned
    return body, outside_lines


def extract_h3_reference_anchors(
    prompt_text: str,
    *,
    heading_tail: str = "",
    outside_lines: list[str] | tuple[str, ...] = (),
    preamble_text: str = "",
    include_context_hints: bool = True,
) -> list[dict[str, str]]:
    """Deterministically extract character/scene/prop anchors from H3 prompts & context.

    Single deterministic extractor shared by Stage 1 storyboard and prompt imports:
    1. Parses both ``<Subject N>`` and ``<Picture N>`` in ``subject_definitions``
       and classifies family (character / scene / prop) instead of hardcoding character.
    2. Parses explicit outside-block metadata lines (``人物/场景/道具/参考图配置``).
    3. Matches document preamble catalog entries referenced in the shot.
    4. When scene or prop is still absent, conservatively extracts grounded scene cues
       from the shot heading / prompt body and held/referenced props from the prompt body.
    """
    from shine.manual4.h3.spec_review import split_h3_sections

    sections = split_h3_sections(prompt_text or "", mode="Ref2VA")
    subj_section = str(sections.get("subject_definitions") or "").strip()

    anchors: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(item: dict[str, str] | None) -> None:
        if item is None:
            return
        dedup_key = (item["family"], canonical_entity_key(item["name"], item["variant"]))
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        anchors.append(item)

    if subj_section:
        for raw_line in subj_section.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m = _H3_SUBJECT_DEF_ASSIGN_RE.match(line)
            if not m:
                continue
            lbl_parts = m.group(1).strip("<>").split()
            lbl_kind = lbl_parts[0].capitalize()
            lbl_num = lbl_parts[1]
            label = f"<{lbl_kind} {lbl_num}>"
            raw_val = (m.group("rhs") or m.group("desc") or "").strip()
            if not raw_val:
                continue
            family = _classify_h3_anchor_family(lbl_kind, raw_val)
            short_val = _H3_SHOWN_IN_TAIL_RE.sub("", raw_val).strip().rstrip(".")
            if m.group("sep"):
                looks_like_name = (
                    bool(short_val)
                    and len(short_val) <= 24
                    and not _PROSE_SEP_RE.search(re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", short_val))
                    and not short_val.casefold().startswith(("the ", "a ", "an ", "shown in"))
                )
                item = (
                    normalize_requested_asset(family, short_val, "")
                    if looks_like_name
                    else normalize_requested_asset(family, label, raw_val.rstrip("."))
                )
            else:
                if not short_val:
                    item = normalize_requested_asset(family, label, "")
                elif (
                    len(short_val) <= 20
                    and not _PROSE_SEP_RE.search(short_val)
                    and not short_val.casefold().startswith(
                        ("the ", "a ", "an ", "young ", "old ", "man", "woman")
                    )
                ):
                    item = normalize_requested_asset(family, short_val, "")
                else:
                    item = normalize_requested_asset(family, label, raw_val.rstrip("."))
            _add(item)

    outside_candidates = [*(outside_lines or ()), *(prompt_text or "").splitlines()]
    for ext in _extract_outside_line_assets(outside_candidates):
        _add(ext)

    if include_context_hints:
        combined_text = "\n".join(
            part for part in (heading_tail, "\n".join(str(x) for x in (outside_lines or ())), prompt_text) if part
        )
        combined_cf = combined_text.casefold()
        if preamble_text:
            pre_entries, _pre_descs = _extract_preamble_catalog(preamble_text)
            for entry in pre_entries:
                if entry["name"].casefold() in combined_cf:
                    _add(entry)

        has_scene = any(a["family"] == "scene" for a in anchors)
        has_prop = any(a["family"] == "prop" for a in anchors)
        if not has_scene:
            for sc in _extract_scene_hints_from_heading(heading_tail):
                _add(sc)
            has_scene = any(a["family"] == "scene" for a in anchors)
        if not has_scene or not has_prop:
            body_scenes, body_props = _extract_body_scene_and_prop_hints(prompt_text)
            if not has_scene:
                for sc in body_scenes[:2]:
                    _add(sc)
            if not has_prop:
                for pr in body_props[:3]:
                    _add(pr)

    return anchors


def missing_family_hint_ambiguity(
    episodes: list[dict[str, Any]],
    *,
    prompt_driven: bool = False,
) -> dict[str, Any] | None:
    """Emit a non-blocking hint when prompt-imported shots only extracted characters (0 scenes, 0 props)."""
    families: set[str] = set()
    shot_count = 0
    has_prompt_source = bool(prompt_driven)
    for ep in episodes or []:
        for sh in ep.get("shots") or []:
            shot_count += 1
            if sh.get("source_prompt_text"):
                has_prompt_source = True
            for asset in sh.get("requested_assets") or []:
                fam = str(asset.get("family") or "").strip().lower()
                if fam in {"character", "scene", "prop"}:
                    families.add(fam)
    if (
        has_prompt_source
        and shot_count > 0
        and "character" in families
        and "scene" not in families
        and "prop" not in families
    ):
        return {
            "code": "M4_HINT_MISSING_SCENE_OR_PROP",
            "severity": "warning",
            "message": (
                "当前仅识别到人物素材，未识别到场景与道具；"
                "可勾选「启用辅助模型」重新深度抽取，或在下方「素材定义复核、去重与增补」中一键补充。"
            ),
        }
    return None


def chunk_storyboard_text(text: str, *, max_chunk_chars: int = MAX_CHUNK_CHARS) -> list[M4TextChunk]:
    """Deterministically slice long storyboard text on line/episode/shot boundaries."""
    if max_chunk_chars < 1:
        raise ValueError("max_chunk_chars must be positive")
    if not text or not text.strip():
        return []
    if len(text) <= max_chunk_chars:
        return [M4TextChunk(chunk_index=0, start_offset=0, end_offset=len(text), text=text)]

    chunks: list[M4TextChunk] = []
    chunk_start = 0
    last_safe_break = 0
    last_md_heading_break = 0
    for match in re.finditer(r"[^\n]*\n|[^\n]+$", text):
        line = match.group().strip()
        if match_shot_heading(line) or match_episode_heading(line):
            last_safe_break = match.start()
        elif _MD_HEADING_RE.match(line):
            last_md_heading_break = match.start()
        while match.end() - chunk_start > max_chunk_chars:
            limit = chunk_start + max_chunk_chars
            split_at = next(
                (
                    position
                    for position in (last_safe_break, last_md_heading_break, match.start())
                    if chunk_start < position <= limit
                ),
                limit,
            )
            chunks.append(M4TextChunk(len(chunks), chunk_start, split_at, text[chunk_start:split_at]))
            chunk_start = split_at
    if chunk_start < len(text):
        chunks.append(M4TextChunk(len(chunks), chunk_start, len(text), text[chunk_start:]))
    return chunks


def _split_entity_tokens(raw: str, *, family: str = "character") -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for token in _split_top_level((raw or "").strip()):
        normalized = normalize_requested_asset(family, token, "")
        if normalized is None:
            continue
        dedup_key = (normalized["family"], canonical_entity_key(normalized["name"], normalized["variant"]))
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        items.append({"name": normalized["name"], "variant": normalized["variant"]})
    return items


def _apply_shot_field(shot: dict[str, Any], key: str | None, value: str) -> bool:
    if key == "duration":
        seconds, _ = _duration(value)
        if seconds is not None:
            if shot["target_seconds"] is None:
                shot["target_seconds"] = seconds
            return True
    elif key in {"character", "scene", "prop"}:
        shot["requested_assets"].extend({"family": key, **ent} for ent in _split_entity_tokens(value, family=key))
        return True
    elif key == "dialogue":
        if value and value.casefold() not in {"无", "暂无", "无对白", "none", "-"}:
            lines = _extract_quote_dialogue(value)
            if not lines:
                quoted = _BARE_QUOTES_RE.match(value)
                lines = [{"speaker": "", "text": quoted[1].strip() if quoted else value}]
            shot["dialogue"].extend(lines)
        return True
    return False


_IMPORTED_HARD_CUT = re.compile(
    r"(?im)^\s*(?:(?:镜间(?:关系|衔接)?|continuity)\s*[:：]\s*)?"
    r"(?:物理切镜|独立镜头|硬切(?:到|至|\b)|cut\b|hard cut\b)"
)
_IMPORTED_TAKE_CONTINUATION = re.compile(
    r"(?i)^\s*(?:(?:镜间(?:关系|衔接)?|continuity|detailed_description)\s*[:：]\s*)?(?:本镜\s*)?(?:明确\s*)?"
    r"(?:钉住续写|(?:接续|承接|接拍|接)\s*(?:上一镜|前一镜|前镜)|"
    r"延续上一镜|continues? (?:directly )?from (?:the )?(?:previous|preceding) shot|same continuous take)"
)


def set_imported_handoffs(episodes: list[dict[str, Any]]) -> None:
    """Set the existing boundary field on newly parsed physical shots only.

    An explicit edit/cut wins and there is no predecessor on an episode's first
    shot. Timeline-internal cuts and ordinary dialogue must not flip the
    physical boundary, and the source prompt itself stays verbatim.
    """
    for episode in episodes:
        ordered = sorted(episode["shots"], key=lambda shot: int(shot.get("shot_no") or 0))
        for index, shot in enumerate(ordered):
            if not index:
                shot["continuity_mode"] = "cut"
                continue
            explicit = shot.get("continuity_mode")
            if explicit in {"cut", "last_frame", "same_scene_cut"}:
                continue
            original = "\n".join(str(shot.get(key) or "") for key in ("summary", "source_prompt_text"))
            shot["continuity_mode"] = (
                "last_frame"
                if not _IMPORTED_HARD_CUT.search(original)
                and any(
                    _IMPORTED_TAKE_CONTINUATION.search(line)
                    for line in original.splitlines()
                    if not _QUOTE_LINE_RE.match(line.strip())
                )
                else "cut"
            )


def extract_storyboard_from_text(
    text: str,
    *,
    source_sha256: str = "",
    document_id: str | None = None,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
) -> dict[str, Any]:
    """Deterministically extract episodes, shots, durations, assets and ambiguities.

    Never invents missing durations, never drops shots across long-text chunks,
    and never rewrites user shot descriptions.
    """
    normalized = re.sub(r"\r\n?", "\n", text or "")
    if not normalized.strip():
        return {
            "episodes": [],
            "ambiguities": [
                {
                    "code": "M4_STORYBOARD_TEXT_EMPTY",
                    "message": "输入内容为空，请粘贴分镜或手工添加镜头。",
                }
            ],
            "chunks": [],
            "extractor": "deterministic",
        }

    chunks = chunk_storyboard_text(normalized, max_chunk_chars=max_chunk_chars)
    episodes_map: dict[int, dict[str, Any]] = {}
    episode_order: list[int] = []
    seen_shot_codes: set[str] = set()
    ambiguities: list[dict[str, Any]] = []

    current_ep_no = 1
    current_shot: dict[str, Any] | None = None
    preamble_lines: list[str] = []
    seen_any_shot = False

    def _ensure_episode(ep_no: int, title: str = "", target_total_s: float | None = None) -> dict[str, Any]:
        if ep_no not in episodes_map:
            episodes_map[ep_no] = {
                "episode_no": ep_no,
                "episode_code": f"ep{ep_no:02d}",
                "title": title or f"第 {ep_no} 集",
                "target_total_seconds": target_total_s,
                "shots": [],
            }
            episode_order.append(ep_no)
        else:
            if title and episodes_map[ep_no]["title"] == f"第 {ep_no} 集":
                episodes_map[ep_no]["title"] = title
            if target_total_s is not None:
                episodes_map[ep_no]["target_total_seconds"] = target_total_s
        return episodes_map[ep_no]

    def _finalize_shot(shot: dict[str, Any] | None) -> None:
        if shot is None:
            return
        preamble_text = "\n".join(trim_trailing_md_rules(preamble_lines)).strip()
        heading_title = str(shot.pop("_heading_title", "") or "").strip()
        raw_lines = trim_trailing_md_rules(shot.pop("_summary_lines", []))
        fenced_body, outside_lines = unwrap_fenced_h3_prompt(raw_lines)
        if fenced_body is not None:
            from shine.manual4.h3.spec_review import split_h3_sections

            h3_secs = split_h3_sections(fenced_body, mode="Ref2VA")
            has_structured_h3 = (
                "detailed_description" in h3_secs
                and len({k for k, v in h3_secs.items() if v.strip()}) >= 2
            )
            if has_structured_h3:
                shot["requested_assets"].extend(
                    extract_h3_reference_anchors(
                        fenced_body,
                        heading_tail=heading_title,
                        outside_lines=outside_lines,
                        preamble_text=preamble_text,
                    )
                )
                shot["source_prompt_text"] = fenced_body
                shot["source_prompt_parsed_seconds"] = shot["target_seconds"]
                shot["source_prompt_duration_source"] = "header" if shot["target_seconds"] is not None else "none"
                shot["source_prompt_verbatim_verified"] = fenced_body in normalized
                h3_summary = str(h3_secs.get("summary") or "").strip()
                clean_outside = [ln for ln in outside_lines if not _HR_LINE_RE.match(ln)]
                shot["summary"] = "\n".join(clean_outside).strip() or h3_summary
            else:
                shot["summary"] = "\n".join(raw_lines).strip()
        else:
            shot["summary"] = "\n".join(raw_lines).strip()
            if shot["summary"]:
                from shine.manual4.h3.spec_review import split_h3_sections

                body_text = shot["summary"]
                h3_secs = split_h3_sections(body_text, mode="Ref2VA")
                has_structured_h3 = (
                    "detailed_description" in h3_secs
                    and len({k for k, v in h3_secs.items() if v.strip()}) >= 2
                )
                if has_structured_h3:
                    shot["source_prompt_text"] = body_text
                    shot["source_prompt_parsed_seconds"] = shot["target_seconds"]
                    shot["source_prompt_duration_source"] = (
                        "header" if shot["target_seconds"] is not None else "none"
                    )
                    shot["source_prompt_verbatim_verified"] = body_text in normalized
                shot["requested_assets"].extend(
                    extract_h3_reference_anchors(
                        body_text,
                        heading_tail=heading_title,
                        outside_lines=raw_lines,
                        preamble_text=preamble_text,
                        include_context_hints=bool(
                            has_structured_h3
                            or "subject_definitions" in body_text.casefold()
                            or "detailed_description" in body_text.casefold()
                        ),
                    )
                )
        if shot["requested_assets"]:
            deduped: list[dict[str, str]] = []
            seen_assets: set[tuple[str, str]] = set()
            for asset in shot["requested_assets"]:
                key = (asset["family"], canonical_entity_key(asset["name"], asset.get("variant", "")))
                if key in seen_assets:
                    continue
                seen_assets.add(key)
                deduped.append(asset)
            shot["requested_assets"] = deduped
        if shot["target_seconds"] is None:
            ambiguities.append(
                {
                    "code": "M4_AMBIGUITY_MISSING_DURATION",
                    "episode_code": shot["episode_code"],
                    "shot_code": shot["shot_code"],
                    "message": f"镜头 {shot['shot_code']} 未标注时长（秒），请在分镜表中手工补充后再冻结。",
                }
            )
        if not shot["requested_assets"]:
            ambiguities.append(
                {
                    "code": "M4_AMBIGUITY_NO_ASSETS_MENTIONED",
                    "episode_code": shot["episode_code"],
                    "shot_code": shot["shot_code"],
                    "message": f"镜头 {shot['shot_code']} 未写明人物/场景/道具，Ref2VA 仍需在②素材生成补充参考图。",
                }
            )

    def _start_shot(
        number: int, duration: float | None, title: str, line: str, start: int, end: int,
    ) -> dict[str, Any]:
        nonlocal seen_any_shot
        seen_any_shot = True
        _finalize_shot(current_shot)
        episode = _ensure_episode(current_ep_no)
        shot_no = number or (len(episode["shots"]) + 1)
        shot_code = f"{episode['episode_code']}-s{shot_no:02d}"
        if shot_code in seen_shot_codes:
            ambiguities.append(
                {
                    "code": "M4_AMBIGUITY_DUPLICATE_SHOT",
                    "episode_code": episode["episode_code"],
                    "shot_code": shot_code,
                    "message": f"检测到重复镜号 {shot_code}，请确认是否为不同镜次并调整编号。",
                }
            )
            shot_code += f"-dup{len(episode['shots']) + 1}"
        seen_shot_codes.add(shot_code)
        shot = {
            "episode_code": episode["episode_code"],
            "shot_no": shot_no,
            "shot_code": shot_code,
            "target_seconds": duration,
            "summary": "",
            "_heading_title": title or "",
            "_summary_lines": [title] if title else [],
            "dialogue": _extract_quote_dialogue(title),
            "requested_assets": [],
            "source_span": {
                "document_id": document_id,
                "source_sha256": source_sha256,
                "start_offset": start,
                "end_offset": end,
                "excerpt": line[:240],
            },
            "aspect_ratio": "16:9",
        }
        episode["shots"].append(shot)
        return shot

    columns: dict[str, int] = {}
    in_fenced_block = False
    for match in re.finditer(r"[^\n]*\n|[^\n]+$", normalized):
        raw_line = match.group().removesuffix("\n")
        line = raw_line.strip()
        start, end = match.start(), match.start() + len(raw_line)
        if current_shot is not None:
            if not in_fenced_block and _FENCE_OPEN_RE.match(raw_line):
                in_fenced_block = True
                current_shot["source_span"]["end_offset"] = end
                current_shot["_summary_lines"].append(raw_line)
                continue
            if in_fenced_block:
                current_shot["source_span"]["end_offset"] = end
                current_shot["_summary_lines"].append(raw_line)
                if _FENCE_CLOSE_RE.match(raw_line):
                    in_fenced_block = False
                continue
        if not line:
            columns = {}
            continue

        if shot_heading := match_shot_heading(line):
            in_fenced_block = False
            episode_no, number, details = shot_heading
            current_ep_no = episode_no or current_ep_no
            duration, title = _heading_details(details)
            current_shot = _start_shot(number, duration, title, line, start, end)
            columns = {}
            continue

        if episode_heading := match_episode_heading(line):
            in_fenced_block = False
            _finalize_shot(current_shot)
            current_shot = None
            number, details = episode_heading
            current_ep_no = number or 1
            duration, title = _heading_details(details, episode=True)
            _ensure_episode(current_ep_no, title, duration)
            columns = {}
            continue

        if "|" in raw_line or "\t" in raw_line:
            cells = _table_cells(raw_line)
            if header := _table_columns(cells):
                _finalize_shot(current_shot)
                current_shot = None
                columns = header
                continue
            if columns and len(cells) > max(columns.values()):
                if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                    continue
                row = {key: cells[index] for key, index in columns.items()}
                code = row.pop("shot").strip(" *_`")
                row_heading = match_shot_heading(code)
                number = row_heading[1] if row_heading else _parse_cn_or_int(code)
                if number is not None:
                    ep_cell = row.pop("episode", "").strip(" *_`")
                    ep_heading = match_episode_heading(ep_cell)
                    ep_no = ep_heading[0] if ep_heading else _parse_cn_or_int(ep_cell)
                    current_ep_no = (row_heading[0] if row_heading else None) or ep_no or current_ep_no
                    duration, _ = _heading_details(row_heading[2]) if row_heading else (None, "")
                    current_shot = _start_shot(number, duration, row.pop("summary", ""), line, start, end)
                    for key, value in row.items():
                        _apply_shot_field(current_shot, key, value)
                    continue
        columns = {}

        key, value = _field(line)
        if current_shot is None:
            if not seen_any_shot:
                preamble_lines.append(raw_line)
            if key == "episode_duration" and current_ep_no in episodes_map:
                duration, _ = _duration(value)
                _ensure_episode(current_ep_no, target_total_s=duration)
            continue

        current_shot["source_span"]["end_offset"] = end
        if _apply_shot_field(current_shot, key, value):
            continue

        dialogue_line = re.sub(_LINE_PREFIX, "", value if key == "summary" else line)
        current_shot["dialogue"].extend(_extract_quote_dialogue(dialogue_line))
        if not _QUOTE_LINE_RE.match(dialogue_line) or key == "summary":
            current_shot["_summary_lines"].append(value if key == "summary" else line)

    _finalize_shot(current_shot)
    episodes = [episodes_map[no] for no in sorted(episode_order)]
    set_imported_handoffs(episodes)
    unified_descriptions = unify_storyboard_entity_variants(episodes)
    preamble_text_all = "\n".join(trim_trailing_md_rules(preamble_lines)).strip()
    if preamble_text_all:
        _pre_entries, pre_descs = _extract_preamble_catalog(preamble_text_all)
        for pkey, pdesc in pre_descs.items():
            unified_descriptions.setdefault(pkey, pdesc)
    if not episodes or all(not ep["shots"] for ep in episodes):
        ambiguities.append(
            {
                "code": "M4_AMBIGUITY_UNSTRUCTURED_TEXT",
                "message": (
                    "原文里没有识别到带编号的镜头。可使用「第 1 镜」「镜头 1」或带镜号的表格，"
                    "也可以手工编辑或选择已配置的辅助模型。"
                ),
            }
        )
    else:
        for episode in episodes:
            if not episode["shots"]:
                ambiguities.append({
                    "code": "M4_AMBIGUITY_EMPTY_EPISODE",
                    "episode_code": episode["episode_code"],
                    "message": f"第 {episode['episode_no']} 集未识别到镜头，请核对该集原文并补充。",
                })
        if family_hint := missing_family_hint_ambiguity(episodes):
            ambiguities.append(family_hint)
    return {
        "episodes": episodes,
        "ambiguities": ambiguities,
        "chunks": [
            {"chunk_index": c.chunk_index, "start_offset": c.start_offset, "end_offset": c.end_offset}
            for c in chunks
        ],
        "extractor": "deterministic",
        "unified_entity_descriptions": {
            f"{fam}::{key}": note for (fam, key), note in unified_descriptions.items()
        },
    }
