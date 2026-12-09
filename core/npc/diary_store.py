"""Atomic persistence for companion diaries and accepted-slice receipts."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import groupby
from pathlib import Path
from typing import Callable, Generic, Mapping, Sequence, TypeVar

from jsonschema import Draft202012Validator

from core.npc.diary_contracts import (
    BOUNDARY_FIELDS,
    NEW_OPERATIONS,
    SECTION_KEYS,
    UNVERIFIED_FIELDS,
    _ENVELOPE_VALIDATOR,
    _OPERATION_VALIDATORS,
    AcceptedOperations,
    AttemptFailure,
    BoundaryKind,
    BoundaryReceipt,
    BoundarySource,
    DiaryAttemptToken,
    DiaryContractError,
    DropReason,
    ReadingMode,
    Section,
    SliceIdentity,
    operation_reading_mode,
    staged_create_count,
    validate_boundary_receipt,
    validate_boundary_source,
    validate_stored_record,
    validate_slice_identity,
    validate_turn_identities,
    validate_writer_request,
    validate_writer_response,
)
from core.npc.diary_generation import PacketSource
from utils.path_transaction_lock import path_transaction_lock


SCHEMA_VERSION = 4
_SOURCE_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
MAX_JSON_DEPTH = 64
DEFAULT_DIARY_PATH = Path("../.neq-diary-runtime/companion_diary.json")
DEFAULT_SCHEMA_PATH = Path(__file__).resolve().with_name("companion_diary_schema.json")
LOCK_SUFFIX = ".companion-diary.lock"


class ReceiptState(str, Enum):
    PENDING = "pending"
    COMMITTED = "committed"
    ABANDONED = "abandoned"


class AbandonReason(str, Enum):
    LINEAGE_SUPERSEDED = "lineage_superseded"
    SOURCE_INVALIDATED = "source_invalidated"


class DiaryReadStatus(str, Enum):
    OK = "ok"
    EMPTY = "empty"
    FELL_BACK = "fell_back"
    INVALID = "invalid"


class DiaryReadReason(str, Enum):
    MISSING = "missing"
    UNREADABLE = "unreadable"
    MALFORMED = "malformed"
    UNSUPPORTED_VERSION = "unsupported_version"
    WRONG_CAMPAIGN = "wrong_campaign"
    INVALID_STATE = "invalid_state"
    INVALID_RECEIPT = "invalid_receipt"
    INVALID_RECORD = "invalid_record"
    INVALID_AUDIENCE = "invalid_audience"
    DOCUMENT_TOO_DEEP = "document_too_deep"
    WRONG_SELECTION = "wrong_selection"
    DEADLINE = "deadline"
    REPLAY_UNAVAILABLE = "replay_unavailable"
    INVALID_STAGED_RESULT = "invalid_staged_result"
    EPISODE_UNAVAILABLE = "episode_unavailable"
    COVERAGE_UNAVAILABLE = "coverage_unavailable"


class DiaryCoverageBasis(str, Enum):
    EXISTING_DIARY = "existing_diary"
    VERIFIED_EMPTY = "verified_empty"


@dataclass(frozen=True)
class DiaryOwnerReadResult:
    status: DiaryReadStatus
    diary: dict
    reason: DiaryReadReason | None = None


@dataclass(frozen=True)
class DiaryReadResult:
    status: DiaryReadStatus
    document: dict
    reason: DiaryReadReason | None = None
    snapshot_reason: DiaryReadReason | None = None
    owner_results: dict[str, DiaryOwnerReadResult] = field(default_factory=dict)
    coverage_status: DiaryReadStatus = DiaryReadStatus.OK


@dataclass(frozen=True)
class DiaryCoverageResult:
    status: DiaryReadStatus
    covered: bool
    receipt: dict | None = None
    reason: DiaryReadReason | DropReason | None = None


class DiaryWriteStatus(str, Enum):
    OK = "ok"
    BUSY = "busy"
    DAMAGED = "damaged"
    CONFLICT = "conflict"
    INVALID_INPUT = "invalid_input"
    UNAVAILABLE = "unavailable"
    DEADLINE = "deadline"


class AttemptRecovery(str, Enum):
    RELEASED = "released"
    STAGED = "staged"
    COMMITTED = "committed"


_Value = TypeVar("_Value")


@dataclass(frozen=True)
class DiaryWriteResult(Generic[_Value]):
    status: DiaryWriteStatus
    value: _Value | None = None
    reason: DropReason | DiaryReadReason | None = None


@dataclass(frozen=True)
class _FileRead:
    document: dict | None
    reason: DiaryReadReason | None = None
    bad_owners: dict[str, DiaryReadReason] = field(default_factory=dict)
    invalid_receipts: frozenset[str] = frozenset()
    all_pending_fenced: bool = False


class DiaryStoreError(RuntimeError):
    """Diary persistence could not complete."""


class DiaryStoreBusy(DiaryStoreError):
    """The total lock acquisition budget expired."""


class DiaryDeadlineExpired(DiaryStoreError):
    """The caller's absolute operation deadline expired."""


class DiaryStoreDamaged(DiaryStoreError):
    """A writer cannot safely publish over an invalid live diary."""

    def __init__(self, reason):
        super().__init__("The current diary cannot be safely replaced")
        self.reason = reason


class DiaryStoreConflict(DiaryStoreError):
    """The requested receipt, lineage or base revision is stale."""


class DiaryStoreUnavailable(DiaryStoreError):
    """Local storage could not complete the operation."""


class DiaryStoreInputError(DiaryStoreError):
    """The host supplied an invalid diary operation."""

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


class _InvalidDocument(ValueError):
    def __init__(self, reason: DiaryReadReason):
        super().__init__(reason.value)
        self.reason = reason


class _InvalidPendingSource(ValueError):
    """A pending dependency cannot authorize owners whose work is still open."""


@dataclass(frozen=True)
class DiaryAttempt:
    token: DiaryAttemptToken
    receipt: dict


@dataclass(frozen=True)
class SavedRollingSqueeze:
    """Proof from the host's winning ordinary rolling history publication."""

    turn_ids: tuple[str, ...]
    source_revision: str
    publication_epoch: str | None


@dataclass(frozen=True)
class FreshOwnerTurns:
    """Accepted-turn hook proof for owners whose old pending data was fenced."""

    publication_epoch: str
    turn_ids: tuple[str, ...]
    owner_ids: frozenset[str]


@dataclass(frozen=True)
class SelectedOwnerCheckpoint:
    """One passive owner blob from the host's verified selected inventory."""

    selection_id: str
    owner_id: str
    sequence: int
    payload: bytes = field(repr=False)


@dataclass(frozen=True)
class SelectedDiary:
    """Diary bytes acquired from one frozen, verified canonical Save inventory."""

    selection_id: str
    primary: bytes | None
    checkpoints: tuple[SelectedOwnerCheckpoint, ...] = ()
    declared: bool = False
    replay_protected: bool = False


@dataclass(frozen=True)
class PreviousLiveDiary:
    """The exact old diary preimage from the host's verified rollback inventory."""

    selection_id: str
    publication_epoch: str
    primary: bytes | None


@dataclass(frozen=True)
class FrozenDiaryReplay:
    """Replay bytes captured after the host closed admission to the old scope."""

    campaign_id: str
    publication_epoch: str
    payload: bytes = field(repr=False)
    handoff_id: str | None = None


@dataclass(frozen=True)
class PendingReceiptResult:
    receipt: dict | None
    uncovered_runs: tuple[tuple[str, ...], ...] = ()
    covered: bool = False
    source_conflict: bool = False
    source_reused: bool = False
    nothing_to_do: bool = False
    attempt: DiaryAttempt | None = None

    @property
    def send_claimed(self) -> bool:
        return self.attempt is not None


@dataclass(frozen=True)
class PendingSqueezeAdmission:
    write: DiaryWriteResult[str]
    coverage_proven: bool


@dataclass(frozen=True)
class DiaryCommit:
    revision: int
    record_ids: tuple[str, ...]
    already_committed: bool = False
    retry_pending: bool = False


def _empty_diary():
    return {"revision": 0, "sections": {key: {} for key in SECTION_KEYS}}


def _receipt_boundary(receipt):
    return {key: value for key, value in receipt.items() if key in BOUNDARY_FIELDS}


def _public_receipt(receipt):
    return {key: value for key, value in receipt.items() if key != "sourceDigest"}


def _source_digest(boundary, source):
    """Bind the accepted content independently of serialization or owner reply order."""
    payload = json.dumps([boundary, source], ensure_ascii=True, sort_keys=True,
                         allow_nan=False, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(payload).hexdigest()


def _has_source_digest(receipt):
    witness = receipt.get("sourceDigest") if isinstance(receipt, dict) else None
    return isinstance(witness, str) and _SOURCE_DIGEST_PATTERN.fullmatch(witness) is not None


def _require_source_digests(receipts):
    if isinstance(receipts, dict) and any(not _has_source_digest(row) for row in receipts.values()):
        raise _InvalidDocument(DiaryReadReason.UNSUPPORTED_VERSION)


def _matches_source(receipt, source):
    try:
        return source is not None and receipt.get("sourceDigest") == _source_digest(_receipt_boundary(receipt), source)
    except (TypeError, ValueError, RecursionError):
        return False


def _owner_ids(source):
    return [person["id"] for person in source["people"] if person["kind"] == "companion"]


def _new_receipt(boundary, source, owners, ordinal, squeeze):
    return {
        **boundary,
        "sourceDigest": _source_digest(boundary, source),
        "state": ReceiptState.PENDING.value if owners else ReceiptState.COMMITTED.value,
        "source": source if owners else None,
        "ownerIds": owners,
        "ordinal": ordinal,
        "abandonReason": None,
        "attempts": {},
        "dispatchedOwners": [],
        "committedOwners": {},
        "squeezeTurnIds": list(squeeze.turn_ids) if squeeze else [],
        "stagedSource": None,
    }


def _residual_cut(boundary, source, start, stop):
    turns = source["acceptedTurns"]
    if start == 0 and stop == len(turns):
        return boundary, source
    selected = turns[start:stop]
    first = min(span["startByte"] for row in selected for span in row["spans"])
    last = max(span["endByte"] for row in selected for span in row["spans"])
    if any(span["startByte"] < last and first < span["endByte"]
           for row in turns[:start] + turns[stop:] for span in row["spans"]):
        raise DiaryContractError(DropReason.SHAPE)

    def relative_span(span):
        return {"startByte": span["startByte"] - first, "endByte": span["endByte"] - first}

    accepted = []
    for row in selected:
        turn = {**row, "spans": [relative_span(span) for span in row["spans"]]}
        if "observations" in turn:
            turn["observations"] = [
                {**obs, "literalSpan": relative_span(obs["literalSpan"])}
                if "literalSpan" in obs else obs for obs in row["observations"]
            ]
        accepted.append(turn)
    receipt_id = boundary["receiptId"]
    run = {**boundary, "receiptId": f"diary-run:{len(receipt_id)}:{receipt_id}:{start}:{stop}",
           "turnRange": [row["turnId"] for row in accepted]}
    scene = source["sceneText"].encode("utf-8")[first:last].decode("utf-8")
    return run, {**source, "sceneText": scene, "acceptedTurns": accepted}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate diary object key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


def _remaining(deadline):
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise DiaryStoreInputError("Supply a finite absolute monotonic deadline")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DiaryDeadlineExpired()
    return remaining


def _check_json_depth(value):
    # Unknown fields round-trip, so they must obey the same copy budget as
    # schema-owned data. Walk the tree without using Python's call stack.
    absent = object()
    stack = [iter((value,))]
    while stack:
        item = next(stack[-1], absent)
        if item is absent:
            stack.pop()
        elif isinstance(item, (dict, list)):
            if len(stack) > MAX_JSON_DEPTH:
                raise _InvalidDocument(DiaryReadReason.DOCUMENT_TOO_DEEP)
            stack.append(iter(item.values() if isinstance(item, dict) else item))


def _json_bytes(value):
    _check_json_depth(value)
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def _decode_json(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_invalid_constant)
    except RecursionError as exc:
        raise _InvalidDocument(DiaryReadReason.DOCUMENT_TOO_DEEP) from exc
    _check_json_depth(value)
    return value


def _preserve_file_metadata(source, target) -> None:
    """Prepare a replacement without widening permissions or changing its owner."""
    import stat

    source_info = os.stat(source)
    target_info = os.stat(target)
    if hasattr(os, "chown") and (source_info.st_uid, source_info.st_gid) != (
        target_info.st_uid, target_info.st_gid
    ):
        os.chown(target, source_info.st_uid, source_info.st_gid)
    os.chmod(target, stat.S_IMODE(source_info.st_mode))


def _sync_parent(path):
    if os.name != "nt":
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def _open_local_file(path, flags):
    return os.open(
        path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600,
    )


def _read_raw_diary(path):
    try:
        with open(path, "rb", opener=_open_local_file) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None, DiaryReadReason.UNREADABLE
            return handle.read(), None
    except FileNotFoundError:
        return None, DiaryReadReason.MISSING
    except OSError:
        return None, DiaryReadReason.UNREADABLE


def _private_generation_path(path, campaign_id, epoch):
    base = Path(path).resolve()
    # Canonical Save walks the entire game tree before filtering files.
    game_root = Path.cwd().resolve()
    campaign = campaign_id.encode("utf-8").hex()
    generation = epoch.encode("utf-8").hex() if epoch is not None else "inspection"
    target = (base.parent / campaign / generation / base.name).resolve()
    if any(game_root == path or game_root in path.parents for path in (base, target)):
        raise DiaryStoreInputError("Diary workers require storage outside the canonical game tree")
    return target


def _matching_receipts(document):
    return (
        receipt for receipt in document["receipts"].values()
        if not _legacy_abandoned_without_commits(receipt)
    )


def _legacy_abandoned_without_commits(receipt):
    return receipt["abandonReason"] == "legacy_abandoned" and not receipt["committedOwners"]


def _contains_in_order(outer, inner):
    if len(inner) > len(outer):
        return False
    try:
        offset = outer.index(inner[0])
    except ValueError:
        return False
    return outer[offset:offset + len(inner)] == inner


def _oldest_pending(document, owner_id, live_policy=None):
    return min(
        (receipt for receipt in _matching_receipts(document)
         if receipt["state"] == ReceiptState.PENDING and owner_id in receipt["ownerIds"]
         and owner_id not in receipt["committedOwners"]
         and (live_policy is None or live_policy.accepts(receipt, owner_id))),
        key=lambda receipt: receipt["ordinal"],
        default=None,
    )


def _retains_source(receipt):
    return any("episodeVersions" in outcome for outcome in receipt["committedOwners"].values())


def _try_claim(document, boundary, owner_id, squeeze, epoch, live_policy=None):
    if (owner_id is None or document["replayHold"] or boundary["state"] == ReceiptState.ABANDONED
            or owner_id in boundary["dispatchedOwners"]):
        return None
    if boundary["kind"] == BoundaryKind.ROLLING:
        if (squeeze is None or list(squeeze.turn_ids) != boundary["squeezeTurnIds"]
                or squeeze.source_revision != boundary["sourceRevision"]):
            return None
        if any(row["squeezeTurnIds"] == boundary["squeezeTurnIds"]
               and owner_id in row["dispatchedOwners"] for row in document["receipts"].values()):
            return None
    receipt = _oldest_pending(document, owner_id, live_policy)
    if receipt is None or receipt["ordinal"] > boundary["ordinal"]:
        return None
    if any(row["attempts"].get(owner_id, {}).get("phase") == "claimed"
           for row in document["receipts"].values()):
        return None
    last = receipt["attempts"].get(owner_id)
    if live_policy is not None and (last is not None or not live_policy.accepts(boundary, owner_id)):
        return None
    if (receipt is not boundary or last is not None) and boundary["kind"] != BoundaryKind.ROLLING:
        return None
    if last is not None:
        if (last["phase"] != "released" or
                document["receipts"][last["lastBoundaryId"]]["ordinal"] >= boundary["ordinal"]):
            return None
    count = 1 if last is None else last["count"] + 1
    boundary_id = boundary["receiptId"]
    receipt["attempts"][owner_id] = {
        "count": count, "lastBoundaryId": boundary_id, "phase": "claimed", "failure": None,
        "workerEpoch": epoch, "staged": None,
    }
    boundary["dispatchedOwners"].append(owner_id)
    return DiaryAttempt(DiaryAttemptToken(receipt["receiptId"], owner_id, boundary_id, count),
                        _public_receipt(receipt))


class DiaryStore:
    """Diary receipts scoped to the host's selected save view.

    Use private files for exactly one publication epoch. No diary path lock
    is acquired by canonical Save or Load. A retired worker can finish an OS
    operation only in its retired directory. An optional read scope is a label
    for the page adapter. A store deadline is checked between synchronous I/O
    steps and authority callbacks. The canonical host calls through
    DiaryLifecycleMailbox, which relays to a supervised DiaryLifecycleWorker.
    """

    def __init__(
        self,
        campaign_id: str,
        path: os.PathLike[str] | str = DEFAULT_DIARY_PATH,
        *,
        read_scope: str | None = None,
        schema_path: os.PathLike[str] | str = DEFAULT_SCHEMA_PATH,
        publication_epoch: str | None = None,
        current_publication_epoch: Callable[[], str] | None = None,
        current_episode_version: Callable[[str], str | None] | None = None,
        current_episode_versions: Callable[[], Mapping[str, str]] | None = None,
        replay_path: os.PathLike[str] | str | None = None,
        current_selection_id: Callable[[], str] | None = None,
        worker_is_fenced: Callable[[DiaryAttemptToken, str | None], bool] | None = None,
        frozen_replay: FrozenDiaryReplay | None = None,
        boundary_place=None,
        live_policy=None,
    ):
        if not isinstance(campaign_id, str) or not campaign_id:
            raise DiaryStoreInputError("Campaign must be a nonempty ID")
        if read_scope is not None and (not isinstance(read_scope, str) or not read_scope):
            raise DiaryStoreInputError("Read scope must be a nonempty host view label")
        if (publication_epoch is None) != (current_publication_epoch is None):
            raise DiaryStoreInputError("Bind both the publication epoch and its live reader")
        if publication_epoch is not None and (
            not isinstance(publication_epoch, str) or not publication_epoch
        ):
            raise DiaryStoreInputError("Publication epoch must be a nonempty host ID")
        self.campaign_id = campaign_id
        self._read_scope = read_scope
        try:
            self.path = _private_generation_path(path, campaign_id, publication_epoch)
            self._replay_path = (self.path.with_name("save_replay.json") if replay_path is None else
                                 _private_generation_path(replay_path, campaign_id, publication_epoch))
        except (TypeError, ValueError, OSError) as exc:
            raise DiaryStoreInputError("Invalid diary file path") from exc
        if self._replay_path == self.path:
            raise DiaryStoreInputError("Diary and replay files must be distinct")
        self._frozen_replay = frozen_replay
        self._boundary_place = copy.deepcopy(boundary_place)
        self._live_policy = live_policy
        self._publication_epoch = publication_epoch
        self._current_publication_epoch = current_publication_epoch
        self._packet_authority = None
        self._current_episode_version = current_episode_version
        self._current_episode_versions = current_episode_versions
        self._current_selection_id = current_selection_id
        self._worker_is_fenced = worker_is_fenced
        self._read_cache: dict[Path, tuple[bytes, _FileRead]] = {}
        try:
            schema = json.loads(Path(schema_path).read_text(encoding="ascii"))
        except (OSError, ValueError, TypeError) as exc:
            raise DiaryStoreUnavailable("Diary schema could not be loaded") from exc
        self._validator = Draft202012Validator(schema)

    def _validate_receipt(self, receipt_id, receipt, receipts):
        if receipt_id != receipt["receiptId"] or receipt["campaignId"] != self.campaign_id:
            raise ValueError("Receipt identity does not match its storage key")
        owners = set(receipt["ownerIds"])
        completed = set(receipt["committedOwners"])
        if not completed <= set(receipt["attempts"]) <= owners:
            raise ValueError("Receipt owner sets are inconsistent")
        boundary = _receipt_boundary(receipt)
        source = receipt["source"]
        if receipt["state"] == ReceiptState.PENDING or _retains_source(receipt):
            try:
                validate_boundary_source(boundary, source)
                if not owners <= set(_owner_ids(source)):
                    raise ValueError("Pending receipt does not match its source owners")
                if not _matches_source(receipt, source):
                    raise ValueError("Pending source does not match its acceptance witness")
            except (ValueError, KeyError, TypeError) as exc:
                raise _InvalidPendingSource() from exc
        else:
            validate_boundary_receipt(boundary)
            if source is not None:
                raise ValueError("Terminal diary receipt still holds raw source")
        if ((receipt["state"] == ReceiptState.COMMITTED) != (completed == owners)
                or (receipt["state"] == ReceiptState.ABANDONED) != (receipt["abandonReason"] is not None)):
            raise ValueError("Receipt state does not match completed owners")
        squeeze = receipt["squeezeTurnIds"]
        validate_turn_identities(squeeze)
        if squeeze and (receipt["kind"] != BoundaryKind.ROLLING
                        or not _contains_in_order(squeeze, receipt["turnRange"])):
            raise ValueError("Receipt does not match its saved squeeze")
        for owner, attempt in receipt["attempts"].items():
            trigger = receipts.get(attempt["lastBoundaryId"])
            if (trigger is None or trigger["ordinal"] < receipt["ordinal"]
                    or (owner not in trigger["dispatchedOwners"] and receipt["state"] != "abandoned"
                        and attempt["phase"] != "committed"
                        and not (trigger is receipt and (attempt["phase"] == "staged" or
                                 attempt["failure"] == AttemptFailure.SOURCE_SUPERSEDED)))):
                raise ValueError("A diary attempt has no valid dispatch boundary")
            if ((attempt["phase"] == "committed") != (owner in completed)
                    or (attempt["phase"] == "released") != (attempt["failure"] is not None)):
                raise ValueError("A diary attempt has an inconsistent outcome")

    @staticmethod
    def _terminal_from_corrupt_source(row, bad_owners):
        guarded = {owner for owner, outcome in row["committedOwners"].items()
                   if "episodeVersions" in outcome}
        if row["state"] != ReceiptState.PENDING and not guarded:
            raise ValueError("Source on a terminal receipt")
        completed = set(row["committedOwners"]) - guarded
        pending = set(row["ownerIds"]) - completed
        if not pending:
            raise ValueError("Invalid pending owner set")
        bad_owners.update(dict.fromkeys(pending, DiaryReadReason.INVALID_RECEIPT))
        return {**row, "state": "committed", "source": None, "stagedSource": None, "abandonReason": None,
                "committedOwners": {owner: row["committedOwners"][owner] for owner in completed},
                "ownerIds": [owner for owner in row["ownerIds"] if owner in completed],
                "attempts": {owner: attempt for owner, attempt in row["attempts"].items()
                             if owner in completed}}

    def _inspect_document(self, document, *, repair_unused_staged_source=True):
        bad_owners = {}
        invalid_receipts = set()
        invalid_sources = set()
        invalid_staged_sources = set()
        for error in self._validator.iter_errors(document):
            path = tuple(error.absolute_path)
            if (len(path) >= 2 and path[0] == "diaries" and
                    isinstance(path[1], str) and path[1]):
                bad_owners[path[1]] = DiaryReadReason.INVALID_RECORD
                continue
            if len(path) >= 2 and path[0] == "receipts" and isinstance(path[1], str):
                missing = set()
                if len(path) == 2 and error.validator == "required" and isinstance(error.instance, dict):
                    missing = set(error.validator_value) - error.instance.keys()
                if (len(path) >= 3 and path[2] == "source") or (
                    "source" in missing and missing <= {"source", "stagedSource"}
                ):
                    invalid_sources.add(path[1])
                elif (len(path) >= 3 and path[2] == "stagedSource") or missing == {"stagedSource"}:
                    invalid_staged_sources.add(path[1])
                elif len(path) >= 4 and path[2] == "committedOwners":
                    bad_owners[path[3]] = DiaryReadReason.INVALID_RECEIPT
                elif (len(path) >= 5 and path[2] == "attempts" and path[4] == "staged") or (
                    len(path) == 4 and path[2] == "attempts" and isinstance(error.instance, dict)
                    and {"count", "lastBoundaryId", "phase", "failure", "workerEpoch"} <= error.instance.keys()
                    and "staged" not in error.instance
                ):
                    bad_owners[path[3]] = DiaryReadReason.INVALID_STAGED_RESULT
                else:
                    invalid_receipts.add(path[1])
                continue
            reason = {"diaries": DiaryReadReason.INVALID_RECORD,
                      "receipts": DiaryReadReason.INVALID_RECEIPT}.get(
                          path[0] if path else None, DiaryReadReason.INVALID_STATE,
                      )
            raise _InvalidDocument(reason)
        if document["campaignId"] != self.campaign_id:
            raise _InvalidDocument(DiaryReadReason.WRONG_CAMPAIGN)
        claimed_turns = {}
        ordinals = {}
        wakes = {}
        receipts = dict(document["receipts"])
        for key, row in document["receipts"].items():
            if key in invalid_receipts:
                continue
            try:
                try:
                    if key in invalid_sources:
                        raise _InvalidPendingSource()
                    self._validate_receipt(key, row, receipts)
                except _InvalidPendingSource:
                    row = self._terminal_from_corrupt_source(row, bad_owners)
                    self._validate_receipt(key, row, receipts)
                    receipts[key] = row
                    invalid_staged_sources.discard(key)
            except (ValueError, KeyError, TypeError):
                invalid_receipts.add(key)
                continue
            identities = [(ordinals, row["ordinal"])]
            if not _legacy_abandoned_without_commits(row):
                identities.extend((claimed_turns, turn) for turn in row["turnRange"])
            if row["squeezeTurnIds"]:
                identities.extend((wakes, (owner, tuple(row["squeezeTurnIds"])))
                                  for owner in row["dispatchedOwners"])
            for index, ident in identities:
                earlier = index.setdefault(ident, key)
                if earlier != key:
                    invalid_receipts.update((key, earlier))
        all_pending_fenced = False
        for key in invalid_receipts:
            row = receipts[key]
            owners = row.get("ownerIds") if isinstance(row, dict) else None
            if not isinstance(owners, list) or any(not isinstance(owner, str) for owner in owners):
                all_pending_fenced = True
                continue
            bad_owners.update(dict.fromkeys(owners, DiaryReadReason.INVALID_RECEIPT))
        for key, row in receipts.items():
            if key in invalid_receipts:
                continue
            # The staged copy proves only outcomes still in the staged phase.
            # The validated original source remains authority for other owners.
            staged_owners = [owner for owner, attempt in row["attempts"].items()
                             if attempt["phase"] == "staged"]
            staged_source = row.get("stagedSource")
            if staged_owners:
                if key in invalid_staged_sources or not _matches_source(row, staged_source):
                    for owner in staged_owners:
                        bad_owners.setdefault(owner, DiaryReadReason.INVALID_STAGED_RESULT)
            elif key in invalid_staged_sources or staged_source is not None:
                if not repair_unused_staged_source:
                    raise _InvalidDocument(DiaryReadReason.INVALID_STAGED_RESULT)
                receipts[key] = {**row, "stagedSource": None}
            for owner, attempt in row["attempts"].items():
                if attempt["phase"] != "committed" and attempt["lastBoundaryId"] in invalid_receipts:
                    bad_owners[owner] = DiaryReadReason.INVALID_RECEIPT
                elif owner not in bad_owners:
                    try:
                        if attempt["phase"] == "staged":
                            self._validate_staged_payload(row, owner, attempt.get("staged"))
                        elif attempt.get("staged") is not None:
                            raise ValueError("Staged evidence on an unstaged attempt")
                    except (ValueError, KeyError, TypeError, RecursionError, DiaryStoreInputError):
                        bad_owners[owner] = DiaryReadReason.INVALID_STAGED_RESULT
        outcomes = {}
        for receipt in sorted((row for key, row in receipts.items() if key not in invalid_receipts),
                              key=lambda row: row["ordinal"]):
            for owner_id, outcome in receipt["committedOwners"].items():
                outcomes.setdefault(owner_id, {})[receipt["receiptId"]] = outcome
        owners = document["diaries"]
        for owner_id in owners.keys() | outcomes.keys():
            if owner_id in bad_owners:
                continue
            try:
                self._validate_owner(owner_id, owners.get(owner_id), outcomes.get(owner_id, {}))
            except _InvalidDocument as exc:
                bad_owners[owner_id] = exc.reason
        return _FileRead({**document, "receipts": receipts}, bad_owners=bad_owners,
                         invalid_receipts=frozenset(invalid_receipts),
                         all_pending_fenced=all_pending_fenced)

    @staticmethod
    def _validate_owner(owner_id, diary, outcomes):
        if diary is None:
            raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
        seen = set()
        versions = {}
        written = {}
        guarded = any("episodeVersions" in outcome for outcome in outcomes.values())
        order = {receipt: index for index, receipt in enumerate(outcomes)}
        for section, records in diary["sections"].items():
            for record_id, record in records.items():
                try:
                    validate_stored_record(record)
                except DiaryContractError as exc:
                    raise _InvalidDocument(DiaryReadReason.INVALID_RECORD) from exc
                if (record_id in seen or record_id != record["id"]
                        or section != record["section"] or record["revision"] > diary["revision"]):
                    raise _InvalidDocument(DiaryReadReason.INVALID_RECORD)
                seen.add(record_id)
                last = -1
                for version in (*record["history"], record):
                    if owner_id not in version["visibility"]["knownByIds"]:
                        raise _InvalidDocument(DiaryReadReason.INVALID_AUDIENCE)
                    outcome = outcomes.get(version["receiptId"])
                    if outcome is None or record_id not in outcome["recordIds"]:
                        raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
                    sequence = order[version["receiptId"]]
                    if guarded and sequence <= last:
                        raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
                    last = sequence
                    written.setdefault(version["receiptId"], set()).add(record_id)
                    if version["basis"]["kind"] == "episode":
                        used = versions.setdefault(version["receiptId"], {})
                        episode = version["basis"]["episodeId"]
                        prior = used.setdefault(episode, version["episodeVersion"])
                        if prior != version["episodeVersion"]:
                            raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
        dependency = {}
        prior_revision = None
        for receipt_id, outcome in outcomes.items():
            if outcome["revision"] > diary["revision"] or not set(outcome["recordIds"]) <= seen:
                raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
            dependency.update(versions.get(receipt_id, {}))
            if outcome.get("episodeVersions", {}) != dependency:
                raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
            if dependency and (set(outcome["recordIds"]) != written.get(receipt_id, set()) or
                               (prior_revision is not None and outcome["revision"] !=
                                prior_revision + bool(outcome["recordIds"]))):
                raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
            prior_revision = outcome["revision"]
        if dependency and prior_revision != diary["revision"]:
            raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)

    def _validate_document(self, document):
        _require_source_digests(document.get("receipts"))
        inspected = self._inspect_document(document, repair_unused_staged_source=False)
        if inspected.invalid_receipts:
            raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
        if inspected.bad_owners:
            raise _InvalidDocument(next(iter(inspected.bad_owners.values())))

    def _empty_document(self):
        return {"version": SCHEMA_VERSION, "campaignId": self.campaign_id,
                "revision": 0, "publicationEpoch": self._publication_epoch,
                "fencedOwners": [], "fenceAll": False, "replayBindings": {}, "replayHold": False,
                "diaries": {}, "receipts": {}}

    def _invalid_read(self, reason):
        return DiaryReadResult(DiaryReadStatus.INVALID, self._empty_document(), reason,
                               coverage_status=DiaryReadStatus.INVALID)

    def _read_document(self, path):
        raw, reason = _read_raw_diary(path)
        if raw is None:
            return _FileRead(None, reason)
        # Save can restore mtime and size. Compare the exact serialized bytes
        # only to reuse validation, never to identify a turn or match prose.
        cached = self._read_cache.get(path)
        if cached is not None and cached[0] == raw:
            return cached[1]
        result = self._parse_document(raw)
        self._read_cache[path] = (raw, result)
        return result

    def _parse_document(self, raw):
        try:
            document = _decode_json(raw)
        except _InvalidDocument as exc:
            return _FileRead(None, exc.reason)
        except ValueError:
            return _FileRead(None, DiaryReadReason.MALFORMED)
        if not isinstance(document, dict) or "version" not in document:
            return _FileRead(None, DiaryReadReason.INVALID_STATE)
        version = document["version"]
        if type(version) is not int or version != SCHEMA_VERSION:
            return _FileRead(None, DiaryReadReason.UNSUPPORTED_VERSION)
        try:
            _require_source_digests(document.get("receipts"))
            if "campaignId" in document and document["campaignId"] != self.campaign_id:
                return _FileRead(None, DiaryReadReason.WRONG_CAMPAIGN)
            return self._inspect_document(document)
        except _InvalidDocument as exc:
            return _FileRead(None, exc.reason)
        except (ValueError, RecursionError, TypeError, KeyError, AttributeError):
            return _FileRead(None, DiaryReadReason.INVALID_STATE)

    def _read_view(self, deadline, *, raw=False, owner=None):
        try:
            _remaining(deadline)
            self._check_publication_epoch()
            _remaining(deadline)
            primary = self._read_document(self.path)
            _remaining(deadline)
            self._check_publication_epoch()
            _remaining(deadline)
            if primary.document is None:
                if primary.reason == DiaryReadReason.MISSING:
                    return DiaryReadResult(DiaryReadStatus.EMPTY, self._empty_document(), primary.reason,
                                           coverage_status=DiaryReadStatus.EMPTY)
                return self._invalid_read(primary.reason)
            if primary.document["publicationEpoch"] != self._publication_epoch:
                return self._invalid_read(DiaryReadReason.WRONG_SELECTION)
            view = self._display_view(primary)
            if raw:
                return view
            view = self._project_view(view, deadline, owner=owner)
            self._check_publication_epoch()
            _remaining(deadline)
            return view
        except (DiaryStoreConflict, DiaryStoreUnavailable) as exc:
            reason = (DiaryReadReason.WRONG_SELECTION if isinstance(exc, DiaryStoreConflict)
                      else DiaryReadReason.UNREADABLE)
            return self._invalid_read(reason)
        except RecursionError:
            return self._invalid_read(DiaryReadReason.DOCUMENT_TOO_DEEP)

    @staticmethod
    def _guarded_receipts(document, owner):
        return sorted((row for row in document["receipts"].values()
                       if "episodeVersions" in row["committedOwners"].get(owner, {})),
                      key=lambda row: row["ordinal"])

    def _observe_episode_versions(self, episodes, deadline):
        """Observe one detached ledger snapshot, or use the single-episode adapter."""
        _remaining(deadline)
        if not episodes:
            return {}
        snapshot = self._current_episode_versions
        lookup = self._current_episode_version
        try:
            if snapshot is not None:
                current = snapshot()
                observed = {episode: current.get(episode) for episode in episodes}
            elif len(episodes) == 1 and lookup is not None:
                episode = next(iter(episodes))
                observed = {episode: lookup(episode)}
            else:
                observed = {}
        except Exception:
            observed = {}
        _remaining(deadline)
        return observed

    @staticmethod
    def _episode_agreement(versions, observed):
        unknown = False
        for episode, version in versions.items():
            current = observed.get(episode)
            if not isinstance(current, str) or not current:
                unknown = True
            elif current != version:
                return False
        return None if unknown else True

    def _check_version_witness(self, versions, deadline):
        return self._episode_agreement(versions, self._observe_episode_versions(versions, deadline))

    @staticmethod
    def _rewind_guarded(document, owner, rows):
        diary = document["diaries"][owner]
        for row in reversed(rows):
            outcome = row["committedOwners"].pop(owner)
            for records in diary["sections"].values():
                for record_id in outcome["recordIds"]:
                    record = records.get(record_id)
                    if record is None:
                        continue
                    history = record["history"]
                    if history:
                        records[record_id] = {**history[-1], "history": history[:-1]}
                    else:
                        del records[record_id]
            diary["revision"] -= bool(outcome["recordIds"])
            if row["state"] != ReceiptState.ABANDONED:
                row["state"] = ReceiptState.PENDING.value
            row["attempts"][owner].update(phase="released", staged=None,
                                          failure=AttemptFailure.SOURCE_SUPERSEDED.value)
            if row["state"] == ReceiptState.ABANDONED and not _retains_source(row):
                row["source"] = None

    @staticmethod
    def _release_dependent_stages(document, owner, after):
        for row in document["receipts"].values():
            attempt = row["attempts"].get(owner)
            if row["ordinal"] > after and attempt is not None and attempt["phase"] == "staged":
                attempt.update(phase="released", staged=None,
                               failure=AttemptFailure.SOURCE_SUPERSEDED.value)
                if all(item["phase"] != "staged" for item in row["attempts"].values()):
                    row["stagedSource"] = None

    def _reconcile_guarded(self, document, owner, deadline, *, project=False):
        rows = self._guarded_receipts(document, owner)
        if not rows:
            return False, True
        versions = rows[-1]["committedOwners"][owner]["episodeVersions"]
        observed = self._observe_episode_versions(versions, deadline)
        for index, row in enumerate(rows):
            versions = row["committedOwners"][owner]["episodeVersions"]
            verdict = self._episode_agreement(versions, observed)
            if verdict is not True:
                if verdict is None and not project:
                    raise DiaryStoreUnavailable("The conditional diary outcome cannot be resolved")
                self._rewind_guarded(document, owner, rows[index:])
                self._release_dependent_stages(document, owner, row["ordinal"])
                return True, verdict
        return False, True

    def _project_view(self, view, deadline, *, owner=None):
        guarded = {owner for row in view.document["receipts"].values()
                   for owner, outcome in row["committedOwners"].items()
                   if "episodeVersions" in outcome and owner in view.document["diaries"]}
        if owner is not None:
            guarded.intersection_update((owner,))
        if not guarded:
            return view
        document = copy.deepcopy(view.document)
        owners = dict(view.owner_results)
        for owner in guarded:
            _, verdict = self._reconcile_guarded(document, owner, deadline, project=True)
            if verdict is None:
                owners[owner] = DiaryOwnerReadResult(DiaryReadStatus.FELL_BACK,
                                                    document["diaries"][owner],
                                                    DiaryReadReason.EPISODE_UNAVAILABLE)
            elif owner in owners:
                owners[owner] = replace(owners[owner], diary=document["diaries"][owner])
        return replace(view, document=document, owner_results=owners)

    def _display_view(self, primary):
        if not primary.bad_owners and not primary.invalid_receipts:
            document = primary.document
            fenced = set(document["fencedOwners"])
            recovered = {owner: DiaryOwnerReadResult(DiaryReadStatus.FELL_BACK, diary,
                                                     DiaryReadReason.INVALID_RECEIPT)
                         for owner, diary in document["diaries"].items()
                         if document["fenceAll"] or owner in fenced}
            return DiaryReadResult(DiaryReadStatus.OK, document, owner_results=recovered)
        document = {**primary.document, "diaries": {
            owner: diary for owner, diary in primary.document["diaries"].items()
            if owner not in primary.bad_owners
        }, "receipts": {
            key: receipt for key, receipt in primary.document["receipts"].items()
            if key not in primary.invalid_receipts
        }}
        owners = {owner: DiaryOwnerReadResult(DiaryReadStatus.OK, diary)
                  for owner, diary in document["diaries"].items()}
        owners.update({
            owner: DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), reason)
            for owner, reason in primary.bad_owners.items()
        })
        reason = next(iter(primary.bad_owners.values()), DiaryReadReason.INVALID_RECEIPT)
        return DiaryReadResult(DiaryReadStatus.INVALID, document, reason, owner_results=owners,
                               coverage_status=DiaryReadStatus.INVALID)

    def _page_view(self, read):
        result = copy.deepcopy(read)
        receipts = result.document["receipts"]
        for key, row in receipts.items():
            receipt = _public_receipt(row)
            receipt.pop("lineageId", None)
            if self._read_scope is not None:
                receipt["lineageId"] = self._read_scope
            receipts[key] = receipt
        return result

    def load(self, *, deadline: float) -> DiaryReadResult:
        """Read once on the supervised worker, then pass this detached view to its beat."""
        try:
            _remaining(deadline)
            view = self._read_view(deadline)
            _remaining(deadline)
            result = self._page_view(view)
            _remaining(deadline)
            return result
        except (DiaryDeadlineExpired, DiaryStoreInputError):
            return self._invalid_read(DiaryReadReason.DEADLINE)
        except RecursionError:
            return self._invalid_read(DiaryReadReason.DOCUMENT_TOO_DEEP)

    def get_diary(self, npc_id: str, *, deadline: float) -> DiaryOwnerReadResult:
        if not isinstance(npc_id, str) or not npc_id:
            return DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), DiaryReadReason.INVALID_STATE)
        try:
            selected = self._read_view(deadline, owner=npc_id)
            owner = selected.owner_results.get(npc_id)
            if owner is None:
                diary = selected.document["diaries"].get(npc_id)
                if diary is not None:
                    owner = DiaryOwnerReadResult(DiaryReadStatus.OK, diary)
                else:
                    status = (DiaryReadStatus.INVALID if selected.status == DiaryReadStatus.INVALID
                              else DiaryReadStatus.EMPTY)
                    owner = DiaryOwnerReadResult(status, _empty_diary(), selected.reason)
            detached = copy.deepcopy(owner)
            _remaining(deadline)
            return detached
        except (DiaryDeadlineExpired, DiaryStoreInputError):
            return DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), DiaryReadReason.DEADLINE)
        except RecursionError:
            return DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), DiaryReadReason.DOCUMENT_TOO_DEEP)

    def list_pending_receipts(self, owner_id: str, *, deadline: float) -> DiaryWriteResult[tuple]:
        """Pending work comes only from the live, current-epoch receipt graph."""
        return self._pending_work(owner_id, deadline=deadline)

    def oldest_pending_receipt(self, owner_id: str, *, deadline: float) -> DiaryWriteResult[dict]:
        return self._pending_work(owner_id, deadline=deadline, oldest=True)

    def _pending_work(self, owner_id, *, deadline, oldest=False):
        try:
            _remaining(deadline)
            view = self._read_view(deadline, owner=owner_id)
            _remaining(deadline)
            if view.coverage_status == DiaryReadStatus.INVALID:
                return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=view.reason)
            owner = view.owner_results.get(owner_id)
            if owner is not None and owner.reason == DiaryReadReason.EPISODE_UNAVAILABLE:
                return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=owner.reason)
            if view.document["replayHold"]:
                return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=DiaryReadReason.REPLAY_UNAVAILABLE)
            rows = (
                receipt for receipt in _matching_receipts(view.document)
                if receipt["state"] == ReceiptState.PENDING and owner_id in receipt["ownerIds"]
                and (self._live_policy is None or self._live_policy.accepts(receipt, owner_id))
                and owner_id not in receipt["committedOwners"]
            )
            ordered = sorted((_public_receipt(row) for row in rows), key=lambda row: row["ordinal"])
            result = copy.deepcopy((ordered[0] if ordered else None) if oldest else tuple(ordered))
            _remaining(deadline)
            return DiaryWriteResult(DiaryWriteStatus.OK, result)
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except DiaryStoreInputError:
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)
        except RecursionError:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=DiaryReadReason.DOCUMENT_TOO_DEEP)

    def find_receipt_covering(
        self, turn_range: Sequence[str], identity: SliceIdentity, *, deadline: float,
        owner_id: str | None = None,
    ) -> DiaryCoverageResult:
        """Report settled turn-ID coverage. Pending admissions still reserve their original cut."""
        try:
            _remaining(deadline)
            validate_slice_identity(identity, turn_range)
            view = self._read_view(deadline, owner=owner_id)
            if view.coverage_status == DiaryReadStatus.INVALID:
                return DiaryCoverageResult(DiaryReadStatus.INVALID, False, reason=view.reason)
            requested = set(identity.turn_ids)
            covered = set()
            single = None
            for receipt in _matching_receipts(view.document):
                if owner_id is not None and owner_id not in receipt["committedOwners"]:
                    continue
                if owner_id is None and receipt["state"] == ReceiptState.PENDING:
                    continue
                turns = set(receipt["turnRange"])
                if requested <= turns:
                    single = receipt
                    covered = requested
                    break
                covered.update(turns & requested)
            result = copy.deepcopy(_public_receipt(single)) if single is not None else None
            _remaining(deadline)
            return DiaryCoverageResult(view.coverage_status, requested <= covered, result, view.reason)
        except DiaryDeadlineExpired:
            return DiaryCoverageResult(DiaryReadStatus.INVALID, False, reason=DiaryReadReason.DEADLINE)
        except (DiaryStoreInputError, TypeError):
            return DiaryCoverageResult(DiaryReadStatus.INVALID, False, reason=DropReason.RECEIPT)
        except DiaryContractError as exc:
            return DiaryCoverageResult(DiaryReadStatus.INVALID, False, reason=exc.reason)
        except RecursionError:
            return DiaryCoverageResult(DiaryReadStatus.INVALID, False, reason=DiaryReadReason.DOCUMENT_TOO_DEEP)

    def _mutate(self, change, *, deadline, episode_versions=None, replay_update=None, owner=None,
                require_existing_diary=False, packet_source=None):
        try:
            _remaining(deadline)
            self._check_packet_source(packet_source)
            if self._packet_authority is not None:
                _remaining(deadline)
                self._check_publication_epoch()
            versions = {} if episode_versions is None else episode_versions
            value = self._mutate_locked(change, versions, deadline, replay_update, owner, require_existing_diary)
            if self._packet_authority is not None:
                _remaining(deadline)
                self._check_publication_epoch()
                _remaining(deadline)
            return DiaryWriteResult(DiaryWriteStatus.OK, value)
        except DiaryDeadlineExpired:
            if self._packet_authority is not None:
                self._packet_authority.record_deadline_if_elapsed()
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except DiaryStoreBusy:
            return DiaryWriteResult(DiaryWriteStatus.BUSY)
        except DiaryStoreDamaged as exc:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=exc.reason)
        except DiaryStoreConflict:
            return DiaryWriteResult(DiaryWriteStatus.CONFLICT)
        except (DiaryStoreUnavailable, OSError):
            return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE)
        except (DiaryStoreInputError, DiaryContractError, _InvalidDocument) as exc:
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=exc.reason)
        except (ValueError, RecursionError, TypeError, KeyError, AttributeError, OverflowError):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)

    def _mutate_locked(self, change, episode_versions, deadline, replay_update, owner, require_existing_diary):
        _remaining(deadline)
        if self._publication_epoch is None:
            raise DiaryStoreInputError("Diary publication requires a current host epoch")
        with path_transaction_lock(self.path, suffix=LOCK_SUFFIX, timeout_seconds=0) as acquired:
            _remaining(deadline)
            if acquired is None:
                raise DiaryStoreBusy("Diary path has another writer")
            self._check_publication_epoch()
            _remaining(deadline)
            loaded = self._read_view(deadline, raw=True)
            _remaining(deadline)
            self._check_publication_epoch()
            if loaded.status not in {DiaryReadStatus.OK, DiaryReadStatus.EMPTY}:
                raise DiaryStoreDamaged(loaded.reason)
            if require_existing_diary and loaded.status == DiaryReadStatus.EMPTY:
                raise DiaryStoreDamaged(DiaryReadReason.COVERAGE_UNAVAILABLE)
            current = copy.deepcopy(loaded.document)
            reconciled = False
            if owner is not None:
                reconciled, _ = self._reconcile_guarded(current, owner, deadline)
            changed, outcome = change(current)
            result = copy.deepcopy(outcome)
            _remaining(deadline)
            if changed or reconciled:
                current["revision"] += 1
                self._validate_document(current)
                self._write_locked(current, episode_versions, deadline, replay_update=replay_update)
            return result

    def _check_publication_epoch(self):
        if self._current_publication_epoch is None:
            return
        try:
            current = self._current_publication_epoch()
        except Exception as exc:
            raise DiaryStoreUnavailable("Diary publication authority is unavailable") from exc
        if current != self._publication_epoch:
            raise DiaryStoreConflict("The active diary publication epoch changed")

    def _check_packet_source(self, source):
        if isinstance(source, PacketSource):
            if not source.authorizes(self._packet_authority, self._publication_epoch):
                raise DiaryStoreConflict("Diary packet belongs to a different use")
        elif source is not None and self._packet_authority is not None:
            raise DiaryStoreConflict("Diary packet provenance is missing")

    @contextmanager
    def _stage(self, path, payload, deadline):
        temporary = None
        _remaining(deadline)
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=path.parent, prefix=f".{path.name}.",
                suffix=".tmp", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                if path.exists():
                    _preserve_file_metadata(path, temporary)
                _remaining(deadline)
                os.fsync(handle.fileno())
            _remaining(deadline)
            yield temporary
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _check_episode_versions(self, versions, deadline):
        agreement = self._check_version_witness(versions, deadline)
        if agreement is None:
            raise DiaryStoreUnavailable("Canonical diary authority is unavailable")
        if agreement is False:
            raise DiaryStoreConflict("A cited canonical episode changed before publication")

    def _check_publish_authority(self, selected_id, episode_versions, deadline):
        _remaining(deadline)
        self._check_publication_epoch()
        if selected_id is not None:
            self._check_selected_archive(selected_id)
        self._check_episode_versions(episode_versions, deadline)
        _remaining(deadline)

    def _write_locked(self, document, episode_versions, deadline, *, replay_update=None,
                      selected_id=None, frozen_replay=None):
        """Publish inside this epoch's private directory with only private locks.

        Authority observations bracket replacement. The page still revalidates
        episode evidence at use. If a blocked operation finishes after an epoch
        change it cannot replace the new epoch's primary or replay registry.
        """
        self._check_publish_authority(selected_id, episode_versions, deadline)
        payload = _json_bytes(document)
        decoded = _decode_json(payload)
        receipts = decoded.get("receipts") if isinstance(decoded, dict) else None
        if not isinstance(receipts, dict):
            raise _InvalidDocument(DiaryReadReason.INVALID_RECEIPT)
        _require_source_digests(receipts)
        if selected_id is not None and self._check_new_primary(payload, deadline):
            if document["replayBindings"]:
                self._check_retained_bindings(document, self._read_replay(deadline), deadline)
            self._check_publish_authority(selected_id, episode_versions, deadline)
            return
        with self._stage(self.path, payload, deadline) as primary:
            if frozen_replay is not None:
                self._write_replay_update({"kind": "seed", "registry": frozen_replay}, deadline)
            if replay_update:
                self._write_replay_update(replay_update, deadline)
            self._check_publish_authority(selected_id, episode_versions, deadline)
            self._check_publication_epoch()
            _remaining(deadline)
            os.replace(primary, self.path)
            self._read_cache.pop(self.path, None)
        _sync_parent(self.path)
        self._check_publish_authority(selected_id, episode_versions, deadline)

    def _check_new_primary(self, payload, deadline):
        _remaining(deadline)
        current, reason = _read_raw_diary(self.path)
        _remaining(deadline)
        if reason == DiaryReadReason.MISSING:
            return False
        if payload is not None and current == payload:
            return True
        raise DiaryStoreConflict("The new diary scope already has different live bytes")

    def _install_empty_scope(self, selection_id, registry, deadline):
        self._check_new_primary(None, deadline)
        self._check_publish_authority(selection_id, {}, deadline)
        if registry is not None:
            self._write_replay_update({"kind": "seed", "registry": registry}, deadline)
            self._check_publish_authority(selection_id, {}, deadline)

    def _check_retained_bindings(self, document, registry, deadline):
        bindings = document["replayBindings"]
        if bindings:
            saves = registry["saves"] if registry is not None else {}
            for selection, membership in bindings.items():
                _remaining(deadline)
                registered = saves.get(selection)
                if registered is None or self._replay_membership(registered) != membership:
                    raise DiaryStoreUnavailable("A previous live Save binding could not be verified")

    def _check_selected_archive(self, selection_id):
        try:
            selected = self._current_selection_id() if self._current_selection_id else None
        except Exception as exc:
            raise DiaryStoreUnavailable("Selected Save authority is unavailable") from exc
        if selected != selection_id:
            raise DiaryStoreConflict("The canonical Save selection changed")

    @staticmethod
    def _check_selection(selection):
        if (not isinstance(selection, SelectedDiary) or not isinstance(selection.selection_id, str)
                or not selection.selection_id or not isinstance(selection.checkpoints, tuple)
                or type(selection.declared) is not bool or type(selection.replay_protected) is not bool
                or (selection.primary is not None and not isinstance(selection.primary, bytes))):
            raise DiaryStoreInputError("A frozen selected diary inventory is required")

    def _archive_primary(self, selection):
        if selection.primary is None:
            return _FileRead(None, DiaryReadReason.UNREADABLE if selection.declared else DiaryReadReason.MISSING)
        return self._parse_document(selection.primary)

    @staticmethod
    def _terminal_owner_receipts(document, owner):
        rows = {}
        for key, receipt in document["receipts"].items():
            if owner not in receipt["committedOwners"]:
                continue
            attempt = receipt["attempts"][owner]
            rows[key] = {
                **_receipt_boundary(receipt), "ordinal": receipt["ordinal"], "state": "committed",
                "sourceDigest": receipt["sourceDigest"],
                "abandonReason": None, "source": None, "squeezeTurnIds": [],
                "stagedSource": None,
                "ownerIds": [owner], "dispatchedOwners": [],
                "attempts": {owner: {**attempt, "lastBoundaryId": key, "workerEpoch": None}},
                "committedOwners": {owner: receipt["committedOwners"][owner]},
            }
        return rows

    def make_owner_checkpoint(self, selection: SelectedDiary, owner_id: str, *, deadline: float):
        """Export a terminal-only owner checkpoint for the verified Save inventory."""
        try:
            _remaining(deadline)
            self._check_selection(selection)
            primary = self._archive_primary(selection)
            if primary.document is None or owner_id in primary.bad_owners:
                return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=primary.reason)
            document = primary.document
            guards = self._guarded_receipts(document, owner_id)
            if guards:
                document = copy.deepcopy(document)
                self._rewind_guarded(document, owner_id, self._guarded_receipts(document, owner_id))
            diary = document["diaries"].get(owner_id)
            if diary is None:
                return DiaryWriteResult(DiaryWriteStatus.OK)
            seq = primary.document["revision"]
            payload = _json_bytes({
                "version": SCHEMA_VERSION, "selectionId": selection.selection_id,
                "campaignId": self.campaign_id, "ownerId": owner_id, "sequence": seq,
                "diary": diary, "receipts": self._terminal_owner_receipts(document, owner_id),
            })
            _remaining(deadline)
            return DiaryWriteResult(DiaryWriteStatus.OK, SelectedOwnerCheckpoint(
                selection.selection_id, owner_id, seq, payload,
            ))
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except RecursionError:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=DiaryReadReason.DOCUMENT_TOO_DEEP)
        except (DiaryStoreInputError, TypeError, ValueError, KeyError):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)

    def _selected_checkpoints(self, selection, deadline, max_sequence):
        candidates = {}
        unsupported = set()
        for entry in selection.checkpoints:
            _remaining(deadline)
            if (not isinstance(entry, SelectedOwnerCheckpoint) or entry.selection_id != selection.selection_id
                    or not isinstance(entry.owner_id, str) or not entry.owner_id
                    or type(entry.sequence) is not int or entry.sequence < 0
                    or (max_sequence is not None and entry.sequence > max_sequence)
                    or not isinstance(entry.payload, bytes)):
                continue
            try:
                body = _decode_json(entry.payload)
                if (type(body["sequence"]) is not int or
                    (body["selectionId"], body["campaignId"], body["ownerId"], body["sequence"]) !=
                    (selection.selection_id, self.campaign_id, entry.owner_id, entry.sequence)):
                    continue
                if type(body.get("version")) is not int or body["version"] != SCHEMA_VERSION:
                    raise _InvalidDocument(DiaryReadReason.UNSUPPORTED_VERSION)
                receipts = body["receipts"]
                _require_source_digests(receipts)
                if any(row["ownerIds"] != [entry.owner_id] or row["state"] != "committed"
                       or row["source"] is not None for row in receipts.values()):
                    continue
                self._validate_document({**self._empty_document(),
                    "diaries": {entry.owner_id: body["diary"]}, "receipts": receipts,
                })
            except _InvalidDocument as exc:
                if exc.reason == DiaryReadReason.UNSUPPORTED_VERSION:
                    unsupported.add(entry.owner_id)
                continue
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            by_sequence = candidates.setdefault(entry.owner_id, {})
            previous = by_sequence.setdefault(entry.sequence, body)
            if previous != body:
                by_sequence[entry.sequence] = None
        return {
            owner: [by_sequence[seq] for seq in sorted(by_sequence, reverse=True) if by_sequence[seq] is not None]
            for owner, by_sequence in candidates.items()
        }, unsupported

    def _discard_damaged_pending(self, document, primary):
        receipts = document["receipts"]
        for key in primary.invalid_receipts:
            receipts.pop(key, None)
        for receipt in receipts.values():
            for owner in tuple(receipt["ownerIds"]):
                discard = owner in primary.bad_owners or (
                    primary.all_pending_fenced and owner not in receipt["committedOwners"]
                )
                if discard:
                    receipt["ownerIds"].remove(owner)
                    receipt["attempts"].pop(owner, None)
                    receipt["committedOwners"].pop(owner, None)
                elif owner in receipt["committedOwners"]:
                    attempt = receipt["attempts"][owner]
                    if attempt["lastBoundaryId"] not in receipts:
                        attempt["lastBoundaryId"] = receipt["receiptId"]
            if set(receipt["ownerIds"]) == set(receipt["committedOwners"]):
                receipt.update(state="committed", abandonReason=None)
                if not _retains_source(receipt):
                    receipt["source"] = None
            if all(attempt["phase"] != "staged" for attempt in receipt["attempts"].values()):
                receipt["stagedSource"] = None
        for owner in primary.bad_owners:
            document["diaries"].pop(owner, None)
        document["fenceAll"] |= primary.all_pending_fenced
        document["fencedOwners"] = list(dict.fromkeys((*document["fencedOwners"], *primary.bad_owners)))

    def _install_checkpoint(self, document, owner, checkpoint):
        trial = copy.deepcopy(document)
        trial["diaries"][owner] = checkpoint["diary"]
        for key, passive in checkpoint["receipts"].items():
            present = trial["receipts"].get(key)
            if present is None:
                trial["receipts"][key] = dict(passive)
            elif (_receipt_boundary(present) == _receipt_boundary(passive)
                  and present["sourceDigest"] == passive["sourceDigest"]
                  and present["ordinal"] == passive["ordinal"] and owner not in present["ownerIds"]):
                present["ownerIds"].append(owner)
                present["committedOwners"][owner] = passive["committedOwners"][owner]
                present["attempts"][owner] = passive["attempts"][owner]
            else:
                return None
        try:
            self._validate_document(trial)
        except _InvalidDocument:
            return None
        return trial

    def _selected_view(self, selection, deadline, registry=None):
        _remaining(deadline)
        self._check_selection(selection)
        primary = self._archive_primary(selection)
        if primary.reason == DiaryReadReason.UNSUPPORTED_VERSION:
            return self._invalid_read(primary.reason)
        primary, bindings, replay_held = self._selected_replay(selection, primary, registry, deadline)
        document = copy.deepcopy(primary.document) if primary.document is not None else self._empty_document()
        document["publicationEpoch"] = self._publication_epoch
        document["replayBindings"] = bindings
        document["replayHold"] = replay_held
        reason = DiaryReadReason.REPLAY_UNAVAILABLE if replay_held else primary.reason
        if (primary.document is None and primary.reason == DiaryReadReason.MISSING
                and not selection.checkpoints and not replay_held):
            return DiaryReadResult(DiaryReadStatus.EMPTY, document, coverage_status=DiaryReadStatus.EMPTY)
        if primary.document is not None and not primary.bad_owners and not primary.invalid_receipts:
            return DiaryReadResult(DiaryReadStatus.OK, document, reason)
        self._discard_damaged_pending(document, primary)
        if primary.document is None:
            document["fenceAll"] = True
        max_sequence = None if primary.document is None else primary.document["revision"]
        candidates, unsupported = self._selected_checkpoints(selection, deadline, max_sequence)
        affected = dict(primary.bad_owners)
        if primary.document is None:
            affected.update(dict.fromkeys(candidates, primary.reason))
            affected.update(dict.fromkeys(unsupported - candidates.keys(), DiaryReadReason.UNSUPPORTED_VERSION))
        owners = {owner: DiaryOwnerReadResult(DiaryReadStatus.OK, diary)
                  for owner, diary in document["diaries"].items()}
        for owner, owner_reason in sorted(affected.items()):
            _remaining(deadline)
            restored = None
            for candidate in candidates.get(owner, ()):
                restored = self._install_checkpoint(document, owner, candidate)
                if restored is not None:
                    break
            if restored is None:
                if owner in unsupported:
                    owner_reason = DiaryReadReason.UNSUPPORTED_VERSION
                owners[owner] = DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), owner_reason)
                continue
            document = restored
            owners[owner] = DiaryOwnerReadResult(DiaryReadStatus.FELL_BACK, document["diaries"][owner], owner_reason)
        status = DiaryReadStatus.FELL_BACK if any(r.status == DiaryReadStatus.FELL_BACK for r in owners.values()) else DiaryReadStatus.INVALID
        if primary.document is None and unsupported and status == DiaryReadStatus.INVALID:
            return replace(self._invalid_read(DiaryReadReason.UNSUPPORTED_VERSION), owner_results=owners)
        return DiaryReadResult(status, document, reason or DiaryReadReason.INVALID_RECEIPT,
                               owner_results=owners, coverage_status=DiaryReadStatus.INVALID)

    def _optional_incoming_replay(self, deadline, *, outgoing_epoch, handoff_id):
        try:
            return self._incoming_replay(deadline, outgoing_epoch=outgoing_epoch, handoff_id=handoff_id)
        except DiaryStoreUnavailable:
            return None

    def preflight_selected(self, selection: SelectedDiary, *, deadline: float) -> DiaryReadResult:
        """Inspect the frozen optional Save bytes without filesystem writes or claims."""
        try:
            view = self._selected_view(selection, deadline)
            result = self._page_view(self._project_view(view, deadline))
            _remaining(deadline)
            return result
        except (DiaryDeadlineExpired, DiaryStoreInputError) as exc:
            reason = DiaryReadReason.DEADLINE if isinstance(exc, DiaryDeadlineExpired) else DiaryReadReason.WRONG_SELECTION
            return self._invalid_read(reason)
        except RecursionError:
            return self._invalid_read(DiaryReadReason.DOCUMENT_TOO_DEEP)

    def restore_selected(
        self, selection: SelectedDiary, *, deadline: float,
        outgoing_epoch: str | None = None, handoff_id: str | None = None,
    ):
        """Install the verified selected diary under the new live epoch, without dispatch."""
        try:
            if self._publication_epoch is None:
                raise DiaryStoreInputError("Restore requires a current fenced publication epoch")
            registry = self._optional_incoming_replay(
                deadline, outgoing_epoch=outgoing_epoch, handoff_id=handoff_id,
            )
            view = self._selected_view(selection, deadline, registry)
            if view.reason == DiaryReadReason.UNSUPPORTED_VERSION:
                diagnosis = self._page_view(view) if view.owner_results else None
                return DiaryWriteResult(DiaryWriteStatus.DAMAGED, diagnosis, view.reason)
            document = view.document
            if view.status == DiaryReadStatus.EMPTY and registry is None:
                self._install_empty_scope(selection.selection_id, None, deadline)
                return DiaryWriteResult(DiaryWriteStatus.OK, self._page_view(view))
            with path_transaction_lock(self.path, suffix=LOCK_SUFFIX, timeout_seconds=0) as acquired:
                if acquired is None:
                    raise DiaryStoreBusy("Diary restore has another writer")
                if view.status == DiaryReadStatus.EMPTY:
                    self._install_empty_scope(selection.selection_id, registry, deadline)
                    return DiaryWriteResult(DiaryWriteStatus.OK, self._page_view(view))
                self._validate_document(document)
                self._write_locked(document, {}, deadline, selected_id=selection.selection_id,
                                   frozen_replay=registry)
                outcome = self._page_view(self._project_view(view, deadline))
                self._check_publish_authority(selection.selection_id, {}, deadline)
                return DiaryWriteResult(DiaryWriteStatus.OK, outcome, view.reason)
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except DiaryStoreBusy:
            return DiaryWriteResult(DiaryWriteStatus.BUSY)
        except DiaryStoreConflict:
            return DiaryWriteResult(DiaryWriteStatus.CONFLICT)
        except (DiaryStoreUnavailable, OSError):
            return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE)
        except _InvalidDocument as exc:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=exc.reason)
        except RecursionError:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=DiaryReadReason.DOCUMENT_TOO_DEEP)
        except (DiaryStoreInputError, ValueError, TypeError, KeyError):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)

    def rebind_previous_live(
        self, previous: PreviousLiveDiary, *, deadline: float, handoff_id: str | None = None,
    ):
        """Rebind a verified rollback preimage without rebuilding its replay memberships.

        The host attests verified canonical rollback and supplies exact frozen
        bytes. Publication targets only the new private epoch directory.
        """
        try:
            _remaining(deadline)
            if (not isinstance(previous, PreviousLiveDiary)
                    or not isinstance(previous.selection_id, str) or not previous.selection_id
                    or not isinstance(previous.publication_epoch, str) or not previous.publication_epoch
                    or (previous.primary is not None and not isinstance(previous.primary, bytes))):
                raise DiaryStoreInputError("Expected the exact verified rollback preimage")
            if self._publication_epoch is None or previous.publication_epoch == self._publication_epoch:
                raise DiaryStoreConflict("Rollback needs a new publication epoch")
            captured = self._parse_document(previous.primary) if previous.primary is not None else None
            if captured is not None and captured.document is None:
                return DiaryWriteResult(DiaryWriteStatus.DAMAGED,
                                        reason=captured.reason or DiaryReadReason.INVALID_RECEIPT)
            with path_transaction_lock(self.path, suffix=LOCK_SUFFIX, timeout_seconds=0) as acquired:
                if not acquired:
                    raise DiaryStoreBusy("Diary rollback has another writer")
                _remaining(deadline)
                if captured is None:
                    document = self._empty_document()
                    registry = self._optional_incoming_replay(
                        deadline, outgoing_epoch=previous.publication_epoch, handoff_id=handoff_id,
                    )
                    self._install_empty_scope(previous.selection_id, registry, deadline)
                    view = DiaryReadResult(DiaryReadStatus.EMPTY, document,
                                           coverage_status=DiaryReadStatus.EMPTY)
                    return DiaryWriteResult(DiaryWriteStatus.OK, view)
                if captured.document["publicationEpoch"] != previous.publication_epoch:
                    raise DiaryStoreConflict("Rollback preimage belongs to another epoch")
                captured = self._check_staged_bases(captured, deadline)
                document = copy.deepcopy(captured.document)
                document["publicationEpoch"] = self._publication_epoch
                self._discard_damaged_pending(document, captured)
                registry = self._optional_incoming_replay(
                    deadline, outgoing_epoch=previous.publication_epoch, handoff_id=handoff_id,
                )
                bindings = document["replayBindings"]
                saves = registry["saves"] if registry is not None else {}
                verified = {key: binding for key, binding in bindings.items()
                            if key in saves and self._replay_membership(saves[key]) == binding}
                if bindings != verified:
                    document.update(replayBindings=verified, replayHold=True)
                self._validate_document(document)
                display = self._display_view(_FileRead(document))
                owners = {**display.owner_results, **{
                    owner: DiaryOwnerReadResult(DiaryReadStatus.INVALID, _empty_diary(), reason)
                    for owner, reason in captured.bad_owners.items()
                }}
                reason = (DiaryReadReason.REPLAY_UNAVAILABLE if document["replayHold"] else
                          DiaryReadReason.INVALID_RECEIPT if captured.bad_owners else None)
                display = replace(display, owner_results=owners, reason=reason)
                view = self._page_view(self._project_view(display, deadline))
                self._write_locked(document, {}, deadline, selected_id=previous.selection_id,
                                   frozen_replay=registry)
                return DiaryWriteResult(DiaryWriteStatus.OK, view, reason)
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except DiaryStoreBusy:
            return DiaryWriteResult(DiaryWriteStatus.BUSY)
        except DiaryStoreConflict:
            return DiaryWriteResult(DiaryWriteStatus.CONFLICT, reason=DiaryReadReason.WRONG_SELECTION)
        except DiaryStoreUnavailable:
            return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=DiaryReadReason.REPLAY_UNAVAILABLE)
        except OSError:
            return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=DiaryReadReason.UNREADABLE)
        except _InvalidDocument as exc:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=exc.reason)
        except RecursionError:
            return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=DiaryReadReason.DOCUMENT_TOO_DEEP)
        except (DiaryStoreInputError, ValueError, TypeError, KeyError, AttributeError):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)

    @staticmethod
    def _pending_save_members(document):
        return {
            key: {"boundary": _receipt_boundary(row), "source": row["source"], "owners": owners}
            for key, row in document["receipts"].items() if row["state"] != ReceiptState.ABANDONED
            and (owners := [owner for owner in row["ownerIds"] if owner not in row["committedOwners"]
                            or "episodeVersions" in row["committedOwners"][owner]])
        }

    @staticmethod
    def _replay_membership(binding):
        return {"revision": binding["revision"], "owners": {
            key: member["owners"] for key, member in binding["members"].items()
        }}

    def enroll_save(self, selection: SelectedDiary, *, deadline: float) -> DiaryWriteResult[bool]:
        """Bind a frozen Save's exact pending membership before exposing protected metadata."""
        update = {}

        def change(document):
            self._check_selection(selection)
            archive = self._archive_primary(selection)
            if archive.reason == DiaryReadReason.UNSUPPORTED_VERSION:
                raise DiaryStoreDamaged(archive.reason)
            if (archive.document is None or archive.bad_owners or archive.invalid_receipts
                    or document["replayHold"] or self._publication_epoch is None):
                raise DiaryStoreConflict("A protected Save requires a healthy frozen diary")
            members = self._pending_save_members(archive.document)
            binding = {"revision": archive.document["revision"], "members": members}
            if selection.selection_id in document["replayBindings"]:
                registered = self._read_replay(deadline)["saves"].get(selection.selection_id)
                if (registered is None or any(registered[key] != value for key, value in binding.items())):
                    raise DiaryStoreConflict("This Save is already bound to different diary bytes")
                return False, bool(members)
            if archive.document != document:
                raise DiaryStoreConflict("The frozen Save diary differs from the live diary")
            if not members:
                return False, False
            document["replayBindings"][selection.selection_id] = self._replay_membership(binding)
            update.update(kind="enroll", selection=selection.selection_id, binding=binding)
            return True, True

        return self._mutate(change, deadline=deadline, replay_update=update)

    def _read_replay(self, deadline, *, allow_missing=False):
        _remaining(deadline)
        try:
            with open(self._replay_path, "rb", opener=_open_local_file) as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise DiaryStoreUnavailable("Save replay registry is not a regular file")
                data = _decode_json(handle.read())
        except FileNotFoundError:
            if allow_missing:
                return {"version": 2, "campaignId": self.campaign_id,
                        "publicationEpoch": self._publication_epoch, "saves": {}}
            raise DiaryStoreUnavailable("Protected Save replay registry is missing") from None
        except (OSError, ValueError, RecursionError) as exc:
            raise DiaryStoreUnavailable("Save replay registry is unavailable") from exc
        _remaining(deadline)
        return self._validate_replay_registry(data, self._publication_epoch)

    def _validate_replay_registry(self, data, epoch):
        if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 2
                or data.get("campaignId") != self.campaign_id or data.get("publicationEpoch") != epoch
                or not isinstance(data.get("saves"), dict)
                or any(not isinstance(row, dict) or type(row.get("revision")) is not int
                       or not isinstance(row.get("members"), dict) or not isinstance(row.get("seals"), dict)
                       for row in data["saves"].values())):
            raise DiaryStoreUnavailable("Invalid Save replay registry")
        return data

    def _incoming_replay(self, deadline, *, outgoing_epoch, handoff_id):
        _remaining(deadline)
        frozen = self._frozen_replay
        if frozen is None:
            return None
        if (not isinstance(frozen, FrozenDiaryReplay) or frozen.campaign_id != self.campaign_id
                or not isinstance(frozen.publication_epoch, str) or not frozen.publication_epoch
                or frozen.publication_epoch == self._publication_epoch
                or frozen.publication_epoch != outgoing_epoch
                or not isinstance(handoff_id, str) or not handoff_id or frozen.handoff_id != handoff_id
                or not isinstance(frozen.payload, bytes)):
            raise DiaryStoreUnavailable("Missing authority for the frozen replay handoff")
        try:
            registry = self._validate_replay_registry(_decode_json(frozen.payload), frozen.publication_epoch)
        except (ValueError, RecursionError) as exc:
            raise DiaryStoreUnavailable("Invalid frozen replay handoff") from exc
        _remaining(deadline)
        return {**registry, "publicationEpoch": self._publication_epoch}

    def freeze_replay(self, *, admission_closed: Callable[[], bool], deadline: float, handoff_id: str):
        """Capture replay before the active epoch changes, after admission closes.

        The host must keep admission closed across the epoch change. A disk
        stall or in-flight writer that prevents the freeze yields no handoff.
        Neither the current canonical caller nor its gate waits for the handoff.
        """
        try:
            _remaining(deadline)
            if not isinstance(handoff_id, str) or not handoff_id:
                return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=DiaryReadReason.REPLAY_UNAVAILABLE)
            if self._publication_epoch is None:
                raise DiaryStoreConflict("Replay freeze requires an active diary epoch")
            with path_transaction_lock(self.path, suffix=LOCK_SUFFIX, timeout_seconds=0) as acquired:
                if not acquired:
                    raise DiaryStoreBusy("Diary worker still owns its private scope")
                _remaining(deadline)
                self._check_publication_epoch()
                if admission_closed() is not True:
                    raise DiaryStoreConflict("Old diary admission is still open")
                registry = self._read_replay(deadline, allow_missing=True)
                primary = self._read_document(self.path)
                _remaining(deadline)
                if primary.reason == DiaryReadReason.UNSUPPORTED_VERSION:
                    return DiaryWriteResult(DiaryWriteStatus.DAMAGED, reason=primary.reason)
                if primary.document is not None:
                    if primary.document["publicationEpoch"] != self._publication_epoch:
                        raise DiaryStoreConflict("Diary primary belongs to another publication epoch")
                    self._check_retained_bindings(primary.document, registry, deadline)
                elif primary.reason != DiaryReadReason.MISSING:
                    raise DiaryStoreUnavailable("Cannot verify active replay membership")
                payload = _json_bytes(registry)
                _remaining(deadline)
                self._check_publication_epoch()
                if admission_closed() is not True:
                    raise DiaryStoreConflict("Old diary admission reopened during the freeze")
                _remaining(deadline)
                return DiaryWriteResult(DiaryWriteStatus.OK,
                    FrozenDiaryReplay(self.campaign_id, self._publication_epoch, payload, handoff_id))
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except DiaryStoreBusy:
            return DiaryWriteResult(DiaryWriteStatus.BUSY)
        except DiaryStoreConflict:
            return DiaryWriteResult(DiaryWriteStatus.CONFLICT)
        except Exception:
            return DiaryWriteResult(DiaryWriteStatus.UNAVAILABLE, reason=DiaryReadReason.REPLAY_UNAVAILABLE)

    def _write_replay_update(self, update, deadline):
        _remaining(deadline)
        with path_transaction_lock(self._replay_path, suffix=LOCK_SUFFIX, timeout_seconds=0) as locked:
            if not locked:
                raise DiaryStoreBusy("Save replay registry has another writer")
            kind = update["kind"]
            registry = self._read_replay(deadline, allow_missing=kind in {"enroll", "seed"})
            saves = registry["saves"]
            if kind == "seed":
                if registry == update["registry"]:
                    return
                if saves:
                    raise DiaryStoreConflict("The new replay scope already contains different bindings")
                registry = update["registry"]
            elif kind == "enroll":
                selection = update["selection"]
                existing = saves.get(selection)
                if existing is not None:
                    if any(existing[key] != value for key, value in update["binding"].items()):
                        raise DiaryStoreConflict("A protected Save's membership cannot change")
                    return
                saves[selection] = {**update["binding"], "seals": {}}
            elif not self._seal_members(saves, update, deadline):
                return
            with self._stage(self._replay_path, _json_bytes(registry), deadline) as stage:
                _remaining(deadline)
                self._check_publication_epoch()
                _remaining(deadline)
                os.replace(stage, self._replay_path)
            _sync_parent(self._replay_path)

    def _seal_members(self, saves, update, deadline):
        receipt_id = update["boundary"]["receiptId"]
        owner = update["owner"]
        changed = False
        for selection, expected in update["bindings"].items():
            binding = saves.get(selection)
            if binding is None:
                raise DiaryStoreUnavailable("A bound Save has no replay membership")
            if DiaryStore._replay_membership(binding) != expected:
                raise DiaryStoreUnavailable("A bound Save's pending membership changed")
            member = binding["members"].get(receipt_id)
            if member is None:
                continue
            if owner not in member["owners"]:
                continue
            if (member["boundary"], member["source"]) != (update["boundary"], update["source"]):
                raise DiaryStoreConflict("The prepared result differs from its protected Save source")
            if _source_digest(member["boundary"], member["source"]) != update["sourceDigest"]:
                raise DiaryStoreConflict("Protected Save source does not match its acceptance witness")
            outcomes = binding["seals"].setdefault(receipt_id, {})
            result = {"staged": update["staged"], "count": update["count"],
                      "episodeVersions": update["episodeVersions"]}
            previous = outcomes.get(owner)
            if previous is None:
                outcomes[owner] = result
                changed = True
            elif (previous["count"] < result["count"] and
                  self._check_version_witness(previous.get("episodeVersions", {}), deadline) is False):
                outcomes[owner] = result
                changed = True
            elif previous != result:
                raise DiaryStoreConflict("A protected Save already seals a different result")
        return changed

    @staticmethod
    def _eligible_members(members, excluded):
        eligible = {}
        for receipt, member in members.items():
            owners = [owner for owner in member["owners"] if owner not in excluded]
            if owners:
                eligible[receipt] = {**member, "owners": owners}
        return eligible

    def _selected_replay(self, selection, primary, registry, deadline):
        if not selection.replay_protected:
            held = primary.document is not None and primary.document["replayHold"]
            return self._check_staged_bases(primary, deadline), {}, held
        if primary.document is None or registry is None:
            return self._check_staged_bases(primary, deadline), {}, True
        try:
            binding = registry["saves"][selection.selection_id]
            if primary.document["revision"] != binding["revision"]:
                raise DiaryStoreUnavailable("Replay protection belongs to a different saved revision")
            recovered = copy.deepcopy(primary.document)
            readable = {key: row for key, row in recovered["receipts"].items()
                        if key not in primary.invalid_receipts}
            selected_members = self._pending_save_members({"receipts": readable})
            bad = dict(primary.bad_owners)
            excluded = set(bad)
            if primary.all_pending_fenced:
                excluded.update(owner for member in binding["members"].values() for owner in member["owners"])
                excluded.update(owner for member in selected_members.values() for owner in member["owners"])
            if self._eligible_members(selected_members, excluded) != self._eligible_members(binding["members"], excluded):
                raise DiaryStoreUnavailable("Replay protection cannot prove the selected pending membership")
            held = False
            seal_versions = {}
            guarded = {owner for row in readable.values() for owner, outcome in row["committedOwners"].items()
                       if "episodeVersions" in outcome and owner not in excluded}
            for owner in guarded:
                try:
                    self._reconcile_guarded(recovered, owner, deadline)
                except DiaryStoreUnavailable:
                    # This archived outcome stays reversible. A newer seal for
                    # it cannot authorize a send before its predecessor is resolved.
                    held |= any(
                        owner in results and isinstance(results[owner], dict)
                        and (attempt := readable.get(key, {}).get("attempts", {}).get(owner)) is not None
                        and type(results[owner].get("count")) is int
                        and results[owner]["count"] > attempt["count"]
                        for key, results in binding["seals"].items()
                    )
            for key, owners in binding["seals"].items():
                _remaining(deadline)
                member = binding["members"][key]
                row = readable.get(key)
                for owner, result in owners.items():
                    _remaining(deadline)
                    if owner not in member["owners"]:
                        raise DiaryStoreUnavailable("A Save seal has no pending owner binding")
                    if (owner in excluded or owner in bad or row is None or owner not in row["ownerIds"]
                            or owner in row["committedOwners"]):
                        continue
                    try:
                        if (not isinstance(result, dict) or set(result) != {"count", "staged", "episodeVersions"}
                                or type(result["count"]) is not int or result["count"] < 1):
                            raise ValueError("Invalid selected Save result seal")
                        self._validate_staged_payload(row, owner, result["staged"])
                        if not _matches_source(row, member["source"]):
                            raise ValueError("Selected seal source does not match its acceptance witness")
                        versions = result["episodeVersions"]
                        if not isinstance(versions, dict) or any(
                            not isinstance(item, str) or not item
                            for pair in versions.items() for item in pair
                        ):
                            raise ValueError("Invalid sealed version witness")
                        prior = row["attempts"].get(owner)
                        if prior is not None:
                            if prior["count"] > result["count"]:
                                raise ValueError("Selected seal is older than its saved attempt")
                            if prior["failure"] == AttemptFailure.SOURCE_SUPERSEDED and prior["count"] == result["count"]:
                                continue
                            if prior["phase"] == "staged" and prior["count"] == result["count"]:
                                if prior["staged"] != result["staged"]:
                                    raise ValueError("Selected staged result conflicts with its seal")
                            elif prior["phase"] == "staged":
                                request = self._staged_request(row, owner, prior["staged"])
                                episode = request["recordedEpisode"]
                                if (episode is None or self._check_version_witness(
                                        {episode["episodeId"]: episode["versionRef"]}, deadline) is not False):
                                    raise ValueError("New seal does not supersede the saved stage")
                    except (ValueError, TypeError, KeyError, RecursionError, DiaryStoreInputError):
                        bad[owner] = DiaryReadReason.INVALID_STAGED_RESULT
                        continue
                    row["attempts"][owner] = {"count": result["count"], "lastBoundaryId": key,
                                              "phase": "staged", "failure": None, "workerEpoch": None,
                                              "staged": result["staged"]}
                    row["stagedSource"] = member["source"]
                    seal_versions[(key, owner)] = versions
            inspected = _FileRead(recovered, primary.reason, bad, primary.invalid_receipts,
                                  primary.all_pending_fenced)
            inspected = self._check_staged_bases(inspected, deadline, seal_versions)
            return inspected, {selection.selection_id: self._replay_membership(binding)}, held
        except (DiaryStoreUnavailable, KeyError, ValueError, TypeError, AttributeError):
            return self._check_staged_bases(primary, deadline), {}, True

    def _check_staged_bases(self, primary, deadline, seal_versions=None):
        if primary.document is None:
            return primary
        document = primary.document
        bad = dict(primary.bad_owners)
        pending = {}
        for key, row in document["receipts"].items():
            if key in primary.invalid_receipts or row["state"] != ReceiptState.PENDING:
                continue
            for owner in row["ownerIds"]:
                if owner not in row["committedOwners"] and owner not in bad:
                    pending.setdefault(owner, []).append(row)
        for owner, rows in pending.items():
            if not any(row["attempts"].get(owner, {}).get("phase") == "staged" for row in rows):
                continue
            diary = copy.deepcopy(document["diaries"].get(owner, _empty_diary()))
            guarded = self._guarded_receipts(document, owner)
            versions = dict(guarded[-1]["committedOwners"][owner]["episodeVersions"]) if guarded else {}
            gap = False
            try:
                for row in sorted(rows, key=lambda item: item["ordinal"]):
                    _remaining(deadline)
                    attempt = row["attempts"].get(owner)
                    if attempt is None or attempt["phase"] != "staged":
                        gap = True
                        continue
                    if gap:
                        raise ValueError("Staged result has an unresolved predecessor")
                    key = row["receiptId"]
                    token = DiaryAttemptToken(key, owner, attempt["lastBoundaryId"], attempt["count"])
                    staged = attempt["staged"]
                    self._validate_staged_payload(row, owner, staged)
                    result = self._revalidate_staged(row, owner, diary, token, staged)
                    if result is None or result.failure is not None:
                        raise ValueError("Selected stage fails owner validation")
                    versions.update(self._result_episode_versions(result))
                    if (seal_versions is not None and (key, owner) in seal_versions
                            and seal_versions[(key, owner)] != versions):
                        raise ValueError("Selected seal has different version evidence")
                    diary["revision"] += bool(self._apply_operations(diary, result, iter(staged["recordIds"])))
            except (ValueError, KeyError, TypeError, RecursionError, DiaryStoreInputError, DiaryStoreConflict):
                bad[owner] = DiaryReadReason.INVALID_STAGED_RESULT
        return replace(primary, bad_owners=bad)

    def put_pending_receipt(
        self,
        receipt: BoundaryReceipt,
        source: BoundarySource,
        *,
        identity: SliceIdentity,
        deadline: float,
        squeeze: SavedRollingSqueeze | None = None,
        fresh_turns: FreshOwnerTurns | None = None,
        claim_owner_id: str | None = None,
    ) -> DiaryWriteResult[PendingReceiptResult]:
        """Admit one immutable run and optionally claim through its saved boundary."""
        def change(document):
            boundary = copy.deepcopy(receipt)
            frozen_source = copy.deepcopy(source)
            validate_boundary_source(boundary, frozen_source)
            validate_slice_identity(identity, boundary["turnRange"])
            if identity.source_revision != boundary["sourceRevision"]:
                raise DiaryStoreInputError("Slice revision must match its boundary", DropReason.RECEIPT)
            if boundary["campaignId"] != self.campaign_id:
                raise DiaryStoreConflict("Boundary belongs to another campaign")
            self._check_squeeze(squeeze, boundary)
            requested = set(identity.turn_ids)
            receipts = document["receipts"]
            overlaps = [row for row in _matching_receipts(document)
                        if requested.intersection(row["turnRange"])]
            existing = receipts.get(boundary["receiptId"])
            if existing is not None and existing["turnRange"] != boundary["turnRange"]:
                raise DiaryStoreConflict("Receipt ID is already bound to another ordered cut")
            covered = set().union(*(row["turnRange"] for row in overlaps))
            if requested <= covered:
                same = next((row for row in overlaps if row["turnRange"] == boundary["turnRange"]), None)
                if same is None:
                    return False, PendingReceiptResult(None, covered=True)
                proposed = {**boundary, "receiptId": same["receiptId"]}
                same_squeeze = list(squeeze.turn_ids) if squeeze else []
                conflict = (_receipt_boundary(same) != proposed
                            or (same["source"] is not None and not _matches_source(same, frozen_source))
                            or same["squeezeTurnIds"] != same_squeeze)
                claim = None if conflict else _try_claim(
                    document, same, claim_owner_id, squeeze, self._publication_epoch, self._live_policy,
                )
                if _retains_source(same):
                    projected = self._project_view(DiaryReadResult(DiaryReadStatus.OK, document), deadline)
                    same = projected.document["receipts"][same["receiptId"]]
                return claim is not None, PendingReceiptResult(
                    _public_receipt(same), covered=True, source_conflict=conflict, source_reused=not conflict,
                    nothing_to_do=not same["ownerIds"], attempt=claim,
                )
            if covered:
                runs = tuple(tuple(run) for is_new, run in
                             groupby(identity.turn_ids, key=lambda turn: turn not in covered)
                             if is_new)
                return False, PendingReceiptResult(None, uncovered_runs=runs)
            if existing is not None:
                raise DiaryStoreConflict("Receipt ID already denotes an inactive receipt")
            owners = self._eligible_owners(document, frozen_source, identity, fresh_turns)
            ordinal = max((row["ordinal"] for row in receipts.values()), default=0) + 1
            row = _new_receipt(boundary, frozen_source, owners, ordinal, squeeze)
            receipts[row["receiptId"]] = row
            attempt = _try_claim(document, row, claim_owner_id, squeeze,
                                 self._publication_epoch, self._live_policy)
            return True, PendingReceiptResult(_public_receipt(row), nothing_to_do=not owners, attempt=attempt)

        return self._mutate(change, deadline=deadline, owner=claim_owner_id, packet_source=source)

    def put_pending_squeeze(
        self, receipt: BoundaryReceipt, source: BoundarySource, *, squeeze: SavedRollingSqueeze,
        coverage_basis: DiaryCoverageBasis, deadline: float, fresh_turns: FreshOwnerTurns | None = None,
    ) -> PendingSqueezeAdmission:
        """Admit every uncovered run through one private candidate publication."""
        if not isinstance(coverage_basis, DiaryCoverageBasis) or not isinstance(squeeze, SavedRollingSqueeze):
            return PendingSqueezeAdmission(
                DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT, reason=DiaryReadReason.COVERAGE_UNAVAILABLE),
                False,
            )
        coverage_proven = False

        def change(document):
            nonlocal coverage_proven
            boundary, frozen = copy.deepcopy((receipt, source))
            validate_boundary_source(boundary, frozen)
            self._check_squeeze(squeeze, boundary)
            validate_slice_identity(SliceIdentity(squeeze.turn_ids, squeeze.source_revision), boundary["turnRange"])
            if boundary["campaignId"] != self.campaign_id:
                raise DiaryStoreConflict("Boundary belongs to another campaign")
            if document["replayHold"]:
                raise DiaryStoreDamaged(DiaryReadReason.COVERAGE_UNAVAILABLE)
            if fresh_turns is not None and (
                not isinstance(fresh_turns, FreshOwnerTurns) or not isinstance(fresh_turns.owner_ids, frozenset)
                or fresh_turns.publication_epoch != squeeze.publication_epoch
                or fresh_turns.turn_ids != squeeze.turn_ids
            ):
                raise DiaryStoreInputError("Fresh owner proof must match the saved squeeze", DropReason.RECEIPT)

            receipts = document["receipts"]
            positions = {turn: index for index, turn in enumerate(squeeze.turn_ids)}
            existing = receipts.get(boundary["receiptId"])
            if existing is not None and (
                _legacy_abandoned_without_commits(existing) or _receipt_boundary(existing) != boundary
            ):
                raise DiaryStoreConflict("Receipt ID already denotes another boundary")
            coordinate = ("kind", "module", "locationId", "boundaryTurnId", "sourceRevision")
            covered = set()
            for row in _matching_receipts(document):
                _remaining(deadline)
                if all(row[key] == boundary[key] for key in coordinate):
                    if tuple(row["squeezeTurnIds"]) != squeeze.turn_ids:
                        raise DiaryStoreDamaged(DiaryReadReason.COVERAGE_UNAVAILABLE)
                    start = positions[row["turnRange"][0]]
                    _, projected = _residual_cut(boundary, frozen, start, start + len(row["turnRange"]))
                    if not _matches_source(row, projected):
                        raise DiaryStoreConflict("Saved squeeze source differs from its accepted receipt")
                covered.update(turn for turn in row["turnRange"] if turn in positions)

            ordinal = max((row["ordinal"] for row in receipts.values()), default=0)
            wake = None
            runs = groupby(squeeze.turn_ids, key=lambda turn: turn not in covered)
            for uncovered, turns in runs:
                run = tuple(turns)
                if not uncovered:
                    continue
                _remaining(deadline)
                start = positions[run[0]]
                run_boundary, run_source = _residual_cut(boundary, frozen, start, start + len(run))
                validate_boundary_source(run_boundary, run_source)
                wake = run_boundary["receiptId"]
                if wake in receipts:
                    raise DiaryStoreConflict("Residual receipt ID already exists")
                identity = SliceIdentity(run, squeeze.source_revision)
                fresh_run = replace(fresh_turns, turn_ids=run) if fresh_turns is not None else None
                owners = self._eligible_owners(document, run_source, identity, fresh_run)
                if not owners and _owner_ids(run_source):
                    raise DiaryStoreDamaged(DiaryReadReason.COVERAGE_UNAVAILABLE)
                ordinal += 1
                receipts[wake] = _new_receipt(run_boundary, run_source, owners, ordinal, squeeze)
            coverage_proven = True
            return wake is not None, wake

        result = self._mutate(change, deadline=deadline, packet_source=source,
                              require_existing_diary=coverage_basis == DiaryCoverageBasis.EXISTING_DIARY)
        return PendingSqueezeAdmission(result, coverage_proven)

    def _eligible_owners(self, document, source, identity, fresh):
        owners = _owner_ids(source)
        fenced = set(owners) if document["fenceAll"] else set(document["fencedOwners"])
        if not fenced.intersection(owners):
            return owners
        eligible = set()
        if (self._publication_epoch is not None and isinstance(fresh, FreshOwnerTurns)
                and fresh.publication_epoch == self._publication_epoch
                and isinstance(fresh.owner_ids, frozenset) and fresh.turn_ids == identity.turn_ids):
            eligible = fresh.owner_ids
        return [owner for owner in owners if owner not in fenced or owner in eligible]

    def _check_squeeze(self, squeeze, boundary):
        if boundary["kind"] != BoundaryKind.ROLLING:
            if squeeze is not None:
                raise DiaryStoreInputError("A non-rolling boundary cannot attest a squeeze")
            return
        if (not isinstance(squeeze, SavedRollingSqueeze) or not isinstance(squeeze.turn_ids, tuple)
                or squeeze.source_revision != boundary["sourceRevision"]
                or squeeze.publication_epoch != self._publication_epoch):
            raise DiaryStoreInputError("A rolling receipt requires a saved squeeze")
        validate_turn_identities(squeeze.turn_ids)
        if (len(set(squeeze.turn_ids)) != len(squeeze.turn_ids)
                or not _contains_in_order(list(squeeze.turn_ids), boundary["turnRange"])):
            raise DiaryStoreInputError("Receipt must be a contiguous run of the saved squeeze")

    def claim_oldest_pending(
        self, owner_id: str, boundary_id: str, *, deadline: float,
        squeeze: SavedRollingSqueeze | None = None,
    ) -> DiaryWriteResult[DiaryAttempt]:
        """Start at most one attempt for this owner on the admitted wake."""
        def change(document):
            boundary = self._selected_receipt(document, boundary_id)
            self._check_squeeze(squeeze, boundary)
            attempt = _try_claim(document, boundary, owner_id, squeeze,
                                 self._publication_epoch, self._live_policy)
            return attempt is not None, attempt

        return self._mutate(change, deadline=deadline, owner=owner_id)

    @staticmethod
    def _selected_receipt(document, receipt_id):
        receipt = document["receipts"].get(receipt_id)
        if receipt is None:
            raise DiaryStoreConflict("Receipt is outside the selected diary")
        return receipt

    @staticmethod
    def _attempt_for(receipt, owner_id, token):
        attempt = receipt["attempts"].get(owner_id)
        if (receipt["state"] != ReceiptState.PENDING or attempt is None or
                token != DiaryAttemptToken(receipt["receiptId"], owner_id,
                                           attempt["lastBoundaryId"], attempt["count"])):
            raise DiaryStoreConflict("Diary attempt is missing or stale")
        return attempt

    @staticmethod
    def _release(attempt, failure):
        if attempt["phase"] == "released":
            return False
        if attempt["phase"] != "claimed":
            raise DiaryStoreConflict("The diary attempt already settled")
        attempt["phase"] = "released"
        attempt["failure"] = failure.value
        return True

    def release_attempt(
        self, token: DiaryAttemptToken, failure: AttemptFailure, *,
        deadline: float, publication_epoch: str | None = None,
    ) -> DiaryWriteResult[bool]:
        """Settle the current worker's failed transport without losing its cut."""
        def change(document):
            if (not isinstance(token, DiaryAttemptToken) or not isinstance(failure, AttemptFailure)
                    or failure in {AttemptFailure.INTERRUPTED, AttemptFailure.SOURCE_SUPERSEDED}):
                raise DiaryStoreInputError("Supply a current transport failure and attempt token")
            if publication_epoch != self._publication_epoch:
                raise DiaryStoreConflict("The worker epoch changed")
            receipt = self._selected_receipt(document, token.receipt_id)
            attempt = self._attempt_for(receipt, token.owner_id, token)
            if attempt["workerEpoch"] != publication_epoch:
                raise DiaryStoreConflict("The attempt belongs to another worker epoch")
            released = self._release(attempt, failure)
            return released, released

        return self._mutate(change, deadline=deadline)

    def recover_attempt(self, token: DiaryAttemptToken, *, deadline: float):
        """Reconcile a saved claim locally, using the host's worker fence."""
        def change(document):
            if not isinstance(token, DiaryAttemptToken):
                raise DiaryStoreInputError("Expected an attempt token")
            if document["replayHold"]:
                raise DiaryStoreUnavailable("Selected Save replay cannot be reconciled")
            receipt = self._selected_receipt(document, token.receipt_id)
            if token.owner_id in receipt["committedOwners"]:
                return False, AttemptRecovery.COMMITTED
            attempt = self._attempt_for(receipt, token.owner_id, token)
            if attempt["phase"] == "staged":
                return False, AttemptRecovery.STAGED
            if attempt["phase"] == "released":
                return False, AttemptRecovery.RELEASED
            old_epoch = attempt["workerEpoch"]
            superseded = self._publication_epoch is not None and old_epoch != self._publication_epoch
            if not superseded:
                try:
                    superseded = self._worker_is_fenced is not None and (
                        self._worker_is_fenced(token, old_epoch) is True
                    )
                except Exception as exc:
                    raise DiaryStoreUnavailable("Worker recovery proof is unavailable") from exc
            if not superseded:
                raise DiaryStoreConflict("The worker still owns its claim")
            self._release(attempt, AttemptFailure.INTERRUPTED)
            return True, AttemptRecovery.RELEASED

        owner = token.owner_id if isinstance(token, DiaryAttemptToken) else None
        return self._mutate(change, deadline=deadline, owner=owner)

    @staticmethod
    def _stored_index(diary):
        return {record_id: record for rows in diary["sections"].values()
                for record_id, record in rows.items()}

    def validate_claimed_writer_response(self, request, response, *, reading_mode, attempt, deadline):
        """Normalize only the verified owner's audience entry on a fresh reply."""
        _remaining(deadline)
        validate_writer_request(request)
        if not isinstance(attempt, DiaryAttemptToken) or self._publication_epoch is None:
            raise DiaryStoreInputError("Expected the owner's current diary claim")
        loaded = self._read_view(deadline, raw=True)
        if loaded.status != DiaryReadStatus.OK:
            raise DiaryStoreDamaged(loaded.reason)
        if loaded.document["replayHold"]:
            raise DiaryStoreUnavailable("Selected Save replay cannot be reconciled")
        self._check_publication_epoch()
        receipt = self._selected_receipt(loaded.document, attempt.receipt_id)
        owner = attempt.owner_id
        claim = self._attempt_for(receipt, owner, attempt)
        diary = loaded.document["diaries"].get(owner, _empty_diary())
        if (claim["phase"] != "claimed" or claim["workerEpoch"] != self._publication_epoch
                or _oldest_pending(loaded.document, owner, self._live_policy) is not receipt
                or request["companion"]["identity"]["id"] != owner
                or request["boundary"] != _receipt_boundary(receipt)
                or request["baseDiaryRevision"] != diary["revision"]
                or not _matches_source(receipt, {key: request[key] for key in receipt["source"]})):
            raise DiaryStoreConflict("Reply does not match the current diary claim")
        if _ENVELOPE_VALIDATOR.is_valid(response):
            updates = response["diaryUpdates"]
            if (updates["receiptId"], updates["ownerId"], updates["baseDiaryRevision"]) == (
                attempt.receipt_id, owner, diary["revision"],
            ):
                response = copy.deepcopy(response)
                sections = response["diaryUpdates"]["sectionUpdates"]
                for section, validator in _OPERATION_VALIDATORS.items():
                    proposals = sections.get(section.value)
                    if isinstance(proposals, list):
                        for proposal in proposals:
                            if validator.is_valid(proposal) and owner not in proposal["visibility"]["knownByIds"]:
                                proposal["visibility"]["knownByIds"].append(owner)
        _remaining(deadline)
        return validate_writer_response(
            request, response, reading_mode=reading_mode, attempt=attempt,
            existing_records=self._stored_index(diary), publication_epoch=self._publication_epoch,
            boundary_place=self._boundary_place,
        )

    @staticmethod
    def _staged_request(receipt, owner, stored):
        if (not isinstance(stored, dict)
                or set(stored) - {"request", "response", "readingMode", "recordIds"}
                or not isinstance(stored["request"], dict) or receipt["source"] is None
                or stored["request"].keys() & receipt["source"].keys()):
            raise DiaryStoreInputError("Malformed staged diary evidence")
        request = {**stored["request"], **receipt["source"]}
        if (request["boundary"] != _receipt_boundary(receipt)
                or request["companion"]["identity"]["id"] != owner):
            raise DiaryStoreInputError("Staged proof does not match its receipt and owner")
        return request

    def _validate_staged_payload(self, receipt, owner, stored):
        if not isinstance(stored, dict) or set(stored) != {"request", "response", "readingMode", "recordIds"}:
            raise ValueError("Incomplete staged result")
        request = self._staged_request(receipt, owner, stored)
        ReadingMode(stored["readingMode"])
        creations = staged_create_count(request, stored["response"])
        ids = stored["recordIds"]
        if not isinstance(ids, list) or len(ids) != creations:
            raise ValueError("Missing allocated record IDs")
        validate_turn_identities(ids)
        if len(set(ids)) != creations:
            raise ValueError("Duplicate allocated record ID")

    def _revalidate_staged(self, receipt, owner, diary, token, stored):
        request = self._staged_request(receipt, owner, stored)
        if request["baseDiaryRevision"] != diary["revision"]:
            raise DiaryStoreConflict("Staged proof no longer matches the selected owner revision")
        result, dropped = validate_writer_response(
            request, stored["response"], reading_mode=ReadingMode(stored["readingMode"]),
            existing_records=self._stored_index(diary), attempt=token,
            publication_epoch=self._publication_epoch, boundary_place=self._boundary_place,
        )
        if stored["response"] is not None and dropped:
            raise DiaryStoreConflict("Stored staged operations no longer validate as a whole")
        return result

    def stage_result(self, accepted: AcceptedOperations, *, deadline: float) -> DiaryWriteResult[DiaryCommit]:
        """Persist a validated result before live publication or another dispatch decision."""
        def change(document):
            if not isinstance(accepted, AcceptedOperations):
                raise DiaryStoreInputError("Expected a validated diary reply")
            if accepted.publication_epoch != self._publication_epoch or document["replayHold"]:
                raise DiaryStoreConflict("Reply has no current selected-save authority")
            receipt = self._selected_receipt(document, accepted.boundary["receiptId"])
            owner = accepted.owner_id
            if _receipt_boundary(receipt) != accepted.boundary or owner not in receipt["ownerIds"]:
                raise DiaryStoreConflict("Reply belongs to another receipt or owner")
            committed = receipt["committedOwners"].get(owner)
            if committed is not None:
                return False, DiaryCommit(committed["revision"], tuple(committed["recordIds"]), True)
            attempt = self._attempt_for(receipt, owner, accepted.attempt)
            if attempt["workerEpoch"] != self._publication_epoch:
                raise DiaryStoreConflict("Reply belongs to a fenced worker")
            if _oldest_pending(document, owner, self._live_policy) is not receipt:
                if attempt["phase"] != "claimed":
                    raise DiaryStoreConflict("Reply is no longer the owner's head")
                self._release(attempt, AttemptFailure.SOURCE_SUPERSEDED)
                diary = document["diaries"].get(owner, _empty_diary())
                return True, DiaryCommit(diary["revision"], (), retry_pending=True)
            payload = _decode_json(accepted.validation_input)
            request = payload["request"]
            source = receipt["source"]
            if not isinstance(source, dict) or not _matches_source(
                receipt, {key: request.get(key) for key in source}
            ):
                raise DiaryStoreConflict("Reply was evaluated against different source bytes")
            candidate = {"request": {key: value for key, value in request.items() if key not in source},
                         "response": payload["response"], "readingMode": accepted.reading_mode.value}
            diary = document["diaries"].get(owner, _empty_diary())
            checked = self._revalidate_staged(receipt, owner, diary, accepted.attempt, candidate)
            if checked is None or checked.base_revision != accepted.base_revision:
                raise DiaryStoreConflict("Reply no longer matches the selected diary revision")
            if accepted.failure is not None:
                if (accepted.failure not in {AttemptFailure.ALL_DROPPED, AttemptFailure.INVALID_REPLY}
                        or checked.failure is None or accepted.operations):
                    raise DiaryStoreInputError("Invalid rejected diary result")
                released = self._release(attempt, accepted.failure)
                return released, DiaryCommit(diary["revision"], (), retry_pending=True)
            if (checked.failure is not None or checked.operations != accepted.operations
                    or checked.episode_version != accepted.episode_version):
                raise DiaryStoreConflict("The reply differs from validation of the saved source")
            if attempt["phase"] == "staged":
                if {key: val for key, val in attempt["staged"].items() if key != "recordIds"} == candidate:
                    return False, None
                raise DiaryStoreConflict("Attempt already has a different staged result")
            if attempt["phase"] != "claimed":
                raise DiaryStoreConflict("Attempt already has another outcome")
            candidate["recordIds"] = [str(uuid.uuid4()) for op in checked.operations
                                      if op.proposal["op"] in NEW_OPERATIONS]
            receipt["stagedSource"] = source
            attempt.update(phase="staged", staged=candidate)
            return True, None

        try:
            _remaining(deadline)
            accepted = copy.deepcopy(accepted)
        except DiaryDeadlineExpired:
            return DiaryWriteResult(DiaryWriteStatus.DEADLINE, reason=DiaryReadReason.DEADLINE)
        except (DiaryStoreInputError, TypeError, RecursionError):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)
        owner = accepted.owner_id if isinstance(accepted, AcceptedOperations) else None
        return self._mutate(change, deadline=deadline, owner=owner)

    def publish_staged(self, receipt_id: str, owner_id: str, *, deadline: float):
        """Apply a received result locally and seal enrolled Saves before replacing the diary."""
        episode_versions = {}
        replay_update = {}

        def change(document):
            receipt = self._selected_receipt(document, receipt_id)
            previous = receipt["committedOwners"].get(owner_id)
            if previous is not None:
                return False, DiaryCommit(previous["revision"], tuple(previous["recordIds"]), True)
            attempt = receipt["attempts"].get(owner_id)
            if (attempt is not None and attempt["phase"] == "released"
                    and attempt["failure"] == AttemptFailure.SOURCE_SUPERSEDED):
                revision = document["diaries"].get(owner_id, _empty_diary())["revision"]
                return False, DiaryCommit(revision, (), retry_pending=True)
            if (document["replayHold"] or owner_id not in receipt["ownerIds"]
                    or _oldest_pending(document, owner_id, self._live_policy) is not receipt):
                raise DiaryStoreConflict("The staged result has no current owner authority")
            if attempt is None or attempt["phase"] != "staged":
                raise DiaryStoreConflict("There is no staged result for that owner")
            if not _matches_source(receipt, receipt["stagedSource"]):
                raise DiaryStoreConflict("The staged result belongs to different source bytes")
            diary = document["diaries"].setdefault(owner_id, _empty_diary())
            token = DiaryAttemptToken(receipt_id, owner_id, attempt["lastBoundaryId"], attempt["count"])
            result = self._revalidate_staged(receipt, owner_id, diary, token, attempt["staged"])
            if result is None or result.failure is not None:
                raise DiaryStoreConflict("Staged diary evidence no longer validates")
            guards = self._guarded_receipts(document, owner_id)
            if guards:
                episode_versions.update(guards[-1]["committedOwners"][owner_id]["episodeVersions"])
            used = self._result_episode_versions(result)
            if (any(episode in episode_versions and episode_versions[episode] != version
                    for episode, version in used.items())
                    or self._check_version_witness(used, deadline) is False):
                attempt.update(phase="released", staged=None,
                               failure=AttemptFailure.SOURCE_SUPERSEDED.value)
                if all(item["phase"] != "staged" for item in receipt["attempts"].values()):
                    receipt["stagedSource"] = None
                self._release_dependent_stages(document, owner_id, receipt["ordinal"])
                episode_versions.clear()
                return True, DiaryCommit(diary["revision"], (), retry_pending=True)
            episode_versions.update(used)

            if document["replayBindings"]:
                replay_update.update(kind="seal", bindings=document["replayBindings"],
                                     boundary=_receipt_boundary(receipt), source=receipt["source"],
                                     owner=owner_id, staged=attempt["staged"], count=attempt["count"],
                                     episodeVersions=episode_versions, sourceDigest=receipt["sourceDigest"])
            new_ids = attempt["staged"]["recordIds"]
            if (not isinstance(new_ids, list) or len(new_ids) != sum(
                op.proposal["op"] in NEW_OPERATIONS for op in result.operations
            ) or len(set(new_ids)) != len(new_ids)):
                raise DiaryStoreInputError("Invalid ID set in staged result")
            validate_turn_identities(new_ids)
            written = self._apply_operations(diary, result, iter(new_ids))
            if written:
                diary["revision"] += 1
            outcome = {"revision": diary["revision"], "recordIds": written}
            if episode_versions:
                outcome["episodeVersions"] = dict(episode_versions)
            receipt["committedOwners"][owner_id] = outcome
            attempt.update(phase="committed", staged=None)
            if all(owner_attempt["phase"] != "staged" for owner_attempt in receipt["attempts"].values()):
                receipt["stagedSource"] = None
            if len(receipt["committedOwners"]) == len(receipt["ownerIds"]):
                receipt["state"] = ReceiptState.COMMITTED.value
                if not _retains_source(receipt):
                    receipt["source"] = None
            return True, DiaryCommit(diary["revision"], tuple(written))

        return self._mutate(change, deadline=deadline, episode_versions=episode_versions,
                            replay_update=replay_update, owner=owner_id)

    @staticmethod
    def _result_episode_versions(result):
        versions = {op.proposal["basis"]["episodeId"]: result.episode_version
                    for op in result.operations if op.proposal["basis"]["kind"] == "episode"}
        if versions and not result.episode_version:
            raise DiaryStoreInputError("Missing canonical episode version")
        return versions

    def commit_operations(
        self, receipt_id: str, owner_id: str, base_revision: int,
        accepted_operations: AcceptedOperations, *, deadline: float,
    ) -> DiaryWriteResult[DiaryCommit]:
        """Stage and publish under the same caller deadline, retaining the staged result on failure."""
        if (not isinstance(accepted_operations, AcceptedOperations)
                or not isinstance(accepted_operations.boundary, dict)
                or type(base_revision) is not int
                or (receipt_id, owner_id, base_revision) != (
                    accepted_operations.boundary.get("receiptId"), accepted_operations.owner_id,
                    accepted_operations.base_revision,
                )):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)
        staged = self.stage_result(accepted_operations, deadline=deadline)
        if staged.status != DiaryWriteStatus.OK or staged.value is not None:
            return staged
        return self.publish_staged(receipt_id, owner_id, deadline=deadline)

    @staticmethod
    def _apply_operations(diary, batch, new_ids):
        written = []
        for operation in batch.operations:
            proposal = operation.proposal
            records = diary["sections"][operation.section.value]
            if proposal["op"] in NEW_OPERATIONS:
                if operation.section in {Section.ROMANCE, Section.PERSON_STORIES} and any(
                    prior["details"]["personId"] == proposal["details"]["personId"]
                    for prior in records.values()
                ):
                    raise DiaryStoreConflict("Diary already has that counterpart in the section")
                record_id = next(new_ids)
                if any(record_id in section for section in diary["sections"].values()):
                    raise DiaryStoreConflict("Diary record ID is already in use")
                history = []
                prior = {}
            else:
                record_id = proposal["recordId"]
                prior = records.get(record_id)
                if prior is None or prior["revision"] != proposal["priorRevision"]:
                    raise DiaryStoreConflict("Record revision changed")
                if (batch.reading_mode != ReadingMode.WRITER_READING_UNVERIFIED and
                        prior["reading"]["mode"] == ReadingMode.WRITER_READING_UNVERIFIED):
                    raise DiaryStoreConflict("A strict revision cannot promote an unverified record")
                history = [*prior["history"], {key: value for key, value in prior.items()
                                                if key != "history"}]
            mode = operation_reading_mode(batch.reading_mode, operation.section, prior or None)
            reading = {"mode": mode.value}
            if mode == ReadingMode.WRITER_READING_UNVERIFIED:
                reading["fields"] = list(UNVERIFIED_FIELDS)
            record = {
                **prior,
                **{key: value for key, value in proposal.items()
                   if key not in {"op", "recordId", "priorRevision"}},
                "id": record_id, "section": operation.section.value,
                "revision": len(history) + 1, "history": history,
                "receiptId": batch.boundary["receiptId"], "reading": reading,
                "copiedText": operation.copied_text,
                "episodeVersion": (batch.episode_version
                                   if proposal["basis"]["kind"] == "episode" else None),
            }
            records[record_id] = record
            written.append(record_id)
        return written

    def abandon_receipt(self, receipt_id: str, reason: AbandonReason, *, deadline: float) -> DiaryWriteResult[bool]:
        """Retain coverage and committed records after an explicit abandonment."""
        if not isinstance(reason, AbandonReason):
            return DiaryWriteResult(DiaryWriteStatus.INVALID_INPUT)

        def change(document):
            receipt = self._selected_receipt(document, receipt_id)
            if receipt["state"] == ReceiptState.ABANDONED:
                return False, False
            if receipt["state"] != ReceiptState.PENDING:
                raise DiaryStoreConflict("A committed receipt cannot be abandoned")
            receipt["state"] = ReceiptState.ABANDONED.value
            receipt["abandonReason"] = reason.value
            if not _retains_source(receipt):
                receipt["source"] = None
            receipt["stagedSource"] = None
            for attempt in receipt["attempts"].values():
                if attempt["phase"] == "claimed":
                    self._release(attempt, AttemptFailure.INTERRUPTED)
                elif attempt["phase"] == "staged":
                    attempt.update(phase="released", staged=None,
                                   failure=AttemptFailure.INTERRUPTED.value)
            return True, True

        return self._mutate(change, deadline=deadline)
