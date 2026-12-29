#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
CAMPAIGN NUCLEAR RESET TOOL
===========================
This script creates a complete backup of the current campaign state,
then wipes everything clean to test the virgin campaign experience.

WARNING: This will delete ALL game data after backing it up!
Use this to test character creation, party tracker generation,
and the complete fresh campaign startup process.
"""

import errno
import glob
import os
import json
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

# ANSI colors for output
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
RESET = "\033[0m"


def _reset_wait_reporter():
    last_second = [-1]

    def report(elapsed):
        second = max(0, int(elapsed))
        if second == last_second[0]:
            return
        last_second[0] = second
        from core.managers.status_manager import status_manager
        from utils.player_labels import restart_button_label

        status_manager.update_status(
            f"{restart_button_label()} is waiting for a safe campaign boundary ({second} seconds)",
            True,
        )

    return report

def print_header():
    """Print warning header"""
    print(f"\n{RED}{'='*60}")
    print("CAMPAIGN NUCLEAR RESET - COMPLETE WIPE TO VIRGIN STATE")
    print(f"{'='*60}{RESET}\n")
    print(f"{YELLOW}This will:")
    print("1. Backup EVERYTHING to a timestamped folder")
    print("2. Restore all modules from clean _BU.json backups")
    print("3. Delete ALL characters, conversations, and game state")
    print(f"4. Create a fresh campaign ready for first-time play{RESET}\n")

def create_backup():
    """Phase 1: Create complete backup of current state"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = f"modules/backups/campaign_backup_{timestamp}"
    
    print(f"\n{CYAN}PHASE 1: Creating complete backup...{RESET}")
    os.makedirs(backup_dir, exist_ok=True)
    
    # Backup modules directory (excluding backups subdirectory to prevent recursion)
    if os.path.exists("modules"):
        print(f"Backing up modules directory...")
        def ignore_backups(dir, files):
            # Runtime lock files (path_transaction_lock artifacts:
            # .transaction.lock, .completion.transaction.lock,
            # .module-transition.lock, .combat.lock, and PER-FILE locks like a
            # nested per-quest lock) can sit next to ANY locked file at ANY depth
            # -- not just the modules root. A lock HELD OPEN during reset fails the
            # copy with WinError 33 (ERROR_LOCK_VIOLATION) on Windows and is never
            # campaign save data, so exclude every lock file at EVERY depth.
            base = os.path.basename(dir)
            ignored = [name for name in files if name.endswith('.lock')]
            if base == "conversation_history":
                # Runtime transition marker is local recovery authority.
                if "pending_location_transition.json" in files:
                    ignored.append("pending_location_transition.json")
                return ignored
            if base == "modules":
                # Transaction/forensic roots and campaign-completion metadata are
                # local recovery authority, not campaign save data, and live only
                # at the modules root (next to campaign.json). Copying them would
                # make a later restore replay stale/contradictory lifecycle state.
                ignored.extend([
                    'backups',
                    '.module_transactions',
                    '.publication_transactions',
                    '.module_orphan_quarantine',
                    # Legacy publication copies nothing reads; #565 stopped writing them (#614).
                    '.integration_backups',
                    # Refresh-commit rollback state (utils/commit_state.py); only
                    # older builds wrote it, and a restored copy would roll back (#813).
                    '.commit_backups',
                    'commit_state.json',
                ])
                ignored.extend(name for name in files if '.completion' in name)
                # #2018: a module build's live workspace is never save data.
                from utils.module_publish import _BUILD_WORKSPACE_PREFIX

                ignored.extend(name for name in files if name.startswith(_BUILD_WORKSPACE_PREFIX))
            return ignored

        shutil.copytree("modules", os.path.join(backup_dir, "modules"), ignore=ignore_backups)
    
    # Backup all root game files
    root_files = [
        "party_tracker.json", "campaign.json", "world_registry.json", "player_storage.json",
        "modules/conversation_history/conversation_history.json", "modules/conversation_history/chat_history.json", "modules/conversation_history/combat_conversation_history.json",
        "modules/conversation_history/conversation_history.json", "current_location.json", "journal.json",
        "live_state.json", "live_state.json.bak", "modules/event_xp.json",
        "summary_dump.json", "trimmed_summary_dump.json", "modules/conversation_history/second_model_history.json",
        "modules/conversation_history/third_model_history.json", "debug_encounter_update.json", "debug_initial_response.json",
        "debug_npc_update.json", "debug_player_update.json", "debug_second_model.json",
        "npc_update_debug_log.json", "npc_update_detailed_log.json", "prompt_validation.json",
        "training_data.json", "debug.txt", "claude.txt",
        "modules/effects_tracker.json", "modules/effects_state.json", "modules/checks_state.json", "modules/things_state.json",
        "modules/default/effects_tracker.json"
    ]
    
    for file in root_files:
        if os.path.exists(file):
            print(f"  Backing up {file}")
            shutil.copy2(file, backup_dir)
    
    # Backup log files
    log_files = ["modules/logs/transition_debug.log", "modules/logs/adv_summary_debug.log", "modules/logs/cumulative_summary_debug.log",
                 "modules/logs/combat_builder.log", "debug_log.txt", "modules/logs/game_debug.log", "modules/logs/game_errors.log", "error.txt"]
    
    for log in log_files:
        if os.path.exists(log):
            print(f"  Backing up {log}")
            shutil.copy2(log, backup_dir)
    
    # Backup combat logs directory
    if os.path.exists("combat_logs"):
        print(f"Backing up combat_logs directory...")
        shutil.copytree("combat_logs", os.path.join(backup_dir, "combat_logs"))
    
    # Backup debug log backups
    if os.path.exists("debug_log_backups"):
        print(f"Backing up debug_log_backups directory...")
        shutil.copytree("debug_log_backups", os.path.join(backup_dir, "debug_log_backups"))

    # Backup the AUTHORITATIVE root character store (unified players + NPCs;
    # ModulePathManager.get_character_path resolves here). Nuclear reset clears
    # this in Phase 4 to reach a truly virgin state (owner decision), so it MUST
    # be backed up first -- every character remains restorable from the backup.
    # Exclude any held lock file (.lock) to avoid a Windows lock-copy failure.
    if os.path.exists("characters"):
        print(f"Backing up characters directory...")
        shutil.copytree(
            "characters",
            os.path.join(backup_dir, "characters"),
            ignore=lambda d, files: [n for n in files if n.endswith('.lock')],
        )

    # Companion memories (NPC relationships, episodes, per-NPC memory files)
    # are cleared in Phase 4 too, so the whole store is copied first; this
    # backup is the only copy of it once Reset runs (#201). Kept at its
    # relative path so a manual restore is a plain copy back.
    for memory_dir in ("data/companion_memories", "data/companion_memories_compressed"):
        if os.path.exists(memory_dir):
            print(f"Backing up {memory_dir} directory...")
            shutil.copytree(
                memory_dir,
                os.path.join(backup_dir, memory_dir),
                ignore=lambda d, files: [n for n in files if n.endswith(('.lock', '.tmp'))],
            )

    print(f"{GREEN}[OK] Backup complete: {backup_dir}{RESET}")
    return backup_dir

def discover_modules():
    """Get resettable modules from their direct structural artifacts."""
    modules = []
    if os.path.exists("modules"):
        for item in os.listdir("modules"):
            path = os.path.join("modules", item)
            if not os.path.isdir(path) or item.startswith('.') or item.endswith('_backup'):
                continue

            if (os.path.isfile(os.path.join(path, "module_context_BU.json")) or
                    os.path.isdir(os.path.join(path, "areas"))):
                modules.append(item)
                continue

            try:
                filenames = os.listdir(path)
            except OSError:
                continue

            for filename in filenames:
                candidate = os.path.join(path, filename)
                if not os.path.isfile(candidate) or not filename.endswith(".json"):
                    continue
                try:
                    with open(candidate, "r", encoding="utf-8") as handle:
                        value = json.load(handle)
                except (OSError, UnicodeError, json.JSONDecodeError):
                    continue
                if isinstance(value, dict) and all(
                    key in value for key in ("areaId", "areaName", "locations")
                ):
                    modules.append(item)
                    break
    return modules

def reset_module(module_name):
    """Reset a single module from its backup files"""
    module_path = os.path.join("modules", module_name)
    print(f"\n{CYAN}Resetting module: {module_name}{RESET}")
    
    # Find all _BU.json files
    bu_files = []
    for root, dirs, files in os.walk(module_path):
        # A save holds its own played files and their _BU copies; Reset leaves
        # them alone, as startup hydration does (#1813).
        dirs[:] = [name for name in dirs if name != "saved_games"]
        for file in files:
            if file.endswith("_BU.json"):
                bu_files.append(os.path.join(root, file))
    
    # Restore from backups
    from utils.module_lifecycle import copy_file_verified

    for bu_file in bu_files:
        original_file = bu_file.replace("_BU.json", ".json")
        if os.path.exists(bu_file):
            # #226: a transient sharing denial is retried and a live file is
            # never left half-written.
            copy_file_verified(bu_file, original_file)
            print(f"  [OK] Restored {os.path.relpath(original_file, module_path)}")
    
    # Clear characters directory completely
    chars_dir = os.path.join(module_path, "characters")
    if os.path.exists(chars_dir):
        print(f"  Clearing characters directory...")
        for file in os.listdir(chars_dir):
            file_path = os.path.join(chars_dir, file)
            if os.path.isfile(file_path):
                os.remove(file_path)
        print(f"  [OK] Characters directory cleared")
    
    # Remove legacy area files from main folder (Keep_of_Doom migration cleanup)
    if module_name == "Keep_of_Doom":
        area_ids = ["G001", "HH001", "SK001", "TBM001", "TCD001"]
        print(f"  Cleaning up legacy area files from main folder...")
        for area_id in area_ids:
            legacy_file = os.path.join(module_path, f"{area_id}.json")
            if os.path.exists(legacy_file):
                os.remove(legacy_file)
                print(f"  [OK] Removed legacy {area_id}.json from main folder")
    
    # Clear any validation reports
    validation_report = os.path.join(module_path, "validation_report.json")
    if os.path.exists(validation_report):
        os.remove(validation_report)
    
    # Clear NPC codex if exists
    npc_codex = os.path.join(module_path, "npc_codex.json")
    if os.path.exists(npc_codex):
        os.remove(npc_codex)

@contextmanager
def _reset_reconciled_boundary():
    """Retry reconciliation before entering the non-replayable Reset body."""
    from core.managers.campaign_manager import (
        _campaign_transaction_lock,
        _party_module_transition_lock,
        _recover_campaign_completion_transaction_locked,
    )
    from utils.module_refresh_lock import module_refresh_lock
    from utils.path_transaction_lock import _wait_to_retry
    from utils.transient_filesystem import is_transient_filesystem_error

    wait_reporter = _reset_wait_reporter()
    started = time.monotonic()
    while True:
        # Preserve the global party -> module -> campaign lock order.
        with _party_module_transition_lock(wait_callback=wait_reporter):
            with module_refresh_lock(
                max_wait_seconds=None, wait_callback=wait_reporter,
            ) as refresh_acquired:
                if not refresh_acquired:
                    raise TimeoutError("Module refresh is active; retry reset")
                with _campaign_transaction_lock(
                    "modules/campaign.json", wait_callback=wait_reporter,
                ):
                    try:
                        _recover_campaign_completion_transaction_locked(
                            "modules/campaign.json", "modules/campaign_summaries",
                            "modules/campaign_archives",
                        )
                    except OSError as exc:
                        if not is_transient_filesystem_error(exc):
                            raise
                    else:
                        # Body faults must propagate, never replay backup/wipe.
                        yield
                        return
        # Release every lifecycle lock before reporting or waiting to retry.
        _wait_to_retry(None, 0.05, wait_reporter, started)


def reset_global_state():
    """Reset global files without interleaving a party module publication."""
    from core.managers.check_damage import finish_interrupted_checks
    from core.nql.event_xp import discard_locked

    with _reset_reconciled_boundary():
        discard_locked()
        finish_interrupted_checks(lifecycle_locked=True)
        return _reset_global_state_locked()


def _write_party_tracker(value):
    """Whole-file tracker write for a Reset that replaces shipped files (#1810)."""
    from utils.file_operations import ON_READ_ONLY_FAIL, safe_write_json

    if not safe_write_json("party_tracker.json", value, create_backup=False,
                           on_read_only=ON_READ_ONLY_FAIL):
        raise OSError("The party tracker could not be saved")


def _reset_global_state_locked(*, reset_prepared=False, keep_tracker=False):
    """Phase 3: Create fresh game state"""
    print(f"\n{CYAN}PHASE 3: Creating fresh game state...{RESET}")

    campaign_file = os.path.join("modules", "campaign.json")
    from core.managers.campaign_manager import (
        _bump_campaign_lifecycle_epoch,
    )

    if not reset_prepared:
        # P2b: reset no longer touches the module-lifecycle store or invalidates
        # publication receipts (that subsystem is gone). Only the separate
        # campaign-completion timeline needs guarding before the wipe begins.
        _bump_campaign_lifecycle_epoch(campaign_file)
    
    # Reset party tracker to empty object (matches installer behavior)
    if not keep_tracker:
        with open("party_tracker.json", 'w') as f:
            f.write("{}")
        print("  [OK] Reset party_tracker.json to {}")
    
    # Delete existing player storage - let game create fresh one
    if os.path.exists("player_storage.json"):
        os.remove("player_storage.json")
        print("  [OK] Removed player_storage.json (will be created fresh)")

    # The engine's location record: a fresh game starts from the seeds
    for live_state_file in ("live_state.json", "live_state.json.bak", "modules/event_xp.json"):
        if os.path.exists(live_state_file):
            os.remove(live_state_file)
            print(f"  [OK] Removed {live_state_file} (will be created fresh)")
    
    # The player's journal of each adventure: a fresh game writes its own. A
    # reader that holds one open cannot veto the Reset.
    journal_files = os.path.join("modules", "*", "player_quests_*.json")
    for journal_file in glob.glob(journal_files) + glob.glob(journal_files + ".bak"):
        try:
            os.remove(journal_file)
            print(f"  [OK] Removed {journal_file} (will be created fresh)")
        except OSError as exc:
            print(f"  [WARNING] {journal_file} stays ({type(exc).__name__})")

    # Delete campaign state and its transactional metadata under the same
    # lifecycle boundary used by completion/save/restore.
    if os.path.exists(campaign_file):
        os.remove(campaign_file)
        print("  [OK] Removed modules/campaign.json (will be created fresh)")
    completion_metadata = os.path.join(
        os.path.dirname(campaign_file),
        f".{os.path.basename(campaign_file)}.completion",
    )
    if os.path.isdir(completion_metadata):
        shutil.rmtree(completion_metadata)
        print("  [OK] Removed campaign completion recovery metadata")
    
    # Delete world_registry.json - let module stitcher create fresh one
    world_registry_file = os.path.join("modules", "world_registry.json")
    if os.path.exists(world_registry_file):
        os.remove(world_registry_file)
        print("  [OK] Removed world_registry.json (will be created fresh)")
    
    # Delete effects_tracker.json files
    effects_tracker_files = [
        "modules/effects_tracker.json",
        "modules/effects_state.json",
        # A new game starts with no pending checks (#940).
        "modules/checks_state.json",
        "modules/things_state.json",
        "modules/default/effects_tracker.json",
    ]
    for file in effects_tracker_files:
        if os.path.exists(file):
            os.remove(file)
    try:
        from core.managers.search_here import discard_acknowledgments
        discard_acknowledgments()
    except Exception:
        pass  # Optional search state cannot block a fresh campaign.
    
    # Reset current location to Keep of Doom starting point
    starting_location = {
        "locationId": "A01",
        "name": "Hillfar General Store",
        "description": "A well-stocked general store with wooden shelves filled with adventuring supplies. Lanterns hang from the ceiling, casting warm light over the various goods. The shopkeeper, a friendly halfling named Pip, greets customers with enthusiasm.",
        "npcs": ["Pip Goodbarrel (Shopkeeper)"],
        "objects": ["Shop Counter", "Supply Shelves", "Equipment Racks"],
        "hiddenObjects": [],
        "exits": {
            "north": {"locationId": "A03", "description": "To Market Square"},
            "outside": {"locationId": "A03", "description": "To Market Square"}
        },
        "descriptionShort": "A cozy general store run by Pip the halfling"
    }
    
    with open("current_location.json", 'w', encoding='utf-8') as f:
        json.dump(starting_location, f, indent=2, ensure_ascii=False)
    print("  [OK] Reset current_location.json to starting point (HH001 A01)")
    
    # The chronicle starts fresh: no journal until the first departure,
    # exactly as on a new install (the departure commit creates it).
    try:
        os.remove("journal.json")
        print("  [OK] Removed journal.json (will be created fresh)")
    except FileNotFoundError:
        pass
    
    # Delete world_registry.json - will be recreated
    if os.path.exists("world_registry.json"):
        os.remove("world_registry.json")
        print("  [OK] Removed world_registry.json (will be created fresh)")

    pending_transition = os.path.join(
        "modules",
        "conversation_history",
        "pending_location_transition.json",
    )
    if os.path.exists(pending_transition):
        os.remove(pending_transition)
        print("  [OK] Removed stale location-transition recovery marker")

def clear_all_files():
    """Phase 4: Delete all generated files"""
    print(f"\n{CYAN}PHASE 4: Clearing all generated files...{RESET}")

    # This record can resume and publish an approved build. Unlike diagnostic
    # files below, it must not survive a successful Reset. Phase 1 backed it up.
    startup_history = "modules/conversation_history/startup_conversation.json"
    report_wait = _reset_wait_reporter()
    wait_started = time.monotonic()
    while True:
        try:
            os.remove(startup_history)
            print("  [OK] Cleared unfinished character creation")
            break
        except FileNotFoundError:
            break
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            report_wait(time.monotonic() - wait_started)
            time.sleep(0.1)
    
    # A new campaign gets fresh notices. A busy display cache cannot veto Reset.
    from utils.player_notice import MODULE_CHECK_NOTICES
    try:
        os.remove(MODULE_CHECK_NOTICES)
    except OSError:
        pass

    # Conversation files and caches
    conversation_files = [
        "modules/conversation_history/conversation_history.json", "modules/conversation_history/chat_history.json",
        "modules/conversation_history/combat_conversation_history.json", "player_conversation_history.json",
        "modules/conversation_history/game_interface_cache.json", "modules/conversation_history/compression_cache.json",
        "modules/conversation_history/combat_user_message_cache.json",
        "modules/conversation_history/pending_location_transition.json",
    ]
    
    for file in conversation_files:
        if os.path.exists(file):
            try:
                os.remove(file)
                print(f"  [OK] Deleted {file}")
            except PermissionError:
                print(f"  [SKIP] Skipped {file} (file in use)")
            except Exception as e:
                print(f"  [SKIP] Could not delete {file}: {e}")
    
    # Debug and log files
    debug_files = [
        "modules/logs/transition_debug.log", "modules/logs/adv_summary_debug.log", "modules/logs/cumulative_summary_debug.log",
        "modules/logs/combat_builder.log", "debug_log.txt", "modules/logs/game_debug.log", "modules/logs/game_errors.log", "error.txt",
        "summary_dump.json", "trimmed_summary_dump.json", "modules/conversation_history/second_model_history.json",
        "modules/conversation_history/third_model_history.json", "debug_encounter_update.json", "debug_initial_response.json",
        "debug_npc_update.json", "debug_player_update.json", "debug_second_model.json",
        "npc_update_debug_log.json", "npc_update_detailed_log.json", "prompt_validation.json",
        "modules/conversation_history/combat_validation_log.json", "debug_ai_response.json", "dialogue_summary.json",
        "debug_critical_field_loss.json", "debug_npc_update.json"
    ]
    
    for file in debug_files:
        if os.path.exists(file):
            try:
                os.remove(file)
                print(f"  [OK] Deleted {file}")
            except PermissionError:
                print(f"  [SKIP] Skipped {file} (file in use)")
            except Exception as e:
                print(f"  [SKIP] Could not delete {file}: {e}")
    
    # Clear combat logs directory
    if os.path.exists("combat_logs"):
        shutil.rmtree("combat_logs")
        print("  [OK] Cleared combat_logs directory")

    # Encounter JSON and recovery backups are authoritative live campaign
    # state. The complete modules tree was copied in Phase 1; remove only
    # those data files here and preserve persistent lock paths/inodes.
    encounters_dir = Path("modules/encounters")
    if encounters_dir.is_dir():
        removed_encounters = 0
        for encounter_path in encounters_dir.rglob("*"):
            if encounter_path.is_file() and (
                encounter_path.name.endswith(".json")
                or encounter_path.name.endswith(".bak")
            ):
                encounter_path.unlink()
                removed_encounters += 1
        print(f"  [OK] Cleared {removed_encounters} live encounter state files")

    # Clear companion memories
    if os.path.exists("data/companion_memories"):
        shutil.rmtree("data/companion_memories")
        os.makedirs("data/companion_memories")
        print("  [OK] Cleared companion memories")

    if os.path.exists("data/companion_memories_compressed"):
        shutil.rmtree("data/companion_memories_compressed")
        os.makedirs("data/companion_memories_compressed")
        print("  [OK] Cleared compressed companion memories")

    # Clear the AUTHORITATIVE root character store (players + NPCs) for a truly
    # virgin reset (owner decision). reset_module only clears the LEGACY
    # module-local characters/ dirs, so without this the real character store
    # (ModulePathManager.get_character_path -> characters/*.json) survived reset
    # despite the "All characters cleared" claim. Already backed up in Phase 1.
    if os.path.exists("characters"):
        shutil.rmtree("characters")
        os.makedirs("characters")
        print("  [OK] Cleared characters directory (root player/NPC store)")

    # Clear campaign archives and summaries
    if os.path.exists("modules/campaign_archives"):
        shutil.rmtree("modules/campaign_archives")
        os.makedirs("modules/campaign_archives")
        print("  [OK] Cleared campaign_archives")
    
    if os.path.exists("modules/campaign_summaries"):
        shutil.rmtree("modules/campaign_summaries")
        os.makedirs("modules/campaign_summaries")
        print("  [OK] Cleared campaign_summaries")

def perform_reset_logic(only_if=None, *, before_mutation=None):
    """Run the full reset under the shared campaign lifecycle boundary.

    ``only_if`` is checked again inside the lock; False returns None, unchanged.
    """
    from core.combat.invocation import (
        begin_invocation_supersession,
        end_invocation_supersession,
    )
    from core.managers.check_damage import finish_interrupted_checks
    from core.nql.event_xp import discard_locked

    from utils.capture.live_provider_call import (
        bump_game_epoch, reap_episode_captures, rolling_capture_io_lock,
    )

    invocation_barrier = begin_invocation_supersession("reset")
    try:
        if only_if is not None and not only_if():
            return None
        # Fence in-process work before draining it, outside all campaign locks.
        bump_game_epoch("reset")
        deadline = time.monotonic() + 0.5
        if reap_episode_captures(timeout_seconds=0.5) is False:
            raise TimeoutError(errno.EBUSY, os.strerror(errno.EBUSY))
        with rolling_capture_io_lock(timeout_seconds=max(0.0, deadline - time.monotonic())) as acquired:
            if not acquired:
                raise TimeoutError(errno.EBUSY, os.strerror(errno.EBUSY))
            if before_mutation is not None:
                before_mutation()
            with _reset_reconciled_boundary():
                if only_if is not None and not only_if():
                    return None
                discard_locked()
                finish_interrupted_checks(lifecycle_locked=True)
                from utils.build_record import remove_record_for_lifecycle

                remove_record_for_lifecycle("reset")
                return _perform_reset_logic_locked()
    finally:
        try:
            from core.ai.action_handler import TurnRoster

            TurnRoster.clear()
        finally:
            end_invocation_supersession(invocation_barrier)


def _perform_reset_logic_locked():
    """The core logic of the reset, without prompts or top-level error handling."""
    # Phase 1: Backup everything
    backup_dir = create_backup()

    # P2b: reset no longer invalidates module-publication receipts (that
    # subsystem is gone). Once the backup is durable, bump the campaign
    # lifecycle epoch to retire stale workers before the first live mutation.
    from core.ai.rolling_turn_ids import SIDECAR_PATH, discard
    from core.managers.campaign_manager import _bump_campaign_lifecycle_epoch

    _bump_campaign_lifecycle_epoch("modules/campaign.json")
    discard(SIDECAR_PATH)
    
    # #1810: replacing shipped files is marked first and cleared last, so a stop
    # anywhere between makes the next launch run this Reset again. That holds
    # only if no new game commits first: commit empties the tracker (#1284),
    # marker included, and no launch runs it then.
    from utils.shipped_modules import (
        RESET_UNFINISHED, refresh_shipped_files, reset_unfinished, stale_files,
    )
    replacing = reset_unfinished() or bool(stale_files())
    if replacing:
        _write_party_tracker(RESET_UNFINISHED)
        refresh_shipped_files()

    # Phase 2: Reset all modules
    print(f"\n{CYAN}PHASE 2: Resetting all modules from backups...{RESET}")
    modules = discover_modules()
    print(f"Found {len(modules)} modules: {', '.join(modules)}")
    
    for module in modules:
        reset_module(module)
    
    # Phase 3: Reset global state
    _reset_global_state_locked(reset_prepared=True, keep_tracker=replacing)
    
    # Phase 4: Clear all generated files
    clear_all_files()

    if replacing:
        _write_party_tracker({})
    
    return backup_dir

def main():
    """Main reset function for command-line execution"""
    print_header()
    
    # Confirm with user
    response = input(f"\n{RED}Are you sure you want to completely reset the campaign? (yes/no): {RESET}")
    if response.lower() != 'yes':
        print(f"{YELLOW}Reset cancelled.{RESET}")
        return
    
    backup_dir = "backup failed" # Default value
    try:
        backup_dir = perform_reset_logic()
        
        # Success message
        print(f"\n{GREEN}{'='*60}")
        print("CAMPAIGN RESET COMPLETE!")
        print(f"{'='*60}{RESET}")
        print(f"\n{GREEN}[OK] Current state backed up to: {backup_dir}")
        print(f"[OK] All modules restored from clean backups")
        print(f"[OK] All characters and game state cleared")
        print(f"[OK] Ready for virgin campaign testing!{RESET}")
        print(f"\n{YELLOW}Next steps:")
        print("1. Run the game to test party tracker creation")
        print("2. Create a new character to test character generation")
        print(f"3. Begin your fresh campaign!{RESET}\n")
        
    except Exception as e:
        print(f"\n{RED}ERROR during reset: {str(e)}{RESET}")
        print(f"{YELLOW}Your backup is safe in: {backup_dir}{RESET}")
        raise

if __name__ == "__main__":
    main()
