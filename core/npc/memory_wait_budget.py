"""One shared wait budget per turn for the companion memory locks (#2306).

Owner rule (2026-12-11): no wait anywhere; fail fast and recover. Inside a turn,
every companion memory lock try on the turn's own thread shares one 5 s budget;
once it is spent, each try still waits a 0.25 s floor, so a momentary hold does
not drop a write. A player prompt inside a turn (a combat action, a level-up
answer) closes the budget, and its answer opens the next one. Outside a turn
(startup, Load, Save, worker threads) the caller's own limit applies, as before.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional, Tuple

TURN_SECONDS = 5.0
FLOOR_SECONDS = 0.25

_guard = threading.Lock()
_turn: Optional[Tuple[int, float]] = None  # (turn thread ident, monotonic deadline)


def begin_turn(seconds: float = TURN_SECONDS) -> None:
    """Start the current thread's turn budget."""
    global _turn
    with _guard:
        _turn = (threading.get_ident(), time.monotonic() + seconds)


def end_turn() -> None:
    """Back at the prompt: later lock tries use their callers' own limits."""
    global _turn
    with _guard:
        _turn = None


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


def lock_wait(outside_seconds: float) -> float:
    """Seconds one memory lock try may wait.

    On the turn's thread: what is left of the turn's budget, at least the floor.
    Anywhere else: ``outside_seconds`` (the limit each caller used before)."""
    with _guard:
        turn = _turn
    if turn is None or turn[0] != threading.get_ident():
        return outside_seconds
    return max(FLOOR_SECONDS, turn[1] - time.monotonic())
