"""The one call-budget calculation for literary work.

``plan_call_budget`` answers a single question: given the *rendered* request and
a provider profile, what completion budget may this request ask for, and does it
fit the window at all?

The initial request uses the visible goal and a reasoning reserve. The 80%
limits bound both completion and total context occupancy, including the input
and safety margin. A confirmed length truncation can raise the next request
within the same limits using the prior attempt's token counts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from shine.literary.requests import CompiledRequest
from shine.llm.base import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MODEL_LIMITS_SOURCE,
    ProviderConfig,
)
from shine.llm.output_budget import (
    CONTEXT_MARGIN_TOKENS,
    CONTEXT_SOFT_SHARE,
    CREATIVE_COMPLETION_SHARE,
    MIN_CREATIVE_COMPLETION_RESERVE,
    context_headroom,
    creative_completion_cap,
)
from shine.llm.transport_policy import streaming_enabled

FORMAT_OVERHEAD_TOKENS = 256
"""The JSON keys, braces and quoting a structured answer adds to the prose."""

LENGTH_RETRY_HEADROOM = 1.25
LENGTH_RETRY_WITHOUT_BREAKDOWN = 2
BURST_INPUT_SHARE = 0.95
PURPOSE_COMPLETION_FLOOR = {"scene_prep": 16_384}

PURPOSE_GOAL_MULTIPLIER = {
    "scene": 0.55,
    "drama_scene": 0.55,
    "creative": 0.50,
    "outline": 0.45,
    "observation": 0.10,
    "qa": 0.08,
    "structured": 0.30,
    # Extracting one scene's facts into the preparation contract is structured
    # work, not creative writing. Without its own row it fell back to the
    # creative goal (4k) and a large reasoning reserve, and the model spent the
    # allowance deliberating instead of answering - the outline stalled on a
    # silent stream. Size it like the structured task it is.
    "scene_prep": 0.30,
    # The whole-project entity catalog is structured extraction (one cast/scene/
    # prop list), not creative writing; its answer grows with the cast, so it has
    # its own wider goal ceiling below rather than the creative fallback.
    "entity_catalog": 0.30,
    # The series architecture is one structured answer for the whole work (one
    # slot per scene, one registered place), so like the entity catalog its
    # answer grows with the work instead of with the length of one scene.
    "architecture": 0.30,
    # A full scene shot board carries one DirectedShot object per segment
    # (blocking, environment, timeline, camera, entry/exit state across 6-12 shots),
    # so its visible JSON exceeds the generic structured snippet cap on attempt 1.
    "scene_board": 0.80,
}
PURPOSE_MIN_GOAL = {
    "scene": 2_048,
    "drama_scene": 3_072,
    "creative": 4_096,
    "outline": 4_096,
    "observation": 1_024,
    "qa": 768,
    "structured": 1_024,
    # A source segment can cover several scenes. The visible goal is sized for
    # their facts, while the completion floor also leaves room for thinking.
    "scene_prep": 4_096,
    "entity_catalog": 2_048,
    "architecture": 2_048,
    "scene_board": 12_288,
}

# The reasoning reserve is decided here, by purpose, for every caller — one
# verdict, not a per-call override. These purposes run under the governor's
# non-creative transport (completion_cap + reasoning_effort=low), where private
# deliberation is bounded to tens of tokens (measured live), so the reserve is a
# known small margin rather than the conservative deliberation budget that let a
# capped call deliberate until the transport wall. Creative purposes keep the
# conservative reserve below because they keep the model's own thinking budget.
LOW_EFFORT_REASONING_RESERVE = 1_024
PURPOSE_REASONING_RESERVE = {
    "structured": LOW_EFFORT_REASONING_RESERVE,
    "scene_prep": LOW_EFFORT_REASONING_RESERVE,
    "outline": LOW_EFFORT_REASONING_RESERVE,
    "entity_catalog": LOW_EFFORT_REASONING_RESERVE,
    "architecture": LOW_EFFORT_REASONING_RESERVE,
    "drama_scene": 8_192,
    "scene_board": 12_288,
    "observation": 512,
    "qa": 512,
}

# The visible-output ceiling per purpose: the largest answer the task itself
# produces, independent of how long the source is. This is the budget-usage
# identification that lets a 500,000-character script be processed without a
# single call demanding a six-figure completion. A narrative outline / scene plan
# is a few thousand tokens; the entity catalog grows with the cast, so it gets a
# wider ceiling. A genuine truncation retry escalates past the goal via the
# verified hard cap, so a ceiling never silently caps a answer that really needs
# more room — it only stops the input-proportional explosion.
PURPOSE_MAX_GOAL = {
    "scene": 6_144,
    "drama_scene": 8_192,
    "creative": 12_288,
    "outline": 6_144,
    "observation": 2_048,
    "qa": 2_048,
    "structured": 6_144,
    "scene_prep": 6_144,
    "entity_catalog": 16_384,
    "architecture": 16_384,
    "scene_board": 16_384,
}


@dataclass(frozen=True)
class CallBudget:
    """One approved request budget with all of its evidence."""

    purpose: str
    input_tokens: int
    context_window_tokens: int | None
    window_verified: bool
    window_source: str
    context_soft_limit_tokens: int
    output_cap_tokens: int
    output_max_verified: bool
    output_request_tokens: int
    margin_tokens: int
    visible_goal_tokens: int
    reasoning_reserve_tokens: int
    reasoning_reserve_known: bool
    soft_input_limit: int
    burst_input_limit: int
    fits: bool
    output_floor_tokens: int | None = None
    streaming: bool = False
    refusal: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)

    @property
    def completion_cap(self) -> int:
        return max(0, self.output_request_tokens)

    @property
    def total_tokens_estimated(self) -> int:
        return self.input_tokens + self.output_request_tokens + self.margin_tokens

    def as_dict(self) -> dict[str, Any]:
        return {
            "purpose": self.purpose,
            "input_tokens_estimated": self.input_tokens,
            "context_window_tokens": self.context_window_tokens,
            "window_verified": self.window_verified,
            "window_source": self.window_source,
            "context_soft_limit_tokens": self.context_soft_limit_tokens,
            "output_cap_tokens": self.output_cap_tokens,
            "output_max_verified": self.output_max_verified,
            "completion_cap": self.output_request_tokens,
            "output_request_tokens": self.output_request_tokens,
            "margin_tokens": self.margin_tokens,
            "visible_goal_tokens": self.visible_goal_tokens,
            "reasoning_reserve_tokens": self.reasoning_reserve_tokens,
            "reasoning_reserve_known": self.reasoning_reserve_known,
            "soft_input_limit": self.soft_input_limit,
            "streaming": self.streaming,
            "burst_input_limit": self.burst_input_limit,
            "total_tokens_estimated": self.total_tokens_estimated,
            "fits": self.fits,
            "completion_share": CREATIVE_COMPLETION_SHARE,
            "output_floor_tokens": self.output_floor_tokens,
            "warnings": list(self.warnings),
            "sources": list(self.sources),
            **({"refusal": dict(self.refusal)} if self.refusal else {}),
        }


def _positive(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def default_visible_goal(input_tokens: int, purpose: str) -> int:
    """A defensible visible-output target from the input size and the task.

    The output need is bounded by the *task*, not the input length: a outline or
    a scene plan is a few thousand tokens whether the script is 500 or 500,000
    characters (the length-driven segmentation already keeps each unit small).
    Scaling the goal with the input alone let a whole-script call (entity catalog,
    top-level merge) demand a six-figure completion and deliberate until the
    transport wall. The per-purpose ceiling identifies that bounded need; the
    floor keeps a small unit from being starved, and a truncation retry still
    escalates toward the verified hard cap.
    """
    multiplier = PURPOSE_GOAL_MULTIPLIER.get(purpose, PURPOSE_GOAL_MULTIPLIER["creative"])
    floor = PURPOSE_MIN_GOAL.get(purpose, PURPOSE_MIN_GOAL["creative"])
    ceiling = PURPOSE_MAX_GOAL.get(purpose, PURPOSE_MAX_GOAL["creative"])
    scaled = int(math.ceil(input_tokens * multiplier))
    return max(floor, min(ceiling, scaled))


def _length_retry_floor(attempt: dict[str, Any], visible_goal: int) -> int:
    previous_limit = attempt["output_request_tokens"]
    completion = _positive(attempt.get("completion_tokens"))
    reasoning = attempt.get("reasoning_tokens")
    if completion is None or type(reasoning) is not int or not 0 <= reasoning <= completion:
        return max(previous_limit, completion or 0) * LENGTH_RETRY_WITHOUT_BREAKDOWN

    # Both usage figures are lower bounds when the answer hit its ceiling.
    visible = max(visible_goal, math.ceil((completion - reasoning) * LENGTH_RETRY_HEADROOM))
    thinking = math.ceil(reasoning * LENGTH_RETRY_HEADROOM)
    return max(math.ceil(previous_limit * LENGTH_RETRY_HEADROOM),
               thinking + visible + FORMAT_OVERHEAD_TOKENS)


def plan_call_budget(
    config: ProviderConfig,
    request: CompiledRequest,
    *,
    purpose: str = "creative",
    visible_goal_tokens: int | None = None,
    reasoning_reserve_tokens: int | None = None,
    output_ceiling: int | None = None,
    output_floor_tokens: int | None = None,
    truncated_attempt: dict[str, Any] | None = None,
) -> CallBudget:
    """Compute the one approved completion budget for this request.

    A caller can request an output floor directly or supply the attempt that
    hit its output limit. Both use the same cap and context headroom.
    """
    cap_info = creative_completion_cap(config)
    warnings: list[str] = []
    sources = list(cap_info.get("sources") or [])

    declared_window = _positive(config.context_window_tokens)
    window = declared_window or DEFAULT_CONTEXT_WINDOW_TOKENS
    window_verified = bool(declared_window) and config.context_window_source != DEFAULT_MODEL_LIMITS_SOURCE
    window_source = config.context_window_source if declared_window else DEFAULT_MODEL_LIMITS_SOURCE
    if not window_verified:
        warnings.append("CONTEXT_WINDOW_UNVERIFIED")

    context_limit = math.floor(window * CONTEXT_SOFT_SHARE)
    context_room = context_headroom(window, request.input_tokens)
    cap = int(cap_info["completion_cap"])
    if output_ceiling is not None:
        cap = max(0, min(cap, output_ceiling))
    if context_room < cap:
        cap = max(0, context_room)
        sources.append({"source": "shared_window_reserve", "max": cap, "kind": "constraint"})

    goal = visible_goal_tokens if isinstance(visible_goal_tokens, int) and visible_goal_tokens > 0 \
        else default_visible_goal(request.input_tokens, purpose)
    goal = min(goal, cap)

    configured_reserve = _positive(config.generation_options.get("reasoning_reserve_tokens"))
    purpose_reserve = PURPOSE_REASONING_RESERVE.get(purpose)
    reserve_known = (reasoning_reserve_tokens is not None or configured_reserve is not None
                     or purpose_reserve is not None)
    # A reasoning model's private deliberation is proportional to the task, not
    # a rounding error: low-effort purposes use the known small reserve decided
    # above; creative purposes reserve at least twice the visible goal, never
    # less than 4k, capped so one call still fits a generous window.
    reserve = reasoning_reserve_tokens or configured_reserve or purpose_reserve or \
        max(4_096, min(16_384, int(math.ceil(goal * 2.0))))
    if not reserve_known:
        warnings.append("REASONING_RESERVE_CONSERVATIVE")

    output_floor = max(output_floor_tokens or 0, PURPOSE_COMPLETION_FLOOR.get(purpose, 0))
    if truncated_attempt is not None:
        output_floor = max(output_floor, _length_retry_floor(truncated_attempt, goal))
    requested = min(cap, max(goal + reserve + FORMAT_OVERHEAD_TOKENS,
                             MIN_CREATIVE_COMPLETION_RESERVE, output_floor))

    soft_limit = max(0, context_limit - requested - CONTEXT_MARGIN_TOKENS)
    free = max(0, window - requested - CONTEXT_MARGIN_TOKENS)
    burst_limit = math.floor(free * BURST_INPUT_SHARE)

    refusal: dict[str, Any] | None = None
    # Order matters: when the source alone does not fit, the honest reason is
    # the window, not the output allowance.  Reporting "budget starved" there
    # would send the operator to look at the wrong setting.
    if context_room < MIN_CREATIVE_COMPLETION_RESERVE:
        refusal = {
            "code": "LLM_CREATIVE_CONTEXT_OVERFLOW",
            "message_zh": "本单元内容超出上下文预算，尚未发送。请拆分该单元后重试。",
            "next_action": "split_unit_then_retry",
            "input_tokens_estimated": request.input_tokens,
            "context_window_tokens": window,
            "context_soft_limit_tokens": context_limit,
            "suggested_max_input_tokens": max(0, context_limit - MIN_CREATIVE_COMPLETION_RESERVE
                                              - CONTEXT_MARGIN_TOKENS),
        }
        warnings.append("REQUEST_NOT_SENT_CONTEXT_OVERFLOW")
    elif requested < MIN_CREATIVE_COMPLETION_RESERVE:
        refusal = {
            "code": "LLM_OUTPUT_BUDGET_STARVED",
            "message_zh": "这个模型可用的输出额度太小，无法写出一场完整剧本。",
            "next_action": "choose_model_with_larger_output",
            "requested_tokens": requested,
        }

    return CallBudget(
        purpose=purpose,
        input_tokens=request.input_tokens,
        context_window_tokens=window,
        window_verified=window_verified,
        window_source=window_source,
        context_soft_limit_tokens=context_limit,
        output_cap_tokens=cap,
        output_max_verified=cap_info["output_max_verified"],
        output_request_tokens=requested,
        margin_tokens=CONTEXT_MARGIN_TOKENS,
        visible_goal_tokens=goal,
        reasoning_reserve_tokens=reserve,
        reasoning_reserve_known=reserve_known,
        soft_input_limit=soft_limit,
        burst_input_limit=burst_limit,
        fits=refusal is None,
        output_floor_tokens=output_floor or None,
        refusal=refusal,
        warnings=warnings,
        sources=sources,
        streaming=streaming_enabled(config),
    )


def schema_shape_risk(schema: dict[str, Any] | None) -> dict[str, Any]:
    """The worst-case shape of a schema, reported as risk rather than budget.

    ``maxLength x maxItems`` can describe megabytes of JSON.  It says what the
    contract *permits*, not what one answer should contain, so it is recorded
    for diagnostics and never used as the completion target.
    """
    if not isinstance(schema, dict):
        return {}
    worst_chars = 0

    def walk(node: Any, factor: int) -> None:
        nonlocal worst_chars
        if not isinstance(node, dict):
            return
        own = 1
        if node.get("type") == "array":
            own = _positive(node.get("maxItems")) or 0
        length = _positive(node.get("maxLength")) or 0
        if length and own:
            worst_chars = max(worst_chars, length * own * factor)
        for value in node.get("properties", {}).values():
            walk(value, factor * own)
        if isinstance(node.get("items"), dict):
            walk(node["items"], factor * own)

    walk(schema, 1)
    if not worst_chars:
        return {}
    return {
        "worst_case_chars": worst_chars,
        # A CJK character is ~1 token and 3 UTF-8 bytes, so the shared
        # bytes/3 estimate of a CJK-only worst case is the character count.
        "worst_case_tokens": worst_chars,
        "is_risk_only": True,
    }
