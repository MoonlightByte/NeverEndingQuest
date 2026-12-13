"""Provider-aware API client for multi-model support.

Routes API calls to the correct provider (OpenAI, Gemini, LM Studio)
based on the active MODEL_PROVIDER setting. Normalizes all responses
to the OpenAI response shape so callsites don't need provider-specific code.

create_completion() is a thin routing layer. Callsites own their
model and params via named config dicts in model_config.py.
"""
import time
from core.ai import history_markers as hm
from uuid import uuid4

from utils.openai_client import get_openai_client

_UNSET = object()  # sentinel: distinguishes "not provided" from "explicitly None"


# ---------------------------------------------------------------------------
# Provider-neutral errors and OpenAI-shaped response wrappers
# ---------------------------------------------------------------------------

class ProviderCallError(RuntimeError):
    """Transport/provider failure with stable request correlation metadata."""

    def __init__(self, provider, model, task_id=None, original_error=None, message=None):
        self.provider = provider
        self.model = model
        self.task_id = task_id
        self.original_error = original_error
        task_label = task_id or "unregistered"
        detail = message or (
            f"{type(original_error).__name__}: {original_error}"
            if original_error is not None
            else "unknown provider error"
        )
        super().__init__(
            f"{provider} call failed for {task_label} using {model}: {detail}"
        )


class ProviderEmptyResponse(ProviderCallError):
    """Provider returned no usable text for a callsite that requires content."""

    def __init__(
        self,
        provider,
        model,
        task_id=None,
        finish_reason=None,
        original_error=None,
        incomplete_reason=None,
    ):
        self.finish_reason = finish_reason
        # #2046: the Responses endpoint's own incomplete_details.reason, when
        # the answer ended incomplete (a typed fact for the debug log).
        self.incomplete_reason = incomplete_reason
        reason = finish_reason or "unknown"
        super().__init__(
            provider=provider,
            model=model,
            task_id=task_id,
            original_error=original_error,
            message=f"empty/non-text response (finish_reason={reason})",
        )

class _TokenDetails:
    """Minimal stand-in for the SDK's prompt/completion token detail objects."""
    __slots__ = ("cached_tokens", "reasoning_tokens")

    def __init__(self, cached_tokens=0, reasoning_tokens=0):
        self.cached_tokens = cached_tokens
        self.reasoning_tokens = reasoning_tokens


class _Usage:
    """Minimal wrapper matching openai.types.CompletionUsage.

    Carries the cached-prompt and reasoning token counts so the capture layer
    can report prompt-cache hits: the provider child serializes usage to
    primitives, and without these two fields every call reads as uncached.
    """
    __slots__ = ("prompt_tokens", "completion_tokens", "total_tokens",
                 "prompt_tokens_details", "completion_tokens_details",
                 "cache_write_tokens", "gemini_thinking_tokens", "gemini_cached_tokens")

    def __init__(self, prompt_tokens=0, completion_tokens=0, total_tokens=0,
                 cached_tokens=0, reasoning_tokens=0, cache_write_tokens=0,
                 gemini_thinking_tokens=0, gemini_cached_tokens=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens
        self.prompt_tokens_details = _TokenDetails(cached_tokens=cached_tokens)
        self.completion_tokens_details = _TokenDetails(reasoning_tokens=reasoning_tokens)
        # #1289: prompt tokens written to Claude's prompt cache (billed at their
        # own price); always 0 on every other provider.
        self.cache_write_tokens = cache_write_tokens
        # Gemini only: the thinking tokens Google bills as output and the
        # implicitly cached part of the prompt, read only by the session cost
        # line (utils/session_spend). They are not in model_dump and never
        # change the counts shown or tracked; 0 on every other provider.
        self.gemini_thinking_tokens = gemini_thinking_tokens
        self.gemini_cached_tokens = gemini_cached_tokens

    def model_dump(self):
        dumped = {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.prompt_tokens_details.cached_tokens,
            "reasoning_tokens": self.completion_tokens_details.reasoning_tokens,
        }
        if self.cache_write_tokens:
            dumped["cache_write_tokens"] = self.cache_write_tokens
        return dumped


def usage_detail_counts(usage):
    """Return (cached_tokens, reasoning_tokens) from any SDK-shaped usage object."""
    cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0)
    reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", 0)
    return int(cached or 0), int(reasoning or 0)


def usage_cache_write_count(usage):
    """#1289: Claude's prompt-cache write tokens from a usage object or dict; 0 elsewhere."""
    value = usage.get("cache_write_tokens", 0) if isinstance(usage, dict) else getattr(
        usage, "cache_write_tokens", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


GEMINI_PRICING_USAGE_KEYS = ("gemini_thinking_tokens", "gemini_cached_tokens")


def usage_gemini_pricing_counts(usage):
    """Gemini's thinking and cached token counts for pricing, as a dict holding
    only the non-zero ones (empty for every other provider). Reads a usage
    object or dict."""
    counts = {}
    for key in GEMINI_PRICING_USAGE_KEYS:
        value = usage.get(key, 0) if isinstance(usage, dict) else getattr(usage, key, 0)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            counts[key] = value
    return counts


class _Message:
    """Minimal wrapper matching openai.types.chat.ChatCompletionMessage."""
    __slots__ = ("content", "role")

    def __init__(self, content, role="assistant"):
        self.content = content
        self.role = role


class _Choice:
    """Minimal wrapper matching openai.types.chat.ChatCompletionChoice."""
    __slots__ = ("message", "index", "finish_reason")

    def __init__(self, message, index=0, finish_reason="stop"):
        self.message = message
        self.index = index
        self.finish_reason = finish_reason


class _NormalizedResponse:
    """Wraps any provider response into the OpenAI ChatCompletion shape.

    Guarantees:
        response.choices[0].message.content  -> str
        response.usage.prompt_tokens         -> int
        response.usage.completion_tokens     -> int
        response.usage.total_tokens          -> int
    """
    __slots__ = (
        "choices",
        "usage",
        "model",
        "id",
        "provider",
        "task_id",
        "raw_response",
        "sent_messages",
        "_usage_invocation_id",
        "__weakref__",
    )

    def __init__(
        self,
        content,
        usage_dict,
        model="",
        response_id="",
        finish_reason="stop",
        provider="",
        task_id=None,
        raw_response=None,
        usage_invocation_id=None,
    ):
        self.choices = [
            _Choice(_Message(content), finish_reason=finish_reason or "unknown")
        ]
        self.usage = _Usage(
            prompt_tokens=usage_dict.get("prompt_tokens", 0),
            completion_tokens=usage_dict.get("completion_tokens", 0),
            total_tokens=usage_dict.get("total_tokens", 0),
            cached_tokens=usage_dict.get("cached_tokens", 0) or 0,
            reasoning_tokens=usage_dict.get("reasoning_tokens", 0) or 0,
            cache_write_tokens=usage_cache_write_count(usage_dict),
            **usage_gemini_pricing_counts(usage_dict),
        )
        self.model = model
        self.id = response_id
        self.provider = provider
        self.task_id = task_id
        self.raw_response = raw_response
        # The request actually sent when the adapter reshaped it (#389);
        # None when the caller's array went out unchanged. Capture and API
        # evidence read this so they describe the request that produced the
        # answer, not the one the provider rejected.
        self.sent_messages = None
        self._usage_invocation_id = usage_invocation_id

    def model_dump(self):
        return {
            "id": self.id,
            "model": self.model,
            "provider": self.provider,
            "task_id": self.task_id,
            "choices": [
                {
                    "index": self.choices[0].index,
                    "finish_reason": self.choices[0].finish_reason,
                    "message": {
                        "role": self.choices[0].message.role,
                        "content": self.choices[0].message.content,
                    },
                }
            ],
            "usage": self.usage.model_dump(),
        }


def _integer_token_count(value):
    return int(value) if isinstance(value, (int, float)) else 0


def _finish_reason_value(value):
    if isinstance(value, str):
        return value
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return name
    raw_value = getattr(value, "value", None)
    if isinstance(raw_value, str):
        return raw_value
    return "unknown"


def _normalize_provider_response(
    response,
    provider,
    requested_model,
    task_id=None,
    usage_invocation_id=None,
):
    """Return one response shape or raise a correlated empty-response error."""
    content = None
    finish_reason = "unknown"
    content_error = None

    choices = getattr(response, "choices", None) if response is not None else None
    if isinstance(choices, (list, tuple)) and choices:
        choice = choices[0]
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None) if message is not None else None
        finish_reason = _finish_reason_value(getattr(choice, "finish_reason", None))
    elif response is not None:
        candidates = getattr(response, "candidates", None)
        if isinstance(candidates, (list, tuple)) and candidates:
            finish_reason = _finish_reason_value(
                getattr(candidates[0], "finish_reason", None)
            )
        try:
            content = response.text
        except Exception as exc:
            content_error = exc

    if not isinstance(content, str) or not content.strip():
        raise ProviderEmptyResponse(
            provider=provider,
            model=requested_model,
            task_id=task_id,
            finish_reason=finish_reason,
            original_error=content_error,
            incomplete_reason=getattr(response, "incomplete_reason", None),
        )

    usage = getattr(response, "usage", None)
    if usage is not None:
        usage_dict = {
            "prompt_tokens": _integer_token_count(
                getattr(usage, "prompt_tokens", 0)
            ),
            "completion_tokens": _integer_token_count(
                getattr(usage, "completion_tokens", 0)
            ),
            "total_tokens": _integer_token_count(getattr(usage, "total_tokens", 0)),
        }
        cached_tokens, reasoning_tokens = usage_detail_counts(usage)
        usage_dict["cached_tokens"] = cached_tokens
        usage_dict["reasoning_tokens"] = reasoning_tokens
        cache_write_tokens = usage_cache_write_count(usage)
        if cache_write_tokens:
            usage_dict["cache_write_tokens"] = cache_write_tokens
    else:
        usage_meta = getattr(response, "usage_metadata", None)
        usage_dict = {
            "prompt_tokens": _integer_token_count(
                getattr(usage_meta, "prompt_token_count", 0)
            ),
            "completion_tokens": _integer_token_count(
                getattr(usage_meta, "candidates_token_count", 0)
            ),
            "total_tokens": _integer_token_count(
                getattr(usage_meta, "total_token_count", 0)
            ),
        }
        # Gemini cost line: thinking (billed as output) and the implicitly
        # cached prompt part, carried for pricing only; the counts above, and
        # so every count shown, tracked or captured, are as before.
        for key, field in (("gemini_thinking_tokens", "thoughts_token_count"),
                           ("gemini_cached_tokens", "cached_content_token_count")):
            value = _integer_token_count(getattr(usage_meta, field, 0))
            if value > 0:
                usage_dict[key] = value

    reported_model = getattr(response, "model", None)
    if not isinstance(reported_model, str) or not reported_model:
        reported_model = requested_model
    response_id = getattr(response, "id", None)
    if not isinstance(response_id, str) or not response_id.strip():
        response_id = getattr(response, "response_id", None)
    if not isinstance(response_id, str):
        response_id = ""

    return _NormalizedResponse(
        content=content,
        usage_dict=usage_dict,
        model=reported_model,
        response_id=response_id,
        finish_reason=finish_reason,
        provider=provider,
        task_id=task_id,
        raw_response=response,
        usage_invocation_id=usage_invocation_id,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_client():
    """Get the appropriate API client for the current provider.

    For OpenAI / legacy / lmstudio this returns an openai.OpenAI instance.
    For Gemini the raw client is not directly useful at callsites -- use
    create_completion() instead.
    """
    return get_openai_client()


def create_completion(messages, model, temperature=None, retry_attempt=0, **kwargs):
    """Provider-aware completion wrapper -- thin routing layer.

    Routes to OpenAI, Gemini, or LM Studio based on MODEL_PROVIDER.
    Returns an OpenAI-shaped response regardless of provider.

    This wrapper does exactly two things:
    1. Route to the correct provider API
    2. Translate parameters natively for that provider

    It does NOT inject reasoning_effort, thinking_level, or other params.
    The callsite owns its parameters via named config dicts in model_config.py.

    Args:
        messages: list of {"role": ..., "content": ...} dicts (OpenAI format)
        model: model identifier string (e.g. "gpt-5.2", "gemini-3.1-pro-preview")
        temperature: optional float temperature (used by legacy/lmstudio,
                     GPT-5.x at reasoning=none only)
        retry_attempt: unused (kept for backwards compatibility)
        **kwargs: provider-specific params from callsite config dicts
                  (reasoning_effort, thinking_level, etc.).
                  top_p is stripped. response_format uses _UNSET sentinel
                  (default=JSON mode, None=plain text, other=forwarded).

    Returns:
        An object with .choices[0].message.content and .usage attributes.
    """
    import model_config

    # --- Pop wrapper-only params (never forwarded to provider) ---
    task_id = kwargs.pop("task_id", None)
    from model_registry import CREATOR_MARK_TASK
    creator_check = task_id == CREATOR_MARK_TASK
    request_provider = kwargs.pop("_request_provider", None)
    # Private live-request snapshot; never an SDK payload or capture option.
    local_endpoint = kwargs.pop("_request_local_endpoint", None)
    usage_invocation_id = kwargs.pop("_usage_invocation_id", None)
    if not isinstance(usage_invocation_id, str) or not usage_invocation_id.strip():
        usage_invocation_id = str(uuid4())
    if request_provider is None:
        # Backward-compatible fallback for infrastructure probes and any caller
        # not yet routed through capture_and_fanout. Runtime callsites pass the
        # provider snapshot used to select their config. Inside a module build
        # it is the provider the build started on (#2018).
        from utils.build_inputs import build_provider

        request_provider = build_provider()
    if request_provider not in model_config.PROVIDER_MODELS:
        raise ValueError(f"Unknown request provider: {request_provider}")
    kwargs.pop("top_p", None)
    _response_format = kwargs.pop("response_format", _UNSET)
    # #1963: set only by multi_model_capture._fire_primary_with_retry, which
    # makes the in-process resends itself, counted. Never sent to a provider.
    _sdk_max_retries = kwargs.pop("_sdk_max_retries", None)
    single_attempt = kwargs.pop("_single_attempt", False)
    if single_attempt:
        _sdk_max_retries = 0
    # #1981: the connection class's deadline for an in-process call, set by
    # the same capture layer as a CLIENT option (the request's own ``timeout``
    # means a caller-owned policy). Never sent to a provider.
    _sdk_timeout = kwargs.pop("_sdk_timeout", None)
    # Observational transport-phase callback from the live-provider child
    # (#409): never forwarded to a provider, never affects routing.
    _phase_emit = kwargs.pop("_phase_emit", None)
    # #1981 S3: set only by multi_model_capture's in-process attempts: True
    # once the caller was superseded (Reset, Load) or the save stopped; the
    # streamed answer is then closed at once. Never sent to a provider.
    _stop_check = kwargs.pop("_stop_check", None)
    # #1981 S3 O1: set only by multi_model_capture's in-process attempts:
    # (monotonic time, seconds), the try's wall; a stream still being read
    # then is closed (TryWallReached). Never sent to a provider.
    _try_wall = kwargs.pop("_try_wall", None)
    # #2090: set only by the live-provider parent on the last silent try of a Local/Custom interview: the reply
    # schema is left out, the rest of the request (the outline included) is the same. Never sent to a provider.
    _local_plain_reply = kwargs.pop("_local_plain_reply", False)
    # #2090 RA1: the typed asks of the last published reply, passed by the startup wizard for a Local/Custom T092 only
    # (startup_wizard.get_ai_response). Never sent to a provider; read only in the Local/Custom gate below.
    _local_asked = kwargs.pop("_local_asked", None)
    # Per-callsite output ceiling (OpenAI only; set by the capture layer from
    # model_registry.OPENAI_OUTPUT_CEILING_CHARS). Never forwarded to a provider.
    _output_ceiling = kwargs.pop("_output_ceiling_chars", None)

    # create_completion() is a thin routing layer. It does NOT inject
    # reasoning_effort, thinking_level, or other params. The callsite
    # owns its parameters via named config dicts in model_config.py.

    # --- Enforce hard API constraints ---
    _enforce_provider_constraints(request_provider, model, temperature, kwargs)

    from utils.provider_gateway import call_site_headers

    headers = call_site_headers(task_id) if request_provider != "lmstudio" else {}
    # --- Route to provider, then expose one response/error contract ---
    repaired = None
    try:
        if request_provider in ("legacy", "openai", "lmstudio"):
            if headers:
                kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}), **headers}
            local_options = (
                {"local_endpoint": local_endpoint}
                if request_provider == "lmstudio" and local_endpoint is not None
                else {}
            )
            # At most four sends. The reply schema is dropped when a server may have refused it
            # or answers it with nothing; a template repair sends it again (#2090).
            if (_local_interview(request_provider, task_id, _response_format)
                    or _local_handback(request_provider, task_id, _response_format, messages)):
                messages = _with_local_outline(messages)  # a new list: the caller's is never changed
                messages = _with_local_choices(messages)
                messages = _with_local_roll(messages)
                messages = _with_local_asked(messages, _local_asked)
            first_format = (_response_format if _local_plain_reply
                            else _local_reply_format(request_provider, task_id, _response_format))
            schema_sent = first_format is not _response_format
            sent_messages, sent_format = messages, first_format
            while True:
                try:
                    raw_response = _openai_completion(
                        sent_messages,
                        model,
                        temperature,
                        request_provider,
                        response_format=sent_format,
                        phase_emit=_phase_emit,
                        output_ceiling=_output_ceiling,
                        stop_check=_stop_check,
                        try_wall=_try_wall,
                        sdk_max_retries=_sdk_max_retries,
                        sdk_timeout=_sdk_timeout,
                        **({"require_terminal": True} if creator_check else {}),
                        **local_options,
                        **kwargs,
                    )
                except Exception as exc:
                    if creator_check or single_attempt:
                        raise
                    status = _completed_http_status(exc)
                    if schema_sent and sent_format is not None and _refused(status):
                        _note_format_dropped("status=%s" % status)
                        sent_format = None
                        continue
                    if repaired is not None:
                        raise
                    repaired = _local_template_repair(request_provider, messages, exc)
                    if repaired is None:
                        raise
                    sent_messages, sent_format = repaired, first_format
                    continue
                if (not single_attempt and schema_sent and sent_format is not None
                        and not (raw_response.choices[0].message.content or "").strip()):
                    _note_format_dropped("empty")
                    sent_format = None
                    continue
                break
        elif request_provider == "claude":
            # #1289: the Messages API over the game's own httpx client. The
            # OpenAI request policy the call site chose (format, effort) is
            # translated there; temperature is never sent (the API refuses it).
            from core.ai.claude_client import claude_completion

            raw_response = claude_completion(
                messages,
                model,
                task_id=task_id,
                response_format=None if _response_format is _UNSET else _response_format,
                phase_emit=_phase_emit,
                stop_check=_stop_check,
                sdk_timeout=_sdk_timeout,
                require_terminal=creator_check,
                try_wall=_try_wall,
                **kwargs,
            )
        else:  # gemini
            if _sdk_timeout is not None and kwargs.get("timeout") is None:
                # One attempt per call (Gemini is not reissued, D-1963-1), so
                # the deadline is the request's whole-time bound.
                kwargs["timeout"] = _sdk_timeout
            raw_response = _gemini_completion(
                messages,
                model,
                temperature,
                response_format=_response_format,
                **({"single_attempt": True} if creator_check or single_attempt else {}),
                **({"call_site_headers": headers} if headers else {}),
                **kwargs,
            )
    except ProviderCallError:
        raise
    except Exception as exc:
        raise ProviderCallError(
            provider=request_provider,
            model=model,
            task_id=task_id,
            original_error=exc,
        ) from exc

    normalized = _normalize_provider_response(
        raw_response,
        provider=request_provider,
        requested_model=model,
        task_id=task_id,
        usage_invocation_id=usage_invocation_id,
    )
    if repaired is not None:
        normalized.sent_messages = repaired
    return normalized


def normalize_local_template_messages(messages):
    """Reshape a message array for strict local chat templates (issues #179, #389).

    Validated directly against the real LM Studio server (0.4.24; qwen3.5-9b and
    gemma-4-26b). The Jinja template raises on two shapes, and LM Studio surfaces
    both to the client as HTTP 400 with the engine's 500 nested in the body text:

      1. "No user query found in messages"          -> at least one user turn.
      2. "System message must be at the beginning"  -> ONE system message, first.
         A second leading system block, a mid-conversation one and a trailing
         one are all rejected. The main game loop opens with a dozen system
         context blocks, so this is not a startup-only shape.

    Keep the FIRST message's system as the single leading system block and
    convert every OTHER system message to a user turn IN PLACE, preserving its
    content and position. Position matters: the startup JSON-retry directive is
    a trailing system message that must stay the model's latest instruction
    (merging it forward and appending a generic nudge made the model answer the
    nudge instead of emitting the corrected JSON). The main loop already carries
    Dungeon Master notes as user turns, so a context block converted to a user
    turn is a shape the DM prompt already treats as authoritative. Finally,
    ensure the array ends on a user turn (strict-alternation templates, #168).

    An already-valid array (one leading system, ending on user) is reconstructed
    identically, which is what lets the caller apply this reactively.
    """
    normalized = []
    for message in messages:
        if message.get("role") == "system" and normalized:
            normalized.append(dict(message, role="user"))
        else:
            normalized.append(dict(message))
    if not normalized or normalized[-1].get("role") != "user":
        normalized.append(
            {"role": "user", "content": "Please respond based on the instructions above."}
        )
    return normalized


def _completed_http_status(exc):
    """HTTP status of a completed provider rejection, or None for transport failures."""
    for candidate in (exc, getattr(exc, "original_error", None)):
        if candidate is None:
            continue
        for value in (
            getattr(candidate, "status_code", None),
            getattr(getattr(candidate, "response", None), "status_code", None),
        ):
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


def _local_template_repair(provider, messages, exc):
    """Messages to reissue once after a Local/Custom template rejection, else None.

    Reactive by design: a lenient local model that accepts the raw shape is never
    reshaped and its request stays byte-identical. Only a COMPLETED rejection
    (the server answered with a status) qualifies; a transport failure is not a
    shape problem. Authentication, access and payment refusals (401/402/403)
    cannot be repaired by reshaping messages and must hand back immediately.
    Other completed statuses retain the existing policy -- #179 observed the
    template error as a 500 and #389 observed the same error as a 400 from a
    newer LM Studio -- and provider prose is never parsed. If the reshape leaves
    the array unchanged the rejection was not about shape, and the caller
    re-raises exactly as before, so this can never loop.
    """
    if provider != "lmstudio" or not isinstance(messages, list):
        return None
    if _completed_http_status(exc) in {None, 401, 402, 403}:
        return None
    repaired = normalize_local_template_messages(messages)
    if repaired == messages:
        return None
    try:
        from utils.enhanced_logger import debug

        debug(
            "LOCAL_TEMPLATE_REPAIR status=%s messages=%d -> reissuing with one "
            "leading system block" % (_completed_http_status(exc), len(messages)),
            category="ai_routing",
        )
    except Exception:
        pass
    return repaired


def _local_reply_schema():
    """The game's own scoped reply schema, built now: the one the reply is checked against (#2090)."""
    from utils.startup_contract import _scoped_reply_schema

    return _scoped_reply_schema()


# D-FLAG-1: the status alone decides; the server's words are never read or logged here.
# These say something about the account or its rate, not about the request's fields.
_NOT_A_FORMAT_REFUSAL = frozenset({401, 402, 403, 429})


def _refused(status):
    """A 4xx or 5xx answer that may be a refusal of the reply schema."""
    return isinstance(status, int) and 400 <= status <= 599 and status not in _NOT_A_FORMAT_REFUSAL


def _local_interview(provider, task_id, response_format):
    """The creation interview's request to a Local/Custom server: T092 asking json_object (#2090)."""
    return provider == "lmstudio" and task_id == "T092" and response_format == {"type": "json_object"}


def _local_handback(provider, task_id, response_format, messages):
    """A handed-back interview turn's plain words request to a Local/Custom server (#2090): T092 with no format and the
    current note as its last message. The menu's T092 ends with the player's prompt, so it never matches."""
    try:
        import json

        last = messages[-1]
        record = json.loads(last["content"]) if last.get("role") == "system" else None
        return (provider == "lmstudio" and task_id == "T092" and response_format is None
                and isinstance(record, dict) and record.get("task_purpose") == "startup_current_note")
    except Exception:
        return False


def _with_local_outline(messages):
    """The messages with the creation outline as a system message at index 1, right after the instructions; the same
    messages when it cannot be built or placed (NEQ-OPS-05: logged with a fixed code and the class only)."""
    try:
        from core.nql.creation_outline import outline_text

        if not (isinstance(messages, list) and messages and messages[0].get("role") == "system"):
            raise ValueError("no leading instructions")
        return [messages[0], {"role": "system", "content": outline_text()}] + list(messages[1:])
    except Exception as fault:
        try:
            from utils.enhanced_logger import debug

            debug("LOCAL_OUTLINE_DROPPED build=%s -> sending without it" % type(fault).__name__, category="ai_routing")
        except Exception:
            pass
        return messages


def _with_local_choices(messages):
    """The messages with the current note's Weapon Mastery free picks listed by name (#2090; creation_scope.
    listed_free_picks), for a Local/Custom interview or handback only; the same messages when there is nothing to list or
    the note is not read back exactly (NEQ-OPS-05: logged with a fixed code and the class only)."""
    try:
        import json

        from core.nql import creation_scope

        last = messages[-1]
        note = json.loads(last["content"]) if last.get("role") == "system" else None
        if not (isinstance(note, dict) and note.get("task_purpose") == "startup_current_note"
                and json.dumps(note, ensure_ascii=False) == last["content"]):
            return messages
        listed = creation_scope.listed_free_picks(note.get("open_choices"), (note.get("blocks") or {}).get("filled"))
        if listed is None:
            return messages
        note["open_choices"] = listed
        return list(messages[:-1]) + [dict(last, content=json.dumps(note, ensure_ascii=False))]
    except Exception as fault:
        try:
            from utils.enhanced_logger import debug

            debug("LOCAL_CHOICES_KEPT build=%s -> sending the note as it is" % type(fault).__name__, category="ai_routing")
        except Exception:
            pass
        return messages


# #2090: the engine's roll told by its numbers, first in a Local/Custom interview's note.
_LOCAL_ROLL_TOLD = ("The engine rolled the player's six ability scores: %s. For random these are the only base scores: the "
                    "player places exactly these six (or asks you to), and the assignment records only them, never other "
                    "numbers. The background increase is added by the engine; tell the totals from the sheet. They are "
                    "never rolled again: a request to reroll keeps them.")


def _local_note(messages):
    """The current note of a request, read back exactly, or None."""
    import json

    last = messages[-1]
    note = json.loads(last["content"]) if last.get("role") == "system" else None
    if (isinstance(note, dict) and note.get("task_purpose") == "startup_current_note"
            and json.dumps(note, ensure_ascii=False) == last["content"]):
        return note
    return None


def _with_note(messages, note):
    import json

    return list(messages[:-1]) + [dict(messages[-1], content=json.dumps(note, ensure_ascii=False))]


def _kept(code, fault):
    try:
        from utils.enhanced_logger import debug

        debug("%s build=%s -> sending the note as it is" % (code, type(fault).__name__), category="ai_routing")
    except Exception:
        pass


# #2090 RA1: what the last published reply asked for and the player has answered since, from the typed asks.
_LOCAL_ASKED = ("You asked the player for these in your last reply and they have answered since. If their latest message "
                "gives a value for one, send it in this reply's intent (choices or the block), then ask for what is still "
                "missing. Do not ask again for what their message already gives.")


def _with_local_asked(messages, asked):
    """The messages with the note's "asked_last_turn" record (#2090 RA1): the ids asked holds that blocks.needed still
    holds, in asks order, when the player has sent a message after the last reply in the messages. asked: the typed
    choice_turn.asks of the last published reply (startup_wizard._asked_last_turn); the request's history carries that
    reply as its words only. The same messages when no id is left or the note is not read back exactly (NEQ-OPS-05:
    logged with a fixed code and the class only)."""
    try:
        note = _local_note(messages)
        blocks = note.get("blocks") if note is not None else None
        needed = blocks.get("needed") if isinstance(blocks, dict) else None
        if not (isinstance(asked, list) and isinstance(needed, list)):
            return messages
        ids = [a for a in dict.fromkeys(a for a in asked if isinstance(a, str)) if a in needed]
        last = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
        if not ids or not any(m.get("role") == "user" for m in messages[last + 1:]):
            return messages
        note["asked_last_turn"] = {"ids": ids, "instruction": _LOCAL_ASKED}
        return _with_note(messages, note)
    except Exception as fault:
        _kept("LOCAL_ASKED_KEPT", fault)
        return messages


def _with_local_roll(messages):
    """The messages with the current note's engine ability roll moved first in the note and told by its numbers (#2090),
    for a Local/Custom interview or handback only; the same messages when the note holds no roll of six scores or is not
    read back exactly (NEQ-OPS-05: logged with a fixed code and the class only)."""
    try:
        import json

        last = messages[-1]
        note = json.loads(last["content"]) if last.get("role") == "system" else None
        if not (isinstance(note, dict) and note.get("task_purpose") == "startup_current_note"
                and json.dumps(note, ensure_ascii=False) == last["content"]):
            return messages
        roll = note.get("ability_roll")
        rolled = roll.get("rolled") if isinstance(roll, dict) else None
        if not (isinstance(rolled, list) and len(rolled) == 6 and all(type(v) is int and 3 <= v <= 18 for v in rolled)):
            return messages
        told = dict(roll, instruction=_LOCAL_ROLL_TOLD % ", ".join(str(v) for v in rolled))
        note = dict([("task_purpose", note["task_purpose"]), ("ability_roll", told)]
                    + [(k, v) for k, v in note.items() if k not in ("task_purpose", "ability_roll")])
        return list(messages[:-1]) + [dict(last, content=json.dumps(note, ensure_ascii=False))]
    except Exception as fault:
        try:
            from utils.enhanced_logger import debug

            debug("LOCAL_ROLL_KEPT build=%s -> sending the note as it is" % type(fault).__name__, category="ai_routing")
        except Exception:
            pass
        return messages


def _local_reply_format(provider, task_id, response_format):
    """T092's reply schema in place of json_object on a Local/Custom server; else unchanged. A schema that
    cannot be built is not sent (NEQ-OPS-05: logged with its class only)."""
    if not _local_interview(provider, task_id, response_format):
        return response_format
    try:
        return {"type": "json_schema", "json_schema": {
            "name": "startup_response", "strict": True, "schema": _local_reply_schema()}}
    except Exception as fault:
        _note_format_dropped("build=%s" % type(fault).__name__)
        return response_format


def _note_format_dropped(why):
    try:
        from utils.enhanced_logger import debug

        debug("LOCAL_FORMAT_DROPPED %s -> sending without it" % why, category="ai_routing")
    except Exception:
        pass


def _enforce_provider_constraints(provider, model, temperature, kwargs):
    """Apply hard API constraints after merge. Mutates kwargs in place.

    Doctrine carve-out: this is NOT model selection or param injection (which the
    callsite/registry own). It only enforces provider hard-API rules that would
    otherwise cause a 400 -- e.g. gpt-5.x non-mini rejects temperature at
    reasoning_effort != "none", gpt-5-mini rejects temperature and effort="none".
    It never chooses a model and never adds tuning params.
    """
    if provider == "openai":
        model_lower = model.lower() if model else ""
        reasoning = kwargs.get("reasoning_effort")

        # Mini model constraints -- substring matching:
        #   "5-mini" matches "gpt-5-mini" but NOT "gpt-5.4-mini" (dot breaks the match)
        #   "5.4-mini" matches "gpt-5.4-mini" only
        # NOTE: Future mini variants (gpt-5.5-mini etc.) will fall through to the
        # general GPT-5.x branch. Add explicit branches for new mini models as needed.
        if "5-mini" in model_lower:
            # gpt-5-mini: NEVER supports temperature, no reasoning_effort="none"
            kwargs["_strip_temperature"] = True
            if reasoning and str(reasoning).lower() == "none":
                kwargs["reasoning_effort"] = "low"
        elif "5.4-mini" in model_lower:
            # gpt-5.4-mini: supports temperature ONLY with reasoning=none
            if reasoning and str(reasoning).lower() != "none":
                kwargs["_strip_temperature"] = True
        # GPT-5.x (non-mini) with reasoning > none: temperature must be stripped
        elif reasoning and str(reasoning).lower() != "none":
            kwargs["_strip_temperature"] = True

    elif provider == "gemini":
        # Gemini ignores temperature -- handled in _gemini_completion
        pass


# ---------------------------------------------------------------------------
# OpenAI / LM Studio path
# ---------------------------------------------------------------------------

class _AssembledCompletion:
    """The completed answer assembled from a stream, in the ChatCompletion shape
    _normalize_provider_response already reads (choices, usage, id, model)."""
    __slots__ = ("choices", "usage", "id", "model", "incomplete_reason")

    def __init__(self, content, finish_reason, usage, response_id, model,
                 incomplete_reason=None):
        self.choices = [_Choice(_Message(content), finish_reason=finish_reason)]
        self.usage = usage
        self.id = response_id
        self.model = model
        # #2046: the Responses endpoint's incomplete_details.reason, as sent.
        self.incomplete_reason = incomplete_reason


class ResponsesStreamFailed(Exception):
    """The Responses stream ended with a provider-reported failure.

    Carries the structured ``code`` the provider sent so the child's
    classifier (`_structured_error_code`) reads it as it reads any SDK error;
    the message text is never used for classification. ``event_type`` (the
    stream event's own type name), ``error_type`` and ``param`` are typed
    facts for the debug log (#2046), never read for classification.
    ``streamed`` (#1981 S3) is True when the stream had at least one event
    or chunk before it failed: a generation was started, so the try is
    possibly billed.
    """

    def __init__(self, code, message, event_type=None, error_type=None, param=None,
                 streamed=False):
        self.code = code
        self.event_type = event_type
        self.error_type = error_type
        self.param = param
        self.streamed = bool(streamed)
        super().__init__("%s: %s" % (code, message))


# A degenerate stream: the model keeps emitting whitespace and nothing else.
# Observed 2026-09-28 (T067, gpt-5.6-luna): a malformed JSON string followed by
# 170 KB of tabs and spaces, 128,000 output tokens over 15 minutes, until the
# provider's own output cap ended it. Every delta counted as liveness progress,
# so the inactivity backstop never fired. No real answer, JSON or prose, carries
# this much whitespace in a row; the stream is closed and the generation is
# reissued through the existing retry path (code below is retryable).
RUNAWAY_WHITESPACE_CHARS = 4096
RUNAWAY_STREAM_CODE = "runaway_output"
# #1981 S3: a stream that ended with no terminal event (Responses) or no
# finish_reason (Chat): no answer, retried as a silence on both routes.
STREAM_ENDED_CODE = "stream_ended"


class TryWallReached(ResponsesStreamFailed):
    """#1981 S3 O1: an in-process try that kept streaming past its per-try
    wall (the owner's 120 s for a turn's calls, 180 s for adventure building)
    was closed. It carries the stream_ended code, so every classifier treats
    it as a stream that broke off: a silence, reissued, possibly billed."""

    def __init__(self, wall_seconds):
        super().__init__(
            STREAM_ENDED_CODE,
            "the per-try wall of %.0f s was reached" % wall_seconds,
            streamed=True,
        )
        self.wall_seconds = wall_seconds


def is_wall_cut(exc):
    """#1981 S3 O1: whether ``exc``, or a failure it wraps (``original_error``,
    its cause or context), is a try the in-process per-try wall cut. A caller
    that sends again on failure stops on this: one long, possibly billed try
    is the limit, and the call ends through the caller's own final-failure
    path (Orchestration, 2026-12-12)."""
    seen = set()
    stack = [exc]
    while stack:
        item = stack.pop()
        if not isinstance(item, BaseException) or id(item) in seen or len(seen) >= 32:
            continue
        seen.add(id(item))
        if isinstance(item, TryWallReached):
            return True
        stack.extend((getattr(item, "original_error", None), item.__cause__, item.__context__))
    return False


class _RunawayGuard:
    """Counts the trailing run of whitespace-only output across stream deltas,
    and the total output against the callsite's ceiling.

    ``ceiling`` is the per-callsite output ceiling in characters
    (model_registry.OPENAI_OUTPUT_CEILING_CHARS: four times the 95th
    percentile of the callsite's captured answers). An answer past it is
    aberrant by measurement, never a longer-than-usual real answer, and is
    abandoned so the identical request is reissued (prompt cache intact).
    """

    def __init__(self, limit=RUNAWAY_WHITESPACE_CHARS, ceiling=None):
        self.limit = limit
        self.ceiling = ceiling if isinstance(ceiling, int) and ceiling > 0 else None
        self.run = 0
        self.total = 0
        self.why = None

    def feed(self, text):
        """Return True when the stream has become a runaway."""
        if not text:
            return False
        self.total += len(text)
        stripped = text.rstrip()
        if stripped:
            self.run = len(text) - len(stripped)
        else:
            self.run += len(text)
        if self.run >= self.limit:
            self.why = "%d whitespace characters in a row after %d characters of output" % (
                self.run, self.total)
            return True
        if self.ceiling is not None and self.total > self.ceiling:
            self.why = "%d characters of output, past the callsite ceiling of %d" % (
                self.total, self.ceiling)
            return True
        return False


class ProviderStreamAbandoned(Exception):
    """#1981 S3: the in-process caller stopped reading a streamed answer
    (superseded by a Reset or Load, or the save stopped). The stream was
    closed at once; the caller raises its own stop. Never reissued."""


def _close_stream(stream):
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class _StopGuard:
    """Asks the caller's stop check at most every 0.2 s while a stream is
    read (the check may look at the save-stop file). ``wall`` (#1981 S3 O1),
    set only by the in-process route: (monotonic time, seconds); a stream
    still being read at that time is closed and TryWallReached raised."""

    _EVERY_SECONDS = 0.2

    def __init__(self, stop_check, wall=None):
        self._check = stop_check
        self._next = 0.0
        self._wall = wall

    def check(self, stream, answered=False):
        """True when the reader should stop with what it has: the wall came
        after the answer was complete (``answered``: the terminal event, or
        Chat's finish chunk), so the answer is kept and nothing more is read
        (the auditor's N1)."""
        if self._wall is not None and time.monotonic() >= self._wall[0]:
            _close_stream(stream)
            if answered:
                return True
            raise TryWallReached(self._wall[1])
        if self._check is None:
            return False
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + self._EVERY_SECONDS
        try:
            stop = bool(self._check())
        except Exception:
            stop = False
        if not stop:
            return False
        _close_stream(stream)
        raise ProviderStreamAbandoned("the caller stopped reading the answer")


def _abandon_runaway(stream, guard, phase_emit):
    _phase(phase_emit, "runaway", guard.total)
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass
    raise ResponsesStreamFailed(RUNAWAY_STREAM_CODE, guard.why or "runaway output")


def _phase(phase_emit, phase, detail=None):
    if phase_emit is None:
        return
    try:
        phase_emit(phase, detail)
    except Exception:
        # Observation only (NEQ-PROVIDER-02): never interrupts the call.
        pass


_INCOMPLETE_FINISH_REASONS = {
    "max_output_tokens": "length",
    "content_filter": "content_filter",
}


def _responses_text_format(response_format):
    """Translate the chat response_format the callsites carry into the
    Responses endpoint's text.format. Chat nests json_schema under a
    ``json_schema`` key; Responses flattens name/schema/strict beside type."""
    if response_format is _UNSET:
        return {"type": "json_object"}
    if response_format is None:
        return None
    if not isinstance(response_format, dict):
        return response_format
    kind = response_format.get("type")
    if kind == "json_schema" and isinstance(response_format.get("json_schema"), dict):
        nested = response_format["json_schema"]
        flat = {"type": "json_schema"}
        for key in ("name", "schema", "strict", "description"):
            if key in nested:
                flat[key] = nested[key]
        return flat
    return dict(response_format)


def _answer_item(index, phases):
    """Whether an output item's text belongs to the answer (#961).

    GPT-6 models may stream a ``commentary`` message before the
    ``final_answer`` message; joining both yields two JSON objects back to
    back. When the model labels a final answer, only that text is the answer;
    unlabelled output (older models) is kept whole."""
    if "final_answer" not in phases.values():
        return True
    return phases.get(index) == "final_answer"


def _final_answer_text(final):
    """The answer text read from a completed Responses object, by the same rule
    as the streamed deltas: final_answer messages when labelled, else all."""
    messages = [item for item in (getattr(final, "output", None) or [])
                if getattr(item, "type", None) == "message"]
    if not messages:
        return getattr(final, "output_text", "") or ""
    if any(getattr(item, "phase", None) == "final_answer" for item in messages):
        messages = [item for item in messages if getattr(item, "phase", None) == "final_answer"]
    return "".join(getattr(part, "text", "") or "" for item in messages
                   for part in (getattr(item, "content", None) or [])
                   if getattr(part, "type", None) == "output_text")


def _responses_stream_completion(client, messages, model, temperature, strip_temp,
                                 response_format, phase_emit, output_ceiling=None,
                                 require_terminal=False, stop_check=None, try_wall=None,
                                 **kwargs):
    """One streamed Responses request assembled into a ChatCompletion-shaped
    answer. The stream is consumed here only for liveness (D-PROVIDER-
    LIVENESS): nothing partial leaves this function.

    Measured 2026-09-19 (plan section 2): ``response.created`` arrives
    within a second of the request at every size and effort, and reasoning
    item events arrive while the model thinks, which Chat Completions never
    signals (its headers wait for the first output token).
    """
    # Every message travels as an input item in its original role and order
    # (system items are accepted). Nothing moves to `instructions`: the
    # endpoint's JSON-mode precondition ("input messages must contain the
    # word json") is checked against input items only, and the game's JSON
    # instruction lives in the system prompt (marsh-live trial 1, 2026-09-19:
    # every T067/T082/T084 call was refused 400 with the split).
    input_items = [
        {"role": message.get("role"), "content": message.get("content")}
        for message in messages
    ]
    call_kwargs = {"model": model, "input": input_items, "stream": True}
    if temperature is not None and not strip_temp:
        call_kwargs["temperature"] = temperature
    text_format = _responses_text_format(response_format)
    if text_format is not None:
        call_kwargs["text"] = {"format": text_format}
    reasoning_effort = kwargs.pop("reasoning_effort", None)
    if reasoning_effort is not None:
        call_kwargs["reasoning"] = {"effort": reasoning_effort}
    call_kwargs.update(kwargs)

    _phase(phase_emit, "endpoint", "responses")
    stream = client.responses.create(**call_kwargs)
    parts = []
    phases = {}  # output_index -> message phase ("commentary" / "final_answer"), when the model labels it
    final = None
    last_receiving = 0.0
    refused = False
    runaway = _RunawayGuard(ceiling=output_ceiling)
    stop = _StopGuard(stop_check, try_wall)
    streamed = False
    for event in stream:
        if stop.check(stream, answered=final is not None):
            break
        streamed = True
        kind = getattr(event, "type", "")
        if kind == "response.created":
            _phase(phase_emit, "acknowledged")
        elif kind == "response.output_text.delta":
            # Every delta is progress; report it at most once a second so a
            # long answer keeps refreshing the last-progress clock without a
            # frame per token (audit F2). A delta that only extends a run of
            # whitespace is not an answer arriving: past the bound the
            # stream is abandoned and reissued.
            if runaway.feed(event.delta):
                _abandon_runaway(stream, runaway, phase_emit)
            if not parts or time.monotonic() - last_receiving >= 1.0:
                _phase(phase_emit, "receiving")
                last_receiving = time.monotonic()
            parts.append((getattr(event, "output_index", None), event.delta))
        elif kind in {"response.refusal.delta", "response.refusal.done"}:
            refused = True
        elif kind == "response.output_item.added":
            item = getattr(event, "item", None)
            if getattr(item, "type", None) == "message" and getattr(item, "phase", None):
                phases[getattr(event, "output_index", None)] = item.phase
            _phase(phase_emit, "working", kind)
        elif kind in ("response.completed", "response.incomplete"):
            final = event.response
        elif kind == "response.failed":
            error = getattr(event.response, "error", None)
            raise ResponsesStreamFailed(
                getattr(error, "code", None), getattr(error, "message", ""),
                event_type=kind, error_type=getattr(error, "type", None),
                param=getattr(error, "param", None),
            )
        elif kind == "error":
            raise ResponsesStreamFailed(
                getattr(event, "code", None), getattr(event, "message", ""),
                event_type=kind, param=getattr(event, "param", None),
            )
        elif kind.startswith("response.reasoning"):
            _phase(phase_emit, "working", kind)
        else:
            # #2090: status and transport events (keepalive, in_progress, queued, any other kind) are not the
            # model working: they are named, never counted as progress.
            _phase(phase_emit, "event", kind)
    if final is None:
        raise ResponsesStreamFailed(STREAM_ENDED_CODE, "no terminal response event", streamed=streamed)
    content = "".join(delta for index, delta in parts if _answer_item(index, phases))
    if not content:
        # A completed Responses answer whose text is not in the deltas
        # (defensive read of the final object; same text, never a second value).
        content = _final_answer_text(final)
    finish_reason = "stop"
    incomplete_reason = None
    details = getattr(final, "incomplete_details", None)
    if getattr(final, "status", "") == "incomplete":
        reason = str(getattr(details, "reason", "") or "incomplete")
        finish_reason = _INCOMPLETE_FINISH_REASONS.get(reason, reason)
        incomplete_reason = getattr(details, "reason", None)
    if require_terminal:
        if refused or any(
            getattr(part, "type", None) == "refusal"
            for item in (getattr(final, "output", None) or [])
            for part in (getattr(item, "content", None) or [])
        ):
            finish_reason = "refused"
        elif getattr(final, "status", None) != "completed" and finish_reason == "stop":
            finish_reason = "unknown"
    usage = getattr(final, "usage", None)
    input_details = getattr(usage, "input_tokens_details", None)
    output_details = getattr(usage, "output_tokens_details", None)
    assembled_usage = _Usage(
        _integer_token_count(getattr(usage, "input_tokens", 0)),
        _integer_token_count(getattr(usage, "output_tokens", 0)),
        _integer_token_count(getattr(usage, "total_tokens", 0)),
        cached_tokens=_integer_token_count(getattr(input_details, "cached_tokens", 0)),
        reasoning_tokens=_integer_token_count(getattr(output_details, "reasoning_tokens", 0)),
    )
    return _AssembledCompletion(
        content, finish_reason, assembled_usage,
        str(getattr(final, "id", "") or ""), str(getattr(final, "model", "") or model),
        incomplete_reason=incomplete_reason,
    )


def _chat_stream_completion(client, call_kwargs, phase_emit, output_ceiling=None, *,
                            require_terminal=False, stop_check=None, try_wall=None):
    """One streamed Chat Completions request (legacy OpenAI models, LM Studio
    and other OpenAI-compatible servers) assembled into the completed answer.
    The first chunk is the acknowledgment; content deltas are progress."""
    call_kwargs = dict(call_kwargs)
    call_kwargs["stream"] = True
    call_kwargs["stream_options"] = {"include_usage": True}
    _phase(phase_emit, "endpoint", "chat")
    stream = client.chat.completions.create(**call_kwargs)
    parts = []
    finish_reason = None
    refused = False
    usage = None
    response_id = ""
    reported_model = ""
    acknowledged = False
    last_receiving = 0.0
    runaway = _RunawayGuard(ceiling=output_ceiling)
    stop = _StopGuard(stop_check, try_wall)
    for chunk in stream:
        if stop.check(stream, answered=finish_reason is not None):
            break
        if not acknowledged:
            _phase(phase_emit, "acknowledged")
            acknowledged = True
        response_id = response_id or str(getattr(chunk, "id", "") or "")
        reported_model = reported_model or str(getattr(chunk, "model", "") or "")
        if getattr(chunk, "usage", None) is not None:
            usage = chunk.usage
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        choice = choices[0]
        delta = getattr(choice, "delta", None)
        refused = refused or bool(getattr(delta, "refusal", None))
        text = getattr(delta, "content", None) if delta is not None else None
        if text:
            if runaway.feed(text):
                _abandon_runaway(stream, runaway, phase_emit)
            if not parts or time.monotonic() - last_receiving >= 1.0:
                _phase(phase_emit, "receiving")
                last_receiving = time.monotonic()
            parts.append(text)
        elif getattr(delta, "reasoning_content", None):
            _phase(phase_emit, "working", "reasoning")
        if getattr(choice, "finish_reason", None):
            finish_reason = _finish_reason_value(choice.finish_reason)
    cached_tokens, reasoning_tokens = usage_detail_counts(usage) if usage is not None else (0, 0)
    assembled_usage = _Usage(
        _integer_token_count(getattr(usage, "prompt_tokens", 0)),
        _integer_token_count(getattr(usage, "completion_tokens", 0)),
        _integer_token_count(getattr(usage, "total_tokens", 0)),
        cached_tokens=cached_tokens,
        reasoning_tokens=reasoning_tokens,
    )
    if require_terminal:
        finish_reason = "refused" if refused else (finish_reason or "unknown")
    elif finish_reason is None:
        # #1981 S3: the stream ended without a finish_reason, so what arrived
        # is a cut answer (gap rows C2/C3/C5): never handed back as the
        # reply; retried as a silence, as a Responses stream with no
        # terminal event is.
        raise ResponsesStreamFailed(STREAM_ENDED_CODE, "no finish_reason", streamed=acknowledged)
    return _AssembledCompletion(
        "".join(parts), finish_reason or "stop", assembled_usage,
        response_id, reported_model or call_kwargs.get("model", ""),
    )


def _openai_completion(messages, model, temperature, provider, response_format=_UNSET,
                       phase_emit=None, output_ceiling=None, local_endpoint=None,
                       sdk_max_retries=None, sdk_timeout=None, require_terminal=False,
                       stop_check=None, try_wall=None, **kwargs):
    """Execute a completion via the OpenAI-compatible API."""
    if provider == "lmstudio" and local_endpoint is not None:
        client = get_openai_client(provider=provider, local_endpoint=local_endpoint)
    else:
        client = get_openai_client(provider=provider)

    # Issue #120: honor a user-set custom model for the Local/Custom provider
    # WITHOUT touching any of the 67 per-callsite model dicts. Empty => keep the
    # callsite's own model string. Scoped to lmstudio only; no other provider or
    # param is affected (create_completion remains a thin router).
    if provider == "lmstudio":
        import model_config
        from utils.build_inputs import request_local_endpoint

        endpoint = (local_endpoint if local_endpoint is not None
                    else request_local_endpoint())
        _local_model = endpoint.get("model")
        if _local_model:
            model = _local_model

        # LM Studio/OpenAI-compatible servers do not agree on support for the
        # OpenAI ``json_object`` response mode. Older LM Studio versions reject
        # it before inference (HTTP 400, accepting only ``json_schema`` or
        # ``text``). Local callsites already carry explicit JSON instructions
        # and production parsers/retries, so omit only this unsupported mode at
        # the provider adapter. Preserve an explicit json_schema for endpoints
        # that support it, and leave OpenAI/legacy behavior unchanged.
        if response_format is _UNSET or (
            isinstance(response_format, dict)
            and response_format.get("type") == "json_object"
        ):
            response_format = None

    # Pop internal flags
    strip_temp = kwargs.pop("_strip_temperature", False)

    # Caller-supplied transport deadline (issue #134 follow-up, T104): applied as
    # an SDK REQUEST OPTION (never a payload field) with transport retries
    # disabled -- otherwise the SDK's client-level default (2 retries) re-issues
    # a timed-out request, and a local model that was just disconnected at the
    # deadline is immediately asked to generate again, up to two more times.
    # A caller that sets a deadline owns its retry policy; the deadline is a
    # TRUE end-to-end bound. Callers that pass no timeout are untouched.
    request_timeout = kwargs.pop("timeout", None)
    if request_timeout is not None:
        client = client.with_options(timeout=request_timeout, max_retries=0)
    elif sdk_max_retries is not None or sdk_timeout is not None:
        # #1963: the in-process caller counts its own resends (capture layer).
        # #1981: and gives the call its connection class's deadline.
        options = {}
        if sdk_max_retries is not None:
            options["max_retries"] = sdk_max_retries
        if sdk_timeout is not None:
            options["timeout"] = sdk_timeout
        client = client.with_options(**options)

    if provider == "openai":
        # The Responses endpoint is the OpenAI transport (D-409-1, owner-ruled
        # 2026-09-19): same model, JSON mode, temperature rule and prompt
        # cache; it acknowledges before working, which is the liveness signal
        # Chat Completions cannot give.
        return _responses_stream_completion(
            client, messages, model, temperature, strip_temp, response_format,
            phase_emit, output_ceiling=output_ceiling, require_terminal=require_terminal,
            stop_check=stop_check, try_wall=try_wall, **kwargs,
        )

    # Chat Completions receives each history message as stored; the game's
    # own fields are not part of the provider's message shape.
    call_kwargs = {"model": model, "messages": [
        {k: v for k, v in message.items() if k not in hm.GAME_FIELDS}
        if isinstance(message, dict) else message
        for message in messages
    ]}

    # Temperature: pass through unless stripped by constraint enforcement
    if temperature is not None and not strip_temp:
        call_kwargs["temperature"] = temperature

    # JSON mode: default ON, opt-out with response_format=None
    if response_format is _UNSET:
        call_kwargs["response_format"] = {"type": "json_object"}
    elif response_format is not None:
        call_kwargs["response_format"] = response_format
    # else: response_format=None means plain text (no JSON mode)

    # Forward remaining kwargs (reasoning_effort, max_tokens, etc.)
    call_kwargs.update(kwargs)

    return _chat_stream_completion(client, call_kwargs, phase_emit, output_ceiling=output_ceiling,
                                   require_terminal=require_terminal, stop_check=stop_check,
                                   try_wall=try_wall)


# ---------------------------------------------------------------------------
# Gemini path -- reuses helpers from utils/capture/gemini_caller.py
# ---------------------------------------------------------------------------

def _gemini_completion(messages, model, temperature, response_format=_UNSET, *,
                       single_attempt=False, call_site_headers=None, **kwargs):
    """Execute a completion via the Gemini API and return a normalized response.

    Reuses conversion and detection helpers from utils.capture.gemini_caller
    to avoid code duplication.
    """
    from google.genai import types
    from utils.capture.gemini_caller import (
        _get_client as gemini_get_client,
        convert_messages_to_gemini,
        model_supports_thinking,
    )

    # --- Pop Gemini-specific params from kwargs ---
    thinking_level = kwargs.pop("thinking_level", None)
    response_schema = kwargs.pop("response_schema", None)
    # Pop OpenAI-only params that Gemini doesn't understand
    kwargs.pop("reasoning_effort", None)
    kwargs.pop("_strip_temperature", None)

    # Translate max_tokens -> max_output_tokens for Gemini
    max_tokens = kwargs.pop("max_tokens", None)

    # Caller-supplied transport deadline (#284 T-C1): the live-provider child
    # sets it as the reissue trigger for every provider. google.genai takes
    # it in MILLISECONDS on per-request http_options; retry_options stays
    # unset so the SDK makes exactly one physical attempt per generation.
    request_timeout = kwargs.pop("timeout", None)
    if request_timeout is not None and not isinstance(request_timeout, (int, float)):
        request_timeout = getattr(request_timeout, "read", None) or getattr(
            request_timeout, "timeout", None
        )

    # --- Convert messages ---
    system_instruction, contents = convert_messages_to_gemini(messages)

    # --- Build GenerateContentConfig kwargs ---
    config_kwargs = {}

    # System instruction
    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction

    # Thinking level (from callsite kwarg)
    if thinking_level is not None and model_supports_thinking(model):
        config_kwargs["thinking_config"] = types.ThinkingConfig(
            thinking_level=thinking_level
        )

    # Temperature -- per CLAUDE.md, do NOT set temperature for Gemini.
    # Gemini defaults to 1.0 and is optimized for that.

    # JSON mode: default ON (_UNSET), respect explicit JSON format, skip for None (plain text)
    if response_format is _UNSET:
        config_kwargs["response_mime_type"] = "application/json"
    elif isinstance(response_format, dict) and response_format.get("type") in ("json_object", "json_schema"):
        config_kwargs["response_mime_type"] = "application/json"
    # else: response_format=None or unrecognized format means plain text (no JSON mode)

    # Gemini response_schema: constrains JSON output to a specific structure.
    # Auto-converted at runtime from the callsite's existing JSON schema file.
    if response_schema is not None:
        config_kwargs["response_schema"] = response_schema

    # max_output_tokens (translated from max_tokens)
    if max_tokens is not None:
        config_kwargs["max_output_tokens"] = max_tokens

    http_options = {"headers": call_site_headers} if call_site_headers else {}
    if isinstance(request_timeout, (int, float)) and request_timeout > 0:
        http_options["timeout"] = int(float(request_timeout) * 1000)
        if single_attempt:
            http_options["timeout"] = max(1, http_options["timeout"])
            http_options["retry_options"] = types.HttpRetryOptions(attempts=1)
    if http_options:
        config_kwargs["http_options"] = types.HttpOptions(**http_options)

    gen_config = types.GenerateContentConfig(**config_kwargs)

    # --- Convert contents to typed objects ---
    gemini_contents = [
        types.Content(
            role=c["role"],
            parts=[types.Part(text=p["text"]) for p in c["parts"]]
        )
        for c in contents
    ]

    # --- Execute ---
    client = gemini_get_client(single_attempt=True) if single_attempt else gemini_get_client()
    response = client.models.generate_content(
        model=model,
        contents=gemini_contents,
        config=gen_config,
    )

    # Normalization is centralized in create_completion() so OpenAI, Gemini,
    # legacy, and Local/Custom all expose identical response/error semantics.
    return response


# #1681/#1682: every in-process send is counted for GET /health
# (background_pending, last_activity). Callers reach create_completion through
# this module, so the wrapper sees all of them.
import functools as _functools
from utils import activity as _activity

_create_completion_unmetered = create_completion


@_functools.wraps(_create_completion_unmetered)
def create_completion(*args, **kwargs):
    with _activity.model_send():
        return _create_completion_unmetered(*args, **kwargs)
