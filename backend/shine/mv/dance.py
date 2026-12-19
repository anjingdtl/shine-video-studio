"""Opt-in, shot-local choreography for the existing MV timeline and Ref2VA job."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DANCE_RULE_VERSION = "mv-dance-1"
DANCE_PLAN_KEY = "dance_director"
Move = Literal["groove", "step_touch", "sweep", "quarter_turn", "side_travel", "resolve"]
Intensity = Literal["gentle", "moderate", "strong"]
MOVES: tuple[Move, ...] = ("groove", "step_touch", "sweep", "quarter_turn", "side_travel", "resolve")
MOVE_EN: dict[Move, str] = {
    "groove": "settle into a compact knee pulse and restrained shoulder sway",
    "step_touch": "make two grounded side step-touches with an easy arm swing",
    "sweep": "sweep one arm outward as the weight shifts across the planted feet",
    "quarter_turn": "shift weight, turn a quarter around the supporting foot, then face front again",
    "side_travel": "travel sideways in two measured steps and land without sliding",
    "resolve": "bring the feet back under the hips and resolve with a quiet hand accent",
}
MV_DANCE_STATUS = {
    "choreography": "可与现有三种出片配方配合；不改变声部、母带或接续。",
    "lora": "舞蹈模型只用于 ComfyUI · PDD 8步 / 原生20步 · H3 Ref2VA INT8。切换其他配方前先关掉本段的舞蹈模型。",
    "video": "跟跳视频只用于 ComfyUI · PDD 8步 / 原生20步，截取本段指定片段，仅取动作，不使用参考音轨。",
}


class DanceChoices(BaseModel):
    """The editable fields allowed to alter a single segment, not its clock or cast."""

    model_config = ConfigDict(extra="forbid", strict=True)
    style: Literal["pop", "urban", "lyrical"] = "pop"
    intensity: Intensity = "moderate"
    formation: Literal["single", "together"] = "single"
    video_asset_id: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    video_start_ms: Annotated[int, Field(ge=0, le=3_600_000)] = 0
    video_length_ms: Annotated[int, Field(ge=1000, le=8000)] = 4000

class DancePlan(DanceChoices):
    version: Literal["mv-dance-1"] = DANCE_RULE_VERSION
    source: Literal["local", "llm"] = "local"
    move: Move
    entry_support: Literal["left", "right", "neutral"]
    exit_support: Literal["left", "right", "neutral"]
    accent_samples: Annotated[list[int], Field(max_length=4)] = Field(default_factory=list)
    input_start: int = Field(ge=0)
    input_end: int = Field(ge=1)

    def canonical(self) -> dict[str, Any]:
        result = self.model_dump()
        if not self.video_asset_id:
            for key in ("video_asset_id", "video_start_ms", "video_length_ms"):
                result.pop(key, None)
        return result


def canonical_dance_plan(raw: Any, start: int, end: int) -> dict[str, Any] | None:
    if raw is None:
        return None
    plan = DancePlan.model_validate(raw)
    if (plan.input_start, plan.input_end) != (start, end):
        # An existing manual split/merge invalidates ONLY this advisory plan.
        # The soundtrack clock, other authored fields and historical revision remain intact.
        return None
    if sorted(set(plan.accent_samples)) != plan.accent_samples or any(
        not start <= value < end for value in plan.accent_samples
    ):
        raise ValueError("MV_DANCE_ACCENT_OUTSIDE_SEGMENT")
    return plan.canonical()


def accent_samples(
    beats: Sequence[Mapping[str, Any]], start: int, end: int, sample_rate: int,
) -> list[int]:
    """Reuse detected transient hints; do not fabricate beat markers or change the master clock."""
    candidates: list[tuple[float, int]] = []
    for row in beats:
        if not isinstance(row, Mapping):
            continue
        at, strength = row.get("sample"), row.get("strength")
        if type(at) is int and start <= at < end and type(strength) in (float, int):
            if math.isfinite(strength) and strength > 0:
                candidates.append((strength, at))
    separated: list[int] = []
    for _, sample in sorted(candidates, key=lambda p: (-p[0], p[1])):
        if all(abs(sample - other) >= sample_rate // 3 for other in separated):
            separated.append(sample)
            if len(separated) == 4:
                break
    return sorted(separated)


def make_dance_plan(
    *, start: int, end: int, ordinal: int, predecessor: Mapping[str, Any] | None,
    choices: DanceChoices, accents: list[int], move: Move | None = None,
) -> DancePlan:
    entry = (predecessor or {}).get("exit_support") or "neutral"
    return DancePlan(
        **choices.model_dump(), input_start=start, input_end=end, entry_support=entry,
        exit_support="right" if ordinal % 2 else "left",
        accent_samples=accents, move=move or MOVES[(ordinal - 1) % len(MOVES)],
        source="llm" if move else "local",
    )


def dance_visual_prompt(base: str, raw: Mapping[str, Any] | None, sample_rate: int) -> str:
    if not raw:
        return base
    plan = DancePlan.model_validate(raw)
    mood = {"pop": "clean pop", "urban": "grounded street", "lyrical": "soft lyrical"}[plan.style]
    cast = (
        "The already staged performers mirror the move without exchanging positions."
        if plan.formation == "together"
        else "Only the already staged featured performer executes the featured move."
    )
    accents = ", ".join(f"{(p - plan.input_start) / sample_rate:.2f}s" for p in plan.accent_samples)
    beat = (
        f" Aim for broad movement accents near these approximate offsets in the new action: {accents}."
        if accents else " Sustain the phrase naturally without assigning exact beat timestamps."
    )
    entry = (
        f"Carry the existing {plan.entry_support}-side weight support into the new movement without resetting."
        if plan.entry_support != "neutral"
        else "Keep the opening posture and camera compatible with the surrounding shot."
    )
    video = (
        " Use the motion-reference video only for movement and timing, never for face, costume, scene or audio."
        if plan.video_asset_id else ""
    )
    return (
        f"{base.rstrip()}\n{cast} Use {mood} choreography with {plan.intensity} effort: "
        f"{MOVE_EN[plan.move]}. {entry} Finish the phrase with weight supported on the {plan.exit_support} side. "
        f"Keep feet grounded, hands readable and gestures clear of the mouth; preserve the assigned "
        f"singing expression, framing and screen direction.{beat}{video}"
    ).lstrip()


def strip_dance_visual_prompt(prompt: str, raw: Mapping[str, Any] | None, sample_rate: int) -> str:
    """Remove only the exact suffix we authored, not later hand edits."""
    suffix = dance_visual_prompt("", raw, sample_rate)
    if suffix and (prompt == suffix or prompt.endswith("\n" + suffix)):
        return prompt[:-len(suffix)].rstrip()
    return prompt
