# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Combat Manager
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

# ============================================================================
# COMBAT_MANAGER.PY - TURN-BASED COMBAT SYSTEM
# ============================================================================
#
# ARCHITECTURE ROLE: Game Systems Layer - Combat Management
#
# This module provides comprehensive turn-based combat management for the 5th edition
# Dungeon Master system, implementing AI-driven combat encounters with full rule
# compliance and intelligent resource tracking.
#
# KEY RESPONSIBILITIES:
# - Turn-based combat orchestration with initiative order management
# - AI-powered combat decision making for NPCs and monsters
# - Combat state validation and rule compliance verification
# - Experience point calculation and reward distribution
# - Combat logging and debugging support with per-encounter directories
# - Real-time combat status display and resource tracking
# - Preroll dice caching system to prevent AI manipulation
#

"""
Combat Manager Module for NeverEndingQuest

Handles combat encounters between players, NPCs, and monsters.

Features:
- Manages turn-based combat with initiative order
- Processes player actions and AI responses
- Generates combat summaries and experience rewards
- Maintains combat logs for debugging and analysis
- Round-based preroll caching to ensure dice consistency
- Real-time combat state display with dynamic resource tracking

Combat Logging System:
- Creates per-encounter logs in the combat_logs/{encounter_id}/ directory
- Generates both timestamped and "latest" versions of each log
- Maintains a combined log of all encounters in all_combat_latest.json
- Filters out system messages for cleaner, more readable logs

"""
# ============================================================================
# COMBAT_MANAGER.PY - GAME SYSTEMS LAYER - COMBAT
# ============================================================================
# 
# ARCHITECTURE ROLE: Game Systems Layer - Turn-Based Combat Management
# 
# This module implements 5e combat mechanics using AI-driven simulation
# with strict rule validation. It demonstrates our multi-model AI strategy
# by using specialized models for combat-specific interactions.
# 
# KEY RESPONSIBILITIES:
# - Manage turn-based combat encounters with initiative tracking
# - Validate combat actions against 5e rules
# - Coordinate HP tracking, status effects, and combat state
# - Generate and manage pre-rolled dice to prevent AI confusion
# - Cache prerolls per combat round to ensure consistency
# - Track combat rounds through AI responses
# - Provide specialized combat AI prompts and validation
# - Real-time dynamic state display for combat awareness
# 
# COMBAT STATE DISPLAY PHILOSOPHY:
# - REAL-TIME AWARENESS: Shows current HP, spell slots, conditions during combat
# - RESOURCE TRACKING: Displays available spell slots for tactical decisions
# - DYNAMIC UPDATES: Reflects changes immediately as they occur
# - AI CLARITY: Provides authoritative current state to prevent confusion
# 
# COMBAT INFORMATION ARCHITECTURE:
# - DYNAMIC STATE DISPLAY: Current HP, spell slots, active conditions
# - STATIC REFERENCE: Character abilities remain in system messages
# - SEPARATION PRINCIPLE: Combat state vs character capabilities
# - TACTICAL FOCUS: Information relevant to immediate combat decisions
# 
# COMBAT FLOW:
# Encounter Start -> Initiative Roll -> Turn Management -> Action Resolution ->
# Validation -> State Update -> Dynamic State Display -> Win/Loss Conditions
# 
# AI INTEGRATION:
# - Specialized combat model for turn-based interactions
# - Pre-rolled dice system prevents AI attack count confusion
# - Combat-specific validation model for rule compliance
# - Real-time HP and status tracking with state synchronization
# - Dynamic spell slot tracking for spellcaster resource management
# 
# ARCHITECTURAL INTEGRATION:
# - Called by action_handler.py for combat-related actions
# - Uses generate_prerolls.py for dice management
# - Integrates with party_tracker.json for state persistence
# - Implements our "Defense in Depth" validation strategy
# 
# DESIGN PATTERNS:
# - State Machine: Combat phases and turn management
# - Strategy Pattern: Different AI models for different combat aspects
# - Observer Pattern: Real-time combat state updates
# 
# This module exemplifies our approach to complex game system management
# while maintaining strict 5e rule compliance through AI validation.
# ============================================================================

import copy
import json
import os
import time
import re
from core.npc import memory_wait_budget
import random
import subprocess
from model_config import USE_COMPRESSED_COMBAT
from utils.player_labels import combat_recovery_notice
from utils.player_notice import is_yield_control as _yield_control, read_action_line
from datetime import datetime
from core.ai import api_client
from core.effects.model import without_stat_block_grant_proof
from core.nql.stats import movement
import config
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T040", "core/managers/combat_manager.py", 918)
register_callsite("T041", "core/managers/combat_manager.py", 1381)
register_callsite("T042", "core/managers/combat_manager.py", 2402)
register_callsite("T043", "core/managers/combat_manager.py", 2841)
register_callsite("T044", "core/managers/combat_manager.py", 2977)
register_callsite("T045", "core/managers/combat_manager.py", 3618)

# Import OpenAI usage tracking (safe - won't break if fails)
try:
    from utils.openai_usage_tracker import track_response, get_usage_stats
    USAGE_TRACKING_AVAILABLE = True
    print("[COMBAT_MANAGER] OpenAI usage tracking enabled")
except Exception as e:
    USAGE_TRACKING_AVAILABLE = False
    print(f"[COMBAT_MANAGER] OpenAI usage tracking not available: {e}")
    def track_response(r): pass
    def get_usage_stats(): return {}
from updates.update_character_info import update_character_info, normalize_character_name
import updates.update_encounter as update_encounter
# Import the preroll generator
from core.generators.generate_prerolls import generate_prerolls
from core.managers.combat_state import (
    activate_encounter,
    all_party_resolved,
    all_hostiles_resolved,
    combat_provenance,
    combat_resolved,
    combatant_by_id,
    combatant_presentation_name,
    display_status,
    ensure_combat_state,
    expected_automatic_actor_ids,
    ended_in_standoff,
    expected_player_window_ids,
    incapacitated,
    initiative_eligible_ids,
    is_down,
    is_hostile,
    is_party_member,
    is_turn_eligible,
    left_by_resolution,
    normalize_status,
    participation_of,
    recovery_action,
    resolve_creature_controller,
    round_events,
    stated_incapacitation,
    stated_only,
    turn_awaits_recovery,
    world_focus_pending,
    valid_pending_delivery,
)
from core.combat.down_scene import (
    COMBAT_DOWN_BANNER,
    COMBAT_DOWN_SINK_LINE,
    GO_ON_TOKEN,
    TABLE_TALK_PREFIX,
    tpk_pause_text,
    from_encounter as down_scene_rules_from_encounter,
    is_go_on,
    COMBAT_CONTINUATION_RECEIPT,
    read_combat_continuation,
)
from core.managers import roll_prompt
from core.managers.combat_orchestrator import CombatTurnPaused, execute_agentic_turn, open_roll_request
from utils.provider_errors import classify_provider_error, fight_refusal_line
from core.combat.invocation import InvocationSupersededError
from utils.capture.live_provider_call import LiveProviderCompletedError, LiveProviderSuperseded, _limit_envelope


def _require_current_combat_invocation(invocation_claim):
    if invocation_claim is None:
        return
    from core.combat.invocation import invocation_is_current

    if not invocation_is_current(invocation_claim):
        raise InvocationSupersededError(
            "Combat invocation was superseded",
            claim=invocation_claim,
        )


def _lifecycle_owns_supersession(invocation_claim):
    """True when a Load/Reset/Exit (or the turn scope's own control) ended
    this combat entry; read from typed state only (#990)."""
    if invocation_claim is not None:
        from core.combat.invocation import invocation_is_current

        if not invocation_is_current(invocation_claim):
            return True
    from utils.capture.live_provider_call import (
        get_active_welcome_scope,
        get_live_provider_scope,
        get_live_turn_scope,
    )

    # A fight run by a startup welcome answers to the welcome scope; a quit,
    # reset, Load or exit supersedes that scope before the turn scopes. The
    # player's own text never does while the welcome applies (#990).
    control = get_live_provider_scope()
    if control is not None and control is get_active_welcome_scope():
        with control.lock:
            kind = (control.supersession or {}).get("kind")
        if kind is not None and kind != "player_acted":
            return True
    scope = get_live_turn_scope()
    return scope is not None and scope.is_superseded()


def _warn_unowned_supersession(exc, encounter_path):
    pending = None
    try:
        encounter = safe_json_load(encounter_path)
        pending = ((encounter or {}).get("combatState") or {}).get("pendingTurn")
    except Exception:
        pending = None
    pending = pending if isinstance(pending, dict) else {}
    invocation = pending.get("invocation")
    invocation = invocation if isinstance(invocation, dict) else {}
    warning(
        "COMBAT_LOOP: unowned %s on turn %s (callsite %s); pausing the turn"
        % (type(exc).__name__, pending.get("turnId"), invocation.get("callsite")),
        category="combat_events",
    )


def _save_combat_json_under_invocation(
    invocation_claim, path, value, label, timeout_seconds=None
):
    from core.managers.campaign_manager import _party_module_transition_lock
    from core.managers.combat_transaction import _COMBAT_WAIT_SECONDS

    # S8: the history save waits for the fence at most the owner's bound,
    # or ``timeout_seconds`` (0 is one try).
    if timeout_seconds is None:
        timeout_seconds = _COMBAT_WAIT_SECONDS
    with _party_module_transition_lock(timeout_seconds=timeout_seconds) as acquired:
        if acquired is None:
            raise _store_gave_up()
        _require_current_combat_invocation(invocation_claim)
        if not safe_write_json(path, value):
            raise CombatTurnPaused("Could not persist %s safely" % label)


def _save_combat_history_under_invocation(invocation_claim, history, timeout_seconds=None):
    _save_combat_json_under_invocation(
        invocation_claim,
        conversation_history_file,
        history,
        "combat history",
        timeout_seconds=timeout_seconds,
    )
from core.managers.combat_transaction import (
    HeroYieldPending,
    acknowledge_delivery,
    CombatLeaseBusy,
    CombatTransactionError,
    completion_lease,
    mark_encounter_awaiting_actor,
    store_agentic_preroll_cache,
    take_opening_action,
    _store_gave_up,
)
# Import safe JSON functions
from utils.encoding_utils import safe_json_load, sanitize_dict
from utils.file_operations import safe_write_json
from utils.transient_filesystem import ReadOnlySaveStop, raise_if_save_stopped
from utils.module_refresh_lock import wait_for_module_refresh
import core.ai.cumulative_summary as cumulative_summary
from utils.enhanced_logger import debug, info, warning, error, game_event, set_script_name, file_only
from core.ai import history_markers as hm

# Set script name for logging
set_script_name(__name__)

# Remove color constants - no longer used
# Color codes removed per CLAUDE.md guidelines

# Temperature
TEMPERATURE = 0.8

T040_VALIDATION_UNAVAILABLE_FEEDBACK = (
    "Your previous combat response could not be safely validated because the "
    "validation service returned no usable verdict. Do not assume any actions "
    "were applied. Re-evaluate the player's submitted action against the "
    "authoritative combat state and return a fresh, complete response."
)

T040_VERDICT_REQUEST = (
    "Validate the assistant combat candidate above. Return only this exact JSON "
    "shape: {\"valid\":true|false,\"feedback\":{\"positive\":\"...\","
    "\"negative\":\"...\",\"recommendation\":\"...\"}}"
)
T040_MAX_ATTEMPTS_PER_CANDIDATE = 2
T043_RESUME_FALLBACK_NARRATION = "The battle continues! What will you do next?"
# D-242: the resume fallback when the player character is down never asks
# the unconscious character what they do.
T043_RESUME_FALLBACK_NARRATION_DOWN = "The battle continues around your fallen form."
T045_REJECTED_ACTION_NARRATION = (
    "I could not safely resolve that combat action, so no combat state was "
    "changed. Please submit the action again."
)


def _combat_history_matches_encounter(conversation_history, encounter_id):
    """Return whether persisted combat history belongs to this encounter."""
    if not isinstance(conversation_history, list) or not encounter_id:
        return False

    prefix = "Current Combat Encounter:"
    recorded_ids = []
    for message in conversation_history:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip().startswith(prefix):
            recorded_ids.append(content.strip()[len(prefix):].strip())

    # The newest encounter marker is authoritative. Missing markers are legacy
    # ambiguity and must start fresh rather than replaying another fight.
    return bool(recorded_ids) and recorded_ids[-1] == str(encounter_id).strip()


def _parse_t043_resume_candidate(response_content, expected_combat_round):
    parsed_response = json.loads(response_content)
    if not isinstance(parsed_response, dict):
        raise ValueError("T043 response must be a JSON object")
    if set(parsed_response) != {"combat_round", "narration", "actions"}:
        raise ValueError(
            "T043 requires exactly combat_round, narration, and actions"
        )
    if (
        type(parsed_response["combat_round"]) is not int
        or parsed_response["combat_round"] != expected_combat_round
    ):
        raise ValueError("T043 combat_round must preserve the current round")
    if parsed_response["actions"] != []:
        raise ValueError("T043 resume narration cannot contain unapplied actions")
    narration = parsed_response.get("narration")
    if not isinstance(narration, str) or not narration.strip():
        raise ValueError("T043 response requires a non-empty narration")
    narration = narration.strip()
    return narration, json.dumps({"narration": narration}, ensure_ascii=False)


def _finalize_t043_resume_exchange(
    conversation_history,
    resume_prompt,
    response_content,
    expected_combat_round,
    retry_provider=None,
    fallback_narration=T043_RESUME_FALLBACK_NARRATION,
):
    """Commit one answered resume exchange and return its visible narration.

    The provider response is staged until its JSON narration is validated.
    Typed combat structurally reissues through ``retry_provider``; the legacy
    route retains its existing fixed fallback behavior. ``fallback_narration``
    is selected by the caller from the human's down value (D-242).
    """
    parse_error = None
    used_fallback = True
    narration = fallback_narration
    assistant_content = narration

    if response_content is None and retry_provider is not None:
        try:
            response_content = retry_provider(None)
        except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                LiveProviderCompletedError):
            raise
        except Exception as exc:
            parse_error = exc
            # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the fallback narration.
            response_content = None if api_client.is_wall_cut(exc) else ""

    while response_content is not None:
        try:
            narration, assistant_content = _parse_t043_resume_candidate(
                response_content,
                expected_combat_round,
            )
            used_fallback = False
            break
        except json.JSONDecodeError as exc:
            parse_error = exc
        except (TypeError, ValueError) as exc:
            parse_error = exc
        if retry_provider is None:
            break
        try:
            response_content = retry_provider(parse_error)
        except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                LiveProviderCompletedError):
            raise
        except Exception as exc:
            parse_error = exc
            # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the fallback narration.
            response_content = None if api_client.is_wall_cut(exc) else ""

    prompt_is_pending = bool(
        conversation_history
        and isinstance(conversation_history[-1], dict)
        and conversation_history[-1].get("role") == "user"
        and conversation_history[-1].get("content") == resume_prompt
    )
    if not prompt_is_pending:
        conversation_history.append({"role": "user", "content": resume_prompt})
    conversation_history.append(
        {"role": "assistant", "content": assistant_content}
    )

    return narration, used_fallback, parse_error

def get_combat_temperature(encounter_data, validation_attempt=0):
    """
    Calculate temperature for main combat processing based on encounter complexity.
    More creatures = lower temperature for better logical processing.
    Additional reduction applied for validation failures to improve consistency.
    
    Args:
        encounter_data: The encounter data containing creature information
        validation_attempt: The current validation attempt number (0 = first try)
    
    Returns:
        float: Temperature value between 0.1 and 0.8
    """
    creatures = encounter_data.get("creatures", [])
    creature_count = len(creatures)
    
    # Base temperature based on creature count
    if creature_count > 8:
        base_temp = 0.4
        complexity = "massive"
    elif creature_count > 6:
        base_temp = 0.5
        complexity = "very complex"
    elif creature_count > 4:
        base_temp = 0.6
        complexity = "complex"
    else:
        base_temp = 0.8
        complexity = "normal"
    
    # Apply reduction for validation failures
    # Each failure reduces temperature by 0.1, max reduction of 0.4
    temperature_reduction = min(validation_attempt * 0.1, 0.4)
    final_temp = max(base_temp - temperature_reduction, 0.1)  # Never go below 0.1
    
    # Round to 2 decimal places to avoid floating-point display issues
    final_temp = round(final_temp, 2)
    
    # Log the temperature selection
    if validation_attempt == 0:
        print(f"[COMBAT_MANAGER] Using temperature {final_temp} for {complexity} encounter ({creature_count} creatures)")
    else:
        print(f"[COMBAT_MANAGER] Lowering temperature from {base_temp:.1f} to {final_temp} after validation failure (attempt {validation_attempt + 1})")
    
    return final_temp

conversation_history_file = "modules/conversation_history/combat_conversation_history.json"
second_model_history_file = "modules/conversation_history/second_model_history.json"
third_model_history_file = "modules/conversation_history/third_model_history.json"

# Create a combat_logs directory if it doesn't exist
os.makedirs("combat_logs", exist_ok=True)

# Constants for chat history generation
HISTORY_TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S"


def _display_combat_notice(text, *, session_only=False):
   """#1615: an operational combat line (a pause, the party-defeat stop, a
   rejected action, the downed player's control line) as the typed system
   notice, never a Dungeon Master card."""
   from utils.player_notice import show_player_notice

   return show_player_notice(text, color="yellow", session_only=session_only)


def _display_combat_opening(narration, invocation_claim):
   """Close the preceding reply before combat can ask for input or quit."""
   from utils import xp_notice

   _display_combat_narration(narration)
   if not _lifecycle_owns_supersession(invocation_claim):
       xp_notice.finish_reply()


def _display_combat_narration(narration, message_id=None):
   """Deliver combat narration through the frontend sink, else the console.

   Mirrors main.display_dm_narration: a frontend with a player-output sink
   gets structured delivery and the console print is skipped; the plain
   terminal output is unchanged. Empty content skips the sink (the
   historical scrapers suppressed empty narration blocks).
   """
   from web.shared_state import emit_player_output, has_player_output_sink

   has_sink = has_player_output_sink()
   delivered = False
   if narration and narration.strip():
       payload = {
           "type": "narration",
           "channel": "combat",
           "content": narration,
       }
       if message_id:
           payload["message_id"] = message_id
       delivered = emit_player_output(payload)
   if delivered is True:
       return True
   if has_sink:
       # Do not print the narration through a frontend's stdout scraper after
       # its structured sink rejected delivery. That would create an
       # untracked second message without the stable delivery ID. Leave the
       # durable receipt pending so reconnect can replay it exactly once.
       warning(
           "COMBAT_DELIVERY: Frontend sink did not durably accept narration",
           category="combat_events",
       )
       return False
   if narration and narration.strip():
       import sys
       print(f"Dungeon Master: {narration}")
       sys.stdout.flush()
   # A plain terminal has no external sink, so the synchronous print is the
   # delivery boundary.
   return True


def load_npc_with_fuzzy_match(npc_name, path_manager, encounter=None, creature=None):
    """
    Load an encounter NPC's sheet, exactly (#855, family 2 Part B).

    The sheet is the creature's recorded sourceRef in a typed-agentic
    encounter, else the exact name (see resolve_npc_sheet_id). A near name is
    never matched to another NPC's sheet: it returns (None, None) and the
    caller reports the missing file, as for any missing sheet. Never raises.

    Args:
        npc_name: The NPC name to look for
        path_manager: ModulePathManager instance
        encounter: the encounter holding the creature, when the caller has it
        creature: the encounter creature, when the caller has it

    Returns:
        tuple: (npc_data, matched_filename) or (None, None) if not found
    """
    from utils.encoding_utils import safe_json_load
    from updates.update_character_info import resolve_npc_sheet_id

    matched_filename = resolve_npc_sheet_id(npc_name, encounter, creature)
    if not matched_filename:
        warning(f"NPC_LOAD: no sheet for '{npc_name}' (exact names only)", category="combat_manager")
        return None, None
    try:
        npc_data = safe_json_load(path_manager.get_character_path(matched_filename))
    except Exception as e:
        warning(f"NPC_LOAD: sheet for '{npc_name}' unreadable ({type(e).__name__})", category="combat_manager")
        return None, None
    if not isinstance(npc_data, dict):
        return None, None
    debug(f"NPC_LOAD: '{npc_name}' -> '{matched_filename}'", category="combat_manager")
    return npc_data, matched_filename


def get_current_area_id():
    party_tracker = safe_json_load("party_tracker.json")
    if not party_tracker:
        error("FILE_OP: Failed to load party_tracker.json", category="file_operations")
        return None
    return party_tracker["worldConditions"]["currentAreaId"]

def get_location_data(location_id):
    from utils.module_path_manager import ModulePathManager
    from utils.encoding_utils import safe_json_load
    # Get current module from party tracker for consistent path resolution
    try:
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    
    current_area_id = get_current_area_id()
    debug(f"STATE_CHANGE: Current area ID: {current_area_id}", category="combat_events")
    area_file = path_manager.get_area_path(current_area_id)
    debug(f"FILE_OP: Attempting to load area file: {area_file}", category="file_operations")

    if not os.path.exists(area_file):
        error(f"FILE_OP: Area file {area_file} does not exist", category="file_operations")
        return None

    area_data = safe_json_load(area_file)
    if not area_data:
        error(f"FILE_OP: Failed to load area file: {area_file}", category="file_operations")
        return None
    debug(f"FILE_OP: Loaded area data: {json.dumps(area_data, indent=2)}", category="file_operations")

    for location in area_data["locations"]:
        if location["locationId"] == location_id:
            debug(f"VALIDATION: Found location data for ID {location_id}", category="combat_events")
            return location

    error(f"VALIDATION: Location with ID {location_id} not found in area data", category="combat_events")
    return None

def read_prompt_from_file(filename):
    # Prompts are now in the prompts/ directory at project root
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.join(script_dir, '..', '..')
    
    # Check if this is a combat prompt and use compressed version if toggle is on
    if filename == 'combat/combat_sim_prompt.txt' and USE_COMPRESSED_COMBAT:
        filename = 'combat/combat_sim_prompt_compressed.txt'
        debug("Using compressed combat prompt", category="combat_events")
    
    file_path = os.path.join(project_root, 'prompts', filename)
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            return file.read().strip()
    except Exception as e:
        error(f"FILE_OP: Failed to read prompt file {filename}: {str(e)}", category="file_operations")
        return ""

def load_monster_stats(monster_name):
    # Import the path manager
    from utils.module_path_manager import ModulePathManager
    from utils.encoding_utils import safe_json_load
    # Get current module from party tracker for consistent path resolution
    try:
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    
    # Get the correct path for the monster file
    monster_file = path_manager.get_monster_path(monster_name)

    monster_stats = safe_json_load(monster_file)
    if not monster_stats:
        error(f"FILE_OP: Failed to load monster file: {monster_file}", category="file_operations")
    return monster_stats

def load_json_file(file_path):
    data = safe_json_load(file_path)
    if data is None:
        # If file doesn't exist or has invalid JSON, return an empty list
        return []
    return data

def save_json_file(file_path, data):
    try:
        safe_write_json(file_path, data)
    except ReadOnlySaveStop:
        raise  # the read-only save stop ends the session, not just this save
    except Exception as e:
        error(f"FILE_OP: Failed to save {file_path}: {str(e)}", category="file_operations")

def is_valid_json(json_string, *, check_action_names=True):
    try:
        json_object = json.loads(json_string)
        if not isinstance(json_object, dict):
            return False
        if "narration" not in json_object or not isinstance(json_object["narration"], str):
            return False
        if "actions" not in json_object or not isinstance(json_object["actions"], list):
            return False
        if check_action_names and any(
            isinstance(action, dict) and not isinstance(action.get("action", ""), str)
            for action in json_object["actions"]
        ):
            return False
        # Optional plan field - if present, must be a string
        if "plan" in json_object and not isinstance(json_object["plan"], str):
            return False
        return True
    except json.JSONDecodeError:
        return False

def write_debug_output(content, filename="debug_second_model.json"):
    try:
        with open(filename, "w") as debug_file:
            json.dump(content, debug_file, indent=2)
    except Exception as e:
        debug(f"FILE_OP: Writing debug output failed - {str(e)}", category="file_operations")

def parse_json_safely(text):
    """Extract and parse JSON from text, handling various formats"""
    # First, try to parse as-is
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try to extract from code block
    try:
        match = re.search(r'```json\n(.*?)```', text, re.DOTALL)
        if match:
            return json.loads(match.group(1))
    except json.JSONDecodeError:
        pass

    # If all else fails, try to find any JSON-like structure
    try:
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            return json.loads(match.group(0))
    except json.JSONDecodeError:
        pass

    # If we still can't parse it, raise an exception
    raise json.JSONDecodeError("Unable to parse JSON from the given text", text, 0)


def _parse_combat_validation_verdict(text):
    """Parse T040 without allowing string truthiness to approve a response."""
    result = parse_json_safely(text)
    if not isinstance(result, dict) or set(result) != {"valid", "feedback"}:
        raise ValueError("T040 requires exactly valid and feedback")
    if type(result["valid"]) is not bool or not isinstance(result["feedback"], dict):
        raise ValueError("T040 returned invalid verdict types")
    feedback = result["feedback"]
    if set(feedback) != {"positive", "negative", "recommendation"}:
        raise ValueError("T040 feedback has missing or extra fields")
    if not all(
        isinstance(feedback[field], str)
        for field in ("positive", "negative", "recommendation")
    ):
        raise ValueError("T040 feedback fields must be strings")

    # The prompt's valid=true contract deliberately leaves failure-only
    # feedback empty. Invalid verdicts, however, must explain both the defect
    # and the correction so the parent combat call can make a useful retry.
    if result["valid"]:
        if not feedback["positive"].strip():
            raise ValueError("T040 valid verdict requires positive feedback")
        if feedback["negative"].strip() or feedback["recommendation"].strip():
            raise ValueError(
                "T040 valid verdict cannot contain failure-only feedback"
            )
    elif not (
        feedback["negative"].strip() and feedback["recommendation"].strip()
    ):
        raise ValueError("T040 invalid verdict requires actionable feedback")
    return result


def _normalize_legacy_completed_window_round(
    parsed_response,
    turn_window,
    current_round,
):
    """Make completed legacy-window round arithmetic code-owned.

    An empty action list is the legacy contract's pause shape for a pending
    player roll. A validated non-empty response for a submitted window is the
    response that resolves that window, so its persisted round is the next
    round regardless of what number the model supplied.
    """
    if (
        not isinstance(parsed_response, dict)
        or not isinstance(turn_window, dict)
        or turn_window.get("resolve_submitted_player_action") is not True
        or turn_window.get("allow_round_advance") is not True
        or not isinstance(current_round, int)
        or isinstance(current_round, bool)
    ):
        return False
    actions = parsed_response.get("actions")
    if not isinstance(actions, list) or not actions:
        return False

    expected_round = current_round + 1
    if parsed_response.get("combat_round") == expected_round:
        return False
    parsed_response["combat_round"] = expected_round
    return True

def check_multiple_update_encounter(actions):
    """Check if there are multiple updateEncounter actions that should be consolidated"""
    if not isinstance(actions, list):
        return False
    
    update_encounter_count = 0
    for action in actions:
        name = action.get("action") if isinstance(action, dict) else None
        if isinstance(name, str) and name.lower() == "updateencounter":
            update_encounter_count += 1
    
    return update_encounter_count > 1

def create_consolidation_prompt(parsed_response):
    """Create a retry prompt for consolidating multiple updateEncounter actions"""
    actions = parsed_response.get("actions", [])
    
    # Extract all updateEncounter changes
    encounter_changes = []
    encounter_id = None
    
    for action in actions:
        if action.get("action", "").lower() == "updateencounter":
            params = action.get("parameters", {})
            if not encounter_id:
                encounter_id = params.get("encounterId", "")
            changes = params.get("changes", "")
            if changes:
                encounter_changes.append(changes)
    
    # Create the consolidated changes description
    # Add proper punctuation between changes
    consolidated_changes = ". ".join(encounter_changes)
    if not consolidated_changes.endswith("."):
        consolidated_changes += "."
    
    retry_prompt = f"""Your previous response contained multiple updateEncounter actions, but these must be consolidated into ONE action.

IMPORTANT RULES:
1. ALL monster/enemy changes must be in ONE updateEncounter action
2. updateCharacterInfo is ONLY for players and NPCs (never monsters)
3. updateEncounter is ONLY for monsters/enemies (never players or NPCs)

You had {len(encounter_changes)} separate updateEncounter actions with these changes:
{chr(10).join(f'- {change}' for change in encounter_changes)}

Please provide a new response with:
1. The same narration and combat_round
2. ONE updateEncounter action combining all monster changes: "{consolidated_changes}"
3. Keep all other actions (updateCharacterInfo, exit, etc.) unchanged

Remember: One updateEncounter for ALL monster changes, separate updateCharacterInfo for each player/NPC change."""
    
    return retry_prompt

def create_multiple_update_requery_prompt(parsed_response):
    """Create a requery prompt when multiple updateEncounter actions are detected"""
    actions = parsed_response.get("actions", [])
    
    # Count updateEncounter actions
    update_encounter_count = 0
    for action in actions:
        if isinstance(action, dict) and action.get("action", "").lower() == "updateencounter":
            update_encounter_count += 1
    
    retry_prompt = f"""Your response contained {update_encounter_count} updateEncounter actions. This is incorrect - you must use ONLY ONE updateEncounter action that describes ALL monster changes.

CRITICAL ACTION DISTINCTION - NEVER CONFUSE THESE:
- updateCharacterInfo: Use ONLY for players (your character) and NPCs (allies/neutral characters)
  - These have their own character files that store their HP, inventory, etc.
  - Example: updateCharacterInfo for "ExampleChar_Cleric" (player) or "Scout Kira" (NPC)
  
- updateEncounter: Use ONLY for monsters/enemies in the encounter
  - These exist only within the encounter file
  - Use ONE updateEncounter action that describes ALL monster changes
  - Example: updateEncounter describing "Goblin takes 10 damage (HP 15 -> 5). Orc takes 8 damage (HP 20 -> 12)."

REMEMBER: 
- The encounter file references player/NPC files but doesn't store their HP
- Monster HP is stored directly in the encounter file
- Use exactly ONE updateEncounter action for ALL monster changes in a turn

Please provide a corrected response that:
1. Uses exactly ONE updateEncounter action for all monster changes
2. Uses updateCharacterInfo for any player/NPC changes
3. Consolidates all monster updates into the single updateEncounter's changes field"""
    
    return retry_prompt

def sanitize_unicode_for_logging(text):
    """
    Replace common Unicode characters with ASCII equivalents for logging compatibility.
    Prevents UnicodeEncodeError when logging to files on Windows.
    """
    if not isinstance(text, str):
        return text
    
    # Replace common Unicode characters with ASCII equivalents
    replacements = {
        '\u2192': '->',  # Right arrow
        '\u2190': '<-',  # Left arrow
        '\u2194': '<->',  # Left-right arrow
        '\u2014': '--',  # Em dash
        '\u2013': '-',   # En dash
        '\u201c': '"',   # Left double quotation mark
        '\u201d': '"',   # Right double quotation mark
        '\u2018': "'",   # Left single quotation mark
        '\u2019': "'",   # Right single quotation mark
        '\u2026': '...',  # Horizontal ellipsis
    }
    
    for unicode_char, ascii_replacement in replacements.items():
        text = text.replace(unicode_char, ascii_replacement)
    
    return text

def _inexact_character_names(response, encounter_data):
    """The correction for updateCharacterInfo names that are not exact, or None.

    A target must be a party name, a player or NPC of this encounter, or an
    existing sheet, exactly (#855, family 2); a near name would otherwise be
    lost or written to another character at the final consolidated update.
    """
    from utils.npc_name_normalizer import exact_character_reference

    try:
        actions = json.loads(response).get("actions", [])
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(actions, list):
        return None
    party = safe_json_load("party_tracker.json") or {}
    combatants = [
        creature.get("name") for creature in encounter_data.get("creatures", []) or []
        if isinstance(creature, dict) and creature.get("type") in ("player", "npc") and creature.get("name")
    ]
    inexact = []
    nameless = 0
    for action in actions:
        if not isinstance(action, dict) or str(action.get("action", "")).lower() not in (
            "updatecharacterinfo", "updateplayerinfo", "updatenpcinfo"
        ):
            continue
        params = action.get("parameters") or {}
        name = (params.get("characterName") or params.get("npcName")) if isinstance(params, dict) else None
        if not name:
            # #959: an update that names no one would be dropped at the end of combat
            nameless += 1
        elif exact_character_reference(name, party, combatants) is None:
            inexact.append(name)
    if not inexact and not nameless:
        return None
    names = list(party.get("partyMembers", []) or []) + [
        npc.get("name") for npc in party.get("partyNPCs", []) or [] if isinstance(npc, dict)
    ] + combatants
    problems = []
    if inexact:
        problems.append(
            "updateCharacterInfo names "
            + ", ".join(repr(name) for name in inexact)
            + ", which are not exact character names"
        )
    if nameless:
        problems.append("%d updateCharacterInfo action(s) name no character" % nameless)
    return (
        "Character name error: "
        + "; ".join(problems)
        + ". Use one of these exact names: "
        + ", ".join(sorted({str(name) for name in names if name}))
        + "."
    )


def _end_repeated_t044_failure(failures, failure, invocation_claim, provider, model, exc=None):
    """#1956: keep a failure of the T044 opening; one it already had ends it.

    ``failure`` is the kind and the correction the game sent back ("json",
    "review"), or the kind, class and message of an error ("error"). The
    model saw the correction and failed the same way again: the opening ends,
    the fight is kept and no reply is applied. A stop that came meanwhile wins.
    #2069 (OWNER D-TURN-1a): the AI's own unusable answer ("json", "review")
    ends as "repeated_failure" with its own line; a repeated error keeps the
    ceiling's path and line (#1342, as #1949 and #1954).
    """
    if failure not in failures:
        failures.add(failure)
        return
    _require_current_combat_invocation(invocation_claim)
    detail = failure[0] if exc is None else "%s, %s" % (failure[0], exc.__class__.__name__)
    error(
        "FAILURE: T044 returned the same %s failure again; the opening ends" % detail,
        category="combat_events",
    )
    envelope = _limit_envelope(
        "repeated_failure" if failure[0] in ("json", "review") else "turn_call_ceiling",
        "T044",
        {"_request_provider": provider, "model": model},
    )
    if exc is None:
        raise LiveProviderCompletedError("T044", envelope)
    raise LiveProviderCompletedError("T044", envelope) from exc


def _end_repeated_t040_failure(failures, kind, exc, invocation_claim, provider, model):
    """#1954: keep a T040 failure; one this review already had ends it.

    The review's request never changes between tries, so the same failure
    again cannot heal: the review ends and nothing is applied. A stop that
    came meanwhile wins. #2069 (OWNER D-TURN-1a): an unusable verdict
    ("verdict") ends as "repeated_failure" with its own line; any other
    repeated error ("provider") keeps the ceiling's path and line (#1342, as
    #1949 for T096).
    """
    failure = (kind, type(exc), str(exc))
    if failure not in failures:
        failures.add(failure)
        return
    _require_current_combat_invocation(invocation_claim)
    detail = exc.__class__.__name__
    if kind == "verdict":
        detail = "%s: %s" % (detail, exc)
    error(
        "FAILURE: T040 returned the same %s failure again (%s); the review ends" % (kind, detail),
        category="combat_validation",
    )
    raise LiveProviderCompletedError(
        "T040",
        _limit_envelope(
            "repeated_failure" if kind == "verdict" else "turn_call_ceiling",
            "T040",
            {"_request_provider": provider, "model": model},
        ),
    ) from exc


def validate_combat_response(response, encounter_data, user_input, conversation_history=None, npc_voice_batch=None,
                             invocation_claim=None):
    """
    Validate a combat response for accuracy in HP tracking, combat flow, etc.
    Returns True if valid, or a string with the reason for failure if invalid.
    """
    print(f"[COMBAT_MANAGER] Starting validation for combat response")
    debug("VALIDATION: Validating combat response...", category="combat_validation")
    
    # Log key validation context
    try:
        response_json = json.loads(response)
        combat_round = response_json.get("combat_round", "unknown")
        num_actions = len(response_json.get("actions", []))
        has_plan = "plan" in response_json
        debug(f"VALIDATION_CONTEXT: Round={combat_round}, Actions={num_actions}, HasPlan={has_plan}", category="combat_validation")
    except:
        debug("VALIDATION_CONTEXT: Unable to parse response JSON for context", category="combat_validation")

    name_correction = _inexact_character_names(response, encounter_data)
    if name_correction:
        return name_correction
    
    # Load validation prompt from file (using toggle for compressed vs original)
    from model_config import USE_COMPRESSED_COMBAT
    if USE_COMPRESSED_COMBAT:
        validation_prompt = read_prompt_from_file('combat/combat_validation_prompt_compressed.txt')
        debug("Using compressed validation prompt", category="combat_validation")
    else:
        validation_prompt = read_prompt_from_file('combat/combat_validation_prompt.txt')
        debug("Using original validation prompt", category="combat_validation")
    
    # Start with validation prompt
    validation_conversation = [
        {"role": "system", "content": validation_prompt}
    ]
    
    # Fixed context size - always use 12 messages (6 pairs)
    context_pairs = 6  # 12 messages total
    num_creatures = len(encounter_data.get("creatures", []))
    debug(f"VALIDATION: Using fixed context ({context_pairs} pairs) for encounter with {num_creatures} creatures", category="combat_validation")
    
    # Add previous user/assistant pairs for context with compression
    if conversation_history and len(conversation_history) > (context_pairs * 2):
        # Get the last 12 messages (6 pairs)
        # +1 to exclude current user input since we'll add it separately
        recent_messages = conversation_history[-(context_pairs * 2 + 1):-1]
        
        # Filter to only user/assistant messages (no system messages)
        context_messages = [
            msg for msg in recent_messages 
            if msg["role"] in ["user", "assistant"]
        ][-(context_pairs * 2):]  # Ensure we only get exactly 12 messages
        
        # The context messages are sent as saved (combat message
        # compression was removed, owner Q6 (ii)).
        compressed_context = list(context_messages)

        # Add context header and the context messages
        validation_conversation.append({
            "role": "system", 
            "content": f"=== PREVIOUS COMBAT CONTEXT (last {context_pairs} exchanges with compression) ==="
        })
        validation_conversation.extend(compressed_context)
    
    # Add current validation data BEFORE the response to validate.
    model_encounter = encounter_data
    state = encounter_data.get("combatState")
    if isinstance(state, dict) and "bossPersonAwardXp" in state:
        model_encounter = dict(encounter_data, combatState={
            key: value for key, value in state.items() if key != "bossPersonAwardXp"
        })
    model_encounter = without_stat_block_grant_proof(model_encounter)
    validation_conversation.extend([
        {"role": "system", "content": "=== CURRENT VALIDATION DATA ==="},
        {"role": "system", "content": f"Encounter Data:\n{json.dumps(model_encounter, indent=2)}"}
    ])
    
    # Now add the user input and AI response to validate
    validation_conversation.extend([
        {"role": "user", "content": f"Player Input: {user_input}"},
        {"role": "assistant", "content": response},
        {"role": "user", "content": T040_VERDICT_REQUEST},
    ])

    validation_messages_for_diagnostics = validation_conversation
    if npc_voice_batch is not None:
        try:
            from core.npc.voice_context import (
                inject_voice_context,
                redact_voice_context,
            )

            validation_conversation = inject_voice_context(
                validation_conversation,
                npc_voice_batch,
            )
            validation_messages_for_diagnostics = redact_voice_context(
                validation_conversation
            )
        except Exception as voice_error:
            debug(
                "T105 combat validator guidance skipped: %s"
                % type(voice_error).__name__,
                category="combat_validation",
            )

    # Export validation conversation for review
    with open("validation_messages_to_api.json", "w", encoding="utf-8") as f:
        json.dump(validation_messages_for_diagnostics, f, indent=2, ensure_ascii=False)
    
    # Calculate size for debugging
    validation_size = sum(len(json.dumps(msg)) for msg in validation_conversation)
    print(f"DEBUG: [VALIDATION] Exported validation messages to validation_messages_to_api.json")
    print(f"DEBUG: [VALIDATION] Total validation context size: {validation_size:,} characters ({len(validation_conversation)} messages)")

    # Select model config per provider
    from model_config import MODEL_PROVIDER
    if MODEL_PROVIDER in ("openai", "claude"):
        validation_config = config.COMBAT_VALID_GPT54_NONE
    elif MODEL_PROVIDER == "gemini":
        validation_config = config.COMBAT_VALID_GEMINI_FLASH_LOW
    elif MODEL_PROVIDER == "lmstudio":
        validation_config = config.COMBAT_VALID_LMSTUDIO
    else:  # legacy
        validation_config = config.COMBAT_VALID_LEGACY

    # Malformed/provider-failed referee calls do not establish a verdict. Keep
    # the same candidate under visible correction until T040 returns one.
    # #1954: the failures this review has had (a verdict returns, so the set
    # is never cleared); one returned again ends the review.
    failures = set()
    attempt = -1
    while True:
        attempt += 1
        if attempt:
            # #1954: a Load, Reset or exit between tries ends the review.
            _require_current_combat_invocation(invocation_claim)
        try:
            validation_result = capture_and_fanout("T040", api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                messages=validation_conversation,
                model=validation_config["model"],
                temperature=0.3,
                **{k: v for k, v in validation_config.items() if k != "model"})

            # Log API call to master log
            try:
                from utils.api_logger import log_api_call
                log_api_call("combat_validation", validation_messages_for_diagnostics, validation_result,
                            metadata={"temperature": 0.3, "attempt": attempt+1})
            except Exception as e:
                print(f"[API_LOG] Warning: Failed to log combat validation call: {e}")

            # Track usage with context for telemetry
            if USAGE_TRACKING_AVAILABLE:
                try:
                    from utils.openai_usage_tracker import get_global_tracker
                    tracker = get_global_tracker()
                    tracker.track(validation_result, context={'endpoint': 'combat_validation', 'purpose': 'validate_combat_response'})
                except:
                    pass

            validation_response = validation_result.choices[0].message.content.strip()
            
            try:
                validation_json = _parse_combat_validation_verdict(
                    validation_response
                )
                is_valid = validation_json["valid"]
                
                # Extract feedback components and sanitize them for Windows console
                # CRITICAL: Must sanitize to prevent Unicode characters from crashing Windows console
                feedback_obj = validation_json["feedback"]
                positive = sanitize_unicode_for_logging(feedback_obj["positive"])
                negative = sanitize_unicode_for_logging(feedback_obj["negative"])
                recommendation = sanitize_unicode_for_logging(feedback_obj["recommendation"])

                # Log validation results with encounter context
                # Create debug/combat directory if it doesn't exist
                import os
                from datetime import datetime
                debug_combat_dir = os.path.join("debug", "combat")
                os.makedirs(debug_combat_dir, exist_ok=True)
                
                # Create timestamped filename
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]  # Remove last 3 digits of microseconds
                encounter_id = encounter_data.get("encounterId", "unknown").replace("/", "_")
                validation_filename = f"validation_{timestamp}_{encounter_id}_attempt{attempt + 1}.json"
                validation_file_path = os.path.join(debug_combat_dir, validation_filename)
                
                with open(validation_file_path, "w") as log_file:
                    log_entry = {
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "encounter_size": num_creatures,
                        "context_pairs": context_pairs,
                        "attempt": attempt + 1,
                        "valid": is_valid,
                        "feedback": {
                            "positive": sanitize_unicode_for_logging(positive),
                            "negative": sanitize_unicode_for_logging(negative),
                            "recommendation": sanitize_unicode_for_logging(recommendation)
                        },
                        "response": sanitize_unicode_for_logging(response)
                    }
                    json.dump(log_entry, log_file)
                    log_file.write("\n")

                if is_valid:
                    print(f"[COMBAT_MANAGER] Validation PASSED")
                    # Optionally log the positive feedback
                    debug(f"VALIDATION: Passed. Positive feedback: {positive}", category="combat_validation")
                    return True
                else:
                    print(f"[COMBAT_MANAGER] Validation FAILED: {sanitize_unicode_for_logging(negative)}")
                    debug(f"VALIDATION: Failed. Negative feedback: {sanitize_unicode_for_logging(negative)}", category="combat_validation")
                    
                    # Extract specific validation rule that failed from the negative feedback
                    negative_lower = negative.lower()
                    if "round" in negative_lower and ("increment" in negative_lower or "advance" in negative_lower):
                        debug("VALIDATION_RULE: ROUND_TRACKING_ACCURACY violation detected", category="combat_validation")
                    elif "golden rule" in negative_lower or "mid-round" in negative_lower:
                        debug("VALIDATION_RULE: GOLDEN_RULE_VIOLATION detected", category="combat_validation")
                    elif "hp" in negative_lower or "hit point" in negative_lower or "damage" in negative_lower:
                        debug("VALIDATION_RULE: HP_TRACKING violation detected", category="combat_validation")
                    elif "death" in negative_lower or "dead" in negative_lower or "0 hp" in negative_lower:
                        debug("VALIDATION_RULE: DEATH_DETECTION violation detected", category="combat_validation")
                    elif "initiative" in negative_lower and "order" in negative_lower:
                        debug("VALIDATION_RULE: INITIATIVE_ORDER violation detected", category="combat_validation")
                    elif "player" in negative_lower and ("roll" in negative_lower or "dice" in negative_lower):
                        debug("VALIDATION_RULE: PLAYER_INTERACTION_FLOW violation detected", category="combat_validation")
                    elif "plan" in negative_lower:
                        debug("VALIDATION_RULE: PLAN_VALIDATION violation detected", category="combat_validation")
                    elif "json" in negative_lower or "format" in negative_lower:
                        debug("VALIDATION_RULE: JSON_STRUCTURE violation detected", category="combat_validation")
                    elif "updatecharacterinfo" in negative_lower or "updateencounter" in negative_lower:
                        debug("VALIDATION_RULE: ACTION_USAGE violation detected", category="combat_validation")
                    elif "ammunition" in negative_lower or "equipment" in negative_lower:
                        debug("VALIDATION_RULE: RESOURCE_USAGE violation detected", category="combat_validation")
                    else:
                        debug("VALIDATION_RULE: UNKNOWN - could not categorize validation failure", category="combat_validation")
                    
                    # Construct comprehensive feedback message for the AI
                    full_feedback = (
                        f"Your previous response was invalid. Here is a breakdown:\n\n"
                        f"## What You Did Correctly (Keep This):\n- {positive}\n\n"
                        f"## What You Did Incorrectly (You Must Fix This):\n- {negative}\n\n"
                        f"## Corrective Action Required:\n- {recommendation}"
                    )
                    
                    debug(f"VALIDATION: Full feedback for AI:\n{full_feedback}", category="combat_validation")
                    
                    # Return the full, structured feedback
                    return full_feedback
                    
            except (json.JSONDecodeError, TypeError, ValueError) as verdict_error:
                debug(f"VALIDATION: Invalid JSON from validation model (Attempt {attempt + 1})", category="combat_validation")
                file_only(f"VALIDATION: Problematic response: {validation_response}", category="combat_validation")
                _end_repeated_t040_failure(
                    failures, "verdict", verdict_error, invocation_claim, MODEL_PROVIDER, validation_config["model"]
                )
                continue

        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop, LiveProviderCompletedError):
            # A completed refusal ends the fight window, never re-sent (#1087).
            raise
        except Exception as e:
            debug(f"VALIDATION: Validation error - {str(e)}", category="combat_validation")
            if api_client.is_wall_cut(e):
                # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the review ends now, as on a repeat.
                failures.add(("provider", type(e), str(e)))
            _end_repeated_t040_failure(
                failures, "provider", e, invocation_claim, MODEL_PROVIDER, validation_config["model"]
            )
            continue
    
def normalize_encounter_status(encounter_data):
    """Normalizes status values in encounter data to lowercase"""
    if not encounter_data or not isinstance(encounter_data, dict):
        return encounter_data
        
    # Convert status values to lowercase
    for creature in encounter_data.get('creatures', []):
        if 'status' in creature:
            creature['status'] = creature['status'].lower()
    
    return encounter_data

def _use_opening_roster_names(encounter, ordered, names):
    """Use T040's roster labels in the private opening order, one whole group at a time."""
    groups = {}
    for index, name in enumerate(names):
        if isinstance(name, str) and name.strip():
            groups.setdefault(name, []).append(index)

    roster = encounter["creatures"]
    participants = encounter["sceneFacts"].get("participants", [])
    if not all(isinstance(p, dict) for p in participants):
        return
    roster_ids = [c.get("combatantId") for c in roster]
    roster_names = [c.get("name") for c in roster]
    scene_ids = [p.get("combatantId") for p in participants]
    displays = [p.get("displayName") for p in participants]
    for display, indices in groups.items():
        if len(indices) < 2:
            continue
        ids = [ordered[i].get("combatantId") for i in indices]
        if any(not isinstance(cid, str) or not cid.strip() or ids.count(cid) != 1
               or roster_ids.count(cid) != 1 or scene_ids.count(cid) != 1 for cid in ids):
            continue

        # A stale order can omit a member. Require the same active group on both sides.
        active = []
        for p in participants:
            if (p.get("displayName") == display and p.get("participation") == "active"
                    and p.get("initiativeEligible") is True):
                cid = p.get("combatantId")
                row = combatant_by_id(encounter, cid)
                if not row or str(row.get("status")).lower() != "dead":
                    active.append(cid)
        if len(active) != len(ids) or any(cid not in active for cid in ids):
            continue

        labels = [ordered[i].get("name") for i in indices]
        if any(not isinstance(label, str) or not label or label != label.strip()
               or roster_names.count(label) != 1 or (label != display and label in displays)
               for label in labels):
            continue
        for index, label in zip(indices, labels):
            names[index] = label


def get_initiative_order(encounter_data):
    """Generate initiative order string for combat validation context"""
    if not encounter_data or not isinstance(encounter_data, dict):
        return "Initiative order unknown"
        
    creatures = encounter_data.get("creatures", [])
    if not creatures:
        return "No creatures in encounter"
    
    # A typed encounter's line is its committed initiativeOrder, the order the
    # combat validation compares against: an observer outside the initiative
    # membership is not listed (#1354 item C). Legacy encounters keep the
    # sorted roster below.
    committed = (encounter_data.get("combatState") or {}).get("initiativeOrder")
    typed_order = combat_provenance(encounter_data) == "typed" and isinstance(committed, list) and committed
    if typed_order:
        creatures = [c for c in (combatant_by_id(encounter_data, cid) for cid in committed) if isinstance(c, dict)]

    # Filter out dead creatures - they should not be in the initiative order
    active_creatures = [c for c in creatures if c.get("status", "unknown").lower() != "dead"]
    
    if not active_creatures:
        return "All creatures are dead"
    
    # Sort by initiative (descending), then alphabetically for ties
    if typed_order:
        sorted_creatures = active_creatures
    else:
        sorted_creatures = sorted(active_creatures, key=lambda x: (-x.get("initiative", 0), x.get("name", "")))
    
    names = [
        combatant_presentation_name(
            encounter_data, c.get("combatantId"), c.get("name", "Unknown")
        )
        for c in sorted_creatures
    ]
    if typed_order:
        _use_opening_roster_names(encounter_data, sorted_creatures, names)

    order_parts = []
    for creature, name in zip(sorted_creatures, names):
        initiative = creature.get("initiative", 0)
        status = creature.get("status", "unknown")
        order_parts.append(f"{name} ({initiative}, {status})")
    
    return " -> ".join(order_parts)


def generate_available_initiative_tracker(encounter_data, conversation_history, current_round):
    """Return an AI tracker when available, otherwise a deterministic tracker.

    Missing encounter combatants remain an explicit failure because there is
    no valid initiative order to format.
    """
    from .initiative_tracker_ai import (
        format_fallback_initiative,
        generate_live_initiative_tracker,
    )

    creatures = encounter_data.get("creatures", []) if isinstance(encounter_data, dict) else []
    if not creatures:
        return None

    try:
        tracker = generate_live_initiative_tracker(
            encounter_data,
            conversation_history,
            current_round,
        )
    except Exception as exc:
        debug(f"AI_TRACKER: Failed to generate live tracker: {exc}", category="combat_events")
        tracker = None

    if tracker:
        if "**Live Initiative Tracker:**" in tracker:
            debug("AI_TRACKER: Successfully generated live initiative tracker", category="combat_events")
        else:
            warning("AI_TRACKER: Using deterministic initiative tracker", category="combat_events")
        return tracker

    warning("AI_TRACKER: Falling back to deterministic initiative tracker", category="combat_events")
    return format_fallback_initiative(creatures, current_round)


def _tracker_conversation_with_player_action(
    conversation_history, user_input_text, limit=6
):
    """Build tracker context that includes the just-submitted player turn."""
    history = list(conversation_history or [])
    if isinstance(user_input_text, str) and user_input_text.strip():
        history.append(
            {"role": "user", "content": user_input_text}
        )
    return history[-limit:] if len(history) > limit else history


def _living_non_player_turns_before_player(encounter_data):
    """Return living initiative actors that must act before the player."""
    creatures = (
        encounter_data.get("creatures", [])
        if isinstance(encounter_data, dict)
        else []
    )
    ordered = sorted(
        (creature for creature in creatures if isinstance(creature, dict)),
        key=lambda creature: creature.get("initiative", 0),
        reverse=True,
    )
    player_index = next(
        (
            index
            for index, creature in enumerate(ordered)
            if creature.get("type") == "player"
            and creature.get("status", "alive").lower()
            not in {"dead", "defeated"}
        ),
        None,
    )
    if player_index is None:
        return []
    return [
        creature.get("name", "Unknown")
        for creature in ordered[:player_index]
        if creature.get("type") != "player"
        and creature.get("status", "alive").lower()
        not in {"dead", "defeated"}
    ]


def _living_turn_window_from_player(encounter_data):
    """Return the submitted player turn followed by every living later actor."""
    creatures = (
        encounter_data.get("creatures", [])
        if isinstance(encounter_data, dict)
        else []
    )
    ordered = sorted(
        (
            creature
            for creature in creatures
            if isinstance(creature, dict)
            and creature.get("status", "alive").lower()
            not in {"dead", "defeated"}
        ),
        key=lambda creature: creature.get("initiative", 0),
        reverse=True,
    )
    player_index = next(
        (
            index
            for index, creature in enumerate(ordered)
            if creature.get("type") == "player"
        ),
        None,
    )
    if player_index is None:
        return []
    return [
        creature.get("name", "Unknown")
        for creature in ordered[player_index:]
    ]


def _automatic_retry_window(encounter_id, encounter, action, actor_ids, automatic):
    if action != "continue" or not automatic or not actor_ids:
        return None
    state = encounter["combatState"]
    return (encounter_id, state["round"], state["revision"], state["turnCursor"], tuple(actor_ids))


def _agentic_actor_window(encounter_data):
    """Return (actor IDs, automatic) from persisted state/recovery."""
    state = ensure_combat_state(encounter_data)
    recovery = recovery_action(encounter_data)
    if recovery["action"] in {"regenerate_intent", "apply_staged_events"}:
        actor_ids = list(recovery["pendingTurn"].get("actorIds", []))
    elif recovery["action"] in {
        "deliver_committed_events",
        "pause_invalid_delivery",
        "pause_untimed_incapacitation",
        "pause_recovery_conflict",
    }:
        actor_ids = []
    else:
        actor_ids = expected_automatic_actor_ids(encounter_data)
        if not actor_ids:
            actor_ids = expected_player_window_ids(encounter_data)
    automatic = recovery["action"] in {
        "apply_staged_events",
        "advance_effect_clock",
        "deliver_committed_events",
        "pause_invalid_delivery",
        "pause_untimed_incapacitation",
        "pause_recovery_conflict",
    } or (
        recovery["action"] == "regenerate_intent"
        and recovery["pendingTurn"].get("clockOnly") is True
    ) or (
        bool(actor_ids)
        and all(
            resolve_creature_controller(
                combatant_by_id(encounter_data, actor_id),
                encounter_data.get("combatState") or {},
            )
            == "actor_agent"
            for actor_id in actor_ids
        )
    )
    return actor_ids, automatic


def _targets_show_combat_progress(encounter, targets):
    """Use recorded targets and applied HP, including misses and ally heals."""
    for target in targets or ():
        if is_hostile(combatant_by_id(encounter, target.get("combatantId"))):
            return True
        before, after = target.get("hpBefore"), target.get("hpAfter")
        if type(before) is int and type(after) is int and before != after:
            return True
    return False


def _stalled_automatic_round(encounter, recovery, path_manager, monster_templates):
    """Decide from the previous committed round and the next initiative seats."""
    if recovery["action"] != "continue" or not expected_automatic_actor_ids(encounter):
        return False
    state = encounter["combatState"]
    initiative = set(state["initiativeOrder"]) & initiative_eligible_ids(encounter)
    rows = [row for row in encounter["creatures"] if row.get("combatantId") in initiative]
    if any(is_turn_eligible(row) and resolve_creature_controller(row, state) == "human" for row in rows):
        return False
    party = [row for row in rows if is_party_member(row)]
    party_ids = {row["combatantId"] for row in party}
    previous = round_events(encounter, state["round"] - 1)
    if not previous or any(
        _targets_show_combat_progress(encounter, event.get("targets"))
        for event in previous if event.get("actorId") in party_ids
    ):
        return False

    held = [row for row in party if is_down(row) or incapacitated(row)]
    if not held:
        return True
    from core.combat.resolver import plan_effect_ticks

    _, sheets = _agentic_combat_context(encounter, path_manager, monster_templates)
    return not any(
        plan_effect_ticks(
            sheets, trigger, encounter=encounter,
            holder={"owner": row.get("name"), "combatantId": row["combatantId"]},
        )
        for row in held for trigger in ("end_of_round", "end_of_turn")
    )


def _opening_preroll_context(encounter_data, preroll_text):
    """Keep cached dice mechanical, but omit them from typed no-action T044."""
    return "" if combat_provenance(encounter_data) == "typed" else preroll_text


def _opening_npc_sheets(encounter_data):
    """#1900: the npc rows' sheets by row name, for the opening's asleep line
    (a woken sleeper's wake effect is on its sheet). {} when unreadable."""
    sheets = {}
    try:
        from utils.module_path_manager import ModulePathManager

        party_tracker = safe_json_load("party_tracker.json") or {}
        path_manager = ModulePathManager(str(party_tracker.get("module") or "").replace(" ", "_") or None)
        for creature in encounter_data.get("creatures", []) or []:
            if not isinstance(creature, dict) or creature.get("type") != "npc" or creature.get("statsPending") is True:
                continue
            sheet, _filename = load_npc_with_fuzzy_match(creature.get("name"), path_manager, encounter_data, creature)
            if isinstance(sheet, dict):
                sheets[creature.get("name")] = sheet
    except Exception as exc:
        debug("COMBAT_OPENING: npc sheets unreadable (%s)" % exc, category="combat_events")
    return sheets


def _build_initial_combat_prompt(
    encounter_data,
    dynamic_state,
    initiative_order,
    preroll_text,
    initial_prompt_text,
    woken_sheets=None,
):
    """Build the exact T044 opening request from prepared prompt surfaces.
    ``woken_sheets``: the sheets #1900's wake just wrote, by row name; they
    take precedence over the lookup for the asleep line."""
    opening_preroll_text = _opening_preroll_context(
        encounter_data, preroll_text
    )
    # D-242 consumer 4: a party member already down at combat start.
    down_rules = down_scene_rules_from_encounter(encounter_data)
    down_block = f"\n\n{down_rules}" if down_rules else ""
    from core.generators.combat_builder import surprise_opening_rules

    opening_sheets = _opening_npc_sheets(encounter_data)
    opening_sheets.update(woken_sheets or {})
    surprise_rules = surprise_opening_rules(encounter_data, opening_sheets)
    if surprise_rules:
        down_block += f"\n\n{surprise_rules}"
    from core.generators.combat_builder import opening_action_rules

    opening_rules = opening_action_rules(encounter_data)
    if opening_rules:
        down_block += f"\n\n{opening_rules}"
    # #1483: Encounter Details carries participation for a typed encounter.
    participation_line = ""
    if any(
        participation_of(encounter_data, creature.get("combatantId"))
        for creature in (encounter_data or {}).get("creatures", []) or []
        if isinstance(creature, dict)
    ):
        participation_line = (
            "\n- 'participation' field (Encounter Details): 'active' is in the "
            "fight; 'observer' is present and only watching, on no side unless "
            "it joins later: describe it as an onlooker, never as standing with "
            "either side."
        )
    return f"""Dungeon Master Note: Respond with valid JSON containing a 'narration' field, 'combat_round' field, and an 'actions' array. This is the start of combat, so please describe the scene and set initiative order, but don't take any actions yet. Start off by hooking the player and engaging them for the start of combat the way any world class dungeon master would.{down_block}

Important Character Field Definitions:
- 'status' field: Overall life/death state - ONLY use 'alive', 'dead', 'unconscious', or 'defeated' (lowercase)
- 'condition' field: 5e status conditions - use 'none' when no conditions, or valid 5e conditions like 'blinded', 'charmed', 'poisoned', etc.
- NEVER set condition to 'alive' - that goes in the status field
- NEVER set status to 'none' - use 'alive' for conscious characters{participation_line}

Combat Round Tracking:
- MANDATORY: Include "combat_round": 1 in your response (this is round 1)
- Track rounds throughout combat and increment when all creatures have acted

Current dynamic state for all creatures:
{dynamic_state}

Initiative Order: {initiative_order}

{opening_preroll_text}

Player: {initial_prompt_text}"""


def _automatic_turn_continuation_text(
    actor_names, player_name, skipped_notice=None, human_is_down=False
):
    """Render one continuation message from already-resolved actor labels.

    ``human_is_down`` is the encounter value ``is_down`` of the human creature
    (D-242): when the player character is down there is no player window to
    stop at, so the stop clause is replaced rather than inviting a player
    input request the resolver would reject.
    """
    required_actors = ", ".join(actor_names)
    skipped_context = f" {skipped_notice}" if skipped_notice else ""
    if human_is_down:
        return (
            "System combat continuation: resolve these living non-player "
            "turns in strict initiative order: "
            f"{required_actors}. No player action this round: the player "
            f"character {player_name} is down and cannot act. This is not "
            f"a submitted player action.{skipped_context}"
        )
    return (
        "System combat continuation: resolve these living non-player "
        "turns in strict initiative order before asking for the "
        f"player's action: {required_actors}. Stop at "
        f"{player_name} and request player input. This is not "
        f"a submitted player action.{skipped_context}"
    )


def _delivery_history_input(automatic_presentation, final_user_input):
    """Keep enriched human input unless an automatic display projection exists."""
    return (
        automatic_presentation
        if automatic_presentation is not None
        else final_user_input
    )


def _agentic_turn_request_context(
    provider_input, presentation_history_input, presentation_prefix
):
    """Keep T096 mechanics separate from the existing delivery presentation."""
    return provider_input, {
        "historyInput": presentation_history_input,
        "displayPrefix": presentation_prefix or "",
    }


def _combat_delivery_marker(message):
    """Return the durable combat delivery ID embedded in assistant history."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    top_level = message.get("message_id")
    if isinstance(top_level, str) and top_level:
        return top_level
    content = message.get("content")
    if not isinstance(content, str):
        return None
    try:
        payload = json.loads(content)
    except (TypeError, ValueError):
        return None
    marker = payload.get("_combatDeliveryId") if isinstance(payload, dict) else None
    return marker if isinstance(marker, str) and marker else None


def _is_clock_only_delivery(events):
    """Recognize the sole engine event of a clock-only window, including replay."""
    if not isinstance(events, list) or len(events) != 1:
        return False
    event = events[0]
    if not isinstance(event, dict) or event.get("actorId") != "combat-clock":
        return False
    outcome = event.get("outcome")
    return isinstance(outcome, dict) and outcome.get("kind") in ("effectClock", "standoff")


def _history_has_combat_delivery(conversation_history, delivery_id):
    return any(
        _combat_delivery_marker(message) == delivery_id
        for message in (conversation_history or [])
    )


def recover_pending_combat_output():
    """Replay one persisted combat narration into the active player sink.

    This is safe to call from a web reconnect. It never invokes a model or
    reapplies mechanics. A receipt is acknowledged only when both the combat
    history marker and the stable-ID player-output delivery exist.
    """
    party = safe_json_load("party_tracker.json") or {}
    encounter_id = (party.get("worldConditions") or {}).get(
        "activeCombatEncounter"
    )
    if not isinstance(encounter_id, str) or not encounter_id:
        return False
    if ".." in encounter_id or "/" in encounter_id or "\\" in encounter_id:
        return False
    encounter_path = os.path.join(
        "modules", "encounters", "encounter_%s.json" % encounter_id
    )
    encounter = safe_json_load(encounter_path)
    if not isinstance(encounter, dict):
        return False
    delivery = (encounter.get("combatState") or {}).get("pendingDelivery")
    if not valid_pending_delivery(delivery):
        return False
    delivery_id = delivery.get("deliveryId")
    narration = delivery.get("narration")
    if not (
        isinstance(delivery_id, str)
        and delivery_id
        and isinstance(narration, str)
        and narration.strip()
    ):
        return False
    prefix = delivery.get("displayPrefix")
    rendered = (
        "%s\n\n%s" % (prefix.strip(), narration.strip())
        if isinstance(prefix, str) and prefix.strip()
        else narration.strip()
    )
    if not _display_combat_narration(rendered, message_id=delivery_id):
        return False
    # Reconnect owns durable player-output replay only. The combat loop remains
    # the sole receipt acknowledger, avoiding a race where this handler clears
    # a receipt after the loop selects it but before orchestration re-inspects
    # state. Stable cache IDs make repeated reconnect delivery idempotent.
    return True


_HERO_YIELD_PROMPT = "Surrender and leave this fight?"
_HERO_YIELD_QUESTION = _HERO_YIELD_PROMPT + " Type %s to confirm, or type another action."


def _read_yield_choice(question):
    """Give each read its own button or terminal code, even after Load."""
    import sys
    import uuid
    from utils.player_notice import show_player_notice

    web_read = getattr(sys.stdin, "read_hero_yield", None)
    if web_read is not None:
        with memory_wait_budget.player_prompt():
            answer = web_read(_HERO_YIELD_PROMPT)
        if answer is True:
            return None, (question, True)
        return answer.strip(), (question, False)

    code = "YIELD-" + uuid.uuid4().hex[:6].upper()
    # Same one-read lifetime as a declared action: visible on reconnect
    # until answered, then retired. Never put a confirmation in the box.
    show_player_notice(_HERO_YIELD_QUESTION % code, opening_action=True)
    with memory_wait_budget.player_prompt():
        answer = input("").strip()
    if answer == code:
        return None, (question, True)
    return answer, (question, False)


def _offer_opening_action(text):
    """#882: show the player's declared first action at their first turn and
    offer it as the composer's text (web); the terminal sends it on Enter."""
    from utils.player_notice import show_player_notice
    from web.shared_state import emit_player_output, has_player_output_sink

    sentence = text if text.endswith((".", "!", "?")) else text + "."
    line = "Your declared action: %s Send it as is, or type another action." % sentence
    if not has_player_output_sink():
        print(line.replace("Send it as is", "Press Enter to send it"))
        return
    # #882: both belong to this read. Only the notice survives a page reload.
    show_player_notice(line, opening_action=True)
    emit_player_output({"type": "input_suggestion", "channel": "input_suggestion",
                        "content": text, "opening_action": True})


def _give_line_back(text):
    """Return a fight line the game could not carry out, as a turn's words come
    back (#1960): into the web box, never sent by itself. A terminal has no
    box: True, and an empty Enter at the next read sends it."""
    from web.shared_state import emit_player_output, has_player_output_sink

    if not has_player_output_sink():
        print("Press Enter to send it again, or type something else.")
        return True
    emit_player_output({"type": "input_suggestion", "channel": "input_suggestion",
                        "content": text, "reason": "lost_words"})
    return False


def _refused_fight_turn(refused, json_file_path, typed, rolled=False):
    """What a refused call leaves in an open fight: (the line for the player,
    their words to give back or None). The turn itself is kept (#1087), and
    the same words again are the same action, never a second one (#1118).
    ``rolled``: the words answered the game's own roll request."""
    from core.managers.combat_transaction import live_exchanges

    encounter = safe_json_load(json_file_path) or {}
    _ids, automatic = _agentic_actor_window(encounter)
    words = None
    if not automatic:
        words = typed if isinstance(typed, str) and typed.strip() else None
        if rolled and not _open_weapon_roll_prompt(json_file_path):
            # The roll was taken: what still waits is the action it belongs to.
            exchanges = live_exchanges((encounter.get("combatState") or {}).get("pendingTurn"))
            last = exchanges[-1] if exchanges else {}
            words = last.get("spokenInput") or last.get("playerInput")
    line = fight_refusal_line(classify_provider_error(refused), "combat_go_on" if automatic else "combat")
    return line, words


def _open_weapon_roll_prompt(json_file_path):
    """Item 3: the [ROLL] request of an open code-issued weapon roll phase."""
    try:
        state = (safe_json_load(json_file_path) or {}).get("combatState") or {}
        record = (state.get("pendingTurn") or {}).get("weaponAttack")
    except Exception:
        return None
    if (
        isinstance(record, dict)
        and record.get("ready") is not True
        and isinstance(record.get("dice"), str)
    ):
        return "[ROLL] %s%s (Enter: the game rolls): " % (
            record["dice"],
            (" damage, one number for each"
             if record.get("damageRiders") or (record.get("spell") or {}).get("type") == "auto_hit"
             else " damage total")
            if record.get("phase") == "damage" else "",
        )
    return None


def _open_line_roll(json_file_path):
    """#1811: the typed roll the next combat line answers, or None."""
    try:
        state = (safe_json_load(json_file_path) or {}).get("combatState") or {}
        return open_roll_request(state.get("pendingTurn"))
    except Exception as exc:
        debug("COMBAT_LOOP: the open roll could not be read: %s: %s" % (type(exc).__name__, exc),
              category="combat_events")
        return None


def _agentic_combat_context(encounter_data, path_manager, monster_templates):
    """Build exact character paths plus read-only sheets for intent selection."""
    character_paths = {}
    context_sheets = {}
    for creature in encounter_data.get("creatures", []):
        name = creature.get("name")
        if not name:
            continue
        if creature.get("type") == "player":
            filename = normalize_character_name(name)
            path = path_manager.get_character_path(filename)
            sheet = safe_json_load(path)
            if isinstance(sheet, dict):
                character_paths[name] = path
                context_sheets[name] = sheet
        elif creature.get("type") == "npc":
            if creature.get("statsPending") is True:
                # #1447: no sheet yet; the first intent that targets it builds one.
                continue
            sheet, filename = load_npc_with_fuzzy_match(name, path_manager, encounter_data, creature)
            if isinstance(sheet, dict) and filename:
                character_paths[name] = path_manager.get_character_path(filename)
                context_sheets[name] = sheet
        elif creature.get("type") == "enemy":
            monster_type = creature.get("monsterType")
            sheet = monster_templates.get(monster_type)
            if isinstance(sheet, dict):
                context_sheets[name] = sheet
    return character_paths, context_sheets


def _combat_prompt_stats(player_info, fresh_player_data=None):
    """Read prompt numbers from fresh state without replacing legacy in-memory data."""
    source = fresh_player_data if isinstance(fresh_player_data, dict) else player_info
    source = source if isinstance(source, dict) else {}
    try:
        from core.effects.effective import effective_sheet

        source = effective_sheet(source)
    except Exception:
        pass
    return {
        "name": source.get("name") or (player_info or {}).get("name", "Player"),
        "hitPoints": source.get("hitPoints", 0),
        "maxHitPoints": source.get("maxHitPoints", 0),
        "experience_points": source.get("experience_points", 0),
        "exp_required_for_next_level": source.get("exp_required_for_next_level", 0),
    }


def _finalize_combat_validation_history(
    conversation_history,
    initial_conversation_length,
    ai_response,
    valid_response,
    current_round=1,
):
    """Discard every rejected T045 candidate and its validation feedback.

    Only a response accepted by T040 may cross the state-mutation boundary.
    The prefix includes the player's composed input, so a failed attempt remains
    recoverable without persisting rejected assistant output.
    """
    cleaned_history = conversation_history[:initial_conversation_length]
    if not valid_response or not ai_response:
        cleaned_history.append(
            {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "plan": (
                            "No combat action was applied because validation failed."
                        ),
                        "narration": T045_REJECTED_ACTION_NARRATION,
                        "combat_round": current_round,
                        "actions": [],
                    }
                ),
            }
        )
        return cleaned_history, None

    cleaned_history.append({"role": "assistant", "content": ai_response})
    return cleaned_history, ai_response


def _finalize_initial_combat_scene(
    conversation_history,
    initial_conversation_length,
    candidate_response,
    candidate_valid,
    fallback_narration,
):
    """Persist only a validated T044 scene or a safe no-action fallback."""
    cleaned_history = conversation_history[:initial_conversation_length]
    if candidate_valid and candidate_response:
        selected_response = candidate_response
    else:
        selected_response = json.dumps(
            {
                "narration": fallback_narration,
                "combat_round": 1,
                "actions": [],
            }
        )
    cleaned_history.append({"role": "assistant", "content": selected_response})
    return cleaned_history, selected_response


def log_conversation_structure(conversation):
    """Log the structure of the conversation history for debugging"""
    debug("VALIDATION: Conversation Structure:", category="combat_validation")
    debug(f"Total messages: {len(conversation)}", category="combat_validation")
    
    roles = {}
    for i, msg in enumerate(conversation):
        role = msg.get("role", "unknown")
        content_preview = msg.get("content", "")[:50].replace("\n", " ") + "..."
        roles[role] = roles.get(role, 0) + 1
        debug(f"  [{i}] {role}: {content_preview}", category="combat_validation")
    
    debug("Message count by role:", category="combat_validation")
    for role, count in roles.items():
        debug(f"  {role}: {count}", category="combat_validation")
    # Empty line for debug output


_T041_FALLBACK_SUMMARY = (
    "Combat concluded, but the automated narrative summary was unavailable. "
    "The complete combat dialogue has been preserved in the combat history."
)


def _extract_t041_summary(response):
    """Extract nonempty prose from a T041 response or raise ValueError."""
    content = response.choices[0].message.content
    if not isinstance(content, str) or not content.strip():
        raise ValueError("T041 returned empty or non-text content")

    content = content.strip()
    try:
        parsed_summary = json.loads(content)
    except json.JSONDecodeError as exc:
        # Ordinary prose is expected. Text that starts like structured JSON is
        # instead a malformed wrapper and must use the safe fallback.
        if content.startswith(("{", "[")):
            raise ValueError("T041 returned malformed structured content") from exc
        return content

    if isinstance(parsed_summary, str) and parsed_summary.strip():
        return parsed_summary.strip()
    if isinstance(parsed_summary, dict):
        for field in ("narration", "summary", "text", "content", "message"):
            value = parsed_summary.get(field)
            if isinstance(value, str) and value.strip():
                debug(
                    f"Extracted '{field}' from JSON combat summary",
                    category="combat_summary",
                )
                return value.strip()

    raise ValueError("T041 returned JSON without a supported prose field")


# Context views C6: a location keeps its last ENCOUNTER_KEEP fight records;
# older ones fold into one record at the head of the list, so the area file
# and the blocks built from it stay bounded.
ENCOUNTER_KEEP = 8


def _encounter_date(record):
    when = record.get("worldConditions") if isinstance(record, dict) else None
    if not isinstance(when, dict):
        return "an unknown date"
    return "%s %s %s" % (when.get("day", "?"), when.get("month", "?"), when.get("year", "?"))


def fold_location_encounters(encounters, keep=ENCOUNTER_KEEP):
    """Fold the oldest records of a location's encounters[] in place so at
    most `keep` recent records remain after one folded record. The folded
    record keeps the oldest folded encounterId (schema-valid), the latest
    folded date, a one-line summary and the count under "folded". Returns
    the number of records folded by this call."""
    if not isinstance(encounters, list):
        return 0
    records = [item for item in encounters if isinstance(item, dict)]
    folded = records[0] if records and isinstance(records[0].get("folded"), int) else None
    recent = records[1:] if folded is not None else records
    if len(recent) <= keep:
        return 0
    older = recent[:-keep]
    recent = recent[-keep:]
    count = (folded.get("folded", 0) if folded is not None else 0) + len(older)
    first_id = folded.get("encounterId") if folded is not None else older[0].get("encounterId")
    first_date = folded.get("foldedFrom") if folded is not None else _encounter_date(older[0])
    last = older[-1]
    record = {
        "encounterId": first_id,
        "summary": "%d earlier fights here were folded: from %s (%s) through %s (%s)." % (
            count, first_id, first_date, last.get("encounterId"), _encounter_date(last)),
        "impact": "Folded record of earlier encounters at this location.",
        "worldConditions": copy.deepcopy(last.get("worldConditions")),
        "folded": count,
        "foldedFrom": first_date,
    }
    encounters[:] = [record] + recent
    return len(older)


def _next_encounter_number(encounters):
    """One more than the largest -E<n> suffix present, folded records
    included, so a fallback id never repeats one after a fold."""
    highest = 0
    for item in encounters if isinstance(encounters, list) else []:
        value = item.get("encounterId") if isinstance(item, dict) else None
        if isinstance(value, str) and "-E" in value and value.rsplit("-E", 1)[1].isdigit():
            highest = max(highest, int(value.rsplit("-E", 1)[1]))
    return highest + 1


def _append_combat_encounter_to_current_area(current_location_id, new_encounter):
    """Merge one encounter into fresh area state under module refresh.

    ``location_data`` is loaded before combat begins and can be hours old. A
    whole-location replacement after T041 would therefore be able to undo a
    completed T088 NPC reconciliation. Resolve the authoritative module/area
    and change only its encounter list while holding the shared outer fence.
    Busy means wait, never skip (#193 B2-ii, issue #453): a skip lost the
    fight's record, or made the agentic exit repeat its T041 call. Load,
    Reset or Quit still end the wait.
    """
    with wait_for_module_refresh(
        lambda seconds: (
            "Waiting for module work to finish before recording the fight "
            "(%d seconds)." % seconds
        )
    ):
        try:
            authoritative_party = safe_json_load("party_tracker.json")
        except Exception as exc:
            error(
                "FILE_OP: Failed to resolve authoritative party for combat summary",
                exception=exc,
                category="file_operations",
            )
            return False
        if not isinstance(authoritative_party, dict):
            error(
                "FILE_OP: Authoritative party is unavailable for combat summary",
                category="file_operations",
            )
            return False

        world_conditions = authoritative_party.get("worldConditions")
        if (
            not isinstance(world_conditions, dict)
            or world_conditions.get("currentLocationId") != current_location_id
        ):
            warning(
                "Combat summary area update skipped because the party moved",
                category="encounter_setup",
            )
            return False

        current_module = authoritative_party.get("module", "")
        if not isinstance(current_module, str):
            return False
        current_area_id = world_conditions.get("currentAreaId")
        if not isinstance(current_area_id, str) or not current_area_id:
            return False
        from core.managers.current_location import NO_LOCATION, NOT_FOUND, OK, read_current_location

        # #448's one reader: strict, so a damaged area is never written back
        # with its bad bytes replaced (#850).
        read = read_current_location(authoritative_party)
        area_file = read.area_file
        if read.status in (NOT_FOUND, NO_LOCATION):
            warning(
                "Combat summary area update skipped because the location "
                "is no longer present",
                category="encounter_setup",
            )
            return False
        if read.status != OK:
            error(
                f"FILE_OP: Failed to load area file: {read.detail}",
                category="file_operations",
            )
            return False
        # Sanitized as safe_json_load read it, so a healthy area is written
        # back exactly as before; the new encounter is appended unchanged.
        area_data = sanitize_dict(read.area)

        target_location = next(
            (
                location
                for location in area_data["locations"]
                if isinstance(location, dict)
                and location.get("locationId") == current_location_id
            ),
            None,
        )
        if target_location is None:
            warning(
                "Combat summary area update skipped because the location "
                "is no longer present",
                category="encounter_setup",
            )
            return False

        encounters = target_location.get("encounters")
        if not isinstance(encounters, list):
            encounters = []
            target_location["encounters"] = encounters
        # Agentic completion has a stable record ID because encounter IDs can
        # be recycled after resets. Legacy callers fall back to exact
        # encounter-ID-and-summary matching. A reconnect after the area write
        # but before the receipt must reuse the existing record.
        completion_id = new_encounter.get("combatCompletionId")
        existing = next(
            (
                item
                for item in encounters
                if isinstance(item, dict)
                and (
                    (
                        completion_id
                        and item.get("combatCompletionId") == completion_id
                    )
                    or (
                        not completion_id
                        and item.get("encounterId")
                        == new_encounter.get("encounterId")
                        and item.get("summary") == new_encounter.get("summary")
                    )
                )
            ),
            None,
        )
        if existing is not None:
            if isinstance(existing.get("summary"), str):
                new_encounter["summary"] = existing["summary"]
            return True
        encounters.append(new_encounter)
        fold_location_encounters(encounters)

        if not safe_write_json(area_file, area_data):
            error(
                f"FILE_OP: Failed to save area file: {area_file}",
                category="file_operations",
            )
            return False
        debug(
            f"STATE_CHANGE: Encounter {new_encounter.get('encounterId')} "
            f"added to {area_file}.",
            category="encounter_setup",
        )
        return True


def _combat_record_state(encounter_id):
    """The combatState of a finished encounter, or None when unreadable."""
    if not encounter_id:
        return None
    try:
        encounter = safe_json_load(
            os.path.join("modules", "encounters", "encounter_%s.json" % encounter_id)
        )
    except Exception:
        return None
    state = encounter.get("combatState") if isinstance(encounter, dict) else None
    return state if isinstance(state, dict) else None


def combat_record_exit_kind(encounter_id):
    """The typed combatState.pipelineMode of a finished encounter (#543).

    None when the encounter record is missing or unreadable; the marker then
    states the contract that holds for every exit.
    """
    state = _combat_record_state(encounter_id)
    return state.get("pipelineMode") if state else None


def combat_record_xp_receipt(encounter_id):
    """The combat XP each member was awarded, from the typed receipt (#726).

    None when the encounter has no receipt (an older save or a fight that
    never applied rewards); the marker then carries no XP line.
    """
    state = _combat_record_state(encounter_id)
    completion = state.get("completion") if state else None
    receipt = completion.get("appliedRewards") if isinstance(completion, dict) else None
    return dict(receipt) if isinstance(receipt, dict) and receipt else None


def _party_companions():
    """The party tracker's partyNPCs, or None when the tracker is missing or
    cannot be read."""
    try:
        party = safe_json_load("party_tracker.json")
    except Exception:
        return None
    if not isinstance(party, dict):
        return None
    return [npc for npc in party.get("partyNPCs") or [] if isinstance(npc, dict)]


def _is_companion(creature, companions):
    """Whether a creature is one of the party's companions: by occupant id
    when both carry one; the exact name only as a fallback."""
    occupant_id = creature.get("occupantId")
    for npc in companions:
        if occupant_id and npc.get("occupantId"):
            if npc["occupantId"] == occupant_id:
                return True
        elif npc.get("name") == creature.get("name"):
            return True
    return False


def combat_record_joined_against_party(encounter_id):
    """Who joined this fight against the party, from the typed sceneFacts
    ``joinedHostile`` stamp (#1415 follow-up; ruling on #1403): name, the
    occupant id or partyNPC, how the fight left them, and who they turned on.
    None when nobody joined. Code records; the DM decides what it means."""
    from core.nql.occupants import creature_outcome

    if not encounter_id:
        return None
    try:
        encounter = safe_json_load(
            os.path.join("modules", "encounters", "encounter_%s.json" % encounter_id)
        )
    except Exception:
        return None
    if not isinstance(encounter, dict):
        return None
    # fail forward: an unreadable tracker gives the record no partyNPC flags
    companions = _party_companions() or []

    joined = []
    for row in (encounter.get("sceneFacts") or {}).get("participants") or []:
        stamp = row.get("joinedHostile") if isinstance(row, dict) else None
        creature = combatant_by_id(encounter, row.get("combatantId")) if isinstance(stamp, dict) else None
        if creature is None:
            continue
        if normalize_status(creature.get("status")) == "dead":
            outcome = "died"
        else:
            outcome = creature_outcome(creature) or "still standing"
        entry = {"name": creature.get("name"), "outcome": outcome}
        if creature.get("occupantId"):
            entry["occupantId"] = creature["occupantId"]
        if _is_companion(creature, companions):
            entry["partyNPC"] = True
        if stamp.get("by"):
            entry["by"] = combatant_presentation_name(encounter, stamp["by"])
        joined.append(entry)
    return joined or None


# #1946 (owner D-1946-3): a row whose stored scene participation is one of
# these did not take part in the fight; it is left out of the end state.
_END_STATE_LEFT_OUT = ("hidden", "unaware")


def _stored_participation(encounter, combatant_id):
    """#1946: the raw sceneFacts participation stored for a row, or None.
    Read as stored: participation_of maps hidden and unaware to None."""
    if not combatant_id:
        return None
    for row in ((encounter or {}).get("sceneFacts") or {}).get("participants") or []:
        if isinstance(row, dict) and row.get("combatantId") == combatant_id:
            value = row.get("participation")
            return value if isinstance(value, str) else None
    return None


# #1952: the end state's words for a seated sleeper (#1900) whose sleep ended
# during the fight, and the stated names that would contradict them.
_ASLEEP_AT_START_TEXT = "asleep when the fight began, awake at its end"
_ASLEEP_STATED = ("unconscious", "asleep")


def _woken_at_round_end(encounter):
    """#1952 (a): the combatantIds whose own wake effect expired at a round's
    end, from the compact round events the encounter still keeps (the last
    three rounds). Matched typed: an expired tick whose effectId is that
    row's wake id and whose name is the wake effect's."""
    from core.combat import sleeper

    wanted = {}
    for creature in (encounter or {}).get("creatures") or []:
        if isinstance(creature, dict) and creature.get("combatantId"):
            wanted[sleeper.wake_effect_id(creature["combatantId"])] = creature["combatantId"]
    store = ((encounter or {}).get("combatState") or {}).get("roundEvents")
    woken = set()
    for events in (store.values() if isinstance(store, dict) else []):
        for event in events if isinstance(events, list) else []:
            for tick in (event.get("effectTicks") or []) if isinstance(event, dict) else []:
                if (
                    isinstance(tick, dict)
                    and tick.get("expired") is True
                    and tick.get("name") == sleeper.WAKE_NAME
                    and tick.get("effectId") in wanted
                ):
                    woken.add(wanted[tick["effectId"]])
    return woken


def combat_end_state(encounter, sheets=None):
    """#1946: how everyone who took part ended the fight, from typed values.

    One entry per encounter row in roster order (name, hitPoints,
    maxHitPoints, status, conditions), by the scene dossier's authority
    rule: a player or npc row with a loaded sheet reads the sheet (the
    completion's effect exit writes the sheets and refreshes woken sleepers),
    any other row reads the row. A row whose stored participation is hidden
    or unaware is left out (D-1946-3). An observer or departed row that is
    alive reads its participation's display. No id or mechanics-only key.

    #1952: an entry also carries ``asleepAtStart: true`` when the row was
    seated asleep and its wake effect expired at a round's end, in the round
    events the encounter still keeps. Only on an entry whose status is alive
    and where neither the row's nor the sheet's conditions name unconscious
    or asleep. Waking at fight close does not produce a round-end event."""
    from core.combat import sleeper
    from core.effects.effective import effective_sheet
    from core.managers import fight_effect_release
    from core.managers.combat_state import PARTICIPATION_DISPLAY

    sheets = sheets if isinstance(sheets, dict) else {}
    woken = _woken_at_round_end(encounter)
    ended = {}
    for grant in fight_effect_release.committed_grants(encounter):
        ended.setdefault(grant["combatantId"], []).append({
            "name": grant["name"], "conditions": grant["conditions"],
        })
    entries = []
    for creature in (encounter or {}).get("creatures") or []:
        if not isinstance(creature, dict):
            continue
        combatant_id = creature.get("combatantId")
        participation = _stored_participation(encounter, combatant_id)
        if participation in _END_STATE_LEFT_OUT:
            continue
        name = (
            combatant_presentation_name(encounter, combatant_id, creature.get("name"))
            if combatant_id else creature.get("name")
        )
        if not isinstance(name, str) or not name.strip():
            continue
        sheet = sheets.get(creature.get("name"))
        reads_sheet = (
            creature.get("type") in ("player", "npc")
            and creature.get("statsPending") is not True
            and isinstance(sheet, dict)
        )
        if reads_sheet:
            hit_points = sheet.get("hitPoints")
            try:
                max_hit_points = effective_sheet(sheet).get("maxHitPoints")
            except Exception:
                max_hit_points = None
            if max_hit_points is None:
                max_hit_points = sheet.get("maxHitPoints", creature.get("maxHitPoints"))
            stored = sheet.get("status", creature.get("status"))
            listed = sheet.get("condition_affected")
        else:
            hit_points = creature.get("currentHitPoints")
            max_hit_points = creature.get("maxHitPoints")
            stored = creature.get("status")
            listed = creature.get("conditions")
        if participation in PARTICIPATION_DISPLAY and normalize_status(stored) == "alive":
            status = PARTICIPATION_DISPLAY[participation]
        else:
            status = display_status(creature, stored, encounter=encounter)
        conditions = []
        for item in listed if isinstance(listed, list) else []:
            if isinstance(item, str) and item.strip() and item.strip() not in conditions:
                conditions.append(item.strip())
        entry = {
            "name": name,
            "hitPoints": hit_points,
            "maxHitPoints": max_hit_points,
            "status": status,
            "conditions": conditions,
        }
        if (
            combatant_id in woken
            and status == "alive"
            and not any(item.casefold() in _ASLEEP_STATED for item in conditions)
            and not (reads_sheet and sleeper.states_unconscious(sheet))
            and not any(
                isinstance(item, str) and item.strip().casefold() in _ASLEEP_STATED
                for item in creature.get("conditions") or []
            )
        ):
            entry["asleepAtStart"] = True
        if combatant_id in ended:
            entry["endedEffects"] = ended[combatant_id]
        entries.append(entry)
    return entries


def _end_state_sheets(encounter, character_paths=None):
    """#1946: the player and npc sheets combat_end_state reads, fresh from
    disk: the completion's own paths, or the ones _agentic_combat_context
    finds for the encounter (enemies have no sheet)."""
    if character_paths is None:
        from utils.module_path_manager import ModulePathManager

        party_tracker = safe_json_load("party_tracker.json") or {}
        module_name = str(party_tracker.get("module") or "").replace(" ", "_") or None
        character_paths, _sheets = _agentic_combat_context(
            encounter, ModulePathManager(module_name), {}
        )
    sheets = {}
    for name, path in (character_paths or {}).items():
        sheet = safe_json_load(path)
        if isinstance(sheet, dict):
            sheets[name] = sheet
    return sheets


def end_state_sentence(entries):
    """#1946: the end state as one sentence for the after-fight transcript,
    in _round_facts_text's creature-state form; "" for no entries."""
    parts = []
    for entry in entries or []:
        piece = "%s: HP %s/%s, %s" % (
            entry.get("name"), entry.get("hitPoints"), entry.get("maxHitPoints"), entry.get("status"),
        )
        if entry.get("asleepAtStart") is True:
            # #1952: the state the opening's "Asleep:" note named, answered.
            piece += ", " + _ASLEEP_AT_START_TEXT
        if entry.get("conditions"):
            piece += ", conditions " + ", ".join(entry["conditions"])
        parts.append(piece)
    return (_END_STATE_LEAD + "; ".join(parts) + ".") if parts else ""


_END_STATE_LEAD = "State at the end of the fight: "


def _xp_message_saved(conversation_history, base_text):
    """#1952 (C1): whether the transcript already holds this fight's XP
    message: a user message equal to the base text (the XP text and the
    standoff sentence, the message before #1946), or that base followed by
    the end state's own lead, whatever end state it carried (one saved by an
    earlier build, before a resume on this one, differs only after it)."""
    for message in conversation_history or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and (
            content == base_text or content.startswith(base_text + " " + _END_STATE_LEAD)
        ):
            return True
    return False


_RETREAT_TOGETHER = (
    "After this retreat the downed companions remain with the party, unconscious until actual recovery. "
    "Do not describe them as left behind, captured or needing retrieval."
)


def _retreat_together(encounter, sheets):
    """Only an actual flight with a still-down, still-rostered companion."""
    from core.managers.combat_state import has_left_fight, party_withdrawn

    if (combat_provenance(encounter) != "typed" or not sheets
            or (encounter.get("combatState") or {}).get("pipelineMode") != "agentic"):
        return False
    rows = encounter.get("creatures") or []
    if not all(isinstance(c, dict) and isinstance(c.get("combatantId"), str) for c in rows):
        return False
    if not party_withdrawn(encounter):
        return False
    members = initiative_eligible_ids(encounter)
    fighters = [c for c in rows if c["combatantId"] in members
                and c.get("faction") == "party"
                and _stored_participation(encounter, c["combatantId"]) == "active"]
    if not any(has_left_fight(c) and c.get("resolution") == "fled"
               and type(c.get("currentHitPoints")) is int and c["currentHitPoints"] > 0
               for c in fighters):
        return False
    companions = _party_companions() or []
    for row in fighters:
        name = row.get("name")
        if (row.get("type") != "npc" or not isinstance(name, str) or not name or row.get("resolution")
                or type(row.get("currentHitPoints")) is not int
                or row.get("status") != "unconscious" or row.get("currentHitPoints") != 0):
            continue
        sheet = sheets.get(name)
        if (isinstance(sheet, dict) and sheet.get("name") == name and sheet.get("status") == "unconscious"
                and type(sheet.get("hitPoints")) is int and sheet["hitPoints"] == 0
                and sum(_is_companion(row, [npc]) for npc in companions) == 1):
            return True
    return False


def _combat_record_facts(encounter_id):
    """Read the end state and retreat from the same closed encounter and sheets."""
    if not encounter_id:
        return None, False
    try:
        encounter = safe_json_load(
            os.path.join("modules", "encounters", "encounter_%s.json" % encounter_id)
        )
    except Exception:
        return None, False
    if not isinstance(encounter, dict):
        return None, False
    try:
        sheets = _end_state_sheets(encounter)
    except Exception as exc:
        debug("COMBAT_RECORD: end-state sheets unreadable (%s)" % exc, category="combat_events")
        sheets = {}
    end_state = combat_end_state(encounter, sheets) or None
    try:
        together = _retreat_together(encounter, sheets)
    except (AttributeError, KeyError, TypeError, ValueError):
        # An incomplete older record must still deliver its original end state.
        together = False
    return end_state, together


def combat_record_end_state(encounter_id):
    return _combat_record_facts(encounter_id)[0]


def closed_combat_marker(encounter_id, dialogue_summary):
    """The same historical handoff for an ordinary or resumed close."""
    end_state, together = _combat_record_facts(encounter_id)
    marker = render_combat_record_marker(
        "Combat Summary: " + dialogue_summary,
        combat_record_exit_kind(encounter_id),
        combat_record_xp_receipt(encounter_id),
        combat_record_joined_against_party(encounter_id),
        end_state,
    )
    return marker + "\n" + _RETREAT_TOGETHER if together else marker


def render_combat_record_marker(summary_line, exit_kind=None, xp_receipt=None,
                                joined_against_party=None, end_state=None):
    """Return the historical combat record appended to the main history.

    ``summary_line`` is the "Combat Summary: ..." line. The normal flow and the
    resumed-combat flow both append this exact text so the DM treats the fight
    as history and does not re-award its changes (#253).

    ``exit_kind`` is the encounter's typed pipelineMode (#543). The agentic exit
    commits HP, slots, effects, ammunition, existing item quantities and XP, and
    never adds an item or currency; the legacy exit runs the fight's own
    character updates, which may. The record states only what that exit wrote,
    so a summary's narrated loot is never presented as owned.

    ``xp_receipt`` is the encounter's typed combat XP receipt (#726). On the
    agentic exit it is stated as data, so the amount already awarded is a fact
    rather than something read back out of the summary's prose.

    ``joined_against_party`` is combat_record_joined_against_party's list. On
    the agentic exit it is stated as data; their attitude and party place are
    left for the DM to decide.

    ``end_state`` is combat_record_end_state's list (#1946): on the agentic
    exit, everyone who took part, as the fight left them, stated as data.
    """
    if exit_kind == "agentic":
        contract = (
            "IMPORTANT: The combat system already applied this fight's HP, spell "
            "slot, effect, ammunition, consumable and combat XP changes; the "
            "current character sheets show them, so do not re-emit them. This "
            "combat adds no new item and no currency to any inventory: something "
            "this summary describes being taken is owned only once a later "
            "accepted action adds it and the character sheet lists it."
        )
        if xp_receipt:
            contract += (
                "\nCombat XP already applied by the combat system: "
                + json.dumps(xp_receipt, sort_keys=True)
                + "."
            )
        if joined_against_party:
            contract += (
                "\nJoined against the party in this fight (typed): "
                + json.dumps(joined_against_party, sort_keys=True)
                + ". Their attitude and party membership are unchanged; "
                "setOccupantAttitude and updatePartyNPCs are yours to use if the "
                "story calls for it."
            )
        if end_state:
            contract += (
                "\nEveryone in this fight as it ended (typed): "
                + json.dumps(end_state, sort_keys=True)
                + "."
            )
    else:
        contract = (
            "IMPORTANT: The changes this fight's turns applied are on the current "
            "character sheets; do not re-emit them. Something this summary "
            "describes (an item, treasure or currency) that no character sheet "
            "lists was not applied, and is owned only once a later accepted "
            "action adds it."
        )
    return (
        "[COMBAT CONCLUDED - HISTORICAL RECORD]\n"
        + summary_line
        + "\n[END OF COMBAT RECORD - Please continue the narrative after this combat]"
        "\n\n" + contract
    )


def summarize_dialogue(
    conversation_history_param,
    location_data,
    party_tracker_data,
    require_persistence=False,
    completion_record_id=None,
    retreat_together=False,
):
    debug("AI_CALL: Activating the third model...", category="ai_operations")
    
    # Extract clean narrative content from conversation history
    clean_conversation = []
    for message in conversation_history_param:
        if message.get("role") == "system":
            continue  # Skip system messages
        elif message.get("role") == "user":
            clean_conversation.append(f"Player: {message.get('content', '')}")
        elif message.get("role") == "assistant":
            content = message.get("content", "")
            
            # Check for the special "Combat Summary:" message format first
            if content.strip().startswith("Combat Summary:"):
                # Extract the JSON part of the string by removing the prefix
                json_part = content.replace("Combat Summary:", "").strip()
                try:
                    parsed = json.loads(json_part)
                    if isinstance(parsed, dict) and "narration" in parsed:
                        # We found the final summary, use its clean narration
                        clean_conversation.append(f"Dungeon Master: {parsed['narration']}")
                    else:
                        # The content after the prefix was not the expected JSON, use the raw content
                        clean_conversation.append(f"Dungeon Master: {content}")
                except json.JSONDecodeError:
                    # If parsing the JSON part fails, use the raw content as fallback
                    clean_conversation.append(f"Dungeon Master: {content}")
            else:
                # This is a normal combat turn response, not the final summary
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict) and "narration" in parsed:
                        clean_conversation.append(f"Dungeon Master: {parsed['narration']}")
                    else:
                        clean_conversation.append(f"Dungeon Master: {content}")
                except json.JSONDecodeError:
                    # If it's not JSON (e.g., an error message), use the raw content
                    clean_conversation.append(f"Dungeon Master: {content}")
    
    clean_text = "\n\n".join(clean_conversation)
    
    dialogue_summary_prompt = [
        {"role": "system", "content": "Your task is to create a vivid, colorful narrative summary of this combat encounter. Capture the dramatic highs and lows - critical hits, narrow misses, clever tactics, desperate moments, and heroic actions. Write an exciting story that captures the flow and feel of the battle. Include: the initial setup, key turning points, memorable moments, the final blow, total XP awarded, and what remains after combat (defeated foes, environmental changes). Write in past tense as a complete narrative summary, not a play-by-play. Make it engaging and memorable - this will be the permanent record of this battle. Do NOT use markdown formatting (no **, no headers, no bullet points) -- weave XP totals and aftermath into the flowing narrative prose. Use only standard ASCII characters -- no smart quotes, no Unicode, no non-English words."},
        {"role": "user", "content": clean_text}
    ]

    if retreat_together:
        dialogue_summary_prompt[0]["content"] += " " + _RETREAT_TOGETHER

    try:
        # Generate dialogue summary -- select model config per provider.
        from model_config import MODEL_PROVIDER
        if MODEL_PROVIDER in ("openai", "claude"):
            summary_config = config.COMBAT_SUMMARY_GPT54MINI_NONE
        elif MODEL_PROVIDER == "gemini":
            summary_config = config.COMBAT_SUMMARY_GEMINI_FLASH_LOW
        elif MODEL_PROVIDER == "lmstudio":
            summary_config = config.COMBAT_SUMMARY_LMSTUDIO
        else:  # legacy
            summary_config = config.COMBAT_SUMMARY_LEGACY

        # #454: the round's status was cleared; show progress while T041
        # writes the summary (its wait record attaches to this line).
        try:
            from core.managers.status_manager import status_wrapping_up_combat
            status_wrapping_up_combat()
        except Exception as e:
            debug(f"Could not update status: {e}", category="status")

        response = capture_and_fanout("T041", api_client.create_completion,
            _request_provider=MODEL_PROVIDER,
            messages=dialogue_summary_prompt,
            model=summary_config["model"],
            temperature=TEMPERATURE,
            response_format=None,
            **{k: v for k, v in summary_config.items() if k != "model"})

        # Logging and telemetry are best effort and never control combat exit.
        try:
            from utils.api_logger import log_api_call
            log_api_call(
                "combat_summary",
                dialogue_summary_prompt,
                response,
                metadata={"temperature": TEMPERATURE, "context": "dialogue_summary"},
            )
        except Exception as e:
            print(f"[API_LOG] Warning: Failed to log combat summary call: {e}")

        if USAGE_TRACKING_AVAILABLE:
            try:
                track_response(response)
            except Exception:
                pass

        dialogue_summary = _extract_t041_summary(response)
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as e:
        warning(
            f"T041 summary unavailable; preserving transcript and using fallback: {e}",
            category="combat_summary",
        )
        dialogue_summary = _T041_FALLBACK_SUMMARY

    current_location_id = party_tracker_data["worldConditions"]["currentLocationId"]
    debug(f"STATE_CHANGE: Current location ID: {current_location_id}", category="encounter_setup")

    if location_data and location_data.get("locationId") == current_location_id:
        encounter_id = party_tracker_data["worldConditions"].get("activeCombatEncounter", "")
        
        # Debug to identify why encounter_id might be empty
        debug(f"[summarize_dialogue] Retrieved activeCombatEncounter ID: '{encounter_id}'", category="encounter_setup")
        if not encounter_id:
            error("[summarize_dialogue] activeCombatEncounter ID is EMPTY or None. This is the cause of missing encounter IDs.", category="encounter_setup")
            # Try to generate a fallback ID if missing
            existing_encounters = location_data.get("encounters", [])
            next_num = _next_encounter_number(existing_encounters)
            encounter_id = f"{current_location_id}-E{next_num}"
            warning(f"[summarize_dialogue] Generated fallback encounter ID: {encounter_id}", category="encounter_setup")
        
        new_encounter = {
            "encounterId": encounter_id,
            "summary": dialogue_summary,
            "impact": "To be determined",
            "worldConditions": {
                "year": int(party_tracker_data["worldConditions"]["year"]),
                "month": party_tracker_data["worldConditions"]["month"],
                "day": int(party_tracker_data["worldConditions"]["day"]),
                "time": party_tracker_data["worldConditions"]["time"]
            }
        }
        if completion_record_id:
            new_encounter["combatCompletionId"] = completion_record_id
        summary_persisted = _append_combat_encounter_to_current_area(
            current_location_id,
            new_encounter,
        )
        if summary_persisted:
            # A reconnect may have found the already-written encounter. In
            # that case the stored summary is authoritative.
            dialogue_summary = new_encounter.get("summary", dialogue_summary)
            encounters = location_data.get("encounters")
            if not isinstance(encounters, list):
                encounters = []
                location_data["encounters"] = encounters
            if not any(
                isinstance(item, dict)
                and item.get("encounterId") == new_encounter.get("encounterId")
                for item in encounters
            ):
                encounters.append(new_encounter)
                fold_location_encounters(encounters)
        elif require_persistence:
            raise RuntimeError("Combat summary could not be persisted to the current area")
        # adventureSummary field is deprecated - no longer updated to prevent data bloat

        summary_message = f"Combat Summary: {dialogue_summary}"
        if not any(
            message.get("role") == "assistant"
            and message.get("content") == summary_message
            for message in conversation_history_param
        ):
            conversation_history_param.append(
                {"role": "assistant", "content": summary_message}
            )
        conclusion_message = "The combat has concluded. What would you like to do next?"
        if not any(
            message.get("role") == "user"
            and message.get("content") == conclusion_message
            for message in conversation_history_param
        ):
            conversation_history_param.append(
                {"role": "user", "content": conclusion_message}
            )

        debug(f"FILE_OP: Attempting to write to file: {conversation_history_file}", category="file_operations")
        if not safe_write_json(conversation_history_file, conversation_history_param):
            error("FILE_OP: Failed to save conversation history", category="file_operations")
            if require_persistence:
                raise RuntimeError("Combat summary conversation could not be persisted")
        else:
            debug("FILE_OP: Conversation history saved successfully", category="file_operations")
        info("SUCCESS: Conversation history updated with encounter summary.", category="combat_events")
    else:
        error(f"VALIDATION: Location {current_location_id} not found in location data or location data is incorrect.", category="combat_events")
        if require_persistence:
            raise RuntimeError("Combat summary location does not match active location")
    return dialogue_summary


def _capture_combat_episode_best_effort(conversation_history, encounter_data, party_tracker_data):
    """W2 seam shared by both combat-exit paths (legacy + agentic). #2430:
    under a live turn it runs inline with the inline-capture total limit, so
    the turn's close no longer cuts it; without one it is offloaded as before.
    It deepcopies transcript + encounter so the capture reads a stable
    snapshot after the caller archives/clears live state. Fail-open: any
    problem here never affects combat exit, but a Load, Reset or Exit of the
    turn still raises."""
    try:
        if not isinstance(encounter_data, dict) or not isinstance(party_tracker_data, dict):
            return
        import copy as _copy
        from core.npc.episode_capture import capture_fight_episode
        from utils.capture.live_provider_call import get_live_provider_scope
        player_name = ""
        for creature in encounter_data.get("creatures", []) or []:
            if isinstance(creature, dict) and creature.get("type") == "player":
                player_name = str(creature.get("name") or "")
                break
        capture_fight_episode(
            get_live_provider_scope(),
            conversation_history=_copy.deepcopy(list(conversation_history or [])),
            encounter_data=_copy.deepcopy(encounter_data),
            party_tracker_data=_copy.deepcopy(party_tracker_data),
            player_name=player_name,
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception:
        pass


def _finalize_combat_exit(
    conversation_history,
    location_info,
    party_tracker_data,
    encounter_id,
    player_file,
    encounter_data=None,
):
    """Finalize an exit without allowing optional work to block the return.

    The raw transcript is archived before active-combat state is cleared. If
    either archiving or cleanup persistence fails, the active encounter stays
    intact so startup can retry/recover it on the next run.
    """
    import copy

    # W2: capture a combat episode from the raw transcript BEFORE it is archived/
    # cleared. Inline with a short total limit (#2430), fail-open -- never fails the exit.
    _capture_combat_episode_best_effort(
        conversation_history, encounter_data, party_tracker_data
    )

    try:
        dialogue_summary = summarize_dialogue(
            conversation_history,
            location_info,
            party_tracker_data,
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as e:
        error(
            "T041 failed unexpectedly during combat exit; using fallback",
            exception=e,
            category="combat_summary",
        )
        dialogue_summary = _T041_FALLBACK_SUMMARY

    archive_succeeded = False
    try:
        archive_succeeded = bool(
            generate_chat_history(conversation_history, encounter_id)
        )
    except Exception as e:
        error(
            "Failed to archive final combat dialogue; cleanup deferred",
            exception=e,
            category="combat_logs",
        )

    if archive_succeeded and isinstance(party_tracker_data, dict):
        updated_party = copy.deepcopy(party_tracker_data)
        world_conditions = updated_party.get("worldConditions")
        if (
            isinstance(world_conditions, dict)
            and "activeCombatEncounter" in world_conditions
        ):
            last_encounter_id = world_conditions.get("activeCombatEncounter", "")
            if last_encounter_id:
                world_conditions["lastCompletedEncounter"] = last_encounter_id
            world_conditions["activeCombatEncounter"] = ""
            try:
                if safe_write_json("party_tracker.json", updated_party):
                    party_tracker_data.clear()
                    party_tracker_data.update(updated_party)
                    debug(
                        "STATE_CHANGE: Cleared active combat encounter after transcript archive",
                        category="combat_events",
                    )
                else:
                    warning(
                        "Combat cleanup write failed; active encounter preserved for retry",
                        category="combat_events",
                    )
            except Exception as e:
                error(
                    "Combat cleanup raised; active encounter preserved for retry",
                    exception=e,
                    category="combat_events",
                )
    elif not archive_succeeded:
        warning(
            "Combat transcript archive failed; active encounter preserved for retry",
            category="combat_logs",
        )

    try:
        player_info = safe_json_load(player_file)
    except Exception as e:
        error(
            "Failed to reload player after combat exit",
            exception=e,
            category="file_operations",
        )
        player_info = None

    return dialogue_summary, player_info


def _reward_paths(encounter_data, character_paths):
    """Keep the sheets of the encounter's committed initiative members (#1339).

    The intent context holds every present player and NPC, an observer
    included; the reward goes only to the typed initiative membership, the set
    the victory rule counts (#446). Each name resolves to its own creature rows
    in ``creatures`` and is gated by combatantId; two rows sharing a name share
    one sheet, which is paid once when any of them is a member. Legacy and
    pre-typed encounters keep paying every party-side row (the membership is
    every row).
    """
    eligible = initiative_eligible_ids(encounter_data)
    # #1415: a member that is not on the party side at fight end (a bystander
    # who joined as a hostile, a party NPC turned hostile) is not paid.
    members = {
        creature.get("name")
        for creature in encounter_data.get("creatures", [])
        if isinstance(creature, dict) and creature.get("combatantId") in eligible
        and is_party_member(creature)
    }
    return {
        name: path for name, path in (character_paths or {}).items()
        if name in members
    }


def _xp_paths(encounter_data, character_paths):
    """The reward members (#1339) who are on the party roster: the player and
    the party's companions (#1458; ruling on #1403). A party-side NPC who is
    not a companion fights beside the party for this fight and earns no XP;
    ammunition recovery keeps every member. An unreadable tracker keeps the
    members, so completion never fails on it."""
    paths = _reward_paths(encounter_data, character_paths)
    companions = _party_companions()
    if companions is None:
        return paths
    roster = {
        creature.get("name")
        for creature in encounter_data.get("creatures", [])
        if isinstance(creature, dict)
        and (creature.get("type") == "player" or _is_companion(creature, companions))
    }
    return {name: path for name, path in paths.items() if name in roster}


_STANDOFF_SENTENCE = (
    "The fight ended in a standoff: nobody on either side could act. "
    "Neither side won, and the foes were left as they were. "
    "A stated condition lasts until the story ends it."
)


def _standoff_sentence(encounter):
    """#1894 K-b: the after-fight transcript's one fixed sentence for a fight
    that ended in a standoff (completion.endedBy, the only saved key), so a
    resumed completion gives the same text; "" otherwise."""
    from core.managers.combat_state import ended_in_standoff

    return _STANDOFF_SENTENCE if ended_in_standoff(encounter) else ""


def _complete_agentic_combat(
    encounter_data,
    encounter_path,
    character_paths,
    conversation_history,
    location_info,
    party_tracker_data,
    encounter_id,
    player_file,
):
    """Finish agentic combat as independently resumable, idempotent steps."""
    import copy
    from utils.capture.live_provider_call import get_live_turn_scope

    from core.combat.invocation import fence_mark

    # #202: one fence mark for the whole completion, so a Load, Reset or exit
    # during any step stops every later lease before it writes a receipt.
    completion_fence = fence_mark()

    # #1468: the after-fight calls (T041, T108, the DM's turn) get their own ceiling.
    completion_scope = get_live_turn_scope()
    if completion_scope is not None:
        completion_scope.renew_generation_budget("combat_completion")

    try:
        from core.effects.clock import scalar_from_calendar
        from core.managers.combat_transaction import exit_effect_clock

        # Always close the agentic combat clock. This also covers a legacy
        # campaign whose V2 migration was deliberately deferred because this
        # encounter was already active when the upgraded game first started.
        # Any surviving engine-created round effect reaches world time before
        # the clean-boundary migration runs on the next main-loop iteration.
        exit_effect_clock(
            encounter_path,
            character_paths,
            scalar_from_calendar(
                (party_tracker_data.get("worldConditions") or {})
            ),
            timeout_seconds=None,
            fence=completion_fence,
            scoped=True,
        )
        encounter_data = safe_json_load(encounter_path) or encounter_data
    except (InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        raise RuntimeError(
            "Combat effects could not reach their recoverable exit boundary"
        ) from exc

    # AM: the engine returns the recoverable share of the shots fired in this
    # fight (none when the party fled or yielded: no minute to search).
    ammunition_note = ""
    try:
        from core.managers.combat_state import has_left_fight
        from core.managers.combat_transaction import recover_ammunition

        fled = any(
            has_left_fight(creature)
            for creature in (encounter_data.get("creatures") or [])
            if isinstance(creature, dict)
        )
        # #1894 K-b: a standoff leaves no minute to search, as a withdrawal.
        fled = fled or ended_in_standoff(encounter_data)
        # #1405: only the committed initiative members (#1339): an observer
        # fired nothing here, and its pending count from an earlier fight is
        # not forfeit by this one.
        recovery = recover_ammunition(
            encounter_path, _reward_paths(encounter_data, character_paths), fled,
            timeout_seconds=None, fence=completion_fence,
        )
        parts = []
        for name, lines in sorted((recovery or {}).items()):
            for line in lines:
                parts.append(
                    "%s fired %d %s and recovered %d afterwards (now %d)"
                    % (name, int(line.get("spent", 0)), line.get("name"),
                       int(line.get("recovered", 0)), int(line.get("after", 0)))
                )
        if parts:
            ammunition_note = " Ammunition: " + "; ".join(parts) + "."
        encounter_data = safe_json_load(encounter_path) or encounter_data
    except (InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        warning("AM: ammunition recovery skipped (%s)" % exc, category="combat_events")

    from core.nql.event_xp import settle_combat

    xp_narrative, encounter_data, _ = settle_combat(
        encounter_path, _xp_paths(encounter_data, character_paths), fence=completion_fence,
    )

    # Step S: publish one permanent area summary and receipt it. The area
    # append itself deduplicates by encounterId, covering a crash between the
    # area write and this encounter receipt.
    with completion_lease(encounter_path, fence=completion_fence) as receipt_encounter:
        completion = receipt_encounter["combatState"]["completion"]
        if completion.get("summaryPublished"):
            dialogue_summary = completion.get(
                "dialogueSummary", _T041_FALLBACK_SUMMARY
            )
        else:
            xp_message = f"XP Awarded: {xp_narrative}{ammunition_note}"
            standoff_text = _standoff_sentence(receipt_encounter)
            if standoff_text:
                xp_message += " " + standoff_text
            # #1946: the message as it was before the end state; a completion
            # resumed after it was saved adds no second XP message (#1952 C1:
            # whatever end state the saved one carried).
            earlier_message = xp_message
            together = False
            try:
                sheets = _end_state_sheets(receipt_encounter, character_paths)
                end_text = end_state_sentence(combat_end_state(receipt_encounter, sheets))
                together = _retreat_together(receipt_encounter, sheets)
            except Exception as exc:
                warning("#1946: end state not stated (%s)" % exc, category="combat_events")
                end_text = ""
            if end_text:
                xp_message += " " + end_text
            if not _xp_message_saved(conversation_history, earlier_message):
                conversation_history.append(
                    {"role": "user", "content": xp_message}
                )
                if not safe_write_json(
                    conversation_history_file,
                    conversation_history,
                ):
                    raise RuntimeError(
                        "Combat XP narrative could not be persisted"
                    )
            dialogue_summary = summarize_dialogue(
                conversation_history,
                location_info,
                party_tracker_data,
                require_persistence=True,
                completion_record_id=completion.get("recordId"),
                retreat_together=together,
            )
            completion["dialogueSummary"] = dialogue_summary
            completion["summaryPublished"] = True

    # W2: capture a combat episode from the raw transcript BEFORE it is archived.
    # Inline with a short total limit (#2430), fail-open -- never fails the agentic exit.
    _capture_combat_episode_best_effort(
        conversation_history, encounter_data, party_tracker_data
    )

    # Step A: use one deterministic archive path for this final revision. A
    # retry after the file write simply overwrites the same transcript.
    with completion_lease(encounter_path, fence=completion_fence) as receipt_encounter:
        state = receipt_encounter["combatState"]
        completion = state["completion"]
        archive_filename = completion.get("archiveFile")
        if not archive_filename:
            archive_filename = "combat_chat_%s_%s.json" % (
                encounter_id,
                completion.get("recordId", state.get("revision", 0)),
            )
        if not completion.get("transcriptArchived"):
            if not generate_chat_history(
                conversation_history,
                encounter_id,
                archive_filename=archive_filename,
            ):
                raise RuntimeError("Combat transcript could not be archived")
            completion["archiveFile"] = archive_filename
            completion["transcriptArchived"] = True

    # Step C: clear the active encounter only after both durable receipts.
    # Reconnect can therefore skip completed work and retry only this write.
    with completion_lease(encounter_path, fence=completion_fence) as receipt_encounter:
        completion = receipt_encounter["combatState"]["completion"]
        if not completion.get("summaryPublished") or not completion.get(
            "transcriptArchived"
        ):
            raise RuntimeError("Combat completion receipts are incomplete")

        updated_party = copy.deepcopy(party_tracker_data)
        world_conditions = updated_party.get("worldConditions")
        if not isinstance(world_conditions, dict):
            raise RuntimeError("Party tracker has no worldConditions")
        active_encounter = world_conditions.get("activeCombatEncounter", "")
        if active_encounter and active_encounter != encounter_id:
            raise RuntimeError(
                "A different combat encounter became active during cleanup"
            )
        if active_encounter == encounter_id:
            world_conditions["lastCompletedEncounter"] = encounter_id
            world_conditions["activeCombatEncounter"] = ""
            if not safe_write_json("party_tracker.json", updated_party):
                raise RuntimeError("Active combat encounter could not be cleared")
            party_tracker_data.clear()
            party_tracker_data.update(updated_party)
        # If the process exits after clearing party_tracker but before this
        # receipt lands, combat is already safely closed; only this diagnostic
        # status can remain stale because startup will no longer re-enter it.
        completion["status"] = "closed"

    try:
        player_info = safe_json_load(player_file)
    except Exception as exc:
        error(
            "Failed to reload player after agentic combat exit",
            exception=exc,
            category="file_operations",
        )
        player_info = None
    return dialogue_summary, player_info


def generate_chat_history(conversation_history, encounter_id, archive_filename=None):
    """
    Generate a lightweight combat chat history without system messages
    for a specific encounter ID
    """
    # Create a formatted timestamp
    from datetime import datetime
    timestamp = datetime.now().strftime(HISTORY_TIMESTAMP_FORMAT)

    # Create directory for this encounter if it doesn't exist
    encounter_dir = f"combat_logs/{encounter_id}"
    os.makedirs(encounter_dir, exist_ok=True)

    # Agentic completion supplies a deterministic filename so a reconnect
    # overwrites the same archive after a crash instead of creating siblings.
    if archive_filename:
        archive_filename = os.path.basename(str(archive_filename))
        output_file = f"{encounter_dir}/{archive_filename}"
    else:
        output_file = f"{encounter_dir}/combat_chat_{timestamp}.json"

    try:
        # Filter out system messages and keep only user and assistant messages
        chat_history = [msg for msg in conversation_history if msg["role"] != "system"]

        # Write the filtered chat history to the output file
        archive_succeeded = bool(safe_write_json(output_file, chat_history))
        if not archive_succeeded:
            error(f"FILE_OP: Failed to save chat history to {output_file}", category="file_operations")

        # Print statistics
        system_count = len(conversation_history) - len(chat_history)
        total_count = len(conversation_history)
        user_count = sum(1 for msg in chat_history if msg["role"] == "user")
        assistant_count = sum(1 for msg in chat_history if msg["role"] == "assistant")

        if archive_succeeded:
            info("SUCCESS: Combat chat history updated!", category="combat_events")
            info(f"SUCCESS: Output saved to: {output_file}", category="combat_logs")
        debug(f"Encounter ID: {encounter_id}", category="combat_events")
        debug(f"System messages removed: {system_count}", category="combat_events")
        debug(f"SUMMARY: User messages: {user_count}", category="combat_logs")
        debug(f"SUMMARY: Assistant messages: {assistant_count}", category="combat_logs")
        debug(f"SUMMARY: Total messages (including system): {total_count}", category="combat_logs")

        # Also create/update the latest version of this encounter for easy reference
        latest_file = f"{encounter_dir}/combat_chat_latest.json"
        if not safe_write_json(latest_file, chat_history):
            error("FILE_OP: Failed to save latest chat history", category="file_operations")
        else:
            info(f"SUCCESS: Latest version also saved to: {latest_file}", category="combat_logs")

        # Save a combined latest file for all encounters as well
        all_latest_file = f"combat_logs/all_combat_latest.json"
        try:
            # Load existing all-combat history if it exists
            if os.path.exists(all_latest_file):
                with open(all_latest_file, "r", encoding="utf-8") as f:
                    all_combat_data = json.load(f)
            else:
                all_combat_data = {}

            # Add or update this encounter's data
            all_combat_data[encounter_id] = {
                "timestamp": timestamp,
                "messageCount": len(chat_history),
                "history": chat_history
            }

            # Write the combined file
            with open(all_latest_file, "w", encoding="utf-8") as f:
                json.dump(all_combat_data, f, indent=2)

        except Exception as e:
            error(f"FAILURE: Error updating combined combat log", exception=e, category="combat_logs")

        return archive_succeeded

    except Exception as e:
        error(f"FAILURE: Error generating combat chat history", exception=e, category="combat_logs")
        return False

def _track_combat_low_water(creature, sheet_hp):
    """W2/R8: record the fight's low-water-mark HP per combatant from the AUTHORITATIVE
    character-sheet HP (source of truth), not the possibly-stale exit mirror. Persisted
    on the creature so it survives later syncs, save/restore, and combat exit. Returns
    True when it lowered the mark (so the caller persists the encounter). Additive field
    (encounter schema allows extra properties) -> backward compatible."""
    if not isinstance(sheet_hp, (int, float)):
        return False
    previous = creature.get("combatMinHitPoints")
    if not isinstance(previous, (int, float)) or sheet_hp < previous:
        creature["combatMinHitPoints"] = sheet_hp
        return True
    return False


def sync_active_encounter():
    """Sync player and NPC data to the active encounter file if one exists"""
    from utils.module_path_manager import ModulePathManager
    from utils.encoding_utils import safe_json_load
    # Get current module from party tracker for consistent path resolution
    try:
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    
    # Check if there's an active combat encounter
    try:
        party_tracker = safe_json_load("party_tracker.json")
        if not party_tracker:
            error("FAILURE: Failed to load party_tracker.json", category="file_operations")
            return
        
        active_encounter_id = party_tracker.get("worldConditions", {}).get("activeCombatEncounter", "")
        if not active_encounter_id:
            # No active encounter, nothing to sync
            return
            
        # Load the encounter file
        encounter_file = f"modules/encounters/encounter_{active_encounter_id}.json"
        encounter_data = safe_json_load(encounter_file)
        if not encounter_data:
            error(f"FAILURE: Failed to load encounter file: {encounter_file}", category="file_operations")
            return {}
            
        # A partially written turn owns its projections until its receipt.
        if world_focus_pending(encounter_data):
            return
        # Track if any changes were made
        changes_made = False
            
        # Update player and NPC data in the encounter
        for creature in encounter_data.get("creatures", []):
            if creature["type"] == "player":
                player_file = path_manager.get_character_path(normalize_character_name(creature['name']))
                try:
                    player_data = safe_json_load(player_file)
                    if not player_data:
                        error(f"FAILURE: Failed to load player file: {player_file}", category="file_operations")
                        continue
                    try:
                        from core.effects.effective import effective_sheet

                        player_data = effective_sheet(player_data)
                    except Exception:
                        pass
                    # Update combat-relevant fields
                    if creature.get("currentHitPoints") != player_data.get("hitPoints"):
                        creature["currentHitPoints"] = player_data.get("hitPoints")
                        changes_made = True
                    if _track_combat_low_water(creature, player_data.get("hitPoints")):
                        changes_made = True
                    if creature.get("maxHitPoints") != player_data.get("maxHitPoints"):
                        creature["maxHitPoints"] = player_data.get("maxHitPoints")
                        changes_made = True
                    # #1110: a typed flee or yield stays on the row; the sheet keeps its own status.
                    # #1894 D-1894-5 (B): a party sleeper's wake effect holds the row alive, as #1900 C5.
                    from core.combat.sleeper import keep_row_status

                    if (creature.get("status") != player_data.get("status") and not left_by_resolution(creature)
                            and not keep_row_status(player_data, creature, encounter_data)):
                        creature["status"] = player_data.get("status")
                        changes_made = True
                    if creature.get("conditions") != player_data.get("condition_affected"):
                        creature["conditions"] = player_data.get("condition_affected", [])
                        changes_made = True
                except Exception as e:
                    error(f"FAILURE: Failed to sync player data to encounter", exception=e, category="encounter_setup")
                    
            elif creature["type"] == "npc" and creature.get("statsPending") is True:
                # #1447: no sheet yet, so nothing to sync.
                continue
            elif creature["type"] == "npc":
                try:
                    # The NPC's own sheet: its recorded sourceRef, else its exact name
                    npc_data, matched_filename = load_npc_with_fuzzy_match(creature['name'], path_manager, encounter_data, creature)
                    if not npc_data:
                        error(f"FAILURE: Failed to load NPC file for: {creature['name']}", category="file_operations")
                    else:
                        try:
                            from core.effects.effective import effective_sheet

                            npc_data = effective_sheet(npc_data)
                        except Exception:
                            pass
                        # Update combat-relevant fields
                        if creature.get("currentHitPoints") != npc_data.get("hitPoints"):
                            creature["currentHitPoints"] = npc_data.get("hitPoints")
                            changes_made = True
                        if _track_combat_low_water(creature, npc_data.get("hitPoints")):
                            changes_made = True
                        if creature.get("maxHitPoints") != npc_data.get("maxHitPoints"):
                            creature["maxHitPoints"] = npc_data.get("maxHitPoints")
                            changes_made = True
                        # #1900 C5: a sleeper's wake effect from this fight holds the row
                        # alive; its sheet may read unconscious from another effect's write.
                        from core.combat.sleeper import keep_row_status

                        if (creature.get("status") != npc_data.get("status") and not left_by_resolution(creature)
                                and not keep_row_status(npc_data, creature, encounter_data)):
                            creature["status"] = npc_data.get("status")
                            changes_made = True
                        if creature.get("conditions") != npc_data.get("condition_affected"):
                            creature["conditions"] = npc_data.get("condition_affected", [])
                            changes_made = True
                except Exception as e:
                    error(f"FAILURE: Failed to sync NPC data to encounter", exception=e, category="encounter_setup")
        
        # Save the encounter file if changes were made
        if changes_made:
            if not safe_write_json(encounter_file, encounter_data):
                error(f"FAILURE: Failed to save encounter file: {encounter_file}", category="file_operations")
            debug(f"SUCCESS: Active encounter {active_encounter_id} synced with latest character data", category="encounter_setup")
            
    except Exception as e:
        error(f"FAILURE: Error in sync_active_encounter", exception=e, category="encounter_setup")

def filter_dynamic_fields(data):
    """Remove dynamic combat fields from character/monster data for system prompts"""
    dynamic_fields = ['hitPoints', 'maxHitPoints', 'status', 'condition', 'condition_affected', 
                     'temporaryEffects', 'currentHitPoints']
    return {k: v for k, v in data.items() if k not in dynamic_fields}

def format_character_for_combat(char_data, char_type="player", role=None):
    """
    Format character data (player or NPC) for combat system prompts using the same format as conversation_utils.
    This ensures consistency between main conversation and combat systems.
    
    Args:
        char_data: The character's data dictionary
        char_type: "player" or "npc"
        role: Optional role description (mainly for NPCs)
    
    Returns:
        Formatted string matching conversation_utils format
    """
    # #1520 item 1: these blocks print the stored AC and speed (stored notes).
    from core.ai.conversation_utils import _effect_note

    # Get equipment string - include ALL items with quantities (not just equipped)
    # Don't include item type in parentheses for combat - wastes tokens
    equipment_str = "None"
    if char_data.get('equipment'):
        equipment_list = []
        from core.nql.item_use import held
        for item in char_data['equipment']:
            if not held(item):
                # spent-item1: a row spent to 0 is no longer carried.
                continue
            item_description = item['item_name']
            if item.get('quantity', 1) > 1:
                item_description = f"{item_description} x{item['quantity']}"
            if item.get('equipped') is True:
                item_description = f"{item_description} [equipped]"
            equipment_list.append(item_description)
        if equipment_list:
            equipment_str = ", ".join(equipment_list)
    
    # Get background feature name
    bg_feature_name = "None"
    bg_feature = char_data.get('backgroundFeature', {})
    if bg_feature and isinstance(bg_feature, dict):
        bg_feature_name = bg_feature.get('name', 'None')
    
    # Determine header based on type
    if char_type == "player":
        header = f"CHAR: {char_data.get('name', 'Unknown')}"
        type_line = f"TYPE: {char_data.get('character_type', 'player').capitalize()}"
    else:
        header = f"NPC: {char_data.get('name', 'Unknown')}"
        type_line = f"ROLE: {role if role else 'Adventurer'} | TYPE: {char_data.get('character_type', 'npc').capitalize()}"
    
    # Calculate skill modifiers for display
    skills_display = ""
    skills_field = char_data.get('skills', {})
    if isinstance(skills_field, dict):
        # Legacy format - use pre-calculated values
        skills_display = ', '.join(f"{skill} +{bonus}" if bonus >= 0 else f"{skill} {bonus}" 
                                 for skill, bonus in skills_field.items())
    elif isinstance(skills_field, list):
        # Array format - calculate modifiers for proficient skills
        skill_abilities = {
            'Acrobatics': 'dexterity', 'Animal Handling': 'wisdom', 
            'Arcana': 'intelligence', 'Athletics': 'strength',
            'Deception': 'charisma', 'History': 'intelligence',
            'Insight': 'wisdom', 'Intimidation': 'charisma',
            'Investigation': 'intelligence', 'Medicine': 'wisdom',
            'Nature': 'intelligence', 'Perception': 'wisdom',
            'Performance': 'charisma', 'Persuasion': 'charisma',
            'Religion': 'intelligence', 'Sleight of Hand': 'dexterity',
            'Stealth': 'dexterity', 'Survival': 'wisdom'
        }
        
        skill_displays = []
        abilities = char_data.get('abilities', {})
        prof_bonus = char_data.get('proficiencyBonus', 2)
        
        for skill in skills_field:
            if skill in skill_abilities:
                ability_name = skill_abilities[skill]
                ability_score = abilities.get(ability_name, 10)
                ability_mod = (ability_score - 10) // 2
                modifier = ability_mod + prof_bonus
                if modifier >= 0:
                    skill_displays.append(f"{skill} +{modifier}")
                else:
                    skill_displays.append(f"{skill} {modifier}")
        skills_display = ', '.join(skill_displays) if skill_displays else 'none'
    else:
        skills_display = 'none'
    
    # Build the formatted string (exactly matching conversation_utils format)
    formatted_data = f"""{header}
{type_line} | LVL: {char_data.get('level', 1)} | RACE: {char_data.get('race', 'Unknown')} | CLASS: {char_data.get('class', 'Unknown')} | ALIGN: {str(char_data.get('alignment', 'neutral')).upper()} | BG: {char_data.get('background', 'None')}
AC: {char_data.get('armorClass', 10)}{_effect_note(char_data, 'armorClass', stored=True)} | SPD: {movement(char_data).speed}{_effect_note(char_data, 'speed')}
STATUS: {char_data.get('status', 'alive')} | CONDITION: {char_data.get('condition', 'none')} | AFFECTED: {', '.join(char_data.get('condition_affected', []))}
STATS: STR {char_data.get('abilities', {}).get('strength', 10)}, DEX {char_data.get('abilities', {}).get('dexterity', 10)}, CON {char_data.get('abilities', {}).get('constitution', 10)}, INT {char_data.get('abilities', {}).get('intelligence', 10)}, WIS {char_data.get('abilities', {}).get('wisdom', 10)}, CHA {char_data.get('abilities', {}).get('charisma', 10)}
SAVES: {', '.join(char_data.get('savingThrows', []))}
SKILLS: {skills_display}
PROF BONUS: +{char_data.get('proficiencyBonus', 2)}
SENSES: {', '.join(f"{sense} {value}" for sense, value in char_data.get('senses', {}).items())}
LANGUAGES: {', '.join(char_data.get('languages', ['Common']))}
PROF: {', '.join([f"{cat}: {', '.join(items) if items else 'none'}" for cat, items in char_data.get('proficiencies', {}).items()])}
VULN: {', '.join(char_data.get('damageVulnerabilities', []))}
RES: {', '.join(char_data.get('damageResistances', []))}
IMM: {', '.join(char_data.get('damageImmunities', []))}
COND IMM: {', '.join(char_data.get('conditionImmunities', []))}
RACIAL: {', '.join([t['name'] for t in char_data.get('racialTraits', [])])}
BG FEAT: {bg_feature_name}
FEATS: {', '.join([f['name'] for f in char_data.get('feats', [])])}
TEMP FX: {', '.join([e['name'] for e in char_data.get('temporaryEffects', [])])}
EQUIP: {equipment_str}
AMMO: {', '.join([f"{a['name']} x{a['quantity']}" for a in char_data.get('ammunition', [])])}
ATK: {', '.join([f"{a['name']} ({a.get('type', 'melee')}, {a.get('damageDice', '1d4')} {a.get('damageType', 'bludgeoning')})" for a in char_data.get('attacksAndSpellcasting', [])])}"""
    
    # Add spellcasting if present
    spellcasting = char_data.get('spellcasting', {})
    if spellcasting:
        formatted_data += f"""
SPELLCASTING: {spellcasting.get('ability', 'N/A')} | DC: {spellcasting.get('spellSaveDC', 'N/A')} | ATK: +{spellcasting.get('spellAttackBonus', 'N/A')}
SPELLS: {', '.join([f"{level}: {', '.join(spells)}" for level, spells in spellcasting.get('spells', {}).items() if spells])}"""
    
    # Add currency
    currency = char_data.get('currency', {})
    if currency:
        formatted_data += f"""
CURRENCY: {currency.get('gold', 0)}G, {currency.get('silver', 0)}S, {currency.get('copper', 0)}C"""
    
    # Add XP
    if 'experience_points' in char_data:
        formatted_data += f"""
XP: {char_data['experience_points']}/{char_data.get('exp_required_for_next_level', 'N/A')}"""
    
    # Add personality traits
    if char_data.get('personality_traits'):
        formatted_data += f"""
TRAITS: {char_data['personality_traits']}"""
    
    if char_data.get('ideals'):
        formatted_data += f"""
IDEALS: {char_data['ideals']}"""
    
    if char_data.get('bonds'):
        formatted_data += f"""
BONDS: {char_data['bonds']}"""
    
    if char_data.get('flaws'):
        formatted_data += f"""
FLAWS: {char_data['flaws']}"""
    
    return formatted_data

def format_npc_for_combat(npc_data, npc_role=None):
    """
    Format NPC data for combat system prompts using the same format as conversation_utils.
    This ensures consistency between main conversation and combat systems.
    
    Args:
        npc_data: The NPC's character data dictionary
        npc_role: Optional role description from party tracker
    
    Returns:
        Formatted string matching conversation_utils format
    """
    # #1520 item 1: these blocks print the stored AC and speed (stored notes).
    from core.ai.conversation_utils import _effect_note

    # Get equipment string - include ALL items with quantities (not just equipped)
    # Don't include item type in parentheses for combat - wastes tokens
    equipment_str = "None"
    if npc_data.get('equipment'):
        equipment_list = []
        from core.nql.item_use import held
        for item in npc_data['equipment']:
            if not held(item):
                # spent-item1: a row spent to 0 is no longer carried.
                continue
            item_description = item['item_name']
            if item.get('quantity', 1) > 1:
                item_description = f"{item_description} x{item['quantity']}"
            if item.get('equipped') is True:
                item_description = f"{item_description} [equipped]"
            equipment_list.append(item_description)
        if equipment_list:
            equipment_str = ", ".join(equipment_list)
    
    # Get background feature name
    bg_feature_name = "None"
    bg_feature = npc_data.get('backgroundFeature', {})
    if bg_feature and isinstance(bg_feature, dict):
        bg_feature_name = bg_feature.get('name', 'None')
    
    # Calculate skill modifiers for NPC display
    npc_skills_display = ""
    skills_field = npc_data.get('skills', {})
    if isinstance(skills_field, dict):
        # NPCs typically use dict format with pre-calculated values
        npc_skills_display = ', '.join(f"{skill} +{bonus}" if bonus >= 0 else f"{skill} {bonus}" 
                                     for skill, bonus in skills_field.items())
    elif isinstance(skills_field, list):
        # In case NPCs use array format, calculate modifiers
        skill_abilities = {
            'Acrobatics': 'dexterity', 'Animal Handling': 'wisdom', 
            'Arcana': 'intelligence', 'Athletics': 'strength',
            'Deception': 'charisma', 'History': 'intelligence',
            'Insight': 'wisdom', 'Intimidation': 'charisma',
            'Investigation': 'intelligence', 'Medicine': 'wisdom',
            'Nature': 'intelligence', 'Perception': 'wisdom',
            'Performance': 'charisma', 'Persuasion': 'charisma',
            'Religion': 'intelligence', 'Sleight of Hand': 'dexterity',
            'Stealth': 'dexterity', 'Survival': 'wisdom'
        }
        
        skill_displays = []
        abilities = npc_data.get('abilities', {})
        prof_bonus = npc_data.get('proficiencyBonus', 2)
        
        for skill in skills_field:
            if skill in skill_abilities:
                ability_name = skill_abilities[skill]
                ability_score = abilities.get(ability_name, 10)
                ability_mod = (ability_score - 10) // 2
                modifier = ability_mod + prof_bonus
                if modifier >= 0:
                    skill_displays.append(f"{skill} +{modifier}")
                else:
                    skill_displays.append(f"{skill} {modifier}")
        npc_skills_display = ', '.join(skill_displays) if skill_displays else 'none'
    else:
        npc_skills_display = 'none'
    
    # Build the formatted string (exactly matching conversation_utils format)
    formatted_data = f"""NPC: {npc_data.get('name', 'Unknown')}
ROLE: {npc_role if npc_role else 'Adventurer'} | TYPE: {npc_data.get('character_type', 'npc').capitalize()} | LVL: {npc_data.get('level', 1)} | RACE: {npc_data.get('race', 'Unknown')} | CLASS: {npc_data.get('class', 'Unknown')} | ALIGN: {str(npc_data.get('alignment', 'neutral')).upper()} | BG: {npc_data.get('background', 'None')}
AC: {npc_data.get('armorClass', 10)}{_effect_note(npc_data, 'armorClass', stored=True)} | SPD: {movement(npc_data).speed}{_effect_note(npc_data, 'speed')}
STATUS: {npc_data.get('status', 'alive')} | CONDITION: {npc_data.get('condition', 'none')} | AFFECTED: {', '.join(npc_data.get('condition_affected', []))}
STATS: STR {npc_data.get('abilities', {}).get('strength', 10)}, DEX {npc_data.get('abilities', {}).get('dexterity', 10)}, CON {npc_data.get('abilities', {}).get('constitution', 10)}, INT {npc_data.get('abilities', {}).get('intelligence', 10)}, WIS {npc_data.get('abilities', {}).get('wisdom', 10)}, CHA {npc_data.get('abilities', {}).get('charisma', 10)}
SAVES: {', '.join(npc_data.get('savingThrows', []))}
SKILLS: {npc_skills_display}
PROF BONUS: +{npc_data.get('proficiencyBonus', 2)}
SENSES: {', '.join(f"{sense} {value}" for sense, value in npc_data.get('senses', {}).items())}
LANGUAGES: {', '.join(npc_data.get('languages', ['Common']))}
PROF: {', '.join([f"{cat}: {', '.join(items) if items else 'none'}" for cat, items in npc_data.get('proficiencies', {}).items()])}
VULN: {', '.join(npc_data.get('damageVulnerabilities', []))}
RES: {', '.join(npc_data.get('damageResistances', []))}
IMM: {', '.join(npc_data.get('damageImmunities', []))}
COND IMM: {', '.join(npc_data.get('conditionImmunities', []))}
RACIAL: {', '.join([t['name'] for t in npc_data.get('racialTraits', [])])}
BG FEAT: {bg_feature_name}
FEATS: {', '.join([f['name'] for f in npc_data.get('feats', [])])}
TEMP FX: {', '.join([e['name'] for e in npc_data.get('temporaryEffects', [])])}
EQUIP: {equipment_str}
AMMO: {', '.join([f"{a['name']} x{a['quantity']}" for a in npc_data.get('ammunition', [])])}
ATK: {', '.join([f"{a['name']} ({a.get('type', 'melee')}, {a.get('damageDice', '1d4')} {a.get('damageType', 'bludgeoning')})" for a in npc_data.get('attacksAndSpellcasting', [])])}"""
    
    # Add spellcasting if present
    spellcasting = npc_data.get('spellcasting', {})
    if spellcasting:
        formatted_data += f"""
SPELLCASTING: {spellcasting.get('ability', 'N/A')} | DC: {spellcasting.get('spellSaveDC', 'N/A')} | ATK: +{spellcasting.get('spellAttackBonus', 'N/A')}
SPELLS: {', '.join([f"{level}: {', '.join(spells)}" for level, spells in spellcasting.get('spells', {}).items() if spells])}"""
    
    # Add currency
    currency = npc_data.get('currency', {})
    if currency:
        formatted_data += f"""
CURRENCY: {currency.get('gold', 0)}G, {currency.get('silver', 0)}S, {currency.get('copper', 0)}C"""
    
    # Add XP
    if 'experience_points' in npc_data:
        formatted_data += f"""
XP: {npc_data['experience_points']}/{npc_data.get('exp_required_for_next_level', 'N/A')}"""
    
    # Add personality traits
    if npc_data.get('personality_traits'):
        formatted_data += f"""
TRAITS: {npc_data['personality_traits']}"""
    
    if npc_data.get('ideals'):
        formatted_data += f"""
IDEALS: {npc_data['ideals']}"""
    
    if npc_data.get('bonds'):
        formatted_data += f"""
BONDS: {npc_data['bonds']}"""
    
    if npc_data.get('flaws'):
        formatted_data += f"""
FLAWS: {npc_data['flaws']}"""
    
    return formatted_data

def filter_encounter_for_system_prompt(encounter_data):
    """Create minimal encounter data for system prompt with only essential fields"""
    if not encounter_data or not isinstance(encounter_data, dict):
        return encounter_data
    
    # Create minimal structure with only essential fields
    minimal_data = {
        "encounterId": encounter_data.get("encounterId"),
        "encounterSummary": encounter_data.get("encounterSummary", ""),
        "creatures": []
    }
    
    # Process each creature to keep only essential fields
    for creature in encounter_data.get("creatures", []):
        minimal_creature = {
            "name": combatant_presentation_name(
                encounter_data,
                creature.get("combatantId"),
                creature.get("name"),
            )
        }
        if combat_provenance(encounter_data) == "typed":
            minimal_creature["combatantId"] = creature.get("combatantId")
            participation = participation_of(encounter_data, creature.get("combatantId"))
            if participation:
                minimal_creature["participation"] = participation
        
        # Add type information
        if creature.get("type"):
            minimal_creature["type"] = creature["type"]
        
        # Add monster/npc specific type info
        if creature.get("monsterType"):
            minimal_creature["monsterType"] = creature["monsterType"]
        if creature.get("npcType"):
            minimal_creature["npcType"] = creature["npcType"]
        
        # Add armor class for all creatures (important for combat)
        if "armorClass" in creature:
            minimal_creature["armorClass"] = creature["armorClass"]
        
        # Add conditions (will be important when not empty)
        if "conditions" in creature and creature["conditions"]:
            minimal_creature["conditions"] = creature["conditions"]
        
        # Add actions (even though currently bugged and empty)
        if "actions" in creature:
            minimal_creature["actions"] = creature["actions"]
        
        minimal_data["creatures"].append(minimal_creature)
    
    debug("STATE_CHANGE: Created minimal encounter data for system prompt", category="combat_events")
    return minimal_data

def _round_facts_text(encounter, round_num):
    """The committed facts of one round for the round summary, or None.

    Built from combatState.roundEvents (the compact committed events) and the
    encounter's creature states. Names and initiatives come from the roster
    by combatantId. Returns None when the encounter holds no events for the
    round, so a legacy fight or an older encounter gives the prompt as before.
    """
    events = round_events(encounter, round_num)
    if not events:
        return None
    roster = {}
    for creature in (encounter or {}).get("creatures", []) or []:
        if isinstance(creature, dict) and creature.get("combatantId"):
            roster[str(creature["combatantId"])] = creature

    def _name(combatant_id):
        creature = roster.get(str(combatant_id))
        if creature is None:
            return str(combatant_id)
        name = creature.get("name")
        return name if isinstance(name, str) and name.strip() else str(combatant_id)

    lines = []
    for event in events:
        actor_id = event.get("actorId")
        creature = roster.get(str(actor_id)) or {}
        initiative = creature.get("initiative")
        head = _name(actor_id)
        if isinstance(initiative, (int, float)) and not isinstance(initiative, bool):
            head = f"{head} (initiative {initiative})"
        action = str(event.get("action") or "action")
        description = str(event.get("description") or "").strip()
        parts = [f"{head}: {action}" + (f", {description}" if description else "")]
        for target in event.get("targets") or []:
            if not isinstance(target, dict):
                continue
            parts.append(
                "target %s HP %s -> %s (%s)" % (
                    _name(target.get("combatantId")),
                    target.get("hpBefore"), target.get("hpAfter"),
                    display_status(
                        roster.get(str(target.get("combatantId"))) or {},
                        target.get("statusAfter"),
                        hp=target.get("hpAfter"),
                    ),
                )
            )
        rolls = []
        for roll in event.get("rolls") or []:
            if not isinstance(roll, dict):
                continue
            # A roll is the die result, never the HP lost: "damage roll 1"
            # beside "HP 51 -> 49" (the HP line is the damage dealt).
            piece = str(roll.get("purpose") or roll.get("die") or "roll")
            if roll.get("total") is not None:
                piece += f" total {roll.get('total')}"
            elif roll.get("value") is not None:
                piece += f" roll {roll.get('value')}"
                if roll.get("rule") and roll.get("treated") not in (None, roll.get("value")):
                    piece += f" (counts as {roll.get('treated')}, {roll.get('rule')})"
                elif (roll.get("rule") and roll.get("facesTreated")
                      and roll.get("facesTreated") != roll.get("faces")):
                    piece += f" (dice {roll.get('faces')} count as {roll.get('facesTreated')}, {roll.get('rule')})"
            if roll.get("success") is not None:
                piece += " success" if roll.get("success") else " failure"
            rolls.append(piece)
        if rolls:
            parts.append("rolls: " + "; ".join(rolls))
        spent = []
        for record in event.get("resources") or []:
            if not isinstance(record, dict):
                continue
            piece = f"{record.get('owner')} {record.get('kind')} {record.get('name')} {record.get('delta')}"
            if record.get("before") is not None and record.get("after") is not None:
                piece += f" ({record.get('before')} -> {record.get('after')})"
            spent.append(piece)
        if spent:
            parts.append("resources: " + "; ".join(spent))
        ticked = []
        turn_ticked = []
        for tick in event.get("effectTicks") or []:
            if not isinstance(tick, dict):
                continue
            holder = tick.get("owner") or _name(tick.get("combatantId"))
            piece = f"{tick.get('name') or tick.get('effectId') or 'effect'} on {holder}"
            at_turn_end = tick.get("trigger") == "end_of_turn"
            if tick.get("expired"):
                piece += " expired"
            elif tick.get("roundsBefore") is not None and tick.get("roundsAfter") is not None:
                piece += f" {tick.get('roundsBefore')} -> {tick.get('roundsAfter')} " + ("turns" if at_turn_end else "rounds")
            (turn_ticked if at_turn_end else ticked).append(piece)
        if turn_ticked:
            # #1914: a turn-anchored effect ticks at its holder's turn end.
            parts.append("effects at turn end: " + "; ".join(turn_ticked))
        if ticked:
            parts.append("effects at round end: " + "; ".join(ticked))
        lines.append("- " + "; ".join(parts))

    states = []
    for creature in roster.values():
        conditions = [str(c) for c in (creature.get("conditions") or []) if c]
        states.append(
            "- %s: HP %s/%s, %s%s" % (
                _name(creature.get("combatantId")),
                creature.get("currentHitPoints"), creature.get("maxHitPoints"),
                display_status(creature, encounter=encounter),
                (", conditions " + ", ".join(conditions)) if conditions else "",
            )
        )
    now_round = ((encounter or {}).get("combatState") or {}).get("round")
    states_head = "Creature states now"
    if isinstance(now_round, int) and not isinstance(now_round, bool):
        states_head += f" (as of round {now_round}, after this round; deaths may be from later rounds)"
    return (
        f"Committed facts for round {round_num} (authoritative for actors, initiatives, rolls, "
        "damage and HP; the log above is for the narrative highlights):\n"
        + "\n".join(lines)
        + f"\n\n{states_head}:\n"
        + "\n".join(states)
    )


_ROUND_SUMMARY_OPENING = re.compile(r"COMBAT ROUND (\d+) SUMMARY:\n")


def _round_summary_round(message):
    """The round a game-written round summary covers, or None.

    A summary carries its round as a marker field. One saved before the
    field existed is read by the opening words the game gave it (an
    assistant message that starts with them), as history_markers reads
    every marker saved before its field.
    """
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    if hm.MARKER_FIELD in message:
        if hm.is_marker(message, hm.COMBAT_ROUND_SUMMARY):
            return hm.message_round(message)
        return None
    match = _ROUND_SUMMARY_OPENING.match(message.get("content") or "")
    return int(match.group(1)) if match else None


def compress_old_combat_rounds(
    conversation_history,
    current_round,
    keep_recent_rounds=1,
    invocation_claim=None,
    encounter=None,
):
    """
    Compress old combat rounds in conversation history to reduce token usage.
    Keeps the last 'keep_recent_rounds' rounds uncompressed for context.
    With keep_recent_rounds=1: Round 2 keeps round 1, Round 3 compresses round 1, etc.
    """
    try:
        # Debug logging
        debug(f"COMPRESSION: Called with current_round={current_round}, keep_recent_rounds={keep_recent_rounds}", category="combat_events")
        debug(f"COMPRESSION: Conversation history has {len(conversation_history)} messages", category="combat_events")
        
        # Don't compress if we're in early rounds (need at least 2 rounds to start compressing)
        if current_round <= keep_recent_rounds + 1:
            debug(f"COMPRESSION: Skipping - too early (round {current_round} <= {keep_recent_rounds + 1})", category="combat_events")
            return conversation_history
        
        # Check if compression is needed
        rounds_to_compress = []
        for round_num in range(1, current_round - keep_recent_rounds):
            # Check if this round is already compressed
            already_compressed = any(
                _round_summary_round(msg) == round_num
                for msg in conversation_history
            )
            if not already_compressed:
                rounds_to_compress.append(round_num)
            else:
                debug(f"COMPRESSION: Round {round_num} already compressed", category="combat_events")
        
        if not rounds_to_compress:
            debug("COMPRESSION: No rounds need compression", category="combat_events")
            return conversation_history
        
        debug(f"COMPRESSION: Compressing rounds {rounds_to_compress}", category="combat_events")
        
        # Find round boundaries
        round_boundaries = {}
        current_tracking_round = None
        
        for i, msg in enumerate(conversation_history):
            content = msg.get('content', '')
            
            # A user message belongs to a round only by the round the game
            # wrote on it (the legacy turn message); its words, which hold
            # the player's, are never searched for round numbers.
            if msg.get('role') == 'user':
                round_num = hm.message_round(msg)
                if round_num is not None:
                    if round_num in rounds_to_compress:
                        current_tracking_round = round_num
                        if round_num not in round_boundaries:
                            round_boundaries[round_num] = []
                        round_boundaries[round_num].append(i)
            
            # Check for combat_round field in AI responses
            elif msg.get('role') == 'assistant' and '"combat_round"' in content:
                try:
                    # Extract JSON from content
                    json_match = re.search(r'\{.*"combat_round"\s*:\s*(\d+).*\}', content, re.DOTALL)
                    if json_match:
                        round_num = int(json_match.group(1))
                        if round_num in rounds_to_compress:
                            current_tracking_round = round_num
                            if round_num not in round_boundaries:
                                round_boundaries[round_num] = []
                            round_boundaries[round_num].append(i)
                except:
                    pass
            
            # Continue tracking messages for current round
            elif current_tracking_round and current_tracking_round in round_boundaries:
                round_boundaries[current_tracking_round].append(i)
                
                # Stop tracking at a summary of another round
                next_round = _round_summary_round(msg)
                if next_round is not None and next_round != current_tracking_round:
                    current_tracking_round = None
        
        # Compress each round
        new_conversation = []
        processed_indices = set()
        
        for i, msg in enumerate(conversation_history):
            if i in processed_indices:
                continue
            
            # Check if this starts a round to compress
            round_to_compress = None
            for round_num, indices in round_boundaries.items():
                if i == indices[0]:
                    round_to_compress = round_num
                    break
            
            if round_to_compress:
                # Extract messages for this round
                indices = round_boundaries[round_to_compress]
                round_messages = []
                for idx in indices:
                    if idx < len(conversation_history):
                        round_messages.append(conversation_history[idx])
                
                # Generate summary
                summary = generate_combat_round_summary(
                    round_to_compress,
                    round_messages,
                    invocation_claim=invocation_claim,
                    facts=_round_facts_text(encounter, round_to_compress),
                )
                
                if summary:
                    # Add compressed round
                    new_conversation.append(hm.marker(
                        "assistant",
                        f"COMBAT ROUND {round_to_compress} SUMMARY:\n{json.dumps(summary, indent=2)}",
                        hm.COMBAT_ROUND_SUMMARY,
                        **{hm.ROUND_FIELD: round_to_compress},
                    ))
                    
                    # Add transition message
                    if round_to_compress < current_round - keep_recent_rounds:
                        new_conversation.append({
                            "role": "user",
                            "content": f"Round {round_to_compress} ends and Round {round_to_compress + 1} begins"
                        })
                    
                    processed_indices.update(indices)
                    info(f"COMPRESSION: Compressed round {round_to_compress}", category="combat_events")
                else:
                    # Keep original if compression fails
                    for idx in indices:
                        new_conversation.append(conversation_history[idx])
                        processed_indices.add(idx)
            else:
                # Keep message as-is
                new_conversation.append(msg)
                processed_indices.add(i)
        
        return new_conversation
        
    except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as e:
        error(f"COMPRESSION: Error compressing combat rounds", exception=e, category="combat_events")
        return conversation_history


def _is_valid_combat_round_summary(summary, expected_round):
    """Return whether a T042 response satisfies its prompt-level contract.

    This is intentionally a structural guard, not a semantic combat rules
    validator.  Its purpose is to ensure that partial or wrong-shape model
    output cannot cause ``compress_old_combat_rounds`` to discard the source
    messages it was meant to summarize.
    """
    import math

    if not isinstance(summary, dict):
        return False

    required_root_types = {
        "round": int,
        "actions": list,
        "deaths": list,
        "status_changes": list,
        "resource_usage": dict,
        "narrative_highlights": list,
        "round_end_state": dict,
    }
    for field, expected_type in required_root_types.items():
        if field not in summary or not isinstance(summary[field], expected_type):
            return False

    # bool is an int subclass in Python, but it is not a valid round number.
    if type(summary["round"]) is not int or summary["round"] != expected_round:
        return False

    def _is_nonempty_string(value):
        return isinstance(value, str) and bool(value.strip())

    def _is_string_list(value):
        return isinstance(value, list) and all(
            _is_nonempty_string(item) for item in value
        )

    # Every action follows the mechanical record advertised in the prompt.
    # Empty action lists remain valid for rounds containing narration only.
    required_action_strings = (
        "actor",
        "action",
        "target",
        "result",
        "effects",
    )
    for action in summary["actions"]:
        if not isinstance(action, dict):
            return False
        if not all(
            field in action and _is_nonempty_string(action[field])
            for field in required_action_strings
        ):
            return False
        # #1378: an action with no roll (defend, dodge) may leave roll empty;
        # it is still a string. Nothing reads it but the summary's own text.
        if not isinstance(action.get("roll"), str):
            return False

        # A round with no committed facts names no initiative, so T042 may
        # leave it null; nothing reads it (#1008). A given value is a number.
        initiative = action.get("init")
        if initiative is not None:
            if isinstance(initiative, bool) or not isinstance(initiative, (int, float)):
                return False
            if not math.isfinite(initiative):
                return False

        outcome_fields = [field for field in ("damage", "heal") if field in action]
        if not outcome_fields or not all(
            _is_nonempty_string(action[field]) for field in outcome_fields
        ):
            return False

    for field in ("deaths", "status_changes", "narrative_highlights"):
        if not _is_string_list(summary[field]):
            return False

    if not all(
        _is_nonempty_string(character) and _is_nonempty_string(usage)
        for character, usage in summary["resource_usage"].items()
    ):
        return False

    round_end_state = summary["round_end_state"]
    required_end_state_types = {
        "alive": list,
        "dead": list,
        "conditions": dict,
    }
    for field, expected_type in required_end_state_types.items():
        if field not in round_end_state or not isinstance(
            round_end_state[field], expected_type
        ):
            return False

    if not _is_string_list(round_end_state["alive"]):
        return False
    if not _is_string_list(round_end_state["dead"]):
        return False
    # #1458: optional, so a summary in the old shape still passes.
    if "unconscious" in round_end_state and not _is_string_list(round_end_state["unconscious"]):
        return False

    if not all(
        _is_nonempty_string(character) and _is_string_list(conditions)
        for character, conditions in round_end_state["conditions"].items()
    ):
        return False

    return True


def generate_combat_round_summary(
    round_num,
    round_messages,
    invocation_claim=None,
    facts=None,
):
    """Generate a structured summary of a combat round using AI.

    ``facts`` is the round's committed-facts text (see _round_facts_text);
    when None the prompt is exactly the narration-only prompt of before.
    """
    try:
        # Extract content from messages
        round_content = "\n\n".join([
            f"[{msg.get('role', 'unknown')}]: {msg.get('content', '')}"
            for msg in round_messages
        ])
        facts_block = f"\n{facts}\n" if facts else ""

        prompt = f"""Convert this combat round into a structured JSON summary optimized for AI consumption.

Round {round_num} Combat Log:
{round_content}
{facts_block}
Create a JSON summary with EXACTLY this structure:
{{
  "round": {round_num},
  "actions": [
    {{"actor": "name", "init": number or null, "action": "action_type", "target": "target_name", "roll": "dice+mod=total vs AC/DC", "result": "hit/miss/save/fail", "damage": "X type" or "heal": "X", "effects": "HP changes, conditions, etc"}}
  ],
  "deaths": ["ALL creatures listed as dead in the creature states -- include every dead creature regardless of when they died"],
  "status_changes": ["new conditions or effects applied this round"],
  "resource_usage": {{"character": "resources used (spell slots, abilities, etc)"}},
  "narrative_highlights": ["evocative highlights capturing key dramatic moments, critical hits, deaths, powerful spells, or memorable character actions"],
  "round_end_state": {{
    "alive": ["Name (current/max HP)"],
    "dead": ["Name"],
    "unconscious": ["Name"],
    "conditions": {{"Name": ["conditions"]}}
  }}
}}

CRITICAL RULES:
- The "deaths" array MUST include every creature shown as dead in the creature states, even if they died in a prior round. This is a complete death list for state tracking.
- "deaths" and "dead" list only creatures whose status is dead. A creature at 0 HP that is not dead (unconscious, stable, down) goes in "unconscious", never in "deaths" or "dead".
- Focus on mechanical accuracy for the actions -- exact roll values, damage numbers, and HP totals.
- Every action carries "damage" or "heal"; a miss, a failed attempt or a non-damaging action carries "damage": "0".
- "init" is the initiative shown in the log or the facts; null when none is shown.
- For narrative_highlights, extract the most dramatic moments.
- Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols."""

        # Select model config per provider
        from model_config import MODEL_PROVIDER
        if MODEL_PROVIDER in ("openai", "claude"):
            mini_cfg = config.MINI_UTIL_GPT54MINI_NONE
        elif MODEL_PROVIDER == "gemini":
            mini_cfg = config.MINI_UTIL_GEMINI_FLASH_LOW
        elif MODEL_PROVIDER == "lmstudio":
            mini_cfg = config.MINI_UTIL_LMSTUDIO
        else:  # legacy
            mini_cfg = config.MINI_UTIL_LEGACY

        _require_current_combat_invocation(invocation_claim)
        response = capture_and_fanout("T042", api_client.create_completion,
            _request_provider=MODEL_PROVIDER,
            messages=[
                {"role": "system", "content": "You are a combat log analyzer. Extract mechanical game information and key narrative moments. Always return valid JSON."},
                {"role": "user", "content": prompt}
            ],
            model=mini_cfg["model"],
            temperature=0.1,
            response_format={"type": "json_object"},
            **{k: v for k, v in mini_cfg.items() if k != "model"})
        _require_current_combat_invocation(invocation_claim)
        
        # Track usage with context for telemetry
        if USAGE_TRACKING_AVAILABLE:
            try:
                from utils.openai_usage_tracker import get_global_tracker
                tracker = get_global_tracker()
                tracker.track(response, context={'endpoint': 'combat_dm', 'purpose': 'combat_round_summary', 'model': mini_cfg["model"]})
            except:
                pass
        
        summary = json.loads(response.choices[0].message.content)
        if not _is_valid_combat_round_summary(summary, round_num):
            raise ValueError(
                f"T042 returned an invalid summary structure for round {round_num}"
            )
        return summary
        
    except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as e:
        error(
            f"COMPRESSION: Failed to generate round {round_num} summary",
            exception=e,
            category="combat_events",
        )
        return None


def _finish_owned_combat_round_scope(scope_state):
   """Close only combat-owned authority (A3-C6 resumed-entry failure)."""
   owned_scope = scope_state.pop("scope", None)
   if owned_scope is None:
       return
   from utils.capture.live_provider_call import finish_live_turn_scope

   finish_live_turn_scope(owned_scope)
   owned_scope.quiescent.wait()


def run_combat_simulation(
    encounter_id,
    party_tracker_data,
    location_info,
    invocation_claim=None,
    first_line=None,
):
   """Borrow outer combat authority, or own the complete direct/CLI entry.

   ``first_line`` is the line that brought the player back into a live fight.
   It is their action if the fight waits for one, else it is given back."""
   from utils.capture.live_provider_call import combat_execution_authority

   with combat_execution_authority(invocation_claim) as claim:
       owned_round_scope = {}
       try:
           return _run_combat_simulation(
               encounter_id,
               party_tracker_data,
               location_info,
               invocation_claim=claim,
               owned_round_scope=owned_round_scope,
               first_line=first_line,
           )
       finally:
           _finish_owned_combat_round_scope(owned_round_scope)


def _wake_seated_sleepers(json_file_path, encounter_data, combat_state, path_manager, monster_templates,
                          npc_templates, party_tracker_data, conversation_history, invocation_claim,
                          woken_out=None):
    """#1900 C2: wake every row carrying ``sleeperWake`` (sheet first, then the
    encounter write that clears the marker), then show the woken sheets in the
    combat history the opening and the turns read. No-op without a marker.
    ``woken_out`` receives the woken sheets by row name, for the opening."""
    from core.combat import sleeper

    marked = {row.get("name") for row in sleeper.marked_rows(encounter_data)}
    if not marked:
        return encounter_data, combat_state
    character_paths, _sheets = _agentic_combat_context(encounter_data, path_manager, monster_templates)
    paths = {name: path for name, path in character_paths.items() if name in marked}
    encounter_data, woken = sleeper.wake_marked(json_file_path, paths)
    combat_state = ensure_combat_state(encounter_data)
    if not woken:
        return encounter_data, combat_state
    if woken_out is not None:
        woken_out.update(woken)
    party_npcs = party_tracker_data.get("partyNPCs", []) if isinstance(party_tracker_data, dict) else []
    npc_roles = {npc.get("name"): npc.get("role", "Adventurer") for npc in party_npcs if isinstance(npc, dict)}
    for sheet in woken.values():
        sheet_name = sheet.get("name")
        for key, template in list(npc_templates.items()):
            if isinstance(template, dict) and template.get("name") == sheet_name:
                npc_templates[key] = sheet
        prefix = f"Here's the NPC data for {sheet_name}:"
        formatted = format_npc_for_combat(sheet, npc_roles.get(sheet_name, "Adventurer"))
        for message in conversation_history:
            if message.get("role") == "system" and str(message.get("content", "")).startswith(prefix):
                message["content"] = f"Here's the NPC data for {sheet_name}:\n\n{formatted}\n"
    _save_combat_history_under_invocation(invocation_claim, conversation_history)
    return encounter_data, combat_state


def _wake_healed(json_file_path, encounter_data, path_manager):
    """Free whoever was healed in this fight and still reads unconscious (a save
    of an earlier version), on load and at each loop top. Returns the encounter
    as it is on file then. A fault is logged and the fight goes on as it was."""
    from core.combat import sleeper

    try:
        if encounter_data is None:
            encounter_data = safe_json_load(json_file_path)
        if not sleeper.healed_rows(encounter_data):
            return encounter_data
        paths, _sheets = _agentic_combat_context(encounter_data, path_manager, {})
        woken = sleeper.wake_healed_rows(json_file_path, paths)
        fresh = safe_json_load(json_file_path) if woken else None
    except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        error("FAILURE: the healed could not be woken now; the next loop top tries again",
              exception=exc, category="combat_events")
        return encounter_data
    if woken:
        info("Healed and conscious again: %s" % ", ".join(woken), category="combat_events")
    return fresh if isinstance(fresh, dict) else encounter_data


def _unseat_sleepers(json_file_path, encounter_data, invocation_claim):
    """#1900 S2: the wake failed. Drop every ``sleeperWake`` marker so no later
    wake adds a one-round effect mid-fight, save the encounter best-effort, and
    let the fight run as on main: the rows keep their seat, the sheets are not
    woken. Returns (encounter, combat_state)."""
    from core.combat import sleeper

    rows = sleeper.marked_rows(encounter_data)
    for row in rows:
        row.pop(sleeper.WAKE_MARKER, None)
    if rows:
        try:
            _save_combat_json_under_invocation(
                invocation_claim, json_file_path, encounter_data, "sleeper wake fallback"
            )
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            raise
        except Exception as exc:
            error("FAILURE: the sleeper wake fallback could not be saved", exception=exc,
                  category="encounter_setup")
    return encounter_data, ensure_combat_state(encounter_data)


def _resume_party_defeated(encounter_data):
    """Whether a resumed agentic encounter has no party member standing (#1335).

    Such a resume gets no T043 re-engagement narration: the down-scene rescue
    rules assume a standing ally (a solo party heard invented companions), and
    the party-defeat pause follows. A legacy encounter has no typed pause and
    keeps its narration.
    """
    return (
        (encounter_data.get("combatState") or {}).get("pipelineMode") == "agentic"
        and all_party_resolved(encounter_data)
    )


def _run_combat_simulation(
    encounter_id,
    party_tracker_data,
    location_info,
    invocation_claim=None,
    owned_round_scope=None,
    first_line=None,
):
   """Main function to run the combat simulation"""
   print(f"\n[COMBAT_MANAGER] ========== COMBAT SIMULATION START ==========")
   print(f"[COMBAT_MANAGER] Encounter ID: {encounter_id}")
   print(f"[COMBAT_MANAGER] Location: {location_info.get('name', 'Unknown')}")
   debug(f"INITIALIZATION: Starting combat simulation for encounter {encounter_id}", category="combat_events")
   
   # Initialize path manager
   from utils.module_path_manager import ModulePathManager
   from utils.encoding_utils import safe_json_load
   try:
       party_tracker = safe_json_load("party_tracker.json")
       current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
       path_manager = ModulePathManager(current_module)
   except:
       path_manager = ModulePathManager()

   # Resume only history explicitly tagged for this encounter. File size alone
   # allowed a stale completed/crashed fight to seed a different encounter.
   existing_history = None
   if os.path.exists(conversation_history_file) and os.path.getsize(conversation_history_file) > 100:
       existing_history = load_json_file(conversation_history_file)

   if _combat_history_matches_encounter(existing_history, encounter_id):
       conversation_history = existing_history
       is_resuming = True
       print("[COMBAT_MANAGER] Resuming existing combat session.")
   else:
       if existing_history:
           warning(
               "RESUME: Ignoring combat history that does not match "
               f"encounter {encounter_id}.",
               category="combat_events",
           )
       is_resuming = False
       conversation_history = [
           {"role": "system", "content": read_prompt_from_file('combat/combat_sim_prompt.txt')},
           {"role": "system", "content": f"Current Combat Encounter: {encounter_id}"},
           {"role": "system", "content": ""}, # Player data placeholder
           {"role": "system", "content": ""}, # Monster templates placeholder
           {"role": "system", "content": ""}, # Location info placeholder
       ]
       print("[COMBAT_MANAGER] Starting new combat session.")
   
   # Load encounter data
   json_file_path = f"modules/encounters/encounter_{encounter_id}.json"
   print(f"[COMBAT_MANAGER] Loading encounter file: {json_file_path}")
   try:
       encounter_data = safe_json_load(json_file_path)
       if not encounter_data:
           print(f"[COMBAT_MANAGER] Failed to load encounter file")
           error(f"FAILURE: Failed to load encounter file {json_file_path}", category="file_operations")
           return None, None
       # Upgrade legacy encounters in place. New builders now stamp the
       # selected mode when the encounter is created. An old active encounter
       # without that stamp must stay legacy even if its transcript is absent;
       # history presence is not safe migration authority.
       combat_state = ensure_combat_state(
           encounter_data,
           new_encounter=False,
       )
       if combat_provenance(encounter_data) != "typed":
           if combat_state["phase"] == "initializing" and is_resuming:
               combat_state["phase"] = "awaiting_actor"
           save_json_file(json_file_path, encounter_data)
       encounter_data = _wake_healed(json_file_path, encounter_data, path_manager)
       combat_state = ensure_combat_state(encounter_data)
       print(f"[COMBAT_MANAGER] Encounter loaded: {len(encounter_data.get('creatures', []))} creatures")
   except ReadOnlySaveStop:
       raise
   except Exception as e:
       print(f"[COMBAT_MANAGER] Exception loading encounter: {str(e)}")
       error(f"FAILURE: Failed to load encounter file {json_file_path}", exception=e, category="file_operations")
       return None, None
   
   # Initialize data containers
   player_info = None
   monster_templates = {}
   npc_templates = {}
   
   # Extract data for all creatures in the encounter
   for creature in encounter_data["creatures"]:
       if creature["type"] == "player":
           player_name = normalize_character_name(creature["name"])
           player_file = path_manager.get_character_path(player_name)
           print(f"[COMBAT_MANAGER] Loading player: {creature['name']} from {player_file}")
           try:
               player_info = safe_json_load(player_file)
               if not player_info:
                   print(f"[COMBAT_MANAGER] Failed to load player file")
                   error(f"FAILURE: Failed to load player file: {player_file}", category="file_operations")
                   return None, None
               print(f"[COMBAT_MANAGER] Player loaded successfully")
           except Exception as e:
               print(f"[COMBAT_MANAGER] Exception loading player: {str(e)}")
               error(f"FAILURE: Failed to load player file {player_file}", exception=e, category="file_operations")
               return None, None
       
       elif creature["type"] == "enemy":
           monster_type = creature["monsterType"]
           if monster_type not in monster_templates:
               monster_file = path_manager.get_monster_path(monster_type)
               print(f"[COMBAT_MANAGER] Loading monster: {creature['name']} (type: {monster_type})")
               debug(f"FILE_OP: Attempting to load monster file: {monster_file}", category="file_operations")
               try:
                   monster_data = safe_json_load(monster_file)
                   if monster_data:
                       monster_templates[monster_type] = monster_data
                       print(f"[COMBAT_MANAGER] Monster loaded successfully: {monster_type}")
                       debug(f"SUCCESS: Successfully loaded monster: {monster_type}", category="file_operations")
                   else:
                       print(f"[COMBAT_MANAGER] Failed to load monster file")
                       error(f"FILE_OP: Failed to load monster file: {monster_file}", category="file_operations")
               except FileNotFoundError as e:
                   error(f"FAILURE: Monster file not found: {monster_file}", category="file_operations")
                   error(f"FAILURE: {str(e)}", category="file_operations")
                   # Check available files for debugging
                   monster_dir = f"{path_manager.module_dir}/monsters"
                   if os.path.exists(monster_dir):
                       debug(f"FILE_OP: Available monster files in {monster_dir}:", category="file_operations")
                       for f in os.listdir(monster_dir):
                           debug(f"  - {f}", category="combat_validation")
                   return None, None
               except json.JSONDecodeError as e:
                   error(f"FAILURE: Invalid JSON in monster file {monster_file}", exception=e, category="file_operations")
                   return None, None
               except Exception as e:
                   error(f"FAILURE: Failed to load monster file {monster_file}", exception=e, category="file_operations")
                   error(f"FAILURE: Exception type: {type(e).__name__}", category="file_operations")
                   import traceback
                   traceback.print_exc()
                   return None, None
       
       elif creature["type"] == "npc" and creature.get("statsPending") is True:
           # #1447/#1984: no sheet yet; the first intent that targets it builds one.
           pass
       elif creature["type"] == "npc":
           # The NPC's own sheet: its recorded sourceRef, else its exact name
           npc_data, matched_filename = load_npc_with_fuzzy_match(creature["name"], path_manager, encounter_data, creature)
           if npc_data and matched_filename:
               # Use the matched filename as the key to avoid duplicates
               if matched_filename not in npc_templates:
                   npc_templates[matched_filename] = npc_data
           else:
               error(f"FAILURE: Failed to load NPC file for: {creature['name']}", category="file_operations")
   
   # Populate the system messages
   if not is_resuming:
       # New combat - create fresh system messages. Shared compression caches
       # are cleared only after conditional activation succeeds.
       print("[COMBAT_MANAGER] Starting new combat")
       cache_files = [
           "modules/conversation_history/combat_compression_cache.json",
           "modules/conversation_history/combat_user_message_cache.json"
       ]
       
       # Format player character using the same function as NPCs
       formatted_player = format_character_for_combat(player_info, char_type="player")
       conversation_history[2]["content"] = f"Here's the player character data:\n\n{formatted_player}\n"
       from core.combat.attacks import without_mechanics_only  # #1889: model text
       conversation_history[3]["content"] = f"Monster Templates:\n{json.dumps({k: filter_dynamic_fields(without_mechanics_only(v)) for k, v in monster_templates.items()}, indent=2)}"
       if not monster_templates and any(c["type"] == "enemy" for c in encounter_data["creatures"]):
           error("FAILURE: No monster templates were loaded!", category="file_operations")
           return None, None
       
       # Filter out adventureSummary and encounters from location data to reduce token usage (same as conversation_utils.py)
       # Encounters are tracked separately and don't need to be in the location context
       location_for_combat = {k: v for k, v in location_info.items() if k not in ['adventureSummary', 'encounters']}
       # P4-f: who is here is the engine's view; the authored lists are not
       # read for state when the view answers.
       try:
           from core.nql import occupants as _occupants
           _world_now = party_tracker_data.get("worldConditions", {}) or {}
           _here = _occupants.place_roster(
               str(party_tracker_data.get("module") or ""), str(_world_now.get("currentLocationId") or "")
           )
       except Exception:
           _here = None
       if _here is not None:
           location_for_combat.pop("monsters", None)
           location_for_combat.pop("npcs", None)
           location_for_combat["occupants"] = _here["present"]
           if _here["rosterRecord"]:
               location_for_combat["rosterRecord"] = _here["rosterRecord"]
       conversation_history[4]["content"] = f"Location:\n{json.dumps(location_for_combat, indent=2)}"
       
       # Add each NPC as a separate system message (matching conversation_utils format)
       # Get NPC roles from party tracker
       party_npcs = party_tracker_data.get('partyNPCs', [])
       npc_roles = {npc['name']: npc.get('role', 'Adventurer') for npc in party_npcs}
       
       # Format and add each NPC individually
       for npc_name, npc_data in npc_templates.items():
           # Get the role for this NPC
           npc_role = npc_roles.get(npc_data.get('name', ''), 'Adventurer')
           
           # Format the NPC data using the same format as conversation_utils
           formatted_data = format_npc_for_combat(npc_data, npc_role)
           npc_message = f"Here's the NPC data for {npc_data['name']}:\n\n{formatted_data}\n"
           conversation_history.append({"role": "system", "content": npc_message})
       
       conversation_history.append({"role": "system", "content": f"Encounter Details:\n{json.dumps(filter_encounter_for_system_prompt(encounter_data), indent=2)}"})
       
       log_conversation_structure(conversation_history)
       activation = combat_state.get("activation")
       if combat_provenance(encounter_data) == "typed" and isinstance(activation, dict):
           activated = activate_encounter(
               activation.get("expectedTrackerEncounterId"),
               encounter_id,
               conversation_history,
           )
           if not activated:
               authoritative_party = safe_json_load("party_tracker.json") or {}
               authoritative_id = (
                   authoritative_party.get("worldConditions", {})
                   .get("activeCombatEncounter", "")
               )
               if authoritative_id and authoritative_id != encounter_id:
                   warning(
                       "ACTIVATION: Prepared encounter %s lost to authoritative %s; "
                       "resuming the authoritative encounter"
                       % (encounter_id, authoritative_id),
                       category="encounter_setup",
                   )
                   return run_combat_simulation(
                       authoritative_id,
                       authoritative_party,
                       location_info,
                       invocation_claim=invocation_claim,
                   )
               return None, None
           encounter_data = activated
           combat_state = ensure_combat_state(encounter_data)
           party_tracker_data = safe_json_load("party_tracker.json") or party_tracker_data
       else:
           save_json_file(conversation_history_file, conversation_history)
       for cache_file in cache_files:
           if os.path.exists(cache_file):
               try:
                   os.remove(cache_file)
                   print(f"[COMBAT_MANAGER] Cleared cache: {cache_file}")
               except Exception as e:
                   print(f"[COMBAT_MANAGER] Warning: Could not clear cache {cache_file}: {e}")
   else:
       # Resuming combat - update player character and NPC templates to new format if needed
       print("[COMBAT_MANAGER] Updating player and NPC templates to new format during resume...")
       
       # First, update the player character format
       for i in range(len(conversation_history)):
           msg = conversation_history[i]
           # Check for either old format (with json) or new format (with "Here's the player character data")
           if msg.get("role") == "system" and ("Player Character:" in msg.get("content", "") or "Here's the player character data:" in msg.get("content", "")):
               # Found player format - update it to ensure it's current
               print(f"[COMBAT_MANAGER] Updating player character format at index {i}")
               formatted_player = format_character_for_combat(player_info, char_type="player")
               conversation_history[i]["content"] = f"Here's the player character data:\n\n{formatted_player}\n"
               break
       
       # Find and remove old NPC Templates message if it exists
       for i in range(len(conversation_history) - 1, -1, -1):
           msg = conversation_history[i]
           if msg.get("role") == "system" and "NPC Templates:" in msg.get("content", ""):
               # Found old format - remove it
               print(f"[COMBAT_MANAGER] Removing old NPC Templates at index {i}")
               conversation_history.pop(i)
               break
       
       # Also remove any old individual NPC messages (in case of partial migration)
       indices_to_remove = []
       for i in range(len(conversation_history) - 1, -1, -1):
           msg = conversation_history[i]
           if msg.get("role") == "system" and "Here's the NPC data for" in msg.get("content", ""):
               indices_to_remove.append(i)
       
       for idx in sorted(indices_to_remove, reverse=True):
           print(f"[COMBAT_MANAGER] Removing old NPC message at index {idx}")
           conversation_history.pop(idx)
       
       # Now add NPCs in new format
       party_npcs = party_tracker_data.get('partyNPCs', [])
       npc_roles = {npc['name']: npc.get('role', 'Adventurer') for npc in party_npcs}
       
       # Find where to insert the new NPC messages (after location, before encounter details)
       insert_index = -1
       for i, msg in enumerate(conversation_history):
           if msg.get("role") == "system" and "Location:" in msg.get("content", ""):
               insert_index = i + 1
               break
       
       if insert_index == -1:
           # Fallback: insert at position 5 (after standard system messages)
           insert_index = min(5, len(conversation_history))
       
       # Insert each NPC in the new format
       for npc_name, npc_data in npc_templates.items():
           npc_role = npc_roles.get(npc_data.get('name', ''), 'Adventurer')
           formatted_data = format_npc_for_combat(npc_data, npc_role)
           npc_message = f"Here's the NPC data for {npc_data['name']}:\n\n{formatted_data}\n"
           conversation_history.insert(insert_index, {"role": "system", "content": npc_message})
           insert_index += 1
           print(f"[COMBAT_MANAGER] Added NPC {npc_data['name']} in new format at index {insert_index - 1}")
       
       # Save the updated conversation history
       _save_combat_history_under_invocation(
           invocation_claim, conversation_history
       )
       print("[COMBAT_MANAGER] NPC templates updated to new format")

   # #1900: a sleeper the builder seated asleep is woken onto its sheet here,
   # after activation and on every resume, before any sync, turn or narration.
   woken_sheets = {}
   if combat_provenance(encounter_data) == "typed":
       try:
           encounter_data, combat_state = _wake_seated_sleepers(
               json_file_path, encounter_data, combat_state, path_manager,
               monster_templates, npc_templates, party_tracker_data,
               conversation_history, invocation_claim, woken_out=woken_sheets,
           )
       except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
           raise
       except Exception as exc:
           error("FAILURE: the seated sleepers could not be woken; the fight goes on without the wake",
                 exception=exc, category="encounter_setup")
           woken_sheets = {}
           encounter_data, combat_state = _unseat_sleepers(json_file_path, encounter_data, invocation_claim)

   # Secondary histories are reset only after the encounter/history pair is
   # authoritative. A losing prepared encounter cannot clobber active combat.
   second_model_history = []
   third_model_history = []
   if combat_provenance(encounter_data) == "typed":
       _save_combat_json_under_invocation(
           invocation_claim,
           second_model_history_file,
           second_model_history,
           "secondary combat history",
       )
       _save_combat_json_under_invocation(
           invocation_claim,
           third_model_history_file,
           third_model_history,
           "tertiary combat history",
       )
   else:
       save_json_file(second_model_history_file, second_model_history)
       save_json_file(third_model_history_file, third_model_history)
   
   # Prepare initial dynamic state info for all creatures
   dynamic_state_parts = []
   
   # Player info - ALWAYS reload from character file for current HP (source of truth)
   player_name_display = player_info["name"]
   player_file = path_manager.get_character_path(normalize_character_name(player_name_display))
   try:
       fresh_player_data = safe_json_load(player_file)
       if fresh_player_data:
           # Use fresh data from character file
           current_hp = fresh_player_data.get("hitPoints", 0)
           max_hp = fresh_player_data.get("maxHitPoints", 0)
           player_status = fresh_player_data.get("status", "alive")
           player_condition = fresh_player_data.get("condition", "none")
           player_conditions = fresh_player_data.get("condition_affected", [])
           # Also update spell slots from fresh data
           player_info["spellcasting"] = fresh_player_data.get("spellcasting", {})
       else:
           # Fallback to stale data if load fails
           current_hp = player_info.get("hitPoints", 0)
           max_hp = player_info.get("maxHitPoints", 0)
           player_status = player_info.get("status", "alive")
           player_condition = player_info.get("condition", "none")
           player_conditions = player_info.get("condition_affected", [])
   except Exception as e:
       error(f"Failed to reload player data for initial CREATURE STATES", exception=e, category="combat_events")
       # Fallback to stale data
       current_hp = player_info.get("hitPoints", 0)
       max_hp = player_info.get("maxHitPoints", 0)
       player_status = player_info.get("status", "alive")
       player_condition = player_info.get("condition", "none")
       player_conditions = player_info.get("condition_affected", [])
   
   # Build compact state line
   state_line = f"{player_name_display}: HP {current_hp}/{max_hp}, {player_status}"
   if player_condition != "none":
       state_line += f", {player_condition}"
   if player_conditions:
       state_line += f", conditions: {','.join(player_conditions)}"
   
   # Add spell slots inline if player has spellcasting
   spellcasting = player_info.get("spellcasting", {})
   if spellcasting and "spellSlots" in spellcasting:
       spell_slots = spellcasting["spellSlots"]
       slot_parts = []
       for level in range(1, 10):  # Spell levels 1-9
           level_key = f"level{level}"
           if level_key in spell_slots:
               slot_data = spell_slots[level_key]
               current_slots = slot_data.get("current", 0)
               max_slots = slot_data.get("max", 0)
               if max_slots > 0:  # Only show levels with available slots
                   slot_parts.append(f"L{level}:{current_slots}/{max_slots}")
       if slot_parts:
           state_line += f", Spell Slots: {' '.join(slot_parts)}"
   
   dynamic_state_parts.append(state_line)
   
   # Creature info
   for creature in encounter_data["creatures"]:
       if creature["type"] != "player":
           creature_name = creature.get("name", "Unknown Creature")
           creature_display_name = combatant_presentation_name(
               encounter_data, creature.get("combatantId"), creature_name
           )
           creature_hp = creature.get("currentHitPoints", "Unknown")
           creature_status = creature.get("status", "alive")
           creature_condition = creature.get("condition", "none")
           
           # Get the actual max HP from the correct source
           if creature["type"] == "npc" and creature.get("statsPending") is True:
               # #1447/#1984: no sheet yet; today's fallback, read with no load.
               creature_max_hp = creature.get("maxHitPoints", "Unknown")
           elif creature["type"] == "npc":
               # For NPCs, look up their true max HP from their own character file
               npc_data, matched_filename = load_npc_with_fuzzy_match(creature_name, path_manager, encounter_data, creature)
               if npc_data:
                   creature_max_hp = npc_data["maxHitPoints"]
               else:
                   error(f"FAILURE: Failed to get correct max HP for {creature_name}", category="combat_events")
                   creature_max_hp = creature.get("maxHitPoints", "Unknown")
           else:
               # For monsters, use the encounter data
               creature_max_hp = creature.get("maxHitPoints", "Unknown")
           
           # Build compact creature state line
           creature_line = f"{creature_display_name}: HP {creature_hp}/{creature_max_hp}, {creature_status}"
           if creature_condition != "none":
               creature_line += f", {creature_condition}"
           dynamic_state_parts.append(creature_line)
   
   all_dynamic_state = "\n".join(dynamic_state_parts)
   
   # Initialize round tracking and generate prerolls
   # Use combat_round as primary, fall back to current_round
   round_num = encounter_data.get('combat_round', encounter_data.get('current_round', 1))
   existing_prerolls = encounter_data.get('preroll_cache') or {}
   reuse_agentic_prerolls = (
       combat_state.get("pipelineMode") == "agentic"
       and existing_prerolls.get('round') == round_num
       and bool(existing_prerolls.get('rolls'))
   )
   if reuse_agentic_prerolls:
       preroll_text = existing_prerolls['rolls']
       debug(
           f"STATE_CHANGE: Reusing persisted agentic prerolls for round {round_num}",
           category="combat_events",
       )
   else:
       preroll_text = generate_prerolls(encounter_data, round_num=round_num)
       preroll_cache = {
           'round': round_num,
           'rolls': preroll_text,
           'preroll_id': f"{round_num}-{random.randint(1000,9999)}",
           'combatantOrder': [
               creature.get('combatantId')
               for creature in encounter_data.get('creatures', [])
               if creature.get('combatantId')
           ],
       }
       if combat_provenance(encounter_data) == "typed":
           encounter_data = store_agentic_preroll_cache(
               json_file_path,
               preroll_cache,
               invocation_claim=invocation_claim,
           )
           combat_state = ensure_combat_state(encounter_data)
       else:
           encounter_data['preroll_cache'] = preroll_cache
           save_json_file(json_file_path, encounter_data)
       debug(f"STATE_CHANGE: Saved prerolls for round {round_num}", category="combat_events")
   
   # --- START: RESUMPTION AND INITIAL SCENE LOGIC ---
   pending_agentic_recovery = bool(
       is_resuming
       and combat_state.get("pipelineMode") == "agentic"
       and (
           combat_state.get("pendingTurn") is not None
           or combat_state.get("pendingDelivery") is not None
       )
   )
   from core.managers import fight_effect_release

   def recorded_effect_close(data):
       if fight_effect_release.exit_stage(data) is None:
           return False
       return bool(fight_effect_release.recorded_close(data, safe_json_load("party_tracker.json")))

   resume_effect_close = is_resuming and recorded_effect_close(encounter_data)
   resume_party_defeated = not resume_effect_close and _resume_party_defeated(encounter_data)
   # #1891: a resumed fight that is already over gets no re-engagement
   # narration; the completion below runs first (the same condition).
   resume_already_over = bool(
       is_resuming
       and combat_state.get("pipelineMode") == "agentic"
       and combat_state.get("pendingDelivery") is None
       and not turn_awaits_recovery(encounter_data)
       and (resume_effect_close or combat_resolved(encounter_data))
   )
   if (
       is_resuming
       and not pending_agentic_recovery
       and not resume_party_defeated
       and not resume_already_over
   ):
       # This is a resumed session. Inject a message to get a re-engagement narration.
       print("[COMBAT_MANAGER] Injecting 'player has returned' message to re-engage AI.")
       debug("RESUME: Starting combat resume flow", category="combat_events")
       print("DEBUG: [RESUME] Starting combat resume flow")
       # D-242 consumer 5: ONE evaluation of the human's down value selects
       # both the resume sentence and the fallback narration.
       resume_human = next(
           (
               creature
               for creature in encounter_data.get("creatures", [])
               if isinstance(creature, dict)
               and resolve_creature_controller(creature, combat_state) == "human"
           ),
           None,
       )
       resume_human_down = is_down(resume_human)
       if resume_human_down:
           resume_instruction = (
               "Re-establish the scene briefly. The player character is "
               "unconscious and cannot act; do not prompt them; end on the "
               "party's situation."
           )
           resume_fallback = T043_RESUME_FALLBACK_NARRATION_DOWN
           resume_rules = down_scene_rules_from_encounter(encounter_data) or ""
           resume_rules_block = f"\n\n{resume_rules}" if resume_rules else ""
       else:
           resume_instruction = (
               "Re-establish the scene briefly and prompt the player for "
               "their next action from the last known state."
           )
           resume_fallback = T043_RESUME_FALLBACK_NARRATION
           resume_rules_block = ""
       resume_prompt = f"""Dungeon Master Note: The game session is resuming after a pause. The player has returned. {resume_instruction}{resume_rules_block}

Return exactly one JSON object with these fields and no others:
- "combat_round": {round_num}
- "narration": a non-empty string
- "actions": []

This is narration only. Do not advance the round or apply any combat action."""
       
       # Stage the prompt in memory so the model sees it, but do not persist an
       # unanswered user message. The prompt and the selected assistant answer
       # are committed together after validation below.
       if not conversation_history or conversation_history[-1].get('content') != resume_prompt:
           debug("RESUME: Adding resume prompt to conversation history", category="combat_events")
           print("DEBUG: [RESUME] Adding resume prompt to conversation history")
           conversation_history.append({"role": "user", "content": resume_prompt})
       else:
           debug("RESUME: Resume prompt already exists, skipping", category="combat_events")
           print("DEBUG: [RESUME] Resume prompt already exists, skipping")

       # Get the AI's re-engagement response.
       # Error handling is split by failing stage so logs distinguish an API
       # failure from a non-JSON response from generic post-processing errors.
       # The user-facing fallback is identical in every stage.
       resume_response = None
       resume_response_content = None
       resume_stage_failed = False
       resume_wall_cut = False

       # Stage 1: API call (model never responded -> API failure)
       fresh_player_data = None
       try:
           print("[COMBAT_MANAGER] Getting re-engagement narration from AI...")
           debug("RESUME: Requesting AI re-engagement response", category="combat_events")
           print("DEBUG: [RESUME] About to call AI for re-engagement")
           # Use base temperature for re-engagement (no validation failures)
           # Select model config per provider
           from model_config import MODEL_PROVIDER
           if MODEL_PROVIDER in ("openai", "claude"):
               combat_config = config.COMBAT_MAIN_GPT54_NONE
           elif MODEL_PROVIDER == "gemini":
               combat_config = config.COMBAT_MAIN_GEMINI_PRO_LOW
           elif MODEL_PROVIDER == "lmstudio":
               combat_config = config.COMBAT_MAIN_LMSTUDIO
           else:  # legacy
               combat_config = config.COMBAT_MAIN_LEGACY

           temperature_used = get_combat_temperature(encounter_data, validation_attempt=0)

           messages_to_send = copy.deepcopy(conversation_history)

           _require_current_combat_invocation(invocation_claim)
           resume_response = capture_and_fanout("T043", api_client.create_completion,
               _request_provider=MODEL_PROVIDER,
               messages=messages_to_send,
               model=combat_config["model"],
               temperature=temperature_used,
               **{k: v for k, v in combat_config.items() if k != "model"})
           _require_current_combat_invocation(invocation_claim)

       except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
           raise
       except Exception as e:
           if (
               isinstance(e, LiveProviderCompletedError)
               and combat_provenance(encounter_data) == "typed"
           ):
               # #1087: a typed resume never re-sends a refused call.
               raise
           resume_stage_failed = True
           # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): no structural retry; the fallback narration.
           resume_wall_cut = api_client.is_wall_cut(e)
           error("FAILURE: T043 re-engagement API call failed.", exception=e, category="combat_events")
           print(f"DEBUG: [RESUME] Error getting re-engagement: {str(e)}")
           debug(f"RESUME: Using fallback narration due to error: {str(e)}", category="combat_events")

       # Stage 2: Extract the response while it is still uncommitted. Logging
       # and telemetry are best effort and cannot select persisted content.
       if not resume_stage_failed:
           try:
               # Log API call to master log
               try:
                   from utils.api_logger import log_api_call
                   log_api_call("combat", messages_to_send, resume_response,
                               metadata={"temperature": temperature_used, "branch": MODEL_PROVIDER, "context": "re-engage"})
               except Exception as e:
                   print(f"[API_LOG] Warning: Failed to log combat call: {e}")

               # Track usage if available
               if USAGE_TRACKING_AVAILABLE:
                   try:
                       track_response(resume_response)
                   except:
                       pass  # Silently ignore tracking errors

               resume_response_content = resume_response.choices[0].message.content.strip()
               debug(f"RESUME: Got AI response, length: {len(resume_response_content)}", category="combat_events")
               print(f"DEBUG: [RESUME] Got AI response, length: {len(resume_response_content)}")

           except Exception as e:
               resume_stage_failed = True
               error("FAILURE: T043 re-engagement post-processing failed.", exception=e, category="combat_events")
               print(f"DEBUG: [RESUME] Error getting re-engagement: {str(e)}")
               debug(f"RESUME: Using fallback narration due to error: {str(e)}", category="combat_events")

       def _retry_t043_resume(_failure):
           _require_current_combat_invocation(invocation_claim)
           try:
               from core.managers.status_manager import status_manager
               status_manager.update_progress(
                   "Correcting combat resume narration...",
               )
           except Exception:
               pass
           retry_messages = copy.deepcopy(conversation_history)
           retry_response = capture_and_fanout(
               "T043",
               api_client.create_completion,
               _request_provider=MODEL_PROVIDER,
               messages=retry_messages,
               model=combat_config["model"],
               temperature=temperature_used,
               **{k: v for k, v in combat_config.items() if k != "model"},
           )
           _require_current_combat_invocation(invocation_claim)
           return retry_response.choices[0].message.content.strip()

       # Validate first, then commit exactly one answered exchange. Malformed
       # raw assistant output never enters durable history.
       narration, used_fallback, resume_parse_error = (
           _finalize_t043_resume_exchange(
               conversation_history,
               resume_prompt,
               resume_response_content,
               round_num,
               retry_provider=(
                   _retry_t043_resume
                   if combat_provenance(encounter_data) == "typed" and not resume_wall_cut
                   else None
               ),
               fallback_narration=resume_fallback,
           )
       )
       if resume_parse_error is not None:
           if isinstance(resume_parse_error, json.JSONDecodeError):
               failure_message = (
                   "FAILURE: T043 returned non-JSON re-engagement response."
               )
           else:
               failure_message = (
                   "FAILURE: T043 returned malformed re-engagement response."
               )
           error(
               failure_message,
               exception=resume_parse_error,
               category="combat_events",
           )
           print(f"DEBUG: [RESUME] Error getting re-engagement: {str(resume_parse_error)}")
           debug(
               f"RESUME: Using fallback narration due to error: {str(resume_parse_error)}",
               category="combat_events",
           )

       _save_combat_history_under_invocation(
           invocation_claim, conversation_history
       )
       _display_combat_opening(narration, invocation_claim)
       if used_fallback:
           debug("RESUME: Displayed and persisted fallback narration", category="combat_events")
       else:
           debug("RESUME: Successfully displayed re-engagement narration", category="combat_events")
       print("DEBUG: [RESUME] Successfully displayed re-engagement narration and flushed output")
   elif not is_resuming:
       # This is a new combat. Use the original logic to get the initial scene.
       debug("AI_CALL: Getting initial scene description...", category="combat_events")
       initiative_order = get_initiative_order(encounter_data)
       
       initial_prompt_text = f"""The setup scene for the combat has already been given and described to the party. Now, describe the combat situation and the enemies the party faces."""

       initial_prompt = _build_initial_combat_prompt(
           encounter_data,
           all_dynamic_state,
           initiative_order,
           preroll_text,
           initial_prompt_text,
           woken_sheets=woken_sheets,
       )

       conversation_history.append({"role": "user", "content": initial_prompt})
       _save_combat_history_under_invocation(
           invocation_claim, conversation_history
       )

       initial_response = None
       initial_response_valid = False
       initial_conversation_length = len(conversation_history)

       # Select model config per provider (before retry loop)
       from model_config import MODEL_PROVIDER
       if MODEL_PROVIDER in ("openai", "claude"):
           combat_config = config.COMBAT_MAIN_GPT54_NONE
       elif MODEL_PROVIDER == "gemini":
           combat_config = config.COMBAT_MAIN_GEMINI_PRO_LOW
       elif MODEL_PROVIDER == "lmstudio":
           combat_config = config.COMBAT_MAIN_LMSTUDIO
       else:  # legacy
           combat_config = config.COMBAT_MAIN_LEGACY

       # #1956: the failures this opening has had; the only completed pass
       # (a validated reply) ends the loop, so the set is never cleared.
       opening_failures = set()
       attempt = -1
       while not initial_response_valid:
           attempt += 1
           _require_current_combat_invocation(invocation_claim)
           try:
               # Calculate temperature with attempt number for dynamic adjustment
               temperature_used = get_combat_temperature(encounter_data, validation_attempt=attempt)

               messages_to_send = copy.deepcopy(conversation_history)

               response = capture_and_fanout("T044", api_client.create_completion,
                   _request_provider=MODEL_PROVIDER,
                   messages=messages_to_send,
                   model=combat_config["model"],
                   temperature=temperature_used,
                   **{k: v for k, v in combat_config.items() if k != "model"})
               _require_current_combat_invocation(invocation_claim)
               
               # Track usage
               if USAGE_TRACKING_AVAILABLE:
                   try:
                       track_response(response)
                   except:
                       pass
               
               initial_response = response.choices[0].message.content.strip()
               conversation_history.append({"role": "assistant", "content": initial_response})
               
               if not is_valid_json(
                   initial_response, check_action_names=combat_provenance(encounter_data) == "legacy"
               ):
                   json_correction = "Invalid JSON format. Please try again."
                   conversation_history.append({"role": "user", "content": json_correction})
                   _end_repeated_t044_failure(
                       opening_failures, ("json", json_correction), invocation_claim,
                       MODEL_PROVIDER, combat_config["model"],
                   )
                   continue

               # FIX: Use the correct variable for the user input parameter
               validation_result = validate_combat_response(initial_response, encounter_data, initial_prompt_text, conversation_history,
                                                            invocation_claim=invocation_claim)
               _require_current_combat_invocation(invocation_claim)
               
               if validation_result is True:
                   initial_response_valid = True
                   break
               else:
                   # validation_result is now the full feedback string
                   conversation_history.append({"role": "user", "content": validation_result})
                   _end_repeated_t044_failure(
                       opening_failures, ("review", validation_result), invocation_claim,
                       MODEL_PROVIDER, combat_config["model"],
                   )
                   continue
           except (CombatTurnPaused, LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                   LiveProviderCompletedError):
               # A completed refusal ends the fight window, never re-sent (#1087).
               raise
           except Exception as e:
               error(f"FAILURE: AI call for initial scene failed on attempt {attempt + 1}", exception=e, category="combat_events")
               if api_client.is_wall_cut(e):
                   # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the opening ends now, as on a repeat.
                   opening_failures.add(("error", type(e), str(e)))
               _end_repeated_t044_failure(
                   opening_failures, ("error", type(e), str(e)), invocation_claim,
                   MODEL_PROVIDER, combat_config["model"], exc=e,
               )
               continue

       conversation_history, initial_response = _finalize_initial_combat_scene(
           conversation_history,
           initial_conversation_length,
           initial_response,
           initial_response_valid,
           "",
       )
       _save_combat_history_under_invocation(
           invocation_claim, conversation_history
       )
       parsed_response = json.loads(initial_response)
       _display_combat_opening(parsed_response['narration'], invocation_claim)
   elif is_resuming and resume_party_defeated and not pending_agentic_recovery:
       # A pending agentic recovery keeps the deferral below.
       debug(
           "RESUME: Whole party defeated; no re-engagement narration, the "
           "party-defeat pause follows (#1335)",
           category="combat_events",
       )
   elif resume_already_over:
       debug(
           "RESUME: The fight is already over; no re-engagement narration, "
           "its completion follows (#1891)",
           category="combat_events",
       )
   else:
       # Staged mechanics are more authoritative than a generic re-engagement
       # scene. Recover/apply them in the loop first, then narrate that exact
       # committed event without spending a T043 call against stale state.
       debug(
           "RESUME: Deferring re-engagement narration until pending agentic "
           "combat recovery completes",
           category="combat_events",
       )
   # --- END: RESUMPTION AND INITIAL SCENE LOGIC ---

   combat_state = ensure_combat_state(encounter_data)
   if combat_state["phase"] == "initializing":
       if combat_provenance(encounter_data) == "typed":
           encounter_data = mark_encounter_awaiting_actor(
               json_file_path,
               invocation_claim=invocation_claim,
           )
           combat_state = ensure_combat_state(encounter_data)
       else:
           combat_state["phase"] = "awaiting_actor"
           save_json_file(json_file_path, encounter_data)

   pending_initial_npc_turns = (
       []
       if is_resuming
       else _living_non_player_turns_before_player(encounter_data)
   )
   
   # Combat loop
   debug("[COMBAT_MANAGER] Entering main combat loop", category="combat_events")
   print("DEBUG: [COMBAT_LOOP] Entering main while True combat loop")
   if is_resuming:
       print("DEBUG: [RESUME] Successfully reached main combat loop after resume")
   # Only fresh automatic windows accumulate pre-claim failures.
   retry_window = None
   retry_kind = None
   retry_streak = retry_total = 0
   retry_cutoff = False
   # S8: the last pass ended on a busy store, so the next history refresh
   # gets one try and the prompt comes back at once.
   busy_pause = False
   # S8 (Q2): busy stores in a row, by the automatic turn they hold.
   busy_window = busy_window_now = None
   busy_streak = 0
   # A refused call does not end the fight: a turn the game plays waits for
   # one line first, so nothing is sent again without the player.
   wait_after_refusal = False
   # A line typed before the fight could take it: the player's action if
   # nothing has happened since, else given back to them.
   carried_line = None if is_go_on(first_line) else (first_line or None)
   carried_is_current = True
   held_words = None

   def require_retry_authority():
       raise_if_save_stopped()
       _require_current_combat_invocation(invocation_claim)
       if _lifecycle_owns_supersession(invocation_claim):
           raise LiveProviderSuperseded("combat entry was superseded")
       return True

   def retry_window_status():
       """Return same, changed, or unknown without normalizing missing evidence."""
       from core.managers.combat_state import active_encounter_is_live

       try:
           tracker = safe_json_load("party_tracker.json", quiet=True)
           world = tracker.get("worldConditions") if isinstance(tracker, dict) else None
           active = world.get("activeCombatEncounter") if isinstance(world, dict) else None
           if not isinstance(active, str) or not active.strip():
               return "unknown"
           snapshot = safe_json_load(f"modules/encounters/encounter_{active}.json", quiet=True)
           state = snapshot.get("combatState") if isinstance(snapshot, dict) else None
           roster = snapshot.get("creatures") if isinstance(snapshot, dict) else None
           if not isinstance(state, dict) or not isinstance(roster, list) or not roster:
               return "unknown"
           if not all(isinstance(row, dict) and row.get("combatantId") for row in roster):
               return "unknown"
           if not all(type(state.get(key)) is int for key in ("revision", "turnCursor", "round")):
               return "unknown"
           if not isinstance(state.get("initiativeOrder"), list) or not all(
               key in state for key in ("pendingTurn", "pendingDelivery", "phase")
           ):
               return "unknown"
           if active != encounter_id:
               return "changed" if active_encounter_is_live(snapshot) else "unknown"
           if state.get("pipelineMode") == "legacy":
               return "changed"
           if state.get("pipelineMode") != "agentic":
               return "unknown"
           ids, automatic = _agentic_actor_window(snapshot)
           key = _automatic_retry_window(
               encounter_id, snapshot, recovery_action(snapshot)["action"], ids, automatic
           )
           return "same" if key == retry_window else "changed"
       except ReadOnlySaveStop:
           raise
       except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
           return "unknown"
       finally:
           require_retry_authority()

   # A downed human gets one control boundary per round in this invocation.
   last_boundary_round = None
   last_completed_agentic_round = None
   party_bonus_progress_round = None
   down_table_talk = None
   
   # Update status to show combat is active
   try:
       from core.managers.status_manager import status_manager
       status_manager.update_status("Combat in progress - awaiting your action", is_processing=False)
   except Exception as e:
       debug(f"Could not update status: {e}", category="status")
   while True:
       # A locally owned scope covers exactly one accepted resumed-combat input.
       # Close it before the next prompt. Fresh combat reuses its caller's outer
       # scope, so the state remains empty and caller authority is never closed.
       _finish_owned_combat_round_scope(owned_round_scope)
       busy_window_now = None

       if retry_cutoff:
           try:
               status = retry_window_status()
               while status != "changed":
                   _display_combat_notice(COMBAT_CONTINUATION_RECEIPT)
                   roll_prompt.mark_free_read(True)
                   try:
                       read_combat_continuation("User: ", available=require_retry_authority)
                   finally:
                       roll_prompt.mark_free_read(False)
                   status = retry_window_status()
                   if status == "same":
                       from utils.capture.live_provider_call import get_live_turn_scope

                       retry_scope = get_live_turn_scope()
                       if retry_scope is not None:
                           with retry_scope.lock:
                               if retry_scope.is_superseded():
                                   raise LiveProviderSuperseded("combat entry was superseded")
                               retry_scope.renew_generation_budget("combat_input")
                       break
           except EOFError:
               break
           retry_window = None

       # Ensure all character data is synced to the encounter
       debug("[COMBAT_MANAGER] Syncing character data to encounter", category="combat_events")
       print("DEBUG: [COMBAT_LOOP] Top of while loop - syncing character data")
       
       # Clear processing status when ready for player input
       try:
           from core.managers.status_manager import status_manager
           status_manager.update_status("", is_processing=False)
       except Exception as e:
           debug(f"Could not clear status: {e}", category="status")
       if retry_cutoff:
           require_retry_authority()
           retry_cutoff = False
       # #2402: an unreadable encounter takes its own path before the sync and
       # the history refresh. No earlier snapshot drives a write or a turn: the
       # fight stays active and the caller's existing pause applies.
       try:
           loop_top_read = safe_json_load(json_file_path)
       except Exception:
           loop_top_read = None
       if not isinstance(loop_top_read, dict):
           error(f"FAILURE: Failed to reload encounter file {json_file_path}", category="file_operations")
           return None, None
       sync_active_encounter()
       _wake_healed(json_file_path, None, path_manager)
       
       # REFRESH CONVERSATION HISTORY WITH LATEST DATA
       debug("STATE_CHANGE: Refreshing conversation history with latest character data...", category="combat_events")
       
       # Reload player info FOR CONVERSATION HISTORY ONLY - use same pattern as NPCs
       # This prevents XP reset bug by not overwriting the in-memory player_info object
       player_name = normalize_character_name(player_info["name"])
       player_file = path_manager.get_character_path(player_name)
       try:
           # Load fresh data for conversation history without overwriting player_info
           fresh_player_data = safe_json_load(player_file)
           if not fresh_player_data:
               error(f"FAILURE: Failed to load player file: {player_file}", category="file_operations")
           else:
               # Update conversation history with fresh data using compressed format
               formatted_player = format_character_for_combat(fresh_player_data, char_type="player")
               conversation_history[2]["content"] = f"Here's the player character data:\n\n{formatted_player}\n"
       except Exception as e:
           error(f"FAILURE: Failed to reload player file {player_file}", exception=e, category="file_operations")
       
       # Reload encounter data
       json_file_path = f"modules/encounters/encounter_{encounter_id}.json"
       encounter_data = None
       try:
           encounter_data = safe_json_load(json_file_path)
           if encounter_data:
               # Find and update the encounter data in conversation history
               for i, msg in enumerate(conversation_history):
                   if msg["role"] == "system" and "Encounter Details:" in msg["content"]:
                       conversation_history[i]["content"] = f"Encounter Details:\n{json.dumps(filter_encounter_for_system_prompt(encounter_data), indent=2)}"
                       break
       except Exception as e:
           error(f"FAILURE: Failed to reload encounter file {json_file_path}", exception=e, category="file_operations")
       if not isinstance(encounter_data, dict):
           error(f"FAILURE: Failed to reload encounter file {json_file_path}", category="file_operations")
           return None, None

       agentic_mode = (
           (encounter_data.get("combatState") or {}).get("pipelineMode")
           == "agentic"
       )
       # A disconnect may happen after the final mechanical commit but before
       # rewards/archive cleanup. Resume that lifecycle before asking for a
       # new player action.
       if (
           agentic_mode
           and (encounter_data.get("combatState") or {}).get(
               "pendingDelivery"
           ) is None
           and not turn_awaits_recovery(encounter_data)
           and (recorded_effect_close(encounter_data) or combat_resolved(encounter_data))
       ):
           character_paths, _context_sheets = _agentic_combat_context(
               encounter_data,
               path_manager,
               monster_templates,
           )
           try:
               return _complete_agentic_combat(
                   encounter_data,
                   json_file_path,
                   character_paths,
                   conversation_history,
                   location_info,
                   party_tracker_data,
                   encounter_id,
                   player_file,
               )
           except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
               raise
           except Exception as exc:
               error(
                   "AGENTIC_COMBAT: Resume completion failed; leaving active encounter intact",
                   exception=exc,
                   category="combat_events",
               )
               return None, None
       # D-242: a player at 0 HP is unconscious, not a stop. The round goes on
       # through the companion and enemy windows below (a downed human is
       # never turn-eligible, so no window is ever built for them). Only a
       # whole-party defeat pauses the encounter (D-DS-3 scene, #184).
       if (
           agentic_mode
           and (encounter_data.get("combatState") or {}).get(
               "pendingDelivery"
           ) is None
           and not world_focus_pending(encounter_data)
           and all_party_resolved(encounter_data)
       ):
           state = encounter_data.get("combatState") or {}
           state["phase"] = "recovery_required"
           state["pauseReason"] = "party_defeated"
           if not safe_write_json(json_file_path, encounter_data):
               raise RuntimeError("Could not persist the party-defeat combat pause")
           _display_combat_notice(tpk_pause_text())
           try:
               from core.managers.status_manager import status_manager
               status_manager.update_status(
                   "Combat paused - the whole party has fallen",
                   is_processing=False,
               )
           except Exception:
               pass
           return None, None
       
       # Reload NPC data
       for creature in encounter_data["creatures"]:
           if creature["type"] == "npc" and creature.get("statsPending") is True:
               # #1447/#1984: no sheet yet; the first intent that targets it builds one.
               continue
           if creature["type"] == "npc":
               # The NPC's own sheet: its recorded sourceRef, else its exact name
               npc_data, matched_filename = load_npc_with_fuzzy_match(creature["name"], path_manager, encounter_data, creature)
               if npc_data and matched_filename:
                   # Update the NPC in the templates dictionary
                   npc_templates[matched_filename] = npc_data
               else:
                   error(f"FAILURE: Failed to reload NPC file for: {creature['name']}", category="file_operations")
       
       # Replace NPC templates in conversation history (with dynamic fields filtered)
       for i, msg in enumerate(conversation_history):
           if msg["role"] == "system" and "NPC Templates:" in msg["content"]:
               conversation_history[i]["content"] = f"NPC Templates:\n{json.dumps({k: filter_dynamic_fields(v) for k, v in npc_templates.items()}, indent=2)}"
               break
       
       # Save updated conversation history
       if agentic_mode:
           try:
               _save_combat_history_under_invocation(
                   invocation_claim,
                   conversation_history,
                   timeout_seconds=0.0 if busy_pause else None,
               )
           except CombatLeaseBusy as busy:
               # S8: a refresh only; the next history save stores it. A busy
               # refresh gives the prompt back instead of ending the fight.
               if _lifecycle_owns_supersession(invocation_claim):
                   raise LiveProviderSuperseded("combat entry was superseded") from busy
               warning(
                   "AGENTIC_COMBAT: history refresh save skipped: %s" % busy,
                   category="combat_events",
               )
           busy_pause = False
       else:
           save_json_file(conversation_history_file, conversation_history)
       
       # Display player stats and get input
       prompt_stats = _combat_prompt_stats(player_info, fresh_player_data)
       player_name_display = prompt_stats["name"]
       current_hp = prompt_stats["hitPoints"]
       max_hp = prompt_stats["maxHitPoints"]
       current_xp = prompt_stats["experience_points"]
       next_level_xp = prompt_stats["exp_required_for_next_level"]
       current_time_str = party_tracker_data["worldConditions"].get("time", "Unknown")
       
       stats_display = f"[{current_time_str}][HP:{current_hp}/{max_hp}][XP:{current_xp}/{next_level_xp}]"
       # D-242: the human creature's down state is a value read from the
       # encounter (the same value the windows use to skip an actor).
       human_creature = next(
           (
               creature
               for creature in encounter_data.get("creatures", [])
               if isinstance(creature, dict)
               and resolve_creature_controller(
                   creature, encounter_data.get("combatState") or {}
               ) == "human"
           ),
           None,
       )
       human_is_down = is_down(human_creature)

       print("DEBUG: [COMBAT_LOOP] About to request player input")
       debug("COMBAT_LOOP: Requesting player input", category="combat_events")
       agentic_actor_ids = []
       skipped_player_notice = None
       presentation_history_input = None
       presentation_skipped_player_notice = None
       down_table_talk = None
       weapon_roll_prompt = None
       weapon_roll_answer = None
       yield_answer = None
       if agentic_mode:
           agentic_recovery = recovery_action(encounter_data)
           # D-242-A round boundary: while the human is down, before the
           # automatic window runs, once per combat round, read one line from
           # the human as a control point (Load/quit/table talk). It is never
           # a request for the character to act.
           current_round_number = (
               encounter_data.get("combatState") or {}
           ).get("round")
           boundary_budget_reason = None
           if (
               not human_is_down
               and last_completed_agentic_round is not None
               and current_round_number == last_completed_agentic_round + 1
               and current_round_number != last_boundary_round
               and party_bonus_progress_round != last_completed_agentic_round
               and _stalled_automatic_round(
                   encounter_data, agentic_recovery, path_manager, monster_templates
               )
           ):
               _display_combat_notice(
                   "The fight is still active. Send 'go on' to let one more round run, or load a save."
               )
               try:
                   read_combat_continuation(f"{stats_display} {player_name_display}: ")
               except EOFError:
                   break
               _require_current_combat_invocation(invocation_claim)
               last_boundary_round = current_round_number
               boundary_budget_reason = "stalled_round"
           elif (
               human_is_down
               and (encounter_data.get("combatState") or {}).get(
                   "pendingDelivery"
               ) is None
               and agentic_recovery["action"] == "continue"
               and current_round_number != last_boundary_round
           ):
               last_boundary_round = current_round_number
               _display_combat_notice(
                   COMBAT_DOWN_SINK_LINE.format(
                       name=player_name_display, token=GO_ON_TOKEN
                   )
               )
               raise_if_save_stopped()
               try:
                   with memory_wait_budget.player_prompt():
                       boundary_line = read_action_line(input,
                           f"{stats_display} "
                           + COMBAT_DOWN_BANNER.format(
                               name=player_name_display, token=GO_ON_TOKEN
                           )
                           + " "
                       )
               except EOFError:
                   error("FAILURE: EOF at the down-scene boundary", category="combat_events")
                   print("DEBUG: [COMBAT_LOOP] EOF at the down boundary, breaking loop")
                   break
               if boundary_line and boundary_line.strip() and not is_go_on(boundary_line):
                   down_table_talk = boundary_line
               debug(
                   "COMBAT_LOOP: down-scene boundary for round %s (table talk: %s)"
                   % (current_round_number, bool(down_table_talk)),
                   category="combat_events",
               )
               # #1756: the boundary line is a player input, so each downed
               # round spends its own generation ceiling (#1468).
               boundary_budget_reason = "down_boundary"
           if boundary_budget_reason is not None:
               retry_window = None
               from utils.capture.live_provider_call import get_live_turn_scope

               boundary_scope = get_live_turn_scope()
               if boundary_scope is not None:
                   boundary_scope.renew_generation_budget(boundary_budget_reason)
           agentic_actor_ids, automatic_initiative_step = _agentic_actor_window(
               encounter_data
           )
           if wait_after_refusal and automatic_initiative_step:
               raise_if_save_stopped()
               try:
                   with memory_wait_budget.player_prompt():
                       waiting_line = read_action_line(input, f"{stats_display} {player_name_display}: ")
               except EOFError:
                   break
               _require_current_combat_invocation(invocation_claim)
               if not waiting_line.strip():
                   continue
               if not is_go_on(waiting_line):
                   carried_line = waiting_line
               from utils.capture.live_provider_call import get_live_turn_scope

               waiting_scope = get_live_turn_scope()
               if waiting_scope is not None:
                   waiting_scope.renew_generation_budget("combat_input")
           wait_after_refusal = False
           if automatic_initiative_step:
               carried_is_current = False
           current_window = _automatic_retry_window(
               encounter_id, encounter_data, agentic_recovery["action"],
               agentic_actor_ids, automatic_initiative_step,
           )
           if current_window != retry_window:
               retry_window = current_window
               retry_total = retry_streak = 0
               retry_kind = None
           # S8 (Q2): once a turn is claimed its retry has no window key above,
           # so a busy store is also counted by the turn it holds.
           busy_state = encounter_data.get("combatState") or {}
           if automatic_initiative_step and agentic_actor_ids:
               busy_window_now = (
                   encounter_id, busy_state.get("round"),
                   busy_state.get("turnCursor"), tuple(agentic_actor_ids),
               )
           if agentic_recovery["action"] == "pause_recovery_conflict":
               recovery_message = (
                   (agentic_recovery.get("recoveryConflict") or {}).get(
                       "playerMessage"
                   )
                   or combat_recovery_notice()
               )
               from core.managers.status_manager import status_manager
               status_manager.update_status(
                   recovery_message,
                   is_processing=False,
               )
               return None, None
           automatic_turn_window = [
               (combatant_by_id(encounter_data, actor_id) or {}).get(
                   "name", "Unknown"
               )
               for actor_id in agentic_actor_ids
           ]
           presentation_turn_window = [
               combatant_presentation_name(
                   encounter_data,
                   actor_id,
                   (combatant_by_id(encounter_data, actor_id) or {}).get(
                       "name", "Unknown"
                   ),
               )
               for actor_id in agentic_actor_ids
           ]
           state = encounter_data.get("combatState") or {}
           already_acted = set(state.get("actedThisRound") or [])
           skipped_player = next(
               (
                   creature
                   for creature in encounter_data.get("creatures", [])
                   if isinstance(creature, dict)
                   and resolve_creature_controller(
                       creature,
                       encounter_data.get("combatState") or {},
                   ) == "human"
                   and creature.get("combatantId") not in already_acted
                   and incapacitated(creature)
                   and str(creature.get("status", "alive")).lower() == "alive"
                   and (
                       not isinstance(
                           creature.get("currentHitPoints"), (int, float)
                       )
                       or creature.get("currentHitPoints") > 0
                   )
               ),
               None,
           )
           if automatic_initiative_step and skipped_player is not None:
               skipped_player_display_name = combatant_presentation_name(
                   encounter_data,
                   skipped_player.get("combatantId"),
                   skipped_player.get("name", "The player character"),
               )
               skipped_player_notice = (
                   f"{skipped_player.get('name', 'The player character')} is "
                   "temporarily incapacitated and cannot act this turn. "
                   "Combat and effect durations continue."
               )
               presentation_skipped_player_notice = (
                   f"{skipped_player_display_name} is "
                   "temporarily incapacitated and cannot act this turn. "
                   "Combat and effect durations continue."
               )
               if stated_only(skipped_player):
                   # #1894: a stated condition has no clock; it lasts until
                   # the story ends it.
                   stated_name = stated_incapacitation(skipped_player)
                   skipped_player_notice = (
                       f"{skipped_player.get('name', 'The player character')} is "
                       f"{stated_name} and cannot act until it ends. Combat continues."
                   )
                   presentation_skipped_player_notice = (
                       f"{skipped_player_display_name} is "
                       f"{stated_name} and cannot act until it ends. Combat continues."
                   )
       else:
           automatic_initiative_step = bool(pending_initial_npc_turns)
           automatic_turn_window = list(pending_initial_npc_turns)
           presentation_turn_window = list(automatic_turn_window)
       if presentation_skipped_player_notice is None:
           presentation_skipped_player_notice = skipped_player_notice
       if agentic_mode and (agentic_recovery.get("pendingTurn") or {}).get("stage") == "yield_pending":
           raise_if_save_stopped()
           offer = agentic_recovery["pendingTurn"]["yieldOffer"]
           try:
               user_input_text, yield_answer = _read_yield_choice(offer["question"])
           except EOFError:
               break
           if yield_answer[1]:
               user_input_text = offer["preview"]["deliveryContext"]["historyInput"]
           carried_line = held_words = None
       elif automatic_initiative_step:
           required_actors = ", ".join(automatic_turn_window)
           if agentic_mode and agentic_recovery["action"] == "apply_staged_events":
               user_input_text = (
                   "System combat recovery: apply and narrate the already-staged "
                   "events from the interrupted turn. Do not request, infer, or "
                   "resolve a new player action."
               )
           elif agentic_mode and agentic_recovery["action"] == "deliver_committed_events":
               user_input_text = (
                   "System combat recovery: deliver the narration receipt for "
                   "the already-committed turn. Do not apply mechanics, request "
                   "input, or resolve another action."
               )
           elif agentic_mode and agentic_recovery["action"] == "pause_invalid_delivery":
               user_input_text = (
                   "System combat recovery is paused because the committed "
                   "narration receipt is invalid. Do not request input or "
                   "resolve another action."
               )
           elif agentic_mode and agentic_recovery["action"] == "pause_untimed_incapacitation":
               user_input_text = (
                   "System combat recovery remains paused because every living "
                   "combatant is incapacitated and no timed effect can advance. "
                   "Do not request input or resolve another action."
               )
           elif agentic_mode and agentic_recovery["action"] == "advance_effect_clock":
               user_input_text = (
                   "System combat continuation: every living combatant is "
                   "temporarily incapacitated. Advance only the deterministic "
                   "effect clock; do not request or resolve a new action."
               )
           else:
               user_input_text = _automatic_turn_continuation_text(
                   automatic_turn_window,
                   player_name_display,
                   skipped_player_notice,
                   human_is_down=human_is_down,
               )
               presentation_history_input = _automatic_turn_continuation_text(
                   presentation_turn_window,
                   player_name_display,
                   presentation_skipped_player_notice,
                   human_is_down=human_is_down,
               )
               if down_table_talk:
                   # D-242-A: the human's table talk rides with the automatic
                   # window's provider input, whole, never inventory-enhanced
                   # and never as the character's action.
                   user_input_text = "%s\n\n%s%s" % (
                       user_input_text, TABLE_TALK_PREFIX, down_table_talk
                   )
                   presentation_history_input = "%s\n\n%s%s" % (
                       presentation_history_input, TABLE_TALK_PREFIX, down_table_talk
                   )
           if not agentic_mode:
               pending_initial_npc_turns = []
           debug(
               "COMBAT_LOOP: Automatically resolving initial higher-initiative "
               f"actors: {required_actors}",
               category="combat_events",
           )
       else:
           retry_window = None
           # The terminal's builtin input() has no stop hook: never ask for
           # an action that could not be saved (issue #654).
           raise_if_save_stopped()
           try:
               # Item 3: an open code-issued weapon roll asks with its own
               # [ROLL] line; the typed answer goes to the turn as is.
               weapon_roll_prompt = (
                   _open_weapon_roll_prompt(json_file_path) if agentic_mode else None
               )
               # #882: the action the player declared as the fight began is
               # offered once, at this first window; marked before it is shown.
               opening_action = (
                   None if weapon_roll_prompt else take_opening_action(json_file_path)
               )
               line_now, carried_line = carried_line, None
               if line_now and (weapon_roll_prompt or not carried_is_current):
                   held_words = line_now if _give_line_back(line_now) else None
                   line_now = opening_action = None
               if line_now:
                   opening_action = None
                   user_input_text = line_now
               else:
                   if opening_action:
                       _offer_opening_action(opening_action)
                   with roll_prompt.reading_line(
                       _open_line_roll(json_file_path) if agentic_mode else None
                   ), memory_wait_budget.player_prompt():
                       user_input_text = read_action_line(input,
                           weapon_roll_prompt or f"{stats_display} {player_name_display}: "
                       )
                   if held_words and not user_input_text.strip():
                       user_input_text = held_words
                   held_words = None
               if weapon_roll_prompt:
                   weapon_roll_answer = user_input_text
                   if not user_input_text.strip():
                       user_input_text = "(Enter: the game rolls)"
               elif opening_action and not user_input_text.strip():
                   user_input_text = opening_action
               print(f"DEBUG: [COMBAT_LOOP] Got player input: {user_input_text[:50]}..." if len(user_input_text) > 50 else f"DEBUG: [COMBAT_LOOP] Got player input: {user_input_text}")
               debug(f"COMBAT_LOOP: Received player input of length {len(user_input_text)}", category="combat_events")
           except EOFError:
               error("FAILURE: EOF when reading a line in run_combat_simulation", category="combat_events")
               print("DEBUG: [COMBAT_LOOP] EOF encountered, breaking loop")
               break
       
       # Skip empty input to prevent infinite loop
       if not user_input_text or not user_input_text.strip():
           continue
       if agentic_mode and not automatic_initiative_step and _yield_control(user_input_text.strip()):
           continue

       if agentic_mode and not automatic_initiative_step:
           from utils.capture.live_provider_call import (
               get_live_turn_scope,
               open_live_turn_scope,
           )

           active_round_scope = get_live_turn_scope()
           if active_round_scope is None:
               # A3-C6: startup resume bypasses main.py's outer-scope opener.
               active_round_scope = open_live_turn_scope()
               owned_round_scope["scope"] = active_round_scope
           # #1468: each player combat input spends its own ceiling.
           active_round_scope.renew_generation_budget("combat_input")

       # The player's submission as typed (D-KW-5: never annotated).
       raw_combat_input_text = user_input_text
       
       presentation_history_input = _delivery_history_input(
           presentation_history_input, user_input_text
       )
       
       # Prepare dynamic state info for all creatures - compact format
       dynamic_state_parts = []
       
       # Player info - ALWAYS reload from character file for current HP (source of truth)
       player_file = path_manager.get_character_path(normalize_character_name(player_name_display))
       try:
           fresh_player_data = safe_json_load(player_file)
           if fresh_player_data:
               # Use fresh data from character file
               current_hp = fresh_player_data.get("hitPoints", 0)
               max_hp = fresh_player_data.get("maxHitPoints", 0)
               player_status = fresh_player_data.get("status", "alive")
               player_condition = fresh_player_data.get("condition", "none")
               player_conditions = fresh_player_data.get("condition_affected", [])
               # Also update spell slots from fresh data
               player_info["spellcasting"] = fresh_player_data.get("spellcasting", {})
           else:
               # Fallback to stale data if load fails
               player_status = player_info.get("status", "alive")
               player_condition = player_info.get("condition", "none")
               player_conditions = player_info.get("condition_affected", [])
       except Exception as e:
           error(f"Failed to reload player data for CREATURE STATES", exception=e, category="combat_events")
           # Fallback to stale data
           player_status = player_info.get("status", "alive")
           player_condition = player_info.get("condition", "none")
           player_conditions = player_info.get("condition_affected", [])
       
       # Extract class features from player
       class_features_names = []
       if fresh_player_data:
           class_features = fresh_player_data.get("classFeatures", [])
           class_features_names = [f.get("name", "") for f in class_features if f.get("name")]
       
       # Build compact state line
       state_line = f"{player_name_display}: HP {current_hp}/{max_hp}, {player_status}"
       if class_features_names:
           state_line += f", Class Features: {', '.join(class_features_names)}"
       if player_condition != "none":
           state_line += f", {player_condition}"
       if player_conditions:
           state_line += f", conditions: {','.join(player_conditions)}"
       
       # Add spell slots inline if player has spellcasting
       spellcasting = player_info.get("spellcasting", {})
       if spellcasting and "spellSlots" in spellcasting:
           spell_slots = spellcasting["spellSlots"]
           slot_parts = []
           for level in range(1, 10):  # Spell levels 1-9
               level_key = f"level{level}"
               if level_key in spell_slots:
                   slot_data = spell_slots[level_key]
                   current_slots = slot_data.get("current", 0)
                   max_slots = slot_data.get("max", 0)
                   if max_slots > 0:  # Only show levels with available slots
                       slot_parts.append(f"L{level}:{current_slots}/{max_slots}")
           if slot_parts:
               state_line += f", Spell Slots: {' '.join(slot_parts)}"
       
       dynamic_state_parts.append(state_line)
       
       # Creature info
       for creature in encounter_data["creatures"]:
           if creature["type"] != "player":
               creature_name = creature.get("name", "Unknown Creature")
               creature_display_name = combatant_presentation_name(
                   encounter_data, creature.get("combatantId"), creature_name
               )
               creature_hp = creature.get("currentHitPoints", "Unknown")
               creature_status = creature.get("status", "alive")
               creature_condition = creature.get("condition", "none")
               
               # Get the actual max HP from the correct source
               npc_data = None
               if creature["type"] == "npc" and creature.get("statsPending") is True:
                   # #1447/#1984: no sheet yet; today's fallback, read with no load.
                   creature_max_hp = creature.get("maxHitPoints", "Unknown")
               elif creature["type"] == "npc":
                   # For NPCs, look up their true max HP from their own character file
                   npc_data, matched_filename = load_npc_with_fuzzy_match(creature_name, path_manager, encounter_data, creature)
                   if npc_data:
                       creature_max_hp = npc_data["maxHitPoints"]
                   else:
                       error(f"FAILURE: Failed to get correct max HP for {creature_name}", category="combat_events")
                       creature_max_hp = creature.get("maxHitPoints", "Unknown")
               else:
                   # For monsters, use the encounter data
                   creature_max_hp = creature.get("maxHitPoints", "Unknown")
               
               # Build compact creature state line
               creature_line = f"{creature_display_name}: HP {creature_hp}/{creature_max_hp}, {creature_status}"
               
               # Add class features for NPCs (party members might have important abilities)
               if creature["type"] == "npc" and npc_data:
                   npc_class_features = npc_data.get("classFeatures", [])
                   if npc_class_features:
                       npc_features_names = [f.get("name", "") for f in npc_class_features if f.get("name")]
                       if npc_features_names:
                           creature_line += f", Class Features: {', '.join(npc_features_names)}"
               
               if creature_condition != "none":
                   creature_line += f", {creature_condition}"
               
               # Add spell slot information inline for NPCs if they have spellcasting
               if creature["type"] == "npc" and npc_data:
                   npc_spellcasting = npc_data.get("spellcasting", {})
                   if npc_spellcasting and "spellSlots" in npc_spellcasting:
                       npc_spell_slots = npc_spellcasting["spellSlots"]
                       npc_slot_parts = []
                       for level in range(1, 10):  # Spell levels 1-9
                           level_key = f"level{level}"
                           if level_key in npc_spell_slots:
                               slot_data = npc_spell_slots[level_key]
                               current_slots = slot_data.get("current", 0)
                               max_slots = slot_data.get("max", 0)
                               if max_slots > 0:  # Only show levels with available slots
                                   npc_slot_parts.append(f"L{level}:{current_slots}/{max_slots}")
                       if npc_slot_parts:
                           creature_line += f", Spell Slots: {' '.join(npc_slot_parts)}"
               
               dynamic_state_parts.append(creature_line)
       
       all_dynamic_state = "\n".join(dynamic_state_parts)
       
       # Check if we need new prerolls based on round progression
       # Use combat_round as primary, fall back to current_round
       current_round = encounter_data.get('combat_round', encounter_data.get('current_round', 1))
       cached_round = encounter_data.get('preroll_cache', {}).get('round', 0)
       # S8: a busy preroll store is raised at the top of this round's try,
       # so it takes the same pause as the round's own stores.
       preroll_busy = None
       
       if current_round > cached_round:
           # Generate fresh prerolls for new round
           preroll_text = generate_prerolls(encounter_data, round_num=current_round)
           preroll_cache = {
               'round': current_round,
               'rolls': preroll_text,
               'preroll_id': f"{current_round}-{random.randint(1000,9999)}",
               'combatantOrder': [
                   creature.get('combatantId')
                   for creature in encounter_data.get('creatures', [])
                   if creature.get('combatantId')
               ],
           }
           if combat_provenance(encounter_data) == "typed":
               try:
                   encounter_data = store_agentic_preroll_cache(
                       json_file_path,
                       preroll_cache,
                       invocation_claim=invocation_claim,
                   )
               except CombatLeaseBusy as busy:
                   preroll_busy = busy
           else:
               encounter_data['preroll_cache'] = preroll_cache
               save_json_file(json_file_path, encounter_data)
           debug(f"STATE_CHANGE: Generated new prerolls for round {current_round}", category="combat_events")
       else:
           # Use cached prerolls for current round
           preroll_text = encounter_data.get('preroll_cache', {}).get('rolls', '')
           if preroll_text:
               preroll_id = encounter_data.get('preroll_cache', {}).get('preroll_id', 'unknown')
               debug(f"STATE_CHANGE: Reusing cached prerolls for round {current_round} (ID: {preroll_id})", category="combat_events")
           else:
               # Fallback if cache missing
               preroll_text = generate_prerolls(encounter_data, round_num=current_round)
               preroll_cache = {
                   'round': current_round,
                   'rolls': preroll_text,
                   'preroll_id': f"{current_round}-{random.randint(1000,9999)}",
                   'combatantOrder': [
                       creature.get('combatantId')
                       for creature in encounter_data.get('creatures', [])
                       if creature.get('combatantId')
                   ],
               }
               if combat_provenance(encounter_data) == "typed":
                   try:
                       encounter_data = store_agentic_preroll_cache(
                           json_file_path,
                           preroll_cache,
                           invocation_claim=invocation_claim,
                       )
                   except CombatLeaseBusy as busy:
                       preroll_busy = busy
               else:
                   encounter_data['preroll_cache'] = preroll_cache
                   save_json_file(json_file_path, encounter_data)
               debug(f"STATE_CHANGE: Generated fallback prerolls for round {current_round}", category="combat_events")
       if preroll_busy is not None and not agentic_mode:
           raise preroll_busy

       # The agentic path replaces the legacy initiative/model/update block as
       # one vertical slice. It chooses intents first, commits deterministic
       # events, then narrates. The legacy T046/T045/T081/T079 writers below
       # are never entered for this encounter mode.
       if agentic_mode:
           character_paths, context_sheets = _agentic_combat_context(
               encounter_data,
               path_manager,
               monster_templates,
           )
           # T105: after one accepted non-empty player input, launch the exact
           # actor-window voice calls in parallel and completion-collect them as
           # part of constructing this typed round. Recovery/automatic opening
           # windows have no fresh player sentence and do not mint a new scope.
           npc_voice_intents = None
           voice_stage = None
           voice_handle = None
           if (
               agentic_recovery["action"] == "continue"
               and not automatic_initiative_step
               and preroll_busy is None
           ):
               # #351: acknowledge the accepted input before the synchronous
               # companion packet and profile work below.
               try:
                   from core.managers.status_manager import (
                       status_processing_combat,
                   )

                   status_processing_combat()
               except Exception:
                   pass
               try:
                   from core.npc.voice_context import (
                       dispatch_combat_voice_stage,
                   )

                   voice_handle = dispatch_combat_voice_stage(
                       recovery_action_name=agentic_recovery["action"],
                       encounter_data=encounter_data,
                       actor_ids=agentic_actor_ids,
                       character_paths=character_paths,
                       context_sheets=context_sheets,
                       party_tracker_data=party_tracker_data,
                       location_info=location_info,
                       player_input=raw_combat_input_text,
                       completion_required=True,
                   )
               except Exception as exc:
                   if isinstance(exc, LiveProviderSuperseded):
                       raise
                   debug(
                       "T105 combat dispatch skipped: %s" % type(exc).__name__,
                       category="combat_events",
                   )
           try:
               from core.ai.combat_agent import build_contextual_spell_payload

               spell_references = build_contextual_spell_payload(
                   context_sheets,
                   actor_names=automatic_turn_window,
                   encounter_context="\n".join(
                       str(value)
                       for value in (
                           encounter_data.get("encounterSummary", ""),
                           location_info.get("description", ""),
                           location_info.get("dmInstructions", ""),
                       )
                       if value
                   ),
               )
           except Exception as exc:
               warning(
                   f"AGENTIC_COMBAT: Spell references unavailable: {exc}",
                   category="combat_events",
               )
               spell_references = {}

           if voice_handle is not None:
               def emit_voice_batch_status(message):
                   try:
                       from core.managers.status_manager import status_manager

                       status_manager.update_status(message, is_processing=True)
                   except Exception:
                       pass

               voice_stage = voice_handle.collect(
                   status_emit=emit_voice_batch_status,
               )
               if voice_stage.intents:
                   npc_voice_intents = {
                       "contractVersion": "npc-voice-intents/v1",
                       "sourceBeatId": voice_stage.batch.batch_id,
                       "actors": {
                           actor_id: dict(row)
                           for actor_id, row in voice_stage.intents.items()
                       },
                   }
               # #269: the batch is committed when it is accepted, before the
               # round runs, so a roll pause (which never re-voices) or a
               # restart cannot lose it; the store dedups a repeated beat.
               try:
                   from core.npc.voice_context import (
                       commit_accepted_combat_voice_batch,
                   )

                   commit_accepted_combat_voice_batch(
                       voice_stage.batch,
                       party_tracker_data,
                   )
               except Exception as exc:
                   debug(
                       "T105 accepted combat event skipped: %s"
                       % type(exc).__name__,
                       category="combat_events",
                   )

           try:
               if preroll_busy is not None:
                   raise preroll_busy
               try:
                   from core.managers.status_manager import status_manager
                   pending_delivery = (
                       encounter_data.get("combatState") or {}
                   ).get("pendingDelivery")
                   status_manager.update_progress(
                       (
                           "Delivering committed combat results..."
                           if isinstance(pending_delivery, dict)
                           else "Resolving combat intents..."
                       ),
                   )
               except Exception:
                   pass
               provider_player_input, delivery_context = (
                   _agentic_turn_request_context(
                       user_input_text,
                       presentation_history_input,
                       presentation_skipped_player_notice,
                   )
               )
               try:
                   outcome = execute_agentic_turn(
                       json_file_path,
                       agentic_actor_ids,
                       character_paths,
                       context_sheets,
                       provider_player_input,
                       spell_references=spell_references,
                       delivery_context=delivery_context,
                       npc_voice_intents=npc_voice_intents,
                       invocation_claim=invocation_claim,
                       weapon_roll_text=weapon_roll_answer,
                       **({"yield_answer": yield_answer} if yield_answer is not None else {}),
                   )
               except HeroYieldPending:
                   # The next read owns the question. Neither it nor the
                   # answer belongs in history or in the planner's input.
                   continue
               except (LiveProviderSuperseded, InvocationSupersededError) as exc:
                   # A supersession no Load/Reset/Exit owns must not end the
                   # fight silently: pause this turn and keep it (#990).
                   if _lifecycle_owns_supersession(invocation_claim):
                       raise
                   _warn_unowned_supersession(exc, json_file_path)
                   raise CombatTurnPaused("unowned supersession") from exc
               except LiveProviderCompletedError as refused:
                   # The fight stays open where it stands. Nothing is sent
                   # again until the player's next line, and that line counts.
                   _require_current_combat_invocation(invocation_claim)
                   if classify_provider_error(refused)["category"] == "turn_call_ceiling":
                       raise  # the game's own bound keeps its "go on" read
                   error(
                       "FAILURE: A combat provider call was refused; the fight waits for the player",
                       exception=refused,
                       category="combat_events",
                   )
                   refusal_line, words = _refused_fight_turn(
                       refused, json_file_path,
                       None if automatic_initiative_step
                       else raw_combat_input_text if weapon_roll_answer is None
                       else weapon_roll_answer,
                       rolled=weapon_roll_answer is not None,
                   )
                   _display_combat_notice(refusal_line)
                   if words:
                       held_words = words if _give_line_back(words) else None
                   wait_after_refusal = True
                   retry_window = None
                   continue
           except (CombatTurnPaused, CombatTransactionError) as exc:
               # S8: a Load, Reset or Exit waiting on the same lock owns a
               # busy store; unwind as the supersede, with no pause line.
               if isinstance(exc, CombatLeaseBusy) and _lifecycle_owns_supersession(invocation_claim):
                   raise LiveProviderSuperseded("combat entry was superseded") from exc
               busy_pause = isinstance(exc, CombatLeaseBusy)
               kind = getattr(exc, "start_failure", None)
               if kind is None and isinstance(exc, CombatLeaseBusy):
                   # S8 (Q2): a busy store counts in an automatic window, so
                   # the existing 'go on' read ends the repeats.
                   kind = ("busy", CombatLeaseBusy)
               if busy_pause and busy_window_now is not None:
                   busy_streak = busy_streak + 1 if busy_window_now == busy_window else 1
                   busy_window = busy_window_now
                   if busy_streak >= 3:
                       busy_window, busy_streak = None, 0
                       retry_cutoff = True
                       continue
               else:
                   busy_window, busy_streak = None, 0
               if retry_window is not None and kind is not None:
                   retry_total += 1
                   retry_streak = retry_streak + 1 if kind == retry_kind else 1
                   retry_kind = kind
                   if retry_streak >= 3 or retry_total >= 5:
                       retry_cutoff = True
                       continue
               # Technical exception text may contain internal state terms,
               # paths, or provider details. Only explicitly approved player
               # messages cross the UI boundary; every other safe pause uses
               # one neutral recovery instruction.
               # #1118 (D-1118-8 D): a code-issued roll's dice card is a system
               # record, shown first under its own id (so a re-ask of the same
               # phase does not show it twice on the web); the DM's words then
               # carry the ask.
               pause_card = getattr(exc, "card", None)
               pause_narration = getattr(exc, "player_message", None) or (
                   None if pause_card else
                   "Combat paused safely. Your turn is preserved. Please try "
                   "the action again, or save and resume the game."
               )
               if pause_card:
                   from core.managers.checks_runtime import _show_check_receipt

                   _show_check_receipt(pause_card, message_id=getattr(exc, "card_id", None))
               pending_delivery = (encounter_data.get("combatState") or {}).get("pendingDelivery")
               clock_only = (
                   agentic_recovery["action"] == "advance_effect_clock"
                   or (agentic_recovery.get("pendingTurn") or {}).get("clockOnly") is True
                   or (
                       isinstance(pending_delivery, dict)
                       and _is_clock_only_delivery(pending_delivery.get("events"))
                   )
               )
               if not clock_only:
                   conversation_history.append(
                       {"role": "user", "content": presentation_history_input}
                   )
               if pause_narration:
                   conversation_history.append(
                       {
                           "role": "assistant",
                           "content": json.dumps(
                               {
                                   "combat_round": current_round,
                                   "narration": pause_narration,
                                   "actions": [],
                               },
                               ensure_ascii=False,
                           ),
                       }
                   )
               try:
                   # S8: a busy store raised at its deadline, so this save
                   # gets what is left of it: one try. The pause line then
                   # comes about _COMBAT_WAIT_SECONDS after the store began.
                   _save_combat_history_under_invocation(
                       invocation_claim,
                       conversation_history,
                       timeout_seconds=0.0 if isinstance(exc, CombatLeaseBusy) else None,
                   )
               except CombatLeaseBusy as busy:
                   # S8: the turn is kept in pendingTurn; the pause line is
                   # saved with the next history save. Play goes on.
                   if _lifecycle_owns_supersession(invocation_claim):
                       raise LiveProviderSuperseded("combat entry was superseded") from busy
                   warning(
                       "AGENTIC_COMBAT: pause history save skipped: %s" % busy,
                       category="combat_events",
                   )
               if pause_narration:
                   if getattr(exc, "player_message", None):
                       _display_combat_narration(pause_narration)
                   else:
                       # #1615: the engine's fallback, not the DM's words.
                       _display_combat_notice(pause_narration)
               if getattr(exc, "player_notice", None):
                   _display_combat_notice(exc.player_notice, session_only=True)
               if (
                   agentic_recovery["action"] == "apply_staged_events"
                   and isinstance(exc, CombatTransactionError)
                   and not getattr(exc, "retryable", False)
               ):
                   paused_encounter = safe_json_load(json_file_path) or encounter_data
                   paused_state = ensure_combat_state(paused_encounter)
                   paused_state["phase"] = "recovery_required"
                   paused_state["pauseReason"] = "staged_turn_replay_failed"
                   if not safe_write_json(json_file_path, paused_encounter):
                       raise RuntimeError(
                           "Could not persist the staged-turn recovery pause"
                       )
                   return None, None
               if (
                   not agentic_actor_ids
                   and agentic_recovery["action"] in {
                       "advance_effect_clock",
                       "pause_invalid_delivery",
                       "pause_untimed_incapacitation",
                   }
               ):
                   paused_encounter = safe_json_load(json_file_path) or encounter_data
                   paused_state = ensure_combat_state(paused_encounter)
                   paused_state["phase"] = "recovery_required"
                   paused_state["pauseReason"] = (
                       "invalid_combat_delivery_receipt"
                       if agentic_recovery["action"] == "pause_invalid_delivery"
                       else "untimed_total_incapacitation"
                   )
                   if not safe_write_json(json_file_path, paused_encounter):
                       raise RuntimeError(
                           "Could not persist the total-incapacitation pause"
                       )
                   return None, None
               continue
           finally:
               try:
                   from core.managers.status_manager import status_manager
                   status_manager.update_status("", is_processing=False)
               except Exception:
                   pass

           retry_window = None
           encounter_data = outcome["encounter"]
           narration = outcome["narration"]
           history_input = (
               outcome.get("historyInput") or presentation_history_input
           )
           display_prefix = (
               outcome.get("displayPrefix")
               if "displayPrefix" in outcome
               else presentation_skipped_player_notice
           )
           if display_prefix:
               narration = f"{display_prefix}\n\n{narration}"
           committed_round = (encounter_data.get("combatState") or {}).get(
               "round", current_round
           )
           delivery_id = outcome.get("deliveryId")
           assistant_payload = {
               "combat_round": committed_round,
               "narration": narration,
               "actions": [],
           }
           if delivery_id:
               # Keep the durable marker inside content. Top-level internal
               # fields are forwarded unchanged by OpenAI-compatible clients
               # and can make later provider calls reject the message list.
               assistant_payload["_combatDeliveryId"] = delivery_id
           history_already_persisted = bool(
               delivery_id
               and _history_has_combat_delivery(
                   conversation_history, delivery_id
               )
           )
           if not history_already_persisted:
               if not _is_clock_only_delivery(outcome.get("events")):
                   conversation_history.append(
                       {"role": "user", "content": history_input}
                   )
               assistant_message = {
                   "role": "assistant",
                   "content": json.dumps(assistant_payload, ensure_ascii=False),
               }
               conversation_history.append(assistant_message)

               # In agentic mode the committed state machine owns round
               # advancement. Keep the existing history compression lifecycle,
               # but trigger it from that durable round instead of model prose.
               # #1471: not when the whole party has fallen; the next pass
               # pauses the fight, and a resumed fight compresses at its next
               # rollover instead.
               if (
                   committed_round > current_round
                   and committed_round >= 2
                   and not (agentic_mode and all_party_resolved(encounter_data))
               ):
                   compressed_history = compress_old_combat_rounds(
                       conversation_history,
                       committed_round,
                       keep_recent_rounds=1,
                       invocation_claim=invocation_claim,
                       encounter=encounter_data,
                   )
                   if compressed_history != conversation_history:
                       conversation_history = compressed_history
               if delivery_id and not _history_has_combat_delivery(
                   conversation_history, delivery_id
               ):
                   raise RuntimeError(
                       "Combat narration marker was lost before history persistence"
                   )
               _save_combat_history_under_invocation(
                   invocation_claim, conversation_history
               )
           if not _display_combat_narration(
               narration, message_id=delivery_id
           ):
               raise RuntimeError(
                   "Could not durably deliver committed combat narration"
               )
           if delivery_id:
               encounter_data = acknowledge_delivery(
                   json_file_path,
                   delivery_id,
                   invocation_claim=invocation_claim,
               )

           if combat_resolved(encounter_data):
               try:
                   final_result = _complete_agentic_combat(
                       encounter_data,
                       json_file_path,
                       character_paths,
                       conversation_history,
                       location_info,
                       party_tracker_data,
                       encounter_id,
                       player_file,
                   )
               except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
                   raise
               except Exception as exc:
                   error(
                       "AGENTIC_COMBAT: Completion failed; state remains recoverable",
                       exception=exc,
                       category="xp_tracking",
                   )
                   continue
               info(
                   "SUCCESS: Agentic combat complete. Exiting simulation.",
                   category="combat_events",
               )
               return final_result
           # Compact round rows retain only the main action's target records.
           # Apply the same progress check to committed bonus targets in memory.
           if any(
               is_party_member(combatant_by_id(encounter_data, event.get("actorId")))
               and _targets_show_combat_progress(
                   encounter_data,
                   ((event.get("bonusAction") or {}).get("outcome") or {}).get("targets"),
               )
               for event in outcome.get("events", ())
           ):
               party_bonus_progress_round = current_round_number
           if committed_round == current_round_number + 1:
               last_completed_agentic_round = current_round_number
           continue
       
       if not automatic_initiative_step:
           # #351: acknowledge the accepted input before the legacy tracker
           # call and the voice stage below.
           try:
               from core.managers.status_manager import status_processing_combat

               status_processing_combat()
           except Exception:
               pass

       # Generate initiative order for validation context
       # Try to use AI-powered live initiative tracker
       # Get recent conversation for analysis (last 6 messages - enough for current round context)
       recent_conversation = _tracker_conversation_with_player_action(
           conversation_history,
           user_input_text,
       )
       live_tracker = generate_available_initiative_tracker(
           encounter_data,
           recent_conversation,
           current_round,
       )
       
       # Parse the tracker output for both markdown and JSON
       turn_window_json = None
       if live_tracker:
           # Extract markdown tracker (everything before ```json)
           json_start = live_tracker.find("```json")
           if json_start != -1:
               initiative_display = live_tracker[:json_start].strip()
               # Extract JSON metadata
               json_end = live_tracker.find("```", json_start + 7)
               if json_end != -1:
                   json_str = live_tracker[json_start + 7:json_end].strip()
                   try:
                       turn_window_json = json.loads(json_str)
                       debug(f"AI_TRACKER: Extracted turn window: {turn_window_json.get('turn_window', [])}", category="combat_events")
                   except json.JSONDecodeError as e:
                       debug(f"AI_TRACKER: Failed to parse JSON metadata: {e}", category="combat_events")
           else:
               # No JSON found, use whole output as markdown
               initiative_display = live_tracker
       else:
           # Combatants are required for either AI or deterministic initiative.
           error("AI_TRACKER: Encounter has no combatants - combat cannot proceed properly", category="combat_events")
           return None, None  # Exit early if tracker fails
       
       # Get the player's name from encounter data or turn_window JSON
       player_character_name = None
       if turn_window_json and "player_name" in turn_window_json:
           player_character_name = turn_window_json["player_name"]
       else:
           for creature in encounter_data["creatures"]:
               if creature["type"] == "player":
                   player_character_name = creature["name"]
                   break
       
       # Create a structured, machine-friendly prompt format
       # DON'T add (player) markers - the tracker handles this properly now
       marked_initiative_display = initiative_display
       
       # Whose turn the tracker points at: the creatures whose own tracker
       # line carries [>], each line matched whole against its creature.
       from .initiative_tracker_ai import tracker_current_turn_names

       current_turn_names = tracker_current_turn_names(
           marked_initiative_display, encounter_data.get("creatures", [])
       )
       
       # Build turn window info if available
       turn_window_text = ""
       if turn_window_json:
           turn_window_text = f"""
--- TURN WINDOW ---
process_until: {turn_window_json.get('process_until', 'unknown')}
turn_window: {json.dumps(turn_window_json.get('turn_window', []))}
"""

       # A real player input is already the player's submitted turn. When the
       # tracker points at that player, deterministically require the same
       # response to resolve the player and every later living actor. This
       # closes the round in one transaction instead of returning control
       # while enemy turns remain unprocessed.
       if automatic_turn_window:
           turn_window_json = {
               "player_name": player_character_name,
               "process_until": automatic_turn_window[-1],
               "turn_window": automatic_turn_window,
               "resolve_submitted_player_action": False,
               "allow_npc_turns": True,
               "allow_round_advance": False,
           }
           turn_window_text = f"""
--- TURN WINDOW ---
process_until: {turn_window_json['process_until']}
turn_window: {json.dumps(automatic_turn_window)}
constraints:
- Process every listed non-player actor exactly once in initiative order.
- Stop at {player_character_name} and request player input.
- Do not resolve a player action or increment combat_round.
"""
       elif (
           not automatic_initiative_step
           and player_character_name in current_turn_names
       ):
           submitted_window = _living_turn_window_from_player(encounter_data)
           if submitted_window:
               turn_window_json = {
                   "player_name": player_character_name,
                   "process_until": submitted_window[-1],
                   "turn_window": submitted_window,
                   "resolve_submitted_player_action": True,
                   "allow_npc_turns": len(submitted_window) > 1,
                   "allow_round_advance": True,
               }
               turn_window_text = f"""
--- TURN WINDOW ---
process_until: {turn_window_json['process_until']}
turn_window: {json.dumps(submitted_window)}
constraints:
- Resolve the submitted player action first.
- Then process every remaining actor in this window exactly once.
- Increment combat_round after the final actor completes the round.
- Stop before any actor in the next round.
"""

       if turn_window_text and "--- TURN WINDOW ---" in marked_initiative_display:
           marked_initiative_display = marked_initiative_display.split(
               "--- TURN WINDOW ---", 1
           )[0].rstrip()
       
       # Generate AC block from encounter data
       ac_block = ""
       ac_values = {}
       
       # First pass: Get AC from encounter data
       for creature in encounter_data.get('creatures', []):
           name = creature.get('name')
           ac = creature.get('armorClass')
           
           if name and ac is not None:
               ac_values[name] = ac
           elif name and creature.get('type') == 'enemy':
               # Try to get AC from monster file
               monster_type = creature.get('monsterType', '').lower()
               if monster_type:
                   try:
                       path_manager = ModulePathManager(party_tracker_data.get("module", "").replace(" ", "_"))
                       monster_file = path_manager.get_monster_path(monster_type)
                       
                       if os.path.exists(monster_file):
                           monster_data = safe_json_load(monster_file)
                           if monster_data and 'armorClass' in monster_data:
                               ac_values[name] = monster_data['armorClass']
                   except:
                       # Silently skip if we can't load the monster file
                       pass
       
       # Build the AC block if we have values
       if ac_values:
           ac_block = "=== ARMOR CLASS (AC) ===\n"
           # Sort creatures by initiative (highest first)
           sorted_creatures = sorted(
               encounter_data.get('creatures', []), 
               key=lambda x: x.get('initiative', 0), 
               reverse=True
           )
           
           for creature in sorted_creatures:
               name = creature.get('name')
               if name in ac_values:
                   ac_block += f"{name}: {ac_values[name]}\n"
           ac_block += "\n"
       
       # Determine the required response based on combat state
       all_monsters_defeated = all_hostiles_resolved(encounter_data)
       if all_monsters_defeated:
           debug("COMBAT_AUTO_EXIT: All monsters defeated, modifying required response", category="combat_events")
           print("[COMBAT_MANAGER] Auto-detecting combat end: All enemies defeated")
           required_response = """--- REQUIRED RESPONSE ---
All monsters have been defeated. Pass the exit action to end combat:
1. Return structured JSON with plan, narration, combat_round, and actions
2. Include exit action with encounterId and reason: 'All enemies defeated'"""
       else:
           required_response = """--- REQUIRED RESPONSE ---
1. Narrate and resolve actions for all NPCs/monsters in initiative order until:
   - The LAST creature in this round has acted, OR
   - Initiative returns to the player
2. Stop narration at that point
3. Return structured JSON with plan, narration, combat_round, and actions"""
       
       # The tracker now always provides properly formatted output with ROUND INFO
       # Don't duplicate sections - use the tracker output as-is
       user_input_with_note = f"""{marked_initiative_display}
{turn_window_text}
--- CREATURE STATES ---
{all_dynamic_state}

{ac_block}--- DICE POOLS ---
Rules:
- Player characters always roll their own dice
- NPCs/monsters use pre-rolled dice pools exactly
- Do not reuse dice; consume in order
- For NPC/Monster ATTACK: use CREATURE ATTACKS list
- For NPC/Monster SAVES: use SAVING THROWS list  
- For damage/spells/other: use GENERIC DICE pool

{preroll_text}

--- RULES ---
- Initiative must be followed strictly
- Only increment combat_round after all alive creatures have acted
- Status updates must be reflected in JSON "actions"
- Do not narrate beyond current round

--- PLAYER ACTION ---
{user_input_text}

{required_response}"""
       
       # Add user input to conversation history: an automatic initiative
       # window is a game marker, a player's turn carries the player's own
       # words beside the turn message (#449); both carry the round the
       # tracker above names (combat_round: current_round).
       if automatic_initiative_step:
           turn_message = hm.marker("user", user_input_with_note, hm.COMBAT_CONTINUATION)
       else:
           turn_message = hm.player_turn(user_input_with_note, raw_combat_input_text)
       turn_message[hm.ROUND_FIELD] = current_round
       conversation_history.append(turn_message)
       save_json_file(conversation_history_file, conversation_history)

       # Compose legacy NPC guidance once for this calculated initiative
       # window. The batch is request-local and is reused for every T045/T040
       # correction attempt below.
       legacy_voice_batch = None
       try:
           from core.npc.voice_context import run_legacy_combat_voice_stage

           character_paths, context_sheets = _agentic_combat_context(
               encounter_data,
               path_manager,
               monster_templates,
           )
           legacy_voice_stage = run_legacy_combat_voice_stage(
               encounter_data=encounter_data,
               turn_window=turn_window_json,
               character_paths=character_paths,
               context_sheets=context_sheets,
               party_tracker_data=party_tracker_data,
               location_info=location_info,
               player_input=raw_combat_input_text,
               conversation_prefix=conversation_history,
           )
           legacy_voice_batch = legacy_voice_stage.batch
       except Exception as exc:
           debug(
               "T105 legacy combat stage skipped: %s"
               % type(exc).__name__,
               category="combat_events",
           )

       # Get AI response with validation and retries
       max_retries = 5
       valid_response = False
       ai_response = None
       validation_attempts = []  # Store all validation attempts for logging
       initial_conversation_length = len(conversation_history)  # Mark where validation started
       
       for attempt in range(max_retries):
           try:
               print(f"[COMBAT_MANAGER] Making AI call for player action (attempt {attempt + 1}/{max_retries})")
               print(f"[COMBAT_MANAGER] Processing player input: {user_input_text[:50]}..." if len(user_input_text) > 50 else f"[COMBAT_MANAGER] Processing player input: {user_input_text}")
               
               # Update status to show AI is processing
               try:
                   from core.managers.status_manager import status_manager
                   status_manager.update_progress("Combat AI processing your action...")
               except Exception as e:
                   debug(f"Could not update status: {e}", category="status")
               
               # Select model config per provider
               from model_config import MODEL_PROVIDER
               if MODEL_PROVIDER in ("openai", "claude"):
                   combat_config = config.COMBAT_MAIN_GPT54_NONE
               elif MODEL_PROVIDER == "gemini":
                   combat_config = config.COMBAT_MAIN_GEMINI_PRO_LOW
               elif MODEL_PROVIDER == "lmstudio":
                   combat_config = config.COMBAT_MAIN_LMSTUDIO
               else:  # legacy
                   combat_config = config.COMBAT_MAIN_LEGACY

               temperature_used = get_combat_temperature(encounter_data, validation_attempt=attempt)

               print(f"DEBUG: [COMBAT] Using model: {combat_config['model']} (temp: {temperature_used}, provider: {MODEL_PROVIDER}, attempt: {attempt + 1})")

               messages_to_send = copy.deepcopy(conversation_history)

               # T105 guidance is private and request-local. The history is
               # copied first, then the same immutable batch is inserted before the
               # final user combat-state message on every correction attempt.
               if legacy_voice_batch is not None:
                   try:
                       from core.npc.voice_context import (
                           inject_legacy_combat_voice_context,
                       )

                       messages_to_send = inject_legacy_combat_voice_context(
                           messages_to_send,
                           legacy_voice_batch,
                       )
                   except Exception as voice_error:
                       debug(
                           "T105 legacy T045 guidance skipped: %s"
                           % type(voice_error).__name__,
                           category="combat_events",
                       )

               response = capture_and_fanout("T045", api_client.create_completion,
                   _request_provider=MODEL_PROVIDER,
                   messages=messages_to_send,
                   model=combat_config["model"],
                   temperature=temperature_used,
                   **{k: v for k, v in combat_config.items() if k != "model"})
               
               # Track usage
               if USAGE_TRACKING_AVAILABLE:
                   try:
                       track_response(response)
                   except:
                       pass  # Silently ignore tracking errors
               
               ai_response = response.choices[0].message.content.strip()
               
               print(f"[COMBAT_MANAGER] AI response received ({len(ai_response)} chars)")
               
               
               # Write raw response to debug file
               os.makedirs("debug", exist_ok=True)
               with open("debug/debug_ai_response.json", "w") as debug_file:
                   json.dump({"raw_ai_response": ai_response}, debug_file, indent=2)
               
               # Temporarily add AI response for validation context
               conversation_history.append({"role": "assistant", "content": ai_response})
               
               # Check if the response is valid JSON
               if not is_valid_json(ai_response):
                   debug(f"VALIDATION: Invalid JSON response from AI (Attempt {attempt + 1}/{max_retries})", category="combat_validation")
                   if attempt < max_retries - 1:
                       # Add error feedback temporarily for next attempt
                       error_msg = "Your previous response was not a valid JSON object with 'narration' and 'actions' fields. Please provide a valid JSON response."
                       conversation_history.append({
                           "role": "user",
                           "content": error_msg
                       })
                       # Log this validation attempt
                       validation_attempts.append({
                           "attempt": attempt + 1,
                           "assistant_response": ai_response,
                           "validation_error": error_msg,
                           "error_type": "json_format",
                           "temperature_used": temperature_used
                       })
                       continue
                   else:
                       warning("VALIDATION: Max retries exceeded for JSON validation. Skipping this response.", category="combat_validation")
                       break
               
               # Parse the JSON response
               parsed_response = json.loads(ai_response)
               if _normalize_legacy_completed_window_round(
                   parsed_response,
                   turn_window_json,
                   current_round,
               ):
                   ai_response = json.dumps(parsed_response, ensure_ascii=False)
                   # Validation and persisted history must both see the
                   # code-owned round, never the model's stale arithmetic.
                   conversation_history[-1]["content"] = ai_response
                   debug(
                       "ROUND_TRACKING: normalized completed legacy window "
                       f"to combat_round={current_round + 1}",
                       category="combat_events",
                   )
               narration = parsed_response["narration"]
               actions = parsed_response["actions"]
               
               # Check for multiple updateEncounter actions
               if check_multiple_update_encounter(actions):
                   debug(f"VALIDATION: Multiple updateEncounter actions detected (Attempt {attempt + 1}/{max_retries})", category="combat_validation")
                   if attempt < max_retries - 1:
                       # Add requery feedback for next attempt
                       requery_msg = create_multiple_update_requery_prompt(parsed_response)
                       conversation_history.append({
                           "role": "user",
                           "content": requery_msg
                       })
                       # Log this validation attempt
                       validation_attempts.append({
                           "attempt": attempt + 1,
                           "assistant_response": ai_response,
                           "validation_error": requery_msg,
                           "error_type": "multiple_update_encounter",
                           "temperature_used": temperature_used
                       })
                       continue
                   else:
                       warning(
                           "VALIDATION: Max retries exceeded for multiple "
                           "updateEncounter correction. Rejecting last response.",
                           category="combat_validation",
                       )
                       break
               
               # Validate the combat logic
               print(f"[COMBAT_MANAGER] Validating combat response (Attempt {attempt + 1}/{max_retries})")
               
               # Update status to show validation is happening
               try:
                   from core.managers.status_manager import status_manager
                   status_manager.update_progress("Validating combat actions...")
               except Exception as e:
                   debug(f"Could not update status: {e}", category="status")
               
               validation_result = validate_combat_response(
                   ai_response,
                   encounter_data,
                   user_input_text,
                   conversation_history,
                   npc_voice_batch=legacy_voice_batch,
                   invocation_claim=invocation_claim,
               )
               
               if validation_result is True:
                   valid_response = True
                   print(f"[COMBAT_MANAGER] Combat response validation PASSED on attempt {attempt + 1}")
                   debug(f"SUCCESS: Response validated successfully on attempt {attempt + 1}", category="combat_validation")
                   break
               else:
                   debug(f"VALIDATION: Response validation failed (Attempt {attempt + 1}/{max_retries})", category="combat_validation")
                   
                   # The validation result is now the full feedback string
                   feedback = validation_result
                   
                   # Log the specific validation failure for debugging
                   debug(f"VALIDATION_ATTEMPT: {attempt + 1} failed", category="combat_validation")
                   
                   if attempt < max_retries - 1:
                       # Add error feedback temporarily for next attempt
                       conversation_history.append({
                           "role": "user",
                           "content": feedback
                       })
                       # Log this validation attempt
                       validation_attempts.append({
                           "attempt": attempt + 1,
                           "assistant_response": ai_response,
                           "validation_error": feedback,
                           "error_type": "combat_logic",
                           "temperature_used": temperature_used
                       })
                       continue
                   else:
                       warning("VALIDATION: Max retries exceeded for combat validation. Using last response.", category="combat_validation")
                       break
           except LiveProviderCompletedError as refused:
               # An older fight ends its window here, maybe rounds after the line
               # that reopened it: the refusal names the line that did not count
               # (in a turn the game plays, the one still waiting, if any).
               refused.unplayed_line = carried_line if automatic_initiative_step else raw_combat_input_text
               raise
           except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
               raise
           except Exception as e:
               error(f"FAILURE: Failed to get or validate AI response (Attempt {attempt + 1}/{max_retries})", exception=e, category="combat_events")
               # #1981 S3 O1 (Orchestration, 2026-12-12): a try cut by the
               # in-process per-try wall is not called again: the loop ends as
               # after its last failed try, never five 2-minute tries.
               wall_cut = api_client.is_wall_cut(e)
               if attempt < max_retries - 1 and not wall_cut:
                   continue
               else:
                   warning("VALIDATION: Max retries exceeded. Skipping this response.", category="combat_validation")
                   break
       
       # Remove all validation attempts. Rejected candidates never cross the
       # state-mutation boundary, even when the final candidate is parseable.
       conversation_history, ai_response = _finalize_combat_validation_history(
           conversation_history,
           initial_conversation_length,
           ai_response,
           valid_response,
           current_round,
       )

       # Log successful validation if it occurred
       if valid_response and validation_attempts:
           validation_attempts.append({
               "attempt": "final",
               "assistant_response": ai_response,
               "validation_result": "success",
               "temperature_used": temperature_used
           })
       
       # Write validation attempts to log file
       if validation_attempts:
           # Create debug/combat directory if it doesn't exist
           debug_combat_dir = os.path.join("debug", "combat")
           os.makedirs(debug_combat_dir, exist_ok=True)
           
           # Create timestamped filename
           from datetime import datetime
           timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]  # Remove last 3 digits of microseconds
           encounter_id = encounter_data.get("encounterId", "unknown").replace("/", "_")
           validation_count = len(validation_attempts)
           validation_filename = f"validation_session_{timestamp}_{encounter_id}_attempts{validation_count}.json"
           validation_log_path = os.path.join(debug_combat_dir, validation_filename)
           try:
               # Create new validation log for this session
               validation_log = []
               
               # Add current validation session
               validation_log.append({
                   "timestamp": datetime.now().isoformat(),
                   "encounter_id": encounter_data.get("encounter_id", "unknown"),
                   "user_input": user_input_text,
                   "validation_attempts": validation_attempts,
                   "final_outcome": "success" if valid_response else "failed_after_retries"
               })
               
               # Write updated log
               with open(validation_log_path, 'w') as f:
                   json.dump(validation_log, f, indent=2)
                   
           except Exception as e:
               warning(f"FAILURE: Failed to write validation log", category="file_operations")
       
       # Save the cleaned conversation history
       save_json_file(conversation_history_file, conversation_history)
       
       if not valid_response or not ai_response:
           error("FAILURE: Failed to get a valid AI response after multiple attempts", category="combat_events")
           _display_combat_notice(T045_REJECTED_ACTION_NARRATION)
           continue

       # The T105 event describes only prior accepted evidence. Commit it once
       # the current T045 candidate crosses T040, before legacy action
       # processing begins. Store failures remain advisory and fail open.
       if legacy_voice_batch is not None:
           try:
               from core.npc.voice_context import (
                   commit_accepted_combat_voice_batch,
               )

               commit_accepted_combat_voice_batch(
                   legacy_voice_batch,
                   party_tracker_data,
               )
           except Exception as exc:
               debug(
                   "T105 accepted legacy combat event skipped: %s"
                   % type(exc).__name__,
                   category="combat_events",
               )

       # Process the validated response
       try:
           round_advanced_this_response = False
           parsed_response = json.loads(ai_response)
           narration = parsed_response["narration"]
           actions = parsed_response["actions"]
           
           print(f"[COMBAT_MANAGER] Processing {len(actions)} combat actions")
           
           # Update status to show actions are being processed
           if len(actions) > 0:
               try:
                   from core.managers.status_manager import status_manager
                   status_manager.update_progress("Processing combat outcomes...")
               except Exception as e:
                   debug(f"Could not update status: {e}", category="status")
           
           for i, action in enumerate(actions):
               action_type = action.get('action', action.get('type', 'unknown'))
               print(f"[COMBAT_MANAGER] Action {i+1}: {action_type}")
           
           # Extract and update combat round if provided
           if 'combat_round' in parsed_response:
               new_round = parsed_response['combat_round']
               # Use combat_round from encounter data, not current_round
               current_combat_round = encounter_data.get('combat_round', encounter_data.get('current_round', 1))
               
               debug(f"ROUND_TRACKING: parsed_response has combat_round={new_round}, encounter has combat_round={current_combat_round}", category="combat_events")
               
               # Only update if round advances (never go backward)
               if isinstance(new_round, int) and new_round > current_combat_round:
                   round_advanced_this_response = True
                   debug(f"STATE_CHANGE: Combat advancing from round {current_combat_round} to round {new_round}", category="combat_events")
                   encounter_data['combat_round'] = new_round
                   # Also update current_round for backwards compatibility
                   encounter_data['current_round'] = new_round
                   # Save the updated encounter data
                   save_json_file(f"modules/encounters/encounter_{encounter_id}.json", encounter_data)
                   
                   # Compress old combat rounds more aggressively - compress after each round
                   # When we start round 3, compress round 1; when we start round 4, compress round 2, etc.
                   if new_round >= 2:
                       debug(f"COMPRESSION: Checking for round compression (current round: {new_round})", category="combat_events")
                       debug(f"COMPRESSION: About to call compress_old_combat_rounds with round {new_round}", category="combat_events")
                       compressed_history = compress_old_combat_rounds(
                           conversation_history,
                           new_round,
                           keep_recent_rounds=1,  # Changed from 2 to 1 for more aggressive compression
                           encounter=encounter_data,
                       )
                       
                       # Save compressed history
                       if len(compressed_history) < len(conversation_history):
                           debug(f"COMPRESSION: History compressed from {len(conversation_history)} to {len(compressed_history)} messages", category="combat_events")
                           conversation_history = compressed_history
                           save_json_file(conversation_history_file, conversation_history)
                           info(f"COMPRESSION: Combat history compressed and saved", category="combat_events")
                       else:
                           debug(f"COMPRESSION: No compression occurred (still {len(conversation_history)} messages)", category="combat_events")
                           
               elif isinstance(new_round, int) and new_round < current_round:
                   warning(f"VALIDATION: Ignoring backward round progression from {current_round} to {new_round}", category="combat_events")
           
               
       except json.JSONDecodeError as e:
           debug(f"VALIDATION: JSON parsing error - {str(e)}", category="combat_events")
           file_only(f"VALIDATION: Raw AI response: {ai_response}", category="combat_events")
           continue
       
       # --- ACTION PROCESSING: CONSOLIDATE AND EXECUTE ---
       # This new block prevents race conditions by consolidating all character
       # updates into a single, authoritative save at the end of combat.

       # A dictionary to hold all change descriptions for each character.
       # e.g., {'eirik_hearthwise': ['used a crossbow bolt', 'took 5 damage'], ...}
       final_character_updates = {}

       # Check if combat is ending in this turn.
       is_combat_ending = any(a.get("action", "").lower() == "exit" for a in actions)

       # Display narration immediately, as it describes the events of the turn.
       _display_combat_narration(narration)

       # STEP 1: GATHER all intended changes from the AI's actions.
       for action in actions:
           action_type = action.get("action", "").lower()
           parameters = action.get("parameters", {})

           if action_type in ["updateplayerinfo", "updatecharacterinfo", "updatenpcinfo"]:
               char_name_key = "characterName" if "characterName" in parameters else "npcName"
               character_name = parameters.get(char_name_key)
               changes = parameters.get("changes")

               if not character_name and changes:
                   # Backstop: the name check sends a nameless update back (#959)
                   warning("CONSOLIDATING: an update names no character; not applied: %r" % (changes,),
                           category="combat_events")
               if character_name and changes:
                   if character_name not in final_character_updates:
                       final_character_updates[character_name] = []
                   final_character_updates[character_name].append(changes)
                   info(f"CONSOLIDATING: Queued change for {character_name}: '{changes}'", category="combat_events")

           elif action_type == "updateencounter":
               # Encounter updates are separate and can be processed immediately.
               encounter_id_for_update = parameters.get("encounterId", encounter_id)
               changes = parameters.get("changes", "")
               info(f"STATE_UPDATE: Processing immediate encounter update: {changes}", category="encounter_management")
               try:
                   encounter_updated, updated_encounter_data = update_encounter.update_encounter(
                       encounter_id_for_update, changes
                   )
                   if encounter_updated:
                       encounter_data = normalize_encounter_status(updated_encounter_data)
                   else:
                       error(
                           f"FAILURE: Encounter update rejected for {encounter_id_for_update}",
                           category="encounter_management"
                       )
               except ReadOnlySaveStop:
                   raise
               except Exception as e:
                   error(f"FAILURE: Failed to update encounter", exception=e, category="encounter_management")
           
           elif action_type == "exit" and is_combat_ending:
               # If combat is ending, add the authoritative HP and XP to our dictionary.
               info("CONSOLIDATING: 'exit' action detected. Calculating final HP and XP.", category="combat_events")
               from core.nql.event_xp import settle_combat

               reward_paths, _ = _agentic_combat_context(encounter_data, path_manager, monster_templates)
               xp_narrative, encounter_data, xp_awarded = settle_combat(
                   json_file_path, _xp_paths(encounter_data, reward_paths),
               )
               info(f"XP_AWARD: Calculated {xp_awarded} XP per participant.", category="xp_tracking")
               conversation_history.append({"role": "user", "content": f"XP Awarded: {xp_narrative}"})
               save_json_file(conversation_history_file, conversation_history)

               for creature in encounter_data.get("creatures", []):
                   if creature.get("type") in ["player", "npc"]:
                       character_name = creature.get("name")
                       if character_name:
                           if character_name not in final_character_updates:
                               final_character_updates[character_name] = []

                           # CRITICAL FIX: Don't set HP from encounter file - character file is source of truth
                           # The encounter file may have stale HP values that would overwrite healing done during combat
                           # Only award XP when combat ends

                           # COMMENTED OUT: This line was setting HP from the encounter file, which can be stale
                           # final_hp = creature.get("currentHitPoints")
                           # final_character_updates[character_name].append(f"set hitPoints to {final_hp}")

                           if xp_awarded > 0:
                               final_character_updates[character_name].append(f"awarded {xp_awarded} experience points")

       # STEP 2: EXECUTE the consolidated updates. This is the only place character files are saved.
       if final_character_updates:
           info("STATE_UPDATE: Applying all consolidated updates.", category="character_updates")
           
           # AMMUNITION DEBUG
           debug(f"AMMO_DEBUG: Processing {len(final_character_updates)} character updates", category="ammunition")
           
           for character_name, changes_list in final_character_updates.items():
               # Join all changes into one comprehensive request string.
               final_change_string = "Following the turn's events: " + ", and ".join(changes_list) + "."
               info(f"FINAL_CHANGE_STRING for {character_name}: {final_change_string}", category="character_updates")

               try:
                   update_success = update_character_info(
                       character_name, final_change_string, report_backup_failure=True,
                   )
                   if not update_success:
                       error(f"FAILURE: Final consolidated update failed for {character_name}.", category="character_updates")
               except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
                   # #1656: a Load, Reset, Quit or read-only save stop ends the combat step.
                   raise
               except Exception as e:
                   error(f"FAILURE: Critical error during consolidated update for {character_name}", exception=e, category="character_updates")

       # STEP 3: If combat ended, perform final cleanup and exit the simulation.
       if is_combat_ending:
           info("AI_CALL: Generating final combat summary...", category="ai_operations")
           final_result = _finalize_combat_exit(
               conversation_history,
               location_info,
               party_tracker_data,
               encounter_id,
               player_file,
               encounter_data=encounter_data,
           )
           info("SUCCESS: Combat complete. Exiting simulation.", category="combat_events")
           return final_result

       # Save updated conversation history after processing all actions
       save_json_file(conversation_history_file, conversation_history)

       if round_advanced_this_response:
           refreshed_encounter = safe_json_load(
               f"modules/encounters/encounter_{encounter_id}.json"
           )
           if isinstance(refreshed_encounter, dict):
               encounter_data = refreshed_encounter
           pending_initial_npc_turns = (
               _living_non_player_turns_before_player(encounter_data)
           )

def main():
    debug("INITIALIZATION: Starting main function in combat_manager", category="combat_events")
    
    # Load party tracker
    try:
        party_tracker_data = safe_json_load("party_tracker.json")
        if not party_tracker_data:
            error("FAILURE: Failed to load party_tracker.json", category="file_operations")
            return
    except Exception as e:
        error(f"FAILURE: Failed to load party tracker", exception=e, category="file_operations")
        return
    
    # Get active combat encounter
    active_combat_encounter = party_tracker_data["worldConditions"].get("activeCombatEncounter")
    
    if not active_combat_encounter:
        info("STATE_CHANGE: No active combat encounter located.", category="combat_events")
        return
    
    # Get location data to pass to the simulation
    current_location_id = party_tracker_data["worldConditions"]["currentLocationId"]
    location_data = get_location_data(current_location_id)
    
    if not location_data:
        error(f"FAILURE: Failed to find location {current_location_id}", category="location_transitions")
        return
    
    # Run the combat simulation, passing the loaded location_data
    dialogue_summary, updated_player_info = run_combat_simulation(active_combat_encounter, party_tracker_data, location_data)
    
    info("SUCCESS: Combat simulation completed.", category="combat_events")
    if dialogue_summary:
        info(f"SUMMARY: Dialogue Summary: {dialogue_summary}", category="combat_events")

if __name__ == "__main__":
    main()
