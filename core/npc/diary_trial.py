"""Process-local consent, deadlines and once-per-cut accounting for a fake trial."""

from __future__ import annotations

import time
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from itertools import count
from threading import Lock

from core.npc.diary_contracts import DiaryContractError, validate_turn_identities
from core.npc.diary_driver import DiarySendFailure

_MAX_CUT_SECONDS = 30
_MAX_TRACKED_CUTS = 512


@dataclass(frozen=True)
class DiaryTrialCut:
    campaign_id: str
    turns: tuple[str, ...]
    deadline: float


class DiaryTrial:
    """Owned by the explicit offline host for the whole trial, across generations."""

    def __init__(self, campaign_id: str, *, fake_enabled: bool = False, quota: int = 0):
        if not isinstance(campaign_id, str) or not campaign_id:
            raise ValueError("Diary trial requires a campaign")
        if type(fake_enabled) is not bool or type(quota) is not int or quota < 0:
            raise ValueError("Diary trial requires an explicit switch and finite quota")
        self._campaign_id = campaign_id
        self._armed = fake_enabled and quota > 0
        self._quota = quota
        self._lock = Lock()
        self._cuts = {}
        self._running = set()
        self._spent = set()
        self._finished = {}
        self._recovery_contention = count()

    def close(self) -> None:
        """Retire this trial without discarding the ledger."""
        with self._lock:
            self._armed = False

    def reserve_cut(self, turns: tuple[str, ...], *, seconds: float = _MAX_CUT_SECONDS):
        """Reserve before settlement so the same history keeps one deadline."""
        if not isinstance(turns, tuple) or not turns:
            return None
        if type(seconds) not in (float, int) or not 0 < seconds <= _MAX_CUT_SECONDS:
            return None
        try:
            validate_turn_identities(turns)
        except DiaryContractError:
            return None
        if len(set(turns)) != len(turns):
            return None
        with self._lock:
            if not self._armed:
                return None
            cut = self._cuts.get(turns)
            if cut is None:
                if len(self._cuts) >= _MAX_TRACKED_CUTS or len(self._spent) >= self._quota:
                    return None
                cut = DiaryTrialCut(self._campaign_id, turns, time.monotonic() + seconds)
                self._cuts[turns] = cut
            return cut if time.monotonic() < cut.deadline else None

    def _can_run(self, cut) -> bool:
        return (self._armed and type(cut) is DiaryTrialCut
                and self._cuts.get(cut.turns) is cut and time.monotonic() < cut.deadline)

    @contextmanager
    def run_cut(self, cut):
        """Serialize runs of the same cut, without holding a lock during store I/O."""
        with self._lock:
            admitted = self._can_run(cut) and cut.turns not in self._running
            if admitted:
                self._running.add(cut.turns)
        try:
            yield admitted
        finally:
            if admitted:
                with self._lock:
                    self._running.remove(cut.turns)

    def _can_spend(self, cut, owner_id, deadline) -> bool:
        return (self._can_run(cut) and cut.turns in self._running
                and type(deadline) in (int, float) and time.monotonic() < deadline <= cut.deadline
                and len(self._spent) < self._quota
                and (cut.turns, owner_id) not in self._spent)

    def can_prepare(self, cut, owner_id, deadline) -> bool:
        with self._lock:
            return self._can_spend(cut, owner_id, deadline)

    def _fake_handoff(self, cut, token, epoch, deadline, current_epoch, exchange):
        """Debit before the in-process exchange, including ambiguous replies."""
        with self._lock:
            if (not self._can_spend(cut, token.owner_id, deadline)
                    or current_epoch() != epoch
                    or time.monotonic() >= deadline):
                return DiarySendFailure.NOT_SENT
            key = (cut.turns, token.owner_id)
            self._spent.add(key)
            try:
                return exchange()
            finally:
                # The store fences a new claim until this owner's old claim settles.
                self._finished[epoch, token.owner_id] = token, cut.turns

    @contextmanager
    def _read_completion(self, deadline):
        acquired = False
        if time.monotonic() < deadline:
            acquired = self._lock.acquire(blocking=False)
            if not acquired:
                next(self._recovery_contention)
        try:
            yield acquired and time.monotonic() < deadline
        finally:
            if acquired:
                self._lock.release()

    def worker_is_fenced(self, token, epoch, *, deadline: float) -> bool:
        """Only attest completion of an exchange this trial owned and observed."""
        with self._read_completion(deadline) as acquired:
            if not acquired:
                return False
            finished = self._finished.get((epoch, token.owner_id))
            return finished is not None and finished[0] == token

    def finished_prior_claims(self, cut: DiaryTrialCut, epoch, owners):
        """Snapshot at most one finished token per owner in the current epoch."""
        with self._read_completion(cut.deadline) as acquired:
            if not acquired or not self._can_run(cut) or cut.turns not in self._running:
                return ()
            tokens = []
            for owner_id in owners:
                finished = self._finished.get((epoch, owner_id))
                if finished is not None:
                    token, turns = finished
                    if turns != cut.turns and turns not in self._running:
                        tokens.append(token)
            return tuple(tokens)

    @property
    def recovery_contention_count(self) -> int:
        return next(copy(self._recovery_contention))

    @property
    def spent_count(self) -> int:
        with self._lock:
            return len(self._spent)
