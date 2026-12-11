"""Strict, atomic, revisioned persistence for the CANONICAL episode ledger.

One row = one real event at one location, the shared truth all companions
reference (so per-NPC POV can never contradict it or the DM). Mirrors
RelationshipStore's discipline: file lock, monotonic revision, whole-document
schema validation, atomic replace, a forward-migration chain, and a LOUD
read-only latch (shared health signal) instead of a silent swallow.

The episodeId is derived from STABLE COORDINATES (module|locationId|
boundaryTurnId), never from content -- so re-extracting a segment on a revisit,
or backfilling from an archive, is idempotent (same id -> update in place, no
duplicates). This honors "no content-hash as identity".
"""

from __future__ import annotations

import copy
from contextlib import nullcontext
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from jsonschema import Draft202012Validator

from core.npc import memory_wait_budget
from core.npc.relationship_store import record_store_health
from utils.encoding_utils import safe_json_dump
from utils.path_transaction_lock import path_transaction_lock
from utils.state_transaction import _reject_duplicate_pairs, _reject_json_constant

_LOGGER = logging.getLogger(__name__)
EPISODE_SCHEMA_VERSION = 1
DEFAULT_LEDGER_PATH = Path("data/companion_memories/episode_ledger.json")
DEFAULT_LEDGER_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "schemas" / "episode_ledger_schema.json"
)
# Dedicated namespace so episode ids never collide with identity ids.
EPISODE_NAMESPACE = uuid.UUID("2f9c8b41-6d5e-5a7c-9f13-8e2a4b6c1d70")

VALID_SALIENT_KINDS = frozenset({
    "defeat", "near_death", "rescue", "protect", "sacrifice", "loss", "discovery",
    "vow", "betrayal", "victory", "defeat_suffered", "first_meeting", "reunion",
    "bond", "tender", "joke", "fear", "vulnerability", "habit", "gift", "confession",
})
VALID_DERIVED_FROM = frozenset({
    "location_summary", "combat_telemetry", "backfill", "module_consolidation",
})
_UUID_RE = uuid.UUID  # used via try/except in _is_uuid


def is_rolling_episode(derived_from, boundary_turn_id):
    """Match the compressor's typed roll-visit.slot coordinate."""
    if derived_from != "location_summary" or not isinstance(boundary_turn_id, str):
        return False
    prefix, _, coordinate = boundary_turn_id.partition("-")
    visit, _, slot = coordinate.partition(".")
    return prefix == "roll" and visit.isascii() and visit.isdecimal() and slot.isascii() and slot.isdecimal()


# The v1 schema is strict. This reserved engine tag carries optional rolling
# provenance while older readers can still load the whole ledger unchanged.
_ROLLING_RECEIPT = "nql:rolling:v1:"
_ROLLING_WRITER = "+rolling-v1"


def rolling_receipt(episode):
    if not (episode["promptVersion"].endswith(_ROLLING_WRITER)
            and is_rolling_episode(episode["derivedFrom"], episode["boundaryTurnId"])):
        return {}
    for tag in episode["entityTags"]:
        if tag.startswith(_ROLLING_RECEIPT):
            try:
                receipt = json.loads(tag[len(_ROLLING_RECEIPT):])
                if (isinstance(receipt, dict) and isinstance(receipt.get("turnIds"), list)
                        and all(_is_uuid(turn) for turn in receipt["turnIds"])):
                    return receipt
            except (ValueError, RecursionError):
                break
    return {}


def stable_episode_id(module: str, location_id: str, boundary_turn_id: str) -> str:
    seed = "%s|%s|%s" % (module or "", location_id or "", boundary_turn_id or "")
    return str(uuid.uuid5(EPISODE_NAMESPACE, seed))


# Retrieval grain, derived (NOT stored) from an episode's coordinate + provenance.
# Lower rank = finer/more specific = wins ties in injection & recall ordering, so a
# specific fight or beat never gets buried under a coarse whole-module backfill
# episode that happens to share a location. Derived so it needs no schema field and
# stays correct for episodes written before grain existed.
_GRAIN_FIGHT, _GRAIN_BEAT, _GRAIN_LOCATION, _GRAIN_MODULE = 0, 1, 2, 3


def episode_grain_rank(episode: Mapping[str, Any]) -> int:
    boundary = str(episode.get("boundaryTurnId") or "")
    derived = str(episode.get("derivedFrom") or "")
    if boundary.startswith("combat-") or derived == "combat_telemetry":
        return _GRAIN_FIGHT
    if boundary.startswith("roll-"):
        return _GRAIN_BEAT
    if derived == "module_consolidation" or boundary.startswith("backfill-summary-"):
        return _GRAIN_MODULE
    return _GRAIN_LOCATION


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _coordinate_text(value: Any, limit: int) -> str:
    return _text(value)[:limit]


def _clamp01(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def new_ledger_document() -> Dict[str, Any]:
    return {
        "schemaVersion": EPISODE_SCHEMA_VERSION,
        "revision": 0,
        "ordinalCounter": 0,
        "episodes": {},
    }


# Forward migrations keyed by the version they upgrade FROM (empty at v1; the
# framework exists so a future bump rewrites-on-load rather than latching).
_FORWARD_MIGRATIONS: Dict[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}


def _migrate_document(document: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    version = document.get("schemaVersion")
    if not isinstance(version, int):
        return None
    if version == EPISODE_SCHEMA_VERSION:
        return document
    working = copy.deepcopy(document)
    guard = 0
    while working.get("schemaVersion") != EPISODE_SCHEMA_VERSION:
        migrator = _FORWARD_MIGRATIONS.get(working.get("schemaVersion"))
        if migrator is None:
            return None
        working = migrator(working)
        guard += 1
        if guard > len(_FORWARD_MIGRATIONS) + 1:
            return None
    return working


# The JSON writer indents ledger members and their value closes four spaces.
_EPISODE_START = re.compile(rb'(?m)(?:^|(?<=[},])) {4}"([0-9a-f-]{36})"[: \t]*')
_EPISODE_END = re.compile(rb"(?m)^ {4}\}")


def salvage_ledger(raw):
    """Prepare a replacement from independent observed values, or use main's Load."""
    document = new_ledger_document()
    if raw is None:
        return json.dumps(document).encode("ascii"), {}, 0, "unreadable"
    validator = Draft202012Validator(json.loads(DEFAULT_LEDGER_SCHEMA_PATH.read_bytes()))
    try:
        original = json.loads(raw.decode("utf-8"))
        if isinstance(original, dict) and validator.is_valid(_migrate_document(original)):
            return None
        kind = "schema_invalid"
    except UnicodeError:
        kind = "invalid_encoding"
    except (ValueError, RecursionError):
        kind = "invalid_json"
    kept = {}
    frames = list(_EPISODE_START.finditer(raw))
    for frame, following in zip(frames, frames[1:] + [None]):
        end = _EPISODE_END.search(raw, frame.end(), following.start() if following else len(raw))
        if end is None:
            continue
        key, span = frame[1].decode("ascii"), raw[frame.end():end.end()]
        try:
            value = json.loads(span, object_pairs_hook=_reject_duplicate_pairs, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and value.get("episodeId") == key and validator.is_valid(
            {**document, "episodes": {key: value}}
        ):
            prior = kept.get(key, (value, span))
            kept[key] = prior if prior and prior[0] == value else None
    kept = {key: pair for key, pair in kept.items() if pair is not None}
    if not kept:
        return None
    values = {key: pair[0] for key, pair in kept.items()}
    document["ordinalCounter"] = max(row["ordinal"] for row in values.values()) + 1
    members = b",\n".join(b'    "' + key.encode("ascii") + b'": ' + pair[1] for key, pair in kept.items())
    payload = json.dumps(document).encode("ascii").removesuffix(b"{}}") + b"{\n" + members + b"\n  }\n}"
    return payload, values, len(frames) - len(values), kind


def _file_version(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _ledger_validator(schema_path):
    return Draft202012Validator(json.loads(schema_path.read_text(encoding="ascii")))


def _rolling_episodes(episodes):
    return {
        key: row for key, row in episodes.items()
        if isinstance(row, dict)
        and is_rolling_episode(row.get("derivedFrom"), row.get("boundaryTurnId"))
    }


def read_rolling_projection(path):
    """Read and validate only the rolling rows."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    # The marker-only startup path has no loaded ledger to reuse. Reject a
    # negative byte probe cheaply, including the possibility of escaped ASCII
    # in JSON strings. Only the decoded typed coordinate can select a row.
    if b'"roll-' not in raw and b"\\u00" not in raw:
        return ()
    try:
        document = json.loads(raw.decode("utf-8"))
        document = _migrate_document(document) if isinstance(document, dict) else None
        if document is None or not isinstance(document.get("episodes"), dict):
            return None
        episodes = _rolling_episodes(document["episodes"])
        if not episodes:
            return ()
        document["episodes"] = episodes
        if _ledger_validator(DEFAULT_LEDGER_SCHEMA_PATH).is_valid(document):
            return tuple(episodes.values())
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def _sanitize_actor_ref(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, Mapping):
        return None
    label = _text(value.get("label"))
    if not label:
        return None
    ref: Dict[str, Any] = {"label": label}
    if _is_uuid(value.get("id")):
        ref["id"] = value["id"]
    return ref


def _sanitize_salient_facts(value: Any) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    if not isinstance(value, (list, tuple)):
        return facts
    for item in value:
        if not isinstance(item, Mapping):
            continue
        kind = item.get("kind")
        subject = _sanitize_actor_ref(item.get("subject"))
        one_line = _text(item.get("oneLine"))
        if kind not in VALID_SALIENT_KINDS or subject is None or not one_line:
            continue
        fact: Dict[str, Any] = {"kind": kind, "subject": subject, "oneLine": one_line}
        obj = _sanitize_actor_ref(item.get("object"))
        if obj is not None:
            fact["object"] = obj
        facts.append(fact)
    return facts


def _unique_text(value: Any) -> List[str]:
    result: List[str] = []
    if not isinstance(value, (list, tuple)):
        return result
    for item in value:
        text = _text(item)
        if text and text not in result:
            result.append(text)
    return result


def _witness_ids(value: Any) -> List[str]:
    result: List[str] = []
    if not isinstance(value, (list, tuple)):
        return result
    for item in value:
        if _is_uuid(item) and item not in result:
            result.append(item)
    return result


class EpisodeStore:
    """Path-scoped canonical episode ledger with fail-closed writes/fail-open reads."""

    def __init__(
        self,
        path: os.PathLike[str] | str = DEFAULT_LEDGER_PATH,
        *,
        retry_writes: bool = True,
        private: bool = False,
        schema_path: os.PathLike[str] | str = DEFAULT_LEDGER_SCHEMA_PATH,
        rolling_rows: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.path = Path(path)
        self._retry_writes = retry_writes
        self._private = private
        # D-2306-1: set once any write on this instance was skipped on a busy lock.
        self.lock_skipped = False
        self.schema_path = Path(schema_path)
        self._validator = _ledger_validator(self.schema_path)
        self._read_only_reason: Optional[str] = None
        if self.path.exists():
            document = self._read_existing()
            if document is None:
                self._latch_read_only("corrupt_or_unsupported")
            elif rolling_rows is not None:
                rolling_rows.extend(_rolling_episodes(document["episodes"]).values())

    def _latch_read_only(self, reason: str) -> None:
        self._read_only_reason = reason
        record_store_health("episode_read_only_latch", path=str(self.path), detail=reason)

    @property
    def read_only(self) -> bool:
        return self._read_only_reason is not None

    def _validate(self, document: Mapping[str, Any]) -> bool:
        if document.get("schemaVersion") != EPISODE_SCHEMA_VERSION:
            return False
        return next(self._validator.iter_errors(document), None) is None

    def _read_existing(self) -> Optional[Dict[str, Any]]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(value, dict):
            return None
        migrated = _migrate_document(value)
        candidate = migrated if migrated is not None else value
        return candidate if self._validate(candidate) else None

    def snapshot(self) -> Dict[str, Any]:
        value = self._read_existing() if self.path.exists() else None
        return copy.deepcopy(value if value is not None else new_ledger_document())

    def _query_snapshot(self) -> Dict[str, Any]:
        """Read query state without disguising an invalid ledger as empty."""
        if self.read_only:
            raise RuntimeError("episode ledger is read-only")
        if not self.path.exists():
            return new_ledger_document()
        value = self._read_existing()
        if value is None:
            self._latch_read_only("corrupt_or_unsupported")
            raise RuntimeError("episode ledger is corrupt or unsupported")
        return copy.deepcopy(value)

    def _mutate(
        self,
        callback: Callable[[Dict[str, Any]], Tuple[bool, Any]],
        *,
        operation: str = "",
    ) -> Tuple[str, Any]:
        """Returns (outcome, result) where outcome is 'wrote' | 'noop' | 'failed'.

        'noop' means the callback found nothing to change (idempotent success);
        'failed' means the write did NOT land (read-only, lock timeout, schema
        reject, or IO error) -- callers MUST treat 'failed' as no bytes written.
        """
        if self.read_only:
            return "failed", None
        try:
            # Inside a turn, every try shares the turn's 5 s budget (floor
            # 0.25 s), and a file already found busy in the turn is tried
            # without waiting. Elsewhere one 5 s window per instance: once it
            # found the file busy, its later writes try once more without
            # waiting again.
            lock = memory_wait_budget.lock_key(self.path, ".episode-ledger.lock")
            wait_seconds = (
                memory_wait_budget.lock_wait(0 if self.lock_skipped else 5.0, lock)
                if self._retry_writes
                else 0
            )
            guard = nullcontext(True) if self._private else path_transaction_lock(
                self.path, suffix=".episode-ledger.lock", timeout_seconds=wait_seconds
            )
            with guard as acquired:
                if acquired is None:
                    if self._retry_writes:
                        # D-2306-1: busy for one 5 s window = skip this one
                        # write with a typed record and carry on.
                        self.lock_skipped = True
                        memory_wait_budget.found_busy(lock)
                        record_store_health(
                            "episode_lock_skipped", path=str(self.path), detail=operation
                        )
                    return "failed", None
                if self.path.exists():
                    current = self._read_existing()
                    if current is None:
                        self._latch_read_only("corrupt_or_unsupported")
                        return "failed", None
                else:
                    current = new_ledger_document()
                candidate = copy.deepcopy(current)
                changed, result = callback(candidate)
                if not changed:
                    return "noop", result
                candidate["revision"] = current["revision"] + 1
                if not self._validate(candidate):
                    record_store_health(
                        "episode_write_invalid", path=str(self.path), detail="schema"
                    )
                    return "failed", result
                try:
                    if self._retry_writes:
                        safe_json_dump(candidate, self.path, ensure_ascii=True)
                    else:
                        safe_json_dump(candidate, self.path, ensure_ascii=True,
                                       retry_replace=False, on_read_only="raise")
                except Exception:
                    record_store_health("episode_write_failed", path=str(self.path))
                    return "failed", result
                return "wrote", result
        except Exception:
            record_store_health("episode_mutate_failed", path=str(self.path))
            return "failed", None

    def commit_episode(
        self,
        *,
        module: str,
        location_id: str,
        location_name: str,
        game_day: Optional[int],
        boundary_turn_id: str,
        headline: str,
        canonical_summary: str,
        salient_facts: Iterable[Mapping[str, Any]],
        entity_tags: Iterable[str],
        witness_ids: Iterable[str],
        intensity: float,
        derived_from: str = "location_summary",
        source_hash: str = "",
        prompt_version: str = "",
        rolling_metadata: Optional[Mapping[str, Any]] = None,
    ) -> Optional[str]:
        """Idempotently write one canonical episode; returns its episodeId or None.

        Keyed on stable coordinates: re-running the same segment updates the row in
        place (ordinal preserved) instead of duplicating it.
        """
        episode_id = stable_episode_id(module, location_id, boundary_turn_id)
        derived = derived_from if derived_from in VALID_DERIVED_FROM else "location_summary"
        # sourceHash here is WRITE-ONLY provenance metadata (T3 exemption,
        # documented): nothing compares, gates, or dedups on it -- idempotency
        # is keyed on stable_episode_id value coordinates above.
        source = source_hash if (isinstance(source_hash, str) and (source_hash == "" or (len(source_hash) == 64))) else ""
        game_day_value = game_day if isinstance(game_day, int) and game_day >= 0 else None
        witness_ids = list(witness_ids)
        tags = _unique_text(entity_tags)
        version = _coordinate_text(prompt_version, 40)
        if rolling_metadata is not None and is_rolling_episode(derived, boundary_turn_id):
            tags = [tag for tag in tags if not tag.startswith(_ROLLING_RECEIPT)]
            tags.append(_ROLLING_RECEIPT + json.dumps(rolling_metadata, ensure_ascii=True))
            version = version[:40 - len(_ROLLING_WRITER)] + _ROLLING_WRITER

        def update(document: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
            episodes = document["episodes"]
            existing = episodes.get(episode_id)
            if existing is not None:
                ordinal = existing["ordinal"]
            else:
                ordinal = document["ordinalCounter"]
                document["ordinalCounter"] = ordinal + 1
            record = {
                "episodeId": episode_id,
                "ordinal": ordinal,
                "module": _text(module),
                "locationId": _coordinate_text(location_id, 120),
                "locationName": _text(location_name),
                "gameDay": game_day_value,
                "boundaryTurnId": _coordinate_text(boundary_turn_id, 120),
                "headline": _text(headline),
                "canonicalSummary": _text(canonical_summary),
                "salientFacts": _sanitize_salient_facts(salient_facts),
                "entityTags": tags,
                "witnessIds": _witness_ids(witness_ids),
                "intensity": _clamp01(intensity),
                "derivedFrom": derived,
                # Write-only provenance; never used as identity (see above).
                "sourceHash": source,
                "promptVersion": version,
            }
            if existing == record:
                return False, episode_id
            episodes[episode_id] = record
            return True, episode_id

        outcome, result = self._mutate(update, operation="commit_episode")
        # Honest success only: a real write or an idempotent no-op (row already
        # matches). 'failed' (read-only, lock timeout, schema reject, IO) returns
        # None so a caller never links to an episode that is not on disk.
        if outcome in ("wrote", "noop"):
            return result
        return None

    def get_episode(self, episode_id: str) -> Optional[Dict[str, Any]]:
        return self.snapshot()["episodes"].get(episode_id)

    def episodes_for_witness(self, npc_id: str) -> List[Dict[str, Any]]:
        rows = [
            episode
            for episode in self._query_snapshot()["episodes"].values()
            if npc_id in episode.get("witnessIds", [])
        ]
        rows.sort(key=lambda e: e.get("ordinal", 0))
        return rows
