"""One place that decides what a material's image prompt is.

The material centre shows a person what the prompt *will* be before the picture
exists, and the worker later submits exactly that text.  When those two answers
come from two implementations, the person edits one text and the renderer sends
another.  So the preview and the render both call this module.

The rules it applies are the same in both places:

* a frozen, hand-written prompt replaces the composed one verbatim;
* an empty appearance falls back to the requirement's own description, because
  a producer may answer with a question instead of a look and that question
  must not make the item unrenderable;
* the film style of the frozen Style Bible travels with every prompt, so a
  preview and the render cannot differ on the medium alone.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from shine.materialprep import image_prompts
from shine.materialprep.contracts import MaterialImageBrief, MaterialVisualDirection

MANUAL_TEMPLATE_VERSION = "manual-frozen-v1"


def _unique_fragments(parts) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for fragment in parts:
        value = fragment.strip().strip(",")
        key = value.rstrip(".").casefold()
        if key and key not in seen:
            seen.add(key)
            output.append(value)
    return output


def apply_image_lora_prompts(
    prompt: str, negative_prompt: str, style_loras: Sequence[Mapping[str, Any]], *,
    style_preset: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Apply the frozen recipe and registry triggers after composing the base prompt."""
    if not style_loras and not style_preset:
        return prompt, negative_prompt
    preset = style_preset or {}
    prefix = _unique_fragments(row.get("trigger_word", "") for row in style_loras
                               if row.get("trigger_position") == "prefix")
    body = prompt.strip()
    for trigger in prefix:
        body = re.sub(r"(?<!\w)" + re.escape(trigger) + r"(?!\w)\s*", "", body, flags=re.IGNORECASE).strip()
    suffix = _unique_fragments([
        *str(preset.get("positive_prompt") or "").split(","),
        *(row.get("trigger_word", "") for row in style_loras if row.get("trigger_position") != "prefix"),
    ])
    appended = [word for word in suffix if word.casefold() not in {item.casefold() for item in prefix}
                and not re.search(r"(?<!\w)" + re.escape(word.rstrip(".")) + r"(?!\w)", body, re.IGNORECASE)]
    positive = " ".join([*prefix, body, ", ".join(appended)]).strip()
    negative = ", ".join(_unique_fragments([
        *negative_prompt.split(","),
        *str(preset.get("negative_prompt") or "").split(","),
        *(part for row in style_loras for part in row.get("negative_trigger_word", "").split(",")),
    ]))
    return positive, negative


def apply_image_style(
    base: image_prompts.ImagePrompt, image_style: Mapping[str, Any] | None,
) -> image_prompts.ImagePrompt:
    if not image_style:
        return base
    positive, negative = apply_image_lora_prompts(
        base.prompt, base.negative_prompt, image_style.get("style_loras") or (),
        style_preset=image_style.get("style_preset_snapshot"),
    )
    if (positive, negative) == (base.prompt, base.negative_prompt):
        return base
    return replace(base, prompt=positive, negative_prompt=negative, sha256=hashlib.sha256(
        "\n".join((base.sha256, positive, negative)).encode("utf-8")).hexdigest())


class PromptSourceError(ValueError):
    """A prompt that cannot be composed, with a stable reason code."""

    def __init__(self, code: str, message: str = "", **details: Any):
        super().__init__(message or code)
        self.code = code
        self.details = details


def frozen_prompt(requirement_payload: dict[str, Any]) -> dict[str, Any] | None:
    """The prompt a person froze for this requirement, when there is one."""
    frozen = (requirement_payload or {}).get("manual_prompt")
    if isinstance(frozen, dict) and str(frozen.get("prompt") or "").strip():
        return frozen
    return None


def world_note_for_family(
    family: str,
    world: str,
    *,
    world_source: str = "",
    user_text: bool = False,
) -> str:
    """Single verdict on whether a project world note may enter an image prompt.

    An outline synopsis (``outline_summary``) describes characters and their
    actions.  Pasting it into a scene or prop positive prompt made image models
    paint the whole cast into an empty location plate.  Scene and prop prompts
    therefore never receive an outline summary; producer-composed scene/prop
    briefs already translate era and architecture into English ``appearance``
    prose, so only character stills (and user-written stills backed by a
    confirmed global story bible) inherit the raw world note.
    """
    text = str(world or "").strip()
    if not text:
        return ""
    if family == "character":
        return text
    if family in {"scene", "prop"}:
        if world_source == "outline_summary":
            return ""
        if not user_text:
            return ""
    return text


def _merge_visual_clause(existing: str, addition: str) -> str:
    base = str(existing or "").strip().rstrip(" .;,")
    extra = str(addition or "").strip().rstrip(" .;,")
    if not extra:
        return base
    if not base:
        return extra
    if extra.casefold() in base.casefold():
        return base
    if base.casefold() in extra.casefold():
        return extra
    return f"{base}; {extra}"


def _merge_director_visual_direction(
    direction: MaterialVisualDirection | None,
    projection: Mapping[str, Any] | None,
    *,
    family: str,
) -> MaterialVisualDirection:
    """Merge static director style projection into MaterialVisualDirection by family whitelist."""
    base = direction if direction is not None else MaterialVisualDirection()
    if not projection:
        return base
    updates: dict[str, str] = {}
    if family == "scene":
        merged_lighting = _merge_visual_clause(base.lighting, str(projection.get("lighting") or ""))
        if merged_lighting != base.lighting:
            updates["lighting"] = merged_lighting
    merged_palette = _merge_visual_clause(base.palette, str(projection.get("color") or ""))
    if merged_palette != base.palette:
        updates["palette"] = merged_palette
    merged_texture = _merge_visual_clause(base.texture, str(projection.get("texture") or ""))
    if merged_texture != base.texture:
        updates["texture"] = merged_texture
    return base.model_copy(update=updates) if updates else base


def compose_requirement_prompt(
    *,
    family: str,
    brief: MaterialImageBrief | None,
    visual_direction: MaterialVisualDirection | None,
    requirement_name: str = "",
    carrier: str | None = None,
    film_style: str = "",
    description: str = "",
    manual: dict[str, Any] | None = None,
    world_note: str = "",
    world_source: str = "",
    style_snapshot: dict[str, Any] | None = None,
    director_style_binding: dict[str, Any] | None = None,
    image_style: Mapping[str, Any] | None = None,
    include_triggers: bool = True,
) -> image_prompts.ImagePrompt:
    """The prompt pair for one requirement.

    ``manual`` is the frozen text when there is one; otherwise the prompt is
    composed from the producer's brief.
    """
    if manual is not None:
        prompt = str(manual["prompt"]).strip()
        return apply_image_style(image_prompts.ImagePrompt(
            prompt=prompt,
            negative_prompt=str(manual.get("negative_prompt") or "").strip(),
            template_version=MANUAL_TEMPLATE_VERSION,
            sha256=str(manual.get("sha256") or hashlib.sha256(
                prompt.encode("utf-8")).hexdigest()),
        ), image_style if include_triggers else None)
    if brief is None:
        raise PromptSourceError("MATERIAL_BRIEF_MISSING")
    if not (brief.appearance or "").strip():
        # The producer may answer with a question instead of a look when a fact
        # is missing. That question is worth showing the person, but it must not
        # stop the render: the first confirmed description of the requirement is
        # enough to make one candidate, and a candidate is only a proposal the
        # person still has to promote.
        fallback = str(description or "").strip()
        if not fallback:
            raise PromptSourceError("MATERIAL_BRIEF_EMPTY_APPEARANCE",
                                    questions=list(brief.questions or []))
        brief = brief.model_copy(update={"appearance": fallback})
    if family not in image_prompts.COMPOSITION_RULES:
        raise PromptSourceError("UNKNOWN_MATERIAL_FAMILY", family=str(family))
    resolved_film_style = film_style_for(style_snapshot, family=family) if style_snapshot else film_style
    resolved_world = "" if brief.reparser_meta else world_note_for_family(
        family, world_note, world_source=world_source, user_text=False
    )
    from shine.director_styles.service import image_style_projection

    projection = image_style_projection(director_style_binding, family=family)
    merged_direction = _merge_director_visual_direction(visual_direction, projection, family=family)
    try:
        return apply_image_style(image_prompts.compose(
            family,
            brief,
            visual_direction=merged_direction,
            requirement_name=requirement_name,
            carrier=carrier,
            film_style=resolved_film_style,
            world_note=resolved_world,
            styled=bool(image_style),
            subject_mode=brief.subject_mode,
        ), image_style if include_triggers else None)
    except image_prompts.ImagePromptError as exc:
        raise PromptSourceError(exc.code, **exc.details) from exc


def film_style_for(snapshot: dict[str, Any] | None, *, family: str | None = None) -> str:
    """The frozen film medium sentence every material prompt carries, scoped by family."""
    from shine.h3.film_type import material_film_type_sentence
    from shine.schemas import FilmType

    if not snapshot:
        return ""
    try:
        return material_film_type_sentence(FilmType(snapshot.get("film_type")), family=family)
    except ValueError:
        return ""


def project_visual_facts(db: Any, project_id: str, *, document_id: str | None = None) -> dict[str, Any]:
    """The single read of the facts that govern every material image.

    The frozen Style Bible supplies the film medium; the confirmed global story
    bible supplies the world / era.  A streamline work has no global bible: its
    confirmed outline synopsis is then the user-confirmed world fact, so a
    period script cannot render as modern people in either path.  Both the
    brief producer and the asset centre compose from this one reader.
    """
    from sqlalchemy import select

    from shine.director.pipeline import current_bible
    from shine.director_styles.service import binding_summary
    from shine.materialprep.story import approved_outline_for
    from shine.models import AgentArtifact, StyleVersion

    style = db.scalar(
        select(StyleVersion)
        .where(StyleVersion.project_id == project_id, StyleVersion.frozen_at.is_not(None))
        .order_by(StyleVersion.version.desc())
    )
    snapshot = dict((style.snapshot or {}) if style else {})
    director_binding = (
        dict(style.director_style_binding)
        if style is not None and isinstance(style.director_style_binding, dict)
        else None
    )
    bible = current_bible(db, project_id) or db.scalar(
        select(AgentArtifact)
        .where(AgentArtifact.project_id == project_id,
               AgentArtifact.kind == "FourStageGlobalStoryBible", AgentArtifact.stale.is_(False))
        .order_by(AgentArtifact.created_at.desc())
    )
    world_raw = (bible.payload_json or {}).get("world") if bible else None
    if isinstance(world_raw, list):
        world = " ".join(str(item).strip() for item in world_raw if str(item).strip())
    else:
        world = str(world_raw or "").strip()
    world_source = "story_bible" if world else ""
    if not world:
        outline = approved_outline_for(db, project_id, document_id)
        if outline is not None:
            world = str((outline.payload_json or {}).get("summary") or "").strip()
            if world:
                world_source = "outline_summary"
    return {
        "project_id": project_id,
        "film_style": film_style_for(snapshot),
        "film_type": snapshot.get("film_type"),
        "style_version_id": style.id if style else None,
        "style_version": style.version if style else None,
        "snapshot": snapshot,
        "world": world,
        "world_source": world_source,
        "director_style_binding": director_binding,
        "director_style_summary": binding_summary(director_binding),
    }


def compose_user_image_prompt(
    *,
    user_prompt: str,
    family: str,
    facts: dict[str, Any],
    carrier: str | None = None,
    image_style: Mapping[str, Any] | None = None,
    negative_prompt: str = "",
) -> image_prompts.ImagePrompt:
    """Compose an asset-centre prompt from the user's own text plus project facts.

    The user's words are boundary input carried verbatim (any script language);
    the server still applies the film medium, the world / era note, the family
    framing and the medium negatives through the one composer.
    """
    brief = MaterialImageBrief.model_construct(
        appearance=user_prompt, must_keep=[], avoid=_unique_fragments(negative_prompt.split(",")), questions=[])
    snapshot = facts.get("snapshot") if isinstance(facts.get("snapshot"), dict) else None
    resolved_film_style = (
        film_style_for(snapshot, family=family)
        if snapshot
        else str(facts.get("film_style") or "")
    )
    resolved_world = world_note_for_family(
        family,
        str(facts.get("world") or ""),
        world_source=str(facts.get("world_source") or ""),
        user_text=True,
    )
    from shine.director_styles.service import image_style_projection

    director_binding = facts.get("director_style_binding")
    projection = image_style_projection(
        director_binding if isinstance(director_binding, dict) else None,
        family=family,
    )
    merged_direction = (
        _merge_director_visual_direction(None, projection, family=family)
        if projection
        else None
    )
    try:
        return apply_image_style(image_prompts.compose(
            family,
            brief,
            visual_direction=merged_direction,
            requirement_name="",
            carrier=carrier,
            film_style=resolved_film_style,
            user_text=True,
            world_note=resolved_world,
            styled=bool(image_style),
        ), image_style)
    except image_prompts.ImagePromptError as exc:
        raise PromptSourceError(exc.code, **exc.details) from exc


__all__ = [
    "MANUAL_TEMPLATE_VERSION",
    "PromptSourceError",
    "compose_requirement_prompt",
    "compose_user_image_prompt",
    "film_style_for",
    "frozen_prompt",
    "project_visual_facts",
    "world_note_for_family",
]
