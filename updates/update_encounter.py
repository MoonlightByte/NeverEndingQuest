# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

import json
import os
from jsonschema import validate, ValidationError
from core.ai import api_client
from core.effects.model import stat_block_grant_identity, without_stat_block_grant_proof
import config
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T081", "updates/update_encounter.py", 116)
import time
import re
import copy
# Import model configuration from config.py

# Import OpenAI usage tracking (safe - won't break if fails)
try:
    from utils.openai_usage_tracker import track_response
    USAGE_TRACKING_AVAILABLE = True
except:
    USAGE_TRACKING_AVAILABLE = False
    def track_response(r): pass
from utils.module_path_manager import ModulePathManager
from utils.enhanced_logger import debug, info, warning, error, file_only, set_script_name
from utils.transient_filesystem import raise_if_save_stopped
from utils.file_operations import safe_write_json

# Set script name for logging
set_script_name("update_encounter")

# ANSI escape codes - REMOVED per CLAUDE.md guidelines
# All color codes have been removed to prevent Windows console encoding errors

# Constants
TEMPERATURE = 0.7


def load_encounter_schema():
    with open("schemas/encounter_schema.json", "r") as schema_file:
        return json.load(schema_file)

def update_encounter(encounter_id, changes, max_retries=3):
    """Apply an encounter update and return ``(success, encounter_data)``.

    Failed updates return the original encounter snapshot so callers retain
    usable data without mistaking that truthy dictionary for success.
    """
    # Load the current encounter info and schema
    # Get current module from party tracker for consistent path resolution
    try:
        from utils.encoding_utils import safe_json_load
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    with open(f"modules/encounters/encounter_{encounter_id}.json", "r") as file:
        encounter_info = json.load(file)

    original_info = copy.deepcopy(encounter_info)  # Keep a copy of the original info
    schema = load_encounter_schema()

    for attempt in range(max_retries):
        # Each attempt starts from the persisted snapshot. A schema-rejected
        # delta must not leak into the next attempt's prompt or return value.
        encounter_info = copy.deepcopy(original_info)

        # Prepare the prompt for the AI
        public_encounter = without_stat_block_grant_proof(encounter_info)
        prompt = [
            {"role": "system", "content": """You are an assistant that updates encounter information in a 5th Edition roleplaying game. Given the current encounter information and a description of changes, you must return only the updated sections as a JSON object. Do not include unchanged fields. Your response should be a valid JSON object representing only the modified parts of the encounter data. 

Focus only on updating the monster information within the 'creatures' array. Do not modify player or NPC data.

Here's an example of a proper JSON structure for updates:

Input: The orc took 8 damage and is now bloodied.
Output: {
  "creatures": [
    {
      "name": "Orc",
      "type": "enemy",
      "currentHitPoints": 7,
      "status": "alive"
    }
  ]
}

Remember to only update monster information and leave player and NPC data unchanged."""},
            {"role": "user", "content": f"Current encounter info: {json.dumps(public_encounter)}\n\nChanges to apply: {changes}\n\nRespond with ONLY the updated JSON object representing the changed sections of the encounter data, with no additional text or explanation."}
        ]

        # Select model config per provider
        from model_config import MODEL_PROVIDER
        if MODEL_PROVIDER in ("openai", "claude"):
            encounter_config = config.ENCOUNTER_UPD_GPT52_NONE
        elif MODEL_PROVIDER == "gemini":
            encounter_config = config.ENCOUNTER_UPD_GEMINI_FLASH_LOW
        elif MODEL_PROVIDER == "lmstudio":
            encounter_config = config.ENCOUNTER_UPD_LMSTUDIO
        else:  # legacy
            encounter_config = config.ENCOUNTER_UPD_LEGACY

        # T081: fail loud (gemini-only) if response_schema is missing. Without it,
        # gemini-flash drifts to narration instead of a creatures delta and the
        # encounter update silently no-ops after retries.
        if MODEL_PROVIDER == "gemini" and encounter_config.get("response_schema") is None:
            raise RuntimeError(
                "T081 encounter update aborted: Gemini response_schema is None. "
                "Refusing to run -- Gemini-flash would emit narration and the "
                "encounter update would silently no-op."
            )

        # Get AI's response. Provider failures are an explicit failed update,
        # not an exception path that callers can accidentally treat differently.
        try:
            response = capture_and_fanout("T081", api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                messages=prompt,
                model=encounter_config["model"],
                temperature=TEMPERATURE,
                **{k: v for k, v in encounter_config.items() if k != "model"})
        except Exception as e:
            error(
                f"FAILURE: Encounter update provider call failed: {e}",
                category="encounter_updates"
            )
            return False, original_info
        
        # Track usage
        if USAGE_TRACKING_AVAILABLE:
            try:
                track_response(response)
            except:
                pass

        ai_response = response.choices[0].message.content.strip()

        # Write the raw AI response to a debug file
        os.makedirs("debug", exist_ok=True)
        with open("debug/debug_encounter_update.json", "w") as debug_file:
            json.dump({"raw_ai_response": ai_response}, debug_file, indent=2)

        debug("AI_RESPONSE: Raw AI response written to debug/debug_encounter_update.json", category="encounter_updates")

        # Remove markdown code blocks if present
        ai_response = re.sub(r'```json\n|\n```', '', ai_response)

        try:
            updates = json.loads(ai_response)

            # JSON syntax alone is not the T081 contract. The merge helper
            # requires an object, and creature deltas require named object
            # entries so they can be matched to the persisted encounter.
            if not isinstance(updates, dict):
                raise ValueError("Encounter update must be a JSON object")
            if not updates:
                raise ValueError("Encounter update must contain at least one change")

            if "creatures" in updates:
                creature_updates = updates["creatures"]
                if not isinstance(creature_updates, list):
                    raise ValueError("Encounter 'creatures' update must be a list")
                if any(
                    not isinstance(creature, dict)
                    or not isinstance(creature.get("name"), str)
                    or not creature["name"].strip()
                    for creature in creature_updates
                ):
                    raise ValueError(
                        "Each encounter creature update must be a named object"
                    )

            # Apply updates to the encounter_info
            encounter_info = update_nested_dict(encounter_info, without_stat_block_grant_proof(updates))

            # Now sync player and NPC information from their respective files
            for creature in encounter_info["creatures"]:
                if creature["type"] == "player":
                    # Import normalize_character_name for consistent naming
                    from updates.update_character_info import normalize_character_name
                    player_file = path_manager.get_character_path(normalize_character_name(creature['name']))
                    try:
                        with open(player_file, "r") as file:
                            player_data = json.load(file)
                            # Only sync combat-relevant state
                            creature["currentHitPoints"] = player_data.get("hitPoints", creature.get("currentHitPoints", 0))
                            creature["maxHitPoints"] = player_data.get("maxHitPoints", creature.get("maxHitPoints", 0))
                            creature["status"] = player_data.get("status", creature.get("status", "alive"))
                            creature["conditions"] = player_data.get("condition_affected", [])
                            # Copy armorClass if it exists in player data
                            if "armorClass" in player_data:
                                creature["armorClass"] = player_data["armorClass"]
                    except Exception as e:
                        print(f"ERROR: Failed to sync player data from {player_file}: {str(e)}")
                        
                elif creature["type"] == "npc":
                    # The NPC's own sheet: its recorded sourceRef, else its exact name
                    from updates.update_character_info import resolve_npc_sheet_id

                    matched_name = resolve_npc_sheet_id(creature['name'], encounter_info, creature)
                    if matched_name:
                        npc_file = path_manager.get_character_path(matched_name)
                        try:
                            with open(npc_file, "r") as file:
                                npc_data = json.load(file)
                                # Only sync combat-relevant state
                                creature["currentHitPoints"] = npc_data.get("hitPoints", creature.get("currentHitPoints", 0))
                                creature["maxHitPoints"] = npc_data.get("maxHitPoints", creature.get("maxHitPoints", 0))
                                # #1900 C5: a sleeper's wake effect from this fight holds the row alive.
                                from core.combat.sleeper import keep_row_status

                                if not keep_row_status(npc_data, creature, encounter_info):
                                    creature["status"] = npc_data.get("status", creature.get("status", "alive"))
                                creature["conditions"] = npc_data.get("condition_affected", [])
                                # Copy armorClass if it exists in NPC data
                                if "armorClass" in npc_data:
                                    creature["armorClass"] = npc_data["armorClass"]
                        except Exception as e:
                            print(f"ERROR: Failed to sync NPC data from {npc_file}: {str(e)}")
                    else:
                        print(f"WARNING: Could not find NPC file for '{creature['name']}' (exact names only)")

            # Normalize creature statuses before validation
            # Map invalid statuses to valid ones
            status_mapping = {
                "destroyed": "dead",
                "panicked": "alive",
                "fled": "defeated",
                "fleeing": "defeated",
                "dying": "unconscious"
            }
            
            for creature in encounter_info.get("creatures", []):
                current_status = creature.get("status", "alive")
                if current_status in status_mapping:
                    print(f"INFO: Normalizing invalid status '{current_status}' to '{status_mapping[current_status]}' for {creature.get('name', 'unknown')}")
                    creature["status"] = status_mapping[current_status]

            # Validate the public encounter contract. Schema failures can print
            # the offending object; private grant proof stays in the saved copy.
            validate(instance=without_stat_block_grant_proof(encounter_info), schema=schema)

            # If we reach here, validation was successful

            # Compare original and updated info (but don't print it)
            diff = compare_json(original_info, encounter_info)
            info(f"SUCCESS: Encounter update - PASS", category="encounter_updates")

            # Save the updated encounter info
            raise_if_save_stopped()
            # Atomic (#207): a crash mid-save keeps the previous file whole. A
            # failed save is a disk fault, not a model fault, so no retry.
            if not safe_write_json(f"modules/encounters/encounter_{encounter_id}.json", encounter_info):
                error(f"FAILURE: Encounter update could not be saved", category="encounter_updates")
                return False, original_info

            return True, encounter_info

        except json.JSONDecodeError as e:
            warning(f"VALIDATION: AI response is not valid JSON. Error: {e}. Retrying", category="encounter_updates")
        except ValidationError as e:
            print(f"ERROR: Updated info does not match the schema. Error: {e}. Retrying...")
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            warning(
                f"VALIDATION: AI response is not a valid encounter delta. "
                f"Error: {e}. Retrying",
                category="encounter_updates",
            )

        # If we've reached the maximum number of retries, return the original encounter info
        if attempt == max_retries - 1:
            error(f"FAILURE: Encounter update - FAIL", category="encounter_updates")
            return False, original_info

        # Wait for a short time before retrying
        time.sleep(1)

    # This line should never be reached, but just in case:
    return False, original_info

def _record_active_effect_skip(reason_code, **details):
    diagnostic = {"kind": "activeEffectUpdateSkipped", "reasonCode": reason_code, **details}
    file_only(json.dumps(diagnostic), category="encounter_updates", warning=True)


def _snapshot_active_effect_targets(encounter):
    """Freeze references for every existing holder before merging the response."""
    targets = {}
    holders = encounter.get("creatures")
    for holder in holders if isinstance(holders, list) else ():
        effects = holder.get("activeEffects") if isinstance(holder, dict) else None
        if isinstance(effects, list):
            targets[id(holder)] = [(effect, effect.get("effectId"), effect.get("name"))
                                   for effect in effects if isinstance(effect, dict)]
    return targets


def _merge_active_effects(effects, deltas, targets):
    if not isinstance(deltas, list) or (effects is not None and not isinstance(effects, list)):
        _record_active_effect_skip("invalid_effect_list")
        return
    for delta in deltas:
        if not isinstance(delta, dict):
            _record_active_effect_skip("invalid_effect_delta")
            continue
        by_id = "effectId" in delta
        field = "effectId" if by_id else "name"
        reference = delta.get(field)
        if not isinstance(reference, str) or not reference.strip():
            _record_active_effect_skip("invalid_effect_reference", field=field)
            continue
        matches = [effect for effect, effect_id, name in targets if reference == (effect_id if by_id else name)]
        if len(matches) != 1:
            reason = "ambiguous_effect_reference" if matches else "unknown_effect_reference"
            _record_active_effect_skip(reason, field=field, matchCount=len(matches))
            continue
        effect = matches[0]
        grant = stat_block_grant_identity(effect)
        updated = update_nested_dict(copy.deepcopy(effect), delta)
        if grant is not None and stat_block_grant_identity(updated) != grant:
            _record_active_effect_skip("changed_grant_identity", field=field)
            continue
        effect.update(updated)


def update_nested_dict(d, u, *, active_effect_targets=None):
    if active_effect_targets is None:
        active_effect_targets = _snapshot_active_effect_targets(d)
    for k, v in u.items():
        if k == "activeEffects":
            _merge_active_effects(d.get(k), v, active_effect_targets.get(id(d), ()))
        elif isinstance(v, dict):
            d[k] = update_nested_dict(d.get(k, {}), v, active_effect_targets=active_effect_targets)
        elif isinstance(v, list):
            if k not in d:
                d[k] = []
            for item in v:
                if isinstance(item, dict):
                    existing = next((i for i in d[k] if i.get('name') == item.get('name')), None)
                    if existing:
                        update_nested_dict(existing, item, active_effect_targets=active_effect_targets)
                    else:
                        d[k].append(item)
                else:
                    if item not in d[k]:
                        d[k].append(item)
        else:
            d[k] = v
    return d

def compare_json(old, new):
    diff = {}
    for key in new:
        if key not in old:
            diff[key] = new[key]
        elif old[key] != new[key]:
            if isinstance(new[key], dict):
                nested_diff = compare_json(old[key], new[key])
                if nested_diff:
                    diff[key] = nested_diff
            elif isinstance(new[key], list):
                # This is the original simpler list diffing.
                if key not in diff: # This line was problematic as diff[key] might not be a list
                    diff[key] = [] # Initialize diff[key] as a list if it's not already
                # The original code for list diffing was complex and potentially buggy.
                # A common simple approach if lists differ is just to show the new list.
                # Or, if the AI is meant to return the whole new list if it's changed, then
                # the update_nested_dict should just replace d[k] = v for lists.
                # Given the prompt, AI should return *only modified sections*.
                # If 'creatures' is returned, it's likely the new state of modified creatures.
                # For simplicity and to revert to original intent, if lists are different,
                # we can just indicate the new list.
                if old[key] != new[key]: # A simple check if lists are different
                    diff[key] = new[key] # Store the new list as the difference
            else:
                diff[key] = new[key]
    return diff