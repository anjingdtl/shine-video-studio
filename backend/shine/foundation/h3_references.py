"""Pure H3 reference contracts shared by existing assembly/transport boundaries."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from shine.security import MAX_REFERENCE_DURATION_S

MIN_REFERENCE_DURATION_S = 2.0
VIDEO_REFERENCE_PURPOSES = {
    "motion_reference": "动作与步态",
    "camera_reference": "运镜与节奏",
    "group_motion_reference": "群体运动",
}


def video_reference_purpose(
    role: str | None = None, provenance: Mapping | None = None, tags: Iterable[str] = (),
) -> str | None:
    """Resolve optional video tagging metadata (library organization & 2.24.0 replay only).

    A binding purpose wins over the asset default; unknown old roles keep their meaning.
    This tag does not isolate motion/camera from source video content or auto-expand H3 references.
    """
    if role:
        return role if role in VIDEO_REFERENCE_PURPOSES else None
    default = (provenance or {}).get("reference_purpose")
    if default in VIDEO_REFERENCE_PURPOSES:
        return default
    return next((tag[3:] for tag in tags if tag.startswith("h3:") and tag[3:] in VIDEO_REFERENCE_PURPOSES), None)


class ReferenceDurationError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def validate_reference_media_durations(references: Iterable[tuple[str, str, float | None]]) -> None:
    """The existing final-reference limit, not a voice-source asset preparation limit.

    Replaces the three divergent implementations. It neither probes media nor
    clips explicit content; missing duration remains an honest transport error.
    """
    totals = {"video": 0.0, "audio": 0.0}
    for label, family, duration in references:
        if family not in totals:
            continue
        if duration is None:
            raise ReferenceDurationError(
                "H3_REFERENCE_DURATION_UNKNOWN",
                f"{label} has no probed duration; H3 video/audio references must be measured before submission",
            )
        if not math.isfinite(duration) or not MIN_REFERENCE_DURATION_S <= duration <= MAX_REFERENCE_DURATION_S:
            raise ReferenceDurationError("H3_REFERENCE_DURATION", f"{label} must be between 2 and 15 seconds")
        totals[family] += duration
    for family, total in totals.items():
        if total > MAX_REFERENCE_DURATION_S:
            raise ReferenceDurationError(
                "H3_REFERENCE_DURATION", f"Total {family} reference duration exceeds the official 15 second limit",
            )
