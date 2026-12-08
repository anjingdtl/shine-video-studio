"""Single facts about one Manual4 video-reference asset version (read from its provenance)."""

from __future__ import annotations

from typing import Any


def video_reference_soundtrack_enabled(asset: Any) -> bool:
    """Whether this video version's own soundtrack is fed to H3 as an audio reference.

    Only an explicit "keep the original sound" derivation counts. Uploaded,
    library-adopted and reused-shot videos never feed their embedded audio.
    """
    prov = getattr(asset, "provenance", None)
    if not isinstance(prov, dict):
        return False
    clip = prov.get("video_clip")
    if not isinstance(clip, dict):
        return False
    return clip.get("keep_audio") is True and prov.get("has_audio") is True


def video_reference_has_audio(asset: Any) -> bool | None:
    prov = getattr(asset, "provenance", None)
    if not isinstance(prov, dict):
        return None
    flag = prov.get("has_audio")
    return flag if isinstance(flag, bool) else None
