# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

# ============================================================================
# UPDATE_CHARACTER_INFO.PY - CHARACTER DATA MANAGEMENT LAYER
# ============================================================================
# 
# ARCHITECTURE ROLE: Character State Management - AI-Driven Updates with Validation
# 
# DEBUG & TROUBLESHOOTING:
# =======================
# - All character updates are logged to: debug/character_updates_log.json
# - Each log entry contains:
#   - timestamp: When the update occurred
#   - character_name: Character being updated
#   - changes_requested: What the user/DM requested
#   - raw_ai_response: EXACT JSON returned by AI (shows delta-only efficiency)
#   - parsed_updates: Parsed version of the response
#   - validation_results: Schema validation outcome
#   - final_outcome: success/failure
# 
# PERFORMANCE MONITORING:
# ======================
# To check update efficiency:
#   jq '.updates[-10:] | .[] | {character: .character_name, size: (.raw_ai_response | length)}' debug/character_updates_log.json
# 
# Common update sizes (delta-only):
# - Currency only: ~60 characters
# - HP only: ~40 characters  
# - Single spell slot: ~120 characters
# - Full spell restoration: ~1200 characters
# 
# SPECIAL HANDLING:
# ================
# - temporaryEffects: Complete array replacement (not merged)
# - Equipment: Smart merging by item_name
# - Ammunition: engine-owned stock (core/nql/ammunition); T079 returns quantityDelta per row, never totals
# - Currency: engine-owned (core/nql/currency); T079 returns currencyDelta (signed per coin), never totals
# 
# COMMON ISSUES & SOLUTIONS:
# =========================
# 1. "Invalid format specifier" - Check debug log for malformed AI response
# 2. Effects not clearing - Verify temporaryEffects is in complete_replacement_arrays
# 3. Currency not updating - T079 must return currencyDelta; a 'currency' totals object is refused
# 4. Equipment not merging - Check item_name matches exactly
# 
# This module provides secure, validated character data updates using AI to
# interpret natural language change requests while preventing data corruption
# through intelligent merging and validation strategies.
# 
# KEY RESPONSIBILITIES:
# - AI-driven character data interpretation and updates
# - Deep merge functionality to prevent data loss
# - Critical field validation and corruption prevention  
# - Schema validation and data integrity enforcement
# - Character backup and rollback capabilities
# 
# DATA INTEGRITY DESIGN:
# - DEEP MERGE STRATEGY: Preserves nested object data during partial updates
# - CRITICAL FIELD PROTECTION: Validates essential fields aren't deleted
# - CORRUPTION PREVENTION: Blocks updates that would destroy important data
# - ROLLBACK CAPABILITY: Maintains original data for recovery if needed
# 
# AI INTEGRATION ARCHITECTURE:
# - Natural language change processing via OpenAI models
# - Model-specific optimization (different models for players vs NPCs)
# - Intelligent prompt engineering to prevent partial object replacement
# - Multi-attempt processing with validation between attempts
# 
# VALIDATION LAYERS:
# 1. Schema Validation: Ensures data structure compliance
# 2. Critical Field Validation: Prevents accidental deletion of key data
# 3. AI Character Validation: Post-update character sheet validation
# 4. Character Effects Validation: Equipment and ability effects validation
# 
# DATA CORRUPTION PREVENTION:
# - Problem: AI returning partial objects that replace entire nested structures
# - Solution: Deep merge + critical field validation + enhanced prompting
# - Example: Spell slot updates preserve spellcasting ability, DC, spells list
# - Debugging: Comprehensive logging of problematic updates for analysis
# 
# ARCHITECTURAL INTEGRATION:
# - Core dependency for main.py character update actions
# - Integrates with conversation_utils.py for character data display
# - Uses module_path_manager.py for file location resolution
# - Supports character_validator.py for post-update validation
# 
# DESIGN PATTERNS:
# - Command Pattern: Encapsulated character update operations
# - Template Method: Standardized update workflow with role-specific variations
# - Strategy Pattern: Different AI models for different character types
# - Guard Pattern: Multiple validation layers preventing corruption
# 
# This module ensures character data integrity while providing flexible,
# AI-driven updates that understand natural language change requests.
# ============================================================================

import json
import copy
import errno
import shutil
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from jsonschema import validate, ValidationError
import config
from utils.encoding_utils import normalize_character_name
from core.ai import api_client
from core.effects.model import without_stat_block_grant_proof
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from utils.capture.live_provider_call import (
    LiveProviderCompletedError,
    LiveProviderSuperseded,
)
from utils.transient_filesystem import ReadOnlySaveStop
register_callsite("T079", "updates/update_character_info.py", 1692)
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Tuple, Dict, Any, Optional

# Import OpenAI usage tracking (safe - won't break if fails)
try:
    from utils.openai_usage_tracker import track_response
    USAGE_TRACKING_AVAILABLE = True
except:
    USAGE_TRACKING_AVAILABLE = False
    def track_response(r): pass
import time
import re
# Model configuration loaded via config dicts in model_config.py
from utils.module_path_manager import ModulePathManager
from utils.file_operations import safe_write_json, safe_read_json
from utils.encoding_utils import safe_json_load
from utils.status_words import status_word_refusal
from core.validation.character_validator import AICharacterValidator, armor_contract_errors
from core.validation.character_effects_validator import AICharacterEffectsValidator
from utils.enhanced_logger import debug, info, warning, error, set_script_name, file_only

# Set script name for logging
set_script_name(__name__)

# Constants
TEMPERATURE = 0.7
VALIDATION_TEMPERATURE = 0.1  # Lower temperature for validation

# A character update is a read -> model decision -> merge -> write transaction.
# Atomic writes prevent truncated JSON, but they do not prevent two transactions
# from reading the same snapshot and overwriting one another. Keep distinct
# characters parallel while serializing the complete transaction per file.
_CHARACTER_UPDATE_LOCKS = {}
_CHARACTER_UPDATE_LOCKS_GUARD = threading.Lock()

# ANSI escape codes - REMOVED per CLAUDE.md guidelines
# All color codes have been removed to prevent Windows console encoding errors

def load_schema():
    """Load the unified character schema"""
    with open("schemas/char_schema.json", "r") as schema_file:
        return json.load(schema_file)

def load_conversation_history():
    data = safe_read_json("modules/conversation_history/conversation_history.json")
    return data if data else []

def reserved_character_ids():
    """The engine character ids the game's own worlds use (#949): no character
    may resolve to one of them."""
    from core.nql.attacks import ATTACKER, TARGET
    from core.nql.saves import SOURCE
    from utils.roster_conversion import ACTOR
    return (ATTACKER, TARGET, SOURCE, ACTOR)


def name_refusal(character_name, status_words=True):
    """Why a new character cannot take this name, or None (#949). A name with
    no letter or digit gives the empty file stem (characters/.json); a name
    whose engine id is a reserved one would share it (travel leaves a member
    with the roster actor's id out of the party). With status_words, a name
    carrying a status word is refused too (#1119)."""
    name = str(character_name or "")
    if not normalize_character_name(name):
        return f"the name {name!r} has no letter or digit, so it cannot name a character file"
    from core.nql.genesis import character_id
    cid = character_id({"name": name})
    if cid in reserved_character_ids():
        return f"the name {name!r} gives the engine id {cid}, which the rules engine reserves for itself"
    if status_words:
        return status_word_refusal(name)
    return None


def _is_backup_sheet_file(filename):
    return filename.endswith(".bak") or filename.endswith("_BU.json") or "backup" in filename

def _legacy_sheet_id(sheet, root="", *, exists=None):
    """The file id of a sheet saved before #894 as characters/.json: its name's
    stem, which ModulePathManager maps back to that file; None when it would
    not (#1082)."""
    exists = exists or os.path.exists
    name = sheet.get("name") if isinstance(sheet, dict) else None
    stem = normalize_character_name(name) if isinstance(name, str) else ""
    if (not stem or stem.isascii() or normalize_character_name(stem) != stem
            or exists(os.path.join(root, "characters", f"{stem}.json"))):
        return None
    return stem

def _lookup_stops():
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop
    return (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop)


def _read_sheet_waiting(path, wait):
    """A sheet's bytes; while the read is busy, wait() and read again."""
    from utils.transient_filesystem import (
        ReadOnlySaveStop, is_transient_filesystem_error, read_bytes_preserving_errors,
    )

    while True:
        try:
            return read_bytes_preserving_errors(path)
        except ReadOnlySaveStop:
            raise
        except OSError as error:
            if not is_transient_filesystem_error(error):
                raise
        wait()


def _sheet_candidates(wait, *, strict=False, root=""):
    """The sheet files a name lookup reads. Without ``wait``, glob plus the
    legacy characters/.json, as since #1082; with ``wait``, the same names
    through scandir_names, so a busy listing waits instead of listing nothing."""
    import glob

    directory = os.path.join(root, "characters")
    if wait is None and not strict:
        char_files = glob.glob(os.path.join(directory, "*.json"))
    else:
        from utils.transient_filesystem import scandir_names

        def unavailable():
            raise OSError("Character sheet directory is busy")

        names, complete = scandir_names(directory, wait or unavailable, pattern="*.json")
        if strict and not complete:
            try:
                os.stat(directory)
            except FileNotFoundError:
                return []
            raise OSError("Character sheet directory could not be read")
        char_files = [os.path.join(directory, name) for name in names]
    # glob never matches a dotfile; a sheet saved before #894 is characters/.json (#1082)
    legacy = os.path.join(directory, ".json")
    if (os.path.lexists if strict else os.path.isfile)(legacy):
        char_files.append(legacy)
    return char_files


def numbered_sheet_base(character_name):
    """The unsuffixed sheet name a numbered encounter copy may resolve to."""
    duplicate = re.match(r"^(.+)_([2-9]|[1-9][0-9]+)$", character_name.strip())
    return duplicate.group(1) if duplicate else None


def find_character_file_fuzzy(character_name, *, wait=None, strict_path=False, file_id=None,
                              root="", files=None):
    """Find the character file for a name, exactly (#855, family 2 Part B).

    The name is kept for its callers; it no longer matches loosely. In order:
    - characters/<normalized name>.json;
    - the one non-backup sheet in characters/ whose own "name" is this name
      (case ignored, "_" read as a space), for a sheet whose file id differs
      from its name, such as "Ranger Thane" in corrupted_ranger_thane.json;
    - for a name ending in "_<n>" (n >= 2), the name combat_builder gives a
      second copy of an NPC in one encounter, the same two steps on the name
      before the suffix.
    A near name ("Kira", "Captain Bryn") returns None: it is never resolved to
    another character's file. An unreadable sheet is skipped with a warning,
    so one bad file cannot make a lookup fail.
    With ``wait``, a busy sheet or listing waits and a stop propagates; other
    unreadable sheets are still skipped.
    With ``strict_path``, return the exact file path matching the supplied file
    ID or internal name. Raise on unreadable or ambiguous evidence, and omit
    the copy-suffix fallback.

    Args:
        character_name (str): The character name to search for

    Returns:
        str: The matched filename (without .json extension) or None if no match found
    """
    matched, _, _ = find_character_binding(
        character_name, wait=wait, strict_path=strict_path, file_id=file_id, root=root, files=files,
    )
    return matched


def _character_name_key(name):
    return " ".join(str(name or "").replace("_", " ").lower().split())


def character_sheet_matches_name(sheet, name):
    return (isinstance(sheet, dict) and isinstance(sheet.get("name"), str)
            and _character_name_key(sheet["name"]) == _character_name_key(name))


def find_character_binding(character_name, *, wait=None, strict_path=False, file_id=None,
                           root="", files=None):
    """Return the bound file ID (or strict path), bound name, and whether candidates exist."""
    if not isinstance(character_name, str) or not character_name.strip():
        return None, None, False

    exists = files.exists if files is not None else os.path.exists
    open_file = files.open if files is not None else open

    def resolve(name):
        normalized_name = normalize_character_name(name)
        if not strict_path and normalized_name and exists(
            os.path.join(root, "characters", f"{normalized_name}.json")
        ):
            return normalized_name, True
        exact_ids = {normalized_name, normalize_character_name(file_id or name)} if strict_path else ()
        matches = []
        char_files = (files.character_paths(root) if files is not None
                      else _sheet_candidates(wait, strict=strict_path, root=root))
        is_backup = is_character_backup_file if strict_path else _is_backup_sheet_file
        for char_file in sorted(char_files):
            filename = os.path.basename(char_file)
            if is_backup(filename):
                continue
            try:
                if wait is None:
                    with open_file(char_file, "rb") as f:
                        raw = f.read()
                else:
                    raw = _read_sheet_waiting(char_file, wait)
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    if strict_path:
                        raise
                    # safe_json_load's retry, without its sanitizing: the
                    # stored name is compared as written (#938).
                    text = raw.decode("utf-8", errors="replace")
                sheet = json.loads(text)
            except Exception as e:
                if strict_path or (wait is not None and isinstance(e, _lookup_stops())):
                    raise
                if files is not None and not isinstance(e, (FileNotFoundError, json.JSONDecodeError)):
                    raise
                if files is None:
                    warning(f"CHARACTER_LOOKUP: skipped unreadable sheet {char_file} ({type(e).__name__})", category="character_updates")
                continue
            if strict_path and not isinstance(sheet, dict):
                raise ValueError("Character sheet is not an object")
            stem = os.path.splitext(filename)[0]
            if ((strict_path and stem in exact_ids)
                    or character_sheet_matches_name(sheet, name)):
                if strict_path:
                    matches.append(char_file)
                elif filename == ".json":
                    legacy_id = _legacy_sheet_id(sheet, root, exists=exists)
                    if legacy_id:
                        matches.append(legacy_id)
                else:
                    matches.append(stem)
        if strict_path and len(matches) > 1:
            raise ValueError("More than one character sheet matches")
        return (matches[0] if len(matches) == 1 else None), bool(matches)

    found, has_candidates = resolve(character_name)
    if found:
        return found, character_name, True
    if not strict_path:
        base = numbered_sheet_base(character_name)
        if base is not None:
            found, base_has_candidates = resolve(base)
            if found:
                return found, base, True
            has_candidates = has_candidates or base_has_candidates
    return None, None, has_candidates


def ordinary_sheet_bound(name, files, *, allow_missing):
    """Check the name-based combat binding against a read-only file source."""
    from utils.module_path_manager import character_sheet_path

    matched, bound_name, has_candidates = find_character_binding(name, files=files)
    if matched is None:
        return allow_missing and not has_candidates
    path = character_sheet_path(matched, files=files)
    try:
        sheet = safe_json_load(path, open_file=files.open, quiet=True)
    except json.JSONDecodeError:
        # The normal combat reader cannot use a sheet with broken JSON.
        return False
    base = numbered_sheet_base(bound_name)
    return (character_sheet_matches_name(sheet, bound_name)
            or base is not None and character_sheet_matches_name(sheet, base))

def resolve_npc_sheet_id(npc_name, encounter=None, creature=None):
    """The file id of an encounter NPC's sheet (#855, family 2 Part B).

    A typed-agentic encounter records each NPC's sheet as the sourceRef of its
    scene participant, found by the creature's combatantId, so the name is not
    read. Otherwise (an older encounter, or no encounter) the name is resolved
    exactly by find_character_file_fuzzy. Never raises.
    """
    try:
        combatant_id = creature.get("combatantId") if isinstance(creature, dict) else None
        scene = encounter.get("sceneFacts") if isinstance(encounter, dict) else None
        participants = scene.get("participants") if isinstance(scene, dict) else None
        if combatant_id and isinstance(participants, list):
            for participant in participants:
                if isinstance(participant, dict) and participant.get("combatantId") == combatant_id:
                    source_ref = participant.get("sourceRef")
                    if participant.get("sourceKind") == "character" and isinstance(source_ref, str):
                        filename = os.path.basename(source_ref.replace("\\", "/"))
                        if filename == ".json":
                            # characters/.json (#1082): its id is its name's stem, not ".json"
                            legacy = os.path.join("characters", ".json")
                            if os.path.isfile(legacy):
                                with open(legacy, "r", encoding="utf-8", errors="replace") as f:
                                    legacy_id = _legacy_sheet_id(json.load(f))
                                if legacy_id:
                                    return legacy_id
                            break
                        if (filename.endswith(".json") and not _is_backup_sheet_file(filename)
                                and os.path.exists(os.path.join("characters", filename))):
                            return os.path.splitext(filename)[0]
                    break
    except Exception as e:
        warning(f"CHARACTER_LOOKUP: encounter sheet reference unreadable ({type(e).__name__})", category="character_updates")
    return find_character_file_fuzzy(npc_name)

def detect_character_role(character_name):
    """Detect character role from existing data or file location"""
    # Get current module from party tracker for consistent path resolution
    try:
        party_tracker_data = safe_json_load("party_tracker.json")
        current_module = party_tracker_data.get("module", "").replace(" ", "_") if party_tracker_data else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    
    # First try player path
    player_path = path_manager.get_character_path(character_name)
    try:
        with open(player_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data.get('character_role', 'player')
    except FileNotFoundError:
        pass
    
    # Then try NPC path
    npc_path = path_manager.get_character_path(character_name)
    try:
        with open(npc_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data.get('character_role', 'npc')
    except FileNotFoundError:
        pass
    
    # Default to NPC if not found (most characters created are NPCs)
    return 'npc'

def fuzzy_match_character_name(input_name, party_tracker_data):
    """
    Resolve a name the model gave to a party character's exact name.

    Only an exact match counts: case is ignored and "_" reads as a space, so
    "scout_kira" is "Scout Kira". A near name ("Kira", "Scout Elen") is never
    resolved to another character; it returns None and the caller reports that
    no sheet was found (#855, family 2).
    """
    def key(name):
        return " ".join(str(name or "").replace("_", " ").lower().split())

    wanted = key(input_name)
    if not wanted:
        return None
    for member in party_tracker_data.get("partyMembers", []) or []:
        if isinstance(member, str) and key(member) == wanted:
            return member
    for npc in party_tracker_data.get("partyNPCs", []) or []:
        npc_name = npc.get("name", "") if isinstance(npc, dict) else ""
        if npc_name and key(npc_name) == wanted:
            return npc_name
    return None

def get_character_path(character_name, character_role=None):
    """Get the appropriate file path for a character"""
    # Get current module from party tracker for consistent path resolution
    try:
        party_tracker_data = safe_json_load("party_tracker.json")
        current_module = party_tracker_data.get("module", "").replace(" ", "_") if party_tracker_data else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    
    # Use the updated path manager that handles unified/legacy fallback
    return path_manager.get_character_path(character_name)

def process_conversation_history(history, character_role):
    """Process conversation history based on character role"""
    if character_role == 'player':
        # Player-specific processing
        for message in history:
            if message["role"] == "user" and message["content"].startswith("Leveling Dungeon Master Guidance"):
                message["content"] = "DM Guidance: Proceed with leveling up the player character given the 5th Edition role playing game rules. Only level the player one level at a time to ensure no mistakes are made. You must ask the player for important decisions and choices they would have control over. After the player has provided the needed information then use the 'updatePlayerInfo' to pass all changes to the players character sheet and include the experience goal for the next level. Do not update the player's information in segments."
    # NPC processing can be added here if needed
    return history

def format_schema_for_prompt(schema, character_role):
    """Format schema information for inclusion in the prompt"""
    if character_role == 'player':
        schema_info = "Character Schema - Valid fields and values:\n\n"
    else:
        schema_info = "NPC Schema - Valid fields and values:\n\n"
    
    properties = schema.get('properties', {})
    
    # Group fields by type for better readability
    simple_fields = []
    enum_fields = []
    array_fields = []
    object_fields = []
    
    for field, definition in properties.items():
        field_type = definition.get('type', 'unknown')
        
        if 'enum' in definition:
            enum_fields.append(f"- {field}: Must be one of {definition['enum']}")
        elif field_type == 'array':
            items_type = definition.get('items', {}).get('type', 'object')
            if items_type == 'object':
                array_fields.append(f"- {field}: Array of objects")
            else:
                array_fields.append(f"- {field}: Array of {items_type}")
        elif field_type == 'object':
            object_fields.append(f"- {field}: Object with specific structure")
        else:
            simple_fields.append(f"- {field}: {field_type}")
    
    # Add field categories to schema info
    if enum_fields:
        schema_info += "Enum Fields (must match exactly):\n" + "\n".join(enum_fields) + "\n\n"
    
    if simple_fields:
        schema_info += "Simple Fields:\n" + "\n".join(simple_fields) + "\n\n"
    
    if array_fields:
        schema_info += "Array Fields:\n" + "\n".join(array_fields) + "\n\n"
    
    if object_fields:
        schema_info += "Object Fields:\n" + "\n".join(object_fields) + "\n\n"
    
    # Add role-specific examples
    # Add common item type guidance
    schema_info += """
CRITICAL - Valid item_type values (MUST use one of these EXACTLY):
- "weapon" - swords, bows, daggers, melee and ranged weapons
- "armor" - body armor and shields only (armor_category and ac_base required); cloaks, boots, gloves and other worn magic items are "miscellaneous" with an item_subtype
- "ammunition" - arrows, bolts, sling bullets, thrown weapon ammo
- "consumable" - potions, scrolls, food, rations, anything consumed when used
- "equipment" - tools, torches, rope, containers, utility items
- "miscellaneous" - rings, amulets, wands, truly miscellaneous items only

NEVER use: "wondrous item", "magic item", "magical" or any other value!
Every equipment entry carries all four of item_name, item_type, description and quantity (the schema refuses an entry missing any of them).
Valid item_subtype values (when given): scroll, potion, wand, ring, amulet, cloak, boots, gloves, helmet, rod, staff, food, other.
A "charges" object ({"current": N, "max": M}) is owned by the rules engine: keep an existing item's charges exactly as they are on the sheet (the expendCharges action spends them; never lower or raise them here). Give charges only to a NEW charged item (current = max unless the narration states a used count).

NOTE: Enhanced categorization system fixes GitHub issue #45 (inconsistent item storage)

Enhanced Item Type Mappings:
- Arrows/Bolts/Bullets -> item_type: "ammunition"
- Travel Ration/Food -> item_type: "consumable", item_subtype: "food"
- Torch/Rope/Tools -> item_type: "equipment", item_subtype: "other"
- Studded Leather Armor -> item_type: "armor", description: "Light armor. AC 12 + Dex modifier."
- Cloak of Elvenkind -> item_type: "miscellaneous", item_subtype: "cloak"
- Ring of Protection -> item_type: "miscellaneous", item_subtype: "ring"
- Wand of Magic Missiles -> item_type: "miscellaneous", item_subtype: "wand"
- Potion of Healing -> item_type: "consumable", item_subtype: "potion"
- Scroll of Fireball -> item_type: "consumable", item_subtype: "scroll"
"""
    
    if character_role == 'player':
        schema_info += """
Equipment Array Example (a NEW item: quantity = how many were acquired):
[{"item_name": "Sword", "item_type": "weapon", "description": "Sharp blade", "quantity": 1}]

Equipment Stock Change Example (an item ALREADY on the sheet: signed change, never the new count):
[{"item_name": "Travel Ration", "quantityDelta": 3}]   or   [{"item_name": "Torch", "quantityDelta": -1}]

Currency Delta Example (signed change per coin, never totals):
{"currencyDelta": {"gold": -50, "silver": 10}}

Pool Delta Examples (signed change, never a resulting count):
{"hpDelta": -7}
{"spellSlotDelta": {"level2": -1}}
{"featureUseDelta": {"Channel Divinity (2/rest)": -1}}
{"tempHpGrant": 10}

Ammunition Stock Change Example (a row ALREADY on the sheet: signed change, never the new count):
[{"name": "Crossbow bolt", "quantityDelta": -3}]

Ammunition Example (a NEW row only: quantity = how many were acquired):
[{"name": "Arrows", "quantity": 20, "description": "Standard arrows"}]
"""
    else:
        schema_info += """
Equipment Array Example (a NEW item: quantity = how many were acquired):
[{"item_name": "Chain Mail", "item_type": "armor", "description": "Heavy armor", "quantity": 1}]

Equipment Stock Change Example (an item ALREADY on the sheet: signed change, never the new count):
[{"item_name": "Travel Ration", "quantityDelta": -1}]

AttacksAndSpellcasting vs Actions:
- Use attacksAndSpellcasting for standard attack format
- Actions array is for 5e standard format (optional)

Combat Damage Note:
When NPCs deal damage in combat, do NOT update their action arrays. Only update when the NPC gains new abilities or equipment.
"""
    
    return schema_info

def normalize_status_and_condition(data, character_role):
    """Normalize status and condition fields based on character role"""
    # This fix applies to all character types
    
    # Force 'status' to lowercase if it exists
    if 'status' in data and isinstance(data.get('status'), str):
        data['status'] = data['status'].lower()

    # Force 'condition' to lowercase if it exists
    if 'condition' in data and isinstance(data.get('condition'), str):
        data['condition'] = data['condition'].lower()
        
        # Also correct common synonyms to match the schema
        if data['condition'] == 'normal':
            data['condition'] = 'none'

    # Ensure all items in 'condition_affected' are lowercase
    if 'condition_affected' in data and isinstance(data.get('condition_affected'), list):
        data['condition_affected'] = [str(c).lower() for c in data['condition_affected']]

    return data

CHARACTER_NAMED_ARRAYS = {
    'ammunition': 'name',
    'attacksAndSpellcasting': 'name',
    'classFeatures': 'name',
    'equipment': 'item_name',
    'equipment_effects': 'name',
    'feats': 'name',
    'racialTraits': 'name',
}


def deep_merge_dict(base_dict, update_dict):
    """Recursively merge update_dict into base_dict, preserving nested structures"""
    result = copy.deepcopy(base_dict)
    
    # Define arrays that need special merge handling (identified by name fields)
    named_arrays = CHARACTER_NAMED_ARRAYS
    
    # Arrays that should be completely replaced, not merged
    complete_replacement_arrays = ['temporaryEffects']
    
    for key, value in update_dict.items():
        if key in complete_replacement_arrays:
            # Complete replacement for these arrays
            result[key] = copy.deepcopy(value)
        elif key == "equipment_effects" and value == []:
            # Delta-only responses omit unchanged fields. An explicitly
            # present empty effect list therefore means all equipment effects
            # were removed (for example, a destroyed shield), not "no-op".
            result[key] = []
        elif key in result and isinstance(result[key], dict) and isinstance(value, dict):
            # Recursively merge nested dictionaries
            result[key] = deep_merge_dict(result[key], value)
        elif key in named_arrays and isinstance(result.get(key), list) and isinstance(value, list):
            # Special handling for arrays with named items
            name_field = named_arrays[key]
            # print(f"[DEBUG deep_merge_dict] Processing named array: {key}")
            if key == 'equipment':
                result[key] = merge_equipment_arrays(result[key], value)
            elif key == 'ammunition':
                # print(f"[DEBUG deep_merge_dict] Calling merge_ammunition_arrays")
                result[key] = merge_ammunition_arrays(result[key], value)
                # print(f"[DEBUG deep_merge_dict] merge_ammunition_arrays returned successfully")
            else:
                # For other named arrays, use generic merge
                result[key] = merge_named_arrays(result[key], value, name_field)
        else:
            # Replace or add the value
            result[key] = copy.deepcopy(value)
            if key == 'equipment' and isinstance(value, list):
                for entry in result[key]:
                    _drop_module_id(entry)
    
    return result

# #1135: the stored row index a delta entry was bound to (_bind_equipment_rows).
# It rides on the entry and the merged row until the stock fold, then is dropped.
_BOUND_ROW = '_bound_row'


def _drop_module_id(entry, target=None):
    """P3a: a delta entry never carries a module item id into a sheet, and never
    changes the id of a ``target`` row that holds one; the drop is logged."""
    from core.nql.item_catalog import MODULE_ID_PREFIX

    if not isinstance(entry, dict) or 'catalog_id' not in entry:
        return entry
    held = isinstance(target, dict) and str(target.get('catalog_id') or '').startswith(MODULE_ID_PREFIX)
    if held or str(entry.get('catalog_id') or '').startswith(MODULE_ID_PREFIX):
        entry.pop('catalog_id')
        info(f"MODULE ITEMS: dropped a delta-written catalog_id on {entry.get('item_name')!r}; "
             "module item ids are the host's", category="character_updates")
    return entry


def merge_equipment_arrays(base_equipment, update_equipment):
    """Merge equipment arrays by item name, preserving existing items and removing zero-quantity items.
    An entry bound to a stored row (#1135) merges into that row, not the last of its name."""
    result = copy.deepcopy(base_equipment)
    
    # Create a mapping of item names to indices in the base equipment
    item_name_to_index = {}
    for i, item in enumerate(result):
        item_name = item.get('item_name', '')
        if item_name:
            item_name_to_index[item_name] = i
    
    # Process updates
    for update_item in update_equipment:
        update_item_name = update_item.get('item_name', '')
        if not update_item_name:
            continue
            
        bound = update_item.get(_BOUND_ROW)
        index = bound if type(bound) is int and 0 <= bound < len(result) else item_name_to_index.get(update_item_name)
        if index is not None:
            # Update existing item by merging dictionaries
            spent = result[index].get('quantity')
            result[index] = deep_merge_dict(result[index], _drop_module_id(copy.deepcopy(update_item), result[index]))
            if type(spent) is int and spent <= 0 and 'heal' not in update_item \
                    and type(result[index].get('quantity')) is int and result[index]['quantity'] > 0:
                # spent-item1 (heal-items2 rule): a restocked spent row keeps no
                # set dice; it is judged fresh.
                result[index].pop('heal', None)
        else:
            # Add new item if it doesn't exist
            result.append(_drop_module_id(copy.deepcopy(update_item)))
    
    # Remove items with zero or negative quantity or marked with _remove flag
    result = [item for item in result if item.get('quantity', 1) > 0 and not item.get('_remove', False)]
    
    return result

def merge_ammunition_arrays(base_ammunition, update_ammunition):
    """Merge ammunition arrays by name, adding quantities for existing items and ensuring schema compliance"""
    # DEBUG: Check what we're receiving
    # print(f"[DEBUG merge_ammunition_arrays] base_ammunition type: {type(base_ammunition)}, value: {base_ammunition}")
    # print(f"[DEBUG merge_ammunition_arrays] update_ammunition type: {type(update_ammunition)}, value: {update_ammunition}")
    
    # Create a lookup map from the base ammunition array
    ammo_lookup = {}
    for ammo in base_ammunition:
        # Use lowercase name as key for case-insensitive matching
        key = ammo.get('name', '').lower().strip()
        if key:
            ammo_lookup[key] = copy.deepcopy(ammo)
    
    # Process updates
    for update_ammo in update_ammunition:
        update_name = update_ammo.get('name', '').strip()
        update_name_lower = update_name.lower()
        update_quantity = update_ammo.get('quantity', 0)
        
        if not update_name:
            continue
        
        # Check if this ammunition already exists (case-insensitive)
        if update_name_lower in ammo_lookup:
            if update_ammo.get('_remove'):
                # AM-b: a model-authored quantity 0 removes the row entirely.
                del ammo_lookup[update_name_lower]
                continue
            # Add to existing ammunition quantity (supports negative for removals)
            ammo_lookup[update_name_lower]['quantity'] += update_quantity
            # If the update includes a description and the base doesn't have one, add it
            if 'description' in update_ammo and 'description' not in ammo_lookup[update_name_lower]:
                ammo_lookup[update_name_lower]['description'] = update_ammo['description']
        else:
            # New ammunition type - only add if positive quantity
            if update_quantity > 0:
                # Ensure schema compliance
                new_ammo = {
                    'name': update_name,  # Use original casing
                    'quantity': update_quantity,
                    'description': update_ammo.get('description', 'Standard ammunition.')
                }
                ammo_lookup[update_name_lower] = new_ammo
    
    # Convert back to array. AM-b: an empty quiver stays on the sheet at 0 (the
    # engine stock keeps its id and any recovery count); only a negative row,
    # which no engine answer produces, is dropped.
    result = []
    for ammo in ammo_lookup.values():
        if ammo.get('quantity', 0) >= 0:
            # Ensure description field exists for schema compliance
            if 'description' not in ammo:
                ammo['description'] = f"Standard {ammo.get('name', 'ammunition').lower()}."
            result.append(ammo)
    
    # Sort by name for consistent ordering
    result.sort(key=lambda x: x.get('name', '').lower())
    
    return result

def merge_named_arrays(base_array, update_array, name_field):
    """Generic merge for arrays of objects identified by a name field"""
    # Create lookup map from base array
    lookup = {}
    for item in base_array:
        key = item.get(name_field, '').lower().strip()
        if key:
            lookup[key] = copy.deepcopy(item)
    
    # Process updates
    for update_item in update_array:
        update_name = update_item.get(name_field, '').strip()
        update_name_lower = update_name.lower()
        
        if not update_name:
            continue
        
        if update_name_lower in lookup:
            # Update existing item - merge all fields
            for field, value in update_item.items():
                lookup[update_name_lower][field] = value
        else:
            # Add new item
            lookup[update_name_lower] = copy.deepcopy(update_item)
    
    # Convert back to array and sort by name
    result = list(lookup.values())
    result.sort(key=lambda x: x.get(name_field, '').lower())
    
    return result

def fix_item_types(updates):
    """Fix common item_type mistakes before validation"""
    # Map of common wrong values to correct values
    item_type_fixes = {
        # Existing fixes
        "wondrous item": "miscellaneous",
        "wondrous": "miscellaneous",
        "magic item": "miscellaneous",
        "magical item": "miscellaneous",
        "magical": "miscellaneous",
        "equipment": "equipment",  # Allow equipment instead of forcing to miscellaneous
        "potion": "consumable",
        "scroll": "consumable",
        # New fixes for common issues
        "arrows": "ammunition",
        "ammunition": "ammunition",
        "ammo": "ammunition",
        "ration": "consumable",
        "food": "consumable",
        "torch": "equipment",
        "tool": "equipment",
        "rope": "equipment",
        "container": "equipment",
        # Keep existing
        "cloak": "armor",
        "ring": "miscellaneous",
        "amulet": "miscellaneous",
        "wand": "miscellaneous",
        "rod": "miscellaneous",
        "staff": "weapon"
    }
    
    # Fix equipment array if present
    if 'equipment' in updates and isinstance(updates['equipment'], list):
        for item in updates['equipment']:
            if 'item_type' in item and isinstance(item['item_type'], str):
                item_type_lower = item['item_type'].lower()
                if item_type_lower in item_type_fixes:
                    old_type = item['item_type']
                    item['item_type'] = item_type_fixes[item_type_lower]
                    debug(f"VALIDATION: Auto-corrected item_type: '{old_type}' -> '{item['item_type']}' for {item.get('item_name', 'unknown item')}", category="character_validation")
    
    return updates

def fix_injury_types(updates):
    """Fix common injury type mistakes before validation"""
    # Map of common wrong values to correct values
    valid_injury_types = ["wound", "poison", "disease", "curse", "other"]
    
    if 'injuries' in updates and isinstance(updates['injuries'], list):
        for injury in updates['injuries']:
            if isinstance(injury, dict) and 'type' in injury:
                injury_type = injury['type'].lower()
                
                # Map common invalid types to valid ones
                injury_type_fixes = {
                    "scar": "other",
                    "scars": "other",
                    "burn": "wound",
                    "burns": "wound",
                    "cut": "wound",
                    "cuts": "wound",
                    "bruise": "wound",
                    "bruises": "wound",
                    "fracture": "wound",
                    "break": "wound",
                    "broken": "wound",
                    "infection": "disease",
                    "infected": "disease",
                    "poisoned": "poison",
                    "cursed": "curse",
                    "hex": "curse",
                    "hexed": "curse",
                    "other": "other"
                }
                
                # Fix the injury type if it's invalid
                if injury_type not in valid_injury_types:
                    fixed_type = injury_type_fixes.get(injury_type, "other")
                    warning(f"VALIDATION: Fixed invalid injury type '{injury['type']}' to '{fixed_type}'", category="character_validation")
                    injury['type'] = fixed_type
                else:
                    # Ensure the type is in lowercase even if it's valid
                    injury['type'] = injury_type
    
    return updates

def validate_critical_fields_preserved(original_data, updated_data, character_name):
    """Validate that critical nested fields are not accidentally deleted"""
    critical_paths = [
        ('spellcasting', 'ability'),
        ('spellcasting', 'spellSaveDC'),
        ('spellcasting', 'spellAttackBonus'),
        ('spellcasting', 'spells'),
    ]
    
    # Also check for equipment array preservation
    critical_arrays = ['equipment', 'ammunition']
    
    warnings = []
    
    for path in critical_paths:
        # Check if the field existed in original but is missing in updated
        original_value = original_data
        updated_value = updated_data
        path_exists_in_original = True
        path_exists_in_updated = True
        
        try:
            for key in path:
                original_value = original_value[key]
        except (KeyError, TypeError):
            path_exists_in_original = False
        
        try:
            for key in path:
                updated_value = updated_value[key]
        except (KeyError, TypeError):
            path_exists_in_updated = False
        
        if path_exists_in_original and not path_exists_in_updated:
            field_path = '.'.join(path)
            warnings.append(f"Critical field '{field_path}' was deleted from {character_name}")
    
    # Check for massive array reductions (potential data loss)
    for array_name in critical_arrays:
        if array_name in original_data and array_name in updated_data:
            original_array = original_data[array_name]
            updated_array = updated_data[array_name]
            
            if isinstance(original_array, list) and isinstance(updated_array, list):
                original_count = len(original_array)
                updated_count = len(updated_array)
                
                # Warn if we lost more than 80% of items (likely indicates replacement instead of merge)
                if original_count > 5 and updated_count < (original_count * 0.2):
                    warnings.append(f"Critical array reduction: {array_name} went from {original_count} to {updated_count} items in {character_name}")
    
    return warnings

def validate_character_data(data, schema, character_name):
    """Validate character data against schema"""
    try:
        validate(instance=data, schema=schema)
        return True, None
    except ValidationError as e:
        message = e.message
        if without_stat_block_grant_proof(e.instance) != e.instance:
            # The original validation still decides whether the sheet is valid.
            # Rebuild the diagnostic from public data before logging or retry.
            message = e.validator
            try:
                validate(instance=without_stat_block_grant_proof(data), schema=schema)
            except ValidationError as public_error:
                e = public_error
                message = e.message
        error_msg = f"Validation error for {character_name}: {message}"
        if e.path:
            error_msg += f" at path: {'.'.join(map(str, e.path))}"
        return False, error_msg

def purge_invalid_fields(data, schema, character_name=""):
    """
    Remove fields from character data that are not in the schema.
    This prevents validation failures from AI-added invalid fields.
    
    Args:
        data (dict): Character data to clean
        schema (dict): Schema to validate against
        character_name (str): Character name for logging
    
    Returns:
        tuple: (cleaned_data, removed_fields_list)
    """
    if not isinstance(data, dict) or not isinstance(schema, dict):
        return data, []
    
    schema_properties = schema.get('properties', {})
    removed_fields = []
    cleaned_data = {}
    
    for field, value in data.items():
        if field in schema_properties:
            # Field exists in schema - keep it (but recursively clean if it's an object)
            field_schema = schema_properties[field]
            if isinstance(value, dict) and field_schema.get('type') == 'object':
                # Recursively clean nested objects
                if 'properties' in field_schema:
                    cleaned_value, nested_removed = purge_invalid_fields(value, field_schema, f"{character_name}.{field}")
                    cleaned_data[field] = cleaned_value
                    if nested_removed:
                        removed_fields.extend([f"{field}.{nf}" for nf in nested_removed])
                else:
                    cleaned_data[field] = value
            else:
                cleaned_data[field] = value
        else:
            # Field not in schema - remove it
            removed_fields.append(field)
            warning(f"VALIDATION: PURGED invalid field '{field}' from {character_name}", category="character_validation")
    
    return cleaned_data, removed_fields

def _record_character_backup_failure(sheet, path_class, failure_kind):
    try:
        from core.npc.relationship_store import record_store_health
        from core.nql.genesis import character_id

        record_store_health("character_backup_failed", warning_fields={
            "character_id": character_id(sheet),
            "path_class": path_class,
            "failure_kind": failure_kind,
        })
    except Exception:
        # Diagnostics must allow the update to proceed even if their sink fails.
        pass


def create_character_backup(character_path, backup_reason="update", *, diagnostic_sheet=None):
    """
    Create a timestamped backup of a character file before making changes
    
    Args:
        character_path (str): Path to the character file
        backup_reason (str): Reason for backup (for naming)
        diagnostic_sheet (dict, optional): Sheet whose engine ID to record on failure
    
    Returns:
        str: Path to the backup file, or None if backup failed
    """
    if not os.path.exists(character_path):
        error(f"FAILURE: Cannot backup: Character file does not exist: {character_path}", category="file_operations")
        if diagnostic_sheet is not None:
            _record_character_backup_failure(diagnostic_sheet, "character_sheet", "source_unavailable")
        return None
    
    path_class = "dated_backup"
    try:
        # Generate timestamp for unique backup naming
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Create backup filename
        base_name = os.path.basename(character_path)
        name_without_ext = os.path.splitext(base_name)[0]
        backup_filename = f"{name_without_ext}.backup_{backup_reason}_{timestamp}.json"
        backup_path = os.path.join(os.path.dirname(character_path), backup_filename)
        
        # Copy the file
        shutil.copy2(character_path, backup_path)
        debug(f"FILE_OP: Created backup: {backup_filename}", category="file_operations")
        
        # Also create a "latest" backup that's easier to find
        path_class = "latest_backup"
        latest_backup_path = character_path + ".backup_latest"
        shutil.copy2(character_path, latest_backup_path)
        
        return backup_path
        
    except Exception as e:
        error(f"FAILURE: Failed to create backup", exception=e, category="file_operations")
        if diagnostic_sheet is not None:
            if isinstance(e, (
                IsADirectoryError, NotADirectoryError, shutil.SameFileError, shutil.SpecialFileError,
            )) or (isinstance(e, OSError) and e.errno == errno.ELOOP):
                failure_kind = "unsafe_path"
            elif isinstance(e, FileNotFoundError):
                failure_kind = "missing_path"
            elif isinstance(e, OSError):
                failure_kind = "io_error"
            else:
                failure_kind = "unexpected_error"
            _record_character_backup_failure(diagnostic_sheet, path_class, failure_kind)
        return None


# The file name create_character_backup builds beside a sheet:
# <stem>.backup_<reason>_<YYYYmmdd_HHMMSS>.json, for any reason a caller passes.
# A sheet's own stem never holds a "." (normalize_character_name), so no
# character's sheet matches.
_CHARACTER_BACKUP_FILE = re.compile(r".+\.backup_.+_\d{8}_\d{6}\.json")


def is_character_backup_file(filename):
    """A timestamped copy create_character_backup wrote, never a sheet (#1263)."""
    return _CHARACTER_BACKUP_FILE.fullmatch(str(filename or "")) is not None


def cleanup_old_backups(character_path, max_backups=5):
    """
    Clean up old backup files, keeping only the most recent ones
    
    Args:
        character_path (str): Path to the character file
        max_backups (int): Maximum number of backup files to keep
    """
    try:
        directory = os.path.dirname(character_path)
        base_name = os.path.basename(character_path)
        name_without_ext = os.path.splitext(base_name)[0]
        
        # Find all backup files for this character
        backup_files = []
        for file in os.listdir(directory):
            if file.startswith(f"{name_without_ext}.backup_") and file.endswith(".json"):
                # Skip the "latest" backup file
                if not file.endswith(".backup_latest"):
                    backup_path = os.path.join(directory, file)
                    # Get file modification time for sorting
                    mtime = os.path.getmtime(backup_path)
                    backup_files.append((mtime, backup_path))
        
        # Sort by modification time (newest first)
        backup_files.sort(reverse=True)
        
        # Remove old backups if we have too many
        if len(backup_files) > max_backups:
            files_to_remove = backup_files[max_backups:]
            for _, file_path in files_to_remove:
                try:
                    os.remove(file_path)
                    debug(f"FILE_OP: Removed old backup: {os.path.basename(file_path)}", category="file_operations")
                except Exception as e:
                    warning(f"FILE_OP: Could not remove old backup {file_path}", category="file_operations")
                    
    except Exception as e:
        warning(f"FILE_OP: Backup cleanup failed", category="file_operations")

def restore_character_from_backup(character_name, backup_type="latest", character_role=None):
    """
    Restore a character from a backup file
    
    Args:
        character_name (str): Name of the character to restore
        backup_type (str): Type of backup to restore ("latest", or specific timestamp)
        character_role (str, optional): Character role, auto-detected if None
    
    Returns:
        bool: True if successful, False otherwise
    """
    info(f"STATE_CHANGE: Restoring character: {character_name}", category="character_updates")
    
    # Auto-detect character role if not provided
    if character_role is None:
        character_role = detect_character_role(character_name)
        debug(f"STATE_CHANGE: Detected character role: {character_role}", category="character_updates")
    
    character_path = get_character_path(character_name, character_role)
    
    if backup_type == "latest":
        backup_path = character_path + ".backup_latest"
    else:
        # Look for specific backup file
        directory = os.path.dirname(character_path)
        base_name = os.path.basename(character_path)
        name_without_ext = os.path.splitext(base_name)[0]
        backup_path = os.path.join(directory, f"{name_without_ext}.backup_{backup_type}.json")
    
    if not os.path.exists(backup_path):
        error(f"FAILURE: Backup file not found: {backup_path}", category="file_operations")
        return False
    
    try:
        # Create a backup of current state before restoration
        restoration_backup = create_character_backup(character_path, "pre_restoration")
        
        # Copy backup to main file
        shutil.copy2(backup_path, character_path)
        info(f"SUCCESS: Successfully restored {character_name} from backup", category="character_updates")
        
        if restoration_backup:
            info(f"FILE_OP: Previous state backed up as: {os.path.basename(restoration_backup)}", category="file_operations")
        
        return True
        
    except Exception as e:
        error(f"FAILURE: Error restoring from backup", exception=e, category="character_updates")
        return False

def repair_character_data(character_data):
    """
    Repair common schema issues in character data before processing
    
    Args:
        character_data (dict): Character data to repair
    
    Returns:
        dict: Repaired character data
    """
    # Ensure the required top-level ammunition contract exists before validation.
    if 'ammunition' not in character_data or character_data['ammunition'] is None:
        character_data['ammunition'] = []
        debug("REPAIR: Added missing top-level ammunition list", category="character_updates")
    elif not isinstance(character_data['ammunition'], list):
        character_data['ammunition'] = []
        debug("REPAIR: Coerced invalid top-level ammunition field to list", category="character_updates")

    # Ensure ammunition has descriptions
    if 'ammunition' in character_data and isinstance(character_data['ammunition'], list):
        for ammo in character_data['ammunition']:
            if 'description' not in ammo or not ammo['description']:
                # Add a default description based on the ammunition name
                ammo_name = ammo.get('name', 'ammunition').lower()
                if 'arrow' in ammo_name:
                    ammo['description'] = "Standard arrows for use with a longbow or shortbow"
                elif 'bolt' in ammo_name:
                    ammo['description'] = "Standard crossbow bolts for use with crossbows"
                elif 'bullet' in ammo_name:
                    ammo['description'] = "Standard sling bullets for use with a sling"
                else:
                    ammo['description'] = f"Standard {ammo_name}"
                debug(f"REPAIR: Added missing description to ammunition: {ammo['name']}", category="character_updates")
    
    # Ensure equipment has required fields
    if 'equipment' in character_data and isinstance(character_data['equipment'], list):
        for item in character_data['equipment']:
            # Ensure all equipment has a description
            if 'description' not in item or not item['description']:
                item['description'] = f"A {item.get('item_name', 'item')}"
                debug(f"REPAIR: Added missing description to equipment: {item.get('item_name', 'unknown')}", category="character_updates")
            
            # Ensure quantity exists
            if 'quantity' not in item:
                item['quantity'] = 1
                debug(f"REPAIR: Added missing quantity to equipment: {item.get('item_name', 'unknown')}", category="character_updates")
    
    # Ensure injuries have valid types
    if 'injuries' in character_data and isinstance(character_data['injuries'], list):
        valid_injury_types = ["wound", "poison", "disease", "curse", "other"]
        for injury in character_data['injuries']:
            if isinstance(injury, dict) and 'type' in injury:
                if injury['type'] not in valid_injury_types:
                    old_type = injury['type']
                    # Map common invalid types
                    injury_type_map = {
                        "scar": "other",
                        "scars": "other",
                        "burn": "wound",
                        "burns": "wound"
                    }
                    injury['type'] = injury_type_map.get(old_type.lower(), "other")
                    debug(f"REPAIR: Fixed invalid injury type '{old_type}' to '{injury['type']}'", category="character_updates")
    
    return character_data


# Engine-owned pools a model reports as signed changes (core/nql/currency and
# core/nql/resources). The value is the sheet field the engine writes for it.
ENGINE_DELTA_FIELDS = {
    'currencyDelta': 'currency',
    'hpDelta': 'hitPoints',
    'spellSlotDelta': 'spellcasting',
    'featureUseDelta': 'classFeatures',
    'tempHpGrant': 'temporaryHitPoints',
}
ENGINE_DELTA_KEYS = tuple(ENGINE_DELTA_FIELDS)


def _engine_owned_total(character_data, updates):
    """The reason a model-authored delta states a pool total instead of a change, or None.

    Hit points, spell slot counts and feature use counts are engine resources:
    the model reports the change and the engine produces the value. A stated
    total is refused so the next attempt states the change. Only counts are
    refused; maximums, new pools and usage:null corrections pass unchanged.
    """
    if 'hitPoints' in updates:
        return "hitPoints totals are not accepted; report the change as hpDelta (signed whole number)"
    if 'temporaryHitPoints' in updates:
        return ("temporaryHitPoints totals are not accepted; report a grant as tempHpGrant (positive whole "
                "number); damage drains them automatically")
    slots = updates.get('spellcasting', {}).get('spellSlots') if isinstance(updates.get('spellcasting'), dict) else None
    if isinstance(slots, dict):
        for key, pool in slots.items():
            if isinstance(pool, dict) and 'current' in pool:
                return ("spell slot totals are not accepted; report the change as spellSlotDelta "
                        "{levelN: signed whole number}")
    # Class features and feats (#891, #937) hold use pools alike.
    for key in ('classFeatures', 'feats'):
        stored = {f.get('name'): f.get('usage') for f in character_data.get(key) or [] if isinstance(f, dict)}
        for feature in updates.get(key) or [] if isinstance(updates.get(key), list) else []:
            if not isinstance(feature, dict) or not isinstance(feature.get('usage'), dict):
                continue
            before = stored.get(feature.get('name'))
            if isinstance(before, dict) and 'current' in feature['usage'] and \
                    feature['usage'].get('current') != before.get('current'):
                return ("feature use totals are not accepted; report the change as featureUseDelta "
                        "{\"<exact feature name>\": signed whole number}")
    return None


def _stored_item_name(character_data, name):
    """The stored equipment name for a delta entry: exact, then unique case-insensitive."""
    names = [e.get('item_name') for e in character_data.get('equipment') or []
             if isinstance(e, dict) and e.get('item_name')]
    if name in names:
        return name, None
    folded = [n for n in names if str(n).strip().lower() == str(name).strip().lower()]
    if folded and all(n == folded[0] for n in folded):
        return folded[0], None
    if folded:
        return None, f"{name!r} matches several equipment entries; name it exactly as on the sheet"
    return None, None


def _rows_by_nql_id(character_data):
    """Stored equipment row index by the row's engine id (#1135)."""
    return {e['nql_id']: i for i, e in enumerate(character_data.get('equipment') or [])
            if isinstance(e, dict) and isinstance(e.get('nql_id'), str)}


def _several_rows_reason(name, rows):
    return (f"{len(rows)} equipment rows are named {name!r}; add that row's nql_id exactly as on the sheet "
            "(or equipped true for the worn one, false for the carried one) to say which")


def _bind_equipment_rows(character_data, updates):
    """Bind equipment delta entries to stored rows by typed fields (#1135).

    Returns ({entry position: stored row index}, refusal or None). An entry
    with an ``nql_id`` binds to the row holding that id under its name, and
    only that row; an id the sheet does not hold there is refused, never
    minted. An entry without one whose ``item_name`` several rows share binds
    to the sole held row first, else by ``equipped``: a flag change to a row whose flag differs (the largest
    stack first), a ``quantityDelta`` to a row with that flag. On a shared
    name ``equipped`` beside ``quantityDelta`` only selects the row. A
    shared-name entry nothing selects is refused so the next attempt names
    the row; ``quantity`` 0 removes every row of the name.
    """
    bound = {}
    entries = updates.get('equipment')
    if not isinstance(entries, list):
        return bound, None
    from core.nql.item_use import held

    stored = [e if isinstance(e, dict) else {} for e in character_data.get('equipment') or []]
    by_id = _rows_by_nql_id(character_data)
    removals = []
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict) or not entry.get('item_name'):
            continue
        name = _stored_item_name(character_data, entry['item_name'])[0] or entry['item_name']
        rows = [i for i, e in enumerate(stored) if e.get('item_name') == name]
        if 'nql_id' in entry:
            index = by_id.get(entry['nql_id'])
            if index is None or index not in rows:
                return bound, (f"nql_id {entry['nql_id']!r} is not on the sheet as {name!r}; copy the row's "
                               "nql_id exactly as on the sheet, or leave nql_id out for a new item")
            bound[position] = index
            if len(rows) > 1 and 'quantityDelta' in entry:
                entry.pop('equipped', None)
            continue
        if len(rows) < 2:
            continue
        available = [i for i in rows if held(stored[i])]
        if len(available) == 1:
            bound[position] = available[0]
            if 'quantityDelta' in entry:
                entry.pop('equipped', None)
            continue
        rows = available or rows
        if entry.get('quantity') == 0 and type(entry.get('quantity')) is int:
            bound[position] = rows[0]
            removals.extend((name, index) for index in rows[1:])
            continue
        flag = entry.get('equipped')
        if 'quantityDelta' in entry:
            if type(flag) is not bool:
                return bound, _several_rows_reason(name, rows)
            picked = [i for i in rows if (stored[i].get('equipped') is True) == flag]
            entry.pop('equipped')
        elif type(flag) is bool:
            picked = [i for i in rows if (stored[i].get('equipped') is True) != flag] or \
                [i for i in rows if (stored[i].get('equipped') is True) == flag]
        else:
            return bound, _several_rows_reason(name, rows)
        if not picked:
            return bound, (f"no {name!r} row is {'worn' if flag else 'carried'}; add that row's nql_id exactly "
                           "as on the sheet to say which")
        stock = {i: stored[i].get('quantity', 1) if type(stored[i].get('quantity')) is int else 1 for i in picked}
        bound[position] = max(picked, key=lambda i: (stock[i], -i)) if flag is True else picked[0]
    for name, index in removals:
        bound[len(entries)] = index
        entries.append({'item_name': name, 'quantity': 0})
    return bound, None


def _words(text):
    return "".join(c if c.isalnum() else " " for c in str(text).casefold()).split()


def _plain_name(text):
    """A name without capitals, marks and the s of a plural (berries, berry)."""
    return ' '.join(re.sub('i$', 'y', w.rstrip('es')) or w for w in _words(text))


def _counted_words(text):
    """The words of a text, each also as what it may be the plural of (axes: axe; berries: berry);
    not of, the, and, nor a number."""
    found = set()
    for word in _words(text):
        if not word.isdigit() and word not in ('of', 'the', 'and', 's'):
            found.add(word)
            found.update(word[:-len(end)] + one for end, one in (('s', ''), ('es', ''), ('ies', 'y'))
                         if word.endswith(end) and word != end)
    return found


def _name_words(name):
    """The words by which a change can name an item. An owner's name counts only
    when there is no other word ("Sila's Key" is a key)."""
    name = str(name or '').casefold()
    return _counted_words(re.sub(r"\w+['\u2019]s\b", ' ', name)) or _counted_words(name)


def _row_names(row):
    """A row's name to look up, whole and without an end in brackets ("Rations (1 day)" is also "Rations")."""
    name = str(row.get('item_name') or '').strip()
    short = name[:name.rindex('(')].strip() if name.endswith(')') and '(' in name else ''
    return {_plain_name(part) for part in (name, short) if part}


def _drop_removals_not_asked(character_data, updates, changes, last_try):
    """Take out of a delta what would remove an item the change did not ask for.

    An entry that lowers a stack finds its row by its id, else by its name. No
    such row: it stays in, is refused and asked for again; on the last try it
    goes, so that the rest is written. A row the change names by no word and not
    by its id goes on any try: it was picked in place of another. The end of a
    word is enough (sword for Longsword). Two or more such rows are no wrong
    pick but a change about everything ("all weapons and gear"), and stay in.
    Returns the names taken out."""
    entries = updates.get('equipment')
    if not isinstance(entries, list):
        return []
    rows = [row for row in character_data.get('equipment') or [] if isinstance(row, dict)]
    ids = {row['nql_id']: row for row in rows if isinstance(row.get('nql_id'), str)}
    said = _counted_words(changes)

    def asked(row):
        words = _name_words(row.get('item_name'))
        return not words or not words.isdisjoint(said) or any(
            len(end) > 2 and word.endswith(end) for end in said for word in words) or (
            bool(row.get('nql_id')) and str(row['nql_id']) in str(changes))

    unknown, unasked = [], []
    for entry in entries:
        if isinstance(entry, dict) and entry.get('item_name') and (
                entry.get('_remove') or any(type(entry.get(key)) is int and entry[key] < least
                                            for key, least in (('quantityDelta', 0), ('quantity', 1)))):
            held = ids.get(entry['nql_id']) if isinstance(entry.get('nql_id'), str) else None
            name, ambiguous = (held.get('item_name'), None) if held \
                else _stored_item_name(character_data, entry['item_name'])
            if name is None and not ambiguous:
                like = {row['item_name'] for row in rows if _plain_name(entry['item_name']) in _row_names(row)}
                name, ambiguous = like.pop() if len(like) == 1 else None, len(like) > 1
            if name is not None:
                entry['item_name'] = name
                if not any(asked(row) for row in rows if row.get('item_name') == name):
                    unasked.append(entry)
            elif not ambiguous and last_try:
                unknown.append(entry)
            elif not ambiguous and 'quantityDelta' not in entry:
                entry.pop('quantity', None)        # "0 left" of an unknown item: refused like a loss
                entry['quantityDelta'] = -1
    if len({entry['item_name'] for entry in unasked}) > 1:
        unasked = []
    out = [entry for entry in entries if any(entry is one for one in unknown + unasked)]
    if out:
        updates['equipment'] = [entry for entry in entries if not any(entry is one for one in out)]
    return [str(entry['item_name']) for entry in out]


def _bound_stock_rows(sheet, pending, bound):
    """The merged row each pending stock change applies to, with its delta
    (#1135): the row a bound entry merged into, else the first of its name."""
    rows = sheet.get('equipment') or []
    marked = {e[_BOUND_ROW]: e for e in rows if isinstance(e, dict) and type(e.get(_BOUND_ROW)) is int}
    out = []
    for key, delta in pending.items():
        name, index = key if isinstance(key, tuple) else (key, None)
        row = marked.get(index) if index in bound.values() else None
        if row is None:
            row = next((e for e in rows if isinstance(e, dict) and e.get('item_name') == name), None)
        if row is not None:
            out.append((row, delta))
    return out


def _split_equipment_quantity_deltas(character_data, updates, model_authored, bound=None):
    """Pull ``quantityDelta`` out of equipment entries before the merge.

    Stock is engine-owned (core/nql/equipment): the model reports how many
    of an item were gained or lost, never the resulting stack. Returns
    (pending {stored name, or (stored name, row index) for an entry bound to
    a row (#1135): signed delta}, error or None). An entry for an item
    not yet on the sheet with a positive delta becomes a new item of that many.
    A model-authored ``quantity`` on an existing item other than 0 (remove all)
    is refused so the next attempt states the change.
    """
    pending = {}
    bound = bound or {}
    entries = updates.get('equipment')
    if not isinstance(entries, list):
        return pending, None
    rows = character_data.get('equipment') or []
    stock = {e.get('item_name'): e.get('quantity', 1) for e in rows
             if isinstance(e, dict) and e.get('item_name')}
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict) or not entry.get('item_name'):
            continue
        stored, ambiguous = _stored_item_name(character_data, entry['item_name'])
        if ambiguous:
            return pending, ambiguous
        if 'quantityDelta' in entry:
            delta = entry.pop('quantityDelta')
            if type(delta) is bool or type(delta) is not int:
                return pending, f"quantityDelta for {entry['item_name']!r} must be a signed whole number"
            if 'quantity' in entry:
                return pending, (f"{entry['item_name']!r} has both quantity and quantityDelta; for an item "
                                 "already on the sheet send only quantityDelta")
            if stored is None:
                if delta <= 0:
                    return pending, (f"{entry['item_name']!r} is not on the sheet, so it cannot lose stock; "
                                     "use the exact item_name from the sheet")
                entry['quantity'] = delta          # a new item: the number acquired
                continue
            entry['item_name'] = stored
            held = rows[bound[position]].get('quantity', 1) if position in bound else stock.get(stored)
            if type(held) is int and held <= 0 and delta > 0:
                # spent-item1: a row spent to 0 is restocked with the number
                # acquired, as a new item would be (the merge would otherwise
                # clear the empty row before the change reached it, #1197).
                entry['quantity'] = delta
                continue
            key = (stored, bound[position]) if position in bound else stored
            if delta:
                pending[key] = pending.get(key, 0) + delta
        elif stored is not None and 'quantity' in entry:
            held = rows[bound[position]].get('quantity', 1) if position in bound else stock.get(stored)
            if entry['quantity'] == 0:
                entry['item_name'] = stored        # remove all: unambiguous
            elif entry['quantity'] == held:
                entry.pop('quantity')              # unchanged count restated: no stock change
                entry['item_name'] = stored
            elif type(held) is int and held <= 0 and type(entry['quantity']) is int and entry['quantity'] > 0:
                # spent-item1: the storyteller no longer sees a row spent to 0,
                # so a stated count for it is the number acquired.
                entry['item_name'] = stored
            elif model_authored:
                return pending, (f"equipment quantity totals are not accepted for items already on the sheet "
                                 f"({entry['item_name']!r}); report the change as quantityDelta (signed whole "
                                 "number), or quantity 0 to remove it entirely")
    return pending, None


def _stored_ammunition_name(character_data, name):
    """The stored ammunition row name for a delta entry: exact, then unique
    case-insensitive, then the one row holding the same catalog ammunition
    (Arrows for a row named Arrow, #358). The stored row keeps its name."""
    names = [r.get('name') for r in character_data.get('ammunition') or []
             if isinstance(r, dict) and r.get('name')]
    if name in names:
        return name, None
    folded = [n for n in names if str(n).strip().lower() == str(name).strip().lower()]
    if len(folded) == 1:
        return folded[0], None
    if folded:
        return None, f"{name!r} matches several ammunition rows; name it exactly as on the sheet"
    from core.nql import item_catalog
    wanted = item_catalog.ammunition_entry({"name": name})
    if wanted is not None:
        same = [r.get('name') for r in character_data.get('ammunition') or []
                if isinstance(r, dict) and r.get('name')
                and (item_catalog.ammunition_entry(r) or {}).get('id') == wanted.get('id')]
        if len(same) == 1:
            return same[0], None
        if same:
            return None, f"{name!r} matches several ammunition rows {same}; name it exactly as on the sheet"
    return None, None


def _split_ammunition_quantity_deltas(character_data, updates, model_authored):
    """Pull ``quantityDelta`` out of ammunition rows before the merge (AM-b).

    Ammunition stock is engine-owned (core/nql/ammunition): the model reports
    how many were fired, bought, found or sold, never the resulting count.
    Returns (pending {stored name: signed delta}, error or None). A row not yet
    on the sheet with a positive delta becomes a new row of that many. A
    model-authored ``quantity`` on an existing row other than 0 (remove the
    row) is refused so the next attempt states the change. Non-model input
    (level-up, repair tools) keeps the legacy additive merge untouched.
    """
    pending = {}
    rows = updates.get('ammunition')
    if not isinstance(rows, list):
        return pending, None
    for entry in rows:
        if not isinstance(entry, dict) or not entry.get('name'):
            continue
        stored, ambiguous = _stored_ammunition_name(character_data, entry['name'])
        if ambiguous:
            return pending, ambiguous
        if 'quantityDelta' in entry:
            delta = entry.pop('quantityDelta')
            if type(delta) is bool or type(delta) is not int:
                return pending, f"quantityDelta for ammunition {entry['name']!r} must be a signed whole number"
            if 'quantity' in entry:
                return pending, (f"ammunition {entry['name']!r} has both quantity and quantityDelta; for a row "
                                 "already on the sheet send only quantityDelta")
            if stored is None:
                if delta <= 0:
                    names = [r.get('name') for r in character_data.get('ammunition') or []
                             if isinstance(r, dict) and r.get('name')]
                    return pending, (f"ammunition {entry['name']!r} is not on the sheet, so it cannot be spent; "
                                     f"the sheet's rows are {names}; use the exact name")
                entry['quantity'] = delta          # a new row: the number acquired
                continue
            entry['name'] = stored
            if delta:
                pending[stored] = pending.get(stored, 0) + delta
        elif stored is not None and 'quantity' in entry and model_authored:
            if entry['quantity'] == 0:
                entry['name'] = stored
                entry['_remove'] = True            # remove the row entirely: unambiguous
            else:
                return pending, (f"ammunition quantity totals are not accepted for rows already on the sheet "
                                 f"({entry['name']!r}); report the change as quantityDelta (signed whole "
                                 "number), or quantity 0 to remove the row entirely")
        elif stored is None and model_authored and type(entry.get('quantity')) is int \
                and entry['quantity'] <= 0:
            # #358: a removal under a name the sheet does not list changed nothing
            # and was reported as done; it is refused so the change is said again.
            names = [r.get('name') for r in character_data.get('ammunition') or []
                     if isinstance(r, dict) and r.get('name')]
            return pending, (f"ammunition {entry['name']!r} is not on the sheet, so it cannot be spent or "
                             f"removed; the sheet's rows are {names}; use the exact name with quantityDelta")
    return pending, None


def _engine_ammunition_stock(character_data, pending, character_name):
    """AM-b: each pending ammunition change through the engine on the before sheet.

    Returns ({stored name: engine quantity}, typed refusal or None). A short
    stock (E_QUANTITY) is the refusal; an unavailable engine keeps today's
    addition with a warning so play never stops.
    """
    from core.managers.refusal_lines import NOT_ENOUGH
    from core.nql import ammunition as nql_ammunition

    stock = {}
    for name, delta in pending.items():
        row = nql_ammunition.row_of(character_data, name)
        before = row.get('quantity', 0) if isinstance(row, dict) and type(row.get('quantity')) is int else 0
        if delta < 0:
            outcome = nql_ammunition.spend(character_data, name, -delta, recoverable=False)
        else:
            outcome = nql_ammunition.add(character_data, name, delta)
        if outcome.ok:
            stock[name] = int(outcome.quantity or 0)
            info(f"AM: {character_name} {name} {delta:+d} -> {stock[name]} [engine]", category="character_updates")
            continue
        if (outcome.fault or {}).get('code') == 'E_QUANTITY':
            return stock, {'reason': outcome.reason, 'code': NOT_ENOUGH, 'itemName': name, 'held': before}
        stock[name] = max(0, before + delta)
        warning(f"AM: {character_name} {name} {delta:+d} -> {stock[name]} by arithmetic; engine unavailable ({outcome.reason})",
                category="character_updates")
    return stock, None


def _copy_engine_pools(engine_sheet, target):
    """Write the engine's pool values (hit points, slot and use counts) onto the merged sheet."""
    if 'hitPoints' in engine_sheet:
        target['hitPoints'] = engine_sheet['hitPoints']
    if 'temporaryHitPoints' in engine_sheet:
        target['temporaryHitPoints'] = engine_sheet['temporaryHitPoints']
    engine_slots = (engine_sheet.get('spellcasting') or {}).get('spellSlots') \
        if isinstance(engine_sheet.get('spellcasting'), dict) else None
    target_slots = (target.get('spellcasting') or {}).get('spellSlots') \
        if isinstance(target.get('spellcasting'), dict) else None
    if isinstance(engine_slots, dict) and isinstance(target_slots, dict):
        for key, pool in engine_slots.items():
            if isinstance(pool, dict) and isinstance(target_slots.get(key), dict):
                target_slots[key]['current'] = pool['current']
    # Class features and feats (#891): a feat spend is kept too (#937).
    for key in ('classFeatures', 'feats'):
        engine_uses = {f['name']: f['usage']['current'] for f in engine_sheet.get(key) or []
                       if isinstance(f, dict) and isinstance(f.get('usage'), dict) and f.get('name')}
        for feature in target.get(key) or []:
            if isinstance(feature, dict) and isinstance(feature.get('usage'), dict) and feature.get('name') in engine_uses:
                feature['usage']['current'] = engine_uses[feature['name']]


# #1469: what T079 may change on an existing sheet outside the party.
_NON_PARTY_KEYS = frozenset({"hpDelta", "tempHpGrant", "status", "condition", "condition_affected"})


def drop_non_party_keys(character_name, updates, character_role=None):
    """Keep hit points and status in a T079 delta for a sheet outside the
    party, never ``status`` dead (the occupant's death is the fight's, #1452);
    return the dropped keys. The player's sheet, a party member, or an
    unreadable tracker keeps the whole delta."""
    from utils.npc_name_normalizer import normalize_npc_name_for_action

    if character_role == "player":
        return []
    try:
        tracker = safe_json_load("party_tracker.json")
    except Exception:
        return []
    if not isinstance(tracker, dict) or normalize_npc_name_for_action(character_name, tracker)[0] is not None:
        return []
    dropped = sorted(key for key in updates if key not in _NON_PARTY_KEYS)
    for key in dropped:
        updates.pop(key)
    if str(updates.get("status") or "").strip().lower() == "dead":
        updates.pop("status")
        dropped.append("status dead")
    return dropped


def prepare_character_delta(character_data, updates, character_role, schema,
                            character_name, managed_effect_operation=None,
                            model_authored=False, reserved_ids=None):
    """Shared provider-free stored-value preparation (#323 D-323-10).

    Ordinary T079 input joins after effective-to-base normalization. Typed
    level-up input joins in its stored frame. No model calls or persistence;
    callers retain their different pre/postcommit review obligations.
    ``model_authored`` marks T079 output: pool totals are then refused in
    favour of the signed delta keys (level-up keeps its typed totals).
    """
    updates = fix_injury_types(fix_item_types(copy.deepcopy(updates)))
    if model_authored:
        total_reason = _engine_owned_total(character_data, updates)
        if total_reason:
            return updates, character_data, {
                'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
                'error_message': total_reason,
            }
    if model_authored:
        # Derived totals are the engine's (core/nql/stats): a value the model
        # wrote for one is dropped and the engine's stands.
        from core.nql import stats as nql_stats

        dropped_totals = nql_stats.drop_model_totals(character_data, updates)
        if dropped_totals:
            info(f"STATS: {character_name}: dropped model-written totals {dropped_totals}; the engine derives them",
                 category="character_updates")
        # Unconscious at 0 hit points and alive on healing are the engine's
        # (C1): a status the model wrote for them is dropped the same way.
        dropped_states = nql_stats.drop_model_states(updates)
        if dropped_states:
            info(f"STATES: {character_name}: dropped model-written {dropped_states}; the engine sets unconscious and alive from hit points",
                 category="character_updates")
    bound, bind_reason = _bind_equipment_rows(character_data, updates)
    if bind_reason:
        return updates, character_data, {
            'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
            'error_message': bind_reason,
        }
    stock_deltas, stock_reason = _split_equipment_quantity_deltas(character_data, updates, model_authored, bound)
    for position, index in bound.items():
        updates['equipment'][position][_BOUND_ROW] = index
    if stock_reason:
        return updates, character_data, {
            'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
            'error_message': stock_reason,
        }
    # Ammunition stock is engine-owned (core/nql/ammunition, AM-b): the signed
    # change per row goes through the engine on the before sheet and the
    # engine's quantity replaces the merged one. A short stock is refused and
    # the DM is told; the row is never silently emptied or dropped.
    ammo_deltas, ammo_reason = _split_ammunition_quantity_deltas(character_data, updates, model_authored)
    if ammo_reason:
        return updates, character_data, {
            'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
            'error_message': ammo_reason,
        }
    ammo_stock = {}
    if ammo_deltas:
        ammo_stock, ammo_refusal = _engine_ammunition_stock(character_data, ammo_deltas, character_name)
        if ammo_refusal:
            return updates, character_data, {
                'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
                'error_message': f"the ammunition change was refused by the rules engine: {ammo_refusal['reason']}",
                'engine_refusal': ammo_refusal['reason'],
                'refusal': dict(ammo_refusal, character=character_data.get('name')),
            }
    if 'hitPoints' in updates and updates['hitPoints'] < 0:
        updates['hitPoints'] = 0
    if ('experience_points' in updates and
            updates['experience_points'] < character_data.get('experience_points', 0)):
        del updates['experience_points']
    # Coins are engine-owned (core/nql/currency): the model reports a signed
    # change per coin type and the engine produces the balance, refusing a
    # payment the sheet cannot cover. A totals object is refused so the next
    # attempt states the change instead of a balance.
    currency_delta = updates.pop('currencyDelta', None)
    if 'currency' in updates:
        return updates, character_data, {
            'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
            'error_message': ("currency totals are not accepted; report the change as "
                              "currencyDelta {gold, silver, copper} signed whole numbers"),
        }
    if currency_delta is not None:
        from core.nql import currency as nql_currency

        outcome = nql_currency.apply_delta(character_data, currency_delta)
        if not outcome.ok:
            return updates, character_data, {
                'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
                'error_message': f"the currency change was refused by the rules engine: {outcome.reason}",
                'engine_refusal': outcome.reason,
                'refusal': {'code': 'cannot_pay', 'character': character_data.get('name')}
                if (outcome.fault or {}).get('code') == 'E_INSUFFICIENT_RESOURCE' else {},
            }
        updates['currency'] = dict(outcome.sheets[0]['currency'])
        for gap in outcome.gaps:
            debug(f"[Currency Engine] {character_name}: {gap}", category="character_updates")
    # Hit points, spell slots and feature uses are engine-owned pools
    # (core/nql/resources): signed changes go through the engine, which clamps
    # healing at the effective maximum, drops a character to zero, and refuses
    # a spend the pool cannot cover. The engine's values replace the merged ones.
    resource_updates = {k: updates.pop(k) for k in ('hpDelta', 'spellSlotDelta', 'featureUseDelta', 'tempHpGrant')
                        if k in updates}
    engine_pools = None
    if resource_updates:
        from core.effects.effective import effective_sheet
        from core.nql import resources as nql_resources

        effective_max = effective_sheet(character_data).get('maxHitPoints')
        outcome = nql_resources.apply_deltas(
            character_data, resource_updates,
            max_hp=effective_max if type(effective_max) is int else None)
        if not outcome.ok:
            return updates, character_data, {
                'critical_warnings': [], 'removed_fields': [], 'schema_valid': False,
                'error_message': f"the change was refused by the rules engine: {outcome.reason}",
                'engine_refusal': outcome.reason,
            }
        engine_pools = outcome.sheet
        for gap in outcome.gaps:
            debug(f"[Resource Engine] {character_name}: {gap}", category="character_updates")
        # CN: the Constitution save the engine made for the caster's concentration
        # reaches the next DM note (CHECK RESULTS) like a scored check.
        for line in outcome.concentration_lines:
            from core.managers import checks_state
            checks_state.add_result(line)
            info(f"CONCENTRATION: {line}", category="character_updates")
        concentration_ended = outcome.concentration_ended
    else:
        concentration_ended = None
    # P3a (D-P3A-2): acquisition receipts are the host's; a delta never writes them.
    if isinstance(updates, dict) and 'acquisitions' in updates:
        updates.pop('acquisitions')
        info(f"ACQUISITIONS: {character_name}: dropped a delta-written acquisitions list; receipts are the host's",
             category="character_updates")
    updated_data = deep_merge_dict(character_data, updates)
    # Item charges (H1): the engine owns an existing row's charges object; a
    # delta that rewrote it is reverted to the stored object (value comparison
    # of the sheet's own typed field, matched by item_name).
    stored_charges = {entry.get('item_name'): copy.deepcopy(entry.get('charges'))
                      for entry in character_data.get('equipment') or []
                      if isinstance(entry, dict) and isinstance(entry.get('charges'), dict)}
    for entry in updated_data.get('equipment') or []:
        if isinstance(entry, dict) and entry.get('item_name') in stored_charges \
                and entry.get('charges') != stored_charges[entry['item_name']]:
            info(f"CHARGES: {character_name}: {entry['item_name']} charges {entry.get('charges')} reverted to "
                 f"{stored_charges[entry['item_name']]} (engine-owned; use expendCharges)", category="character_updates")
            entry['charges'] = stored_charges[entry['item_name']]
    for row in updated_data.get('ammunition') or []:
        if isinstance(row, dict) and row.get('name') in ammo_stock:
            row['quantity'] = ammo_stock[row['name']]
    if engine_pools is not None:
        _copy_engine_pools(engine_pools, updated_data)
        # The engine's unconscious/alive verdict for this hit point change
        # (core/nql/stats) rides with the pools; the model's other condition
        # edits in the same delta stay.
        from core.nql import stats as nql_stats

        carried = nql_stats.carry_states(engine_pools, updated_data)
        if carried:
            info(f"STATES: {character_name}: " + "; ".join(carried), category="character_updates")
    # CN: the engine ended the concentration (failed save, knocked out), or the
    # delta put the caster in an incapacitating state: the spell ends everywhere.
    from core.nql import stats as nql_stats
    focus = nql_stats.concentration_of(updated_data)
    if focus:
        from core.effects.features import ends_concentration
        why = (concentration_ended or nql_stats.concentration_blocked(updated_data)
               or ends_concentration(updated_data, _effect_operations(managed_effect_operation)))
        if why:
            from core.managers.concentration_runtime import clear_record, end_group
            clear_record(updated_data, focus["group"])
            # #202 C1: this update holds its own sheet's lease; the nested clear stays bounded.
            end_group(focus["group"], {"minimum": "knocked unconscious"}.get(why, why), skip_caster=character_name,
                      nested=True)
    if stock_deltas:
        # The requested change reaches the engine unclamped: a stack that
        # would go below zero stays in the merged sheet so the engine sees
        # the exact consume and refuses it (never silently emptied).
        stock_rows = _bound_stock_rows(updated_data, stock_deltas, bound)
        for entry, delta in stock_rows:
            base = entry.get('quantity', 1) if type(entry.get('quantity')) is int else 1
            entry['quantity'] = base + delta
    for entry in (updated_data.get('equipment') or []) + (updates.get('equipment') or []):
        if isinstance(entry, dict):
            entry.pop(_BOUND_ROW, None)
    # Temporary effects: the classifier's add/remove operation, and any live
    # effect the engine does not hold yet (a sheet written before E12), go
    # through the lifecycle so the engine's armor class and maximum hit
    # points are the stored values. No operation and nothing pending makes
    # no engine call.
    from core.effects.lifecycle import apply_effect_ops
    updated_data = apply_effect_ops(updated_data, _effect_operations(managed_effect_operation))
    if 'hitPoints' in updated_data and updated_data['hitPoints'] < 0:
        updated_data['hitPoints'] = 0
    critical_warnings = validate_critical_fields_preserved(character_data, updated_data, character_name)
    checks = {'critical_warnings': critical_warnings, 'removed_fields': [],
              'schema_valid': False, 'error_message': None}
    if critical_warnings:
        return updates, updated_data, checks
    if isinstance(updates.get('equipment'), list):
        # Equipment is engine-owned (core/nql): the merged delta becomes equip,
        # unequip, consume and create operations on the sheet's world. A refusal
        # is reported like a schema failure so the model can correct its delta.
        from core.nql import equipment as nql_equipment

        # #1569: a travel sibling also steps past the ids its earlier siblings froze.
        reserved = nql_equipment.genesis.held_ids_on_disk() | set(reserved_ids or ())
        outcome = nql_equipment.reconcile(character_data, updated_data, reserved=reserved)
        if not outcome.ok:
            checks.update(error_message=(
                "the equipment change was refused by the rules engine: "
                f"{outcome.reason}. Operations attempted: {' '.join(outcome.operations)}"))
            if (outcome.fault or {}).get('code') in ('E_QUANTITY', 'E_EQUIPMENT'):
                # Not enough stock, or no free hand or slot: a restated delta
                # cannot fix it, the DM must (#1135).
                checks['engine_refusal'] = outcome.reason
                if outcome.short:
                    checks['refusal'] = {'code': 'not_enough', 'character': character_data.get('name'), **outcome.short}
            return updates, updated_data, checks
        updated_data['equipment'] = outcome.equipment
        for gap in outcome.gaps:
            debug(f"[Equipment Engine] {character_name}: {gap}", category="character_updates")
    updated_data = normalize_status_and_condition(updated_data, character_role)
    updated_data, removed_fields = purge_invalid_fields(updated_data, schema, character_name)
    if model_authored:
        # A change of facts (level, abilities, proficiencies, expertise, feats,
        # casting ability) with no other engine request in this delta: one
        # genesis+status request stores the engine's totals.
        from core.nql import stats as nql_stats

        if nql_stats.facts_changed(character_data, updated_data):
            problem = nql_stats.refresh(updated_data)
            if problem:
                warning(f"STATS: {character_name}: totals not refreshed ({problem}); stored values kept until the next engine touch",
                        category="character_updates")
    is_valid, error_msg = validate_character_data(updated_data, schema, character_name)
    checks.update(schema_valid=is_valid, error_message=error_msg, removed_fields=removed_fields)
    if is_valid:
        updated_data = repair_character_data(updated_data)
    return updates, updated_data, checks


class EngineRefusedChange(Exception):
    """The rules engine refused the requested change and the model could not
    restate it (E6): the update did not happen and the caller reports why."""

    def __init__(self, reason, typed=None):
        super().__init__(reason)
        self.reason = reason
        self.typed = typed or {}  # the player's line is made from it (core/managers/refusal_lines.py)


class PostCombatReplayRefused(EngineRefusedChange):
    """#1730: a change in the automatic post-combat pass that is not a recovery;
    nothing was written and the pass reports it as not applied (#841)."""


# #1730: in the automatic post-combat pass (no player action) only recovery is
# new: hit points regained and the unconscious / stable / dying states.
_POST_COMBAT_RECOVERY_CONDITIONS = frozenset({"unconscious", "stable", "dying"})


def _condition_set(sheet):
    listed = sheet.get("condition_affected")
    found = {str(c).lower() for c in listed} if isinstance(listed, list) else set()
    single = sheet.get("condition")
    if isinstance(single, str) and single.lower() not in ("", "none"):
        found.add(single.lower())
    return found


def post_combat_recovery_refusal(character_data, updates, effect_operation=None):
    """The reason a typed post-combat delta is not a recovery, or None (#1730).

    Read from the T079 delta keys and the sheet, never from the change's
    wording: hpDelta must be a gain; a condition change may only remove
    unconscious, stable or dying, or add stable; death saves may only reset
    to zero; a status the engine sets from hit points is allowed. Anything
    else, an effect included, needs the player's next action.
    """
    if effect_operation:
        return "a new effect"
    others = sorted(key for key in updates
                    if key not in ("hpDelta", "status", "condition", "condition_affected", "deathSaves"))
    if others:
        return "a change to %s" % ", ".join(others)
    hp = updates.get("hpDelta")
    if "hpDelta" in updates and not (type(hp) is int and hp > 0):
        return "a hit point loss"
    if "status" in updates and updates.get("status") not in ("unconscious", "alive"):
        return "a status change"
    if "deathSaves" in updates and updates.get("deathSaves") != {"successes": 0, "failures": 0}:
        return "a death save change"
    if "condition" in updates or "condition_affected" in updates:
        merged = dict(character_data)
        for key in ("condition", "condition_affected"):
            if key in updates:
                merged[key] = updates[key]
        before, after = _condition_set(character_data), _condition_set(merged)
        if not (before - after) <= _POST_COMBAT_RECOVERY_CONDITIONS or not (after - before) <= {"stable"}:
            return "a condition change"
    return None


def item_recovery_charge_spent(choice, character_name, action_context):
    """#1680: an item slot recovery is paid by an earlier expendCharges of that
    item for the same character in this reply; read from the typed actions."""
    actions = (action_context or {}).get("actions") if isinstance(action_context, dict) else None
    index = (action_context or {}).get("current_index") if isinstance(action_context, dict) else None
    if not isinstance(actions, list) or type(index) is not int:
        return False
    for action in actions[:index]:
        parameters = action.get("parameters") if isinstance(action, dict) else None
        if (isinstance(parameters, dict) and action.get("action") == "expendCharges"
                and parameters.get("characterName") == character_name
                and parameters.get("itemName") == choice.get("itemName")):
            return True
    return False


class CharacterSnapshotChanged(ValueError):
    """A prepared proposal consumed different canonical values (#323)."""

    def __init__(self, current):
        super().__init__('canonical character changed during preparation; reconcile the current values')
        self.current = current


def commit_character_sheet(character_path, updated_data, *, commit_guard=None, expected_before=None):
    """One atomic write leaf, with locked value comparison for prepared work.

    Ordinary callers already own their transaction and retain the existing
    safe-write behavior. Prepared callers additionally own character/effects
    locks and supply their exact consumed canonical snapshot. No provider work.
    """
    from utils.file_operations import atomic_writer
    from utils.level_up_workspace import _same_value
    locked = False
    try:
        if expected_before is not None:
            atomic_writer.acquire_lock(character_path, commit_guard=commit_guard)
            locked = True
            current = safe_read_json(character_path)
            if not _same_value(current, expected_before):
                raise CharacterSnapshotChanged(current)
        return safe_write_json(character_path, updated_data, acquire_lock=not locked,
                               commit_guard=commit_guard)
    finally:
        if locked:
            atomic_writer.release_lock(character_path)


def _is_meaningful_character_delta(updates, schema):
    """Return whether T079 produced a usable delta: {} (the typed "no change"
    answer, confirmed by the caller) or at least one recognized field update."""
    if not isinstance(updates, dict):
        return False
    if not updates:
        return True
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    return isinstance(properties, dict) and any(
        field in properties or field in ENGINE_DELTA_KEYS for field in updates
    )


# The sheet fields an updateCharacterInfo action may declare in its typed
# "affects" list (#855). The DM names every field its change touches; the
# update must then return all of them, so a coupled change (a potion drunk
# and the healing it gave) is never applied in part. Death saves are not a
# field here: this game has no death saves.
CHARACTER_UPDATE_AFFECTS = (
    "currency",
    "equipment",
    "hitPoints",
    "condition",
    "spellcasting",
    "attacksAndSpellcasting",
)


def character_update_affects_error(affects):
    """The correction for a malformed "affects" parameter, or None when valid.

    An absent list is valid: the update then requires no particular field.
    """
    if affects is None:
        return None
    allowed = ", ".join(CHARACTER_UPDATE_AFFECTS)
    if not isinstance(affects, list) or not all(
        isinstance(name, str) for name in affects
    ):
        return (
            "updateCharacterInfo \"affects\" must be a list of sheet field names "
            f"from: {allowed}"
        )
    unknown = [name for name in affects if name not in CHARACTER_UPDATE_AFFECTS]
    if unknown:
        return (
            "updateCharacterInfo \"affects\" names unknown fields "
            f"{', '.join(unknown)}; use only: {allowed}"
        )
    return None


def requested_character_update_fields(affects):
    """The top-level fields an update must return, from its declared "affects".

    Nothing is inferred from the change's wording (#855): an absent list
    requires nothing, as an update with no coupled fields always has.
    """
    if not isinstance(affects, list):
        return set()
    required = {name for name in affects if name in CHARACTER_UPDATE_AFFECTS}
    if "condition" in required:
        required.add("condition_affected")
    return required


def _can_settle_party_heal(sheet, affects, context):
    """Only split a missing condition from a party heal. A held condition
    could be the subject of a cure, which must still pass as a whole.
    """
    if (not isinstance(affects, list) or len(affects) != 2 or "hitPoints" not in affects
            or "condition" not in affects or not isinstance(context, dict)
            or type(sheet.get("hitPoints")) is not int or sheet["hitPoints"] != 0
            or sheet.get("status") != "unconscious"
            or sheet.get("condition", "none") not in ("none", "unconscious")
            or sheet.get("condition_affected", []) not in ([], ["unconscious"])):
        return False
    actions, index = context.get("actions"), context.get("current_index")
    if not isinstance(actions, list) or type(index) is not int or not 0 <= index < len(actions):
        return False
    action = actions[index]
    if not isinstance(action, dict) or action.get("action") != "updateCharacterInfo":
        return False
    params = action.get("parameters")
    name = sheet.get("name")
    if (not isinstance(params, dict) or params.get("affects") != affects
            or not isinstance(name, str) or not name or params.get("characterName") != name):
        return False
    party = safe_json_load("party_tracker.json")
    if not isinstance(party, dict):
        return False
    players, roster = party.get("partyMembers"), party.get("partyNPCs")
    if not isinstance(players, list) or not isinstance(roster, list):
        return False
    matches = [row for row in roster if isinstance(row, dict) and row.get("name") == name]
    if players.count(name) + len(matches) != 1:
        return False
    if matches:
        oid = matches[0].get("occupantId")
        world = safe_json_load("live_state.json")
        if not isinstance(oid, str) or not oid or not isinstance(world, dict):
            return False
        people = world.get("occupants")
        if not isinstance(people, list):
            return False
        records = [row for row in people if isinstance(row, dict) and row.get("id") == oid]
        if len(records) != 1 or records[0].get("kind") != "person":
            return False
        tally = records[0].get("tally")
        if (not isinstance(tally, list) or not tally
                or not all(isinstance(entry, dict) and entry.get("outcome") == "joined" for entry in tally)):
            return False
    return True


def validate_requested_character_update_completeness(affects, updates, casting_resource=None):
    """Return ``(is_complete, missing_fields)`` for a declared T079 request."""
    required = requested_character_update_fields(affects)
    present = set(updates) if isinstance(updates, dict) else set()
    for delta_key, owned_field in ENGINE_DELTA_FIELDS.items():
        if delta_key in present:
            present.add(owned_field)
    if isinstance(casting_resource, dict) and casting_resource.get("kind") == "feature" and "featureUseDelta" in present:
        present.add("spellcasting")
    missing = sorted(required - present)
    return not missing, missing


# Engine-owned pools are reported as signed changes and their totals are
# refused (_engine_owned_total), so the Gemini schema offers the delta keys and
# never the totals. featureUseDelta is keyed by feature name, which a Gemini
# schema cannot express, so it is not offered here.
_GEMINI_REFUSED_TOTALS = ("hitPoints", "temporaryHitPoints", "currency")
_GEMINI_DELTA_SCHEMAS = {
    "hpDelta": {"type": "integer"},
    "tempHpGrant": {"type": "integer"},
    "currencyDelta": {
        "type": "object",
        "properties": {
            coin: {"type": "integer"} for coin in ("gold", "silver", "copper")
        },
    },
    "spellSlotDelta": {
        "type": "object",
        "properties": {
            f"level{level}": {"type": "integer"} for level in range(1, 10)
        },
    },
    "effectChange": {"type": "boolean"},
}
# D-COST-8 (#193): effectChange as T078's {operation, effect, remove} object. The engine checks the
# strict contract (effects_agent._check_contract); this only shapes Gemini's output.
_GEMINI_EFFECT_OBJECT_SCHEMA = {
    "type": "object",
    "properties": {
        "operation": {"type": "string", "enum": ["none", "add", "remove"]},
        "effect": {
            "type": "object",
            "properties": {
                "name": {"type": "string"}, "description": {"type": "string"}, "source": {"type": "string"},
                "modifiers": {"type": "array", "items": {"type": "object", "properties": {
                    "stat": {"type": "string"}, "value": {"type": "integer"}, "die": {"type": "string"},
                    "set": {"type": "object", "properties": {  # #1322: Mage Armor's base + ability
                        "base": {"type": "integer"}, "plusAbility": {"type": "string", "nullable": True}}},
                    "atLeast": {"type": "integer"},  # #1434: Barkskin's armor class floor
                    "affectsMax": {"type": "boolean"}}}},
                "conditions": {"type": "array", "items": {"type": "string"}},
                "incapacitates": {"type": "boolean"}, "durationKind": {"type": "string"},
                "durationValue": {"type": "integer"}, "restKind": {"type": "string"},
                "concentration": {"type": "boolean"}, "caster": {"type": "string"},
                "onApply": {"type": "array", "items": {"type": "object", "properties": {
                    "stat": {"type": "string"}, "delta": {"type": "integer"}}}},
                "onRemove": {"type": "array", "items": {"type": "object", "properties": {
                    "stat": {"type": "string"}, "delta": {"type": "integer"}}}},
            },
        },
        "remove": {"type": "object", "properties": {"effectId": {"type": "string"}, "name": {"type": "string"}}},
    },
    "required": ["operation", "effect", "remove"],
}
# A declared field the update must return, as the key the engine accepts.
_GEMINI_REQUIRED_KEY = {"hitPoints": "hpDelta", "currency": "currencyDelta"}


def build_requested_character_delta_gemini_schema(affects, character_schema):
    """Build a Gemini schema that requires the declared fields.

    Every other sheet field, the delta keys and effectChange stay available,
    so a change that also touches an undeclared field is never cut short.
    """
    from model_config import convert_to_gemini_schema

    requested = sorted(requested_character_update_fields(affects))
    if not requested:
        return None
    properties = character_schema.get("properties", {})
    missing_schema_fields = [
        field for field in requested if field not in properties
    ]
    if missing_schema_fields:
        raise ValueError(
            "T079 requested fields are missing from character schema: "
            + ", ".join(missing_schema_fields)
        )
    delta_properties = {
        field: copy.deepcopy(value)
        for field, value in properties.items()
        if field not in _GEMINI_REFUSED_TOTALS
    }
    delta_properties.update(copy.deepcopy(_GEMINI_DELTA_SCHEMAS))
    from core.managers.effects_runtime import _classifier_mode
    if _classifier_mode() == "merged":
        delta_properties["effectChange"] = copy.deepcopy(_GEMINI_EFFECT_OBJECT_SCHEMA)
    # A declared spellcasting change may or may not be a slot: spellcasting
    # and spellSlotDelta are both offered and the completeness gate requires
    # one of them.
    required_fields = sorted(
        _GEMINI_REQUIRED_KEY.get(field, field)
        for field in requested
        if field != "spellcasting"
    )
    delta_schema = {
        "type": "object",
        "properties": delta_properties,
        "required": required_fields,
    }
    return convert_to_gemini_schema(delta_schema, preserve_required=True)


def _character_update_lock_key(character_name, character_role=None):
    """Resolve aliases to the character file used as the transaction key."""
    resolved_name = character_name
    try:
        character_path = get_character_path(resolved_name, character_role)
        if not os.path.exists(character_path):
            party_tracker_data = safe_json_load("party_tracker.json") or {}
            fuzzy_name = fuzzy_match_character_name(resolved_name, party_tracker_data)
            if fuzzy_name:
                resolved_name = fuzzy_name
            else:
                resolved_name = normalize_character_name(resolved_name)
        character_path = get_character_path(resolved_name, character_role)
        return os.path.normcase(os.path.realpath(character_path))
    except Exception:
        # Locking must remain available even when path discovery is itself the
        # reason the update will fail. The update implementation reports the
        # underlying path/data error through its normal return contract.
        return f"character:{normalize_character_name(str(resolved_name))}"


def _get_character_update_lock(character_name, character_role=None):
    key = _character_update_lock_key(character_name, character_role)
    with _CHARACTER_UPDATE_LOCKS_GUARD:
        lock = _CHARACTER_UPDATE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _CHARACTER_UPDATE_LOCKS[key] = lock
        return lock


def _sheet_wait_line(path, name=None):
    """#1253: the status line while a character sheet is busy."""
    if not name:
        name = os.path.splitext(os.path.basename(path))[0].replace("_", " ").title()
    return f"Waiting for {name}'s character sheet..."


@contextmanager
def wait_for_sheet_lease(path, name=None, scope=None):
    """#1253 (B2, D-VS-5): hold a sheet's ``.effects.lock`` with no give-up
    deadline. The lock's own wait cannot be ended by a callback, so the lock is
    tried in short attempts; between them a Load, Reset, Quit or read-only save
    stop ends the wait, and the player sees a status line. Callers keep the
    character update lock outside this lease, so the lock order is unchanged."""
    from utils.capture.live_provider_call import _interruptible_wait, get_live_provider_scope
    from utils.path_transaction_lock import path_transaction_lock

    while True:
        with path_transaction_lock(path, suffix=".effects.lock", timeout_seconds=0.25) as lease:
            if lease is not None:
                yield lease
                return
        _interruptible_wait(0.25, scope if scope is not None else get_live_provider_scope(),
                            _sheet_wait_line(path, name))


def read_sheet_waiting(path, name=None, scope=None, load=None):
    """#1253 MI-9 (B1): read a sheet under its lease, waiting while another
    program briefly holds the file. With no ``load`` a missing or corrupt sheet
    gives None, as safe_read_json does; a ``load`` (effects_runtime's
    safe_json_load) keeps its own results and errors and only waits while busy."""
    from utils.capture.live_provider_call import _interruptible_wait, get_live_provider_scope
    from utils.transient_filesystem import (
        is_transient_filesystem_error, read_bytes_preserving_errors, retry_transient_filesystem,
    )

    while True:
        try:
            if load is not None:
                return load(path)
            raw = retry_transient_filesystem(lambda: read_bytes_preserving_errors(path))
            return json.loads(raw.decode("utf-8"))
        except ReadOnlySaveStop:
            raise
        except OSError as exc:
            if not is_transient_filesystem_error(exc):
                if load is not None:
                    raise
                warning(f"SHEET: {path} could not be read: {exc}", category="character_updates")
                return None
        except ValueError as exc:
            if load is not None:
                raise
            warning(f"SHEET: {path} could not be read: {exc}", category="character_updates")
            return None
        _interruptible_wait(0.25, scope if scope is not None else get_live_provider_scope(),
                            _sheet_wait_line(path, name))


def _nothing_to_count(operation):
    """Whether an added effect has nothing the engine counts: no modifier, no change on apply or remove,
    not invisible. It only says in words that the spell runs."""
    effect = operation.get("effect") if isinstance(operation, dict) and operation.get("op") == "add" else None
    return isinstance(effect, dict) and not (
        effect.get("modifiers") or effect.get("onApply") or effect.get("onRemove")
        or "invisible" in (effect.get("conditions") or []))


def _only_a_feature_use(sheet, updates, operations):
    """The stored name of the one feature this change uses, when nothing on the
    sheet would show that it was used, or None: no other change, no effect the
    engine counts, and not a feature whose effect the engine owns. Such an
    effect starts at once: while it runs the fight cannot charge it again."""
    from core.effects.features import owned
    from core.nql.resources import USE_DELTA, resolve_feature

    uses = updates.get(USE_DELTA)
    if set(updates) != {USE_DELTA} or not isinstance(uses, dict) or not all(map(_nothing_to_count, operations)):
        return None
    used = {resolve_feature(sheet, name)[0] if type(amount) is int and amount < 0 else None
            for name, amount in uses.items()}
    name = used.pop() if len(used) == 1 else None
    return None if name is None or owned(sheet, name) else name


def _effect_operations(operation):
    """A managed effect operation as a list: one dict, a list of dicts, or none."""
    if isinstance(operation, dict):
        return [operation]
    if isinstance(operation, list):
        return [item for item in operation if isinstance(item, dict)]
    return []


def _translate_declarative_effect_delta(character_data, updates, operation):
    """Translate player-visible T079 values back to durable base storage.

    The model reads effective values.  The character file stores base values,
    while the lifecycle operation owns one-time resource adjustments.  Reverse
    those adjustments here so applying the operation below reaches the exact
    visible value once, never twice.
    """
    from core.effects.effective import storage_delta_from_effective
    from core.effects.lifecycle import apply_effect_ops

    # One classification may carry several operations (a removal that ends
    # every record of one name); each contributes its effect and hp changes.
    operations = copy.deepcopy(_effect_operations(operation))
    resource_operations = []
    managed_effects = []
    for item in operations:
        if item.get("op") == "add":
            managed_effect = item.get("effect") or {}
            managed_effects.append(managed_effect)
            resource_operations.extend(managed_effect.get("onApply", []) or [])
        elif item.get("op") == "remove":
            effect_id = item.get("effectId")
            name = item.get("name")
            for effect in character_data.get("temporaryEffects", []) or []:
                if not isinstance(effect, dict):
                    continue
                if (effect_id and effect.get("effectId") == effect_id) or (
                    not effect_id and name and effect.get("name") == name
                ):
                    managed_effects.append(effect)
                    resource_operations.extend(effect.get("onRemove", []) or [])

    preview = apply_effect_ops(character_data, operations) if operations else character_data
    translated = storage_delta_from_effective(preview, updates)
    from core.effects.model import canonical_stat

    stripped_effect_fields = []
    managed_modifiers = [m for e in managed_effects for m in (e.get("modifiers", []) or [])]
    for modifier in managed_modifiers:
        stat = canonical_stat(modifier.get("stat")) if isinstance(modifier, dict) else None
        if stat and stat.startswith("abilities."):
            ability = stat.split(".", 1)[1]
            abilities = translated.get("abilities")
            if isinstance(abilities, dict):
                if ability in abilities:
                    stripped_effect_fields.append(
                        "abilities.%s=%r" % (ability, abilities.get(ability))
                    )
                abilities.pop(ability, None)
                if not abilities:
                    translated.pop("abilities", None)
        elif stat in ("armorClass", "speed", "hitPoints", "maxHitPoints"):
            # Derived values belong to the effect overlay. T079 may describe
            # the same visible change, but it cannot bake or cancel it.
            if stat in translated:
                stripped_effect_fields.append("%s=%r" % (stat, translated.get(stat)))
                translated.pop(stat, None)
            if stat == "hitPoints" and "hpDelta" in translated:
                # The engine-owned change is the effect's; a model copy of the
                # same visible change would apply it twice.
                stripped_effect_fields.append("hpDelta=%r" % translated.get("hpDelta"))
                translated.pop("hpDelta", None)
    for resource in resource_operations:
        if not isinstance(resource, dict):
            continue
        stat = resource.get("stat")
        if stat in translated:
            # The classifier's validated lifecycle operation is authoritative
            # for this one-time resource change. Dropping T079's copy prevents
            # both double application and a weaker model cancelling the
            # deterministic operation by returning the pre-effect value.
            stripped_effect_fields.append("%s=%r" % (stat, translated.get(stat)))
            translated.pop(stat, None)
        if stat == "hitPoints" and "hpDelta" in translated:
            stripped_effect_fields.append("hpDelta=%r" % translated.get("hpDelta"))
            translated.pop("hpDelta", None)
    if stripped_effect_fields:
        debug(
            "EFFECTS: Removed T079 copies of engine-owned values: %s"
            % ", ".join(stripped_effect_fields),
            category="effects_tracking",
        )
    return translated


def resolve_character_target(character_name, character_role=None):
    """The (name, role) update_character_info reads and writes for a typed
    characterName (#900 party-name match, then normalization); #1329's
    draft precheck reads the same sheet."""
    # An exact party-name match (#900) when the character's file is not found
    party_tracker_data = safe_json_load("party_tracker.json")
    
    # First try with the original name
    character_path = get_character_path(character_name, character_role)
    if not os.path.exists(character_path):
        # The party's exact name for it (#900)
        party_name = fuzzy_match_character_name(character_name, party_tracker_data)
        if party_name and party_name != character_name:
            info(f"CHARACTER_LOOKUP: Resolved '{character_name}' to party name '{party_name}'", category="character_updates")
            character_name = party_name
        else:
            # Still try normalization as a fallback
            normalized_name = normalize_character_name(character_name)
            if normalized_name != character_name:
                debug(f"STATE_CHANGE: Normalized character name from '{character_name}' to '{normalized_name}'", category="character_updates")
                character_name = normalized_name
    
    # Auto-detect character role if not provided
    if character_role is None:
        character_role = detect_character_role(character_name)
        debug(f"STATE_CHANGE: Detected character role: {character_role}", category="character_updates")
    
    return character_name, character_role


def update_character_info(
    character_name,
    changes,
    character_role=None,
    managed_effect_operation=None,
    action_context=None,
    *,
    commit_guard=None,
    affects=None,
    casting_resource=None,
    post_combat=None,
    report_backup_failure=False,
):
    """Run one complete character update transaction under a per-file lock."""
    lock = _get_character_update_lock(character_name, character_role)
    with lock:
        if commit_guard is not None:
            with commit_guard():
                pass
        resolved_role = character_role or detect_character_role(character_name)
        character_path = get_character_path(character_name, resolved_role)
        from utils.path_transaction_lock import path_transaction_lock

        with path_transaction_lock(
            character_path,
            suffix=".effects.lock",
            timeout_seconds=None if commit_guard is not None else 30.0,
        ) as acquired:
            if acquired is None:
                warning(
                    f"EFFECTS: Timed out acquiring character lease for {character_name}",
                    category="effects_tracking",
                )
                return False
            if managed_effect_operation is None:
                return _update_character_info_unlocked(
                    character_name,
                    changes,
                    character_role=character_role,
                    action_context=action_context,
                    structural_reissue=commit_guard is not None,
                    commit_guard=commit_guard,
                    affects=affects,
                    casting_resource=casting_resource,
                    post_combat=post_combat,
                    report_backup_failure=report_backup_failure,
                )
            return _update_character_info_unlocked(
                character_name,
                changes,
                character_role=character_role,
                managed_effect_operation=managed_effect_operation,
                action_context=action_context,
                structural_reissue=commit_guard is not None,
                commit_guard=commit_guard,
                affects=affects,
                casting_resource=casting_resource,
                post_combat=post_combat,
                report_backup_failure=report_backup_failure,
            )


_HELPED_RETRY_UPDATE = (
    "For a cast that adds a die to a chosen skill, use operation=add with that skill's die and, "
    "for a concentration spell, set effect.concentration=true and effect.caster to the caster's "
    "full name even though the engine writes the concentration record."
)


def _update_character_info_unlocked(
    character_name,
    changes,
    character_role=None,
    managed_effect_operation=None,
    prepare_only=False,
    structural_reissue=False,
    action_context=None,
    *,
    commit_guard=None,
    affects=None,
    casting_resource=None,
    base_sheet=None,
    reserved_ids=None,
    post_combat=None,
    opening_hold=None,
    report_backup_failure=False,
    helped_retry=False,
):
    """
    Unified function to update character information for both players and NPCs
    
    Args:
        character_name (str): Name of the character to update
        changes (str): Description of changes to make
        character_role (str, optional): 'player' or 'npc', auto-detected if None
    
    Returns:
        bool: True if successful, False otherwise
    """
    
    if base_sheet is not None and not prepare_only:
        raise ValueError("base_sheet is only for a prepared update (#1549)")
    if commit_guard is not None:
        with commit_guard():
            pass
    debug(f"STATE_CHANGE: Updating character info for: {character_name}", category="character_updates")
    
    payment = feature_used = None
    if casting_resource is not None:
        from core.nql.resources import casting_resource_delta
        try:
            payment = casting_resource_delta(casting_resource)
        except ValueError as exc:
            raise EngineRefusedChange(str(exc)) from exc
        if casting_resource.get("kind") == "item" and not item_recovery_charge_spent(
                casting_resource, character_name, action_context):
            raise EngineRefusedChange(
                "an item slot recovery needs the item's charge spent first: an earlier expendCharges "
                "of %s for %s in this response" % (casting_resource.get("itemName"), character_name))

    original_name = character_name
    character_name, character_role = resolve_character_target(character_name, character_role)

    # Load schema and character data
    schema = load_schema()
    character_path = get_character_path(character_name, character_role)
    
    try:
        # #1549: a later same-character travel sibling is prepared on the
        # earlier sibling's frozen sheet, not the one on disk.
        character_data = copy.deepcopy(base_sheet) if base_sheet is not None else safe_read_json(character_path)
        if not character_data:
            error(f"FAILURE: Could not load character data for {character_name}", category="file_operations")
            return False
        
        # Validate that character_data is a dictionary
        if not isinstance(character_data, dict):
            error(f"FAILURE: Character data for {character_name} is corrupted (not a dictionary)", category="file_operations")
            public_data = without_stat_block_grant_proof(character_data)
            error(f"FAILURE: Loaded data type: {type(character_data)}, value: {public_data}", category="file_operations")
            return False
        
        persisted_character_data = copy.deepcopy(character_data)
        # Repair common schema issues before processing
        character_data = repair_character_data(character_data)
            
    except Exception as e:
        error(f"FAILURE: Error loading character data", exception=e, category="file_operations")
        return False

    if payment is not None:
        # #1329: a castingResource naming its spell must be able to pay for it.
        try:
            casting_resource_delta(casting_resource, character_data)
        except ValueError as exc:
            raise EngineRefusedChange(str(exc)) from exc
        from core.nql.resources import feature_use_delta, feature_use_paid

        feature_used = feature_use_paid(casting_resource, character_data)
    
    # A sheet whose armor projection is already outside the frozen schema would
    # be refused by the whole-sheet gate below on every ordinary update that
    # leaves the value in place (issue #357). Offer it to the existing T051 armor
    # agent first, in memory only, so the model's correction and the requested
    # change share the one atomic write; nothing here touches the file.
    validator = AICharacterValidator()
    armor_errors = armor_contract_errors(
        validator.extract_ac_relevant_data(character_data)['equipment'],
        schema['properties']['equipment']['items'],
    )
    if armor_errors:
        warning(
            "VALIDATION: %s carries out-of-schema armor data; asking T051 to "
            "correct it before the update: %s" % (character_name, armor_errors),
            category="character_validation",
        )
        armor_result = validator.ai_validate_armor_class_with_result(character_data)
        if armor_result.success and armor_result.changed:
            info(
                "VALIDATION: T051 corrected %s before the update: %s"
                % (character_name, validator.corrections_made),
                category="character_validation",
            )
            character_data = armor_result.data
        else:
            warning(
                "VALIDATION: T051 could not correct %s before the update (%s); "
                "continuing with the unrepaired sheet"
                % (character_name, armor_result.error or armor_result.status.value),
                category="character_validation",
            )

    # Create file backup before any changes
    if not prepare_only:
        if report_backup_failure:
            backup_path = create_character_backup(character_path, "update", diagnostic_sheet=character_data)
        else:
            backup_path = create_character_backup(character_path, "update")
        if backup_path is None:
            warning("FILE_OP: Could not create backup, but proceeding with update", category="file_operations")
        else:
            # Clean up old backups to prevent accumulation
            cleanup_old_backups(character_path)
    
    # Create in-memory backup
    original_data = copy.deepcopy(character_data)
    
    # Load and process conversation history
    history = load_conversation_history()
    if character_role == 'player':
        history = process_conversation_history(history, character_role)
    
    # Format schema for prompt
    schema_info = format_schema_for_prompt(schema, character_role)
    
    declarative_effects = False
    effective_projection = any(
        isinstance(effect, dict)
        and effect.get("authoredBy") in ("engine", "classifier")
        for effect in character_data.get("temporaryEffects", []) or []
    )
    prompt_character_data = character_data
    try:
        from core.managers.effects_state import campaign_effects_migrated
        from core.effects.effective import effective_sheet

        declarative_effects = campaign_effects_migrated()
        effective_projection = declarative_effects or effective_projection
        if effective_projection:
            prompt_character_data = effective_sheet(character_data)
        else:
            from core.nql.stats import with_movement

            prompt_character_data = with_movement(character_data)
    except Exception as effects_mode_exc:
        warning(
            f"EFFECTS: Could not prepare effective character view: {effects_mode_exc}",
            category="effects_tracking",
        )

    if declarative_effects:
        effects_update_rules = """19. DECLARATIVE EFFECT OWNERSHIP:
    - The game engine owns temporaryEffects, their duration, and their numeric modifiers.
    - NEVER return temporaryEffects.
    - Read the supplied effective values as the character's current player-visible values.
    - If the requested change adds or removes a temporary effect, return any other
      one-time costs or permanent changes only. Do not manually reverse an expired effect.
"""
        from core.managers.effects_runtime import _classifier_mode
        if _classifier_mode() == "merged":
            # D-COST-8 (#193): the effect contract and its rules are T078's, word for word
            # (effects_agent.EFFECT_CONTRACT_RULES); T079 returns the classification itself.
            from core.ai.effects_agent import EFFECT_CONTRACT_RULES
            effects_update_rules += """    - When the change creates, ends or alters a temporary effect (a spell buff or debuff, a
      potion's lasting effect, a curse, a blessing, a condition with a duration), include
      "effectChange" in your delta beside any other fields (or alone when nothing else
      changes), in this shape. In these rules, currentEffectiveSheet means the Current
      character data above, and the change text means Changes to make.
""" + EFFECT_CONTRACT_RULES + """
    - Omit "effectChange" for everything else: damage, healing, coins, items, experience, rests,
      slot or resource spending with no lasting effect. An omitted effectChange means no
      temporary effect."""
        else:
            effects_update_rules += """    - When the change creates, ends or alters a temporary effect (a spell buff or debuff, a
      potion's lasting effect, a curse, a blessing, a condition with a duration), include
      "effectChange": true in your delta beside any other fields (or alone when nothing else
      changes). Omit it for everything else: damage, healing, coins, items, experience, rests,
      slot or resource spending with no lasting effect. The engine classifies the effect itself."""
    else:
        effects_update_rules = """19. TEMPORARY EFFECTS - CRITICAL RULES:
    - ONLY add effects with durations of 1 MINUTE OR LONGER to temporaryEffects
    - Do NOT add round-based effects (less than 1 minute) to temporaryEffects
    - Convert concentration spells to their maximum duration (e.g., "Bless for concentration" = "1 minute")
    - When an effect expires, return the COMPLETE temporaryEffects array
    - The returned array must contain ALL effects that should remain active
    - Round-based effects should be narrated but NOT tracked in temporaryEffects
    - Preserve any effect carrying authoredBy=engine exactly; its arithmetic is engine-owned"""

    # Build the prompt
    system_message = f"""You are an assistant that updates character information in a 5th Edition roleplaying game. Given the current character information and a description of changes, you must return only the updated sections as a JSON object. Do not include unchanged fields. Your response should be a valid JSON object representing only the modified parts of the character sheet.

You are executing only the current character-update step, not the entire
player turn. When accepted action context is supplied, its current index
identifies this step; the other actions belong to their own tools. The fresh
character data is the state before this step. Do not apply another action's
inventory movement or a described future end state. Equipping or unequipping
changes equipment state and its actual mechanical consequences, not item
ownership or quantity. If a separate storage action moves the item, leave
that movement to storage. Preserve legitimate additions, removals and quantity
changes when they are the requested responsibility of this character step.
Prior narration and prior actions are history, not instructions to replay.

**CRITICAL JSON OUTPUT RULES: DELTA-ONLY UPDATES**

Your primary goal is to generate the smallest possible valid JSON object that reflects ONLY the requested changes. Do not rewrite or include any data that was not explicitly modified by the user's request. This is crucial for system performance.

1. **Return ONLY Changed Fields:** Only include top-level keys (`hpDelta`, `equipment`, `status`, etc.) if a value within them has changed. If the user only takes 7 damage, your entire output should be a minimal JSON like: `{{ "hpDelta": -7 }}`.

2. **For Lists (like `equipment` or `ammunition`):**
   - **NEVER** return the entire list if only one item is changed.
   - To **MODIFY** an existing item: Return an array containing an object with the item's identifier (`item_name` for equipment, `name` for ammunition) and ONLY the fields that changed.
     - *Example:* `{{ "equipment": [{{ "item_name": "Shield", "equipped": false }}] }}`
   - To **EQUIP ONE** of a stack (draws one of two daggers): `{{ "equipment": [{{ "item_name": "Dagger", "equipped": true }}] }}`; the engine wears one unit and the rest stays carried.
   - For an item already on the sheet, add its row's `nql_id` exactly as on the sheet; when several rows share the `item_name` (one worn, one carried), the `nql_id` says which one changes (`equipped` true for the worn row or false for the carried row also says which when no `nql_id` is given).
   - To **ADD** a new item (its name is NOT on the sheet): Return an array containing an object with the full details of ONLY the new item; `quantity` is how many were acquired.
     - *Example:* `{{ "equipment": [{{ "item_name": "Potion of Healing", "item_type": "consumable", "quantity": 1 }}] }}`
   - To **CHANGE HOW MANY** of an item already on the sheet (bought more, found more, used some, gave some away): `quantityDelta` = the signed change, with the `item_name` exactly as on the sheet. NEVER compute or return the new count; the engine applies the change to the real stack and refuses using more than the character has.
     - *Example:* sheet has Travel Ration x1, change says "Add 3 Travel Ration" -> `{{ "equipment": [{{ "item_name": "Travel Ration", "quantityDelta": 3 }}] }}` (NOT quantity 3, NOT quantity 4)
     - *Example:* "Uses 1 torch" -> `{{ "equipment": [{{ "item_name": "Torch", "quantityDelta": -1 }}] }}`
   - To **REMOVE** an item entirely: Set its quantity to 0 (or quantityDelta minus the whole stack)
     - *Example:* `{{ "equipment": [{{ "item_name": "Shield", "quantity": 0 }}] }}`
   - `quantity` on an item already on the sheet is refused unless it is 0. Stock changes are always `quantityDelta`, the same way coins are currencyDelta and hit points are hpDelta.
   - When the change names a number, send exactly that number as the delta, even if the sheet holds fewer. NEVER clamp it or turn it into quantity 0: the engine refuses using more than the character has and the DM is told. `quantity: 0` is only for a change that removes the item entirely without naming a number ("sold the shield", "lost all the arrows").
     - *Example:* sheet has Gemstones x5, change says "Remove 9 Gemstones" -> `{{ "equipment": [{{ "item_name": "Gemstones", "quantityDelta": -9 }}] }}` (NOT quantity 0, NOT quantityDelta -5)

3. **For Nested Objects (like `currency` or `spellcasting.spellSlots`):**
   - Only return the specific key-value pairs that were modified.
   - *Example (Spending Gold):* `{{ "currencyDelta": {{ "gold": -12 }} }}` (signed change per coin type; never a total, never a `currency` object; omit unchanged coins).
   - *Example (Using a Spell Slot):* `{{ "spellSlotDelta": {{ "level1": -1 }} }}` (signed change per slot level; never a `current` count, never a `spellcasting` object for a cast).

4. **For Complex Updates Affecting Multiple Systems:**
   - When an action affects multiple character aspects, you MUST include ALL affected fields in your minimal JSON response.
   - Weapon changes: Always include updated `attacksAndSpellcasting` array entries for the affected weapons.
   - Armor class: do NOT include `armorClass` or `equipment_effects`. The rules engine computes both from the equipped items' typed fields (`armor_category`, `ac_base`, `ac_bonus`, `dex_limit`) after your delta is applied. Give new armor those fields instead.
   - Item typing: `item_type` "armor" is only for body armor and shields, and such an entry MUST carry `armor_category` and `ac_base` (plus `dex_limit` for medium armor). An amulet, ring, cloak, robe, bracer or charm that gives no armor base is "miscellaneous" with an `item_subtype`; a magic item that adds to AC states that in its `effects` list, not by being typed armor.
   - Hit dice: never write `hitDice`. The rest action spends them and a long rest restores them; the rules engine keeps the count.
   - Status: never write `status` for hit point reasons. The rules engine sets "unconscious" when hit points reach 0 and "alive" when they rise above 0; `dead` is the DM's call.

   - **Example - Shield is destroyed:**
     ```json
     {{
       "equipment": [{{ "item_name": "Shield", "quantity": 0, "equipped": false }}]
     }}
     ```
   - **Example - Swapping from a Mace to a Longsword:**
     ```json
     {{
       "equipment": [
         {{ "item_name": "Mace", "equipped": false }},
         {{ "item_name": "Longsword", "equipped": true }}
       ],
       "attacksAndSpellcasting": [
         {{ "name": "Longsword", "attackBonus": 4, "damageDice": "1d8", "damageBonus": 2 }}
       ]
     }}
     ```

5. **For Conditions and Status Effects:**
   - Conditions are facts you state: when a condition is gained or ends (poisoned, frightened, grappled, paralyzed, etc.), return the complete `condition_affected` list as it should now be, and `condition` naming the most severe entry ("none" when the list is empty). The rules engine holds each one and applies its numbers (speed, roll penalties).
   - The engine adds and removes "unconscious" itself from hit points: never add it because damage reached 0 and never remove it because of healing.
   - Exhaustion is a level, not a list entry: "gains a level of exhaustion" / "loses a level" -> return `exhaustion` as the new whole number (0-6) computed from the current sheet value. The engine lists it in `condition_affected`, applies the speed and d20 penalties, and removes one level at every Long Rest by itself (never do that from a rest note).
   - **Example - Applying poisoned condition:**
     ```json
     {{
       "condition": "poisoned",
       "condition_affected": ["poisoned"]
     }}
     ```

6. **Standard Ammunition Names (for a NEW row only; a row already on the sheet keeps its own name exactly as listed):**
   - "Arrows" - for bow ammunition
   - "Bolts" - for crossbow ammunition
   - "Bullets, Sling" - for sling ammunition
   - "Darts" (plural) - for thrown darts
   - "Needles" - for blowgun ammunition
   - Use these exact names: they are the SRD catalog names a purchase uses, so found and bought ammunition stay one row

**CRITICAL EDGE CASES:**
- When equipment that affects AC is added, removed, equipped, or unequipped, return only the `equipment` change; the rules engine recomputes `armorClass` and `equipment_effects`. The engine refuses illegal states (two shields, three held weapons); if told a change was refused, propose a legal one.
- When a weapon is changed, you **MUST** update the relevant entry in the `attacksAndSpellcasting` array.
- When a temporary effect is added or removed, you **MUST** return the **complete** `temporaryEffects` array, containing only the effects that should remain active. This is the one exception to the delta-only rule for lists.
- Down/unconscious (house rule, NO death saves): damage that reaches 0 is an `hpDelta` and nothing else; the engine stops at 0 and marks the character unconscious; never write death saves; a character at 0 dies only if the whole party falls; a heal, potion, Medicine, or rest that restores them is a positive `hpDelta` and nothing else (the engine wakes them)
- Conditions: state the complete `condition_affected` list and the most severe `condition` whenever a condition (other than unconscious) is gained or ends

**Your adherence to these delta-only rules is paramount. Generate the most minimal, targeted JSON possible while ensuring ALL logically affected fields are included.**

**CRITICAL: The examples above are for learning purposes only. Do NOT include example JSON in your response. Only return the specific updates needed for the requested changes.**

**HIT POINTS, SPELL SLOTS AND FEATURE USES ARE ENGINE-OWNED (report the change, never the count):**
- Hit points: return {{"hpDelta": <signed int>}}. "takes 7 damage" / "loses 7 hit points" -> -7; "regains 13 hit points" / "healed for 13" -> 13.
  NEVER return `hitPoints`: the engine applies the change to the real sheet, stops healing at the maximum and stops damage at 0.
  A note that only states a resulting total ("now at 12 HP") with no amount is a balance statement: return {{}} and let it be corrected rather than guessing.
- Spell slots: return {{"spellSlotDelta": {{"levelN": -1}}}} per leveled spell cast (cantrips: nothing). NEVER return a slot `current`;
  the engine refuses a cast with no slot left and you are told. A cast the note pays with a feat's free use ("Uses Magic Initiate
  (Cleric) to cast Bless") spends no slot: return {{"featureUseDelta": {{"<exact stored feat name>": -1}}}} and no spellSlotDelta.
- Feature uses: return {{"featureUseDelta": {{"<exact stored feature or feat name>": -1}}}} for the resource-owning feature or feat (a shared option spends
  its parent's pool). NEVER return `usage.current`; the engine refuses a use beyond the pool and you are told.
- Refills ("regains one use", "recovers two 1st-level slots") are positive amounts; the engine stops at each maximum.
- Temporary hit points: "gains 10 temporary hit points" -> {{"tempHpGrant": 10}} (positive only). NEVER return
  `temporaryHitPoints`. Damage drains temporary hit points before hit points automatically: report the damage taken
  as hpDelta and nothing else; never subtract temporary hit points yourself. A long rest clears them.
- Only the pools the note names, only the amounts it states. A cast note with no healing amount ("Expends one 1st-level
  spell slot to cast Cure Wounds") is the slot change only; never infer a heal from a spell's name or an earlier wound.

{schema_info}

MAGICAL ITEM RECOGNITION - AUTOMATIC EFFECTS:
When adding equipment that appears to be magical based on its name or description (contains +1/+2/+3, grants bonuses, provides resistance, etc.), you MUST include an 'effects' array with appropriate mechanical effects. Use your knowledge of 5th Edition rules.

Common magical items and their effects:
- Ring/Cloak of Protection: +1 to AC and saving throws
- Gauntlets of Ogre Power: Set Strength to 19
- Amulet of Health: Set Constitution to 19
- Boots of Speed: Double movement speed (speed x2)
- Cloak of Elvenkind: Advantage on Dexterity (Stealth) checks
- Bracers of Defense: +2 AC when not wearing armor
- Belt of Giant Strength: Set Strength (Hill=21, Stone=23, Frost=23, Fire=25, Cloud=27, Storm=29)
- Ring of Resistance: Resistance to specific damage type
- Periapt of Wound Closure: Stabilize automatically when dying
- Weapon +1/+2/+3: Bonus to attack and damage rolls
- Armor +1/+2/+3: Bonus to AC
- Shield +1/+2/+3: Additional AC bonus beyond base shield

MAGICAL ITEM EQUIPMENT ENTRY FORMAT:
{{
  "item_name": "Ring of Protection +1",
  "item_type": "miscellaneous",  // or appropriate type
  "item_subtype": "ring",        // ring, amulet, cloak, boots, gloves, etc.
  "description": "A magical ring that grants +1 bonus to AC and saving throws",
  "quantity": 1,
  "equipped": true,              // or false if just adding to inventory
  "effects": [
    {{
      "type": "bonus",           // bonus, resistance, immunity, advantage, disadvantage, ability_score, other
      "target": "AC",            // what it affects: AC, saves, specific save, ability check, etc.
      "value": 1,                // numeric value if applicable
      "description": "+1 bonus to Armor Class"
    }},
    {{
      "type": "bonus",
      "target": "saving throws",
      "value": 1,
      "description": "+1 bonus to all saving throws"
    }}
  ]
}}

EFFECT TYPE GUIDANCE:
- "bonus": Numerical bonuses (+1 AC, +2 attack, etc.)
- "resistance": Damage resistance (fire, cold, etc.)
- "immunity": Damage or condition immunity
- "advantage": Advantage on specific rolls
- "disadvantage": Disadvantage (usually imposed on enemies)
- "ability_score": Sets or modifies ability scores
- "other": Any other magical effect

IMPORTANT MAGICAL ITEM RULES:
1. If an item grants mechanical benefits, it MUST have an effects array
2. Non-magical items (regular sword, rope, torch) should NOT have effects
3. For items that set ability scores (Gauntlets of Ogre Power), ALSO update the abilities object
4. For AC bonuses, you may also update armorClass if appropriate
5. Custom magical items should have effects inferred from their description

CRITICAL INSTRUCTIONS:
1. Return ONLY a JSON object with the fields that need to be updated
2. Do not include unchanged fields
3. Ensure all values match the schema requirements exactly
4. IMPORTANT: For equipment arrays, return ONLY the specific items being modified, NOT the entire array
5. Maintain data integrity and consistency
6. IMPORTANT: When updating nested objects like 'spellcasting', include ALL existing subfields to prevent data loss
7. NEVER return partial nested objects that would delete existing important data
8. Spell slot counts never appear inside 'spellcasting'; a cast or a refill is spellSlotDelta. Edit 'spellcasting' only for spells known/prepared or a change of casting ability, and then include ability, spellSaveDC, spellAttackBonus, and spells fields as they are (the DC and bonus are derived by the rules engine; any value you write for them is replaced)
9. SPELL SLOT RULE: Cantrips (0-level spells) do NOT consume spell slots. Only deduct spell slots for leveled spells (1st-9th level).
10. HIT DICE RULE: The rules engine keeps hit dice: the rest action spends them and a long rest restores them. A note about hit dice spent or restored changes nothing you return; never write `hitDice`, `hitDiceRestored` or `maxHitDice`.
11. REST HEALING: Rests are applied by the rest action, not by you. A rest note reaching you carries only an extra narrated amount ("Regains 9 hit points"): return it as a positive hpDelta. Never refill slots or pools from a rest note; the engine already did. Do not implement hit dice mechanics.
12. CURRENCY MANAGEMENT - CRITICAL RULES:
    a) Coins are owned by the rules engine. Report the CHANGE, never the balance: return
       {{"currencyDelta": {{"gold": <signed int>, "silver": <signed int>, "copper": <signed int>}}}}
       with only the coin types that change. Negative = paid or given away, positive = received or found.
    b) NEVER return a "currency" object and never compute a final total; the engine applies the delta to
       the sheet's real balance and refuses a payment the character cannot cover.
    c) A payment in a coin the character lacks is two signed entries the DM stated (e.g. change a gold
       piece: {{"currencyDelta": {{"gold": -1, "silver": 8}}}} for a 2 silver fee). Do not invent a conversion
       the request did not describe.
    d) A verb governs every coin listed after it: "Remove 1 silver and 10 copper" is silver -1 AND copper -10;
       a coin is positive only when its own verb says add/receive/find/take back. "Pay 1 silver, take 8 copper
       in change" is silver -1, copper +8. Never flip a sign to make a transaction "balance".
    e) Examples: pays 100 gold -> {{"currencyDelta": {{"gold": -100}}}}; finds 50 gold and 20 silver ->
       {{"currencyDelta": {{"gold": 50, "silver": 20}}}}; "kept 38 gold" is a balance statement, not a change:
       return {{}} and let the request be corrected rather than guessing a delta.
13. STATUS AND HIT POINTS: `status` unconscious/alive follows hit points and is written by the rules engine, never by you. Report the `hpDelta` only. Conditions you state (poisoned, grappled...) stay until you remove them from `condition_affected`; a rest or the passing of time removes nothing by itself.
14. RESOURCE TRACKING RULES:
    - "spell slot" or "expends [level] spell slot" -> spellSlotDelta only
    - For an ability, read its actual cost and identify the exact resource-owning feature in the current sheet. A shared option spends its parent's classFeatures[].usage, not an independent option counter.
    - If ability description mentions "expending a spell slot" -> ONLY spellSlotDelta
15. CLASS FEATURE USAGE TRACKING:
    When updating ability uses (not spell slots):
    a) Spend or refill with featureUseDelta on the exact stored resource-owning feature name. A classFeatures usage object is only for a structural correction (a missing real pool, or usage:null); never for a count.
    b) Omitted usage preserves the saved value. Explicit usage:null is saved as no independent use pool, NOT free/unlimited use or a deletion operator. Emit it only when the requested rules-grounded correction explicitly calls for removing that obsolete independent counter; never clear a real pool by default.
    c) An option with usage:null describes its exact parent and cost. Spend that parent's counter. Do not create an option counter or rename an entry to evade the merge. Add a missing real independent pool only when the requested change and actual rules establish it, never from an old label alone.
    d) refreshOn is a trigger tag, not recovery amount or exclusivity. Preserve the description's actual partial/full recovery rules; use longRest for an applicable full reset. Do not refill resources during level-up or spend spell slots unless the actual cost requires them.
    e) Existing spell level lists/preparedSpells may include always-prepared grants. Exclude justified grants from ordinary preparation capacity without removing their spell access; do not invent alwaysPreparedSpells.
16. RESOURCE UPDATE EXAMPLES:
    Current: Pool has usage {{"current": 1, "max": 2, "refreshOn": "longRest"}}; Option has usage:null and description "Spend one use of Pool."
    Input: "Uses Option, spending one use of Pool"
    Update: {{"featureUseDelta": {{"Pool": -1}}}}
    
    Input: "Expends one 1st-level spell slot"  
    Update: {{"spellSlotDelta": {{"level1": -1}}}}
    
    Input: "Uses Divine Smite by expending a 2nd-level spell slot"
    Update: {{"spellSlotDelta": {{"level2": -1}}}}
    Note: Do NOT update any Divine Smite usage counter - only the spell slot
17. AMMUNITION IS THE ENGINE'S - CRITICAL:
    - A row ALREADY on the sheet changes only by quantityDelta: the signed number fired, bought, found, sold or lost. NEVER the resulting count.
      Example: sheet has Crossbow bolt x60, "Fired 3 crossbow bolts at the mark and recovered 2" -> {{"ammunition": [{{"name": "Crossbow bolt", "quantityDelta": -1}}]}}
      Example: "Bought 20 crossbow bolts" -> {{"ammunition": [{{"name": "Crossbow bolt", "quantityDelta": 20}}]}}
      Example: "Sold 100 crossbow bolts" -> {{"ammunition": [{{"name": "Crossbow bolt", "quantityDelta": -100}}]}} (send the number named even if the sheet holds fewer; the engine refuses and the DM is told)
    - name is the row's name EXACTLY as the sheet lists it (singular or plural as written), never a standard name
    - quantity on an existing row is refused, except quantity 0 to remove the row entirely ("lost all the bolts")
    - A NEW kind of ammunition (no such row on the sheet) is created with quantity = how many were acquired, plus a description
    - Never write recoverable: the rules engine keeps that count
18. EXPERIENCE POINTS ARE THE ENGINE'S - CRITICAL:
    - Never write experience_points, exp_required_for_next_level or levelUpsPending. The engine owns XP.
    - A change text that mentions XP ("Awarded 50 experience points") changes nothing here: return the other requested fields only (or {{}} when there are none)
    - Level up changes level, maxHitPoints, hitPoints, classFeatures, etc. and never XP
19. DERIVED TOTALS ARE THE ENGINE'S: proficiencyBonus, initiative, senses.passivePerception, every skill bonus, spellSaveDC and spellAttackBonus are computed by the rules engine from level, ability scores, proficiencies, expertise and feats. Never write them; a value you write is dropped. State the fact instead: a new skill proficiency is the skill added to 'skills' (any number), a new saving throw proficiency is the ability added to 'savingThrows', expertise is the skill added to 'expertise', a feat is added to 'feats', an ability score change is the new score in 'abilities'.
20. CONCENTRATION IS THE ENGINE'S: never write `concentration` (the caster's record is code-written) and never end a spell because its caster was hit; the engine makes the Constitution save when the damage you report lands and ends the spell everywhere on a failure. Report the hpDelta only.
{effects_update_rules}

EQUIPMENT UPDATE EXAMPLES:
CORRECT (updating one item): {{"equipment": [{{"item_name": "Jeweled dagger", "description": "updated description", "magical": true}}]}}
CORRECT (more of an item already carried): {{"equipment": [{{"item_name": "Travel Ration", "quantityDelta": 3}}]}}
WRONG (states a count for an item already carried): {{"equipment": [{{"item_name": "Travel Ration", "quantity": 4}}]}}
WRONG (would delete all other items): {{"equipment": [...]}} with multiple items

DANGEROUS EXAMPLE (DO NOT DO):
{{"spellcasting": {{"spellSlots": {{...}}}}}} // This deletes ability, DC, bonus, and spells!

SAFE EXAMPLE:
{{"spellcasting": {{"ability": "wisdom", "spellSaveDC": 13, "spellAttackBonus": 5, "spells": {{...}}, "spellSlots": {{...}}}}}} // This preserves all data

CONDITION MANAGEMENT EXAMPLES:
CORRECT (healing an unconscious character): {{"hpDelta": 12}} // the engine wakes them
WRONG: {{"hpDelta": 12, "status": "alive", "condition": "none", "condition_affected": []}} // status is the engine's
CORRECT (grappled by a bandit while already poisoned): {{"condition": "grappled", "condition_affected": ["grappled", "poisoned"]}}
CORRECT (the bandit lets go): {{"condition": "poisoned", "condition_affected": ["poisoned"]}}
CORRECT (a forced march, current exhaustion 1): {{"exhaustion": 2}}
WRONG: {{"condition_affected": ["exhaustion"]}} // exhaustion is the number, the engine lists it

RESOURCE TRACKING EXAMPLES:

Example 1 - Explicit obsolete option-counter correction (NO resource spending):
Changes: "Correct Option to use the existing Pool rather than an independent counter; preserve remaining Pool uses."
Current classFeatures includes Pool with usage {{"current": 1, "max": 2, "refreshOn": "longRest"}} and Option with an obsolete independent usage object.
Update: {{"classFeatures": [{{"name": "Option", "description": "Spend one use of Pool.", "usage": null}}]}}
Pool remains at 1/2 because it is omitted. Option's explicit null persists and prevents a separate use pool; the option still pays its actual parent cost. Preserve other existing description details when applying a real correction.

Example 2 - Regular Spell:
Changes: "Casts Cure Wounds, expending one 1st-level spell slot"
Current spellSlots: {{"level1": {{"current": 3, "max": 3}}}}
Update: {{"spellSlotDelta": {{"level1": -1}}}}

Example 3 - Ability Using Spell Slots:
Changes: "Uses Divine Smite by expending a 2nd-level spell slot for extra damage"
Current spellSlots: {{"level2": {{"current": 2, "max": 2}}}}
Update: {{"spellSlotDelta": {{"level2": -1}}}}
Note: Divine Smite is an ability that costs spell slots - only the slot delta, no featureUseDelta

AMMUNITION EXAMPLES (rows already on the sheet: quantityDelta with the sheet's own row name):
Example 1 - Buying more:
Changes: "Added 25 crossbow bolts to inventory" (sheet row: Crossbow bolt x60)
Update: {{"ammunition": [{{"name": "Crossbow bolt", "quantityDelta": 25}}]}}

Example 2 - Selling or firing:
Changes: "Sold 100 crossbow bolts to Trader Sila" (sheet row: Crossbow bolt x60)
Update: {{"ammunition": [{{"name": "Crossbow bolt", "quantityDelta": -100}}]}}  (not clamped: the engine refuses a short stock)

Example 3 - A new kind plus a change to an existing row:
Changes: "Bought 30 arrows, sold 50 crossbow bolts" (sheet rows: Crossbow bolt x60, no arrows)
Update: {{"ammunition": [{{"name": "Arrows", "quantity": 30, "description": "Standard arrows"}}, {{"name": "Crossbow bolt", "quantityDelta": -50}}]}}

EXPERIENCE POINTS EXAMPLE (engine-owned, never written here):
Changes: "Awarded 50 experience points for the ambush"
Update: {{}}
(The engine owns XP. This update changes nothing.)

Character Role: {character_role}
"""

    # Debug log the character's current currency and ammunition
    debug(f"CURRENCY_CHECK: {character_name} current currency: {character_data.get('currency', {})}", category="character_updates")
    debug(f"AMMUNITION_CHECK: {character_name} current ammunition: {character_data.get('ammunition', [])}", category="character_updates")
    
    public_character_data = without_stat_block_grant_proof(prompt_character_data)
    messages = [
        {"role": "system", "content": system_message},
        {"role": "user", "content": f"Current character data:\n{json.dumps(public_character_data, indent=2)}"},
        {"role": "user", "content": f"Changes to make: {changes}"}
    ]
    
    if payment is not None and not feature_used:  # a feature's use reads as one stated in words
        messages.insert(-1, {"role": "user", "content":
            "Typed castingResource: " + json.dumps(casting_resource) +
            ". The host owns this payment" + (" and the spell slots it regains" if "regainsSlots" in casting_resource
                                               else "") +
            "; return the spell effect and other changes, "
            "never resource totals. The host supplies exactly one selected payment delta."})

    # Add conversation history for context (last 10 messages)
    if history:
        recent_history = history[-10:]
        for msg in recent_history:
            if msg.get('role') in ['user', 'assistant']:
                messages.insert(-2, {"role": msg['role'], "content": msg['content']})

    if action_context is not None:
        messages.insert(-2, {
            "role": "user",
            "content": f"Accepted action context (current_index identifies this step, not a commit receipt):\n{json.dumps(action_context, indent=2)}",
        })
    
    # #432 (D-432-1): only unusable answers count toward the bound. A provider
    # refusal and a supersession leave the loop at once; a confirmation
    # request for a {} answer is not a failure.
    bounded_failure_limit = 3
    bounded_failure_count = 0
    attempt = 1
    
    party_heal = (post_combat is None and commit_guard is None
                  and _can_settle_party_heal(character_data, affects, action_context))

    # T079 MIGRATION NOTE: Gemini requires response_schema forcing on this callsite.
    # The schema is auto-converted from schemas/char_schema.json at runtime and
    # passed via the config dict. purge_invalid_fields() strips spurious extra keys.
    from model_config import MODEL_PROVIDER
    if MODEL_PROVIDER in ("openai", "claude"):
        char_update_config = config.CHAR_UPDATE_GPT5MINI_LOW
    elif MODEL_PROVIDER == "gemini":
        char_update_config = copy.deepcopy(
            config.CHAR_UPDATE_GEMINI_FLASHLITE_LOW
        )
        # Leave the condition pair available but optional for a possible wake.
        # Check completeness against the actual signed delta below.
        schema_affects = affects
        if party_heal:
            schema_affects = [key for key in affects if key != "condition"]
        requested_delta_schema = build_requested_character_delta_gemini_schema(
            schema_affects,
            schema,
        )
        if requested_delta_schema is not None:
            char_update_config["response_schema"] = requested_delta_schema
        response_schema = char_update_config.get("response_schema")
        if response_schema is not None:
            feature_usage = (response_schema.get("properties", {})
                .get("classFeatures", {}).get("items", {})
                .get("properties", {}).get("usage"))
            if feature_usage is not None:
                feature_usage["nullable"] = True
    elif MODEL_PROVIDER == "lmstudio":
        char_update_config = config.CHAR_UPDATE_LMSTUDIO
    else:  # legacy
        char_update_config = config.CHAR_UPDATE_LEGACY

    # HIGH-6: fail loudly (not silently) if the Gemini char-update schema failed
    # to load at import. Without response_schema, Gemini-flash-lite emits
    # narration instead of a character delta, purge_invalid_fields strips
    # everything, and the update silently no-ops (the False return is swallowed
    # by the ThreadPoolExecutor consumer). This guard trips ONLY under the gemini
    # provider, so openai/legacy/lmstudio are unaffected, and it lives at the
    # callsite -- NOT a hard import raise, which would break every provider if the
    # schema file were missing.
    if MODEL_PROVIDER == "gemini" and char_update_config.get("response_schema") is None:
        raise RuntimeError(
            "T079 character update aborted: Gemini response_schema is None "
            "(schemas/char_schema.json failed to load at import). Refusing to run "
            "-- Gemini would emit narration and silently drop all character "
            "updates. Restore the schema file or set MODEL_PROVIDER off gemini."
        )

    primary_committed = False
    validation_success = None
    last_update_error = None
    # The engine-owned effect operation is itself the change, so an empty
    # delta beside it needs no confirmation.
    # A callable operation is a lazy T078 classifier (core/managers/effects_runtime):
    # it is resolved on each parsed T079 delta below and runs the classifier only
    # when the delta carries "effectChange" (D-COST-6: never on a plain {}).
    lazy_classifier = managed_effect_operation if callable(managed_effect_operation) else None
    if lazy_classifier is not None:
        managed_effect_operation = None
    engine_owned_change = declarative_effects and managed_effect_operation
    # A {} answer is the typed "no change" and is accepted at once (D-COST-6;
    # it was re-asked for confirmation since #432).
    # An engine refusal that the model then abandons with {} (or that outlasts
    # the attempt bound) is reported to the caller as a refusal, not accepted
    # as "no change".
    last_engine_refusal = last_refusal = None
    # A required travel proposal (structural_reissue) gets the same bounded
    # tries; its caller then drops it and the travel goes on (#855).
    while bounded_failure_count < bounded_failure_limit:
        try:
            if commit_guard is not None:
                with commit_guard():
                    pass
            debug(
                f"STATE_CHANGE: Attempt {attempt} (bounded failures "
                f"{bounded_failure_count} of {bounded_failure_limit})",
                category="character_updates",
            )

            response = capture_and_fanout("T079", api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                # Repairs edit the original final user message. Append once per send.
                messages=messages if helped_retry is not True else [
                    *messages, {"role": "system", "content": _HELPED_RETRY_UPDATE}],
                model=char_update_config["model"],
                temperature=TEMPERATURE,
                **{k: v for k, v in char_update_config.items() if k != "model"})
            
            # Track usage
            if USAGE_TRACKING_AVAILABLE:
                try:
                    track_response(response)
                except:
                    pass
            
            raw_response = response.choices[0].message.content.strip()

            # Log the raw LLM response for debugging ammunition issues
            if "ammunition" in changes.lower() or "bolt" in changes.lower() or "arrow" in changes.lower():
                file_only(f"LLM_RESPONSE for ammunition update: {raw_response[:500]}...", category="character_updates")
            
            # Enhanced debug logging for NPCs
            if character_role == 'npc':
                debug_info = {
                    "attempt": attempt,
                    "npc_name": character_name,
                    "changes": changes,
                    "raw_ai_response": raw_response
                }
                os.makedirs("debug", exist_ok=True)
                safe_write_json("debug/debug_npc_update.json", debug_info)
            
            # COMPREHENSIVE DEBUG LOGGING FOR ALL CHARACTER UPDATES
            # Initialize debug data that will be updated throughout the process
            debug_data = {
                "timestamp": datetime.now().isoformat(),
                "character_name": character_name,
                "character_role": character_role,
                "attempt": attempt,
                "changes_requested": changes,
                "raw_ai_response": raw_response,
                # Actual model: capture_and_fanout overrides to the registry binding
                # before the call, so read it from the response, not the pre-override
                # char_update_config (which holds a stale compatibility model string).
                "model_used": getattr(response, "model", None) or char_update_config["model"],
                "parsed_updates": None,
                "validation_results": {},
                "final_outcome": "pending"
            }
            
            # Create debug directory if needed
            os.makedirs("debug", exist_ok=True)
            
            # Use a single debug log file that gets appended to
            debug_log_file = "debug/character_updates_log.json"
            
            # Load existing debug log or create new one
            if os.path.exists(debug_log_file):
                try:
                    # Check file size first - if it's over 10MB, just start fresh
                    file_size = os.path.getsize(debug_log_file)
                    if file_size > 10 * 1024 * 1024:  # 10MB limit
                        print(f"DEBUG: Character updates log too large ({file_size} bytes), starting fresh")
                        debug_log = {"updates": []}
                    else:
                        with open(debug_log_file, 'r') as f:
                            debug_log = json.load(f)
                            # Immediately trim to last 20 entries when loading
                            if len(debug_log.get("updates", [])) > 20:
                                debug_log["updates"] = debug_log["updates"][-20:]
                except Exception as e:
                    print(f"DEBUG: Error loading debug log: {e}")
                    debug_log = {"updates": []}
            else:
                debug_log = {"updates": []}
            
            # Also print to console for immediate visibility
            # print(f"\n[DEBUG CHARACTER UPDATE] {character_name}")
            # print(f"Changes requested: {changes}")
            # print(f"AI Response: {raw_response[:500]}{'...' if len(raw_response) > 500 else ''}")
            # print(f"Full response saved to: {debug_filename}\n")
            
            # Parse the typed response directly; never mine brace-shaped prose
            # for gameplay state.
            clean_response = raw_response.strip()
            if clean_response.startswith("```json"):
                clean_response = clean_response[len("```json") :]
            if clean_response.endswith("```"):
                clean_response = clean_response[: -len("```")]
            clean_response = clean_response.strip()
            updates = json.loads(clean_response)
            effect_flag = None
            if isinstance(updates, dict):
                effect_flag = updates.pop("effectChange", None)
                if "speed" in updates and (
                    "equipment" in updates or (
                        prompt_character_data.get("speed") != character_data.get("speed")
                        and updates["speed"] == prompt_character_data.get("speed")
                    )
                ):
                    # Current movement is a view. An equipment delta or a
                    # verbatim echo cannot make that value the new base.
                    updates.pop("speed")
            if lazy_classifier is not None and isinstance(updates, dict):
                from core.ai.effects_agent import CONTRACT_CORRECTION, EffectsAgentContractError
                try:
                    managed_effect_operation = lazy_classifier(updates, effect_flag)
                except EffectsAgentContractError as contract_error:
                    # D-COST-8 (#193): T079's effectChange object failed T078's contract; the same
                    # correction T078 gave, inside T079's bounded loop.
                    bounded_failure_count += 1
                    last_update_error = contract_error
                    messages[-1]["content"] += (
                        "\n\n" + CONTRACT_CORRECTION % contract_error + " Return the complete delta again.")
                    attempt += 1
                    continue
                engine_owned_change = declarative_effects and managed_effect_operation
            if not _is_meaningful_character_delta(updates, schema) and not (
                engine_owned_change or payment is not None
            ):
                raise ValueError(
                    "T079 returned an empty or unrecognized character delta"
                )
            if updates == {}:
                if last_engine_refusal:
                    raise EngineRefusedChange(last_engine_refusal, last_refusal)
                if not engine_owned_change:
                    # D-COST-6 (#193): the first {} is the typed "no change" answer; it is no
                    # longer re-asked for confirmation.
                    info(
                        f"T079 reported no mechanical change for {character_name}",
                        category="character_updates",
                    )

            if declarative_effects:
                # T079 is never an effects authority after cutover, even when a
                # weaker model ignores the ownership instruction.
                updates.pop("temporaryEffects", None)
            elif "temporaryEffects" in updates:
                from core.effects.model import preserve_engine_effects

                updates["temporaryEffects"] = preserve_engine_effects(
                    character_data.get("temporaryEffects", []),
                    updates.get("temporaryEffects", []),
                )
            if effective_projection:
                updates = _translate_declarative_effect_delta(
                    character_data,
                    updates,
                    managed_effect_operation if declarative_effects else None,
                )

            if payment is not None:
                # The accepted typed choice owns payment, never the updater's prose interpretation.
                if feature_used:
                    payment = feature_use_delta(
                        character_data, feature_used, casting_resource, updates.get("featureUseDelta"))
                else:
                    updates.pop("spellSlotDelta", None)
                updates.pop("featureUseDelta", None)
                updates.update(payment)
            # A feature's use reads as one stated in words: a slot that the change spends stays spent.
            if (payment is None or feature_used) and isinstance(updates.get("spellSlotDelta"), dict) and any(
                    type(amount) is int and amount > 0 for amount in updates["spellSlotDelta"].values()):
                # #1680: outside a rest a slot comes back only through what
                # regains it, typed: a feature use or an item charge.
                if post_combat is not None:
                    # #1763: in the automatic post-combat pass it is a replay,
                    # reported as not applied (#1730), not a payment to ask for.
                    raise PostCombatReplayRefused(
                        "a change to spellSlotDelta after the fight needs the player's next action")
                raise EngineRefusedChange(
                    "a regained spell slot is paid by what regains it: castingResource with regainsSlots "
                    "(kind feature with featureName, or kind item after its expendCharges)")

            # A partial condition pair still needs correction. With neither
            # field, settle the HP alone and report the missing part after commit.
            condition_unapplied = (party_heal and type(updates.get("hpDelta")) is int
                                   and updates["hpDelta"] > 0 and "condition" not in updates
                                   and "condition_affected" not in updates
                                   and updates.get("status", "alive") in ("alive", "unconscious"))
            is_complete, missing_fields = validate_requested_character_update_completeness(
                ["hitPoints"] if condition_unapplied else affects,
                updates,
                casting_resource=casting_resource,
            )
            if not is_complete:
                missing_list = ", ".join(missing_fields)
                feedback_message = (
                    "\n\nPREVIOUS ATTEMPT INCOMPLETE: The requested change affects "
                    f"these missing top-level fields: {missing_list}. Return one "
                    "delta JSON object containing every listed field together with "
                    "the fields you already returned. Do not apply only part of the "
                    "requested state change."
                )
                messages[-1]["content"] += feedback_message
                warning(
                    f"T079 incomplete delta on attempt {attempt}; missing: {missing_list}",
                    category="character_validation",
                )
                debug_data["validation_results"] = {
                    "requested_fields_complete": False,
                    "missing_requested_fields": missing_fields,
                }
                bounded_failure_count += 1
                attempt += 1
                continue

            if opening_hold is not None:
                # #1827: a declared opening cast pays at the cast, by its own
                # turn's resource row, as any in-fight cast does. Held only when
                # the payment bought nothing yet: no other change, and no effect
                # or (#2577) only effects the engine has nothing to count in.
                # The use of a class feature waits in the same way, typed or in words.
                early = _effect_operations(managed_effect_operation)
                held = waits = None
                if payment is not None and not feature_used:
                    if casting_resource.get("spell") and updates == payment and all(map(_nothing_to_count, early)):
                        held, waits = casting_resource["spell"], payment
                elif opening_hold.get("feature"):
                    held = _only_a_feature_use(character_data, updates, early)
                    waits = updates
                opening_hold["held"] = bool(held)
                opening_hold["name"] = held
                if held:
                    # A payment the pool cannot cover still stops the fight (#1731).
                    refusal = prepare_character_delta(
                        character_data, waits, character_role, schema, character_name,
                        model_authored=True, reserved_ids=reserved_ids,
                    )[2].get("engine_refusal")
                    if refusal:
                        raise EngineRefusedChange(refusal)
                    info("OPENING_HOLD: %s: %s is not paid before the fight; held for the cast: %s%s" % (
                        character_name, held, json.dumps(waits),
                        "; effect left out: %s" % ", ".join(str(item["effect"].get("name")) for item in early)
                        if early else ""), category="character_updates")
                    updates = {}
                    managed_effect_operation = None

            # Update debug data with parsed updates
            debug_data["parsed_updates"] = updates
            
            # Log the parsed JSON update - Commented out to prevent debug leak to player screen
            # print(f"[DEBUG PARSED JSON] {character_name}")
            # print(f"Updates to apply: {json.dumps(updates, indent=2)[:1000]}{'...' if len(json.dumps(updates)) > 1000 else ''}\n")
            
            # DEBUG: Check if XP update is in the updates
            if 'experience' in changes.lower() and 'experience_points' not in updates:
                print(f"DEBUG: [XP Warning] XP change requested but experience_points not in updates!")
                print(f"DEBUG: [XP Warning] AI returned: {without_stat_block_grant_proof(updates)}")
            
            
            # Apply updates to character data using deep merge
            # print(f"[DEBUG] About to call deep_merge_dict for {character_name}")
            # print(f"[DEBUG] Character has ammunition: {'ammunition' in character_data}")
            # if 'ammunition' in character_data:
            #     print(f"[DEBUG] Current ammunition: {character_data['ammunition']}")
            # print(f"[DEBUG] Updates contain ammunition: {'ammunition' in updates}")
            # if 'ammunition' in updates:
            #     print(f"[DEBUG] Ammunition updates: {updates['ammunition']}")
            
            
            # Currency is engine-owned: prepare_character_delta applies a
            # currencyDelta through core/nql/currency and refuses totals.
            
            # Debug HP changes BEFORE merge
            if 'hitPoints' in updates:
                debug(f"HP_DEBUG: {character_name} - Before merge HP: {character_data.get('hitPoints')}/{character_data.get('maxHitPoints')}, Update wants HP: {updates.get('hitPoints')}", category="character_updates")
            
            dropped_non_party = drop_non_party_keys(character_name, updates, character_role)
            if dropped_non_party:
                info(f"NONPARTY: {character_name}: dropped {dropped_non_party}; a sheet outside the party takes hit points and status only",
                     category="character_updates")
            if post_combat is not None:
                # #1730: the automatic post-combat pass commits recovery only.
                refused = post_combat_recovery_refusal(
                    character_data, updates, getattr(managed_effect_operation, "operation", None))
                if refused:
                    raise PostCombatReplayRefused(
                        "%s after the fight needs the player's next action" % refused)
            if declarative_effects and not dropped_non_party:
                # A feature with a lasting effect (Rage): its use and its effect are one start.
                from core.effects import features
                from core.managers.effects_runtime import _world_scalar

                updates, managed_effect_operation, refused = features.start(
                    character_data, updates, _effect_operations(managed_effect_operation), _world_scalar)
                if refused:
                    raise EngineRefusedChange(refused)
            not_removed = []
            if prepare_only or isinstance(action_context, dict):   # a change of the storyteller's reply
                not_removed = _drop_removals_not_asked(
                    character_data, updates, changes, bounded_failure_count == bounded_failure_limit - 1)
            updates, updated_data, preparation_checks = prepare_character_delta(
                character_data, updates, character_role, schema, character_name,
                managed_effect_operation if declarative_effects else None,
                model_authored=True,
                reserved_ids=reserved_ids,
            )
            
            # Debug HP changes AFTER merge
            if 'hitPoints' in updates:
                debug(f"HP_DEBUG: {character_name} - After merge HP: {updated_data.get('hitPoints')}/{updated_data.get('maxHitPoints')}", category="character_updates")
            
            # print(f"[DEBUG] deep_merge_dict completed successfully")
            
            
            # print(f"[DEBUG] Checking ammunition after merge:")
            # if 'ammunition' in updated_data:
            #     print(f"[DEBUG] Updated ammunition: {updated_data['ammunition']}")
            
            # Validate that critical fields weren't accidentally deleted
            # print(f"[DEBUG] About to validate critical fields")
            critical_warnings = preparation_checks['critical_warnings']
            # print(f"[DEBUG] Critical field validation completed. Warnings: {critical_warnings}")
            if critical_warnings:
                for crit_warning in critical_warnings:
                    error(f"CRITICAL WARNING: {crit_warning}", category="character_validation")
                error("FAILURE: Aborting update to prevent data loss. AI response may be incomplete.", category="character_validation")
                
                # Log the problematic update for debugging
                debug_info = {
                    "character_name": character_name,
                    "attempt": attempt,
                    "warnings": critical_warnings,
                    "original_spellcasting": character_data.get('spellcasting', {}),
                    "update_data": updates,
                    "ai_response": raw_response
                }
                os.makedirs("debug", exist_ok=True)
                safe_write_json("debug/debug_critical_field_loss.json", without_stat_block_grant_proof(debug_info))
                debug("FILE_OP: Debug info saved to debug/debug_critical_field_loss.json", category="file_operations")
                
                bounded_failure_count += 1
                attempt += 1
                continue
            
            # Shared provider-free preparation retains the ordinary error policy.
            removed_fields = preparation_checks['removed_fields']
            # print(f"[DEBUG] Field purging completed. Removed fields: {removed_fields}")
            if removed_fields:
                warning(f"VALIDATION: Purged {len(removed_fields)} invalid fields: {', '.join(removed_fields)}", category="character_validation")
            
            # Validate updated data
            # print(f"[DEBUG] About to validate character data against schema")
            is_valid = preparation_checks['schema_valid']
            error_msg = preparation_checks['error_message']
            last_engine_refusal = preparation_checks.get('engine_refusal') if not is_valid else None
            last_refusal = preparation_checks.get('refusal')
            # print(f"[DEBUG] Schema validation completed. Valid: {is_valid}, Error: {error_msg}")
            
            # Update debug data with validation results
            debug_data["validation_results"] = {
                "schema_valid": is_valid,
                "error_message": error_msg if not is_valid else None,
                "removed_fields": removed_fields if removed_fields else []
            }
            
            if not is_valid:
                error(f"VALIDATION: Validation failed: {error_msg}", category="character_validation")
                if last_engine_refusal:
                    # The engine refused the amount the change stated (not
                    # enough coins, stock, slots or uses). T079 must not
                    # reinterpret the amount: a retry that sees the refusal
                    # clamps it to what the sheet holds (observed live). The
                    # DM decides what happens instead; nothing was written.
                    raise EngineRefusedChange(last_engine_refusal, last_refusal)
                bounded_failure_count += 1
                
                # Add validation error feedback to the prompt for next attempt
                if "item_subtype" in error_msg and "is not one of" in error_msg:
                    # Extract the problematic subtype
                    subtype_start = error_msg.find("'") + 1
                    subtype_end = error_msg.find("'", subtype_start)
                    invalid_subtype = error_msg[subtype_start:subtype_end] if subtype_start > 0 and subtype_end > subtype_start else "unknown"
                    
                    feedback_message = f"\n\nPREVIOUS ATTEMPT FAILED: The item_subtype '{invalid_subtype}' is not valid. Valid item_subtype values are: ['scroll', 'potion', 'wand', 'ring', 'amulet', 'cloak', 'boots', 'gloves', 'helmet', 'rod', 'staff', 'food', 'other']. For food items like trail rations, use 'food' as the item_subtype."
                    messages[-1]["content"] += feedback_message
                else:
                    # Generic validation error feedback
                    feedback_message = f"\n\nPREVIOUS ATTEMPT FAILED: {error_msg}. Please fix the validation error in your next response."
                    messages[-1]["content"] += feedback_message
                
                attempt += 1
                continue
            
            # Final repair is included in the shared preparation result.
            if not_removed:
                info(f"STOCK: not removed from {character_name}'s sheet, because it is not there or the "
                     f"change does not name it: {', '.join(not_removed)}", category="character_updates")
            
            condition_refusal = {"conditionRefusal": {
                "characterName": character_name, "hpAfter": updated_data["hitPoints"],
                "notApplied": ["condition"],
            }} if condition_unapplied else {}
            if prepare_only:
                return {
                    **condition_refusal,
                    "kind": "updateCharacterInfo",
                    "owner": character_name,
                    "role": character_role,
                    "path": character_path,
                    "before": persisted_character_data,
                    "after": updated_data,
                    "changes": changes,
                }

            # Save updated character data
            # print(f"[DEBUG] Validation passed! About to save character data to: {character_path}")
            
            # DEBUG: Log XP before saving
            if 'experience_points' in updated_data:
                print(f"DEBUG: [XP Save] About to save {character_name} with XP: {updated_data.get('experience_points')}")
            
            # Enhanced debugging for save failures
            print(f"DEBUG: [SAVE] Attempting to save {character_name} to {character_path}")
            print(f"DEBUG: [SAVE] File exists: {os.path.exists(character_path)}")
            
            # Check for lock files that might block the save
            lock_file = f"{character_path}.lock"
            if os.path.exists(lock_file):
                print(f"DEBUG: [SAVE] WARNING - Lock file exists: {lock_file}")
                try:
                    lock_age = time.time() - os.path.getmtime(lock_file)
                    print(f"DEBUG: [SAVE] Lock file age: {lock_age:.2f} seconds")
                    with open(lock_file, 'r') as f:
                        lock_pid = f.read().strip()
                        print(f"DEBUG: [SAVE] Lock held by PID: {lock_pid}")
                except Exception as e:
                    print(f"DEBUG: [SAVE] Could not read lock file: {e}")
            
            save_result = commit_character_sheet(character_path, updated_data, commit_guard=commit_guard)
            if save_result:
                primary_committed = True
                if condition_refusal:
                    # Hand back only committed facts. Queue outside the sheet lease.
                    action_context.update(condition_refusal)
            try:
                print(f"DEBUG: [SAVE] safe_write_json returned: {save_result}")
            except Exception as exc:
                if isinstance(exc, LiveProviderSuperseded) or (
                        commit_guard is None and isinstance(exc, ReadOnlySaveStop)):
                    raise
                warning(f"Save-result diagnostic failed: {exc}", category="character_updates")
            
            if save_result:
                try:
                    # print(f"[DEBUG] Character data saved successfully!")
                    info(f"SUCCESS: Successfully updated {character_name} ({character_role})!", category="character_updates")

                    # Debug HP after save
                    if 'hitPoints' in updates:
                        saved_data = safe_read_json(character_path) or {}
                        debug(f"HP_DEBUG: {character_name} - After save HP: {saved_data.get('hitPoints')}/{saved_data.get('maxHitPoints')}", category="character_updates")

                    # Update debug data with success
                    debug_data["final_outcome"] = "success"
                    debug_data["validation_results"]["ai_validator_run"] = validation_success

                    # Add to consolidated debug log
                    debug_log["updates"].append(debug_data)
                    # Keep only last 20 entries to prevent file from growing too large
                    if len(debug_log["updates"]) > 20:
                        debug_log["updates"] = debug_log["updates"][-20:]
                    safe_write_json(debug_log_file, without_stat_block_grant_proof(debug_log))
                    debug(f"Debug log updated: {debug_log_file}", category="character_updates")

                    # DEBUG: Verify XP was saved correctly
                    if 'experience_points' in updates:
                        saved_data = safe_read_json(character_path)
                        if saved_data:
                            saved_xp = saved_data.get('experience_points', 0)
                            expected_xp = updated_data.get('experience_points', 0)
                            print(f"DEBUG: [XP Verify] After save - Expected XP: {expected_xp}, Actual XP in file: {saved_xp}")
                            if saved_xp != expected_xp:
                                print(f"DEBUG: [XP Verify] WARNING: XP mismatch after save!")

                    # Log the changes with more detail for user feedback
                    changed_fields = list(updates.keys())
                    debug(f"STATE_CHANGE: Updated fields: {', '.join(changed_fields)}", category="character_updates")

                    # Provide user-friendly update notification
                    if 'equipment' in changed_fields:
                        info(f"[Character Update] {character_name}'s equipment/inventory updated", category="character_updates")
                    elif 'currency' in changed_fields:
                        info(f"[Character Update] {character_name}'s currency updated", category="character_updates")
                    else:
                        info(f"[Character Update] {character_name}'s {', '.join(changed_fields)} updated", category="character_updates")
                except Exception as exc:
                    if isinstance(exc, LiveProviderSuperseded) or (
                            commit_guard is None and isinstance(exc, ReadOnlySaveStop)):
                        raise
                    warning(f"Post-save diagnostics failed: {exc}", category="character_updates")
                
                # AI Character Validation after successful update
                try:
                    pre_validation_xp = None
                    try:
                        print(f"DEBUG: [Character Validator] Starting validation for {character_name}...")
                        pre_validation_data = safe_read_json(character_path)
                        pre_validation_xp = pre_validation_data.get('experience_points', 0) if pre_validation_data else 0
                        print(f"DEBUG: [XP Tracking] {character_name} XP BEFORE validation: {pre_validation_xp}")
                        info(f"[Character Validator] Starting smart validation for {character_name}...", category="character_validation")
                    except Exception as exc:
                        if isinstance(exc, LiveProviderSuperseded) or (
                                commit_guard is None and isinstance(exc, ReadOnlySaveStop)):
                            raise
                        warning(f"Pre-validation diagnostics failed: {exc}", category="character_validation")
                    validator = AICharacterValidator(commit_guard=commit_guard)

                    # Load character data for smart validation
                    char_data = safe_read_json(character_path)
                    if char_data:
                        # Use smart validation that checks cache first
                        validation_result = (
                            validator.validate_and_correct_character_smart_with_result(
                                char_data, before=persisted_character_data
                            )
                        )
                        validated_data = validation_result.data

                        # Save the validated data back with better error handling
                        if validation_result.changed:
                            # Ensure write completes successfully
                            write_success = safe_write_json(character_path, validated_data, commit_guard=commit_guard)
                            if write_success:
                                if validation_result.success:
                                    debug("VALIDATION: Character auto-validated with corrections (using cache where possible)...", category="character_validation")
                                else:
                                    warning(
                                        f"VALIDATION: Provider validation failed for "
                                        f"{character_name}, but deterministic repairs "
                                        f"were saved: {validation_result.error}",
                                        category="character_validation",
                                    )
                                validation_success = validation_result.success
                            else:
                                error(f"VALIDATION: Failed to write validated data for {character_name}", category="character_validation")
                                validation_success = False
                        elif not validation_result.success:
                            warning(
                                f"VALIDATION: Character validation failed for "
                                f"{character_name}: {validation_result.error}",
                                category="character_validation",
                            )
                            validation_success = False
                        else:
                            debug("VALIDATION: Character validated - no corrections needed (cache hits used)", category="character_validation")
                            validation_success = True
                    else:
                        warning("VALIDATION: Could not load character data for validation", category="character_validation")
                        validation_success = False
                    
                    # DEBUG: Check XP after validation
                    post_validation_data = safe_read_json(character_path)
                    post_validation_xp = post_validation_data.get('experience_points', 0) if post_validation_data else 0
                    print(f"DEBUG: [XP Tracking] {character_name} XP AFTER validation: {post_validation_xp}")
                    if pre_validation_xp != post_validation_xp:
                        print(f"DEBUG: [XP Tracking] WARNING: XP changed during validation! {pre_validation_xp} -> {post_validation_xp}")
                        
                except Exception as e:
                    if isinstance(e, LiveProviderSuperseded) or (
                            commit_guard is None and isinstance(e, ReadOnlySaveStop)):
                        raise
                    warning(f"VALIDATION: Character validation error", category="character_validation")
                    # Don't fail the update if validation has issues
                
                # AI Character Effects Validation after AC validation
                try:
                    effects_validator = AICharacterEffectsValidator(commit_guard=commit_guard)
                    effects_validated_data, effects_success = effects_validator.validate_character_effects_safe(character_path)
                    
                    if effects_success and effects_validator.corrections_made:
                        debug("VALIDATION: Character effects auto-validated with corrections...", category="character_validation")
                    elif effects_success:
                        debug("VALIDATION: Character effects validated - no corrections needed", category="character_validation")
                    else:
                        warning("VALIDATION: Character effects validation failed, but update completed", category="character_validation")
                        
                except Exception as e:
                    if isinstance(e, LiveProviderSuperseded) or (
                            commit_guard is None and isinstance(e, ReadOnlySaveStop)):
                        raise
                    warning(f"VALIDATION: Character effects validation error", category="character_validation")
                    # Don't fail the update if validation has issues
                
                if commit_guard is not None:
                    with commit_guard():
                        pass
                return True
            else:
                error("FAILURE: Failed to save character data", category="file_operations")
                return False
                
        except json.JSONDecodeError as e:
            last_update_error = e
            if commit_guard is not None and primary_committed:
                with commit_guard():
                    pass
                return True
            error(f"FAILURE: JSON decode error (attempt {attempt})", exception=e, category="ai_processing")
            bounded_failure_count += 1
            file_only(f"AI_CALL: Raw response: {raw_response}", category="ai_processing")
            # print(f"\n[DEBUG ERROR] JSON decode error for {character_name}")
            # print(f"Raw response that failed to parse: {raw_response}")
            # print(f"Error: {str(e)}\n")
            
            # Save the problematic response for debugging
            debug_error_file = f"debug/json_error_{character_name.replace(' ', '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            os.makedirs("debug", exist_ok=True)
            with open(debug_error_file, 'w') as f:
                f.write(f"Character: {character_name}\n")
                f.write(f"Changes requested: {changes}\n")
                f.write(f"JSON Parse Error: {str(e)}\n\n")
                f.write(f"Raw AI Response:\n{raw_response}\n\n")
                f.write(f"Clean response attempt:\n{clean_response if 'clean_response' in locals() else 'Not extracted'}\n")
            debug(f"JSON parse error details saved to: {debug_error_file}", category="character_updates")
            
        except (EngineRefusedChange, ReadOnlySaveStop):
            raise
        except Exception as e:
            if isinstance(e, LiveProviderCompletedError):
                # A deterministic provider refusal cannot heal by reissuing the
                # same request (#240); hand it to the caller with its envelope.
                error(
                    f"FAILURE: T079 provider refused {character_name} "
                    f"(deterministic, {e.http_status})",
                    category="character_updates",
                )
                raise
            if isinstance(e, LiveProviderSuperseded):
                raise
            last_update_error = e
            if primary_committed:
                # #324: the sheet holds this update; a later failure never reissues T079.
                if commit_guard is not None:
                    with commit_guard():
                        pass
                return True
            error(f"FAILURE: Error during update (attempt {attempt})", exception=e, category="character_updates")
            bounded_failure_count += 1
            if api_client.is_wall_cut(e):
                # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the bound is reached.
                bounded_failure_count = bounded_failure_limit
            
            # Update debug data with exception details
            if 'debug_data' in locals():
                debug_data["final_outcome"] = "exception"
                debug_data["exception_type"] = type(e).__name__
                debug_data["exception_message"] = str(e)
                # Add to consolidated debug log
                debug_log["updates"].append(debug_data)
                if len(debug_log["updates"]) > 100:
                    debug_log["updates"] = debug_log["updates"][-100:]
                safe_write_json(debug_log_file, without_stat_block_grant_proof(debug_log))
                debug(f"Debug log updated: {debug_log_file}", category="character_updates")
            
            # Special handling for format string errors
            if "Invalid format specifier" in str(e) or "unsupported format string" in str(e):
                error_file = f"debug/format_error_{character_name.replace(' ', '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
                os.makedirs("debug", exist_ok=True)
                with open(error_file, 'w') as f:
                    f.write(f"Format String Error Debug\n")
                    f.write(f"========================\n\n")
                    f.write(f"Character: {character_name}\n")
                    f.write(f"Changes requested: {changes}\n")
                    f.write(f"Error: {str(e)}\n")
                    f.write(f"Error type: {type(e).__name__}\n\n")
                    if 'raw_response' in locals():
                        f.write(f"Raw AI Response:\n{raw_response}\n\n")
                    if 'updates' in locals():
                        public_updates = without_stat_block_grant_proof(updates)
                        f.write(f"Parsed updates:\n{json.dumps(public_updates, indent=2)}\n\n")
                debug(f"Format string error details saved to: {error_file}", category="character_updates")
            
            # print(f"\n[DEBUG ERROR] Exception during character update for {character_name}")
            # print(f"Error type: {type(e).__name__}")
            # print(f"Error message: {str(e)}")
            # print(f"Changes requested: {changes}")
            # if 'raw_response' in locals():
            #     print(f"AI response received: {raw_response[:500]}...")
            # print(f"Stack trace will be in logs\n")
        
        attempt += 1
        time.sleep(1)
    
    if last_engine_refusal:
        raise EngineRefusedChange(last_engine_refusal, last_refusal)

    # Log failure state
    if 'debug_data' in locals():
        debug_data["final_outcome"] = "failure"
        debug_data["failure_reason"] = str(last_update_error) if last_update_error is not None else "Max attempts reached"
        # Add to consolidated debug log
        debug_log["updates"].append(debug_data)
        if len(debug_log["updates"]) > 100:
            debug_log["updates"] = debug_log["updates"][-100:]
        safe_write_json(debug_log_file, without_stat_block_grant_proof(debug_log))
        debug(f"Debug log updated: {debug_log_file}", category="character_updates")
    
    error(
        f"FAILURE: T079 answers stayed invalid for {character_name} "
        f"({bounded_failure_count} bounded failures)",
        category="character_updates",
    )
    error(f"FAILURE: Last validation error was: {error_msg if 'error_msg' in locals() else 'Unknown error'}", category="character_updates")
    return False

# Backward compatibility functions
def updatePlayerInfo(player_name, changes):
    """Backward compatibility wrapper for player updates"""
    return update_character_info(player_name, changes, character_role='player')

def updateNPCInfo(npc_name, changes):
    """Backward compatibility wrapper for NPC updates"""
    return update_character_info(npc_name, changes, character_role='npc')

# Utility functions for backup management
def list_character_backups(character_name, character_role=None):
    """
    List all available backups for a character
    
    Args:
        character_name (str): Name of the character
        character_role (str, optional): Character role, auto-detected if None
    
    Returns:
        list: List of backup file information
    """
    if character_role is None:
        character_role = detect_character_role(character_name)
    
    character_path = get_character_path(character_name, character_role)
    directory = os.path.dirname(character_path)
    base_name = os.path.basename(character_path)
    name_without_ext = os.path.splitext(base_name)[0]
    
    backups = []
    try:
        for file in os.listdir(directory):
            if file.startswith(f"{name_without_ext}.backup_") and file.endswith(".json"):
                backup_path = os.path.join(directory, file)
                mtime = os.path.getmtime(backup_path)
                backups.append({
                    'filename': file,
                    'path': backup_path,
                    'modified': datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    'size': os.path.getsize(backup_path)
                })
        
        # Sort by modification time (newest first)
        backups.sort(key=lambda x: x['modified'], reverse=True)
        
    except Exception as e:
        error(f"FAILURE: Error listing backups", exception=e, category="file_operations")
    
    return backups


def update_multiple_characters_parallel(
    character_updates_list: List[Tuple[str, str, Optional[str]]], 
    max_workers: int = 4
) -> Dict[str, bool]:
    """
    Update multiple characters in parallel using ThreadPoolExecutor.
    Reduces total processing time when updating multiple characters.
    
    Args:
        character_updates_list: List of tuples (character_name, changes, character_role)
                               character_role can be None for auto-detection
        max_workers: Maximum number of parallel threads (default 4)
    
    Returns:
        Dict mapping character names to update results (True/False)
    
    Example:
        updates = [
            ("Eirik Hearthwise", "Restore all spell slots after long rest", "player"),
            ("Ranger Thane", "Heal to full HP after long rest", "player"),
            ("Lyra Nyx", "Restore all spell slots after long rest", "player"),
            ("Thorin Ironforge", "Heal to full HP after long rest", "player")
        ]
        results = update_multiple_characters_parallel(updates)
        # All 4 characters updated simultaneously instead of sequentially
    """
    info(f"[PARALLEL UPDATE] Starting parallel update for {len(character_updates_list)} characters", 
         category="character_updates")
    start_time = time.time()
    
    results = {}
    errors = {}
    
    # Create a thread pool executor
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all character updates to the thread pool
        future_to_char = {}
        for char_name, changes, role in character_updates_list:
            future = executor.submit(
                update_character_info,
                char_name,
                changes,
                character_role=role
            )
            future_to_char[future] = char_name
            debug(f"[PARALLEL UPDATE] Submitted task for {char_name}: {changes[:50]}...", 
                  category="character_updates")
        
        # Collect results as they complete
        for future in as_completed(future_to_char):
            char_name = future_to_char[future]
            try:
                result = future.result()
                results[char_name] = result
                info(f"[PARALLEL UPDATE] Completed {char_name}: {'Success' if result else 'Failed'}", 
                     category="character_updates")
            except Exception as e:
                error_msg = f"Error updating {char_name}: {str(e)}"
                error(f"[PARALLEL UPDATE] {error_msg}", category="character_updates")
                errors[char_name] = error_msg
                results[char_name] = False
    
    elapsed = time.time() - start_time
    info(f"[PARALLEL UPDATE] Completed all updates in {elapsed:.2f} seconds", 
         category="character_updates")
    
    # Report summary
    successful = sum(1 for r in results.values() if r)
    failed = len(results) - successful
    info(f"[PARALLEL UPDATE] Summary: {successful} successful, {failed} failed", 
         category="character_updates")
    
    if errors:
        warning(f"[PARALLEL UPDATE] Errors: {list(errors.keys())}", 
                category="character_updates")
    
    return results


def update_party_parallel(changes_dict: Dict[str, str], max_workers: int = 4) -> Dict[str, bool]:
    """
    Convenience function to update all party members in parallel.
    Common use cases: party rest, area effects, XP distribution.
    
    Args:
        changes_dict: Dict mapping character names to their changes
        max_workers: Maximum number of parallel threads
    
    Returns:
        Dict mapping character names to update results
    
    Example - Party Long Rest:
        changes = {
            "Eirik Hearthwise": "Long rest: Restore all HP and spell slots",
            "Ranger Thane": "Long rest: Restore all HP",
            "Lyra Nyx": "Long rest: Restore all HP and spell slots",
            "Thorin Ironforge": "Long rest: Restore all HP"
        }
        results = update_party_parallel(changes)
    
    Example - Combat XP Distribution:
        changes = {
            "Eirik Hearthwise": "Gain 250 XP from defeating goblins",
            "Ranger Thane": "Gain 250 XP from defeating goblins",
            "Lyra Nyx": "Gain 250 XP from defeating goblins",
            "Thorin Ironforge": "Gain 250 XP from defeating goblins"
        }
        results = update_party_parallel(changes)
    """
    # Convert dict to list of tuples for parallel processing
    updates_list = [(name, change, None) for name, change in changes_dict.items()]
    return update_multiple_characters_parallel(updates_list, max_workers)


if __name__ == "__main__":
    # Test the unified system
    debug("INITIALIZATION: Testing unified character update system...", category="testing")
    
    # Test with a player character
    result = update_character_info("norn", "Add 100 experience points", character_role='player')
    debug(f"TEST: Player update result: {result}", category="testing")
    
    # Test with an NPC
    result = update_character_info("test_guard", "Increase level to 3", character_role='npc')
    debug(f"TEST: NPC update result: {result}", category="testing")
