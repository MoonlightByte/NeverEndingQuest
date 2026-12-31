"""Multi-model capture and fanout wrapper.

Primary call runs synchronously and returns immediately.
All other variants fire in background threads via ThreadPoolExecutor.
"""
import atexit
import copy
import hashlib
import inspect
import email.utils
import json
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import model_config
from utils.capture.file_writer import CaptureFileWriter
from utils.capture.openai_caller import call_openai_variant
from utils.capture.gemini_caller import call_gemini_variant
from utils.transient_filesystem import raise_if_save_stopped

# Shared thread pool - initialized once
_executor = ThreadPoolExecutor(max_workers=8)

# HIGH-14 (#127): drain in-flight capture variant calls on process exit so they
# cannot be abandoned mid-write (pairs with the atomic writer to prevent corrupt
# capture JSON). wait=True lets background OpenAI/Gemini calls finish.
atexit.register(_executor.shutdown, wait=True)

_writer = None
_config = None
_config_lock = threading.Lock()
_error_logger = None
_init_lock = threading.Lock()
_source_revision = None
_repo_root = Path(__file__).resolve().parents[2]
_SOURCE_FINGERPRINT_VERSION = b"neq-runtime-inputs/v1\0"
_RUNTIME_PYTHON_ROOTS = ("core", "utils", "updates", "web")


def _capture_dir():
    value = os.environ.get("NEQ_MODEL_CAPTURE_DIR", "").strip()
    return os.path.abspath(value) if value else str(_repo_root / "model_captures")


def _capture_config_path():
    value = os.environ.get("NEQ_MODEL_CAPTURE_CONFIG", "").strip()
    return os.path.abspath(value) if value else os.path.join(
        _capture_dir(), "capture_config.json"
    )


def _capture_enabled():
    override = os.environ.get("NEQ_MULTI_MODEL_CAPTURE", "").strip().lower()
    if override:
        return override in {"1", "true", "yes", "on"}
    return bool(getattr(model_config, "MULTI_MODEL_CAPTURE", False))


def _evaluation_primary_override(task_id, provider, attempt):
    """Return an explicit incumbent profile only in opted-in evaluation runs."""
    mode = os.environ.get("NEQ_MODEL_EVAL_PRIMARY", "").strip().lower()
    if mode != "incumbent" or provider != "openai" or not _capture_enabled():
        return None
    entries = (_load_config().get("primary_overrides") or {}).get(task_id)
    if not isinstance(entries, list) or not entries:
        raise RuntimeError("Missing incumbent evaluation profile for %s" % task_id)
    index = min(max(int(attempt), 0), len(entries) - 1)
    entry = entries[index]
    if not isinstance(entry, dict) or not isinstance(entry.get("model"), str):
        raise RuntimeError("Invalid incumbent evaluation profile for %s" % task_id)
    allowed = {"model", "reasoning_effort", "thinking_level"}
    unknown = set(entry) - allowed - {"provider", "use_caller_temp", "label"}
    if unknown:
        raise RuntimeError(
            "Unsupported incumbent evaluation options for %s: %s"
            % (task_id, sorted(unknown))
        )
    return {name: copy.deepcopy(entry[name]) for name in allowed if name in entry}


def _runtime_source_paths():
    """Return the finite, sorted runtime-input set without consulting Git."""
    paths = {
        path
        for path in _repo_root.glob("*.py")
        if path.is_file() and path.name != "config.py"
    }
    for root_name in _RUNTIME_PYTHON_ROOTS:
        root = _repo_root / root_name
        if root.is_dir():
            paths.update(path for path in root.rglob("*.py") if path.is_file())
    for root_name in ("prompts", "schemas"):
        root = _repo_root / root_name
        if root.is_dir():
            paths.update(path for path in root.rglob("*") if path.is_file())
    return tuple(sorted(paths, key=lambda path: path.relative_to(_repo_root).as_posix()))


def _compute_source_revision():
    digest = hashlib.sha256()
    digest.update(_SOURCE_FINGERPRINT_VERSION)
    paths = _runtime_source_paths()
    for path in paths:
        relative = path.relative_to(_repo_root).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return "runtime-v1-%s-%d" % (digest.hexdigest(), len(paths))


def _get_source_revision():
    """Return a stable fingerprint of model-affecting runtime inputs.

    Audit prose, ignored captures, and test harness edits must not invalidate a
    production request captured from unchanged runtime code.  Conversely, an
    uncommitted prompt/schema/runtime edit must change the fingerprint even when
    HEAD has not moved.
    """
    global _source_revision
    if _source_revision is None:
        with _init_lock:
            if _source_revision is None:
                try:
                    _source_revision = _compute_source_revision()
                except Exception:
                    _source_revision = "unknown"
    return _source_revision


# Prime provenance synchronously during normal module import, before any
# provider/capture worker can ask for it. A failed scan is diagnostic-only.
_get_source_revision()


def _get_error_logger():
    global _error_logger
    if _error_logger is None:
        with _init_lock:
            if _error_logger is None:
                os.makedirs(_capture_dir(), exist_ok=True)
                _error_logger = logging.getLogger("capture_errors")
                if not _error_logger.handlers:
                    handler = logging.FileHandler(
                        os.path.join(_capture_dir(), "errors.log")
                    )
                    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
                    _error_logger.addHandler(handler)
                    _error_logger.setLevel(logging.ERROR)
    return _error_logger


def _get_writer():
    global _writer
    if _writer is None:
        # Taken before _init_lock, which _get_error_logger takes too (#1621).
        error_logger = _get_error_logger()
        with _init_lock:
            if _writer is None:
                _writer = CaptureFileWriter(_capture_dir(), error_logger=error_logger)
    return _writer


def _load_config():
    global _config
    with _config_lock:
        if _config is not None:
            return _config
        config_path = _capture_config_path()
        if os.path.exists(config_path):
            with open(config_path, 'r') as f:
                _config = json.load(f)
        else:
            _config = {"capture_enabled": False, "full_tier_variants": [], "mini_tier_variants": []}
        return _config


def reload_config():
    """Invalidate the cached capture config so the next _load_config() re-reads disk.

    MED-14 (#127): _config is cached for the life of the process for hot-path speed
    (capture runs on every API call). The web-UI settings handler (and tests) call
    this to apply a capture on/off change without a restart.
    """
    global _config
    with _config_lock:
        _config = None


def _determine_tier(model_string):
    """Determine if a model string is full or mini tier."""
    mini_models = {
        model_config.DM_MINI_MODEL,
        model_config.DM_SUMMARIZATION_MODEL,
        model_config.NARRATIVE_COMPRESSION_MODEL,
        model_config.COMBAT_DIALOGUE_SUMMARY_MODEL,
        model_config.ADVENTURE_SUMMARY_MODEL,
        model_config.PLOT_UPDATE_MODEL,
        model_config.NPC_INFO_UPDATE_MODEL,
        model_config.ENCOUNTER_UPDATE_MODEL,
        model_config.TRANSITION_VALIDATOR_MODEL,
    }
    if model_string in mini_models or "mini" in model_string.lower():
        return "mini"
    return "full"


def _runtime_uses_temperature(provider, model, kwargs):
    if provider == "gemini":
        return False
    if provider != "openai":
        return True

    model_lower = str(model or "").lower()
    reasoning = str(kwargs.get("reasoning_effort", "")).lower()
    if "5-mini" in model_lower:
        return False
    if "5.4-mini" in model_lower:
        return not reasoning or reasoning == "none"
    return not reasoning or reasoning == "none"


def _variant_matches_primary(variant, provider, model, primary_kwargs):
    """True when a capture variant would duplicate the selected request."""
    if variant.get("provider") != provider or variant.get("model") != model:
        return False
    for key in ("reasoning_effort", "thinking_level"):
        if variant.get(key) != primary_kwargs.get(key):
            return False

    primary_temperature = (
        primary_kwargs.get("temperature")
        if _runtime_uses_temperature(provider, model, primary_kwargs)
        else None
    )
    variant_temperature = (
        primary_kwargs.get("temperature")
        if variant.get("use_caller_temp")
        else None
    )
    if variant_temperature != primary_temperature:
        return False

    if provider == "gemini":
        if variant.get("response_schema") != primary_kwargs.get("response_schema"):
            return False
    return True


def _calculate_cost(model_name, token_usage, cfg):
    """Calculate USD cost based on model pricing and token usage.

    Args:
        model_name: The model identifier (e.g., "gpt-5.2", "gemini-3-flash-preview")
        token_usage: dict with prompt_tokens and completion_tokens
        cfg: loaded config with model_pricing section

    Returns:
        float: cost in USD, or None if pricing not available
    """
    pricing = cfg.get("model_pricing", {}).get(model_name)
    if not pricing or not token_usage:
        return None

    prompt_tokens = token_usage.get("prompt_tokens", 0)
    cached_tokens = min(prompt_tokens, token_usage.get("cached_tokens", 0) or 0)
    input_cost = ((prompt_tokens - cached_tokens) / 1_000_000) * pricing.get("input", 0)
    input_cost += (cached_tokens / 1_000_000) * pricing.get(
        "cached_input", pricing.get("input", 0)
    )
    output_cost = (token_usage.get("completion_tokens", 0) / 1_000_000) * pricing.get("output", 0)
    return round(input_cost + output_cost, 6)


def _track_module_primary(response, task_id, provider, requested_model):
    """Account for a selected module-build response independently of capture."""
    try:
        from utils.openai_usage_tracker import track_module_build_response

        track_module_build_response(
            response,
            task_id=task_id,
            provider=provider,
            model=getattr(response, "model", None) or requested_model,
        )
    except Exception:
        # Usage telemetry must never break gameplay or provider routing.
        pass


def _variant_provider_configured(variant):
    """True when the variant's provider can be called: OpenAI (the primary provider's own credentials), or
    Gemini with a key available to its client (#1308). Any other provider is never fired."""
    provider = variant.get("provider")
    if provider == "openai":
        return True
    if provider == "gemini":
        from utils.capture.gemini_caller import gemini_configured
        return gemini_configured()
    return False


def _fire_background_variant(variant, task_id, messages, invocation_id,
                              caller_temperature, caller_kwargs):
    """Execute one variant call and write result. Runs in thread pool."""
    caller_kwargs = {**(caller_kwargs or {}), "task_id": task_id}
    label = variant["label"]
    model_name = variant.get("model", "unknown")
    writer = _get_writer()
    cfg = _load_config()
    try:
        if variant["provider"] == "openai":
            content, latency_s, token_usage = call_openai_variant(
                variant, messages, caller_temperature, caller_kwargs
            )
        else:
            content, latency_s, token_usage = call_gemini_variant(
                variant, messages, caller_temperature, caller_kwargs
            )
        cost_usd = _calculate_cost(model_name, token_usage, cfg)
        writer.merge_background_output(
            task_id, invocation_id, label, content, latency_s,
            token_usage=token_usage, cost_usd=cost_usd
        )
    except Exception as e:
        error_str = f"{type(e).__name__}: {e}"
        writer.merge_background_error(task_id, invocation_id, label, error_str)
        try:
            _get_error_logger().error(f"[{task_id}][{label}] {error_str}")
        except Exception:
            pass


def _resolve_effective_callsite_kwargs(task_id, provider, kwargs, attempt=0):
    """Return detached runtime kwargs with only the model profile replaced.

    Prompts are a separate argument to ``capture_and_fanout``.  Response schemas,
    formats, temperatures, and other callsite-owned request policy remain exactly
    as the production caller assembled them.
    """
    effective = copy.deepcopy(kwargs)
    from model_registry import CALLSITE_BINDINGS

    if task_id not in CALLSITE_BINDINGS:
        return effective
    # A blind second verdict and the question beside a review use the validator's model settings.
    profile_task_id = "T065" if task_id in ("T133", "T135") else task_id
    selected = _evaluation_primary_override(profile_task_id, provider, attempt)
    if selected is None:
        selected = model_config.resolve_callsite_config(task_id, provider, attempt)
    effective["model"] = selected["model"]
    for option in ("reasoning_effort", "thinking_level"):
        effective.pop(option, None)
        if option in selected:
            effective[option] = copy.deepcopy(selected[option])
    for option in ("max_tokens", "max_completion_tokens"):
        if option in selected:
            effective[option] = copy.deepcopy(selected[option])
    # Per-callsite output ceiling, OpenAI only: a streamed answer past it is
    # abandoned and the identical request reissued (core/ai/api_client).
    effective.pop("_output_ceiling_chars", None)
    if provider == "openai":
        from model_registry import openai_output_ceiling

        ceiling = openai_output_ceiling(profile_task_id)
        if ceiling:
            effective["_output_ceiling_chars"] = ceiling
    return effective


# #1963: an in-process call on an OpenAI-SDK provider turns the library's own
# hidden resends off and the game makes them, counted, logged and stoppable.
# Only the failures the library itself resends are eligible, in its order
# (openai _base_client._should_retry). A Retry-After above the cap means no
# resend at all; #1981 lowered the cap to 60 s, and #1981 S3 (e) to 5 s (the
# owner, plan-fail-fast.md Q7). It is shared with the live child
# (live_provider_call.RETRY_AFTER_CAP).
# #1289: Claude's adapter makes no hidden resends either; the game makes them.
_ROUTE_P_REISSUE_PROVIDERS = frozenset({"openai", "legacy", "lmstudio", "claude"})
_ROUTE_P_POLL_SECONDS = 0.25
# #1981 S3 O1 (the owner, 2026-12-11): a per-try wall on the in-process
# route, as the live route has. A try still streaming at its wall is closed
# and ends the call through the route's failure path, never reissued: the
# live route's standing ruling for its wall and the owner's P-b1 (no second
# billed long try). 120 s is the live route's number, for the calls a turn
# makes in process; adventure building gets 180 s (T026 has a whole call of
# 146.9 s on record). A silent try still ends on the SDK's read timeout and
# is reissued, as before.
_ROUTE_P_TURN_WALL_SECONDS = 120.0
_ROUTE_P_BUILD_WALL_SECONDS = 180.0


def _route_p_retry_after(headers):
    """Retry-After in seconds as the openai SDK parses it, or None."""
    from utils.capture.live_provider_call import RETRY_AFTER_CAP

    if headers is None:
        return None
    for header, divisor in (("retry-after-ms", 1000.0), ("retry-after", 1.0)):
        value = headers.get(header)
        if value is None:
            continue
        try:
            delay = float(value)
        except ValueError:
            continue
        if delay == math.inf and value.strip().lower() not in (
            "inf", "+inf", "infinity", "+infinity",
        ):
            return RETRY_AFTER_CAP + 1
        return delay / divisor
    try:
        parsed = email.utils.parsedate_tz(headers.get("retry-after"))
        if parsed is None:
            return None
        return float(email.utils.mktime_tz(parsed) - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def _route_p_stream_ended(original):
    """#1981 S3: True for the game's typed stream_ended failure (no terminal
    event on Responses, no finish_reason on Chat). Typed code only."""
    from core.ai.api_client import STREAM_ENDED_CODE, ResponsesStreamFailed

    code = getattr(original, "code", None)
    return (
        isinstance(original, ResponsesStreamFailed)
        and isinstance(code, str) and code.lower() == STREAM_ENDED_CODE
    )


def _route_p_claude_transport(original):
    """#1289: a transport failure on the Claude adapter's httpx client (the
    connect, read, write and pool timeouts and network errors), which the game
    resends as it resends an openai APIConnectionError. Typed class only."""
    import httpx

    return isinstance(original, httpx.TransportError)


def _route_p_broken_off(original):
    """#1981 S3: a stream_ended failure after at least one event or chunk: a
    generation was started and broke off, so the try is possibly billed, as
    the live route counts it once the provider acknowledged. A 200 with no
    event at all stays uncounted."""
    return _route_p_stream_ended(original) and bool(getattr(original, "streamed", False))


def _route_p_reissue_delay(exc, reissue):
    """Seconds to wait before reissue number ``reissue``, or None when the
    library would not have resent this failure. Typed fields only."""
    import openai

    from utils.capture.live_provider_call import (
        RETRY_AFTER_CAP,
        _delay_for_error,
        _primitive_error,
    )
    from utils.provider_errors import QUOTA_ERROR_CODES

    original = getattr(exc, "original_error", None)
    retry_after = None
    # #1289: Claude's HTTP error answer is read as an APIStatusError is, and a
    # transport failure on its httpx client as an APIConnectionError is.
    from core.ai.claude_client import ClaudeStatusError

    if isinstance(original, (openai.APIStatusError, ClaudeStatusError)):
        headers = getattr(getattr(original, "response", None), "headers", None)
        retry_after = _route_p_retry_after(headers)
        if (retry_after is not None and math.isfinite(retry_after)
                and retry_after > RETRY_AFTER_CAP):
            return None
        envelope = _primitive_error(exc, {})
        code = envelope.get("error_code")
        if isinstance(code, str) and code.lower() in QUOTA_ERROR_CODES:
            # Not resent even when the server says x-should-retry: true (the
            # library would): no resend pays the bill (#1963, R18c).
            return None
        from utils.provider_errors import gateway_play_refusal, gateway_request_too_large

        if gateway_request_too_large(exc):
            return None
        if gateway_play_refusal(original) is not None:
            # #2072: the host's play-allowance backstop is never resent,
            # whatever x-should-retry says.
            return None
        should_retry = headers.get("x-should-retry") if headers is not None else None
        if should_retry == "false":
            return None
        if should_retry != "true" and envelope.get("disposition") != "retryable_http":
            return None
    elif (not isinstance(original, openai.APIConnectionError)
          and not _route_p_claude_transport(original)
          and not _route_p_stream_ended(original)):
        # #1981 S3: a stream that ended with no terminal event (or no
        # finish_reason) is a silence and is reissued as a broken connection is.
        return None
    if (retry_after is not None and math.isfinite(retry_after)
            and 0 < retry_after <= RETRY_AFTER_CAP):
        return retry_after
    return _delay_for_error({"retry_after": None}, reissue)


def _route_p_try_wall(primary_fn, provider, kwargs):
    """#1981 S3 O1: this call's per-try wall in seconds, or None. Only where
    the game owns the reissue (no caller-owned timeout) and only for the
    providers the live route's wall covers (OpenAI, legacy): Gemini's
    deadline is already total time, and Local is S7's."""
    from core.ai import api_client
    from utils.capture import live_provider_call as live
    from utils.openai_usage_tracker import get_module_build_usage_context

    if (
        primary_fn is not api_client.create_completion
        or kwargs.get("timeout") is not None
        or provider not in live._TRY_WALL_PROVIDERS
    ):
        return None
    if get_module_build_usage_context() is not None:
        return _ROUTE_P_BUILD_WALL_SECONDS
    return _ROUTE_P_TURN_WALL_SECONDS


def _route_p_wait(seconds, explicit_scope=None):
    """Wait before a reissue, checking the caller's authority and save stops."""
    from utils.capture.live_provider_call import (
        _check_live_authority,
        get_module_build_wait_scope,
    )

    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        raise_if_save_stopped()
        _check_live_authority(get_module_build_wait_scope(explicit_scope))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(_ROUTE_P_POLL_SECONDS, remaining))


def _route_p_stop_check(explicit_scope=None):
    """#1981 S3: the in-process stream's stop check: True once the caller's
    authority is superseded (Reset, Load) or the save stopped, the same two
    stops _route_p_wait honours. Gap row D3: without it, the answer was read
    to its end after a Reset."""
    from utils.capture.live_provider_call import (
        LiveProviderSuperseded,
        _check_live_authority,
        get_module_build_wait_scope,
    )
    from utils.transient_filesystem import ReadOnlySaveStop

    def stopped():
        try:
            raise_if_save_stopped()
            _check_live_authority(get_module_build_wait_scope(explicit_scope))
        except (LiveProviderSuperseded, ReadOnlySaveStop):
            return True
        return False

    return stopped


def _route_p_quiet_category(exc):
    """#2046: "content_declined" / "not_answered" for a Route P failure, else None."""
    try:
        from utils.provider_errors import quiet_retry_category

        return quiet_retry_category(exc)
    except Exception:
        return None


def _route_p_claim_quiet_retry(task_id):
    """#2046: may this Route P call make its one quiet retry? T067/T065 in a
    player turn share the turn's one; inside an in-game build the retry claims
    one generation on the build's scope like the call's own claim (#2011), and
    a refused claim sends nothing. Route P sends outside a build claim no turn
    generation today, and neither does this retry."""
    from utils.capture import live_provider_call as live

    scope = live.get_live_provider_scope()
    if not live._claim_quiet_retry(scope, task_id):
        return False
    if isinstance(scope, live.BuildProviderScope):
        return bool(scope.claim_provider_generation())
    return True


def _route_p_error_code(exc):
    """#2164: a Route P failure's typed provider code (the code field, never
    the message text), or None."""
    from utils.capture import live_provider_call as live

    try:
        return live._structured_error_code(exc, getattr(exc, "original_error", None))
    except Exception:
        return None


def _route_p_claim_build_generation():
    """#2164: the second quiet retry claims no turn retry; inside an in-game
    build it claims one generation on the build's scope (#2011), as any send
    there does. Outside a build it claims nothing, as Route P sends today."""
    from utils.capture import live_provider_call as live

    scope = live.get_live_provider_scope()
    if isinstance(scope, live.BuildProviderScope):
        return bool(scope.claim_provider_generation())
    return True


def _route_p_child_end(seq, model, provider, response, billed_error, empty):
    """#2036: a helper process's attempt ``seq`` ends: done (a call), possibly
    billed (an empty answer, or a billed-class error, as for a scoped call),
    or failed (any other error: nothing counted). Never raises."""
    try:
        from utils import session_spend
        from utils.capture.live_provider_call import _spend_provider

        kind = _spend_provider(provider)
        if empty:
            session_spend.child_end(seq, "possibly_billed", model, kind)
        elif billed_error is not None:
            from utils.openai_client import _possibly_billed

            original = getattr(billed_error, "original_error", None) or billed_error
            phase = "possibly_billed" if (
                _possibly_billed(original) or _route_p_quiet_category(billed_error)
                or _route_p_broken_off(original)
            ) else "failed"
            session_spend.child_end(seq, phase, model, kind)
        else:
            session_spend.child_end(seq, "done", model, kind, _route_p_spend_usage(response))
    except Exception:
        pass


def _fire_primary_with_retry(primary_fn, messages, kwargs, task_id,
                             max_attempts=3, base_delay=0.6, spend_scope=None):
    """Fire the primary provider call, retrying transient empty responses and,
    on an OpenAI-SDK provider, the failures the SDK itself would resend.

    A provider occasionally returns a response with no text content
    (finish_reason=stop, empty/whitespace content) -- a transient glitch that
    succeeds on retry. Retrying HERE (the shared production boundary) keeps
    create_completion() a thin router (wrapper-scope rule) while making every
    registered callsite resilient. An exhausted empty budget re-raises the
    original ProviderEmptyResponse unchanged.

    #1963: for openai, legacy and lmstudio, with no caller-owned timeout, the
    SDK's hidden resends are off and the game makes at most two of its own,
    counted, logged, waiting as the live child does, and checking Load, Reset
    and a save stop before each. Any other error propagates immediately.
    """
    from core.ai import api_client
    from core.ai.api_client import ProviderCallError, ProviderEmptyResponse
    from utils.capture import live_provider_call as live
    from utils.openai_usage_tracker import build_connection_state
    from utils.provider_errors import BuildConnectionStopped

    provider = kwargs.get("_request_provider")
    # #1981 PR C: in a build that already gave up on a connection class, no
    # call is made at all, whatever the caller's fallback does next.
    build_state = build_connection_state()
    if build_state is not None and build_state.stopped_class is not None:
        raise BuildConnectionStopped(build_state.stopped_class, build_state.provider)
    # #2011: an in-game build's call claims once on the build's scope, here,
    # before any request; its empty-response retries and reissues do not.
    live.claim_build_generation()
    try:
        return _fire_primary_attempts(
            primary_fn, messages, kwargs, task_id, max_attempts, base_delay,
            provider, build_state, explicit_scope=spend_scope,
        )
    except BaseException as exc:
        if build_state is not None:
            from utils.provider_errors import connection_class

            # A give-up after the game's reissue, or an account class, stops
            # the build; a transient failure without the reissue counts.
            # #1981 S3 O1 (Orchestration, 2026-12-12): a wall cut is a request
            # that was sent and got no whole answer in time, and it is not
            # sent again: it stops the build as a no-answer give-up does, so
            # the build ends on the provider's not-responding notice. (Every
            # provider the wall covers has the reissue, so it stops at once.)
            build_state.record_failure(
                "no_answer" if api_client.is_wall_cut(exc) else connection_class(exc), provider,
                reissued=_route_p_reissue_on(primary_fn, provider, kwargs),
            )
        raise


def _raise_if_build_stopped():
    """#1993: raise BuildConnectionStopped when this build already stopped;
    #2011: BuildCeilingReached when its scope ended at its bound; #2014:
    LiveProviderSuperseded when an in-game build's turn was superseded."""
    from utils.capture.live_provider_call import (
        raise_if_build_ceiling,
        raise_if_build_superseded,
    )
    from utils.openai_usage_tracker import build_connection_state
    from utils.provider_errors import BuildConnectionStopped

    build_state = build_connection_state()
    if build_state is not None and build_state.stopped_class is not None:
        raise BuildConnectionStopped(build_state.stopped_class, build_state.provider)
    raise_if_build_ceiling()
    raise_if_build_superseded()


def is_build_stop(exc):
    """#2012: True when ``exc`` is the build's own stop, never a model or
    provider failure to retry or fall back on: the call limit (#2011), a
    connection give-up (#1993), a read-only save stop (#654), and a Load,
    Reset or Quit of an in-game build's turn (#2014). The last counts only
    inside an in-game build (its BuildProviderScope); under a toolkit,
    headless or standalone build it stays an ordinary failure."""
    from utils.capture.live_provider_call import (
        BuildProviderScope,
        LiveProviderSuperseded,
        get_live_provider_scope,
    )
    from utils.provider_errors import BuildCeilingReached, BuildConnectionStopped
    from utils.transient_filesystem import ReadOnlySaveStop

    if isinstance(exc, (BuildCeilingReached, BuildConnectionStopped, ReadOnlySaveStop)):
        return True
    return isinstance(exc, LiveProviderSuperseded) and isinstance(
        get_live_provider_scope(), BuildProviderScope
    )


_MODULE_BUILD_LOCAL_LIMITS = {"turn_call_ceiling", "reissue_limit", "repeated_failure"}


def is_module_build_stop(error):
    """Recognize the creator's own stops before provider failure handling."""
    from concurrent.futures import CancelledError

    from core.ai.api_client import ProviderCallError
    from core.ai.module_creation_contract import ModuleCreationCancelledError
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import (
        LiveProviderCompletedError,
        LiveProviderSuperseded,
        LiveProviderUnavailable,
    )
    from utils.provider_errors import gateway_play_refusal

    cause = error.original_error if isinstance(error, ProviderCallError) else error
    return (
        isinstance(cause, (CancelledError, ModuleCreationCancelledError,
                           LiveProviderSuperseded, InvocationSupersededError))
        or is_build_stop(cause)
        or (isinstance(cause, (LiveProviderCompletedError, LiveProviderUnavailable))
            and cause.envelope.get("error_class") in _MODULE_BUILD_LOCAL_LIMITS)
        # The gateway allowance is an upstream HTTP contract. Raw Python
        # control signals keep their existing handling at each call site.
        or (isinstance(error, Exception) and gateway_play_refusal(error) is not None)
    )


_ACCOUNT_CLASSES = frozenset({"bad_key", "out_of_quota"})


def _record_live_give_up(exc, live_policy, scope, provider):
    """#1993: a live (Route L) call failed inside a build.

    A required call, or an advisory call that must complete, ran the live
    child's billed reissues, so its class stops the build. A plain advisory
    call is one attempt for a fail-closed extra (T104, T123): only an account
    class stops the build; a transient one does not count (Q1993-1 = A).
    """
    from utils.openai_usage_tracker import build_connection_state
    from utils.provider_errors import connection_class

    build_state = build_connection_state()
    if build_state is None:
        return
    cls = connection_class(exc)
    if not cls:
        return
    from utils.capture.live_provider_call import (
        AdvisoryProviderScope,
        get_live_provider_scope,
    )

    scope = scope if scope is not None else get_live_provider_scope()
    completion_required = bool(
        isinstance(scope, AdvisoryProviderScope) and scope.completion_required
    )
    if live_policy == "advisory" and not completion_required:
        if cls in _ACCOUNT_CLASSES:
            build_state.record_failure(cls, provider, reissued=False)
        return
    build_state.record_failure(cls, provider, reissued=True)


def _route_p_reissue_on(primary_fn, provider, kwargs):
    """True when this call gets the game's counted reissue (#1963)."""
    from core.ai import api_client

    return (
        primary_fn is api_client.create_completion
        and provider in _ROUTE_P_REISSUE_PROVIDERS
        and kwargs.get("timeout") is None
    )


def _build_retry_notice(build_state, exc, provider, attempt, max_attempts):
    """#1981 PR C: a Route P retry inside a build: a progress event at the
    same stage and percentage with the retry sentence and a typed notice,
    and the same sentence once per class per build as a system card."""
    from utils.provider_errors import connection_class, connection_retry_line

    cls = connection_class(exc)
    line = connection_retry_line(cls, provider) if cls else None
    if line is None:
        return
    hook = build_state.progress_notice
    if hook is not None:
        try:
            hook(line, {"class": cls, "attempt": attempt, "max": max_attempts})
        except Exception:
            pass
    with build_state.lock:
        first = cls not in build_state.notices_shown
        build_state.notices_shown.add(cls)
    # #1995 F3: the card belongs to the player's game; a toolkit build shows
    # the sentence only through its own progress hook.
    if first and build_state.in_game:
        try:
            from utils.player_notice import show_player_notice

            show_player_notice(line)
        except Exception:
            pass


def _route_p_spend_usage(response):
    """#2033: a Route P response's usage as the typed dict the session cost
    line takes, read as Route L reads it (_primitive_usage); None when the
    response carried none, or no prompt and no completion count (unpriced:
    live_provider_call._spend_usage, the rule both routes share). Never raises."""
    try:
        if getattr(response, "usage", None) is None:
            return None
        from utils.capture.live_provider_call import _primitive_usage, _spend_usage

        return _spend_usage(_primitive_usage(response))
    except Exception:
        return None


def _route_p_child_sent(scope, model, provider):
    """#2036: the seq of this attempt's ``sent`` line in a helper process with
    a spend sink and no live scope; None anywhere else. Never raises."""
    if scope is not None:
        return None
    try:
        from utils import session_spend

        if not session_spend.child_sink_set():
            return None
        from utils.capture.live_provider_call import _spend_provider

        return session_spend.child_sent(model, _spend_provider(provider))
    except Exception:
        return None


def _route_p_record_spend(scope, model, provider, response=None, billed_error=None, empty=False,
                          child_seq=None):
    """#2033: count one Route P generation (or one possibly billed failure:
    a billed-class error, or an empty answer, which Route L also counts as a
    possibly billed failure and not as a call) made under a live scope: a build's (or its announcement's) as the build's,
    any other as its turn's, keyed as Route L keys it. Outside any live scope
    (the toolkit, startup): nothing, as before; in a fight's helper process
    (#2036: ``child_seq`` from its sink) the attempt's end line. Never raises."""
    if scope is None:
        if child_seq is not None:
            _route_p_child_end(child_seq, model, provider, response, billed_error, empty)
        return
    try:
        from utils.capture.live_provider_call import _spend_is_build, _spend_provider
        from utils.session_spend import record_generation, record_possibly_billed

        build = _spend_is_build(scope)
        turn_key = getattr(scope, "operation_id", None)
        if empty:
            record_possibly_billed(turn_key=turn_key, build=build)
            return
        if billed_error is not None:
            from utils.openai_client import _possibly_billed

            original = getattr(billed_error, "original_error", None) or billed_error
            # #2046: a declined or unanswered generation is possibly billed too.
            # #1981 S3: so is a stream that broke off after it started.
            if (_possibly_billed(original) or _route_p_quiet_category(billed_error)
                    or _route_p_broken_off(original)):
                record_possibly_billed(turn_key=turn_key, build=build)
            return
        record_generation(
            model,
            _route_p_spend_usage(response),
            provider=_spend_provider(provider),
            turn_key=turn_key,
            build=build,
        )
    except Exception:
        pass


def _route_p_log_error_fields(exc, task_id):
    """#2046: the failed call's typed fields, in the game's log files only,
    with the same field set and disposition rule as the live child. Never the
    message text; logging never changes what happens next."""
    try:
        from utils.capture import live_provider_call as live
        from utils.enhanced_logger import file_only
        from utils.provider_error_fields import error_fields, fields_line

        original = getattr(exc, "original_error", None)
        disposition = live._error_disposition(
            exc, original, live._http_status_of(original),
            live._structured_error_code(exc, original),
        )
        file_only(
            fields_line("inprocess", task_id, error_fields(exc, disposition)),
            category="ai_routing",
        )
    except Exception:
        pass


def _fire_primary_attempts(primary_fn, messages, kwargs, task_id, max_attempts,
                           base_delay, provider, build_state, explicit_scope=None):
    """_fire_primary_with_retry's attempts (#1963), unchanged."""
    from core.ai import api_client
    from core.ai.api_client import ProviderCallError, ProviderEmptyResponse
    from utils.capture import live_provider_call as live

    single_attempt = kwargs.get("_single_attempt", False)
    reissue_on = _route_p_reissue_on(primary_fn, provider, kwargs)
    if reissue_on:
        kwargs = dict(kwargs, _sdk_max_retries=0)
    # #1981: with no caller-owned timeout, the call gets its connection
    # class's deadline as a CLIENT option, never the request's ``timeout``
    # (that would mean the caller owns its retries and turn the reissue off).
    chars = live.prompt_chars(messages)
    base_url = live.local_base_url(kwargs) if provider == "lmstudio" else None
    if (
        primary_fn is api_client.create_completion
        and kwargs.get("timeout") is None
        and provider is not None
    ):
        deadline = live.class_deadline(
            provider, chars, base_url, kwargs.get("reasoning_effort"), model=kwargs.get("model")
        )
        if provider == "gemini":
            kwargs = dict(kwargs, _sdk_timeout=deadline)
        else:
            import httpx

            kwargs = dict(
                kwargs,
                _sdk_timeout=httpx.Timeout(deadline, connect=live._CONNECT_SECONDS),
            )
    if primary_fn is api_client.create_completion and "_stop_check" not in kwargs:
        # #1981 S3: a streamed answer stops being read once the caller is
        # superseded or the save stops (never sent to a provider).
        kwargs = dict(kwargs, _stop_check=_route_p_stop_check(explicit_scope))
    try_wall = _route_p_try_wall(primary_fn, provider, kwargs)
    attempt = 1
    reissues = 0
    # #2046: the one quiet retry, its own count (not an empty-answer attempt
    # and not a billed reissue).
    quiet_retried = False
    # #2164: the first quiet failure's typed code, and whether the second
    # quiet retry (invalid_prompt twice) was made.
    quiet_code = None
    second_quiet = False
    # #2033: the session cost line counts what this call spends under a live
    # scope (a turn's, a build's, the announcement's); read once, here.
    # #2036: a scope the caller named (_detached_scope: the welcome, the
    # announcement, an NPC advisory scope) is that call's owner, not whatever
    # turn is open globally.
    spend_scope = explicit_scope
    if spend_scope is None:
        spend_scope = live.get_live_provider_scope()
    spend_model = kwargs.get("model")
    while True:
        # #2021 J1b-2: a background build yields before each send (empty-
        # response retries and reissues included) and marks it in flight.
        build_attempt = live.begin_build_attempt()
        child_seq = None
        try:
            started = time.monotonic()
            # #2036: in a fight's helper process (no live scope, a sink set)
            # the attempt is written as sent before it goes out.
            child_seq = _route_p_child_sent(spend_scope, spend_model, provider)
            # #1981 S3 O1: each try's wall counts from that try's start.
            try_kwargs = (kwargs if try_wall is None
                          else dict(kwargs, _try_wall=(started + try_wall, try_wall)))
            try:
                response = primary_fn(messages=messages, **try_kwargs)
            finally:
                live.end_build_attempt(build_attempt)
            if base_url is not None and kwargs.get("timeout") is None:
                # No phase stream in process: the whole call's time is an upper
                # bound of the time to the first chunk, so the deadline errs long.
                live.record_local_answer(
                    base_url, time.monotonic() - started, chars, model=spend_model,
                    turn_key=getattr(spend_scope, "operation_id", None),
                )
            _route_p_record_spend(spend_scope, spend_model, provider, response=response,
                                  child_seq=child_seq)
            return response
        except ProviderEmptyResponse as exc:
            _route_p_log_error_fields(exc, task_id)
            # The provider answered with no usable text: possibly billed, as
            # Route L counts an empty generation (never a call; its usage is
            # not carried).
            _route_p_record_spend(spend_scope, spend_model, provider, empty=True,
                                  child_seq=child_seq)
            if single_attempt or attempt >= max_attempts:
                raise
            _get_error_logger().warning(
                "Transient empty provider response for %s (attempt %d/%d, "
                "finish_reason=%s); retrying.",
                task_id, attempt, max_attempts,
                getattr(exc, "finish_reason", "unknown"),
            )
            time.sleep(base_delay * attempt)
            attempt += 1
        except ProviderCallError as exc:
            if isinstance(getattr(exc, "original_error", None),
                          api_client.ProviderStreamAbandoned):
                # #1981 S3: stopped part-way by a Reset/Load or a save stop:
                # possibly billed, as an empty answer is (#1435), and never
                # reissued; the caller's own stop is raised.
                _route_p_record_spend(spend_scope, spend_model, provider, empty=True,
                                      child_seq=child_seq)
                _route_p_wait(0, explicit_scope)
                raise
            _route_p_log_error_fields(exc, task_id)
            _route_p_record_spend(spend_scope, spend_model, provider, billed_error=exc,
                                  child_seq=child_seq)
            if single_attempt:
                raise
            if isinstance(getattr(exc, "original_error", None), api_client.TryWallReached):
                # #1981 S3 O1 (Orchestration, 2026-12-12): a try cut by the
                # per-try wall ends the call: no reissue and no quiet retry,
                # as on the live route.
                from utils.enhanced_logger import file_only

                file_only(
                    "PROVIDER_TRY_WALL: %s streamed past its %.0f s wall; the call ends."
                    % (task_id, exc.original_error.wall_seconds),
                    category="provider_retry",
                )
                raise
            quiet_category = _route_p_quiet_category(exc)
            if quiet_category is not None:
                if quiet_retried:
                    code = _route_p_error_code(exc)
                    if second_quiet or not (
                        live._second_quiet_retry({"error_code": quiet_code}, {"error_code": code})
                    ):
                        raise
                    # #2164: invalid_prompt twice: one more quiet retry after
                    # a short silent pause. No new turn claim; inside a build
                    # it claims one generation on the build's scope, and a
                    # refused claim sends nothing.
                    second_quiet = True
                    from utils.provider_errors import SECOND_QUIET_RETRY_PAUSE_SECONDS

                    _route_p_wait(SECOND_QUIET_RETRY_PAUSE_SECONDS, explicit_scope)
                    if not _route_p_claim_build_generation():
                        raise
                    from utils.enhanced_logger import file_only

                    file_only(
                        "PROVIDER_QUIET_RETRY task=%s category=%s n=2 code=invalid_prompt"
                        % (task_id, quiet_category),
                        category="ai_routing",
                    )
                    continue
                if not _route_p_claim_quiet_retry(task_id):
                    raise
                quiet_retried = True
                quiet_code = _route_p_error_code(exc)
                from utils.enhanced_logger import file_only

                file_only(
                    "PROVIDER_QUIET_RETRY task=%s category=%s" % (task_id, quiet_category),
                    category="ai_routing",
                )
                continue
            if not reissue_on or reissues >= live._BILLED_REISSUE_LIMIT:
                raise
            delay = _route_p_reissue_delay(exc, reissues + 1)
            if delay is None:
                raise
            reissues += 1
            original = getattr(exc, "original_error", None)
            # The game's log files only: the capture error log keeps ERROR and
            # above, and a console record reaches a terminal player (#1981).
            from utils.enhanced_logger import file_only

            file_only(
                "PROVIDER_REISSUE: %s failed (%s, HTTP %s); reissue %d/%d "
                "in %.1f s." % (
                    task_id, type(original).__name__,
                    getattr(original, "status_code", None),
                    reissues, live._BILLED_REISSUE_LIMIT, delay,
                ),
                category="provider_retry",
            )
            if build_state is not None:
                _build_retry_notice(
                    build_state, exc, provider, reissues + 1,
                    1 + live._BILLED_REISSUE_LIMIT,
                )
            _route_p_wait(delay, explicit_scope)


def capture_and_fanout(task_id, primary_fn, messages, **kwargs):
    """Drop-in wrapper around client.chat.completions.create.

    Fires the primary gpt-4.1 call synchronously, returns immediately.
    Submits all other variants to background thread pool.

    Usage:
        # Before:
        response = client.chat.completions.create(model=..., messages=messages, temperature=0.7)

        # After:
        response = capture_and_fanout("T013", client.chat.completions.create,
                                      messages=messages, model=..., temperature=0.7)
    """
    # Issue #654: after a read-only save stop, no model call is made, whatever
    # a caller's except clauses do. A no-op while no stop is recorded.
    raise_if_save_stopped()
    # #1993: in a build that already gave up on a connection class, no call is
    # made by either route: no live child is started and no request is sent.
    # The check in _fire_primary_with_retry stays for its direct callers.
    _raise_if_build_stopped()
    from model_registry import CREATOR_MARK_TASK, CREATOR_MARK_PROVIDERS

    from utils.capture.review_restart import active, StopRestart
    if active() and (task_id not in ("T067", "T065") or not kwargs.get("_live_selected")
                     or _capture_enabled()):
        raise StopRestart()

    creator_check = task_id == CREATOR_MARK_TASK
    creator_deadline = kwargs.pop("_creator_deadline", None)
    live_selected = kwargs.pop("_live_selected", None)
    single_attempt = kwargs.pop("_single_attempt", False)
    # Detached execution context (issue #214): an off-thread caller (the
    # startup welcome) passes its own cancellable scope + status sink so its
    # provider work never binds the global player-turn scope or the global
    # input-locking status channel. Absent = byte-identical legacy behavior.
    detached_scope = kwargs.pop("_detached_scope", None)
    detached_status = kwargs.pop("_detached_status", None)
    # Parent-only lifecycle observation: never a model option or capture field.
    authority_check = kwargs.pop("_live_authority_check", None)
    # What the player waits for, when the task id alone cannot say (#1422 F2):
    # parent-only, never a model option or capture field.
    wait_purpose = kwargs.pop("_wait_purpose", None)
    if live_selected is None:
        from utils.capture.live_provider_call import live_provider_policy

        live_selected = live_provider_policy(task_id)
    if live_selected is True:
        live_policy = "required"
    elif live_selected in {"required", "advisory"}:
        live_policy = live_selected
    elif live_selected is False or live_selected is None:
        live_policy = None
    else:
        raise ValueError("_live_selected must be required, advisory, or false")
    if authority_check is not None and (not callable(authority_check) or not live_policy):
        raise ValueError("_live_authority_check requires callable live transport authority")

    # Keep the provider used for config selection attached to this request. A UI
    # provider switch while the request is in flight must not redirect it.
    request_provider = (
        kwargs.get("_request_provider") or model_config.get_provider()
    )

    # The capture boundary is also the one production boundary shared by every
    # registered T-ID. Resolve the canonical binding here so older callers that
    # still assemble compatibility constants cannot drift from evaluation or
    # capture selection. Only model-profile options are replaced; the callsite's
    # prompt, response_format/schema, temperature, and other overlays remain
    # exactly as assembled by its production caller.
    if creator_check and (live_policy != "advisory" or creator_deadline is None
                          or request_provider not in CREATOR_MARK_PROVIDERS):
        raise ValueError("Creator casting check requires an enabled bounded advisory adapter")
    callsite_attempt = kwargs.pop("_callsite_attempt", 0)
    kwargs = _resolve_effective_callsite_kwargs(
        task_id, request_provider, kwargs, callsite_attempt
    )

    if creator_check:
        # Permit only the transport's known options, even if a profile override
        # later supplies a token cap or an option that can change dispatch.
        kwargs = {key: value for key, value in kwargs.items() if key in {
            "model", "thinking_level", "reasoning_effort", "response_format", "response_schema",
        }}

    # Freeze the effective production inputs before the primary callable or its
    # caller can mutate shared message/config objects.
    capture_messages = copy.deepcopy(messages)

    capture_kwargs = copy.deepcopy(kwargs)
    capture_kwargs.pop("_usage_invocation_id", None)
    current_frame = inspect.currentframe()
    caller_frame = current_frame.f_back if current_frame is not None else None
    runtime_line = caller_frame.f_lineno if caller_frame is not None else 0
    runtime_file = caller_frame.f_code.co_filename if caller_frame is not None else ""
    del caller_frame
    del current_frame

    # Gated task_id injection: only inject when callable is create_completion
    # (unmigrated callsites using raw client.chat.completions.create would
    # reject unknown 'task_id' kwarg)
    from core.ai import api_client as _api_client
    usage_invocation_id = str(uuid4())
    if primary_fn is _api_client.create_completion:
        kwargs["_request_provider"] = request_provider
        kwargs["task_id"] = task_id
        kwargs["_usage_invocation_id"] = usage_invocation_id
        if single_attempt:
            kwargs["_single_attempt"] = True
    else:
        # Private router metadata must never leak into a raw SDK-compatible call.
        kwargs.pop("_request_provider", None)
        kwargs.pop("_usage_invocation_id", None)

    requested_model = capture_kwargs.get("model", "unknown")

    if live_policy:
        if primary_fn is not _api_client.create_completion:
            raise ValueError("live-selected calls require api_client.create_completion")
        from utils.capture.live_provider_call import (
            LiveProviderCompletedError,
            LiveProviderUnavailable,
            call_live_provider,
        )

        start = time.time()
        try:
            response = call_live_provider(
                task_id,
                messages,
                kwargs,
                policy=live_policy,
                scope=detached_scope,
                status_emit=detached_status,
                authority_check=authority_check,
                purpose=wait_purpose,
                **({"creator_deadline": creator_deadline} if creator_check else {}),
            )
        except (LiveProviderUnavailable, LiveProviderCompletedError) as exc:
            if not creator_check and not single_attempt:
                _record_live_give_up(exc, live_policy, detached_scope, request_provider)
            raise
        primary_latency = round(time.time() - start, 3)
        _track_module_primary(
            response, task_id, request_provider, requested_model
        )

    # Local/Custom is a production runtime, not a capture-test source. Usage is
    # still player-visible production accounting and must happen before this
    # capture-specific early return.
    elif request_provider == "lmstudio":
        response = _fire_primary_with_retry(primary_fn, messages, kwargs, task_id,
                                            spend_scope=detached_scope)
        _track_module_primary(
            response, task_id, request_provider, requested_model
        )
        return response

    else:
        # Always fire the legacy primary call synchronously.
        start = time.time()
        response = _fire_primary_with_retry(primary_fn, messages, kwargs, task_id,
                                            spend_scope=detached_scope)
        primary_latency = round(time.time() - start, 3)

        # Account before either capture-disabled return below. Diagnostic capture
        # settings must not control production usage totals.
        _track_module_primary(response, task_id, request_provider, requested_model)

    if creator_check:
        return response

    # Capture/fanout must describe the request that produced the response.
    # When the adapter reshaped it for a strict local template (#389) the
    # response carries the array actually sent.
    sent_messages = getattr(response, "sent_messages", None)
    if isinstance(sent_messages, list):
        capture_messages = copy.deepcopy(sent_messages)

    # If capture disabled, return immediately - zero overhead
    if active() or not _capture_enabled():
        return response

    # All capture logic is wrapped - errors never surface to the game
    try:
        cfg = _load_config()
        if not cfg.get("capture_enabled", False):
            return response

        # Gather call metadata
        timestamp = datetime.now(timezone.utc).isoformat()
        invocation_id = str(uuid4())
        model = requested_model
        tier = _determine_tier(model)
        caller_temperature = capture_kwargs.get("temperature")
        caller_kwargs = {k: v for k, v in capture_kwargs.items()
                         if k not in (
                             "model", "messages", "task_id", "retry_attempt",
                             "_request_provider", "_usage_invocation_id",
                         )}

        # Build input record
        input_data = {
            "messages": capture_messages,
            "provider": request_provider,
            "source_revision": _get_source_revision(),
            # Preserve the request assembled by the real callsite. Replay tools
            # replace only provider/model/effort and route it back through the
            # production adapter, so schemas and token ceilings cannot drift.
            "request_kwargs": caller_kwargs,
        }
        if caller_temperature is not None:
            input_data["temperature"] = caller_temperature
        if "reasoning_effort" in capture_kwargs:
            input_data["reasoning_effort"] = capture_kwargs["reasoning_effort"]
        if "thinking_level" in capture_kwargs:
            input_data["thinking_level"] = capture_kwargs["thinking_level"]
        if "response_format" in capture_kwargs:
            input_data["response_format"] = capture_kwargs["response_format"]
        if "response_schema" in capture_kwargs:
            input_data["response_schema"] = capture_kwargs["response_schema"]

        primary_content = response.choices[0].message.content
        primary_label = "selected|%s|%s" % (
            model,
            capture_kwargs.get("reasoning_effort", "n/a"),
        )

        # Extract token usage from primary response
        usage = getattr(response, 'usage', None)
        primary_token_usage = {
            "prompt_tokens": usage.prompt_tokens if usage else 0,
            "completion_tokens": usage.completion_tokens if usage else 0,
            "total_tokens": usage.total_tokens if usage else 0,
            "cached_tokens": getattr(
                getattr(usage, "prompt_tokens_details", None),
                "cached_tokens",
                0,
            ) or 0,
            "reasoning_tokens": getattr(
                getattr(usage, "completion_tokens_details", None),
                "reasoning_tokens",
                0,
            ) or 0,
        }
        primary_cost = _calculate_cost(model, primary_token_usage, cfg)

        # Get variants (check task_overrides first, then per-callsite configs)
        variants = [] if live_policy or single_attempt else cfg.get("task_overrides", {}).get(task_id)

        # An empty tier-variant list means shadows are off for that tier: no
        # per-callsite config re-enables them (#1308). task_overrides above
        # stays an explicit per-task opt-in.
        tier_variants = cfg.get(f"{tier}_tier_variants", [])
        if variants is None and not tier_variants:
            variants = []

        # Then try per-callsite config dicts from model_config.py
        if variants is None:
            from model_config import get_capture_variants_for_task
            variants = get_capture_variants_for_task(task_id)

        # Fall back to tier-based variants (backwards compatibility)
        if variants is None:
            variants = tier_variants

        # Get source location from registered metadata
        meta = _callsite_meta_for(task_id, runtime_file)
        writer = _get_writer()
        writer.write_primary(
            task_id=task_id,
            file_path=meta.get("file", "unknown"),
            line=runtime_line or meta.get("line", 0),
            tier=tier,
            input_data=input_data,
            label=primary_label,
            content=primary_content,
            latency_s=primary_latency,
            timestamp=timestamp,
            invocation_id=invocation_id,
            token_usage=primary_token_usage,
            cost_usd=primary_cost,
        )

        # Fire all non-baseline variants in background
        for variant in variants:
            # Skip disabled variants (enabled defaults to True if not specified)
            if not variant.get("enabled", True):
                continue
            # Never call a provider that is not configured (#1308).
            if not _variant_provider_configured(variant):
                continue
            # Skip an exact effective duplicate of the selected primary call.
            if _variant_matches_primary(
                variant, request_provider, model, capture_kwargs
            ):
                continue
            _executor.submit(
                _fire_background_variant,
                copy.deepcopy(variant),
                task_id,
                copy.deepcopy(capture_messages),
                invocation_id,
                caller_temperature,
                copy.deepcopy(caller_kwargs),
            )

    except Exception as e:
        try:
            _get_error_logger().error(f"[{task_id}] capture_and_fanout error: {type(e).__name__}: {e}")
        except Exception:
            pass

    return response


# Callsite metadata registry
_CALLSITE_META = {}
# Every registration per task_id, keyed by file: one task_id may have more than
# one live callsite (T078, issue #816), and the last import must not relabel the
# other's records.
_CALLSITE_FILES = {}
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _path_key(path):
    return os.path.normcase(path).replace("\\", "/")


def register_callsite(task_id, file_path, line):
    """Register file/line metadata for a task_id. Called at module import."""
    _CALLSITE_META[task_id] = {"file": file_path, "line": line}
    _CALLSITE_FILES.setdefault(task_id, {})[_path_key(file_path)] = _CALLSITE_META[task_id]


def _callsite_meta_for(task_id, runtime_file):
    """The registration of the file that made the call, else the last one."""
    if runtime_file:
        try:
            relative = os.path.relpath(runtime_file, _REPO_ROOT)
        except ValueError:  # another drive on Windows
            relative = None
        if relative is not None:
            meta = _CALLSITE_FILES.get(task_id, {}).get(_path_key(relative))
            if meta is not None:
                return meta
    return _CALLSITE_META.get(task_id, {})
