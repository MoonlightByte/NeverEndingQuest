"""Drive one already saved rolling squeeze with injected host inputs and transport."""

from __future__ import annotations

import math
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Callable, Optional, Sequence, Union

from core.npc.diary_contracts import (
    BOUNDARY_FIELDS,
    AttemptFailure,
    BoundaryKind,
    BoundaryReceipt,
    BoundarySource,
    DiaryAttemptToken,
    DiaryContractError,
    DropReason,
    DroppedOperation,
    ReadingMode,
    SliceIdentity,
    WriterRequest,
    validate_boundary_source,
    validate_slice_identity,
    validate_writer_request,
    writer_record_view,
)
from core.npc.diary_store import (
    AttemptRecovery,
    DiaryCommit,
    DiaryCoverageBasis,
    DiaryDeadlineExpired,
    DiaryReadReason,
    DiaryReadStatus,
    DiaryStore,
    DiaryStoreConflict,
    DiaryStoreDamaged,
    DiaryStoreError,
    DiaryWriteResult,
    DiaryWriteStatus,
    FreshOwnerTurns,
    SavedRollingSqueeze,
)


class DiarySqueezeSuperseded(RuntimeError):
    """The host retired this operation's authority."""


class DiaryCoverageGap(str, Enum):
    IDS_MISSING = "ids_missing"
    IDS_DAMAGED = "ids_damaged"
    IDS_FOREIGN = "ids_foreign"
    IDS_UNALIGNED = "ids_unaligned"
    IDS_UNTRUSTED = "ids_untrusted"
    IDENTITY_UNPROVEN = "identity_unproven"
    DIARY_UNPROVEN = "diary_unproven"


@dataclass(frozen=True)
class DiaryCutEvidence:
    """Host attestation for this cut after independent saved identity checks."""

    campaign_id: str
    squeeze: SavedRollingSqueeze
    coverage_basis: DiaryCoverageBasis = DiaryCoverageBasis.EXISTING_DIARY


class DiarySendFailure(str, Enum):
    """NOT_SENT and UNAVAILABLE attest that no transport remains active."""

    NOT_SENT = "not_sent"
    UNAVAILABLE = "unavailable"
    UNKNOWN_DELIVERY = "unknown_delivery"


class DiaryOwnerStatus(str, Enum):
    NO_WORK = "no_work"
    DEFERRED = "deferred"
    RETRY_PENDING = "retry_pending"
    COMMITTED = "committed"
    DEADLINE = "deadline"


@dataclass(frozen=True)
class DiaryWriterInputs:
    """Host-approved inputs for one owner and the exact pending cut."""

    role: str
    profile: dict[str, Any]
    relationship_rows: tuple[dict[str, Any], ...] = ()
    offered_record_ids: tuple[str, ...] = ()
    support_refs: tuple[dict[str, Any], ...] = ()
    recorded_episode: dict[str, Any] | None = None


@dataclass(frozen=True)
class DiaryOwnerResult:
    owner_id: str
    status: DiaryOwnerStatus
    receipt_id: str | None = None
    sender_invoked: bool = False
    store_status: DiaryWriteStatus | None = None
    reason: DiaryReadReason | DropReason | DiarySendFailure | None = None
    commit: DiaryCommit | None = None
    dropped: tuple[DroppedOperation, ...] = ()


@dataclass(frozen=True)
class DiarySqueezeResult:
    admission_status: DiaryWriteStatus
    owners: tuple[DiaryOwnerResult, ...]
    reason: DiaryReadReason | DropReason | None = None
    coverage_gap: DiaryCoverageGap | None = None


PrepareWriter = Callable[[str, BoundaryReceipt, BoundarySource, dict, float], Optional[DiaryWriterInputs]]
SendWriter = Callable[[WriterRequest, DiaryAttemptToken, str, float], object]
VerifyCoverage = Callable[
    [SavedRollingSqueeze, BoundaryReceipt, BoundarySource, float], Union[DiaryCutEvidence, DiaryCoverageGap]
]


def _valid_deadline(deadline):
    try:
        return type(deadline) in (int, float) and math.isfinite(deadline)
    except OverflowError:
        return False


def _expired(deadline):
    return time.monotonic() >= deadline


def _cut(receipt):
    boundary = {key: value for key, value in receipt.items() if key in BOUNDARY_FIELDS}
    return boundary, receipt["source"]


def _coverage_proof(verify, squeeze, boundary, source, deadline):
    if _expired(deadline):
        raise TimeoutError()
    try:
        proof = verify(squeeze, deepcopy(boundary), deepcopy(source), deadline)
    except (DiarySqueezeSuperseded, TimeoutError):
        raise
    except Exception:
        proof = DiaryCoverageGap.IDENTITY_UNPROVEN
    if _expired(deadline):
        raise TimeoutError()
    if isinstance(proof, DiaryCoverageGap):
        return proof
    if (not isinstance(proof, DiaryCutEvidence) or not isinstance(proof.squeeze, SavedRollingSqueeze)
            or not isinstance(proof.coverage_basis, DiaryCoverageBasis)):
        return DiaryCoverageGap.IDENTITY_UNPROVEN
    if (proof.campaign_id != boundary["campaignId"]
            or proof.squeeze.publication_epoch != squeeze.publication_epoch):
        return DiaryCoverageGap.IDS_FOREIGN
    if proof.squeeze != squeeze:
        return DiaryCoverageGap.IDS_UNALIGNED
    return proof


def _store_result(owner_id, receipt_id, result, *, sender_invoked=False, dropped=()):
    commit = result.value if isinstance(result.value, DiaryCommit) else None
    if result.status == DiaryWriteStatus.DEADLINE:
        status = DiaryOwnerStatus.DEADLINE
    elif result.status == DiaryWriteStatus.OK and commit is not None and not commit.retry_pending:
        status = DiaryOwnerStatus.COMMITTED
    elif sender_invoked or (commit is not None and commit.retry_pending):
        status = DiaryOwnerStatus.RETRY_PENDING
    else:
        status = DiaryOwnerStatus.DEFERRED
    return DiaryOwnerResult(owner_id, status, receipt_id, sender_invoked, result.status,
                            result.reason, commit, dropped)


def _records(diary):
    return {key: record for rows in diary["sections"].values() for key, record in rows.items()}


def _writer_request(prepare, owner_id, receipt, diary, deadline):
    boundary, source = _cut(receipt)
    inputs = prepare(owner_id, deepcopy(boundary), deepcopy(source), deepcopy(diary), deadline)
    if inputs is None:
        return None
    if not isinstance(inputs, DiaryWriterInputs):
        raise DiaryContractError(DropReason.SHAPE)
    identity = next((person for person in source["people"] if person["id"] == owner_id), None)
    if identity is None:
        raise DiaryContractError(DropReason.OWNER)
    records = _records(diary)
    offered = []
    for key in inputs.offered_record_ids:
        if key not in records:
            raise DiaryContractError(DropReason.MISSING_DIARY_ENTRY)
        offered.append(writer_record_view(records[key]))
    request = WriterRequest(
        **deepcopy(source), boundary=deepcopy(boundary),
        companion={"identity": deepcopy(identity), "role": inputs.role, "profile": deepcopy(inputs.profile)},
        relationshipRows=deepcopy(list(inputs.relationship_rows)), baseDiaryRevision=diary["revision"],
        existingRecords=offered, supportRefs=deepcopy(list(inputs.support_refs)),
        recordedEpisode=deepcopy(inputs.recorded_episode),
    )
    validate_writer_request(request)
    return request, records


def _staged_or_claimed(store, owner_id, head, deadline):
    receipt_id = head["receiptId"]
    prior = head["attempts"].get(owner_id)
    if prior is None or prior["phase"] == "released":
        return None
    if prior["phase"] == "claimed":
        token = DiaryAttemptToken(receipt_id, owner_id, prior["lastBoundaryId"], prior["count"])
        recovered = store.recover_attempt(token, deadline=deadline)
        if recovered.status != DiaryWriteStatus.OK:
            return _store_result(owner_id, receipt_id, recovered)
        if recovered.value == AttemptRecovery.RELEASED:
            return None
        if recovered.value != AttemptRecovery.STAGED:
            return DiaryOwnerResult(owner_id, DiaryOwnerStatus.DEFERRED, receipt_id)
    published = store.publish_staged(receipt_id, owner_id, deadline=deadline)
    return _store_result(owner_id, receipt_id, published)


def _read_failure(view):
    if view.reason == DiaryReadReason.DEADLINE:
        return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=view.reason)
    if view.status == DiaryReadStatus.INVALID or view.reason == DiaryReadReason.EPISODE_UNAVAILABLE:
        return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=view.reason)
    return None


def _prepare_owner(prepare, owner_id, head, view, deadline):
    if _expired(deadline):
        return None, DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
    if (failure := _read_failure(view)) is not None:
        return None, failure
    result = DiaryWriteResult(DiaryWriteStatus.OK)
    prepared = None
    try:
        prepared = _writer_request(prepare, owner_id, head, view.diary, deadline)
    except DiarySqueezeSuperseded:
        raise
    except TimeoutError:
        return None, DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
    except DiaryContractError as exc:
        result = DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=exc.reason)
    except (KeyError, TypeError, ValueError, RecursionError):
        result = DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=DropReason.SHAPE)
    except Exception:
        result = DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE)
    if _expired(deadline):
        return None, DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
    return prepared, result


def _release_no_send(store, token, epoch, deadline, result):
    released = store.release_attempt(token, AttemptFailure.PROVIDER_UNAVAILABLE,
                                     deadline=deadline, publication_epoch=epoch)
    return result if released.status == DiaryWriteStatus.OK else released


def _send_and_apply(store, send, token, epoch, prepared, reading_mode, deadline):
    request = prepared[0]
    detached = deepcopy(request)
    if _expired(deadline):
        return DiaryOwnerResult(token.owner_id, DiaryOwnerStatus.DEADLINE, token.receipt_id,
                                reason=DiaryReadReason.DEADLINE)
    try:
        reply = send(detached, token, epoch, deadline)
    except DiarySqueezeSuperseded:
        raise
    except TimeoutError:
        return DiaryOwnerResult(token.owner_id, DiaryOwnerStatus.DEADLINE, token.receipt_id, True,
                                reason=DiaryReadReason.DEADLINE)
    except Exception:
        reply = DiarySendFailure.UNKNOWN_DELIVERY
    if _expired(deadline):
        return DiaryOwnerResult(token.owner_id, DiaryOwnerStatus.DEADLINE, token.receipt_id, True,
                                reason=DiaryReadReason.DEADLINE)
    if reply is DiarySendFailure.UNKNOWN_DELIVERY:
        return DiaryOwnerResult(token.owner_id, DiaryOwnerStatus.RETRY_PENDING, token.receipt_id, True,
                                reason=reply)
    if isinstance(reply, DiarySendFailure):
        released = store.release_attempt(token, AttemptFailure.PROVIDER_UNAVAILABLE,
                                         deadline=deadline, publication_epoch=epoch)
        result = _store_result(token.owner_id, token.receipt_id, released, sender_invoked=True)
        if released.status == DiaryWriteStatus.OK:
            return replace(result, reason=reply)
        return result
    try:
        batch, dropped = store.validate_claimed_writer_response(
            request, reply, reading_mode=reading_mode, attempt=token, deadline=deadline,
        )
    except DiaryDeadlineExpired:
        result = DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        return _store_result(token.owner_id, token.receipt_id, result, sender_invoked=True)
    except DiaryStoreConflict:
        result = DiaryWriteResult(DiaryWriteStatus.CONFLICT)
        return _store_result(token.owner_id, token.receipt_id, result, sender_invoked=True)
    except DiaryStoreDamaged as exc:
        result = DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=exc.reason)
        return _store_result(token.owner_id, token.receipt_id, result, sender_invoked=True)
    except DiaryStoreError:
        result = DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE)
        return _store_result(token.owner_id, token.receipt_id, result, sender_invoked=True)
    except (DiaryContractError, KeyError, TypeError, ValueError, RecursionError):
        batch, dropped = None, [DroppedOperation(DropReason.SHAPE)]
    if batch is None:
        result = store.release_attempt(token, AttemptFailure.INVALID_REPLY,
                                       deadline=deadline, publication_epoch=epoch)
    else:
        result = store.commit_operations(token.receipt_id, token.owner_id, batch.base_revision,
                                         batch, deadline=deadline)
    return _store_result(token.owner_id, token.receipt_id, result, sender_invoked=True,
                         dropped=tuple(dropped))


def _drive_owner(store, owner_id, wake, squeeze, prepare, send, reading_mode, deadline):
    if _expired(deadline):
        return DiaryOwnerResult(owner_id, DiaryOwnerStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
    pending = store.oldest_pending_receipt(owner_id, deadline=deadline)
    if pending.status != DiaryWriteStatus.OK:
        return _store_result(owner_id, None, pending)
    head = pending.value
    if head is None:
        return DiaryOwnerResult(owner_id, DiaryOwnerStatus.NO_WORK)
    receipt_id = head["receiptId"]
    recovery = _staged_or_claimed(store, owner_id, head, deadline)
    if recovery is not None:
        return recovery
    if wake is None:
        return DiaryOwnerResult(owner_id, DiaryOwnerStatus.DEFERRED, receipt_id)
    view = store.get_diary(owner_id, deadline=deadline)
    prepared, result = _prepare_owner(prepare, owner_id, head, view, deadline)
    if prepared is None:
        return _store_result(owner_id, receipt_id, result)
    claimed = store.claim_oldest_pending(owner_id, wake, squeeze=squeeze, deadline=deadline)
    if claimed.status != DiaryWriteStatus.OK or claimed.value is None:
        return _store_result(owner_id, receipt_id, claimed)
    attempt = claimed.value
    token = attempt.token
    epoch = squeeze.publication_epoch
    view = store.get_diary(owner_id, deadline=deadline)
    if (failure := _read_failure(view)) is not None:
        released = _release_no_send(store, token, epoch, deadline, failure)
        return _store_result(owner_id, token.receipt_id, released)
    if (_cut(attempt.receipt) != _cut(head) or prepared[0]["baseDiaryRevision"] != view.diary["revision"]
            or prepared[1] != _records(view.diary)):
        prepared, result = _prepare_owner(prepare, owner_id, attempt.receipt, view, deadline)
        if prepared is None:
            released = _release_no_send(store, token, epoch, deadline, result)
            return _store_result(owner_id, token.receipt_id, released)
    return _send_and_apply(store, send, token, epoch, prepared, reading_mode, deadline)


def drive_squeeze(
    store: DiaryStore, *, boundary: BoundaryReceipt, source: BoundarySource,
    squeeze: SavedRollingSqueeze, owner_ids: Sequence[str],
    verify_coverage: VerifyCoverage, prepare: PrepareWriter, send: SendWriter, deadline: float,
    trusted_turn_ids: frozenset[str] | None = None,
    reading_mode: ReadingMode = ReadingMode.OBSERVATION_BOUND,
    fresh: FreshOwnerTurns | None = None,
) -> DiarySqueezeResult:
    """Admit exact source and drive the oldest eligible head for each supplied owner.

    A coverage gap precedes every admission write. A write failure after
    coverage is proved may require reopening the whole atomic admission.
    The host supplies turn ID trust separately from saved diary coverage.
    Missing trust or any untrusted ID produces one gap and no owner work.
    The host proves selected Save ID continuity, supervises each callback at
    its supplied absolute deadline, and fences transport against the epoch.
    Each owner gets an equal share of the time left for unvisited owners.
    Prepare returns None when dispatch is unavailable. The sender returns a
    decoded reply or DiarySendFailure.
    Unknown delivery retains the claim until fencing is proved. A host
    supersession is signaled with DiarySqueezeSuperseded.
    """
    if (not isinstance(owner_ids, (list, tuple))
            or any(not isinstance(owner, str) or not owner for owner in owner_ids)):
        return DiarySqueezeResult(DiaryWriteStatus.INVALID_INPUT, (), DropReason.OWNER)
    owners = tuple(dict.fromkeys(owner_ids))
    gap = None
    evidence = None
    try:
        if not _valid_deadline(deadline):
            raise DiaryContractError(DropReason.SHAPE)
        if _expired(deadline):
            admitted = DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        else:
            if (not isinstance(squeeze, SavedRollingSqueeze)
                    or not isinstance(squeeze.publication_epoch, str) or not squeeze.publication_epoch
                    or not isinstance(reading_mode, ReadingMode)
                    or not callable(verify_coverage) or not callable(prepare) or not callable(send)
                    or boundary["kind"] != BoundaryKind.ROLLING
                    or boundary["sourceRevision"] != squeeze.source_revision):
                raise DiaryContractError(DropReason.RECEIPT)
            boundary, source = deepcopy(boundary), deepcopy(source)
            if not squeeze.turn_ids:
                gap = DiaryCoverageGap.IDS_MISSING
                raise DiaryContractError(DropReason.UNKEYED_TURN)
            identity = SliceIdentity(squeeze.turn_ids, squeeze.source_revision)
            validate_slice_identity(identity, boundary["turnRange"])
            if (not isinstance(trusted_turn_ids, frozenset)
                    or not trusted_turn_ids.issuperset(squeeze.turn_ids)):
                return DiarySqueezeResult(
                    DiaryWriteStatus.UNAVAILABLE, (), DiaryReadReason.COVERAGE_UNAVAILABLE,
                    DiaryCoverageGap.IDS_UNTRUSTED,
                )
            validate_boundary_source(boundary, source)
            if fresh is not None:
                if (not isinstance(fresh, FreshOwnerTurns) or not isinstance(fresh.owner_ids, frozenset)
                        or fresh.turn_ids != squeeze.turn_ids
                        or fresh.publication_epoch != squeeze.publication_epoch):
                    raise DiaryContractError(DropReason.RECEIPT)
            evidence = _coverage_proof(verify_coverage, squeeze, boundary, source, deadline)
            if isinstance(evidence, DiaryCoverageGap):
                gap = evidence
                admitted = DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=DiaryReadReason.COVERAGE_UNAVAILABLE)

    except TimeoutError:
        gap = DiaryCoverageGap.IDENTITY_UNPROVEN
        admitted = DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
    except DiaryContractError as exc:
        if gap is None:
            if exc.reason == DropReason.UNKEYED_TURN:
                gap = DiaryCoverageGap.IDS_DAMAGED
            elif exc.reason in {DropReason.RECEIPT, DropReason.TURN_NOT_IN_SLICE}:
                gap = DiaryCoverageGap.IDS_UNALIGNED
            else:
                gap = DiaryCoverageGap.IDENTITY_UNPROVEN
        admitted = DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=exc.reason)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        gap = DiaryCoverageGap.IDENTITY_UNPROVEN
        admitted = DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=DropReason.SHAPE)
    else:
        if isinstance(evidence, DiaryCutEvidence):
            admission = store.put_pending_squeeze(
                boundary, source, squeeze=squeeze, fresh_turns=fresh,
                coverage_basis=evidence.coverage_basis, deadline=deadline,
            )
            admitted = admission.write
            if admitted.status != DiaryWriteStatus.OK and not admission.coverage_proven:
                gap = DiaryCoverageGap.DIARY_UNPROVEN
    if admitted.status != DiaryWriteStatus.OK:
        return DiarySqueezeResult(admitted.status, tuple(_store_result(owner, None, admitted)
                                                       for owner in owners), admitted.reason, gap)
    results = []
    for index, owner in enumerate(owners):
        now = time.monotonic()
        owners_left = len(owners) - index
        owner_deadline = min(deadline, now + (deadline - now) / owners_left)
        try:
            results.append(_drive_owner(store, owner, admitted.value, squeeze, prepare, send,
                                        reading_mode, owner_deadline))
        except DiarySqueezeSuperseded:
            raise
        except TimeoutError:
            results.append(DiaryOwnerResult(owner, DiaryOwnerStatus.DEADLINE, reason=DiaryReadReason.DEADLINE))
        except Exception:
            failure = (DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
                       if _expired(owner_deadline) else DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE))
            results.append(_store_result(owner, None, failure))
    return DiarySqueezeResult(DiaryWriteStatus.OK, tuple(results))
