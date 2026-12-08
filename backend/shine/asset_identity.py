"""Deterministic matching for user-approved character masters.

Character labels often omit a view hint present in the approved asset name
(for example, ``R01 杜万山`` versus ``R01 杜万山胸上``).  Matching may ignore
those presentation suffixes, but it must resolve to exactly one approved
character asset before the reference is used.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# A model sometimes puts a whole list into one ``characters[]`` entry
# ("S1, S2, S3").  Treating that as one name hides the real gap from the
# user, so every consumer splits it the same way.
_NAME_SEPARATORS = re.compile(r"[,，、;；/]+")


def split_character_names(value: str | None) -> list[str]:
    """Split one character entry into the names it really lists."""
    if not value:
        return []
    parts = [part.strip() for part in _NAME_SEPARATORS.split(str(value))]
    return [part for part in parts if part]


def shot_visible_characters(spec: Any, seconds: float | None = None) -> list[str]:
    """Project the shot's existing visibility facts; never infer cast from prose/world actors.

    ``None`` returns the union across internal pictures. Missing visibility on an
    old shot inherits its declared cast; an explicit empty blocking/cut stays
    empty. Windows add entering performers, not off-screen physical state changes.
    This is a read projection, not another director decision or persisted state.
    """
    from shine.h3.narrator import is_narrator_speaker

    def value(row, key, default=None):
        return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)

    tokens = value(spec, "character_tokens", {}) or {}

    def names(entries):
        return list(dict.fromkeys(
            tokens.get(name, name) for entry in entries for name in split_character_names(entry)
            if not is_narrator_speaker(tokens.get(name, name))
        ))

    blocking = value(spec, "blocking")
    cuts = value(spec, "internal_cuts", []) or []
    timeline = value(spec, "timeline", []) or []
    opening = names(
        [value(pl, "character", "") for pl in (value(blocking, "placements", []) or [])]
        if blocking is not None else (value(spec, "characters", []) or [])
    )
    opening_end = value(cuts[0], "start_s") if cuts else float("inf")
    for beat in timeline:
        if value(beat, "start_s", 0) < opening_end:
            opening = list(dict.fromkeys([*opening, *names(value(beat, "subjects", []) or [])]))

    def picture(index):
        if index == 0:
            return list(opening)
        cut = cuts[index - 1]
        declared = value(cut, "characters")
        if declared is not None:
            return names(declared)
        inherited = list(opening)
        end = value(cuts[index], "start_s") if index < len(cuts) else float("inf")
        for beat in timeline:
            if value(cut, "start_s") <= value(beat, "start_s", 0) < end:
                inherited = list(dict.fromkeys([*inherited, *names(value(beat, "subjects", []) or [])]))
        return inherited

    if seconds is not None:
        return picture(sum(1 for cut in cuts if value(cut, "start_s") <= seconds))
    return list(dict.fromkeys(name for index in range(len(cuts) + 1) for name in picture(index)))

_VIEW_SUFFIXES = (
    "角色参考图",
    "人物参考图",
    "角色图",
    "人物图",
    "证件照",
    "胸上",
    "半身",
    "全身",
    "头像",
    "立绘",
    "人像",
    "正面",
    "侧面",
    "背面",
    "portrait",
    "headshot",
    "halfbody",
    "fullbody",
)


def character_reference_key(value: str | None) -> str:
    """Return a conservative comparison key for a character name or asset id."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).strip().replace("\\", "/").rsplit("/", 1)[-1]
    text = re.sub(r"\.[^.]+$", "", text)
    text = re.sub(r"(?i)^[A-Z]{1,3}\d+[\s._-]*", "", text)
    text = re.sub(r"[\s\u3000._\-·（）()\[\]【】]+", "", text).casefold()
    while True:
        suffix = next((item for item in _VIEW_SUFFIXES if text.endswith(item.casefold())), None)
        if suffix is None:
            return text
        text = text[: -len(suffix)]


_PAREN_QUALIFIER = re.compile(r"\([^)]*\)|（[^）]*）|\[[^\]]*\]|【[^】]*】")


def _base_reference_key(value: str | None) -> str:
    """Return comparison key after stripping optional parenthetical qualifiers like ``年轻人（灰风衣青年）``."""
    if not value:
        return ""
    stripped = _PAREN_QUALIFIER.sub("", unicodedata.normalize("NFKC", value))
    return character_reference_key(stripped)


def character_reference_matches(reference: str | None, candidate: str | None) -> bool:
    key = character_reference_key(reference)
    other = character_reference_key(candidate)
    if not key or not other:
        return False
    if key == other:
        return True
    base_ref = _base_reference_key(reference)
    base_cand = _base_reference_key(candidate)
    if not base_ref or base_ref != base_cand:
        return False
    # Only bridge when at most one side adds a parenthetical qualifier; never
    # equate two differently qualified masters like "老王（哥哥）" vs "老王（弟弟）".
    return (key == base_ref) or (other == base_cand)


def resolve_character_asset(reference: str | None, assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve a name to one approved image master; ambiguous matches stay blocked."""
    exact_id_matches = [
        asset
        for asset in assets
        if asset.get("kind") == "image"
        and asset.get("role") == "character"
        and reference
        and asset.get("id") == reference
    ]
    if exact_id_matches:
        return exact_id_matches[0] if len(exact_id_matches) == 1 else None
    key = character_reference_key(reference)
    if not key:
        return None
    char_assets = [
        asset
        for asset in assets
        if asset.get("kind") == "image" and asset.get("role") == "character"
    ]
    exact_matches = [
        asset for asset in char_assets if character_reference_key(asset.get("entity_id")) == key
    ]
    if exact_matches:
        return exact_matches[0] if len(exact_matches) == 1 else None
    matches = [
        asset for asset in char_assets if character_reference_matches(reference, asset.get("entity_id"))
    ]
    return matches[0] if len(matches) == 1 else None


def canonical_character_name_for_asset_id(reference: str | None, assets: list[dict[str, Any]]) -> str | None:
    """Replace an exact approved character asset UUID with its readable entity name."""
    asset = resolve_character_asset(reference, assets)
    if asset and asset.get("id") == reference and asset.get("entity_id"):
        return str(asset["entity_id"])
    return reference
