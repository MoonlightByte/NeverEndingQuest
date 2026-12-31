"""Private cancellable transport for the live pre-mutation turn seam.

This module owns no gameplay state.  It runs one already-frozen provider
request in one spawned child, returns one primitive response envelope, and
fully reaps that child before returning or reissuing.
"""

from __future__ import annotations  # Python 3.9 cannot evaluate "int | None"

import copy
import logging
import math
import os
import pickle
import random
import re
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import uuid4


_LOGGER = logging.getLogger(__name__)


_REQUIRED_TASK_IDS = frozenset(
    {
        "T012",  # Cross-module start pick, #1523 (required: retries and cards as other turn calls).
        "T015",
        "T016",
        "T021",
        "T035",
        "T038",
        "T039",
        "T040",
        "T041",
        "T042",
        "T043",
        "T044",
        "T049",
        "T065",
        "T067",
        "T078",
        "T079",
        "T082",
        "T092",
        "T093",
        "T096",
        "T097",
        "T114",
        "T121",
        "T124",
        "T126",
    }
)
_ADVISORY_TASK_IDS = frozenset(
    {
        "T013",
        "T018",
        "T019",
        "T020",
        "T027",
        "T033",  # Content check of an adventure at the start of the game only.
        "T034",  # Stat block for a peace in the player's turn, #2577.
        "T051",
        "T052",
        "T054",
        "T063",
        "T125",
        "T064",
        "T084",
        "T085",
        "T087",
        "T090",
        "T107",
        "T108",
        "T113",
        "T105",
        "T112",
        "T104",
        "T122",
        "T123",
        "T129",  # Creator casting check, D-MECH-73.
        "T130",  # Companion diary writer, #1403.
        "T132",  # Travel review narration, #2384.
        "T133",  # Blind travel verdict, #2384.
        "T134",  # What each quest of a new adventure asks for, #2577.
        "T135",  # Who comes along on a move, #2577.
    }
)
_LIVE_TASK_IDS = _REQUIRED_TASK_IDS | _ADVISORY_TASK_IDS
_HEARTBEAT_SECONDS = 10.0
# #1981 S3 (reviewer's note on #1523 r2): how often a wait looks for a stop
# (Load, Reset, a save stop). A stop can come from the turn's record, the
# game epoch, a build fence or an authority file, so the wait checks them
# all this often, as the in-process route's wait does (_ROUTE_P_POLL_SECONDS);
# its status line still refreshes every _HEARTBEAT_SECONDS.
_STOP_POLL_SECONDS = 0.25
_WATCHDOG_SECONDS = 600.0
# #2090: setup on OpenAI ends a try after this long without model progress
# (the parent's clock, which the silence notice counts down); the child's read
# timeout is the same, so the parent always ends it first.
_WIZARD_READ_INACTIVITY_SECONDS = 60.0
_WIZARD_BACKSTOP_SECONDS = 180.0
# #2090: setup on OpenAI says the provider is silent after this many seconds
# without data (seen at the 20 s heartbeat). Display only: no try ends on it.
_WIZARD_SILENCE_NOTICE_SECONDS = 15.0
_WIZARD_TASK_IDS = frozenset({"T092", "T093", "T124"})
# TCP connect bound per resolved address: the OpenAI SDK default, which the
# in-process path already uses. A bare float deadline is also the connect
# timeout for each resolved address, so an endpoint whose first addresses
# silently drop SYNs (a broken but routed IPv6 path in a VM) cost the OS SYN
# limit per address (about 134 s on Linux) and the wizard backstop fired
# every generation at "connecting" (#557). It fires only before any connection exists; the next
# address is tried, then the existing reissue loop (#193 B2-iii).
_CONNECT_SECONDS = 5.0
# #1981 (D-CONN-2): one deadline per connection class, read by both routes
# (this child and multi_model_capture's in-process calls). Streamed remote
# providers (openai, legacy) get 90 s of SILENCE: about 3 times the slowest
# whole call ever captured (T098, 31 s); a long answer that keeps streaming is
# never cut. Gemini is not streamed (generate_content returns the whole
# answer), so its deadline is TOTAL time. Local/Custom keeps 600 s until it
# has answered once, then a per-request deadline from its learned rate,
# scaled to the request's prompt size (a slow machine evaluates a long prompt
# for minutes before its first token). The rate is the 95th percentile of
# the endpoint and model's answers (the slowest until there are 20), kept in
# the learned record (utils/response_times.py, #1981 S3 (d)).
_REMOTE_SILENCE_SECONDS = 90.0
# A reasoning model asked to think at medium effort or above writes nothing on
# the stream between its reasoning item's start and its first written token
# (the game requests no reasoning summary), so its silence can pass 90 s.
# 120 s, the owner's direction (2026-11-13), until a capture sizes it.
_REMOTE_REASONING_SILENCE_SECONDS = 120.0
_LONG_REASONING_EFFORTS = frozenset({"medium", "high", "xhigh"})
# #1981 S3: any stream event is a sign of life for the silence clock, so a
# try that keeps sending events (keepalive, in_progress) but never finishes
# is never silent; this per-try wall ends it, and with it the call: it is
# not a ladder step and is never sent again (owner, 2026-12-11). Remote
# streamed providers only (the owner's number, 2026-12-11); Gemini's
# deadline is already total time, Local is S7's.
_TRY_WALL_SECONDS = 120.0
# #1289: Claude is a remote streamed provider: the same wall (Orchestration,
# 2026-12-12: the same ladder rules as OpenAI).
_TRY_WALL_PROVIDERS = frozenset({"openai", "legacy", "claude"})
# #2577: T134 is the one call with a shorter limit of its own, on every remote
# provider and for all its tries together: whole answers took at most 28 s (44 at
# effort low), and one that is cut is not sent again; the creator's repair asks
# for its quests once more.
QUEST_DEEDS_CALL_SECONDS = 45.0
# T135 is asked beside a review (3.5 s in the middle, 8.9 s at most): 55 whole answers took at
# most 2.2 s. Its one resend after a silence is inside the limit.
_WHOLE_CALL_SECONDS = {"T134": QUEST_DEEDS_CALL_SECONDS, "T135": 5.0}
# #1981 S3: the silent-provider ladder (plan-fail-fast.md section 12, the
# owner's answers of 2026-12-11). A window is the longest silence a try may
# have (from the request's delivery to the first stream event, then between
# events); a try cut by it is sent again at once with the next window, up to
# five sends. Window 1 per call kind is the 95th percentile of the archived
# OpenAI plays (an estimate until the install has its own record: then the
# 95th percentile of its own tries, 3 to 12 s, utils/response_times.py; an
# optional call takes the smaller of that and its own estimate);
# each next window is 1.5 times the one before, rounded up to the second. Remote
# streamed providers only; setup, level-up, the creator check and one-shot
# calls keep their own clocks.
# #1289: Claude too; its window 1 is the same estimate until the learned
# record holds its own tries (kept per provider, never OpenAI's).
_LADDER_PROVIDERS = frozenset({"openai", "legacy", "claude"})
_LADDER_FIRST_WINDOW = {
    "T067": 5,
    "T065": 9,
    "T096": 7,
    "T040": 6, "T041": 6, "T042": 6, "T043": 6, "T044": 6,
    "T097": 3,
    "T013": 3, "T021": 3, "T063": 3, "T064": 3,
    "T105": 3,
    "T108": 3,
    # #2577: whole answers of T134 were silent for up to 6.0 s (44 at effort low).
    "T134": 10,
    # #2577: 55 whole answers of T135 took 0.8 s in the middle and at most 2.2 s; a later
    # resend would have no time left inside the call's 5 s.
    "T135": 2,
    # #1981 S3 (the owner, 2026-12-12, plan-failfast-remaining-windows.md):
    # setup and level-up join the ladder. T092 from 6,131 archived OpenAI
    # calls (whole call p95 6.8 s), T121 from 45 (p95 3.5 s); T093 and T124
    # have no samples, so the default.
    "T092": 7,
    "T093": 5,
    "T124": 5,
    "T121": 4,
}
_LADDER_DEFAULT_FIRST_WINDOW = 5
# The owner (2026-12-13, OpenAI's slow day): required turn calls get at
# least 10 s for the first window. Optional calls, setup and level-up
# keep their own windows.
_LADDER_FIRST_WINDOW_FLOOR = 10
_LADDER_STEP = (3, 2)
_LADDER_SENDS = 5
# Optional pieces get fewer windows, then the turn goes on without them:
# a companion voice 3 and 5 s, a fight or departure memory 3, 5 and 7 s.
# #1981 S3 (2026-12-12): T092 has four windows (7, 11, 16, 31: about 65 s in
# all), under today's worst case (3 tries of about 31 s, 93 s, measured).
_LADDER_WINDOW_COUNT = {"T105": 2, "T108": 3, "T092": 4, "T135": 2}
# #1981 S3 (the auditor's review of setup, H1 and H2, 2026-12-12): setup and
# level-up must never wait longer in all than today, so a learned window 1
# never lengthens them (it is capped at the estimate above, as for optional
# calls), and each one's last window is its own number here, the longest
# silence its last try may wait. 31 s (the owner, 2026-12-12, the auditor's
# H2): today each try waits about 31 s for a first word, so an answer that
# arrives on today's ladder is never lost on this one.
_LADDER_LAST_WINDOW = {"T092": 31, "T093": 31, "T124": 31, "T121": 31}
# #1981 S3 (Orchestration's ruling on the auditor's review of 9c96aa8c,
# 2026-12-12): setup and level-up are on the ladder for a silent provider
# only. Their server errors and failed connections are retried exactly as
# before the ladder (a round of up to 7 sends on the growing backoff, some
# 27 s; in setup the box is back after one round, #2577), never
# by the ladder's 3 quick sends, which made an answer after errors arrive
# later (setup) or never (level-up's turn ends on the third error).
_LADDER_SILENCE_ONLY_TASK_IDS = frozenset(_LADDER_LAST_WINDOW)
# A reasoning model at effort medium or above thinks in silence (the game
# asks for no reasoning summary): one window, no ladder.
_LADDER_REASONING_WINDOW = 60
_GEMINI_TOTAL_SECONDS = 180.0
_LOCAL_MAX_SECONDS = 600.0
_LOCAL_MIN_SECONDS = 120.0
_LOCAL_RATE_FACTOR = 4.0
# Retry-After the game waits before a reissue, on both routes. A longer one
# means no reissue: the call gives up at once (rate_limited). #1981 S3 (e):
# 5 s (the owner, plan-fail-fast.md Q7), from 60 s.
RETRY_AFTER_CAP = 5.0
# #1981 S3 (e), plan-fail-fast.md 12.2: on the ladder a fast error (an HTTP
# 5xx, 408, 409 or 429 within the Retry-After cap, the same codes on a
# stream, or a connection refused or reset) is sent again quickly, at most
# twice: after 1 s, then 2 s (or the provider's Retry-After when longer).
# The third ends the call with the notice. They count in the five sends.
_FAST_ERROR_DELAYS = (1.0, 2.0)
# #1981 S3 (e), P-b1 (the owner, 2026-12-11): a try on the ladder that ran
# this long and then ended part-way or with a retryable error ends the call,
# as a wall cut does; it is not sent again. A shorter try keeps its resend.
_LONG_TRY_SECONDS = 60.0
# #1981 S3 (e), E1 (the owner, 2026-12-11): a try on the ladder whose
# request has not finished going out, with no piece of it written for this
# long (from the try's start or the last piece; the auditor's H2: a stuck
# upload, never a moving one), is cut and counts as one of the five sends,
# with the "couldn't reach" words. 822 archived tries took at most 2.6 s to
# "sent"; the connect bound is 5 s per address.
_SEND_BOUND_SECONDS = 20.0


def prompt_chars(messages):
    """The summed length of a request's message contents."""
    total = 0
    for message in messages or ():
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                text = part.get("text") if isinstance(part, dict) else None
                if isinstance(text, str):
                    total += len(text)
    return total


def _prompt_kchars(chars):
    return max(1.0, float(chars) / 1000.0)


def record_local_answer(base_url, first_chunk_seconds, chars, model=None, turn_key=None, verified=False):
    """Learn a Local/Custom endpoint's rate from one answered call: seconds to
    its first chunk per 1k prompt characters (the learned record, #1981 S3).
    It goes to the file only when ``verified`` (see _verified_endpoint)."""
    try:
        sample = float(first_chunk_seconds) / _prompt_kchars(chars)
    except (TypeError, ValueError):
        return
    if not (sample >= 0.0) or not base_url:
        return
    from utils import response_times

    response_times.note_local_rate(base_url, model, sample, turn_key=turn_key, verified=verified)


def class_deadline(provider, chars, base_url=None, reasoning_effort=None, model=None):
    """Seconds for one generation of this connection class (#1981).
    ``reasoning_effort`` is the request's own ``reasoning_effort`` keyword."""
    if provider == "gemini":
        return _GEMINI_TOTAL_SECONDS
    if provider == "lmstudio":
        rate = None
        if base_url:
            from utils import response_times

            rate = response_times.local_rate(base_url, model)
        if rate is None:
            return _LOCAL_MAX_SECONDS
        return min(
            _LOCAL_MAX_SECONDS,
            max(_LOCAL_MIN_SECONDS, _LOCAL_RATE_FACTOR * rate * _prompt_kchars(chars)),
        )
    if str(reasoning_effort or "").lower() in _LONG_REASONING_EFFORTS:
        return _REMOTE_REASONING_SILENCE_SECONDS
    return _REMOTE_SILENCE_SECONDS


def ladder_windows(task_id, provider, reasoning_effort=None, model=None, advisory=False):
    """#1981 S3: a call's silence windows in seconds, one per try, or None
    when the call is not on the ladder (its provider keeps its own clock).
    ``reasoning_effort`` is the request's own ``reasoning_effort`` keyword.
    An optional (advisory) call's learned window 1 is never longer than its
    estimate: the record may shorten an optional call, never lengthen it
    (auditor review of (d), F2). The same holds for setup and level-up, whose
    last window is their own number (``_LADDER_LAST_WINDOW``)."""
    if provider not in _LADDER_PROVIDERS:
        return None
    if str(reasoning_effort or "").lower() in _LONG_REASONING_EFFORTS:
        return (_LADDER_REASONING_WINDOW,)
    from utils import response_times

    estimate = _LADDER_FIRST_WINDOW.get(task_id, _LADDER_DEFAULT_FIRST_WINDOW)
    first = response_times.first_window(task_id, provider, model, reasoning_effort)
    if first is None:
        first = estimate
    elif advisory or task_id in _LADDER_LAST_WINDOW:
        first = min(first, estimate)
    if not advisory and task_id not in _LADDER_LAST_WINDOW:
        first = max(first, _LADDER_FIRST_WINDOW_FLOOR)
    count = _LADDER_WINDOW_COUNT.get(task_id, _LADDER_SENDS)
    num, den = _LADDER_STEP
    # Exact: ceil(first * 1.5 ** k), with no float rounding.
    windows = tuple(-(-first * num ** k // den ** k) for k in range(count))
    last = _LADDER_LAST_WINDOW.get(task_id)
    if last is not None:
        windows = windows[:-1] + (last,)
    return windows


def _verified_endpoint(provider, state, base_url=None):
    """#1981 S3 (d), the auditor's ruling R2: whether this try went to the real
    provider endpoint through the game's own live route, so the learned record
    may learn from it. OpenAI: the try's TLS session was made for the pinned
    OpenAI host (utils.openai_client.OPENAI_API_BASE_URL) and completed.
    Claude (#1289): the same, for the pinned Claude host
    (core.ai.claude_client.CLAUDE_API_BASE_URL); the OpenAI host never
    proves a Claude try, nor the Claude host an OpenAI one.
    Local: it connected to the player's own endpoint (its TLS name, or its TCP
    host when not TLS). A stub or shim transport writes none of these httpcore
    trace lines, so it is never learned from."""
    try:
        from urllib.parse import urlsplit

        peer = (state or {}).get("peer") or {}
        if provider == "claude":
            from core.ai.claude_client import CLAUDE_API_BASE_URL

            return ("secured" in ((state or {}).get("phases") or {})
                    and peer.get("tls") == urlsplit(CLAUDE_API_BASE_URL).hostname)
        if provider in _LADDER_PROVIDERS:
            from utils.openai_client import OPENAI_API_BASE_URL

            return ("secured" in ((state or {}).get("phases") or {})
                    and peer.get("tls") == urlsplit(OPENAI_API_BASE_URL).hostname)
        if provider == "lmstudio" and base_url:
            host = urlsplit(str(base_url)).hostname
            return bool(host) and (peer.get("tls") or peer.get("tcp")) == host
    except Exception:
        pass
    return False


def ladder_sends(task_id):
    """#1981 S3: the sends one call on the ladder may make, silences and
    errors together."""
    return _LADDER_WINDOW_COUNT.get(task_id, _LADDER_SENDS)


def local_base_url(request_kwargs):
    """The Local/Custom endpoint a request goes to, as its rate's key."""
    endpoint = request_kwargs.get("_request_local_endpoint")
    if not isinstance(endpoint, dict):
        try:
            from utils.build_inputs import request_local_endpoint

            endpoint = request_local_endpoint()
        except Exception:
            endpoint = None
    return endpoint.get("base_url") if isinstance(endpoint, dict) else None
# Level-up interview and specialist calls answer in 10 to 30 s; a provider
# that accepts the body and never replies (run 9, 2026-09-14: one call in
# ~330) is reissued after 2 minutes instead of 10. Still a reissue trigger,
# never a terminal (#193 B2-iii); owner ruling 2026-09-14.
_LEVEL_UP_TASK_IDS = frozenset({"T121"})
_LEVEL_UP_BACKSTOP_SECONDS = 120.0
# Combat-turn tasks, from their call sites (#1271): combat_manager.py
# T040-T044, combat_agent.py T096/T097, roll_answer.py T126 (read only by the
# combat orchestrator today).
_COMBAT_TASK_IDS = frozenset({"T040", "T041", "T042", "T043", "T044", "T096", "T097", "T126"})
# The turn's finishing work that can run after its reply is on screen and
# shows the player no narration: T016/T015 departure summary (#1633), T020
# rolling location summary (save_conversation_history's compressor), T085
# location compression, T049 storage operation, T079 character update, T078
# effects and T107 party NPC profile seed (actions applied after the narration
# is shown).
# Only these read "Finishing your turn"; any other or unknown task (a follow-up
# reply, the post-combat wrap-up, combat narration) keeps the answering line.
_FINISHING_TASK_IDS = frozenset({"T016", "T015", "T020", "T085", "T049", "T079", "T078", "T107"})


def _after_reply_wait(task_id, purpose, scope):
    """A finishing-work turn wait after the turn's reply is on screen. A scope
    from before the reply_shown field reads as not shown."""
    return (purpose == "turn" and task_id in _FINISHING_TASK_IDS
            and getattr(getattr(scope, "parent", scope), "reply_shown", False) is True)


# Tasks whose SUCCESS envelopes are also written to the master log by the
# parent (their callers do not log_api_call themselves).
_SUCCESS_LOG_TASK_IDS = frozenset({"T105", "T108", "T113", "T121", "T130", "T132", "T133", "T135"})
_MAX_BACKOFF_SECONDS = 8.0
# #1342: reissues one logical call may spend. A billed generation reached the
# provider's working phases (or answered empty or runaway), so the full prompt
# was charged; a free one failed before acknowledgment and cost no tokens.
_BILLED_REISSUE_LIMIT = 2
_FREE_REISSUE_LIMIT = 6
# #2090: a Local/Custom setup reply (T092) that never starts is reissued on its
# own count. A try right after a silent one waits less for its first chunk;
# the last one waits in full again. Same total as three full waits.
_LOCAL_SILENT_TASK_IDS = frozenset({"T092"})
_LOCAL_SILENT_REISSUE_LIMIT = 4
_LOCAL_SILENT_WAIT_SECONDS = 60.0
_BILLED_PHASES = frozenset({"acknowledged", "working", "receiving", "done"})
# #1342: provider generations one live turn scope may spend, reissues
# included. Every scope (play turn, combat round, wizard) has the same bound.
_TURN_GENERATION_CEILING = 24
# #2069 (OWNER D-TURN-1a): once a reviewed reply is being applied, the turn
# finishes. Its required calls may pass the ceiling up to this hard bound, a
# runaway guard; the player is shown nothing new. Advisories keep the ceiling.
_ACCEPTED_HARD_BOUND = 48
# #1587 (#204): advisory calls leave a budget's last generations to the required
# calls after them. #1981 S3 (e) ((b) review N1, Orchestration 2026-12-11):
# the sends one required call on the ladder may make, so a required call late
# in a busy turn keeps its whole ladder (it was 3, the old billed bound).
_REQUIRED_RESERVE = _LADDER_SENDS
# Transport phases the child reports, in the order a healthy generation
# passes through them (#409 plan section 4). Evidence only: never authority.
_PHASE_NAMES = (
    "spawned", "payload_read", "connecting", "connected", "secured", "sent",
    "acknowledged", "working", "receiving", "done", "failed",
)
# Phases in which the provider has received the request but has done no
# acknowledged work yet. Only an endpoint that acknowledges BEFORE working
# (the Responses endpoint: response.created measured at 0.7-0.9 s for every
# size and effort) is subject to the pre-acknowledgment reissue trigger,
# D-409-2 (ii), owner-ruled 2026-09-19. It is a reissue trigger, never a
# terminal (#193 B2-iii), and it never fires once work is acknowledged.
_PRE_ACK_PHASES = frozenset({"sent"})
_ACK_BACKSTOP_SECONDS = 30.0
# #1981 S3: an optional (advisory) call on the ladder never makes the player
# wait longer than before the ladder: with no answer arriving, its tries end
# this long after the call began, the quickest an unanswered one-try optional
# call gave up before (the pre-acknowledgement backstop above). A try whose
# answer or reasoning is still arriving (progress at most 10 s old) is not
# cut by it; its window and the per-try wall still are.
_OPTIONAL_LADDER_TOTAL_SECONDS = _ACK_BACKSTOP_SECONDS
# #1289: the Messages API sends message_start before any output or thinking.
# Not yet measured live for Claude (no calls were made for #1289).
_ACK_ENDPOINTS = frozenset({"responses", "messages"})
# httpcore trace events -> transport phases (the child observes them through
# the library's own logging trace; nothing is patched).
# "runaway_output": the stream consumer abandoned a whitespace-only runaway
# (core/ai/api_client.RUNAWAY_STREAM_CODE); reissued like a provider fault.
_RETRYABLE_STREAM_ERROR_CODES = frozenset({"server_error", "rate_limit_exceeded", "runaway_output"})
# #1981 S3: the stream ended with no terminal event (core/ai/api_client
# STREAM_ENDED_CODE); retried as a silence (retryable_transport).
_STREAM_ENDED_CODE = "stream_ended"
# #1981 S3 (d), the auditor's ruling R2: the host a try really connected to,
# from the same trace lines: the TCP host, and the name its TLS session was
# made and verified for. Only these prove a send went to the real endpoint.
_HTTPCORE_PEERS = (
    ("connect_tcp.started", "tcp", re.compile(r"\bhost='([^']*)'")),
    ("start_tls.started", "tls", re.compile(r"\bserver_hostname='([^']*)'")),
)
_HTTPCORE_PHASES = (
    ("connect_tcp.started", "connecting"),
    ("connect_tcp.complete", "connected"),
    ("start_tls.complete", "secured"),
    ("send_request_body.complete", "sent"),
)


class LiveProviderSuperseded(RuntimeError):
    """The player requested a lifecycle operation before mutation began."""


class LiveProviderUnavailable(RuntimeError):
    """One fully reaped advisory provider attempt was unavailable."""

    def __init__(self, task_id, envelope=None):
        self.task_id = str(task_id)
        self.envelope = dict(envelope or {})
        # #2280: words built from typed fields only, safe to pass on.
        self.typed_summary = "%s advisory provider attempt was unavailable" % self.task_id
        super().__init__(self.typed_summary)


class LiveProviderCompletedError(RuntimeError):
    """A completed provider error handed back to the caller (#240).

    Deterministic errors return to the existing caller immediately; required
    transport failures reissue until recovery or supersession. The existing
    T093 completed-empty policy is unchanged. http_status remains available
    to the caller's classifier.
    """

    def __init__(self, task_id, envelope=None):
        self.task_id = str(task_id)
        self.envelope = dict(envelope or {})
        self.http_status = self.envelope.get("http_status")
        self.status_code = self.http_status
        # #2280: words built from typed envelope fields only (the child's
        # disposition, exception class name and HTTP status), safe to pass on.
        self.typed_summary = (
            "%s provider request completed with a %s error (%s, status %s)"
            % (self.task_id, self.envelope.get("disposition", "unknown"),
               self.envelope.get("error_class", "unknown"), self.http_status)
        )
        super().__init__(self.typed_summary)


def _can_promote_player_acted(existing, kind):
    """Return whether a destructive command may replace the welcome marker."""
    return (
        isinstance(existing, dict)
        and existing.get("kind") == "player_acted"
        and str(kind) in ("restore", "reset")
    )


@dataclass
class LiveTurnScope:
    """In-memory lifecycle state for one outer player turn."""

    phase: str = "PRE_MUTATION"
    operation_id: str = field(default_factory=lambda: str(uuid4()))
    generation: int = 0
    supersession: dict = None
    pending_saves: deque = field(default_factory=deque)
    quiescent: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock)
    controls_open: bool = True
    advisory_scopes: list = field(default_factory=list)
    purpose: str = "turn"
    provider_generations: int = 0
    # #2011: the generations this scope may spend. Every scope has the turn
    # ceiling except an in-game build's, which is its attempt bound.
    ceiling: int = _TURN_GENERATION_CEILING
    # One sticky bit for the entire input, including its advisory workers.
    provider_failed: threading.Event = field(default_factory=threading.Event, init=False, repr=False, compare=False)
    # #2046: the one quiet retry T067 and T065 share in a player turn.
    shared_quiet_retry_used: bool = False
    # #2069: set when a reviewed reply's actions start to apply; cleared by a
    # budget renewal, a #707 re-review pass and a kickoff attempt.
    accepted: bool = False
    # #2069: the past-ceiling record is written once per budget.
    past_ceiling_logged: bool = False
    travel_second_opinion_used: bool = False
    # #1981: the cards already shown in this player turn. The exits card is
    # shown once per turn, not once per call; each player combat input is a turn.
    turn_notices: set = field(default_factory=set)
    # The owner (2026-12-13): the resends this player turn has made so far, of
    # the calls that may show the player a card. The first is silent.
    turn_resends: int = 0
    # #214: the line a caller-owned status sink shows on every provider tick of
    # this scope in place of the provider's wait line (the welcome's), or None.
    tick_line: str = None
    # Set once this turn's narration is on screen: a later wait in the turn is
    # its finishing work (#1633 departure, records), not the Dungeon Master's answer.
    reply_shown: bool = False
    # #2577: (the storyteller's note, its reviewer's note) with this player turn's
    # leads, frozen before the first draft so every retry tells the same, or None.
    lead_notes: tuple = None
    clarification_road: tuple = field(default=None, init=False, repr=False, compare=False)
    # #2577: the same pair with the minutes until morning, frozen with them, or None.
    morning_notes: tuple = None
    # #2577: the languages of the creatures here, for the reviewer alone, frozen with them, or None.
    languages_note: str = None
    # #2577: the one open quest that every review of this player turn asks about, or None.
    quest_asked: str = None
    # #2577: the places a reviewed draft of this turn named as its trip's own end.
    named_ends: set = field(default_factory=set)
    # #2577: who came along and which goal a reviewer has already seen in a draft of this
    # turn, so the engine does not put them in again when the storyteller leaves them out.
    trip_judged: set = field(default_factory=set)
    # #2577: the steps of the moves a reviewer sent back in this turn without having seen
    # the words beside them (main._move_steps).
    refused_moves: set = field(default_factory=set)
    # #2577: who comes along: each question of this turn, asked once (core/ai/who_comes_along.py).
    along_asked: dict = field(default_factory=dict)
    # A correction can re-enter review after the first reviewer loop has returned.
    door_turn: object = field(default=None, init=False, repr=False, compare=False)
    door_opening: object = field(default=None, init=False, repr=False, compare=False)
    door_miss: object = field(default=None, init=False, repr=False, compare=False)

    def count_turn_resend(self):
        """The owner (2026-12-13): count one more resend in this player turn
        and return how many it has made, this one included."""
        with self.lock:
            self.turn_resends += 1
            return self.turn_resends

    def claim_turn_notice(self, key):
        """#1981: test-and-set of a card shown once per player turn."""
        with self.lock:
            if key in self.turn_notices:
                return False
            self.turn_notices.add(key)
            return True

    def claim_travel_second_opinion(self):
        """Claim the one optional second verdict for this logical turn."""
        with self.lock:
            if self.travel_second_opinion_used:
                return False
            self.travel_second_opinion_used = True
            return True

    def next_generation(self):
        with self.lock:
            self.generation += 1
            return self.generation

    def claim_shared_quiet_retry(self):
        """#2046: test-and-set of the turn's one quiet retry for T067 and
        T065 (a redraft in the same turn included); True only the first time."""
        with self.lock:
            if self.shared_quiet_retry_used:
                return False
            self.shared_quiet_retry_used = True
            return True

    def claim_provider_generation(self, reserve=0):
        """Count one provider generation; False once the turn ceiling is spent (#1342),
        or once it would leave fewer than ``reserve`` generations (#204)."""
        return self.claim_provider_generation_detail(reserve) in ("ok", "past_ceiling")

    def claim_provider_generation_detail(self, reserve=0):
        """claim_provider_generation, returning what the claim did (#2069):
        "ok"; "past_ceiling" (claimed, and the first claim past the ceiling in
        an accepted budget); "ceiling" (refused at the ceiling, or at an
        advisory's reserve); "hard" (refused at _ACCEPTED_HARD_BOUND). A
        required claim (no reserve) of an accepted reply is bounded by
        _ACCEPTED_HARD_BOUND instead of the ceiling. The kind is decided under
        the lock and returned, so a concurrent claim cannot change it."""
        with self.lock:
            hard = not reserve and self.accepted
            bound = _ACCEPTED_HARD_BOUND if hard else self.ceiling
            if self.provider_generations + reserve >= bound:
                return "hard" if hard else "ceiling"
            self.provider_generations += 1
            if self.provider_generations > self.ceiling and not self.past_ceiling_logged:
                self.past_ceiling_logged = True
                return "past_ceiling"
            return "ok"

    def renew_generation_budget(self, reason):
        """Start a fresh ceiling inside this scope (#1468): combat spends one
        budget per player combat input and one for the after-fight scene.
        #2069: the new budget is not an accepted reply's until one is applied."""
        with self.lock:
            _LOGGER.debug(
                "LIVE_PROVIDER_BUDGET_RENEWED reason=%s spent=%d operation=%s",
                reason, self.provider_generations, self.operation_id,
            )
            self.provider_generations = 0
            self.accepted = False
            self.past_ceiling_logged = False
            if reason in ("combat_input", "down_boundary", "stalled_round", "startup_pause"):
                # #1981: a player read inside a turn (a fight's action, down
                # boundary line or stalled round's "go on"; the answer to
                # setup's "Send any message to try again") is a new turn for
                # the cards.
                self.turn_notices.clear()

    def request_supersession(self, kind, operation_id=None, owner=False):
        with self.lock:
            if owner:
                # #270 rule 1: a Load or Reset owned by another id is
                # followed, never preempted; the slot stays untouched. One
                # that goes on to run (accepted, or the turn is complete)
                # owns the lifecycle from this same lock section.
                operation_id = str(operation_id or uuid4())
                holder = _hold_lifecycle_owner(
                    kind, operation_id,
                    not self.controls_open or self.supersession is None
                    or _can_promote_player_acted(self.supersession, kind),
                )
                if holder is not None:
                    return {
                        "kind": holder.kind,
                        "operation_id": holder.operation_id,
                        "accepted": False,
                        "owner": holder,
                    }
            if not self.controls_open:
                return {
                    "kind": "turn_complete",
                    "operation_id": self.operation_id,
                    "accepted": False,
                }
            if str(kind) == "player_acted" and self.phase == "APPLYING":
                # A startup welcome already being applied (it may be running a
                # fight) is not discarded by the player's input: the text
                # stays queued for the next input() (#990).
                return {
                    "kind": "welcome_applying",
                    "operation_id": self.operation_id,
                    "accepted": False,
                }
            accepted = self.supersession is None or _can_promote_player_acted(
                self.supersession, kind
            )
            if accepted:
                self.supersession = {
                    "kind": str(kind),
                    "operation_id": operation_id or str(uuid4()),
                }
            result = dict(self.supersession)
            result["accepted"] = accepted
            advisory_scopes = tuple(self.advisory_scopes)
        for advisory_scope in advisory_scopes:
            advisory_scope.seal()
        return result

    def is_superseded(self):
        with self.lock:
            return self.supersession is not None

    def register_advisory_scopes(self, advisory_scopes):
        with self.lock:
            if self.supersession is not None or (
                not self.controls_open and self is not _executing_control_scope.get()
            ):
                return False
            self.advisory_scopes.extend(advisory_scopes)
            return True

    def seal_advisory_scopes(self, *, completed_turn=False):
        with self.lock:
            scopes = tuple(self.advisory_scopes)
            for child in scopes:
                if (completed_turn and self.supersession is None
                        and child.capture_epoch is not None and child.source_saved
                        and not child.sealed.is_set()):
                    child.capture_completed = True
                    child.capture_ready.set()
                else:
                    child.seal()
        return scopes


@dataclass
class AdvisoryProviderScope:
    """One task-owned, beat-fenced advisory provider lifetime."""

    parent: LiveTurnScope
    beat_id: str
    completion_required: bool = False
    generation: int = 0
    sealed: threading.Event = field(default_factory=threading.Event)
    quiescent: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock)
    capture_epoch: int | None = None
    capture_deadline: float | None = None
    source_saved: bool = True
    capture_ready: threading.Event = field(default_factory=threading.Event)
    capture_status: str | None = None
    capture_campaign_epoch: str | None = None
    capture_completed: bool = False

    @property
    def operation_id(self):
        return self.parent.operation_id

    def next_generation(self):
        with self.lock:
            self.generation += 1
            return self.generation

    def claim_provider_generation(self, reserve=0):
        return self.parent.claim_provider_generation(reserve)

    def claim_provider_generation_detail(self, reserve=0):
        return self.parent.claim_provider_generation_detail(reserve)

    def is_superseded(self):
        return (
            self.sealed.is_set() or self.parent.is_superseded()
            or (self.capture_epoch is not None and self.capture_epoch != game_epoch())
            or self.capture_expired()
        )

    def capture_expired(self):
        return self.capture_deadline is not None and time.monotonic() >= self.capture_deadline

    def mark_capture_source_saved(self):
        with self.parent.lock:
            if not self.sealed.is_set():
                self.source_saved = True

    def seal(self):
        self.sealed.set()
        self.capture_ready.set()

    def finish(self):
        self.quiescent.set()


@dataclass
class BuildProviderScope(LiveTurnScope):
    """An in-game module build's own provider scope (#2011).

    Its ceiling is the build's attempt bound, so the build no longer draws on
    the turn's generations. It keeps a link to the scope the build started
    under: a Load or Reset of that turn stops the build, and the attribute
    keeps an advisory's reserve. It never owns a lifecycle."""

    parent: LiveTurnScope = None
    purpose: str = "build"
    build_id: str = None
    controls_open: bool = False
    # Why the build ended early; in memory only. "ceiling" is sticky: once a
    # claim is refused at the bound, every later claim is refused.
    end_reason: str = None

    @property
    def accepted(self):
        """#2069: a build is never an accepted reply; its bound stays its own."""
        return False

    @accepted.setter
    def accepted(self, value):
        pass

    @property
    def bound(self):
        return self.ceiling

    def set_bound(self, n):
        with self.lock:
            self.ceiling = int(n)

    def add_bound(self, n):
        with self.lock:
            self.ceiling += int(n)

    def claim_provider_generation_detail(self, reserve=0):
        with self.lock:
            if self.end_reason == "ceiling":
                return "ceiling"
            kind = super().claim_provider_generation_detail(reserve)
            if kind in ("ceiling", "hard") and not reserve:
                self.end_reason = "ceiling"
            return kind

    def is_superseded(self):
        with self.lock:
            if self.supersession is not None:
                return True
        return self.parent is not None and self.parent.is_superseded()


@dataclass
class SideWorkScope(LiveTurnScope):
    """#2577: work beside the game that belongs to no turn: how a new adventure's places look later. A player's
    line, a turn that ends or a welcome that is given up never touches it. It ends with the game in which it was
    begun (Load and Reset move the epoch) and at a quit (``stop_requested``)."""

    purpose: str = "side_work"
    spend_build: bool = True  # the cost line counts it with the new adventure, not with the player's turn
    controls_open: bool = False
    start_epoch: int = field(default_factory=lambda: game_epoch())
    stop_requested: threading.Event = field(default_factory=threading.Event)

    def is_superseded(self):
        return self.stop_requested.is_set() or game_epoch() != self.start_epoch


@contextmanager
def bind_side_work(scope):
    """Run side work on its own scope, in this execution context only."""
    token = _executing_control_scope.set(scope)
    try:
        yield scope
    finally:
        scope.phase = "QUIESCENT"
        scope.quiescent.set()
        _executing_control_scope.reset(token)


@contextmanager
def bind_build_scope(parent, build_id):
    """Run an in-game build on its own scope (#2011): the build's calls claim
    on it, in this execution context only, until the build returns."""
    scope = BuildProviderScope(parent=parent, build_id=build_id)
    _provider_debug(
        "MODULE_BUILD_SCOPE build=%s turn=%s"
        % (build_id, getattr(parent, "operation_id", None))
    )
    token = _executing_control_scope.set(scope)
    try:
        yield scope
    finally:
        scope.phase = "QUIESCENT"
        scope.quiescent.set()
        _executing_control_scope.reset(token)


def _build_ceiling_error(scope):
    from utils.provider_errors import BuildCeilingReached

    return BuildCeilingReached(scope.build_id, scope.ceiling, scope.provider_generations)


def raise_if_build_ceiling():
    """#2011: once the in-game build's scope ended at its bound, no call of
    either route is made and nothing is published."""
    scope = get_live_provider_scope()
    if isinstance(scope, BuildProviderScope) and scope.end_reason == "ceiling":
        raise _build_ceiling_error(scope)


def raise_if_build_superseded():
    """#2014: an in-game build ends at its next model call or stage once its
    turn is superseded (Load, Reset, Quit, web exit), so no request is sent
    after it. Only the in-game build's own scope is read (its supersession is
    the turn's); any other build, and any call outside a build, is as before."""
    scope = get_live_provider_scope()
    if isinstance(scope, BuildProviderScope) and scope.is_superseded():
        raise LiveProviderSuperseded("live player turn superseded")


def current_build_record_id():
    """#204: the build id the running in-game build's record was written with
    (its fence's record_build_id), else None: no in-game build here, or its
    record was never written. Only the in-game build's own scope is read."""
    scope = get_live_provider_scope()
    if not isinstance(scope, BuildProviderScope):
        return None
    return getattr(scope.parent, "record_build_id", None)


def claim_build_generation():
    """#2011: a Route P call claims one generation on the in-game build's
    scope, once per logical call; refused at the bound, nothing is sent."""
    scope = get_live_provider_scope()
    if isinstance(scope, BuildProviderScope) and not scope.claim_provider_generation():
        raise _build_ceiling_error(scope)


def open_advisory_scope(parent, beat_id):
    """Register one exact beat child before its monitor may start."""
    if parent is None or parent is not get_live_turn_scope():
        return None
    scopes = open_advisory_scopes(parent, beat_id, 1)
    return scopes[0] if scopes else None


def open_advisory_scopes(
    parent, beat_id, count, *, completion_required=False, capture_deadline=None,
    source_saved=True,
):
    """Atomically register the complete intended advisory child set."""
    if parent is None or count <= 0:
        return ()
    if (
        parent is not get_live_turn_scope()
        and parent is not get_active_welcome_scope()
        and parent is not _executing_control_scope.get()
    ):
        return ()
    capture_epoch = game_epoch() if capture_deadline is not None else None
    scopes = tuple(
        AdvisoryProviderScope(
            parent=parent,
            beat_id=str(beat_id),
            completion_required=bool(completion_required),
            capture_epoch=capture_epoch,
            capture_deadline=capture_deadline,
            source_saved=source_saved,
        )
        for _index in range(count)
    )
    if not parent.register_advisory_scopes(scopes):
        return ()
    return scopes

_scope_guard = threading.RLock()
_active_scope = None
_closing_scopes = []
_executing_control_scope = ContextVar("executing_live_control_scope", default=None)


# --- Game epoch and build fence (issue #2018) --------------------------------
# The epoch is an in-memory counter, never persisted: every Load or Reset moves
# it, at its request and again where the shared restore/reset code runs. An
# in-game build's scope has a BuildFence as its parent: the build stops once its
# bound turn is superseded, the epoch moved since it started, or a quit raised
# the fence's stop flag. _epoch_guard and _fence_guard are leaf locks.
_epoch_guard = threading.Lock()
_game_epoch = 0
_fence_guard = threading.Lock()
_active_build_fence = None


def game_epoch():
    with _epoch_guard:
        return _game_epoch


def bump_game_epoch(reason):
    global _game_epoch
    with _epoch_guard:
        _game_epoch += 1
        value = _game_epoch
    _provider_debug("GAME_EPOCH %s -> %d" % (reason, value))
    return value


class BuildFence:
    """What an in-game build answers to (#2018); the parent of its scope."""

    def __init__(self, bound_turn, start_epoch):
        self.bound_turn = bound_turn
        self.start_epoch = start_epoch
        self.stop_requested = threading.Event()
        # #2021 J1b-2: set only for a background job. Its yield before each
        # send, how many sends are in flight (from the send to its return,
        # under _scope_guard; #2577: several may be), and whether a player
        # turn on a local model waits for them.
        self.build_yield = None
        self.attempts_in_flight = 0
        self.local_wait = False
        # #204 (D-204-1): the build id the game folder's build record was
        # written with, set only when that write succeeded. None: no record
        # was written, so publication checks no owner (as before #204).
        self.record_build_id = None

    @property
    def operation_id(self):
        return getattr(self.bound_turn, "operation_id", None)

    def is_superseded(self):
        return (
            (self.bound_turn is not None and self.bound_turn.is_superseded())
            or game_epoch() != self.start_epoch
            or self.stop_requested.is_set()
        )


def active_build_fence():
    with _fence_guard:
        return _active_build_fence


def _set_active_build_fence(fence):
    global _active_build_fence
    with _fence_guard:
        _active_build_fence = fence


def request_build_stop(kind):
    """A quit stops a running in-game build at its next check; no-op without one."""
    fence = active_build_fence()
    if fence is not None:
        fence.stop_requested.set()
        _provider_debug("BUILD_STOP %s" % kind)
    return fence is not None


def claim_build_fence(bound_turn):
    """#2021: one in-game build at a time. Under the slot's guard, register a
    new fence and return it, or return None while another build holds the
    slot. The claim comes before any bind, so a refused build never touches
    the running one's fence; release_build_fence frees the slot."""
    global _active_build_fence
    with _fence_guard:
        if _active_build_fence is not None:
            return None
        fence = BuildFence(bound_turn, game_epoch())
        _active_build_fence = fence
        return fence


def release_build_fence(fence):
    """Free the slot, only if this fence still holds it."""
    global _active_build_fence
    with _fence_guard:
        if _active_build_fence is fence:
            _active_build_fence = None


@contextmanager
def build_fence(bound_turn, fence=None):
    """The fence for one in-game build, until the build returns.

    A fence already claimed (claim_build_fence) is used as it is; its
    claimer releases it. Otherwise a new fence is registered here, and the
    fence it replaced, if any, is put back when the build returns (#2021: a
    second build never leaves the slot empty under a running one)."""
    global _active_build_fence
    if fence is not None:
        yield fence
        return
    fence = BuildFence(bound_turn, game_epoch())
    with _fence_guard:
        previous = _active_build_fence
        _active_build_fence = fence
    try:
        yield fence
    finally:
        with _fence_guard:
            if _active_build_fence is fence:
                _active_build_fence = previous


# --- The build's yield to the player (#2021, J1b) -----------------------------
# A background build waits before each attempt while the player's game is
# busy, polled in short beats (no notify needed from every scope's close).
# N counts the distinct turn operations seen while waiting and K the time
# spent waiting; both reset when an attempt is sent. The wait never runs while
# this thread holds module refresh (the stitcher's T032/T033 run inside the
# publish, under that lock): a turn that needs the lock would wait for the
# build while the build waited for the turn.
BUILD_YIELD_BEAT_SECONDS = 0.25
BUILD_YIELD_MAX_TURNS = 3
BUILD_YIELD_MAX_SECONDS = 120.0


def _game_busy_operations(extra_scopes=None):
    """The operation ids of the scopes a build yields to, or () when idle."""
    scopes = list(get_lifecycle_turn_scopes())
    welcome = get_active_welcome_scope()
    if welcome is not None:
        scopes.append(welcome)
    announcement = get_active_announcement_scope()
    if announcement is not None:
        scopes.append(announcement)
    if extra_scopes is not None:
        scopes.extend(scope for scope in extra_scopes() if scope is not None)
    return tuple(
        getattr(scope, "operation_id", None) or id(scope) for scope in scopes
    )


class BuildYield:
    """One job's yield state: N and K across its waits, reset on a send."""

    def __init__(self, fence, *, beat=None, max_turns=None, max_seconds=None,
                 extra_scopes=None):
        self.fence = fence
        self.beat = BUILD_YIELD_BEAT_SECONDS if beat is None else beat
        self.max_turns = BUILD_YIELD_MAX_TURNS if max_turns is None else max_turns
        self.max_seconds = (
            BUILD_YIELD_MAX_SECONDS if max_seconds is None else max_seconds
        )
        self.extra_scopes = extra_scopes
        self.turns_seen = set()
        self.waited = 0.0
        # #2577: until when waiting has been counted, so that calls which wait
        # side by side count the same second once.
        self.counted = 0.0
        self.lock = threading.Lock()

    def attempt_sent(self):
        self.turns_seen = set()
        self.waited = 0.0

    def wait_before_attempt(self, deadline=None):
        """Return why the next attempt may go: "idle", "refresh_lock",
        "turns" (N reached), "time" (K reached), or "superseded" (the fence
        says stop; the caller raises the build's stop)."""
        from utils.module_refresh_lock import module_refresh_lock_owned

        while True:
            if self.fence.is_superseded():
                return "superseded"
            if deadline is not None and time.monotonic() >= deadline:
                return "deadline"
            if module_refresh_lock_owned():
                return "refresh_lock"
            busy = _game_busy_operations(self.extra_scopes)
            if not busy:
                return "idle"
            self.turns_seen.update(busy)
            if len(self.turns_seen) >= self.max_turns:
                return "turns"
            if self.waited >= self.max_seconds:
                return "time"
            started = time.monotonic()
            beat = self.beat if deadline is None else min(self.beat, max(0, deadline - started))
            time.sleep(beat)
            with self.lock:
                now = time.monotonic()
                self.waited += now - max(started, self.counted)
                self.counted = now


def _current_build_fence():
    """The background job's fence when this call runs inside its build scope
    (an advisory child counts on its parent), else None."""
    scope = get_live_provider_scope()
    while scope is not None and not isinstance(scope, BuildProviderScope):
        scope = getattr(scope, "parent", None)
    fence = getattr(scope, "parent", None) if scope is not None else None
    if isinstance(fence, BuildFence) and fence.build_yield is not None:
        return fence
    return None


def begin_build_attempt(deadline=None):
    """#2021 J1b-2: before one send of a background build (every Route P
    send, its empty-response retries and reissues included, and every Route L
    child): wait while the player's game is busy, then mark the send in
    flight. The mark is set under _scope_guard after a last idle check, so a
    player turn either opens first (and the build waits again) or sees the
    send in flight. Returns the fence, or None outside a background build."""
    fence = _current_build_fence()
    if fence is None:
        return None
    build_yield = fence.build_yield
    while True:
        reason = (build_yield.wait_before_attempt() if deadline is None
                  else build_yield.wait_before_attempt(deadline))
        if reason == "superseded":
            raise LiveProviderSuperseded("in-game build stopped")
        if reason == "deadline":
            raise LiveProviderUnavailable("T129", {"error_class": "deadline"})
        with _scope_guard:
            if reason == "idle" and _game_busy_operations(build_yield.extra_scopes):
                continue
            fence.attempts_in_flight += 1
        _provider_debug("BUILD_ATTEMPT_BEGIN reason=%s" % reason)
        return fence


def end_build_attempt(fence, sent=True):
    """#2021 J1b-2: the send begun by begin_build_attempt returned (or was
    never made); N and K reset only after a send."""
    if fence is None:
        return
    with _scope_guard:
        fence.attempts_in_flight = max(0, fence.attempts_in_flight - 1)
    if sent:
        fence.build_yield.attempt_sent()
    _provider_debug("BUILD_ATTEMPT_END sent=%s" % bool(sent))


def local_build_attempt_in_flight():
    """True while a background build's send is in flight on a local model,
    the case where a player turn waits for it (#2021 Q-J1)."""
    fence = active_build_fence()
    with _scope_guard:
        return bool(
            fence is not None and fence.local_wait and fence.attempts_in_flight > 0
        )


# --- Lifecycle owner record (issue #270) ------------------------------------
# One Load or Reset owns the lifecycle at a time, from the lock section that
# accepts it to its terminal. A second Load/Reset/Save that meets it follows
# it: on a restart the owner's terminal answers the follower, otherwise the
# follower runs again once the owner is gone. _owner_guard is a leaf lock:
# taken inside _scope_guard or a scope lock, it never takes another lock.
@dataclass
class LifecycleOwner:
    kind: str
    operation_id: str
    terminal: threading.Event = field(default_factory=threading.Event)
    followers: list = field(default_factory=list)
    queued: bool = False


_owner_guard = threading.Lock()
_lifecycle_owner = None
# #2015: the kind of the Load or Reset owner released to restart this
# process; set once, never cleared (the process ends next).
_restart_handoff = None
_model_owner_id = None


def _hold_lifecycle_owner(kind, operation_id, claim, queued=False):
    """Return the owner another id holds; otherwise claim it when ``claim``."""
    global _lifecycle_owner
    created = False
    with _owner_guard:
        holder = _lifecycle_owner
        if holder is not None and holder.operation_id != operation_id:
            return holder
        if claim:
            if holder is None:
                _lifecycle_owner = LifecycleOwner(str(kind), operation_id)
                created = True
            _lifecycle_owner.queued = _lifecycle_owner.queued or queued
    # #2018: a Load or Reset moves the game epoch when it is requested, so a
    # running build stops even if the request is refused later. Outside
    # _owner_guard, which is a leaf lock.
    if created and str(kind) in ("restore", "reset"):
        bump_game_epoch(str(kind))
    return None


def claim_lifecycle_owner(kind, operation_id):
    """Claim the record for a path with no scope; the owner it meets, or None."""
    return _hold_lifecycle_owner(kind, str(operation_id), True)


def lifecycle_owner_ahead(operation_id):
    """The owner another id holds, or None; nothing is claimed."""
    return _hold_lifecycle_owner(None, str(operation_id), False)


def build_status_withheld():
    """#2015: whether a detached build's wait line is withheld from the game.

    It is while Load or Reset owns the lifecycle, and once one has released
    it to restart this process (``_restart_handoff``). An inline Reset (the
    one character setup runs) claims no owner and hands nothing over, so the
    game goes on with the line shown, as before.
    """
    # No lifecycle lock under the status lock: read the owner first, then the
    # handoff, which release_lifecycle_owner sets before it clears the owner.
    owner = _lifecycle_owner
    return (owner is not None and owner.kind in ("restore", "reset")) or _restart_handoff is not None


def claim_model_restore_owner(scope=None):
    """The model's Load holds the record only, never the turn's slot (#270 C5).

    Returns its id, or None when the slot is already set or another
    operation owns the record (the model's Load is then dropped).
    """
    global _model_owner_id
    operation_id = "model-%s" % uuid4()
    if scope is None:
        claimed = _hold_lifecycle_owner("restore", operation_id, True) is None
    else:
        with scope.lock:
            claimed = scope.supersession is None and _hold_lifecycle_owner(
                "restore", operation_id, True
            ) is None
    if not claimed:
        return None
    _model_owner_id = operation_id
    return operation_id


def model_restore_owner_id():
    return _model_owner_id


def _answer_lifecycle_followers(owner, followers, cause):
    for follower in followers:
        try:
            follower["answer"](cause, owner.kind)
        except Exception:
            # Presentational: a closed tab or pipe cannot hold the terminal.
            pass
        finally:
            follower["answered"] = True


def release_lifecycle_owner(operation_id, restarting=False, cause="restart",
                            keep_queued=False):
    """End the record at its owner's terminal, keyed by id (#270).

    A no-op when the record is absent or another id holds it, and with
    ``keep_queued`` while a queued record still has to run. Restarting
    answers every follower before ``terminal`` is set; otherwise the
    followers run again.
    """
    global _lifecycle_owner, _restart_handoff
    if operation_id is None:
        return False
    with _owner_guard:
        owner = _lifecycle_owner
        if (
            owner is None or owner.operation_id != str(operation_id)
            or (keep_queued and owner.queued)
        ):
            return False
        if restarting and owner.kind in ("restore", "reset"):
            _restart_handoff = owner.kind
        _lifecycle_owner = None
        followers = list(owner.followers)
        del owner.followers[:]
    if restarting:
        _answer_lifecycle_followers(owner, followers, cause)
    owner.terminal.set()
    return True


def answer_lifecycle_followers(cause):
    """Answer the followers still waiting, leaving the owner untouched."""
    with _owner_guard:
        owner = _lifecycle_owner
        if owner is None:
            return 0
        followers = list(owner.followers)
        del owner.followers[:]
    _answer_lifecycle_followers(owner, followers, cause)
    return len(followers)


def follow_lifecycle_owner(owner, kind, operation_id, answer):
    """Register one follower; None when ``owner`` has already ended."""
    follower = {
        "kind": str(kind),
        "operation_id": str(operation_id),
        "answer": answer,
        "answered": False,
    }
    with _owner_guard:
        if _lifecycle_owner is not owner:
            return None
        owner.followers.append(follower)
    return follower


def leave_lifecycle_owner(owner, follower):
    """Remove a follower; False once the owner's release has taken it."""
    with _owner_guard:
        kept = [item for item in owner.followers if item is not follower]
        if len(kept) == len(owner.followers):
            return False
        owner.followers[:] = kept
        return True


def lifecycle_follower_text(kind, cause, owner_kind=None):
    # A provider child starts by path without the project on sys.path.
    from utils.player_labels import restart_button_label

    labels = {"restore": "Load", "reset": restart_button_label(), "save": "Save"}
    label = labels.get(str(kind), "This request")
    if cause == "restart":
        return (
            "%s was not run: the earlier %s finished first and the game is "
            "restarting. Nothing was changed by this request; choose it again "
            "after the restart."
            % (label, labels.get(str(owner_kind), "Load"))
        )
    if cause == "quit":
        return (
            "%s was not run: Quit was chosen first. Nothing was changed by "
            "this request." % label
        )
    return (
        "%s was not run: the game stopped before it could run. Nothing was "
        "changed by this request." % label
    )


def open_live_turn_scope():
    """Open the sole live player-turn scope on the game thread."""
    global _active_scope
    with _scope_guard:
        if _active_scope is not None:
            raise RuntimeError("a live player-turn scope is already active")
        _active_scope = LiveTurnScope()
        return _active_scope


def get_live_turn_scope():
    with _scope_guard:
        return _active_scope


def mark_turn_reply_shown():
    """The current player turn's narration has reached the player."""
    scope = get_live_turn_scope()
    if scope is not None:
        scope.reply_shown = True


def get_live_provider_scope():
    """Accepted callback authority takes precedence only in its execution context."""
    return _executing_control_scope.get() or get_live_turn_scope()


def get_module_build_wait_scope(explicit_scope=None):
    """Use local build authority for the two waits in module generation."""
    from utils.openai_usage_tracker import get_module_build_usage_context

    for scope in (explicit_scope, _executing_control_scope.get()):
        build = scope.parent if isinstance(scope, AdvisoryProviderScope) else scope
        if isinstance(build, BuildProviderScope):
            return scope
    if get_module_build_usage_context() is not None:
        return None
    return get_live_provider_scope()


def _counting_scope():
    scope = get_live_provider_scope()
    return scope.parent if isinstance(scope, AdvisoryProviderScope) else scope


def mark_reply_accepted():
    """#2069 (OWNER D-TURN-1a): a reviewed reply's actions start to apply, so
    its required calls may pass the ceiling up to _ACCEPTED_HARD_BOUND. A build
    scope ignores it. No scope: nothing to mark."""
    scope = _counting_scope()
    if scope is not None:
        with scope.lock:
            scope.accepted = True


def clear_reply_accepted(reset_record=False):
    """#2069: a new draft (a #707 re-review pass, a kickoff attempt) is not
    an accepted reply. ``reset_record`` also resets the once-per-budget
    past-ceiling record."""
    scope = _counting_scope()
    if scope is not None:
        with scope.lock:
            scope.accepted = False
            if reset_record:
                scope.past_ceiling_logged = False


@contextmanager
def combat_execution_authority(invocation_claim=None):
    """Borrow caller authority or own an unowned combat entry through handoff.

    This is an in-memory lifetime boundary, not additional recovery state.
    Recursive combat callers must forward the yielded claim.
    """
    from core.combat.invocation import (
        InvocationSupersededError,
        begin_invocation,
        complete_invocation,
        require_current_invocation,
    )

    scope = get_live_turn_scope()
    owns_scope = scope is None
    owns_claim = invocation_claim is None
    if owns_scope:
        scope = open_live_turn_scope()
    engine_fault = False
    try:
        if scope.is_superseded():
            raise LiveProviderSuperseded("combat entry was superseded")
        if owns_claim:
            invocation_claim = begin_invocation("combat")
        if scope.is_superseded():
            raise LiveProviderSuperseded("combat entry was superseded")
        require_current_invocation(invocation_claim)
        yield invocation_claim
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except BaseException:
        engine_fault = True
        raise
    finally:
        if owns_claim and invocation_claim is not None:
            complete_invocation(invocation_claim)
        if owns_scope:
            if engine_fault:
                abort_live_turn_scope(scope=scope)
            else:
                finish_live_turn_scope(scope)
            scope.quiescent.wait()


def get_lifecycle_turn_scopes():
    """Return active and closing turn scopes in one authority snapshot."""
    with _scope_guard:
        scopes = []
        if _active_scope is not None:
            scopes.append(_active_scope)
        scopes.extend(
            scope for scope in _closing_scopes
            if scope is not _active_scope and not scope.quiescent.is_set()
        )
        return tuple(scopes)


def live_provider_policy(task_id):
    """Return the reviewed policy only while a live player-turn scope exists."""
    if get_live_provider_scope() is None:
        return False
    if task_id in _REQUIRED_TASK_IDS:
        return "required"
    if task_id in _ADVISORY_TASK_IDS:
        return "advisory"
    return False


def rolling_capture_io_lock(*, timeout_seconds=0):
    """Cross-process exclusion with Reset, outside the memory tree it removes."""
    from utils.path_transaction_lock import path_transaction_lock

    return path_transaction_lock(
        "data/.runtime_locks/rolling-capture", timeout_seconds=timeout_seconds,
    )


def reap_episode_captures(*, stop=False, timeout_seconds=None):
    """Drain capture workers only. Ordinary advisory scopes keep their own waits."""
    seal_diary = getattr(sys.modules.get("core.npc.companion_diary"), "seal_writes", None)
    if stop and seal_diary is not None:
        try:  # #1403: diary writes in flight end with the captures; never fails a Quit
            seal_diary()
        except Exception:
            pass
    stop_places = getattr(sys.modules.get("core.generators.finished_places"), "stop", None)
    if stop and stop_places is not None:
        try:  # #2577: it is asked again at the next start
            stop_places()
        except Exception:
            pass
    reap = getattr(sys.modules.get("core.npc.episode_capture"), "reap_capture_workers", None)
    if reap is not None:
        if timeout_seconds is None:
            return reap(before_epoch=None if stop else game_epoch())
        return reap(before_epoch=None if stop else game_epoch(), timeout_seconds=timeout_seconds)


def close_live_turn_scope(scope, *, completed_turn=False):
    """Close only the exact active scope supplied by its game thread."""
    global _active_scope
    with _scope_guard:
        if _active_scope is not scope:
            return
        with scope.lock:
            scope.controls_open = False
        children = scope.seal_advisory_scopes(completed_turn=completed_turn)
        # Captures keep their original parent for authority and spend, but their
        # executor owns their drain. Ordinary advisory work follows main's close.
        advisory_scopes = tuple(child for child in children if child.capture_epoch is None)
        if all(item is not scope for item in _closing_scopes):
            _closing_scopes.append(scope)
        _active_scope = None
    def publish_quiescence():
        for advisory_scope in advisory_scopes:
            advisory_scope.quiescent.wait()
        scope.phase = "QUIESCENT"
        scope.quiescent.set()
        with _scope_guard:
            _closing_scopes[:] = [
                item for item in _closing_scopes if item is not scope
            ]
    if all(item.quiescent.is_set() for item in advisory_scopes):
        publish_quiescence()
    else:
        threading.Thread(
            target=publish_quiescence,
            name="live-turn-advisory-reap",
            daemon=True,
        ).start()


def request_live_turn_supersession(kind, operation_id=None, scope=None, owner=False):
    """Fence the current live turn, optionally only if it is ``scope``."""
    from core.managers.status_manager import InternalProgress

    with _scope_guard:
        if scope is None:
            target_scope = _active_scope
        elif scope is _active_scope or any(
            item is scope for item in _closing_scopes
        ):
            target_scope = scope
        else:
            target_scope = None
        if target_scope is None:
            return None
    result = target_scope.request_supersession(kind, operation_id, owner)
    if result.get("accepted"):
        _safe_emit(_emit_working, InternalProgress("Applying your requested game control..."))
        _supersede_under_combat_fence(kind)
    return result


def _supersede_under_combat_fence(kind):
    """Fence combat's invocation generation for a Load, Reset or Exit.

    Serialize the fence with combat's mutation authority. A combat store
    that already owns the transition lock completes before acceptance is
    returned; every later store observes the superseded invocation.

    S8 (fail-fast): the lock wait has combat's own bound. Past it the
    generation is fenced anyway (it is in memory), and the restore takes
    the same lock again before it replaces any file.
    """
    from core.combat.invocation import supersede_invocations
    from core.managers.campaign_manager import _party_module_transition_lock
    from core.managers.combat_transaction import _COMBAT_WAIT_SECONDS

    with _party_module_transition_lock(timeout_seconds=_COMBAT_WAIT_SECONDS) as acquired:
        if acquired is None:
            _LOGGER.warning(
                "Combat fence busy for %.1f s; superseding without it", _COMBAT_WAIT_SECONDS
            )
        supersede_invocations(kind)


def request_lifecycle_turn_supersession(kind, operation_id=None, owner=False):
    """Atomically claim and seal every active/closing player-turn scope."""
    from core.managers.status_manager import InternalProgress

    requested_id = operation_id or str(uuid4())
    with _scope_guard:
        scopes = []
        if _active_scope is not None:
            scopes.append(_active_scope)
        scopes.extend(
            item for item in _closing_scopes
            if item is not _active_scope and not item.quiescent.is_set()
        )
        results = tuple(
            scope.request_supersession(kind, requested_id, owner) for scope in scopes
        )
    if any(result.get("accepted") for result in results):
        # Never acquire the status lock while holding the scope registry or a
        # scope lock. Ready admission takes those locks in the other direction.
        _safe_emit(_emit_working, InternalProgress("Applying your requested game control..."))
        _supersede_under_combat_fence(kind)
    return tuple(scopes), results


# --- Detached startup-welcome scope (issue #214) ---------------------------
# The off-thread startup welcome owns its OWN LiveTurnScope, deliberately NOT
# registered as _active_scope (the player-turn singleton would collide with
# open_live_turn_scope). This registry only makes that scope visible to the
# web action gate and the restore/reset handlers so Save/Load/Reset are never
# wrongly refused during a background welcome and can supersede + quiesce it.
_welcome_scope = None


def register_welcome_scope(scope):
    global _welcome_scope
    with _scope_guard:
        _welcome_scope = scope
        return scope


def get_active_welcome_scope():
    with _scope_guard:
        return _welcome_scope


def clear_welcome_scope(scope):
    """Clear only the exact registered welcome scope."""
    global _welcome_scope
    with _scope_guard:
        if _welcome_scope is scope:
            _welcome_scope = None


# --- Detached new-place announcement scope (#2021 J1b-2) ---------------------
# After a background build publishes, the DM's announcement of the new place
# runs on its own LiveTurnScope, registered here (not the player-turn
# singleton, and not the welcome's slot, since the two can overlap). Every
# place that reads the welcome scope reads this one too.
_announcement_scope = None


def register_announcement_scope(scope):
    global _announcement_scope
    with _scope_guard:
        _announcement_scope = scope
        return scope


def get_active_announcement_scope():
    with _scope_guard:
        return _announcement_scope


def clear_announcement_scope(scope):
    """Clear only the exact registered announcement scope."""
    global _announcement_scope
    with _scope_guard:
        if _announcement_scope is scope:
            _announcement_scope = None


def queue_live_save(execute, complete, operation_id=None, scope=None, cancel=None):
    """Queue one already-acknowledged Save for the game-thread boundary.

    Default scope stays the live player-turn singleton; #214 passes the
    detached welcome scope explicitly so welcome-boundary operations drain
    on the game thread before welcome quiescence."""
    scope = scope if scope is not None else get_live_turn_scope()
    if scope is None:
        return None
    requested_id = operation_id or str(uuid4())
    record = {
        "operation_id": requested_id,
        "execute": execute,
        "complete": complete,
        "cancel": cancel,
    }
    cancelled_by = None
    with scope.lock:
        if not scope.controls_open:
            if (
                scope.purpose == "travel_recovery" and scope.supersession
                and scope.supersession.get("kind") in {"restore", "reset", "quit", "web_exit"}
            ):
                cancelled_by = dict(scope.supersession)
            else:
                return None
        else:
            for pending in scope.pending_saves:
                if pending["operation_id"] == requested_id:
                    return requested_id
            scope.pending_saves.append(record)
    if cancelled_by is not None:
        _complete_cancelled_recovery_save(record, cancelled_by)
    return record["operation_id"]


def _complete_cancelled_recovery_save(record, cause):
    try:
        if record.get("cancel") is not None:
            record["cancel"](record["operation_id"], cause)
        else:
            record["complete"]((False, "Waiting Save cancelled by %s (%s)." % (
                cause["kind"], cause["operation_id"],
            )))
    except Exception:
        # Delivery failure cannot revive this Save or block quiescence.
        pass


def cancel_recovery_saves(scope):
    """Cancel only unstarted recovery Saves after an accepted lifecycle choice.

    #248 / D-248-1: a fault or elapsed wait cannot cancel a Save. Admission is
    sealed before callbacks and before quiescence; no snapshot of partial or
    replacement state is taken. Started records have already left this deque.
    """
    with scope.lock:
        supersession = scope.supersession
        if (
            scope.purpose != "travel_recovery"
            or not supersession
            or supersession.get("kind") not in {"restore", "reset", "quit", "web_exit"}
        ):
            return False
        scope.controls_open = False
        pending = list(scope.pending_saves)
        scope.pending_saves.clear()
        cause = dict(supersession)
    for record in pending:
        _complete_cancelled_recovery_save(record, cause)
    return True


def claim_destructive_operation(scope, kind, execute, complete,
                                operation_id=None, owner=False):
    """Atomically claim (or promote from player_acted) a destructive
    supersession AND append its executable record in ONE scope-lock
    transaction (#214: the seal can never split an accepted claim from its
    record; an accepted destructive operation always has a queued record).

    Returns {"status": "queued"|"conflict"|"closed", "kind", "operation_id"};
    a conflict with the lifecycle owner (#270) also carries "owner". With
    ``owner`` the queued record owns the lifecycle until its ``complete``.
    """
    record_id = str(operation_id or uuid4())
    with scope.lock:
        holder = _hold_lifecycle_owner(
            kind, record_id,
            owner and scope.controls_open and (
                scope.supersession is None
                or _can_promote_player_acted(scope.supersession, kind)
            ),
            queued=True,
        )
        if holder is not None:
            return {
                "status": "conflict",
                "kind": holder.kind,
                "operation_id": holder.operation_id,
                "owner": holder,
            }
        if not scope.controls_open:
            return {
                "status": "closed",
                "kind": "turn_complete",
                "operation_id": scope.operation_id,
            }
        existing = scope.supersession
        if existing is not None and not _can_promote_player_acted(existing, kind):
            # player_acted only cancels the welcome - the first destructive
            # request promotes past it; anything else is a real conflict.
            return {
                "status": "conflict",
                "kind": existing.get("kind"),
                "operation_id": existing.get("operation_id"),
            }
        scope.supersession = {"kind": str(kind), "operation_id": record_id}
        if owner:
            # #270 C4: every path that removes the record calls complete.
            def complete(outcome, _complete=complete):
                try:
                    _complete(outcome)
                finally:
                    release_lifecycle_owner(record_id)
        scope.pending_saves.append({
            "operation_id": record_id,
            "execute": execute,
            "complete": complete,
        })
        return {"status": "queued", "kind": str(kind),
                "operation_id": record_id}


def drain_live_saves(scope, *, seal=False):
    """Execute accepted Saves FIFO on the game thread, optionally sealing it."""
    drained = False
    while True:
        with scope.lock:
            cancelled = (
                scope.purpose == "travel_recovery" and scope.supersession
                and scope.supersession.get("kind") in {"restore", "reset", "quit", "web_exit"}
            )
            if not scope.pending_saves:
                if seal:
                    scope.controls_open = False
                return drained
            record = None if cancelled else scope.pending_saves.popleft()
        if cancelled:
            cancel_recovery_saves(scope)
            return drained
        control_scope = LiveTurnScope(
            operation_id=record["operation_id"], purpose="accepted_control",
            controls_open=False,
        )
        record["provider_scope"] = control_scope
        token = _executing_control_scope.set(control_scope)
        try:
            outcome = record["execute"]()
        except BaseException as exc:
            outcome = (False, "%s: %s" % (type(exc).__name__, exc))
        finally:
            # Synchronous provider calls have returned through their reap-finally
            # before the accepted callback completes. This is not a second turn
            # registry and must never replace or close the original turn scope.
            control_scope.phase = "QUIESCENT"
            control_scope.quiescent.set()
            _executing_control_scope.reset(token)
        try:
            record["complete"](outcome)
        except Exception:
            # Completion notification is presentational (a disconnected web
            # client makes socketio.emit raise); it must never stop the
            # drain or block the terminal's quiescence guarantee.
            pass
        drained = True


def finish_live_turn_scope(scope, *, completed_turn=True):
    """Drain accepted saves and publish game-thread quiescence."""
    from core.managers.status_manager import InternalProgress

    if scope.is_superseded():
        scopes = tuple(child for child in scope.seal_advisory_scopes() if child.capture_epoch is None)
        started = time.monotonic()
        while not all(item.quiescent.wait(0.1) for item in scopes):
            _safe_emit(
                _emit_working,
                InternalProgress("Finishing background character work safely (%d seconds elapsed)..."
                % max(1, int(time.monotonic() - started))),
            )
    drain_live_saves(scope, seal=True)
    close_live_turn_scope(scope, completed_turn=completed_turn)


def service_live_input_boundary():
    """Service accepted controls while the game thread is safely at input.

    Deliberately called outside best-effort presentation hooks: supersession
    must unwind the game, not become EOF or a swallowed status failure.
    """
    from utils.transient_filesystem import raise_if_save_stopped

    # A read-only save stop unwinds the game at the next input, the way
    # supersession does, even inside combat or a level-up (issue #654).
    raise_if_save_stopped()
    scope = get_live_turn_scope()
    if scope is None:
        return False
    if scope.is_superseded():
        raise LiveProviderSuperseded("input boundary was superseded")
    drained = drain_live_saves(scope, seal=False)
    if scope.is_superseded():
        raise LiveProviderSuperseded("input boundary was superseded")
    return drained


def abort_live_turn_scope(
    message="the game loop stopped before a safe save boundary",
    scope=None,
):
    """Close a failed engine scope without snapshotting a partial turn."""
    scope = scope if scope is not None else get_live_turn_scope()
    if scope is None or get_live_turn_scope() is not scope:
        return
    with scope.lock:
        scope.controls_open = False
        pending = list(scope.pending_saves)
        scope.pending_saves.clear()
    for record in pending:
        try:
            record["complete"]((False, message))
        except Exception:
            pass
    close_live_turn_scope(scope)


def _primitive_usage(response):
    from core.ai.api_client import usage_detail_counts

    usage = getattr(response, "usage", None)
    cached_tokens, reasoning_tokens = usage_detail_counts(usage)
    primitive = {
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
        "cached_tokens": cached_tokens,
        "reasoning_tokens": reasoning_tokens,
    }
    # #1289: Claude's prompt-cache writes, priced on their own; the key is
    # present only when there were some, so no other provider's usage changes.
    from core.ai.api_client import usage_cache_write_count

    cache_write_tokens = usage_cache_write_count(usage)
    if cache_write_tokens:
        primitive["cache_write_tokens"] = cache_write_tokens
    # Gemini's thinking and cached counts for the cost line; present only when
    # non-zero, so no other provider's usage changes.
    from core.ai.api_client import usage_gemini_pricing_counts

    primitive.update(usage_gemini_pricing_counts(usage))
    return primitive


def _success_envelope(response, request_kwargs):
    choice = response.choices[0]
    finish = getattr(choice, "finish_reason", None)
    if request_kwargs.get("task_id") == "T129":
        finish = getattr(finish, "value", finish)
    return {
        "kind": "success",
        "content": choice.message.content,
        "response_id": str(getattr(response, "id", "") or ""),
        "provider": str(getattr(response, "provider", "") or ""),
        "task_id": getattr(response, "task_id", None),
        "model": str(getattr(response, "model", "") or request_kwargs.get("model", "")),
        "finish_reason": str(finish or "unknown"),
        "usage": _primitive_usage(response),
        "usage_invocation_id": getattr(response, "_usage_invocation_id", None),
        "sent_messages": getattr(response, "sent_messages", None),
    }


def _http_status_of(original):
    """One coalescing HTTP-status read across provider SDK error shapes.

    openai: ``status_code`` (int) and a str ``code``; google.genai: an int
    ``code`` and no ``status_code``. Order: status_code, then the response's
    status_code, then ``code`` only when it is an int. No provider branch.
    """
    if original is None:
        return None
    for value in (
        getattr(original, "status_code", None),
        getattr(getattr(original, "response", None), "status_code", None),
        getattr(original, "code", None),
    ):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _structured_error_code(exc, original):
    """Provider error CODE from structured fields (never the message text).

    A code the game does not know, sent under a TYPE that is itself an account
    code (OpenAI: insufficient_quota), is read as that account code; the debug
    log keeps the code as it was sent.
    """
    from utils.provider_error_fields import _first_str
    from utils.provider_errors import QUOTA_ERROR_CODES

    code = None
    for item in (original, exc):
        if item is None:
            continue
        value = getattr(item, "code", None)
        if isinstance(value, str) and value:
            code = value
            break
        body = getattr(item, "body", None)
        if isinstance(body, dict):
            detail = body.get("error")
            detail = detail if isinstance(detail, dict) else body
            value = detail.get("code")
            if isinstance(value, str) and value:
                code = value
                break
    if (code or "").lower() not in QUOTA_ERROR_CODES:
        kind = _first_str(exc, "error_type") or _first_str(exc, "type")
        if kind and kind.lower() in QUOTA_ERROR_CODES:
            return kind
    return code


def _error_disposition(exc, original, status, error_code=None):
    """Classify from exception types/status/codes only; provider prose is never authority."""
    if type(exc).__name__ == "ProviderEmptyResponse":
        return "empty"
    from utils.provider_errors import gateway_play_refusal

    if any(gateway_play_refusal(item) for item in (original, exc) if item is not None):
        # #2072: the host's play-allowance backstop is never reissued.
        return "deterministic"
    if isinstance(error_code, str):
        from utils.provider_errors import QUOTA_ERROR_CODES

        if error_code.lower() in QUOTA_ERROR_CODES:
            # Out of funds arrives as a 429 like a rate limit, but no reissue
            # can pay the bill: hand it to the caller so the player is told.
            return "deterministic"
    if status in {408, 409, 429} or (
        isinstance(status, int) and 500 <= status < 600
    ):
        return "retryable_http"
    if isinstance(error_code, str) and error_code.lower() in _RETRYABLE_STREAM_ERROR_CODES:
        # A streamed Responses answer that FAILED after acknowledgment
        # carries its structured code in the terminal event instead of an
        # HTTP status; the same classes a status would make retryable.
        return "retryable_http"
    if isinstance(error_code, str) and error_code.lower() == _STREAM_ENDED_CODE:
        # #1981 S3: a stream that ended with no terminal event (Responses) or
        # no finish_reason (Chat) carries no answer: the provider went quiet
        # part-way, so it is retried as a silence is, never handed back as a
        # deterministic refusal.
        return "retryable_transport"
    cause = original if original is not None else exc
    cause_types = {base.__name__ for base in type(cause).__mro__}
    if cause_types.intersection(
        {
            "APITimeoutError",
            "APIConnectionError",
            "TimeoutException",
            "TransportError",
            "NetworkError",
        }
    ):
        return "retryable_transport"
    return "deterministic"


def _primitive_error(exc, request_kwargs):
    from utils.provider_errors import gateway_request_too_large, hosted_gateway_error

    original = getattr(exc, "original_error", None)
    status = _http_status_of(original)
    error_code = _structured_error_code(exc, original)
    headers = getattr(getattr(original, "response", None), "headers", None)
    retry_after = None
    if headers is not None:
        raw = headers.get("retry-after-ms")
        try:
            retry_after = float(raw) / 1000.0 if raw is not None else None
        except (TypeError, ValueError):
            retry_after = None
        if retry_after is None:
            raw = headers.get("retry-after")
            try:
                retry_after = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                retry_after = None
    disposition = _error_disposition(exc, original, status, error_code)
    # #2046: the typed fields the parent writes to the debug log (bounded,
    # never the message text); ``error_type`` is kept as a recorded fact.
    # Only an account type counts, and it is already in ``error_code``.
    try:
        from utils.provider_error_fields import error_fields

        fields = error_fields(exc, disposition)
    except Exception:
        # A logging aid never costs the envelope (or Route P's reissue rule,
        # which also builds one).
        fields = {}
    return {
        "kind": "error",
        "error_class": type(exc).__name__,
        "cause_class": type(original).__name__ if original is not None else None,
        # #2046: the cause's top package name (bounded), so the parent reads
        # an openai APIError as the in-process rule does.
        "cause_module": (
            (type(original).__module__ or "").split(".")[0][:40]
            if original is not None else None
        ),
        "error_code": error_code,
        "error_type": fields.get("type"),
        "hosted_gateway_response": hosted_gateway_error(exc),
        "hosted_gateway_request_too_large": gateway_request_too_large(exc),
        "error_fields": fields,
        "disposition": disposition,
        "provider": str(getattr(exc, "provider", "") or request_kwargs.get("_request_provider", "")),
        "model": str(getattr(exc, "model", "") or request_kwargs.get("model", "")),
        "task_id": getattr(exc, "task_id", None) or request_kwargs.get("task_id"),
        "http_status": int(status) if isinstance(status, int) else None,
        "retry_after": retry_after if retry_after is not None and retry_after >= 0 else None,
        "finish_reason": getattr(exc, "finish_reason", None),
    }


class _ChildPhaseWriter:
    """Writes one `P {json}` line per transport phase on the protocol stdout.

    The parent's reader thread turns these into the current phase shown to
    the player and recorded in the master log. A write failure means the
    parent is gone; the provider call itself is unaffected.
    """

    def __init__(self, protocol_stdout, started):
        self._out = protocol_stdout
        self._started = started
        self._lock = threading.Lock()

    def __call__(self, phase, detail=None):
        import json

        line = json.dumps(
            {
                "phase": str(phase),
                "t": round(time.monotonic() - self._started, 3),
                "detail": detail if isinstance(detail, (str, int, float)) else None,
            }
        )
        with self._lock:
            try:
                self._out.write(("P " + line + "\n").encode("ascii", "replace"))
                self._out.flush()
            except (OSError, ValueError):
                pass


class _HttpcoreTraceHandler(logging.Handler):
    """Maps httpcore's trace log lines to transport phases (observation only)."""

    def __init__(self, phase_emit):
        super().__init__(level=logging.DEBUG)
        self._emit = phase_emit

    def emit(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return
        for event, kind, pattern in _HTTPCORE_PEERS:
            if message.startswith(event):
                found = pattern.search(message)
                if found:
                    self._emit("peer", "%s:%s" % (kind, found.group(1)))
        for event, phase in _HTTPCORE_PHASES:
            if event in message:
                self._emit(phase)
                return


_LOAD_AHEAD_FLAG = "--load-ahead"


def _load_ahead(packages):
    """Import outside packages before the request is here. Nothing of the game:
    no config, no settings, no key. Returns the web client's certificates."""
    if packages == "gemini":
        from google import genai
        from google.genai import types  # noqa: F401
        return None
    if packages == "openai":
        # The SDK imports these two (and the types they need) on first use.
        import openai.resources.chat.completions  # noqa: F401
        import openai.resources.responses  # noqa: F401
    import httpcore  # noqa: F401
    import httpx

    return httpx.create_ssl_context()


def _child_main():
    """Private subprocess entry: provider call only, primitive IPC only."""
    request_kwargs = {}
    protocol_stdout = sys.stdout.buffer
    first = b""
    certificates = None
    if _LOAD_AHEAD_FLAG in sys.argv:
        # utils/capture/waiting_child.py: this child was started before its call.
        at = sys.argv.index(_LOAD_AHEAD_FLAG)
        packages = sys.argv[at + 1]
        del sys.argv[at:at + 2]
        try:
            certificates = _load_ahead(packages)
        except Exception:
            return 3
        protocol_stdout.write(b"R\n")
        protocol_stdout.flush()
        first = sys.stdin.buffer.read(1)
        if not first:
            return 0  # not needed, or the game is gone
    started = time.monotonic()
    phase = _ChildPhaseWriter(protocol_stdout, started)
    try:
        payload = first + sys.stdin.buffer.read()
        request = pickle.loads(payload)
        os.environ.update(request.get("environment") or {})
        messages = request["messages"]
        request_kwargs = request["request_kwargs"]
        correlation = request["correlation"]
        phase("payload_read", len(payload))
        null_stream = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = null_stream
        sys.stderr = null_stream
        trace_logger = logging.getLogger("httpcore")
        trace_logger.setLevel(logging.DEBUG)
        trace_logger.addHandler(_HttpcoreTraceHandler(phase))

        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        # #1681/#1682: the data root's config.py wins over the install folder's.
        from utils.data_root import apply_data_root_path
        # #1682: the parent passes the operator's --provider-gateway as argv.
        from utils.provider_gateway import take_from_argv
        take_from_argv(sys.argv)
        apply_data_root_path()
        # #1981 S3 (e) H2: each piece of the request body written, so the
        # parent's send bound cuts a stalled upload, never a moving one.
        from utils.openai_client import set_loaded_certificates, set_upload_progress

        set_upload_progress(lambda written: phase("upload", written))
        set_loaded_certificates(certificates)
        from core.ai import api_client

        response = api_client.create_completion(
            messages=messages,
            _phase_emit=phase,
            **request_kwargs,
        )
        envelope = _success_envelope(response, request_kwargs)
        phase("done")
    except BaseException as exc:
        envelope = _primitive_error(exc, request_kwargs)
        correlation = locals().get("correlation", {})
        phase(
            "failed",
            "%s: %s" % (
                envelope.get("cause_class") or envelope.get("error_class"),
                str(exc).replace("\n", " "),
            ),
        )
    envelope["correlation"] = correlation
    try:
        body = pickle.dumps(envelope, protocol=pickle.HIGHEST_PROTOCOL)
        protocol_stdout.write(("E %d\n" % len(body)).encode("ascii"))
        protocol_stdout.write(body)
        protocol_stdout.flush()
        return 0
    except BaseException:
        return 2


class _GenerationReader(threading.Thread):
    """Owns the child's stdout for one generation.

    Consumes `P` phase lines into the shared state as they arrive and keeps
    the framed final envelope. EOF (the child exited or was reaped) ends it;
    the parent never blocks on this thread while the child lives.
    """

    def __init__(self, stream, started):
        super().__init__(name="live-provider-reader", daemon=True)
        self._stream = stream
        self._generation_started = started
        self._lock = threading.Lock()
        self.phases = {}
        self.current = "spawned"
        # #1981: the last phase before "failed". A child that fails reports
        # "failed" last, so the billing class reads the phase it had reached.
        self.reached = "spawned"
        self.last_progress = None
        # #2090: the last stream event that is not progress (its kind and
        # offset), so a try that hangs on one names it.
        self.last_event = None
        # #1981 S3: the offset of the last event of any kind (progress or
        # not). Any typed event is a sign of life for the silence clock;
        # only progress moves the player's "working" line.
        self.last_activity = None
        # #1981 S3 (d): the longest silence the window clock saw: from
        # "sent" (or the first event) to each next event and to "done".
        self.longest_silence = None
        # #1981 S3 (e) H2: the offset of the last request-body piece written.
        self.last_upload = None
        self._quiet_mark = None
        self.detail = None
        self.endpoint = None
        # #1981 S3 (d) R2: the first TCP host and TLS name this try reached.
        self.peer = {}
        self.output = None
        self.finished = False
        # A child started ahead has its packages loaded.
        self.ready = False
        self._ended = threading.Event()

    def wait_ended(self, process, seconds):
        """Wait up to ``seconds``, or only until the answer is in and the child
        has exited: the pause between two looks must not add to every call."""
        if self._ended.wait(seconds) and process.poll() is None:
            try:
                process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                pass

    def _record(self, line):
        import json

        try:
            event = json.loads(line)
            name = str(event.get("phase"))
            offset = float(event.get("t"))
        except (ValueError, TypeError, AttributeError):
            # Evidence loss only (a malformed frame); the envelope protocol
            # and the provider call are unaffected. Logged, not swallowed.
            _provider_debug("LIVE_PROVIDER_PHASE_FRAME_UNREADABLE %r" % (line,))
            return
        with self._lock:
            if name == "endpoint":
                self.endpoint = event.get("detail")
                return
            if name == "peer":
                kind, _, host = str(event.get("detail") or "").partition(":")
                if kind in ("tcp", "tls") and host:
                    self.peer.setdefault(kind, host)
                return
            if name == "upload":
                # #1981 S3 (e) H2: a piece of the request body was written.
                # Not a phase and not a sign of life from the provider.
                self.last_upload = offset
                return
            if name == "event":
                self.last_event = {"kind": event.get("detail"), "t": offset}
                self.last_activity = offset
                self._quiet(offset)
                return
            if name == "sent" and self._quiet_mark is None:
                self._quiet_mark = offset
            elif name in ("acknowledged", "working", "receiving", "done"):
                self._quiet(offset)
            self.phases.setdefault(name, offset)
            self.current = name
            if name != "failed":
                self.reached = name
            self.detail = event.get("detail")
            if name in ("acknowledged", "working", "receiving"):
                self.last_progress = offset
                self.last_activity = offset

    def _quiet(self, offset):
        if self._quiet_mark is not None:
            gap = max(0.0, offset - self._quiet_mark)
            if self.longest_silence is None or gap > self.longest_silence:
                self.longest_silence = gap
        self._quiet_mark = offset

    def snapshot(self):
        with self._lock:
            return {
                "phases": dict(self.phases),
                "current": self.current,
                "reached": self.reached,
                "last_progress": self.last_progress,
                "last_event": self.last_event,
                "last_activity": self.last_activity,
                "longest_silence": self.longest_silence,
                "last_upload": self.last_upload,
                "detail": self.detail,
                "endpoint": self.endpoint,
                "peer": dict(self.peer),
            }

    def run(self):
        try:
            while True:
                line = self._stream.readline()
                if not line:
                    break
                if line.startswith(b"P "):
                    self._record(line[2:].decode("ascii", "replace"))
                elif line == b"R\n":
                    self.ready = True
                elif line.startswith(b"E "):
                    try:
                        length = int(line[2:].strip())
                    except ValueError:
                        break
                    body = self._stream.read(length)
                    if len(body) == length:
                        self.output = body
                    break
        except (OSError, ValueError):
            pass
        finally:
            self.finished = True
            self._ended.set()


WAIT_PURPOSES = frozenset({
    "character_setup", "adventure_choice", "starting_location", "level_up", "combat", "turn",
    "adventure_check",
})


def wait_purpose(task_id, override=None):
    """What a waiting model call is for (#1271): from its task id, unless the
    caller names a known purpose (#1422 F2: T092 also writes the adventure menu)."""
    if override in WAIT_PURPOSES:
        return override
    if task_id in ("T092", "T124"):
        return "character_setup"
    if task_id == "T093":
        return "starting_location"
    if task_id in _LEVEL_UP_TASK_IDS:
        return "level_up"
    if task_id in _COMBAT_TASK_IDS:
        return "combat"
    return "turn"


def _emit_working(message):
    from utils.capture.review_restart import active
    if active():
        return
    from core.managers.status_manager import status_manager

    status_manager.update_status(message, True)


def _close_process_streams(process):
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _terminate_process(process, reader=None, *, bounded=False):
    """Terminate, hard-kill if needed, wait, drain the reader, close handles.

    The child's stdout belongs to the generation reader, never to
    communicate(): once the child is dead the reader sees EOF and ends, and
    whatever final envelope it captured is returned.
    """
    try:
        if bounded:
            if process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=0.5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if reader is not None:
                reader.join(timeout=0.5)
                return reader.output
            return None

        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        soft_deadline = time.monotonic() + 5.0
        while process.poll() is None and time.monotonic() < soft_deadline:
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass

        while process.poll() is None:
            try:
                process.kill()
            except OSError:
                if process.poll() is None:
                    time.sleep(0.05)
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass

        if reader is not None:
            reader.join()
            return reader.output
        return None
    finally:
        _close_process_streams(process)


def _reap_stalled_capture_transport(process, reader, writer):
    """Own a capture transport after its foreground teardown budget expires."""
    while process.poll() is None:
        try:
            process.kill()
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            time.sleep(0.05)
    reader.join()
    writer.join()


def _start_child(packages=None, environment=None):
    """One provider child; with ``packages`` it loads those and then waits."""
    from utils.provider_gateway import child_argv

    argv = [sys.executable, os.path.abspath(__file__), "--provider-child"]
    if packages:
        argv += [_LOAD_AHEAD_FLAG, packages]
    return subprocess.Popen(
        child_argv(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=os.getcwd(),
        env=environment,
    )


def _start_waiting_child(packages):
    from utils.capture import waiting_child

    process = _start_child(packages, waiting_child.environment())
    reader = _GenerationReader(process.stdout, time.monotonic())
    reader.start()
    return process, reader


def _feed_request(request_stdin, request_payload, restart=None):
    """Deliver one generation's request on its own pipe, then close it.

    Written by its own thread on a pipe communicate() never sees:
    communicate(input=..., timeout=...) registers stdin for writing only on
    the call that carries `input`, so a 250 ms poll with the payload
    part-written (any request over the pipe buffer whose child has not
    drained it yet) left the remainder unsent forever (d3c4cbf9). The pipe
    and payload arrive as arguments, never through a closure the next
    generation could rebind (#428). The writer blocks only while the child
    drains; a dead child breaks the pipe and releases it.
    """
    try:
        # The pipe writer has its own thread and no inherited ContextVar.
        if restart is not None and (restart.scope.is_superseded() or
                                    time.monotonic() >= restart.deadline):
            return
        request_stdin.write(request_payload)
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            request_stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass


def phase_status_line(provider_name, attempt, state, elapsed, generation_elapsed=None,
                      max_attempts=None):
    """The player's wait line (#1981, the note's form): the provider, how
    long, which try of how many, and that the turn is safe. The phase decides
    only whether the provider has the turn yet; the phase detail (connecting,
    acknowledging, last activity) stays in the log. ``elapsed`` is the logical
    call's age. ``generation_elapsed`` is kept for callers; it is not shown.
    """
    seconds = max(1, int(elapsed))
    shown = "%d min" % (seconds // 60) if seconds >= 120 else "%d s" % seconds
    # #1981: a call with one try shows no count ("try 1 of 1" says nothing).
    count = (
        None if max_attempts == 1
        else "try %d of %d" % (attempt, max_attempts) if max_attempts
        else "try %d" % attempt
    )
    current = state.get("current") if state else None
    progress = state.get("last_progress") if state else None
    if (
        current in _WORKING_STATUS_PHASES
        and progress is not None
        and generation_elapsed is not None
        and generation_elapsed - float(progress) <= _WORKING_LINE_SECONDS
    ):
        # #1981 S3 (W2): the model is writing or thinking out loud, which
        # tells a streaming provider from a silent one.
        line = "%s is working on your turn (%s)." % (
            provider_name, shown if count is None else "%s, %s" % (shown, count),
        )
        line = line[:1].upper() + line[1:]
    elif current in _AFTER_SEND_STATUS_PHASES:
        line = "%s has your turn; waiting for its reply (%s)." % (
            provider_name, shown if count is None else "%s, %s" % (shown, count),
        )
        line = line[:1].upper() + line[1:]
    elif count is None:
        line = "Waiting for %s, %s." % (provider_name, shown)
    else:
        line = "Waiting for %s, %s (%s)." % (provider_name, shown, count)
    return line + " Your turn is safe."


_AFTER_SEND_STATUS_PHASES = frozenset({"sent", "acknowledged", "working", "receiving", "done"})
# #1981 S3 (W2): progress within this many seconds shows "is working on your
# turn" (the heartbeat's own period).
_WORKING_STATUS_PHASES = frozenset({"working", "receiving"})
_WORKING_LINE_SECONDS = 10.0


def _safe_emit(emit, message):
    """Presentational status failure must not interrupt provider ownership."""
    try:
        emit(message)
    except Exception:
        pass


def _check_live_authority(scope, authority_check=None):
    """Check caller authority without acquiring a scope or filesystem lock.

    The optional callback must perform a non-waiting observation: False means
    superseded; OSError means unreadable, never evidence of supersession.
    """
    if scope is not None and scope.is_superseded():
        raise LiveProviderSuperseded("live player turn superseded")
    if authority_check is not None:
        current = authority_check()
        if current is False:
            raise LiveProviderSuperseded("live request authority superseded")
        if current is not True:
            raise OSError("Live request authority observation is unavailable")


def _interruptible_wait(seconds, scope, message, emit=None, authority_check=None):
    from utils.transient_filesystem import raise_if_save_stopped

    emit = emit if emit is not None else _emit_working
    from utils.capture.review_restart import current
    review = current.get()
    deadline = time.monotonic() + max(0.0, float(seconds))
    if review and review.stock:
        deadline = min(deadline, review.deadline)
    next_emit = 0.0
    while True:
        # A wait that retries a save must not outlast a read-only save stop:
        # no save can succeed until the session ends (issue #654).
        raise_if_save_stopped()
        try:
            _check_live_authority(scope, authority_check)
        except OSError:
            # Do not infer cancellation from an unreadable authority file.
            # The next generation cannot start until its own check succeeds.
            pass
        if review:
            review.check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if isinstance(scope, AdvisoryProviderScope) and scope.capture_epoch is not None:
            _safe_emit(emit, message() if callable(message) else message)
            scope.sealed.wait(min(0.05, remaining))
        else:
            now = time.monotonic()
            if now >= next_emit:
                _safe_emit(emit, message() if callable(message) else message)
                next_emit = now + _HEARTBEAT_SECONDS
            time.sleep(min(_STOP_POLL_SECONDS, remaining))


def _wait_for_live_authority(scope, authority_check=None):
    """#311: wait outside locks/provider calls without losing pending memory."""
    from core.managers.status_manager import InternalProgress

    while True:
        try:
            _check_live_authority(scope, authority_check)
            return
        except OSError:
            _interruptible_wait(
                0.25, scope,
                InternalProgress("Checking the current adventure before recording companion memory..."),
                authority_check=authority_check,
            )


def _delay_for_error(envelope, failure_count):
    retry_after = envelope.get("retry_after")
    if isinstance(retry_after, (int, float)) and retry_after >= 0:
        return float(retry_after)
    # A retryable 4xx (408/409, a 429 without a quota code) takes the normal
    # backoff unless the provider sent Retry-After; a flat 60 s per reissue
    # hung the turn (#1342). Deterministic 4xx never reach here (#240).
    # Exponent capped at 4: 0.5 * 2**4 already equals _MAX_BACKOFF_SECONDS,
    # and an unbounded count overflows float at 2**1024 (#284 review C3-1).
    base = min(
        _MAX_BACKOFF_SECONDS,
        0.5 * (2 ** max(0, min(failure_count - 1, 4))),
    )
    return random.uniform(base * 0.75, base)


def _synthesized_envelope(error_class, task_id, request_kwargs, operation_id,
                          generation):
    """Envelope for a generation the parent reaped without a child reply.

    The request may already have reached the provider, so the generation is
    marked billing=possible for the master log (#284 cost visibility).
    """
    return {
        "kind": "error",
        "error_class": error_class,
        "cause_class": None,
        "error_code": None,
        "disposition": "retryable_transport",
        "provider": str(request_kwargs.get("_request_provider", "") or ""),
        "model": str(request_kwargs.get("model", "") or ""),
        "task_id": task_id,
        "http_status": None,
        "retry_after": None,
        "billing": "possible",
        "correlation": {
            "operation_id": operation_id,
            "generation": generation,
        },
    }


def _spend_is_build(scope):
    """#2033: a module build's generation for the session cost line: the
    scope, or one it hangs from, is an in-game build's scope or carries
    ``spend_build`` (the build's follow-up announcement). Read from the scope
    object, so it holds after the announcement registry was cleared. Never
    raises."""
    try:
        seen = 0
        while scope is not None and seen < 16:
            if isinstance(scope, BuildProviderScope) or getattr(scope, "spend_build", False) is True:
                return True
            scope = getattr(scope, "parent", None)
            seen += 1
    except Exception:
        pass
    return False


def _spend_provider(request_provider):
    """The session cost line's provider kind (#1388): OpenAI and Claude are priced.
    Legacy runs on the OpenAI API with the same key, so it counts as openai."""
    if request_provider in ("openai", "legacy"):
        return "openai"
    if request_provider == "gemini":
        return "gemini"
    if request_provider == "claude":
        # #1289: priced from the catalog's Claude entries (D10).
        return "claude"
    return "local"


def _billing_phase(envelope):
    """The phase a failed generation had reached (#1981): never "failed"."""
    return envelope.get("reached_phase") or envelope.get("last_phase")


def _is_billed_failure(envelope):
    """True when a failed generation was likely charged in full (#1342)."""
    if envelope.get("disposition") == "empty" or envelope.get("error_code") == "runaway_output":
        return True
    return _billing_phase(envelope) in _BILLED_PHASES


_DEADLINE_ERROR_CLASSES = frozenset(
    {"ProviderChildGenerationBackstop", "ProviderChildAcknowledgeBackstop"}
)
_DEADLINE_CAUSE_CLASSES = frozenset({"APITimeoutError", "ReadTimeout"})


def _is_ladder_silence(envelope):
    """#1981 S3: a failed try the ladder counts as a silence: the parent cut
    it (its window or the per-try wall), the stream ended with no terminal
    event, or the child's own read timeout ran out after the request was
    delivered. Typed fields only."""
    if envelope.get("error_class") in _DEADLINE_ERROR_CLASSES:
        return True
    if str(envelope.get("error_code") or "").lower() == _STREAM_ENDED_CODE:
        return True
    return (
        envelope.get("cause_class") in _DEADLINE_CAUSE_CLASSES
        and _billing_phase(envelope) in _AFTER_SEND_STATUS_PHASES
    )


def _is_fast_error(envelope):
    """#1981 S3 (e), plan 12.2: a failed try the ladder resends quickly: an
    HTTP 5xx, 408, 409 or 429 (a Retry-After over the cap has already ended
    the call), a failed stream with a server or rate-limit code, or a
    connection the provider library could not make or keep (refused, reset).
    Not a silence, not a runaway answer, not the game's own child failing.
    Typed fields only."""
    if _is_ladder_silence(envelope):
        return False
    disposition = envelope.get("disposition")
    if disposition == "retryable_http":
        return str(envelope.get("error_code") or "").lower() != "runaway_output"
    return disposition == "retryable_transport" and bool(envelope.get("cause_class"))


def _is_stalled_failure(envelope):
    """#1981: a deadline that ran out after the request was delivered and
    before any answer. The provider may be working (a local model evaluating
    a long prompt) or never acknowledged it; either way the reissue costs a
    full deadline, so it is bounded like a billed one, not like a refusal."""
    return _billing_phase(envelope) in _PRE_ACK_PHASES and (
        envelope.get("error_class") in _DEADLINE_ERROR_CLASSES
        or envelope.get("cause_class") in _DEADLINE_CAUSE_CLASSES
    )


def _spend_usage(usage):
    """#2035: the usage the session cost line is given, on both routes (Route P
    through _route_p_spend_usage). A reply with no prompt and no completion
    count (none carried: _primitive_usage fills zeros) is unpriced, never
    priced at $0; only those two counts are read, as they are what the price
    uses (a total, cached or reasoning count alone does not make it priced).
    The envelope's own usage dict is left as it is."""
    if not isinstance(usage, dict):
        return None
    if not (usage.get("prompt_tokens") or usage.get("completion_tokens")):
        return None
    return usage


def _record_unused_generation(
    output, phase_state, frozen_kwargs, operation_id, generation, build=False,
    current_turn_only=False,
):
    """Count a generation whose result is not used (#1435): superseded, or
    dropped on an unreadable authority. A completed answer is a call; one
    stopped in a billed phase (#1342) is possibly billed. Never raises."""
    try:
        from utils.session_spend import record_generation, record_possibly_billed

        envelope = None
        if output:
            try:
                envelope = pickle.loads(output)
            except (EOFError, pickle.PickleError, ValueError, TypeError):
                envelope = None
        envelope = envelope if isinstance(envelope, dict) else {}
        if (
            envelope.get("correlation") == {"operation_id": operation_id, "generation": generation}
            and envelope.get("kind") == "success"
            and isinstance(envelope.get("content"), str)
            and bool(envelope["content"].strip())
            and isinstance(envelope.get("usage"), dict)
        ):
            record_generation(
                frozen_kwargs.get("model"),
                _spend_usage(envelope["usage"]),
                provider=_spend_provider(frozen_kwargs.get("_request_provider")),
                turn_key=operation_id,
                build=build,
                current_turn_only=current_turn_only,
            )
            return
        probe = {
            "last_phase": (phase_state or {}).get("current"),
            "reached_phase": (phase_state or {}).get("reached"),
            "disposition": envelope.get("disposition"),
            "error_code": envelope.get("error_code"),
        }
        if _is_billed_failure(probe):
            record_possibly_billed(turn_key=operation_id, build=build, current_turn_only=current_turn_only)
    except Exception:
        pass


def _outage_class(envelope):
    """#2090: the connection class of a try that found the provider
    unavailable, or None. Typed only: an HTTP 5xx or 408, or a failed
    connection on which nothing was sent."""
    from utils.provider_errors import connection_class

    status = envelope.get("http_status")
    cls = connection_class(envelope)
    if cls == "service_error" and isinstance(status, int) and (status >= 500 or status == 408):
        return cls
    if (cls == "no_connection" and envelope.get("cause_class")
            and _billing_phase(envelope) in ("connecting", "connected", "secured")):
        return cls
    return None


def _limit_envelope(error_class, task_id, request_kwargs):
    """Terminal envelope for a #1342 bound; classified non-retryable upstream."""
    return {
        "kind": "error",
        "error_class": error_class,
        "cause_class": None,
        "error_code": error_class,
        "disposition": "deterministic",
        "provider": str(request_kwargs.get("_request_provider", "") or ""),
        "model": str(request_kwargs.get("model", "") or ""),
        "task_id": task_id,
        "http_status": None,
        "retry_after": None,
    }


def _log_generation(task_id, frozen_messages, envelope, started):
    """Evidence only: one master-log line per terminal envelope (#284)."""
    try:
        from utils.api_logger import log_live_provider_envelope

        sent = envelope.get("sent_messages") if isinstance(envelope, dict) else None
        log_live_provider_envelope(
            task_id,
            sent if isinstance(sent, list) else frozen_messages,
            envelope,
            latency_seconds=time.monotonic() - started,
        )
    except Exception:
        # Evidence loss only; api_logger counts its own append failures.
        pass


def _reconstruct_response(envelope):
    from core.ai.api_client import _NormalizedResponse

    response = _NormalizedResponse(
        content=envelope["content"],
        usage_dict=envelope["usage"],
        model=envelope.get("model", ""),
        response_id=envelope.get("response_id", ""),
        finish_reason=envelope.get("finish_reason", "unknown"),
        provider=envelope.get("provider", ""),
        task_id=envelope.get("task_id"),
        raw_response={
            "liveProviderCorrelation": dict(envelope["correlation"]),
            "liveProviderPhases": dict(envelope.get("phases") or {}),
        },
        usage_invocation_id=envelope.get("usage_invocation_id"),
    )
    sent = envelope.get("sent_messages")
    if isinstance(sent, list):
        response.sent_messages = sent
    return response


def _provider_debug(message):
    """Provider-call diagnostics stay in the debug log: a console warning can
    land in the headless player stream (#233, #1545). File only (#1981): a
    debug record also reached the terminal console, which has no level."""
    try:
        from utils.enhanced_logger import file_only

        file_only(message, category="ai_routing")
    except Exception:
        pass


_SHARED_QUIET_RETRY_TASKS = frozenset({"T067", "T065"})


def _quiet_retry_category(envelope):
    """#2046: the quiet-retry category of a child's error envelope, or None."""
    try:
        from utils.provider_errors import quiet_retry_category

        return quiet_retry_category(envelope)
    except Exception:
        return None


def _second_quiet_retry(first, now):
    """#2164: may this call make its second quiet retry? Only when the first
    failure's and the quiet retry's typed codes are both invalid_prompt."""
    try:
        from utils.provider_errors import second_quiet_retry_code

        return bool(
            second_quiet_retry_code((first or {}).get("error_code"))
            and second_quiet_retry_code((now or {}).get("error_code"))
        )
    except Exception:
        return False


def _claim_quiet_retry(scope, task_id):
    """#2046: may this call make its one quiet retry? T067 and T065 in the
    player's turn share one per turn (a test-and-set on the turn scope); every
    other call, and T067 outside a player turn (the welcome, an announcement),
    has its own, which the caller holds as its own flag. A roll settle and a
    level-up answer run their own tasks, so each has its own one."""
    if task_id in _SHARED_QUIET_RETRY_TASKS:
        turn = scope.parent if isinstance(scope, AdvisoryProviderScope) else scope
        if (
            turn is not None
            and not isinstance(turn, BuildProviderScope)
            and turn is get_live_turn_scope()
        ):
            return turn.claim_shared_quiet_retry()
    return True


def record_provider_failure(scope):
    """Charge the failure to the dispatch owner, even after a turn change."""
    if isinstance(scope, AdvisoryProviderScope):
        scope = scope.parent
    if isinstance(scope, LiveTurnScope):
        try:
            scope.provider_failed.set()
        except Exception:
            # Missing/unreadable evidence must inhibit restart, not the fallback.
            scope.provider_failed = None


def call_live_provider(
    task_id,
    messages,
    request_kwargs,
    *,
    policy="required",
    scope=None,
    status_emit=None,
    authority_check=None,
    purpose=None,
    creator_deadline=None,
):
    """Run one frozen selected request under its required/advisory policy.

    ``scope`` lets a detached caller (the off-thread startup welcome) supply
    its own cancellable LiveTurnScope instead of the global player-turn
    singleton; existing callers pass nothing and behave byte-identically.
    ``status_emit`` routes liveness/heartbeat messages to a caller-owned sink
    (the non-input-locking welcome status channel) instead of the global
    input-locking status manager.
    ``authority_check`` optionally observes the completion epoch in the parent,
    outside locks. It is never serialized into the provider request.
    ``purpose`` names what the player is waiting for when the task id alone
    cannot (#1422 F2); an unknown value falls back to the task id's purpose.
    """
    shown = {}
    try:
        return _call_live_provider(
            task_id, messages, request_kwargs, policy=policy, scope=scope,
            status_emit=status_emit, authority_check=authority_check,
            purpose=purpose, shown=shown, creator_deadline=creator_deadline,
        )
    except LiveProviderSuperseded:
        raise
    except Exception:
        record_provider_failure(shown.get("scope", scope))
        raise
    finally:
        # #2021 J1b-2: a child that was never started was never sent.
        end_build_attempt(shown.pop("build_attempt", None), sent=False)
        _restore_covered_status(shown)


def _restore_covered_status(shown):
    """#1088: when the call's own publication still shows, put back the line
    its progress covered, with no wait record. A newer status, a line another
    call owned, or a superseded scope is left alone."""
    record = shown.get("record")
    scope = shown.get("scope")
    if record is None or shown.get("prior_wait") is not None:
        return
    if scope is not None and scope.is_superseded():
        return
    try:
        from core.managers.status_manager import status_manager

        if status_manager.get_status_detail()[2] is not record:
            return
        before = shown.get("before")
        if before is None:
            # No line was shown: drop only this call's record from the caller's line.
            status_manager.publish_wait(None)
        elif before[2] is None or before[2] is shown.get("initial"):
            status_manager.update_status(before[0], before[1])
    except Exception:
        pass


def _call_live_provider(
    task_id,
    messages,
    request_kwargs,
    *,
    policy,
    scope,
    status_emit,
    authority_check,
    purpose,
    shown,
    creator_deadline=None,
):
    """call_live_provider's body; ``shown`` records the status it published (#1088)."""
    from core.managers.status_manager import InternalProgress

    if task_id not in _LIVE_TASK_IDS:
        raise ValueError("task is outside the reviewed live provider allowlist")
    if policy not in {"required", "advisory"}:
        raise ValueError("live provider policy must be required or advisory")
    expected_policy = "required" if task_id in _REQUIRED_TASK_IDS else "advisory"
    if policy != expected_policy:
        raise ValueError(
            "%s is classified %s, not %s" % (task_id, expected_policy, policy)
        )
    creator_check = task_id == "T129"
    if creator_check and creator_deadline is None:
        raise ValueError("Creator casting check requires a deadline")
    scope = scope if scope is not None else get_live_provider_scope()
    shown["scope"] = scope
    emit = status_emit if status_emit is not None else _emit_working
    completion_required = bool(
        isinstance(scope, AdvisoryProviderScope)
        and scope.completion_required
    )
    background_capture = completion_required and scope.capture_epoch is not None
    bounded_cleanup = creator_check or background_capture
    if background_capture or (completion_required and task_id == "T105"):
        # The request-local batch owns player-facing progress. Per-child transport
        # details remain developer-only so parallel workers cannot race narration.
        emit = lambda _message: None
    # The card shown after a silence, also the wait line until that try's
    # first stream event.
    ladder_line = {"text": None, "attempt": None}
    tick_line = getattr(scope, "tick_line", None)
    if tick_line and status_emit is not None:
        # #214: the welcome channel keeps its own line on every tick; the
        # provider's wait line (it "has your turn", a try count) is not shown
        # where the player can already act. A clear ("") passes as it is.
        # #1981 S3 (owner, F-c5): the attempt card is the welcome's wait line
        # too, so the player sees each new try there.
        owned_sink = emit

        def emit(message):
            if message and message == ladder_line["text"]:
                return owned_sink(message)
            return owned_sink(tick_line if message else message)
    operation_id = scope.operation_id if scope is not None else str(uuid4())
    spend_build = _spend_is_build(scope)
    frozen_messages = copy.deepcopy(messages)
    frozen_kwargs = copy.deepcopy(request_kwargs)
    single_attempt = frozen_kwargs.get("_single_attempt", False)
    if frozen_kwargs.get("_request_provider") == "lmstudio":
        from utils.build_inputs import request_local_endpoint

        # Local/Custom also has request-owned connection settings. Re-reading
        # them in each fresh child can change the endpoint, credential or model
        # after dispatch (or on a retry), despite the pinned provider ID. Keep
        # the resolved settings on the private stdin pipe only, never in capture
        # records, process arguments or environment variables (#557).
        # #2018: inside a build, its URL and model are the ones it started on.
        frozen_kwargs["_request_local_endpoint"] = copy.deepcopy(
            request_local_endpoint()
        )
    from utils.capture.review_restart import current
    review = current.get()
    owner = getattr(getattr(scope, "parent", scope), "restart_owner", None)
    if isinstance(owner, int) and (threading.get_ident() != owner or not review or not review.stock):
        raise LiveProviderSuperseded("provider work outside the restarting review")
    if review is not None:
        frozen_messages, frozen_kwargs = review.packet(task_id, scope, frozen_messages, frozen_kwargs)
    restart = review if review and review.stock else None
    if restart:
        single_attempt = bounded_cleanup = True
    wizard_task = task_id in _WIZARD_TASK_IDS
    # The start's check of the adventures: no turn runs and nothing is typed
    # yet, so its waits are told as setup's are (names, never timeouts).
    purpose = wait_purpose(task_id, purpose)
    setup_line = wizard_task or purpose == "adventure_check"
    # The per-generation transport deadline is the REISSUE TRIGGER, never a
    # terminal (#193 B2-iii). It is set for every provider; each adapter
    # translates it (OpenAI-compatible: request option with SDK retries
    # zeroed; Gemini: http_options timeout). The task-level exclusion for
    # plain-advisory T105/T112 is unchanged (D-VS-3). Every deadline carries
    # the bounded connect (#557); Gemini reads only its read/total value.
    import httpx

    level_up_task = task_id in _LEVEL_UP_TASK_IDS
    # #1981: every other task, the plain-advisory T105/T112 included (one
    # attempt, dropped as before), takes its connection class's deadline.
    request_provider = frozen_kwargs.get("_request_provider")
    request_chars = prompt_chars(frozen_messages)
    request_base_url = (
        local_base_url(frozen_kwargs) if request_provider == "lmstudio" else None
    )
    request_deadline = class_deadline(
        request_provider, request_chars, request_base_url,
        frozen_kwargs.get("reasoning_effort"), model=frozen_kwargs.get("model"),
    )
    def check_creator_time():
        if not creator_check:
            return
        from core.nql.apply import engine_stop_check
        from utils.transient_filesystem import raise_if_save_stopped

        raise_if_save_stopped()
        stop_check = engine_stop_check.get()
        if stop_check is not None:
            stop_check()
        if time.monotonic() >= creator_deadline:
            raise LiveProviderUnavailable(task_id, {"error_class": "deadline"})

    if creator_check:
        check_creator_time()
        frozen_kwargs["timeout"] = httpx.Timeout(
            creator_deadline - time.monotonic(), connect=_CONNECT_SECONDS,
        )
    elif level_up_task:
        frozen_kwargs["timeout"] = httpx.Timeout(
            _LEVEL_UP_BACKSTOP_SECONDS, connect=_CONNECT_SECONDS
        )
    elif wizard_task and not completion_required and request_provider in ("openai", "claude"):
        frozen_kwargs["timeout"] = httpx.Timeout(
            _WATCHDOG_SECONDS,
            read=_WIZARD_READ_INACTIVITY_SECONDS,
            connect=_CONNECT_SECONDS,
        )
    elif wizard_task and not completion_required:
        frozen_kwargs["timeout"] = httpx.Timeout(
            _WATCHDOG_SECONDS, connect=_CONNECT_SECONDS
        )
    else:
        frozen_kwargs["timeout"] = httpx.Timeout(
            request_deadline, connect=_CONNECT_SECONDS
        )
    local_silent_task = (
        request_provider == "lmstudio"
        and task_id in _LOCAL_SILENT_TASK_IDS
        and not completion_required
    )
    failure_count = 0
    runaway_trips = 0
    # #2046: the envelope of a declined or unanswered generation whose one
    # quiet retry is pending or spent (the failure the caller sees if the
    # retry cannot be sent).
    quiet_envelope = None
    quiet_pending = False
    # #2164: the quiet retries this call has made (a second only for invalid_prompt twice).
    quiet_retries = 0
    # #1587: every claim of an advisory, reissues included, keeps the reserve. A
    # maintenance scope runs no required call, so it has nothing to keep.
    reserve = (
        _REQUIRED_RESERVE
        if policy == "advisory"
        and getattr(getattr(scope, "parent", scope), "purpose", None) != "maintenance"
        else 0
    )
    billed_reissues = 0
    free_reissues = 0
    silent_reissues = 0
    # #2090: this call's claimed tries, and how many found the provider
    # unavailable (an HTTP 5xx or 408, or no connection to send on).
    claimed_tries = 0
    outage_tries = 0
    last_silent = False
    # #1981: the bucket the last failure was counted in ("billed", "free" or
    # #2090 "silent").
    last_bucket = {"kind": None}
    logical_started = time.monotonic()
    notices_shown = set()
    # #1981 S3: the silent-provider ladder: this call's windows, the sends it
    # may make, and the silences met so far (the window index).
    windows = (
        None if (creator_check or single_attempt)
        else ladder_windows(task_id, request_provider, frozen_kwargs.get("reasoning_effort"),
                            model=frozen_kwargs.get("model"), advisory=policy == "advisory")
    )
    # #2577: a call with a limit of its own ends there, whatever it is doing. A
    # local model has none: it is as fast as the player's machine.
    whole_call = None if request_provider == "lmstudio" else _WHOLE_CALL_SECONDS.get(task_id)
    call_ends = None if whole_call is None else logical_started + whole_call
    optional_total = _OPTIONAL_LADDER_TOTAL_SECONDS if whole_call is None else whole_call
    optional_deadline = None
    if windows is not None and policy == "advisory":
        # An optional call: only the windows that start inside its bound, so
        # the try count it shows is one it can reach.
        optional_deadline = logical_started + optional_total
        kept, start = [], 0
        for each in windows:
            if start >= optional_total:
                break
            kept.append(each)
            start += each
        windows = tuple(kept)
    sends_cap = (
        None if windows is None
        else len(windows) if policy == "advisory"
        else ladder_sends(task_id)
    )
    silence_steps = 0
    # #1981 S3: whether this call's errors follow the ladder (fast resends,
    # its send cap); setup's and level-up's follow the old path.
    errors_on_ladder = windows is not None and task_id not in _LADDER_SILENCE_ONLY_TASK_IDS
    # #1981 S3 (e): the fast errors this call has met on the ladder.
    fast_errors = 0
    # #1981: a call that is never reissued after a failed try. #1981 S3: an
    # optional call on the ladder is sent again after a silence.
    one_try = creator_check or single_attempt or (
        policy == "advisory" and not completion_required and windows is None
    )
    # #221: the player was told a provider failure is being retried; the
    # attempt that answers says so once.
    failure_announced = False
    player_turn = not background_capture and scope is not None and scope is get_live_turn_scope()

    from utils.provider_errors import status_provider_name

    # #1995: on a hosted game the wait line names "the game's AI service".
    provider_name = status_provider_name(frozen_kwargs.get("_request_provider"))
    current_reader = {"reader": None, "started": None}

    def turn_heartbeat(_generation_number=None):
        # Attempt = this call's own physical attempts (failure_count + 1), not
        # the scope generation, which other tasks in the turn also consume.
        # The line names the transport phase the child has actually reported
        # (D-PROVIDER-LIVENESS: never a bare stopwatch as proof of activity).
        attempt = failure_count + 1
        reader = current_reader["reader"]
        state = reader.snapshot() if reader is not None else None
        if (
            ladder_line["text"] is not None
            and ladder_line["attempt"] == attempt
            and (state is None or state.get("last_activity") is None)
        ):
            # #1981 S3: after a silence, the card is the wait line until the
            # new try's first stream event. Only for the try it names: any
            # other failure since (an error, a declined answer, no child)
            # moves the try on, and the wait line is that try's own.
            return ladder_line["text"]
        now = time.monotonic()
        generation_elapsed = (
            now - current_reader["started"]
            if current_reader["started"] is not None else 0.0
        )
        return phase_status_line(
            provider_name, attempt, state, now - logical_started,
            generation_elapsed,
            # #1981 S3: try 1 on the ladder shows no count: nothing has gone
            # wrong yet.
            1 if windows is not None and failure_count == 0 else attempt_bound(state),
        )

    def attempt_bound(state=None):
        """#1981: the tries this call can reach. Between tries, the bucket
        the last failure was counted in; during a try, the one its phase
        would fall in (delivered: the billed bound, 3; before: the free, 7)."""
        if one_try:
            # #1981: no reissue is coming, so the bound is the tries so far
            # (1, or more only after an authority observation retry).
            return failure_count + 1
        if windows is not None and (
            errors_on_ladder or last_bucket["kind"] not in ("free", "billed", "silent")
        ):
            # #1981 S3: the ladder's sends, silences and errors together. A
            # quiet retry (#2046) is outside them, so a call can make a sixth
            # (or seventh) send: then that is the bound shown. Setup and
            # level-up after an error: the old bound below.
            return max(sends_cap, failure_count + 1)
        if state is None:
            reader = current_reader["reader"]
            state = reader.snapshot() if reader is not None else None
        if last_bucket["kind"] == "silent" and last_silent:
            return failure_count + 1 + max(
                0, _LOCAL_SILENT_REISSUE_LIMIT - silent_reissues
            )
        phase = (state or {}).get("current")
        if phase == "failed" and last_bucket["kind"] is not None:
            billed = last_bucket["kind"] == "billed"
        else:
            if phase == "failed":
                phase = (state or {}).get("reached")
            billed = phase in _AFTER_SEND_STATUS_PHASES
        if billed:
            remaining = _BILLED_REISSUE_LIMIT - billed_reissues
        else:
            remaining = _FREE_REISSUE_LIMIT - free_reissues
        return failure_count + 1 + max(0, remaining)

    def notify_player_once(key, text):
        """One system-channel card per class per call, and the exits card once
        per player turn (#1981) (never the status line); a key that starts
        "turn:" is also shown once per player turn (the owner, 2026-12-13).
        True when the card went out."""
        if not player_turn or completion_required or key in notices_shown or not text:
            return False
        notices_shown.add(key)
        if (key == "exits" or key.startswith("turn:")) and not scope.claim_turn_notice(key):
            return False

        def deliver(_message):
            from utils.player_notice import show_player_notice

            # The operational notice card (#1580); the terminal gets the
            # same notice as a [SYSTEM] line (#1981).
            show_player_notice(text)

        _safe_emit(deliver, text)
        return True

    # Setup and level-up (their own ladder windows) keep today's cards: one
    # per silence and a "restored" line per call (Orchestration, 2026-12-13).
    own_cards = task_id in _LADDER_LAST_WINDOW

    def quiet_turn_resend():
        """The owner (2026-12-13): the first resend in a player turn is
        silent (no card; the wait line keeps its try count); any later one,
        of this call or another, is told. Only calls that may show the player
        a card count; setup and level-up keep their cards as before."""
        if not player_turn or completion_required or own_cards:
            return False
        return scope.count_turn_resend() == 1

    # #2090: whether the last try failed without an answer; the line shown last.
    silence = {"failed": False, "line": None}

    def silence_line(wait=None, next_window=None):
        """#2090: setup's status while OpenAI is silent, or None. ``wait`` is
        the wait before the next try; without it a try is running.
        ``next_window`` (#1981 S3, setup on the ladder): a try was just cut
        and the next is sent at once with this window."""
        if (not setup_line or (wizard_task and completion_required)
                or request_provider not in ("openai", "claude")):
            return None
        reader = current_reader["reader"]
        state = reader.snapshot() if reader is not None else {}
        attempt, left = failure_count + 1, wait
        if next_window is not None:
            attempt, left = failure_count + 2, next_window
        elif wait is None and windows is not None:
            # #1981 S3 (the owner, 2026-12-12): setup on the ladder; the
            # countdown reads the ladder's clock: this try's window, from the
            # request's delivery or the last stream event of any kind.
            since = state.get("last_activity")
            if since is None:
                since = (state.get("phases") or {}).get("sent")
            limit = current_reader.get("window")
            if since is None or limit is None or state.get("current") == "failed":
                return None
            quiet = time.monotonic() - current_reader["started"] - since
            if quiet < _WIZARD_SILENCE_NOTICE_SECONDS and (
                not silence["failed"] or state.get("current") == "receiving"
            ):
                return None
            attempt, left = attempt + 1, limit - quiet
        elif wait is None:
            # Off the ladder (legacy endpoints never reach here: OpenAI only),
            # the try ends on progress alone (as before).
            since = state.get("last_progress")
            limit = _WIZARD_READ_INACTIVITY_SECONDS
            if since is None:
                since = (state.get("phases") or {}).get("sent")
                if state.get("endpoint") in _ACK_ENDPOINTS:
                    limit = _ACK_BACKSTOP_SECONDS
            if since is None or state.get("current") == "failed":
                return None
            quiet = time.monotonic() - current_reader["started"] - since
            if quiet < _WIZARD_SILENCE_NOTICE_SECONDS and (
                not silence["failed"] or state.get("current") == "receiving"
            ):
                return None
            attempt, left = attempt + 1, limit - quiet
        from utils.provider_errors import outage_line

        left, bound = max(1, round(left)), attempt_bound(state)
        seconds = "%d second%s" % (left, "" if left == 1 else "s")
        silence["line"] = outage_line("no_answer", request_provider) + (
            " The game will retry in %s (attempt %d of %d)." % (seconds, attempt, bound)
            if attempt <= bound else
            " The game will wait %s for an answer (attempt %d of %d)." % (
                seconds.replace(" ", " more "), bound, bound)
        )
        return silence["line"]

    def wizard_heartbeat():
        line = silence_line()
        if line is not None:
            return line
        elapsed = max(1, int(time.monotonic() - logical_started))
        if purpose == "adventure_choice":
            return InternalProgress("Still preparing your adventure choices (%d seconds elapsed)..." % elapsed)
        if purpose == "adventure_check":
            return InternalProgress("Still checking the adventures (%d seconds elapsed)..." % elapsed)
        return InternalProgress("Still working on character setup (%d seconds elapsed)..." % elapsed)

    # #1271: the input-locking channel also carries a typed record of this
    # call. Caller-owned sinks (the welcome channel, the T105 batch) do not.
    publish_wait = emit is _emit_working and not restart

    transient_turn = False
    if publish_wait and player_turn and purpose == "turn" and not completion_required:
        from web.shared_state import get_player_output_sink

        # Both web editions own one transient wait. No provider or account
        # setting decides whether a retry is recorded in the conversation.
        transient_turn = getattr(get_player_output_sink(), "live_turn_status", False) is True
    retrying_turn = False

    def wait_record(retry_until=None):
        reader = current_reader["reader"]
        state = reader.snapshot() if reader is not None else None
        generation_started = current_reader["started"]
        last = state.get("last_progress") if state else None
        return {
            **({"afterReply": True} if _after_reply_wait(task_id, purpose, scope) else {}),
            "purpose": purpose,
            "taskId": task_id,
            "provider": frozen_kwargs.get("_request_provider"),
            "providerName": provider_name,
            # The attempt in progress, or during a retry wait the next one.
            "attempt": failure_count + 1,
            "maxAttempts": attempt_bound(state),
            "startedAt": logical_started,
            "phase": state.get("current") if state else None,
            "lastActivityAt": (generation_started + float(last)
                               if last is not None and generation_started is not None else None),
            "retryUntil": retry_until,
        }

    def emit_status(message, retry_until=None):
        if not publish_wait:
            _safe_emit(emit, message)
            return
        from core.managers.status_manager import status_manager

        # #2090: the page shows a wait record instead of the line, so the
        # silence line goes out without one.
        record = None if message == silence["line"] else wait_record(retry_until)
        if retrying_turn:
            record = record or wait_record(retry_until)
            record["retryingTurn"] = True
            message = "Trying again. Please wait."
        if "before" not in shown:
            shown["before"] = status_manager.get_status_detail()
        shown["record"] = record or shown.get("record")
        _safe_emit(lambda text: status_manager.update_status(text, True, wait=record), message)

    def begin_web_retry():
        nonlocal retrying_turn
        retrying_turn = True
        emit_status("")

    def retry_wait(seconds, message):
        if transient_turn and not retrying_turn:
            begin_web_retry()
        retry_until = time.monotonic() + max(0.0, float(seconds))
        _interruptible_wait(
            seconds, scope, message,
            lambda text: emit_status(text, retry_until), authority_check,
        )

    def ladder_retry(envelope, cut_by):
        """#1981 S3: after a silence on the ladder, the attempt card; the next
        try is sent at once. A try the game cut (its window, or the wall)
        names the wait it had and the next one; a stream that ended part-way
        keeps today's line for its class."""
        nonlocal failure_announced
        from utils.provider_errors import (
            connection_class,
            connection_retry_line,
            ladder_retry_line,
            ladder_slow_line,
            player_exits_notice,
        )

        next_window = windows[min(silence_steps, len(windows) - 1)]
        if optional_deadline is not None:
            # The wait the next try can really have before the bound.
            next_window = min(
                next_window, max(1, math.ceil(optional_deadline - time.monotonic())),
            )
        _provider_debug(
            "LIVE_PROVIDER_LADDER_RETRY task=%s silences=%d send=%d window=%d cut_by=%s operation=%s"
            % (task_id, silence_steps, failure_count + 1, next_window, cut_by, operation_id)
        )
        if setup_line:
            # #1981 S3: setup on the ladder keeps today's way of telling the
            # player: its own status line only (no new words), counting the
            # next try's window; no card, as for its other retries.
            emit_status(
                (silence_line(next_window=next_window) if cut_by is not None else None)
                or wizard_heartbeat()
            )
            return
        if transient_turn:
            quiet_turn_resend()
            begin_web_retry()
            return
        if quiet_turn_resend():
            _provider_debug(
                "LIVE_PROVIDER_LADDER_QUIET_RESEND task=%s send=%d operation=%s"
                % (task_id, failure_count + 1, operation_id)
            )
            ladder_line["text"] = None
            return
        shown = notify_player_once("exits", player_exits_notice())
        if cut_by is not None and own_cards:
            line = ladder_retry_line(
                provider_name, cut_by, next_window, failure_count + 1, sends_cap,
            )
            shown = notify_player_once("ladder:%d" % failure_count, line) or shown
            ladder_line["text"] = line
            ladder_line["attempt"] = failure_count + 1
            emit_status(line)
        elif cut_by is not None:
            # The owner (2026-12-13): a try cut by its window is a slow
            # provider, not a lost connection. One card for the whole player
            # turn, in his words; the wait line carries the try count.
            # Even when another provider claimed the card, this provider's
            # numbered slow status is visible and can be followed by recovery.
            failure_announced = True
            shown = notify_player_once("turn:slow", ladder_slow_line(provider_name)) or shown
            line = ladder_slow_line(provider_name, failure_count + 1, sends_cap)
            ladder_line["text"] = line
            ladder_line["attempt"] = failure_count + 1
            emit_status(line)
        else:
            failed_class = connection_class(envelope)
            reason = connection_retry_line(
                failed_class, request_provider,
                (time.monotonic() - logical_started) // 60,
            )
            if reason is not None:
                shown = notify_player_once("class:%s" % failed_class, reason) or shown
            ladder_line["text"] = None
        if shown or own_cards or not player_turn or completion_required:
            failure_announced = True

    if publish_wait:
        # Elapsed time from 0 s, without a new text line (headless unchanged).
        try:
            from core.managers.status_manager import status_manager

            # #1088: a record already showing belongs to another call's wait.
            shown["prior_wait"] = status_manager.get_status_detail()[2]
            record = wait_record()
            if status_manager.publish_wait(record):
                shown["initial"] = shown["record"] = record
        except Exception:
            pass

    while True:
        check_creator_time()
        try:
            _check_live_authority(scope, authority_check)
        except OSError:
            if creator_check or single_attempt:
                raise LiveProviderUnavailable(task_id, {"error_class": "authority_unavailable"})
            failure_count += 1
            retry_wait(
                _delay_for_error({}, failure_count),
                InternalProgress("Still working; checking the current adventure..."),
            )
            continue
        # #2021 J1b-2: a background build yields before each child. A mark
        # a `continue` left behind (no child started) is ended first.
        end_build_attempt(shown.pop("build_attempt", None), sent=False)
        yielded = time.monotonic()
        shown["build_attempt"] = (begin_build_attempt(creator_deadline) if creator_check
                                  else begin_build_attempt())
        if shown["build_attempt"] is not None:
            # #2577: the time a background build waits for the player's turn is not
            # the call's own; an optional call that waited was cut as soon as it was sent.
            yielded = time.monotonic() - yielded
            if optional_deadline is not None:
                optional_deadline += yielded
            if call_ends is not None:
                call_ends += yielded
        check_creator_time()
        if claimed_tries:
            record_provider_failure(scope)
        if restart:
            restart.check()
        # #2069: the claim returns what it did, so the record below is this
        # claim's own (a concurrent claim on the same scope cannot change it).
        claim = getattr(scope, "claim_provider_generation_detail", None)
        if claim is not None:
            claim_kind = claim(reserve=reserve) if reserve else claim()
        else:
            claim_bool = getattr(scope, "claim_provider_generation", None)
            claim_kind = (
                None if claim_bool is None
                else "ok" if (claim_bool(reserve=reserve) if reserve else claim_bool())
                else "ceiling"
            )
        # #2011: the scope that counted the claim (an advisory child counts on
        # its parent).
        counted = scope.parent if isinstance(scope, AdvisoryProviderScope) else scope
        if claim_kind in ("ceiling", "hard"):
            if claim_kind == "hard":
                # #2069: an accepted reply ran away past the hard bound; the
                # same envelope and line as the ceiling, its own record (on the
                # quiet retry's refusal too).
                _provider_debug(
                    "LIVE_PROVIDER_ACCEPTED_HARD_BOUND task=%s generations=%d operation=%s purpose=%s"
                    % (task_id, _ACCEPTED_HARD_BOUND, operation_id,
                       getattr(counted, "purpose", None))
                )
            if quiet_pending:
                # #2046: the quiet retry claims like any send; refused (the
                # ceiling or an advisory's reserve), nothing is sent and the
                # caller gets the original failure and its plain line.
                _provider_debug(
                    "PROVIDER_QUIET_RETRY_NOT_SENT task=%s operation=%s"
                    % (task_id, operation_id)
                )
                raise LiveProviderCompletedError(task_id, quiet_envelope)
            # #1342: the turn spent its provider generations. Nothing is sent;
            # the caller's completed-refusal path ends the turn with one line.
            if claim_kind == "ceiling":
                _provider_debug(
                    "LIVE_PROVIDER_TURN_CEILING task=%s generations=%d reserve=%d operation=%s purpose=%s"
                    % (task_id, getattr(counted, "ceiling", _TURN_GENERATION_CEILING), reserve,
                       operation_id, getattr(counted, "purpose", None))
                )
            if reserve:
                # #1587: the turn goes on without this advisory.
                raise LiveProviderUnavailable(
                    task_id,
                    _limit_envelope("advisory_reserve", task_id, frozen_kwargs),
                )
            limit = _limit_envelope("turn_call_ceiling", task_id, frozen_kwargs)
            # #2090: what this call's own tries met before the refusal.
            limit["tries_met"] = (
                "none" if not claimed_tries
                else outage_class if outage_tries == claimed_tries else "other"
            )
            raise LiveProviderCompletedError(task_id, limit)
        quiet_pending = False
        claimed_tries += 1
        if claim_kind == "past_ceiling":
            # #2069: once per budget, an accepted reply's calls passed the
            # ceiling; nothing is shown, the record counts it (the generation
            # that passed it is the ceiling's next one).
            _provider_debug(
                "LIVE_PROVIDER_TURN_PAST_CEILING task=%s generations=%d operation=%s purpose=%s"
                % (task_id, getattr(counted, "ceiling", _TURN_GENERATION_CEILING) + 1,
                   operation_id, getattr(counted, "purpose", None))
            )
        generation = (
            scope.next_generation() if scope is not None else failure_count + 1
        )
        # #2090: the last silent try leaves the reply schema out, so a Local/Custom server that is
        # silent on it can still answer; the messages, the outline included, stay the same.
        request_kwargs_sent = frozen_kwargs
        if local_silent_task and silent_reissues >= _LOCAL_SILENT_REISSUE_LIMIT:
            request_kwargs_sent = dict(frozen_kwargs, _local_plain_reply=True)
        request = {
            "messages": frozen_messages,
            "request_kwargs": request_kwargs_sent,
            "correlation": {
                "operation_id": operation_id,
                "generation": generation,
            },
        }
        request_payload = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
        check_creator_time()
        from utils.capture import waiting_child
        waiting = None
        try:
            waiting = None if restart else waiting_child.take(request_provider)
            process = waiting.process if waiting is not None else _start_child()
        except BaseException:
            _log_generation(
                task_id,
                frozen_messages,
                _synthesized_envelope(
                    "process_setup_unavailable",
                    task_id,
                    frozen_kwargs,
                    operation_id,
                    generation,
                ),
                time.monotonic(),
            )
            # #2021 J1b-2: no child, no send.
            end_build_attempt(shown.pop("build_attempt", None), sent=False)
            if single_attempt or (policy == "advisory" and not completion_required):
                raise LiveProviderUnavailable(
                    task_id, {"error_class": "process_setup_unavailable"}
                )
            failure_count += 1
            last_silent = False
            retry_wait(
                _delay_for_error({}, failure_count),
                wizard_heartbeat if setup_line else (
                    InternalProgress("Still working; preparing a fresh provider connection...")
                ),
            )
            continue

        if creator_check and time.monotonic() >= creator_deadline:
            _terminate_process(process, bounded=True)
            check_creator_time()
        started = time.monotonic()
        generation_limit = (
            _LEVEL_UP_BACKSTOP_SECONDS
            if level_up_task
            else _WIZARD_READ_INACTIVITY_SECONDS
            if wizard_task and not completion_required and request_provider in ("openai", "claude")
            else _WIZARD_BACKSTOP_SECONDS
            if wizard_task and not completion_required
            else request_deadline
        )
        # #2090: only the wait for a first chunk is shorter, never the silence
        # allowed after one.
        first_chunk_limit = (
            _LOCAL_SILENT_WAIT_SECONDS
            if last_silent and silent_reissues < _LOCAL_SILENT_REISSUE_LIMIT
            else generation_limit
        )
        try_wall = (
            _TRY_WALL_SECONDS
            if request_provider in _TRY_WALL_PROVIDERS and not creator_check
            else None
        )
        if call_ends is not None:
            try_wall = max(0.0, call_ends - started)
        if restart:
            # Leave the final poll interval for reaping the provider child.
            remaining = max(0.0, restart.deadline - started - 0.25)
            try_wall = remaining if try_wall is None else min(try_wall, remaining)
        # #1981 S3: this try's window on the ladder (the next one after each
        # silence; an error's resend keeps it).
        window = windows[min(silence_steps, len(windows) - 1)] if windows is not None else None
        cut_by = None
        # #1981 S3 (d): the silence a try had reached when it was cut while
        # silent, for the learned record (a try still going at that time).
        cut_silence = None
        # #1981 S3 (owner, 2026-12-11): a try cut by the per-try wall ends the
        # call: it is not a ladder step and is never sent again.
        wall_cut = False
        # The request is written by its own thread on a pipe that communicate()
        # never sees. communicate(input=..., timeout=...) registers stdin for
        # writing only on the call that carries `input`; once the 250 ms poll
        # below expires with the payload part-written (any request over the
        # pipe buffer whose child has not drained it yet), every later
        # communicate(None) leaves the remainder unsent and stdin open, so the
        # child waits on stdin and the parent waits on stdout forever.
        # Observed 2026-09-13 on a fresh-install T092 (~80 KB request): the
        # wizard heartbeat ran indefinitely with no request ever reaching the
        # provider. The writer blocks only while the child drains; a dead child
        # breaks the pipe and releases it.
        # The writer is bound to THIS generation's pipe and payload by
        # argument and joined before the next generation starts (#428): a
        # late-waking writer can no longer close a newer child's stdin.
        request_stdin = process.stdin
        process.stdin = None
        writer = threading.Thread(
            target=_feed_request,
            args=(request_stdin, request_payload, restart) if restart else (
                request_stdin, request_payload if waiting is None else pickle.dumps(
                dict(request, environment=waiting_child.withheld()), protocol=pickle.HIGHEST_PROTOCOL)),
            name="live-provider-request",
            daemon=True,
        )
        if restart:
            try:
                restart.check()
            except BaseException:
                _terminate_process(process, bounded=True)
                request_stdin.close()
                raise
        writer.start()
        # The child's stdout carries phase lines and then the framed final
        # envelope; one reader thread per generation owns it (#409 Task 1).
        if waiting is not None:
            reader = waiting.reader
        else:
            reader = _GenerationReader(process.stdout, started)
            reader.start()
        process.stdout = None
        current_reader["reader"] = reader
        current_reader["started"] = started
        current_reader["window"] = window
        next_heartbeat = started + _HEARTBEAT_SECONDS
        next_child_prepared = False
        envelope = None
        superseded_error = None
        spend_recorded = False
        output = None
        backstop_exhausted = False
        ack_backstop_exhausted = False
        authority_unavailable = False
        try:
            while True:
                try:
                    _check_live_authority(scope, authority_check)
                except LiveProviderSuperseded as exc:
                    superseded_error = exc
                    break
                except OSError:
                    authority_unavailable = True
                    break
                if creator_check and time.monotonic() >= creator_deadline:
                    backstop_exhausted = True
                    break
                check_creator_time()
                if process.poll() is not None and reader.finished:
                    if not restart and waiting is not None and reader.output is None and not reader.phases:
                        # The waiting child ended before it read the request,
                        # so nothing was sent: this try goes on with a child
                        # of its own, as without a waiting one.
                        waiting = None
                        writer.join()
                        try:
                            process = _start_child()
                        except OSError:
                            break
                        request_stdin, process.stdin = process.stdin, None
                        writer = threading.Thread(
                            target=_feed_request, args=(request_stdin, request_payload),
                            name="live-provider-request", daemon=True,
                        )
                        writer.start()
                        started = time.monotonic()
                        reader = _GenerationReader(process.stdout, started)
                        process.stdout = None
                        reader.start()
                        current_reader["reader"] = reader
                        current_reader["started"] = started
                        continue
                    output = reader.output
                    break
                state = reader.snapshot()
                if not restart and "sent" in state["phases"] and not next_child_prepared:
                    # The model has the request now: the time to start the
                    # next call's child without anyone waiting for it.
                    next_child_prepared = True
                    waiting_child.prepare(request_provider, _start_waiting_child)
                now = time.monotonic()
                if (
                    # #1981 S3 (owner, 2026-12-11): off the ladder, today's
                    # backstop exactly (an event before the acknowledgement
                    # does not hold it off); on the ladder the window rules.
                    window is None
                    and state["endpoint"] in _ACK_ENDPOINTS
                    and state["current"] in _PRE_ACK_PHASES
                    and now - started - state["phases"][state["current"]]
                    >= _ACK_BACKSTOP_SECONDS
                ):
                    ack_backstop_exhausted = True
                    break
                if try_wall is not None and now - started >= try_wall:
                    _provider_debug(
                        "LIVE_PROVIDER_TRY_WALL task=%s wall=%.0f phase=%s operation=%s"
                        % (task_id, try_wall, state["current"], operation_id)
                    )
                    backstop_exhausted = True
                    cut_by = try_wall
                    wall_cut = True
                    break
                if (
                    # #1981 S3 (e), E1: a request still not out (no "sent",
                    # no stream event) with no piece of it written for this
                    # long (H2: from the try's start, or the last piece). A
                    # slow upload that keeps moving is bounded by the
                    # generation backstop and the per-try wall, as before.
                    window is not None
                    and state["last_activity"] is None
                    and "sent" not in state["phases"]
                    and now - started - float(state["last_upload"] or 0.0) >= _SEND_BOUND_SECONDS
                ):
                    _provider_debug(
                        "LIVE_PROVIDER_SEND_BOUND task=%s bound=%.0f phase=%s operation=%s"
                        % (task_id, _SEND_BOUND_SECONDS, state["current"], operation_id)
                    )
                    backstop_exhausted = True
                    break
                if window is not None and (
                    state["last_activity"] is not None or "sent" in state["phases"]
                ):
                    # #1981 S3: the longest silence this try may have, from
                    # the request's delivery to the first stream event (any
                    # kind), then between events. Before delivery the window
                    # does not run (a slow connection is not a silent
                    # provider): the child's connect bound and the generation
                    # backstop below bound that time, as before the ladder.
                    quiet_since = state["last_activity"]
                    if quiet_since is None:
                        quiet_since = state["phases"]["sent"]
                    if now - started - float(quiet_since) >= window:
                        _provider_debug(
                            "LIVE_PROVIDER_LADDER_SILENCE task=%s window=%d step=%d phase=%s operation=%s"
                            % (task_id, window, silence_steps + 1, state["current"], operation_id)
                        )
                        backstop_exhausted = True
                        cut_by = window
                        cut_silence = float(window)
                        break
                if (
                    optional_deadline is not None
                    and now >= optional_deadline
                    and not (
                        # Spared while the player is told it is working: a
                        # working or receiving try whose last progress is at
                        # most 10 s old (the same test as that line).
                        state["current"] in _WORKING_STATUS_PHASES
                        and state["last_progress"] is not None
                        and now - started - float(state["last_progress"])
                        <= _WORKING_LINE_SECONDS
                    )
                ):
                    _provider_debug(
                        "LIVE_PROVIDER_OPTIONAL_TOTAL task=%s total=%.0f step=%d phase=%s operation=%s"
                        % (task_id, optional_total, silence_steps + 1,
                           state["current"], operation_id)
                    )
                    backstop_exhausted = True
                    quiet_since = state["last_activity"]
                    if quiet_since is None:
                        quiet_since = state["phases"].get("sent")
                    if quiet_since is not None:
                        cut_silence = max(0.0, now - started - float(quiet_since))
                    break
                # Once the provider has acknowledged the request, the
                # generation backstop measures INACTIVITY since the last
                # stream event, never total time (D-PROVIDER-LIVENESS
                # clarification; review finding 1). #1981 S3: on the ladder an
                # event of any kind (keepalive, in_progress) is a sign of
                # life; only the per-try wall above bounds a try that keeps
                # sending them. Off the ladder (owner, 2026-12-11: nothing may
                # wait longer than it does today) the clock counts progress
                # only, as before. Endpoints without an acknowledgment signal
                # keep today's behaviour (bound from generation start), a
                # documented limitation, not a healthy signal.
                life = state["last_activity"] if window is not None else state["last_progress"]
                if life is not None:
                    idle_reference = started + float(life)
                else:
                    idle_reference = started
                silence_limit = (
                    first_chunk_limit if state["last_progress"] is None
                    else generation_limit
                )
                if (
                    silence_limit is not None
                    and now - idle_reference >= silence_limit
                ):
                    backstop_exhausted = True
                    break
                remaining = creator_deadline - time.monotonic() if creator_check else 0.25
                if restart:
                    remaining = min(remaining, started + try_wall - time.monotonic())
                if background_capture:
                    scope.sealed.wait(max(0, min(0.025, remaining)))
                else:
                    reader.wait_ended(process, max(0, min(0.25, remaining)))
                if time.monotonic() >= next_heartbeat and not creator_check and not restart:
                    emit_status(
                        wizard_heartbeat() if setup_line else (
                            turn_heartbeat(generation)
                        ),
                    )
                    next_heartbeat = time.monotonic() + _HEARTBEAT_SECONDS
        finally:
            if process.poll() is None:
                terminated_output = (_terminate_process(process, reader, bounded=True)
                                     if bounded_cleanup else _terminate_process(process, reader))
                if output is None:
                    output = terminated_output
            else:
                reader.join(timeout=0.5 if bounded_cleanup else None)
                if output is None:
                    output = reader.output
                _close_process_streams(process)
            writer.join(timeout=0.5 if bounded_cleanup else None)
            if background_capture and (process.poll() is None or reader.is_alive() or writer.is_alive()):
                threading.Thread(
                    target=_reap_stalled_capture_transport, args=(process, reader, writer),
                    name="rolling-provider-reap", daemon=True,
                ).start()
            end_build_attempt(shown.pop("build_attempt", None))
        phase_state = reader.snapshot()
        if not restart and output and superseded_error is None:
            # Its idle time starts now; or the answer came between two looks.
            waiting_child.prepare(request_provider, _start_waiting_child)
        if superseded_error is None:
            try:
                _check_live_authority(scope, authority_check)
            except LiveProviderSuperseded as exc:
                superseded_error = exc
            except OSError:
                authority_unavailable = True
        if superseded_error is not None:
            # #1435: an answer that finished, or was stopped part-way, still costs.
            _record_unused_generation(
                output, phase_state, frozen_kwargs, operation_id, generation, build=spend_build,
                current_turn_only=background_capture,
            )
            raise superseded_error
        if restart and time.monotonic() >= restart.deadline:
            _record_unused_generation(output, phase_state, frozen_kwargs, operation_id, generation,
                                      build=spend_build, current_turn_only=background_capture)
            restart.check()
        if creator_check and time.monotonic() >= creator_deadline:
            _record_unused_generation(
                output, phase_state, frozen_kwargs, operation_id, generation, build=spend_build,
                current_turn_only=background_capture,
            )
            check_creator_time()
        if output and authority_unavailable:
            _record_unused_generation(
                output, phase_state, frozen_kwargs, operation_id, generation, build=spend_build,
                current_turn_only=background_capture,
            )
            spend_recorded = True
        if output and not authority_unavailable:
            try:
                envelope = pickle.loads(output)
            except (EOFError, pickle.PickleError, ValueError, TypeError):
                envelope = None
        expected_correlation = {
            "operation_id": operation_id,
            "generation": generation,
        }
        correlation_accepted = (
            isinstance(envelope, dict)
            and envelope.get("correlation") == expected_correlation
        )
        valid_envelope = correlation_accepted and (
            (
                envelope.get("kind") == "success"
                and isinstance(envelope.get("content"), str)
                and bool(envelope["content"].strip())
                and isinstance(envelope.get("usage"), dict)
            )
            or (
                envelope.get("kind") == "error"
                and envelope.get("disposition") in (
                    "retryable_transport", "retryable_http", "empty", "deterministic",
                )
            )
        )
        if not valid_envelope:
            envelope = _synthesized_envelope(
                (
                    "ProviderChildGenerationBackstop"
                    if backstop_exhausted
                    else "ProviderChildAcknowledgeBackstop"
                    if ack_backstop_exhausted
                    else "ProviderChildUnavailable"
                ),
                task_id,
                frozen_kwargs,
                operation_id,
                generation,
            )
        if isinstance(envelope, dict):
            envelope["correlation_accepted"] = correlation_accepted
            envelope["phases"] = phase_state["phases"]
            envelope["last_phase"] = phase_state["current"]
            envelope["reached_phase"] = phase_state.get("reached")
            envelope["last_progress"] = phase_state["last_progress"]
            envelope["last_event"] = phase_state.get("last_event")
            # Every error or reaped generation of every task is evidence
            # (#284 F6); success rows keep the existing gate because those
            # callers already log their own successes.
            if (
                envelope.get("kind") != "success"
                or not correlation_accepted
                or wizard_task
                or task_id in _SUCCESS_LOG_TASK_IDS
            ):
                _log_generation(task_id, frozen_messages, envelope, started)
        if (
            isinstance(envelope, dict)
            and envelope.get("kind") == "success"
            and correlation_accepted
        ):
            response = _reconstruct_response(envelope)
            if request_provider == "lmstudio":
                # #1981: time to the first chunk, from the request's delivery
                # (the child's own start-up is not the model's time).
                answered = phase_state["phases"].get("acknowledged")
                delivered = phase_state["phases"].get("sent", 0.0)
                if answered is not None:
                    record_local_answer(
                        request_base_url, max(0.0, answered - delivered), request_chars,
                        model=frozen_kwargs.get("model"), turn_key=operation_id,
                        verified=_verified_endpoint(request_provider, phase_state, request_base_url),
                    )
            if windows is not None and phase_state.get("longest_silence") is not None:
                # #1981 S3 (d): an answered try on the ladder is a sample.
                from utils import response_times

                response_times.note_answer(
                    task_id, request_provider, frozen_kwargs.get("model"),
                    frozen_kwargs.get("reasoning_effort"), phase_state["longest_silence"],
                    turn_key=operation_id,
                    verified=_verified_endpoint(request_provider, phase_state),
                )
            # #1388: the session cost line, priced by the requested catalog id.
            # Counted before the authority check: a dropped answer was still
            # billed (#1435).
            from utils.session_spend import record_generation

            record_generation(
                frozen_kwargs.get("model"),
                _spend_usage(envelope.get("usage")),
                provider=_spend_provider(frozen_kwargs.get("_request_provider")),
                turn_key=operation_id,
                build=spend_build,
                current_turn_only=background_capture,
            )
            try:
                _check_live_authority(scope, authority_check)
            except OSError:
                if creator_check or single_attempt:
                    raise LiveProviderUnavailable(task_id, {"error_class": "authority_unavailable"})
                failure_count += 1
                last_silent = False
                retry_wait(
                    _delay_for_error({}, failure_count),
                    InternalProgress("Still working; checking the current adventure..."),
                )
                continue
            if silence["line"] is not None:
                # #2090: the silence line must not stay under the next call.
                silence["failed"] = False
                emit_status(wizard_heartbeat())
            shared = player_turn and not completion_required and not own_cards
            # One recovery card per turn. A different provider can recover
            # later in the same turn and must be named on its own status.
            if failure_announced and (
                not shared or scope.claim_turn_notice("turn:restored:%s" % provider_name)
            ):
                restored = "Connection to %s restored. Continuing." % provider_name
                notify_player_once("turn:restored" if shared else "restored", restored)
                if publish_wait:
                    # Recovery is transient. A later call must cover the
                    # original progress, never replay this notice on exit.
                    from core.managers.status_manager import status_manager

                    before = shown.get("before")
                    resume = before[0] if before and before[1] and (
                        before[2] is None or before[2] is shown.get("initial")
                    ) else ""
                    _safe_emit(
                        lambda text: status_manager.update_status(
                            text, True, resume_message=resume if shared else None,
                        ),
                        restored,
                    )
                else:
                    _safe_emit(emit, restored)
            check_creator_time()
            return response

        record_provider_failure(scope)
        if creator_check or single_attempt:
            if not spend_recorded:
                _record_unused_generation(
                    output, phase_state, frozen_kwargs, operation_id, generation, build=spend_build,
                    current_turn_only=background_capture,
                )
            raise LiveProviderUnavailable(task_id, envelope)
        failure_count += 1
        envelope = envelope if isinstance(envelope, dict) else {}
        if setup_line:
            from utils.provider_errors import connection_class

            silence["failed"] = connection_class(envelope) == "no_answer"
        if isinstance(envelope.get("error_fields"), dict) and envelope["error_fields"]:
            # #2046: the child's typed error fields, file only.
            try:
                from utils.provider_error_fields import fields_line

                _provider_debug(fields_line("live", task_id, envelope["error_fields"]))
            except Exception:
                pass
        quiet_category = _quiet_retry_category(envelope)
        if quiet_category is not None:
            # #2046: possibly billed, never priced (the provider ended the
            # generation; no usage is carried).
            if not spend_recorded:
                from utils.session_spend import record_possibly_billed

                record_possibly_billed(turn_key=operation_id, build=spend_build, current_turn_only=background_capture)
                spend_recorded = True
            if (
                quiet_envelope is None
                and not wizard_task
                and not (policy == "advisory" and not completion_required)
                and _claim_quiet_retry(scope, task_id)
            ):
                # One quiet retry: the same frozen request, no notice, no
                # status reason, no card (D-FLAG-1).
                quiet_envelope = envelope
                quiet_pending = True
                quiet_retries = 1
                _provider_debug(
                    "PROVIDER_QUIET_RETRY task=%s category=%s" % (task_id, quiet_category)
                )
                continue
            if quiet_retries == 1 and _second_quiet_retry(quiet_envelope, envelope):
                # #2164: invalid_prompt on the first failure and on the quiet
                # retry: one more quiet retry of the same frozen request after
                # a short silent pause (no notice, status reason or card). No
                # new turn claim; it claims its generation like any send, and
                # a refused claim sends nothing (the first failure is raised).
                quiet_retries = 2
                from utils.provider_errors import SECOND_QUIET_RETRY_PAUSE_SECONDS

                _interruptible_wait(
                    SECOND_QUIET_RETRY_PAUSE_SECONDS, scope, "",
                    emit=lambda _text: None, authority_check=authority_check,
                )
                quiet_pending = True
                _provider_debug(
                    "PROVIDER_QUIET_RETRY task=%s category=%s n=2 code=invalid_prompt"
                    % (task_id, quiet_category)
                )
                continue
        if envelope.get("error_code") == "runaway_output":
            # The stream consumer abandoned the answer (whitespace runaway or
            # past the callsite's output ceiling) and the identical request
            # is reissued. A ceiling that trips twice on the same request is
            # judging a real answer, not a runaway: lift it for the rest of
            # this logical call so the turn cannot loop (fail-forward). The
            # whitespace guard is unconditional and stays.
            runaway_trips += 1
            if runaway_trips >= 2 and "_output_ceiling_chars" in frozen_kwargs:
                _provider_debug(
                    "LIVE_PROVIDER_CEILING_LIFTED task=%s ceiling=%s trips=%d"
                    % (task_id, frozen_kwargs.get("_output_ceiling_chars"), runaway_trips)
                )
                frozen_kwargs.pop("_output_ceiling_chars", None)
        # #1981 S3 (e): on the ladder, whether this failure was a fast error,
        # whether P-b1 ended the call, and the wait before the next send (none
        # after a silence: that is sent again at once).
        fast_error = False
        long_try = False
        ladder_delay = None
        retry_after = envelope.get("retry_after")
        if (
            envelope.get("disposition") == "retryable_http"
            and isinstance(retry_after, (int, float))
            and retry_after > RETRY_AFTER_CAP
        ):
            # #1981: a provider asking for a longer wait than the cap is not
            # waited out: no reissue, the call gives up at once (rate_limited).
            _provider_debug(
                "LIVE_PROVIDER_RETRY_AFTER_ABOVE_CAP task=%s retry_after=%s cap=%s"
                % (task_id, retry_after, RETRY_AFTER_CAP)
            )
            if policy == "advisory" and not completion_required:
                raise LiveProviderUnavailable(task_id, envelope)
            raise LiveProviderCompletedError(task_id, envelope)
        if envelope.get("disposition") in {"retryable_http", "retryable_transport", "empty"}:
            # #1342: bound the reissues of one logical call by billing class.
            # #1981: a deadline that ran out before any answer takes the
            # billed bound too; on a chat endpoint (no acknowledgment event)
            # the provider may have been working, so it may also be billed.
            stalled = _is_stalled_failure(envelope)
            # #1981 S3: a silence on the ladder (cut by its window or the
            # wall, a stream with no ending, the child's own read timeout).
            ladder_silence = windows is not None and _is_ladder_silence(envelope)
            # #2090: typed by the absence of a first chunk, never by text.
            last_silent = (
                local_silent_task
                and stalled
                and envelope.get("error_class") == "ProviderChildGenerationBackstop"
                and phase_state.get("last_progress") is None
            )
            if ladder_silence:
                silence_steps += 1
                last_bucket["kind"] = "silence"
                # #1981 S3 (d): a try cut while silent after delivery is in
                # the record as still going at the silence it had reached (a
                # censored try); a try cut otherwise (the wall, the backstop,
                # a stream that ended) tells nothing about silence and is not.
                if cut_silence is not None:
                    from utils import response_times

                    response_times.note_cut(
                        task_id, request_provider, frozen_kwargs.get("model"),
                        frozen_kwargs.get("reasoning_effort"), cut_silence,
                        verified=_verified_endpoint(request_provider, phase_state),
                    )
                from utils.session_spend import record_possibly_billed

                possibly_billed = _is_billed_failure(envelope) or (
                    phase_state.get("endpoint") not in _ACK_ENDPOINTS
                    # A request that was never delivered cannot be billed
                    # (a try cut before "sent", by the optional bound).
                    and _billing_phase(envelope) in _AFTER_SEND_STATUS_PHASES
                )
                if possibly_billed and not spend_recorded:  # already counted as an unused generation
                    record_possibly_billed(turn_key=operation_id, build=spend_build, current_turn_only=background_capture)
                exhausted = silence_steps >= len(windows) or (
                    optional_deadline is not None and time.monotonic() >= optional_deadline
                )
            elif last_silent:
                silent_reissues += 1
                last_bucket["kind"] = "silent"
                _provider_debug(
                    "LIVE_PROVIDER_LOCAL_SILENT task=%s silent=%d limit=%d waited=%.1f operation=%s"
                    % (task_id, silent_reissues, _LOCAL_SILENT_REISSUE_LIMIT,
                       time.monotonic() - started, operation_id)
                )
                from utils.session_spend import record_possibly_billed

                if not spend_recorded:
                    record_possibly_billed(turn_key=operation_id, build=spend_build, current_turn_only=background_capture)
                exhausted = silent_reissues > _LOCAL_SILENT_REISSUE_LIMIT
            elif _is_billed_failure(envelope) or stalled:
                billed_reissues += 1
                last_bucket["kind"] = "billed"
                from utils.session_spend import record_possibly_billed

                possibly_billed = _is_billed_failure(envelope) or (
                    phase_state.get("endpoint") not in _ACK_ENDPOINTS
                )
                if possibly_billed and not spend_recorded:  # already counted as an unused generation
                    record_possibly_billed(turn_key=operation_id, build=spend_build, current_turn_only=background_capture)
                exhausted = billed_reissues > _BILLED_REISSUE_LIMIT
            else:
                free_reissues += 1
                last_bucket["kind"] = "free"
                outage_class = _outage_class(envelope)
                outage_tries += outage_class is not None
                exhausted = free_reissues > _FREE_REISSUE_LIMIT
            fast_error = errors_on_ladder and _is_fast_error(envelope)
            if fast_error:
                fast_errors += 1
                if fast_errors > len(_FAST_ERROR_DELAYS):
                    # Plan 12.2: the third fast error ends the call.
                    exhausted = True
                else:
                    ladder_delay = max(
                        _FAST_ERROR_DELAYS[fast_errors - 1],
                        float(retry_after)
                        if isinstance(retry_after, (int, float)) and retry_after > 0 else 0.0,
                    )
            elif errors_on_ladder and not ladder_silence:
                ladder_delay = _delay_for_error(envelope, failure_count)
            if (
                windows is not None
                and not backstop_exhausted
                and not authority_unavailable
                and envelope.get("error_code") != "runaway_output"
                and time.monotonic() - started >= _LONG_TRY_SECONDS
            ):
                # P-b1: a long try that ended by itself (part-way, or with a
                # retryable error) ends the call; a try the game cut (window,
                # wall, send bound, optional bound) is judged by its own rule.
                # Setup and level-up too (the auditor's N2 on b3b3e949, the
                # owner's rule of 2026-12-11): their errors on a short try keep
                # the old retries, but a try of 60 s or more that breaks off or
                # fails is not sent again.
                # (e) N2 (the auditor's ruling): a runaway or output-ceiling
                # cut keeps main's resend (the ceiling lifted after two
                # trips): a recovery, not a failure.
                long_try = True
                exhausted = True
            if (
                optional_deadline is not None
                and ladder_delay is not None
                and time.monotonic() + ladder_delay >= optional_deadline
            ):
                # (b) review N3: an optional call's wait before a resend is
                # held to its bound, as its silences are.
                exhausted = True
            if sends_cap is not None and errors_on_ladder and failure_count >= sends_cap:
                # #1981 S3: the ladder's sends are spent (silences and
                # errors together).
                exhausted = True
            if wall_cut:
                # #1981 S3 (owner, 2026-12-11): the per-try wall ends the call
                # on every route it covers; never 5 x 120 s.
                exhausted = True
            if exhausted:
                _provider_debug(
                    "LIVE_PROVIDER_REISSUE_LIMIT task=%s billed=%d free=%d silences=%s sends=%d wall=%s fast=%d long=%s last=%s"
                    % (task_id, billed_reissues, free_reissues,
                       silence_steps if windows is not None else "n/a", failure_count,
                       wall_cut, fast_errors, long_try, envelope.get("error_class"))
                )
                limit = _limit_envelope("reissue_limit", task_id, frozen_kwargs)
                limit["http_status"] = envelope.get("http_status")
                from utils.provider_errors import connection_class

                # #1981: the give-up names what failed last, not the bound.
                limit["connection_class"] = connection_class(envelope)
                if errors_on_ladder and limit["connection_class"] in ("service_error", "rate_limited"):
                    # #1981 S3 (e), F-c3 (plan 12.4): a call the ladder ends
                    # on provider errors ends on the notice, as a silent one
                    # does. A Retry-After over the cap keeps its own line.
                    limit["connection_class"] = "no_answer"
                if outage_tries == claimed_tries:
                    limit["outage"] = True
                if purpose == "adventure_check" and silence["line"] is not None:
                    # The game goes on without this check: its silence line
                    # must not stay on the page.
                    silence["failed"] = False
                    emit_status(wizard_heartbeat())
                if policy == "advisory" and not completion_required:
                    raise LiveProviderUnavailable(task_id, limit)
                raise LiveProviderCompletedError(task_id, limit)
            if ladder_silence:
                # #1981 S3: sent again at once with the next window; the
                # player sees the attempt.
                ladder_retry(envelope, cut_by)
                continue
        if (
            policy == "advisory"
            and completion_required
            and envelope.get("disposition") in {
                "retryable_http",
                "retryable_transport",
                # #372: an empty answer reissues here as for required tasks,
                # within the #1342 billed bound counted above.
                "empty",
            }
        ):
            _provider_debug(
                "LIVE_PROVIDER_REISSUE task=%s class=%s status=%s"
                % (task_id,
                   envelope.get("error_class", "transport_unavailable"),
                   envelope.get("http_status"))
            )
            retry_wait(
                ladder_delay if ladder_delay is not None
                else _delay_for_error(envelope, failure_count),
                "",
            )
            continue
        if policy == "advisory":
            raise LiveProviderUnavailable(task_id, envelope)
        if wizard_task:
            disposition = envelope.get("disposition")
            if disposition not in {
                "empty",
                "retryable_http",
                "retryable_transport",
            }:
                raise LiveProviderCompletedError(task_id, envelope)
        error_class = envelope.get("error_class", "transport_unavailable")
        if not wizard_task:
            # A completed deterministic error (HTTP 400/401/403, a schema
            # rejection) cannot heal through a fresh connection: reissuing it
            # every ~60s kept the turn "in progress" forever (#240). Hand it
            # to the caller now. Transport/empty failures instead retain the
            # same logical call until recovery or genuine supersession.
            disposition = envelope.get("disposition")
            if disposition not in {"retryable_http", "retryable_transport", "empty"}:
                raise LiveProviderCompletedError(task_id, envelope)
            try:
                # Diagnostics stay in the debug log; in headless the console
                # warning handler landed in the narration stream (#233). File
                # only (#1981): a debug record reached the terminal too.
                from utils.enhanced_logger import file_only

                file_only(
                    "LIVE_PROVIDER_REISSUE task=%s class=%s status=%s "
                    "generation=%d billing=%s"
                    % (task_id, error_class, envelope.get("http_status"),
                       generation, envelope.get("billing") or "n/a"),
                    category="ai_routing",
                )
            except Exception:
                pass
            if transient_turn:
                # The history cards (including the host's exits override)
                # belong only to clients without this live turn status.
                quiet_turn_resend()
                retry_wait(ladder_delay if ladder_delay is not None
                           else _delay_for_error(envelope, failure_count), "")
                continue
            from utils.provider_errors import (
                connection_class,
                connection_retry_line,
                fast_retry_line,
                player_exits_notice,
                reissue_notice,
            )

            failed_class = connection_class(envelope)
            reason = connection_retry_line(
                failed_class, frozen_kwargs.get("_request_provider"),
                (time.monotonic() - logical_started) // 60,
            )
            if reason is None:
                # A child that failed to start keeps today's line (plan r1 f).
                reason = reissue_notice(
                    envelope.get("disposition"),
                    envelope.get("http_status"),
                    frozen_kwargs.get("_request_provider"),
                    envelope.get("error_code"),
                    last_phase=envelope.get("last_phase"),
                )
            # The owner (2026-12-13): an error's resend counts in the turn's
            # resends, and its own card is shown as before (a connect failure
            # still says so); only a silence's first resend is quiet.
            quiet_turn_resend()
            notify_player_once("exits", player_exits_notice())
            if fast_error:
                # #1981 S3 (e), plan 12.4: each resend after a fast error is
                # a card, the class's line with the try count.
                reason = fast_retry_line(reason, failure_count + 1, attempt_bound())
                notify_player_once("fast:%d" % fast_errors, reason)
            else:
                notify_player_once(
                    "class:%s" % (failed_class or envelope.get("disposition")), reason
                )
            if player_turn and not completion_required:
                # #1981: the card carries the reason; the status line keeps
                # only the wait and the try count.
                emit_status(turn_heartbeat(generation))
            else:
                emit_status("%s %s" % (turn_heartbeat(generation), reason))
            failure_announced = True
        delay = (ladder_delay if ladder_delay is not None
                 else _delay_for_error(envelope, failure_count))
        retry_wait(
            delay,
            (silence["failed"] and silence_line(delay) or wizard_heartbeat) if setup_line else (
                lambda: turn_heartbeat(generation)
            ),
        )


# #1681/#1682: every provider-child generation is counted for GET /health
# (background_pending, last_activity) from spawn to reap. utils is imported at
# call time: run as the provider child, this file has no repo root on sys.path
# until _child_main adds it.
import functools as _functools

_call_live_provider_unmetered = _call_live_provider


@_functools.wraps(_call_live_provider_unmetered)
def _call_live_provider(*args, **kwargs):
    scope = kwargs.get("scope")
    if isinstance(scope, AdvisoryProviderScope) and scope.capture_epoch is not None:
        return _call_live_provider_unmetered(*args, **kwargs)
    from utils import activity
    with activity.model_send():
        return _call_live_provider_unmetered(*args, **kwargs)


if __name__ == "__main__":
    # The answer is framed and flushed, and this process holds nothing else to
    # save. Taking the interpreter apart (over a thousand SDK modules) only
    # keeps the player waiting: the parent goes on once this process is gone.
    child_status = _child_main()
    logging.shutdown()
    os._exit(child_status)
