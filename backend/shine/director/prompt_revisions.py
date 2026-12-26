"""A shot's H3 prompt, previewed, edited and frozen by a person.

The compiler stays the default author.  This module adds the second author: the
person watching the shot table.  A frozen revision is submitted verbatim instead
of the compiled prompt, and it stays in effect until the thing it was written
*for* changes.

The uniqueness rule this module keeps:

* **One manifest.**  The reference list a prompt is compared against is the
  very manifest the request carries.  Nothing rebuilds a second, approximate
  copy of it.
* **One validity answer.**  A frozen prompt is valid for one exact situation:
  the same references, the same dialogue and the same duration.  Every other
  fact of the shot may change without touching it.
* **One resolution.**  ``resolve_manual_prompt`` is the only place that
  decides whether the compiled text or the frozen text is submitted, so the
  render path and the package readiness check can never disagree.

The official prompt-writing guidance is reviewed here as warnings.  Nothing in
this module refuses a save or a freeze because of style.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from shine.director.contracts import digest_of
from shine.director.models import ShotPromptRevision
from shine.h3.compiler import COMPILER_VERSION, RULE_VERSION, SKILL_SHA256
from shine.h3.spec_review import review_h3_prompt, serialise, split_h3_sections
from shine.models import Shot, ShotAssetBinding, utcnow
from shine.schemas import ReferenceUse
from shine.services import add_audit

MANUAL_SOURCE = "manual-frozen-v1"
MAX_MANUAL_PROMPT_CHARS = 12000
_GENERATION_MODES = {"T2VA", "I2VA", "FL2VA", "L2VA", "Ref2VA"}

#: Why a frozen prompt is not the one being submitted.  Each name says which
#: fact of the shot moved out from under the text.
REASON_REFERENCES_CHANGED = "MANUAL_PROMPT_REFERENCES_CHANGED"
REASON_DIALOGUE_CHANGED = "MANUAL_PROMPT_DIALOGUE_CHANGED"
REASON_DURATION_CHANGED = "MANUAL_PROMPT_DURATION_CHANGED"
REASON_MODE_CHANGED = "MANUAL_PROMPT_MODE_CHANGED"

REASON_LABELS: dict[str, str] = {
    REASON_REFERENCES_CHANGED: "参考素材变了，人工提示词里的角色编号已不对应",
    REASON_DIALOGUE_CHANGED: "这一镜的台词变了，人工提示词不再包含现在的台词",
    REASON_DURATION_CHANGED: "这一镜的时长变了，人工提示词里的时间点不再合适",
    REASON_MODE_CHANGED: "这一次的生片方式变了，人工提示词不是按它写的",
}


@dataclass
class ManualPromptResolution:
    """What will actually be submitted for one shot, and where it came from."""

    prompt: str
    sections: dict[str, str]
    prompt_sha256: str
    source: str
    """``compiler`` or ``manual``: which text is being submitted."""
    status: str | None = None
    """Why a frozen prompt is not in effect, when one exists but cannot be used."""
    warnings: list[str] = field(default_factory=list)
    revision_id: str | None = None

    @property
    def manual(self) -> bool:
        return self.source == "manual"


def _binding_inputs(db, shot: Shot):
    from shine.schemas import ShotBindingInput

    rows = db.scalars(select(ShotAssetBinding).where(
        ShotAssetBinding.shot_id == shot.id).order_by(ShotAssetBinding.ordinal)).all()
    return [
        ShotBindingInput(asset_id=row.asset_id, use_as=ReferenceUse(row.use_as),
                         role=row.role, frame_role=row.frame_role, ordinal=row.ordinal)
        for row in rows
    ]


def reference_signature(manifest) -> list[dict[str, str]]:
    """The label-to-asset mapping the request actually carries.

    ``<Subject 1>`` means one specific performer.  This is the pair that must
    not change under a frozen prompt, so it is read off the real manifest rather
    than from a second, approximate copy of it.
    """
    return [{"label": item.label, "asset_id": item.asset_id} for item in manifest]


def content_signature(spec) -> dict[str, Any]:
    """The parts of the shot a written prompt describes by name.

    The spoken lines and the clip length are quoted inside the prompt text, so
    a change to either makes the written text wrong.  The story beat and the
    camera are not: a frozen prompt *is* the picture, and the crew may keep
    rewriting the beat around it.
    """
    return {
        "dialogue": [
            {"speaker_id": line.speaker_id, "text": line.text,
             "start_s": line.start_s, "end_s": line.end_s}
            for line in spec.dialogue
        ],
        "duration_target_s": spec.duration_target_s,
    }


def validity_digest(references: list[dict[str, str]], content: dict[str, Any]) -> str:
    """The one digest that says "this prompt still describes this shot"."""
    return digest_of({"references": references, "content": content})


def _latest(db, shot_id: str, status: str | None = None) -> ShotPromptRevision | None:
    query = select(ShotPromptRevision).where(ShotPromptRevision.shot_id == shot_id)
    if status:
        query = query.where(ShotPromptRevision.status == status)
    return db.scalars(query.order_by(ShotPromptRevision.revision.desc())).first()


def _spec_of(shot: Shot):
    from shine.schemas import ShotSpec

    return ShotSpec.model_validate(shot.spec)


def _manual_inactive_reason(row: ShotPromptRevision, *, manifest, spec,
                             request_mode: str) -> str | None:
    """Why a frozen prompt may not be submitted, or ``None`` when it may.

    Each reason names one fact of the shot.  A frozen prompt that does not
    describe the current shot is never submitted: a prompt that names the wrong
    performer renders the wrong face, and a prompt that quotes the wrong line
    speaks the wrong words.
    """
    if row.mode != request_mode:
        return REASON_MODE_CHANGED
    if list(row.reference_set or []) != reference_signature(manifest):
        return REASON_REFERENCES_CHANGED
    if dict(row.content_signature or {}) != content_signature(spec):
        current = content_signature(spec)
        stored = dict(row.content_signature or {})
        if stored.get("duration_target_s") != current.get("duration_target_s"):
            return REASON_DURATION_CHANGED
        return REASON_DIALOGUE_CHANGED
    return None


def resolve_manual_prompt(db, shot: Shot, *, compiled, manifest, spec,
                          ignore_manual: bool = False) -> ManualPromptResolution:
    """Decide whether the compiled text or the frozen text is submitted.

    This is the only place that makes that decision, so the render path and the
    package readiness check always answer the same question.
    """
    if ignore_manual:
        return ManualPromptResolution(
            prompt=compiled.prompt, sections=dict(compiled.sections),
            prompt_sha256=compiled.prompt_sha256, source="compiler",
            warnings=list(compiled.warnings),
        )
    row = _latest(db, shot.id, "FROZEN")
    if row is None:
        return ManualPromptResolution(
            prompt=compiled.prompt, sections=dict(compiled.sections),
            prompt_sha256=compiled.prompt_sha256, source="compiler",
            warnings=list(compiled.warnings),
        )
    reason = _manual_inactive_reason(row, manifest=manifest, spec=spec,
                                      request_mode=compiled.mode.value)
    if reason is not None:
        # The frozen text is kept, not deleted: it becomes effective again the
        # moment the shot returns to the situation it was written for.
        return ManualPromptResolution(
            prompt=compiled.prompt, sections=dict(compiled.sections),
            prompt_sha256=compiled.prompt_sha256, source="compiler",
            status=reason,
            warnings=[*compiled.warnings, REASON_LABELS.get(reason, reason)],
        )
    warnings = serialise(review_h3_prompt(
        row.prompt, dict(row.sections or {}), mode=row.mode,
        dialogue=spec.dialogue, duration_s=spec.duration_target_s,
        defined_labels={item.label for item in manifest},
    ))
    return ManualPromptResolution(
        prompt=row.prompt, sections=dict(row.sections or {}),
        prompt_sha256=row.prompt_sha256, source="manual",
        warnings=warnings, revision_id=row.id,
    )


def manual_status_for(db, shot: Shot, row: ShotPromptRevision) -> str | None:
    """Why a frozen prompt is currently inactive, without compiling the shot.

    The table needs this to avoid showing "人工冻结" over a prompt that will not
    be submitted.  The generation mode is a function of the reference manifest,
    so identical references and identical quoted facts imply the identical mode:
    the cheap comparison is also the exact one.
    """
    from shine.director.contracts import request_shot_spec
    from shine.services import manifest_from_shot_bindings

    # The timeline the request is compiled on: a continued shot's sits behind its held tail.
    spec = request_shot_spec(_spec_of(shot))
    manifest = manifest_from_shot_bindings(db, shot)
    if list(row.reference_set or []) != reference_signature(manifest):
        return REASON_REFERENCES_CHANGED
    if dict(row.content_signature or {}) != content_signature(spec):
        stored = dict(row.content_signature or {})
        current = content_signature(spec)
        if stored.get("duration_target_s") != current.get("duration_target_s"):
            return REASON_DURATION_CHANGED
        return REASON_DIALOGUE_CHANGED
    return None


def frozen_prompt_for(db, shot: Shot) -> tuple[ShotPromptRevision | None, str | None]:
    """The frozen revision of this shot, or the reason it cannot be used.

    Callers that do not hold the request manifest use this to answer "does this
    shot have a frozen prompt?" without re-deriving one.
    """
    row = _latest(db, shot.id, "FROZEN")
    return (row, None) if row is not None else (None, None)


def _reference_purpose(item: Any) -> str:
    use_as = item.use_as.value if hasattr(item.use_as, "value") else str(getattr(item, "use_as", "") or "")
    asset_role = str(getattr(item, "asset_role", "") or "").lower()
    role = str(getattr(item, "role", "") or "").lower()
    if use_as == "subject":
        return "身份参考（仅在入画时保持外观，不要求每帧出现）"
    if use_as == "picture":
        if getattr(item, "frame_role", None):
            return f"关键帧参考（{item.frame_role.value if hasattr(item.frame_role, 'value') else item.frame_role}）"
        if role == "continuity_derivative":
            return "连续性画面参考"
        if asset_role == "prop":
            return "道具外观参考"
        if asset_role == "scene":
            return "场景与环境参考"
        return "构图/画面参考"
    if use_as == "video":
        from shine.foundation.h3_references import VIDEO_REFERENCE_PURPOSES, video_reference_purpose

        if role == "continuity_derivative":
            return "同场连续性参考（整帧视频参考）"
        if purpose := video_reference_purpose(role):
            return (
                f"整帧视频参考（用途标注：{VIDEO_REFERENCE_PURPOSES[purpose]}；"
                "H3 会整体参考原视频画面与运动，不硬隔离动作/运镜）"
            )
        return "运动/同场连续性参考（整帧视频参考）"
    if use_as == "audio":
        return "音色/环境声参考"
    return "参考素材"


def derive_shot_inspection(
    spec: Any,
    manifest: list[Any] | None = None,
    *,
    compiled_prompt: str = "",
    sections: dict[str, str] | None = None,
    prompt_sha256: str | None = None,
    compiler_version: str | None = None,
) -> dict[str, Any]:
    """Read-only spatial schematic + Prompt Inspector projection derived from ShotSpec + compiler output.

    Strictly derived from existing frozen facts (``ShotSpec.world``, ``blocking``,
    ``camera``, ``internal_cuts``, ``timeline``, ``dialogue``, ``ReferenceManifest``)
    and the single ``H3PromptCompiler`` output. Never fabricates numeric coordinates,
    never writes to the ledger, never calls an LLM, and never builds a second prompt.
    """
    from shine.asset_identity import split_character_names
    from shine.h3.narrator import is_narrator_speaker
    from shine.media.continuity import shot_framing_scale
    from shine.schemas import DistanceBand

    tokens = dict(getattr(spec, "character_tokens", None) or {})

    def norm_name(raw: Any) -> str:
        text = str(raw or "").strip()
        return tokens.get(text, text) if text else ""

    blocking = getattr(spec, "blocking", None)
    placements = list(getattr(blocking, "placements", None) or []) if blocking is not None else []
    state_changes = list(getattr(blocking, "state_changes", None) or []) if blocking is not None else []
    cuts = list(getattr(spec, "internal_cuts", None) or [])
    dialogue = list(getattr(spec, "dialogue", None) or [])
    camera = dict(getattr(spec, "camera", None) or {})
    world = getattr(spec, "world", None)

    # 1. Per-subshot visibility (exact same M1 tri-state semantics as continuity_engine & H3PromptCompiler).
    from shine.asset_identity import shot_visible_characters

    opening_visible = shot_visible_characters(spec, 0.0)

    sub_shots: list[dict[str, Any]] = [{
        "index": 1,
        "start_s": 0.0,
        "visible_subjects": list(opening_visible),
        "explicit_empty": blocking is not None and len(opening_visible) == 0,
        "inherited_legacy": False,
    }]
    for idx, cut in enumerate(cuts, start=2):
        raw_chars = getattr(cut, "characters", None)
        if raw_chars is None:
            sub_vis = shot_visible_characters(spec, float(cut.start_s))
            inherited = True
            explicit_empty = False
        else:
            sub_vis = shot_visible_characters(spec, float(cut.start_s))
            inherited = False
            explicit_empty = len(sub_vis) == 0
        sub_shots.append({
            "index": idx,
            "start_s": float(cut.start_s),
            "visible_subjects": sub_vis,
            "explicit_empty": explicit_empty,
            "inherited_legacy": inherited,
        })

    visible_subjects: list[str] = []
    for sub in sub_shots:
        for name in sub["visible_subjects"]:
            if name not in visible_subjects:
                visible_subjects.append(name)

    narrator_present = False
    offscreen_speakers: list[str] = []
    for line in dialogue:
        for sp in split_character_names(str(getattr(line, "speaker_id", "") or "")):
            if not sp:
                continue
            if is_narrator_speaker(sp):
                narrator_present = True
            elif sp not in visible_subjects and sp not in offscreen_speakers:
                offscreen_speakers.append(sp)

    # 2. Spatial schematic view (non-proportional; unknown stays unknown).
    placement_by_char: dict[str, Any] = {}
    for pl in placements:
        name = norm_name(getattr(pl, "character", ""))
        if name and name not in placement_by_char:
            placement_by_char[name] = pl

    regions_out = [
        {"id": r.id, "description": r.description}
        for r in (world.regions if world is not None else [])
    ]
    formations_out = [
        {
            "id": f.id,
            "label": f.label or f.id.replace("_", " "),
            "region_id": f.region_id,
            "facing": f.facing,
            "extent": f.extent,
            "contact": f.contact.value if f.contact is not None else None,
            "gaps": [
                {
                    "target": g.target,
                    "band": g.band.value if hasattr(g.band, "value") else str(g.band or "unknown"),
                    "note": g.note,
                }
                for g in (f.gaps or [])
            ],
        }
        for f in (world.formations if world is not None else [])
    ]

    actors_out: list[dict[str, Any]] = []
    seen_actors: set[str] = set()
    for wa in (world.actors if world is not None else []):
        name = norm_name(wa.character)
        if not name:
            continue
        seen_actors.add(name)
        pl = placement_by_char.get(name)
        actors_out.append({
            "character": name,
            "region_id": wa.region_id,
            "formation_id": wa.formation_id,
            "position": wa.position,
            "posture": wa.posture or (getattr(pl, "posture", "") if pl is not None else ""),
            "facing": wa.facing,
            "prop_state": wa.prop_state or (getattr(pl, "prop_state", None) if pl is not None else None),
            "visible_in_opening": name in opening_visible,
            "visible_in_shot": name in visible_subjects,
            "gaze_target": norm_name(getattr(pl, "gaze_target", "")) if pl is not None else "",
            "zone": (pl.zone.value if hasattr(pl.zone, "value") else str(pl.zone)) if pl is not None else "",
            "screen_facing": (
                pl.facing.value if hasattr(pl.facing, "value") else str(pl.facing)
            ) if pl is not None else "",
        })
    for name, pl in placement_by_char.items():
        if name in seen_actors:
            continue
        seen_actors.add(name)
        actors_out.append({
            "character": name,
            "region_id": "",
            "formation_id": "",
            "position": "",
            "posture": getattr(pl, "posture", ""),
            "facing": "",
            "prop_state": getattr(pl, "prop_state", None),
            "visible_in_opening": True,
            "visible_in_shot": True,
            "gaze_target": norm_name(getattr(pl, "gaze_target", "")),
            "zone": pl.zone.value if hasattr(pl.zone, "value") else str(pl.zone),
            "screen_facing": pl.facing.value if hasattr(pl.facing, "value") else str(pl.facing),
        })

    movements_out = [
        {
            "subject": norm_name(ch.subject),
            "start_s": float(ch.start_s),
            "end_s": float(ch.end_s),
            "from_position": ch.from_position,
            "to_position": ch.to_position,
            "posture": ch.posture.value if hasattr(ch.posture, "value") else ch.posture,
            "facing": ch.facing,
            "prop_state": ch.prop_state,
            "movement": ch.movement,
        }
        for ch in state_changes
    ]

    camera_intent_keys = (
        "camera_setup", "shot_size", "scene_angle", "scene_angle_end",
        "move", "camera_height", "focus_subject", "movement", "lens", "angle",
    )
    camera_intent = {
        k: str(camera[k]).strip()
        for k in camera_intent_keys
        if str(camera.get(k) or "").strip()
    }
    if "focus_subject" in camera_intent:
        camera_intent["focus_subject"] = norm_name(camera_intent["focus_subject"])

    spatial = {
        "non_proportional": True,
        "scale": world.scale if world is not None else "",
        "landmarks": list(world.landmarks) if world is not None else [],
        "regions": regions_out,
        "formations": formations_out,
        "actors": actors_out,
        "movements": movements_out,
        "camera_intent": camera_intent,
        "sub_shots": sub_shots,
    }

    # 3. Prompt Inspector grouping (hard facts vs soft suggestions vs omitted facts).
    hard_facts: list[dict[str, str]] = [
        {
            "source_field": "spec.blocking.placements / internal_cuts.characters",
            "label": "本镜可见人物",
            "value": "、".join(visible_subjects) if visible_subjects else "[]（明确空画面）",
        },
    ]
    if offscreen_speakers:
        hard_facts.append({
            "source_field": "spec.dialogue[].speaker_id",
            "label": "画外说话者（仅声音，不入画）",
            "value": "、".join(offscreen_speakers),
        })
    if world is not None:
        if world.scale:
            hard_facts.append({"source_field": "spec.world.scale", "label": "场景尺度", "value": world.scale})
        for f in world.formations:
            gap_desc = ", ".join(
                f"→{g.target}: {g.band.value if hasattr(g.band, 'value') else g.band}"
                for g in (f.gaps or [])
            )
            parts = [p for p in (f.region_id, f.contact.value if f.contact else "", gap_desc) if p]
            hard_facts.append({
                "source_field": f"spec.world.formations[{f.id}]",
                "label": f"阵营 {f.label or f.id}",
                "value": " · ".join(parts) if parts else "已登记",
            })
    for ch in movements_out:
        desc = " ".join(p for p in (
            f"{ch['from_position']}→{ch['to_position']}" if (ch["from_position"] or ch["to_position"]) else "",
            ch["posture"] or "",
            ch["prop_state"] or "",
            ch["movement"],
        ) if p)
        hard_facts.append({
            "source_field": "spec.blocking.state_changes",
            "label": f"物理变化 {ch['subject']} ({ch['start_s']:g}–{ch['end_s']:g}s)",
            "value": desc or "状态更新",
        })
    if dialogue:
        hard_facts.append({
            "source_field": "spec.dialogue",
            "label": "对白台词",
            "value": f"{len(dialogue)} 句（按时码冻结）",
        })

    soft_suggestions: list[dict[str, str]] = []
    soft_labels = (
        ("shot_size", "景别"),
        ("camera_setup", "机位方案"),
        ("scene_angle", "机位方向"),
        ("angle", "摄影机角度"),
        ("lens", "镜头焦段"),
        ("move", "运镜方式"),
        ("camera_height", "机位高度"),
        ("focus_subject", "摄影主焦点"),
        ("foreground_parallax", "前景视差"),
    )
    for key, zh_label in soft_labels:
        val = str(camera.get(key) or "").strip()
        if val:
            if key == "focus_subject":
                val = norm_name(val)
            soft_suggestions.append({
                "source_field": f"spec.camera.{key}",
                "label": zh_label,
                "value": val,
            })

    omitted_facts: list[dict[str, str]] = []
    framing = shot_framing_scale(camera)
    distant = world is not None and any(
        gap.band in {DistanceBand.FAR, DistanceBand.VERY_FAR}
        for formation in world.formations for gap in formation.gaps
    )
    if distant and framing in {"close", "medium close", "medium"}:
        omitted_facts.append({
            "source_field": "spec.world.formations",
            "reason": f"当前为 {framing} 近/中景，远距离敌方/外围阵营保留在画外世界事实，不写入本镜画面描述。",
        })
    offscreen_world_actors = [a["character"] for a in actors_out if not a["visible_in_shot"]]
    if offscreen_world_actors:
        omitted_facts.append({
            "source_field": "spec.world.actors",
            "reason": (
                f"画外人物（{'、'.join(offscreen_world_actors)}）"
                "保留其世界位置与姿态，不写入本镜 In frame 站位。"
            ),
        })
    if len(opening_visible) < 2 and camera.get("axis_rule"):
        omitted_facts.append({
            "source_field": "spec.camera.axis_rule",
            "reason": "本镜开场少于 2 名可见人物，2.21.0 编译器省略无关的 180° 全局轴线套话以降低提示词负担。",
        })

    manifest_items = list(manifest or [])
    references_out = [
        {
            "label": item.label,
            "asset_id": item.asset_id,
            "use_as": item.use_as.value if hasattr(item.use_as, "value") else str(item.use_as),
            "role": item.role,
            "asset_role": getattr(item, "asset_role", None),
            "entity_id": item.entity_id,
            "sha256": item.sha256,
            "purpose": _reference_purpose(item),
        }
        for item in manifest_items
    ]
    manifest_sha256 = (
        digest_of(reference_signature(manifest_items))
        if manifest_items
        else None
    )
    prompt_text = compiled_prompt or ""
    estimated_tokens = max(1, round(len(prompt_text) / 4)) if prompt_text else 0

    return {
        "spatial": spatial,
        "visibility": {
            "visible_subjects": visible_subjects,
            "offscreen_speakers": offscreen_speakers,
            "narrator_present": narrator_present,
        },
        "prompt_inspector": {
            "compiler_version": compiler_version,
            "prompt_sha256": prompt_sha256,
            "manifest_sha256": manifest_sha256,
            "char_count": len(prompt_text),
            "estimated_tokens": estimated_tokens,
            "sections": dict(sections or {}),
            "references": references_out,
            "hard_facts": hard_facts,
            "soft_suggestions": soft_suggestions,
            "omitted_facts": omitted_facts,
        },
    }


def _prompt_preview_body(db, project, shot: Shot):
    """Use the selected template for both preview and manual-prompt freezing."""
    from shine.director.package import latest_package
    from shine.schemas import CreateJob
    from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy

    template = DEFAULT_STRATEGY
    package = latest_package(db, project.id)
    if package is not None:
        raw = ((package.manifest or {}).get("binding") or {}).get("strategy")
        if isinstance(raw, dict):
            try:
                template = GenerationStrategy.model_validate(raw)
            except ValueError:
                pass
    return CreateJob(shot_id=shot.id, strategy=template.model_dump(mode="json"))


def _opening_guide(db, shot: Shot, plan) -> dict[str, Any]:
    """The shot's explicit first-frame guide and the named reasons it cannot be honoured.

    Nothing is derived for a shot nobody chose a guide for: an ordinary picture stays ordinary.
    """
    from shine.director.streamline import opening_guide_view

    if not getattr(plan, "opening_placements", None):
        return {"slot": None, "blockers": []}
    try:
        return opening_guide_view(db, shot, plan)
    except Exception:  # noqa: BLE001 - a bad binding is the table's and the request's to name
        return {"slot": None, "blockers": []}


def shot_prompt_view(db, project, shot: Shot, *, compiler_preview: bool = False) -> dict[str, Any]:
    """The prompt a person would edit: the compiler's preview plus the frozen row."""
    # The timeline the prompt is written on: a continued shot's sits behind its held tail, so the
    # dialogue and the duration the editor shows are the ones the compiler and the request use.
    from shine.director.contracts import request_shot_spec
    from shine.media.continuity import resolve_next_first_frame_source
    from shine.services import make_render_request

    spec = request_shot_spec(_spec_of(shot))
    frozen = _latest(db, shot.id, "FROZEN")
    _next_job, next_first_info = resolve_next_first_frame_source(db, project.id, shot)
    payload: dict[str, Any] = {
        "shot_id": shot.id,
        "shot_revision": shot.revision,
        "duration_target_s": spec.duration_target_s,
        "characters": list(spec.characters),
        "dialogue": [line.model_dump(mode="json") for line in spec.dialogue],
        "has_bindings": bool(_binding_inputs(db, shot)),
        "generation_mode_override": spec.generation_mode_override or "auto",
        "motion_lora_preset": spec.motion_lora_preset,
        "tail_continuity_mode": spec.tail_continuity_mode or "auto",
        "next_first_frame_source": next_first_info,
        # What the person chose for this shot's opening picture, and whether it can be honoured:
        # read off the plan, so the editor shows it before any request is attempted.
        "opening_placements": dict(spec.opening_placements or {}),
        "opening_guide": _opening_guide(db, shot, _spec_of(shot)),
        "mode_resolution": None,
    }
    try:
        request, _assets, meta = make_render_request(
            db, project, shot, _prompt_preview_body(db, project, shot),
            ignore_manual_prompt=compiler_preview,
            # The preview must answer for the mode this project really renders
            # in, not the development mock's inferred one.
            require_ref2va=True,
        )
        payload.update({
            "mode": request.generation_mode.value,
            "mode_resolution": meta.get("mode_resolution"),
            "strategy_projection": meta.get("strategy_projection"),
            "motion_lora_resolution": meta.get("motion_lora_resolution"),
            "prompt": request.compiled_prompt or "",
            "sections": request.compiled_prompt_sections,
            "prompt_sha256": request.prompt_sha256,
            "labels": meta.get("labels") or {},
            "warnings": list(meta.get("warnings") or []),
            "compiler_version": request.compiler_version,
            "source": meta.get("source") or "compiler",
            "manual_status": meta.get("manual_status"),
            "inspection": derive_shot_inspection(
                spec,
                request.reference_manifest,
                compiled_prompt=request.compiled_prompt or "",
                sections=request.compiled_prompt_sections,
                prompt_sha256=request.prompt_sha256,
                compiler_version=request.compiler_version,
            ),
        })
    except HTTPException as exc:
        detail = exc.detail
        payload.update({
            "mode": None,
            "mode_resolution": detail.get("mode_resolution") if isinstance(detail, dict) else None,
            "prompt": "",
            "sections": {},
            "prompt_sha256": None,
            "labels": {},
            "warnings": [],
            "compiler_version": None,
            "source": "compiler",
            "manual_status": None,
            "blocked": detail if isinstance(detail, dict) else {
                "code": "PROMPT_PREVIEW_BLOCKED", "message": str(detail)},
            "inspection": derive_shot_inspection(spec, None),
        })
    if frozen is not None:
        payload["frozen"] = {
            "id": frozen.id,
            "revision": frozen.revision,
            "shot_revision": frozen.shot_revision,
            "mode": frozen.mode,
            "prompt": frozen.prompt,
            "sections": frozen.sections,
            "prompt_sha256": frozen.prompt_sha256,
            "spec_report": frozen.spec_report,
            "frozen_at": frozen.frozen_at.isoformat() + "Z" if frozen.frozen_at else None,
        }
    else:
        payload["frozen"] = None
    return payload


def save_shot_prompt(
    db, project, shot: Shot, *, prompt: str, mode: str, freeze: bool,
    expected_revision: int | None, actor: str = "user",
) -> dict[str, Any]:
    """Store one prompt revision; freezing makes it the submitted text."""
    from shine.services import make_render_request

    if expected_revision is not None and expected_revision != shot.revision:
        raise HTTPException(409, {
            "code": "SHOT_REVISION_CHANGED",
            "message": "镜头已更新，请刷新后再改提示词",
            "current_revision": shot.revision,
        })
    text = (prompt or "").strip()
    if not text:
        raise HTTPException(422, {"code": "SHOT_PROMPT_EMPTY", "message": "提示词不能为空"})
    if len(text) > MAX_MANUAL_PROMPT_CHARS:
        raise HTTPException(422, {
            "code": "SHOT_PROMPT_TOO_LONG",
            "message": f"提示词最多 {MAX_MANUAL_PROMPT_CHARS} 个字符",
            "chars": len(text),
        })
    if mode not in _GENERATION_MODES:
        raise HTTPException(422, {"code": "SHOT_PROMPT_MODE_INVALID", "mode": mode})
    from shine.h3.mode_policy import MODE_POLICY_MESSAGE, ModePolicyError, require_project_mode

    try:
        require_project_mode(mode)
    except ModePolicyError as exc:
        # Pure text-only T2VA and unintegrated L2VA remain refused; Ref2VA,
        # controlled I2VA, and FL2VA are all valid modes to freeze.
        raise HTTPException(422, {
            "code": exc.code,
            "message": MODE_POLICY_MESSAGE,
            "mode": mode,
            "required_mode": "Ref2VA",
        }) from exc

    # The reference list and the mode are read off the request this shot would
    # actually make, so the frozen text is recorded against the same facts the
    # render will compare it with. Use the same template as the preview so the
    # selected FL2VA accelerator cannot change the mode/reference projection.
    request, _assets, _meta = make_render_request(
        db, project, shot, _prompt_preview_body(db, project, shot),
        ignore_manual_prompt=True, require_ref2va=True)
    manifest = request.reference_manifest
    # Read off the request itself: a continued shot's lines sit behind its held tail on the
    # timeline the render speaks them on.
    spec = request.shot_spec
    references = reference_signature(manifest)
    content = content_signature(spec)
    sections = split_h3_sections(text, mode)
    report = review_h3_prompt(
        text, sections, mode=mode, dialogue=spec.dialogue,
        duration_s=spec.duration_target_s,
        defined_labels={item.label for item in manifest},
    )
    previous = db.scalars(select(ShotPromptRevision).where(
        ShotPromptRevision.shot_id == shot.id)).all()
    revision = max((row.revision for row in previous), default=0) + 1
    row = ShotPromptRevision(
        project_id=shot.project_id,
        shot_id=shot.id,
        shot_revision=shot.revision,
        revision=revision,
        status="DRAFT",
        mode=mode,
        prompt=text,
        sections=sections,
        prompt_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        reference_set=references,
        content_signature=content,
        manifest_sha256=validity_digest(references, content),
        spec_report=report,
        created_by=actor,
    )
    if freeze:
        for other in previous:
            if other.status == "FROZEN":
                other.status = "SUPERSEDED"
        row.status = "FROZEN"
        row.frozen_at = utcnow()
    db.add(row)
    db.flush()
    if freeze:
        from shine.services import bump_shot_revision

        # The picture changes, so every take of the previous text is stale.
        # The frozen prompt itself is bound to the references, the dialogue and
        # the duration, so this revision bump does not disturb it.
        bump_shot_revision(
            db, project, shot, actor=actor,
            event_type="SHOT_PROMPT_FROZEN",
            payload={"prompt_revision": row.revision, "prompt_sha256": row.prompt_sha256,
                     "spec_warnings": len(report)},
        )
    add_audit(
        db, actor, "SHOT_PROMPT_FROZEN" if freeze else "SHOT_PROMPT_SAVED", "shot", shot.id,
        {"revision": row.revision, "prompt_sha256": row.prompt_sha256, "mode": mode,
         "warnings": len(report), "compiler_version": COMPILER_VERSION,
         "rule_version": RULE_VERSION, "skill_sha256": SKILL_SHA256},
        project_id=shot.project_id,
    )
    db.flush()
    return {
        "id": row.id, "revision": row.revision, "shot_revision": shot.revision,
        "status": row.status, "prompt_sha256": row.prompt_sha256,
        "sections": row.sections, "warnings": report,
    }


def unfreeze_shot_prompt(db, project, shot: Shot, *, actor: str = "user") -> dict[str, Any]:
    """Return this shot to the compiler's prompt."""
    row = _latest(db, shot.id, "FROZEN")
    if row is None:
        return {"shot_id": shot.id, "unfrozen": False}
    row.status = "SUPERSEDED"
    add_audit(db, actor, "SHOT_PROMPT_UNFROZEN", "shot", shot.id,
              {"prompt_revision": row.revision, "prompt_sha256": row.prompt_sha256},
              project_id=shot.project_id)
    db.flush()
    return {"shot_id": shot.id, "unfrozen": True, "prompt_revision": row.revision}


__all__ = [
    "MANUAL_SOURCE",
    "REASON_DIALOGUE_CHANGED",
    "REASON_DURATION_CHANGED",
    "REASON_LABELS",
    "REASON_MODE_CHANGED",
    "REASON_REFERENCES_CHANGED",
    "ManualPromptResolution",
    "content_signature",
    "frozen_prompt_for",
    "manual_status_for",
    "reference_signature",
    "resolve_manual_prompt",
    "save_shot_prompt",
    "shot_prompt_view",
    "unfreeze_shot_prompt",
    "validity_digest",
]
