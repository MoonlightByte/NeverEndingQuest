"""Opt-in measurement of the existing rolling T108 gate."""

from __future__ import annotations

import sys
import time
from collections import Counter
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from itertools import count
from threading import Event, RLock, Thread

from core.npc import diary_generation
from core.npc.diary_source_packet import SceneSpans, SourcePacket

_active = None
_serials = count()
_MAX_SOURCES = 512
_MAX_SAMPLES = 64
_CLOSE_SECONDS = 1.0
_RETIRED = object()
_CLOSED = object()


@dataclass(frozen=True)
class Observation:
    serial: int
    reason: str
    turns: tuple[str, ...] = ()
    slot: str | None = None
    visit: tuple = ()
    attempt: tuple[str, int] | None = None
    window_id: int | None = None
    audience: tuple[str, ...] = ()
    source_proven: bool = False
    generation: str | None = None


@dataclass
class _Capture:
    serial: int
    key: tuple
    source: object
    arguments: dict
    turns: tuple
    deadline: float
    generation: object | None
    cell: dict
    faults: dict = field(default_factory=dict)
    slot: str | None = None
    scene_text: str | None = None
    reason: str | None = None
    publication: tuple | None = None


@dataclass(frozen=True)
class _Outcome:
    key: tuple
    observation: Observation
    packet: SourcePacket | None
    generation: object | None


@dataclass
class _Reservation:
    serial: int
    deadline: float
    generation: diary_generation.Generation | None
    key: tuple = ()
    source: object | None = None
    latest: Observation | None = None
    rejection: str | None = None
    proven: bool = False
    handoff: tuple[Observation, SourcePacket] | None = None
    capture: _Capture | None = None


@dataclass(frozen=True)
class _PacketHandoff:
    _generation: diary_generation.Generation
    _packet: SourcePacket

    def use(self, *, deadline):
        """Return a checked packet use without running a caller-supplied action."""
        authority = diary_generation.PacketAuthority(self._generation, deadline)
        if authority.current_epoch() is None:
            return None
        return _PacketUse(authority, self._packet)


@dataclass(frozen=True)
class _PacketUse:
    _authority: diary_generation.PacketAuthority
    _packet: SourcePacket

    @property
    def deadline(self):
        return self._authority.deadline

    def boundary_source(self):
        if self._authority.current_epoch() is None:
            return None
        source = diary_generation.PacketSource(self._packet.boundary_source(), self._authority)
        return source if self._authority.current_epoch() is not None else None

    def open_store(self):
        return self._authority.open_store()


class SourceProbe:
    def __init__(self):
        self.lock, self.stopped = RLock(), Event()
        self.tickets = {}
        self.outcomes = {}
        self._ordinals = count()
        self._cells = tuple({} for _ in range(_MAX_SOURCES))
        self._fence_at = None
        self._close_deadline = None
        # Commit 3 also runs without the optional generation module.
        self.generation = sys.modules.get("core.npc.diary_generation")

    def admission_slot(self):
        if self.stopped.is_set():
            return None
        ordinal = next(self._ordinals)
        if ordinal < _MAX_SOURCES and not self.stopped.is_set():
            return self._cells[ordinal]
        return None

    def enqueue(self, work, seconds, cell):
        generation = self.generation.current() if self.generation is not None else None
        args = work.arguments
        visit = (work.source.capture_epoch, str(args["party_tracker_data"].get("module") or ""),
                 str(args["leaving_location_id"] or ""), args["boundary_turn_id"].rsplit(".", 1)[0])
        capture = _Capture(next(_serials), (visit, work.turns), work.source, args, work.turns,
                           time.monotonic() + seconds, generation, cell)
        if cell.setdefault("entry", capture) is capture:
            work.diary_faults = capture.faults
            work.diary_ticket = capture

    def _seal(self):
        # Freeze a single ordinal boundary, then arbitrate every pre-fence slot.
        # A cell always has a first writer. There is no separate inbox append.
        if self._fence_at is not None:
            return
        self.stopped.set()
        self._fence_at = next(self._ordinals)
        for ordinal, cell in enumerate(self._cells):
            cell.setdefault("entry", "observer_shutdown" if ordinal < self._fence_at else _CLOSED)

    def _entries(self):
        return tuple(cell.get("entry") for cell in self._cells)

    def _settle(self, capture, row, packet=None):
        _install(self, capture, row, packet)

    def _fail(self, capture, reason):
        row = Observation(capture.serial, reason, capture.turns, capture.slot, capture.key[0])
        self._settle(capture, row)

    def _record_failure(self, capture, reason, *, fallback="observer_error"):
        try:
            self._fail(capture, reason)
        except Exception:
            _install_failure(self, capture, fallback)
        if capture.serial not in self.outcomes:
            _install_failure(self, capture, fallback)

    def _finish(self):
        for capture in self._entries():
            if type(capture) is _Capture:
                reason = capture.faults.get("reason", "observer_shutdown")
                _install_failure(self, capture, reason)

    def _ingest(self):
        for capture in self._entries():
            if type(capture) is not _Capture or capture.serial in self.tickets or capture.serial in self.outcomes:
                continue
            try:
                if (fault := capture.faults.get("reason")) is not None:
                    self._record_failure(capture, fault)
                    continue
                try:
                    ticket = submit(self, capture)
                except Exception:
                    self._record_failure(capture, "admission_fault")
                    continue
                if (type(ticket) is not _Reservation or not _matches_reservation(ticket, capture)
                        or ticket.capture is not None or ticket.latest is not None
                        or ticket.rejection is not None or ticket.handoff is not None or ticket.proven is not False):
                    self._record_failure(capture, "reservation_fault")
                    continue
                ticket.capture = capture
                if getattr(ticket, "generation", None) is not capture.generation:
                    ticket.rejection = "stale_generation"
                self.tickets[capture.serial] = (capture, ticket)
            except Exception:
                _install_failure(self, capture, "observer_error")

    def _call(self, hook, token, *args):
        try:
            return tap(hook, self, token, *args)
        except Exception:
            return None

    def _advance(self, ticket, closing, now):
        capture = ticket.capture
        if ticket.rejection:
            return
        fault = capture.faults.get("reason")
        if fault is not None:
            ticket.rejection = fault
            return
        if capture.reason is not None:
            ticket.rejection = capture.reason
            return
        if capture.slot is not None and ticket.latest is None and now < ticket.deadline:
            ticket.latest = self._call(offer, ticket, capture)
            if not _matches_observation(ticket.latest, capture, "gate_only", ()):
                ticket.latest = None
                ticket.rejection = "offer_fault"
                return
        publication = capture.publication
        if publication is None:
            status = capture.source.capture_status
            if status in ("attempted_unavailable", "superseded"):
                scene = capture.scene_text
                ticket.rejection = "blank_scene" if scene is not None and not scene.strip() else status
            elif closing or now >= ticket.deadline:
                if status == "not_started":
                    ticket.rejection = status
                else:
                    ticket.rejection = "observer_shutdown" if closing else "observer_deadline"
            return
        if now >= ticket.deadline:
            ticket.rejection = "observer_deadline"
            return
        if ticket.latest is None:
            ticket.rejection = "publication_fault"
            return
        if not capture.source.quiescent.is_set():
            if closing:
                ticket.rejection = "observer_shutdown"
            return
        companions = publication[2]
        audience = tuple(row["id"] for row in companions)
        observation = self._call(extracted, ticket.latest, companions)
        if not _matches_observation(observation, capture, "extraction", audience):
            ticket.rejection = "extraction_fault"
            return
        ticket.latest = observation
        if (self._call(published, ticket, observation, capture, publication) is not True
                or not _matches_handoff(ticket.handoff, observation, capture, publication[0])):
            ticket.rejection = ticket.rejection or "publication_fault"

    def _resolve(self, ticket, closing):
        capture = ticket.capture
        if not diary_generation.is_current(ticket.generation):
            return Observation(ticket.serial, "stale_generation", capture.turns, capture.slot, ticket.key[0])
        before = time.monotonic()
        self._advance(ticket, closing, before)
        offer = ticket.handoff[0] if ticket.handoff is not None else ticket.latest
        if offer is None:
            offer = Observation(ticket.serial, "unobserved", ticket.key[1], visit=ticket.key[0])
        reason = ticket.rejection
        if reason is None and not closing and before < ticket.deadline and ticket.handoff is None:
            return None
        reason = reason or (offer.reason if ticket.handoff is not None else "publication_missing")
        ticket.proven = reason == "extraction" and ticket.handoff is not None
        result = replace(offer, reason=reason, source_proven=ticket.proven,
                         audience=offer.audience if reason == "extraction" else ())
        if not diary_generation.is_current(ticket.generation):
            return Observation(ticket.serial, "stale_generation", offer.turns, offer.slot, ticket.key[0])
        if ticket.generation is not None:
            return replace(result, generation=ticket.generation.epoch)
        return result

    def _drain(self, closing=False):
        self._ingest()
        for serial, (capture, ticket) in tuple(self.tickets.items()):
            if serial in self.outcomes:
                del self.tickets[serial]
                continue
            try:
                if ticket.capture is not capture or not _matches_reservation(ticket, capture):
                    self._record_failure(capture, "observer_error")
                    continue
                row = self._resolve(ticket, closing)
                if row is not None:
                    packet = ticket.handoff[1] if row.source_proven else None
                    self._settle(capture, row, packet)
                    if serial not in self.outcomes:
                        _install_failure(self, capture, "observer_error")
            except Exception:
                _install_failure(self, capture, "observer_error")
            finally:
                if serial in self.outcomes:
                    self.tickets.pop(serial, None)

    def _observe(self):
        while not self.stopped.wait(0.02):
            with self.lock:
                if not self.stopped.is_set():
                    self._drain()
        with self.lock:
            self._drain(closing=True)

    def close(self, worker):
        if self._close_deadline is None:
            self._close_deadline = time.monotonic() + _CLOSE_SECONDS
        self._seal()
        try:
            worker.join(timeout=max(0, self._close_deadline - time.monotonic()))
        finally:
            # The observer can still own its lock or be parked inside a hook.
            self._finish()

    def report(self):
        """Count each loss and roll up only cuts with no known loss."""
        settled = self.outcomes.copy().values()
        failures = {item.key for item in settled
                    if not item.observation.source_proven and item.observation.reason != "covered"}
        counts = Counter()
        rows = []
        cuts = {}
        ordinal = self._fence_at if self._fence_at is not None else next(copy(self._ordinals))
        unkeyed = Counter(entry for entry in self._entries() if type(entry) is str)
        if ordinal > _MAX_SOURCES:
            unkeyed["capacity"] += ordinal - _MAX_SOURCES
        for item in settled:
            row = item.observation
            rows.append(row)
            if not row.source_proven and row.reason != "covered":
                counts[row.reason, False, row.attempt is not None, False] += 1
            elif item.key not in failures:
                previous = cuts.get(item.key)
                if previous is None or row.source_proven:
                    cuts[item.key] = row
        for row in cuts.values():
            # Unkeyed admission losses cannot establish a clean success for any cut.
            if not row.source_proven or not unkeyed:
                gate = row.attempt is not None
                counts[row.reason, row.source_proven, gate, row.source_proven and gate] += 1
        for reason, total in unkeyed.items():
            counts[reason, False, False, False] += total
        return dict(counts), tuple(rows[-_MAX_SAMPLES:])

    def packets(self):
        """Hand out generation-bound handles, each requiring use-time authority."""
        generation = diary_generation.current()
        if generation is None:
            return ()
        ready = {
            item.key: (item.observation, _PacketHandoff(generation, item.packet))
            for item in self.outcomes.copy().values()
            if item.generation is generation and item.packet is not None
        }
        return tuple(ready.values()) if diary_generation.is_current(generation) else ()


@contextmanager
def observe_sources():
    """Enable measurement for an offline run."""
    global _active
    if _active is not None:
        raise RuntimeError("A diary source probe is already active")
    probe = SourceProbe()
    worker = Thread(target=probe._observe, daemon=True)
    worker.start()
    _active = probe
    try:
        yield probe
    finally:
        _active = None
        probe.close(worker)


def active_probe():
    return _active


def _install(probe, capture, row, packet=None):
    # The serial's first outcome survives any later worker or close action.
    outcome = _Outcome(capture.key, row, packet, capture.generation)
    deadline = probe._close_deadline
    if packet is not None and deadline is not None and time.monotonic() >= deadline:
        _install_failure(probe, capture, "observer_shutdown")
        return
    probe.outcomes.setdefault(capture.serial, outcome)
    capture.cell["entry"] = _RETIRED


def _install_failure(probe, capture, reason):
    row = Observation(capture.serial, reason, capture.turns, visit=capture.key[0])
    _install(probe, capture, row)


def _matches_reservation(ticket, capture):
    return (type(ticket.serial) is int and ticket.serial == capture.serial
            and type(ticket.deadline) is float and ticket.deadline == capture.deadline
            and type(ticket.key) is tuple and ticket.key == capture.key
            and ticket.source is capture.source)


def _matches_observation(row, capture, reason, audience):
    scope = capture.source
    return (type(row) is Observation and type(row.serial) is int and row.serial == capture.serial
            and type(row.reason) is str and row.reason == reason
            and type(row.turns) is tuple and row.turns == capture.turns
            and type(row.visit) is tuple and row.visit == capture.key[0]
            and type(row.slot) is str and row.slot == capture.slot
            and type(row.attempt) is tuple and row.attempt == (scope.operation_id, id(scope))
            and type(row.window_id) is int and row.window_id == id(capture.arguments["segment_messages"])
            and type(row.audience) is tuple and row.audience == audience
            and row.source_proven is False and getattr(row, "generation", None) is None)


def _matches_handoff(handoff, observation, capture, episode_id):
    if type(handoff) is not tuple or len(handoff) != 2 or handoff[0] is not observation:
        return False
    packet = handoff[1]
    source = capture.source
    return (type(packet) is SourcePacket
            and packet.source_scope_id == id(source)
            and packet.source_revision == f"{source.operation_id}:{capture.serial}"
            and packet.campaign_epoch == source.capture_campaign_epoch and packet.episode_id == episode_id
            and tuple(turn for turn, _ in packet.turns) == capture.turns
            and packet.scene_bytes == capture.scene_text.encode("utf-8"))


def submit(probe, capture):
    """Reserve observer work after the capture path has queued the input."""
    return probe._call(reserve, capture)


def tap(hook, probe, token, *args):
    """Run an observer hook off the capture path, including at probe close."""
    if probe is None or token is None:
        return None
    try:
        if probe.lock.acquire(blocking=False):
            try:
                if not probe.stopped.is_set():
                    return hook(probe, token, *args)
            finally:
                probe.lock.release()
    except Exception:
        return None
    if probe.stopped.is_set():
        return hook(probe, token, *args)


def reserve(probe, capture):
    ticket = _Reservation(capture.serial, capture.deadline, diary_generation.current())
    ticket.key, ticket.source = capture.key, capture.source
    return ticket


def offer(probe, ticket, capture):
    scope = capture.source
    return Observation(ticket.serial, "gate_only", ticket.key[1], capture.slot,
                       ticket.key[0], (scope.operation_id, id(scope)), id(capture.arguments["segment_messages"]))


def extracted(probe, offered, companions):
    return replace(offered, reason="extraction", audience=tuple(row["id"] for row in companions))


def published(probe, ticket, observation, capture, publication):
    from core.npc.episode_extraction import flatten_scene

    episode_id, receipt, _present, player_name = publication
    source = ticket.source
    if receipt is None or not source.source_saved or not source.capture_completed:
        ticket.rejection = "missing_original_proof"
        return False
    try:
        spans = SceneSpans()
        for index, original in enumerate(capture.arguments["segment_messages"]):
            line = flatten_scene((original,))
            if line:
                spans.observe(index, original, original.get("role"), line)
        packet = spans.packet(ticket.key[1], source, ticket.serial, episode_id,
                              receipt, observation.audience, player_name)
        if packet is None or packet.scene_bytes != capture.scene_text.encode("utf-8"):
            ticket.rejection = "packet_fault"
            return False
    except Exception:
        ticket.rejection = "packet_fault"
        return False
    if time.monotonic() >= ticket.deadline:
        ticket.rejection = "observer_deadline"
        return False
    ticket.handoff = observation, packet
    ticket.proven = True
    return True
