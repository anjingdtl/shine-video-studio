"""Single authoritative delivery format contract shared across 7-stage, 4-stage, and MV.

Every final delivery reel defaults to pure lossless Matroska (``.mkv``,
``libx264 -crf 0`` + lossless audio) so assembly never adds lossy generational
degradation on top of H3 renders.  Users may optionally export a broadcast
editing master in Apple ProRes 422 HQ (``.mov``, ``prores_ks -profile:v 3`` +
24-bit PCM).

When subtitles are burned in, intermediate normalization writes lossless
Matroska (``LOSSLESS_INTERMEDIATE_VIDEO_ARGS``) so the final target codec runs
at most once (zero lossy generations for ``lossless_mkv``, single ProRes pass
for ``prores_mov``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

DELIVERY_FORMAT_LOSSLESS_MKV = "lossless_mkv"
DELIVERY_FORMAT_PRORES_MOV = "prores_mov"
DEFAULT_DELIVERY_FORMAT = DELIVERY_FORMAT_LOSSLESS_MKV
DELIVERY_FORMATS: tuple[str, ...] = (
    DELIVERY_FORMAT_LOSSLESS_MKV,
    DELIVERY_FORMAT_PRORES_MOV,
)

# Lossless intermediate video codec used between per-clip normalization and
# subtitle burn-in so no clip is ever lossily encoded twice.
LOSSLESS_INTERMEDIATE_VIDEO_ARGS: tuple[str, ...] = (
    "-c:v",
    "libx264",
    "-crf",
    "0",
    "-preset",
    "ultrafast",
    "-pix_fmt",
    "yuv420p",
)


@dataclass(frozen=True)
class DeliveryFormatSpec:
    format_id: str
    label: str
    description: str
    extension: str
    container: str
    content_type: str
    video_codec_args: tuple[str, ...]
    audio_codec_args: tuple[str, ...]
    container_flags: tuple[str, ...]
    is_lossless_video: bool


_SPECS: dict[str, DeliveryFormatSpec] = {
    DELIVERY_FORMAT_LOSSLESS_MKV: DeliveryFormatSpec(
        format_id=DELIVERY_FORMAT_LOSSLESS_MKV,
        label="无损母带 (.mkv)",
        description="数学无损 H.264 (CRF 0) + FLAC 无损音频，零画质衰减（默认）",
        extension=".mkv",
        container="matroska",
        content_type="video/x-matroska",
        video_codec_args=("-c:v", "libx264", "-crf", "0", "-preset", "fast", "-pix_fmt", "yuv420p"),
        audio_codec_args=("-c:a", "flac", "-compression_level", "5", "-ar", "48000", "-ac", "2"),
        container_flags=(),
        is_lossless_video=True,
    ),
    DELIVERY_FORMAT_PRORES_MOV: DeliveryFormatSpec(
        format_id=DELIVERY_FORMAT_PRORES_MOV,
        label="影视母带 ProRes (.mov)",
        description="Apple ProRes 422 HQ (10-bit 4:2:2) + 24-bit PCM，直入剪辑调色软件",
        extension=".mov",
        container="mov",
        content_type="video/quicktime",
        video_codec_args=("-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0", "-pix_fmt", "yuv422p10le"),
        audio_codec_args=("-c:a", "pcm_s24le", "-ar", "48000", "-ac", "2"),
        container_flags=("-movflags", "+faststart"),
        is_lossless_video=False,
    ),
}


def normalize_delivery_format(raw: str | None) -> str:
    """Validate and normalize a delivery format identifier."""
    if raw is None or not str(raw).strip():
        return DEFAULT_DELIVERY_FORMAT
    cleaned = str(raw).strip().lower()
    if cleaned not in _SPECS:
        raise ValueError(f"DELIVERY_FORMAT_INVALID:{cleaned}")
    return cleaned


def get_delivery_format_spec(raw: str | None = None) -> DeliveryFormatSpec:
    """Return the authoritative encoding and container spec for a delivery format."""
    return _SPECS[normalize_delivery_format(raw)]


def delivery_content_type_for_path(path: Path | str) -> str:
    """Return the HTTP media type for a delivered reel file on disk."""
    suffix = Path(str(path)).suffix.lower()
    return {
        ".mkv": "video/x-matroska",
        ".mov": "video/quicktime",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
    }.get(suffix, "application/octet-stream")


def delivery_format_from_path(path: Path | str | None) -> str:
    """Infer a delivery format identifier from an existing artifact path."""
    suffix = Path(str(path or "")).suffix.lower()
    if suffix == ".mov":
        return DELIVERY_FORMAT_PRORES_MOV
    if suffix == ".mkv":
        return DELIVERY_FORMAT_LOSSLESS_MKV
    if suffix == ".mp4":
        return "legacy_mp4"
    return DEFAULT_DELIVERY_FORMAT


def delivery_format_options() -> list[dict[str, Any]]:
    """UI-facing catalog of supported final delivery formats."""
    return [
        {
            "id": spec.format_id,
            "label": spec.label,
            "description": spec.description,
            "extension": spec.extension,
            "container": spec.container,
            "default": spec.format_id == DEFAULT_DELIVERY_FORMAT,
        }
        for spec in _SPECS.values()
    ]
