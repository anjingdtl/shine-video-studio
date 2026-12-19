"""Pure lyrics normalization, LRC parsing, long-song chunking, and sample-clock alignment contracts.

Architectural invariants:
- The decoded master sample clock (``0 <= start_sample < end_sample <= decoded_samples``)
  is the sole timeline authority.
- Lyrics timestamps are NEVER snapped to H3's ``17k + 5`` frame grid.
- Pure algorithms only: no SQLite writes, no HTTP calls, no approval mutations.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from fractions import Fraction
from typing import Any

from shine.mv.timeline import MV_LATENT_HOLD_FRAMES, sample_to_frame

MV_ANALYSIS_SCHEMA_VERSION = "mv.music-analysis/1"
MV_PERFORMANCE_SCHEMA_VERSION = "mv.music-performance/1"
MV_ANALYSIS_ADAPTER_VERSION = "1.2.0"

DEFAULT_CHUNK_TARGET_S = 75.0
DEFAULT_CHUNK_OVERLAP_S = 10.0
DEFAULT_CHUNK_MAX_S = 100.0
MAX_SDK_AUDIO_S = 120.0
MAX_SDK_TEXT_CHARS = 8000

_LRC_META_RE = re.compile(r"^\[([a-zA-Z]+)\s*:\s*(.*?)\]\s*$")
_LRC_LINE_RE = re.compile(r"^((?:\[\s*\d{1,3}\s*:\s*\d{1,2}(?:\.\d{1,3})?\s*\])+)\s*(.*)$")
_LRC_TS_RE = re.compile(r"\[\s*(\d{1,3})\s*:\s*(\d{1,2})(?:\.(\d{1,3}))?\s*\]")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]|[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?")
_PICTURE_TAG_RE = re.compile(r"<\s*(?:Picture|Subject|Video|Audio)\s+\d+\s*>", re.IGNORECASE)

SUPPORTED_ALIGNER_LANGUAGES = frozenset(
    {
        "Chinese",
        "English",
        "Cantonese",
        "French",
        "German",
        "Italian",
        "Japanese",
        "Korean",
        "Portuguese",
        "Russian",
        "Spanish",
    }
)


def canonical_json_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_analysis_input_sha256(
    *,
    project_id: str,
    master_id: str,
    master_sha256: str,
    decoded_samples: int,
    sample_rate: int,
    lyrics_text: str,
    lyrics_origin: str,
    song_language: str,
    model_revisions: dict[str, str],
    adapter_version: str = MV_ANALYSIS_ADAPTER_VERSION,
    chunk_config: dict[str, Any] | None = None,
    runtime_lock_digest: str = "",
    enabled_steps: list[str] | tuple[str, ...] = ("separate", "asr", "align", "embedding"),
    params: dict[str, Any] | None = None,
) -> str:
    """Compute canonical full input identity for one MV audio analysis run."""
    lyrics_sha256 = hashlib.sha256((lyrics_text or "").encode("utf-8")).hexdigest()
    payload = {
        "schema_version": MV_ANALYSIS_SCHEMA_VERSION,
        "project_id": str(project_id),
        "master_id": str(master_id),
        "master_sha256": str(master_sha256),
        "decoded_samples": int(decoded_samples),
        "sample_rate": int(sample_rate),
        "lyrics_sha256": lyrics_sha256,
        "lyrics_origin": str(lyrics_origin or "none"),
        "song_language": str(song_language or "Chinese"),
        "model_revisions": {str(k): str(v) for k, v in sorted((model_revisions or {}).items())},
        "adapter_version": str(adapter_version),
        "chunk_config": chunk_config
        or {
            "target_s": DEFAULT_CHUNK_TARGET_S,
            "overlap_s": DEFAULT_CHUNK_OVERLAP_S,
            "max_s": DEFAULT_CHUNK_MAX_S,
        },
        "runtime_lock_digest": str(runtime_lock_digest or ""),
        "enabled_steps": sorted(str(s) for s in enabled_steps),
        "params": params or {},
    }
    return canonical_json_sha256(payload)


@dataclass(frozen=True)
class AudioSampleMapping:
    """Exact coordinate provenance between a derived analysis audio file/chunk and the master."""

    master_sha256: str
    master_sample_rate: int
    master_decoded_samples: int
    analysis_sample_rate: int
    analysis_channels: int
    analysis_samples: int
    master_start_sample: int = 0
    master_end_sample: int | None = None
    leading_pad_samples: int = 0
    measured_delay_samples: int = 0
    chunk_index: int = 0
    keep_start_sample: int | None = None
    keep_end_sample: int | None = None
    separator_version: str = ""
    ffmpeg_version: str = ""
    derived_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        ratio = Fraction(self.master_sample_rate, self.analysis_sample_rate)
        return {
            "master_sha256": self.master_sha256,
            "master_sample_rate": self.master_sample_rate,
            "master_decoded_samples": self.master_decoded_samples,
            "analysis_sample_rate": self.analysis_sample_rate,
            "analysis_channels": self.analysis_channels,
            "analysis_samples": self.analysis_samples,
            "master_start_sample": self.master_start_sample,
            "master_end_sample": (
                self.master_end_sample if self.master_end_sample is not None else self.master_decoded_samples
            ),
            "resample_ratio": f"{ratio.numerator}/{ratio.denominator}",
            "leading_pad_samples": self.leading_pad_samples,
            "measured_delay_samples": self.measured_delay_samples,
            "chunk_index": self.chunk_index,
            "keep_start_sample": self.keep_start_sample,
            "keep_end_sample": self.keep_end_sample,
            "separator_version": self.separator_version,
            "ffmpeg_version": self.ffmpeg_version,
            "derived_sha256": self.derived_sha256,
        }


def analysis_seconds_to_master_sample(
    time_s: float,
    mapping: AudioSampleMapping,
    *,
    round_mode: str = "nearest",
) -> int:
    """Convert an aligner/model timestamp (seconds in derived audio) to exact master sample index.

    Uses exact rational scaling (``master_sample_rate / analysis_sample_rate``) after converting
    seconds into integer analysis samples and removing leading pad + measured separation delay.
    Never performs chained float additions across chunks.
    """
    if mapping.analysis_sample_rate <= 0 or mapping.master_sample_rate <= 0:
        raise ValueError("MV_SAMPLE_MAPPING_INVALID")
    t_frac = Fraction(str(round(float(time_s), 6)))
    raw_analysis_pos = t_frac * mapping.analysis_sample_rate
    if round_mode == "floor":
        analysis_sample = int(raw_analysis_pos // 1)
    elif round_mode == "ceil":
        analysis_sample = -int((-raw_analysis_pos) // 1)
    else:
        analysis_sample = int(round(raw_analysis_pos))

    unpadded = analysis_sample - int(mapping.leading_pad_samples) - int(mapping.measured_delay_samples)
    scaled = Fraction(unpadded * mapping.master_sample_rate, mapping.analysis_sample_rate)
    master_offset = int(round(scaled))
    master_pos = int(mapping.master_start_sample) + master_offset
    return max(0, min(int(mapping.master_decoded_samples), master_pos))


def master_sample_to_seconds(sample: int, sample_rate: int) -> float:
    if sample_rate <= 0:
        return 0.0
    return round(float(sample) / float(sample_rate), 4)


def truncate_at_line_boundary(text: str, limit: int = MAX_SDK_TEXT_CHARS) -> tuple[str, bool]:
    """Cut lyrics text for one SDK call on a line boundary; never leave a half line behind.

    A forced aligner is given exactly the text that is cut, so a half line would be
    aligned as if its missing half had been sung.  Returns ``(text, was_truncated)``.
    """
    if len(text) <= limit:
        return text, False
    kept: list[str] = []
    used = 0
    for line in text.split("\n"):
        if used + len(line) + (1 if kept else 0) > limit:
            break
        kept.append(line)
        used += len(line) + (1 if len(kept) > 1 else 0)
    return "\n".join(kept), True


def split_asr_draft_into_lines(text: str) -> list[str]:
    """Break one ASR transcript into sentence-like draft lines on full stops only.

    Commas stay inside a line: a sung phrase usually runs through them.  The characters
    themselves are never changed, only regrouped, so the draft stays the recogniser's text.
    """
    if not text:
        return []
    pieces: list[str] = []
    for paragraph in str(text).splitlines():
        buf: list[str] = []
        for char in paragraph:
            buf.append(char)
            if char in "。！？!?；;" and "".join(buf).strip():
                pieces.append("".join(buf).strip())
                buf = []
        if "".join(buf).strip():
            pieces.append("".join(buf).strip())
    return pieces


def merge_chunk_transcripts(texts: Sequence[str]) -> str:
    """Join overlapping chunk transcripts once, dropping the lines two neighbours both heard.

    Chunk audio overlaps by design, so the same sentence is usually recognised at the end of
    one chunk and again at the start of the next.  The longest run of lines the new chunk
    shares with the tail of what is already collected is dropped; nothing else is rewritten.
    """
    merged: list[str] = []
    for text in texts:
        lines = split_asr_draft_into_lines(text or "")
        if not lines:
            continue
        if merged:
            for size in range(min(len(merged), len(lines), 4), 0, -1):
                if all(SequenceMatcher(None, old, new, autojunk=False).ratio() >= 0.6
                       for old, new in zip(merged[-size:], lines[:size], strict=True)):
                    lines = lines[size:]
                    break
        merged.extend(lines)
    return "\n".join(merged)


def derived_audio_cut_window(
    segment_start_sample: int,
    segment_end_sample: int,
    *,
    master_sample_rate: int,
    derived_sample_rate: int,
    delay_samples: int,
    derived_samples: int,
) -> dict[str, int]:
    """Where a master-sample window sits inside one derived (separated) audio file.

    ``delay_samples`` is expressed in the derived file's own sample rate and is positive
    when the derived audio lags the master (``derived[n]`` carries master sample ``n - delay``).
    The cut therefore starts at the delayed position so the extracted chunk is back on the
    master clock; ``leading_pad_samples`` (derived samples) is what the sample mapping still
    has to remove, and is negative when clamping at the file start dropped part of the window.
    """
    if segment_end_sample <= segment_start_sample:
        raise ValueError("MV_AUDIO_SAMPLES_INVALID")
    if master_sample_rate <= 0 or derived_sample_rate <= 0:
        raise ValueError("MV_SAMPLE_MAPPING_INVALID")
    ratio = Fraction(derived_sample_rate, master_sample_rate)

    def _to_derived(sample: int) -> int:
        return int(round(Fraction(sample) * ratio))

    want_start = _to_derived(segment_start_sample) + int(delay_samples)
    want_end = _to_derived(segment_end_sample) + int(delay_samples)
    total = int(derived_samples)
    cut_start = max(0, min(total, want_start))
    cut_end = max(cut_start, min(total, want_end))
    return {
        "cut_start_sample": cut_start,
        "cut_end_sample": cut_end,
        "leading_pad_samples": want_start - cut_start,
        "usable": cut_end - cut_start >= max(1, _to_derived(segment_end_sample - segment_start_sample) // 2),
    }


def project_master_span_to_render_window(
    span_start_sample: int,
    span_end_sample: int,
    *,
    segment_start_sample: int,
    segment_end_sample: int,
    sample_rate: int,
    fps_num: int,
    fps_den: int,
    trim_start_frame: int = 0,
    render_frames: int | None = None,
    pad_audio_frames: int = 0,
    continuity_mode: str = "independent",
) -> dict[str, Any] | None:
    """Project a master-clock vocal/lyric span into one segment's physical H3 render window.

    Accounts for:
    - ``trim_start_frame`` (pre-roll frames for ``latent_hold`` / ``internal_cut``),
    - exact rational FPS frame duration,
    - ``pad_audio_frames`` (grid padding past ``segment_end_sample``),
    - separating the pinned/held opening zone ``[0, trim_start_s)`` from the live segment zone.
    """
    if sample_rate <= 0 or fps_num <= 0 or fps_den <= 0:
        return None
    fps = Fraction(fps_num, fps_den)
    pre_roll_frames = max(0, int(trim_start_frame))
    pre_roll_s = float(Fraction(pre_roll_frames, 1) / fps)
    pre_roll_samples = int(round(Fraction(pre_roll_frames * sample_rate, 1) / fps))
    pad_samples = int(round(Fraction(max(0, int(pad_audio_frames)) * sample_rate, 1) / fps))

    window_start_master = segment_start_sample - pre_roll_samples
    window_end_master = segment_end_sample + pad_samples

    # The driving slice starts on a rounded source sample and prepends silence if that
    # source position is negative. Upstream grid padding can put some of the 39 held
    # frames *after* this segment's delivery start.
    held = continuity_mode == "latent_hold" and pre_roll_frames > 0
    held_end_sample = (
        window_start_master + math.ceil(Fraction(MV_LATENT_HOLD_FRAMES * sample_rate, 1) / fps)
        if held else segment_start_sample
    )
    active_start = max(segment_start_sample, held_end_sample)
    inter_start = max(span_start_sample, active_start)
    inter_end = min(span_end_sample, segment_end_sample)
    if inter_end <= inter_start:
        pre_inter_start = max(span_start_sample, window_start_master)
        pre_inter_end = min(span_end_sample, active_start)
        if pre_roll_frames > 0 and pre_inter_end > pre_inter_start:
            local_start_s = max(0.0, (pre_inter_start - window_start_master) / float(sample_rate))
            local_end_s = max(local_start_s, (pre_inter_end - window_start_master) / float(sample_rate))
            return {
                "zone": "held_preroll" if held else "preroll",
                "in_held_latents": held,
                "master_start_sample": pre_inter_start,
                "master_end_sample": pre_inter_end,
                "local_start_s": round(local_start_s, 3),
                "local_end_s": round(local_end_s, 3),
                "segment_rel_start_s": round((pre_inter_start - segment_start_sample) / float(sample_rate), 3),
                "segment_rel_end_s": round((pre_inter_end - segment_start_sample) / float(sample_rate), 3),
                "trim_start_s": round(pre_roll_s, 3),
            }
        return None

    local_start_s = (inter_start - window_start_master) / float(sample_rate)
    local_end_s = (inter_end - window_start_master) / float(sample_rate)
    if render_frames is not None and render_frames > 0:
        max_render_s = float(Fraction(render_frames, 1) / fps)
        local_start_s = min(local_start_s, max_render_s)
        local_end_s = min(local_end_s, max_render_s)

    touches_preroll = pre_roll_frames > 0 and span_start_sample < segment_start_sample
    return {
        "zone": "active_segment",
        "in_held_latents": False,
        "continues_from_preroll": touches_preroll,
        "master_start_sample": inter_start,
        "master_end_sample": inter_end,
        "local_start_s": round(local_start_s, 3),
        "local_end_s": round(local_end_s, 3),
        "segment_rel_start_s": round((inter_start - segment_start_sample) / float(sample_rate), 3),
        "segment_rel_end_s": round((inter_end - segment_start_sample) / float(sample_rate), 3),
        "trim_start_s": round(pre_roll_s, 3),
        "window_end_master_sample": window_end_master,
    }


@dataclass(frozen=True)
class LrcCue:
    occurrence_id: str
    line_index: int
    text: str
    char_start: int
    char_end: int
    start_sample: int
    time_s: float
    raw_time_s: float
    end_sample: int | None = None
    end_is_inferred: bool = False
    source: str = "lrc_advisory"
    confidence: str = "advisory"
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "line_index": self.line_index,
            "text": self.text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "time_s": round(self.time_s, 3),
            "raw_time_s": round(self.raw_time_s, 3),
            "sample": self.start_sample,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "end_is_inferred": self.end_is_inferred,
            "source": self.source,
            "confidence": self.confidence,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class LrcDocument:
    raw_text: str
    metadata: dict[str, str]
    offset_ms: int
    cues: list[LrcCue]
    warnings: list[dict[str, Any]]
    is_lrc: bool


def parse_lrc_document(
    lyrics_text: str,
    *,
    sample_rate: int,
    decoded_samples: int,
) -> LrcDocument:
    """Parse LRC lyrics with offset, multi-timestamp expansion, metadata, and anomaly reporting.

    - Start-only LRC lines NEVER fabricate ``end_sample`` from the next line's start.
    - Repeated chorus lines (via multi-tags or duplicate lines) get distinct ``occurrence_id``s.
    - Out-of-bounds or malformed timestamps are flagged in ``warnings`` rather than dropped silently.
    """
    raw_text = lyrics_text or ""
    metadata: dict[str, str] = {}
    warnings: list[dict[str, Any]] = []
    offset_ms = 0

    if not raw_text or sample_rate <= 0 or decoded_samples <= 0:
        return LrcDocument(raw_text=raw_text, metadata={}, offset_ms=0, cues=[], warnings=[], is_lrc=False)

    duration_s = decoded_samples / float(sample_rate)
    line_records: list[tuple[int, int, int, str]] = []
    pos = 0
    for idx, raw_line in enumerate(raw_text.splitlines(keepends=True)):
        stripped = raw_line.strip()
        line_start = pos
        line_end = pos + len(raw_line.rstrip("\r\n"))
        pos += len(raw_line)
        if not stripped:
            continue
        meta_m = _LRC_META_RE.match(stripped)
        if meta_m and not _LRC_TS_RE.match(stripped):
            key = meta_m.group(1).strip().lower()
            val = meta_m.group(2).strip()
            metadata[key] = val
            if key == "offset":
                try:
                    offset_ms = int(float(val))
                except ValueError:
                    warnings.append({"code": "LRC_OFFSET_INVALID", "line_index": idx, "value": val})
            continue
        line_records.append((idx, line_start, line_end, raw_line.rstrip("\r\n")))

    raw_entries: list[dict[str, Any]] = []
    for idx, line_start, _line_end, line_text in line_records:
        stripped = line_text.strip()
        match = _LRC_LINE_RE.match(stripped)
        if not match:
            if "[" in stripped and "]" in stripped and re.search(r"\[\s*\d+\s*:", stripped):
                warnings.append({"code": "LRC_TIMESTAMP_MALFORMED", "line_index": idx, "text": stripped[:120]})
            continue
        ts_block, text = match.group(1), match.group(2).strip()
        text_offset_in_line = line_text.find(text) if text else len(line_text)
        char_start = line_start + max(0, text_offset_in_line)
        char_end = char_start + len(text)
        for ts_m in _LRC_TS_RE.finditer(ts_block):
            mins = int(ts_m.group(1))
            secs = int(ts_m.group(2))
            frac_str = ts_m.group(3) or "0"
            line_warns: list[str] = []
            if secs >= 60:
                line_warns.append("LRC_SECONDS_OVER_59")
                warnings.append({"code": "LRC_SECONDS_OVER_59", "line_index": idx, "timestamp": ts_m.group(0)})
            frac = int(frac_str) / (10 ** len(frac_str))
            raw_t_s = mins * 60.0 + secs + frac
            adj_t_s = raw_t_s - (offset_ms / 1000.0)
            if adj_t_s < 0.0:
                line_warns.append("LRC_TIMESTAMP_NEGATIVE")
                warnings.append({"code": "LRC_TIMESTAMP_NEGATIVE", "line_index": idx, "time_s": round(adj_t_s, 3)})
            if adj_t_s > duration_s:
                line_warns.append("LRC_TIMESTAMP_OUT_OF_BOUNDS")
                warnings.append(
                    {
                        "code": "LRC_TIMESTAMP_OUT_OF_BOUNDS",
                        "line_index": idx,
                        "time_s": round(adj_t_s, 3),
                        "duration_s": round(duration_s, 3),
                    }
                )
            clamped_t = max(0.0, min(duration_s, adj_t_s))
            sample_idx = max(0, min(decoded_samples, int(round(clamped_t * sample_rate))))
            raw_entries.append(
                {
                    "line_index": idx,
                    "text": text,
                    "char_start": char_start,
                    "char_end": char_end,
                    "start_sample": sample_idx,
                    "time_s": clamped_t,
                    "raw_time_s": raw_t_s,
                    "warnings": tuple(line_warns),
                }
            )

    raw_entries.sort(key=lambda item: (item["start_sample"], item["line_index"]))
    cues: list[LrcCue] = []
    for occ_idx, entry in enumerate(raw_entries, start=1):
        cues.append(
            LrcCue(
                occurrence_id=f"occ-{occ_idx:03d}",
                line_index=entry["line_index"],
                text=entry["text"],
                char_start=entry["char_start"],
                char_end=entry["char_end"],
                start_sample=entry["start_sample"],
                time_s=entry["time_s"],
                raw_time_s=entry["raw_time_s"],
                end_sample=None,
                end_is_inferred=False,
                warnings=entry["warnings"],
            )
        )
    return LrcDocument(
        raw_text=raw_text,
        metadata=metadata,
        offset_ms=offset_ms,
        cues=cues,
        warnings=warnings,
        is_lrc=bool(cues),
    )


@dataclass(frozen=True)
class LyricToken:
    token_index: int
    line_index: int
    line_id: str
    occurrence_id: str
    text: str
    normalized: str
    char_start: int
    char_end: int


@dataclass(frozen=True)
class LyricLineSpec:
    line_index: int
    line_id: str
    occurrence_id: str
    text: str
    char_start: int
    char_end: int
    token_indices: tuple[int, ...]
    lrc_anchor_sample: int | None = None


@dataclass(frozen=True)
class NormalizedLyricsDocument:
    raw_text: str
    raw_sha256: str
    is_lrc: bool
    lines: list[LyricLineSpec]
    tokens: list[LyricToken]
    lrc_warnings: list[dict[str, Any]] = field(default_factory=list)
    lrc_metadata: dict[str, str] = field(default_factory=dict)
    lrc_offset_ms: int = 0

    def slice_text_for_lines(self, start_line: int, end_line: int) -> str:
        return "\n".join(line.text for line in self.lines[start_line:end_line] if line.text.strip())


def normalize_lyrics_for_alignment(
    raw_text: str,
    *,
    sample_rate: int = 44100,
    decoded_samples: int = 0,
) -> NormalizedLyricsDocument:
    """Parse user lyrics (plain text or LRC) while preserving exact original character offsets."""
    source = raw_text or ""
    raw_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
    lrc_doc = (
        parse_lrc_document(source, sample_rate=sample_rate, decoded_samples=decoded_samples)
        if decoded_samples > 0
        else LrcDocument(raw_text=source, metadata={}, offset_ms=0, cues=[], warnings=[], is_lrc=False)
    )

    lines: list[LyricLineSpec] = []
    tokens: list[LyricToken] = []

    if lrc_doc.is_lrc:
        non_empty_cues = [c for c in lrc_doc.cues if c.text.strip()]
        for i, cue in enumerate(non_empty_cues):
            line_id = f"line-{i + 1:03d}"
            occ_id = cue.occurrence_id
            line_tok_indices: list[int] = []
            for m in _TOKEN_RE.finditer(cue.text):
                tok_text = m.group(0)
                tok_idx = len(tokens)
                tokens.append(
                    LyricToken(
                        token_index=tok_idx,
                        line_index=i,
                        line_id=line_id,
                        occurrence_id=occ_id,
                        text=tok_text,
                        normalized=tok_text.lower(),
                        char_start=cue.char_start + m.start(),
                        char_end=cue.char_start + m.end(),
                    )
                )
                line_tok_indices.append(tok_idx)
            lines.append(
                LyricLineSpec(
                    line_index=i,
                    line_id=line_id,
                    occurrence_id=occ_id,
                    text=cue.text,
                    char_start=cue.char_start,
                    char_end=cue.char_end,
                    token_indices=tuple(line_tok_indices),
                    lrc_anchor_sample=cue.start_sample,
                )
            )
    else:
        pos = 0
        line_no = 0
        for raw_line in source.splitlines(keepends=True):
            body = raw_line.rstrip("\r\n")
            stripped = body.strip()
            line_start = pos
            pos += len(raw_line)
            if not stripped:
                continue
            if _LRC_META_RE.match(stripped) and not _LRC_TS_RE.match(stripped):
                continue
            lead_ws = len(body) - len(body.lstrip())
            char_start = line_start + lead_ws
            char_end = char_start + len(stripped)
            line_id = f"line-{line_no + 1:03d}"
            occ_id = f"occ-{line_no + 1:03d}"
            line_tok_indices = []
            for m in _TOKEN_RE.finditer(stripped):
                tok_text = m.group(0)
                tok_idx = len(tokens)
                tokens.append(
                    LyricToken(
                        token_index=tok_idx,
                        line_index=line_no,
                        line_id=line_id,
                        occurrence_id=occ_id,
                        text=tok_text,
                        normalized=tok_text.lower(),
                        char_start=char_start + m.start(),
                        char_end=char_start + m.end(),
                    )
                )
                line_tok_indices.append(tok_idx)
            lines.append(
                LyricLineSpec(
                    line_index=line_no,
                    line_id=line_id,
                    occurrence_id=occ_id,
                    text=stripped,
                    char_start=char_start,
                    char_end=char_end,
                    token_indices=tuple(line_tok_indices),
                    lrc_anchor_sample=None,
                )
            )
            line_no += 1

    return NormalizedLyricsDocument(
        raw_text=source,
        raw_sha256=raw_sha,
        is_lrc=lrc_doc.is_lrc,
        lines=lines,
        tokens=tokens,
        lrc_warnings=lrc_doc.warnings,
        lrc_metadata=lrc_doc.metadata,
        lrc_offset_ms=lrc_doc.offset_ms,
    )


@dataclass(frozen=True)
class AudioChunkSpec:
    chunk_index: int
    start_sample: int
    end_sample: int
    keep_start_sample: int
    keep_end_sample: int

    def duration_s(self, sample_rate: int) -> float:
        return (self.end_sample - self.start_sample) / float(sample_rate)

    def to_dict(self, sample_rate: int) -> dict[str, Any]:
        return {
            "chunk_index": self.chunk_index,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "keep_start_sample": self.keep_start_sample,
            "keep_end_sample": self.keep_end_sample,
            "start_s": master_sample_to_seconds(self.start_sample, sample_rate),
            "end_s": master_sample_to_seconds(self.end_sample, sample_rate),
            "duration_s": round(self.duration_s(sample_rate), 3),
        }


def plan_audio_chunks(
    decoded_samples: int,
    sample_rate: int,
    *,
    target_chunk_s: float = DEFAULT_CHUNK_TARGET_S,
    overlap_s: float = DEFAULT_CHUNK_OVERLAP_S,
    max_chunk_s: float = DEFAULT_CHUNK_MAX_S,
) -> list[AudioChunkSpec]:
    """Plan overlapping chunks strictly within SDK duration limits on the master sample clock."""
    if decoded_samples <= 0 or sample_rate <= 0:
        raise ValueError("MV_AUDIO_SAMPLES_INVALID")
    capped_max_s = min(float(max_chunk_s), MAX_SDK_AUDIO_S - 5.0)
    eff_target_s = max(15.0, min(float(target_chunk_s), capped_max_s))
    eff_overlap_s = max(0.0, min(float(overlap_s), eff_target_s * 0.4))

    max_samples = int(round(capped_max_s * sample_rate))
    if decoded_samples <= max_samples:
        return [
            AudioChunkSpec(
                chunk_index=0,
                start_sample=0,
                end_sample=decoded_samples,
                keep_start_sample=0,
                keep_end_sample=decoded_samples,
            )
        ]

    chunk_len = int(round(eff_target_s * sample_rate))
    overlap_len = int(round(eff_overlap_s * sample_rate))
    stride = max(sample_rate * 5, chunk_len - overlap_len)

    raw_ranges: list[tuple[int, int]] = []
    cursor = 0
    while cursor < decoded_samples:
        end = min(decoded_samples, cursor + chunk_len)
        if raw_ranges and (end - cursor) < sample_rate * 15 and (end - raw_ranges[-1][0]) <= max_samples:
            raw_ranges[-1] = (raw_ranges[-1][0], end)
            break
        raw_ranges.append((cursor, end))
        if end >= decoded_samples:
            break
        cursor += stride

    chunks: list[AudioChunkSpec] = []
    for idx, (s, e) in enumerate(raw_ranges):
        keep_s = 0 if idx == 0 else (raw_ranges[idx - 1][1] + s) // 2
        keep_e = decoded_samples if idx == len(raw_ranges) - 1 else (e + raw_ranges[idx + 1][0]) // 2
        chunks.append(
            AudioChunkSpec(
                chunk_index=idx,
                start_sample=s,
                end_sample=e,
                keep_start_sample=keep_s,
                keep_end_sample=keep_e,
            )
        )
    return chunks


@dataclass(frozen=True)
class ChunkLyricsAssignment:
    chunk_index: int
    line_indices: tuple[int, ...]
    token_start: int
    token_end: int
    align_text: str
    method: str
    match_ratio: float | None = None
    warnings: tuple[str, ...] = ()


def _tokenize_plain(text: str) -> list[str]:
    return [m.group(0).lower() for m in _TOKEN_RE.finditer(text or "")]


def _line_token_bounds(doc: NormalizedLyricsDocument, selected: Sequence[int]) -> tuple[int, int]:
    """Token range of the first to the last token-bearing line of ``selected``."""
    token_bearing = [i for i in selected if doc.lines[i].token_indices]
    if not token_bearing:
        return 0, 0
    return doc.lines[token_bearing[0]].token_indices[0], doc.lines[token_bearing[-1]].token_indices[-1] + 1


def assign_lyrics_to_chunks(
    doc: NormalizedLyricsDocument,
    chunks: list[AudioChunkSpec],
    *,
    sample_rate: int,
    chunk_asr_texts: dict[int, str] | None = None,
    lrc_lead_margin_s: float = 1.0,
) -> tuple[list[ChunkLyricsAssignment], list[dict[str, Any]]]:
    """Assign each audio chunk its local lyrics slice without repeating the whole song into every window."""
    warnings: list[dict[str, Any]] = []
    if not doc.lines:
        return [], warnings

    def _bounded(text: str, chunk_index: int) -> str:
        bounded, truncated = truncate_at_line_boundary(text, MAX_SDK_TEXT_CHARS)
        if truncated:
            warnings.append({"code": "LYRICS_TRUNCATED_FOR_SDK_CHAR_LIMIT", "chunk_index": chunk_index})
        return bounded

    if len(chunks) == 1:
        text = _bounded(doc.slice_text_for_lines(0, len(doc.lines)), 0)
        tok_start, tok_end = _line_token_bounds(doc, tuple(range(len(doc.lines))))
        return [
            ChunkLyricsAssignment(
                chunk_index=0,
                line_indices=tuple(range(len(doc.lines))),
                token_start=tok_start,
                token_end=tok_end,
                align_text=text,
                method="single_chunk_full",
                match_ratio=1.0,
            )
        ], warnings

    if doc.is_lrc and all(line.lrc_anchor_sample is not None for line in doc.lines):
        # A line is handed to a chunk only where its own start can be heard: from a little
        # before the chunk start (LRC anchors drift by a few hundred milliseconds) up to the
        # chunk end.  A line that starts after the chunk end is not in that audio at all; a
        # wider margin made the aligner park those words on unrelated audio, and the parked
        # words then won the cross-chunk merge and moved the line by several seconds.
        lead_margin_samples = int(round(max(0.0, lrc_lead_margin_s) * sample_rate))
        assignments: list[ChunkLyricsAssignment] = []
        for chunk in chunks:
            lo = max(0, chunk.start_sample - lead_margin_samples)
            hi = chunk.end_sample
            selected = [
                line.line_index
                for line in doc.lines
                if line.lrc_anchor_sample is not None and lo <= line.lrc_anchor_sample < hi
            ]
            if not selected:
                assignments.append(
                    ChunkLyricsAssignment(
                        chunk_index=chunk.chunk_index,
                        line_indices=(),
                        token_start=0,
                        token_end=0,
                        align_text="",
                        method="lrc_anchor_empty",
                        match_ratio=None,
                    )
                )
                continue
            tok_start, tok_end = _line_token_bounds(doc, selected)
            assignments.append(
                ChunkLyricsAssignment(
                    chunk_index=chunk.chunk_index,
                    line_indices=tuple(selected),
                    token_start=tok_start,
                    token_end=tok_end,
                    align_text=_bounded("\n".join(doc.lines[i].text for i in selected), chunk.chunk_index),
                    method="lrc_anchor",
                    match_ratio=1.0,
                )
            )
        return assignments, warnings

    user_norm = [t.normalized for t in doc.tokens]
    total_tokens = len(user_norm)
    assignments = []
    if chunk_asr_texts and total_tokens > 0:
        cursor = 0
        for chunk in chunks:
            asr_tokens = _tokenize_plain(chunk_asr_texts.get(chunk.chunk_index, ""))
            if not asr_tokens:
                assignments.append(
                    ChunkLyricsAssignment(
                        chunk_index=chunk.chunk_index,
                        line_indices=(),
                        token_start=cursor,
                        token_end=cursor,
                        align_text="",
                        method="asr_empty_chunk",
                        match_ratio=0.0,
                    )
                )
                continue
            back_pad = min(cursor, max(12, len(asr_tokens) // 3))
            search_lo = max(0, cursor - back_pad)
            expected_span = max(len(asr_tokens) * 2, total_tokens // max(1, len(chunks)) * 2)
            search_hi = min(total_tokens, search_lo + expected_span + 40)
            window_tokens = user_norm[search_lo:search_hi]
            matcher = SequenceMatcher(None, asr_tokens, window_tokens, autojunk=False)
            blocks = [b for b in matcher.get_matching_blocks() if b.size >= 2]
            if not blocks:
                blocks = [b for b in matcher.get_matching_blocks() if b.size >= 1]
            matched_chars = sum(b.size for b in blocks)
            ratio = matched_chars / float(max(1, len(asr_tokens)))
            if not blocks or ratio < 0.2:
                warnings.append(
                    {
                        "code": "CHUNK_LYRICS_UNMATCHED",
                        "chunk_index": chunk.chunk_index,
                        "match_ratio": round(ratio, 3),
                    }
                )
                assignments.append(
                    ChunkLyricsAssignment(
                        chunk_index=chunk.chunk_index,
                        line_indices=(),
                        token_start=cursor,
                        token_end=cursor,
                        align_text="",
                        method="asr_unmatched",
                        match_ratio=round(ratio, 3),
                        warnings=("CHUNK_LYRICS_UNMATCHED",),
                    )
                )
                continue

            tok_lo = search_lo + blocks[0].b
            tok_hi = search_lo + blocks[-1].b + blocks[-1].size
            start_line = doc.tokens[tok_lo].line_index
            end_line = doc.tokens[min(total_tokens - 1, max(tok_lo, tok_hi - 1))].line_index
            selected = tuple(range(start_line, end_line + 1))
            full_tok_start, full_tok_end = _line_token_bounds(doc, selected)
            cursor = max(cursor, tok_hi)
            chunk_warns_b: list[str] = []
            if ratio < 0.55:
                chunk_warns_b.append("CHUNK_LYRICS_PARTIAL_MATCH")
                warnings.append(
                    {
                        "code": "CHUNK_LYRICS_PARTIAL_MATCH",
                        "chunk_index": chunk.chunk_index,
                        "match_ratio": round(ratio, 3),
                    }
                )
            # The same words sung again (a repeated chorus) can match more than one place in the
            # search window.  SequenceMatcher then picks one occurrence arbitrarily, which is how a
            # whole chorus shifts by one repetition, so say so instead of trusting it silently.
            equivalent = _repeated_match_positions(asr_tokens, window_tokens, blocks)
            if equivalent > 1:
                chunk_warns_b.append("CHUNK_LYRICS_REPEAT_AMBIGUOUS")
                warnings.append(
                    {
                        "code": "CHUNK_LYRICS_REPEAT_AMBIGUOUS",
                        "chunk_index": chunk.chunk_index,
                        "candidate_positions": equivalent,
                    }
                )
            assignments.append(
                ChunkLyricsAssignment(
                    chunk_index=chunk.chunk_index,
                    line_indices=selected,
                    token_start=full_tok_start,
                    token_end=full_tok_end,
                    align_text=_bounded("\n".join(doc.lines[i].text for i in selected), chunk.chunk_index),
                    method="asr_monotone_match",
                    match_ratio=round(ratio, 3),
                    warnings=tuple(chunk_warns_b),
                )
            )
        return assignments, warnings

    warnings.append({"code": "MULTI_CHUNK_UNANCHORED_PARTITION"})
    n_lines = len(doc.lines)
    n_chunks = len(chunks)
    for idx, _chunk in enumerate(chunks):
        lo = max(0, int(idx * n_lines / n_chunks) - (1 if idx > 0 else 0))
        hi = min(n_lines, int((idx + 1) * n_lines / n_chunks) + (1 if idx < n_chunks - 1 else 0))
        selected = tuple(range(lo, hi))
        if not selected:
            assignments.append(
                ChunkLyricsAssignment(
                    chunk_index=idx,
                    line_indices=(),
                    token_start=0,
                    token_end=0,
                    align_text="",
                    method="proportional_empty",
                    warnings=("MULTI_CHUNK_UNANCHORED_PARTITION",),
                )
            )
            continue
        tok_s, tok_e = _line_token_bounds(doc, selected)
        assignments.append(
            ChunkLyricsAssignment(
                chunk_index=idx,
                line_indices=selected,
                token_start=tok_s,
                token_end=tok_e,
                align_text=_bounded("\n".join(doc.lines[i].text for i in selected), idx),
                method="proportional_fallback",
                warnings=("MULTI_CHUNK_UNANCHORED_PARTITION",),
            )
        )
    return assignments, warnings


def _repeated_match_positions(asr_tokens: list[str], window_tokens: list[str], blocks: list[Any]) -> int:
    """How many distinct places in ``window_tokens`` reproduce the recognised run equally well.

    ``1`` means the placement is unique.  A repeated chorus makes the same words match at
    several offsets; only the count is reported, the decision itself stays monotone.
    """
    if not asr_tokens or len(window_tokens) < 4:
        return 1
    covered: list[str] = []
    for block in blocks:
        covered.extend(asr_tokens[block.a : block.a + block.size])
    if len(covered) < 4:
        return 1
    separator = "\x00"
    haystack = separator.join(window_tokens)
    needle = separator.join(covered)
    positions = 0
    start = 0
    while positions < 6:
        found = haystack.find(needle, start)
        if found < 0:
            break
        end = found + len(needle)
        if (found == 0 or haystack[found - 1] == separator) and (
            end == len(haystack) or haystack[end] == separator
        ):
            positions += 1
        start = found + 1
    return max(1, positions)


def match_chunk_words_to_tokens(
    raw_words: list[dict[str, Any]],
    doc: NormalizedLyricsDocument,
    assignment: ChunkLyricsAssignment,
    mapping: AudioSampleMapping,
) -> list[dict[str, Any]]:
    """Map one chunk's aligner word timestamps onto exact ``NormalizedLyricsDocument`` tokens."""
    if not raw_words or not assignment.line_indices:
        return []
    target_tokens = [
        doc.tokens[idx]
        for line_idx in assignment.line_indices
        for idx in doc.lines[line_idx].token_indices
    ]
    if not target_tokens:
        return []

    expanded_words: list[dict[str, Any]] = []
    for w in raw_words:
        w_text = str(w.get("text") or "").strip()
        w_start = float(w.get("start_time", 0.0))
        w_end = float(w.get("end_time", w_start))
        sub_tokens = [m.group(0) for m in _TOKEN_RE.finditer(w_text)]
        if not sub_tokens:
            continue
        if len(sub_tokens) == 1:
            expanded_words.append(
                {"text": sub_tokens[0], "norm": sub_tokens[0].lower(), "start_time": w_start, "end_time": w_end}
            )
        else:
            dur = max(0.0, w_end - w_start)
            step = dur / float(len(sub_tokens))
            for sub_i, sub_tok in enumerate(sub_tokens):
                expanded_words.append(
                    {
                        "text": sub_tok,
                        "norm": sub_tok.lower(),
                        "start_time": w_start + sub_i * step,
                        "end_time": w_start + (sub_i + 1) * step,
                    }
                )

    if not expanded_words:
        return []

    target_norms = [t.normalized for t in target_tokens]
    word_norms = [w["norm"] for w in expanded_words]
    matcher = SequenceMatcher(None, target_norms, word_norms, autojunk=False)
    aligned: list[dict[str, Any]] = []
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            tok = target_tokens[block.a + offset]
            w = expanded_words[block.b + offset]
            s_sample = analysis_seconds_to_master_sample(w["start_time"], mapping, round_mode="floor")
            e_sample = analysis_seconds_to_master_sample(w["end_time"], mapping, round_mode="ceil")
            aligned.append(
                {
                    "token_index": tok.token_index,
                    "line_index": tok.line_index,
                    "line_id": tok.line_id,
                    "occurrence_id": tok.occurrence_id,
                    "text": tok.text,
                    "char_start": tok.char_start,
                    "char_end": tok.char_end,
                    "start_sample": s_sample,
                    "end_sample": e_sample,
                    "chunk_index": assignment.chunk_index,
                    "chunk_start_sample": int(mapping.master_start_sample),
                    "chunk_end_sample": int(
                        mapping.master_end_sample
                        if mapping.master_end_sample is not None
                        else mapping.master_decoded_samples
                    ),
                    "keep_start_sample": mapping.keep_start_sample,
                    "keep_end_sample": mapping.keep_end_sample,
                    "origin": "forced_alignment",
                }
            )
    return aligned


def merge_chunk_word_alignments(
    per_chunk_aligned: list[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Deduplicate overlapping chunk token alignments by global ``(occurrence_id, token_index)``.

    A token that two chunks both timed is kept from the chunk that owns its keep range.  When
    neither or both own it, the version farther from its chunk's edges wins: words the aligner
    had to park at a chunk boundary (their line is cut there) sit at the very edge, while the
    neighbouring chunk timed the same word well inside its audio.
    """
    chosen: dict[tuple[str, int], tuple[tuple[int, int], dict[str, Any]]] = {}
    for chunk_items in per_chunk_aligned:
        for item in chunk_items:
            key = (str(item["occurrence_id"]), int(item["token_index"]))
            mid = (int(item["start_sample"]) + int(item["end_sample"])) // 2
            ks = item.get("keep_start_sample")
            ke = item.get("keep_end_sample")
            in_keep = 1 if (ks is None or ke is None or ks <= mid <= ke) else 0
            chunk_start = int(item.get("chunk_start_sample", 0))
            chunk_end = int(item.get("chunk_end_sample", 0))
            edge_distance = max(0, min(mid - chunk_start, chunk_end - mid))
            rank = (in_keep, edge_distance)
            prev = chosen.get(key)
            if prev is None or rank > prev[0]:
                chosen[key] = (rank, item)
    result = [pair[1] for pair in chosen.values()]
    result.sort(key=lambda item: int(item["token_index"]))
    return result


def aggregate_words_to_lines(
    doc: NormalizedLyricsDocument,
    aligned_tokens: list[dict[str, Any]],
    *,
    sample_rate: int,
    decoded_samples: int,
    vocal_activity_intervals: list[tuple[int, int]] | None = None,
    fps_num: int = 24,
    fps_den: int = 1,
    origin: str = "forced_alignment",
) -> dict[str, Any]:
    """Aggregate aligned tokens strictly by user lines & char offsets, flagging real anomalies."""
    by_line: dict[int, list[dict[str, Any]]] = {}
    for item in aligned_tokens:
        by_line.setdefault(int(item["line_index"]), []).append(item)

    lines_out: list[dict[str, Any]] = []
    quality_warnings: list[dict[str, Any]] = []
    aligned_count = 0
    anomaly_line_count = 0
    prev_line_end: int | None = None

    for line in doc.lines:
        items = sorted(by_line.get(line.line_index, []), key=lambda x: int(x["token_index"]))
        line_warnings: list[str] = []
        expected_tok_count = len(line.token_indices)
        matched_tok_count = len(items)
        coverage = (matched_tok_count / float(expected_tok_count)) if expected_tok_count > 0 else 0.0

        words_payload: list[dict[str, Any]] = []
        prev_tok_end: int | None = None
        stacked_count = 0
        for w_idx, w in enumerate(items):
            s = int(w["start_sample"])
            e = int(w["end_sample"])
            w_warns: list[str] = []
            if e <= s:
                w_warns.append("zero_duration")
                if "zero_duration" not in line_warnings:
                    line_warnings.append("zero_duration")
            if s < 0 or e > decoded_samples:
                w_warns.append("out_of_bounds")
                if "out_of_bounds" not in line_warnings:
                    line_warnings.append("out_of_bounds")
            if prev_tok_end is not None and s < prev_tok_end:
                w_warns.append("non_monotonic")
                if "non_monotonic" not in line_warnings:
                    line_warnings.append("non_monotonic")
            if prev_tok_end is not None and abs(e - prev_tok_end) <= max(1, int(sample_rate * 0.015)):
                stacked_count += 1
            prev_tok_end = e
            words_payload.append(
                {
                    "word_id": f"{line.line_id}-w{w_idx + 1:03d}",
                    "token_index": int(w["token_index"]),
                    "text": w["text"],
                    "char_start": int(w["char_start"]),
                    "char_end": int(w["char_end"]),
                    "start_sample": s,
                    "end_sample": e,
                    "start_s": master_sample_to_seconds(s, sample_rate),
                    "end_s": master_sample_to_seconds(e, sample_rate),
                    "origin": w.get("origin", origin),
                    "warnings": w_warns,
                }
            )

        if stacked_count >= 3:
            line_warnings.append("stacked_tokens")

        if not items:
            line_warnings.append("unmatched_line")
            anomaly_line_count += 1
            quality_warnings.append({"code": "UNMATCHED_LINE", "line_id": line.line_id, "text": line.text})
            lines_out.append(
                {
                    "line_id": line.line_id,
                    "occurrence_id": line.occurrence_id,
                    "text": line.text,
                    "char_start": line.char_start,
                    "char_end": line.char_end,
                    "start_sample": line.lrc_anchor_sample,
                    "end_sample": None,
                    "start_s": (
                        master_sample_to_seconds(line.lrc_anchor_sample, sample_rate)
                        if line.lrc_anchor_sample is not None
                        else None
                    ),
                    "end_s": None,
                    "start_frame": (
                        sample_to_frame(line.lrc_anchor_sample, sample_rate, fps_num, fps_den)
                        if line.lrc_anchor_sample is not None
                        else None
                    ),
                    "end_frame": None,
                    "words": [],
                    "coverage": 0.0,
                    "origin": "lrc_anchor_only" if line.lrc_anchor_sample is not None else "unaligned",
                    "warnings": line_warnings,
                    "held_tail_suggestion_sample": None,
                    "user_overridden": False,
                }
            )
            continue

        valid_starts = [w["start_sample"] for w in words_payload]
        valid_ends = [w["end_sample"] for w in words_payload]
        line_start = valid_starts[0]
        line_end = valid_ends[-1]
        if line_end <= line_start and "zero_duration" not in line_warnings:
            line_warnings.append("zero_duration")
        if prev_line_end is not None and line_start < prev_line_end:
            line_warnings.append("line_non_monotonic")
        if coverage < 0.6:
            line_warnings.append("low_coverage")
        prev_line_end = line_end

        if line_warnings:
            anomaly_line_count += 1
            quality_warnings.append(
                {"code": "LINE_ALIGNMENT_ANOMALY", "line_id": line.line_id, "warnings": list(line_warnings)}
            )
        else:
            aligned_count += 1

        lines_out.append(
            {
                "line_id": line.line_id,
                "occurrence_id": line.occurrence_id,
                "text": line.text,
                "char_start": line.char_start,
                "char_end": line.char_end,
                "start_sample": line_start,
                "end_sample": line_end,
                "start_s": master_sample_to_seconds(line_start, sample_rate),
                "end_s": master_sample_to_seconds(line_end, sample_rate),
                "start_frame": sample_to_frame(line_start, sample_rate, fps_num, fps_den),
                "end_frame": sample_to_frame(line_end, sample_rate, fps_num, fps_den),
                "words": words_payload,
                "coverage": round(coverage, 4),
                "origin": origin,
                "warnings": line_warnings,
                "held_tail_suggestion_sample": None,
                "user_overridden": False,
            }
        )

    if vocal_activity_intervals:
        for idx, line_row in enumerate(lines_out):
            le = line_row.get("end_sample")
            ls = line_row.get("start_sample")
            if ls is None or le is None or le <= ls:
                continue
            next_start = decoded_samples
            for nxt in lines_out[idx + 1 :]:
                if nxt.get("start_sample") is not None:
                    next_start = int(nxt["start_sample"])
                    break
            for va_s, va_e in vocal_activity_intervals:
                if va_s <= le < va_e:
                    suggested = min(va_e, next_start)
                    if suggested - le >= int(sample_rate * 0.25):
                        line_row["held_tail_suggestion_sample"] = suggested
                        line_row["held_tail_suggestion_s"] = master_sample_to_seconds(suggested, sample_rate)
                    break

    total_lines = len(doc.lines)
    return {
        "lines": lines_out,
        "summary": {
            "total_lines": total_lines,
            "aligned_clean_lines": aligned_count,
            "aligned_any_lines": sum(1 for row in lines_out if row["words"]),
            "anomaly_lines": anomaly_line_count,
            "coverage_ratio": round(
                (sum(1 for row in lines_out if row["words"]) / float(total_lines)) if total_lines else 0.0, 4
            ),
        },
        "warnings": quality_warnings,
    }


def _reject_picture_tag_identity(value: Any, field_name: str) -> None:
    text = str(value or "").strip()
    if text and _PICTURE_TAG_RE.search(text):
        raise ValueError(f"MV_IDENTITY_LABEL_FORBIDDEN:{field_name}")


def canonicalize_music_performance(
    payload: dict[str, Any],
    *,
    master_sha256: str,
    sample_rate: int,
    decoded_samples: int,
) -> dict[str, Any]:
    """Validate and canonicalize an adopted ``music_performance_json`` snapshot."""
    if not isinstance(payload, dict):
        raise ValueError("MV_MUSIC_PERFORMANCE_INVALID")

    valid_roles = {"lead", "harmony", "unison", "overlap", "adlib", "instrumental", "unknown"}

    raw_lines = payload.get("lyric_lines") or []
    clean_lines: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            continue
        s = raw.get("start_sample")
        e = raw.get("end_sample")
        if s is not None and e is not None:
            si, ei = int(s), int(e)
            if si < 0 or ei > decoded_samples or ei <= si:
                raise ValueError("MV_LYRIC_LINE_SPAN_INVALID")
        else:
            si = int(s) if s is not None else None
            ei = int(e) if e is not None else None
        clean_words: list[dict[str, Any]] = []
        for w_idx, rw in enumerate(raw.get("words") or []):
            if not isinstance(rw, dict):
                continue
            ws, we = int(rw.get("start_sample", 0)), int(rw.get("end_sample", 0))
            if ws < 0 or we > decoded_samples or we < ws:
                raise ValueError("MV_LYRIC_WORD_SPAN_INVALID")
            clean_words.append(
                {
                    "word_id": str(rw.get("word_id") or f"w-{idx + 1:03d}-{w_idx + 1:03d}"),
                    "text": str(rw.get("text") or ""),
                    "char_start": int(rw.get("char_start", 0)),
                    "char_end": int(rw.get("char_end", 0)),
                    "start_sample": ws,
                    "end_sample": we,
                    "origin": str(rw.get("origin") or "user_corrected"),
                }
            )
        clean_lines.append(
            {
                "line_id": str(raw.get("line_id") or f"line-{idx + 1:03d}"),
                "occurrence_id": str(raw.get("occurrence_id") or f"occ-{idx + 1:03d}"),
                "text": str(raw.get("text") or ""),
                "char_start": int(raw.get("char_start", 0)),
                "char_end": int(raw.get("char_end", 0)),
                "start_sample": si,
                "end_sample": ei,
                "words": clean_words,
                "origin": str(raw.get("origin") or "user_adopted"),
                "warnings": [str(x) for x in (raw.get("warnings") or [])],
                "user_overridden": bool(raw.get("user_overridden", False)),
            }
        )

    raw_spans = payload.get("vocal_spans") or []
    clean_spans: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_spans):
        if not isinstance(raw, dict):
            continue
        si, ei = int(raw.get("start_sample", -1)), int(raw.get("end_sample", -1))
        if si < 0 or ei > decoded_samples or ei <= si:
            raise ValueError("MV_VOCAL_SPAN_INVALID")
        role = str(raw.get("vocal_role") or "lead").strip().lower()
        if role not in valid_roles:
            raise ValueError(f"MV_VOCAL_ROLE_INVALID:{role}")
        singer_ids: list[str] = []
        for sid in raw.get("singer_ids") or []:
            s_clean = str(sid).strip()
            if not s_clean:
                continue
            _reject_picture_tag_identity(s_clean, "singer_id")
            if s_clean not in singer_ids:
                singer_ids.append(s_clean)
        clean_spans.append(
            {
                "span_id": str(raw.get("span_id") or f"vocal-{idx + 1:03d}"),
                "start_sample": si,
                "end_sample": ei,
                "singer_ids": singer_ids,
                "vocal_role": role,
                # An empty singer list means "not attributed", never "instrumental": only the
                # explicit ``instrumental`` role or a user decision says that nobody sings.
                "uncertainty_reason": (str(raw["uncertainty_reason"]) if raw.get("uncertainty_reason") else None),
                "overlap_suspected": bool(raw.get("overlap_suspected", False)),
                "cluster_id": (str(raw["cluster_id"]) if raw.get("cluster_id") else None),
                "origin": str(raw.get("origin") or "user_adopted"),
                "user_overridden": bool(raw.get("user_overridden", False)),
            }
        )
    clean_spans.sort(key=lambda item: (item["start_sample"], item["end_sample"], item["span_id"]))

    raw_cast = payload.get("singer_cast_map") or {}
    clean_cast: dict[str, dict[str, Any]] = {}
    if isinstance(raw_cast, dict):
        for singer_id, entry in raw_cast.items():
            sid = str(singer_id).strip()
            if not sid or not isinstance(entry, dict):
                continue
            _reject_picture_tag_identity(sid, "singer_cast_map_key")
            role_mode = str(entry.get("role_mode") or "on_screen").strip().lower()
            if role_mode not in {"on_screen", "off_screen", "unassigned"}:
                role_mode = "unassigned"
            target = entry.get("target")
            clean_target = None
            if isinstance(target, dict):
                src = str(target.get("source") or "asset").strip().lower()
                asset_id = str(target.get("asset_id") or "").strip() or None
                lib_ver_id = str(target.get("library_version_id") or "").strip() or None
                entity_id = str(target.get("entity_id") or "").strip() or None
                for field_name, val in (
                    ("asset_id", asset_id),
                    ("library_version_id", lib_ver_id),
                    ("entity_id", entity_id),
                ):
                    _reject_picture_tag_identity(val, field_name)
                if asset_id or lib_ver_id or entity_id:
                    clean_target = {
                        "source": "library" if src == "library" else "asset",
                        **({"asset_id": asset_id} if asset_id else {}),
                        **({"library_version_id": lib_ver_id} if lib_ver_id else {}),
                        **({"entity_id": entity_id} if entity_id else {}),
                        "name": str(target.get("name") or "").strip(),
                    }
            clean_cast[sid] = {
                "label": str(entry.get("label") or sid).strip(),
                "role_mode": role_mode,
                "target": clean_target,
                "cluster_ids": [str(c).strip() for c in (entry.get("cluster_ids") or []) if str(c).strip()],
                **(
                    {"anchor_reference": entry["anchor_reference"]}
                    if isinstance(entry.get("anchor_reference"), dict)
                    else {}
                ),
            }

    return {
        "schema_version": MV_PERFORMANCE_SCHEMA_VERSION,
        "master_sha256": str(master_sha256),
        "sample_rate": int(sample_rate),
        "decoded_samples": int(decoded_samples),
        "source_analysis_id": (str(payload["source_analysis_id"]) if payload.get("source_analysis_id") else None),
        "lyrics_source_text": str(payload.get("lyrics_source_text") or ""),
        "lyrics_source_sha256": hashlib.sha256(
            str(payload.get("lyrics_source_text") or "").encode("utf-8")
        ).hexdigest(),
        "lyrics_origin": str(payload.get("lyrics_origin") or "user_adopted"),
        "lyric_lines": clean_lines,
        "vocal_spans": clean_spans,
        "singer_cast_map": clean_cast,
        "adopted_by": str(payload.get("adopted_by") or "local-user"),
        "adopted_at": str(payload.get("adopted_at") or ""),
    }


def canonicalize_segment_performance_plan(
    plan: dict[str, Any] | None,
    *,
    segment_start_sample: int,
    segment_end_sample: int,
) -> dict[str, Any] | None:
    """Validate and canonicalize per-segment ``performance_plan_json`` (visual staging intent).

    This is the director's decision for one shot, kept apart from who objectively sings:
    ``on_screen_refs`` limits which bound characters are in frame, ``singing_assignments``
    is an explicit per-interval lip-sync casting, ``listener_refs`` names who listens, and
    ``off_screen_singer_ids`` keeps a voice off screen in this shot.
    """
    if plan is None:
        return None
    if not isinstance(plan, dict):
        raise ValueError("MV_PERFORMANCE_PLAN_INVALID")

    def _clean_ref(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        src = str(raw.get("source") or "asset").strip().lower()
        asset_id = str(raw.get("asset_id") or "").strip() or None
        lib_ver_id = str(raw.get("library_version_id") or "").strip() or None
        entity_id = str(raw.get("entity_id") or "").strip() or None
        for fname, val in (("asset_id", asset_id), ("library_version_id", lib_ver_id), ("entity_id", entity_id)):
            _reject_picture_tag_identity(val, fname)
        if not (asset_id or lib_ver_id or entity_id):
            return None
        return {
            "source": "library" if src == "library" else "asset",
            **({"asset_id": asset_id} if asset_id else {}),
            **({"library_version_id": lib_ver_id} if lib_ver_id else {}),
            **({"entity_id": entity_id} if entity_id else {}),
            "name": str(raw.get("name") or "").strip(),
        }

    on_screen = [r for r in (_clean_ref(x) for x in (plan.get("on_screen_refs") or [])) if r is not None]
    listeners = [r for r in (_clean_ref(x) for x in (plan.get("listener_refs") or [])) if r is not None]
    off_screen: list[str] = []
    for sid in plan.get("off_screen_singer_ids") or []:
        s_clean = str(sid).strip()
        if s_clean:
            _reject_picture_tag_identity(s_clean, "off_screen_singer_id")
            if s_clean not in off_screen:
                off_screen.append(s_clean)

    valid_roles = {"lead", "harmony", "unison", "overlap", "adlib", "instrumental", "unknown"}
    assignments: list[dict[str, Any]] = []
    for raw in plan.get("singing_assignments") or []:
        if not isinstance(raw, dict):
            continue
        si = int(raw.get("start_sample", segment_start_sample))
        ei = int(raw.get("end_sample", segment_end_sample))
        si = max(segment_start_sample, min(segment_end_sample, si))
        ei = max(segment_start_sample, min(segment_end_sample, ei))
        if ei <= si:
            continue
        target = _clean_ref(raw.get("target"))
        singer_id = str(raw.get("singer_id") or "").strip() or None
        if singer_id:
            _reject_picture_tag_identity(singer_id, "singer_id")
        role = str(raw.get("vocal_role") or "lead").strip().lower()
        if role not in valid_roles:
            raise ValueError(f"MV_VOCAL_ROLE_INVALID:{role}")
        assignments.append(
            {
                "start_sample": si,
                "end_sample": ei,
                "singer_id": singer_id,
                "target": target,
                "vocal_role": role,
                "origin": str(raw.get("origin") or "user_adopted"),
                "user_overridden": bool(raw.get("user_overridden", False)),
            }
        )
    assignments.sort(key=lambda item: (item["start_sample"], item["end_sample"], str(item.get("singer_id") or "")))

    result = {
        "on_screen_refs": on_screen,
        "singing_assignments": assignments,
        "listener_refs": listeners,
        "off_screen_singer_ids": off_screen,
    }
    if "dance_director" in plan:
        from shine.mv.dance import DANCE_PLAN_KEY, canonical_dance_plan

        dance = canonical_dance_plan(plan[DANCE_PLAN_KEY], segment_start_sample, segment_end_sample)
        if dance:
            result[DANCE_PLAN_KEY] = dance
    return result
