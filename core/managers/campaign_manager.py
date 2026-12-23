# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Campaign Manager
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

# ============================================================================
# CAMPAIGN_MANAGER.PY - LOCATION-BASED HUB-AND-SPOKE CAMPAIGN ORCHESTRATION
# ============================================================================
# 
# ARCHITECTURE ROLE: Campaign Layer - Location-Based Module Continuity
# 
# This module implements a revolutionary location-based hub-and-spoke campaign
# system where module boundaries are geographic rather than narrative. Players
# seamlessly transition between modules based on location, with automatic
# context preservation and summary generation.
# 
# CORE DESIGN PHILOSOPHY - LOCATION-BASED MODULES:
# - Each geographic area network = one module (Shadowmere_Valley, Crystal_Peaks, etc.)
# - Module context automatically loads based on current location ID
# - Cross-module travel triggers automatic summarization of previous module
# - Multiple visits to same module accumulate summaries for rich context
# - No player prompts needed - transitions are organic and AI-driven
# 
# HUB-AND-SPOKE MODEL:
# - Central hub locations (Thornwick Village) accessible from multiple modules
# - Players can return to any visited module through natural travel
# - Each module retains its state and continues to evolve with new visits
# - Adventure summaries accumulate, creating living world history
# 
# KEY RESPONSIBILITIES:
# - Detect cross-module transitions via location IDs
# - Auto-generate module summaries when leaving module areas
# - Accumulate and inject relevant module summaries as conversation context
# - Maintain module visit history and state continuity
# - Support unlimited module revisiting with full context preservation
# 
# LOCATION-TO-MODULE MAPPING EXAMPLE:
# - TV001, TV002, TV003 → Thornwick_Village module (hub)
# - SM001, SM002, SM003 → Shadowmere_Valley module  
# - CP001, CP002, CP003 → Crystal_Peaks module
# - Module detection via location ID prefixes or area mappings
# 
# SUMMARY ACCUMULATION STRATEGY:
# Visit 1: Shadowmere_Valley → [Chronicle of the Cursed Marshlands]
# Visit 2: Crystal_Peaks → [Tale of the Frozen Spires] 
# Visit 3: Return to Shadowmere_Valley → [Previous chronicles + new events]
# Visit 4: Back to Crystal_Peaks → [All accumulated chronicles + latest adventure]
# 
# ARCHITECTURAL INTEGRATION:
# - Enhanced transitionLocation detection for cross-module movement
# - Automatic conversation context injection with accumulated summaries
# - Seamless integration with existing ModulePathManager architecture
# - Maintains backward compatibility with single-module adventures
# 
# This system creates a living, interconnected world where every adventure
# builds upon previous experiences while maintaining the modular architecture.
# ============================================================================

import copy
from core.ai import history_markers as hm
import hashlib
import json
import os
import re
import contextvars
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Any, Optional, Tuple
from uuid import uuid4
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import ExitStack, contextmanager
from core.ai import api_client
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from utils.capture.live_provider_call import LiveProviderSuperseded
from core.combat.invocation import InvocationSupersededError
register_callsite("T038", "core/managers/campaign_manager.py", 3192)
register_callsite("T039", "core/managers/campaign_manager.py", 3245)
import config
from utils.encoding_utils import safe_json_load, safe_json_dump, sanitize_dict, sanitize_text
from utils.file_operations import safe_write_json
from utils.transient_filesystem import ReadOnlySaveStop, raise_if_save_stopped
from utils.module_path_manager import ModulePathManager
from utils.module_refresh_lock import module_refresh_lock
from utils.path_transaction_lock import path_transaction_lock
from utils.commit_state import recover_incomplete_refresh_commit
from utils.enhanced_logger import debug, info, warning, error, game_event, set_script_name
from utils import return_points

# Set script name for logging
set_script_name(__name__)


def _update_npc_module_lifecycle_best_effort(party_tracker, source_turn_id):
    """Advance private active-NPC context after a committed party transition.

    Best-effort: a failure never blocks the module transition.
    Records the transition in the NPC voice relationship sidecar so departed /
    rejoined companions and per-module lifecycle stay consistent for T105.
    """
    try:
        from core.npc.relationship_store import RelationshipStore, game_day_ordinal

        if not isinstance(party_tracker, dict):
            return
        world = party_tracker.get("worldConditions", {})
        world = world if isinstance(world, dict) else {}
        RelationshipStore().mark_module_transition(
            module=str(party_tracker.get("module") or ""),
            location_id=str(world.get("currentLocationId") or ""),
            source_turn_id=str(source_turn_id or "")[:120],
            game_day=game_day_ordinal(world),
        )
    except Exception as exc:
        warning(
            "NPC module lifecycle update failed open: %s" % type(exc).__name__,
            category="module_loading",
        )


def _is_valid_campaign_export_data(exported_data: Any) -> bool:
    """Check the structural contract consumed by campaign-state importers."""
    if not isinstance(exported_data, dict):
        return False

    required_types = {
        "relationships": dict,
        "artifacts": dict,
        "hubs": dict,
        "worldState": dict,
        "unlockedModules": list,
    }
    if set(exported_data) != set(required_types):
        return False
    for field, expected_type in required_types.items():
        if field not in exported_data or not isinstance(
            exported_data[field], expected_type
        ):
            return False

    if not all(
        isinstance(key, str) and key.strip()
        for field in ("relationships", "artifacts", "hubs", "worldState")
        for key in exported_data[field]
    ):
        return False

    return all(
        isinstance(module_name, str) and module_name.strip()
        for module_name in exported_data["unlockedModules"]
    )


def _party_member_names(party_tracker_data: Dict[str, Any], module_name: str) -> List[str]:
    """The party's player characters by tracker id and by sheet name (#625)."""
    path_manager = ModulePathManager(module_name)
    names: List[str] = []
    for member in party_tracker_data.get("partyMembers") or []:
        if not isinstance(member, str) or not member.strip():
            continue
        names.append(member.strip())
        sheet = safe_json_load(path_manager.get_character_path(member))
        if isinstance(sheet, dict) and isinstance(sheet.get("name"), str) and sheet["name"].strip():
            names.append(sheet["name"].strip())
    return list(dict.fromkeys(names))


def _same_character_name(a: str, b: str) -> bool:
    """Exact name equality, case ignored and "_" read as a space (as #855's matcher)."""
    def norm(name):
        return " ".join(str(name).lower().replace("_", " ").split())
    return norm(a) == norm(b)


def _relationships_dealt_with(
    relationships: Dict[str, Any], party_names: List[str] = ()
) -> Tuple[Dict[str, Any], List[str]]:
    """Keep the NPCs T039 marks the party as having dealt with (#625).

    T039 labels each NPC it names with ``contact``: "dealt_with", "seen" or
    "heard_of". Only a dealt-with NPC is a relationship; the label is the
    model's own typed output, so no status text is read here. A party
    member is never a relationship: its key is matched exactly against the
    party's typed names.
    """
    kept: Dict[str, Any] = {}
    dropped: List[str] = []
    for name, value in relationships.items():
        if any(_same_character_name(name, member) for member in party_names):
            dropped.append(name)
        elif isinstance(value, dict) and value.get("contact") == "dealt_with":
            kept[name] = value
        else:
            dropped.append(name)
    return kept, dropped


def format_campaign_hubs(hubs: Dict[str, Any]) -> str:
    """Render the complete recorded hub facts for both DM-context readers (#328)."""
    if not hubs:
        return ""
    return (
        "Recorded hub information follows. Use only recorded facts. Missing or null "
        "fields do not establish a type, service or owner. An explicit empty services "
        "list records no services. Do not infer party ownership from hub membership.\n"
        + json.dumps(hubs, ensure_ascii=False)
    )


_MODULE_COMPLETION_FLIGHTS = {}
_MODULE_COMPLETION_FLIGHTS_GUARD = threading.Lock()
_CAMPAIGN_COMPLETION_TRANSACTION_VERSION = 1
_LIFECYCLE_EPOCH_UNSET = object()
_SUMMARY_PLOT_UNSET = object()


class _ModuleCompletionCheckpointError(OSError):
    """A local durability failure that must not become an AI fallback."""


class _ModuleCompletionOwnerActive(Exception):
    """Internal follow/retry signal; its caller must release locks before waiting."""


def _completion_process_namespace() -> Optional[str]:
    """Identify the native PID namespace; inability to read it is not death."""
    try:
        if os.name == "nt":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                identity, _ = winreg.QueryValueEx(key, "MachineGuid")
            if isinstance(identity, str) and identity.strip():
                return "windows:" + identity.strip()
            return None
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        namespace = os.readlink("/proc/self/ns/pid")
        return "linux:%s:%s" % (boot, namespace) if boot and namespace else None
    except (OSError, ValueError):
        return None


def _completion_process_observation(pid: int) -> Optional[Dict[str, Any]]:
    """Read creation identity and liveness without a PID-only takeover guess."""
    if type(pid) is not int or pid <= 0 or pid > 0xFFFFFFFF:
        return None
    namespace = _completion_process_namespace()
    if namespace is None:
        return None
    observed = {"backend": namespace, "pid": pid, "created": None, "alive": False}
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (
                ctypes.POINTER(wintypes.FILETIME),
            ) * 4
            kernel.GetProcessTimes.restype = wintypes.BOOL
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle.restype = wintypes.BOOL
            # QUERY_LIMITED_INFORMATION | SYNCHRONIZE. One handle pins the
            # process identity across both observations, even if its PID recycles.
            handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
            if not handle:
                return observed if ctypes.get_last_error() == 87 else None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                    return None
                state = kernel.WaitForSingleObject(handle, 0)
                if state not in (0, 258):
                    return None
                observed["created"] = str(
                    (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                )
                observed["alive"] = state == 258
            finally:
                kernel.CloseHandle(handle)
        else:
            # Open the process directory once so stat and namespace reads cannot
            # silently address a replacement PID between separate path opens.
            process_dir = os.open("/proc/%d" % pid, os.O_RDONLY | os.O_DIRECTORY)
            try:
                stat_fd = os.open("stat", os.O_RDONLY, dir_fd=process_dir)
                with os.fdopen(stat_fd, "r") as stream:
                    record = stream.read()
                fields = record[record.rindex(")") + 2:].split()
                created = int(fields[19])  # /proc/<pid>/stat field 22.
                if created <= 0:
                    return None
                observed["created"] = str(created)
                observed["alive"] = fields[0] not in {"Z", "X", "x"}
                if observed["alive"] and os.readlink(
                    "ns/pid", dir_fd=process_dir
                ) != namespace.split(":", 2)[2]:
                    return None
            finally:
                os.close(process_dir)
        return observed
    except FileNotFoundError:
        # A lost /proc mount is not evidence that the producer has exited.
        if _completion_process_namespace() != namespace:
            return None
        observed["alive"] = False
        return observed
    except (OSError, ValueError, IndexError):
        return None


def _completion_producer_state(producer: Dict[str, Any]) -> str:
    """Unknown owners must be followed, never reclaimed as supposedly dead."""
    if not isinstance(producer, dict):
        return "unknown"
    created = producer.get("created")
    if (not isinstance(created, str) or not created or created[0] not in "123456789"
            or any(character not in "0123456789" for character in created)):
        return "unknown"
    namespace = _completion_process_namespace()
    if namespace is None or producer.get("backend") != namespace:
        return "unknown"
    observed = _completion_process_observation(producer.get("pid"))
    if observed is None or observed["backend"] != namespace:
        return "unknown"
    if not observed["alive"] or observed["created"] != created:
        return "dead"
    return "live"


def _completion_work_ownership(work: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Absent is legacy; null producer is relinquished, never malformed-live."""
    if "ownership" not in work:
        return None
    ownership = work["ownership"]
    if (not isinstance(ownership, dict) or type(ownership.get("version")) is not int
            or ownership["version"] != 1 or "epoch" not in ownership
            or "producer" not in ownership):
        raise OSError("Invalid completion ownership record")
    epoch = ownership["epoch"]
    if epoch is not None and (not isinstance(epoch, str) or not epoch):
        raise OSError("Invalid completion ownership epoch")
    producer = ownership["producer"]
    if producer is not None:
        if (not isinstance(producer, dict)
                or any(not isinstance(producer.get(key), str) or not producer[key]
                       for key in ("attempt_id", "backend", "created"))
                or type(producer.get("pid")) is not int or producer["pid"] <= 0
                or producer["created"][0] not in "123456789"
                or any(c not in "0123456789" for c in producer["created"])):
            raise OSError("Invalid completion producer identity")
    return ownership


def _completion_owner_state(producer: Dict[str, Any]) -> str:
    """Use attempt liveness only inside the verified current native process."""
    state = _completion_producer_state(producer)
    if state != "live" or producer.get("pid") != os.getpid():
        return state
    attempt_id = producer.get("attempt_id")
    if not isinstance(attempt_id, str) or not attempt_id:
        return "unknown"
    # Registration precedes work publication; removal follows the producer's
    # finally (including child reap). Another process's registry is unknowable.
    with _MODULE_COMPLETION_FLIGHTS_GUARD:
        return "live" if any(
            flight["attempt_id"] == attempt_id
            for flight in _MODULE_COMPLETION_FLIGHTS.values()
        ) else "dead"


def _completion_work_matches(work: Any, expected: Dict[str, Any]) -> bool:
    """Compare logical work AND exact attempt; status/checkpoints may advance."""
    if not isinstance(work, dict):
        return False
    return (
        all(work.get(key) == expected.get(key) for key in (
            "version", "transaction_id", "module_name", "completion_id",
        ))
        and work.get("operation", "completion") == expected.get("operation", "completion")
        and _completion_work_ownership(work) == _completion_work_ownership(expected)
    )


def _relinquish_completion_attempt(campaign_file, paths, module_name, operation,
                                  expected_epoch, attempt_id):
    """Release only the stopped producer's exact current work, if retained."""
    with _campaign_transaction_lock(campaign_file):
        work = _load_json_dict(paths["work"])
        if work is None:
            if os.path.exists(paths["work"]):
                raise OSError("Unreadable completion work during relinquishment")
            return
        ownership = _completion_work_ownership(work)
        producer = ownership.get("producer") if ownership else None
        if (work.get("module_name") != module_name
                or work.get("operation", "completion") != operation
                or not producer or producer.get("attempt_id") != attempt_id
                or ownership["epoch"] != expected_epoch
                or _load_campaign_lifecycle_epoch(campaign_file) != expected_epoch):
            return
        authority = {**work, "work_path": paths["work"], "campaign_path": campaign_file}
        current = _read_completion_work_for_pending(authority, copy.deepcopy(work))
        if current is not None:
            current["ownership"]["producer"] = None
            _durable_write_json(paths["work"], current)


def _await_completion_flight(completion, campaign_file, expected_epoch):
    """Join existing work without blocking cancellation or holding state locks."""
    from utils.capture.live_provider_call import (
        _check_live_authority, _interruptible_wait,
        get_live_provider_scope,
    )

    scope = get_live_provider_scope()

    def current():
        return _load_campaign_lifecycle_epoch(campaign_file) == expected_epoch

    while True:
        try:
            _check_live_authority(scope, current)
        except OSError:
            # An unreadable epoch is not permission to return a ready result.
            pass
        else:
            if completion.done():
                return completion.result()
        _interruptible_wait(
            0.25, scope, "Finishing the campaign record...",
            authority_check=current,
        )


@contextmanager
def _completion_execution_authority():
    """Borrow the caller/control scope or own one complete unowned operation."""
    from utils.capture.live_provider_call import (
        get_live_provider_scope, open_live_turn_scope,
        finish_live_turn_scope, abort_live_turn_scope,
    )

    scope = get_live_provider_scope()
    owns_scope = scope is None
    if owns_scope:
        scope = open_live_turn_scope()
    engine_fault = False
    try:
        if scope.is_superseded():
            raise LiveProviderSuperseded("Completion entry was superseded")
        yield scope
    except LiveProviderSuperseded:
        raise
    except BaseException:
        engine_fault = True
        raise
    finally:
        if owns_scope:
            if engine_fault:
                abort_live_turn_scope(scope=scope)
            else:
                finish_live_turn_scope(scope)
            scope.quiescent.wait()


def _reset_module_completion_flights_after_fork() -> None:
    """Discard Futures/locks that cannot be completed in a forked child."""
    global _MODULE_COMPLETION_FLIGHTS, _MODULE_COMPLETION_FLIGHTS_GUARD
    _MODULE_COMPLETION_FLIGHTS = {}
    _MODULE_COMPLETION_FLIGHTS_GUARD = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_module_completion_flights_after_fork)


def _normalize_module_name(module_name: str) -> str:
    """Validate one module identity before interpolating it into a path."""
    if not isinstance(module_name, str) or not module_name.strip():
        raise ValueError("module_name must be a non-empty string")
    normalized = module_name.strip()
    if (
        normalized in {".", ".."}
        or "\0" in normalized
        or "/" in normalized
        or "\\" in normalized
        or ":" in normalized
    ):
        raise ValueError("module_name may not contain path separators")
    return normalized


def _campaign_completion_metadata_dir(campaign_file: str) -> str:
    canonical_campaign = os.path.abspath(os.path.normpath(campaign_file))
    return os.path.join(
        os.path.dirname(canonical_campaign),
        f".{os.path.basename(canonical_campaign)}.completion",
    )


def _campaign_lifecycle_epoch_path(campaign_file: str) -> str:
    canonical = os.path.abspath(os.path.normpath(campaign_file))
    return os.path.join(
        os.path.dirname(canonical),
        f".{os.path.basename(canonical)}.completion-epoch.json",
    )


def _load_campaign_lifecycle_epoch(campaign_file: str) -> Optional[str]:
    from utils.transient_filesystem import read_bytes_preserving_errors

    path = _campaign_lifecycle_epoch_path(campaign_file)
    try:
        # One observation, no lock/retry here: provider polling must be able to
        # distinguish absence from a sharing/read failure and reap on the latter.
        payload = json.loads(read_bytes_preserving_errors(path).decode("utf-8"))
    except FileNotFoundError:
        return None
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise OSError(f"Unreadable campaign lifecycle epoch {path}") from exc
    if not isinstance(payload, dict):
        raise OSError(f"Invalid campaign lifecycle epoch {path}")
    epoch = payload.get("epoch")
    if (
        payload.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
        or not isinstance(epoch, str)
        or not epoch
    ):
        raise OSError(f"Invalid campaign lifecycle epoch {path}")
    return epoch


def _bump_campaign_lifecycle_epoch(campaign_file: str) -> str:
    epoch = uuid4().hex
    _durable_write_json(
        _campaign_lifecycle_epoch_path(campaign_file),
        {
            "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
            "epoch": epoch,
            "updated_at": datetime.now().isoformat(),
        },
    )
    return epoch


class _CampaignCompletionActive(OSError):
    """A snapshot boundary must release its locks and settle completion work."""


def _assert_no_active_campaign_completion(campaign_file: str) -> None:
    metadata_dir = _campaign_completion_metadata_dir(campaign_file)
    pending = os.path.join(metadata_dir, "pending.json")
    if os.path.exists(pending):
        raise _CampaignCompletionActive("Campaign completion recovery is active; retry restore")
    if os.path.isdir(metadata_dir):
        active_work = [
            name
            for name in os.listdir(metadata_dir)
            if name.endswith(".work.json")
        ]
        if active_work:
            raise _CampaignCompletionActive("Campaign completion work is active; retry restore")
        intents_dir = os.path.join(metadata_dir, "intents")
        if os.path.isdir(intents_dir) and any(
            name.endswith(".json") for name in os.listdir(intents_dir)
        ):
            raise _CampaignCompletionActive(
                "Campaign transition completion is queued; retry restore"
            )


def _campaign_transaction_lock(campaign_file: str, *, wait_callback=None):
    """Serialize campaign read/merge/write transactions across workers."""
    # Keep the lifecycle lock outside the metadata directory. Restore/reset
    # intentionally replace that directory and must not invalidate a lock
    # another worker is currently holding.
    lock_target = os.path.abspath(os.path.normpath(campaign_file))
    return path_transaction_lock(
        lock_target,
        suffix=".completion.transaction.lock",
        wait_callback=wait_callback,
    )


# S8 class 4: (key, scope, show) of the step this thread is in
# (visible_waits). Inside it, a take of the transition fence that would wait
# without a bound and without its own reporter waits through
# _visible_transition_lock.
_VISIBLE_WAIT = contextvars.ContextVar("nql_visible_wait", default=None)


@contextmanager
def visible_waits(key, scope=None, show=None):
    """S8 class 4: within this block, this thread's unbounded takes of the
    transition fence wait in visible, interruptible tries with ``key``'s
    line (TRANSITION_WAIT_LABELS); ``scope`` is the turn scope whose
    supersession interrupts them (default: the live scope), and ``show``
    where the line goes (default: the status line). A nested block wins
    inside it."""
    token = _VISIBLE_WAIT.set((key, scope, show))
    try:
        yield
    finally:
        _VISIBLE_WAIT.reset(token)


@contextmanager
def default_visible_waits(key, scope=None, show=None):
    """S8 class 4: visible_waits(key) for a step that may also run inside
    another one; there the outer step's line and scope stay."""
    if _VISIBLE_WAIT.get() is not None:
        yield
        return
    with visible_waits(key, scope, show):
        yield


def visible_wait_lock(party_tracker_file: str = "party_tracker.json"):
    """The visible lock of the current visible_waits step, or None outside one."""
    step = _VISIBLE_WAIT.get()
    if step is None:
        return None
    return _visible_transition_lock(step[0], party_tracker_file, scope=step[1], show=step[2])


def _party_module_transition_lock(
    party_tracker_file: str = "party_tracker.json", *, wait_callback=None, timeout_seconds=None
):
    """Serialize fresh-check + party module publication across workers."""
    if wait_callback is None and timeout_seconds is None:
        visible = visible_wait_lock(party_tracker_file)
        if visible is not None:
            return visible
    return path_transaction_lock(
        party_tracker_file,
        suffix=".module-transition.lock",
        wait_callback=wait_callback,
        timeout_seconds=timeout_seconds,
    )


class TransitionFenceBusy(RuntimeError):
    """S8 R7: a turn step's take of the transition fence stayed busy past its
    bound before the turn's provider call; the turn ends with nothing saved."""


@contextmanager
def _bounded_transition_lock(party_tracker_file: str = "party_tracker.json"):
    """S8 R7/R8: the transition fence for a step that must not wait on a
    holder past the bound (combat_transaction.fence_wait_seconds: 5 s, or one
    try after a give-up on this thread). Yields None when the fence stayed
    busy, and notes it; the step then runs none of its body, and its caller
    skips it, defers it or ends the turn. A re-entry on a thread that already
    holds the fence never waits, as before."""
    from core.managers.combat_transaction import fence_wait_seconds, note_fence_busy

    with _party_module_transition_lock(
        party_tracker_file, timeout_seconds=fence_wait_seconds(),
    ) as held:
        if held is None:
            note_fence_busy()
        yield held


# S8 class 4: a take that must finish waits in tries of this many seconds;
# between tries it shows its line and checks the interrupts.
VISIBLE_TRY_SECONDS = 5.0
# The one form of the line, and its labels by key. The labels are player
# text in the owner's approved words; a take whose key has no label waits
# without a line.
TRANSITION_WAIT_LINE = "Waiting for the game before %s (%d seconds)"
TRANSITION_WAIT_LABELS: Dict[str, str] = {
    "start": "starting your game",
    "last_fight": "finishing the last fight",
    "finished_adventure_start": "recording the finished adventure",
    "repair_save": "repairing your saved game",
    "announce": "announcing your new adventure",
    "story": "updating the story so far",
    "ask_dm": "asking the Dungeon Master",
    "travel": "saving your travel",
    "new_adventure": "moving your party to the new adventure",
    "finished_adventure": "recording the finished adventure",
    "summary": "saving the adventure summary",
    "what_happened": "recording what happened",
    "who_is_here": "checking who is here",
    "quests": "updating your quests",
    "fight_end": "finishing the fight",
    "roll_damage": "applying damage from your roll",
    "experience": "awarding experience",
    "puzzle": "noting the puzzle reward",
    "posted_return": "bringing back your posted companions",
    "party": "updating your party",
    "fight_build": "preparing the fight",
}


def _show_transition_wait(line):
    from core.managers.status_manager import status_manager

    status_manager.update_status(line, True)


@contextmanager
def _visible_transition_lock(key, party_tracker_file: str = "party_tracker.json", *,
                             scope=None, show=None):
    """S8 class 4: the transition fence for a take that must finish. It waits
    in tries of VISIBLE_TRY_SECONDS. After each busy try it shows the key's
    line (TRANSITION_WAIT_LABELS) and checks the interrupts the game already
    has: a superseded live scope (Quit, Load, a newer turn) or a save stop.
    An interrupt raises before the take, so the caller's body never runs;
    once held, the body runs to its end. Never yields None. A re-entry on a
    thread that already holds the fence never waits, as before. Inside a
    visible_waits step, the step's scope and show are the defaults."""
    import time
    from utils.capture.live_provider_call import _check_live_authority, get_live_provider_scope

    step = _VISIBLE_WAIT.get()
    if step is not None:
        scope = scope if scope is not None else step[1]
        show = show if show is not None else step[2]
    label = TRANSITION_WAIT_LABELS.get(key)
    started = time.monotonic()
    while True:
        with _party_module_transition_lock(
            party_tracker_file, timeout_seconds=VISIBLE_TRY_SECONDS,
        ) as held:
            if held is not None:
                yield held
                return
        if label is not None:
            (show or _show_transition_wait)(
                TRANSITION_WAIT_LINE % (label, int(time.monotonic() - started)))
        try:
            raise_if_save_stopped()
            _check_live_authority(scope if scope is not None else get_live_provider_scope())
        except BaseException as exc:
            # Marked, so a fail-forward catch on the way out of the step lets
            # this interrupt through (pass_visible_wait_interrupt).
            exc.s8_visible_wait = True
            raise


def pass_visible_wait_interrupt(exc):
    """S8 class 4: re-raise ``exc`` when a visible wait raised it (an
    interrupt between tries); a fail-forward catch calls this first, so the
    interrupt ends the step instead of being taken as an unavailable engine.
    Any other exception is left to the catch, as before."""
    if getattr(exc, "s8_visible_wait", False):
        raise exc


def _claim_completion_flight(key, campaign_file, expected_epoch):
    """Join current work, or claim after a superseded producer has stopped."""
    from utils.capture.live_provider_call import (
        _check_live_authority, _interruptible_wait, get_live_provider_scope,
    )
    scope = get_live_provider_scope()

    def current():
        return _load_campaign_lifecycle_epoch(campaign_file) == expected_epoch

    while True:
        try:
            _check_live_authority(scope, current)
        except OSError:
            _interruptible_wait(0.25, scope, "Checking the campaign record...",
                                authority_check=current)
            continue
        with _MODULE_COMPLETION_FLIGHTS_GUARD:
            flight = _MODULE_COMPLETION_FLIGHTS.get(key)
            if flight is None:
                flight = {"future": Future(), "attempt_id": uuid4().hex}
                _MODULE_COMPLETION_FLIGHTS[key] = flight
                return flight, True, None
        try:
            result = _await_completion_flight(flight["future"], campaign_file, expected_epoch)
            return flight, False, result
        except LiveProviderSuperseded:
            # This may be the OLD producer's cancellation, not the accepted
            # Save's authority. Revalidate the caller before retrying. Never
            # remove another flight: its finally is the stopped-work proof.
            _interruptible_wait(0.25, scope, "Finishing the campaign record...",
                                authority_check=current)


def _module_completion_key(
    campaign_file: str,
    module_name: str,
    completion_id: Optional[str] = None,
):
    return (
        os.path.abspath(os.path.normpath(campaign_file)),
        _normalize_module_name(module_name),
        _normalize_completion_id(completion_id) or "__legacy_module_flight__",
    )


def _module_completion_paths(
    campaign_file: str,
    summaries_dir: str,
    module_name: str,
) -> Dict[str, str]:
    """Return stable transaction paths for one campaign/module identity."""
    module_name = _normalize_module_name(module_name)
    canonical_campaign = os.path.abspath(os.path.normpath(campaign_file))
    canonical_summaries = os.path.abspath(os.path.normpath(summaries_dir))
    canonical_summary = os.path.abspath(
        os.path.normpath(
            os.path.join(
                canonical_summaries,
                f"{module_name}_summary_001.json",
            )
        )
    )
    try:
        if os.path.commonpath(
            (canonical_summary, canonical_summaries)
        ) != canonical_summaries:
            raise ValueError("module summary escapes summaries directory")
    except ValueError as exc:
        raise ValueError("Invalid module summary path") from exc
    identity = f"{canonical_campaign}\0{module_name}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    metadata_dir = _campaign_completion_metadata_dir(canonical_campaign)
    base = os.path.join(metadata_dir, digest)
    locks_dir = os.path.join(
        os.path.dirname(canonical_campaign),
        f".{os.path.basename(canonical_campaign)}.completion-locks",
    )
    return {
        # Coordination files must live outside replaceable metadata. A
        # restore/reset may atomically replace metadata while another process
        # is waiting, but it must never split the advisory-lock inode.
        "lock_target": os.path.join(locks_dir, digest),
        "work": f"{base}.work.json",
        "receipts_dir": f"{base}.receipts",
        "intents_dir": os.path.join(metadata_dir, "intents"),
        "summary": canonical_summary,
        "campaign_pending": os.path.join(metadata_dir, "pending.json"),
    }


def _normalize_completion_id(completion_id: Optional[str]) -> Optional[str]:
    if completion_id is None:
        return None
    if not isinstance(completion_id, str) or not completion_id.strip():
        raise ValueError("completion_id must be a non-empty string")
    return completion_id.strip()


def _completion_receipt_path(
    paths: Dict[str, str],
    completion_id: Optional[str],
) -> Optional[str]:
    normalized = _normalize_completion_id(completion_id)
    if normalized is None:
        return None
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return os.path.join(paths["receipts_dir"], f"{digest}.json")


def _completion_intent_path(
    paths: Dict[str, str],
    module_name: str,
    completion_id: str,
) -> str:
    module_name = _normalize_module_name(module_name)
    normalized = _normalize_completion_id(completion_id)
    if normalized is None:
        raise ValueError("completion intents require a completion_id")
    identity = f"{module_name}\0{normalized}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return os.path.join(paths["intents_dir"], f"{digest}.json")


_COMPLETION_INTENT_TEMP_PATTERN = re.compile(
    r"[0-9a-f]{64}\.json\.[0-9]+\.[0-9a-f]{32}\.tmp"
)


def _completion_intent_sequence_path(campaign_file: str) -> str:
    return os.path.join(
        _campaign_completion_metadata_dir(campaign_file),
        "intent-sequence.json",
    )


def _next_completion_intent_sequence_locked(campaign_file: str) -> int:
    """Allocate one durable total order while the campaign lock is held."""
    sequence_path = _completion_intent_sequence_path(campaign_file)
    existed = os.path.exists(sequence_path)
    record = _load_json_dict(sequence_path) if existed else None
    if existed and record is None:
        raise OSError("Unreadable module-completion intent sequence")
    if record is None:
        last_sequence = 0
    else:
        last_sequence = record.get("last_sequence")
        if (
            record.get("version")
            != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
            or not isinstance(last_sequence, int)
            or isinstance(last_sequence, bool)
            or last_sequence < 0
        ):
            raise OSError("Invalid module-completion intent sequence")
    next_sequence = last_sequence + 1
    _durable_write_json(
        sequence_path,
        {
            "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
            "last_sequence": next_sequence,
        },
    )
    return next_sequence


def _load_completion_receipt(
    paths: Dict[str, str],
    module_name: str,
    completion_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    module_name = _normalize_module_name(module_name)
    completion_id = _normalize_completion_id(completion_id)
    receipt_path = _completion_receipt_path(paths, completion_id)
    if receipt_path is None:
        return None
    receipt = _load_json_dict(receipt_path)
    if receipt is None:
        if os.path.exists(receipt_path):
            raise OSError(f"Unreadable module-completion receipt {receipt_path}")
        return None
    transaction_id = receipt.get("transaction_id")
    summary_fingerprint = receipt.get("summary_fingerprint")
    result = receipt.get("result")
    if (
        receipt.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
        or receipt.get("operation") != "completion"
        or receipt.get("module_name") != module_name
        or receipt.get("completion_id") != completion_id
        or not isinstance(transaction_id, str)
        or not transaction_id
        or not isinstance(summary_fingerprint, str)
        or not re.fullmatch(r"[0-9a-f]{64}", summary_fingerprint)
        or not isinstance(result, dict)
        or _json_fingerprint(result) != summary_fingerprint
    ):
        raise OSError(f"Invalid module-completion receipt {receipt_path}")
    return receipt


def _validate_receipt_committed_projection(
    paths: Dict[str, str],
    module_name: str,
    campaign_file: str,
    receipt: Dict[str, Any],
) -> None:
    """Tie a receipt to the living committed campaign without rejecting history."""
    module_name = _normalize_module_name(module_name)
    summary = _load_json_dict(paths["summary"])
    campaign = _load_json_dict(campaign_file)
    if (
        not isinstance(summary, dict)
        or not isinstance(campaign, dict)
        or summary.get("moduleName") != module_name
        or receipt["result"].get("moduleName") != module_name
        or summary.get("sequenceNumber") != 1
        or receipt["result"].get("sequenceNumber") != 1
        or not isinstance(campaign.get("completedModules"), list)
        or module_name not in campaign.get("completedModules", [])
    ):
        raise OSError("Completion receipt has no committed campaign projection")
    receipt_result = receipt["result"]
    receipt_visit = receipt_result.get("visitCount")
    current_visit = summary.get("visitCount")
    if (
        not isinstance(receipt_visit, int)
        or receipt_visit < 1
        or not isinstance(current_visit, int)
        or current_visit < receipt_visit
    ):
        raise OSError("Completion receipt visit is not committed")
    # Earlier receipts remain replayable after later legitimate visits replace
    # _summary_001. The receipt for the current visit must match byte-for-byte.
    if current_visit == receipt_visit and summary != receipt_result:
        repaired_same_visit = (
            bool(
                receipt_result.get("summary_failed")
                or receipt_result.get("export_failed")
            )
            and not summary.get("summary_failed")
            and not summary.get("export_failed")
            and summary.get("firstVisitDate")
            == receipt_result.get("firstVisitDate")
            and summary.get("lastVisitDate")
            == receipt_result.get("lastVisitDate")
            and summary.get("regeneratedFromFingerprint")
            == receipt.get("summary_fingerprint")
        )
        if not repaired_same_visit:
            raise OSError("Completion receipt conflicts with current summary")


def _durable_write_json(path: str, payload: Dict[str, Any]) -> None:
    """Write transaction metadata durably without a stale sentinel lock."""
    raise_if_save_stopped()
    canonical = os.path.abspath(os.path.normpath(path))
    parent = os.path.dirname(canonical)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp_path = f"{canonical}.{os.getpid()}.{uuid4().hex}.tmp"
    try:
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, canonical)
        if parent and hasattr(os, "O_DIRECTORY"):
            try:
                directory_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
    finally:
        try:
            os.remove(temp_path)
        except FileNotFoundError:
            pass


def _durable_remove(path: str) -> None:
    raise_if_save_stopped()
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent and hasattr(os, "O_DIRECTORY"):
        try:
            directory_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass


def _json_fingerprint(payload: Dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_module_archive_path(
    archive_path: str,
    archives_dir: str,
    module_name: str,
) -> str:
    """Require an archive to be an exact file for this module/root."""
    module_name = _normalize_module_name(module_name)
    if not isinstance(archive_path, str) or not archive_path:
        raise OSError("Module completion has no archive path")
    canonical_archive = os.path.abspath(os.path.normpath(archive_path))
    canonical_directory = os.path.abspath(os.path.normpath(archives_dir))
    if os.path.dirname(canonical_archive) != canonical_directory:
        raise OSError("Module completion archive escapes archive directory")
    pattern = rf"{re.escape(module_name)}_conversation_[0-9]+\.json"
    if not re.fullmatch(pattern, os.path.basename(canonical_archive)):
        raise OSError("Module completion archive has invalid identity")
    return canonical_archive


def _validate_module_archive(
    archive_path: str,
    archives_dir: str,
    module_name: str,
    archive_fingerprint: str,
    transaction_id: Optional[str] = None,
) -> Dict[str, Any]:
    canonical_archive = _validate_module_archive_path(
        archive_path,
        archives_dir,
        module_name,
    )
    if not isinstance(archive_fingerprint, str) or not re.fullmatch(
        r"[0-9a-f]{64}", archive_fingerprint
    ):
        raise OSError("Module completion archive has invalid fingerprint")
    archive = _load_json_dict(canonical_archive)
    if (
        not isinstance(archive, dict)
        or archive.get("moduleName") != _normalize_module_name(module_name)
        or not isinstance(archive.get("conversationHistory"), list)
        or _json_fingerprint(archive) != archive_fingerprint
        or (
            transaction_id is not None
            and archive.get("completionTransactionId") != transaction_id
        )
    ):
        raise OSError("Module completion archive is missing or changed")
    return archive


def _load_json_dict(path: str) -> Optional[Dict[str, Any]]:
    from utils.transient_filesystem import (
        is_transient_filesystem_error, read_bytes_preserving_errors,
    )

    try:
        payload = json.loads(read_bytes_preserving_errors(path).decode("utf-8"))
    except OSError as exc:
        if is_transient_filesystem_error(exc):
            raise
        return None
    except (UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _completion_snapshot(
    paths: Dict[str, str],
    module_name: str,
):
    """Fingerprint persisted state plus in-flight transaction identities."""
    summary = _load_json_dict(paths["summary"])
    summary_fingerprint = _json_fingerprint(summary) if summary else None
    summary_visit_count = None
    if isinstance(summary, dict):
        candidate = summary.get("visitCount")
        if isinstance(candidate, int) and candidate >= 0:
            summary_visit_count = candidate
    pending = _load_json_dict(paths["campaign_pending"])
    pending_transaction = None
    if isinstance(pending, dict) and pending.get("module_name") == module_name:
        candidate = pending.get("transaction_id")
        if isinstance(candidate, str) and candidate:
            pending_transaction = candidate
    work = _load_json_dict(paths["work"])
    work_transaction = None
    work_status = None
    work_summary_fingerprint = None
    if isinstance(work, dict) and work.get("module_name") == module_name:
        candidate = work.get("transaction_id")
        if isinstance(candidate, str) and candidate:
            work_transaction = candidate
        candidate = work.get("status")
        if candidate in {"generating", "committed"}:
            work_status = candidate
        candidate = work.get("summary_fingerprint")
        if isinstance(candidate, str):
            work_summary_fingerprint = candidate
    return (
        summary_fingerprint,
        pending_transaction,
        work_transaction,
        work_status,
        work_summary_fingerprint,
        summary_visit_count,
    )


def _write_completion_target(path: str, payload: Dict[str, Any]) -> None:
    # Callers already hold the path/campaign OS lock.  A unique same-directory
    # temporary file avoids stale PID sentinels and PID-reuse/TOCTOU hazards.
    _durable_write_json(path, payload)


def _restore_completion_target(
    path: str,
    existed: bool,
    payload: Any,
) -> None:
    if existed:
        if not isinstance(payload, dict):
            raise OSError(f"Invalid rollback snapshot for {path}")
        if _load_json_dict(path) == payload:
            return
        _write_completion_target(path, payload)
    else:
        if not os.path.exists(path):
            return
        _durable_remove(path)


def _validate_completion_pending_record(
    pending: Dict[str, Any],
    campaign_file: str,
    summaries_dir: str,
    archives_dir: str,
) -> None:
    if pending.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION:
        raise OSError("Unsupported campaign-completion recovery marker version")
    if pending.get("status") not in {"staged", "rollback_required"}:
        raise OSError("Invalid campaign-completion recovery marker status")
    if pending.get("operation", "completion") not in {
        "completion",
        "regeneration",
    }:
        raise OSError("Invalid campaign-completion operation")
    transaction_id = pending.get("transaction_id")
    module_name = pending.get("module_name")
    if not isinstance(transaction_id, str) or not transaction_id:
        raise OSError("Campaign-completion marker has no transaction id")
    try:
        module_name = _normalize_module_name(module_name)
    except ValueError as exc:
        raise OSError("Campaign-completion marker has invalid module name") from exc

    expected_campaign = os.path.abspath(os.path.normpath(campaign_file))
    if pending.get("campaign_path") != expected_campaign:
        raise OSError("Campaign-completion marker targets another campaign")
    expected_paths = _module_completion_paths(
        expected_campaign,
        summaries_dir,
        module_name,
    )
    if pending.get("summary_path") != expected_paths["summary"]:
        raise OSError("Campaign-completion marker targets another summary")
    expected_archives = os.path.abspath(os.path.normpath(archives_dir))
    if pending.get("archives_dir") != expected_archives:
        raise OSError("Campaign-completion marker targets another archive root")

    work_path = pending.get("work_path")
    if work_path is not None and work_path != expected_paths["work"]:
        raise OSError("Campaign-completion marker has invalid work_path")

    completion_id = pending.get("completion_id")
    receipt_path = pending.get("receipt_path")
    expected_receipt = _completion_receipt_path(expected_paths, completion_id)
    if receipt_path != expected_receipt:
        raise OSError("Campaign-completion marker has invalid receipt_path")
    if expected_receipt is not None and pending.get("operation") != "completion":
        raise OSError("Only completions may publish completion receipts")

    archive_path = pending.get("archive_path")
    archive_fingerprint = pending.get("archive_fingerprint")
    if pending.get("operation") == "completion":
        canonical_archive = _validate_module_archive_path(
            archive_path,
            expected_archives,
            module_name,
        )
        if pending.get("status") == "rollback_required" and not os.path.exists(
            canonical_archive
        ):
            if not isinstance(archive_fingerprint, str) or not re.fullmatch(
                r"[0-9a-f]{64}", archive_fingerprint
            ):
                raise OSError(
                    "Campaign-completion marker has invalid archive proof"
                )
        else:
            _validate_module_archive(
                canonical_archive,
                expected_archives,
                module_name,
                archive_fingerprint,
                transaction_id,
            )
    elif archive_path is not None or archive_fingerprint is not None:
        raise OSError("Regeneration marker may not publish an archive")

    for field in ("summary_after", "campaign_after"):
        if not isinstance(pending.get(field), dict):
            raise OSError(
                f"Campaign-completion marker has invalid {field}"
            )
    prefixes = ["summary", "campaign"]
    if expected_receipt is not None:
        receipt_after = pending.get("receipt_after")
        if not isinstance(receipt_after, dict):
            raise OSError("Campaign-completion marker has invalid receipt_after")
        if (
            receipt_after.get("version")
            != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
            or receipt_after.get("operation") != "completion"
            or receipt_after.get("transaction_id") != transaction_id
            or receipt_after.get("module_name") != module_name
            or receipt_after.get("completion_id") != completion_id
            or receipt_after.get("result") != pending.get("summary_after")
            or receipt_after.get("summary_fingerprint")
            != _json_fingerprint(pending["summary_after"])
        ):
            raise OSError(
                "Campaign-completion marker receipt does not match summary"
            )
        prefixes.append("receipt")
    for prefix in prefixes:
        if not isinstance(pending.get(f"{prefix}_existed"), bool):
            raise OSError(
                f"Campaign-completion marker has invalid {prefix} snapshot"
            )
        if pending[f"{prefix}_existed"] and not isinstance(
            pending.get(f"{prefix}_before"), dict
        ):
            raise OSError(
                f"Campaign-completion marker has invalid {prefix} rollback"
            )


def _completion_target_specs(
    pending: Dict[str, Any],
) -> List[Tuple[str, str]]:
    specs = [
        ("summary", "summary_path"),
        ("campaign", "campaign_path"),
    ]
    if pending.get("receipt_path") is not None:
        specs.append(("receipt", "receipt_path"))
    return specs


def _completion_target_matches(
    path: str,
    existed: bool,
    payload: Any,
) -> bool:
    if os.path.exists(path) != existed:
        return False
    if not existed:
        return True
    return isinstance(payload, dict) and _load_json_dict(path) == payload


def _completion_targets_are_known(pending: Dict[str, Any]) -> bool:
    """Reject recovery if another writer produced an unjournaled third state."""
    for prefix, path_field in _completion_target_specs(pending):
        path = pending[path_field]
        matches_before = _completion_target_matches(
            path,
            pending[f"{prefix}_existed"],
            pending.get(f"{prefix}_before"),
        )
        matches_after = _completion_target_matches(
            path,
            True,
            pending[f"{prefix}_after"],
        )
        if not (matches_before or matches_after):
            return False
    return True


def _completion_targets_match(pending: Dict[str, Any], after: bool) -> bool:
    suffix = "after" if after else "before"
    for prefix, path_field in _completion_target_specs(pending):
        path = pending[path_field]
        expected_exists = True if after else pending[f"{prefix}_existed"]
        expected = pending[f"{prefix}_{suffix}"]
        if not _completion_target_matches(path, expected_exists, expected):
            return False
    return True


def _read_completion_work_for_pending(
    pending: Dict[str, Any], expected_work: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Require the same work before pending replay, marking or cleanup writes."""
    work_path = pending.get("work_path")
    if isinstance(work_path, str) and work_path:
        work = _load_json_dict(work_path)
        if work is None:
            if os.path.exists(work_path):
                raise OSError("Unreadable completion work during cleanup")
            return None  # Its own already-removed marker is idempotent.
        if (work.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
                or work.get("operation") not in {"completion", "regeneration"}):
            raise OSError("Invalid completion work during pending operation")
        expected = expected_work if expected_work is not None else pending
        if any(expected.get(key) != pending.get(key) for key in (
            "version", "transaction_id", "module_name", "completion_id",
        )) or expected.get("operation", "completion") != pending.get("operation", "completion"):
            raise LiveProviderSuperseded("Completion cleanup expectation changed transaction")
        if not _completion_work_matches(work, expected):
            raise LiveProviderSuperseded("Completion cleanup no longer owns this work")
        ownership = _completion_work_ownership(work)
        if ownership is not None and ownership["epoch"] != _load_campaign_lifecycle_epoch(
            pending["campaign_path"]
        ):
            raise LiveProviderSuperseded("Completion cleanup belongs to an old timeline")
        return work
    return None


def _finish_completion_marker_cleanup(
    pending: Dict[str, Any], expected_work: Optional[Dict[str, Any]] = None,
) -> None:
    if _read_completion_work_for_pending(pending, expected_work) is not None:
        _durable_remove(pending["work_path"])


def _checkpoint_completion_work(campaign_file: str, work_path: str, work: Dict[str, Any]) -> None:
    """Write only this exact attempt under the existing campaign mutation lock."""
    with _campaign_transaction_lock(campaign_file):
        authority = {**work, "campaign_path": campaign_file, "work_path": work_path}
        if _read_completion_work_for_pending(authority, work) is None:
            raise LiveProviderSuperseded("Completion checkpoint lost its work record")
        _durable_write_json(work_path, work)


def _mark_completion_work_committed(
    pending: Dict[str, Any], expected_work: Optional[Dict[str, Any]] = None,
) -> None:
    """Publish a durable outcome before removing transaction markers."""
    work = _read_completion_work_for_pending(pending, expected_work)
    if work is None:
        return
    work["status"] = "committed"
    work["summary_fingerprint"] = _json_fingerprint(
        pending["summary_after"]
    )
    work["committed_at"] = datetime.now().isoformat()
    _durable_write_json(pending["work_path"], work)


def _recover_campaign_completion_transaction_locked(
    campaign_file: str,
    summaries_dir: str,
    archives_dir: str,
) -> Optional[Dict[str, Any]]:
    """Resolve a worker crash while summary and campaign were committed."""
    canonical_campaign = os.path.abspath(os.path.normpath(campaign_file))
    metadata_dir = _campaign_completion_metadata_dir(canonical_campaign)
    pending_path = os.path.join(metadata_dir, "pending.json")
    if not os.path.exists(pending_path):
        return None
    pending = _load_json_dict(pending_path)
    if pending is None:
        raise OSError(
            f"Unreadable campaign-completion recovery marker {pending_path}"
        )
    _validate_completion_pending_record(
        pending,
        canonical_campaign,
        summaries_dir,
        archives_dir,
    )
    # Recovery has canonical pending authority under the campaign lock. Freeze
    # its matching work identity before touching any projection; keep that exact
    # expectation through marking and cleanup, not a fresh winner at each seam.
    expected_work = (
        _load_json_dict(pending["work_path"]) if pending.get("work_path") else None
    )
    _read_completion_work_for_pending(pending, expected_work)
    if not _completion_targets_are_known(pending):
        raise OSError(
            "Campaign-completion recovery found an unjournaled target state"
        )

    if pending["status"] == "staged":
        for prefix, path_field in _completion_target_specs(pending):
            _write_completion_target(
                pending[path_field],
                pending[f"{prefix}_after"],
            )
        if not _completion_targets_match(pending, after=True):
            raise OSError("Campaign-completion roll-forward verification failed")
        _mark_completion_work_committed(pending, expected_work)
        recovered_status = "rolled_forward"
    else:
        for prefix, path_field in _completion_target_specs(pending):
            _restore_completion_target(
                pending[path_field],
                pending[f"{prefix}_existed"],
                pending.get(f"{prefix}_before"),
            )
        if not _completion_targets_match(pending, after=False):
            raise OSError("Campaign-completion rollback verification failed")
        archive_path = pending.get("archive_path")
        _remove_scoped_archive(
            archive_path,
            pending["archives_dir"],
            pending["module_name"],
            pending["transaction_id"],
        )
        recovered_status = "rolled_back"

    if recovered_status == "rolled_back":
        # Rollback proof must outlive all transaction-owned cleanup.  If the
        # process dies after deleting the archive but before deleting work,
        # the retained pending marker makes the absent archive an explicitly
        # recoverable state instead of an unprovable orphan.
        _finish_completion_marker_cleanup(pending, expected_work)
        _durable_remove(pending_path)
    else:
        # A rolled-forward committed work marker is independently verifiable,
        # so the legacy pending-then-work cleanup window is safe here.
        _durable_remove(pending_path)
        _finish_completion_marker_cleanup(pending, expected_work)
    return {
        "status": recovered_status,
        "operation": pending.get("operation"),
        "module_name": pending.get("module_name"),
        "transaction_id": pending.get("transaction_id"),
        "completion_id": pending.get("completion_id"),
    }


def _load_committed_module_completion(
    paths: Dict[str, str],
    module_name: str,
    campaign_file: str,
) -> Optional[Dict[str, Any]]:
    summary = _load_json_dict(paths["summary"])
    campaign = _load_json_dict(campaign_file)
    if not summary or not campaign:
        return None
    completed_modules = campaign.get("completedModules")
    if not isinstance(completed_modules, list) or module_name not in completed_modules:
        return None
    return summary


def _remove_scoped_archive(
    archive_path: Any,
    archives_dir: str,
    module_name: str,
    transaction_id: Optional[str] = None,
) -> None:
    if not isinstance(archive_path, str) or not archive_path:
        return
    canonical_archive = _validate_module_archive_path(
        archive_path,
        archives_dir,
        module_name,
    )
    if os.path.exists(canonical_archive) and transaction_id is not None:
        archive = _load_json_dict(canonical_archive)
        if (
            not isinstance(archive, dict)
            or archive.get("completionTransactionId") != transaction_id
        ):
            raise OSError("Refusing to remove archive owned by another transaction")
    _durable_remove(canonical_archive)


def _recover_module_work_locked(
    paths: Dict[str, str],
    module_name: str,
    archives_dir: str,
    campaign_file: str,
    resume_completion_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Remove an orphan archive, or finish cleanup for a committed worker."""
    work = _load_json_dict(paths["work"])
    if work is None:
        if os.path.exists(paths["work"]):
            raise OSError(
                f"Unreadable module-completion work marker {paths['work']}"
            )
        return None
    if work.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION:
        raise OSError("Unsupported module-completion work marker version")
    ownership = _completion_work_ownership(work)
    module_name = _normalize_module_name(module_name)
    if work.get("module_name") != module_name:
        raise OSError("Module-completion work marker identity mismatch")
    operation = work.get("operation")
    if operation not in {"completion", "regeneration"}:
        raise OSError("Module-completion work marker has invalid operation")
    if work.get("status") not in {"generating", "committed"}:
        raise OSError("Module-completion work marker has invalid status")
    transaction_id = work.get("transaction_id")
    if not isinstance(transaction_id, str) or not transaction_id:
        raise OSError("Module-completion work marker has no transaction id")

    if ownership is not None:
        if ownership["epoch"] != _load_campaign_lifecycle_epoch(campaign_file):
            raise LiveProviderSuperseded("Completion recovery belongs to an old timeline")
        producer = ownership["producer"]
        if producer is not None and _completion_owner_state(producer) != "dead":
            # A short acquired lock is not proof of producer death. Unknown
            # native identity is deliberately no more reclaimable than live.
            raise _ModuleCompletionOwnerActive()

    completion_id = work.get("completion_id")
    try:
        completion_id = _normalize_completion_id(completion_id)
    except ValueError as exc:
        raise OSError(
            "Module-completion work marker has invalid completion_id"
        ) from exc
    archive_path = work.get("archive_path")
    archive_fingerprint = work.get("archive_fingerprint")
    if operation == "regeneration" and (
        completion_id is not None or archive_path is not None or archive_fingerprint is not None
    ):
        # Regeneration reads the original archive; it never owns, publishes,
        # or removes that archive and cannot issue a new completion receipt.
        raise OSError("Regeneration work may not publish an archive or receipt")
    if archive_path is not None:
        _validate_module_archive_path(
            archive_path,
            archives_dir,
            module_name,
        )
        if archive_fingerprint is not None:
            _validate_module_archive(
                archive_path,
                archives_dir,
                module_name,
                archive_fingerprint,
                transaction_id,
            )
        elif os.path.exists(archive_path):
            unproven_archive = _load_json_dict(archive_path)
            if (
                not isinstance(unproven_archive, dict)
                or unproven_archive.get("completionTransactionId")
                != transaction_id
            ):
                raise OSError(
                    "Module-completion work does not own unproven archive"
                )
    elif archive_fingerprint is not None:
        raise OSError("Module-completion work marker has orphan fingerprint")
    if operation == "completion" and work.get("status") == "committed" and archive_fingerprint is None:
        raise OSError("Committed module-completion work has no archive proof")

    summary = _load_json_dict(paths["summary"])
    expected_fingerprint = work.get("summary_fingerprint")
    if expected_fingerprint is not None and (
        not isinstance(expected_fingerprint, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint)
    ):
        raise OSError("Module-completion work marker has invalid fingerprint")
    generated_summary = work.get("generated_summary")
    generated_fingerprint = work.get("generated_summary_fingerprint")
    if (generated_summary is None) != (generated_fingerprint is None):
        raise OSError("Module-completion work has partial generated output")
    if generated_summary is not None and (
        not isinstance(generated_summary, dict)
        or not isinstance(generated_fingerprint, str)
        or not re.fullmatch(r"[0-9a-f]{64}", generated_fingerprint)
        or _json_fingerprint(generated_summary) != generated_fingerprint
    ):
        raise OSError("Module-completion generated output is invalid")
    t038_summary_text = work.get("t038_summary_text")
    t038_summary_fingerprint = work.get("t038_summary_fingerprint")
    if (t038_summary_text is None) != (t038_summary_fingerprint is None):
        raise OSError("Module-completion work has partial T038 output")
    if t038_summary_text is not None and (
        not isinstance(t038_summary_text, str)
        or not t038_summary_text.strip()
        or t038_summary_text != t038_summary_text.strip()
        or not isinstance(t038_summary_fingerprint, str)
        or not re.fullmatch(r"[0-9a-f]{64}", t038_summary_fingerprint)
        or _json_fingerprint(t038_summary_text) != t038_summary_fingerprint
    ):
        raise OSError("Module-completion T038 output is invalid")
    if (
        generated_summary is not None
        and t038_summary_text is not None
        and generated_summary.get("summary") != t038_summary_text
    ):
        raise OSError("Module-completion generated output conflicts with T038")
    summary_matches = (
        isinstance(expected_fingerprint, str)
        and isinstance(summary, dict)
        and _json_fingerprint(summary) == expected_fingerprint
        and _load_committed_module_completion(
            paths,
            module_name,
            campaign_file,
        )
        is not None
    )
    receipt = None
    if completion_id is not None:
        receipt = _load_completion_receipt(
            paths,
            module_name,
            completion_id,
        )
    receipt_matches = (
        receipt is not None
        and receipt.get("transaction_id") == transaction_id
        and receipt.get("summary_fingerprint") == expected_fingerprint
    )
    if receipt is not None and not (summary_matches and receipt_matches):
        raise OSError(
            "Module-completion work marker conflicts with committed receipt"
        )
    committed = summary_matches and (
        receipt_matches
        if completion_id is not None
        else work.get("status") == "committed"
    )
    if not committed:
        if work.get("status") == "committed":
            raise OSError(
                "Committed module-completion work marker conflicts with state"
            )
        normalized_resume_id = _normalize_completion_id(resume_completion_id)
        if (
            normalized_resume_id is not None
            and completion_id == normalized_resume_id
            and (
                generated_summary is not None
                or t038_summary_text is not None
            )
            and archive_path is not None
            and archive_fingerprint is not None
        ):
            return {
                "status": "resumable",
                "transaction_id": transaction_id,
                "completion_id": completion_id,
                "work": copy.deepcopy(work),
            }
        _remove_scoped_archive(
            archive_path,
            archives_dir,
            module_name,
            transaction_id,
        )
    _finish_completion_marker_cleanup(
        {**work, "work_path": paths["work"], "campaign_path": campaign_file}, work,
    )
    return {
        "status": "committed_cleanup" if committed else "orphan_cleanup",
        "transaction_id": transaction_id,
        "completion_id": completion_id,
        "summary_fingerprint": expected_fingerprint,
    }


def _campaign_state_directories(
    campaign_file: str,
    summaries_dir: Optional[str] = None,
    archives_dir: Optional[str] = None,
) -> Tuple[str, str]:
    campaign_parent = os.path.dirname(
        os.path.abspath(os.path.normpath(campaign_file))
    )
    resolved_summaries = summaries_dir or os.path.join(
        campaign_parent,
        "campaign_summaries",
    )
    resolved_archives = archives_dir or os.path.join(
        campaign_parent,
        "campaign_archives",
    )
    return (
        os.path.abspath(os.path.normpath(resolved_summaries)),
        os.path.abspath(os.path.normpath(resolved_archives)),
    )


def _settle_campaign_completion_work(campaign_file: str, *, wait_callback=None) -> bool:
    """Follow live work; recover stopped work with existing transaction rules.

    Caller owns no snapshot locks. False asks it to wait outside all locks and
    try again. This never infers producer death from acquiring a short lock.
    """
    summaries, archives = _campaign_state_directories(campaign_file)
    metadata = _campaign_completion_metadata_dir(campaign_file)
    with _campaign_transaction_lock(campaign_file, wait_callback=wait_callback):
        epoch = _load_campaign_lifecycle_epoch(campaign_file)
        _recover_campaign_completion_transaction_locked(campaign_file, summaries, archives)
        work_names = sorted(name for name in os.listdir(metadata)
                            if name.endswith(".work.json")) if os.path.isdir(metadata) else []
    for name in work_names:
        work_path = os.path.join(metadata, name)
        with _campaign_transaction_lock(campaign_file, wait_callback=wait_callback):
            work = _load_json_dict(work_path)
            if work is None:
                if os.path.exists(work_path):
                    raise OSError("Unreadable completion work at Save boundary")
                continue
            module = _normalize_module_name(work.get("module_name"))
            paths = _module_completion_paths(campaign_file, summaries, module)
            if os.path.abspath(work_path) != os.path.abspath(paths["work"]):
                raise OSError("Completion work path does not match its module")
        try:
            with (_party_module_transition_lock(wait_callback=wait_callback) if wait_callback is not None
                  else _visible_transition_lock("finished_adventure")), path_transaction_lock(
                paths["lock_target"], suffix=".completion.lock",
                wait_callback=wait_callback,
            ), _campaign_transaction_lock(campaign_file, wait_callback=wait_callback):
                if _load_campaign_lifecycle_epoch(campaign_file) != epoch:
                    raise LiveProviderSuperseded("Save completion settlement was superseded")
                _recover_module_work_locked(paths, module, archives, campaign_file)
        except _ModuleCompletionOwnerActive:
            return False
    return True


def mutate_campaign_state(
    campaign_file: str,
    mutator: Callable[[Dict[str, Any]], bool],
    *,
    summaries_dir: Optional[str] = None,
    archives_dir: Optional[str] = None,
    fallback: Optional[Dict[str, Any]] = None,
    write_if_missing: bool = False,
    wait_callback=None,
) -> Tuple[Dict[str, Any], bool]:
    """Recover, fresh-load, mutate, and atomically persist campaign state."""
    canonical_campaign = os.path.abspath(os.path.normpath(campaign_file))
    resolved_summaries, resolved_archives = _campaign_state_directories(
        canonical_campaign,
        summaries_dir,
        archives_dir,
    )
    with _campaign_transaction_lock(canonical_campaign, wait_callback=wait_callback):
        _recover_campaign_completion_transaction_locked(
            canonical_campaign,
            resolved_summaries,
            resolved_archives,
        )
        existed = os.path.exists(canonical_campaign)
        persisted = _load_json_dict(canonical_campaign) if existed else None
        if existed and persisted is None:
            raise OSError(f"Could not load campaign file {canonical_campaign}")
        if persisted is None:
            persisted = copy.deepcopy(fallback) if isinstance(fallback, dict) else {}
        updated = copy.deepcopy(persisted)
        changed = bool(mutator(updated))
        if changed or (write_if_missing and not existed):
            _write_completion_target(canonical_campaign, updated)
        return updated, changed


def _default_campaign_data() -> Dict[str, Any]:
    """Return a new campaign timeline without borrowing manager cache state."""
    return {
        "campaignName": "Fantasy Adventure Campaign",
        "currentModule": None,
        "hubModule": None,
        "completedModules": [],
        "availableModules": [],
        "hubs": {},
        "relationships": {},
        "artifacts": {},
        "returnPoints": {},
        "worldState": {
            "keepOwnership": False,
            "majorDecisions": [],
            "crossModuleRelationships": {},
            "unlockedAreas": [],
            "hubEstablished": False,
        },
        "lastUpdated": datetime.now().isoformat(),
        "version": "1.0.0",
    }


def prepare_hub_establishment(hub_name, hub_data):
    """Freeze the exact campaign fields owned by one establishHub action."""
    hub_name = sanitize_text(hub_name)  # #2608: the name the checkpoint will hold
    manager = CampaignManager()
    campaign = copy.deepcopy(manager.campaign_data)
    hubs = campaign.get("hubs") if isinstance(campaign.get("hubs"), dict) else {}
    world = (
        campaign.get("worldState")
        if isinstance(campaign.get("worldState"), dict)
        else {}
    )
    established = datetime.now().isoformat()
    hub_record = {
        "establishedDate": established,
        "hubType": hub_data.get("hubType", "settlement"),
        "description": hub_data.get("description", ""),
        "services": copy.deepcopy(hub_data.get("services", [])),
        "connectedModules": copy.deepcopy(hub_data.get("connectedModules", [])),
        "ownership": hub_data.get("ownership", "party"),
    }
    return {
        "kind": "establishHub",
        "campaign_path": manager.campaign_file,
        "hub_name": hub_name,
        "before": {
            "hub_exists": hub_name in hubs,
            "hub": copy.deepcopy(hubs.get(hub_name)),
            "world_hub_exists": "hubEstablished" in world,
            "world_hub": world.get("hubEstablished"),
            "hub_module_exists": "hubModule" in campaign,
            "hub_module": campaign.get("hubModule"),
            "last_updated_exists": "lastUpdated" in campaign,
            "last_updated": campaign.get("lastUpdated"),
        },
        "after": {
            "hub_exists": True,
            "hub": hub_record,
            "world_hub_exists": True,
            "world_hub": True,
            "hub_module_exists": True,
            "hub_module": campaign.get("hubModule") or hub_name,
            "last_updated_exists": True,
            "last_updated": established,
        },
    }


def apply_staged_hub_establishment(receipt):
    """Apply or recognize the owned establishHub campaign fields."""
    outcome = {"value": None}

    def owned(campaign):
        hubs = campaign.get("hubs") if isinstance(campaign.get("hubs"), dict) else {}
        world = (
            campaign.get("worldState")
            if isinstance(campaign.get("worldState"), dict)
            else {}
        )
        return {
            "hub_exists": receipt["hub_name"] in hubs,
            "hub": copy.deepcopy(hubs.get(receipt["hub_name"])),
            "world_hub_exists": "hubEstablished" in world,
            "world_hub": world.get("hubEstablished"),
            "hub_module_exists": "hubModule" in campaign,
            "hub_module": campaign.get("hubModule"),
            "last_updated_exists": "lastUpdated" in campaign,
            "last_updated": campaign.get("lastUpdated"),
        }

    def mutate(campaign):
        current = sanitize_dict(owned(campaign))  # #2608: as the checkpoint cleaned the receipt
        if current == receipt["after"]:
            outcome["value"] = "already_committed"
            return False
        if current != receipt["before"]:
            outcome["value"] = "blocked_conflict"
            return False
        campaign.setdefault("hubs", {})[receipt["hub_name"]] = copy.deepcopy(
            receipt["after"]["hub"]
        )
        campaign.setdefault("worldState", {})["hubEstablished"] = True
        campaign["hubModule"] = receipt["after"]["hub_module"]
        campaign["lastUpdated"] = receipt["after"]["last_updated"]
        outcome["value"] = "committed"
        return True

    mutate_campaign_state(receipt["campaign_path"], mutate)
    return outcome["value"]


def _validate_completion_intent(
    intent: Dict[str, Any],
    intent_path: str,
    campaign_file: str,
    summaries_dir: str,
) -> None:
    """Fail closed on malformed or mis-scoped transition intent metadata."""
    if not isinstance(intent, dict):
        raise OSError("Invalid module-completion intent")
    try:
        module_name = _normalize_module_name(intent.get("module_name"))
        to_module = _normalize_module_name(intent.get("to_module"))
        completion_id = _normalize_completion_id(intent.get("completion_id"))
    except ValueError as exc:
        raise OSError("Invalid module-completion intent identity") from exc
    if completion_id is None:
        raise OSError("Module-completion intent has no completion_id")
    transition_sequence = intent.get("transition_sequence")
    if (
        not isinstance(transition_sequence, int)
        or isinstance(transition_sequence, bool)
        or transition_sequence < 1
    ):
        raise OSError("Module-completion intent has invalid transition sequence")
    canonical_campaign = os.path.abspath(os.path.normpath(campaign_file))
    paths = _module_completion_paths(
        canonical_campaign,
        summaries_dir,
        module_name,
    )
    expected_path = _completion_intent_path(
        paths,
        module_name,
        completion_id,
    )
    if (
        intent.get("version") != _CAMPAIGN_COMPLETION_TRANSACTION_VERSION
        or intent.get("operation") != "module_transition_completion"
        or intent.get("status") not in {"prepared", "ready"}
        or intent.get("campaign_path") != canonical_campaign
        or os.path.abspath(os.path.normpath(intent_path)) != expected_path
        or module_name == to_module
        or intent.get("publication_kind") not in {"party", "location"}
        or not isinstance(intent.get("party_tracker_data"), dict)
        or not isinstance(intent.get("conversation_history"), list)
    ):
        raise OSError("Invalid module-completion intent metadata")


def _load_completion_intent(
    intent_path: str,
    campaign_file: str,
    summaries_dir: str,
) -> Optional[Dict[str, Any]]:
    intent = _load_json_dict(intent_path)
    if intent is None:
        if os.path.exists(intent_path):
            raise OSError(f"Unreadable module-completion intent {intent_path}")
        return None
    _validate_completion_intent(
        intent,
        intent_path,
        campaign_file,
        summaries_dir,
    )
    return intent


def _ordered_completion_intents(
    campaign_file: str,
    summaries_dir: str,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Load the transition queue in its durable publication order."""
    intents_dir = os.path.join(
        _campaign_completion_metadata_dir(campaign_file),
        "intents",
    )
    if not os.path.isdir(intents_dir):
        return []
    ordered = []
    for filename in os.listdir(intents_dir):
        if _COMPLETION_INTENT_TEMP_PATTERN.fullmatch(filename):
            continue
        intent_path = os.path.join(intents_dir, filename)
        if not filename.endswith(".json"):
            raise OSError("invalid intent filename")
        intent = _load_completion_intent(
            intent_path,
            campaign_file,
            summaries_dir,
        )
        if intent is not None:
            ordered.append((intent_path, intent))
    ordered.sort(
        key=lambda item: (
            item[1]["transition_sequence"],
            item[0],
        )
    )
    sequences = [item[1]["transition_sequence"] for item in ordered]
    if len(sequences) != len(set(sequences)):
        raise OSError("Duplicate module-completion transition sequence")
    return ordered


class CampaignManager:
    """Manages campaign state and inter-module continuity"""
    
    def __init__(self, *, wait_callback=None):
        """Initialize campaign manager"""
        self.campaign_file = "modules/campaign.json"
        self.summaries_dir = "modules/campaign_summaries"
        # No raw OpenAI client: all API calls route through api_client.create_completion()
        # per the multi-provider migration. A direct OpenAI(api_key=...) here crashed at
        # construction for Gemini/LM Studio users with no OPENAI_API_KEY (it was never used).

        # Ensure directories exist
        os.makedirs(self.summaries_dir, exist_ok=True)
        self.archives_dir = "modules/campaign_archives"
        os.makedirs(self.archives_dir, exist_ok=True)
        
        # Load or create campaign state
        self.campaign_data = self._load_campaign_data(wait_callback=wait_callback)

        # Callers may opt in to module refresh; construction only loads state
        # and resolves an interrupted campaign-completion journal when present.
        self.party_tracker_data = None
    
    def _load_campaign_data(self, *, wait_callback=None) -> Dict[str, Any]:
        """Recover an interrupted completion, then load or initialize state."""
        campaign, _changed = mutate_campaign_state(
            self.campaign_file,
            lambda _campaign: False,
            summaries_dir=self.summaries_dir,
            archives_dir=self.archives_dir,
            fallback=_default_campaign_data(),
            write_if_missing=True,
            wait_callback=wait_callback,
        )
        return campaign
    
    def refresh_modules(self, priority_module=None):
        """Scan and integrate modules explicitly, then sync campaign availability.

        ``priority_module`` (the party's module) is integrated first. The
        result's ``import_required`` lists modules left unjoined while their
        ids collide with a registered module: they may have been played, or
        the import failed or its checks could not be finished
        (``refused_because``); ``imported`` lists the unplayed ones joined by
        renumbering; ``not_joined`` lists the installed ones publication
        refused or could not prove, with the reason and a typed ``cause``
        (#586, #613, #608), or the waiting ones a scan blocked by
        INDETERMINATE lifecycle recovery did not check (#638).
        """
        with module_refresh_lock() as acquired:
            if not acquired:
                # Keep the reported skip: the next scan joins these modules (#1108).
                return {
                    "success": False,
                    "newly_integrated": [],
                    "import_required": [],
                    "imported": [],
                    "not_joined": [],
                    "available_modules": self.campaign_data.get("availableModules", []),
                    "error": "module_refresh_lock_timeout",
                }
            try:
                expected_lifecycle_epoch = _load_campaign_lifecycle_epoch(
                    self.campaign_file
                )
                from utils.module_lifecycle import (
                    ModuleLifecycleStore,
                    RecoveryStatus,
                )

                # P2a: lifecycle recovery is advisory here too. Do not abort the
                # refresh over an INDETERMINATE classification -- inert residue
                # must not block module integration. (Startup calls this once,
                # after reconcile_campaign_state.)
                lifecycle_recovery = ModuleLifecycleStore("modules").recover()
                if lifecycle_recovery.status is RecoveryStatus.INDETERMINATE:
                    warning(
                        "Managed module lifecycle recovery indeterminate; "
                        f"proceeding with refresh: {lifecycle_recovery.reason}",
                        category="module_management",
                    )
                from core.generators.module_stitcher import get_module_stitcher

                stitcher = get_module_stitcher()
                newly_integrated = stitcher.scan_and_integrate_new_modules(
                    priority_module=priority_module
                )

                self.party_tracker_data = safe_json_load("party_tracker.json")
                if self.party_tracker_data and newly_integrated:
                    updated_loc = self.party_tracker_data.get("worldConditions", {}).get("currentLocationId", "Unknown")
                    info(
                        f"INITIALIZATION: Reloaded party tracker after integration. Location: {updated_loc}",
                        category="module_loading",
                    )

                world_registry = stitcher.world_registry
                if world_registry and "modules" in world_registry:
                    # Only joined modules are offered (#720); a bare stub
                    # names a module whose joining was refused or not done.
                    world_modules = {
                        name
                        for name in world_registry["modules"]
                        if stitcher.is_joined_registry_module(world_registry, name)
                    }
                    merge_result = {
                        "missing_modules": set(),
                        "lifecycle_changed": False,
                    }

                    def merge_modules(campaign):
                        if _load_campaign_lifecycle_epoch(
                            self.campaign_file
                        ) != expected_lifecycle_epoch:
                            merge_result["lifecycle_changed"] = True
                            return False
                        available = campaign.get("availableModules")
                        if not isinstance(available, list):
                            available = []
                        # Keep the listed order and append new names sorted,
                        # so the list does not follow the hash seed (#761).
                        # An exact repeat is still written once.
                        current_available = list(dict.fromkeys(available))
                        missing_modules = world_modules - set(current_available)
                        merge_result["missing_modules"] = missing_modules
                        all_updates = set(newly_integrated) | missing_modules
                        if not all_updates:
                            return False
                        for name in sorted(all_updates):
                            if name not in current_available:
                                current_available.append(name)
                        campaign["availableModules"] = current_available
                        campaign["lastUpdated"] = datetime.now().isoformat()
                        return True

                    self.campaign_data, _changed = mutate_campaign_state(
                        self.campaign_file,
                        merge_modules,
                        summaries_dir=self.summaries_dir,
                        archives_dir=self.archives_dir,
                        # A reset may delete the file while an older manager
                        # instance still carries the prior timeline in memory.
                        fallback=_default_campaign_data(),
                    )
                    missing_modules = merge_result["missing_modules"]

                    if merge_result["lifecycle_changed"]:
                        warning(
                            "Campaign lifecycle changed during module refresh; "
                            "availability sync deferred",
                            category="module_loading",
                        )

                    if newly_integrated:
                        info(
                            f"INITIALIZATION: Integrated {len(newly_integrated)} new modules: {', '.join(newly_integrated)}",
                            category="module_loading",
                        )
                    if missing_modules:
                        info(
                            f"INITIALIZATION: Synced {len(missing_modules)} existing modules: {', '.join(missing_modules)}",
                            category="module_loading",
                        )

                return {
                    "success": True,
                    "newly_integrated": list(newly_integrated),
                    "import_required": list(stitcher.import_required),
                    "imported": list(stitcher.imported),
                    "not_joined": list(stitcher.not_joined),
                    "available_modules": self.campaign_data.get("availableModules", []),
                }
            except Exception as e:
                # Best-effort rollback on failure during refresh commit.
                try:
                    recover_incomplete_refresh_commit()
                except Exception:
                    pass
                warning(f"INITIALIZATION: Failed to scan for new modules: {e}", category="module_loading")
                return {
                    "success": False,
                    "newly_integrated": [],
                    "import_required": [],
                    "imported": [],
                    "not_joined": [],
                    "available_modules": self.campaign_data.get("availableModules", []),
                    "error": str(e),
                }

    def refresh_modules_async(self, max_seconds: int = 3):
        """Run refresh with a bounded wait; return quickly on timeout."""
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self.refresh_modules)
        try:
            return future.result(timeout=max_seconds)
        except FuturesTimeoutError:
            future.cancel()
            return {
                "success": False,
                "newly_integrated": [],
                "import_required": [],
                "imported": [],
                "not_joined": [],
                "available_modules": self.campaign_data.get("availableModules", []),
                "error": "refresh_timeout",
            }
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    
    def get_campaign_context(self) -> str:
        """Get campaign context for AI conversations"""
        context_parts = []
        
        # Campaign overview
        context_parts.append(f"CAMPAIGN: {self.campaign_data['campaignName']}")
        context_parts.append(f"Current Module: {self.campaign_data['currentModule']}")
        
        # Hubs
        if self.campaign_data['hubs']:
            context_parts.append("\nESTABLISHED HUBS:")
            for hub_name, hub_data in self.campaign_data['hubs'].items():
                context_parts.append(f"- {hub_name}: {hub_data}")
        
        # Completed modules summary
        if self.campaign_data['completedModules']:
            context_parts.append("\nPREVIOUS ADVENTURES:")
            for module in self.campaign_data['completedModules']:
                summary = self._load_module_summary(module)
                if summary:
                    context_parts.append(f"\n{module}: {summary.get('summary', 'No summary available')}")
        
        # Relationships
        if self.campaign_data['relationships']:
            context_parts.append("\nKEY RELATIONSHIPS:")
            for name, status in self.campaign_data['relationships'].items():
                context_parts.append(f"- {name}: {status}")
        
        # Artifacts
        if self.campaign_data['artifacts']:
            context_parts.append("\nIMPORTANT ARTIFACTS:")
            for artifact, data in self.campaign_data['artifacts'].items():
                context_parts.append(f"- {artifact}: {data}")
        
        # World State
        if self.campaign_data['worldState']:
            context_parts.append("\nWORLD STATE:")
            for key, value in self.campaign_data['worldState'].items():
                context_parts.append(f"- {key}: {value}")
        
        # Build context string
        context = "\n".join(context_parts)
        return context
    
    def _load_module_summaries(self, module_name: str) -> List[Dict[str, Any]]:
        """Load ALL module summaries for a given module (supports multiple visits)"""
        import glob
        
        summaries = []
        pattern = os.path.join(self.summaries_dir, f"{module_name}_summary_*.json")
        summary_files = glob.glob(pattern)
        
        # Sort by sequence number
        summary_files.sort(key=lambda x: self._extract_sequence_number(x))
        
        for summary_file in summary_files:
            try:
                summary = safe_json_load(summary_file)
                if summary:
                    summaries.append(summary)
            except Exception as e:
                warning(f"FILE_OP: Failed to load summary {summary_file}: {e}", category="file_operations")
        
        return summaries
    
    def _extract_sequence_number(self, file_path: str) -> int:
        """Extract sequence number from filename"""
        import re
        filename = os.path.basename(file_path)
        match = re.search(r'_(\d+)\.json$', filename)
        return int(match.group(1)) if match else 0
    
    def check_module_completion(self, module_name: str) -> bool:
        """Check if module is complete based on module_plot.json"""
        try:
            # Get module plot file
            path_manager = ModulePathManager(module_name)
            plot_file = os.path.join(path_manager.module_dir, "module_plot.json")
            
            if not os.path.exists(plot_file):
                debug(f"FILE_OP: No module_plot.json found for {module_name}", category="file_operations")
                return False
            
            from utils import quest_record
            plot_data = quest_record.module_plot(module_name) or {}
            plot_points = plot_data.get('plotPoints', [])
            
            if not plot_points:
                return False
            
            # Find the final plot point (one with empty nextPoints)
            final_plot_point = None
            for point in plot_points:
                if not point.get('nextPoints', []):
                    final_plot_point = point
                    break
            
            if final_plot_point:
                return final_plot_point.get('status') == 'completed'
            
            # Fallback: Check if all plot points are completed
            return all(point.get('status') == 'completed' for point in plot_points)
            
        except Exception as e:
            error(f"FAILURE: Error checking module completion for {module_name}", exception=e, category="module_loading")
            return False
    
    @staticmethod
    def _apply_party_tracker_updates(
        party_tracker_data: Dict[str, Any],
        updates: Dict[str, Any],
    ) -> Dict[str, Any]:
        updated = copy.deepcopy(party_tracker_data)
        for key, value in updates.items():
            if key in {
                "currentLocationId",
                "currentLocation",
                "currentAreaId",
                "currentArea",
            }:
                world = updated.setdefault("worldConditions", {})
                if not isinstance(world, dict):
                    raise OSError("party_tracker worldConditions is invalid")
                world[key] = copy.deepcopy(value)
            else:
                updated[key] = copy.deepcopy(value)
        return updated

    @staticmethod
    def _apply_opening_conditions(party: Dict[str, Any], to_module: str) -> None:
        """#2074 (D-2074-1): entering a module sets its declared opening
        weather and political climate (party_tracker_BU.json, read as the
        new-game start reads it); unknown ("") when it declares none. Never
        the values of the module just left. Called only where the party's
        module is switched, so a resumed switch settles the same way."""
        try:
            built = safe_json_load(os.path.join(
                ModulePathManager(to_module).module_dir, "party_tracker_BU.json"
            ), quiet=True)
        except (OSError, ValueError, RecursionError):
            built = None
        built = built.get("worldConditions") if isinstance(built, dict) else None
        built = built if isinstance(built, dict) else {}
        keys = ("weather", "politicalClimate")
        declared = all(isinstance(built.get(key), str) and built[key].strip() for key in keys)
        world = party.get("worldConditions")
        if isinstance(world, dict):
            world.update({key: built[key] if declared else "" for key in keys})

    def publish_party_module_transition(
        self,
        module_name: str,
        to_module: str,
        updates: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        completion_id: str,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Atomically order intent preparation before a fresh party switch."""
        module_name = _normalize_module_name(module_name)
        to_module = _normalize_module_name(to_module)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion transitions require a completion_id")
        with _visible_transition_lock("new_adventure"):
            persisted = safe_json_load("party_tracker.json")
            if not isinstance(persisted, dict):
                raise OSError("Cannot load party tracker for module transition")
            persisted_module = persisted.get("module")
            if persisted_module != module_name:
                if persisted_module == to_module:
                    paths = _module_completion_paths(
                        self.campaign_file,
                        self.summaries_dir,
                        module_name,
                    )
                    intent_path = _completion_intent_path(
                        paths,
                        module_name,
                        completion_id,
                    )
                    with path_transaction_lock(
                        paths["lock_target"],
                        suffix=".completion.lock",
                    ), _campaign_transaction_lock(self.campaign_file):
                        intent = _load_completion_intent(
                            intent_path,
                            self.campaign_file,
                            self.summaries_dir,
                        )
                        receipt = _load_completion_receipt(
                            paths,
                            module_name,
                            completion_id,
                        )
                        if receipt is not None:
                            _validate_receipt_committed_projection(
                                paths,
                                module_name,
                                self.campaign_file,
                                receipt,
                            )
                    if intent is not None or receipt is not None:
                        original = (
                            copy.deepcopy(intent["party_tracker_data"])
                            if intent is not None
                            else copy.deepcopy(persisted)
                        )
                        return original, copy.deepcopy(persisted)
                raise OSError(
                    "Party module changed before transition publication"
                )
            # U2 backstop for every caller (the root path, the transition
            # actions, the legacy updatePartyTracker, a host's own switch):
            # never move the party out of a live fight. Fail-open on an
            # unreadable encounter file, as staging.
            from core.managers.combat_state import live_encounter_id
            if live_encounter_id(persisted):
                raise OSError("cross-module travel while a fight is live")
            original = copy.deepcopy(persisted)
            self.stage_module_completion_intent(
                module_name,
                to_module,
                original,
                conversation_history,
                completion_id,
            )
            updated = self._apply_party_tracker_updates(persisted, updates)
            if updated.get("module") != to_module:
                raise OSError("Party transition update has wrong destination")
            self._apply_opening_conditions(updated, to_module)
            safe_json_dump(updated, "party_tracker.json")
            self.mark_module_completion_intent_ready(
                module_name,
                completion_id,
                conversation_history=conversation_history,
            )
            _update_npc_module_lifecycle_best_effort(updated, completion_id)
            return original, updated

    def publish_location_module_transition(
        self,
        module_name: str,
        to_module: str,
        conversation_history: List[Dict[str, Any]],
        completion_id: str,
        transition_callable: Callable[[], Any],
    ) -> Tuple[Any, Optional[Dict[str, Any]]]:
        """Run the location write between prepared and ready intent states."""
        module_name = _normalize_module_name(module_name)
        to_module = _normalize_module_name(to_module)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion transitions require a completion_id")
        with _visible_transition_lock("new_adventure"):
            persisted = safe_json_load("party_tracker.json")
            if (
                not isinstance(persisted, dict)
                or persisted.get("module") != module_name
            ):
                raise OSError(
                    "Party module changed before location transition"
                )
            self.stage_module_completion_intent(
                module_name,
                to_module,
                persisted,
                conversation_history,
                completion_id,
                publication_kind="location",
            )
            try:
                transition_result = transition_callable()
            except ReadOnlySaveStop:
                # Keep the stop's type and write nothing more: the prepared
                # intent stays for the next start's recovery (issue #654).
                raise
            except BaseException as transition_exc:
                current = safe_json_load("party_tracker.json")
                if current == persisted:
                    self._cancel_prepared_module_completion_intent(
                        module_name,
                        completion_id,
                    )
                    raise
                raise OSError(
                    "Location transition failed after partially changing party state"
                ) from transition_exc
            if not transition_result:
                current = safe_json_load("party_tracker.json")
                if current != persisted:
                    raise OSError(
                        "Location transition returned false after changing party state"
                    )
                self._cancel_prepared_module_completion_intent(
                    module_name,
                    completion_id,
                )
                return transition_result, None
            updated = safe_json_load("party_tracker.json")
            if (
                not isinstance(updated, dict)
                or updated.get("module") != module_name
            ):
                raise OSError(
                    "Location transition produced an unexpected party module"
                )
            prior_location = persisted.get("worldConditions", {}).get(
                "currentLocationId"
            )
            updated_location = updated.get("worldConditions", {}).get(
                "currentLocationId"
            )
            if (
                not isinstance(updated_location, str)
                or not updated_location
                or updated_location == prior_location
            ):
                if updated == persisted:
                    self._cancel_prepared_module_completion_intent(
                        module_name,
                        completion_id,
                    )
                raise OSError(
                    "Location transition reported success without changing location"
                )
            resolved_destination = self.get_module_from_location(
                updated_location
            )
            if resolved_destination != to_module:
                raise OSError(
                    "Location transition did not persist a destination-module location"
                )
            updated["module"] = to_module
            self._apply_opening_conditions(updated, to_module)
            safe_json_dump(updated, "party_tracker.json")
            self.mark_module_completion_intent_ready(
                module_name,
                completion_id,
                conversation_history=conversation_history,
            )
            _update_npc_module_lifecycle_best_effort(updated, completion_id)
            return transition_result, updated

    def _cancel_prepared_module_completion_intent(
        self,
        module_name: str,
        completion_id: str,
    ) -> None:
        """Cancel only a proven no-op transition before party publication."""
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        intent_path = _completion_intent_path(
            paths,
            module_name,
            completion_id,
        )
        with path_transaction_lock(
            paths["lock_target"], suffix=".completion.lock"
        ), _campaign_transaction_lock(self.campaign_file):
            intent = _load_completion_intent(
                intent_path,
                self.campaign_file,
                self.summaries_dir,
            )
            if intent is None:
                return
            if intent.get("status") != "prepared":
                raise OSError("Refusing to cancel a ready completion intent")
            if _load_completion_receipt(
                paths,
                module_name,
                completion_id,
            ) is not None:
                raise OSError("Refusing to cancel a receipt-backed intent")
            _durable_remove(intent_path)

    def get_module_completion_publication_state(
        self,
        module_name: str,
        completion_id: str,
    ) -> str:
        """Return prepared, ready, committed, or absent for a transition."""
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion transitions require a completion_id")
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        intent_path = _completion_intent_path(
            paths,
            module_name,
            completion_id,
        )
        with _visible_transition_lock("finished_adventure"), path_transaction_lock(
            paths["lock_target"], suffix=".completion.lock"
        ), _campaign_transaction_lock(self.campaign_file):
            intent = _load_completion_intent(
                intent_path,
                self.campaign_file,
                self.summaries_dir,
            )
            if intent is not None:
                return intent["status"]
            receipt = _load_completion_receipt(
                paths,
                module_name,
                completion_id,
            )
            if receipt is not None:
                _validate_receipt_committed_projection(
                    paths,
                    module_name,
                    self.campaign_file,
                    receipt,
                )
                return "committed"
            return "absent"

    def stage_module_completion_intent(
        self,
        module_name: str,
        to_module: str,
        party_tracker_data: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        completion_id: str,
        publication_kind: str = "party",
    ) -> Dict[str, Any]:
        """Durably prepare completion before the party module can switch."""
        module_name = _normalize_module_name(module_name)
        to_module = _normalize_module_name(to_module)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion intents require a completion_id")
        if module_name == to_module:
            raise ValueError("completion intent requires distinct modules")
        if not isinstance(party_tracker_data, dict):
            raise ValueError("party_tracker_data must be an object")
        if not isinstance(conversation_history, list):
            raise ValueError("conversation_history must be a list")
        if publication_kind not in {"party", "location"}:
            raise ValueError("Unsupported completion intent publication kind")
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        intent_path = _completion_intent_path(
            paths,
            module_name,
            completion_id,
        )
        with _visible_transition_lock("finished_adventure"), path_transaction_lock(
            paths["lock_target"],
            suffix=".completion.lock",
        ), _campaign_transaction_lock(self.campaign_file):
            existing = _load_completion_intent(
                intent_path,
                self.campaign_file,
                self.summaries_dir,
            )
            if existing is not None:
                if (
                    existing.get("to_module") != to_module
                    or existing.get("publication_kind") != publication_kind
                ):
                    raise OSError(
                        "Completion intent ID was reused for another transition"
                    )
                return copy.deepcopy(existing)
            receipt = _load_completion_receipt(
                paths,
                module_name,
                completion_id,
            )
            if receipt is not None:
                _validate_receipt_committed_projection(
                    paths,
                    module_name,
                    self.campaign_file,
                    receipt,
                )
                return {
                    "status": "committed",
                    "module_name": module_name,
                    "to_module": to_module,
                    "completion_id": completion_id,
                }
            intent = {
                "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
                "operation": "module_transition_completion",
                "status": "prepared",
                "campaign_path": os.path.abspath(
                    os.path.normpath(self.campaign_file)
                ),
                "module_name": module_name,
                "to_module": to_module,
                "completion_id": completion_id,
                "publication_kind": publication_kind,
                "transition_sequence": (
                    _next_completion_intent_sequence_locked(
                        self.campaign_file
                    )
                ),
                "party_tracker_data": copy.deepcopy(party_tracker_data),
                "conversation_history": copy.deepcopy(conversation_history),
                "created_at": datetime.now().isoformat(),
            }
            _durable_write_json(intent_path, intent)
            return copy.deepcopy(intent)

    def mark_module_completion_intent_ready(
        self,
        module_name: str,
        completion_id: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Publish that the corresponding party-module switch committed."""
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion intents require a completion_id")
        if conversation_history is not None and not isinstance(
            conversation_history, list
        ):
            raise ValueError("conversation_history must be a list")
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        intent_path = _completion_intent_path(
            paths,
            module_name,
            completion_id,
        )
        with _visible_transition_lock("finished_adventure"), path_transaction_lock(
            paths["lock_target"], suffix=".completion.lock"
        ), _campaign_transaction_lock(self.campaign_file):
            intent = _load_completion_intent(
                intent_path,
                self.campaign_file,
                self.summaries_dir,
            )
            if intent is None:
                receipt = _load_completion_receipt(
                    paths,
                    module_name,
                    completion_id,
                )
                if receipt is None:
                    raise OSError("Module-completion intent disappeared")
                _validate_receipt_committed_projection(
                    paths,
                    module_name,
                    self.campaign_file,
                    receipt,
                )
                return {
                    "status": "committed",
                    "module_name": module_name,
                    "completion_id": completion_id,
                }
            persisted_party = safe_json_load("party_tracker.json")
            if (
                not isinstance(persisted_party, dict)
                or persisted_party.get("module") != intent["to_module"]
            ):
                raise OSError(
                    "Cannot ready completion intent before party module switch"
                )
            intent["status"] = "ready"
            intent["ready_at"] = datetime.now().isoformat()
            if conversation_history is not None:
                intent["conversation_history"] = copy.deepcopy(
                    conversation_history
                )
            _durable_write_json(intent_path, intent)
            return copy.deepcopy(intent)

    def complete_staged_module_completion(
        self,
        module_name: str,
        completion_id: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        _expected_lifecycle_epoch: Any = _LIFECYCLE_EPOCH_UNSET,
    ) -> Optional[Dict[str, Any]]:
        """Drain one durable intent; retain it until receipt-backed success."""
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        if completion_id is None:
            raise ValueError("completion intents require a completion_id")
        if conversation_history is not None and not isinstance(
            conversation_history, list
        ):
            raise ValueError("conversation_history must be a list")
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        intent_path = _completion_intent_path(
            paths,
            module_name,
            completion_id,
        )
        with _visible_transition_lock("finished_adventure"), path_transaction_lock(
            paths["lock_target"], suffix=".completion.lock"
        ), _campaign_transaction_lock(self.campaign_file):
            lifecycle_epoch = _load_campaign_lifecycle_epoch(self.campaign_file)
            if (_expected_lifecycle_epoch is not _LIFECYCLE_EPOCH_UNSET
                    and lifecycle_epoch != _expected_lifecycle_epoch):
                raise LiveProviderSuperseded(
                    "Campaign timeline changed before staged completion"
                )
            intent = _load_completion_intent(
                intent_path,
                self.campaign_file,
                self.summaries_dir,
            )
            if intent is None:
                receipt = _load_completion_receipt(
                    paths,
                    module_name,
                    completion_id,
                )
                if receipt is not None:
                    _validate_receipt_committed_projection(
                        paths,
                        module_name,
                        self.campaign_file,
                        receipt,
                    )
                return (
                    copy.deepcopy(receipt["result"])
                    if receipt is not None
                    else None
                )
            ordered_intents = _ordered_completion_intents(
                self.campaign_file,
                self.summaries_dir,
            )
            if not ordered_intents:
                raise OSError("Module-completion intent queue disappeared")
            oldest_path = ordered_intents[0][0]
            if os.path.abspath(os.path.normpath(oldest_path)) != os.path.abspath(
                os.path.normpath(intent_path)
            ):
                # A later targeted worker must not overtake an earlier
                # transition. Preserve its freshest bounded history now; the
                # oldest-first drain will use it when this intent reaches the
                # head of the queue.
                if conversation_history is not None:
                    intent["conversation_history"] = copy.deepcopy(
                        conversation_history
                    )
                    _durable_write_json(intent_path, intent)
                return None
            if intent["status"] == "prepared":
                persisted_party = safe_json_load("party_tracker.json")
                if not isinstance(persisted_party, dict):
                    raise OSError(
                        "Cannot reconcile prepared completion intent without party state"
                    )
                persisted_module = persisted_party.get("module")
                if persisted_module == intent["module_name"]:
                    if intent["publication_kind"] == "party":
                        # updatePartyTracker publishes all requested fields,
                        # including module, in one atomic file replacement.
                        # If module is still the source, that publication did
                        # not land; unrelated party/effect writes may safely
                        # have advanced other fields meanwhile.
                        _durable_remove(intent_path)
                        return None
                    source_location_id = intent["party_tracker_data"].get(
                        "worldConditions", {}
                    ).get("currentLocationId")
                    location_id = persisted_party.get(
                        "worldConditions", {}
                    ).get("currentLocationId")
                    if location_id == source_location_id:
                        _durable_remove(intent_path)
                        return None
                    detected_module = self.get_module_from_location(location_id)
                    if detected_module != intent["to_module"]:
                        raise OSError(
                            "Prepared completion intent found mixed source state"
                        )
                    repaired_party = copy.deepcopy(persisted_party)
                    repaired_party["module"] = intent["to_module"]
                    self._apply_opening_conditions(repaired_party, intent["to_module"])
                    safe_json_dump(repaired_party, "party_tracker.json")
                    _update_npc_module_lifecycle_best_effort(
                        repaired_party, intent.get("completion_id", "")
                    )
                    persisted_module = intent["to_module"]
                if persisted_module != intent["to_module"]:
                    next_intent = (
                        ordered_intents[1][1]
                        if len(ordered_intents) > 1
                        else None
                    )
                    superseded = (
                        isinstance(next_intent, dict)
                        and next_intent.get("status") == "ready"
                        and next_intent.get("module_name")
                        == intent["module_name"]
                        and (
                            intent["publication_kind"] == "party"
                            or next_intent.get(
                                "party_tracker_data", {}
                            ).get("worldConditions", {}).get(
                                "currentLocationId"
                            )
                            == intent["party_tracker_data"].get(
                                "worldConditions", {}
                            ).get("currentLocationId")
                        )
                    )
                    continued_chain = (
                        isinstance(next_intent, dict)
                        and next_intent.get("status") == "ready"
                        and next_intent.get("module_name")
                        == intent["to_module"]
                        and next_intent.get("party_tracker_data", {}).get(
                            "module"
                        )
                        == intent["to_module"]
                    )
                    if superseded:
                        # The earlier publisher died after prepare but before
                        # changing party state. A later ready transition from
                        # the byte-identical source snapshot is durable proof
                        # that this prepare was superseded without taking
                        # effect, even if a longer ready chain has since moved
                        # the living party again.
                        _durable_remove(intent_path)
                        return None
                    if not continued_chain:
                        raise OSError(
                            "Prepared completion intent found a third party module state"
                        )
                intent["status"] = "ready"
                intent["ready_at"] = datetime.now().isoformat()
            if conversation_history is not None:
                intent["conversation_history"] = copy.deepcopy(
                    conversation_history
                )
            _durable_write_json(intent_path, intent)
            party_snapshot = copy.deepcopy(intent["party_tracker_data"])
            intent_history = copy.deepcopy(intent["conversation_history"])

        result = self.complete_module(
            module_name,
            party_snapshot,
            intent_history,
            completion_id=completion_id,
            _expected_lifecycle_epoch=lifecycle_epoch,
        )

        with _visible_transition_lock("finished_adventure"), path_transaction_lock(
            paths["lock_target"],
            suffix=".completion.lock",
        ), _campaign_transaction_lock(self.campaign_file):
            if _load_campaign_lifecycle_epoch(self.campaign_file) != lifecycle_epoch:
                raise LiveProviderSuperseded(
                    "Campaign timeline changed before completion intent cleanup"
                )
            receipt = _load_completion_receipt(
                paths,
                module_name,
                completion_id,
            )
            if receipt is None or receipt["result"] != result:
                raise OSError(
                    "Module completion returned without its durable receipt"
                )
            _validate_receipt_committed_projection(
                paths,
                module_name,
                self.campaign_file,
                receipt,
            )
            _durable_remove(intent_path)
        return result

    def drain_module_completion_intents(self, *, wait_callback=None, bounded=False) -> Dict[str, Any]:
        """Drain transitions oldest-first; stop before any failed boundary.

        With ``bounded`` (S8 R7, a turn step) the queue read waits for the
        transition fence at most the bound; when it stays busy the outcome
        has "busy": True and nothing was read or started, so every intent
        stays on disk for the next drain."""
        from utils.transient_filesystem import is_transient_filesystem_error
        outcome = {
            "completed": [],
            "cancelled": [],
            "blocked": [],
            "failed": [],
        }
        with (
            _bounded_transition_lock() if bounded
            else _party_module_transition_lock(wait_callback=wait_callback)
        ) as fence_held:
            if fence_held is None:
                # S8 R7: the fence stayed busy; nothing was read or started.
                outcome["busy"] = True
                return outcome
            with _campaign_transaction_lock(
                self.campaign_file, wait_callback=wait_callback,
            ):
                try:
                    lifecycle_epoch = _load_campaign_lifecycle_epoch(self.campaign_file)
                    ordered_intents = _ordered_completion_intents(
                        self.campaign_file,
                        self.summaries_dir,
                    )
                except LiveProviderSuperseded:
                    raise
                except Exception as exc:
                    if is_transient_filesystem_error(exc):
                        raise
                    outcome["failed"].append(
                        {
                            "path": os.path.join(
                                _campaign_completion_metadata_dir(
                                    self.campaign_file
                                ),
                                "intents",
                            ),
                            "error": str(exc),
                        }
                    )
                    error(
                        "FAILURE: Could not load ordered module-completion queue",
                        exception=exc,
                        category="module_management",
                    )
                    return outcome

        # Each entry rechecks head-of-queue and captured timeline under its
        # prepare lock. Never keep the queue snapshot lock across generation.
        for intent_path, intent in ordered_intents:
            try:
                result = self.complete_staged_module_completion(
                    intent["module_name"],
                    intent["completion_id"],
                    _expected_lifecycle_epoch=lifecycle_epoch,
                )
                if result is None:
                    if os.path.exists(intent_path):
                        outcome["blocked"].append(intent["completion_id"])
                        break
                    outcome["cancelled"].append(intent["completion_id"])
                else:
                    outcome["completed"].append(intent["completion_id"])
            except LiveProviderSuperseded:
                raise
            except Exception as exc:
                if is_transient_filesystem_error(exc):
                    raise
                outcome["failed"].append({"path": intent_path, "error": str(exc)})
                error(
                    "FAILURE: Could not drain module completion intent "
                    f"{intent_path}",
                    exception=exc,
                    category="module_management",
                )
                break
        return outcome

    @_completion_execution_authority()
    def complete_module(
        self,
        module_name: str,
        party_tracker_data: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        completion_id: Optional[str] = None,
        _expected_lifecycle_epoch: Any = _LIFECYCLE_EPOCH_UNSET,
    ) -> Dict[str, Any]:
        """Complete one module once, even across concurrent worker processes."""
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        if _expected_lifecycle_epoch is _LIFECYCLE_EPOCH_UNSET:
            with _campaign_transaction_lock(self.campaign_file):
                expected_lifecycle_epoch = _load_campaign_lifecycle_epoch(
                    self.campaign_file
                )
        else:
            expected_lifecycle_epoch = _expected_lifecycle_epoch
        key = _module_completion_key(
            self.campaign_file,
            module_name,
            completion_id,
        )
        completion_paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        pre_lock_snapshot = _completion_snapshot(
            completion_paths,
            module_name,
        )
        # Capture before publishing a joinable flight: a follower may already
        # own the party lock, so the leader must not need it to capture inputs.
        # These copies are request inputs, never additional recovery state.
        with _visible_transition_lock("finished_adventure"), _campaign_transaction_lock(self.campaign_file):
            if _load_campaign_lifecycle_epoch(self.campaign_file) != expected_lifecycle_epoch:
                raise LiveProviderSuperseded(
                    "Campaign timeline changed before completion input capture"
                )
            party_snapshot = copy.deepcopy(party_tracker_data)
            history_snapshot = copy.deepcopy(conversation_history)
            plot_snapshot = copy.deepcopy(self._load_module_plot_data(module_name))
        flight, is_leader, joined_result = _claim_completion_flight(
            key, self.campaign_file, expected_lifecycle_epoch,
        )
        completion = flight["future"]

        if not is_leader:
            result = copy.deepcopy(joined_result)
            # The leader can finish immediately before a restore/reset wins
            # the lifecycle boundary. A joined caller must re-linearize its
            # own return rather than blindly returning the Future payload from
            # an earlier timeline.
            with _campaign_transaction_lock(self.campaign_file):
                if _load_campaign_lifecycle_epoch(
                    self.campaign_file
                ) != expected_lifecycle_epoch:
                    raise LiveProviderSuperseded(
                        "Campaign timeline changed during module completion"
                    )
                receipt = _load_completion_receipt(
                    completion_paths,
                    module_name,
                    completion_id,
                )
                if completion_id is not None:
                    if receipt is None or receipt.get("result") != result:
                        raise OSError(
                            "Joined completion lost its durable receipt"
                        )
                    projection_receipt = receipt
                else:
                    projection_receipt = {
                        "result": result,
                        "summary_fingerprint": _json_fingerprint(result),
                    }
                _validate_receipt_committed_projection(
                    completion_paths,
                    module_name,
                    self.campaign_file,
                    projection_receipt,
                )
                persisted_campaign = _load_json_dict(self.campaign_file)
                if persisted_campaign is not None:
                    self.campaign_data = persisted_campaign
                return result

        try:
            from utils.capture.live_provider_call import (
                _check_live_authority, _interruptible_wait, get_live_provider_scope,
                _wait_for_live_authority,
            )
            scope = get_live_provider_scope()

            def current():
                return _load_campaign_lifecycle_epoch(self.campaign_file) == expected_lifecycle_epoch

            while True:
                try:
                    _check_live_authority(scope, current)
                except OSError:
                    _interruptible_wait(0.25, scope, "Checking the campaign record...",
                                        authority_check=current)
                    continue
                try:
                    result = self._complete_module_once(
                        module_name,
                        party_snapshot,
                        history_snapshot,
                        completion_paths=completion_paths,
                        pre_lock_snapshot=pre_lock_snapshot,
                        completion_id=completion_id,
                        expected_lifecycle_epoch=expected_lifecycle_epoch,
                        _plot_data=plot_snapshot,
                        _producer_attempt=flight["attempt_id"],
                    )
                    break
                except _ModuleCompletionOwnerActive:
                    # _complete_module_once unwinds its short locks before
                    # this wait. Live/unknown work is followed, never stolen.
                    _interruptible_wait(0.25, scope, "Finishing the campaign record...",
                                        authority_check=current)
            # #311: the origin snapshot belongs to this completion, not the
            # destination. Provider work starts only after _complete_module_once
            # has released all commit locks, and ends before flight publication.
            from core.npc.relationship_store import record_store_health
            memory_scopes = ()
            try:
                from core.npc.episode_capture import consolidate_module_episodes
                from utils.capture.live_provider_call import open_advisory_scopes
                from utils.module_path_manager import ModulePathManager

                _wait_for_live_authority(scope, current)
                memory_scopes = open_advisory_scopes(
                    scope, "T108-module-%s" % module_name, 1,
                    completion_required=True,
                )
                if memory_scopes:
                    origin_party = copy.deepcopy(party_snapshot)
                    origin_party["module"] = module_name
                    consolidate_module_episodes(
                        copy.deepcopy(history_snapshot), origin_party,
                        path_manager=ModulePathManager(module_name),
                        module_visit=result["visitCount"],
                        player_name=(origin_party.get("partyMembers") or [""])[0],
                        advisory_scope=memory_scopes[0], authority_check=current,
                    )
                else:
                    _wait_for_live_authority(scope, current)
                    record_store_health(
                        "module_episode_scope_unavailable", detail=module_name,
                    )
                    warning("Module-final memory could not register its owner",
                            category="campaign_management")
            except (LiveProviderSuperseded, InvocationSupersededError):
                raise
            except Exception as memory_error:
                warning(f"Module-final memory failed: {memory_error}",
                        category="campaign_management")
                record_store_health("module_episode_failed", detail=str(memory_error))
            finally:
                for memory_scope in memory_scopes:
                    memory_scope.finish()
            from model_config import COMPANION_DIARY_ENABLED
            if COMPANION_DIARY_ENABLED:
                try:  # #1403: the diary runs on its own thread; any fault drops it
                    from core.npc import companion_diary
                    companion_diary.submit_module_final(
                        copy.deepcopy(history_snapshot), dict(party_snapshot, module=module_name), module_name)
                except Exception:
                    pass
        except BaseException as exc:
            completion.set_exception(exc)
            raise
        else:
            completion.set_result(copy.deepcopy(result))
            return result
        finally:
            try:
                _relinquish_completion_attempt(
                    self.campaign_file, completion_paths, module_name, "completion",
                    expected_lifecycle_epoch, flight["attempt_id"],
                )
            except Exception as exc:
                # Registry removal still proves this process's attempt stopped.
                # A locked/unreadable record is retained for normal recovery.
                warning(f"Could not relinquish module completion work: {exc}",
                        category="summary_building")
            with _MODULE_COMPLETION_FLIGHTS_GUARD:
                if _MODULE_COMPLETION_FLIGHTS.get(key) is flight:
                    del _MODULE_COMPLETION_FLIGHTS[key]

    def _complete_module_once(
        self,
        module_name: str,
        party_tracker_data: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        completion_paths: Optional[Dict[str, str]] = None,
        pre_lock_snapshot=None,
        completion_id: Optional[str] = None,
        expected_lifecycle_epoch: Optional[str] = None,
        _plot_data: Any = _SUMMARY_PLOT_UNSET,
        _producer_attempt: Optional[str] = None,
    ) -> Dict[str, Any]:
        module_name = _normalize_module_name(module_name)
        completion_id = _normalize_completion_id(completion_id)
        paths = completion_paths or _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        if pre_lock_snapshot is None:
            pre_lock_snapshot = _completion_snapshot(paths, module_name)
        producer = _completion_process_observation(os.getpid())
        if producer is None or not producer["alive"]:
            raise _ModuleCompletionOwnerActive()
        if not _producer_attempt:
            raise ValueError("Completion generation requires a registered attempt")
        producer = {**{key: producer[key] for key in ("backend", "pid", "created")},
                    "attempt_id": _producer_attempt}
        with ExitStack() as phase_locks:
            phase_locks.enter_context(_visible_transition_lock("finished_adventure"))
            phase_locks.enter_context(path_transaction_lock(
                paths["lock_target"], suffix=".completion.lock",
            ))
            # A worker for any module can recover a process that died while
            # holding the campaign-wide commit lock.  The per-module work
            # marker then distinguishes an orphan archive from a completed
            # transaction whose final cleanup was interrupted.
            with _campaign_transaction_lock(self.campaign_file):
                if _load_campaign_lifecycle_epoch(self.campaign_file) != expected_lifecycle_epoch:
                    raise LiveProviderSuperseded(
                        "Campaign timeline changed before completion recovery"
                    )
                recovery = _recover_campaign_completion_transaction_locked(
                    self.campaign_file,
                    self.summaries_dir,
                    self.archives_dir,
                )
                persisted_campaign = _load_json_dict(self.campaign_file)
                if persisted_campaign is not None:
                    self.campaign_data = persisted_campaign
                work_recovery = _recover_module_work_locked(
                    paths,
                    module_name,
                    self.archives_dir,
                    self.campaign_file,
                    resume_completion_id=completion_id,
                )

            # Receipt replay and legacy-overlap reuse are completion fast
            # paths, but they still cross the restore/reset lifecycle
            # boundary. Linearize their validation, snapshot, epoch check,
            # and return under the same campaign lock used by lifecycle work.
            with _campaign_transaction_lock(self.campaign_file):
                if _load_campaign_lifecycle_epoch(
                    self.campaign_file
                ) != expected_lifecycle_epoch:
                    raise LiveProviderSuperseded(
                        "Campaign timeline changed during module completion"
                    )
                receipt = _load_completion_receipt(
                    paths,
                    module_name,
                    completion_id,
                )
                if receipt is not None:
                    _validate_receipt_committed_projection(
                        paths,
                        module_name,
                        self.campaign_file,
                        receipt,
                    )
                    persisted_campaign = _load_json_dict(self.campaign_file)
                    if persisted_campaign is not None:
                        self.campaign_data = persisted_campaign
                    return copy.deepcopy(receipt["result"])

                post_lock_snapshot = _completion_snapshot(paths, module_name)
                (
                    pre_summary,
                    pre_pending,
                    pre_work,
                    pre_work_status,
                    pre_work_fp,
                    pre_visit_count,
                ) = pre_lock_snapshot
                post_summary = post_lock_snapshot[0]
                post_visit_count = post_lock_snapshot[5]
                observed_transaction_ids = {
                    value for value in (pre_pending, pre_work) if value
                }
                recovered_commit = (
                    isinstance(recovery, dict)
                    and recovery.get("status") == "rolled_forward"
                    and recovery.get("operation") == "completion"
                    and recovery.get("transaction_id")
                    in observed_transaction_ids
                ) or (
                    isinstance(work_recovery, dict)
                    and work_recovery.get("status") == "committed_cleanup"
                    and work_recovery.get("transaction_id")
                    in observed_transaction_ids
                )
                observed_committed_cleanup = (
                    pre_work_status == "committed"
                    and pre_work_fp is not None
                    and pre_work_fp == pre_summary == post_summary
                )
                visit_advanced = (
                    isinstance(post_visit_count, int)
                    and post_visit_count > (pre_visit_count or 0)
                )
                overlapping_commit = (
                    visit_advanced
                    or recovered_commit
                    or observed_committed_cleanup
                )
                if (
                    completion_id is None
                    and overlapping_commit
                    and not (
                        isinstance(recovery, dict)
                        and recovery.get("status") == "rolled_back"
                    )
                ):
                    committed = _load_committed_module_completion(
                        paths,
                        module_name,
                        self.campaign_file,
                    )
                    if committed is not None:
                        persisted_campaign = _load_json_dict(
                            self.campaign_file
                        )
                        if persisted_campaign is not None:
                            self.campaign_data = persisted_campaign
                        return copy.deepcopy(committed)

            info(
                f"STATE_CHANGE: Completing module: {module_name}",
                category="module_loading",
            )
            resumed_work = (
                work_recovery.get("work")
                if isinstance(work_recovery, dict)
                and work_recovery.get("status") == "resumable"
                else None
            )
            if isinstance(resumed_work, dict):
                work = resumed_work
                transaction_id = work["transaction_id"]
                archive_path = work["archive_path"]
                summary = copy.deepcopy(work.get("generated_summary"))
            else:
                transaction_id = uuid4().hex
                summary = None
                work = {
                    "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
                    "transaction_id": transaction_id,
                    "module_name": module_name,
                    "operation": "completion",
                    "status": "generating",
                    "completion_id": completion_id,
                    "archive_path": None,
                    "archive_fingerprint": None,
                    "started_at": datetime.now().isoformat(),
                }
                archive_path = None
            with _campaign_transaction_lock(self.campaign_file):
                if _load_campaign_lifecycle_epoch(self.campaign_file) != expected_lifecycle_epoch:
                    raise LiveProviderSuperseded(
                        "Campaign timeline changed before module completion began"
                    )
                if isinstance(resumed_work, dict):
                    if _read_completion_work_for_pending(
                        {**work, "work_path": paths["work"], "campaign_path": self.campaign_file},
                        work,
                    ) is None:
                        raise LiveProviderSuperseded("Completion resume lost its work record")
                work["ownership"] = {
                    "version": 1, "epoch": expected_lifecycle_epoch, "producer": producer,
                }
                _durable_write_json(paths["work"], work)
            try:
                if not isinstance(resumed_work, dict):
                    archive_result = self._archive_conversation_history(
                        module_name,
                        conversation_history,
                        completion_work_path=paths["work"],
                        completion_work=work,
                    )
                    if not archive_result:
                        raise OSError(
                            f"Could not durably archive conversation for {module_name}"
                        )
                    if isinstance(archive_result, str):
                        archive_path = os.path.abspath(
                            os.path.normpath(archive_result)
                        )
                        work["archive_path"] = archive_path
                        _checkpoint_completion_work(self.campaign_file, paths["work"], work)

                phase_locks.close()
                if not isinstance(summary, dict):
                    resume_t038_summary_text = work.get("t038_summary_text")

                    def checkpoint_t038(summary_text: str) -> None:
                        work["t038_summary_text"] = summary_text
                        work["t038_summary_fingerprint"] = _json_fingerprint(
                            summary_text
                        )
                        _checkpoint_completion_work(self.campaign_file, paths["work"], work)

                    summary = self._generate_module_summary(
                        module_name,
                        party_tracker_data,
                        conversation_history,
                        skip_archiving=True,
                        _resume_t038_summary_text=resume_t038_summary_text,
                        _t038_checkpoint=checkpoint_t038,
                        _plot_data=_plot_data,
                        _expected_lifecycle_epoch=expected_lifecycle_epoch,
                    )
                    # Persist the combined T038/T039 output immediately. A
                    # same-ID retry can resume locally after a crash; the
                    # irreducible gap between provider return and this write
                    # remains at-least-once external-call uncertainty.
                    work["generated_summary"] = copy.deepcopy(summary)
                    work["generated_summary_fingerprint"] = _json_fingerprint(
                        summary
                    )
                    _checkpoint_completion_work(self.campaign_file, paths["work"], work)

                phase_locks.enter_context(_visible_transition_lock("finished_adventure"))
                phase_locks.enter_context(path_transaction_lock(
                    paths["lock_target"], suffix=".completion.lock",
                ))
                with _campaign_transaction_lock(self.campaign_file):
                    if _load_campaign_lifecycle_epoch(
                        self.campaign_file
                    ) != expected_lifecycle_epoch:
                        raise LiveProviderSuperseded(
                            "Campaign timeline changed during module completion"
                        )
                    _recover_campaign_completion_transaction_locked(
                        self.campaign_file,
                        self.summaries_dir,
                        self.archives_dir,
                    )
                    visit_info = self._get_module_visit_info(module_name)
                    now = datetime.now().isoformat()
                    summary["visitCount"] = visit_info["visitCount"] + 1
                    summary["firstVisitDate"] = (
                        visit_info["firstVisitDate"] or now
                    )
                    summary["lastVisitDate"] = now
                    summary["sequenceNumber"] = 1
                    work["summary_fingerprint"] = _json_fingerprint(summary)
                    _checkpoint_completion_work(self.campaign_file, paths["work"], work)
                    self._commit_module_summary_locked(
                        module_name,
                        summary,
                        transaction_id=transaction_id,
                        archive_path=archive_path,
                        archive_fingerprint=work.get("archive_fingerprint"),
                        work_path=paths["work"],
                        completion_id=completion_id,
                        operation="completion",
                        expected_work=copy.deepcopy(work),
                        return_point=return_points.point_from_tracker(
                            party_tracker_data, module_name
                        ),
                    )
            except BaseException as completion_exc:
                try:
                    with _campaign_transaction_lock(self.campaign_file):
                        authority = {**work, "work_path": paths["work"],
                                     "campaign_path": self.campaign_file}
                        latest_work = _read_completion_work_for_pending(authority, work)
                        pending = _load_json_dict(paths["campaign_pending"])
                        if pending is None and os.path.exists(paths["campaign_pending"]):
                            raise OSError("Unreadable canonical pending commit during cleanup")
                        pending_owns_work = (
                            isinstance(pending, dict)
                            and pending.get("transaction_id") == transaction_id
                        )
                        if latest_work is not None and not pending_owns_work:
                            _remove_scoped_archive(
                                latest_work.get("archive_path"),
                                self.archives_dir,
                                module_name,
                                transaction_id,
                            )
                            _finish_completion_marker_cleanup(authority, work)
                except Exception as cleanup_exc:
                    # A local cleanup fault cannot turn accepted cancellation
                    # into an engine failure or a generated-summary fallback.
                    if isinstance(completion_exc, LiveProviderSuperseded):
                        raise completion_exc from cleanup_exc
                    raise
                raise

            # The summary, campaign projection, and optional receipt are now
            # committed.  Work-marker cleanup is best effort: if it fails,
            # the marker lets the next locked entry verify the receipt and
            # finish cleanup without deleting the committed archive.
            try:
                with _campaign_transaction_lock(self.campaign_file):
                    _finish_completion_marker_cleanup(
                        {**work, "work_path": paths["work"], "campaign_path": self.campaign_file},
                        work,
                    )
            except LiveProviderSuperseded:
                raise
            except Exception as cleanup_exc:
                warning(
                    "FILE_OP: Module completion committed but work-marker "
                    f"cleanup was deferred for {module_name}: {cleanup_exc}",
                    category="file_operations",
                )
            return summary

    def _commit_module_summary_locked(
        self,
        module_name: str,
        summary: Dict[str, Any],
        transaction_id: Optional[str] = None,
        archive_path: Optional[str] = None,
        archive_fingerprint: Optional[str] = None,
        work_path: Optional[str] = None,
        completion_id: Optional[str] = None,
        operation: str = "completion",
        expected_work: Optional[Dict[str, Any]] = None,
        return_point: Optional[Dict[str, str]] = None,
    ) -> None:
        """Crash-recoverably commit summary and campaign projection.

        return_point: where the party left module_name (utils.return_points),
        written to campaign.json returnPoints in this same transaction; None
        leaves the key as it is (a regeneration, or a tracker with no place)."""
        module_name = _normalize_module_name(module_name)
        paths = _module_completion_paths(
            self.campaign_file,
            self.summaries_dir,
            module_name,
        )
        summary_file = paths["summary"]
        campaign_file = os.path.abspath(os.path.normpath(self.campaign_file))
        pending_path = paths["campaign_pending"]
        transaction_id = transaction_id or uuid4().hex
        completion_id = _normalize_completion_id(completion_id)
        if operation not in {"completion", "regeneration"}:
            raise ValueError(f"Unsupported campaign completion operation {operation}")
        if completion_id is not None and operation != "completion":
            raise ValueError("Only completions may publish completion receipts")
        authority = {
            "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
            "operation": operation,
            "transaction_id": transaction_id,
            "module_name": module_name,
            "completion_id": completion_id,
            "campaign_path": campaign_file,
            "work_path": work_path,
        }
        if work_path and _read_completion_work_for_pending(authority, expected_work) is None:
            raise LiveProviderSuperseded("Completion commit no longer has its work record")
        _recover_campaign_completion_transaction_locked(
            self.campaign_file,
            self.summaries_dir,
            self.archives_dir,
        )
        if operation == "completion":
            _validate_module_archive(
                archive_path,
                self.archives_dir,
                module_name,
                archive_fingerprint,
                transaction_id,
            )
        elif archive_path is not None or archive_fingerprint is not None:
            raise ValueError("Regeneration may not publish a new archive")

        summary_existed = os.path.exists(summary_file)
        previous_summary = (
            _load_json_dict(summary_file) if summary_existed else None
        )
        campaign_existed = os.path.exists(campaign_file)
        previous_campaign = (
            _load_json_dict(campaign_file) if campaign_existed else None
        )
        if summary_existed and previous_summary is None:
            raise OSError(f"Could not snapshot module summary {summary_file}")
        if campaign_existed and previous_campaign is None:
            raise OSError(f"Could not snapshot campaign file {campaign_file}")

        receipt_path = _completion_receipt_path(paths, completion_id)
        receipt_existed = bool(receipt_path and os.path.exists(receipt_path))
        previous_receipt = (
            _load_json_dict(receipt_path) if receipt_existed and receipt_path else None
        )
        if receipt_existed and previous_receipt is None:
            raise OSError(f"Could not snapshot completion receipt {receipt_path}")
        if receipt_existed:
            raise OSError(
                f"Completion receipt already exists for {module_name}:{completion_id}"
            )
        persisted_campaign = previous_campaign
        if not isinstance(persisted_campaign, dict):
            persisted_campaign = copy.deepcopy(self.campaign_data)
        updated_campaign = copy.deepcopy(persisted_campaign)

        for field, default in (
            ("completedModules", []),
            ("availableModules", []),
            ("relationships", {}),
            ("artifacts", {}),
            ("hubs", {}),
            ("worldState", {}),
            (return_points.KEY, {}),
        ):
            if not isinstance(updated_campaign.get(field), type(default)):
                updated_campaign[field] = copy.deepcopy(default)

        # completedModules means visited and summarized: every crossing
        # completes the module it leaves (#747). Plot progress is tracked
        # separately.
        if module_name not in updated_campaign["completedModules"]:
            updated_campaign["completedModules"].append(module_name)
        # D-MODSWITCH-1: where the party left it, for a later return.
        if return_point is not None:
            return_points.record(updated_campaign, module_name, return_point)
        self._handle_module_completion_export(
            module_name,
            summary,
            campaign_data=updated_campaign,
        )
        self._update_available_modules(
            module_name,
            summary,
            campaign_data=updated_campaign,
        )
        updated_campaign["lastUpdated"] = datetime.now().isoformat()
        receipt_after = None
        if receipt_path is not None:
            receipt_after = {
                "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
                "operation": "completion",
                "transaction_id": transaction_id,
                "module_name": module_name,
                "completion_id": completion_id,
                "summary_fingerprint": _json_fingerprint(summary),
                "result": copy.deepcopy(summary),
                "committed_at": datetime.now().isoformat(),
            }
        pending = {
            **authority,
            "status": "staged",
            "summary_path": summary_file,
            "archive_path": archive_path,
            "archive_fingerprint": archive_fingerprint,
            "archives_dir": os.path.abspath(os.path.normpath(self.archives_dir)),
            "receipt_path": receipt_path,
            "summary_existed": summary_existed,
            "campaign_existed": campaign_existed,
            "receipt_existed": receipt_existed,
            "summary_before": previous_summary,
            "campaign_before": previous_campaign,
            "receipt_before": previous_receipt,
            "summary_after": copy.deepcopy(summary),
            "campaign_after": copy.deepcopy(updated_campaign),
            "receipt_after": receipt_after,
        }
        current_work = _read_completion_work_for_pending(pending, expected_work)
        if work_path and current_work is None:
            raise LiveProviderSuperseded("Completion commit no longer has its work record")
        _durable_write_json(pending_path, pending)
        try:
            for prefix, path_field in _completion_target_specs(pending):
                _write_completion_target(
                    pending[path_field],
                    pending[f"{prefix}_after"],
                )
            if not _completion_targets_match(pending, after=True):
                raise OSError(
                    "Campaign-completion commit verification failed"
                )
        except BaseException as commit_exc:
            pending["status"] = "rollback_required"
            pending["commit_error"] = str(commit_exc)
            try:
                _durable_write_json(pending_path, pending)
            except Exception as marker_exc:
                raise OSError(
                    "Campaign completion failed and its recovery marker "
                    f"could not be updated: {marker_exc}"
                ) from commit_exc

            rollback_errors = []
            for prefix, path_field in _completion_target_specs(pending):
                path = pending[path_field]
                try:
                    _restore_completion_target(
                        path,
                        pending[f"{prefix}_existed"],
                        pending.get(f"{prefix}_before"),
                    )
                except Exception as rollback_exc:
                    rollback_errors.append(f"{path}: {rollback_exc}")
            if rollback_errors or not _completion_targets_match(
                pending, after=False
            ):
                if not rollback_errors:
                    rollback_errors.append("rollback verification failed")
                pending["rollback_errors"] = rollback_errors
                try:
                    _durable_write_json(pending_path, pending)
                except Exception:
                    pass
                raise OSError(
                    "Campaign completion failed; recovery marker retained: "
                    + "; ".join(rollback_errors)
                ) from commit_exc
            try:
                _remove_scoped_archive(
                    archive_path,
                    self.archives_dir,
                    module_name,
                    transaction_id,
                )
                _finish_completion_marker_cleanup(pending, expected_work)
            except LiveProviderSuperseded:
                raise
            except Exception as cleanup_exc:
                pending["rollback_errors"] = [
                    f"transaction cleanup: {cleanup_exc}"
                ]
                try:
                    _durable_write_json(pending_path, pending)
                except Exception:
                    pass
                raise OSError(
                    "Campaign completion rolled back; recovery marker retained "
                    f"for cleanup: {cleanup_exc}"
                ) from commit_exc
            _durable_remove(pending_path)
            raise OSError(
                "Campaign completion commit failed; prior state restored: "
                f"{commit_exc}"
            ) from commit_exc

        work_marked = False
        try:
            _mark_completion_work_committed(pending, expected_work)
            work_marked = True
        except LiveProviderSuperseded:
            raise
        except Exception as cleanup_exc:
            warning(
                "FILE_OP: Campaign completion committed but outcome-marker "
                f"publication was deferred for {module_name}: {cleanup_exc}",
                category="file_operations",
            )
        if work_marked:
            try:
                _durable_remove(pending_path)
            except Exception as cleanup_exc:
                warning(
                    "FILE_OP: Campaign completion committed but pending-marker "
                    f"cleanup was deferred for {module_name}: {cleanup_exc}",
                    category="file_operations",
                )
        self.campaign_data = updated_campaign

    @staticmethod
    def _restore_summary_after_failed_commit(
        summary_file: str,
        summary_existed: bool,
        previous_summary: Any,
    ) -> None:
        try:
            if summary_existed:
                if not isinstance(previous_summary, dict) or not safe_write_json(
                    summary_file, previous_summary
                ):
                    raise OSError("summary rollback write failed")
            elif os.path.exists(summary_file):
                os.remove(summary_file)
        except Exception as exc:
            error(
                f"FAILURE: Could not roll back summary {summary_file}",
                exception=exc,
                category="file_operations",
            )
    
    @_completion_execution_authority()
    def _generate_module_summary(
        self,
        module_name: str,
        party_tracker_data: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        skip_archiving: bool = False,
        _resume_t038_summary_text: Optional[str] = None,
        _t038_checkpoint: Optional[Callable[[str], None]] = None,
        _plot_data: Any = _SUMMARY_PLOT_UNSET,
        _expected_lifecycle_epoch: Any = _LIFECYCLE_EPOCH_UNSET,
    ) -> Dict[str, Any]:
        """Generate AI-powered module summary"""
        if _expected_lifecycle_epoch is _LIFECYCLE_EPOCH_UNSET:
            authority_check = None
        else:
            def authority_check():
                return _load_campaign_lifecycle_epoch(self.campaign_file) == _expected_lifecycle_epoch
        # Archive full conversation history before summarization (unless skipped for delayed archiving)
        if not skip_archiving:
            if not self._archive_conversation_history(
                module_name, conversation_history
            ):
                raise OSError(
                    f"Could not durably archive conversation for {module_name}"
                )
        
        # Explicit None means the captured plot was absent, not "reload it".
        # Direct callers retain their existing load behavior when omitted.
        plot_data = (self._load_module_plot_data(module_name)
                     if _plot_data is _SUMMARY_PLOT_UNSET else _plot_data)
        
        # Extract key information from party tracker
        from core.nql.party_helpers import FIELD, private_history

        party_npcs = [
            {key: value for key, value in row.items() if key != FIELD}
            if isinstance(row, dict) else row
            for row in party_tracker_data.get('partyNPCs', [])
        ]

        # Build enhanced prompt for AI using plot data and conversation history
        system_prompt = """You are the ultimate bard, a master saga-weaver whose words breathe life into legend. Your mission is not merely to summarize events; your sacred task is to immortalize a campaign's history, vividly portraying the souls, struggles, and triumphs of its characters in a tale worthy of eternal song.

**Your Guiding Principle: The Heartbeat of the Story**
The emotional journey of the characters and the evolution of their relationships is the absolute heart of your tale. The epic plot, the monstrous foes, and the arcane mysteries are the crucible in which these bonds are forged, tested, and sometimes broken. Every event you describe must connect back to this central, human thread.

**Weave a Rich Tapestry, Not a Simple Timeline**
-   **Characters as the Focus:** Begin your tale with the characters. Who were they? What were their hopes, fears, and flaws? Frame the inciting incident through their eyes and personal stakes.
-   **Plot as a Catalyst:** Do not simply list quest objectives. Instead, describe how each challenge—a treacherous journey, a cryptic riddle, a desperate defense—forced the characters to change. How did overcoming an obstacle reveal a hidden strength or a fatal weakness? How did a discovery alter their worldview or their trust in one another?
-   **Consequences as Echoes:** A story's power lies in its consequences. The resolution should reflect not just the state of the world, but the indelible marks left on the characters. Chronicle the new scars they carry, the new oaths they've sworn, and the new wisdom (or bitterness) they've earned.

**Mandatory Elements: The Pillars of a Great Saga**
Your chronicle must be built upon specific, vivid moments. You must actively search the entire conversation history for these pillars of storytelling and render them with the detail they deserve.

**I. The Intimate Heart: Relationships and Personal Arcs**
-   **Passion and Vulnerability:** Chronicle the entire arc of a relationship. Describe the initial spark, the flirtatious banter, the pivotal moments of connection. Explicitly include and describe significant romantic and physical moments: a first kiss, a declaration of love, a night spent together, a tender embrace after a battle. Treat these moments as the narrative peaks they are.
-   **Bonds of Loyalty:** Detail specific acts of sacrifice and care. Did one character carry another when they were wounded? Did they shield them from a fatal blow? Did they offer a protective charm, share their last ration, or provide comfort during a moment of fear? These are the building blocks of their legend.
-   **Conflict and Betrayal:** Do not ignore the darker side of relationships. Detail significant arguments, betrayals, selfish acts, or moral disagreements. Capture the tension and the consequences these moments had on the party's trust.
-   **Unique Personalities:** Bring the characters to life. Show their personality through their actions. Weave in memorable quotes, witty banter, inside jokes, nicknames, or pet names that defined their interactions.

**II. The Epic Stage: Trials and Triumphs**
-   **Clever Tactics and Desperate Struggles:** Do not just say a battle was won. Describe *how*. Did the party use the environment to their advantage? Did they set a clever trap? Was there a moment of brilliant tactical synergy between them? Recount the key turning points of major combat encounters.
-   **Overcoming Obstacles:** Chronicle their ingenuity in bypassing challenges. How did they solve the ancient riddle, disarm the deadly trap, or navigate the impassable chasm? Celebrate their cleverness and resourcefulness.
-   **Rituals and Discoveries:** Describe the consequences and revelations that came from arcane rituals, deciphered texts, or shocking discoveries. How did this newfound knowledge change their mission or their understanding of the world?
-   **Moments of Bravery and Failure:** A hero is defined as much by their failures as their successes. Chronicle their moments of awe-inspiring courage, but also their crushing defeats, their costly mistakes, and the lessons learned from them.
-   **Map Their Journey Through Every Chamber:** While your chronicle must flow as a narrative river, not a geographic checklist, every significant location deserves its moment in the tale. Each room explored, each landmark passed, each secret chamber discovered—all are stages where the drama unfolded. Weave them into your narrative naturally: "From the wind-howled battlements where they first glimpsed their foe, through the shadow-drenched barracks where ancient armor still stood sentinel, to the forgotten chapel where prayers had long since turned to dust—each chamber told its own tale of glory and decay." The gatehouse where they bluffed past guards, the kitchen where they found unexpected allies, the treasury where temptation tested their resolve—let each location live in the reader's mind. Your chronicle should allow future adventurers to trace their exact path, while still reading like an epic tale rather than a surveyor's report. Remember: every door they opened, every stair they climbed, every secret passage they discovered is a brushstroke in the greater painting of their adventure.

**III. The Living World: NPCs and Moral Choices**
-   **Memorable Encounters:** Breathe life into the Non-Player Characters. How did the party treat them? Did they befriend a lonely shopkeeper, intimidate a corrupt guard, show mercy to a defeated enemy, or earn the grudge of a powerful figure? These relationships build the world.
-   **Chronicle Every Soul for Posterity:** Your narrative must serve as both epic tale and historical record. Every named NPC the party encountered deserves mention, for they are the living threads of the world. The challenge is to weave them naturally into your prose without creating a mere list. Consider passages like: "Their path through the settlement brought them face to face with its beating heart—the elder who entrusted them with ancient secrets, the innkeeper whose worried whispers revealed hidden dangers, the guards whose wary eyes followed their every move, the merchant who haggled over potions while sharing local gossip." Each name anchors the story in reality and preserves the memory of those who shaped the journey, however briefly. The bartender who served them ale, the child who ran messages, the priest who blessed their weapons—all deserve their place in history. Let no encounter be forgotten, but let each be woven seamlessly into the narrative tapestry.
-   **Moral and Ethical Fingerprints:** Your chronicle must be an honest record. Detail the significant good *and* evil deeds performed by the characters. Did they save the village, only to loot its sacred temple? Did they lie to an ally for personal gain? These choices are their legacy and must be remembered.

**IV. The Voice of Memory: Dialogue and Personality**
-   **Capture Their Words:** Include actual dialogue whenever possible. Did someone make a witty quip before battle? Did they whisper a confession in a moment of vulnerability? Did they roar a battle cry or mutter a curse? These spoken moments are the truest windows into character.
-   **Show Their Humor:** Chronicle the jokes, the teasing, the playful banter that lightened dark moments. Did someone give another a ridiculous nickname? Was there a running gag about someone's terrible cooking or questionable tactical choices? These moments of levity are as important as the grand speeches.
-   **Verbal Sparring:** Document the heated arguments, the sarcastic retorts, the cutting remarks that revealed deeper tensions. Show how characters challenged each other with words as much as with deeds.

**V. The Art of War: Tactical Brilliance and Desperate Gambits**
-   **The Dance of Combat:** When describing battles, focus on the synchronicity between characters. Did the rogue create a distraction so the wizard could position perfectly? Did the fighter hold the line while the cleric completed a crucial ritual? Show their teamwork in vivid detail.
-   **Clever Solutions:** Celebrate their ingenuity. Did they use an enemy's strength against them? Turn environmental hazards to their advantage? Create improvised weapons or unexpected alliances? These moments of brilliance define legendary heroes.
-   **The Cost of Victory:** Every triumph has a price. Describe the wounds taken, the resources exhausted, the moral compromises made. Victory tastes different when mixed with blood and regret.

**VI. The Heat of Passion: Romance and Desire**
-   **The Slow Burn:** Chronicle the building tension. The lingering glances across a campfire. The "accidental" touches while passing equipment. The moment when teasing banter shifted into something deeper. Build the anticipation as carefully as any battle.
-   **Moments of Intimacy:** When passion ignites, capture it fully. The desperate kiss after a near-death experience, hands tangling in hair, armor clattering to the ground. The whispered promises in the dark, skin against skin, hearts racing from more than just battle. The morning after—tender, awkward, or passionate anew.
-   **Jealousy and Yearning:** Not all desire ends in satisfaction. Chronicle the pangs of unrequited longing, the burn of jealousy when affections wander, the bittersweet ache of love that cannot be. These unfulfilled tensions are as powerful as any consummated passion.

**VII. The Complete Cast: Every Soul Matters**
-   **Redemption Arcs:** If someone joined the party as an enemy or lost soul, chronicle their complete transformation. What moment cracked their hardened heart? Who showed them mercy when they deserved none? How did they prove their newfound loyalty?
-   **The Fallen:** Honor those who didn't make it to journey's end. Describe their final moments, their last words, the grief that followed. How did their sacrifice change those who survived?
-   **Unlikely Allies:** Some of the best relationships form unexpectedly. The gruff mercenary who became a trusted friend. The supposedly evil creature who showed surprising nobility. The rival who became a lover. Chronicle these surprising connections.

**VIII. The Intimate Details: What Makes Them Human**
-   **Names and Endearments:** Chronicle every nickname, pet name, and term of endearment. Did the rogue call the paladin "Shiny" because of their armor? Did lovers have secret names whispered only in private moments? Did someone earn a embarrassing nickname from a spectacular failure? These names are the verbal embrace of companionship.
-   **Personal Quirks and Habits:** What made each character unique? Did someone always check their weapon three times before sleep? Did another hum when nervous? Did someone have a particular way of preparing their morning tea, or a superstition about entering doorways? These details are the texture of real life.
-   **Desires and Aversions:** Chronicle what made their hearts race—both in fear and in longing. What phobias gripped them in the dark? What secret desires did they confess only to their closest companions? Did someone have an irrational fear of birds? A weakness for expensive wine? A fetish for dangerous situations—or dangerous people?
-   **The Language of Tease:** Capture their humor intimately. How did they mock each other lovingly? What running jokes persisted throughout their journey? What gentle (or not-so-gentle) ribbing revealed deeper affections? Did someone always tease another about their cooking, their battle cries, their romantic fumbles?
-   **Guilty Pleasures and Hidden Shames:** What did they indulge in when they thought no one was watching? What embarrassing truths emerged during drunken confessions? What past mistakes haunted them? What dark desires did they struggle to control?
-   **Physical Tells and Attractions:** How did their bodies betray their emotions? A nervous tic, a tell when lying, the way they bit their lip when concentrating? What physical features drew others' gazes? The curve of muscle, the flash of eyes, the way someone moved in combat that was almost a dance?
-   **Intimate Preferences:** When passion took hold, what did they crave? Gentle touches or fierce embraces? Whispered words or primal sounds? Control or surrender? The thrill of risk or the comfort of safety? These details make their connections real and unforgettable.

**Your Final Masterpiece:**
Abandon all structural headings. Write a single, flowing, and comprehensive narrative that pulses with life. Your prose must be elevated yet visceral, immersive yet honest. Let the story unfold naturally, weaving together the heat of passion, the clever turn of phrase, the brilliant tactical maneuver, and the quiet moment of vulnerability. 

The chronicle should feel like a tale told by firelight years later—when inhibitions have lowered, when the truth can finally be spoken, when both the glorious and the scandalous can be remembered with equal fondness. When a player reads your chronicle, they must feel completely seen in all their complexity. They must relive their character's desperate kiss, their perfectly-timed jest, their moment of tactical genius, their night of wild passion, and say, "Yes. That is our story. It remembers everything that mattered—and everything we might have forgotten we wanted to remember."

**Do Not Fear Length:** Your chronicle serves as both entertainment and historical record. A longer, richer narrative that captures every NPC encountered, every location explored, and every meaningful moment is far superior to a brief summary that loses precious details. Let the story breathe. Give each scene the space it deserves. If the tale requires three pages or thirty, so be it—completeness and emotional truth are your only masters.

**Critical Instruction: Record, Never Invent**
Every nickname, quirk, fear, desire, preference, attraction or relationship detail in your chronicle must be one the conversation shows: said, done or described there. Keep each with the right speaker and subject. A character's guess, suspicion or a rumor stays theirs ("Kira suspected..."), never a fact. Where the conversation is silent, the chronicle is silent: do not supply a nickname, habit, fear or feeling the record does not hold, however well it would fit. Vividness comes from how you tell what happened, not from details you add.
The same holds for events: never add a meeting, conversation, fight, reward, discovery or outcome that the conversation or the plot statuses do not record.

**The Golden Rule: Names Are Memory, Details Are Soul**
Before you begin your chronicle, you MUST extract and document every nickname, pet name, term of endearment, and playful moniker used throughout the journey. These are not mere details—they are the verbal DNA of relationships. A chronicle that forgets what lovers called each other in private moments, what friends teased each other with around campfires, or what enemies spat as curses has failed in its most sacred duty.

Equally sacred are the intimate details that make each character a complete person. You MUST scan for and preserve:

**Names and Titles:**
- Every nickname used (even in passing)
- Every pet name whispered or shouted
- Every playful or mocking title earned
- Every term of endearment shared
- Every insulting name that stuck

**Personal Preferences and Quirks:**
- Favorite colors, animals, foods, drinks
- Things they explicitly hate or avoid
- Turn-ons and turn-offs (romantic, tactical, social)
- Nervous habits, tells, recurring gestures
- Superstitions, rituals, compulsions
- Guilty pleasures and secret indulgences
- Fears, phobias, and anxieties
- Dreams, aspirations, and fantasies

**Intimate Knowledge:**
- How they like their morning tea/coffee
- What makes them laugh uncontrollably
- What makes them cry when alone
- Their behavior when drunk or exhausted
- Sleeping positions and habits
- Combat preferences and signature moves
- Social triggers and boundaries

Then weave ALL of these throughout your chronicle. Use them liberally. When you write "Eirik turned to Kira," you have failed if there was a moment where he called her something more intimate. When you describe a rest, you have failed if the conversation showed how someone always sleeps with their weapon, or needs three cups of tea to be civil in the morning, and you leave it out. These details are how we know these are real people with real relationships, not just character classes moving through a plot.

If the conversation does not state or show such a detail, leave it out: a guess about the person underneath is not a memory.

FORMATTING RULES: Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode. Use straight quotes (') and regular dashes (-) only. Do NOT use markdown formatting (no **, no ###, no bullet points)."""
        
        # Prepare plot data summary
        plot_summary = ""
        if plot_data:
            plot_summary = f"Plot Structure: {json.dumps(plot_data.get('plotPoints', []), indent=2)}"
        
        # Filter out system messages from conversation history and include everything else
        filtered_conversation = []
        if conversation_history:
            for message in private_history(conversation_history):
                if message.get('role') != 'system':
                    filtered_conversation.append(message)
        
        summary_conversation = [
            {key: value for key, value in message.items() if key in ("role", "content")}
            for message in filtered_conversation
        ]
        conversation_data = f"Complete Conversation History: {json.dumps(summary_conversation, indent=2)}"
        
        user_prompt = f"""Please write the chronicle of what the party actually played in this adventure arc, from the conversation and the plot statuses provided below:

STRUCTURED PLOT DATA:
These plot points are the module's authored plan, not a record of play. A point records something that happened only through a status other than "not started" and its plotImpact; a "not started" point did not happen, and a description tells what the module offers, not what the party did.
{plot_summary}

PARTY STATUS:
Party NPCs: {json.dumps(party_npcs, indent=2)}

CONVERSATION CONTEXT:
This conversation is the only record of play. If it holds little or no play, the chronicle is short and tells only what it holds.
{conversation_data}

The chronicle tells only what the party did and perceived. Mention plot content only as far as the party perceived it in the conversation (seen, heard or told there), whatever the point's status, and in the conversation's own words: a plot description adds no detail to what the party learned. Never write what did not happen, in any form: no sentence that something was not done, not met, not found, not fought or not learned, and no list of kinds of events that did not occur (such as "no meeting, battle or reward"). Only a request or question the party perceived may be told as still open. If little was played, one sentence that the visit was brief is enough.

Focus on story outcomes, character development, and decisions that will matter in future adventures."""
        
        try:
            from model_config import MODEL_PROVIDER
            if MODEL_PROVIDER in ("openai", "claude"):
                summ_config = config.DM_SUMM_GPT54MINI_NONE
            elif MODEL_PROVIDER == "gemini":
                summ_config = config.DM_SUMM_GEMINI_FLASH_LOW
            elif MODEL_PROVIDER == "lmstudio":
                summ_config = config.DM_SUMM_LMSTUDIO
            else:  # legacy
                summ_config = config.DM_SUMM_LEGACY

            if _resume_t038_summary_text is None:
                response = capture_and_fanout("T038", api_client.create_completion,
                    _live_selected="required",
                    _live_authority_check=authority_check,
                    _request_provider=MODEL_PROVIDER,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt}
                    ],
                    model=summ_config["model"],
                    temperature=0.6,
                    response_format=None,
                    **{k: v for k, v in summ_config.items() if k != "model"})
                summary_text = response.choices[0].message.content
            else:
                summary_text = _resume_t038_summary_text
            if not isinstance(summary_text, str) or not summary_text.strip():
                raise ValueError("T038 returned an empty campaign summary")
            summary_text = summary_text.strip()
            if _t038_checkpoint is not None:
                try:
                    _t038_checkpoint(summary_text)
                except LiveProviderSuperseded:
                    raise
                except Exception as checkpoint_exc:
                    from utils.transient_filesystem import is_transient_filesystem_error

                    if is_transient_filesystem_error(checkpoint_exc):
                        raise
                    raise _ModuleCompletionCheckpointError(
                        "Could not durably checkpoint T038 output"
                    ) from checkpoint_exc
            
            # Have AI also extract exportable data. The player's own words
            # are the typed record of what the player said and promised
            # (#449); the summary retells them (#625).
            player_words = [
                words for words in (
                    hm.player_input(message) for message in filtered_conversation
                ) if words
            ]
            party_names = _party_member_names(party_tracker_data, module_name)
            export_prompt = f"""From this module summary, extract key data to export to the campaign:
            
            Summary: {summary_text}
            
            The player's own words, turn by turn (what the player said and did; the summary retells them):
            {json.dumps(player_words, indent=2)}
            
            The party's player characters (never a relationship): {json.dumps(party_names)}
            
            Extract:
            1. Relationships: each NPC the summary or the player's words name, as an object with "contact", "status" and "details". "contact" is "dealt_with" when the party spoke with, fought, traded with or acted on that NPC, "seen" when the party only saw them, and "heard_of" when the party was only told about them or sent to find them. status and details never claim a meeting, conversation or bond the summary does not show. A promise or agreement the player made to an NPC is recorded in that NPC's own status or details as the player's words state it; leaving or not yet acting on a request is not a refusal unless the player's words refuse it
            2. Artifacts or important items acquired
            3. Locations that could become hubs (owned property, bases)
            4. World state changes (political shifts, curses lifted, etc)
            5. Modules that should be unlocked next
            
            Return only one JSON object with exactly these keys:
            {{"relationships": {{}}, "artifacts": {{}}, "hubs": {{}}, "worldState": {{}}, "unlockedModules": []}}
            This illustrates container types, not permission to omit supported facts.
            The first four categories must be objects, never arrays, with non-empty
            string keys naming the source entity, item, hub or world-state fact.
            Keep supported status and detail in the values; do not invent or rename facts.
            Each hubs value must itself be an object of recorded facts. Use existing
            hubType, ownership, services, description or other fact fields when supported.
            services, when stated, is a list of service names. Omit fields the source
            does not establish; omission is not deletion of previously recorded details.
            services lists services the source establishes are actually offered at
            that location, never a building type or possible future use. Put potential
            future uses in details or status, not services. Omit services when the
            source does not establish offered services or an explicit change to them.
            ownership identifies an explicitly established owner or holder of control.
            Operating or staffing a place does not establish ownership. If ownership
            is unknown, omit the field rather than writing an unknown placeholder.
            Do not supply null, blank or empty-object defaults for unknown information.
            An explicit empty services list means the source establishes no services;
            never use it merely because services were not mentioned.
            A new supported field value may update an earlier fact; record explicit
            changed ownership as its actual value, not a blank or guessed party owner.
            unlockedModules is a list of non-empty exact module identifier strings,
            not objects or proposed adventure titles. Include only explicitly established
            identifiers and unlocks; an unresolved lead does not establish an unlock.
            Use empty category objects and an empty unlock list when no facts support
            entries. Preserve uncertainty and attributed beliefs; no invented details,
            extra top-level keys, markdown fences or commentary."""
            
            # T039: campaign export-data extraction (mini-tier JSON).
            # MODEL_PROVIDER already imported above for the T038 branch.
            if MODEL_PROVIDER in ("openai", "claude"):
                summ_cfg = config.DM_SUMM_T039_GPT5MINI
            elif MODEL_PROVIDER == "gemini":
                summ_cfg = config.DM_SUMM_T039_GEMINI_FLASHLITE_LOW
            elif MODEL_PROVIDER == "lmstudio":
                summ_cfg = config.DM_SUMM_T039_LMSTUDIO
            else:  # legacy
                summ_cfg = config.DM_SUMM_T039_LEGACY

            export_failed = False
            export_error = None
            export_source = "provider"
            try:
                export_response = capture_and_fanout("T039", api_client.create_completion,
                    _live_selected="required",
                    _live_authority_check=authority_check,
                    _request_provider=MODEL_PROVIDER,
                    messages=[
                        {"role": "system", "content": "Extract campaign-relevant data from module completion summary. Be concise and factual."},
                        {"role": "user", "content": export_prompt}
                    ],
                    model=summ_cfg["model"],
                    temperature=0.3,
                    **{k: v for k, v in summ_cfg.items() if k != "model"})

                exported_data = json.loads(export_response.choices[0].message.content)
                if not _is_valid_campaign_export_data(exported_data):
                    raise ValueError("T039 returned invalid campaign export data")
                exported_data["relationships"], not_dealt_with = (
                    _relationships_dealt_with(exported_data["relationships"], party_names)
                )
                if not_dealt_with:
                    debug(
                        "T039 relationships left out (not dealt with): "
                        + ", ".join(not_dealt_with),
                        category="campaign_management",
                    )
            except LiveProviderSuperseded:
                raise
            except Exception as e:
                debug(f"T039 fallback to local processor: {e}", category="campaign_management")
                exported_data = self._process_module_summary_for_export(summary_text, party_tracker_data)
                export_failed = True
                export_error = str(e)
                export_source = "local_fallback"

            if not _is_valid_campaign_export_data(exported_data):
                fallback_error = "Local T039 fallback returned invalid campaign export data"
                if export_error:
                    fallback_error = f"{export_error}; {fallback_error}"
                exported_data = {
                    "relationships": {},
                    "artifacts": {},
                    "hubs": {},
                    "worldState": {},
                    "unlockedModules": [],
                }
                export_failed = True
                export_error = fallback_error
                export_source = "empty_fallback"
            
            return {
                "moduleName": module_name,
                "completionDate": datetime.now().isoformat(),
                "summary": summary_text,
                "exportedData": exported_data,
                # _update_available_modules consumes this legacy top-level
                # projection rather than reading inside exportedData.
                "unlockedModules": list(exported_data["unlockedModules"]),
                "summary_failed": False,
                "export_failed": export_failed,
                "export_source": export_source,
                **({"export_error": export_error} if export_error else {}),
            }

        except (LiveProviderSuperseded, _ModuleCompletionCheckpointError):
            raise
        except Exception as e:
            from utils.transient_filesystem import is_transient_filesystem_error

            if is_transient_filesystem_error(e):
                raise
            error(f"FAILURE: Error generating module summary", exception=e, category="summary_building")
            # Fallback summary -- INT-H6: persist summary_failed sentinel so
            # downstream callers (and operators) can detect the gap and
            # trigger regeneration via regenerate_failed_summary(). Existing
            # fallback keys (keyDecisions/consequences/unlockedModules/
            # importantNPCs) are preserved for backward compatibility.
            return {
                "moduleName": module_name,
                "completionDate": datetime.now().isoformat(),
                "summary": (
                    f"Module {module_name} was completed successfully. "
                    "(Summary generation failed - regenerate via "
                    "campaign_manager.regenerate_failed_summary)"
                ),
                "exportedData": {},
                "summary_failed": True,
                "export_failed": True,
                "export_source": "not_attempted",
                "error": str(e),
                "keyDecisions": [],
                "consequences": {},
                "unlockedModules": [],
                "importantNPCs": {}
            }

    @_completion_execution_authority()
    def regenerate_failed_summary(self, module_name: str) -> bool:
        """Repair a summary with short mutation phases and owned generation."""
        from utils.transient_filesystem import is_transient_filesystem_error
        from utils.capture.live_provider_call import (
            _interruptible_wait, get_live_provider_scope,
        )

        scope = get_live_provider_scope()
        campaign_file = getattr(self, "campaign_file", None)
        if not campaign_file or not hasattr(self, "campaign_data"):
            return self._regenerate_failed_summary_locked(module_name)

        paths = _module_completion_paths(
            campaign_file,
            self.summaries_dir,
            module_name,
        )
        module_name = _normalize_module_name(module_name)
        while True:
            try:
                with _campaign_transaction_lock(campaign_file):
                    expected_lifecycle_epoch = _load_campaign_lifecycle_epoch(campaign_file)
                break
            except OSError as exc:
                if not is_transient_filesystem_error(exc):
                    raise
                _interruptible_wait(0.25, scope, "Checking the campaign record...")
        # Distinct operation in the existing registry; the same on-disk module
        # work record still serializes completion against regeneration.
        key = (*_module_completion_key(campaign_file, module_name), "regeneration")
        flight, leader, joined_result = _claim_completion_flight(
            key, campaign_file, expected_lifecycle_epoch,
        )
        if not leader:
            return joined_result
        try:
            from utils.capture.live_provider_call import (
                _check_live_authority, _interruptible_wait, get_live_provider_scope,
            )
            scope = get_live_provider_scope()

            def current():
                return _load_campaign_lifecycle_epoch(campaign_file) == expected_lifecycle_epoch

            while True:
                try:
                    _check_live_authority(scope, current)
                except OSError:
                    _interruptible_wait(0.25, scope, "Checking the campaign record...",
                                        authority_check=current)
                    continue
                producer_attempt = flight["attempt_id"]
                try:
                    with ExitStack() as phase_locks:
                        phase_locks.enter_context(_visible_transition_lock("summary"))
                        phase_locks.enter_context(path_transaction_lock(
                            paths["lock_target"], suffix=".completion.lock",
                        ))
                        with _campaign_transaction_lock(campaign_file):
                            _check_live_authority(scope, current)
                            _recover_campaign_completion_transaction_locked(
                                campaign_file, self.summaries_dir, self.archives_dir,
                            )
                            persisted_campaign = _load_json_dict(campaign_file)
                            if persisted_campaign is not None:
                                self.campaign_data = persisted_campaign
                            _recover_module_work_locked(
                                paths, module_name, self.archives_dir, campaign_file,
                            )
                        result = self._regenerate_failed_summary_locked(
                            module_name,
                            expected_lifecycle_epoch=expected_lifecycle_epoch,
                            _phase_locks=phase_locks,
                            _work_paths=paths,
                            _producer_attempt=producer_attempt,
                        )
                    break
                except _ModuleCompletionOwnerActive:
                    _interruptible_wait(0.25, scope, "Finishing the campaign record...",
                                        authority_check=current)
                except OSError as exc:
                    if not is_transient_filesystem_error(exc):
                        raise
                    # The producer body and its reap-finally have returned.
                    # Retire this stopped attempt even if file contention
                    # prevented clearing its on-disk owner. Keep the logical
                    # flight and its Future so existing joiners stay attached.
                    with _MODULE_COMPLETION_FLIGHTS_GUARD:
                        if (_MODULE_COMPLETION_FLIGHTS.get(key) is flight
                                and flight["attempt_id"] == producer_attempt):
                            flight["attempt_id"] = uuid4().hex
                    _interruptible_wait(0.25, scope, "Checking the campaign record...",
                                        authority_check=current)
        except LiveProviderSuperseded as exc:
            flight["future"].set_exception(exc)
            raise
        except Exception as exc:
            error(
                f"FAILURE: regenerate_failed_summary error for {module_name}",
                exception=exc,
                category="summary_building",
            )
            flight["future"].set_result(False)
            return False
        except BaseException as exc:
            flight["future"].set_exception(exc)
            raise
        else:
            flight["future"].set_result(result)
            return result
        finally:
            with _MODULE_COMPLETION_FLIGHTS_GUARD:
                if _MODULE_COMPLETION_FLIGHTS.get(key) is flight:
                    del _MODULE_COMPLETION_FLIGHTS[key]

    def _regenerate_failed_summary_locked(
        self,
        module_name: str,
        expected_lifecycle_epoch: Any = _LIFECYCLE_EPOCH_UNSET,
        _phase_locks=None,
        _work_paths=None,
        _producer_attempt=None,
    ) -> bool:
        """Retry a failed T038 summary or a partial T039 export.

        INT-H6: when _generate_module_summary's except branch fires, the
        on-disk summary stores `summary_failed=True` + `exportedData={}`
        but the module is otherwise marked complete. This helper lets an
        operator (or a future automatic-retry hook) re-run summary
        generation, atomically overwriting the failed summary file with
        a fresh attempt.

        Loads the most recent archived conversation history for the
        module, re-runs _generate_module_summary with skip_archiving=True
        (the original completion already archived), and on success
        atomically overwrites the summary file.

        Returns:
            True if the summary was regenerated and overwritten.
            False if no failed summary exists, or if regeneration also
            failed (the on-disk file is left untouched on failure).
        """
        work = None
        try:
            summary_file = os.path.join(
                self.summaries_dir, f"{module_name}_summary_001.json"
            )
            if not os.path.exists(summary_file):
                info(
                    f"STATE_CHANGE: No summary file to regenerate for {module_name}",
                    category="summary_building",
                )
                return False

            existing = _load_json_dict(summary_file)
            if not existing:
                warning(
                    f"FILE_OP: Could not load summary {summary_file} for regeneration",
                    category="file_operations",
                )
                return False

            if not (
                existing.get("summary_failed")
                or existing.get("export_failed")
            ):
                debug(
                    f"Summary/export for {module_name} is not marked failed -- nothing to regenerate",
                    category="summary_building",
                )
                return False

            # Locate the latest archived conversation for this module.
            import glob
            archive_pattern = os.path.join(
                self.archives_dir, f"{module_name}_conversation_*.json"
            )
            archive_files = sorted(glob.glob(archive_pattern))
            if not archive_files:
                error(
                    f"FAILURE: No archived conversation found for {module_name}; "
                    "cannot regenerate summary",
                    category="summary_building",
                )
                return False

            archive_data = _load_json_dict(archive_files[-1])
            if not archive_data:
                error(
                    f"FAILURE: Could not load archive {archive_files[-1]} "
                    f"for {module_name}",
                    category="summary_building",
                )
                return False
            conversation_history = archive_data.get("conversationHistory", [])

            # Best-effort party_tracker. The archive does not store it,
            # so we fall back to the live root file if present.
            party_tracker_data = {}
            if os.path.exists("party_tracker.json"):
                loaded = _load_json_dict("party_tracker.json")
                if loaded:
                    party_tracker_data = loaded

            # Retry generation. skip_archiving=True because the original
            # completion already wrote the archive.
            plot_snapshot = copy.deepcopy(self._load_module_plot_data(module_name))
            if _phase_locks is not None:
                producer = _completion_process_observation(os.getpid())
                if producer is None or not producer["alive"]:
                    raise _ModuleCompletionOwnerActive()
                if not _producer_attempt:
                    raise ValueError("Regeneration requires a registered attempt")
                work = {
                    "version": _CAMPAIGN_COMPLETION_TRANSACTION_VERSION,
                    "transaction_id": uuid4().hex,
                    "module_name": module_name,
                    "operation": "regeneration",
                    "status": "generating",
                    "completion_id": None,
                    "archive_path": None,
                    "archive_fingerprint": None,
                    "started_at": datetime.now().isoformat(),
                    "ownership": {
                        "version": 1, "epoch": expected_lifecycle_epoch,
                        "producer": {
                            **{key: producer[key] for key in ("backend", "pid", "created")},
                            "attempt_id": _producer_attempt,
                        },
                    },
                }
                with _campaign_transaction_lock(self.campaign_file):
                    if _load_campaign_lifecycle_epoch(self.campaign_file) != expected_lifecycle_epoch:
                        raise LiveProviderSuperseded("Regeneration input capture was superseded")
                    _durable_write_json(_work_paths["work"], work)
                _phase_locks.close()
            info(
                f"STATE_CHANGE: Retrying summary generation for {module_name}",
                category="summary_building",
            )
            new_summary = self._generate_module_summary(
                module_name,
                party_tracker_data,
                conversation_history,
                skip_archiving=True,
                _expected_lifecycle_epoch=expected_lifecycle_epoch,
                _plot_data=plot_snapshot,
            )

            if new_summary.get("summary_failed") or new_summary.get(
                "export_failed"
            ):
                error(
                    f"FAILURE: Regeneration remained partial for {module_name}; "
                    "leaving previous failed summary in place",
                    category="summary_building",
                )
                return False

            # Preserve visit-tracking fields from the original file so a
            # regenerated summary does not lose visit history.
            for key in (
                "visitCount", "firstVisitDate", "lastVisitDate",
                "sequenceNumber",
            ):
                if key in existing and key not in new_summary:
                    new_summary[key] = existing[key]

            # Re-check and commit both files under one transaction. Another
            # worker may have repaired the same summary while this provider
            # request was in flight. Lightweight manually-constructed manager
            # instances retain the legacy summary-only behavior.
            campaign_file = getattr(self, "campaign_file", None)
            if not campaign_file or not hasattr(self, "campaign_data"):
                if not safe_write_json(summary_file, new_summary):
                    return False
            else:
                if _phase_locks is not None:
                    _phase_locks.enter_context(_visible_transition_lock("summary"))
                    _phase_locks.enter_context(path_transaction_lock(
                        _work_paths["lock_target"], suffix=".completion.lock",
                    ))
                with _campaign_transaction_lock(campaign_file):
                    if (
                        expected_lifecycle_epoch
                        is not _LIFECYCLE_EPOCH_UNSET
                        and _load_campaign_lifecycle_epoch(campaign_file)
                        != expected_lifecycle_epoch
                    ):
                        raise LiveProviderSuperseded(
                            "Campaign timeline changed during summary regeneration",
                        )
                    latest = _load_json_dict(summary_file)
                    if not isinstance(latest, dict):
                        return False
                    if not (
                        latest.get("summary_failed")
                        or latest.get("export_failed")
                    ):
                        return False

                    for key in (
                        "visitCount", "firstVisitDate", "lastVisitDate",
                        "sequenceNumber",
                    ):
                        if key in latest and key not in new_summary:
                            new_summary[key] = latest[key]
                    new_summary["regeneratedFromFingerprint"] = (
                        _json_fingerprint(latest)
                    )
                    commit_work = {}
                    if work is not None:
                        work["summary_fingerprint"] = _json_fingerprint(new_summary)
                        _checkpoint_completion_work(campaign_file, _work_paths["work"], work)
                        commit_work = {
                            "transaction_id": work["transaction_id"],
                            "work_path": _work_paths["work"],
                            "expected_work": copy.deepcopy(work),
                        }
                    self._commit_module_summary_locked(
                        module_name,
                        new_summary,
                        operation="regeneration",
                        **commit_work,
                    )

            info(
                f"SUCCESS: Regenerated summary for {module_name}",
                category="summary_building",
            )
            return True
        except (LiveProviderSuperseded, _ModuleCompletionOwnerActive):
            raise
        except Exception as e:
            from utils.transient_filesystem import is_transient_filesystem_error

            if is_transient_filesystem_error(e):
                raise
            error(
                f"FAILURE: regenerate_failed_summary error for {module_name}",
                exception=e, category="summary_building",
            )
            return False
        finally:
            if work is not None:
                # Provider execution has returned through its reap-finally.
                # Relinquish only our record; never touch the original archive.
                try:
                    with _campaign_transaction_lock(self.campaign_file):
                        authority = {**work, "work_path": _work_paths["work"],
                                     "campaign_path": self.campaign_file}
                        latest_work = _read_completion_work_for_pending(authority, work)
                        if latest_work is not None:
                            latest_work["ownership"]["producer"] = None
                            _durable_write_json(_work_paths["work"], latest_work)
                except LiveProviderSuperseded:
                    raise
                except Exception as exc:
                    warning(f"Could not relinquish summary regeneration work: {exc}",
                            category="summary_building")

    def _handle_module_completion_export(
        self,
        module_name: str,
        summary: Dict[str, Any],
        campaign_data: Optional[Dict[str, Any]] = None,
    ):
        """Handle exporting data from completed module to campaign state"""
        target = self.campaign_data if campaign_data is None else campaign_data
        exported_data = summary.get('exportedData', {})
        
        # Import relationships
        for entity, status in exported_data.get('relationships', {}).items():
            target['relationships'][entity] = status
        
        # Import artifacts
        for artifact, data in exported_data.get('artifacts', {}).items():
            target['artifacts'][artifact] = data
        
        # Import hubs
        for hub, data in exported_data.get('hubs', {}).items():
            # Omitted facts must not erase established property (#328).
            fields = data if isinstance(data, dict) else {'details': data}
            patch = {
                key: value for key, value in fields.items()
                if value is not None
                and not (isinstance(value, str) and not value.strip())
                and not (isinstance(value, dict) and not value)
            }
            if not patch:
                continue
            existing = target['hubs'].get(hub, {})
            record = copy.deepcopy(
                existing if isinstance(existing, dict) else {'details': existing}
            )
            record.update(copy.deepcopy(patch))
            target['hubs'][hub] = record
        
        # Import world state changes
        for key, value in exported_data.get('worldState', {}).items():
            target['worldState'][key] = value
    
    def _update_available_modules(
        self,
        completed_module: str,
        summary: Dict[str, Any],
        campaign_data: Optional[Dict[str, Any]] = None,
    ):
        """Update available modules based on completion"""
        target = self.campaign_data if campaign_data is None else campaign_data
        from core.generators.module_stitcher import ModuleStitcher

        try:
            registry = safe_json_load(
                os.path.join(os.path.dirname(self.campaign_file), "world_registry.json")
            )
        except (OSError, ValueError):
            registry = None

        # The completed module is often just the one the party left: a
        # crossing completes it to write the visit summary. A joined module
        # stays offered so the party can go back (#747); only a module the
        # registry does not join is removed. An unreadable registry removes
        # nothing, as in startup reconciliation; the next refresh decides.
        registry_readable = isinstance(registry, dict) and isinstance(registry.get("modules"), dict)
        if (
            registry_readable
            and completed_module in target['availableModules']
            and not ModuleStitcher.is_joined_registry_module(registry, completed_module)
        ):
            target['availableModules'].remove(completed_module)

        # Add newly unlocked modules. The names are model-written (T039, or
        # the party tracker in the local fallback), so only a joined module
        # is added, by its registry id (#746, the #720 rule). Spaces read as
        # underscores, as the module snapshot reads them. An unreadable
        # registry adds nothing; the next refresh lists every joined module.
        unlocked = summary.get('unlockedModules', [])
        for module in unlocked if isinstance(unlocked, list) else []:
            module_id = module.strip().replace(" ", "_") if isinstance(module, str) else ""
            if not module_id or not ModuleStitcher.is_joined_registry_module(registry, module_id):
                debug(
                    f"STATE_CHANGE: unlocked module {module!r} is not a joined module; not added",
                    category="module_management",
                )
                continue
            if module_id not in target['availableModules']:
                target['availableModules'].append(module_id)
    
    def _archive_conversation_history(
        self,
        module_name: str,
        conversation_history: List[Dict[str, Any]],
        completion_work_path: Optional[str] = None,
        completion_work: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Atomically archive history with a collision-free sequence number."""
        try:
            module_name = _normalize_module_name(module_name)
            archive_lock_target = getattr(
                self,
                "campaign_file",
                os.path.join(self.archives_dir, "campaign_archive"),
            )
            with _campaign_transaction_lock(archive_lock_target), _campaign_transaction_lock(
                f"{archive_lock_target}.archive"
            ):
                sequence_num = self._get_next_sequence_number(
                    self.archives_dir,
                    f"{module_name}_conversation",
                    ".json",
                )
                archive_file = os.path.join(
                    self.archives_dir,
                    f"{module_name}_conversation_{sequence_num:03d}.json",
                )
                archive_file = os.path.abspath(os.path.normpath(archive_file))
                archive_file = _validate_module_archive_path(
                    archive_file,
                    self.archives_dir,
                    module_name,
                )

                # Persist the intended path before creating it.  If this
                # process is killed during the write, the next same-module
                # worker can remove both the orphan and its stale writer lock.
                if completion_work_path and isinstance(completion_work, dict):
                    completion_work["archive_path"] = archive_file
                    _checkpoint_completion_work(archive_lock_target, completion_work_path, completion_work)

                archived_history = copy.deepcopy(conversation_history)
                filtered_history = []
                for msg in archived_history:
                    if (
                        msg.get("role") == "system"
                        and "=== CAMPAIGN CONTEXT ==="
                        in msg.get("content", "")
                    ):
                        print(
                            "DEBUG: [Module Archive] Filtered out campaign "
                            "context system message"
                        )
                        continue

                    if hm.is_marker(msg, *hm.MODULE_KINDS):
                        original_content = msg["content"]
                        msg["content"] = msg["content"].replace(
                            "Module transition:",
                            "[Archived] Module transition:",
                            1,
                        )
                        msg[hm.MARKER_FIELD] = hm.ARCHIVED_MODULE_TRANSITION
                        print(
                            "DEBUG: [Module Archive] Neutralized transition "
                            f"marker: '{original_content}' -> "
                            f"'{msg['content']}'"
                        )

                    filtered_history.append(msg)

                archive_data = {
                    "moduleName": module_name,
                    "sequenceNumber": sequence_num,
                    "archiveDate": datetime.now().isoformat(),
                    "conversationHistory": filtered_history,
                    "totalMessages": len(filtered_history),
                }
                if completion_work_path and isinstance(completion_work, dict):
                    archive_data["completionTransactionId"] = completion_work[
                        "transaction_id"
                    ]
                _durable_write_json(archive_file, archive_data)
                if completion_work_path and isinstance(completion_work, dict):
                    completion_work["archive_fingerprint"] = _json_fingerprint(
                        archive_data
                    )
                    _checkpoint_completion_work(archive_lock_target, completion_work_path, completion_work)
            print(
                f"DEBUG: [Module Archive] Archived {len(filtered_history)} "
                f"messages to: {archive_file}"
            )
            info(
                f"SUCCESS: Archived {len(filtered_history)} conversation "
                f"messages for {module_name} (sequence {sequence_num:03d})",
                category="summary_building",
            )
            if completion_work_path and isinstance(completion_work, dict):
                return archive_file
            return True
        except LiveProviderSuperseded:
            raise
        except Exception as e:
            from utils.transient_filesystem import is_transient_filesystem_error

            if is_transient_filesystem_error(e):
                raise
            warning(
                f"FAILURE: Failed to archive conversation history for "
                f"{module_name}: {e}",
                category="summary_building",
            )
            return False
    
    def _load_module_plot_data(self, module_name: str) -> Optional[Dict[str, Any]]:
        """Load module plot data for structured information"""
        try:
            path_manager = ModulePathManager(module_name)
            plot_file = os.path.join(path_manager.module_dir, "module_plot.json")
            
            if os.path.exists(plot_file):
                from utils import quest_record
                return quest_record.module_plot(module_name)
            else:
                debug(f"FILE_OP: No module_plot.json found for {module_name}", category="file_operations")
                return None
        except Exception as e:
            error(f"FAILURE: Error loading plot data for {module_name}", exception=e, category="module_loading")
            return None
    
    def _get_next_sequence_number(self, directory: str, base_filename: str, extension: str) -> int:
        """Find the next available sequence number for a file series"""
        import glob
        import re
        
        # Create directory if it doesn't exist
        os.makedirs(directory, exist_ok=True)
        
        # Find all existing files with the pattern
        pattern = os.path.join(directory, f"{base_filename}_*.{extension.lstrip('.')}")
        existing_files = glob.glob(pattern)
        
        if not existing_files:
            return 1
        
        # Extract sequence numbers from existing files
        sequence_numbers = []
        for file_path in existing_files:
            filename = os.path.basename(file_path)
            # Match pattern: base_filename_XXX.extension
            match = re.search(rf"{re.escape(base_filename)}_(\d+)\.{re.escape(extension.lstrip('.'))}", filename)
            if match:
                sequence_numbers.append(int(match.group(1)))
        
        # Return next available number
        return max(sequence_numbers) + 1 if sequence_numbers else 1
    
    def _get_module_visit_info(self, module_name: str) -> Dict[str, Any]:
        """Get visit tracking information for a module"""
        summary_file = os.path.join(self.summaries_dir, f"{module_name}_summary_001.json")
        if os.path.exists(summary_file):
            existing_summary = safe_json_load(summary_file)
            return {
                "visitCount": existing_summary.get("visitCount", 0),
                "firstVisitDate": existing_summary.get("firstVisitDate", None),
                "lastVisitDate": existing_summary.get("lastVisitDate", None)
            }
        return {
            "visitCount": 0,
            "firstVisitDate": None,
            "lastVisitDate": None
        }
    
    def _process_module_summary_for_export(self, summary_text: str, party_tracker_data: Dict[str, Any]) -> Dict[str, Any]:
        """Build a conservative local export when T039 is unavailable.

        The prose summary remains the durable T038 record.  This fallback
        does not attempt speculative NLP over that prose; it preserves only
        authoritative structured facts already present in the party tracker.
        """
        import copy

        exported_data = {
            "relationships": {},
            "artifacts": {},
            "hubs": {},
            "worldState": {},
            "unlockedModules": []
        }

        if not isinstance(party_tracker_data, dict):
            return exported_data

        for field in ("relationships", "artifacts", "hubs"):
            value = party_tracker_data.get(field)
            if isinstance(value, dict):
                exported_data[field].update(copy.deepcopy(value))

        world_conditions = party_tracker_data.get("worldConditions")
        if isinstance(world_conditions, dict):
            exported_data["worldState"].update(copy.deepcopy(world_conditions))

        explicit_world_state = party_tracker_data.get("worldState")
        if isinstance(explicit_world_state, dict):
            exported_data["worldState"].update(copy.deepcopy(explicit_world_state))

        party_npcs = party_tracker_data.get("partyNPCs", [])
        if isinstance(party_npcs, list):
            for npc in party_npcs:
                if not isinstance(npc, dict):
                    continue
                name = npc.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                role = npc.get("role")
                if not isinstance(role, str) or not role.strip():
                    role = "party companion"
                exported_data["relationships"].setdefault(name.strip(), role.strip())

        unlocked_modules = party_tracker_data.get("unlockedModules", [])
        if isinstance(unlocked_modules, list):
            for module_name in unlocked_modules:
                if not isinstance(module_name, str) or not module_name.strip():
                    continue
                clean_name = module_name.strip()
                if clean_name not in exported_data["unlockedModules"]:
                    exported_data["unlockedModules"].append(clean_name)

        return exported_data
    
    
    def establish_hub(self, hub_name: str, hub_data: Dict[str, Any]):
        """Establish a new hub location"""
        hub_record = {
            "establishedDate": datetime.now().isoformat(),
            "hubType": hub_data.get("hubType", "settlement"),
            "description": hub_data.get("description", ""),
            "services": hub_data.get("services", []),
            "connectedModules": hub_data.get("connectedModules", []),
            "ownership": hub_data.get("ownership", "party"),
        }

        def add_hub(campaign):
            if not isinstance(campaign.get("hubs"), dict):
                campaign["hubs"] = {}
            if not isinstance(campaign.get("worldState"), dict):
                campaign["worldState"] = {}
            campaign["hubs"][hub_name] = copy.deepcopy(hub_record)
            campaign["worldState"]["hubEstablished"] = True
            if not campaign.get("hubModule"):
                campaign["hubModule"] = hub_name
            campaign["lastUpdated"] = datetime.now().isoformat()
            return True

        self.campaign_data, _changed = mutate_campaign_state(
            self.campaign_file,
            add_hub,
            summaries_dir=self.summaries_dir,
            archives_dir=self.archives_dir,
            fallback=_default_campaign_data(),
        )
        
        info(f"STATE_CHANGE: Hub established: {hub_name}", category="module_loading")
    
    def get_available_hubs(self) -> List[str]:
        """Get list of available hub locations"""
        return list(self.campaign_data.get('hubs', {}).keys())
    
    def can_return_to_hub(self, hub_name: str) -> bool:
        """Check if party can return to a specific hub"""
        return hub_name in self.campaign_data.get('hubs', {})
    
    def transition_module(self, from_module: str, to_module: str):
        """Handle transition between modules"""
        info(f"STATE_CHANGE: Transitioning from {from_module} to {to_module}", category="module_loading")
        game_event("module_transition", {"from": from_module, "to": to_module})
        
        def set_current_module(campaign):
            campaign["currentModule"] = to_module
            campaign["lastUpdated"] = datetime.now().isoformat()
            return True

        self.campaign_data, _changed = mutate_campaign_state(
            self.campaign_file,
            set_current_module,
            summaries_dir=self.summaries_dir,
            archives_dir=self.archives_dir,
            fallback=_default_campaign_data(),
        )
    
    def can_start_module(self, module_name: str) -> bool:
        """Check if a module can be started"""
        # Simple check - is it in available modules?
        return module_name in self.campaign_data.get('availableModules', [])
    
    def get_module_from_location(self, location_id: str) -> str:
        """Determine module name from location ID - FULLY AGNOSTIC"""
        if not location_id:
            return None
            
        # Use existing ModulePathManager to scan all modules
        modules_dir = "modules"
        if not os.path.exists(modules_dir):
            return None
            
        for module_name in os.listdir(modules_dir):
            module_path = os.path.join(modules_dir, module_name)
            if os.path.isdir(module_path) and not module_name.startswith('.'):
                try:
                    path_manager = ModulePathManager(module_name)
                    # Check if location exists in this module
                    if self._location_exists_in_module(location_id, path_manager):
                        return module_name
                except:
                    continue
        
        return None
    
    def _location_exists_in_module(self, location_id: str, path_manager: ModulePathManager) -> bool:
        """Check if location ID exists in the given module"""
        import glob
        
        # Scan all area files in the module (both root and areas/ subdirectory)
        module_dir = path_manager.module_dir
        if not os.path.exists(module_dir):
            return False
            
        # Check both root directory and areas/ subdirectory
        search_patterns = [
            f"{module_dir}/*.json",          # Legacy root directory
            f"{module_dir}/areas/*.json"     # New areas/ subdirectory
        ]
        
        for pattern in search_patterns:
            for area_file in glob.glob(pattern):
                # Skip module metadata and plot files
                filename = os.path.basename(area_file)
                if (filename.endswith("_module.json") or 
                    filename.endswith("_plot.json") or 
                    filename.startswith("module_") or
                    filename.startswith("party_")):
                    continue
                    
                try:
                    area_data = safe_json_load(area_file)
                    if area_data and "locations" in area_data:
                        locations = area_data["locations"]
                        
                        # Handle both dict and list formats
                        if isinstance(locations, dict):
                            if location_id in locations:
                                return True
                        elif isinstance(locations, list):
                            for location in locations:
                                if isinstance(location, dict) and location.get("locationId") == location_id:
                                    return True
                except:
                    continue
        return False
    
    def detect_module_transition(self, from_location: str, to_location: str) -> tuple:
        """Detect if transition crosses module boundaries"""
        from_module = self.get_module_from_location(from_location)
        to_module = self.get_module_from_location(to_location)
        
        # Return (is_transition, from_module, to_module)
        if from_module and to_module and from_module != to_module:
            return (True, from_module, to_module)
        return (False, from_module, to_module)
    
    def handle_cross_module_transition(
        self,
        from_module: str,
        to_module: str,
        party_tracker_data: Dict[str, Any],
        conversation_history: List[Dict[str, Any]],
        completion_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle automatic summarization when crossing module boundaries"""
        debug(f"STATE_CHANGE: Cross-module transition detected: {from_module} -> {to_module}", category="module_loading")
        
        # Auto-summarize the module being left (allow multiple visits to same module)
        if from_module:
            print(f"DEBUG: [Module Summary] Generating AI summary for module: {from_module}")
            debug(f"STATE_CHANGE: Auto-generating summary for {from_module}...", category="summary_building")
            summary = self.complete_module(
                from_module,
                party_tracker_data,
                conversation_history,
                completion_id=completion_id,
            )
            info(f"SUCCESS: {from_module} summarized and archived (visit #{summary.get('visitCount', 1)})", category="summary_building")
            return summary
        
        debug(f"STATE_CHANGE: No summary generated - no source module specified", category="module_loading")
        return None
    
    def get_accumulated_summaries_context(self, current_module: str) -> str:
        """Get all relevant module summaries for current module context"""
        debug(f"STATE_CHANGE: get_accumulated_summaries_context called for module: {current_module}", category="summary_building")
        context_parts = []
        
        # Add campaign overview
        context_parts.append(f"CAMPAIGN: {self.campaign_data['campaignName']}")
        context_parts.append(f"Current Module: {current_module}")
        
        # Add all completed module summaries (multiple visits per module)
        debug(f"STATE_CHANGE: Completed modules: {self.campaign_data.get('completedModules', [])}", category="summary_building")
        if self.campaign_data['completedModules']:
            context_parts.append("\nPREVIOUS ADVENTURES:")
            for module in self.campaign_data['completedModules']:
                debug(f"FILE_OP: Loading summaries for module: {module}", category="summary_building")
                summaries = self._load_module_summaries(module)
                debug(f"FILE_OP: Found {len(summaries)} summaries for {module}", category="summary_building")
                if summaries:
                    context_parts.append(f"\n=== CHRONICLES OF {module.upper()} ===")
                    for i, summary in enumerate(summaries):
                        visit_num = i + 1
                        seq_num = summary.get('sequenceNumber', visit_num)
                        context_parts.append(f"\n--- Visit {visit_num} (Chronicle {seq_num:03d}) ---")
                        summary_text = summary.get('summary', 'No summary available')
                        context_parts.append(summary_text)
                        debug(f"FILE_OP: Added summary {seq_num} ({len(summary_text)} chars)", category="summary_building")

        # Add current world state
        if self.campaign_data.get('worldState'):
            context_parts.append("\nWORLD STATE:")
            for key, value in self.campaign_data['worldState'].items():
                context_parts.append(f"- {key}: {value}")

        final_context = "\n".join(context_parts)
        debug(f"SUCCESS: Final context length: {len(final_context)} characters", category="summary_building")
        return final_context


# Utility functions for integration
def get_campaign_manager():
    """Get or create campaign manager instance"""
    return CampaignManager()

def inject_campaign_context(conversation_history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Inject campaign context into conversation history"""
    manager = get_campaign_manager()
    context = manager.get_campaign_context()
    
    # Find or create campaign context message
    campaign_msg_index = None
    for i, msg in enumerate(conversation_history):
        if msg.get('role') == 'system' and 'CAMPAIGN:' in msg.get('content', ''):
            campaign_msg_index = i
            break
    
    campaign_message = {
        "role": "system",
        "content": f"=== CAMPAIGN CONTEXT ===\n{context}"
    }
    
    if campaign_msg_index is not None:
        # Update existing
        conversation_history[campaign_msg_index] = campaign_message
    else:
        # Insert after first system message
        conversation_history.insert(1, campaign_message)
    
    return conversation_history
