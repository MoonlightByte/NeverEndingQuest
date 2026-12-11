"""Join and leave memory writes waiting for a busy companion memory file.

D-2306-2 (#2306): a companion joining or leaving is never skipped on a busy
lock; it is retried at the next turn. Each record is the frozen payload of the
lifecycle hook. A retry writes only the companion memory file: it never changes
the party roster and never seeds a profile (no model call). The file travels
with Save and Load; a missing file means nothing is pending.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from core.npc import memory_wait_budget
from core.npc.relationship_store import normalize_identity_seed, record_store_health
from utils.encoding_utils import safe_json_dump
from utils.path_transaction_lock import path_transaction_lock


PENDING_PATH = Path("data/companion_memories/pending_lifecycle.json")
SCHEMA_VERSION = 1
LOCK_SUFFIX = ".pending-lifecycle.lock"
LOCK_SECONDS = 5.0
_TEXT_FIELDS = (
    "npcName", "npcFile", "sourceTurnId", "module", "locationId",
    "playerName", "playerFile",
)
# Records the file lock refused, with the game epoch they belong to; a Load or
# Reset changes the epoch, which drops them with the timeline they came from.
_UNSAVED: List[Tuple[int, Dict[str, Any]]] = []


def _epoch() -> int:
    from utils.capture.live_provider_call import game_epoch

    return game_epoch()


def valid_entry(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    if set(entry) != {"operation", "lifecycleContext", "gameDay", *_TEXT_FIELDS}:
        return False
    if entry["operation"] not in ("add", "remove"):
        return False
    if not all(isinstance(entry[name], str) for name in _TEXT_FIELDS):
        return False
    if not (entry["npcName"] and entry["npcFile"] and entry["playerName"]):
        return False
    day = entry["gameDay"]
    if day is not None and (isinstance(day, bool) or not isinstance(day, int)):
        return False
    return isinstance(entry["lifecycleContext"], dict)


def companion_key(npc_file: Any) -> str:
    return normalize_identity_seed(npc_file) if isinstance(npc_file, str) else ""


def _entry_key(entry: Mapping[str, Any]) -> Tuple[str, str, str]:
    return (entry["operation"], companion_key(entry["npcFile"]), entry["sourceTurnId"])


def _read_file(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError, TypeError, RecursionError):
        record_store_health("pending_lifecycle_unreadable", path=str(path))
        return []
    if not isinstance(document, dict):
        record_store_health("pending_lifecycle_unreadable", path=str(path))
        return []
    entries = document.get("pending")
    if document.get("schemaVersion") != SCHEMA_VERSION or not isinstance(entries, list):
        record_store_health("pending_lifecycle_unreadable", path=str(path))
        return []
    kept = [entry for entry in entries if valid_entry(entry)]
    if len(kept) != len(entries):
        record_store_health(
            "pending_lifecycle_invalid", path=str(path), detail=str(len(entries) - len(kept))
        )
    return kept


def _write_file(path: Path, entries: List[Dict[str, Any]]) -> None:
    if entries:
        safe_json_dump(
            {"schemaVersion": SCHEMA_VERSION, "pending": entries}, path, ensure_ascii=True
        )
    elif path.exists():
        os.remove(path)


def read_entries(path: Path = PENDING_PATH) -> List[Dict[str, Any]]:
    """Pending records, oldest first: the file's, then any the lock refused."""
    entries = _read_file(path)
    epoch = _epoch()
    known = {_entry_key(entry) for entry in entries}
    for entry_epoch, entry in _UNSAVED:
        if entry_epoch == epoch and _entry_key(entry) not in known:
            entries.append(dict(entry))
            known.add(_entry_key(entry))
    return entries


def has_pending(npc_file: Any, path: Path = PENDING_PATH) -> bool:
    key = companion_key(npc_file)
    return any(companion_key(entry["npcFile"]) == key for entry in read_entries(path))


def add(entry: Mapping[str, Any], path: Path = PENDING_PATH) -> bool:
    """Append one record once; True when it is on disk.

    Records this timeline kept in memory, because the file lock refused them,
    are older than ``entry``: they are written first, oldest first, so a newer
    record never reaches the file ahead of an older one."""
    try:
        record = json.loads(json.dumps(dict(entry), ensure_ascii=True))
    except (TypeError, ValueError, RecursionError):
        record = None
    if not valid_entry(record):
        record_store_health("pending_lifecycle_invalid", path=str(path), detail="add")
        return False
    lock = memory_wait_budget.lock_key(path, LOCK_SUFFIX)
    try:
        with path_transaction_lock(
            path, suffix=LOCK_SUFFIX, timeout_seconds=memory_wait_budget.lock_wait(LOCK_SECONDS, lock)
        ) as held:
            if held is not None:
                epoch = _epoch()
                entries = _read_file(path)
                known = {_entry_key(item) for item in entries}
                earlier = [item for item_epoch, item in _UNSAVED if item_epoch == epoch]
                changed = False
                for item in earlier + [record]:
                    if _entry_key(item) not in known:
                        entries.append(item)
                        known.add(_entry_key(item))
                        changed = True
                if changed:
                    _write_file(path, entries)
                _UNSAVED[:] = [item for item in _UNSAVED if item[0] != epoch]
                record_store_health(
                    "pending_lifecycle_recorded", path=str(path), detail=record["operation"]
                )
                return True
            memory_wait_budget.found_busy(lock)
    except Exception:
        pass
    _UNSAVED.append((_epoch(), record))
    record_store_health("pending_lifecycle_unsaved", path=str(path), detail=record["operation"])
    return False


def remove(entry: Mapping[str, Any], path: Path = PENDING_PATH) -> None:
    """Drop one landed record; a refused lock leaves it for an idempotent retry."""
    key = _entry_key(entry)
    _UNSAVED[:] = [item for item in _UNSAVED if _entry_key(item[1]) != key]
    lock = memory_wait_budget.lock_key(path, LOCK_SUFFIX)
    try:
        with path_transaction_lock(
            path, suffix=LOCK_SUFFIX, timeout_seconds=memory_wait_budget.lock_wait(LOCK_SECONDS, lock)
        ) as held:
            if held is None:
                memory_wait_budget.found_busy(lock)
                record_store_health("pending_lifecycle_lock_skipped", path=str(path), detail="remove")
                return
            entries = _read_file(path)
            kept = [item for item in entries if _entry_key(item) != key]
            if len(kept) != len(entries):
                _write_file(path, kept)
    except Exception:
        record_store_health("pending_lifecycle_write_failed", path=str(path), detail="remove")


def flush_unsaved(path: Path = PENDING_PATH) -> None:
    """Move records the lock refused into the file; other timelines' are dropped."""
    epoch = _epoch()
    waiting = [entry for entry_epoch, entry in _UNSAVED if entry_epoch == epoch]
    if len(waiting) != len(_UNSAVED):
        record_store_health(
            "pending_lifecycle_dropped", path=str(path), detail="epoch"
        )
    _UNSAVED.clear()
    for entry in waiting:
        add(entry, path)
