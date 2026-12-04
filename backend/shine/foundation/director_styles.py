"""Unified director-style facade shared by seven-stage and manual4 pipelines.

One source of truth:
* Catalog: ``config/director_styles/builtin/*.json`` via ``DirectorStyleCatalog``.
* Binding & projection: ``shine.director_styles.service`` (``make_binding``,
  ``binding_summary``, ``image_style_projection``) + ``shine.h3.film_type``.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException

from shine.director_styles.catalog import DirectorStyleCatalog, DirectorStyleCatalogError, canonical_sha256
from shine.director_styles.service import (
    binding_summary,
    image_style_projection,
    make_binding,
)
from shine.h3.film_type import material_film_type_sentence
from shine.materialprep.contracts import MaterialImageBrief, MaterialVisualDirection
from shine.materialprep.image_prompts import (
    COMPOSITION_RULES,
    detect_character_subject_mode,
)
from shine.materialprep.image_prompts import compose as compose_image_prompt
from shine.schemas import FilmType

__all__ = [
    "VALID_DIRECTOR_STYLE_STRENGTHS",
    "build_director_style_binding",
    "build_neutral_film_type_binding",
    "compose_material_image_prompt",
    "detect_character_subject_mode",
    "list_director_styles",
    "summarize_director_style",
]

VALID_DIRECTOR_STYLE_STRENGTHS = ("subtle", "balanced", "strong")


def list_director_styles() -> list[dict[str, Any]]:
    """List available director style profiles from the single built-in catalog."""
    try:
        entries = DirectorStyleCatalog().list_latest()
    except DirectorStyleCatalogError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return [
        {
            "id": entry.profile.id,
            "name_zh": entry.profile.name_zh,
            "version": entry.profile.version,
            "summary_zh": entry.profile.summary_zh,
            "categories": list(entry.profile.categories),
            "sha256": entry.sha256,
            "source": entry.source,
            "technique_count": len(entry.profile.techniques),
        }
        for entry in entries
    ]


def build_director_style_binding(
    profile_id: str,
    *,
    strength: str = "balanced",
    film_type: str | None = None,
) -> dict[str, Any]:
    """Create a validated director-style-binding/1 snapshot from the shared catalog."""
    clean_strength = str(strength or "balanced").strip().lower()
    if clean_strength not in VALID_DIRECTOR_STYLE_STRENGTHS:
        raise HTTPException(
            422,
            {
                "code": "STYLE_PROFILE_INVALID_STRENGTH",
                "message": f"不支持的导演风格强度：{strength}（仅支持 subtle / balanced / strong）。",
            },
        )
    try:
        entry = DirectorStyleCatalog().get(profile_id)
    except DirectorStyleCatalogError as exc:
        code = str(exc)
        status = 404 if code == "STYLE_PROFILE_NOT_FOUND" else 503
        raise HTTPException(
            status,
            {"code": code, "message": f"未找到导演风格：{profile_id}"},
        ) from exc

    resolved_film_type: FilmType | None = None
    if film_type:
        try:
            resolved_film_type = FilmType(str(film_type).strip().lower())
        except ValueError as exc:
            raise HTTPException(
                422, {"code": "INVALID_FILM_TYPE", "message": f"不支持的影片类型：{film_type}"}
            ) from exc
    elif entry.source == "builtin" and "animation" in entry.profile.categories:
        resolved_film_type = FilmType.ANIMATION

    style = entry.profile.style_bible.model_copy(update={"film_type": resolved_film_type})
    return make_binding(entry, clean_strength, style)


def build_neutral_film_type_binding(film_type: str) -> dict[str, Any]:
    """Create a neutral (no director profile) binding carrying an explicit film_type."""
    try:
        resolved = FilmType(str(film_type).strip().lower())
    except ValueError as exc:
        raise HTTPException(
            422, {"code": "INVALID_FILM_TYPE", "message": f"不支持的影片类型：{film_type}"}
        ) from exc
    return {
        "schema_version": "director-style-neutral-film-type/1",
        "source": "neutral",
        "profile_id": "",
        "profile_version": "",
        "profile_sha256": None,
        "strength": "balanced",
        "style_bible_snapshot": {"film_type": resolved.value},
        "resolution_sha256": canonical_sha256({"profile_id": "", "film_type": resolved.value}),
    }


def summarize_director_style(binding: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a concise UI-ready summary of a persisted director-style binding."""
    if not isinstance(binding, dict) or not binding:
        return None
    style_snap = binding.get("style_bible_snapshot") or {}
    if binding.get("schema_version") == "director-style-neutral-film-type/1":
        return {
            "profile_id": "",
            "profile_version": "",
            "profile_sha256": None,
            "source": "neutral",
            "strength": "balanced",
            "resolution_sha256": str(binding.get("resolution_sha256") or ""),
            "name_zh": "中性基线（不使用导演风格）",
            "summary_zh": "",
            "film_type": style_snap.get("film_type"),
        }
    summary = binding_summary(binding)
    if summary is None:
        return None
    profile_snap = binding.get("profile_snapshot") or {}
    return {
        **summary,
        "name_zh": str(profile_snap.get("name_zh") or summary["profile_id"]),
        "summary_zh": str(profile_snap.get("summary_zh") or ""),
        "film_type": style_snap.get("film_type"),
    }


def compose_material_image_prompt(
    family: str,
    *,
    subject: str,
    variant: str = "",
    description: str = "",
    user_prompt: str = "",
    binding: dict[str, Any] | None = None,
    negative_prompt: str = "",
    subject_mode: Literal["single", "group"] | None = None,
    must_keep: list[str] | None = None,
) -> dict[str, Any]:
    """Compose a family-safe Qwen-Image-2.1 prompt + negative pair through the single composer.

    Reuses ``shine.materialprep.image_prompts.compose(..., user_text=True)`` so Manual4
    material generation enforces the exact same family framing rules (empty scene with no
    people, standalone prop with no person/hands/portrait, waist-up character portrait)
    and negative exclusions as seven-stage / Asset Center, plus optional director-style
    projection.
    """
    norm_family = family if family in COMPOSITION_RULES else "character"
    clean_user = (user_prompt or "").strip()
    if clean_user:
        appearance = clean_user
    else:
        clean_subject = subject.strip()
        clean_desc = description.strip()
        is_h3_placeholder = clean_subject.startswith("<") and clean_subject.endswith(">")
        parts = [
            p
            for p in ("" if (is_h3_placeholder and clean_desc) else clean_subject, variant.strip(), clean_desc)
            if p
        ]
        appearance = "，".join(parts) or norm_family

    has_profile = isinstance(binding, dict) and bool(str(binding.get("profile_id") or "").strip())
    projection = image_style_projection(binding, family=norm_family) if has_profile else None
    direction: MaterialVisualDirection | None = None
    film_style = ""
    director_meta: dict[str, Any] | None = None
    style_snap = (binding or {}).get("style_bible_snapshot") or {} if isinstance(binding, dict) else {}
    raw_film_type = style_snap.get("film_type")
    if raw_film_type:
        try:
            film_style = material_film_type_sentence(FilmType(raw_film_type), family=norm_family)
        except ValueError:
            film_style = ""
    if projection:
        direction = MaterialVisualDirection(
            lighting=str(projection.get("lighting") or "") if norm_family == "scene" else "",
            palette=str(projection.get("color") or ""),
            texture=str(projection.get("texture") or ""),
        )
        director_meta = {
            **projection,
            "name_zh": str(((binding or {}).get("profile_snapshot") or {}).get("name_zh") or projection["profile_id"]),
            "film_type": raw_film_type,
        }
    elif raw_film_type:
        director_meta = {
            "profile_id": "",
            "strength": "balanced",
            "resolution_sha256": str((binding or {}).get("resolution_sha256") or ""),
            "name_zh": "中性基线（不使用导演风格）",
            "film_type": raw_film_type,
        }

    avoid = [part.strip() for part in (negative_prompt or "").split(",") if part.strip()]
    brief = MaterialImageBrief.model_construct(
        appearance=appearance,
        must_keep=must_keep or [],
        avoid=avoid,
        questions=[],
    )
    resolved_subject_mode: Literal["single", "group"] | None = None
    if norm_family == "character":
        if subject_mode in {"single", "group"}:
            resolved_subject_mode = subject_mode
        else:
            resolved_subject_mode = detect_character_subject_mode(
                " ".join([clean_user, subject, variant, description])
            )

    composed = compose_image_prompt(
        norm_family,  # type: ignore[arg-type]
        brief,
        visual_direction=direction,
        requirement_name="",
        film_style=film_style,
        user_text=True,
        subject_mode=resolved_subject_mode,
    )
    return {
        "prompt": composed.prompt,
        "negative_prompt": composed.negative_prompt,
        "template_version": composed.template_version,
        "prompt_sha256": composed.sha256,
        "director_style": director_meta,
        "subject_mode": resolved_subject_mode,
    }
