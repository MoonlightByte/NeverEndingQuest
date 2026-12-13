"""Claude (Anthropic Messages API) adapter (#1289).

One streamed POST to /v1/messages over the game's own httpx client
(utils.openai_client._provider_http_client: the same socket options and the
upload-progress hook behind the live child's send bound), assembled into the
completed answer that api_client._normalize_provider_response reads. No SDK:
httpx is already a direct requirement, and the live child's phases, send bound
and host proof are all read from httpx/httpcore.

What this module owns, and nothing else:
- the request body: the caller's messages with the same words in the same
  order (leading system messages as top-level system blocks), the model and
  effort the registry chose, max_tokens from model_config.CLAUDE_MAX_TOKENS
  (the one place it is set), the JSON schema when the caller asked for one;
  never a temperature (the API version below refuses any sampling field);
- the stream: Messages API events mapped to the game's phases, the runaway
  and stop guards the OpenAI stream uses;
- errors: typed fields only (HTTP status, error.type, error.details.error_code),
  translated to the codes the game's classifiers already read. The provider's
  error message text is never read, kept or logged.

The key is config.CLAUDE_API_KEY only (filled from the Settings store by
model_config.apply_persisted_claude_key); no environment variable is read.
The host is pinned here; nothing can point the key at another host.
"""

import copy
import json
import time

# The Claude API host, pinned (as utils.openai_client.OPENAI_API_BASE_URL).
CLAUDE_API_BASE_URL = "https://api.anthropic.com"
CLAUDE_MESSAGES_PATH = "/v1/messages"
CLAUDE_API_VERSION = "2026-10-21"
_KEY_PLACEHOLDER = "your_claude_api_key_here"

# The default whole-request bound when no caller or class deadline is given:
# the OpenAI SDK's own default (600 s, connect 5 s), so a Claude call without a
# live scope waits no less and no longer than an OpenAI one.
_DEFAULT_TIMEOUT_SECONDS = 600.0
_CONNECT_SECONDS = 5.0

# Thinking off, per model (OpenAI effort "none", owner ruling D3 via
# Orchestration 2026-12-12). Claude Haiku 5.5 takes "disabled"; Claude Sonnet
# 5.5 refuses it and takes "between_tools", which allows no other thinking
# field. Both accept thinking off only at effort high or below, so the effort
# sent with it is "low".
_THINKING_OFF = {
    "claude-haiku-5-5": {"type": "disabled"},
    "claude-sonnet-5-5": {"type": "between_tools"},
}
_THINKING_OFF_EFFORT = "low"
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})

# A request whose last message is an assistant turn (T065 reviews the DM's
# candidate reply, which is the last message) is a prefill to Claude, which
# every current model refuses. That last assistant message is sent as the
# final user message instead: same words, its own text block, only the role
# differs (ruling via Orchestration, 2026-12-12; a known difference from
# OpenAI). It applies to every task, so no request is ever sent as a prefill.
_TRAILING_ASSISTANT_AS_USER = True

# Automatic tail caching (D7): only on tasks whose next request extends this
# one. Every request also gets one explicit breakpoint on its last leading
# system block.
_TAIL_CACHE_TASKS = frozenset({"T067"})

# JSON Schema keys Claude's structured outputs accept (claude-api skill,
# "JSON Schema Limitations"). Every other key is removed before sending and
# counted (schema_dropped_keys); the game's own parsers still check answers.
_SCHEMA_KEYS = frozenset({
    "type", "properties", "required", "items", "enum", "const", "anyOf",
    "allOf", "$ref", "$defs", "definitions", "description", "title",
    "additionalProperties", "format", "minItems",
})
_SCHEMA_FORMATS = frozenset({
    "date-time", "time", "date", "duration", "email", "hostname", "uri",
    "ipv4", "ipv6", "uuid",
})
# Keys whose value is a map of name -> schema (the names are not keywords).
_SCHEMA_MAPS = frozenset({"properties", "$defs", "definitions"})

# Keyword arguments the adapter reads. Anything else a caller passes is not
# sent (its name is logged): the request body is built only from known fields.
_KNOWN_KWARGS = frozenset({"reasoning_effort", "timeout"})
_IGNORED_KWARGS = frozenset({
    "_strip_temperature", "extra_headers", "max_tokens", "max_completion_tokens",
})


class ClaudeStatusError(Exception):
    """An HTTP error answer from the Messages API.

    ``status_code`` and ``response`` (the httpx response: its headers carry
    retry-after) are read by the game's classifiers as they read an openai
    APIStatusError. ``code`` is the game's own code for the error (see
    _game_code); ``error_type`` is Anthropic's error.type and
    ``error_detail_code`` its error.details.error_code, both typed facts for
    the debug log. The message text is never kept.
    """

    def __init__(self, status_code, response, code, error_type, error_detail_code=None):
        self.status_code = status_code
        self.response = response
        self.code = code
        self.error_type = error_type
        self.error_detail_code = error_detail_code
        self.body = {"error": {"code": code, "type": error_type}}
        super().__init__("Claude API HTTP %s (%s)" % (status_code, error_type or "unknown"))


class ClaudeKeyMissing(Exception):
    """No Claude key is set: nothing was sent. Classified as a bad key."""

    code = "invalid_api_key"

    def __init__(self):
        super().__init__("no Claude API key is set")


class ClaudeRequestUnsupported(ValueError):
    """The caller's request has a shape this adapter cannot send (a content
    part that is not text, or an effort with no thinking-off form for the
    model). Nothing was sent."""


def _game_code(status, error_type, detail_code):
    """The game's code for an Anthropic error: one the existing tables read.

    Spend cap (429 enforced_spend_limit_reached) and billing (402) are a
    QUOTA code: out of quota, never resent. Overloaded (529), api_error (500)
    and timeout_error (504) are a server error: service_error, resent.
    """
    if detail_code == "enforced_spend_limit_reached" or error_type == "billing_error" or status == 402:
        return "insufficient_credit"
    if error_type == "rate_limit_error":
        return "rate_limit_exceeded"
    if error_type in ("overloaded_error", "api_error", "timeout_error"):
        return "server_error"
    if error_type == "authentication_error":
        return "invalid_api_key"
    if error_type == "permission_error":
        return "permission_denied"
    if error_type == "not_found_error":
        return "model_not_found"
    if isinstance(error_type, str) and error_type:
        return error_type
    return None


def _error_fields(payload):
    """(error.type, error.details.error_code) from an error body or event; typed only."""
    detail = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return None, None
    error_type = detail.get("type") if isinstance(detail.get("type"), str) else None
    details = detail.get("details")
    detail_code = None
    if isinstance(details, dict) and isinstance(details.get("error_code"), str):
        detail_code = details["error_code"]
    return error_type, detail_code


# ---------------------------------------------------------------------------
# Request body
# ---------------------------------------------------------------------------

def _has_words(text):
    """False for text the API refuses as a block (empty or whitespace only)."""
    return isinstance(text, str) and bool(text.strip())


def _text_blocks(content):
    """A message's content as Messages API text blocks (same words).

    Text with no words (None, "", whitespace only) gives no block: OpenAI's
    path sends such content as it is and it adds nothing to the request,
    while Claude refuses an empty text block (400). A message left with no
    block is not sent (build_messages)."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if _has_words(content) else []
    if content is None:
        return []
    if isinstance(content, list):
        blocks = []
        for part in content:
            if isinstance(part, str):
                if _has_words(part):
                    blocks.append({"type": "text", "text": part})
                continue
            kind = part.get("type") if isinstance(part, dict) else None
            text = part.get("text") if isinstance(part, dict) else None
            if kind in ("text", "input_text", "output_text") and isinstance(text, str):
                if _has_words(text):
                    blocks.append({"type": "text", "text": text})
            else:
                raise ClaudeRequestUnsupported(
                    "message content part of type %r cannot be sent to Claude" % (kind,))
        return blocks
    raise ClaudeRequestUnsupported(
        "message content of type %s cannot be sent to Claude" % type(content).__name__)


def _role(message):
    return message.get("role") if isinstance(message, dict) else None


def build_messages(messages):
    """(system_blocks, api_messages, placement) for the caller's messages.

    - Leading system messages -> top-level system, one text block each, in order.
    - user / assistant -> messages, same order and words (game-only fields and
      anything but role and content are left out, as the Responses path does).
    - A later system message stays in its place: as a role "system" message
      where the API takes one (after a user message, and either last or before
      an assistant turn), otherwise as a user message of its own text block,
      which the API reads together with the next user message (owner ruling
      D6 via Orchestration, 2026-12-12).
    - When no user message follows the leading system messages, the last of
      them is sent as the first user message instead (same words; the API
      needs a user turn first).
    - A last assistant message is sent as the final user message (same words,
      its own text block; _TRAILING_ASSISTANT_AS_USER): Claude takes no prefill.
    - A message with no words (None, "" or whitespace-only content) is not
      sent: Claude refuses an empty text block (counted as empty_not_sent).

    ``placement`` counts each kind, for the stub rows' census.
    """
    placement = {
        "system_top": 0, "system_in_place": 0, "system_as_user": 0,
        "system_as_first_user": 0, "first_assistant": 0, "trailing_assistant": 0,
        "trailing_assistant_as_user": 0, "empty_not_sent": 0,
    }
    items = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if not _text_blocks(message.get("content")):
            placement["empty_not_sent"] += 1
            continue
        items.append(message)
    if not items:
        raise ClaudeRequestUnsupported("the request has no text to send to Claude")
    lead = 0
    while lead < len(items) and _role(items[lead]) == "system":
        lead += 1
    leading, rest = items[:lead], items[lead:]
    if leading and (not rest or _role(rest[0]) != "user"):
        rest = [{"role": "user", "content": leading[-1].get("content")}] + rest
        leading = leading[:-1]
        placement["system_as_first_user"] += 1
    system_blocks = []
    for message in leading:
        system_blocks.extend(_text_blocks(message.get("content")))
        placement["system_top"] += 1
    api_messages = []
    for index, message in enumerate(rest):
        role = _role(message)
        blocks = _text_blocks(message.get("content"))
        if role == "system":
            following = _role(rest[index + 1]) if index + 1 < len(rest) else None
            if (following == "assistant" and index + 2 == len(rest)
                    and _TRAILING_ASSISTANT_AS_USER):
                following = "user"  # that last assistant turn is sent as a user message
            after_user = bool(api_messages) and api_messages[-1]["role"] == "user" \
                and _role(rest[index - 1]) == "user"
            if after_user and following in (None, "assistant"):
                api_messages.append({"role": "system", "content": blocks})
                placement["system_in_place"] += 1
            else:
                api_messages.append({"role": "user", "content": blocks})
                placement["system_as_user"] += 1
        elif role in ("user", "assistant"):
            api_messages.append({"role": role, "content": blocks})
        else:
            raise ClaudeRequestUnsupported("message role %r cannot be sent to Claude" % (role,))
    if api_messages and api_messages[0]["role"] == "assistant":
        placement["first_assistant"] += 1
    if api_messages and api_messages[-1]["role"] == "assistant":
        if _TRAILING_ASSISTANT_AS_USER:
            api_messages[-1] = {"role": "user", "content": api_messages[-1]["content"]}
            placement["trailing_assistant_as_user"] += 1
        else:
            placement["trailing_assistant"] += 1
    return system_blocks, api_messages, placement


def claude_schema(schema, dropped=None):
    """A detached copy of ``schema`` in the subset Claude accepts.

    Keys outside _SCHEMA_KEYS are removed; ``format`` is kept only for the
    supported string formats; ``minItems`` only when 0 or 1; ``oneOf`` becomes
    ``anyOf``; every object gets ``additionalProperties: false``. ``dropped``
    (a dict) counts each removed or changed key.
    """
    dropped = dropped if dropped is not None else {}

    def note(key):
        dropped[key] = dropped.get(key, 0) + 1

    def walk(node):
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return copy.deepcopy(node)
        out = {}
        for key, value in node.items():
            if key == "oneOf":
                note("oneOf")
                out["anyOf"] = walk(value)
            elif key not in _SCHEMA_KEYS:
                note(key)
            elif key in _SCHEMA_MAPS and isinstance(value, dict):
                out[key] = {name: walk(sub) for name, sub in value.items()}
            elif key == "format" and value not in _SCHEMA_FORMATS:
                note("format")
            elif key == "minItems" and value not in (0, 1):
                note("minItems")
            elif key == "additionalProperties":
                if value is not False:
                    note("additionalProperties")
            else:
                out[key] = walk(value)
        kinds = out.get("type")
        is_object = kinds == "object" or (isinstance(kinds, list) and "object" in kinds) \
            or ("properties" in out and "type" not in out)
        if is_object:
            out["additionalProperties"] = False
        return out

    return walk(schema)


def _output_format(response_format, dropped):
    """output_config.format for the caller's response_format, or None.

    json_schema -> {"type": "json_schema", "schema": ...} (name and strict are
    not Claude fields; Claude always holds the answer to the schema).
    json_object, text, plain (None) and the default -> no format: Claude has no
    JSON mode, and the game's prompts already ask for JSON (D5).
    """
    if not isinstance(response_format, dict):
        return None
    if response_format.get("type") != "json_schema":
        return None
    nested = response_format.get("json_schema")
    schema = nested.get("schema") if isinstance(nested, dict) else response_format.get("schema")
    if not isinstance(schema, dict):
        return None
    return {"type": "json_schema", "schema": claude_schema(schema, dropped)}


def _thinking_and_effort(model, reasoning_effort):
    """(thinking, output_config.effort) for the registry's effort word."""
    if reasoning_effort is None:
        return None, None
    effort = str(reasoning_effort).lower()
    if effort == "none":
        off = _THINKING_OFF.get(model)
        if off is None:
            raise ClaudeRequestUnsupported("no thinking-off form is known for %s" % model)
        return dict(off), _THINKING_OFF_EFFORT
    if effort not in _EFFORTS:
        raise ClaudeRequestUnsupported("effort %r is not a Claude effort" % reasoning_effort)
    # "summarized": thinking streams as thinking_delta events, so the ladder
    # sees the model working instead of a long silence. Billed the same as the
    # default; the thinking text is never part of the answer.
    return {"type": "adaptive", "display": "summarized"}, effort


def max_tokens_for(model):
    """model_config.CLAUDE_MAX_TOKENS for ``model`` (the smallest listed value
    for a model it does not list)."""
    import model_config

    table = model_config.CLAUDE_MAX_TOKENS
    value = table.get(model)
    return value if isinstance(value, int) and value > 0 else min(table.values())


def build_request(messages, model, reasoning_effort=None, response_format=None, task_id=None):
    """(body, facts) for one Messages API request. ``facts`` holds the
    placement census and the schema keys removed; it is never sent."""
    system_blocks, api_messages, placement = build_messages(messages)
    body = {"model": model, "max_tokens": max_tokens_for(model)}
    if system_blocks:
        system_blocks[-1] = dict(system_blocks[-1], cache_control={"type": "ephemeral"})
        body["system"] = system_blocks
    body["messages"] = api_messages
    thinking, effort = _thinking_and_effort(model, reasoning_effort)
    if thinking is not None:
        body["thinking"] = thinking
    output_config = {}
    if effort is not None:
        output_config["effort"] = effort
    dropped = {}
    fmt = _output_format(response_format, dropped)
    if fmt is not None:
        output_config["format"] = fmt
    if output_config:
        body["output_config"] = output_config
    if task_id in _TAIL_CACHE_TASKS:
        body["cache_control"] = {"type": "ephemeral"}
    body["stream"] = True
    return body, {"placement": placement, "schema_dropped_keys": dropped}


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

def _api_key():
    import config

    key = getattr(config, "CLAUDE_API_KEY", None)
    if not isinstance(key, str) or not key.strip() or key.strip() == _KEY_PLACEHOLDER:
        return None
    return key.strip()


def _timeout(request_timeout, sdk_timeout):
    import httpx

    value = request_timeout if request_timeout is not None else sdk_timeout
    if value is None:
        return httpx.Timeout(_DEFAULT_TIMEOUT_SECONDS, connect=_CONNECT_SECONDS)
    return value


def _sse_events(response):
    """Each Server-Sent Event's JSON data, in order. Lines that are not data
    (event names, comments) are skipped: every data object carries its own
    ``type``."""
    data_lines = []
    for line in response.iter_lines():
        if line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                data_lines = []
                try:
                    yield json.loads(raw)
                except ValueError:
                    yield {"type": "_unreadable"}
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        try:
            yield json.loads("\n".join(data_lines))
        except ValueError:
            yield {"type": "_unreadable"}


def _status_error(response):
    status = response.status_code
    try:
        response.read()
        payload = json.loads(response.content.decode("utf-8", "replace") or "null")
    except Exception:
        payload = None
    error_type, detail_code = _error_fields(payload)
    return ClaudeStatusError(status, response, _game_code(status, error_type, detail_code),
                             error_type, detail_code)


def _usage_from(usage, into):
    if not isinstance(usage, dict):
        return
    for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                "cache_read_input_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            into[key] = value


def _log_ignored(names):
    if not names:
        return
    try:
        from utils.enhanced_logger import debug

        debug("CLAUDE_REQUEST: options not sent to Claude: %s" % ",".join(sorted(names)),
              category="ai_routing")
    except Exception:
        pass


def claude_completion(messages, model, task_id=None, response_format=None, phase_emit=None,
                      output_ceiling=None, stop_check=None, sdk_timeout=None,
                      require_terminal=False, try_wall=None, **kwargs):
    """One streamed Messages API request, assembled into the ChatCompletion
    shape. ``response_format`` follows create_completion's convention, with
    its default already resolved by the caller (None or a dict)."""
    from core.ai import api_client
    from utils import provider_gateway
    from utils.openai_client import _provider_http_client

    if provider_gateway.gateway() is not None:
        # A hosted world plays through the operator's gateway only; it refuses
        # to start on a saved Claude provider (refuse_local_provider_on_gateway).
        raise ClaudeRequestUnsupported("Claude is not available on a hosted world")
    unknown = set(kwargs) - _KNOWN_KWARGS - _IGNORED_KWARGS
    _log_ignored(unknown)
    reasoning_effort = kwargs.get("reasoning_effort")
    request_timeout = kwargs.get("timeout")
    body, _facts = build_request(messages, model, reasoning_effort, response_format, task_id)
    key = _api_key()
    if key is None:
        raise ClaudeKeyMissing()
    headers = {
        "x-api-key": key,
        "anthropic-version": CLAUDE_API_VERSION,
        "content-type": "application/json",
        "accept": "text/event-stream",
    }
    api_client._phase(phase_emit, "endpoint", "messages")
    runaway = api_client._RunawayGuard(ceiling=output_ceiling)
    # #1981 S3 O1: the in-process route's per-try wall, as on OpenAI. The
    # loop ends at message_stop, so the wall never cuts a finished answer.
    stop = api_client._StopGuard(stop_check, try_wall)
    parts = []
    usage = {}
    stop_reason = None
    stop_details = None
    message_id = ""
    reported_model = ""
    terminal = False
    streamed = False
    last_receiving = 0.0
    last_working = 0.0
    block_kinds = {}
    with _provider_http_client() as client:
        with client.stream(
            "POST", CLAUDE_API_BASE_URL + CLAUDE_MESSAGES_PATH,
            json=body, headers=headers, timeout=_timeout(request_timeout, sdk_timeout),
        ) as response:
            if response.status_code != 200:
                raise _status_error(response)
            for event in _sse_events(response):
                stop.check(response)
                streamed = True
                kind = event.get("type") if isinstance(event, dict) else None
                if kind == "message_start":
                    message = event.get("message") or {}
                    message_id = str(message.get("id") or "")
                    reported_model = str(message.get("model") or "")
                    _usage_from(message.get("usage"), usage)
                    api_client._phase(phase_emit, "acknowledged")
                elif kind == "content_block_start":
                    block = event.get("content_block") or {}
                    block_kinds[event.get("index")] = block.get("type")
                    if block.get("type") == "text":
                        text = block.get("text")
                        if isinstance(text, str) and text:
                            if runaway.feed(text):
                                api_client._abandon_runaway(response, runaway, phase_emit)
                            parts.append(text)
                    api_client._phase(phase_emit, "working", kind)
                elif kind == "content_block_delta":
                    delta = event.get("delta") or {}
                    delta_type = delta.get("type")
                    if delta_type == "text_delta":
                        text = delta.get("text") or ""
                        if runaway.feed(text):
                            api_client._abandon_runaway(response, runaway, phase_emit)
                        if not parts or time.monotonic() - last_receiving >= 1.0:
                            api_client._phase(phase_emit, "receiving")
                            last_receiving = time.monotonic()
                        parts.append(text)
                    elif delta_type in ("thinking_delta", "signature_delta"):
                        if time.monotonic() - last_working >= 1.0:
                            api_client._phase(phase_emit, "working", delta_type)
                            last_working = time.monotonic()
                    else:
                        api_client._phase(phase_emit, "event", str(delta_type or "delta"))
                elif kind == "content_block_stop":
                    api_client._phase(phase_emit, "event", kind)
                elif kind == "message_delta":
                    delta = event.get("delta") or {}
                    if isinstance(delta.get("stop_reason"), str):
                        stop_reason = delta["stop_reason"]
                    if isinstance(delta.get("stop_details"), dict):
                        stop_details = delta["stop_details"]
                    _usage_from(event.get("usage"), usage)
                    api_client._phase(phase_emit, "event", kind)
                elif kind == "message_stop":
                    terminal = True
                    break
                elif kind == "error":
                    error_type, detail_code = _error_fields(event)
                    raise api_client.ResponsesStreamFailed(
                        _game_code(None, error_type, detail_code), "", event_type="error",
                        error_type=error_type, streamed=True,
                    )
                else:
                    api_client._phase(phase_emit, "event", str(kind or "unknown"))
    if not terminal:
        raise api_client.ResponsesStreamFailed(
            api_client.STREAM_ENDED_CODE, "no message_stop event", streamed=streamed)
    content = "".join(parts)
    if stop_reason == "refusal":
        category = (stop_details or {}).get("category")
        if require_terminal:
            finish_reason = "refused"
        else:
            # #2046 path: no answer; one quiet retry, then the owner's line.
            raise api_client.ResponsesStreamFailed(
                "refusal", "", event_type="message_delta",
                error_type=category if isinstance(category, str) else None, streamed=True,
            )
    elif stop_reason in ("end_turn", "stop_sequence"):
        finish_reason = "stop"
    elif stop_reason in ("max_tokens", "model_context_window_exceeded"):
        # Both are an answer cut short: incomplete, as OpenAI's "length".
        finish_reason = "length"
    elif isinstance(stop_reason, str):
        finish_reason = stop_reason
    else:
        finish_reason = "unknown"
    prompt = (usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
              + usage.get("cache_read_input_tokens", 0))
    completion = usage.get("output_tokens", 0)
    assembled_usage = api_client._Usage(
        prompt, completion, prompt + completion,
        cached_tokens=usage.get("cache_read_input_tokens", 0),
        reasoning_tokens=0,
        cache_write_tokens=usage.get("cache_creation_input_tokens", 0),
    )
    return api_client._AssembledCompletion(
        content, finish_reason, assembled_usage, message_id, reported_model or model,
        incomplete_reason=stop_reason if finish_reason == "length" else None,
    )
