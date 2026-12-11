"""One shared wait budget per turn for the companion memory locks (#2306).

Owner rule (2026-12-11): no wait anywhere; fail fast and recover. Inside a turn,
every companion memory lock try on the turn's own thread shares one 5 s budget;
once it is spent, a memory file not yet found busy in this turn still gets one
0.25 s try, so a momentary hold does not drop a write, and a file already found
busy in this turn is tried without waiting. A player prompt inside a turn (a
combat action, a level-up answer) closes the budget, and its answer opens the
next one. Outside a turn (startup, Load, Save, worker threads) the caller's own
limit applies, as before.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional, Set, Tuple

TURN_SECONDS = 5.0
FLOOR_SECONDS = 0.25

_guard = threading.Lock()
_turn: Optional[Tuple[int, float]] = None  # (turn thread ident, monotonic deadline)
_busy: Set[str] = set()  # lock keys found busy in the current turn


def lock_key(path: Any, suffix: str) -> str:
    """The identity of one memory file's lock, for lock_wait and found_busy."""
    return os.path.abspath(os.fspath(path)) + suffix


def begin_turn(seconds: float = TURN_SECONDS) -> None:
    """Start the current thread's turn budget."""
    global _turn
    with _guard:
        _turn = (threading.get_ident(), time.monotonic() + seconds)
        _busy.clear()


def end_turn() -> None:
    """Back at the prompt: later lock tries use their callers' own limits."""
    global _turn
    with _guard:
        _turn = None
        _busy.clear()


@contextmanager
def player_prompt() -> Iterator[None]:
    """A player prompt inside a turn (a combat action, a level-up answer).

    Waiting for the player is not a memory wait: the budget stops while the
    prompt is open and the answer starts the next turn's budget."""
    with _guard:
        active = _turn is not None and _turn[0] == threading.get_ident()
    if active:
        end_turn()
    try:
        yield
    finally:
        if active:
            begin_turn()


def lock_wait(outside_seconds: float, lock: Optional[str] = None) -> float:
    """Seconds one memory lock try may wait.

    On the turn's thread: 0 for a lock already found busy in this turn (one try,
    no wait); otherwise what is left of the turn's budget, at least the floor.
    Anywhere else: ``outside_seconds`` (the limit each caller used before)."""
    with _guard:
        turn = _turn
        busy = lock is not None and lock in _busy
    if turn is None or turn[0] != threading.get_ident():
        return outside_seconds
    if busy:
        return 0.0
    return max(FLOOR_SECONDS, turn[1] - time.monotonic())


def found_busy(lock: str) -> None:
    """A try on ``lock`` gave up: later tries in this turn do not wait for it."""
    with _guard:
        if _turn is not None and _turn[0] == threading.get_ident():
            _busy.add(lock)
