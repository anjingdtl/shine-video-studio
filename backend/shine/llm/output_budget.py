"""Provider completion and shared context limits with auditable sources.

Apply the 80% planning share to the model's output maximum and context window.
The configured and adapter caps are absolute constraints. Reasoning tokens
count toward the completion ceiling when the provider bills them that way.
Project defaults supply planning numbers without certifying model capability.
"""
from __future__ import annotations

import math
from dataclasses import replace

from shine.llm.base import DEFAULT_MAX_OUTPUT_TOKENS, DEFAULT_MODEL_LIMITS_SOURCE, ProviderConfig

CREATIVE_COMPLETION_SHARE = 0.80
CONTEXT_SOFT_SHARE = 0.80
CONTEXT_MARGIN_TOKENS = 512
MIN_CREATIVE_COMPLETION_RESERVE = 4_096
COMPLETION_LENGTH_REASONS = frozenset({"length", "max_tokens"})
ANTHROPIC_DEFAULT_MAX_TOKENS = 4_096


def context_headroom(window: int, input_tokens: int) -> int:
    """How many completion tokens fit under the shared context soft limit."""
    return math.floor(window * CONTEXT_SOFT_SHARE) - input_tokens - CONTEXT_MARGIN_TOKENS


def _positive_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _adapter_cap(config: ProviderConfig) -> int | None:
    """The per-kind adapter ceiling the request itself cannot exceed."""
    if config.kind == "anthropic":
        option_max = config.generation_options.get("max_tokens")
        option_max = _positive_int(option_max) if not isinstance(option_max, bool) else None
        if option_max:
            return option_max
        return ANTHROPIC_DEFAULT_MAX_TOKENS
    return None


def _probed_cap(config: ProviderConfig) -> int | None:
    """A cap an actual probe established, when the profile recorded one."""
    return _positive_int(config.generation_options.get("probed_max_output_tokens"))


def adapter_token_semantics(config: ProviderConfig) -> dict:
    """How one adapter counts the completion budget, recorded for the audit.

    The three kinds do not mean the same thing by "max tokens": an
    OpenAI-compatible request caps visible plus reasoning completion, an
    Ollama request caps generated tokens, and an Anthropic ``max_tokens`` is
    the whole assistant turn.  Recording the semantics keeps a later reader
    from comparing two adapters' numbers as if they were the same unit.
    """
    semantics = {
        "openai_compatible": "max_completion_tokens caps visible+reasoning completion tokens",
        "ollama": "max_tokens caps generated tokens for this call",
        "anthropic": "max_tokens caps the whole assistant turn",
        "mock": "no provider budget applies",
    }
    return {"capability_class": config.kind,
            "completion_budget_semantics": semantics.get(config.kind, "unknown adapter semantics")}


def creative_completion_cap(config: ProviderConfig, *, estimated_input_tokens: int | None = None) -> dict:
    """The per-call completion cap for one creative call, with its sources.

    Three different things can bound a completion budget and they are not
    interchangeable evidence:

    * a *capability* bound - the provider declared it in its model metadata,
      or a probe established it.  Only these may certify the ceiling.
    * a *constraint* - the profile's configured cap or the adapter's own
      ceiling.  A configuration states what the operator allows, never what
      the model can do, so it can only lower the cap.
    * a *fallback* - no capability evidence at all, so the conservative
      default applies and ``output_max_verified`` stays False.

    Returns completion_cap, output_max_verified, capability_basis, sources,
    share and ``requires_capability_confirmation``.
    """
    sources: list[dict] = []
    declared = _positive_int(config.max_output_tokens)
    probed = _probed_cap(config)
    configured = _positive_int(config.generation_options.get("max_completion_tokens"))
    adapter_cap = _adapter_cap(config)
    output_source = config.max_output_source or config.context_window_source
    is_project_default = output_source == DEFAULT_MODEL_LIMITS_SOURCE

    if probed:
        sources.append({"source": "probed_output_max", "max": probed, "kind": "capability"})
    if declared and not is_project_default:
        sources.append({"source": "provider_declared_max_output", "max": declared,
                        "kind": "capability"})
    elif declared and is_project_default:
        sources.append({"source": "project_default_max_output", "max": declared,
                        "kind": "default"})
    if configured:
        sources.append({"source": "profile_configured_cap", "max": configured,
                        "kind": "constraint"})
    if adapter_cap:
        sources.append({"source": "adapter_cap", "max": adapter_cap, "kind": "constraint"})

    capability = [int(item["max"]) for item in sources if item["kind"] == "capability"]
    constraints = [int(item["max"]) for item in sources if item["kind"] == "constraint"]
    if capability:
        ceiling = min(capability)
        basis = "capability_min_chain"
    elif declared:
        ceiling = declared
        basis = "project_default_min_chain"
    else:
        ceiling = DEFAULT_MAX_OUTPUT_TOKENS
        basis = "unverified_conservative_ceiling"
        sources.append({"source": "conservative_default_not_declared", "max": ceiling,
                        "kind": "fallback"})

    cap = min([math.floor(ceiling * CREATIVE_COMPLETION_SHARE), *constraints])
    window = _positive_int(config.context_window_tokens)
    if window and estimated_input_tokens is not None:
        remaining = max(0, context_headroom(window, max(0, estimated_input_tokens)))
        if remaining < cap:
            cap = remaining
            sources.append({"source": "shared_window_reserve", "max": remaining,
                            "kind": "constraint"})
    verified = bool(capability)
    return {
        "completion_cap": cap,
        "output_max_verified": verified,
        "capability_basis": basis,
        "requires_capability_confirmation": not verified,
        "sources": sources,
        "share": CREATIVE_COMPLETION_SHARE,
        **adapter_token_semantics(config),
    }


def usage_summary(usage: dict | None) -> dict:
    """A readable extraction of a response usage object.

    input_tokens / output_tokens come from the provider's own usage; the
    reasoning count is what the provider reports inside completion details -
    it is never estimated, and stays unavailable when the provider does not
    report it, because guessing a reasoning number would be evidence the
    workbench does not have.
    """
    usage = usage if isinstance(usage, dict) else {}
    input_tokens = _positive_int(usage.get("prompt_tokens"))
    if input_tokens is None:
        input_tokens = _positive_int(usage.get("input_tokens"))
    output_tokens = _positive_int(usage.get("completion_tokens"))
    if output_tokens is None:
        output_tokens = _positive_int(usage.get("output_tokens"))
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, dict) else {}
    reasoning = _positive_int(details.get("reasoning_tokens"))
    if reasoning is None:
        reasoning = _positive_int(details.get("reasoning"))
    if reasoning is None:
        reasoning = _positive_int(usage.get("reasoning_tokens"))
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning if reasoning is not None else None,
        "reasoning_available": reasoning is not None,
    }


def truncated_output(exc: Exception) -> bool:
    """True when an LLMError says the provider ended the completion early.

    A truncated completion is never a finished scene script: the task must
    stop as INCOMPLETE/NEEDS_REVIEW, keep any persisted evidence, and let a
    new request continue from the persisted boundary instead of pretending.
    """
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        finish = details.get("finish_reason")
        if finish in COMPLETION_LENGTH_REASONS or finish == "content_filter":
            return True
    return "truncated" in str(exc).casefold()


def apply_output_budget(config: ProviderConfig, budget: dict) -> ProviderConfig:
    """Inject the computed completion cap into the request, per adapter kind.

    The cap is the whole per-call completion budget (visible text, JSON
    overhead and any reasoning tokens the provider bills as completion).

    ``reasoning_effort`` travels with the budget because the cap only makes
    sense together with it: a reasoning model that deliberates for the whole
    ceiling produces no visible answer at all.  Measured live on this
    provider: with the ceiling alone the model spent the ceiling on thinking
    and the answer arrived truncated; with ``low`` the same request used ~100
    reasoning tokens and finished in seconds.

    A profile's configured ``max_completion_tokens`` is the operator stating the
    budget they will accept for this model, and a caller's cap is a per-stage
    measurement of what a stage needs.  A stage measurement must never talk the
    operator into a smaller budget than they set, so the configured value is a
    floor on the cap: it can raise a stage that was sized for a model that does
    not deliberate, and it can never lower one.  Without that floor a 6144 cap
    measured on a non-reasoning model silently overrules the operator on a
    reasoning one — measured on deepseek-v4-flash, the stage spent the cap
    thinking and the answer arrived truncated at 2802 characters while the
    profile the operator had raised was never consulted.
    """
    cap = budget.get("completion_cap")
    streaming = bool(budget.get("streaming"))
    effort = str(budget.get("reasoning_effort") or "").strip()
    configured = _positive_int(config.generation_options.get("max_completion_tokens"))
    if configured and isinstance(cap, int) and configured > cap:
        cap = configured
    if isinstance(config.kind, str) and cap:
        if config.kind == "openai_compatible":
            options = {**config.generation_options, "max_completion_tokens": cap}
            if effort:
                options.setdefault("reasoning_effort", effort)
            return replace(config, generation_options=options, streaming=streaming)
        if config.kind == "ollama":
            return replace(config, generation_options={
                **config.generation_options, "max_tokens": cap}, streaming=streaming)
        if config.kind == "anthropic":
            return replace(config, generation_options={
                **config.generation_options, "max_tokens": cap}, streaming=streaming)
    # The module-level import above is the only `replace`: the fallback path
    # (a kind with no dedicated branch, e.g. the mock provider) used to
    # reference an import that only existed inside the branches and died with
    # UnboundLocalError.
    return replace(config, streaming=streaming)


def estimate_input_tokens(text: str) -> int:
    """The same deliberately conservative estimate the agent calls use.

    CJK costs about one token per character and UTF-8 spends three bytes on
    it; dividing the byte count by three over-estimates ASCII, which is the
    safe direction for a budget that refuses rather than truncates.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text.encode("utf-8")) / 3))


def context_overflow(config: ProviderConfig, estimated_input_tokens: int) -> dict | None:
    """The refusal evidence when the input cannot fit the shared window.

    Returns None when the request fits; otherwise a named-evidence dict.  A
    refusal raised from this check is provably NOT_SENT: the request never
    left the workbench, so a new request after a real fix is a new decision,
    not a replay of an unknown outcome.
    """
    window = config.context_window_tokens
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        return None
    headroom = context_headroom(window, estimated_input_tokens)
    if headroom >= MIN_CREATIVE_COMPLETION_RESERVE:
        return None
    return {
        "code": "LLM_CREATIVE_CONTEXT_OVERFLOW",
        "context_window_tokens": window,
        "context_soft_limit_tokens": math.floor(window * CONTEXT_SOFT_SHARE),
        "estimated_input_tokens": estimated_input_tokens,
        "headroom_tokens": headroom,
        "required_reserve_tokens": MIN_CREATIVE_COMPLETION_RESERVE,
        "external_outcome": "NOT_SENT",
    }
