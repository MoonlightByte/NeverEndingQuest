"""Dormant, independently issued authority for private diary generations."""

from __future__ import annotations

import os
import time
from contextlib import ExitStack, contextmanager
from copy import copy
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4
from weakref import finalize


_LOAD_TERMINALS = frozenset(("selected_applied", "previous_restored", "unchanged"))
_issuer = None


@dataclass
class _Transition:
    issuer: _Issuer
    kind: str
    terminal: str | None = None
    attempted: bool = False
    generation: Generation | None = None
    drop: dict = field(default_factory=dict)


@contextmanager
def _directory(path, *, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _require_identity(path, witness):
    if not os.path.samestat(path.lstat(), witness):
        raise OSError("Private diary directory identity changed")


class Generation:
    def __init__(self, ticket, epoch, directory, fd, parent_pins):
        self.ticket = ticket
        self.epoch = epoch
        self.directory = directory
        self._alias = Path("/proc/self/fd") / str(fd)
        self._pins = (*parent_pins, (directory, os.fstat(fd)))
        self._valid = True
        finalize(self, os.close, fd)

    def _require_paths(self):
        for path, witness in self._pins:
            _require_identity(path, witness)
        if not os.path.samestat(self._alias.stat(), self._pins[-1][1]):
            raise OSError("Private diary directory handle changed")

    def current_epoch(self):
        issuer = self.ticket.issuer
        if issuer.current() is self:
            try:
                self._require_paths()
            except OSError:
                self._valid = False
                issuer.record_drop(self.ticket, "path")
                return None
            if issuer.current() is self:
                return self.epoch
        issuer.record_drop(self.ticket, "stale_publication")
        return None

    def open_store(self, **options):
        """Bind the store to the reserved directory handle for offline use."""
        return self._open_store(self.current_epoch, **options)

    def _open_store(self, current_epoch, **options):
        from core.npc.diary_store import DEFAULT_DIARY_PATH, DiaryStore, DiaryStoreConflict

        issuer = self.ticket.issuer
        if current_epoch() is None:
            raise DiaryStoreConflict("Diary generation is closed")
        store = DiaryStore(issuer.campaign_id, issuer.root / DEFAULT_DIARY_PATH.name,
                           publication_epoch=self.epoch, current_publication_epoch=current_epoch,
                           **options)
        if (store.path != self.directory / DEFAULT_DIARY_PATH.name
                or store._replay_path != self.directory / "save_replay.json"):
            raise DiaryStoreConflict("Diary store path did not bind to its reserved generation")
        store.path = self._alias / store.path.name
        store._replay_path = self._alias / store._replay_path.name
        if current_epoch() is None:
            raise DiaryStoreConflict("Diary generation is closed")
        return store


@dataclass(frozen=True)
class PacketAuthority:
    """A deadline-bound grant for one packet and its original generation."""

    _generation: Generation
    deadline: float
    _dropped: dict = field(default_factory=dict, compare=False, repr=False)

    def __deepcopy__(self, memo):
        # A copied source keeps the same grant and the same one-shot drop count.
        return self

    def _live_deadline(self):
        return type(self.deadline) in (int, float) and time.monotonic() < self.deadline < float("inf")

    def _drop(self, reason):
        marker = (reason,)
        if self._dropped.setdefault("reason", marker) is marker:
            next(self._generation.ticket.issuer._packet_drops[reason])
        return None

    def record_deadline_if_elapsed(self):
        """Count an elapsed grant without looking up generation authority."""
        if not self._live_deadline():
            self._drop("late_action")

    def current_epoch(self):
        if self._dropped:
            return None
        if not self._live_deadline():
            return self._drop("late_action")
        generation = self._generation
        if not is_current(generation):
            return self._drop("stale_action")
        epoch = generation.current_epoch()
        if not self._live_deadline():
            return self._drop("late_action")
        if epoch is None or not is_current(generation):
            return self._drop("stale_action")
        return epoch

    def open_store(self):
        """Open only the original pinned private store with this grant's checks."""
        from core.npc.diary_store import DiaryStoreConflict

        try:
            store = self._generation._open_store(self.current_epoch)
        except DiaryStoreConflict:
            if not self._dropped:
                raise
            return None
        store._packet_authority = self
        return store


class PacketSource(dict):
    """BoundarySource data with host-only provenance retained through Python copies."""

    def __init__(self, source, authority):
        super().__init__(source)
        self._authority = authority

    def authorizes(self, authority, epoch):
        current = self._authority.current_epoch()
        return current is not None and current == epoch and self._authority is authority


class _Issuer:
    def __init__(self, root, campaign_id, root_fd):
        self.root = root
        self.campaign_id = campaign_id
        self._root_fd = root_fd
        self._root_identity = os.fstat(root_fd)
        self.latest = None
        self._namespace = uuid4().hex
        self._generations = count(1)
        self._drops = count()
        self._packet_drops = {"stale_action": count(), "late_action": count()}
        self._stop = Event()

    def current(self):
        ticket = self.latest
        generation = ticket.generation if ticket is not None else None
        if self.latest is ticket and generation is not None and generation._valid:
            return generation
        return None

    def record_drop(self, ticket, reason):
        marker = (reason,)
        if ticket.drop.setdefault("first", marker) is marker:
            next(self._drops)

    @property
    def drop_count(self):
        return next(copy(self._drops))

    @property
    def packet_drop_counts(self):
        return {reason: next(copy(counter)) for reason, counter in self._packet_drops.items()}

    def _pin_parent(self, stack):
        root_fd = self._root_fd
        _require_identity(self.root, self._root_identity)
        campaign = self.campaign_id.encode("utf-8").hex()
        with ExitStack() as pins:
            os.mkdir(".process-" + self._namespace, mode=0o700, dir_fd=root_fd)
            try:
                os.mkdir(campaign, mode=0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
            campaign_fd = pins.enter_context(_directory(campaign, dir_fd=root_fd))
            os.fsync(root_fd)
            parent = self.root / campaign
            witnesses = ((self.root, self._root_identity), (parent, os.fstat(campaign_fd)))
            stack.enter_context(pins.pop_all())
            return campaign_fd, parent, witnesses

    def _allocate(self, ticket, pinned):
        fd, parent, witnesses = pinned
        for path, witness in witnesses:
            _require_identity(path, witness)
        epoch = f"{self._namespace}-{next(self._generations)}"
        name = epoch.encode("utf-8").hex()
        os.mkdir(name, mode=0o700, dir_fd=fd)
        with _directory(name, dir_fd=fd) as generation_fd:
            os.fsync(fd)
            return Generation(ticket, epoch, parent / name, os.dup(generation_fd), witnesses)

    def run(self):
        with ExitStack() as stack:
            stack.callback(os.close, self._root_fd)
            pinned = None
            while not self._stop.is_set():
                ticket = self.latest
                if (ticket is not None and not ticket.attempted and (
                    (ticket.kind == "load" and ticket.terminal in _LOAD_TERMINALS)
                    or (ticket.kind == "startup" and ticket.terminal == "verified_startup")
                )):
                    ticket.attempted = True
                    try:
                        if pinned is None:
                            pinned = self._pin_parent(stack)
                        generation = self._allocate(ticket, pinned)
                        generation._require_paths()
                    except (AttributeError, OSError, ValueError):
                        self.record_drop(ticket, "allocation")
                    else:
                        if self.latest is ticket and not self._stop.is_set():
                            # Publishing onto this ticket cannot grant authority through a newer ticket.
                            ticket.generation = generation
                        if self.latest is not ticket or self._stop.is_set():
                            self.record_drop(ticket, "stale_activation")
                self._stop.wait(0.02)


@contextmanager
def observe_generations(root, campaign_id):
    """Enable the isolated issuer in an offline fixture for a verified campaign."""
    global _issuer
    game_root = Path.cwd().resolve()
    root = Path(root).absolute()
    if root.parent != game_root.parent or root == game_root:
        raise ValueError("Diary generations require a private sibling root")
    if not isinstance(campaign_id, str) or not campaign_id or len(campaign_id.encode("utf-8")) > 120:
        raise ValueError("Diary generations require a verified campaign ID")
    if _issuer is not None:
        raise RuntimeError("A diary generation issuer is already active")
    if (root.resolve(strict=True) != root or not Path("/proc/self/fd").is_dir()
            or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")):
        raise OSError("Diary generations require an unaliased root and anchored directory handles")
    with _directory(root) as root_fd:
        issuer = _Issuer(root, campaign_id, os.dup(root_fd))
    worker = Thread(target=issuer.run, name="diary-generation", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        os.close(issuer._root_fd)
        raise
    _issuer = issuer
    try:
        yield issuer
    finally:
        issuer.latest = None
        _issuer = None
        issuer._stop.set()
        worker.join(timeout=1)


def begin(kind):
    issuer = _issuer
    if issuer is None:
        return None
    ticket = _Transition(issuer, kind)
    issuer.latest = ticket
    return ticket


def complete(ticket, disposition):
    if ticket is None:
        return
    issuer = ticket.issuer
    if issuer.latest is not ticket:
        issuer.record_drop(ticket, "stale_completion")
    elif ticket.terminal is None:
        ticket.terminal = disposition


def revoke():
    issuer = _issuer
    if issuer is not None:
        issuer.latest = None


def current():
    issuer = _issuer
    return issuer.current() if issuer is not None else None


def is_current(generation):
    issuer = _issuer
    return issuer is None if generation is None else issuer is not None and issuer.current() is generation
