#!/usr/bin/env python3
"""
Shared State Module - Centralized location for cross-module shared objects.
This prevents circular dependencies and ensures single instances.
"""

import queue
import threading
from utils.capture.live_provider_call import LiveProviderSuperseded

# Single, shared queue for module creation progress
module_progress_queue = queue.Queue()

# The launcher and gameplay observe the same process-wide shutdown latch.
launcher_shutdown_requested = threading.Event()


def raise_if_launcher_shutdown():
    if launcher_shutdown_requested.is_set():
        raise LiveProviderSuperseded("launcher shutdown requested")


# The browser cache and SaveGameManager use the same memory-before-file order.
# Reentrant because captured diagnostic output may flush a pending DM message.
message_cache_lock = threading.RLock()

# Player-facing action failures use curated messages: this generic line, the
# module-recovery line below, or an account-refusal line chosen by category
# (utils/provider_errors.account_refusal_message, #432). Raw internal/provider
# details stay in server logs and are never promoted into game output.
SAFE_ACTION_FAILURE_MESSAGE = (
    "That action could not be completed safely. No further actions from "
    "that response were applied."
)

# E2E gates 2e / W3: when a module operation is refused because the module
# lifecycle needs recovery (a leftover build transaction, or a stray file such
# as desktop.ini under modules/.module_transactions), the player deserves an
# actionable reason instead of the fully-generic message above. This is a
# CURATED, player-safe string selected by the whitelisted `recovery_required`
# flag -- it never carries raw internal/provider error text.
MODULE_RECOVERY_FAILURE_MESSAGE = (
    "That action could not be completed: the module system needs to finish "
    "recovering from a previous interrupted build. No changes were made. "
    "Restart the game to let recovery run; if it persists, clear leftover "
    "files under modules/.module_transactions (they are safe to remove)."
)

_player_output_sink = None
_player_output_sink_lock = threading.RLock()


def set_player_output_sink(sink):
    """Install the optional player-output sink used by the active frontend."""
    if sink is not None and not callable(sink):
        raise TypeError("player output sink must be callable or None")
    global _player_output_sink
    with _player_output_sink_lock:
        _player_output_sink = sink


def get_player_output_sink():
    """Return the current frontend's output sink."""
    with _player_output_sink_lock:
        return _player_output_sink


def has_player_output_sink():
    """Return whether an active frontend currently owns player delivery."""
    return get_player_output_sink() is not None


def emit_player_output(message, *, commit_guard=None):
    """Best-effort output delivery; an absent or failed sink is never fatal."""
    try:
        payload = dict(message)
    except Exception:
        return False
    with _player_output_sink_lock:
        sink = _player_output_sink
    if sink is None:
        return False
    try:
        # ``False`` means the sink did not deliver the message; True means it
        # was shown (and cached when the frontend could record it, #710). None
        # remains a successful legacy sink result; modern sinks return True.
        if commit_guard is None:
            return sink(payload) is not False
        return sink(payload, commit_guard=commit_guard) is not False
    except LiveProviderSuperseded:
        raise
    except Exception:
        return False

print("[SHARED STATE] Module progress queue initialized")


# #1285: how the active frontend clears its message log when setup resets
# another adventure's save. Only the web registers one.
_message_log_reset_listener = None


def set_message_log_reset_listener(listener):
    global _message_log_reset_listener
    _message_log_reset_listener = listener


def message_log_reset():
    """Best-effort, as player output is: a failed listener is never fatal."""
    listener = _message_log_reset_listener
    if listener is None:
        return False
    try:
        listener()
    except Exception:
        return False
    return True
