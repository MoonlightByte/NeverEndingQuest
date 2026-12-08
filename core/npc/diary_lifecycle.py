"""Optional diary lifecycle work. The canonical caller owns Save, Load and Reset."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from enum import Enum
from queue import Empty, SimpleQueue
from threading import TIMEOUT_MAX, Lock
from typing import Callable

from core.npc.diary_contracts import DiaryAttemptToken, DropReason
from core.npc.diary_store import (
    AttemptRecovery,
    DiaryReadReason,
    DiaryCommit,
    DiaryReadResult,
    DiaryReadStatus,
    DiaryStore,
    DiaryWriteStatus,
    FrozenDiaryReplay,
    PreviousLiveDiary,
    ReceiptState,
    SelectedDiary,
)


class DiaryLifecycleOperation(str, Enum):
    PREPARE_SAVE = "prepare_save"
    PREFLIGHT_LOAD = "preflight_load"
    COMPLETE_LOAD = "complete_load"
    FREEZE_REPLAY = "freeze_replay"
    FENCE_WORKERS = "fence_workers"
    COMPLETE_RESET = "complete_reset"
    RECONCILE = "reconcile"


class CanonicalDisposition(str, Enum):
    SELECTED_APPLIED = "selected_applied"
    PREVIOUS_RESTORED = "previous_restored"
    UNCHANGED = "unchanged"
    RESTORE_FAILED = "restore_failed"
    RESET_APPLIED = "reset_applied"


class DiaryLifecycleStatus(str, Enum):
    OK = "ok"
    EMPTY = "empty"
    SKIPPED = "skipped"
    BUSY = "busy"
    DEADLINE = "deadline"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    FENCED = "fenced"
    FENCE_QUEUED = "fence_queued"
    PARTIAL = "partial"


class DiaryLifecycleReason(str, Enum):
    WRONG_SCOPE = "wrong_scope"
    MISSING_PREFLIGHT = "missing_preflight"
    MISSING_PREVIOUS_PREIMAGE = "missing_previous_preimage"
    CANONICAL_UNCHANGED = "canonical_unchanged"
    CANONICAL_FAILED = "canonical_failed"
    WORKER_UNAVAILABLE = "worker_unavailable"


@dataclass(frozen=True)
class DiaryLifecycleScope:
    """The canonical host's campaign, selection and existing publication epoch."""

    campaign_id: str
    selection_id: str
    publication_epoch: str


@dataclass(frozen=True)
class PreparedDiaryLoad:
    """Frozen optional inventory from one preflight under the outgoing epoch."""

    scope: DiaryLifecycleScope
    archive: SelectedDiary
    deadline: float
    handoff_id: str


@dataclass(frozen=True)
class DiaryLifecycleOwnerOutcome:
    owner_id: str
    status: DiaryReadStatus
    reason: DiaryReadReason | None = None


class DiaryRecoveryAction(str, Enum):
    RECOVER_CLAIM = "recover_claim"
    PUBLISH_STAGED = "publish_staged"


@dataclass(frozen=True)
class DiaryRecoveryIssue:
    owner_id: str
    receipt_id: str
    action: DiaryRecoveryAction
    status: DiaryWriteStatus
    reason: DiaryReadReason | DropReason | None = None


@dataclass(frozen=True)
class DiaryRecoverySummary:
    published: int = 0
    released: int = 0
    deferred_owners: int = 0
    issues: tuple[DiaryRecoveryIssue, ...] = ()


@dataclass(frozen=True)
class DiaryLifecycleResult:
    """An optional result. The canonical outcome never follows from this status."""

    status: DiaryLifecycleStatus
    reason: DiaryLifecycleReason | DiaryReadReason | DropReason | None = None
    store_status: DiaryWriteStatus | None = None
    read_status: DiaryReadStatus | None = None
    archive: SelectedDiary | None = None
    prepared: PreparedDiaryLoad | None = None
    recovery: DiaryRecoverySummary | None = None
    owners: tuple[DiaryLifecycleOwnerOutcome, ...] = ()
    frozen_replay: FrozenDiaryReplay | None = None


@dataclass(frozen=True)
class DiaryLifecycleRequest:
    operation: DiaryLifecycleOperation
    scope: DiaryLifecycleScope
    canonical: CanonicalDisposition | None = None
    prepared: PreparedDiaryLoad | None = None
    outgoing_epoch: str | None = None
    previous_live: PreviousLiveDiary | None = None
    handoff_id: str | None = None


def _seconds_left(deadline):
    if type(deadline) not in (float, int):
        return 0.0
    try:
        return max(0.0, deadline - time.monotonic()) if math.isfinite(deadline) else 0.0
    except OverflowError:
        return 0.0


def _deadline_result():
    return DiaryLifecycleResult(DiaryLifecycleStatus.DEADLINE, DiaryReadReason.DEADLINE)


def _store_failure(result, *, view=None):
    status = {
        DiaryWriteStatus.BUSY: DiaryLifecycleStatus.BUSY,
        DiaryWriteStatus.DEADLINE: DiaryLifecycleStatus.DEADLINE,
        DiaryWriteStatus.CONFLICT: DiaryLifecycleStatus.FENCED,
        DiaryWriteStatus.INVALID_INPUT: DiaryLifecycleStatus.INVALID,
    }.get(result.status, DiaryLifecycleStatus.UNAVAILABLE)
    return DiaryLifecycleResult(status, result.reason, store_status=result.status,
                                read_status=None if view is None else view.status,
                                owners=() if view is None else _owner_outcomes(view))


def _owner_outcomes(view):
    outcomes = {owner: DiaryLifecycleOwnerOutcome(owner, DiaryReadStatus.OK)
                for owner in view.document["diaries"]}
    outcomes.update({owner: DiaryLifecycleOwnerOutcome(owner, result.status, result.reason)
                     for owner, result in view.owner_results.items()})
    return tuple(outcomes[owner] for owner in sorted(outcomes))


def _aggregate_read_status(view, owners):
    statuses = {view.status, *(owner.status for owner in owners)}
    if DiaryReadStatus.INVALID in statuses:
        return DiaryLifecycleStatus.INVALID
    if DiaryReadStatus.FELL_BACK in statuses:
        return DiaryLifecycleStatus.PARTIAL
    if DiaryReadStatus.OK in statuses:
        return DiaryLifecycleStatus.OK
    return DiaryLifecycleStatus.EMPTY


def _valid_scope(scope):
    return isinstance(scope, DiaryLifecycleScope) and all(
        isinstance(value, str) and value for value in (
            scope.campaign_id, scope.selection_id, scope.publication_epoch,
        )
    )


def _advanced_epoch(request):
    return (isinstance(request.outgoing_epoch, str) and bool(request.outgoing_epoch)
            and request.scope.publication_epoch != request.outgoing_epoch)


def _supervised(supervise, request, deadline):
    if _seconds_left(deadline) <= 0:
        return _deadline_result()
    try:
        result = supervise(request, deadline)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        if isinstance(result, DiaryLifecycleResult):
            return result
    except Exception:
        pass
    return DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE, DiaryLifecycleReason.WORKER_UNAVAILABLE)


@dataclass(frozen=True)
class _Job:
    request: DiaryLifecycleRequest
    deadline: float
    reply: SimpleQueue[DiaryLifecycleResult]


class DiaryLifecycleMailbox:
    """Independent relay slots for data requests, verified rollback and fencing.

    Data and rollback callers wait only to their own deadlines. Rollback has
    its own prestarted relay so a stalled preflight cannot reject its verified
    preimage or occupy its slot. Fences queue immediately on the control relay.
    The canonical host owns admission and the durable epoch. Workers hold only
    epoch-private locks, and cancellation is cleanup of the retired scope.

    The future adapters for SaveGameManager.create_save_game,
    SaveGameManager.restore_save_game_outcome, reset_global_state and
    perform_reset_logic call request outside the canonical gate, passing the
    remaining absolute monotonic deadline. The host runs serve_once,
    serve_rollback_once and serve_fence_once on independent relays. Each
    supervisor must enforce its deadline outside the worker and reclaim its
    slot only after the stalled work is stopped or fenced. Recover lost reaper
    signals and unfinished verified rollback from durable host state.
    """

    def __init__(self):
        self._requests: SimpleQueue[_Job] = SimpleQueue()
        self._flight = Lock()
        self._rollbacks: SimpleQueue[_Job] = SimpleQueue()
        self._rollback_slot = Lock()
        self._fences: SimpleQueue[DiaryLifecycleRequest] = SimpleQueue()

    def request(self, request: DiaryLifecycleRequest, *, deadline: float) -> DiaryLifecycleResult:
        if not isinstance(request, DiaryLifecycleRequest):
            return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID)
        if request.operation is DiaryLifecycleOperation.FENCE_WORKERS:
            if not _valid_scope(request.scope) or not _advanced_epoch(request):
                return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
            self._fences.put(request)
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCE_QUEUED)
        if (request.operation == DiaryLifecycleOperation.COMPLETE_LOAD
                and request.canonical == CanonicalDisposition.SELECTED_APPLIED
                and isinstance(request.prepared, PreparedDiaryLoad)):
            if _seconds_left(deadline) <= 0 or _seconds_left(request.prepared.deadline) <= 0:
                return _deadline_result()
            deadline = min(deadline, request.prepared.deadline)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        rollback = (request.operation is DiaryLifecycleOperation.COMPLETE_LOAD
                    and request.canonical is CanonicalDisposition.PREVIOUS_RESTORED)
        submitted = False
        if not rollback and not self._flight.acquire(blocking=False):
            return DiaryLifecycleResult(DiaryLifecycleStatus.BUSY)
        try:
            reply: SimpleQueue[DiaryLifecycleResult] = SimpleQueue()
            requests = self._rollbacks if rollback else self._requests
            requests.put(_Job(request, deadline, reply))
            submitted = True
        finally:
            if not rollback and not submitted:
                self._flight.release()
        remaining = _seconds_left(deadline)
        if remaining <= 0:
            return _deadline_result()
        try:
            result = reply.get(timeout=min(remaining, TIMEOUT_MAX))
        except Empty:
            return _deadline_result()
        return result if _seconds_left(deadline) > 0 else _deadline_result()

    def serve_once(
        self, supervise: Callable[[DiaryLifecycleRequest, float], DiaryLifecycleResult], *,
        idle_deadline: float,
    ) -> bool:
        """Relay one optional data job to the host's supervised worker."""
        return self._serve_job(self._requests, supervise, idle_deadline, release=self._flight.release)

    def serve_rollback_once(
        self, supervise: Callable[[DiaryLifecycleRequest, float], DiaryLifecycleResult], *,
        idle_deadline: float,
    ) -> bool:
        """Rebind a verified prior selection without waiting on the data relay."""
        if not self._rollback_slot.acquire(blocking=False):
            return False
        try:
            return self._serve_job(self._rollbacks, supervise, idle_deadline)
        finally:
            self._rollback_slot.release()

    @staticmethod
    def _serve_job(requests, supervise, idle_deadline, *, release=None):
        remaining = _seconds_left(idle_deadline)
        if remaining <= 0:
            return False
        try:
            job = requests.get(timeout=min(remaining, TIMEOUT_MAX))
        except Empty:
            return False
        try:
            result = _supervised(supervise, job.request, job.deadline)
        finally:
            if release is not None:
                release()
        job.reply.put(result if _seconds_left(job.deadline) > 0 else _deadline_result())
        return True

    def serve_fence_once(
        self, supervise_reaper: Callable[[DiaryLifecycleRequest, float], DiaryLifecycleResult], *,
        deadline: float,
    ) -> DiaryLifecycleResult | None:
        """Deliver one old-epoch signal on the independently supervised control relay.

        The budget is for this cleanup pass. A pending signal survives the
        caller's expiry. The host's reaper must accept duplicate signals for
        the same retired epoch and recheck actual canonical authority.
        """
        remaining = _seconds_left(deadline)
        if remaining <= 0:
            return None
        try:
            request = self._fences.get(timeout=min(remaining, TIMEOUT_MAX))
        except Empty:
            return None
        result = _supervised(supervise_reaper, request, deadline)
        if result.status in {DiaryLifecycleStatus.BUSY, DiaryLifecycleStatus.DEADLINE,
                             DiaryLifecycleStatus.UNAVAILABLE}:
            self._fences.put(request)
        return result


class DiaryLifecycleWorker:
    """Run inside the optional worker. Host adapters are the authority boundary.

    Capture returns only frozen, verified inventory bytes for the named Save.
    The store factory supplies the live epoch and selection proofs used at
    publication. The reaper verifies the advanced host epoch and signals old
    workers without joining them. Modules here have no provider dispatch path.
    """

    def __init__(
        self, open_store: Callable[[DiaryLifecycleScope], DiaryStore],
        capture: Callable[[DiaryLifecycleRequest, float], SelectedDiary],
        signal_reaper: Callable[[DiaryLifecycleScope, str, float], bool],
        *, admission_closed: Callable[[DiaryLifecycleScope], bool] | None = None,
    ):
        self._open_store = open_store
        self._capture = capture
        self._signal_reaper = signal_reaper
        self._admission_closed = admission_closed

    def run(self, request: DiaryLifecycleRequest, deadline: float) -> DiaryLifecycleResult:
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        if (not isinstance(request, DiaryLifecycleRequest)
                or not isinstance(request.operation, DiaryLifecycleOperation)
                or not _valid_scope(request.scope)):
            return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID, DiaryLifecycleReason.WRONG_SCOPE)
        try:
            if request.operation == DiaryLifecycleOperation.FENCE_WORKERS:
                return self._fence(request, deadline)
            if request.operation == DiaryLifecycleOperation.COMPLETE_LOAD:
                return self._complete_load(request, deadline)
            if request.operation == DiaryLifecycleOperation.COMPLETE_RESET:
                return self._complete_reset(request, deadline)
            store = self._store_for(request.scope)
            if _seconds_left(deadline) <= 0:
                return _deadline_result()
            if request.operation == DiaryLifecycleOperation.FREEZE_REPLAY:
                return self._freeze_replay(store, request, deadline)
            if request.operation == DiaryLifecycleOperation.RECONCILE:
                view = store.load(deadline=deadline)
                return self._summarize(store, view, deadline)
            preflight = request.operation == DiaryLifecycleOperation.PREFLIGHT_LOAD
            if preflight and (not isinstance(request.handoff_id, str) or not request.handoff_id):
                return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID, DiaryLifecycleReason.WRONG_SCOPE)
            archive = self._capture(request, deadline)
            if _seconds_left(deadline) <= 0:
                return _deadline_result()
            if not isinstance(archive, SelectedDiary) or archive.selection_id != request.scope.selection_id:
                return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID, DiaryLifecycleReason.WRONG_SCOPE)
            view = store.preflight_selected(archive, deadline=deadline)
            if view.reason == DiaryReadReason.DEADLINE or _seconds_left(deadline) <= 0:
                return _deadline_result()
            if preflight:
                if view.reason == DiaryReadReason.UNSUPPORTED_VERSION:
                    return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID, view.reason, read_status=view.status)
                return DiaryLifecycleResult(
                    DiaryLifecycleStatus.OK, view.reason, read_status=view.status,
                    prepared=PreparedDiaryLoad(request.scope, archive, deadline, request.handoff_id),
                    owners=_owner_outcomes(view),
                )
            return self._prepare_save(store, archive, view, deadline)
        except Exception:
            return DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE,
                                        DiaryLifecycleReason.WORKER_UNAVAILABLE)

    def _store_for(self, scope):
        store = self._open_store(scope)
        if store.campaign_id != scope.campaign_id:
            raise ValueError("Diary store belongs to another campaign")
        return store

    def _freeze_replay(self, store, request, deadline):
        scope = request.scope
        checker = self._admission_closed
        if checker is None or not isinstance(request.handoff_id, str) or not request.handoff_id:
            return DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE, DiaryReadReason.REPLAY_UNAVAILABLE)
        result = store.freeze_replay(admission_closed=lambda: checker(scope), deadline=deadline,
                                     handoff_id=request.handoff_id)
        if result.status != DiaryWriteStatus.OK:
            return _store_failure(result)
        frozen = result.value
        if (not isinstance(frozen, FrozenDiaryReplay) or frozen.campaign_id != scope.campaign_id
                or frozen.publication_epoch != scope.publication_epoch
                or frozen.handoff_id != request.handoff_id):
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
        return DiaryLifecycleResult(DiaryLifecycleStatus.OK, frozen_replay=frozen)

    @staticmethod
    def _prepare_save(store, archive, view, deadline):
        owners = _owner_outcomes(view)
        if view.status == DiaryReadStatus.EMPTY:
            return DiaryLifecycleResult(DiaryLifecycleStatus.EMPTY, read_status=view.status, owners=owners)
        if view.status != DiaryReadStatus.OK:
            return DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE, view.reason,
                                        read_status=view.status, owners=owners)
        checkpoints = []
        for owner in view.document["diaries"]:
            if _seconds_left(deadline) <= 0:
                return _deadline_result()
            result = store.make_owner_checkpoint(archive, owner, deadline=deadline)
            if result.status != DiaryWriteStatus.OK:
                return _store_failure(result, view=view)
            if result.value is not None:
                checkpoints.append(result.value)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        enrollment = store.enroll_save(archive, deadline=deadline)
        if enrollment.status != DiaryWriteStatus.OK:
            return _store_failure(enrollment, view=view)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        if type(enrollment.value) is not bool:
            return DiaryLifecycleResult(DiaryLifecycleStatus.INVALID)
        return DiaryLifecycleResult(
            DiaryLifecycleStatus.OK, read_status=view.status,
            archive=replace(archive, checkpoints=tuple(checkpoints), declared=True,
                            replay_protected=enrollment.value),
            owners=owners,
        )

    def _complete_load(self, request, deadline):
        if request.canonical is CanonicalDisposition.PREVIOUS_RESTORED:
            return self._rebind_previous(request, deadline)
        if request.canonical is CanonicalDisposition.UNCHANGED:
            return DiaryLifecycleResult(DiaryLifecycleStatus.SKIPPED, DiaryLifecycleReason.CANONICAL_UNCHANGED)
        if request.canonical is not CanonicalDisposition.SELECTED_APPLIED:
            return DiaryLifecycleResult(DiaryLifecycleStatus.SKIPPED, DiaryLifecycleReason.CANONICAL_FAILED)
        prepared = request.prepared
        if not isinstance(prepared, PreparedDiaryLoad):
            return DiaryLifecycleResult(DiaryLifecycleStatus.SKIPPED, DiaryLifecycleReason.MISSING_PREFLIGHT)
        if _seconds_left(prepared.deadline) <= 0 or _seconds_left(deadline) <= 0:
            return _deadline_result()
        deadline = min(deadline, prepared.deadline)
        scope = request.scope
        if (not _valid_scope(prepared.scope) or not isinstance(prepared.archive, SelectedDiary)
                or not isinstance(request.handoff_id, str) or not request.handoff_id
                or request.handoff_id != prepared.handoff_id
                or scope.campaign_id != prepared.scope.campaign_id
                or scope.selection_id != prepared.scope.selection_id
                or scope.selection_id != prepared.archive.selection_id
                or not _advanced_epoch(request)
                or prepared.scope.publication_epoch != request.outgoing_epoch):
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
        return self._restore(request, prepared.archive, deadline)

    def _rebind_previous(self, request, deadline):
        previous = request.previous_live
        if not isinstance(previous, PreviousLiveDiary):
            return DiaryLifecycleResult(DiaryLifecycleStatus.SKIPPED,
                                        DiaryLifecycleReason.MISSING_PREVIOUS_PREIMAGE)
        scope = request.scope
        if (scope.selection_id != previous.selection_id
                or not _advanced_epoch(request)
                or request.outgoing_epoch != previous.publication_epoch):
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
        # The rollback preimage and this request's deadline come from the host's
        # verified rollback, independently of the attempted selection's preflight.
        store = self._store_for(scope)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        result = store.rebind_previous_live(previous, deadline=deadline, handoff_id=request.handoff_id)
        return self._installed_result(store, result, deadline, reconcile=False)

    def _complete_reset(self, request, deadline):
        if request.canonical is not CanonicalDisposition.RESET_APPLIED:
            return DiaryLifecycleResult(DiaryLifecycleStatus.SKIPPED, DiaryLifecycleReason.CANONICAL_FAILED)
        if not _advanced_epoch(request):
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
        return self._restore(request, SelectedDiary(request.scope.selection_id, None), deadline)

    def _fence(self, request, deadline):
        if not _advanced_epoch(request):
            return DiaryLifecycleResult(DiaryLifecycleStatus.FENCED, DiaryLifecycleReason.WRONG_SCOPE)
        signaled = self._signal_reaper(request.scope, request.outgoing_epoch, deadline)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        return (DiaryLifecycleResult(DiaryLifecycleStatus.OK) if signaled is True else
                DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE,
                                     DiaryLifecycleReason.WORKER_UNAVAILABLE))

    def _restore(self, request, archive, deadline):
        store = self._store_for(request.scope)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        result = store.restore_selected(archive, deadline=deadline, outgoing_epoch=request.outgoing_epoch,
                                        handoff_id=request.handoff_id)
        return self._installed_result(store, result, deadline)

    def _installed_result(self, store, result, deadline, *, reconcile=True):
        if result.status != DiaryWriteStatus.OK:
            return _store_failure(result)
        if not isinstance(result.value, DiaryReadResult):
            return DiaryLifecycleResult(DiaryLifecycleStatus.UNAVAILABLE)
        if not reconcile:
            owners = _owner_outcomes(result.value)
            status = _aggregate_read_status(result.value, owners)
            if status == DiaryLifecycleStatus.OK and result.reason is not None:
                status = DiaryLifecycleStatus.PARTIAL
            return DiaryLifecycleResult(status, result.reason, read_status=result.value.status,
                                        owners=owners)
        return self._summarize(store, result.value, deadline, reason=result.reason, installed=True)

    @staticmethod
    def _summarize(store, view, deadline, *, reason=None, installed=False):
        if _seconds_left(deadline) <= 0 or view.reason == DiaryReadReason.DEADLINE:
            return _deadline_result()
        owners = _owner_outcomes(view)
        status = _aggregate_read_status(view, owners)
        if status == DiaryLifecycleStatus.EMPTY:
            return DiaryLifecycleResult(status, reason, read_status=view.status, owners=owners)
        if status == DiaryLifecycleStatus.INVALID and not installed:
            return DiaryLifecycleResult(status, reason or view.reason, read_status=view.status, owners=owners)
        if reason == DiaryReadReason.REPLAY_UNAVAILABLE or view.document.get("replayHold"):
            if status != DiaryLifecycleStatus.INVALID:
                status = DiaryLifecycleStatus.UNAVAILABLE
            return DiaryLifecycleResult(status, DiaryReadReason.REPLAY_UNAVAILABLE,
                                        read_status=view.status, owners=owners)
        recovery = _reconcile_pending(store, view, deadline)
        if _seconds_left(deadline) <= 0:
            return _deadline_result()
        if status == DiaryLifecycleStatus.OK and recovery.issues:
            status = DiaryLifecycleStatus.PARTIAL
        return DiaryLifecycleResult(status, reason or view.reason, read_status=view.status,
                                    recovery=recovery, owners=owners)


def _reconcile_pending(store, view, deadline):
    """Walk the installed owner queues in order. New or released heads stay pending."""
    published = released = 0
    blocked = set()
    issues = []
    receipts = sorted(view.document["receipts"].values(), key=lambda item: item["ordinal"])
    for receipt in receipts:
        if receipt["state"] != ReceiptState.PENDING:
            continue
        for owner in receipt["ownerIds"]:
            if _seconds_left(deadline) <= 0:
                return DiaryRecoverySummary(published, released, len(blocked), tuple(issues))
            if owner in blocked or owner in receipt["committedOwners"]:
                continue
            attempt = receipt["attempts"].get(owner)
            phase = attempt["phase"] if attempt is not None else None
            receipt_id = receipt["receiptId"]
            if phase == "claimed":
                token = DiaryAttemptToken(receipt_id, owner, attempt["lastBoundaryId"], attempt["count"])
                found = store.recover_attempt(token, deadline=deadline)
                if found.status != DiaryWriteStatus.OK:
                    issues.append(DiaryRecoveryIssue(owner, receipt_id, DiaryRecoveryAction.RECOVER_CLAIM,
                                                     found.status, found.reason))
                elif found.value == AttemptRecovery.RELEASED:
                    released += 1
                elif found.value == AttemptRecovery.COMMITTED:
                    continue
                elif found.value == AttemptRecovery.STAGED:
                    phase = "staged"
            if phase == "staged":
                if _seconds_left(deadline) <= 0:
                    return DiaryRecoverySummary(published, released, len(blocked), tuple(issues))
                applied = store.publish_staged(receipt_id, owner, deadline=deadline)
                if applied.status == DiaryWriteStatus.OK and isinstance(applied.value, DiaryCommit):
                    if not applied.value.retry_pending:
                        published += 1
                        continue
                    released += 1
                else:
                    issues.append(DiaryRecoveryIssue(owner, receipt_id, DiaryRecoveryAction.PUBLISH_STAGED,
                                                     applied.status, applied.reason))
            blocked.add(owner)
    return DiaryRecoverySummary(published, released, len(blocked), tuple(issues))
