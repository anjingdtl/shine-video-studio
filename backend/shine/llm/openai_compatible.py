from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
import jsonschema
from jsonschema import Draft202012Validator

from shine.llm.base import (
    ChatMessage,
    LLMAuthError,
    LLMCapabilityError,
    LLMCatalogError,
    LLMConnectionError,
    LLMError,
    LLMFormatError,
    LLMModelNotFound,
    LLMRateLimit,
    LLMResponse,
    LLMServerError,
    LLMTimeout,
    ProviderConfig,
    parse_json_object,
)
from shine.llm.context_window import model_context_from_capabilities, provider_model_matches
from shine.llm.transport import build_text_client


def _api_root(base_url: str) -> str:
    """The API root of a base URL.

    The chat endpoint and the model catalog must be derived from the same
    root, otherwise a base URL that already points at one of them produces a
    catalog URL that cannot exist.
    """
    base = base_url.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def chat_completions_url(base_url: str) -> str:
    """Single URL builder for OpenAI-compatible and Ollama chat endpoints."""
    root = _api_root(base_url)
    if root.endswith("/v1"):
        return f"{root}/chat/completions"
    return f"{root}/v1/chat/completions"


_chat_url = chat_completions_url


def _models_url(base_url: str) -> str:
    root = _api_root(base_url)
    if root.endswith("/v1"):
        return f"{root}/models"
    return f"{root}/v1/models"


RATE_LIMIT_BACKOFF_SECONDS = (5.0, 10.0, 20.0, 30.0)
"""How long a refused call waits before it tries the provider again.

The provider answered "too many requests" and produced no answer at all, so
waiting and asking again cannot buy a second copy of one answer.  The backoff
grows because a throttled endpoint usually needs a longer pause, and it is
capped so one refusal never stalls the workbench for minutes.
"""

_rate_limit_cooldowns: dict[str, float] = {}


def _cooldown_key(base_url: str) -> str:
    return _api_root(base_url)


def note_rate_limit(base_url: str, seconds: float) -> None:
    """Remember that this endpoint refused the client for a while.

    A provider that answers 429 is throttling the whole client, not one
    request.  Every later call to the same endpoint waits for the same
    pause, so one refusal cannot turn into a dozen failed units.
    """
    key = _cooldown_key(base_url)
    until = time.monotonic() + max(0.0, seconds)
    _rate_limit_cooldowns[key] = max(_rate_limit_cooldowns.get(key, 0.0), until)


def wait_for_rate_limit(base_url: str) -> None:
    """Wait out a cooldown this endpoint is serving."""
    key = _cooldown_key(base_url)
    until = _rate_limit_cooldowns.get(key)
    if until is None:
        return
    remaining = until - time.monotonic()
    if remaining <= 0:
        _rate_limit_cooldowns.pop(key, None)
        return
    time.sleep(min(remaining, RATE_LIMIT_BACKOFF_SECONDS[-1]))


def clear_rate_limit_cooldowns() -> None:
    """Forget every cooldown (used by tests and by a deliberate restart)."""
    _rate_limit_cooldowns.clear()


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """The provider's own pause, when it states one."""
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _format_failure_details(status: int, finish_reason: str | None, usage: dict[str, Any],
                            *, provider_code: int | None = None) -> dict[str, Any]:
    """The one evidence shape a format failure carries, for every transport.

    ``status`` is the key the single outcome classifier
    (:func:`shine.literary.governor.classify_external_outcome`) reads.  A
    streaming failure that only carried ``http_status`` was filed as UNKNOWN
    even though the provider had answered (200 + a terminal finish_reason),
    which stranded the scene behind the unknown-outcome gate instead of the
    bounded "answered but unusable" retry path.  Both transports must write the
    same fact under the same key, and carry the token evidence that tells a
    starved output budget apart from a genuinely broken answer.
    """
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, dict) else {}
    reasoning = details.get("reasoning_tokens")
    return {
        "status": status,
        **({"provider_code": provider_code} if isinstance(provider_code, int) else {}),
        "finish_reason": finish_reason,
        "completion_tokens": usage.get("completion_tokens"),
        **({"reasoning_tokens": reasoning}
           if isinstance(reasoning, int) and not isinstance(reasoning, bool) else {}),
    }


class OpenAICompatibleProvider:
    """OpenAI-compatible chat completions with retries, timeouts, and JSON validation."""

    def __init__(self, config: ProviderConfig, *, follow_redirects: bool = True):
        self.config = config
        self._follow_redirects = follow_redirects

    def _client(self, url: str, timeout: float | httpx.Timeout) -> httpx.Client:
        if not self._follow_redirects:
            return build_text_client(url, timeout, follow_redirects=False)
        return build_text_client(url, timeout)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _request(self, method: str, url: str, *, payload: dict[str, Any] | None = None) -> httpx.Response:
        last_error: LLMError | None = None
        attempts = max(0, self.config.max_retries) + 1
        for attempt in range(attempts):
            wait_for_rate_limit(self.config.base_url)
            try:
                client = self._client(url, self.config.timeout_s)
            except Exception as exc:  # noqa: BLE001 - construction precedes any socket
                # The client was never built, so no connection was opened and the
                # request provably never left this machine.  httpx.InvalidURL is
                # not an HTTPError, so without this handler one unparseable host
                # NO_PROXY entry surfaced as a provider fault and blocked the
                # scene under the unknown-outcome gate.
                raise LLMConnectionError(
                    "Provider client could not be constructed",
                    details={"error": type(exc).__name__, "external_outcome": "NOT_SENT"},
                ) from None
            try:
                with client:
                    response = client.request(method, url, headers=self._headers(), json=payload)
            except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                # The connection was never established, so the provider never
                # saw the request.  No answer can exist, and a replay cannot
                # produce a second one.
                last_error = LLMConnectionError(
                    "Provider connection timed out", details={
                        "error": type(exc).__name__, "external_outcome": "NOT_SENT",
                    })
            except httpx.ConnectError as exc:
                last_error = LLMConnectionError(
                    "Provider connection failed", details={
                        "error": type(exc).__name__, "external_outcome": "NOT_SENT",
                    })
            except httpx.TimeoutException as exc:
                # The request was sent and the answer never arrived.  The
                # external outcome is unknown, so the request is NOT replayed:
                # one request must never buy two answers, and an unknown result
                # must never be dressed up as a fresh success.
                raise LLMTimeout(
                    "Provider request timed out",
                    details={"error": type(exc).__name__, "replayed": False,
                             "external_outcome": "UNKNOWN"},
                ) from None
            except httpx.HTTPError as exc:
                # The connection broke after the request was sent, so the
                # outcome is unknown for the same reason as above.
                raise LLMConnectionError(
                    "Provider connection failed",
                    details={"error": type(exc).__name__, "replayed": False,
                             "external_outcome": "UNKNOWN"},
                ) from None
            else:
                if response.status_code < 400 and (self._follow_redirects or not response.is_redirect):
                    return response
                last_error = self._classify(response)
                if isinstance(last_error, LLMRateLimit):
                    # A refused request produced no answer at all, so waiting
                    # and asking again cannot buy a second copy of one
                    # answer.  The unknown-outcome rule is untouched: a 5xx or
                    # a timeout still never replays a sent request.
                    pause = (_retry_after_seconds(response)
                             or RATE_LIMIT_BACKOFF_SECONDS[
                                 min(attempt, len(RATE_LIMIT_BACKOFF_SECONDS) - 1)])
                    note_rate_limit(self.config.base_url, pause)
                    last_error.details = {**last_error.details, "rate_limit_retries": attempt}
                    budget = min(self.config.rate_limit_retry_attempts, attempts - 1)
                    if attempt >= budget:
                        raise last_error
                    time.sleep(pause)
                    continue
                if not last_error.retryable or isinstance(last_error, LLMServerError):
                    raise last_error
            if attempt + 1 < attempts:
                time.sleep(min(2.0, 0.25 * (2**attempt)))
        if last_error is None:
            raise LLMConnectionError("Provider request failed")
        raise last_error

    def _complete_stream(self, url: str, payload: dict[str, Any], *,
                         json_mode: bool = True) -> LLMResponse | httpx.Response | None:
        """Read one SSE completion with separated deadlines.

        Returns ``None`` only when the streaming shape is refused or a
        connection cannot be established. An acknowledged stream is never
        silently submitted a second time.
        """
        from shine.llm.transport_policy import policy_for

        policy = policy_for(self.config, streaming=True)
        started = time.perf_counter()
        first_event_ms: int | None = None
        last_event_ms: int | None = None
        chunks: list[str] = []
        finish_reason: str | None = None
        saw_done = False
        usage: dict[str, Any] = {}
        body = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        headers_received = False
        # The socket read ceiling honors the policy's idle deadline, not just the
        # first-event ceiling: a reasoning model that pauses between SSE events
        # mid-answer is alive, not hung, and cutting it at the shorter
        # first-event wait filed a live stream as UNKNOWN (live 2026-11-21, the
        # crew's director/continuity steps broke after a partial answer).  The
        # larger of the two ceilings is used so a short-timeout profile is never
        # cut sooner than its first-event wait; a genuinely stuck stream still
        # fails at this ceiling and stays UNKNOWN.
        stream_read_s = max(policy.first_event_s, policy.idle_s)
        try:
            client = self._client(url, httpx.Timeout(
                connect=policy.connect_s, read=stream_read_s,
                write=stream_read_s, pool=policy.connect_s))
        except Exception:
            return None
        try:
            with client:
                with client.stream("POST", url, headers={**self._headers(),
                                                         "Accept": "text/event-stream"},
                                   json=body) as response:
                    if response.status_code >= 400 or (response.is_redirect and not self._follow_redirects):
                        # A shape refusal (400/422) means the provider does not
                        # accept the streaming shape: one plain fallback cannot
                        # buy a second answer.  Any other refusal (429/5xx) is
                        # definitive about the request itself: classify it
                        # instead of posting again through the fallback.
                        if response.status_code in (400, 422):
                            response.read()
                            return None
                        response.read()
                        raise self._classify(response)
                    # The provider acknowledged the request (200). From here a
                    # silent socket is an unknown outcome, never a shape refusal:
                    # falling back to a plain request would re-send a request the
                    # provider already accepted and could buy a second answer.
                    headers_received = True
                    # Some compatible servers ignore stream=true and return a
                    # complete JSON response. Reuse those exact bytes through
                    # the ordinary response parser instead of sending again.
                    content_type = response.headers.get("content-type", "").lower()
                    if "application/json" in content_type:
                        response.read()
                        return response
                    for line in response.iter_lines():
                        if time.perf_counter() - started > policy.total_s:
                            break
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            saw_done = True
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        now_ms = int((time.perf_counter() - started) * 1000)
                        if first_event_ms is None:
                            first_event_ms = now_ms
                        last_event_ms = now_ms
                        if isinstance(event.get("usage"), dict):
                            usage = event["usage"]
                        for choice in event.get("choices") or []:
                            delta = choice.get("delta") or {}
                            piece = delta.get("content")
                            if isinstance(piece, str) and piece:
                                chunks.append(piece)
                            if choice.get("finish_reason"):
                                finish_reason = choice["finish_reason"]
                                saw_done = True
                        if saw_done and usage:
                            break
        except (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ConnectError) as exc:
            if not headers_received:
                return None
            if not saw_done:
                raise LLMConnectionError("Provider stream broke after acknowledgement", details={
                    "external_outcome": "UNKNOWN", "streamed": True,
                    "first_event_ms": first_event_ms, "last_event_ms": last_event_ms,
                    "headers_received": True, "error_type": type(exc).__name__,
                }) from None
        except httpx.HTTPError as exc:
            if not saw_done:
                if not chunks:
                    # A read/write failure can happen after the POST was sent even
                    # when no response headers arrived; absence of headers does not
                    # prove the provider never received the request.
                    raise LLMConnectionError("Provider stream failed before content", details={
                        "external_outcome": "UNKNOWN", "streamed": True,
                        "first_event_ms": first_event_ms, "last_event_ms": last_event_ms,
                        "headers_received": headers_received, "error_type": type(exc).__name__,
                    }) from None
                raise LLMConnectionError("Provider stream broke", details={
                    "external_outcome": "UNKNOWN", "provider_text": "".join(chunks),
                    "streamed": True, "first_event_ms": first_event_ms,
                    "last_event_ms": last_event_ms, "error_type": type(exc).__name__,
                }) from None
        text = "".join(chunks)
        if not text:
            if saw_done:
                raise LLMFormatError("Provider completed stream without content", details={
                    **_format_failure_details(200, finish_reason, usage),
                    "streamed": True, "first_event_ms": first_event_ms,
                    "last_event_ms": last_event_ms,
                })
            raise LLMConnectionError("Provider stream ended without a terminal event", details={
                "external_outcome": "UNKNOWN", "streamed": True,
                "first_event_ms": first_event_ms, "last_event_ms": last_event_ms,
                "headers_received": headers_received, "error_type": "StreamEndedWithoutTerminalEvent",
            })
        if not saw_done:
            # The socket ended without a terminal event: the provider may still
            # be generating, so this is an unknown outcome, not a bad answer.
            raise LLMConnectionError("Provider stream ended without a terminal event", details={
                "external_outcome": "UNKNOWN", "provider_text": text,
                "streamed": True, "first_event_ms": first_event_ms,
                "last_event_ms": last_event_ms, "partial": True,
                "error_type": "StreamEndedWithoutTerminalEvent",
            })
        meta = {"http_status": 200, "streamed": True, "finish_reason": finish_reason,
                "first_event_ms": first_event_ms, "last_event_ms": last_event_ms}
        failure_details = {
            **_format_failure_details(200, finish_reason, usage),
            "streamed": True, "first_event_ms": first_event_ms, "last_event_ms": last_event_ms,
        }
        if finish_reason in {"length", "max_tokens", "content_filter"}:
            raise LLMFormatError("Provider completion is truncated or filtered",
                                 details={**failure_details, "provider_text": text})
        parsed = None
        if json_mode:
            try:
                parsed = parse_json_object(text)
            except LLMFormatError as exc:
                exc.details.update({**failure_details, "provider_text": text})
                raise
        return LLMResponse(
            text=text, parsed=parsed, model=self.config.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            usage=usage, raw_meta=meta,
        )

    @staticmethod
    def _classify(response: httpx.Response) -> LLMError:
        text = response.text[:500]
        if response.status_code in {401, 403}:
            return LLMAuthError("Provider rejected the API key", details={"status": response.status_code})
        if response.status_code == 404:
            return LLMModelNotFound("Provider endpoint or model was not found", details={"status": 404})
        if response.status_code == 429:
            return LLMRateLimit("Provider rate limit reached", details={"status": 429})
        if response.status_code >= 500:
            return LLMServerError("Provider server error", details={
                "status": response.status_code, "external_outcome": "UNKNOWN",
            })
        return LLMError(f"Provider rejected the request: {text}", details={"status": response.status_code})

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        schema: dict[str, Any] | None = None,
        json_mode: bool = True,
    ) -> LLMResponse:
        started = time.perf_counter()
        options = dict(self.config.generation_options)
        if ("max_completion_tokens" in options and "max_tokens" not in options
                and "api.openai.com" not in self.config.base_url):
            # OpenAI renamed the ceiling; several OpenAI-compatible providers
            # still read only the classic field.  Without it they generate until
            # they decide to stop - a live call spent 16k completion tokens
            # against a 5.8k budget and took two and a half minutes.  Sending
            # both keeps the declared ceiling enforceable everywhere.
            options["max_tokens"] = options["max_completion_tokens"]
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": [{"role": message.role, "content": message.content} for message in messages],
            "temperature": self.config.temperature,
            **options,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        url = _chat_url(self.config.base_url)
        response = None
        if self.config.streaming:
            budget = max(0, self.config.rate_limit_retry_attempts)
            streamed = None
            for attempt in range(budget + 1):
                try:
                    streamed = self._complete_stream(url, payload, json_mode=json_mode)
                    break
                except LLMRateLimit:
                    # A 429 is a refusal with no answer: waiting and asking
                    # again cannot buy a second copy of one answer.
                    if attempt >= budget:
                        raise
                    pause = RATE_LIMIT_BACKOFF_SECONDS[
                        min(attempt, len(RATE_LIMIT_BACKOFF_SECONDS) - 1)]
                    note_rate_limit(self.config.base_url, pause)
                    time.sleep(pause)
            if isinstance(streamed, LLMResponse):
                return streamed
            if isinstance(streamed, httpx.Response):
                response = streamed
            # The stream shape was refused, or no connection was established.
        if response is None:
            try:
                response = self._request("POST", url, payload=payload)
            except LLMError as exc:
                if json_mode and exc.details.get("status") in {400, 422}:
                    payload.pop("response_format", None)
                    response = self._request("POST", url, payload=payload)
                else:
                    raise
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            # The provider answered; the body was unusable.  The status is the
            # durable evidence that a response really arrived.
            raise LLMFormatError("Provider returned a non-JSON response",
                                 details={"status": response.status_code}) from exc
        if not isinstance(body, dict):
            raise LLMFormatError("Provider returned a malformed completion",
                                 details={"status": response.status_code})
        base_resp = body.get("base_resp")
        provider_code = base_resp.get("status_code") if isinstance(base_resp, dict) else None
        response_details = {"status": response.status_code}
        if isinstance(provider_code, int):
            response_details["provider_code"] = provider_code
        if isinstance(provider_code, int) and provider_code != 0:
            raise LLMError("Provider returned an error status", details=response_details)
        choices = body.get("choices") or []
        usage = body.get("usage") or {}
        # A reasoning model bills its thinking as completion. When the ceiling
        # is spent on reasoning, the visible answer is empty and only
        # finish_reason=length tells the two cases apart. Carry that evidence
        # with the error so the workbench can name a starved output budget
        # instead of reporting a generic format problem.
        format_details = _format_failure_details(
            response.status_code, choices[0].get("finish_reason") if choices else None,
            usage, provider_code=provider_code)
        if not choices:
            raise LLMFormatError("Provider returned no completions", details=format_details)
        if choices[0].get("finish_reason") in {"length", "max_tokens", "content_filter"}:
            # Keep the visible prefix: a truncated scene is not a finished
            # scene, but the text that did arrive is still the person's material
            # and is saved as a candidate rather than thrown away.
            partial = choices[0].get("message", {}).get("content", "")
            if isinstance(partial, list):
                partial = "".join(part.get("text", "") for part in partial if isinstance(part, dict))
            raise LLMFormatError("Provider completion is truncated or filtered",
                                 details={**format_details,
                                          "provider_text": partial if isinstance(partial, str) else ""})
        content = choices[0].get("message", {}).get("content", "")
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise LLMFormatError("Provider returned an empty completion", details=format_details)
        try:
            parsed = parse_json_object(content) if json_mode else None
        except LLMFormatError as exc:
            # The answer arrived.  Carry it with the error so the governor can
            # read the literary body out of a broken envelope instead of
            # reporting "the model returned nothing".
            exc.details.update({**response_details, **format_details, "provider_text": content})
            raise
        if parsed is not None and schema is not None:
            validator = Draft202012Validator(schema)
            errors = sorted(validator.iter_errors(parsed), key=lambda error: list(error.path))
            if errors:
                first = errors[0]
                raise LLMFormatError(
                    "Model JSON does not match the required schema",
                    details={**response_details, **format_details,
                             "path": "/".join(str(part) for part in first.path),
                             "validator": first.validator,
                             # The complete answer travels with the failure: one
                             # missing optional field must not destroy a scene.
                             "provider_text": content},
                )
        latency_ms = int((time.perf_counter() - started) * 1000)
        return LLMResponse(
            text=content,
            parsed=parsed,
            model=body.get("model") or self.config.model,
            latency_ms=latency_ms,
            usage=body.get("usage") or {},
            raw_meta={"id": body.get("id"), "is_mock": bool(body.get("is_mock", False)),
                      "http_status": response.status_code, "provider_code": provider_code},
        )

    def complete_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        options_override: dict[str, Any] | None = None,
        system: str = "",
    ) -> dict[str, Any]:
        """One native tool-calling turn, using this provider's own transport.

        This is the same endpoint, the same authentication and the same error
        classification as :meth:`complete`; only the request shape differs.  The
        raw JSON body is returned so the caller owns the parsing and can fall
        back deterministically when a provider ignores or rejects ``tools``.
        """
        started = time.perf_counter()
        options = dict(self.config.generation_options)
        options.update(options_override or {})
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "tools": tools,
            "tool_choice": tool_choice,
            **options,
        }
        response = self._request("POST", _chat_url(self.config.base_url), payload=payload)
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise LLMFormatError(
                "Provider returned a non-JSON response",
                details={"status": response.status_code},
            ) from exc
        if not isinstance(body, dict):
            raise LLMFormatError(
                "Provider returned a malformed completion",
                details={"status": response.status_code},
            )
        return {
            "body": body,
            "http_status": response.status_code,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    def detect_capabilities(self) -> dict[str, Any]:
        """Read the model catalog and report what it can actually prove.

        Every failure mode of a catalog endpoint - a login page, an empty
        directory, a JSON array, a missing key - is reported distinctly. A
        missing catalog endpoint is not proof that the chat endpoint fails;
        the user must confirm the Model ID with the structured generation
        probe instead. Listing requires the configured identifier or a known
        spelling of that same model from its official provider.
        """
        url = _models_url(self.config.base_url)
        try:
            response = self._request("GET", url)
        except LLMModelNotFound as exc:
            if exc.details.get("status") == 404:
                return {
                    "available": True,
                    "reachable": True,
                    "auth_ok": None,
                    "catalog_ok": False,
                    "catalog_supported": False,
                    "catalog_error_code": "LLM_CATALOG_UNAVAILABLE",
                    "models": [],
                    "model_listed": None,
                    "json_mode": "unknown",
                    "vision": None,
                    "tools": None,
                }
            raise LLMCatalogError(
                "Provider does not expose a model catalog",
                details={**exc.details, "reachable": True, "auth_ok": True, "catalog_ok": False},
            ) from exc
        try:
            body = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise LLMCatalogError(
                "Provider returned a non-JSON model catalog",
                details={"reachable": True, "auth_ok": True, "catalog_ok": False,
                         "http_status": response.status_code},
            ) from exc
        if not isinstance(body, dict):
            raise LLMCatalogError(
                "Provider model catalog is not a JSON object",
                details={"reachable": True, "auth_ok": True, "catalog_ok": False,
                         "http_status": response.status_code},
            )
        data = body.get("data") if "data" in body else body.get("models")
        if data is None:
            raise LLMCatalogError(
                "Provider model catalog has no model list",
                details={"reachable": True, "auth_ok": True, "catalog_ok": False,
                         "http_status": response.status_code},
            )
        if not isinstance(data, list):
            raise LLMCatalogError(
                "Provider model catalog is not a list of models",
                details={"reachable": True, "auth_ok": True, "catalog_ok": False,
                         "http_status": response.status_code},
            )
        models = []
        model_metadata = []
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                model_id = str(item["id"])
                models.append(model_id)
                declared = {"id": model_id}
                context_window = item.get("context_window", item.get("context_window_tokens"))
                max_output = item.get("max_output_tokens")
                if isinstance(context_window, int) and not isinstance(context_window, bool) and context_window > 0:
                    declared["context_window_tokens"] = context_window
                if isinstance(max_output, int) and not isinstance(max_output, bool) and max_output > 0:
                    declared["max_output_tokens"] = max_output
                if len(declared) > 1:
                    model_metadata.append(declared)
        extra = body.get("capabilities") or {}
        protocol = extra.get("review_response_protocol") if isinstance(extra, dict) else None
        review = {}
        if protocol is not None:
            decoder = extra.get("review_decoder_sha256")
            if (protocol != "local-review-json-schema-v1" or not isinstance(decoder, str)
                    or not re.fullmatch("[a-f0-9]{64}", decoder)):
                raise LLMCapabilityError("Review response protocol declaration is invalid")
            review = {"review_response_protocol": protocol, "review_decoder_sha256": decoder}
        result = {
            "available": True,
            "reachable": True,
            "auth_ok": True,
            "catalog_ok": True,
            "catalog_supported": True,
            "models": models[:200],
            "model_listed": any(
                provider_model_matches(self.config.base_url, self.config.model, model) for model in models
            ),
            "json_mode": "assumed",
            "vision": None,
            "tools": None,
            **review,
        }
        if model_metadata:
            result["model_metadata"] = model_metadata[:200]
        model_context = model_context_from_capabilities(
            {"model_metadata": model_metadata}, self.config.base_url, self.config.model,
        )
        if model_context["context_window_tokens"] is not None or model_context["max_output_tokens"] is not None:
            result["model_context"] = model_context
        return result


def validate_with_jsonschema(instance: dict[str, Any], schema: dict[str, Any]) -> None:
    try:
        jsonschema.validate(instance=instance, schema=schema)
    except jsonschema.ValidationError as exc:
        raise LLMFormatError(
            "Model JSON does not match the required schema",
            details={"path": "/".join(str(part) for part in exc.absolute_path)},
        ) from exc
