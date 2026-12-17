"""Character two-view sheet generation rules, prompts, and deterministic compositor.

Three Principles alignment (一套事实、一个裁决、一个执行者):
- One Fact: produces two independent views (left head-and-shoulders front face
  portrait + right headless full-body human physique & costume reference) from
  the same source reference image, composed into one 16:9 ``composite_sheet``.
  Both views wear the single outfit named by the note, so the head-and-shoulders
  view never keeps the reference image's original clothing.
- One Adjudicator: reuses the existing image capability/readiness and review
  gates without adding extra character-sheet pre-checks or LoRA requirements.
- One Executor: supplies deterministic prompts, dimensions, and Pillow layout
  composition for the existing asset-center and material-preparation workers.

Note: multiple-angles LoRA constants and projection/freeze helpers remain here
as shared helpers still imported by ``scene_sheet.py`` (4-view scene sheets).
"""

from __future__ import annotations

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.comfyops.loras import (
    IMAGE_LORA_BASE,
    StyleLoraError,
    evaluate_style_lora_selection,
    list_style_loras,
    sync_discovered_loras,
)
from shine.comfyops.models import StyleLoraAsset

CHARACTER_SHEET_OPERATION = "CHARACTER_SHEET_V1"
CHARACTER_SHEET_SOURCE_MODE = "CHARACTER_SHEET"
CHARACTER_SHEET_LAYOUT_VERSION = "character-sheet-16x9-face-body-v1"
LEGACY_CHARACTER_SHEET_LAYOUT_VERSIONS: tuple[str, ...] = (
    "character-sheet-16x9-dual-closeup-triview-v2",
    "character-sheet-16x9-closeup-triview-v1",
)

MULTIPLE_ANGLES_LORA_ID = "qwen-image-2.1-lora-multiple-angles"
MULTIPLE_ANGLES_LORA_SHA256 = "548c57977c3f1c09c2c9e5f4e83e930cbc6f719c878a576ab8666ce29fef39b6"
MULTIPLE_ANGLES_DEFAULT_STRENGTH = 0.8

CHARACTER_SHEET_SETUP_HINT = (
    "请前往「设置 → 制作环境 → 场景多视角镜头 LoRA」勾选下载并完成纳管；"
    "场景四视图不会静默降级为无 LoRA 生图。"
)

# Shared sampling baselines (Multiple-Angles LoRA sampling is still reused by scene_sheet.py).
CHARACTER_SHEET_LORA_SAMPLING: dict[str, Any] = {
    "steps": 36,
    "cfg": 1.0,
    "sampler_name": "euler",
    "scheduler": "simple",
}
CHARACTER_SHEET_BASE_SAMPLING: dict[str, Any] = {
    "steps": 28,
    "cfg": 1.0,
    "sampler_name": "euler",
    "scheduler": "simple",
}

# Exact 16:9 deterministic two-view master sheet geometry (aligned with H3 single-image contract):
#   Canvas: 3584 x 2016 (16:9, both sides multiple of 32), outer margin = 64 -> inner height 1888
#   Left slot  (x=64..1408, width=1344): head-and-shoulders front face portrait (closeup_front)
#   Section gap: 64px (x=1408..1472)
#   Right slot (x=1472..3520, width=2048): headless full-body human physique & outfit (fullbody_headless)
#   Total width: 64 + 1344 + 64 + 2048 + 64 = 3584; both images scale proportionally without crop/stretch.
CHARACTER_SHEET_BG_RGB = (232, 234, 237)
CHARACTER_SHEET_BG_HEX = "#E8EAED"
COMPOSITE_WIDTH = 3584
COMPOSITE_HEIGHT = 2016
CHARACTER_SHEET_OUTER_MARGIN = 64
CHARACTER_SHEET_SECTION_GAP = 64
CHARACTER_SHEET_LEFT_SLOT_WIDTH = 1344
CHARACTER_SHEET_RIGHT_SLOT_WIDTH = 2048
CHARACTER_SHEET_PANEL_HEIGHT = COMPOSITE_HEIGHT - 2 * CHARACTER_SHEET_OUTER_MARGIN

CLOSEUP_TARGET_WIDTH = 1024
CLOSEUP_TARGET_HEIGHT = 1024
FULLBODY_TARGET_WIDTH = 960
FULLBODY_TARGET_HEIGHT = 1280
STEP_TARGET_HEIGHT = FULLBODY_TARGET_HEIGHT

CHARACTER_SHEET_NEGATIVE_PROMPT = (
    "text, watermark, label, collage, grid, split screen, multiple people, "
    "extra limbs, cropped feet, cluttered background, busy scenery, frame border"
)
CHARACTER_SHEET_CLOSEUP_NEGATIVE_PROMPT = (
    "extreme closeup, macro face, cropped head, cropped hair, "
    "cropped shoulders, cut off hair, cut off top of head, touching top edge, "
    "waist, belt, waist-up, half body, medium shot, mid-chest, lower chest, torso, "
    "abdomen, arms, sleeves, elbows, hands, full body, wide shot, small face, distant face, zoomed out, "
    "three-quarter view, side profile, turned head, tilted head, obscured face, "
    + CHARACTER_SHEET_NEGATIVE_PROMPT
)
CHARACTER_SHEET_FULLBODY_NEGATIVE_PROMPT = (
    "head, face, eyes, nose, mouth, ears, hairstyle, hair, helmet, hat, portrait closeup, "
    "empty clothes, flat lay, clothing flatlay, floating clothes, hollow outfit, invisible body, "
    "mannequin, dress form, clothes hanger, ghost mannequin, "
    "blood, gore, wound, injury, horror, "
    "cropped torso, cropped hands, cropped legs, "
    "side profile, back view, three-quarter view, sitting, bent pose, "
    + CHARACTER_SHEET_NEGATIVE_PROMPT
)


@dataclass(frozen=True)
class CharacterSheetStepSpec:
    key: str
    label: str
    uses_lora: bool
    reference_source: str
    target_width: int
    target_height: int


STEP_SPECS: tuple[CharacterSheetStepSpec, ...] = (
    CharacterSheetStepSpec(
        key="closeup_front",
        label="肩上正面面容照",
        uses_lora=False,
        reference_source="input",
        target_width=CLOSEUP_TARGET_WIDTH,
        target_height=CLOSEUP_TARGET_HEIGHT,
    ),
    CharacterSheetStepSpec(
        key="fullbody_headless",
        label="无头全身形体照",
        uses_lora=False,
        reference_source="input",
        target_width=FULLBODY_TARGET_WIDTH,
        target_height=FULLBODY_TARGET_HEIGHT,
    ),
)

STEP_SPEC_BY_KEY: dict[str, CharacterSheetStepSpec] = {spec.key: spec for spec in STEP_SPECS}


def step_dimensions(
    source_width: int | None,
    source_height: int | None,
    *,
    target_width: int,
    target_height: int = STEP_TARGET_HEIGHT,
) -> tuple[int, int]:
    """Prevent center-cropping head/feet when the source reference is taller than the target aspect."""
    if (
        isinstance(source_width, int)
        and isinstance(source_height, int)
        and source_width > 0
        and source_height > 0
        and (source_width / source_height) < (target_width / target_height)
    ):
        narrowed = round(target_height * (source_width / source_height) / 32) * 32
        return max(512, min(target_width, narrowed)), target_height
    return target_width, target_height


def build_step_prompts(
    step_key: str,
    *,
    note: str = "",
    style_loras: Sequence[Mapping[str, Any]] = (),
) -> tuple[str, str]:
    """Build deterministic positive/negative prompts for one character two-view step.

    Both views are independent base I2I edits from the same source reference image
    and never inject T2I scene presets or multi-angle LoRA triggers.  When a note names
    the costume, both views wear that one outfit so the sheet stays consistent.
    """
    del style_loras  # Character two-view sheet uses base Qwen I2I without multi-angle LoRA.
    cleaned_note = " ".join(str(note or "").split()).strip()
    # One outfit for the whole sheet: neither view may fall back to the clothing the
    # reference image happens to wear, otherwise the two views disagree on the costume.
    outfit_lock = (
        " this outfit must be identical in garment cut, primary colors, and materials in both views of the "
        "same sheet, and the clothing worn in the reference image must not be reproduced"
    )
    if step_key == "closeup_front":
        base_prompt = (
            "square 1:1 direct front view head-and-shoulders studio portrait facing straight toward the camera "
            "at eye level, framed cleanly with generous empty headroom above the entire head and full hairstyle "
            "as shown in the reference image, and showing both complete outer shoulders with clear "
            "empty studio margin on top, left, and right so neither hair nor shoulders touch or get cropped by "
            "the frame edges, bottom edge cropped cleanly right at the collarbone and upper shoulder line "
            "above the chest so the face is large and crystal clear with zero mid-chest, torso, arms, belt, "
            "or waist visible, exact same character from the reference image, strictly preserving natural "
            "facial structure, facial features, age, skin texture, full head, exact hairstyle and any "
            "accessories from the reference image, neck, neckline or collar, and complete outer shoulder "
            "contours, neutral relaxed expression, clean solid neutral light gray seamless studio backdrop "
            "(#E8EAED), even soft studio lighting, single subject centered, no text"
        )
        if cleaned_note:
            base_prompt = (
                f"{base_prompt}, wearing the one complete outfit for this character sheet: {cleaned_note};"
                f"{outfit_lock}; the outfit's collar, neckline, and shoulder line must be clearly visible in "
                "this head-and-shoulders frame"
            )
        return base_prompt, CHARACTER_SHEET_CLOSEUP_NEGATIVE_PROMPT

    if step_key == "fullbody_headless":
        base_prompt = (
            "headless full-body front standing human physique and costume reference from the base of the neck "
            "and shoulders down to the soles of the footwear, exact same character from the reference image "
            "preserving body build, height impression, proportions, posture, and exact clothing from the "
            "reference image, real solid human body with clearly defined shoulder width, shoulder line, "
            "ribcage, chest, torso, waist, hips, full arms, hands, full legs, and footwear, head completely "
            "omitted above an intact neckline and collar with no head, face, eyes, nose, mouth, ears, hair, "
            "helmet, or hat in frame, wearing the complete outfit and footwear exactly as shown in the "
            "reference image, faithfully matching the reference character's silhouette, garment cut, primary "
            "colors, and materials without adding unreferenced garments or accessories, standing straight "
            "upright and facing directly forward symmetrically in a natural neutral standing pose with arms "
            "slightly separated from the torso so body silhouette and garment structure remain clearly visible, "
            "generous clearance above the neckline and below the soles of the footwear with zero cropping of "
            "torso, arms, hands, legs, or feet, single human figure centered, clean solid neutral light gray "
            "seamless studio backdrop (#E8EAED), even soft studio lighting, no text"
        )
        if cleaned_note:
            base_prompt = (
                f"{base_prompt}, consistent character physique, body proportions, and complete outfit details: "
                f"{cleaned_note};{outfit_lock}"
            )
        return base_prompt, CHARACTER_SHEET_FULLBODY_NEGATIVE_PROMPT

    raise ValueError(f"Unsupported character sheet step: {step_key}")


def project_character_sheet_lora_from_listed(listed: Mapping[str, Any]) -> dict[str, Any]:
    """Derive character-sheet LoRA readiness from an already-projected Qwen-Image LoRA listing."""
    items = listed.get("items") or []
    match = next(
        (
            row
            for row in items
            if row.get("sha256") == MULTIPLE_ANGLES_LORA_SHA256
            and row.get("id") == MULTIPLE_ANGLES_LORA_ID
        ),
        None,
    ) or next((row for row in items if row.get("sha256") == MULTIPLE_ANGLES_LORA_SHA256), None)
    if match is None:
        return {
            "lora_id": MULTIPLE_ANGLES_LORA_ID,
            "lora_sha256": MULTIPLE_ANGLES_LORA_SHA256,
            "lora_status": "NOT_INSTALLED",
            "lora_ready": False,
            "comfy_reachable": bool(listed.get("comfy_reachable")),
            "display_name": "Qwen 多视角镜头",
            "setup_hint": CHARACTER_SHEET_SETUP_HINT,
        }
    lora_status = str(match.get("status") or "MISSING_FILE")
    lora_ready = lora_status in {"READY", "COMFY_UNREACHABLE"}
    return {
        "lora_id": str(match.get("id") or MULTIPLE_ANGLES_LORA_ID),
        "lora_sha256": MULTIPLE_ANGLES_LORA_SHA256,
        "lora_status": lora_status,
        "lora_ready": lora_ready,
        "comfy_reachable": bool(listed.get("comfy_reachable")),
        "display_name": str(match.get("display_name") or "Qwen 多视角镜头"),
        "setup_hint": "" if lora_ready else CHARACTER_SHEET_SETUP_HINT,
    }


def project_character_sheet_lora(
    db: Session,
    settings: Any,
    *,
    object_info: dict[str, Any] | None = None,
    probe_comfy: bool = False,
) -> dict[str, Any]:
    """Read readiness of ``qwen-image-2.1-lora-multiple-angles`` from ``style_lora_assets``."""
    listed = list_style_loras(
        db, settings, base_model=IMAGE_LORA_BASE, object_info=object_info, probe_comfy=probe_comfy
    )
    return project_character_sheet_lora_from_listed(listed)


def _find_multiple_angles_asset(db: Session) -> StyleLoraAsset | None:
    preferred = db.get(StyleLoraAsset, MULTIPLE_ANGLES_LORA_ID)
    if (
        preferred is not None
        and preferred.base_model == IMAGE_LORA_BASE
        and preferred.sha256 == MULTIPLE_ANGLES_LORA_SHA256
    ):
        return preferred
    return db.scalar(
        select(StyleLoraAsset)
        .where(
            StyleLoraAsset.base_model == IMAGE_LORA_BASE,
            StyleLoraAsset.sha256 == MULTIPLE_ANGLES_LORA_SHA256,
        )
        .order_by(StyleLoraAsset.created_at.asc())
        .limit(1)
    )


def freeze_character_sheet_lora(db: Session, settings: Any) -> dict[str, Any]:
    """Validate and freeze the multiple-angles LoRA selection through the single adjudicator."""
    sync_discovered_loras(db, settings, base_model=IMAGE_LORA_BASE)
    asset = _find_multiple_angles_asset(db)
    if asset is None:
        raise StyleLoraError(
            "CHARACTER_SHEET_LORA_REQUIRED",
            f"缺少「Qwen 多视角镜头」LoRA 权重。{CHARACTER_SHEET_SETUP_HINT}",
            http_status=409,
            details={
                "lora_id": MULTIPLE_ANGLES_LORA_ID,
                "sha256": MULTIPLE_ANGLES_LORA_SHA256,
                "setup_hint": CHARACTER_SHEET_SETUP_HINT,
            },
        )
    (spec,) = evaluate_style_lora_selection(
        db,
        settings,
        [
            {
                "lora_id": asset.id,
                "sha256": MULTIPLE_ANGLES_LORA_SHA256,
                "strength_model": MULTIPLE_ANGLES_DEFAULT_STRENGTH,
            }
        ],
        base_model=IMAGE_LORA_BASE,
    )
    return {
        "style_loras": [spec.canonical_dict()],
        "style_sampling": dict(CHARACTER_SHEET_LORA_SAMPLING),
    }


def _decode_rgb_panel(raw: bytes) -> Image.Image:
    with Image.open(io.BytesIO(raw)) as img:
        img.load()
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (*CHARACTER_SHEET_BG_RGB, 255))
            return Image.alpha_composite(bg, rgba).convert("RGB")
        return img.convert("RGB")


def _collect_note_fragments(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        out: list[str] = []
        for item in value:
            if isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str):
                    out.append(text)
            elif isinstance(item, str):
                out.append(item)
        return out
    return []


def extract_character_sheet_note_from_material(
    requirement_payload: Mapping[str, Any] | None,
    brief_payload: Mapping[str, Any] | None = None,
    brief_note: str = "",
) -> str:
    """Build a concise physique/wardrobe consistency note from an existing material requirement."""
    req = requirement_payload or {}
    brief = brief_payload or {}
    candidates: list[str] = [
        brief_note,
        *_collect_note_fragments(brief.get("appearance")),
        *_collect_note_fragments(brief.get("must_keep")),
        *_collect_note_fragments(brief.get("era")),
        *_collect_note_fragments(req.get("physique")),
        *_collect_note_fragments(req.get("body_build")),
        *_collect_note_fragments(req.get("costume")),
        *_collect_note_fragments(req.get("wardrobe")),
        *_collect_note_fragments(req.get("era")),
        *_collect_note_fragments(req.get("description")),
    ]
    parts: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        cleaned = " ".join(str(raw or "").split()).strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            parts.append(cleaned)
    joined = "; ".join(parts)
    if len(joined) > 600:
        joined = joined[:597].rstrip(" ;,.") + "..."
    return joined


def _scale_to_fit(image: Image.Image, max_width: int, max_height: int) -> Image.Image:
    width, height = image.size
    if width <= 0 or height <= 0:
        return image
    scale = min(max_width / width, max_height / height)
    if abs(scale - 1.0) < 1e-6:
        return image
    scaled_w = max(1, min(max_width, round(width * scale)))
    scaled_h = max(1, min(max_height, round(height * scale)))
    return image.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)


def _encode_png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def compose_character_sheet(
    *,
    closeup_front_bytes: bytes,
    fullbody_headless_bytes: bytes,
    composite_width: int = COMPOSITE_WIDTH,
    composite_height: int = COMPOSITE_HEIGHT,
    outer_margin: int = CHARACTER_SHEET_OUTER_MARGIN,
    section_gap: int = CHARACTER_SHEET_SECTION_GAP,
    left_slot_width: int = CHARACTER_SHEET_LEFT_SLOT_WIDTH,
) -> dict[str, Any]:
    """Deterministically compose the exact 16:9 two-view character master sheet.

    Left zone places ``closeup_front`` (head-and-shoulders front face portrait) and
    right zone places ``fullbody_headless`` (headless full-body human physique and
    complete outfit) inside a 3584x2016 16:9 neutral gray canvas. Both panels are
    proportionally fit and centered with zero cropping, zero stretching, and zero
    text or border overlays.
    """
    raw_closeup = _decode_rgb_panel(closeup_front_bytes)
    raw_fullbody = _decode_rgb_panel(fullbody_headless_bytes)

    inner_h = composite_height - 2 * outer_margin
    right_start_x = outer_margin + left_slot_width + section_gap
    right_slot_width = composite_width - outer_margin - right_start_x
    if inner_h <= 0 or left_slot_width <= 0 or right_slot_width <= 0:
        raise ValueError("Invalid character sheet composite geometry")

    cu_img = _scale_to_fit(raw_closeup, left_slot_width, inner_h)
    fb_img = _scale_to_fit(raw_fullbody, right_slot_width, inner_h)

    composite_canvas = Image.new("RGB", (composite_width, composite_height), CHARACTER_SHEET_BG_RGB)

    cu_x = outer_margin + (left_slot_width - cu_img.width) // 2
    cu_y = outer_margin + (inner_h - cu_img.height) // 2
    fb_x = right_start_x + (right_slot_width - fb_img.width) // 2
    fb_y = outer_margin + (inner_h - fb_img.height) // 2

    composite_canvas.paste(cu_img, (cu_x, cu_y))
    composite_canvas.paste(fb_img, (fb_x, fb_y))

    return {
        "composite_sheet_bytes": _encode_png(composite_canvas),
        "composite_sheet_size": {"width": composite_width, "height": composite_height},
        "layout": {
            "version": CHARACTER_SHEET_LAYOUT_VERSION,
            "aspect_ratio": "16:9",
            "background_hex": CHARACTER_SHEET_BG_HEX,
            "background_rgb": list(CHARACTER_SHEET_BG_RGB),
            "composite_width": composite_width,
            "composite_height": composite_height,
            "outer_margin": outer_margin,
            "section_gap": section_gap,
            "left_slot_width": left_slot_width,
            "right_slot_width": right_slot_width,
            "composite_boxes": {
                "closeup_front": {
                    "x": cu_x,
                    "y": cu_y,
                    "width": cu_img.width,
                    "height": cu_img.height,
                },
                "fullbody_headless": {
                    "x": fb_x,
                    "y": fb_y,
                    "width": fb_img.width,
                    "height": fb_img.height,
                },
            },
        },
    }
