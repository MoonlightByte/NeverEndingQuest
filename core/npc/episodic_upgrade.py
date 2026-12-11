"""W5: seamless, resumable, one-time upgrade of an existing game to episodic memory.

When a running game first loads a build that has episodic memory, this detects that
the game has real history but no episodes yet and BACKFILLS each companion's memory
from the campaign's own prose (W4), behind a progress screen, resumable if interrupted,
and 100% backward compatible.

Design decisions:
- The resume marker is a SEPARATE file (`data/companion_memories/episodic_upgrade.json`),
  NOT a field inside the ledger doc. This deliberately AVOIDS the first-ever ledger
  schema migration (schemaVersion 1->2) whose failure would latch the store read-only
  and kill ALL capture. The marker is a brand-new file (no migration burden), added to
  the save manifest so it travels with save/restore, and skipped-if-absent so old saves
  still validate.
- Fail-open: a read-only store or any failure DISABLES the upgrade for the session and
  records a loud health event; the game always loads and plays. Backfill is idempotent
  (stable coordinates), so a partial/interrupted run simply resumes.
- Always on at the seam. A fresh game (no history) is marked complete
  immediately so detection never re-runs.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from core.npc.episode_backfill import (
    backfill_from_journal,
    backfill_from_summaries,
    build_companion_roster,
    build_location_name_map,
    load_character_dicts,
    load_module_area_dicts,
)
from core.npc.episode_store import (
    DEFAULT_LEDGER_PATH, EpisodeStore, _file_version, new_ledger_document, read_rolling_projection,
    rolling_receipt,
)
from core.npc.relationship_store import (
    DEFAULT_STATE_PATH,
    RelationshipStore,
    new_state_document,
    record_store_health,
)
from utils.encoding_utils import preserve_file_metadata, safe_json_load, safe_json_dump

_LOGGER = logging.getLogger(__name__)
_owed_projection_repairs = set()

MARKER_PATH = "data/companion_memories/episodic_upgrade.json"
# #2306: the Load repair and the first-run file creation wait at most this long.
_REPAIR_LOCK_SECONDS = 5.0
UPGRADE_VERSION = 1
JOURNAL_PATH = "journal.json"
SUMMARIES_DIR = os.path.join("modules", "campaign_summaries")
CONVERSATION_PATH = os.path.join(
    "modules", "conversation_history", "conversation_history.json"
)


# ---- marker ---------------------------------------------------------------

def read_marker(path: str = MARKER_PATH) -> Dict[str, Any]:
    doc = safe_json_load(path)
    return doc if isinstance(doc, dict) else {}


def _write_marker(doc: Mapping[str, Any], path: str = MARKER_PATH) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        safe_json_dump(dict(doc), path, ensure_ascii=True)
    except Exception as error:  # noqa: BLE001 - marker failure never breaks the game
        _LOGGER.warning("episodic upgrade marker write failed: %r", error)
        record_store_health(
            "episodic_upgrade_marker_write_failed",
            path=path,
            detail=type(error).__name__,
        )


def mark_journal_replaced(aside_name: str, path: str = MARKER_PATH) -> bool:
    """Note on an in-progress upgrade that journal.json was set aside (#653).

    The upgrade's cursor counts positions in the chronicle it was reading; a
    fresh chronicle reuses those positions, so the journal phase must not
    resume on it. Only the callers that start a new chronicle call this.
    Never raises: a failure leaves the cursor as it was and play goes on.
    """
    try:
        marker = read_marker(path)
        if not (is_valid_marker(marker) and marker.get("status") == "in_progress"):
            return False
        if marker.get("journalReplaced"):
            return True
        marker["journalReplaced"] = {
            "at": datetime.now(timezone.utc).isoformat(),
            "previousNextIndex": marker.get("journalNextIndex"),
            "asideFile": str(aside_name),
        }
        _write_marker(marker, path)
    except Exception as error:  # noqa: BLE001 - marker failure never breaks the game
        _LOGGER.warning(
            "episodic upgrade marker could not note the replaced journal: %r", error
        )
        return False
    return True


def _keep_journal_replaced(marker: Dict[str, Any], path: str) -> None:
    """Carry a journalReplaced written on disk since this run read the marker."""
    if marker.get("journalReplaced"):
        return
    try:
        on_disk = read_marker(path)
    except Exception:  # noqa: BLE001 - an unreadable marker is rewritten below
        return
    replaced = on_disk.get("journalReplaced")
    # Only a key written for this run's own upgrade version counts: a later
    # UPGRADE_VERSION starts afresh and must not inherit an older marker's note.
    if isinstance(replaced, dict) and on_disk.get("version") == marker.get("version"):
        marker["journalReplaced"] = replaced


def _write_run_marker(marker: Dict[str, Any], path: str) -> None:
    _keep_journal_replaced(marker, path)
    _write_marker(marker, path)


def is_complete(marker: Mapping[str, Any]) -> bool:
    return (
        isinstance(marker, Mapping)
        and marker.get("status") == "complete"
        and marker.get("version") == UPGRADE_VERSION
    )


def is_valid_marker(marker: Mapping[str, Any]) -> bool:
    if is_complete(marker):
        return True
    return (
        isinstance(marker, Mapping)
        and marker.get("version") == UPGRADE_VERSION
        and marker.get("status") == "in_progress"
        and isinstance(marker.get("journalNextIndex"), int)
        and marker.get("journalNextIndex") >= 0
        and isinstance(marker.get("summariesDone"), bool)
        and (
            marker.get("summaryNextIndex") is None
            or (
                isinstance(marker.get("summaryNextIndex"), int)
                and marker.get("summaryNextIndex") >= 0
            )
        )
        and isinstance(marker.get("committed"), int)
        and marker.get("committed") >= 0
    )


# ---- detection ------------------------------------------------------------

def game_has_history(
    *, conversation_path: str = CONVERSATION_PATH, journal_path: str = JOURNAL_PATH,
    json_loader: Callable[[str], Any] = safe_json_load,
) -> bool:
    """Real play history exists if the conversation has >1 message or a non-empty
    journal exists. A brand-new game has neither."""
    convo = json_loader(conversation_path)
    if isinstance(convo, list) and len(convo) > 1:
        return True
    if isinstance(convo, dict) and len(convo.get("messages") or []) > 1:
        return True
    journal = json_loader(journal_path)
    if isinstance(journal, dict) and (journal.get("entries") or []):
        return True
    return False


def _load_summaries(summaries_dir: str, json_loader) -> List[Dict[str, Any]]:
    import glob
    out: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(summaries_dir, "*.json"))):
        if ".backup" in os.path.basename(path):
            continue
        data = json_loader(path)
        if isinstance(data, dict) and data.get("summary"):
            out.append(data)
    return out


def _ensure_empty_canonical_files() -> bool:
    """Create only absent canonical stores; the completion marker lands last.

    False when a busy lock (one 5 s budget, #2306) kept an absent store from
    being created: the caller then writes no marker and the check reruns."""
    from utils.path_transaction_lock import path_transaction_lock

    deadline = time.monotonic() + _REPAIR_LOCK_SECONDS
    for path, suffix, document in (
        (EpisodeStore().path, ".episode-ledger.lock", new_ledger_document()),
        (RelationshipStore().path, ".npc-agent.lock", new_state_document()),
    ):
        with path_transaction_lock(
            path, suffix=suffix, timeout_seconds=max(0.0, deadline - time.monotonic())
        ) as held:
            if held is None:
                if path.exists():
                    continue
                record_store_health("episode_upgrade_deferred", path=str(path))
                return False
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                safe_json_dump(document, str(path), ensure_ascii=True)
    return True


# ---- orchestration --------------------------------------------------------

def backfill_campaign(
    party_tracker_data: Mapping[str, Any],
    path_manager: Any,
    *,
    provider: Optional[str] = None,
    progress: Optional[Callable[[str, int, int, str], None]] = None,
    advisory_scope: Any = None,
    advisory_scopes: Optional[Sequence[Any]] = None,
    marker_path: str = MARKER_PATH,
    journal_path: str = JOURNAL_PATH,
    summaries_dir: str = SUMMARIES_DIR,
    episode_store: Optional[EpisodeStore] = None,
    rel_store: Optional[RelationshipStore] = None,
    json_loader: Callable[[str], Any] = safe_json_load,
    characters_dir: str = "characters",
) -> Dict[str, Any]:
    """Resumable, idempotent, fail-open campaign backfill. Returns a status dict.

    `progress(stage, done, total, message)`: stage in
    {'start','journal','summaries','complete','disabled'}.
    """
    def emit(stage, done, total, message=""):
        if progress:
            try:
                progress(stage, done, total, message)
            except Exception:
                pass

    store = episode_store or EpisodeStore()
    rel = rel_store or RelationshipStore()
    if store.read_only or getattr(rel, "read_only", False):
        record_store_health(
            "episodic_upgrade_disabled_read_only",
            detail="episode/relationship store read-only; upgrade skipped this session",
        )
        emit("disabled", 0, 0, "memory store unavailable; skipped")
        return {"status": "disabled", "committed": 0}

    roster = build_companion_roster(load_character_dicts(characters_dir))
    if not roster:
        marker = {"version": UPGRADE_VERSION, "status": "complete",
                  "journalNextIndex": 0, "summariesDone": True, "committed": 0}
        _write_marker(marker, marker_path)
        emit("complete", 0, 0, "no companions to remember")
        return {"status": "complete", "committed": 0}

    module = str(party_tracker_data.get("module") or "").replace(" ", "_")
    module_dir = getattr(path_manager, "module_dir", None) or os.path.join("modules", module)
    name_to_id_map = build_location_name_map(load_module_area_dicts(module_dir))

    members = party_tracker_data.get("partyMembers") or []
    first = members[0] if members else ""
    player_name = (
        str(first.get("name") or "").strip() if isinstance(first, dict)
        else str(first or "").strip()
    )

    marker = read_marker(marker_path)
    if marker.get("version") != UPGRADE_VERSION:
        marker = {"version": UPGRADE_VERSION, "status": "in_progress",
                  "journalNextIndex": 0, "summaryNextIndex": 0,
                  "summariesDone": False, "committed": 0}
    committed = int(marker.get("committed", 0))

    # The cursor exists before the first paid call. A failed marker write is loud but
    # never blocks play; stable episode coordinates keep any replay idempotent.
    _write_run_marker(marker, marker_path)

    emit("start", 0, 0, "recovering companion memories")

    # --- journal (the strong source) ---
    journal = json_loader(journal_path)
    journal = journal if isinstance(journal, dict) else {"entries": []}
    start_index = int(marker.get("journalNextIndex", 0))
    total_entries = len(journal.get("entries") or [])
    if marker.get("journalReplaced"):
        # The chronicle this cursor counted was set aside; its remaining entries
        # cannot be read, and the new one was recorded live as it was played.
        _LOGGER.warning(
            "the chronicle the companion-memory upgrade was reading was set aside; "
            "its remaining entries cannot be recovered; continuing with the "
            "campaign summaries"
        )
    elif start_index < total_entries:
        committed_before_journal = committed

        def checkpoint_journal(next_index: int, journal_committed: int) -> None:
            marker.update({
                "status": "in_progress",
                "journalNextIndex": next_index,
                "committed": committed_before_journal + journal_committed,
            })
            _write_run_marker(marker, marker_path)

        report = backfill_from_journal(
            journal, party_tracker_data,
            path_manager=path_manager, roster_names=roster,
            name_to_id_map=name_to_id_map, episode_store=store, rel_store=rel,
            player_name=player_name, provider=provider, json_loader=json_loader,
            # backfill_from_journal reports the ABSOLUTE entry index, so on a resumed
            # load the bar already shows cumulative progress (e.g. 41/277) -- do NOT
            # add start_index again.
            progress_cb=lambda done, total, elapsed=0: emit(
                "journal",
                done,
                total,
                "recovering memories (%d seconds on this entry)" % int(elapsed),
            ),
            start_index=start_index, advisory_scope=advisory_scope,
            advisory_scopes=advisory_scopes,
            last_failure=marker.get("lastFailure"),
            checkpoint_cb=checkpoint_journal,
        )
        committed += report["committed"]
        marker.update({"status": "in_progress", "journalNextIndex": report["next_index"],
                       "committed": committed})
        if report.get("failure"):
            marker["lastFailure"] = report["failure"]
        else:
            marker.pop("lastFailure", None)
        _write_run_marker(marker, marker_path)
        if report["next_index"] < total_entries:
            _LOGGER.warning(
                "companion memory repair halted at journal entry %d; will resume",
                report["next_index"],
            )
            emit(
                "error",
                report["next_index"],
                total_entries,
                "memory repair halted; will resume next time",
            )
            return {
                "status": "error",
                "committed": committed,
                "next_index": report["next_index"],
                "total": total_entries,
            }

    # --- campaign summaries (coarse module-level) ---
    if not marker.get("summariesDone"):
        summaries = _load_summaries(summaries_dir, json_loader)
        if summaries:
            summary_start_index = int(marker.get("summaryNextIndex", 0))
            committed_before_summaries = committed

            def checkpoint_summary(next_index: int, summary_committed: int) -> None:
                marker.update({
                    "status": "in_progress",
                    "summaryNextIndex": next_index,
                    "committed": committed_before_summaries + summary_committed,
                })
                marker.pop("summaryLastFailure", None)
                _write_run_marker(marker, marker_path)

            sreport = backfill_from_summaries(
                summaries, party_tracker_data,
                path_manager=path_manager, roster_names=roster,
                episode_store=store, rel_store=rel,
                player_name=player_name, provider=provider, json_loader=json_loader,
                progress_cb=lambda done, total, elapsed=0: emit(
                    "summaries",
                    done,
                    total,
                    "recovering the saga (%d seconds on this entry)" % int(elapsed),
                ),
                start_index=summary_start_index,
                last_failure=marker.get("summaryLastFailure"),
                checkpoint_cb=checkpoint_summary,
                advisory_scope=advisory_scope,
            )
            committed += sreport["committed"]
            marker.update({
                "status": "in_progress",
                "summaryNextIndex": sreport["next_index"],
                "committed": committed,
            })
            if sreport.get("failure"):
                marker["summaryLastFailure"] = sreport["failure"]
            else:
                marker.pop("summaryLastFailure", None)
            _write_run_marker(marker, marker_path)
            if sreport["next_index"] < len(summaries):
                _LOGGER.warning(
                    "companion memory repair halted at campaign summary %d; will resume",
                    sreport["next_index"],
                )
                emit(
                    "error",
                    sreport["next_index"],
                    len(summaries),
                    "memory repair halted; will resume next time",
                )
                return {
                    "status": "error",
                    "committed": committed,
                    "next_index": sreport["next_index"],
                    "total": len(summaries),
                }
        marker["summariesDone"] = True
        marker["committed"] = committed
        marker.pop("summaryLastFailure", None)

    marker["status"] = "complete"
    marker.pop("lastFailure", None)
    _write_run_marker(marker, marker_path)
    emit("complete", total_entries, total_entries, "companions remember the journey")
    return {"status": "complete", "committed": committed}


def check_and_run_episode_upgrade(
    party_tracker_data: Optional[Mapping[str, Any]] = None,
    path_manager: Any = None,
    *,
    provider: Optional[str] = None,
    progress: Optional[Callable[[str, int, int, str], None]] = None,
    advisory_scope: Any = None,
    advisory_scopes: Optional[Sequence[Any]] = None,
    marker_path: str = MARKER_PATH,
) -> Dict[str, Any]:
    """First-run detector + orchestrator, called ONCE at the startup seam beside the
    legacy check_and_initialize_on_startup. Always on. Fail-open."""
    try:
        marker = read_marker(marker_path)
        if is_complete(marker):
            return {"status": "already_complete"}

        if not game_has_history():
            # Fresh game -> mark complete so detection never re-runs; memory accrues
            # forward from live capture.
            if not _ensure_empty_canonical_files():
                return {"status": "deferred"}
            _write_marker(
                {"version": UPGRADE_VERSION, "status": "complete",
                 "journalNextIndex": 0, "summariesDone": True, "committed": 0},
                marker_path,
            )
            return {"status": "fresh_game"}

        if party_tracker_data is None:
            party_tracker_data = safe_json_load("party_tracker.json") or {}
        if path_manager is None:
            from utils.module_path_manager import ModulePathManager
            module = str(party_tracker_data.get("module") or "").replace(" ", "_")
            path_manager = ModulePathManager(module) if module else ModulePathManager()

        return backfill_campaign(
            party_tracker_data, path_manager,
            provider=provider, progress=progress, advisory_scope=advisory_scope,
            advisory_scopes=advisory_scopes, marker_path=marker_path,
        )
    except Exception as error:  # noqa: BLE001 - upgrade never blocks startup
        _LOGGER.debug("episodic upgrade failed (non-fatal): %r", error)
        return {"status": "error"}


def _projection_repair_failed(ledger):
    _owed_projection_repairs.add(ledger)
    record_store_health("episode_projection_repair_failed", path=str(DEFAULT_STATE_PATH))
    return {"status": "error"}


def retry_owed_episode_projection():
    """Retry the current timeline's rolling projection at a persistence seam."""
    if _owed_projection_repairs and DEFAULT_LEDGER_PATH.absolute() in _owed_projection_repairs:
        _reconcile_episode_pov()


def _repair_rolling_projections(episodes, rel, personal):
    from core.npc.episode_capture import project_rolling_episode
    from core.npc.pov_overlay import missing_pov_rows

    snapshot = rel.snapshot()
    missing = {}
    for npc_id, rows in missing_pov_rows(episodes, snapshot["episodes"]).items():
        for row in rows:
            missing.setdefault(row["episodeId"], {})[npc_id] = [row]

    identities = snapshot["identities"]
    players = [key for key, row in identities.items() if row["kind"] == "player"]
    repairs = []
    legacy_episode = None
    legacy_rows = {}
    for episode in episodes:
        receipt = rolling_receipt(episode)
        rows = missing.get(episode["episodeId"], {})
        if not receipt:
            if rows:
                legacy_episode = legacy_episode or episode
                for npc_id, entries in rows.items():
                    legacy_rows.setdefault(npc_id, []).extend(entries)
            continue
        actors = [*receipt.get("witnesses", ()), receipt.get("player")]
        if rows or any(actor and actor["id"] not in identities for actor in actors):
            repairs.append((episode, receipt, rows))
    if legacy_rows:
        # Legacy rows have no actor receipt. Keep their batched POV update.
        repairs.insert(0, (legacy_episode, {}, legacy_rows))

    if not repairs:
        return {"status": "already_complete"}

    # Like live publication, prepare the entire new sidecar before exposing it.
    workspace = personal.parent.parent / ".runtime_locks"
    workspace.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workspace, prefix="episode-repair-") as directory:
        target = Path(directory) / personal.name
        if personal.exists():
            shutil.copyfile(personal, target)
        staged = RelationshipStore(target, schema_path=rel.schema_path, retry_writes=False, private=True)
        for episode, receipt, rows in repairs:
            if not project_rolling_episode(
                staged, episode, receipt, rows=rows,
                legacy_player=players[0] if len(players) == 1 else None,
            ):
                return {"status": "error"}
        if personal.exists():
            preserve_file_metadata(personal, target)
        os.replace(target, personal)
    return {"status": "reconciled", "personal_rows": sum(map(len, missing.values()))}


def _reconcile_episode_pov(episodes=None, version=None, rel=None):
    """Repair a rolling split with one zero-wait attempt at each store lock."""
    ledger = DEFAULT_LEDGER_PATH.absolute()
    personal = DEFAULT_STATE_PATH.absolute()
    try:
        if episodes is None and ledger not in _owed_projection_repairs:
            version = _file_version(ledger)
            episodes = read_rolling_projection(ledger)
            if episodes is None:
                return _projection_repair_failed(ledger)
        if not episodes and ledger not in _owed_projection_repairs:
            return {"status": "already_complete"}

        from utils.path_transaction_lock import path_transaction_lock

        with ExitStack() as locks:
            for path, suffix in ((ledger, ".episode-ledger.lock"), (personal, ".npc-agent.lock")):
                if not locks.enter_context(path_transaction_lock(path, suffix=suffix, timeout_seconds=0)):
                    return _projection_repair_failed(ledger)
            if episodes is None or version != _file_version(ledger):
                episodes = read_rolling_projection(ledger)
                if episodes is None:
                    return _projection_repair_failed(ledger)

            result = {"status": "already_complete"}
            if episodes:
                rel = rel or RelationshipStore(personal, retry_writes=False)
                if rel.read_only:
                    return _projection_repair_failed(ledger)
                result = _repair_rolling_projections(episodes, rel, personal)
                if result["status"] == "error":
                    return _projection_repair_failed(ledger)

            _owed_projection_repairs.discard(ledger)
            return result
    except (OSError, TypeError, ValueError, KeyError):
        return _projection_repair_failed(ledger)


def run_registered_episode_upgrade(
    *,
    provider: Optional[str] = None,
    progress: Optional[Callable[[str, int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Run the one-time build under the existing detached lifecycle registry."""
    marker = read_marker()
    if is_complete(marker):
        return _reconcile_episode_pov()
    if not game_has_history():
        return check_and_run_episode_upgrade(provider=provider, progress=progress)

    from utils.capture.live_provider_call import (
        LiveTurnScope,
        clear_welcome_scope,
        drain_live_saves,
        open_advisory_scopes,
        register_welcome_scope,
    )

    from core.npc.episode_backfill import backfill_worker_count

    scope = LiveTurnScope(purpose="maintenance")
    register_welcome_scope(scope)
    # One registered child per extraction worker (#415): the journal pass runs
    # T113 concurrently, each call on its own scope, and commits in order.
    children = open_advisory_scopes(
        scope,
        "episodic-upgrade",
        backfill_worker_count(),
        completion_required=True,
    )
    if not children:
        clear_welcome_scope(scope)
        raise RuntimeError("could not register episodic upgrade provider scope")
    child = children[0]
    try:
        return check_and_run_episode_upgrade(
            provider=provider,
            progress=progress,
            advisory_scope=child,
            advisory_scopes=children,
        )
    finally:
        for registered in children:
            registered.finish()
        scope.seal_advisory_scopes()
        # Release the detached registry before draining a queued Load: its
        # selected timeline may itself need one new maintenance scope.
        clear_welcome_scope(scope)
        drain_live_saves(scope, seal=True)
        scope.phase = "QUIESCENT"
        scope.quiescent.set()


def repair_or_resume_canonical_memory(
    *,
    provider: Optional[str] = None,
    progress: Optional[Callable[[str, int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Validate the restored timeline, then rebuild only missing/invalid state."""
    from utils.path_transaction_lock import path_transaction_lock

    version = _file_version(DEFAULT_LEDGER_PATH)
    rolling_rows = []
    episode_store = EpisodeStore(rolling_rows=rolling_rows)
    relationship_store = RelationshipStore(retry_writes=False)
    marker = read_marker()
    episode_valid = episode_store.path.exists() and not episode_store.read_only
    relationship_valid = (
        relationship_store.path.exists() and not relationship_store.read_only
    )
    marker_valid = os.path.isfile(MARKER_PATH) and is_valid_marker(marker)
    if episode_valid and not relationship_store.read_only:
        # A first capture can leave a valid ledger before the personal file
        # exists. Episode projection is deterministic, unlike legacy backfill.
        repaired = _reconcile_episode_pov(rolling_rows, version, relationship_store)
        if repaired["status"] != "already_complete":
            return repaired
        if relationship_valid and marker_valid and is_complete(marker):
            return repaired

    removals = [
        (path, suffix)
        for path, suffix, valid in (
            (episode_store.path, ".episode-ledger.lock", episode_valid),
            (relationship_store.path, ".npc-agent.lock", relationship_valid),
        )
        if not valid
    ]
    if not marker_valid or not (episode_valid and relationship_valid):
        removals.append((Path(MARKER_PATH), ".upgrade.lock"))
    # #2306: every lock this repair needs is held together, inside one 5 s
    # budget, before any file is removed. A busy lock defers the whole repair:
    # no file changes and no T113 build; the next Load checks again.
    deadline = time.monotonic() + _REPAIR_LOCK_SECONDS
    with ExitStack() as locks:
        for path, suffix in removals:
            held = locks.enter_context(path_transaction_lock(
                path, suffix=suffix, timeout_seconds=max(0.0, deadline - time.monotonic())
            ))
            if held is None:
                record_store_health("episode_repair_deferred", path=str(path))
                return {"status": "deferred"}
        for path, _suffix in removals:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass

    return run_registered_episode_upgrade(provider=provider, progress=progress)


def default_progress(stage: str, done: int, total: int, message: str = "") -> None:
    """Terminal + web progress. Emits a DISTINCT event name (NOT compression_*, which
    the live compaction widget owns) so a cloned front-end bar can render it; also
    prints a terminal line for headless/terminal play."""
    try:
        from core.managers.status_manager import status_manager
        # Disabled/error also close the overlay via the complete event.
        event = {
            "start": "episodic_upgrade_start",
            "complete": "episodic_upgrade_complete",
            "disabled": "episodic_upgrade_complete",
            "error": "episodic_upgrade_complete",
        }.get(stage, "episodic_upgrade_progress")
        status_manager.emit_compression_event(
            event, {"completed": done, "total": total, "message": message, "stage": stage}
        )
    except Exception:
        pass
    if stage in ("start", "complete", "disabled", "error") or (total and done % 25 == 0):
        pct = (" %d/%d" % (done, total)) if total else ""
        print("[MEMORY] %s%s %s" % (stage, pct, message))
