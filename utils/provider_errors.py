"""Provider error classification and retry policy for the T067 turn loop.

Stdlib only, importable without the game runtime, so the policy can be unit
tested and shared by every provider call site. main.py re-exports these names.
"""

# ---------------------------------------------------------------------------
# Provider error classification
# ---------------------------------------------------------------------------
# The game runs on the player's own provider key, so a credential or billing
# failure is the player's to fix. Retrying it five times and then reporting
# "rephrase your action" hides the only fact that would let them fix it, so
# every provider call site can classify the failure here and surface the
# result to the player.

# Backoff for the failure classes where another attempt can actually succeed.
PROVIDER_RETRY_BASE_DELAY = 1.0
PROVIDER_RETRY_MAX_DELAY = 16.0

# Structured provider error codes that mean "no amount of retrying will pay
# the bill". They arrive with HTTP 429 exactly like a rate limit; the CODE
# separates them (a structured field, never prose).
QUOTA_ERROR_CODES = frozenset({
    "insufficient_quota",
    "insufficient_credit",
    "billing_hard_limit_reached",
    "credit_balance_exhausted",
    # The spending limit of an OpenAI project, as recorded live on 2026-12-23.
    "project_spend_limit_exceeded",
})

# #2072: the host's play-allowance backstop (HTTP 429). The host contract, in
# one place (Q4 with the host): this error TYPE with one of these CODES, read
# from typed fields only, on the OpenAI and the genai shape. Checked before the
# status classes and never retried; nothing else of the body is read.
GATEWAY_PLAY_ERROR_TYPE = "neq_gateway"
GATEWAY_PLAY_CODES = frozenset({"gateway_play_limit", "gateway_play_paused"})


def _gateway_play_pairs(item):
    """(type, code) pairs from one failure's typed fields."""
    pairs = []
    if isinstance(item, dict):
        pairs.append((item.get("error_type"), item.get("error_code")))
        return pairs
    envelope = getattr(item, "envelope", None)
    if isinstance(envelope, dict):
        pairs.append((envelope.get("error_type"), envelope.get("error_code")))
    pairs.append((getattr(item, "type", None), getattr(item, "code", None)))
    # openai: body is the error object (or {"error": {...}}); google-genai:
    # details is the parsed response JSON.
    for holder in (getattr(item, "body", None), getattr(item, "details", None)):
        if isinstance(holder, dict):
            detail = holder.get("error")
            detail = detail if isinstance(detail, dict) else holder
            pairs.append((detail.get("type"), detail.get("code")))
    return pairs


def _hosted_response(item):
    """Identify the responding hop without forwarding its URL in child IPC."""
    envelope = getattr(item, "envelope", None)
    if isinstance(envelope, dict):
        return envelope.get("hosted_gateway_response") is True
    from utils.provider_gateway import gateway

    configured = gateway()
    response = getattr(item, "response", None)
    if not configured or response is None or getattr(response, "history", ()):
        return False
    try:
        import httpx

        origin = httpx.URL(configured)
        url = response.request.url
        return (url.scheme, url.host, url.port) == (origin.scheme, origin.host, origin.port)
    except (AttributeError, RuntimeError, ValueError):
        return False


def hosted_gateway_error(exc):
    return _through_gateway(_provider_of(exc)) and any(_hosted_response(item) for item in _provider_error_chain(exc))


def gateway_request_too_large(exc):
    """A gateway reported a size limit on this request."""
    if not _through_gateway(_provider_of(exc)):
        return False
    for item in _provider_error_chain(exc):
        envelope = getattr(item, "envelope", None)
        if isinstance(envelope, dict) and "hosted_gateway_request_too_large" in envelope:
            # The child checked status, provenance and type on the same SDK error.
            return (
                envelope["hosted_gateway_request_too_large"] is True
                and envelope.get("http_status") == 413
                and _hosted_response(item)
            )
        if _provider_error_status(item) == 413 and _hosted_response(item) and any(
            isinstance(kind, str) and kind.lower() == GATEWAY_PLAY_ERROR_TYPE
            for kind, _ in _gateway_play_pairs(item)
        ):
            return True
    return False


def gateway_play_refusal(exc_or_envelope):
    """The backstop code (gateway_play_limit / gateway_play_paused) when this
    failure is the host's play-allowance refusal, else None. Type AND code."""
    items = [exc_or_envelope]
    if not isinstance(exc_or_envelope, dict):
        items = list(_provider_error_chain(exc_or_envelope))
    for item in items:
        for kind, code in _gateway_play_pairs(item):
            if (isinstance(kind, str) and kind.lower() == GATEWAY_PLAY_ERROR_TYPE
                    and isinstance(code, str) and code.lower() in GATEWAY_PLAY_CODES):
                return code.lower()
    return None

_PROVIDER_NAMES = {
    "openai": "OpenAI",
    "legacy": "OpenAI",
    "gemini": "Gemini (Google AI)",
    "lmstudio": "your local model server",
    "claude": "Claude",
}


def typed_failure_summary(exc):
    """#2280 (D-FLAG-1): a failed request in words we own, for the correction
    note sent with the next request. Our own error classes give a summary
    built from typed fields only (typed_summary); any other error is named by
    its bounded class names and HTTP status. The error's message text, which
    can carry the provider's own words, is never read."""
    own = getattr(exc, "typed_summary", None)
    if isinstance(own, str) and own:
        return own
    from utils.provider_error_fields import OTHER, error_fields

    fields = error_fields(exc)
    detail = [fields["cause_class"]] if fields["cause_class"] else []
    if fields["http_status"]:
        detail.append("status %s" % fields["http_status"])
    name = fields["error_class"] or OTHER
    return "%s (%s)" % (name, ", ".join(detail)) if detail else name


def provider_display_name(provider):
    """Player-facing name for a provider id; unknown ids read as 'the AI provider'."""
    return _PROVIDER_NAMES.get(str(provider or "").lower(), "the AI provider")


def _through_gateway(provider):
    """True when this provider's requests go through the operator's
    --provider-gateway (#1995): every provider but Local/Custom, which always
    goes to the player's own endpoint."""
    from utils.provider_gateway import gateway

    return gateway() is not None and str(provider or "").lower() != "lmstudio"


# #1995: on a hosted game the wait line names the host's service, as the
# approved hosted account line does.
_HOSTED_STATUS_NAME = "the game's AI service"


# #2046 (OWNER D-FLAG-1, D-FLAG-2): a call the provider declines, or a
# provider error that is a typed refusal-shaped event and nothing else, gets
# one quiet retry in the send layer and then one plain line. Codes that name a
# content refusal join CONTENT_DECLINED_CODES only once a recorded live refusal
# shows them; until then a refusal is "not_answered".
CONTENT_DECLINED_CODES = frozenset()
QUIET_RETRY_CATEGORIES = ("content_declined", "not_answered")
# #2164 (D-MECH-40): the typed provider codes whose quiet-retry failure gets ONE more quiet retry, after a short
# silent pause, when the first failure and the first quiet retry both carry the code. Read from the code field
# only, never from message text. Every other code keeps the one quiet retry.
_SECOND_QUIET_RETRY_CODES = frozenset({"invalid_prompt"})
SECOND_QUIET_RETRY_PAUSE_SECONDS = 5.0


def second_quiet_retry_code(code):
    """#2164: True when a quiet-retry failure's typed code may get the second quiet retry."""
    return isinstance(code, str) and code in _SECOND_QUIET_RETRY_CODES


# A Responses stream event with one of these codes keeps its own handling
# (reissued, or retried by the caller as today): it is not "not_answered".
_STREAM_CODES_KEPT = frozenset(
    {"server_error", "rate_limit_exceeded", "runaway_output", "stream_ended"}
)
# The owner's words, verbatim; the provider's name replaces "The AI service"
# when it is known (never on a hosted game, where the host holds the account).
_QUIET_RETRY_LINES = {
    "content_declined": (
        "%s declined to answer that turn. Nothing in your game was changed. "
        "You can say it a different way and try again."
    ),
    "not_answered": (
        "%s did not answer that turn. Nothing in your game was changed. "
        "You can try again, or say it a different way."
    ),
}


def quiet_retry_line(category, provider):
    """The owner's sentence for a declined or unanswered turn, or None."""
    template = _QUIET_RETRY_LINES.get(category)
    if template is None:
        return None
    known = str(provider or "").lower() in _PROVIDER_NAMES
    name = provider_display_name(provider) if known and not _through_gateway(provider) else "The AI service"
    return _sentence(template % name)


def status_provider_name(provider):
    """The name the player's wait line uses for ``provider``."""
    if _through_gateway(provider):
        return _HOSTED_STATUS_NAME
    return provider_display_name(provider)


def _sentence(text):
    """Capitalize the first letter (names like 'your local model server' start sentences)."""
    return text[:1].upper() + text[1:] if text else text


# Account refusals the player fixes on their own account or server (#240,
# #284, #432). One table holds each reason and fix; account_refusal_message
# renders them for the moment the refusal reaches the player. Each reason and
# fix stays on one source line.
_ACCOUNT_REFUSALS = {
    # #1342: the game's own bound on a player's tokens, not an account fault,
    # but it reaches the player at the same moments and ends the same way.
    # (turn_call_ceiling has its own texts, #2068 D-UX-4.)
    "reissue_limit": {
        "reason": "%(name)s kept failing to answer, so the game stopped retrying to save your tokens",
        "fix": "Wait a minute, or check that provider's status",
    },
    # #2072 (owner D-UX-5): the host's play-allowance backstop.
    "gateway_play_limit": {
        "reason": "Your free play ran out",
        "fix": "Wait until your free play comes back",
    },
    "gateway_play_paused": {
        "reason": "Free play is paused",
        "fix": "Wait until free play comes back",
    },
    "insufficient_quota": {
        "reason": "%(name)s refused the request: your account is out of funds or quota",
        "fix": "Add credit or raise the quota on that account",
    },
    "authentication_failed": {
        "reason": "%(name)s rejected your API key",
        "fix": "Check that the key is correct and still active, update it in Settings (the gear icon)",
    },
    "model_access_denied": {
        "reason": "Your API key does not have access to one of the AI models this game uses",
        "fix": "Enable that model on your provider account, or use a key that can reach it",
        # A local or custom server has no account to fix: LM Studio with no
        # model loaded answers model_not_found.
        "overrides": {
            "lmstudio": {
                "reason": "Your local or custom model server does not offer the AI model this game uses",
                "fix": "Load or select that model on that server",
            },
        },
    },
}

# #1711: with the operator's --provider-gateway the host holds the account,
# so a refused key, quota or model is never the player's to fix.
_HOSTED_ACCOUNT_REFUSAL = {
    "reason": "The game's AI service refused the request",
    "fix": "This is on the host's side, not yours: let the host know, or wait a few minutes",
}
_HOSTED_ACCOUNT_CATEGORIES = ("authentication_failed", "insufficient_quota", "model_access_denied")
# #2068 (OWNER D-UX-2): the game's retry bound on a hosted game, one full
# text per moment (the reason/fix template cannot carry this shape). The
# provider's name comes from provider_display_name in the brackets, left out
# for an unknown provider; never "your tokens" (the tokens are the host's).
_HOSTED_REISSUE_LIMIT_OPENING = "The game's AI service%s isn't answering right now, so "
_HOSTED_REISSUE_LIMIT_LINES = {
    "turn": "that turn didn't go through. This is a problem on the game's side, not anything you did. Nothing in your game was changed. You don't need to do anything except wait a few minutes, then send your action again. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "after_narration": "that action could not be completed, and no further actions from that reply were applied. This is a problem on the game's side, not anything you did. You don't need to do anything except wait a few minutes, then continue. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "welcome": "the DM couldn't open the scene. This is a problem on the game's side, not anything you did. Nothing in your game was changed. You don't need to do anything except wait a few minutes, then tell the DM what you do next. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "followup": "the DM couldn't narrate what comes next. This is a problem on the game's side, not anything you did. What already happened in your game is kept. You don't need to do anything except wait a few minutes, then continue. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "combat": "the fight couldn't go on. This is a problem on the game's side, not anything you did. The fight is saved as it stands. You don't need to do anything except wait a few minutes, then send your action again. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "combat_go_on": "the fight couldn't go on. This is a problem on the game's side, not anything you did. The fight is saved as it stands. You don't need to do anything except wait a few minutes, then send 'go on' to continue the fight. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
    "level_up": "your level-up has not been applied. This is a problem on the game's side, not anything you did. Nothing in your game was changed. You don't need to do anything except wait a few minutes, then ask to level up again. If it still doesn't work, come back a little later. Your adventure will be right where you left it.",
}


def _hosted_reissue_limit_line(provider, moment):
    """The owner's hosted retry-bound text at ``moment`` (D-UX-2)."""
    known = str(provider or "").lower() in _PROVIDER_NAMES
    bracket = " (%s)" % provider_display_name(provider) if known else ""
    return _HOSTED_REISSUE_LIMIT_OPENING % bracket + _HOSTED_REISSUE_LIMIT_LINES[moment]


# #2068 (OWNER D-UX-4): the game's own turn bound, one full text per moment,
# on a hosted game and on the player's own machine; only the limit sentence
# differs. No provider is named: this is the game's own stop, not a failure.
_TURN_CALL_CEILING_OPENING = "The game stopped this reply because it was taking much longer than it should, so "
_TURN_CALL_CEILING_LIMIT = {
    "hosted": "This is a limit the game sets for itself, not anything you did.",
    "local": "This is a limit the game sets to save your tokens, not anything you did.",
}
_TURN_CALL_CEILING_LINES = {
    "turn": ("that turn didn't go through.", "Nothing in your game was changed. Just send your action again when you're ready."),
    "after_narration": ("that action could not be completed, and no further actions from that reply were applied.", "What already happened in your game is kept. Just continue when you're ready."),
    "welcome": ("the DM couldn't open the scene.", "Nothing in your game was changed. Just tell the DM what you do next when you're ready."),
    "followup": ("the DM couldn't narrate what comes next.", "What already happened in your game is kept. Just continue when you're ready."),
    "combat": ("the fight couldn't go on.", "The fight is saved as it stands. Just send your action again when you're ready."),
    "combat_go_on": ("the fight couldn't go on.", "The fight is saved as it stands. Send 'go on' to continue the fight."),
    "level_up": ("your level-up has not been applied.", "Nothing in your game was changed. Just ask to level up again when you're ready."),
}
_TURN_CALL_CEILING_ENDING = "If it happens again, try a simpler action, or come back a little later. Your adventure will be right where you left it."


def _turn_call_ceiling_line(provider, moment):
    what, then = _TURN_CALL_CEILING_LINES[moment]
    limit = _TURN_CALL_CEILING_LIMIT["hosted" if _through_gateway(provider) else "local"]
    return " ".join((_TURN_CALL_CEILING_OPENING + what, limit, then, _TURN_CALL_CEILING_ENDING))

_ACCOUNT_REFUSAL_MOMENTS = {
    # The turn loop's DM call: nothing from the turn has run yet.
    "turn": "%s. Nothing in your game was changed. %s, then try that action again.",
    # After the narration was shown: earlier actions may already be applied.
    "after_narration": "%s. That action could not be completed, and no further actions from that response were applied. %s, then continue.",
    # The startup welcome: no player action exists yet.
    "welcome": "%s. Nothing in your game was changed. %s, then tell the DM what you do next.",
    # A follow-up after the response was applied (#442): what happened is kept.
    "followup": "%s. What already happened in your game is kept, but the DM could not narrate what comes next. %s, then continue.",
    # A refused combat call (#1087): the fight stays open where it stands. The
    # player's own action failed ("combat"), or a turn the game plays did
    # ("combat_go_on"): then no action of theirs is waiting to be sent again.
    "combat": "%s. The fight is saved as it stands. %s, then send your action again.",
    "combat_go_on": "%s. The fight is saved as it stands. %s, then send 'go on' to continue the fight.",
    # The level-up talk has ended, so the last answer cannot be sent again.
    "level_up": "%s. Your level-up has not been applied. Nothing changed. %s, then ask to level up again.",
}


# #2069 (OWNER D-TURN-1a, replacing D-1945-1's ceiling line for these stops):
# a fight stopped because the AI gave the same unusable answer again.
REPEATED_FAILURE_COMBAT_LINE = (
    "The AI kept giving the same unusable answer for this fight, so the game "
    "stopped asking. The fight is saved as it stands."
)
_REPEATED_FAILURE_COMBAT_TAILS = {
    "combat": "Send your action again when you're ready. If it happens again, try a simpler action.",
    "combat_go_on": "Send 'go on' to continue the fight.",
}


def account_refusal_message(category, provider, moment):
    """Curated player text for an account refusal at ``moment``, or None.

    ``category`` is a classify_provider_error slug; any category outside the
    table (and any non-string) returns None so callers keep their own line.
    """
    if not isinstance(category, str):
        return None
    if category == "repeated_failure":
        # #2069 (OWNER D-TURN-1a): only a fight stops on a repeat; its own
        # line, verbatim. Any other moment keeps the caller's line.
        tail = _REPEATED_FAILURE_COMBAT_TAILS.get(moment)
        return "%s %s" % (REPEATED_FAILURE_COMBAT_LINE, tail) if tail else None
    if category == "turn_call_ceiling":
        # #2068 (OWNER D-UX-4): its own text at each moment.
        return _turn_call_ceiling_line(provider, moment) if moment in _TURN_CALL_CEILING_LINES else None
    entry = _ACCOUNT_REFUSALS.get(category)
    template = _ACCOUNT_REFUSAL_MOMENTS.get(moment)
    if entry is None or template is None:
        return None
    if category in _HOSTED_ACCOUNT_CATEGORIES and _through_gateway(provider):
        entry = _HOSTED_ACCOUNT_REFUSAL
    elif category == "reissue_limit" and moment in _HOSTED_REISSUE_LIMIT_LINES and _through_gateway(provider):
        return _hosted_reissue_limit_line(provider, moment)
    else:
        entry = entry.get("overrides", {}).get(str(provider or "").lower(), entry)
    reason = entry["reason"] % {"name": provider_display_name(provider)}
    return _sentence(template % (reason, entry["fix"]))


def _provider_of(exc):
    """Provider id carried by a provider exception or a child envelope, or ''."""
    for item in _provider_error_chain(exc):
        envelope = getattr(item, "envelope", None)
        if isinstance(envelope, dict) and envelope.get("provider"):
            return str(envelope["provider"])
        value = getattr(item, "provider", None)
        if isinstance(value, str) and value:
            return value
    return ""


def reissue_notice(disposition, http_status, provider, error_code=None,
                   last_phase=None):
    """Plain-words reason for a live reissue, shown once per class per turn.

    Owner requirement (2026-09-05): a local model must read as a lost
    connection; OpenAI and Gemini must name themselves so the player knows
    which account to look at. ``last_phase`` is the transport phase the
    child last reported (#409): the sentence states what was observed and
    never guesses a cause the transport did not see.
    """
    name = provider_display_name(provider)
    local = str(provider or "").lower() == "lmstudio"
    if isinstance(error_code, str) and error_code.lower() in QUOTA_ERROR_CODES:
        return _sentence(
            "%s reports your account is out of funds or quota. Retrying will "
            "not help; add credit or raise your quota, then try again." % name
        )
    if http_status == 429:
        return _sentence(
            "%s is rate limiting your key (or its quota is exhausted). "
            "Slowing down and retrying; if this keeps happening, check your "
            "provider account's usage and billing." % name
        )
    if isinstance(http_status, int) and http_status >= 500:
        return _sentence(
            "%s answered with a server error. Retrying with a fresh "
            "connection." % name
        )
    if local:
        return (
            "Connection to your local model server was lost. Reconnecting; "
            "check that it is still running."
        )
    phase = str(last_phase or "")
    if phase in ("spawned", "payload_read", "connecting"):
        return _sentence(
            "%s could not be reached (no connection was established). Trying "
            "a fresh connection." % name
        )
    if phase in ("connected", "secured", "sent"):
        return _sentence(
            "%s received the request but never acknowledged it. Trying a "
            "fresh connection." % name
        )
    if phase in ("acknowledged", "working", "receiving"):
        return _sentence(
            "%s stopped answering part-way through. Trying a fresh "
            "connection." % name
        )
    return _sentence(
        "%s did not answer. Trying a fresh connection." % name
    )


def player_exits_notice():
    """What the player can do while the game tries a turn again (once per
    turn). The tries are bounded, so the line promises only the one running."""
    from utils.player_labels import restart_button_label
    return (
        f"Your turn is safe and the game is trying again. Load or {restart_button_label()} stop it "
        "now. A Save is accepted right away and lands when the turn ends."
    )


def voices_skipped_line(provider):
    """#1981 S2 (W4, the owner's words): companion voices were skipped this
    turn because the provider was slow. The provider is named as the wait line
    names it ("OpenAI", "your local model server", "the game's AI service")."""
    return "Some companion voices were skipped this turn: %s was slow." % status_provider_name(provider)


# #1224: the packages whose exceptions carry a provider's typed verdict. Only
# their exceptions are read for a bare int `code`, a str `status` or a
# transport class; the game's own exceptions never are.
_TRANSPORT_PACKAGES = ("openai", "google.genai", "httpx", "httpcore")
# The live transport's network set (utils/capture/live_provider_call.py).
_TRANSPORT_CLASSES = frozenset({
    "APITimeoutError", "APIConnectionError", "TimeoutException",
    "TransportError", "NetworkError",
})


def _from_transport(exc):
    """True when exc's class is defined in a provider/transport package."""
    module = type(exc).__module__ or ""
    return any(module == package or module.startswith(package + ".")
               for package in _TRANSPORT_PACKAGES)


def _is_transport_failure(exc):
    """A transport-package exception of the live transport's network set."""
    return _from_transport(exc) and any(
        base.__name__ in _TRANSPORT_CLASSES for base in type(exc).__mro__)


def _provider_error_chain(exc):
    """Yield exc and the provider errors it wraps (api_client wraps them)."""
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        nested = getattr(current, "original_error", None)
        if nested is None:
            nested = getattr(current, "__cause__", None)
        current = nested


def _provider_error_status(exc):
    """Best-effort HTTP status for a provider exception, or None."""
    envelope = getattr(exc, "envelope", None)
    if isinstance(envelope, dict) and isinstance(envelope.get("http_status"), int):
        return envelope["http_status"]
    for attribute in ("status_code", "http_status", "status"):
        value = getattr(exc, attribute, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    # google-genai carries the HTTP status as an int `code`.
    value = getattr(exc, "code", None)
    if (_from_transport(exc) and isinstance(value, int)
            and not isinstance(value, bool) and 100 <= value <= 599):
        return value
    return None


def _provider_error_codes(exc):
    """Collect provider error code/type strings from a provider exception."""
    codes = []
    envelope = getattr(exc, "envelope", None)
    if isinstance(envelope, dict):
        # A live-provider child envelope (utils/capture/live_provider_call):
        # the wrapped exception class names carry the provider's verdict.
        for key in ("error_class", "cause_class", "disposition", "error_code"):
            value = envelope.get(key)
            if isinstance(value, str):
                codes.append(value.lower())
    for attribute in ("code", "type"):
        value = getattr(exc, attribute, None)
        if isinstance(value, str):
            codes.append(value.lower())
    # google-genai's str `status` (RESOURCE_EXHAUSTED, UNAUTHENTICATED, ...).
    value = getattr(exc, "status", None)
    if _from_transport(exc) and isinstance(value, str):
        codes.append(value.lower())
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        detail = body.get("error")
        if not isinstance(detail, dict):
            detail = body
        for key in ("code", "type", "status"):
            value = detail.get(key)
            if isinstance(value, str):
                codes.append(value.lower())
    return codes


def _not_answered(exc):
    """#2046: True for exactly two typed shapes, with no HTTP status:
    an openai APIError that is not a transport class (an error event inside an
    answered stream, as the SDK raises it), or the game's ResponsesStreamFailed
    whose code is present and not one of _STREAM_CODES_KEPT. A live child's
    envelope is read by the same rule from its typed fields. Never the text."""
    for item in _provider_error_chain(exc):
        envelope = getattr(item, "envelope", None)
        if isinstance(envelope, dict):
            if envelope.get("error_class") != "ProviderCallError":
                return False
            if envelope.get("http_status") is not None:
                return False
            cause = envelope.get("cause_class")
            code = envelope.get("error_code")
            if cause == "APIError":
                # openai's, as in process (another package's APIError is not).
                return envelope.get("cause_module") == "openai"
            return (
                cause == "ResponsesStreamFailed"
                and isinstance(code, str) and bool(code)
                and code.lower() not in _STREAM_CODES_KEPT
            )
    chain = list(_provider_error_chain(exc))
    if any(type(item).__name__ == "ProviderEmptyResponse" for item in chain):
        return False
    for item in chain:
        names = {base.__name__ for base in type(item).__mro__}
        if "ResponsesStreamFailed" in names:
            code = getattr(item, "code", None)
            return (
                isinstance(code, str) and bool(code)
                and code.lower() not in _STREAM_CODES_KEPT
            )
        if (
            (type(item).__module__ or "").split(".")[0] == "openai"
            and "APIError" in names
            and not names & _TRANSPORT_CLASSES
            and "APIStatusError" not in names
            and "APIResponseValidationError" not in names
            and _provider_error_status(item) is None
        ):
            return True
    return False


def quiet_retry_category(exc_or_envelope):
    """#2046: "content_declined" or "not_answered" for a failure the send
    layer retries once quietly, else None. Accepts a live child's envelope."""
    item = exc_or_envelope
    if isinstance(item, dict):
        item = _EnvelopeHolder(item)
    try:
        category = _classify_provider_error(item)["category"]
    except Exception:
        return None
    return category if category in QUIET_RETRY_CATEGORIES else None


class _EnvelopeHolder:
    """A live child's envelope in the shape the classifier reads."""

    def __init__(self, envelope):
        self.envelope = envelope


def _classify_provider_error(exc):
    """Classify a provider exception for retry policy and player messaging.

    Returns a dict with:
      category       - stable slug for logs
      retryable      - False when another attempt cannot possibly succeed
      player_message - text to show the player when the turn fails, or None
                       for unclassified errors (which keep the existing safe
                       failure message)
      retry_notice   - text to show the player before backing off, or None
      provider       - the provider id the classification used ('' if none)

    Classifies from exception types/status/codes only; provider prose is
    never authority (#1224): message text is never read.
    """
    status = None
    codes = []
    names = []
    transport = False
    provider = _provider_of(exc)
    name = provider_display_name(provider)
    local = provider.lower() == "lmstudio"
    for item in _provider_error_chain(exc):
        if status is None:
            status = _provider_error_status(item)
        names.append(type(item).__name__.lower())
        codes.extend(_provider_error_codes(item))
        transport = transport or _is_transport_failure(item)
    code_blob = " ".join(codes)
    name_blob = " ".join(names)

    def matches(*needles):
        return any(needle in code_blob for needle in needles)

    # #2072: the host's play-allowance backstop, by type and code, before
    # every other check (its 429 is never a rate limit); never retried.
    play_refusal = gateway_play_refusal(exc)
    if play_refusal is not None:
        try:
            from utils import play_allowance

            play_allowance.after_backstop()
        except Exception:
            pass
        return {
            "category": play_refusal,
            "retryable": False,
            "player_message": account_refusal_message(play_refusal, provider, "turn"),
            "retry_notice": None,
            "provider": provider,
        }

    if gateway_request_too_large(exc):
        return {
            "category": "request_too_large", "retryable": False,
            "player_message": None, "retry_notice": None, "provider": provider,
        }

    # #1342: a live call that hit its reissue limit, or a turn that hit its
    # generation ceiling. Checked first: the limit envelope can carry the 429
    # it ended on, and another attempt would spend the tokens the bound saved.
    # #2069: a combat repeat stop ("repeated_failure") is a bound of the same
    # kind: never retried, never an account or connection fault.
    for bound in ("turn_call_ceiling", "reissue_limit", "repeated_failure"):
        if bound in codes:
            return {
                "category": bound,
                "retryable": False,
                "player_message": account_refusal_message(bound, provider, "turn"),
                "retry_notice": None,
                "provider": provider,
            }

    # Out of credit arrives as a 429, exactly like a rate limit, but no number
    # of retries will pay the bill -- the error code separates them, not the
    # status.
    if matches(*sorted(QUOTA_ERROR_CODES)):
        return {
            "category": "insufficient_quota",
            "retryable": False,
            "player_message": account_refusal_message(
                "insufficient_quota", provider, "turn"
            ),
            "retry_notice": None,
            "provider": provider,
        }

    if (
        status == 401
        or "authenticationerror" in name_blob
        or matches(
            "invalid_api_key",
            "invalid_authentication",
            "unauthenticated",
        )
    ):
        return {
            "category": "authentication_failed",
            "retryable": False,
            "player_message": account_refusal_message(
                "authentication_failed", provider, "turn"
            ),
            "retry_notice": None,
            "provider": provider,
        }

    if (
        status == 403
        or "permissiondenied" in name_blob
        or matches("model_not_found", "permission_denied")
    ):
        return {
            "category": "model_access_denied",
            "retryable": False,
            "player_message": account_refusal_message(
                "model_access_denied", provider, "turn"
            ),
            "retry_notice": None,
            "provider": provider,
        }

    if any(code in CONTENT_DECLINED_CODES for code in codes):
        # #2046: a typed content refusal (the set grows only from a recorded
        # live refusal). The send layer already retried it once.
        return {
            "category": "content_declined",
            "provider": provider,
            "retryable": False,
            # The sentence comes only from provider_refusal_line at the turn
            # and level-up moments; every other site keeps its own line.
            "player_message": None,
            "retry_notice": None,
        }

    # #2046: 400 or a BadRequestError only. A stream error event carries the
    # type invalid_request_error with no status; it is not a malformed request.
    if status == 400 or matches("badrequesterror") or "badrequesterror" in name_blob:
        # The request itself was refused. Reissuing the same request cannot
        # heal it (#240): stop now and let the player change what they asked.
        return {
            "category": "bad_request",
            "provider": provider,
            "retryable": False,
            "player_message": _sentence(
                "%s refused that request as malformed. Nothing in your game "
                "was changed. Try rephrasing the action; if it keeps "
                "happening, Load your last save." % name
            ),
            "retry_notice": None,
        }

    if (
        status == 429
        or "ratelimiterror" in name_blob
        or matches("rate_limit_exceeded", "resource_exhausted")
    ):
        return {
            "category": "rate_limited",
            "provider": provider,
            "retryable": True,
            "player_message": _sentence(
                "%s is rate limiting your key and did not answer in time. "
                "Nothing in your game was changed. Wait a moment and try that "
                "action again; if it keeps happening, check that account's "
                "usage and billing." % name
            ),
            "retry_notice": reissue_notice("retryable_http", 429, provider),
        }

    if (
        (isinstance(status, int) and status >= 500)
        or "apiconnectionerror" in name_blob
        or "apitimeouterror" in name_blob
        or "timeouterror" in name_blob
        or transport
        or matches(
            # live-provider child envelopes (class names / disposition)
            "apiconnectionerror",
            "apitimeouterror",
            "retryable_transport",
        )
    ):
        return {
            "category": "provider_unavailable",
            "provider": provider,
            "retryable": True,
            "player_message": (
                (
                    "Connection to your local model server was lost and it "
                    "did not answer. Nothing in your game was changed. Check "
                    "that it is running, then try that action again."
                )
                if local
                else _sentence(
                    "%s did not answer (connection dropped or server error). "
                    "Nothing in your game was changed. Try that action again "
                    "in a moment." % name
                )
            ),
            "retry_notice": reissue_notice(
                "retryable_transport", status, provider
            ),
        }

    if status is None and _not_answered(exc):
        # #2046: the provider ended the call with a typed error event and no
        # status. The send layer already retried it once; stop with the line.
        return {
            "category": "not_answered",
            "provider": provider,
            "retryable": False,
            "player_message": None,
            "retry_notice": None,
        }

    return {
        "category": "unclassified",
        "provider": provider,
        "retryable": True,
        "player_message": None,
        "retry_notice": None,
    }


# ---------------------------------------------------------------------------
# #1981: connection classes and the plain notice (OWNER D-CONN-2, D-CONN-3)
# ---------------------------------------------------------------------------
# One class per failure, from typed fields only (never message text, #1224).
# Each notice leads with "Connection problem:" or "Account problem:" so the
# player knows at a glance it is not the story; no try count in a card (the
# count lives on the status line).
CONNECTION_CLASSES = (
    "no_connection", "no_answer", "service_error", "rate_limited",
    "out_of_quota", "bad_key",
)
_BACKSTOP_CLASSES = frozenset(
    {"ProviderChildGenerationBackstop", "ProviderChildAcknowledgeBackstop"}
)
# The child failed to start or to read its payload: the provider was never
# asked, so it is not a connection class (plan r1 f).
_CHILD_START_CLASSES = frozenset({"ProviderChildUnavailable", "process_setup_unavailable"})
_CHILD_INTERNAL_PHASES = frozenset({None, "", "spawned", "payload_read"})
_AFTER_SEND_PHASES = frozenset({"sent", "acknowledged", "working", "receiving", "done"})
_BOUND_CODES = frozenset({"reissue_limit", "turn_call_ceiling", "advisory_reserve", "repeated_failure"})
_TIMEOUT_NAMES = frozenset(
    {"apitimeouterror", "readtimeout", "writetimeout", "timeoutexception", "pooltimeout"}
)
_CONNECT_NAMES = frozenset(
    {"apiconnectionerror", "connecterror", "connecttimeout", "gaierror", "networkerror",
     "transporterror", "remoteprotocolerror", "readerror"}
)
_AUTH_CODES = ("invalid_api_key", "invalid_authentication", "unauthenticated")

_RETRY_LINES = {
    "no_connection": "Connection problem: the game can't reach %(P)s. Trying again.",
    "no_answer": "Connection problem: %(P)s isn't replying. Trying again.",
    "service_error": "Connection problem: %(P)s is having trouble right now. Trying again.",
    "rate_limited": "Connection problem: %(P)s is asking the game to slow down. Waiting, then trying again.",
}
_RETRY_LINES_LOCAL = {
    "no_connection": "Connection problem: the game can't reach your local model server. Check that it's running. Trying again.",
    "no_answer": "Connection problem: your local model server hasn't replied for %(N)d minutes. Trying again.",
}
# #1981 S3 (owner, 2026-12-11; plan-fail-fast.md 12.4): the notice a call
# ends on when the provider stopped responding. "Not a problem on your end"
# is said only where it is true: a call that never reached the provider says
# "couldn't reach" and points at the player's own connection (the owner's
# line, 2026-12-11), and a Local/Custom server is one the player set up, so it
# has its own words.
_GIVE_UP_LINES = {
    "no_connection": "Couldn't reach %(P)s. Check your internet connection, then try again.",
    "no_answer": "%(P)s isn't responding right now. This isn't a problem on your end. Please wait and try again in a bit.",
    "service_error": "Connection problem: %(P)s is having trouble right now. This is not a problem with your game. Wait a few minutes.",
    "rate_limited": "Connection problem: %(P)s is still asking the game to slow down. Wait a minute. If this happens often, your %(P)s account may have a low usage limit.",
    "out_of_quota": "Account problem: your %(P)s account has run out of credit or reached its spending limit. Add credit on the %(P)s website.",
    "bad_key": "Account problem: %(P)s didn't accept your API key. Check the key in Settings (the gear icon).",
}
_GIVE_UP_LINES_LOCAL = {
    "no_connection": "Connection problem: the game couldn't reach your local model server. Start it, or check its address in Settings > Local/Custom.",
    "no_answer": "Your local model server isn't responding right now. Check that it's still running and not busy with something else, then try again.",
    "rate_limited": "Connection problem: your local model server is still asking the game to slow down. Wait a minute.",
    "bad_key": "Account problem: your local or custom model server didn't accept its API key. Check the key in Settings > Local/Custom.",
    "out_of_quota": "Account problem: your custom model server says its account has run out of credit or reached its spending limit. Check that account with whoever runs the server.",
}
# #1289: Claude's API account is a Claude Console account (a Claude.ai plan is
# a different thing), so the two account-shaped lines name the Console
# (Orchestration, 2026-12-12: the owner approves the exact words before merge).
_GIVE_UP_LINES_CLAUDE = {
    "rate_limited": "Connection problem: Claude is still asking the game to slow down. Wait a minute. If this happens often, your Claude Console account may have a low usage limit.",
    "out_of_quota": "Account problem: your Claude Console account has run out of credit or reached its spending limit. Add credit in the Claude Console.",
}
# #1711: with the operator's gateway the host holds the account.
_HOSTED_GIVE_UP_LINE = (
    "Account problem: the game's AI service refused the request. This is on the "
    "host's side, not yours: let the host know, or wait a few minutes."
)
# #1995: on a hosted game a connection problem is on the host's side too
# (the owner's sentences, D-CONN-5).
_RETRY_LINES_HOSTED = {
    "no_connection": "Connection problem: the game server can't reach its AI service. Trying again.",
    "no_answer": "Connection problem: the game server's AI service isn't replying. Trying again.",
    "service_error": "Connection problem: the game server's AI service is having trouble right now. Trying again.",
    "rate_limited": "Connection problem: the game server's AI service is busy. Waiting, then trying again.",
}
_GIVE_UP_LINES_HOSTED = {
    "no_connection": "Connection problem: the game server couldn't reach its AI service. This is on the host's side, not yours. Wait a few minutes.",
    "no_answer": "The game's AI service isn't responding right now. This isn't a problem on your end. Please wait and try again in a bit.",
    "service_error": "Connection problem: the game server's AI service is having trouble right now. This is on the host's side, not yours. Wait a few minutes.",
    "rate_limited": "Connection problem: the game server's AI service is still too busy. Wait a few minutes. If this keeps happening, let the host know.",
}
# What follows the give-up line, by moment. A moment not here (a follow-up
# after a kept beat, #1228) keeps its existing line.
_CONNECTION_TAILS = {
    "turn": "Nothing in your game changed. Send your action again when you're ready.",
    "combat": "The fight is saved as it stands. Send your action again when you're ready.",
    "combat_go_on": "The fight is saved as it stands. Send 'go on' to continue the fight.",
    "welcome": "Nothing in your game changed. Tell the DM what you do next when you're ready.",
    "level_up": "Your level-up has not been applied. Nothing changed; ask to level up again later.",
    "build": "The new adventure was not built, and nothing in your game was changed. Ask for it again when the connection works.",
    # #1995 F3: a build from the module toolkit (an operator, not a player;
    # the owner's words, D-CONN-6).
    "toolkit_build": "The module was not built, and nothing was changed. Start the build again when the connection works.",
}
# An account class (bad_key, out_of_quota) at these moments: "when the
# connection works" would be false, the account must be fixed first
# (D-AUTH-1, #1981 PR C).
_ACCOUNT_CLASS_TAILS = {
    "build": "The new adventure was not built, and nothing in your game was changed. Ask for it again once that is fixed.",
    "toolkit_build": "The module was not built, and nothing was changed. Start the build again once that is fixed.",
}


def _envelope_of(item):
    if isinstance(item, dict):
        return item
    envelope = getattr(item, "envelope", None)
    return envelope if isinstance(envelope, dict) else None


def _envelope_class(envelope):
    """connection_class for a live-child envelope (typed fields only)."""
    if gateway_play_refusal(envelope) is not None:
        return None  # #2072: the account line, never a connection notice
    if "connection_class" in envelope:
        # A bound (reissue_limit) carries the class of its last failure.
        return envelope["connection_class"]
    code = str(envelope.get("error_code") or "").lower()
    status = envelope.get("http_status")
    error_class = envelope.get("error_class")
    cause = str(envelope.get("cause_class") or "").lower()
    reached = envelope.get("reached_phase") or envelope.get("last_phase")
    if reached == "failed":
        reached = None
    if code in QUOTA_ERROR_CODES:
        return "out_of_quota"
    if code in _BOUND_CODES:
        return None
    if status == 401 or code in _AUTH_CODES or cause == "authenticationerror":
        return "bad_key"
    if status == 429:
        return "rate_limited"
    if isinstance(status, int) and (status >= 500 or status == 408):
        return "service_error"
    if isinstance(status, int):
        return None
    if error_class in _BACKSTOP_CLASSES:
        # #1981 S3 (c) review F1: the generation backstop and the per-try
        # wall fire in any phase, so the phase reached decides, as for a
        # timeout: a request that never got out did not reach the provider
        # ("couldn't reach", never "not a problem on your end"), and a child
        # that never spoke to the network is not a connection class.
        if reached in _CHILD_INTERNAL_PHASES:
            return None
        return "no_answer" if reached in _AFTER_SEND_PHASES else "no_connection"
    if error_class in _CHILD_START_CLASSES and reached in _CHILD_INTERNAL_PHASES:
        return None
    disposition = envelope.get("disposition")
    if disposition == "retryable_http":
        # A failed Responses stream with a server code and no HTTP status.
        return "service_error"
    if disposition == "retryable_transport" or cause in _TIMEOUT_NAMES | _CONNECT_NAMES:
        return "no_answer" if reached in _AFTER_SEND_PHASES else "no_connection"
    return None


# In the exception-chain form (Route P: no phases) a read or protocol error
# means the connection was made and the answer broke off, so the provider
# did not reply; "couldn't reach" would be false (#1981 PR C).
_CHAIN_NO_ANSWER_NAMES = frozenset({"readerror", "remoteprotocolerror"})


class BuildConnectionStopped(Exception):
    """A model call in a build that already gave up on a connection class
    (#1981 PR C): raised before any request, carrying that class."""

    def __init__(self, connection_class, provider=None):
        super().__init__("build stopped after a connection give-up (%s)" % connection_class)
        self.connection_class = connection_class
        self.provider = provider


class BuildCeilingReached(Exception):
    """An in-game build spent its attempt bound (#2011): raised before any
    request. Not a connection class, and not a story-first stage failure, so
    nothing falls back after it."""

    def __init__(self, build_id=None, bound=None, spent=None):
        super().__init__("build reached its call limit (bound=%s spent=%s)" % (bound, spent))
        self.build_id = build_id
        self.bound = bound
        self.spent = spent


def connection_class(exc_or_envelope):
    """The connection class of a provider failure, or None (#1981)."""
    if isinstance(exc_or_envelope, BuildConnectionStopped):
        return exc_or_envelope.connection_class
    envelope = _envelope_of(exc_or_envelope)
    if envelope is not None:
        return _envelope_class(envelope)
    if gateway_play_refusal(exc_or_envelope) is not None:
        return None  # #2072: the account line, never a connection notice
    status = None
    codes = []
    names = set()
    for item in _provider_error_chain(exc_or_envelope):
        envelope = _envelope_of(item)
        if envelope is not None:
            return _envelope_class(envelope)
        if status is None:
            status = _provider_error_status(item)
        codes.extend(_provider_error_codes(item))
        if _from_transport(item):
            names.update(base.__name__.lower() for base in type(item).__mro__)
    if any(code in QUOTA_ERROR_CODES for code in codes):
        return "out_of_quota"
    if status == 401 or any(code in _AUTH_CODES for code in codes) or "authenticationerror" in names:
        return "bad_key"
    if status == 429:
        return "rate_limited"
    if isinstance(status, int) and (status >= 500 or status == 408):
        return "service_error"
    if isinstance(status, int):
        return None
    if names & _TIMEOUT_NAMES and not {"connecttimeout"} & names:
        return "no_answer"
    if names & _CHAIN_NO_ANSWER_NAMES:
        return "no_answer"
    if names & _CONNECT_NAMES:
        return "no_connection"
    return None


def _is_local(provider):
    return str(provider or "").lower() == "lmstudio"


def connection_retry_line(cls, provider, minutes=0):
    """The card while a connection class is being retried, or None."""
    if _through_gateway(provider) and cls in _RETRY_LINES_HOSTED:
        return _RETRY_LINES_HOSTED[cls]
    if _is_local(provider) and cls in _RETRY_LINES_LOCAL and (cls != "no_answer" or minutes >= 2):
        # Under two whole minutes the local no_answer card takes the plain
        # form: never "0 minutes" or "1 minutes".
        return _RETRY_LINES_LOCAL[cls] % {"N": int(minutes)}
    template = _RETRY_LINES.get(cls)
    return template % {"P": provider_display_name(provider)} if template else None


def ladder_retry_line(provider_name, waited, window, attempt, sends):
    """#1981 S3: the card after a try the provider was silent through, the
    owner's words (2026-12-11). ``provider_name`` is the wait line's name
    (status_provider_name: "OpenAI", or "the game's AI service" when hosted);
    ``waited`` is the window (or wall) the try had, ``window`` the next one."""
    return (
        "Connection problem: %s didn't respond within %d s. Trying again and "
        "waiting up to %d s this time (try %d of %d). Your turn is safe."
        % (provider_name, int(waited), int(window), attempt, sends)
    )


def ladder_slow_line(provider_name, attempt=None, sends=None):
    """The owner's words (2026-12-13): the card after a try cut by its silence
    window during a turn, once per player turn. With ``attempt`` and
    ``sends`` it is the wait line, which carries the try count."""
    name = str(provider_name)
    name = name[:1].upper() + name[1:]
    if attempt is None:
        return ("%s is responding slowly right now. Still working on your turn. "
                "Your turn is safe." % name)
    return ("%s is responding slowly right now. Still working on your turn "
            "(try %d of %d). Your turn is safe." % (name, attempt, sends))


def fast_retry_line(line, attempt, sends):
    """#1981 S3 (e), plan-fail-fast.md 12.4: the card before a resend after a
    fast error: its class's retry line with the try count, e.g. "Connection
    problem: OpenAI is having trouble right now. Trying again (try 2 of 5).
    Your turn is safe." ``line`` None stays None."""
    if not line:
        return line
    return "%s (try %d of %d). Your turn is safe." % (line.rstrip().rstrip("."), attempt, sends)


def connection_give_up_line(cls, provider):
    """The line a connection class ends on, before its tail, or None."""
    if _through_gateway(provider):
        if cls in ("bad_key", "out_of_quota"):
            return _HOSTED_GIVE_UP_LINE
        if cls in _GIVE_UP_LINES_HOSTED:
            return _GIVE_UP_LINES_HOSTED[cls]
    if _is_local(provider) and cls in _GIVE_UP_LINES_LOCAL:
        return _GIVE_UP_LINES_LOCAL[cls]
    if str(provider or "").lower() == "claude" and cls in _GIVE_UP_LINES_CLAUDE:
        return _GIVE_UP_LINES_CLAUDE[cls]
    template = _GIVE_UP_LINES.get(cls)
    # The notice opens with the name ("the AI provider" for an unknown id).
    return _sentence(template % {"P": provider_display_name(provider)}) if template else None


def outage_line(cls, provider):
    """#2090: a setup call whose every try found the provider unavailable: the
    line before the retry seconds, or None (a local server keeps its own)."""
    if _is_local(provider):
        return None
    if cls == "service_error":
        return _sentence("%s is unavailable because of a problem on its side. "
                         "This is not your fault." % status_provider_name(provider))
    if cls == "no_connection":
        # The setup line goes on "The game will retry in N seconds.", so the
        # give-up line's own "then try again" would contradict it (#1981 S3
        # (c) review N1); the give-up line itself keeps the owner's words.
        return (connection_give_up_line(cls, provider).replace(" Wait a few minutes.", "")
                .replace(", then try again.", "."))
    if cls == "no_answer":
        return _sentence("%s isn't responding. This is not the game's fault or yours."
                         % status_provider_name(provider))
    return None


def connection_notice(cls, provider, moment):
    """The give-up line plus the moment's tail, or None when the class or the
    moment has none (the caller keeps its existing line)."""
    tail = _CONNECTION_TAILS.get(moment)
    if cls in ("bad_key", "out_of_quota") and moment in _ACCOUNT_CLASS_TAILS:
        tail = _ACCOUNT_CLASS_TAILS[moment]
    line = connection_give_up_line(cls, provider) if tail else None
    if line and moment == "turn" and cls in ("no_answer", "no_connection"):
        # #1981 S3 (owner, 2026-12-11; plan-fail-fast.md 12.10 answer 6): at
        # a turn the notice stands alone, without "Nothing in your game
        # changed"; the turn loop gives the player's words back (#1960).
        # Both lines already end by asking the player to try again.
        return line
    return "%s %s" % (line, tail) if line else None


def provider_refusal_line(refusal, moment):
    """A classified refusal's text at ``moment``: the connection notice when it
    has a class, else the existing account line (None when neither). #2046: a
    declined or unanswered call has the owner's line where the player acted and
    nothing was applied (a turn, a level-up answer); every other moment keeps
    its own line (None here)."""
    if refusal.get("category") in QUIET_RETRY_CATEGORIES:
        if moment in ("turn", "level_up"):
            return quiet_retry_line(refusal.get("category"), refusal.get("provider"))
        return None
    # Only here is this known to be an unapplied turn. The classifier's
    # generic "turn" fallback is also used by level-up and other callers.
    # A missing connection is named: only the player can restore it.
    if (moment == "turn" and refusal.get("category") == "reissue_limit"
            and refusal.get("connection_class") != "no_connection"):
        return "Your turn didn\u2019t go through. Nothing changed. Wait a few minutes, then send it again."
    notice = connection_notice(refusal.get("connection_class"), refusal.get("provider"), moment)
    if notice is not None:
        return notice
    return account_refusal_message(refusal.get("category"), refusal.get("provider"), moment)


def fight_refusal_line(refusal, moment):
    """provider_refusal_line for a fight that stays open ("combat" or
    "combat_go_on"): a refusal without a class or category of its own still
    says that the fight is kept and how it goes on."""
    return provider_refusal_line(refusal, moment) or (
        "The AI provider call could not be completed. " + _CONNECTION_TAILS[moment]
    )


def classify_provider_error(exc):
    """_classify_provider_error plus the #1981 connection class. Its texts are
    unchanged: each display site builds its own line for its moment with
    provider_refusal_line (a turn, a fight, the welcome, level-up)."""
    result = _classify_provider_error(exc)
    result["connection_class"] = connection_class(exc)
    return result


def provider_retry_delay(attempt):
    """Exponential backoff (seconds) for retryable provider failures."""
    return min(
        PROVIDER_RETRY_BASE_DELAY * (2 ** max(attempt, 0)),
        PROVIDER_RETRY_MAX_DELAY,
    )

# A provider failure ends the turn after this many attempts even when each
# attempt looked retryable. Without a bound a rate-limited or flapping
# provider spins the player forever (hosted review 2026-09-01, finding 1).
PROVIDER_MAX_FAILURES = 5


def provider_failure_policy(classification, failures, notice_shown,
                            max_failures=PROVIDER_MAX_FAILURES):
    """Decide what the turn loop does after provider failure number `failures`.

    Returns a dict:
      stop           - True when the turn must end now (non-retryable, or cap)
      notice         - retry notice to show the player once, else None
      delay          - seconds to back off before the next attempt (0 on stop
                       and for unclassified errors, which retry immediately)
      player_message - text for the player if the turn ends, or None for
                       unclassified errors (caller uses its generic text)
    """
    stop = (not classification["retryable"]) or failures >= max_failures
    notice = None
    if not stop and not notice_shown:
        notice = classification["retry_notice"]
    delay = 0.0
    if not stop and classification["category"] != "unclassified":
        delay = provider_retry_delay(failures - 1)
    return {
        "stop": stop,
        "notice": notice,
        "delay": delay,
        "player_message": classification["player_message"],
    }
