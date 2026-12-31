#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
Character Creation & Module Selection Startup Wizard

Handles first-time setup when no player character or module is configured.
Provides AI-powered character creation and module selection in a single file.

Uses module-centric architecture for self-contained adventures.
Portions derived from SRD 5.2.1, licensed under CC BY 4.0.
"""

import copy
import json
import os
import re
import shutil
from contextlib import contextmanager
from uuid import uuid4
from datetime import datetime
from pathlib import Path
from core.ai import api_client
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T092", "utils/startup_wizard.py", 1035)
register_callsite("T093", "utils/startup_wizard.py", 2032)
register_callsite("T124", "utils/startup_wizard.py", 826)
from jsonschema import validate, ValidationError
from core.generators.module_stitcher import ModuleStitcher
from utils.startup_prompt_builder import build_character_creation_system_prompt as _build_character_creation_system_prompt
from utils.startup_prompt_builder import GUIDE_SPEAK, GUIDE_WHO, build_startup_review_prompt
from utils.startup_prompt_builder import (
    ORIGINS_FILE, STARTUP_RULES_REFERENCE_PURPOSE, build_startup_rules_reference,
)
from utils.startup_contract import (
    Settled, StartupContractError, check_finalize, creation_alignments, parse_startup_response, parse_startup_review,
    parse_startup_checkpoint,
)
from core.nql import creation_blocks, creation_build, creation_scope
from utils.character_sheet_contract import (
    extract_json_object,
    repair_required_ammunition_field,
    repair_startup_character_sheet,
)

import config
from utils.encoding_utils import safe_json_load, sanitize_dict
from utils.file_operations import safe_write_json
from utils.module_path_manager import ModulePathManager
from utils.enhanced_logger import debug, info, warning, error, file_only, set_script_name
from core.managers.status_manager import (
    status_manager, status_processing_ai, status_validating,
    status_loading, status_ready, status_saving
)

# Set script name for logging
set_script_name("startup_wizard")

# Color constants for status display
GOLD = "\033[38;2;255;215;0m"  # Gold color for status messages
RESET_COLOR = "\033[0m"

# Status display configuration
current_status_line = None
web_mode = False

# Check if we're running in web mode by looking for the web output capture
try:
    import sys
    if hasattr(sys.stdout, '__class__') and 'WebOutputCapture' in str(sys.stdout.__class__):
        web_mode = True
except:
    pass

def display_status(message):
    """Display status message above the command prompt"""
    global current_status_line
    
    # In web mode, status is handled by the web interface
    if web_mode:
        return
        
    # Console mode - display status line
    # Clear previous status line if exists
    if current_status_line is not None:
        print(f"\r{' ' * len(current_status_line)}\r", end='', flush=True)
    # Display new status
    status_display = f"{GOLD}[{message}]{RESET_COLOR}"
    print(f"\r{status_display}", flush=True)
    current_status_line = status_display

def status_callback(message, is_processing):
    """Callback for status manager to display status updates"""
    # In web mode, the web interface handles status display
    if web_mode:
        # The status manager will already be using the web's callback
        return
        
    # Console mode
    if is_processing:
        display_status(message)
    else:
        # Clear status when ready
        global current_status_line
        if current_status_line is not None:
            print(f"\r{' ' * len(current_status_line)}\r", end='', flush=True)
            current_status_line = None

# Only register our callback in console mode
# In web mode, the web interface will have already set its own callback
if not web_mode:
    status_manager.set_callback(status_callback)

# Conversation file for character creation (separate from main game)
STARTUP_CONVERSATION_FILE = "modules/conversation_history/startup_conversation.json"

STARTING_LOCATION_FIELDS = (
    "areaId",
    "areaName",
    "locationId",
    "locationName",
    "weather",
    "politicalClimate",
)


# ===== MAIN ORCHESTRATION =====

def initialize_game_files_from_bu():
    """Initialize game files from BU templates if they don't exist"""
    initialized_count = 0

    modules_root = Path("modules")
    if not modules_root.is_dir():
        return initialized_count

    # Walk only public module roots. Hidden lifecycle/forensic trees may hold
    # complete-looking candidates, but startup must never mutate or expose
    # them before transaction recovery authorizes promotion.
    support_roots = {
        "backups",
        "campaign_archives",
        "campaign_summaries",
        "conversation_history",
        "encounters",
        "logs",
    }
    public_module_roots = (
        entry
        for entry in modules_root.iterdir()
        if entry.is_dir()
        and not entry.name.startswith(".")
        and entry.name not in support_roots
    )
    for module_root in public_module_roots:
        for bu_file in module_root.rglob("*_BU.json"):
            # Skip files in saved_games directories
            if "saved_games" in bu_file.parts:
                continue

            # Determine the corresponding live file name
            live_file = str(bu_file).replace("_BU.json", ".json")

            # Only copy if the live file doesn't exist
            if not os.path.exists(live_file):
                try:
                    shutil.copy2(bu_file, live_file)
                    initialized_count += 1
                except Exception as e:
                    warning(
                        f"Failed to initialize {live_file}: {e}",
                        category="startup",
                    )
    
    return initialized_count

class StartupNewLine(Exception):
    """After a failed answer the player sent another line than the one that waits for its answer (#2577)."""

    def __init__(self, line):
        super().__init__("new player line")
        self.line = line


class StartupCancelled(Exception):
    """Intentional input cancellation; retained setup is not a failure."""


def _foreign_save(module_name):
    """True when party_tracker.json is another installed module's save
    (D-1285-1): its module value is an installed folder id, never a name, and
    not the selected one. Any other value (empty, a display name, a module no
    longer installed) is not one: #1284 still empties the tracker at commit."""
    tracker = safe_json_load("party_tracker.json")
    module = tracker.get("module") if isinstance(tracker, dict) else None
    if not isinstance(module, str) or module == module_name:
        return False
    from utils.capture.live_provider_call import LiveProviderSuperseded
    try:
        installed = {entry["name"] for entry in scan_available_modules()}
    except LiveProviderSuperseded:
        raise
    except Exception as exc:
        # An unreadable catalog is not a foreign save; setup goes on (B1).
        warning(f"Foreign-save check skipped: {exc}", category="startup")
        return False
    return module in installed


def reset_foreign_save(module_name):
    """Run the whole Reset, backup first, before a new game starts over another
    module's save (#1285, D-1285-1). True when it ran. A reset that does not
    finish is reported and setup goes on (B1); the tracker is still emptied at
    commit (#1284). Once it has begun replacing shipped files, setup stops
    there instead. A later Start in the same launch goes on: the marker has no
    module, so it is not a foreign save, and that game begins on a part-new
    module (#1810)."""
    if not _foreign_save(module_name):
        return False
    from utils.reset_campaign import perform_reset_logic
    try:
        backup_dir = perform_reset_logic()
    except Exception as exc:
        from utils.player_notice import show_reset_failed

        show_reset_failed(exc)
        from utils.shipped_modules import reset_unfinished

        if reset_unfinished():
            raise StartupCancelled() from None
        return False
    from web.shared_state import message_log_reset
    message_log_reset()
    from utils.player_notice import show_player_notice
    from utils.player_labels import restart_button_label
    show_player_notice("This save belonged to another adventure, so the campaign was reset "
                       f"first, as {restart_button_label()} does. The old game is backed up in {backup_dir}.")
    return True


def run_startup_sequence():
    """Resume the shared setup, publishing success only from verified files."""
    from utils.capture.live_provider_call import LiveProviderSuperseded

    initialize_game_files_from_bu()
    try:
        conversation = initialize_startup_conversation()
        module = select_module(conversation)
        if not module:
            return False
        if reset_foreign_save(module["name"]):
            # Reset removed the setup file; the choices made so far are in memory.
            save_startup_conversation(conversation)
        progress = _startup_progress(conversation) or {}
        if progress.get("candidate") and progress.get("phase") in {"approved", "character_saved", "ready"}:
            with _startup_operation() as scope:
                _commit_startup_build(conversation, module, progress["candidate"],
                                      live_scope=scope, preserve_existing=True)
            character = progress["candidate"]
        else:
            name = (create_new_character(conversation, module)
                    if _startup_interview_started(conversation)
                    else select_or_create_character(conversation, module))
            if not name:
                return False
            # The adventure can have changed in the talk.
            module = {"name": (_startup_progress(conversation) or {}).get("module") or module["name"]}
            character = safe_json_load(ModulePathManager(module["name"]).get_character_unified_path(name))
        if not _startup_build_ready(module["name"], character):
            raise LiveProviderSuperseded("Startup state changed before handoff")
        cleanup_startup_conversation()
        return True
    except LiveProviderSuperseded:
        raise
    except (StartupCancelled, KeyboardInterrupt, EOFError) as stop:
        # #341: a headless Reset ends input the same way as Quit, then removes
        # the unfinished interview; it must not be told its choices are kept.
        from utils.shipped_modules import reset_unfinished

        told = isinstance(stop, StartupCancelled) and stop.args  # the guide's own pause words
        if not told and _input_control_kind() != "reset" and not reset_unfinished():
            from utils.player_notice import show_player_notice

            # An operational notice, not the DM's voice.
            show_player_notice("Setup paused. Your choices are retained.")
        raise StartupCancelled() from None


def startup_required(party_file="party_tracker.json"):
    """Check if player character or module is missing"""
    try:
        history = safe_json_load(STARTUP_CONVERSATION_FILE)
        if isinstance(history, list):
            progress = _startup_progress(history)
            if progress and progress["phase"] != "ready":
                return True
            # A ready checkpoint already passed commit/read-back. If archiving
            # failed, it is history, not authority over subsequent HP, XP or
            # travel. Resume from the current campaign below, not its old build.
        party_data = safe_json_load(party_file)
        if not party_data:
            return True
        
        # Check if module is missing or empty
        module = party_data.get("module", "").strip()
        if not module:
            return True
        
        # Check if partyMembers is missing or empty
        party_members = party_data.get("partyMembers", [])
        if not party_members:
            return True
        
        # Check if the player character file actually exists
        if party_members:
            player_name = party_members[0]
            path_manager = ModulePathManager(module)
            char_path = path_manager.get_character_unified_path(player_name)
            if not os.path.exists(char_path):
                return True
        
        return False
        
    except Exception:
        return True  # If anything fails, assume setup needed

# ===== MODULE MANAGEMENT =====

def scan_available_modules():
    """List playable modules from disk.

    P1 strip (post-715732d5 regression review): listing the adventures a player
    can start is a READ-ONLY operation. Commit 715732d5 gated it behind
    ModuleLifecycleStore.recover(), which returns INDETERMINATE for ANY leftover
    build-transaction residue (or a stray desktop.ini under
    modules/.module_transactions) and made the scan return [] -> "No modules
    available" with both bundled adventures sitting on disk (issues #167/#172/
    #173). The legacy scan (pre-715732d5) was a plain os.listdir and never had
    this failure mode. We restore that: NO recover() gate on the read-only scan.
    Crash-safe recovery still runs where it belongs -- in the module BUILD/publish
    paths (createNewModule, campaign integration), which are unchanged.

    The module_refresh_lock is kept (benign single-writer; guarantees any
    downstream lock-ownership assertions pass and serializes against a
    concurrent build). Contention retains the scan and remains cancellable;
    a busy catalog is not an empty catalog.
    """
    from utils.module_refresh_lock import module_refresh_lock
    from utils.capture.live_provider_call import _interruptible_wait, drain_live_saves
    from utils.transient_filesystem import is_transient_filesystem_error

    with _startup_operation() as scope:
        while True:
            with _startup_commit_guard(scope):
                pass
            try:
                with module_refresh_lock(max_wait_seconds=0.1) as acquired:
                    if acquired:
                        with _startup_commit_guard(scope):
                            pass
                        return _scan_available_modules_locked()
            except OSError as exc:
                if not is_transient_filesystem_error(exc):
                    raise
            drain_live_saves(scope)
            _interruptible_wait(
                0.2, scope,
                "Waiting for the module catalog; your startup choices are retained.",
                display_status,
            )


def _scan_available_modules_locked():
    """Find all available modules in modules/ directory"""
    status_loading()
    modules = []

    if not os.path.exists("modules"):
        print("Error: No modules directory found!")
        status_ready()
        return modules

    # Issue #167: a completely fresh install ships the bundled adventures as
    # *_BU.json masters only (live files are runtime state). Reuse the existing
    # guarded hydrator (skips saved_games snapshots + support dirs; strictly
    # only-if-missing, never overwrites) so any scan caller sees playable
    # modules even if its entry path did not run the wizard's own hydration.
    initialize_game_files_from_bu()

    # P1 strip: the catalog is ALWAYS derived from disk (legacy behavior). Commit
    # 715732d5 made world_registry.json the PREFERRED catalog, so an empty or
    # partial registry (fresh install, or interrupted/failed registration) shadowed
    # the real on-disk modules -> "No modules available" (#167/#173). The registry
    # is metadata written by the build/integration path; it is NOT the source of
    # truth for "what can I play". Reverting to os.listdir removes the shadow class
    # entirely (including the partial-registry case a preference check can't cover).
    catalog_names = os.listdir("modules")

    for item in catalog_names:
        module_path = f"modules/{item}"
        if os.path.isdir(module_path):
            if item.startswith('.'):
                continue
            # These directories contain runtime/support data, not playable
            # modules.  Analyzing them is both noisy and (historically) could
            # trigger an unnecessary creative travel-narration request.
            if item in {
                'backups',
                'campaign_archives',
                'campaign_summaries',
                'conversation_history',
                'default',
                'encounters',
                'logs',
            }:
                continue
            
            # Use module_stitcher detection method (current architecture)
            module_data = None
            try:
                from core.generators.module_stitcher import CHECK_PENDING, ModuleStitcher
                if os.path.exists(os.path.join(module_path, CHECK_PENDING)):
                    continue  # made in play, and its content check has not passed yet
                stitcher = ModuleStitcher()
                # Module selection only needs local metadata. Travel narration
                # belongs to integration/transition flows, not startup scans.
                detected_data = stitcher.analyze_module(
                    item, include_travel_narration=False
                )
                
                if detected_data and detected_data.get('areas'):
                    # Calculate actual level range from area data
                    # The analyzer fills absent levels with 1; use actual data
                    # rather than treating that default as a recommendation.
                    actual_data = load_module_for_ai_analysis(item) or {}
                    levels = [area['recommendedLevel']
                              for area in actual_data.get('areas', {}).values()
                              if type(area.get('recommendedLevel')) is int]
                    
                    level_range = {}
                    if levels:
                        level_range = {'min': min(levels), 'max': max(levels)}
                    
                    module_data = {
                        'moduleName': item.replace('_', ' ').title(),
                        'moduleDescription': f"Adventure module with {len(detected_data['areas'])} areas",
                        'moduleMetadata': {
                            'levelRange': level_range,
                            'estimatedPlayTime': 'Unknown'
                        }
                    }
            except Exception as e:
                print(f"Warning: Could not analyze module {item}: {e}")
                continue
            
            # Add module if we have valid data
            if module_data:
                modules.append({
                    'name': item,
                    'display_name': module_data.get('moduleName', item),
                    'description': module_data.get('moduleDescription', 'No description available'),
                    'level_range': module_data.get('moduleMetadata', {}).get('levelRange', {}),
                    'play_time': module_data.get('moduleMetadata', {}).get('estimatedPlayTime', 'Unknown'),
                    'path': module_path
                })
    
    # Sort modules by minimum level (lowest first)
    modules.sort(key=lambda m: m['level_range'].get('min', 99))
    
    status_ready()
    return modules

def _present_startup_menu(conversation, prompt, *, phase="startup_interview"):
    """Keep catalog presentation separate from retained interview instructions."""
    request = [
        {"role": "system", "content": (
            f"{GUIDE_WHO}\n{GUIDE_SPEAK}\n"
            "Present only the supplied startup menu in plain ASCII prose. "
            "Preserve every option and its exact menu number. Do not choose "
            "for the player, create a character, or claim anything was saved. "
            "This is menu presentation, not a character interview; do not emit JSON."
        )},
        {"role": "user", "content": prompt},
    ]
    with _startup_operation() as scope:
        response = get_ai_response(request, persist_response=False,
                                   live_scope=scope, startup_phase=phase)
        conversation.extend([
            {"role": "system", "content": prompt},
            {"role": "assistant", "content": response},
        ])
        save_startup_conversation(conversation, live_scope=scope)
        _say(f"Dungeon Master: {response}")


def _menu_key(text):
    """One whole menu answer or option name, spacing and case folded (D-KW-6)."""
    return " ".join(str(text).split()).casefold()


def _input_control_kind():
    """The lifecycle control that ended input ("quit", "reset"), read from the
    headless stdin when it carries one (#341); None for a terminal or the web."""
    import sys

    kind = getattr(sys.stdin, "lifecycle_control_kind", None)
    try:
        return kind() if callable(kind) else None
    except Exception:
        return None


def _say(text, flush=False):
    """A player-facing wizard line (#257): the frontend's narration sink, else today's print.

    The card is what the stdout scraper used to build from the same line: the
    text without its "Dungeon Master:" prefix and surrounding blank lines. With
    no sink (the plain terminal) the print is byte-identical to before.
    """
    from web.shared_state import emit_player_output

    content = text.strip()
    if content.startswith("Dungeon Master:"):
        content = content[len("Dungeon Master:"):].strip()
    if content and emit_player_output(
        {"type": "narration", "channel": "main", "content": content}
    ) is True:
        return
    print(text, flush=flush)


# D-STARTUP-MENU-1 (#1260): the adventure menu lists the module builder as its
# last option. It is not stitched in yet: choosing it says so and shows the menu
# again; nothing here imports or starts the builder.
MODULE_BUILDER_OPTION = "Create a new adventure (module builder)"


UNREAD_FACT = "The player's last line could not be read. Ask again which they want; do not welcome them again."


def _builder_fact():
    return ("The player chose the module builder. It is coming soon and cannot be used yet. Tell the player this, "
            "do not welcome them again, and present the adventures again.")



def _builder_option_shown():
    """#2065 (D-HOSTED-1): the builder option is listed only where in-play
    builds are allowed; a hosted world leaves it out of the menu and its prompt."""
    from utils.provider_gateway import in_play_builds_allowed
    return in_play_builds_allowed()


def _builder_labels():
    """The menu labels after the installed adventures: the builder option, or none."""
    return [MODULE_BUILDER_OPTION] if _builder_option_shown() else []


def _read_menu_sentence(menu, labels, details, line):
    """A menu answer code did not resolve, read by T127 (D-STARTUP-MENU-1): the
    numbered options as printed and the player's whole line; returns {"choice": n},
    {"question": text} or {"unavailable": outcome}."""
    from core.ai.menu_answer import read_menu_answer, request_payload
    options = [{"number": number, "name": label, "detail": detail}
               for number, (label, detail) in enumerate(zip(labels, details), 1)]
    return read_menu_answer(request_payload(menu, options, line))


def _too_hard_for_a_new_hero(module):
    """The sentence on an adventure made for a higher level than a new hero has, or ""."""
    least = (module.get("level_range") or {}).get("min")
    if type(least) is not int or least <= creation_build.NEW_HERO_LEVEL:
        return ""
    return (f"A new hero starts at level {creation_build.NEW_HERO_LEVEL}, and this adventure is made for heroes of "
            f"level {least} or higher, so it will be very hard for a new hero.")


def _hard_pick_note(conversation, module, begun):
    """What the guide tells before the first question, or "": the player may have picked the adventure by its number
    alone. Not again once an answer of this interview is published."""
    if any(m.get("role") == "assistant" for m in conversation[begun:]):
        return ""
    return _too_hard_for_a_new_hero(module)


def _level_label(module):
    level_range = module.get("level_range") or {}
    return (f"Levels {level_range['min']}-{level_range['max']}"
            if 'min' in level_range and 'max' in level_range else 'Level range unknown')


def _adventure_label(module):
    """An adventure as the guide's note lists it."""
    return f"{module['display_name']} ({_level_label(module)})"


def _change_note(others):
    """The sentence on the adventures the player can still change to, or ""."""
    return others and (" The player can still change the adventure. Only in your reply to the message where they ask for "
                       "or accept another one, set the field adventure, beside narration, to its name; what they chose "
                       "for the hero stays. The others: " + "; ".join(map(_adventure_label, others)) + ".")


def _other_adventures(module):
    """The adventures the player can change to in the hero talk: every other installed one."""
    return [m for m in scan_available_modules() if m["name"] != module["name"]]


def _wanted_adventure(proposal, module, others):
    """The adventure the guide's typed field changes to, or None. A name that cannot be taken is sent back."""
    wanted = proposal.pop("adventure", None)
    if not wanted:
        return None
    installed = [module, *others]
    title = lambda m: m.get("display_name", m["name"])  # noqa: E731
    label = lambda m: _adventure_label(dict(m, display_name=title(m)))  # noqa: E731

    def named(word):
        # Its name, its title, or exactly the label the note lists it with.
        return [m for m in installed if _menu_key(word) in (_menu_key(m["name"]), _menu_key(title(m))) or word == label(m)]

    found = named(wanted)
    if len(set(map(label, found))) == 1:  # alike in title and levels: only the name tells them apart
        found = [m for m in found if m["name"] == wanted] or found
    if len(found) == 1:
        return None if found[0] is module else found[0]
    if not found and isinstance(wanted, str) and _menu_key(wanted) in ("", "null", "none"):
        return None  # the JSON null, written as a word
    # Two with one title are told by their labels, and where those are the same too, by their names.
    raise ValueError("adventure can only be one of: " + ", ".join(
        next((word for word in (title(m), label(m)) if len(named(word)) == 1), m["name"])
        for m in (others if not found else found) or [module]))


def _change_adventure(conversation, scope, module):
    """Make this the adventure of the hero talk. Returns the record the talk goes on with; a restart finds it in the checkpoint."""
    _set_startup_progress(conversation, live_scope=scope, module=module["name"], location=None)
    return module


def present_module_options(conversation, modules, fact=""):
    """Show available modules to player using AI"""
    if not modules:
        _say("Error: No valid modules found!")
        return None
    
    # Build module list for AI
    module_list = []
    for i, module in enumerate(modules, 1):
        module_list.append(
            f"{i}. **{module['display_name']}** ({_level_label(module)})\n"
            f"   {module['description']}"
            + (f"\n   Estimated play time: {module['play_time']}" if module['play_time'] != 'Unknown' else "")
            + (f"\n   {_too_hard_for_a_new_hero(module)}" if _too_hard_for_a_new_hero(module) else "")
        )
    
    if _builder_option_shown():
        module_list.append(
            f"{len(modules) + 1}. **{MODULE_BUILDER_OPTION}**\n"
            "   Build your own adventure. Coming soon."
        )
    modules_text = "\n\n".join(module_list)
    
    builder_clause = ("; the last one, creating a new adventure with the module builder, is coming soon"
                      if _builder_option_shown() else "")
    # AI prompt for module selection
    ai_prompt = f"""Welcome the player to NeverEndingQuest in a few warm sentences of your own, then present the available modules. Leave out what is unknown. Tell each adventure by its name and levels, not by its number of areas.
You may draw on a few of these, never as a list:
- AI-powered storytelling that adapts to your choices
- Turn-based tactical combat with dice rolling
- Character progression from level 1 to 20
- Inventory management and magical items
- Multiple adventure modules with interconnected stories
- Save/load system to continue your adventures

Available Modules:
{modules_text}

Present EVERY listed option with its exact menu number{builder_clause}. Recommend an adventure
only from its actual known level metadata; unknown is not level 1. Never choose
for the player. Even a sole installed module needs the player's confirmation.

Ask the player which module they'd like to play, and explain that they can type its number (1, 2, etc.) or its name, or simply say which adventure they want."""
    
    _present_startup_menu(conversation, f"{fact}\n\n{ai_prompt}" if fact else ai_prompt, phase="startup_module_selection")
    
    return modules

def select_module(conversation):
    """Handle module selection with player input"""
    modules = scan_available_modules()
    
    if not modules:
        _say("Error: No modules available. Please add modules to the modules/ directory.")
        return None
    
    checkpoint, lost = _startup_progress(conversation), ""
    if checkpoint and checkpoint.get('module'):
        for module in modules:
            if module['name'] == checkpoint['module']:
                return module
        lost = "The adventure chosen before is no longer installed; the player's character choices are kept. Tell the player this."

    # Module replacement invalidates location readiness, not player approval.
    # Resume the existing commit/read-back path for an already approved build.
    selection_phase = 'approved' if (
        checkpoint and checkpoint.get('candidate') and checkpoint.get('phase') in
        {'approved', 'character_saved', 'ready'}
    ) else 'interview'
    
    # Present options to player
    presented_modules = present_module_options(conversation, modules, lost)
    if not presented_modules:
        return None
    
    # Get player choice
    while True:
        try:
            user_input = input("\nYour choice: ").strip()
            
            # Skip empty inputs
            if not user_input:
                continue
                
            conversation.append({"role": "user", "content": user_input})
            
            # Try to parse as number
            builder_number = len(modules) + 1 if _builder_option_shown() else None
            labels = [module['display_name'] for module in modules] + _builder_labels()
            try:
                choice_num = int(user_input)
                if choice_num == builder_number:
                    present_module_options(conversation, modules, _builder_fact())
                    continue
                if 1 <= choice_num <= len(modules):
                    selected = modules[choice_num - 1]
                    _set_startup_progress(conversation, module=selected['name'],
                                          phase=selection_phase, location=None)
                    return selected
            except ValueError:
                pass
            
            # The number, or the adventure's whole name (D-KW-6).
            answer = _menu_key(user_input)
            if builder_number is not None and answer == _menu_key(MODULE_BUILDER_OPTION):
                present_module_options(conversation, modules, _builder_fact())
                continue
            matches = [module for module in modules
                       if answer in {_menu_key(module['display_name']),
                                     _menu_key(module['name'])}]
            if len(matches) == 1:
                selected = matches[0]
                _set_startup_progress(conversation, module=selected['name'],
                                      phase=selection_phase, location=None)
                return selected
            
            # Any other line is read by T127 (D-STARTUP-MENU-1).
            details = [module['description'] for module in modules] + (['Build your own adventure. Coming soon.'] if builder_number is not None else [])
            read = _read_menu_sentence("adventure", labels, details, user_input)
            if builder_number is not None and read.get("choice") == builder_number:
                present_module_options(conversation, modules, _builder_fact())
                continue
            if read.get("choice"):
                selected = modules[read["choice"] - 1]
                _set_startup_progress(conversation, module=selected['name'],
                                      phase=selection_phase, location=None)
                return selected
            if read.get("question"):
                _say(f"Dungeon Master: {read['question']}")
                continue
            
            present_module_options(conversation, modules, UNREAD_FACT)
            
        except KeyboardInterrupt:
            raise

# ===== CHARACTER MANAGEMENT =====

def scan_existing_characters(module_name):
    """List player identities, with canonical root files taking precedence."""
    from updates.update_character_info import is_character_backup_file
    characters = []
    path_manager = ModulePathManager(module_name)
    identities = set()
    for char_dir in ("characters", os.path.join(path_manager.module_dir, "characters")):
        if not os.path.isdir(char_dir):
            continue
        for filename in sorted(os.listdir(char_dir)):
            # A code-written backup copy is not a character (#1263): listed, the
            # oldest copy sorts before the sheet and the commit refuses it.
            if not filename.endswith('.json') or filename.endswith('_BU.json') \
                    or is_character_backup_file(filename):
                continue
            char_path = os.path.join(char_dir, filename)
            try:
                char_data = safe_json_load(char_path)
                if char_data and char_data.get('character_role') == 'player':
                    identity = path_manager.format_filename(char_data.get('name') or filename[:-5])
                    if identity in identities:
                        continue
                    identities.add(identity)
                    characters.append({
                        'name': char_data.get('name', filename[:-5]),
                        'level': char_data.get('level', 1),
                        'race': char_data.get('race', 'Unknown'),
                        'class': char_data.get('class', 'Unknown'),
                        'filename': identity,
                        'path': char_path
                    })
            except Exception as e:
                print(f"Warning: Could not load character {filename}: {e}")
    
    return characters

def present_character_options(conversation, characters, module_name, fact=""):
    """Show existing characters and option to create new one"""
    if not characters:
        # #1368: no model call. This note is not a menu, so the menu prompt answered
        # "No startup menu was supplied."; the interview opener welcomes the player
        # into creation instead.
        return "create_new"
    
    # Build character list
    char_list = []
    for i, char in enumerate(characters, 1):
        char_list.append(
            f"{i}. **{char['name']}** - Level {char['level']} {char['race']} {char['class']}"
        )
    
    chars_text = "\n".join(char_list)
    
    ai_prompt = f"""The player has chosen a module and there are some existing player characters available. Present the options and let them choose to either:
1. Play as one of the existing characters
2. Create a brand new character

Existing Characters:
{chars_text}

{len(characters) + 1}. Create a new character

Give every option with its exact number. Be helpful and explain that they can type the character's number or name, or "new" (or {len(characters) + 1}) to create a fresh character, or simply say which they want."""
    
    _present_startup_menu(conversation, f"{fact}\n\n{ai_prompt}" if fact else ai_prompt)
    
    return characters

def select_or_create_character(conversation, module):
    """Choose existing character or create new one"""
    module_name = module['name']
    characters = scan_existing_characters(module_name)
    
    # Present options
    result = present_character_options(conversation, characters, module_name)
    
    if result == "create_new":
        # No existing characters, must create new
        return create_new_character(conversation, module)
    
    # Get player choice
    while True:
        try:
            user_input = input("\nYour choice: ").strip()
            
            # Skip empty inputs
            if not user_input:
                continue
                
            conversation.append({"role": "user", "content": user_input})
            
            # Check for new character creation
            if _menu_key(user_input) == 'new':
                return create_new_character(conversation, module)
            
            # The number, or the character's whole name (D-KW-6).
            selected_char = None
            answer = _menu_key(user_input)
            try:
                choice_num = int(user_input)
            except ValueError:
                choice_num = 0
            named = [char for char in characters if _menu_key(char['name']) == answer]
            if choice_num == len(characters) + 1:
                return create_new_character(conversation, module)
            if 1 <= choice_num <= len(characters):
                selected_char = characters[choice_num - 1]
            elif len(named) == 1:
                selected_char = named[0]
            else:
                # Any other line is read by T127 (D-STARTUP-MENU-1).
                labels = [char['name'] for char in characters] + ['Create a new character']
                details = [f"Level {char['level']} {char['race']} {char['class']}" for char in characters]
                details.append('Make a brand new character for this adventure')
                read = _read_menu_sentence("character", labels, details, user_input)
                if read.get("choice") == len(characters) + 1:
                    return create_new_character(conversation, module)
                if read.get("choice"):
                    selected_char = characters[read["choice"] - 1]
                elif read.get("question"):
                    _say(f"Dungeon Master: {read['question']}")
                    continue
            if selected_char is not None:
                chosen = _use_existing_startup_character(conversation, module, selected_char)
                if chosen:
                    return chosen
                present_character_options(conversation, characters, module_name,
                                          f"The character file of {selected_char['name']} is unavailable. Tell the player this.")
                continue

            present_character_options(conversation, characters, module_name, UNREAD_FACT)
            
        except KeyboardInterrupt:
            raise

# ===== CHARACTER CREATION =====

def create_new_character(conversation, module):
    """The shared interview owns validation and durable finalization."""
    while True:
        done = ai_character_interview(conversation, module)
        if not done or "change_to" not in done:
            return done["name"] if done else None
        # Changed in the talk: on as after a restart, with the same player line.
        module = done["change_to"]
        if reset_foreign_save(module["name"]):
            save_startup_conversation(conversation)


def _use_existing_startup_character(conversation, module, selected):
    from updates.save_game_manager import SaveGameManager
    from utils.encoding_utils import sanitize_dict
    from utils.transient_filesystem import read_bytes_preserving_errors

    try:
        # A file another program holds is waited for (B2); a missing, empty or
        # broken one is unavailable and the player chooses again (#338).
        # The bytes are read with the native Windows lock error kept: open()
        # reports a held file as plain access denied, which is not retried.
        raw = SaveGameManager._restore_io(
            read_bytes_preserving_errors, selected["path"],
            wait_label="Character selection",
        )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        character = sanitize_dict(json.loads(text))
    except (OSError, ValueError) as exc:
        warning(f"STARTUP: selected character unavailable: {selected['path']}: {exc}",
                category="startup")
        character = None
    if not isinstance(character, dict) or not character.get("name"):
        return None
    with _startup_operation() as scope:
        _set_startup_progress(conversation, live_scope=scope, phase="approved",
                              candidate=character, character_path=selected["path"])
        _commit_startup_build(conversation, module, character,
                              live_scope=scope, preserve_existing=True)
    return character["name"]

def build_character_creation_system_prompt(*, scoped=False):
    """Build and return the startup wizard character-creation system prompt."""
    return _build_character_creation_system_prompt(scoped=scoped)

def _paused_player_indexes(conversation):
    """Player inputs whose request to stop setup a published pause_setup already honored."""
    indexes = set()
    for message in conversation:
        if message.get("role") != "assistant":
            continue
        try:
            proposal = json.loads(message.get("content", ""))
        except (TypeError, json.JSONDecodeError, RecursionError):
            continue
        if isinstance(proposal, dict) and proposal.get("decision") == "pause_setup":
            confirmation = proposal.get("confirmation") or {}
            if not isinstance(confirmation, dict):
                continue
            index = confirmation.get("player_message_index")
            if not isinstance(index, (list, dict)):
                indexes.add(index)
    return indexes


def _latest_player_index(conversation):
    return next((i for i in range(len(conversation) - 1, -1, -1)
                 if conversation[i].get("role") == "user"), None)


def _waiting_line(conversation, begun):
    """The player's line of this interview that has no published answer yet, or "" (#2577)."""
    last = next((m for m in reversed(conversation[begun:]) if m.get("role") in ("user", "assistant")), {})
    return last["content"] if last.get("role") == "user" else ""


def _startup_interview_started(conversation):
    """Recognize the existing code-authored task record, never approval prose."""
    for message in conversation:
        if message.get("role") != "system":
            continue
        try:
            record = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("task_purpose") == "startup_character_interview":
            return True
    return False


def _startup_rules_reference_present(conversation):
    """True when a code-authored creation reference is already in the interview."""
    for message in conversation:
        if message.get("role") != "system":
            continue
        try:
            record = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("task_purpose") == STARTUP_RULES_REFERENCE_PURPOSE:
            return True
    return False


def _append_startup_rules_reference(conversation):
    """Supply the creation reference once per interview; a resume keeps the one it has."""
    if _startup_rules_reference_present(conversation):
        return
    reference = build_startup_rules_reference()
    if reference is None:
        warning("Startup rules reference unavailable; the interview continues without it",
                category="startup")
        return
    conversation.append({"role": "system", "content": json.dumps(reference, ensure_ascii=False)})


def _system_records(conversation, purpose):
    """The code-authored system records with this task_purpose, in history order."""
    records = []
    for message in conversation:
        if message.get("role") != "system":
            continue
        try:
            record = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("task_purpose") == purpose:
            records.append(record)
    return records


def _startup_review_mode():
    """The review shape (D-CREATE-COST-5): "engine" (default) or "whole" (#1278's review over the engine-built
    sheet). "sectioned", set before the rename, reads as "engine"; any other value too (no authority)."""
    from model_config import STARTUP_REVIEW_MODE
    return "whole" if STARTUP_REVIEW_MODE == "whole" else "engine"


def _creation_scope_current(conversation):
    """The interview's current engine scope item (the latest appended), or None."""
    scopes = _system_records(conversation, creation_scope.SCOPE_PURPOSE)
    return scopes[-1] if scopes else None


SCOPE_STATE_PURPOSE = "startup_scope_state"


def _scope_states(conversation, purpose=SCOPE_STATE_PURPOSE):
    """This interview's scope state records (or other per-startup records of purpose), in order: by purpose
    and the current checkpoint's startup_id (r3.1 section 3.6); a record of another startup never applies to this one."""
    states = _system_records(conversation, purpose)
    startup_id = (_startup_progress(conversation) or {}).get("startup_id")
    if startup_id is not None:
        # A record written before the history's first checkpoint has no id; that checkpoint minted the id of
        # the same startup, so the record is the first startup's and no later one's.
        first = _first_startup_id(conversation)
        states = [s for s in states if s.get("startup_id") == startup_id
                  or (s.get("startup_id") is None and startup_id == first)]
    return states


def _first_startup_id(conversation):
    for message in conversation:
        if message.get("role") != "system":
            continue
        try:
            record = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        if isinstance(record, dict) and "startup_checkpoint_version" in record:
            return record.get("startup_id")
    return None


ABILITY_ROLL_PURPOSE = "startup_ability_roll"
OPEN_CHOICES_PURPOSE = "startup_open_choices"


def _ability_roll(conversation):
    """This interview's engine ability roll (D-CREATE-COST-5, amendment 1f), or None: one per interview,
    kept with the history and never rolled again on resume."""
    rolls = _scope_states(conversation, ABILITY_ROLL_PURPOSE)
    return rolls[-1] if rolls else None


ENGINE_BUILD_PURPOSE = "startup_engine_build"
SHEET_PREVIEW_PURPOSE = "startup_sheet_preview"
CREATIVE_UNWRITTEN_PURPOSE = "startup_creative_unwritten"
SCORES_UNFOLDED_PURPOSE = "startup_scores_unfolded"
CARRIED_EQUIPPED_PURPOSE = "startup_equipped_carried"
CARRIED_ANSWERED = object()
_CARRIED_ANSWER_FLAGS = {
    "continue_interview": "carried_told",
    "finalize_character": "carried_told_final",
}


def _carried_equipped_item(ids, decision):
    from core.nql import item_catalog

    names = [item_catalog.entry(item_id)["name"] for item_id in ids]
    verb = "is" if len(names) == 1 else "are"
    prefix = (f"The equipped you sent named {', '.join(names)}, which {verb} carried, never worn or held: "
              "the engine left it out of equipped and keeps it carried, as the sheet shows. ")
    if decision == "continue_interview":
        instruction = ("Answer again with continue_interview, without it in equipped: if the player said the "
                       "character wears or holds it, tell them once that it is carried and comes to hand whenever "
                       "they cast, and ask nothing more about it.")
    else:
        instruction = ("Send the same finalize_character again, without it in equipped; its narration tells the "
                       "player it is carried and comes to hand whenever they cast.")
    return {"role": "system", "content": json.dumps({
        "task_purpose": CARRIED_EQUIPPED_PURPOSE, "items": names, "instruction": prefix + instruction,
    }, ensure_ascii=False)}


def _unfolded_item(found, startup_id):
    """The engine's answer when a sent assignment had the background increase added in and its base was kept (#2090;
    creation_blocks._unfold): typed values, and which choice holds the increase."""
    held = ("It is held as %s." % found["increase"]) if found["chosen"] else (
        "It is still open: the totals you sent match %s, but only the player chooses it; ask them." % found["increase"])
    return {"role": "system", "content": json.dumps({
        "task_purpose": SCORES_UNFOLDED_PURPOSE, "startup_id": startup_id,
        "assignment": found["assignment"], "increase": found["increase"], "choice_id": found["choice_id"],
        "increase_chosen": found["chosen"],
        "instruction": ("The assignment you sent had the background increase added in. The engine kept these base scores "
                        "as the assignment; the increase is its own choice, %s. %s Never add the increase into the "
                        "assignment." % (found["choice_id"], held)),
    }, ensure_ascii=False)}


def _unfolded_told(own, replies, since):
    """The last scores-unfolded record of the last published reply's turn, for the next turn's first request: those
    after the reply before it and before this request's own answer (which already carries any of its own)."""
    after = replies[-2] if len(replies) > 1 else -1
    return [r for i, r in own if after < i < since and r.get("task_purpose") == SCORES_UNFOLDED_PURPOSE][-1:]
HANDBACK_PURPOSE = "startup_turn_handback"


def _persist_system_record(conversation, record, live_scope):
    """Append a code-authored record to the saved history and save it now (the ability roll)."""
    conversation.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})
    save_startup_conversation(conversation, live_scope=live_scope)


def _startup_start(conversation, log=False):
    """Where this startup's items begin in the history."""
    progress = _startup_progress(conversation) or {}
    startup_id, start = progress.get("startup_id"), 0
    if startup_id is not None and startup_id != _first_startup_id(conversation):
        start = next((i for i, m in enumerate(conversation) if startup_id in _checkpoint_ids([m])), None)
        if start is None:
            # No checkpoint carries this startup's id: nothing up to the last checkpoint is known to be its own.
            start = max((i + 1 for i, m in enumerate(conversation) if _checkpoint_ids([m])), default=0)
            if log:
                file_only("STARTUP_NOTE task=T092 startup_without_checkpoint=1", category="startup")
    return start


def _held_blocks(conversation):
    """(the blocks this interview's published turns left, what reading them back dropped). Read in order from this
    startup's items only: a published reply's intent and starting_equipment are the whole merged blocks (an older
    reply restated them whole), its creative is what that turn added, and a handback's blocks replace all three.
    Nothing is read from prose; the result is checked again, since the data can have changed."""
    blocks = creation_blocks.empty()
    for message in conversation[_startup_start(conversation, log=True):]:
        role = message.get("role")
        if role not in ("assistant", "system"):
            continue
        try:
            item = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        except RecursionError:
            if role != "assistant":
                raise
            continue
        if not isinstance(item, dict):
            continue
        if role == "system":
            kept = item.get("blocks")
            if item.get("task_purpose") == HANDBACK_PURPOSE and isinstance(kept, dict):
                blocks = creation_blocks.empty()
                _fold_blocks(blocks, kept)
        elif isinstance(item.get("intent"), dict):
            if item["intent"].get("start_over") is True:
                blocks = creation_blocks.empty()  # the player started over: nothing before it stands
            _fold_blocks(blocks, item, drop_name=item.get("decision") == "finalize_character")
    roll = _ability_roll(conversation)
    return creation_blocks.settle(blocks, rolled=roll["rolled"] if roll else None)


def _checkpoint_ids(messages):
    """The startup ids of the checkpoint records among these messages."""
    found = []
    for message in messages:
        try:
            record = json.loads(message.get("content", "")) if message.get("role") == "system" else None
        except (TypeError, ValueError):
            continue
        if isinstance(record, dict) and "startup_checkpoint_version" in record:
            found.append(record.get("startup_id"))
    return found


def _fold_blocks(blocks, item, drop_name=False):
    """Fold one saved item's typed blocks in; a key an older save lacks leaves what is there. drop_name: the item is a
    finalize that was not committed (its name was taken), so its name is not settled."""
    intent = item.get("intent") if isinstance(item.get("intent"), dict) else {}
    for key, kind in (("class_key", str), ("species_key", str), ("background_key", str), ("considering", dict)):
        if key in intent and (intent[key] is None or isinstance(intent[key], kind)):
            blocks["intent"][key] = copy.deepcopy(intent[key]) if intent[key] or kind is str else blocks["intent"][key]
    if isinstance(intent.get("choices"), dict):
        blocks["intent"]["choices"] = {cid: list(picks) for cid, picks in intent["choices"].items()
                                       if isinstance(picks, list) and picks}
    if "ability_scores" in intent and (intent["ability_scores"] is None or isinstance(intent["ability_scores"], dict)):
        scores = intent["ability_scores"]
        blocks["intent"]["ability_scores"] = ({"method": scores["method"], "assignment": copy.deepcopy(scores.get("assignment"))}
                                              if scores and scores.get("method") else None)
    gear = item.get("starting_equipment")
    if isinstance(gear, dict):
        for key in ("background_package", "class_package"):
            if key in gear and (gear[key] is None or isinstance(gear[key], str)):
                blocks["starting_equipment"][key] = gear[key]
        if isinstance(gear.get("slot_picks"), list):
            blocks["starting_equipment"]["slot_picks"] = [copy.deepcopy(p) for p in gear["slot_picks"] if isinstance(p, dict)]
        if "equipped" in gear and (gear["equipped"] is None or isinstance(gear["equipped"], list)):
            # A published null cancels obsolete ids. A missing key in an older partial record changes nothing.
            blocks["starting_equipment"]["equipped"] = copy.deepcopy(gear["equipped"])
    creative = item.get("creative")
    if isinstance(creative, dict):
        creation_blocks.fold_creative(blocks["creative"], creative)
        if drop_name:
            blocks["creative"].pop("name", None)


def _build_summary(blocks, rolled, creative):
    """The engine-rendered summary of these blocks (D2), or None while a choice is open or the ability scores are
    not set. Only filled blocks are shown; creative is the details to show."""
    blocks = creation_blocks.checked(blocks)
    intent = blocks["intent"]
    if creation_scope.open_choice_ids(intent):
        return None
    try:
        sheet, built = creation_build.build_level_one_sheet(intent, None, rolled=rolled, preview=True)
    except creation_build.BuildRefusal:
        return None   # the ability scores are not set yet: nothing to preview
    hp = built["hit_points"] = expected_starting_hit_points(sheet, intent)[0]
    built["picked_ability"] = creation_build.picked_ability(sheet, intent)
    from core.nql.stats import movement

    gear, preview = creation_blocks.gear_preview(blocks, sheet)
    # The preview has no stored HP yet. Read movement for the living character
    # whose starting HP the card already shows.
    speed = movement(dict(preview, hitPoints=hp, maxHitPoints=hp)).speed
    return creation_build.render_sheet_summary(dict(sheet, speed=speed), built, creative=creative, gear=gear), built, sheet


def _last_summary(conversation):
    """The summary this interview last gave the guide, or None."""
    previews = _scope_states(conversation, SHEET_PREVIEW_PURPOSE)
    return previews[-1].get("summary") if previews else None


def _engine_part(summary):
    """A summary without its details, which the guide writes: the part a build is compared by."""
    return (summary or "").split("\n\nDetails:\n")[0]


def _summary_shown(last, blocks, rolled):
    """True when the engine gave the guide this build: last, the last summary given, equals the one rendered now, the
    details aside. None when there is no summary yet."""
    rendered = _build_summary(blocks, rolled, blocks["creative"])
    return None if rendered is None else _engine_part(rendered[0]) == _engine_part(last)


def _handback_preview(correction_context, turn):
    """The engine's sheet preview a handed-back turn made, when the build is still the one it shows (a preview is made only
    for a complete build); else None (#2090 E1). Without it the preview leaves with the turn, and each new approval is
    refused again."""
    previews = _scope_states(correction_context, SHEET_PREVIEW_PURPOSE)
    if not previews:
        return None
    roll = _ability_roll(correction_context)
    if not _summary_shown(previews[-1].get("summary"), turn["standing"], roll["rolled"] if roll else None):
        return None
    return copy.deepcopy(previews[-1])


def _handback_tail(notice, turn, preview):
    """The handback request's note: today's, or with the engine's sheet to tell when the turn made one (#2090 E1)."""
    tail = {"facts": notice, "blocks": creation_blocks.state(turn["standing"]),
            "instruction": ("For this reply only, answer in plain words, no JSON, as the player will read it. Nothing "
                            "from it is recorded. Tell the player what is kept and what is still needed, and ask what to "
                            "adjust.")}
    if preview is not None:
        tail["sheet"] = _engine_part(preview.get("summary"))
        tail["instruction"] = ("For this reply only, answer in plain words, no JSON, as the player will read it. Nothing "
                               "from it is recorded and nothing is finalized. The engine built this character: tell the "
                               "player the whole build from the sheet, in your own words with its names and numbers, and "
                               "ask them to approve it or say what to change.")
    return tail


def _local_sheet(conversation, blocks, sent_by):
    """#2090 (owner ruling 2, 2026-11-27): the engine's own sheet, shown to the player after the guide's words so that an
    approval is of the build that is saved. Only for words a Local/Custom provider wrote (sent_by), once nothing is
    needed and the last summary the guide was given is this build's: the "sheet" of its note, the engine's summary
    without the details the guide writes. Else None."""
    if not isinstance(sent_by, dict) or sent_by.get("provider") != "lmstudio" or creation_blocks.needed(blocks):
        return None
    roll = _ability_roll(conversation)
    last = _last_summary(conversation)
    if not last or not _summary_shown(last, blocks, roll["rolled"] if roll else None):
        return None
    return _engine_part(last)


def _show_local_sheet(conversation, blocks, sent_by):
    """Show _local_sheet as its own card after the guide's words; nothing when there is none. A failure shows nothing
    and is logged with its class only (NEQ-OPS-05)."""
    try:
        sheet = _local_sheet(conversation, blocks, sent_by)
    except Exception as fault:
        file_only(f"STARTUP_NOTE local sheet failed: {type(fault).__name__}", category="startup")
        return
    if sheet:
        _say("\n" + sheet)


def _keep_told_preview(conversation, words, preview):
    """After the handback's words were shown, the preview they told is kept in the saved history, so the player's next
    message answers a build they heard (#2090 E1). Nothing when nothing was said or there was no preview."""
    if words and preview is not None:
        conversation.append({"role": "system", "content": json.dumps(preview, ensure_ascii=False)})


def _sheet_preview(conversations, blocks, rolled, heard=None):
    """Once nothing is needed, the engine builds the sheet and gives the guide its summary as a typed
    startup_sheet_preview item, in each list (the first is read for the last one). True when it was new.
    heard: the last sheet the player heard (the published history's, turn["summary"]). Only against it is a change
    told: a sheet given to the guide earlier in this turn never reached the player."""
    last = _last_summary(conversations[0])
    shown = _summary_shown(last, blocks, rolled)
    if shown is not False or creation_blocks.needed(blocks):
        return False
    summary, built, _ = _build_summary(blocks, rolled, blocks["creative"])
    record = {"task_purpose": SHEET_PREVIEW_PURPOSE,
              "startup_id": (_startup_progress(conversations[0]) or {}).get("startup_id"),
              "summary": summary, "untyped": built["untyped"],
              "instruction": ("The engine built this character. Answer again with continue_interview: tell the player "
                              "the whole build in your own words with these names and numbers, and ask for approval.")}
    if heard:
        # Creation speed 4: after a sheet the player heard, the engine's lines that differ: only the change is told.
        before, now = _summary_lines(heard), _summary_lines(summary)
        record["changed"] = [line for line in now if line not in before]
        record["no_longer"] = [line for line in before if line not in now]
        record["instruction"] = ("The engine rebuilt this character after a change. Answer again with continue_interview: "
                                 "tell the player only what changed, the lines under changed and what no_longer holds, in "
                                 "your own words with these names and numbers, not the whole sheet again, and ask for "
                                 "approval.")
    for conversation in conversations:
        conversation.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})
    return True


def _asked_again(context, replies, needed):
    """Creation speed 7: each still-needed id the guide's latest published replies asked, in a row, with how many
    (2 or more), read from their typed choice_turn.asks only: the player has answered it that many times without it
    being settled. {} when none."""
    runs = {}
    for depth, index in enumerate(reversed(replies)):
        try:
            reply = json.loads(context[index].get("content", ""))
        except (TypeError, ValueError, RecursionError):
            break
        asks = set((reply.get("choice_turn") or {}).get("asks") or []) if isinstance(reply, dict) else set()
        if depth == 0:
            runs = {cid: 1 for cid in asks if cid in needed}
            continue
        held = {cid for cid in runs if cid in asks and runs[cid] == depth}
        if not held:
            break
        for cid in held:
            runs[cid] += 1
    return {cid: n for cid, n in runs.items() if n >= 2}


def _summary_lines(summary):
    """The engine summary's non-empty lines, as the engine rendered them (never the guide's or the player's words)."""
    return [line.strip() for line in (summary or "").split("\n") if line.strip()]


def _append_scope(conversations, scope, intent):
    """Append a scope item and its state record to each list (the first is read for the current state)."""
    # The state record is its own typed item, never a checkpoint field: code before COST-4 skips it (r3.1,
    # CR-9). It keeps its COST-4 shape; sticky stays empty and an old one is ignored (COST-5 section 5).
    record = {"task_purpose": SCOPE_STATE_PURPOSE,
              "startup_id": (_startup_progress(conversations[0]) or {}).get("startup_id"),
              "scope_id": scope["scope_id"], "intent": intent, "sticky": {}}
    for conversation in conversations:
        conversation.append({"role": "system", "content": json.dumps(scope, ensure_ascii=False)})
        conversation.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})


# The author never swaps in another pick by itself (#2095, #2097).
ASK_FOR_ANOTHER = ("For already_held, ask the player for a different one. For skill_not_held, the pick is early, not"
                   " wrong: leave it out, never list it under refused, ask for the skill if it is still open, and "
                   "send the pick with that choice's other picks once the build holds the skill; ask for a different"
                   " one only if the player's skills are chosen without it. In both, choose only when the player "
                   "asked you to choose.")


class StartupReplyCut(ValueError):
    """A reply whose typed finish reason is "length": cut at the provider's limit, never shown or kept (#2090)."""


class StartupNoUsableReply(ValueError):
    """A reply with no usable text; its words are our own (#2280)."""

    typed_summary = "Provider returned no usable startup response"

    def __init__(self):
        super().__init__(self.typed_summary)


class StartupScopeRefusal(ValueError):
    """A scoped response's picks the engine refuses (typed; no reviewer call)."""

    def __init__(self, problems, open_ids=None):
        self.problems = problems
        self.open_ids = open_ids or []
        super().__init__("choices outside the current scope" if problems
                         else "finalize with open choice ids")

    def record(self):
        return {"task_purpose": "startup_choice_refusal", "problems": self.problems,
                "open_choice_ids": self.open_ids,
                "instruction": ("Correct these picks from the current scope; the rest of the reply's blocks, and the options "
                                "under kept, are kept. A "
                                "finalize needs every issued choice id filled with its count. Refuse only an option "
                                "the scope does not offer. To ask again about a choice that is held, first send its "
                                "id with []; a pick the player did not make is cleared that way, never kept by leaving "
                                "out the question. " + ASK_FOR_ANOTHER + " "
                                "For asked_and_sent, the picks you sent for a choice you also asked are not kept: if the player "
                                "named them in their message, send them again and take that id out of asks; if not, keep the "
                                "question and send them only when the player takes them, never telling them as chosen. A question"
                                " about an item inside a package, or about another choice, does not put the package's id in asks."
                                " For asked_not_open, the choice is already full: if the player named its picks, drop the "
                                "question; if not, send its id with [] and ask the player, never telling those picks as chosen.")}


OFFER_BUILD = "build_for_you"
PRESENTATION_INSTRUCTIONS = {
    "build_offer_missing": ("build_offer_missing: this is your first answer; in your own words, beside your question, "
                            "offer to build the whole hero from the player's idea for them to approve and change, and "
                            "set choice_turn.offers to [\"build_for_you\"]."),
}


class StartupPresentationRefusal(StartupScopeRefusal):
    """A reply whose typed presentation claims leave out what this turn must show (creation speed): refused at most
    once per kind per player message; a second miss is published and logged (_presentation_problems)."""

    def record(self):
        return {"task_purpose": "startup_presentation_refusal", "problems": self.problems,
                "instruction": ("Your words were not shown to the player. Answer again with them and what each problem "
                                "names; the reply's blocks are kept. " + " ".join(
                                    PRESENTATION_INSTRUCTIONS[p["problem"]] for p in self.problems
                                    if p.get("problem") in PRESENTATION_INSTRUCTIONS))}


def _open_choices_listed(standing):
    """The note's open choices, a Weapon Mastery free pick with the weapons it takes listed as its options for every
    provider (creation speed 2; was Local/Custom only, core/ai/api_client._with_local_choices), and the two that no
    choice id stands for: how to get the ability scores, and the background's gear."""
    intent = creation_blocks.checked(standing)["intent"]
    opens = creation_scope.open_choices(intent)
    listed = creation_scope.listed_free_picks(opens, {"class_key": intent.get("class_key")})
    return (opens if listed is None else listed) + creation_blocks.open_without_id(standing)


def _presentation_problems(correction_context, choice_turn, turn, standing):
    """Ask once for a missing opening build offer, using only the typed claims."""
    problems = []
    opening = _latest_player_index(correction_context) is None and not any(
        standing["intent"].get(k) for k in ("class_key", "species_key", "background_key"))
    if opening and OFFER_BUILD not in (choice_turn.get("offers") or []):
        problems.append({"problem": "build_offer_missing", "choice_id": OFFER_BUILD})
    done = turn.setdefault("presentation_refused", set())
    passed = [p["problem"] for p in problems if p["problem"] in done]
    if passed:
        try:
            file_only("STARTUP_PRESENTATION_PASSED task=T092 kinds=%s" % json.dumps(sorted(set(passed))),
                      category="startup")
        except Exception:
            pass
    fresh = [p for p in problems if p["problem"] not in done]
    done.update(p["problem"] for p in fresh)
    return fresh


def _opened_unasked(held, intent, choice_turn):
    """The choices that a pick of this turn opened (the Skilled feat's three skills, a lineage's spellcasting ability, an
    order's cantrip) and that a reply which asks the player nothing leaves open: the player would get neither the sheet
    nor a question. The guide is asked again for the same answer, as for any scope it changes, once more in the turn
    than for the class, the species and the background."""
    if choice_turn.get("asks"):
        return []
    known = set(creation_scope.issued_points(creation_blocks.checked(held)["intent"])) | set(
        creation_scope.issued_points(dict(intent, choices={})))
    return [cid for cid in creation_scope.open_choice_ids(intent) if cid not in known]


def _log_rejection(count, stage, exc, intent=None):
    """One log-file line per rejected T092 reply, with typed reasons only (#2090). Never the console (#1241:
    the player's narration stream in web mode), and never reply text: an id is logged only when the engine
    knows it, and an exception without a fixed code gives its class alone."""
    try:
        kind, detail = type(exc).__name__, []
        if isinstance(exc, StartupScopeRefusal):
            known = set(creation_scope.issued_points(intent or {})) | creation_scope.ASK_IDS | {
                "ability_scores.assignment", "starting_equipment.equipped",
                "starting_equipment.slot_picks", "starting_equipment.class_package"}
            known.add(OFFER_BUILD)
            kind = "presentation" if isinstance(exc, StartupPresentationRefusal) else "scope"
            detail = [[p["problem"], p.get("choice_id") if p.get("choice_id") in known else "other"]
                      for p in exc.problems]
            detail.append(["open", len(exc.open_ids)])
        elif isinstance(exc, StartupContractError):
            kind, detail = exc.kind, exc.detail
        shown = detail[:20] + ([["more", len(detail) - 20]] if len(detail) > 20 else [])
        file_only(f"STARTUP_REJECT task=T092 n={count} stage={stage} kind={kind} detail={json.dumps(shown)}",
                  category="startup")
    except Exception as fault:  # logging never changes the turn, and its own failure is reported (NEQ-OPS-05)
        try:
            file_only(f"STARTUP_REJECT line failed: {type(fault).__name__}", category="startup")
        except Exception:
            pass


class StartupSummaryRefusal(StartupContractError):
    """A finalize of a build the guide had not been given before the player's message (D-CREATE-FLEX-3, question 6).
    changed: the player had heard an earlier sheet of this build, so only the change is told (creation speed 7)."""

    def __init__(self, changed=False):
        if changed:
            super().__init__("The build changed after the player approved what they heard, so it was not finalized. Use "
                             "continue_interview now, sending the build as it now stands, and tell only what changed: a "
                             "detail you changed, and the lines under sheet_changes when the engine gives them; not the "
                             "whole sheet. The player then approves it", "summary_not_shown")
        else:
            super().__init__("The player has not heard this build, or a recorded detail changed. Use continue_interview "
                             "now: tell it, and the player then approves it", "summary_not_shown")


def _earlier_choice_ids(conversation):
    """Every choice id an earlier scope of this interview issued."""
    found = set()
    for state in _scope_states(conversation):
        found.update(creation_scope.issued_points(state.get("intent")))
    return found


def _log_notes(proposal, merged, held, settled=None):
    """One log-file line for what a reply carried that is not a rejection: counts and the engine's own ids only."""
    try:
        known = set(creation_scope.issued_points(merged.standing["intent"]))
        asks = len([c for c in (proposal.get("choice_turn") or {}).get("asks") or [] if c not in known])
        absent = [k for k in ("intent", "starting_equipment", "creative", "choice_turn") if k not in proposal]
        unwritten = [f if f in creation_scope.ASK_IDS else "other" for f in merged.unwritten]
        before = creation_scope.repeated_for_room(held["intent"])
        room = len([r for r in creation_scope.repeated_for_room(merged.standing["intent"]) if r not in before])
        claims = len([c for c in (proposal.get("choice_turn") or {}).get("refused") or []
                      if c["choice_id"] in creation_scope.MENU_IDS])
        notes = settled.notes[:20] if settled is not None else []
        if asks or unwritten or merged.aside or absent or room or claims or notes:
            file_only("STARTUP_NOTE task=T092 asks_without_id=%d unwritten=%s aside=%s absent=%s repeated_for_room=%d "
                      "menu_claims=%d settled=%s"
                      % (asks, json.dumps(unwritten), json.dumps(merged.aside), json.dumps(absent), room, claims,
                         json.dumps(notes)), category="startup")
    except Exception as fault:  # logging never changes the turn, and its own failure is reported (NEQ-OPS-05)
        try:
            file_only(f"STARTUP_NOTE line failed: {type(fault).__name__}", category="startup")
        except Exception:
            pass


def _scoped_turn(correction_context, turn_items, proposal, turn, rescoped, persist=None, settled=None):
    """Merge a parsed scoped response into the turn's blocks and check it against the engine scope
    (D-CREATE-COST-4 section 1, section 3; D-CREATE-FLEX-3). turn holds this turn's held and standing blocks.

    The valid blocks stand whatever else the response got wrong. A class, species or background that arrived or
    changed opens its scope; returns True when T092 must be asked again for the same answer (at most once per
    response chain; a rejection starts a new chain; and once per turn for _opened_unasked). CARRIED_ANSWERED requests a re-ask without spending the
    scope re-ask. A pick sent with its new parent is checked against the new
    scope: a valid one is kept, an invalid one is left out without a refusal on that first ask. Otherwise a refused block, a contradicted claim, or a finalize with open choice ids raises
    StartupScopeRefusal. correction_context is the turn's request base, turn_items its pending items: the saved
    history gets them only when the turn publishes (r3.1, T4). The ability roll is the exception: persist
    saves it the moment it is made, so no handback or restart rolls again (amendment 1f, N7)."""
    roll = _ability_roll(correction_context)
    if (proposal.get("intent") or {}).get("start_over") is True:
        # The player starts over: nothing held comes back in this turn, and nothing old is told as dropped.
        turn.update(held=creation_blocks.empty(), lost={}, unread={}, start_over=True, wear_choice=None)
    merged = creation_blocks.merge(turn["held"], turn["standing"], proposal, rolled=roll["rolled"] if roll else None,
                                   wear_choice=turn.get("wear_choice"),
                                   previous=lambda: _earlier_choice_ids(correction_context),
                                   alignments=creation_alignments(),
                                   held_preview_matches=lambda: bool(turn.get("summary")) and _summary_shown(
                                       turn["summary"], turn["held"], roll["rolled"] if roll else None))
    gear = proposal.get("starting_equipment") or {}
    if "equipped" in gear:
        # Capture this turn's own decision separately from later scope filtering.
        turn["wear_choice"] = (copy.deepcopy(merged.standing["starting_equipment"]["equipped"])
                               if gear["equipped"] is not None else None)
    carried_flag = _CARRIED_ANSWER_FLAGS.get(proposal.get("decision"))
    carried_answer = bool(merged.carried_left and carried_flag and not turn[carried_flag])
    if carried_answer:
        turn["carried_answer"] = (proposal["decision"], merged.carried_left)
        # Also consume the attempt if the send gate has to drop it.
        turn[carried_flag] = True
    _log_notes(proposal, merged, turn["held"], settled)
    if merged.unwritten and proposal.get("decision") == "continue_interview":
        # #2090: a finalize or pause is refused for these (_check_finalize_details); an interview turn tells the author.
        item = _unwritten_item(merged.unwritten, (_startup_progress(correction_context) or {}).get("startup_id"))
        for conversation in (correction_context, turn_items):
            conversation.append(copy.deepcopy(item))
    if merged.unfolded is not None:
        # #2090: told in this turn's answer and, once published, in the next turn's first request (_author_request).
        item = _unfolded_item(merged.unfolded, (_startup_progress(correction_context) or {}).get("startup_id"))
        for conversation in (correction_context, turn_items):
            conversation.append(copy.deepcopy(item))
    if settled is not None:
        turn["not_read"].update(settled.unread)  # each is told to the author below
    problems_sent = (list(settled.refused) if settled is not None else []) + merged.problems
    turn["standing"] = merged.standing
    turn["lost"].update(merged.dropped)
    turn["leftovers"] = merged.leftovers
    intent = creation_blocks.checked(merged.standing)["intent"]
    shown = dict(_turn_drops(turn), **merged.leftovers)
    if shown and shown != turn.get("shown"):
        turn["shown"] = shown
        correction_context.append(_dropped_item(shown))
    ask_again = False
    if (intent.get("ability_scores") or {}).get("method") == "random" and roll is None:
        # The engine rolls once, the first time the player's method is random; the author assigns the
        # rolled numbers and never invents its own (amendment 1f).
        record = dict({"task_purpose": ABILITY_ROLL_PURPOSE,
                       "startup_id": (_startup_progress(correction_context) or {}).get("startup_id")},
                      **creation_build.roll_ability_scores(),
                      instruction=("The engine rolled these six ability scores (four d6, highest three). Show them "
                                   "and assign them as the player wishes; they are never rolled again or replaced."))
        correction_context.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})
        if persist is not None:
            persist(record)
        ask_again = True
    scope = creation_scope.creation_scope(intent)
    current = _creation_scope_current(correction_context)
    if scope is not None and (current is None or current.get("scope_id") != scope["scope_id"]):
        _append_scope([correction_context, turn_items], scope, intent)
        ask_again = True
    if ask_again and not rescoped and any(p.get("problem") == "asked_and_sent" for p in merged.problems):
        # #2090: a choice asked and filled in one answer is told now; the new scope is already in the request.
        raise StartupScopeRefusal(problems_sent, [])
    if ask_again and not rescoped:
        # E11: with the read-back's refusals, the picks this reply sent that the new scope left out whole (an id it
        # does not issue, an option it does not offer); before, those were dropped and never told.
        left_out = (list(settled.refused) if settled is not None else []) + [
            p for p in merged.problems if not p.get("kept")]
        if left_out:  # no rejection, but the author learns what was left out and why
            correction_context.append({"role": "system", "content": json.dumps({
                "task_purpose": "startup_blocks_refused", "problems": left_out,
                "instruction": ("These blocks of your reply were left out, for the problem named; the rest is held. "
                                "Correct them in the same answer, or leave them out and ask the player.")},
                ensure_ascii=False)})
        partly = [p for p in merged.problems if p.get("kept")]
        if partly:  # no rejection, but the author learns which option it placed under the wrong id
            correction_context.append({"role": "system", "content": json.dumps({
                "task_purpose": "startup_choices_partly_kept", "problems": partly,
                "instruction": ("The options under kept are held; those under options were left out, for the problem named. "
                                "A choice the new scope opened may be where they belong. " + ASK_FOR_ANOTHER)},
                ensure_ascii=False)})
        return True
    open_ids = creation_scope.open_choice_ids(intent)
    if problems_sent:
        raise StartupScopeRefusal(problems_sent, [])
    # #1325: the narration's typed claims against the blocks the response leaves; a correct turn costs no call.
    problems = creation_scope.turn_problems(intent, proposal.get("choice_turn") or {})
    if problems:
        raise StartupScopeRefusal(problems, open_ids)
    if proposal["decision"] == "continue_interview":
        shown = _presentation_problems(correction_context, proposal.get("choice_turn") or {}, turn, merged.standing)
        if shown:
            raise StartupPresentationRefusal(shown, open_ids)
        if not turn.get("opened_asked") and _opened_unasked(turn["held"], intent, proposal.get("choice_turn") or {}):
            turn["opened_asked"] = True
            return True
    rolled = roll["rolled"] if roll else None
    told = None if creation_blocks.needed(merged.standing) else _summary_shown(turn["summary"], merged.standing, rolled)
    was, now = turn["held"]["creative"], merged.standing["creative"]
    if told and any(was.get(k) and was[k] != now.get(k) for k, _ in creation_build.DETAIL_LABELS):
        told = False  # a detail recorded before this player message changed
    if proposal["decision"] == "pause_setup":
        _check_finalize_details(proposal, merged)  # the player leaves: a detail that was not written is not passed over
    if proposal["decision"] == "finalize_character":
        if open_ids:
            raise StartupScopeRefusal([], open_ids)
        _check_finalize_details(proposal, merged)
        _write_blocks(proposal, turn, whole=True)
        check_finalize(proposal)
        if told is False:
            heard = turn["summary"] is not None  # a sheet the player heard, from the published history only
            _sheet_preview([correction_context, turn_items], merged.standing, rolled, heard=turn["summary"])
            raise StartupSummaryRefusal(changed=heard)
        return CARRIED_ANSWERED if carried_answer else False
    if proposal["confirmation"]["whole_build_approved"]:
        # A finalize that was meant must not be published as a claim. Before the guide had the build, the turn is
        # published instead and the guide tells it.
        if told:
            raise StartupContractError("An interview response cannot approve the build", "approve_interview")
        proposal["confirmation"]["whole_build_approved"] = False
    if proposal["decision"] == "continue_interview" and _sheet_preview(
            [correction_context, turn_items], merged.standing, rolled, heard=turn["summary"]):
        return True
    if carried_answer:
        return CARRIED_ANSWERED
    _write_interview_blocks(proposal, turn, correction_context, turn_items)
    return False


def _write_interview_blocks(proposal, turn, correction_context, turn_items):
    _write_blocks(proposal, turn)
    intent = creation_blocks.checked(turn["standing"])["intent"]
    open_ids = creation_scope.open_choice_ids(intent)
    reported = _scope_states(correction_context, OPEN_CHOICES_PURPOSE)
    if not reported or reported[-1].get("open_choice_ids") != open_ids:
        # Amendment 2: the engine reports what is still open, as typed ids (their options are in the scope).
        # The author asks the player for each, or picks itself only when the player delegates; never filled
        # silently, and never read from the player's words by code.
        record = {"task_purpose": OPEN_CHOICES_PURPOSE,
                  "startup_id": (_startup_progress(correction_context) or {}).get("startup_id"),
                  "open_choice_ids": open_ids,
                  "open_choices": creation_scope.open_choices(intent),
                  "instruction": ("Each open choice id is answered in intent from its options listed here: ask the player, "
                                  "or choose yourself only when the player asks you to choose. Finalize only when "
                                  "none are open.")}
        for conversation in (correction_context, turn_items):
            conversation.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})


def _new_turn(conversation):
    """The blocks one player turn works on: held (what is published), standing (with this turn's replies), what was
    dropped (on reading the history back, and by this turn's replies) and the places corrected as not read."""
    held, unread = _held_blocks(conversation)
    return {"held": held, "standing": copy.deepcopy(held), "unread": unread, "lost": {}, "leftovers": {},
            "not_read": set(), "summary": _last_summary(conversation),
            "carried_told": False, "carried_told_final": False, "gear_grant_failed": False,
            "presentation_refused": set()}


def _turn_drops(turn):
    return dict(turn["unread"], **creation_blocks.still_lost(turn["lost"], turn["held"], turn["standing"]))


def _dropped_item(dropped):
    return {"role": "system", "content": json.dumps({
        "task_purpose": "startup_choices_dropped", "dropped": dropped,
        "instruction": ("The game removed these recorded picks because they no longer belong to this build. Ask again for "
                        "any the build still needs."),
    }, ensure_ascii=False)}


def _check_finalize_details(proposal, merged):
    """A detail this finalize or pause sent that could not be written is a correction, never a silent omission."""
    if "name" in merged.unwritten:
        from updates.update_character_info import name_refusal
        name = proposal["creative"]["name"]
        raise ValueError(f"The character name cannot be used: {name_refusal(name) if isinstance(name, str) else 'not text'}. "
                         "Choose another name.")
    if merged.unwritten:
        raise StartupContractError("creative fields that cannot be written: %s%s" % (
            ", ".join(merged.unwritten), _creative_allowed_text(merged.unwritten)), "creative_field")


def _creative_allowed_text(fields):
    """For an enum creative field among those not written, the values it takes, from the character schema (#2090);
    empty otherwise."""
    allowed = creation_alignments() if "alignment" in fields else []
    return (". alignment takes exactly one of: %s" % ", ".join(allowed)) if allowed else ""


def _unwritten_item(fields, startup_id):
    """The engine's answer when an interview reply's creative fields were not written (#2090): before, only logged."""
    return {"role": "system", "content": json.dumps({
        "task_purpose": CREATIVE_UNWRITTEN_PURPOSE, "startup_id": startup_id, "fields": list(fields),
        "instruction": ("These creative fields of your reply were not written, so they are not kept: %s%s. Send each "
                        "again in its form, or ask the player." % (", ".join(fields), _creative_allowed_text(fields))),
    }, ensure_ascii=False)}


def _unwritten_told(own, replies, since):
    """The last creative-unwritten record of the last published reply's turn, for the next turn's first request (the
    same turn's retries carry it as any engine answer)."""
    after = replies[-2] if len(replies) > 1 else -1
    return [r for i, r in own if after < i < since and r.get("task_purpose") == CREATIVE_UNWRITTEN_PURPOSE][-1:]


def _write_blocks(proposal, turn, whole=False):
    """Put the merged blocks into the proposal: what is published and saved. whole: a finalize, which carries only
    filled gear and every detail; an interview turn carries all the blocks and only the details it added."""
    standing = creation_blocks.checked(turn["standing"]) if whole else turn["standing"]
    proposal["intent"] = copy.deepcopy(standing["intent"])
    if turn.get("start_over"):
        proposal["intent"]["start_over"] = True  # read back as the point the build began again
    proposal["starting_equipment"] = copy.deepcopy(standing["starting_equipment"])
    creative = standing["creative"] if whole else {
        k: v for k, v in standing["creative"].items() if v != turn["held"]["creative"].get(k)}
    proposal["creative"] = copy.deepcopy(creative) or (None if not whole else {})
    proposal.setdefault("choice_turn", {"asks": [], "refused": []})
    if whole:
        # Every package is known now, so what still waits belongs to none of them.
        waited = creation_blocks.waiting(turn["standing"])
        if waited:
            turn["leftovers"] = dict(turn["leftovers"], **{"starting_equipment.waiting": waited})


def _items_to_save(conversation, turn_items, turn):
    """This turn's pending items for the saved history: of its scopes only the last, and none when the history
    already ends with that one; what the turn dropped; and the rest as they are."""
    last, others = None, []
    for item in turn_items:
        record = json.loads(item["content"])
        if record.get("task_purpose") == creation_scope.SCOPE_PURPOSE:
            last = [item]
        elif record.get("task_purpose") == SCOPE_STATE_PURPOSE and last is not None:
            last.append(item)
        else:
            others.append(item)
    out = []
    current = _creation_scope_current(conversation)
    if last and (current is None or current.get("scope_id") != json.loads(last[0]["content"])["scope_id"]):
        out += last
    dropped = dict(_turn_drops(turn), **turn["leftovers"])
    if dropped:
        out.append(_dropped_item(dropped))
    reports = [i for i in others if json.loads(i["content"]).get("task_purpose") == OPEN_CHOICES_PURPOSE]
    return out + [i for i in others if i not in reports] + reports[-1:]


def _handback_items(conversation, turn):
    """What a handed-back turn keeps beside its record: the scope of the blocks left standing, once."""
    items = []
    intent = creation_blocks.checked(turn["standing"])["intent"]
    scope, current = creation_scope.creation_scope(intent), _creation_scope_current(conversation)
    if scope is not None and (current is None or current.get("scope_id") != scope["scope_id"]):
        _append_scope([items], scope, intent)
        record = json.loads(items[1]["content"])
        record["startup_id"] = (_startup_progress(conversation) or {}).get("startup_id")
        items[1]["content"] = json.dumps(record, ensure_ascii=False)
    dropped = _turn_drops(turn)
    return items + ([_dropped_item(dropped)] if dropped else [])


CONTRACT_PURPOSE = "startup_author_contract"


def _append_contract(conversation, content):
    """Append the author contract, with a typed record after it that marks it as one, unless it is already the
    history's latest (so the latest is always the current one, after a downgrade too)."""
    marked = _contract_positions(conversation)[0]
    if marked and conversation[marked[-1]].get("content") == content:
        return
    conversation.append({"role": "system", "content": content})
    conversation.append({"role": "system", "content": json.dumps({
        "task_purpose": CONTRACT_PURPOSE, "instruction": "The preceding system message is the creation contract."})})


def _system_record(message):
    """The JSON object of a system message, or None."""
    if message.get("role") != "system":
        return None
    try:
        record = json.loads(message.get("content", ""))
    except (TypeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _contract_positions(conversation):
    """(indexes of the author contracts, indexes of the other plain system messages). A contract is recognized by
    position: the plain system message directly before the record the code writes beside it."""
    marked, plain = [], []
    for index, message in enumerate(conversation):
        if message.get("role") != "system" or _system_record(message) is not None:
            continue
        follows = _system_record(conversation[index + 1]) if index + 1 < len(conversation) else None
        known = (follows or {}).get("task_purpose") in (CONTRACT_PURPOSE, "startup_character_interview")
        (marked if known else plain).append(index)
    return marked, plain


def _current_contract_only(conversation):
    """The request's copy of the interview with each superseded contract replaced by a short item at the same index
    (D-CREATE-FLEX-3), so no message index moves; the saved history is never changed. A plain system message that
    cannot be recognized as one stays, and the log says so."""
    marked, plain = _contract_positions(conversation)
    if len(marked) < 2:
        return list(conversation)
    if plain and plain[0] < marked[-1]:
        file_only("STARTUP_CONTRACT kept %d unmarked plain system messages" % sum(p < marked[-1] for p in plain), category="startup")
    out = list(conversation)
    for index in marked[:-1]:
        out[index] = {"role": "system", "content": json.dumps({
            "task_purpose": "startup_superseded_contract",
            "instruction": "An earlier version of the creation contract was here; the later one replaces it."})}
    return out


def _asked_last_turn(context):
    """The typed choice_turn.asks of the last published reply in context (#2090 RA1), when a player message follows it;
    else []. The saved conversation keeps the whole reply; the request carries only its words (_said)."""
    replies = [i for i, m in enumerate(context) if m.get("role") == "assistant" and _said(m) is not None]
    if not replies or not any(m.get("role") == "user" for m in context[replies[-1] + 1:]):
        return []
    try:
        reply = json.loads(context[replies[-1]].get("content", ""))
    except (TypeError, ValueError, RecursionError):
        return []
    choice_turn = reply.get("choice_turn") if isinstance(reply, dict) else None
    asks = choice_turn.get("asks") if isinstance(choice_turn, dict) else None
    return [a for a in asks if isinstance(a, str)] if isinstance(asks, list) else []


def _told(reply):
    """Only the guide's narration is displayed or replayed, including on resume."""
    return reply["narration"]


def _reply_words(narration, decision="continue_interview"):
    """What the guide said, in the form of its replies: its decision and its words, no blocks."""
    return {"role": "assistant", "content": json.dumps({"decision": decision, "narration": narration}, ensure_ascii=False)}


def _said(message):
    """The message of the conversation this saved one is sent as, or None: the player's words, the guide's words."""
    if message.get("role") == "system":
        record = _system_record(message) or {}
        words = record.get("notice_shown_to_player") if record.get("task_purpose") == HANDBACK_PURPOSE else None
        return _reply_words(words) if isinstance(words, str) and words else None
    if message.get("role") == "assistant":
        try:
            reply = json.loads(message.get("content", ""))
        except (TypeError, ValueError, RecursionError):
            return message
        if isinstance(reply, dict) and reply.get("decision") == "finalize_character":
            return None  # not saved (a taken name, an interrupted commit), so the player never heard it
        if isinstance(reply, dict) and isinstance(reply.get("narration"), str):
            return _reply_words(_told(reply), reply.get("decision"))
    return message


# Facts the guide still has to tell: they stay in the note until the turn publishes.
KEPT_FACTS = ("startup_starting_gear", "startup_name_conflict")


def _casting_note(scope, filled, sheet):
    """Only the verified level-one, two-slot preview and at most one bound free use."""
    from core.nql import resources

    try:
        cls, background = scope["class"], scope["background"]
        slots = cls["spell_slots_at_level_1"]["level1"]
        if (type(slots) is not int or slots != 2 or sheet["level"] != 1
                or cls["class_key"] != filled["class_key"] or cls["name"] != sheet["class"]
                or background["key"] != filled["background_key"] or not background["feat_ref"]["feat_key"]):
            return None
        casting = sheet["spellcasting"]
        spells = casting["spells"]["level1"]
        if not isinstance(spells, list) or not spells:
            return None
        count = {2: "two"}[slots]
        picks = [v for k, v in filled.items() if k.startswith("feat.") and k.endswith(".level-1-spell")]
        grants = [feat for feat in sheet["feats"] if "grantedSpells" in feat]
        extra = ""
        if picks or grants or "spell_list" in background["feat_ref"]:
            if len(grants) != 1 or len(picks) != 1:
                return None
            feat = grants[0]
            feature = feat["name"]
            grant, = feat["grantedSpells"]
            key = grant["spell"]
            if (not feature or feature != background["feat"] or grant["resource"] != feature
                    or picks != [[key]] or resources.SPELL_LEVELS.get(key) != 1
                    or resources.feat_usage(feat) != {"current": 1, "max": 1, "refreshOn": "longRest"}):
                return None
            spell, = [name for name in spells if resources.SPELL_KEYS_BY_NAME.get(name) == key]
            if spell not in casting["preparedSpells"]:
                return None
            extra = (f" {feature} also gives one free casting of {spell} per long rest without spending a slot."
                     f" After that free casting, you can still cast {spell} by spending one of the same {count} slots.")
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return (f"The listed level 1 spells share {count} slots. Each ordinary casting spends one slot.{extra}"
            " Cantrips cost no slots. Tell the new player all of this briefly in your own words after the spell list,"
            " without repeating the list. Then ask for approval.")


def _author_request(context, module, turn, since, tail, *, carried_only=False):
    """Build the T092 request (#2090) from the turn's request base without changing the history.
    Its instructions, reference and conversation in words come before the note, which replaces every older one.
    since: where the engine's answer to the reply just sent begins in context. tail: the note's facts of this turn.
    When a carried answer is the sole reason to send, return None if the current facts do not support it."""
    marked = _contract_positions(context)[0]
    request = [context[i] for i in marked[-1:]]
    request.append(_interview_opening(module))
    current = _creation_scope_current(context)
    if current is not None:
        request.append({"role": "system", "content": json.dumps(current, ensure_ascii=False)})
    start = _startup_start(context)
    request += [m for m in map(_said, context[start:]) if m is not None]

    own = [(i, _system_record(m)) for i, m in enumerate(context) if i >= start and _system_record(m) is not None]
    replies = [i for i, m in enumerate(context) if m.get("role") == "assistant" and _said(m) is not None]
    player = max((i for i, m in enumerate(context) if m.get("role") == "user"), default=-1)
    of = lambda purpose, after: [(i, r) for i, r in own if i > after and r.get("task_purpose") == purpose]  # noqa: E731
    note = dict({"task_purpose": "startup_current_note"}, **tail)
    opens = _open_choices_listed(turn["standing"])
    if opens:
        note["open_choices"] = opens
    if "facts" not in tail and tail["blocks"]["needed"]:
        # After the choices, where it is read last; not in the tail, which T124 reads too.
        note["instruction"] = note.pop("instruction")
    if "facts" not in tail and turn.get("others"):
        note["instruction"] = note.pop("instruction") + _change_note(turn["others"])
    roll = _ability_roll(context)
    if roll:
        note["ability_roll"] = {k: v for k, v in roll.items() if k not in ("task_purpose", "startup_id")}
    last = _last_summary(context)
    casting_note = None
    blocks = turn["standing"]
    preview = (_build_summary(blocks, roll["rolled"] if roll else None, blocks["creative"])
               if last and not creation_blocks.needed(blocks) else None)
    if preview and _engine_part(preview[0]) == _engine_part(last):
        note["sheet"] = _engine_part(last)
        fresh = [r for i, r in own if i >= since and r.get("task_purpose") == SHEET_PREVIEW_PURPOSE]
        if fresh and "changed" in fresh[-1]:  # creation speed 4: the rebuild this request answers
            note["sheet_changes"] = {k: fresh[-1][k] for k in ("changed", "no_longer")}
        elif fresh and "facts" not in tail and not carried_only:
            casting_note = _casting_note(current, tail["blocks"].get("filled"), preview[2])
    # What the last published reply lost may not have been told yet, so drops reach one published reply back; of this
    # turn's only the latest counts.
    drops = of("startup_choices_dropped", replies[-2] if len(replies) > 1 else -1)
    dropped = {}
    for _i, record in [d for d in drops if d[0] < player] + [d for d in drops if d[0] > player][-1:]:
        dropped.update(record.get("dropped") or {})
    if dropped:
        note["dropped"] = dropped
    again = _asked_again(context, replies, creation_blocks.needed(turn["standing"]))
    if again:
        note["asked_again"] = again
    handback = of(HANDBACK_PURPOSE, replies[-1] if replies else -1)
    if handback and "facts" not in tail:  # the plain words request is about this handback, never an older one
        note["handback"] = {k: handback[-1][1].get(k) for k in ("rejected_outputs", "instruction")}
    # Their instruction is for the request right after; later ones may ask for something else.
    answers = [r if i >= since else {k: v for k, v in r.items() if k != "instruction"}
               for p in KEPT_FACTS for i, r in of(p, player)[-1:]]
    pending = turn.pop("carried_answer", None)
    candidate = turn.pop("carried_candidate", None)
    carried = None
    no_gear = any(answer.get("task_purpose") == "startup_starting_gear" for answer in answers)
    if pending and "facts" not in tail and not (turn["gear_grant_failed"] or no_gear):
        decision, item_ids = pending
        if decision == "continue_interview":
            # These ids have already passed the typed package and slot ownership check in merge.
            carried = _carried_equipped_item(item_ids, decision)
        elif candidate is not None:
            inventory = {row.get("catalog_id") for row in candidate["character"]["equipment"]
                         if row.get("equipped") is False and row["quantity"] > 0}
            if inventory.issuperset(item_ids):
                carried = _carried_equipped_item(item_ids, decision)
                turn["carried_replacement"] = candidate
    if carried is not None:
        answers.append(_system_record(carried))
    elif carried_only:
        return None
    for message in context[since:]:
        record = _system_record(message)
        if record is None:
            answers.append(message["content"])
        elif record.get("task_purpose") == SHEET_PREVIEW_PURPOSE:
            answers.append(record["instruction"])
        elif record.get("task_purpose") not in KEPT_FACTS + (
                creation_scope.SCOPE_PURPOSE, SCOPE_STATE_PURPOSE, OPEN_CHOICES_PURPOSE, ABILITY_ROLL_PURPOSE,
                "startup_choices_dropped") and "startup_checkpoint_version" not in record:
            answers.append(record)
    answers = _unfolded_told(own, replies, since) + answers
    answers = _unwritten_told(own, replies, since) + answers
    if turn.get("hard_pick") and "facts" not in tail:
        answers.append(turn["hard_pick"])
    if casting_note:
        answers.append(casting_note)
    if answers:
        note["engine_answer"] = answers
    # Earlier asks give the guide context, not obligations. The player can defer any of them.
    # Only completed picks contradict an ask (_asked_and_sent and turn_problems).
    if "facts" not in tail and not turn.get("start_over"):
        previous = _asked_last_turn(context[start:])
        ids = [cid for cid in dict.fromkeys(previous) if cid in tail["blocks"]["needed"]]
        if ids:
            note["asked_last_turn"] = {"ids": ids}
    request.append({"role": "system", "content": json.dumps(note, ensure_ascii=False)})
    return request


INTERVIEW_DIRECTION = "Continue the actual interview or begin by asking what the player would enjoy doing."


def _interview_opening(module):
    return {"role": "system", "content": json.dumps({
        "task_purpose": "startup_character_interview",
        "selected_adventure": module,
        "instruction": f"{INTERVIEW_DIRECTION} Old history is context, not proof of approval or saved state. "
                       "Follow the current startup response contract.",
    }, ensure_ascii=False)}


def _interview_start(conversation, module):
    """Resume the current adventure at its original index even if the guide's instructions have changed."""
    for index in range(len(conversation) - 1, _startup_start(conversation) - 1, -1):
        record = _system_record(conversation[index])
        if not record or record.get("task_purpose") != "startup_character_interview":
            continue
        selected = record.get("selected_adventure")
        if isinstance(selected, dict) and selected.get("name") == module["name"]:
            return index
        break  # An actual switch starts a new interview here, even on a return visit.
    conversation.append(_interview_opening(module))
    return len(conversation) - 1


def _startup_progress(conversation):
    try:
        return parse_startup_checkpoint(conversation)
    except ValueError as exc:
        warning(f"Startup progress needs reconciliation: {exc}", category="startup")
        return None


def _set_startup_progress(conversation, *, live_scope=None, **changes):
    record = copy.deepcopy(_startup_progress(conversation)) or {
        "startup_checkpoint_version": 1, "startup_id": str(uuid4()),
        "phase": "module_selection", "module": None, "latest_user_index": None,
        "candidate": None, "location": None, "character_path": None,
    }
    record.update(changes)
    record["latest_user_index"] = _latest_player_index(conversation)
    conversation.append({"role": "system", "content": json.dumps(record, ensure_ascii=False)})
    save_startup_conversation(conversation, live_scope=live_scope)
    return record


def _review_loadout(item):
    """T124 sees the original list of equipped ids, never the private undecided marker."""
    gear = item.get("starting_equipment")
    if isinstance(gear, dict) and "equipped" in gear and gear["equipped"] is None:
        return dict(item, starting_equipment=dict(gear, equipped=[]))
    return item


def _review_history_item(message):
    if message.get("role") not in ("assistant", "system"):
        return message
    try:
        item = json.loads(message["content"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return message
    if not isinstance(item, dict):
        return message
    original = item
    if message["role"] == "assistant":
        item = _review_loadout(item)
    elif item.get("task_purpose") == HANDBACK_PURPOSE and isinstance(item.get("blocks"), dict):
        blocks = _review_loadout(item["blocks"])
        if blocks is not item["blocks"]:
            item = dict(item, blocks=blocks)
    if item is original:
        return message
    return dict(message, content=json.dumps(item, ensure_ascii=False))


def _review_startup_response(conversation, proposal, committed_facts, *,
                             authored_proposal, normalization_provenance, live_scope,
                             attempts=None, line=None):
    """Return the parsed review; None once `attempts` reviews (when given) had invalid structure.
    line: see get_ai_response.

    Stable content first, one input item per interview message, so a provider's
    prompt cache can reuse the interview from the previous review; the turn's
    proposal is the last item (D-CREATE-COST-1). Each item is the message's own
    JSON, as the interview list carried it.
    """
    from core.nql.stats import with_movement

    review_proposal = proposal
    if "character" in proposal:
        projection = normalization_provenance.get("engine_projection") or {}
        review_proposal = dict(proposal, character=with_movement(proposal["character"], status=projection.get("status")))
    review_messages = [{"role": "system", "content": build_startup_review_prompt()}]
    review_messages += [{"role": "user", "content": json.dumps(_review_history_item(message), ensure_ascii=False)}
                        for message in conversation]
    review_messages += [
        {"role": "user", "content": json.dumps({
            "task_purpose": "startup_semantic_review",
            "interview": {"messages": len(conversation),
                          "supplied_as": "the preceding items, one per interview message, in order"},
            "proposal": _review_loadout(review_proposal),
            "authored_proposal": _review_loadout(authored_proposal),
            "normalization_provenance": normalization_provenance,
            "latest_user_index": _latest_player_index(conversation),
            "committed_facts": committed_facts,
        }, ensure_ascii=False)},
    ]
    invalid = 0
    while True:
        try:
            raw = get_ai_response(review_messages, {"type": "json_object"},
                                  persist_response=False, live_scope=live_scope,
                                  startup_phase="startup_review", task_id="T124", on_cut="raise", line=line)
            try:
                return parse_startup_review(raw, decision=proposal.get("decision"))
            except RecursionError as exc:
                raise StartupContractError("Startup response must contain one JSON object", "no_json") from exc
        except ValueError as exc:
            invalid += 1
            if attempts is not None and invalid >= attempts:
                return None
            review_messages.append({"role": "system", "content": (
                f"The rejected review has invalid structure: {exc}. "
                "Return the complete corrected review object."
            )})


def _origin_key(name):
    """Typed name key: the whole name, trimmed and casefolded; no part is cut off (#855)."""
    return str(name or "").strip().casefold()


def _check_background_origin_feat(character, background_key):
    """A new character must list its background's Origin feat (SRD 5.2.1).

    The background record is the one the typed origin.background_key selects. The feat is matched by
    typed name equality. A missing reference file is not checked.
    """
    origins = safe_json_load(ORIGINS_FILE)
    if not isinstance(origins, dict):
        return
    entry = next((b for b in origins.get("backgrounds", []) if b.get("key") == background_key), None)
    if entry is None:
        return
    feat = entry["feat"]
    feats = character.get("feats") or []
    if any(isinstance(f, dict) and _origin_key(f.get("name")) == _origin_key(feat) for f in feats):
        return
    raise ValueError(
        f"The {entry['name']} background grants the Origin feat {feat} (SRD 5.2.1, startup_rules_reference); "
        f"the sheet's feats do not list it. Record it as the reference's sheet_representation says, keeping "
        f"the player's approved choices."
    )


def _schema_allows_null(prop):
    """True when a JSON-schema property admits null (or does not constrain the type)."""
    if not isinstance(prop, dict):
        return True
    branches = prop.get("anyOf", []) + prop.get("oneOf", [])
    if branches:
        return any(_schema_allows_null(branch) for branch in branches)
    if "enum" in prop:
        return None in prop["enum"]
    kind = prop.get("type")
    if kind is None:
        return True
    return kind == "null" or (isinstance(kind, list) and "null" in kind)


def _drop_schema_disallowed_nulls(character):
    """Drop optional top-level keys set to null where the frozen schema does not admit null.

    Keyed on the schema only (property type and required list), never on field names. A required key with
    null is kept, so validation still refuses it. Returns the drops for normalization provenance.
    """
    schema = safe_json_load("schemas/char_schema.json") or {}
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    dropped = []
    for key in list(character):
        if character[key] is not None or key in required or key not in properties:
            continue
        if _schema_allows_null(properties[key]):
            continue
        del character[key]
        dropped.append({"field": key, "supplied": None, "schema_type": properties[key].get("type"),
                        "reason": "optional property whose schema does not admit null; dropped by the game"})
    return character, dropped


def _control_character_correction(value, path="character"):
    """The correction for a sheet string holding a control character (Unicode
    category Cc other than newline, carriage return and tab), as a model writes
    when it spells a letter as a broken \\u escape (#874); None when there is none.
    Nothing is stripped: the author rewrites the value as the player gave it."""
    import unicodedata
    if isinstance(value, str):
        for ch in value:
            if ch not in "\n\r\t" and unicodedata.category(ch) == "Cc":
                return (f"{path} contains the control character U+{ord(ch):04X}; write every letter "
                        "as itself, not as a \\u escape, exactly as the player gave it.")
        return None
    if isinstance(value, dict):
        items = ((f"{path}.{key}", item) for key, item in value.items())
    elif isinstance(value, list):
        items = ((f"{path}[{index}]", item) for index, item in enumerate(value))
    else:
        return None
    for item_path, item in items:
        detail = _control_character_correction(item, item_path)
        if detail:
            return detail
    return None


def _write_origin_identity(character, origin):
    """Write the display class and background from the typed origin keys (D-KW-12): the class name from
    progression.json, the background name from its origins record. An authored value that differs is
    overwritten and noted (#532). Without readable origins data the background is left as written; the
    grant then reports the data unavailable."""
    from core.leveling import tables
    from core.nql.startup_rows import package_records
    classes = tables.tables()["classes"]
    if origin["class_key"] not in classes:
        raise ValueError(f"origin.class_key {origin['class_key']!r} is not a class key; one of "
                         f"{', '.join(sorted(classes))}")
    names = {"class": classes[origin["class_key"]]["name"]}
    records = package_records()
    if records is not None:
        if origin["background_key"] not in records.backgrounds:
            raise ValueError(f"origin.background_key {origin['background_key']!r} is not a background key; "
                             f"one of {', '.join(sorted(records.backgrounds))}")
        names["background"] = records.backgrounds[origin["background_key"]]["name"]
    notes = []
    for field, name in names.items():
        if character.get(field) != name:
            notes.append(f"{field} {character.get(field)!r} -> {name!r} (written from origin.{field}_key)")
            character[field] = name
    return notes


def _zero_authored_gear(character):
    """Set the authored purse and gear aside: the grant writes them from the packages. Returns the
    authored values for provenance. Authored melee and ranged attack rows go too (the engine writes the
    weapon rows); spell rows stay."""
    attacks = character.get("attacksAndSpellcasting")
    weapon = lambda row: isinstance(row, dict) and row.get("type") in ("melee", "ranged")
    authored = copy.deepcopy({
        "currency": character.get("currency"), "equipment": character.get("equipment"),
        "ammunition": character.get("ammunition"), "equipment_effects": character.get("equipment_effects"),
        "attacksAndSpellcasting": [row for row in attacks if weapon(row)] if isinstance(attacks, list) else attacks,
    })
    character["currency"] = {"gold": 0, "silver": 0, "copper": 0}
    character["equipment"] = []
    character["ammunition"] = []
    character["equipment_effects"] = []
    if isinstance(attacks, list):
        character["attacksAndSpellcasting"] = [row for row in attacks if not weapon(row)]
    return authored


# D-PKG-5 (#193 Part 5): at character creation a second consecutive engine
# timeout (the fixed apply.DEFAULT_TIMEOUT_SECONDS deadline) of one engine call
# saves the character without gear; "file in use" keeps waiting.
STARTUP_ENGINE_TIMEOUT_LIMIT = 2
STARTUP_ENGINE_WAIT_TEXT = ("Still adding your starting gear; your choices are kept. Stop the game "
                            "(close its window or launcher); setup resumes where it left off.")


def _startup_engine_fault(fault, scope, call, timeouts):
    """The creation-time rule for one engine fault of ``call``: None after the busy-engine wait, when the
    caller reissues that call; otherwise the end-state (d) record for provenance["starting_packages"].
    ``timeouts`` holds the consecutive timeouts per call ("grant", "attack_rows") of one proposal.

    Classified by the fault's type: an EngineUnavailable whose cause is an OSError the shared transient
    classifier accepts waits; a timeout waits once (D-PKG-5); every other EngineUnavailable, a refusal
    and unreadable package data are (d). The wait is not a rejection.
    """
    import subprocess
    from core.nql import apply
    from utils.transient_filesystem import is_transient_filesystem_error
    record = {"status": "engine_unavailable", "policy": "D-PKG-1", "phase": call, "exit": None}
    if isinstance(fault, apply.EngineUnavailable):
        warning(f"Startup rules engine fault at {call}: {fault}", category="startup")
        cause = fault.__cause__
        if isinstance(cause, subprocess.TimeoutExpired):
            timeouts[call] = timeouts.get(call, 0) + 1
            if timeouts[call] >= STARTUP_ENGINE_TIMEOUT_LIMIT:
                return dict(record, cause="timeout")
        elif isinstance(cause, OSError) and is_transient_filesystem_error(cause):
            timeouts[call] = 0
        else:
            return dict(record, cause="unavailable")
    elif fault == ("data_unavailable", "grant"):
        warning("Startup package data unavailable; the character is saved without starting gear", category="startup")
        return dict(record, status="data_unavailable", cause="data_unavailable")
    else:
        warning(f"Startup rules engine refused {call} at phase {fault[1]}", category="startup")
        return dict(record, cause="refused")
    from utils.capture.live_provider_call import _interruptible_wait, drain_live_saves
    if scope is not None:
        # A completed boundary can service Save without ending the build.
        drain_live_saves(scope)
    _interruptible_wait(1.0, scope, STARTUP_ENGINE_WAIT_TEXT + ("" if web_mode else " Or press Ctrl+C to pause."),
                        display_status)
    return None


def _engine_built_character(proposal, rolled):
    """The engine-built level-1 sheet for a finalize's typed intent and creative fields (D-CREATE-COST-5),
    and its provenance; an engine refusal is a typed rejection of the turn (amendment 1e)."""
    from core.nql import creation_build
    try:
        sheet, built = creation_build.build_level_one_sheet(proposal["intent"], proposal["creative"],
                                                           rolled=rolled)
    except creation_build.BuildRefusal as exc:
        raise ValueError("The engine cannot build this character from intent: %s"
                         % json.dumps(exc.problems, ensure_ascii=False)) from None
    origin = {"class_key": proposal["intent"]["class_key"], "background_key": proposal["intent"]["background_key"]}
    return sheet, origin, built


def _prepare_startup_proposal(authored_proposal, *, live_scope=None, rolled=None, gear_fault=None):
    """Normalize a private copy; keep authorship distinct from engine output.

    A new character's class and background are written from its typed origin, its authored purse and
    gear are set aside, and its starting gold and gear come from one engine grant of the typed package
    picks (D-KW-16). A busy engine is waited for under ``live_scope`` and the call reissued; an engine
    that cannot run saves the character without gear (end state (d), D-PKG-1).
    """
    from core.nql import item_catalog, startup_rows
    proposal = copy.deepcopy(authored_proposal)
    provenance = {}
    if proposal["decision"] != "finalize_character":
        return proposal, provenance
    if "creative" in proposal:
        # Amendment 2: every package and slot the scope needs is in starting_equipment before the build.
        scope = creation_scope.creation_scope(proposal["intent"]) or {}
        open_gear = [entry["id"] for entry in creation_scope.unanswered_required(
            scope, proposal["intent"], proposal["starting_equipment"]) if entry["id"].startswith("starting_equipment.")]
        if open_gear:
            raise ValueError("Finalization requires every package and slot pick in starting_equipment: missing "
                             + ", ".join(open_gear))
        proposal["character"], proposal["origin"], provenance["engine_build"] = _engine_built_character(
            proposal, rolled)
        proposal["starting_equipment"]["equipped"] = creation_blocks.starting_wear(proposal, proposal["character"])
    from utils.encoding_utils import sanitize_dict
    # The loader's own form (#1288): the name is checked as it will read back.
    character = sanitize_dict(sanitize_character_data(proposal["character"]))
    from updates.update_character_info import name_refusal
    detail = name_refusal(character.get("name"))
    if detail:
        raise ValueError(f"The character name cannot be used: {detail}. Choose another name.")
    detail = _control_character_correction(character)
    if detail:
        raise ValueError(detail)
    identity_notes = _write_origin_identity(character, proposal["origin"])
    authored_gear = _zero_authored_gear(character)
    character, dropped = _drop_schema_disallowed_nulls(character)
    if dropped:
        provenance["schema_null_drops"] = dropped
    character, _ = repair_required_ammunition_field(character)
    character, _ = repair_startup_character_sheet(character)
    character = auto_fix_character_data(character)
    valid, detail = validate_character_with_recovery(character, mechanics=False)
    if not valid:
        raise ValueError(detail)
    zeroed = copy.deepcopy(character)
    timeouts = {}
    unavailable = None
    while True:
        faults = []
        granted, grant = startup_rows.grant_starting_packages(character, proposal["origin"],
                                                              proposal["starting_equipment"], faults)
        if not faults:
            character = granted
            break
        if gear_fault is not None:
            gear_fault()
        unavailable = _startup_engine_fault(faults[0], live_scope, "grant", timeouts)
        if unavailable is not None:
            break
    # The step-7 rule applies only after an applied grant; a (d) at the grant keeps main's fallbacks.
    faults = [] if unavailable is None else None
    # #1280 / B1: the interview passes its typed intent (an empty one when the path has none), never race.
    intent = proposal.get("intent") if isinstance(proposal.get("intent"), dict) else {}
    character, mechanics = startup_mechanics(character, provenance=provenance, faults=faults, intent=intent)
    while faults:
        # The step-7 rule: a busy engine reissues only the rows step, on the projected sheet.
        outcome = _startup_engine_fault(faults.pop(), live_scope, "attack_rows", timeouts)
        if outcome is None:
            rows = provenance["engine_rows"]
            _startup_attack_rows(character, character.get("name", "Unknown"), rows["typed_equipment"],
                                 rows["untyped_equipment"], provenance, faults)
        elif unavailable is None:
            unavailable = outcome
    if (unavailable is None and provenance["engine_rows"]["item_rows"] is not True
            and any((item_catalog.entry(row.get("catalog_id")) or {}).get("kind") == "weapon"
                    for row in character.get("equipment") or [])):
        # The older-engine resend (startup_rows.attack_rows): granted weapons with no engine rows.
        unavailable = _startup_engine_fault(("refused", "attack_rows"), live_scope, "attack_rows", timeouts)
    if unavailable is not None and granted is not None:
        # (d) after a successful grant: the character is rebuilt from the zeroed sheet, once, with no
        # engine fault rule, so no sheet commits granted gear without engine rows.
        if gear_fault is not None:
            gear_fault()
        display_status("Finishing your character without starting gear.")
        character, mechanics = startup_mechanics(copy.deepcopy(zeroed), provenance=provenance, intent=intent)
    provenance["starting_packages"] = dict(unavailable or dict(grant, status="applied"), authored=authored_gear)
    provenance["mechanics_notes"] = identity_notes + mechanics
    # Equipment checks read the sheet as the engine left it; armorClass is the
    # engine's projection above (#531), not derived again here.
    from utils.startup_mechanics import validate_startup_mechanics
    valid, detail = validate_startup_mechanics(character)
    if not valid:
        raise ValueError(detail)
    detail = _fighting_style_correction(character)
    if detail:
        raise ValueError(detail)
    detail = _order_choice_correction(character)
    if detail:
        raise ValueError(detail)
    # Engine text too (#1288): what is saved reads back equal (read-back, ready check, resume).
    character = sanitize_dict(character)
    try:
        validate(character, safe_json_load("schemas/char_schema.json"))
    except ValidationError as exc:
        raise ValueError(exc.message) from exc
    _check_background_origin_feat(character, proposal["origin"]["background_key"])
    proposal["character"] = character
    return proposal, provenance


def _starting_gear_facts(proposal, provenance):
    """The reviewer's committed facts for a finalize: the typed picks and what the engine made of them."""
    from core.leveling import tables
    packages = provenance["starting_packages"]
    character = proposal["character"]
    projection = provenance.get("engine_projection") or {}
    result = {"status": packages["status"],
              # Unchecked when the projection did not apply: the authored armorClass stands (D-PKG-7).
              "armor_class": character.get("armorClass") if projection.get("applied") else "unchecked"}
    if packages["status"] == "applied":
        background, cls = packages["background"], packages["class"]
        class_name = tables.tables()["classes"][cls["key"]]["name"]
        result["engine_result"] = (f"gold {packages['currency']['gold']} = {background['name']} "
                                   f"{background['package']} {background['gp']} + {class_name} {cls['package']} {cls['gp']}")
        result["rows"] = ([f"{r.get('item_name')} x{r.get('quantity')}" for r in character.get("equipment") or []]
                          + [f"{r.get('name')} x{r.get('quantity')} (ammunition)" for r in character.get("ammunition") or []])
        result["equipped"] = [r.get("item_name") for r in character.get("equipment") or [] if r.get("equipped") is True]
    else:
        result["policy"] = packages["policy"]
    return {"origin": proposal["origin"], "starting_equipment": proposal["starting_equipment"],
            "starting_packages": result}


def _starting_gear_notice(character, provenance):
    """What the guide is given for a character saved without starting gear (end state (d)), or None."""
    from core.nql import apply
    packages = provenance.get("starting_packages") or {}
    name, binary = character.get("name"), apply.binary_path()
    moves = (f"To play with them, make sure {binary} runs on this computer, reset the campaign, and "
             f"create the character again; otherwise you can play on without them.")
    if packages.get("status") == "data_unavailable":
        return (f"The game's rules data could not be read, so {name} starts with no gold, no starting gear "
                f"and no weapons. Reinstalling the game restores it; reset the campaign and create the "
                f"character again, or play on without them.")
    if packages.get("status") != "engine_unavailable":
        return None
    if packages.get("cause") == "refused":
        return (f"The rules engine refused the starting gear, so {name} starts with no gold, no starting gear "
                f"and no weapons. You can play on without them, or reset the campaign and create the "
                f"character again.")
    if packages.get("cause") == "timeout":
        return (f"The rules engine did not answer in time, so {name} starts with no gold, no starting gear "
                f"and no weapons. {moves}")
    return (f"The rules engine could not run, so {name} starts with no gold, no starting gear and no "
            f"weapons. {moves}")


# Rejected proposals (invalid structure or review rejection) one player turn may
# cost before the turn is handed back to the player; a review that cannot return
# a valid verdict within the remaining budget also hands the turn back. Not
# persisted: a restart replays the turn with a fresh count.
STARTUP_TURN_REJECTION_LIMIT = 4
# Model-facing only (#2090): the note after a reply cut at its length limit.
STARTUP_CUT_NOTE = ("Your previous reply was cut off at its length limit and was not used. Send the startup "
                    "response object again, complete: shorter narration and only the blocks you add or change.")
# T093 starting-location proposals that complete but don't resolve (D-1270-1,
# a B2-iv class matching the limit above); provider errors don't count. After
# this many in a row the party starts at the plot's starting area (D-1270-2).
STARTUP_LOCATION_REJECTION_LIMIT = 4
STARTUP_HANDBACK_NOTICE = "Your last replies could not be used. The choices so far are kept and no character has been saved."


def _handback_words(request, scope, sent_by=None, line=None):
    """The guide's one plain reply to a handed-back turn; no block is read from it. A reply in the usual JSON shape
    gives its narration. A reply that opens as JSON is never shown as text (#2090, D-CREATE-VOICE-1): its first
    value is read structurally, and without a narration it is unusable."""
    unusable = 0  # cut, broken JSON, or an object without narration
    for _ in range(2):  # an empty or unusable reply is asked once more, then nothing is said
        try:
            text = get_ai_response(request, persist_response=False, live_scope=scope, on_cut="raise",
                                   sent_by=sent_by, line=line).strip()
        except StartupReplyCut:
            unusable += 1
            continue
        if text[:1] in ("{", "["):
            try:  # the first value only: data after it does not defeat it
                value = json.JSONDecoder().raw_decode(text)[0]
            except (ValueError, RecursionError):
                value = None
            words = value.get("narration") if isinstance(value, dict) else None
            if isinstance(words, str) and words.strip():
                return _told(value).strip()
            unusable += 1
            continue
        try:
            value = json.loads(extract_json_object(text) or text)
        except RecursionError:
            unusable += 1
            continue
        except ValueError:
            value = {"narration": text}
        words = value.get("narration") if isinstance(value, dict) else None
        if isinstance(words, str) and words.strip():
            return _told(value).strip()
    if unusable == 2:
        raise StartupReplyCut("Both handback replies were unusable")  # the branch gives the provider pause
    return ""


def _still_needed_text(blocks):
    """The facts under the notice of a handed-back turn (D-CREATE-FLEX-3): what the build still needs, and what
    the first of it offers, in names. A failure leaves the fixed notice alone."""
    try:
        lines = creation_blocks.still_needed_lines(blocks)
        return "\n\n" + "\n".join(lines) if lines else ""
    except Exception as fault:  # logged with its class only (NEQ-OPS-05)
        file_only(f"STARTUP_NOTE still needed failed: {type(fault).__name__}", category="startup")
        return ""


def ai_character_interview(conversation, module):
    """One agent-authored, independently reviewed startup turn at a time.
    Returns the hero, or {"change_to": adventure} when the player changes the adventure."""
    from utils.capture.live_provider_call import (
        LiveProviderSuperseded, open_live_turn_scope, finish_live_turn_scope,
    )

    # D-CREATE-COST-5 (Q1 option 1, amendment 1c): one creation path. The engine builds the sheet from the
    # typed intent; an interview begun before this continues here and re-asks the typed intent it lacks
    # (never derived from old prose). STARTUP_REVIEW_MODE selects only the review.
    scoped = True
    _append_contract(conversation, build_character_creation_system_prompt(scoped=scoped))
    begun = _interview_start(conversation, module)
    if _creation_scope_current(conversation) is None:
        menu = creation_scope.creation_scope({})
        if menu is not None:
            _append_scope([conversation], menu, None)
        else:
            warning("Startup creation scope unavailable; the interview continues without it", category="startup")
    others = _other_adventures(module)
    while True:
        scope = open_live_turn_scope()
        try:
            save_startup_conversation(conversation, live_scope=scope)
            correction_context = copy.deepcopy(conversation)
            rejected = 0
            rescoped = gear_given = False  # one re-scope per T092 response chain (r3 section 3.2)
            turn_items = []  # scope, state and drop items made this turn; saved only when it publishes (T4)
            turn = _new_turn(conversation)
            turn["hard_pick"] = _hard_pick_note(conversation, module, begun)
            # Not in the answer to the line that has just picked this adventure: its checkpoint is newer than the line.
            answered = (_startup_progress(conversation) or {}).get("latest_user_index")
            turn["others"] = others if answered != _latest_player_index(conversation) else []
            since = len(correction_context)
            next_request = None
            waiting = _waiting_line(conversation, begun)

            def gear_fault():
                turn["gear_grant_failed"] = True

            def carried_followup():
                next_tail = dict(tail, blocks=creation_blocks.state(turn["standing"]))
                return _author_request(correction_context, module, turn, since, next_tail, carried_only=True)

            while True:
                if rejected >= STARTUP_TURN_REJECTION_LIMIT:
                    # Fail forward: hand the turn back unpublished; nothing is approved or saved.
                    if scope.is_superseded():
                        raise LiveProviderSuperseded("startup review superseded")
                    notice = STARTUP_HANDBACK_NOTICE + _still_needed_text(turn["standing"])
                    conversation.extend(_handback_items(conversation, turn))
                    conversation.append({"role": "system", "content": json.dumps({
                        "task_purpose": HANDBACK_PURPOSE,
                        "blocks": turn["standing"],
                        "rejected_outputs": rejected,
                        "instruction": ("No proposal for the player's previous message was published or "
                                        "approved. Answer the player's next message with the retained choices."),
                    }, ensure_ascii=False)})
                    save_startup_conversation(conversation, live_scope=scope)
                    preview = _handback_preview(correction_context, turn)
                    sent_by = {}  # the provider of the words shown (#2090 owner ruling 2)
                    while True:
                        try:
                            words = _handback_words(_author_request(conversation, module, turn, len(conversation),
                                                                    _handback_tail(notice, turn, preview)), scope, sent_by,
                                                    waiting)
                            break
                        except StartupReplyCut:
                            # #2090: both cut: the approved provider notice; the player's next message retries.
                            _startup_provider_pause(None, scope, waiting)
                    if words:
                        _say(f"\nDungeon Master: {words}")
                        record = json.loads(conversation[-1]["content"])
                        record["notice_shown_to_player"] = words
                        conversation[-1]["content"] = json.dumps(record, ensure_ascii=False)
                        _keep_told_preview(conversation, words, preview)
                        _show_local_sheet(conversation, turn["standing"], sent_by)
                        save_startup_conversation(conversation, live_scope=scope)
                    break
                current_index = _latest_player_index(conversation)
                facts = {
                    "selected_module": module["name"],
                    "phase": (_startup_progress(conversation) or {}).get("phase", "interview"),
                    "character_saved": False, "adventure_ready": False,
                }
                tail = {
                    "latest_user_index": current_index, "committed_facts": copy.deepcopy(facts),
                    "blocks": creation_blocks.state(turn["standing"]),
                    "instruction": "Return one startup response object with the blocks you add or change, not a bare sheet.",
                }
                sent_by = {}  # the provider of this reply (#2090 owner ruling 2)
                asked = len(correction_context)  # what is added from here is the engine's answer to the next reply
                try:
                    request = next_request
                    next_request = None
                    if request is None:
                        request = _author_request(correction_context, module, turn, since, tail)
                    # A prepared candidate belongs solely to the response to this request, even on a cut.
                    replacement = turn.pop("carried_replacement", None)
                    raw = get_ai_response(request, {"type": "json_object"}, persist_response=False, live_scope=scope,
                                          on_cut="raise", local_asked=_asked_last_turn(correction_context),
                                          sent_by=sent_by, line=waiting)
                except StartupReplyCut as exc:
                    # #2090: a failed try within the turn's tries; the cut text is never kept.
                    since = asked
                    rejected += 1
                    rescoped = False
                    _log_rejection(rejected, "length", exc)
                    correction_context.append({"role": "system", "content": STARTUP_CUT_NOTE})
                    continue
                since = asked
                stage = "parse"
                settled = Settled(turn["not_read"])
                try:
                    try:
                        authored_proposal = copy.deepcopy(parse_startup_response(
                            raw, latest_user_index=current_index, scoped=scoped, settled=settled))
                    except RecursionError as exc:
                        raise StartupContractError(
                            "Startup response must contain one JSON object", "no_json") from exc
                    wanted = _wanted_adventure(authored_proposal, module, turn.get("others") or [])
                    if wanted:
                        return {"change_to": _change_adventure(conversation, scope, wanted)}
                    stage = "scope"
                    scope_result = False
                    if scoped:
                        scope_result = _scoped_turn(
                            correction_context, turn_items, authored_proposal, turn, rescoped,
                            persist=lambda record: _persist_system_record(conversation, record, scope),
                            settled=settled,
                        )
                        if scope_result is True:
                            rescoped = True
                            continue
                        if scope_result is CARRIED_ANSWERED and authored_proposal["decision"] == "continue_interview":
                            next_request = carried_followup()
                            if next_request is not None:
                                continue
                            _write_interview_blocks(authored_proposal, turn, correction_context, turn_items)
                    if (authored_proposal["decision"] == "pause_setup"
                            and current_index in _paused_player_indexes(conversation)):
                        raise StartupContractError("That request to stop was already honored; the player is "
                                                   "back, so continue the interview", "pause_repeat")
                    stage = "prepare"
                    roll = _ability_roll(correction_context)
                    rolled = roll["rolled"] if roll else None
                    final = authored_proposal["decision"] == "finalize_character"
                    build_inputs = None
                    if final and (replacement is not None or turn.get("carried_answer")):
                        build_inputs = tuple(authored_proposal[k] for k in ("intent", "starting_equipment", "creative"))
                        build_inputs += (rolled,)
                    if replacement is not None and build_inputs == replacement["inputs"]:
                        # Keep the exact prepared sheet, but review the latest narration and confirmation.
                        proposal = dict(authored_proposal, character=replacement["character"],
                                        origin=replacement["origin"])
                        provenance = replacement["provenance"]
                    else:
                        proposal, provenance = _prepare_startup_proposal(
                            authored_proposal, live_scope=scope, rolled=rolled, gear_fault=gear_fault)
                    if final:
                        if turn.get("carried_answer"):
                            turn["carried_candidate"] = {
                                "inputs": build_inputs, "character": proposal["character"],
                                "origin": proposal["origin"], "provenance": provenance,
                            }
                        facts.update(_starting_gear_facts(proposal, provenance))
                        mechanics = provenance["mechanics_notes"]
                        if mechanics:
                            facts["startup_mechanics"] = {
                                "status": "already applied by the game to the candidate sheet under review",
                                "meaning": ("These normalization notes describe the candidate, not author requirements "
                                            "or player approval. Check narration against the candidate and still reject "
                                            "unsupported mechanics or lost choices."),
                                "changes": mechanics,
                            }
                    # The mode selects only the review, read on every turn (Q1 option 1). D-ALLCLASS-4: the engine
                    # path has no model review; the engine is the only gate (creation_build refusals,
                    # unanswered_required, the typed schema), and its refusals reach the author as ValueError.
                    if _startup_review_mode() == "engine":
                        review = {"accepted": True}
                    else:
                        stage = "review"
                        # #1278's review over the engine-built sheet, against the reference a scoped history lacks.
                        review_request = _current_contract_only(correction_context[:asked]) + [
                            {"role": "system", "content": json.dumps(tail, ensure_ascii=False)}]
                        _append_startup_rules_reference(review_request)
                        review = _review_startup_response(
                            review_request, proposal, facts, authored_proposal=authored_proposal,
                            normalization_provenance=provenance, live_scope=scope,
                            attempts=STARTUP_TURN_REJECTION_LIMIT - rejected, line=waiting)
                except StartupScopeRefusal as exc:
                    rejected += 1
                    rescoped = False
                    _log_rejection(rejected, stage, exc, turn["standing"]["intent"])
                    correction_context.append({"role": "system", "content": json.dumps(
                        dict(exc.record(), rejected_response=raw), ensure_ascii=False)})
                    continue
                except ValueError as exc:
                    rejected += 1
                    rescoped = False
                    _log_rejection(rejected, stage, exc)
                    correction_context.append({"role": "system", "content": (
                        f"Rejected startup proposal (not approved): {exc}. "
                        f"Correct this response using the retained player choices: {raw}"
                    )})
                    continue
                if review is None:
                    # No valid review within the turn's remaining budget.
                    rejected = STARTUP_TURN_REJECTION_LIMIT
                    continue
                if not review["accepted"]:
                    rejected += 1
                    rescoped = False
                    correction_context.append({"role": "system", "content": json.dumps({
                        "rejected_proposal": authored_proposal,
                        "canonical_candidate": proposal,
                        "normalization_provenance": provenance,
                        "review_feedback": review["feedback"],
                        "needs_player_clarification": review["needs_player_clarification"],
                        "instruction": ("Propose a continue_interview question; do not finalize."
                                        if review["needs_player_clarification"]
                                        else "Correct the proposal without inventing a new player choice."),
                    }, ensure_ascii=False)})
                    continue
                if scope.is_superseded():
                    raise LiveProviderSuperseded("startup review superseded")
                notice = (_starting_gear_notice(proposal["character"], provenance)
                          if proposal["decision"] == "finalize_character" else None)
                if notice and not gear_given:  # the guide tells it in the same answer, asked once more
                    gear_given = True
                    correction_context.append({"role": "system", "content": json.dumps({
                        "task_purpose": "startup_starting_gear", "facts": notice,
                        "instruction": "Send the same finalize_character again; its narration tells the player this."},
                        ensure_ascii=False)})
                    continue
                if scope_result is CARRIED_ANSWERED and final:
                    # A supported carried answer asks for the finalize again before publishing it.
                    next_request = carried_followup()
                    if next_request is not None:
                        continue
                conversation.extend(_items_to_save(conversation, turn_items, turn))
                # Discard obsolete menus only on the new history entry. Keep legacy checkpoints intact.
                saved = proposal
                choice = proposal.get("choice_turn")
                if choice and choice.get("options"):
                    saved = dict(proposal, choice_turn=dict(choice, options=[]))
                conversation.append({"role": "assistant", "content": json.dumps(saved, ensure_ascii=False)})
                if proposal["decision"] == "finalize_character" and "engine_build" in provenance:
                    # Written before the approved checkpoint and the archive move, so it survives handoff.
                    conversation.append({"role": "system", "content": json.dumps(dict(
                        {"task_purpose": ENGINE_BUILD_PURPOSE,
                         "startup_id": (_startup_progress(conversation) or {}).get("startup_id")},
                        **provenance["engine_build"]), ensure_ascii=False)})
                if proposal["decision"] == "finalize_character":
                    _set_startup_progress(conversation, live_scope=scope, phase="approved",
                                          candidate=proposal["character"], character_path=None)
                    try:
                        _commit_startup_build(conversation, module, proposal["character"],
                                              live_scope=scope)
                    except FileExistsError as exc:
                        _set_startup_progress(conversation, live_scope=scope, phase="interview",
                                              candidate=None, character_path=None)
                        correction_context.append({"role": "system", "content": json.dumps({
                            "task_purpose": "startup_name_conflict",
                            "facts": f"Character identity conflict: {exc}. Ask the player for a distinct "
                                     "name, retaining the rest of the build. Nothing was overwritten.",
                        }, ensure_ascii=False)})
                        # The taken name is not settled; the next reply of this turn starts from what is saved.
                        turn_items = []
                        new_turn = _new_turn(conversation)
                        for flag in (*_CARRIED_ANSWER_FLAGS.values(), "gear_grant_failed"):
                            new_turn[flag] = turn[flag]
                        turn = new_turn
                        continue
                    # #1422 F5: the reply to the player's approval, shown only once
                    # the build is saved (a name conflict above continues instead).
                    if isinstance(proposal.get("narration"), str) and proposal["narration"].strip():
                        _say(f"\nDungeon Master: {_told(proposal)}", flush=True)
                    return proposal["character"]
                _set_startup_progress(conversation, live_scope=scope, phase="interview")
                _say(f"\nDungeon Master: {_told(proposal)}")
                if proposal["decision"] == "continue_interview":
                    _show_local_sheet(conversation, turn["standing"], sent_by)
                if proposal["decision"] == "pause_setup":
                    # The reviewed typed decision, never the player's words (#855); the guide has said it.
                    raise StartupCancelled("told")
                break
        except LiveProviderSuperseded:
            raise
        except StartupNewLine as new:
            # The line before it stays above it, as the talk went; nothing of the failed turn is kept.
            conversation.append({"role": "user", "content": new.line})
            continue
        finally:
            finish_live_turn_scope(scope)

        # No active provider scope while waiting for the next player answer.
        try:
            while True:
                user_input = input("\nYour response: ").strip()
                if user_input:
                    break
        except (EOFError, KeyboardInterrupt):
            raise StartupCancelled() from None
        conversation.append({"role": "user", "content": user_input})

def load_text_file(filename):
    """Load text file content"""
    try:
        with open(filename, 'r', encoding='utf-8') as file:
            return file.read().strip()
    except FileNotFoundError:
        print(f"Warning: Could not find {filename}")
        return ""
    except Exception as e:
        print(f"Warning: Error reading {filename}: {e}")
        return ""

def sanitize_json_string(json_str):
    """Remove potentially problematic characters from JSON string"""
    import re
    
    # Remove zero-width characters and other problematic Unicode
    json_str = re.sub(r'[\u200b-\u200f\u2028-\u202f\ufeff]', '', json_str)
    
    # Remove emojis and other non-ASCII characters from string values
    # This regex matches emojis and other problematic Unicode ranges
    emoji_pattern = re.compile(
        "["
        "\U0001F600-\U0001F64F"  # emoticons
        "\U0001F300-\U0001F5FF"  # symbols & pictographs
        "\U0001F680-\U0001F6FF"  # transport & map symbols
        "\U0001F1E0-\U0001F1FF"  # flags (iOS)
        "\U00002702-\U000027B0"  # Dingbats
        "\U000024C2-\U0001F251"
        "\U0001F900-\U0001F9FF"  # Supplemental Symbols and Pictographs
        "\U0001FA70-\U0001FAFF"  # Symbols and Pictographs Extended-A
        "\U00002600-\U000026FF"  # Miscellaneous Symbols
        "\U00002700-\U000027BF"  # Miscellaneous Symbols
        "]+", flags=re.UNICODE
    )
    
    # Replace emojis with empty string
    json_str = emoji_pattern.sub('', json_str)
    
    return json_str

def sanitize_character_data(data):
    """Recursively sanitize character data to ensure safe JSON"""
    import re
    
    if isinstance(data, dict):
        # Recursively sanitize dictionary values
        sanitized = {}
        for key, value in data.items():
            sanitized[str(key)] = sanitize_character_data(value)
        return sanitized
    elif isinstance(data, list):
        return [sanitize_character_data(item) for item in data]
    elif isinstance(data, str):
        # Remove emojis and problematic Unicode
        emoji_pattern = re.compile(
            "["
            "\U0001F600-\U0001F64F"  # emoticons
            "\U0001F300-\U0001F5FF"  # symbols & pictographs
            "\U0001F680-\U0001F6FF"  # transport & map symbols
            "\U0001F1E0-\U0001F1FF"  # flags (iOS)
            "\U00002702-\U000027B0"  # Dingbats
            "\u24C2\u25AA\u25AB\u25B6\u25C0\u25FB-\u25FE\u2934\u2935\u2B05-\u2B07\u2B1B\u2B1C"  # other emoji
            "\u2B50\u2B55\u3030\u303D\u3297\u3299\U0001F004\U0001F0CF\U0001F170-\U0001F251"  # enclosed
            "\U0001F900-\U0001F9FF"  # Supplemental Symbols and Pictographs
            "\U0001FA70-\U0001FAFF"  # Symbols and Pictographs Extended-A
            "\U00002600-\U000026FF"  # Miscellaneous Symbols
            "\U00002700-\U000027BF"  # Miscellaneous Symbols
            "]+", flags=re.UNICODE
        )
        data = emoji_pattern.sub('', data)
        
        # Remove zero-width characters
        data = re.sub(r'[\u200b-\u200f\u2028-\u202f\ufeff]', '', data)
        
        return data.strip()
    else:
        return data


def _level_one_hit_die(class_name):
    """The class's level-1 hit point base (its hit die maximum) from the SRD
    progression tables, data/srd/progression.json; None for an unknown class."""
    from core.leveling import tables
    entry = (tables.tables().get("classes") or {}).get(str(class_name).strip().casefold())
    value = entry.get("hp_at_first_level_base") if isinstance(entry, dict) else None
    return value if type(value) is int and value > 0 else None


from core.leveling import fighting_style as _fighting_style
_fighting_style_texts = _fighting_style.style_texts
_fighting_styles_allowed = _fighting_style.styles_allowed


def _canonicalize_fighting_style(character, provenance=None):
    return _fighting_style.canonicalize(character, provenance,
                                        source="utils.startup_wizard._canonicalize_fighting_style")


def _fighting_style_correction(character):
    """The correction for an interview sheet that records fewer Fighting Styles
    than its class has gained by its level, counted by the exact classFeatures
    name level-up writes ("Fighting Style: <name>"), the only one the engine
    grants; None when the count is met or the SRD style list is unavailable.
    The author keeps the player's choice or asks for it (#855)."""
    styles = _fighting_style_texts()
    allowed = _fighting_styles_allowed(character.get("class"), character.get("level"))
    if allowed < 1 or not styles:
        return None
    exact = {f"Fighting Style: {name}" for name, _ in styles.values()}
    recorded = sum(1 for entry in character.get("classFeatures") or []
                   if isinstance(entry, dict) and entry.get("name") in exact)
    if recorded >= allowed:
        return None
    names = ", ".join(sorted(name for name, _ in styles.values()))
    return (f"{character.get('class')} level {character.get('level')} has {allowed} Fighting "
            f"Style and the sheet records {recorded}. Keep the player's choice and record it "
            f"as one classFeatures entry named exactly \"Fighting Style: <name>\", with <name> "
            f"one of: {names}. If the player has not chosen one, ask them.")


def _apply_order_grants(character, provenance=None):
    """Write the proficiencies a recorded class order grants (#888; the rule is
    core.leveling.choices.apply_order_grants, shared with the startup repair of
    saved sheets) and record them in the provenance. Matched by the exact
    classFeatures name only; an order recorded another way is sent back by
    _order_choice_correction, not guessed."""
    from core.leveling import choices
    notes = []
    applied = []
    for entry in choices.apply_order_grants(character):
        notes.append(f"{entry['feature']} grants {entry['printed']} (SRD 5.2.1 p.{entry['page']}); "
                     + (f"added {', '.join(entry['added'])}" if entry["added"] else "already present"))
        applied.append({"feature": entry["feature"], "added": entry["added"]})
    if applied and provenance is not None:
        provenance["order_grants"] = {
            "source": "utils.startup_wizard._apply_order_grants", "applied": applied,
            "policy": ("A class order's typed grants (choices.json option_grants) are written in the engine's "
                       "short labels for the exact classFeatures name; present labels are kept."),
        }
    return notes


def _order_choice_correction(character):
    """The correction for an interview sheet whose class has a typed order choice
    (Divine Order, Primal Order) at its level but does not record exactly one by
    its exact classFeatures name; None otherwise (#888, refused and corrected as
    #870's Fighting Style). The choice point comes from choices.json by class and
    level, never from text in the sheet."""
    from core.leveling import choices
    for point in choices.order_choice_points(character):
        chosen = choices.order_options_recorded(character, point)
        count = choices.order_choice_count(point)
        if len(chosen) == count:
            continue
        options = ", ".join(point["option_source"])
        return (f"{character.get('class')} level {character.get('level')} has {point['name']} and the sheet "
                f"records {len(chosen)} by its exact name (the class chooses {count}). Keep the player's choice "
                f"and record it as one classFeatures entry named exactly \"{point['name']}: <option>\", with "
                f"<option> one of: {options}. If the player has not chosen one, ask them.")
    return None


def _usage_text(usage):
    """A use pool's usage for a mechanics note, e.g. "2/2 shortRest (a Short Rest regains 1)"."""
    if not isinstance(usage, dict):
        return repr(usage)
    text = f"{usage.get('current')}/{usage.get('max')} {usage.get('refreshOn')}"
    if usage.get("shortRestRegain") is not None:
        text += f" (a Short Rest regains {usage['shortRestRegain']})"
    return text


def _level_one_pools_and_slots(character, provenance=None):
    """A new level-1 character's feature use pools and spell slots from the SRD
    progression tables, data/srd/progression.json use_pools and spell or pact
    slots (#704). Each pool the class has at level 1 is set full on the
    classFeatures entry that names it (the name before any parenthesis, as
    level-up matches pools); a pool whose feature the sheet does
    not list is noted for the reviewer, not invented. Spell slots are set
    exactly to the class's level-1 slots. A sheet that is not level 1 or not an
    SRD class is unchanged."""
    from core.leveling import tables
    notes = []
    if not isinstance(character, dict) or character.get("level") != 1:
        return notes
    cls = tables.class_key(character)
    if cls is None:
        return notes
    pools = tables.use_pools_at(cls, 1, character.get("abilities"))
    slots = tables.slot_maxima(cls, 1)
    record = {
        "source": "utils.startup_wizard._level_one_pools_and_slots",
        "tables": "data/srd/progression.json use_pools, spell_slots_by_level, pact_slots_by_level",
        "pools": {}, "slots": {level: n for level, n in slots.items() if n}, "missing_features": [],
        "policy": ("Level-1 pools set full on the classFeatures entry that names them; spell slots set "
                   "exactly to the class table; a missing pool feature is noted, not invented."),
    }
    if provenance is not None:
        provenance["use_pools"] = record
    features = character.get("classFeatures") if isinstance(character.get("classFeatures"), list) else []
    for name, pool in pools.items():
        entry = tables.pool_feature(features, name)
        if entry is None:
            record["missing_features"].append(name)
            notes.append(f"{name}: no classFeatures entry of that name; its level-1 use pool "
                         f"({_usage_text(pool.usage())}) is not set")
            continue
        usage = pool.usage()
        record["pools"][entry["name"]] = usage
        if entry.get("usage") != usage:
            notes.append(f"{entry['name']} usage {_usage_text(entry.get('usage'))} -> {_usage_text(usage)} "
                         "(SRD level 1)")
            entry["usage"] = usage
    casting = character.get("spellcasting")
    if not isinstance(casting, dict):
        if record["slots"]:
            notes.append(f"{character.get('class')} level 1 has spell slots {record['slots']}, but the sheet "
                         "has no spellcasting object; slots not set")
        return notes
    current = casting.get("spellSlots") if isinstance(casting.get("spellSlots"), dict) else {}
    # A slot level the sheet does not list counts as none; only a listed level
    # that differs, or a level the table grants, is written.
    target = {level: {"current": n, "max": n} for level, n in slots.items()
              if n or (level in current and current[level] != {"current": 0, "max": 0})}
    changed = [f"{level} {(current.get(level) or {}).get('current', 0)}/{(current.get(level) or {}).get('max', 0)}"
               f" -> {slot['max']}/{slot['max']}" for level, slot in target.items() if current.get(level) != slot]
    if changed:
        casting["spellSlots"] = dict(current, **target)
        notes.append(f"spellSlots {', '.join(changed)} (SRD level 1)")
    return notes



def _normalize_shield_defense(item):
    """A shield's defense is ac_base + ac_bonus (core.nql.genesis). The SRD shield
    is base 2 with no bonus; only a magical shield carries one (#531)."""
    base = item.get("ac_base")
    bonus = item.get("ac_bonus")
    base = base if type(base) is int else 0
    bonus = bonus if type(bonus) is int else 0
    if base < 2:
        # The draft wrote the shield's total as its bonus (base 0 / bonus 2):
        # fold the stated total into base 2 plus whatever remains.
        item["ac_base"] = 2
        item["ac_bonus"] = max(0, base + bonus - 2)
    elif bonus > 0 and item.get("magical") is not True:
        item["ac_bonus"] = 0


def _species_hit_point_bonuses(character, intent=None):
    """The level-1 hit point bonuses a species trait grants, from the SRD
    progression tables' hp_bonuses (data/srd/progression.json): each entry of
    kind "species trait" whose species_key is the character's typed species
    (choices.species_key_for: the creation intent's, or EXC-COST5-1 on a
    supplied sheet), at per_character_level (expected_starting_hit_points runs
    only for a level-1 sheet, so the bonus is that value; never multiplied by
    the authored level, which the schema lets be 1.0). Without a typed species
    no bonus applies; racialTraits names are display only and never read
    here (B1, nql-c0 S2). [(name, bonus)]."""
    from core.leveling import tables, choices as leveling_choices
    key, _ = leveling_choices.species_key_for(character, intent)
    if key is None:
        return []
    out = []
    for entry in tables.tables().get("hp_bonuses") or []:
        if not isinstance(entry, dict):
            continue
        granted = entry.get("granted_by") if isinstance(entry.get("granted_by"), dict) else {}
        per_level = entry.get("per_character_level")
        name = str(entry.get("name", "")).strip()
        if granted.get("kind") != "species trait" or type(per_level) is not int or not name:
            continue
        if granted.get("species_key") == key:
            out.append((name, per_level))
    return out


def expected_starting_hit_points(character, intent=None):
    """SRD 5.2.1 level-1 hit point maximum from the sheet's typed facts, with
    the terms that make it up: the class's hit die maximum from the progression
    tables, the Constitution modifier and Dwarven Toughness (minimum 1). SRD 5.2.1
    has no Tough feat, so a feats entry adds nothing. (None, []) when the sheet
    is not level 1 or its class or Constitution is unknown."""
    if not isinstance(character, dict) or character.get("level") != 1:
        return None, []
    class_name = str(character.get("class", "")).strip()
    die = _level_one_hit_die(class_name)
    abilities = character.get("abilities") if isinstance(character.get("abilities"), dict) else {}
    con = abilities.get("constitution")
    if die is None or type(con) is not int:
        return None, []
    con_mod = (con - 10) // 2
    terms = [f"{class_name} d{die} maximum {die}", f"Constitution {con} ({con_mod:+d})"]
    expected = die + con_mod
    for name, bonus in _species_hit_point_bonuses(character, intent):
        expected += bonus
        terms.append(f"{name} (+{bonus})")
    return max(1, expected), terms


def _apply_species_resistances(character, intent, provenance):
    """#1280: the species' damage resistances from the typed table, added to the sheet (never removing an
    entry). With the creation intent, its picked options count (Draconic Ancestry, Fiendish Legacy); without
    one (a supplied sheet), the canonical species named by race grants its unconditional ones. A live
    interview always passes its intent, so race is never read there."""
    from core.leveling import choices as leveling_choices
    notes = []
    applied = leveling_choices.apply_species_resistances(character, intent)
    for entry in applied:
        if entry["added"]:
            notes.append(f"damageResistances + {', '.join(entry['added'])} (Resistance from {entry['source']})")
    if provenance is not None and applied:
        provenance["species_resistances"] = {"source": "core.leveling.choices.apply_species_resistances",
                                             "grants": copy.deepcopy([e for e in applied if not e.get("untyped")])}
        gaps = [e["untyped"] for e in applied if e.get("untyped")]
        if gaps:
            provenance["species_resistances"]["untyped"] = gaps
    return notes


def startup_mechanics(character, *, provenance=None, faults=None, intent=None):
    """Derive a new character's engine-owned and SRD-derived numbers.

    The level-1 hit point maximum is set exactly to the SRD derivation from
    typed facts: hit die maximum, Constitution, Dwarven Toughness (#532, #570).
    An authored value that differs is overwritten and noted, and current hit
    points start at that maximum. It is set before the engine projection, so
    the projection's status carries the committed maximum (#696). A chosen
    Fighting Style is then recorded as level-up writes it, one classFeatures
    entry "Fighting Style: <name>", so the projection sees it (#569), and its
    level-1 use pools and spell slots come from the class tables (#704). Armor class
    comes from the engine's defense explanation, the same projection every
    later write applies (#531).
    Returns the sheet and the notes of what changed (also logged), which the
    startup reviewer receives as committed facts. When provenance is supplied,
    retain successful projection output even if these scalar notes are empty.
    """
    notes = []
    if not isinstance(character, dict):
        return character, notes
    name = character.get("name", "Unknown")
    expected, terms = expected_starting_hit_points(character, intent)
    if provenance is not None and expected is not None:
        provenance["hit_points"] = {
            "source": "utils.startup_wizard.expected_starting_hit_points",
            "expected_maximum": expected, "terms": terms,
            "policy": "Set exactly to the SRD level-1 derivation; a differing authored value is overwritten and noted.",
        }
    if expected is not None:
        breakdown = " + ".join(terms)
        current_max = character.get("maxHitPoints")
        current = character.get("hitPoints")
        if current_max != expected:
            notes.append(f"maxHitPoints {current_max} -> {expected} (SRD level 1: {breakdown})")
        if current != expected:
            notes.append(f"hitPoints {current} -> {expected} (a new level-1 hero starts at its maximum)")
        character["maxHitPoints"] = expected
        character["hitPoints"] = expected
    notes.extend(_canonicalize_fighting_style(character, provenance))
    notes.extend(_apply_order_grants(character, provenance))
    notes.extend(_apply_species_resistances(character, intent, provenance))
    notes.extend(_level_one_pools_and_slots(character, provenance))
    from core.nql.resources import add_feat_usage as _add_feat_usage
    for _feat in _add_feat_usage(character):
        # #891: a feat with its own use (Magic Initiate) starts full.
        notes.append(f"{_feat} usage set full (SRD 5.2.1 feat use)")
    from core.nql import armor_class, startup_rows, stats
    # NUM-H3c: exact-name catalog rows (HQ4), then the hand rule's carried rows
    # unequipped, before the projection reads the equipment.
    typed, untyped = startup_rows.type_catalog_rows(character, filled=notes)
    notes.extend(startup_rows.release_carried(character, armor_class.PROJECTION_LOCATION))
    projection = armor_class.project(character)
    if provenance is not None:
        provenance["engine_projection"] = {
            "source": "core.nql.armor_class.project",
            "applied": projection.applied and not projection.gaps,
            "reason": _reason_first_line(projection.reason),
            "gaps": copy.deepcopy(projection.gaps),
        }
    if projection.applied and projection.gaps:
        # Equipment the engine could not model (an equipped armor without
        # ac_base, an unknown category): the written armorClass stands until
        # the first later write types the entries and projects (T051).
        warning(f"[Startup Mechanics] {name}: armorClass left as written: {projection.gaps}",
                category="character_validation")
    elif projection.applied:
        if provenance is not None:
            # Successful projection writes these even when AC/HP do not change.
            # Preserve the actual engine status, not an author-provided claim.
            provenance["engine_projection"].update({
                "armorClass": projection.armor_class,
                "equipment_effects": {
                    "selector": {"target": armor_class.AC_TARGET},
                    "entries": copy.deepcopy([
                        e for e in projection.sheet.get("equipment_effects") or []
                        if isinstance(e, dict) and e.get("target") == armor_class.AC_TARGET
                    ]),
                },
                "status": stats.review_status(projection.status),
                # The engine's own derived fields on the projected sheet (#682): the
                # engine writes them, so they are never an author change.
                "engine_owned_fields": [f for f in stats.DERIVED_FIELDS if f in projection.sheet],
            })
        if projection.changed:
            parts = [f"{e.get('source')} {e.get('value'):+d}" if e.get("type") == "bonus" else f"{e.get('source')} {e.get('value')}"
                     for e in projection.sheet.get("equipment_effects") or []
                     if isinstance(e, dict) and e.get("target") == armor_class.AC_TARGET and type(e.get("value")) is int]
            notes.append(f"armorClass {projection.previous_armor_class} -> {projection.armor_class} "
                         f"(engine defense: {', '.join(parts) or 'unarmored'})")
        character = projection.sheet
    else:
        warning(f"[Startup Mechanics] {name}: armorClass left as written: {projection.reason}",
                category="character_validation")
    _startup_attack_rows(character, name, typed, untyped, provenance, faults)
    for note in notes:
        info(f"[Startup Mechanics] {name}: {note}", category="character_validation")
    return character, notes


def _reason_first_line(reason):
    """D-PKG-9: an engine error's first line, a structural split, never a character cut, for the
    provenance fields the author and reviewer read; the warning log keeps the whole text."""
    return (reason.splitlines() or [""])[0] if isinstance(reason, str) else reason


def _startup_attack_rows(character, name, typed, untyped, provenance, faults):
    """The startup rows step, one copy for startup_mechanics and the creation-time reissue: the engine's
    attack rows merged onto the sheet in place, and their report written to provenance["engine_rows"]
    (a reissue rewrites it). An engine fault is appended to ``faults`` when a list is given."""
    from core.nql import armor_class, startup_rows
    # NUM-H3c: attack rows from the engine's grants; the author's rows stay
    # when the engine is unavailable.
    not_usable_now = []
    rows, with_items, reason = startup_rows.attack_rows(character, armor_class.PROJECTION_LOCATION,
                                                        not_usable_now=not_usable_now, faults=faults,
                                                        on_timeout="raise")
    report = {"source": "core.nql.startup_rows", "typed_equipment": typed, "untyped_equipment": untyped,
              "item_rows": with_items}
    if rows is None:
        report["reason"] = _reason_first_line(reason)
        warning(f"[Startup Mechanics] {name}: attack rows left as written: {reason}", category="character_validation")
    else:
        report.update(startup_rows.merge_attack_rows(character, rows, with_items))
        report["not_usable_now"] = not_usable_now
    if provenance is not None:
        provenance["engine_rows"] = report


def validate_character_with_recovery(character_data, mechanics=True):
    """Enhanced validation with automatic error recovery and detailed reporting"""
    try:
        schema = safe_json_load("schemas/char_schema.json")
        if not schema:
            return False, "Could not load character schema"
        
        # First try to auto-fix common issues
        character_data = auto_fix_character_data(character_data)
        
        # Validate the character data
        validate(character_data, schema)
        if not mechanics:
            return True, None
        from utils.startup_mechanics import validate_startup_mechanics
        return validate_startup_mechanics(character_data)
        
    except ValidationError as e:
        # Provide detailed error information
        error_path = " -> ".join(str(x) for x in e.absolute_path) if e.absolute_path else "root"
        detailed_error = f"Field '{error_path}': {e.message}"
        return False, detailed_error
    except Exception as e:
        return False, f"Validation error: {str(e)}"

def auto_fix_character_data(character_data):
    """Automatically fix common character data validation issues"""
    if not isinstance(character_data, dict):
        return character_data

    character_data, _ = repair_startup_character_sheet(character_data)

    # Fix equipment ac_base values that are too low
    if "equipment" in character_data and isinstance(character_data["equipment"], list):
        for item in character_data["equipment"]:
            if isinstance(item, dict) and ("ac_base" in item or item.get("armor_category") == "shield"):
                # Shield should have ac_base of 2, armor should be 10+
                if item.get("armor_category") == "shield":
                    _normalize_shield_defense(item)
                elif item.get("armor_category") in ["light", "medium", "heavy"] and item.get("ac_base", 0) < 10:
                    # Set minimum armor AC based on type
                    if item.get("armor_category") == "light":
                        item["ac_base"] = 11  # Leather armor
                    elif item.get("armor_category") == "medium":
                        item["ac_base"] = 14  # Hide armor
                    elif item.get("armor_category") == "heavy":
                        item["ac_base"] = 16  # Chain mail
    
    # Fix proficiency bonus for level 1 characters
    if character_data.get("level") == 1 and character_data.get("proficiencyBonus", 0) != 2:
        character_data["proficiencyBonus"] = 2
    
    # Ensure required numeric fields have valid values
    numeric_mins = {
        "hitPoints": 1,
        "maxHitPoints": 1,
        "armorClass": 10,
        "speed": 5
    }
    
    for field, min_val in numeric_mins.items():
        if field in character_data and character_data[field] < min_val:
            character_data[field] = min_val
    
    return character_data

# ===== FILE OPERATIONS =====

def _emit_startup_phase(phase):
    """Use the shared marker stream without importing main or a web surface."""
    print("STARTUP_MARKER: " + json.dumps({"phase": phase}, ensure_ascii=True))


@contextmanager
def _startup_commit_guard(scope):
    with scope.lock:
        from utils.capture.live_provider_call import LiveProviderSuperseded
        if scope.is_superseded():
            raise LiveProviderSuperseded("startup publication superseded")
        yield


@contextmanager
def _startup_operation(live_scope=None):
    from utils.capture.live_provider_call import (
        get_live_turn_scope, open_live_turn_scope, finish_live_turn_scope,
    )
    scope = live_scope or get_live_turn_scope()
    owned = scope is None
    if owned:
        scope = open_live_turn_scope()
    try:
        yield scope
    finally:
        if owned:
            finish_live_turn_scope(scope)


def _startup_write_wait(scope, detail):
    from utils.capture.live_provider_call import _interruptible_wait, drain_live_saves
    # A completed per-file boundary can service Save without ending the build.
    drain_live_saves(scope)
    warning(f"Startup write remains pending: {detail}", category="startup")
    _interruptible_wait(1.0, scope,
                        "Still saving your character setup; your choices are retained.",
                        display_status)


def save_character_to_module(character_data, module_name, *, live_scope=None, preserve_existing=False):
    """Publish one canonical root sheet, never replace a different identity."""
    from utils.file_operations import atomic_writer
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop
    with _startup_operation(live_scope) as scope:
        _emit_startup_phase("startup_character_commit")
        data = copy.deepcopy(character_data)
        if not preserve_existing:
            data, _ = repair_startup_character_sheet(data)
            validate(data, safe_json_load("schemas/char_schema.json"))
        path_manager = ModulePathManager(module_name)
        char_file = path_manager.get_character_unified_path(data['name'])
        os.makedirs(os.path.dirname(char_file), exist_ok=True)
        guard = lambda: _startup_commit_guard(scope)
        acquired = False
        try:
            atomic_writer.acquire_lock(char_file, commit_guard=guard)
            acquired = True
            if os.path.exists(char_file):
                # Equality is values, not prose or a digest. Existing sheets do
                # not receive defaults; an interrupted equal write just resumes.
                if safe_json_load(char_file) != data:
                    raise FileExistsError(f"A different character already exists at {char_file}")
                return True
            if not safe_write_json(char_file, data, acquire_lock=False, commit_guard=guard):
                return False
            return safe_json_load(char_file) == data
        except (LiveProviderSuperseded, FileExistsError, ReadOnlySaveStop):
            raise
        except Exception as exc:
            warning(f"Character publication pending: {exc}", category="startup")
            return False
        finally:
            if acquired:
                atomic_writer.release_lock(char_file)


def _resolve_startup_location(module_name, candidate):
    """Resolve exact area/location IDs from this installed adventure."""
    if not isinstance(candidate, dict):
        return None
    module_data = load_module_for_ai_analysis(module_name) or {}
    area = module_data.get("areas", {}).get(candidate.get("areaId"))
    if not isinstance(area, dict):
        return None
    locations = area.get("locations", [])
    if isinstance(locations, dict):
        locations = list(locations.values())
    location = next((item for item in locations if isinstance(item, dict)
                     and item.get("locationId") == candidate.get("locationId")), None)
    if location is None or not area.get("areaName") or not location.get("name"):
        return None
    return dict(candidate, areaName=area["areaName"], locationName=location["name"])


def _startup_location_choices(module_data):
    """The installed module's places as typed ids (#1270): the list a T093
    correction chooses from, and the fall-forward start (D-1270-2): the first
    location of the plot's first area, else of the first area by id."""
    choices = []
    areas = module_data.get("areas") or {}
    for area_id in sorted(areas):
        area = areas[area_id]
        if not isinstance(area, dict) or not area.get("areaName"):
            continue
        locations = area.get("locations", [])
        if isinstance(locations, dict):
            locations = list(locations.values())
        for location in locations:
            if isinstance(location, dict) and location.get("locationId") and location.get("name"):
                choices.append({"areaId": area_id, "areaName": area["areaName"],
                                "locationId": location["locationId"], "locationName": location["name"]})
    points = (module_data.get("plot") or {}).get("plotPoints") or []
    plot_area = points[0].get("location") if points and isinstance(points[0], dict) else None
    start = next((choice for choice in choices if choice["areaId"] == plot_area),
                 choices[0] if choices else None)
    return choices, start


def update_party_tracker(module_name, character_name, *, live_scope=None, starting_location=None):
    """Commit the selected identity and a real location through the shared writer."""
    with _startup_operation(live_scope) as scope:
        _emit_startup_phase("startup_party_commit")
        party_data = safe_json_load("party_tracker.json") or {}
        same_module = party_data.get("module") == module_name
        if not same_module:
            # Another module's save (its player file missing, or a reused headless
            # folder): start from what Reset leaves, never its calendar, events,
            # combat, companions or quests (#1283, D-1283-1). Compared by module id.
            party_data = {}
        world = copy.deepcopy(party_data.get("worldConditions") or {})
        current = {
            "areaId": world.get("currentAreaId"), "locationId": world.get("currentLocationId"),
            "areaName": world.get("currentArea"), "locationName": world.get("currentLocation"),
            "weather": world.get("weather"), "politicalClimate": world.get("politicalClimate"),
        }
        location = _resolve_startup_location(module_name, starting_location)
        if location is None and same_module:
            location = _resolve_startup_location(module_name, current)
        if location is None:
            location = get_ai_starting_location({"moduleName": module_name}, live_scope=scope)

        defaults = {
            "year": 1492, "month": "Springmonth", "day": 1, "time": "09:00:00",
            "season": "Spring", "dayNightCycle": "Day", "moonPhase": "New Moon",
            "majorEventsUnderway": [], "activeEncounter": "", "activeCombatEncounter": "",
            "weatherConditions": "",
            # A missing weather or politicalClimate reads as unknown, never
            # as a schema failure on a same-module resume (#576).
            "weather": "", "politicalClimate": "",
        }
        for key, value in defaults.items():
            world.setdefault(key, value)
        world.update({
            "currentLocation": location["locationName"], "currentLocationId": location["locationId"],
            "currentArea": location["areaName"], "currentAreaId": location["areaId"],
        })
        for key in ("weather", "politicalClimate"):
            # A built location's own value wins; otherwise the tracker keeps its own.
            if location.get(key):
                world[key] = location[key]
        party_data["module"] = module_name
        party_data["partyMembers"] = [character_name]
        party_data.setdefault("partyNPCs", [])
        party_data["worldConditions"] = world
        validate(party_data, safe_json_load("schemas/party_schema.json"))
        success = safe_write_json("party_tracker.json", party_data,
                                  commit_guard=lambda: _startup_commit_guard(scope))
        return success and safe_json_load("party_tracker.json") == party_data


def _startup_build_ready(module_name, character):
    if not isinstance(character, dict) or not character.get("name"):
        return False
    path = ModulePathManager(module_name).get_character_unified_path(character["name"])
    sheet = safe_json_load(path)
    party = safe_json_load("party_tracker.json") or {}
    if sheet != character or party.get("module") != module_name:
        return False
    if party.get("partyMembers") != [character["name"]]:
        return False
    world = party.get("worldConditions") or {}
    if _resolve_startup_location(module_name, {
        "areaId": world.get("currentAreaId"), "locationId": world.get("currentLocationId"),
    }) is None:
        return False
    try:
        validate(party, safe_json_load("schemas/party_schema.json"))
    except ValidationError:
        return False
    return True


def _commit_startup_build(conversation, module, character, *, live_scope, preserve_existing=False):
    """Resume approved per-file work; no scene is narrated before disk is ready."""
    module_name = module["name"]
    while not save_character_to_module(character, module_name, live_scope=live_scope,
                                       preserve_existing=preserve_existing):
        _startup_write_wait(live_scope, "character file")
    path = ModulePathManager(module_name).get_character_unified_path(character["name"])
    _set_startup_progress(conversation, live_scope=live_scope, phase="character_saved",
                          candidate=character, character_path=path)
    progress = _startup_progress(conversation)
    location = _resolve_startup_location(module_name, progress.get("location"))
    if location is None:
        location = get_ai_starting_location({"moduleName": module_name}, live_scope=live_scope)
        _set_startup_progress(conversation, live_scope=live_scope, location=location)
    while True:
        if update_party_tracker(module_name, character["name"], live_scope=live_scope,
                                starting_location=location) and _startup_build_ready(module_name, character):
            break
        _startup_write_wait(live_scope, "party tracker and starting location")
    _set_startup_progress(conversation, live_scope=live_scope, phase="ready")

# ===== CONVERSATION MANAGEMENT =====

def initialize_startup_conversation():
    """Retain old history and versioned progress across engine restarts."""
    conversation = safe_json_load(STARTUP_CONVERSATION_FILE)
    if isinstance(conversation, list):
        return conversation
    conversation = [{
        "role": "system",
        "content": "Guide the player through adventure selection and character creation. "
                   "Do not claim saved state without committed facts.",
    }]
    _set_startup_progress(conversation, phase="module_selection")
    return conversation

def _startup_configuration_handback(exc, provider, revision, scope):
    from utils.startup_provider_recovery import (
        configuration_required_message, notify_configuration_saved,
        wait_for_configuration,
    )
    from utils.capture.live_provider_call import LiveProviderSuperseded, _safe_emit
    from utils.provider_gateway import gateway

    # #1711: with the operator's gateway there is no Settings to save; the
    # bounded pause keeps the input and the next message retries.
    if gateway() is not None:
        return False
    message = configuration_required_message(exc)
    if message is None:
        return False
    _emit_startup_phase("startup_configuration_required")
    # Web Settings stays usable while the normal command row remains busy.
    # Console mode uses its existing input owner for an explicit retry/cancel.
    def emit(text):
        status_manager.update_status(text, True)
    _safe_emit(emit, message)
    if not web_mode:
        while True:
            if scope.is_superseded():
                raise LiveProviderSuperseded("startup configuration wait superseded")
            answer = input("\nAfter updating provider configuration, type retry, or cancel: ").strip().lower()
            if answer == "cancel":
                raise StartupCancelled()
            if answer == "retry":
                notify_configuration_saved(provider)
                break
    wait_for_configuration(provider, revision, scope, message, emit)
    return True


def _startup_provider_pause(player_message, scope, line=None):
    """The bounded startup attempts all failed (#1267): one plain line, then wait
    for the player's next input, which retries. The setup choices already saved
    stay as they are. Load, Reset or Exit (web) and Ctrl+C or end of input
    (console) stop setup as before. ``line``: the player's line this call was to
    answer ("" for none yet, None where no talk waits); any other line sent now
    is raised as StartupNewLine, so the talk answers that one (#2577)."""
    from utils.capture.live_provider_call import LiveProviderSuperseded

    from utils.player_notice import show_player_notice

    status_ready()
    # An operational notice, not the DM's voice (#1511).
    show_player_notice((player_message or (
        "The AI provider did not answer, so character setup is waiting.")) +
        " Your setup choices are kept. Send any message to try again.", padded=True)
    if line:
        # #2577: the line is back in the box, as after a lost turn; one Send tries it again. A terminal has no box.
        from web.shared_state import emit_player_output

        emit_player_output({"type": "input_suggestion", "channel": "input_suggestion", "content": line,
                            "reason": "lost_words"})
    try:
        said = ""
        while not said:
            said = input("\nYour response: ").strip()
    except (EOFError, KeyboardInterrupt):
        raise StartupCancelled() from None
    if scope.is_superseded():
        raise LiveProviderSuperseded("startup provider wait superseded")
    # #2090: the player's answer starts a fresh call budget, as a combat input
    # does (#1468). Otherwise the pause repeats unsent once the turn's calls
    # are spent.
    scope.renew_generation_budget("startup_pause")
    if line is not None and said != line:
        raise StartupNewLine(said)


def _startup_provider_failure(exc, failures, scope, pending, wait=None, line=None):
    """One completed startup provider error (#1267); returns the count to carry.

    Transient requests reissue inside the shared transport, so this sees a
    completed error. It keeps the play turn's bound (utils/provider_errors);
    the caller resends its request with one correction note, replaced on each
    failure, never added to. A refused request (HTTP 400) keeps that automatic
    correction inside the bound; an account refusal (quota, key, model access)
    asks the player at once. At the bound the player is told once and their
    next input retries (0 is returned). ``wait`` ({taskId, provider,
    startedAt}) lets the web show the retry wait (#1271). ``line``: see
    _startup_provider_pause."""
    from utils.capture.live_provider_call import _interruptible_wait
    from utils.provider_errors import (
        PROVIDER_MAX_FAILURES, _provider_error_chain, _provider_error_status,
        classify_provider_error, connection_give_up_line, outage_line, provider_failure_policy, provider_retry_delay,
    )

    envelope = getattr(exc, "envelope", None) or {}
    if envelope.get("outage") is True:
        # #2577: every try of this call found the provider unavailable (7 tries, some 27 s with the
        # count on the page). Another round would lock the box for minutes: say it, give the box back.
        unavailable = outage_line(envelope.get("connection_class"), envelope.get("provider"))
        if unavailable:
            _startup_provider_pause(unavailable, scope, line)
            return 0
    failures += 1
    classification = classify_provider_error(exc)
    if classification["category"] in ("content_declined", "not_answered"):
        # #2046: the wizard keeps its own bounded loop and pause line for
        # these (its tasks get no quiet retry in the send layer).
        classification = dict(classification, category="unclassified", retryable=True,
                              player_message=None, retry_notice=None)
    decision = provider_failure_policy(classification, failures, True)
    if classification["category"] == "turn_call_ceiling":
        # #2090: an outage that used up the turn's tries ends on its own reason.
        decision["player_message"] = (outage_line(envelope.get("tries_met"), envelope.get("provider"))
                                      or decision["player_message"])
    elif classification["category"] == "reissue_limit" and envelope.get("connection_class") == "no_answer":
        decision["player_message"] = outage_line("no_answer", envelope.get("provider")) or decision["player_message"]
    # Reading diagnostic fields must not change the retry or pause.
    try:
        kind = classification["category"]
        statuses = (_provider_error_status(error) for error in _provider_error_chain(exc))
        status = next((value for value in statuses if type(value) is int and 100 <= value <= 599), None)
    except Exception:
        kind = "unknown"
        status = None
    warning(f"Startup provider attempt {failures}/{PROVIDER_MAX_FAILURES} failed: "
            f"kind={kind} status={status}", category="startup")
    if failures >= PROVIDER_MAX_FAILURES or (
            decision["stop"] and classification["category"] != "bad_request"):
        message = decision["player_message"]
        provider = classification.get("provider") or (wait or {}).get("provider")
        if str(provider or "").lower() == "lmstudio":
            category = classification["category"]
            if category == "bad_request":
                message = "Your local model server refused that request as malformed."
            elif category in ("reissue_limit", "turn_call_ceiling"):
                if category == "turn_call_ceiling":
                    reason = envelope.get("tries_met")
                else:
                    reason = classification.get("connection_class")
                message = pending
                if reason in ("no_answer", "no_connection"):
                    message = connection_give_up_line(reason, provider)
        _startup_provider_pause(message, scope, line)
        return 0
    # Every retry waits provider_retry_delay, not decision["delay"]: the play turn
    # waits 0 for an unclassified error, and #1267 is a repeating one.
    delay = provider_retry_delay(failures - 1)
    if wait is not None:
        _publish_startup_wait(wait, failures + 1, PROVIDER_MAX_FAILURES, delay)
    _interruptible_wait(delay, scope, pending, display_status)
    return failures


def _publish_startup_wait(wait, attempt, max_attempts, delay):
    """The web's typed record of a bounded startup retry wait (#1271). Wait-only:
    console and headless text are unchanged. ``attempt`` is the next one."""
    import time

    try:
        from core.managers.status_manager import status_manager
        from utils.capture.live_provider_call import wait_purpose
        from utils.provider_errors import provider_display_name

        status_manager.publish_wait({
            "purpose": wait_purpose(wait.get("taskId"), wait.get("purpose")),
            "taskId": wait.get("taskId"),
            "provider": wait.get("provider"),
            "providerName": provider_display_name(wait.get("provider")),
            "attempt": attempt,
            "maxAttempts": max_attempts,
            "startedAt": wait.get("startedAt"),
            "phase": None,
            "lastActivityAt": None,
            "retryUntil": time.monotonic() + delay,
        })
    except Exception:
        pass  # presentational only


@contextmanager
def _setup_request(scope, *, owned=None):
    """Offer the input owner this exact setup wait, including its retries."""
    from contextlib import nullcontext
    from utils.capture.live_provider_call import finish_live_turn_scope
    try:
        with getattr(sys.stdin, "setup_request", nullcontext)(scope):
            yield
    finally:
        if owned:
            finish_live_turn_scope(scope)
        if owned is not None:
            status_ready()


def get_ai_response(conversation, response_format=None, *, persist_response=True, live_scope=None,
                    startup_phase="startup_interview", task_id="T092", on_cut="pause", local_asked=None,
                    sent_by=None, line=None):
    """Run T092 (author) or T124 (whole review) through shared cancellable transport.

    The borrowed scope stays open. local_asked: the typed asks of the last published reply (#2090 RA1), passed on only
    when this attempt's provider is Local/Custom; on any other provider the request is as without it. sent_by: a dict
    given the provider of the attempt whose reply is returned (#2090: what that one reply came from). line: the
    player's line this call is to answer; another one sent after a failure is raised as StartupNewLine (#2577).
    """
    from utils.capture.live_provider_call import (
        LiveProviderSuperseded, open_live_turn_scope,
    )
    from utils.transient_filesystem import ReadOnlySaveStop
    from model_config import get_provider
    from utils.startup_provider_recovery import configuration_revision

    owned = live_scope is None
    scope = open_live_turn_scope() if owned else live_scope
    profiles = {
        "openai": config.DM_MAIN_GPT52_NONE,
        "claude": config.DM_MAIN_GPT52_NONE,  # #1289: the OpenAI request policy
        "gemini": config.DM_MAIN_GEMINI_PRO_LOW,
        "lmstudio": config.DM_MAIN_LMSTUDIO,
        "legacy": config.DM_MAIN_LEGACY,
    }

    request_messages = copy.deepcopy(conversation)
    failures = 0
    import time
    started = time.monotonic()  # the player's wait, for #1271
    error_note = []  # the one correction note after a failed attempt (#1267)
    _emit_startup_phase(startup_phase)
    status_processing_ai()
    with _setup_request(scope, owned=owned):
        while True:
            if scope.is_superseded():
                raise LiveProviderSuperseded("startup request superseded")
            try:
                provider = get_provider()
                main_cfg = profiles[provider]
                revision = configuration_revision(provider)
                asked = ({"_local_asked": [a for a in local_asked if isinstance(a, str)]}
                         if provider == "lmstudio" and isinstance(local_asked, list) and local_asked else {})
                response = capture_and_fanout(
                    task_id, api_client.create_completion,
                    _request_provider=provider, _live_selected="required",
                    _detached_scope=scope,
                    # #1422 F2: the adventure menu is not character setup.
                    _wait_purpose=("adventure_choice" if startup_phase == "startup_module_selection" else None),
                    messages=copy.deepcopy(request_messages + error_note),
                    model=main_cfg["model"], temperature=0.7,
                    response_format=response_format,
                    **asked,
                    **{k: v for k, v in main_cfg.items() if k != "model"},
                )
                if getattr(response.choices[0], "finish_reason", None) == "length":
                    # #2090: cut at the provider's limit, by the typed field only; never shown or stored.
                    raise StartupReplyCut("The provider's reply was cut at its length limit")
                content = response.choices[0].message.content
                if not isinstance(content, str) or not content.strip():
                    raise StartupNoUsableReply()
                content = content.strip()
                if scope.is_superseded():
                    raise LiveProviderSuperseded("startup response superseded")
                if persist_response:
                    conversation.append({"role": "assistant", "content": content})
                    save_startup_conversation(conversation, live_scope=scope)
                if isinstance(sent_by, dict):
                    sent_by["provider"] = provider
                return content
            except (LiveProviderSuperseded, ReadOnlySaveStop):
                raise
            except (StartupCancelled, KeyboardInterrupt, EOFError):
                raise
            except StartupReplyCut:
                if on_cut == "raise":
                    raise  # the caller counts it among its own tries
                _startup_provider_pause(None, scope, line)  # the approved provider notice; the next message retries
                _emit_startup_phase(startup_phase)
                status_processing_ai()
            except Exception as exc:
                if _startup_configuration_handback(exc, provider, revision, scope):
                    _emit_startup_phase(startup_phase)
                    status_processing_ai()
                    continue
                from utils.provider_errors import typed_failure_summary

                # #2280: the failure's typed summary, never the error's own text.
                error_note = [{"role": "system", "content": (
                    f"The previous startup request did not complete correctly: {typed_failure_summary(exc)}. "
                    "Retain the player choices and return the requested response."
                )}]
                failures = _startup_provider_failure(
                    exc, failures, scope, "Character setup is still pending; your choices are retained.",
                    {"taskId": task_id, "provider": provider, "startedAt": started}, line)
                if not failures:
                    _emit_startup_phase(startup_phase)
                    status_processing_ai()


def save_startup_conversation(conversation, *, live_scope=None):
    """Persist accepted setup progress without abandoning it on contention."""
    with _startup_operation(live_scope) as scope:
        _emit_startup_phase("startup_checkpoint_commit")
        while not safe_write_json(STARTUP_CONVERSATION_FILE, conversation,
                                  commit_guard=lambda: _startup_commit_guard(scope)):
            _startup_write_wait(scope, "startup conversation")
    return True

def cleanup_startup_conversation():
    """Remove startup conversation file after completion"""
    try:
        if os.path.exists(STARTUP_CONVERSATION_FILE):
            # Archive it instead of deleting (for debugging)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            archive_name = f"startup_conversation_archive_{timestamp}.json"
            shutil.move(STARTUP_CONVERSATION_FILE, archive_name)
    except Exception as exc:
        warning(f"Completed startup history could not be archived: {exc}", category="startup")

# ===== AI STARTING LOCATION DETECTION =====

def _validate_starting_location(candidate):
    """Parse all six fields; membership is checked against the installed module."""
    if isinstance(candidate, str):
        try:
            candidate = json.loads(candidate)
        except ValueError:
            return None
    if type(candidate) is not dict or set(candidate) != set(STARTING_LOCATION_FIELDS):
        return None

    validated = {}
    for field in STARTING_LOCATION_FIELDS:
        value = candidate[field]
        if type(value) is not str or not value.strip():
            return None
        validated[field] = value.strip()
    return validated


def _declared_starting_location(module_name):
    """The entry the module declares (module_declaration.json, chosen as the
    entry when it was built), resolved against its files, with the weather
    and political climate the module was built with. None when it declares
    no entry, the entry does not resolve, or the module has no built weather
    and political climate (T093 then supplies them, as before)."""
    from utils import roster_conversion

    path_manager = ModulePathManager(module_name)
    start = roster_conversion.declared_start(path_manager.module_dir)
    location = _resolve_startup_location(module_name, start)
    if location is None:
        return None
    built = safe_json_load(os.path.join(path_manager.module_dir, "party_tracker_BU.json")) or {}
    built = built.get("worldConditions") if isinstance(built, dict) else None
    built = built if isinstance(built, dict) else {}
    # Empty conditions mean not built: T093 supplies them (#1478).
    if not all(isinstance(built.get(key), str) and built.get(key).strip()
               for key in ("weather", "politicalClimate")):
        return None
    return dict(location, weather=built["weather"], politicalClimate=built["politicalClimate"])


def get_ai_starting_location(module, request_provider=None, *, live_scope=None):
    """The module's declared entry if it has one; otherwise have T093 choose an
    entry from the installed module; never invent IDs."""
    declared = _declared_starting_location(module["moduleName"])
    if declared is not None:
        info(f"Starting at {module['moduleName']}'s declared entry "
             f"{declared['areaId']}/{declared['locationId']}", category="startup")
        return declared
    from model_config import get_provider
    from utils.startup_provider_recovery import configuration_revision
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    provider = request_provider or get_provider()
    profiles = {
        "openai": config.MINI_UTIL_GPT54MINI_NONE,
        "claude": config.MINI_UTIL_GPT54MINI_NONE,  # #1289: the OpenAI request policy
        "gemini": config.MINI_UTIL_GEMINI_FLASH_LOW,
        "lmstudio": config.MINI_UTIL_LMSTUDIO,
    }
    mini_cfg = profiles.get(provider, config.MINI_UTIL_LEGACY)
    module_name = module["moduleName"]
    with _startup_operation(live_scope) as scope, _setup_request(scope):
        _emit_startup_phase("startup_location")
        module_data = load_module_for_ai_analysis(module_name)
        choices, fall_forward = _startup_location_choices(module_data or {})
        messages = [{"role": "user", "content": (
            "Analyze this installed adventure's plot and areas to choose its intended "
            "starting location for the player's new adventure. Use actual areaId and "
            "locationId values from this module only. Do not guess an ID or substitute "
            "a generic starting area. Choose appropriate initial weather and political "
            "climate. Use standard ASCII characters. Return only a JSON object with "
            "exactly six nonempty string fields: areaId, areaName, locationId, "
            "locationName, weather, politicalClimate. This is a location proposal, "
            "not evidence that the party has arrived.\nMODULE DATA:\n"
            + json.dumps(module_data, ensure_ascii=True)
        )}]
        failures = 0
        import time
        started = time.monotonic()  # the player's wait, for #1271
        error_note = []  # the one correction note after a failed attempt (#1267)
        # The latest rejected proposal and the typed choices (#1270): replaced
        # each round, kept across a provider error, never accumulated.
        correction_note = []
        invalid = 0
        rejected = []
        while True:
            try:
                revision = configuration_revision(provider)
                response = capture_and_fanout(
                    "T093", api_client.create_completion,
                    _request_provider=provider, _live_selected="required",
                    _detached_scope=scope,
                    messages=copy.deepcopy(messages + correction_note + error_note),
                    model=mini_cfg["model"], temperature=0.7, response_format=None,
                    **{key: value for key, value in mini_cfg.items() if key != "model"},
                )
                if scope.is_superseded():
                    raise LiveProviderSuperseded("Startup location superseded")
                raw = response.choices[0].message.content or ""
                try:
                    # #2608: in the form safe_json_load reads, or the saved tracker never reads back equal.
                    candidate = sanitize_dict(_validate_starting_location(extract_json_object(sanitize_json_string(raw))))
                except (ValueError, TypeError):
                    candidate = None
                location = _resolve_startup_location(module_name, candidate)
                if location is not None:
                    return location
                error_note = []
                invalid += 1
                rejected.append([candidate.get("areaId"), candidate.get("locationId")]
                                if isinstance(candidate, dict) else "unparseable")
                if invalid >= STARTUP_LOCATION_REJECTION_LIMIT:
                    location = _resolve_startup_location(
                        module_name, fall_forward and dict(fall_forward, weather="", politicalClimate=""))
                    if location is not None:
                        warning(f"T093 proposals rejected {invalid} times ({rejected}); starting at "
                                f"{location['areaId']}/{location['locationId']}", category="startup")
                        from utils.player_notice import show_player_notice

                        # An operational notice, not the DM's voice (#1511).
                        show_player_notice("The AI could not settle on a starting location, so your "
                                           f"adventure begins where the story starts: {location['locationName']} "
                                           f"in {location['areaName']}.", padded=True)
                        return location
                    # No place in this module resolves: wait for the player, then 4 fresh rounds.
                    _startup_provider_pause(
                        "The AI could not find a starting location in this adventure, so setup is waiting.", scope)
                    invalid, rejected, correction_note = 0, [], []
                    _emit_startup_phase("startup_location")
                    status_processing_ai()
                    continue
                correction_note = [{"role": "system", "content": (
                    "The rejected response is incomplete or its IDs do not resolve in "
                    "the selected module. No location has been committed. Return all six "
                    "fields for one of these actual locations. Rejected response: "
                    + raw + "\nLOCATIONS:\n" + json.dumps(choices, ensure_ascii=True)
                )}]
            except (LiveProviderSuperseded, ReadOnlySaveStop):
                raise
            except (StartupCancelled, KeyboardInterrupt, EOFError):
                raise
            except Exception as exc:
                if _startup_configuration_handback(exc, provider, revision, scope):
                    provider = get_provider()
                    mini_cfg = profiles.get(provider, config.MINI_UTIL_LEGACY)
                    _emit_startup_phase("startup_location")
                    status_processing_ai()
                    continue
                from utils.provider_errors import typed_failure_summary

                # #2280: the failure's typed summary, never the error's own text.
                error_note = [{"role": "system", "content": (
                    f"The last location request failed: {typed_failure_summary(exc)}. Retain the task and "
                    "return a complete grounded proposal."
                )}]
                failures = _startup_provider_failure(
                    exc, failures, scope, "Still determining the adventure's starting location.",
                    {"taskId": "T093", "provider": provider, "startedAt": started})
                if not failures:
                    _emit_startup_phase("startup_location")
                    status_processing_ai()

def load_module_for_ai_analysis(module_name):
    """Load module data for AI analysis"""
    try:
        module_data = {"module_name": module_name, "areas": {}, "plot": {}}
        module_path = f"modules/{module_name}"
        
        # Load module plot
        plot_file = f"{module_path}/module_plot.json"
        if os.path.exists(plot_file):
            from utils.quest_leads import strip
            module_data["plot"] = strip(safe_json_load(plot_file))  # author-only, never in T093
        
        # Load all area files
        areas_path = f"{module_path}/areas"
        if os.path.exists(areas_path):
            for area_file in os.listdir(areas_path):
                if area_file.endswith('.json') and not area_file.endswith('_BU.json'):
                    area_path = f"{areas_path}/{area_file}"
                    area_data = safe_json_load(area_path)
                    if area_data:
                        area_id = area_data.get('areaId', area_file.replace('.json', ''))
                        module_data["areas"][area_id] = area_data
        
        return module_data
        
    except Exception as e:
        print(f"Error loading module for AI analysis: {e}")
        return None


# ===== MAIN EXECUTION =====

if __name__ == "__main__":
    # Test the startup wizard
    if startup_required():
        try:
            success = run_startup_sequence()
        except StartupCancelled:
            pass  # Shared runner already acknowledged the intentional pause.
        else:
            if success:
                _say("Dungeon Master: Startup wizard completed successfully!")
            else:
                print("Error: Startup wizard failed or was cancelled.")
    else:
        _say("Dungeon Master: Character and module already configured. No setup needed.")
