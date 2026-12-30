# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Module Generator
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

#!/usr/bin/env python3
"""
Module Generator Script
Creates module JSON files with detailed content based on schema requirements.
"""

import json
from collections import Counter
from pathlib import Path
# ============================================================================
# MODULE_GENERATOR.PY - CONTENT GENERATION LAYER - MODULES
# ============================================================================
# 
# ARCHITECTURE ROLE: Content Generation Layer - Complete Module Creation
# 
# This module implements large-scale content generation using our multi-model
# AI strategy to create complete 5th edition modules with full location hierarchies,
# character rosters, and narrative structures.
# 
# KEY RESPONSIBILITIES:
# - Generate complete module structures with multiple areas
# - Create interconnected location networks with proper connectivity
# - Generate module-appropriate NPCs, monsters, and encounters
# - Establish cohesive narrative and plot progression
# - Ensure all generated content follows schema compliance
# 
# GENERATION PIPELINE:
# Module Concept -> Area Generation -> Location Creation -> NPC/Monster
# Population -> Encounter Placement -> Plot Integration -> Validation
# 
# CONTENT COORDINATION:
# - Ensures thematic consistency across all generated content
# - Maintains proper challenge ratings and level progression
# - Creates meaningful connections between areas and characters
# - Generates appropriate treasure and item distributions
# 
# ARCHITECTURAL INTEGRATION:
# - Uses all builder modules (monster_builder, npc_builder, etc.)
# - Leverages ModulePathManager for file organization
# - Integrates with module schema validation
# - Demonstrates our "Schema-Driven Development" approach
# 
# AI STRATEGY:
# - Coordinated multi-model generation for different content types
# - Thematic consistency through shared context prompting
# - Iterative refinement with validation feedback loops
# - Modular generation allowing for partial module creation
# 
# DESIGN PATTERNS:
# - Builder Pattern: Step-by-step module construction
# - Factory Pattern: Creates appropriate content based on module theme
# - Composite Pattern: Assembles complex module hierarchies
# 
# This module showcases our approach to large-scale AI-powered content
# generation while maintaining consistency and quality standards.
# ============================================================================

if __name__ == "__main__":
    import sys

    print(
        "To build a playable adventure, run python -m core.generators.module_builder from the repository root.",
        file=sys.stderr,
    )
    raise SystemExit(2)


import copy
import os
import re
import glob
import random
from core.generators.location_prefixes import PREFIX_COUNT, location_prefix
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field
from datetime import datetime
from core.ai import api_client
import config
import jsonschema
from utils.module_path_manager import ModulePathManager
from utils.file_operations import safe_write_json as save_json_safely
from utils.enhanced_logger import debug, info, warning, error
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from utils.status_words import status_word_refusal
register_callsite("T031", "core/generators/module_generator.py", 585)

# #2011: attempts per call at this site; build_attempt_bound reads them.
T031_ATTEMPTS = 2
# The module fields, in order of dependencies; one T031 call per field not
# already given (a build gives moduleName from its spec).
MODULE_FIELD_ORDER = (
    "moduleName",
    "moduleDescription",
    "moduleMetadata",
    "moduleConflicts",
    "mainPlot.mainObjective",
    "mainPlot.antagonist",
    "mainPlot.antagonistName",
    "mainPlot.plotStages",
    "factions",
    "worldMap",
    "timelineEvents",
)
T031_FIELDS = tuple(name for name in MODULE_FIELD_ORDER if name != "moduleName")


# Location ID prefix mapping to ensure unique IDs across areas
LOCATION_PREFIX_MAP = {
    # This will be populated dynamically, but here are common patterns:
    # First area gets 'A', second gets 'B', etc.
    # Special areas can have specific prefixes
}

def registered_location_prefixes() -> set:
    """Location ID prefixes already used by the modules in the world registry"""
    from utils.encoding_utils import safe_json_load

    used_prefixes = set()
    world_registry_path = "modules/world_registry.json"

    if os.path.exists(world_registry_path):
        registry = safe_json_load(world_registry_path)
        if registry:
            # Check all areas in all modules for used location prefixes
            for area_id, area_info in registry.get('areas', {}).items():
                module_name = area_info.get('module')
                if module_name:
                    # Load the actual area file to get location IDs
                    area_path = f"modules/{module_name}/areas/{area_id}.json"
                    if os.path.exists(area_path):
                        area_data = safe_json_load(area_path)
                        if area_data and 'locations' in area_data:
                            for loc in area_data['locations']:
                                loc_id = loc.get('locationId', '')
                                if loc_id:
                                    # Extract prefix (letters before numbers)
                                    match = re.match(r'^([A-Z]+)\d+', loc_id)
                                    if match:
                                        used_prefixes.add(match.group(1))
    return used_prefixes


def get_location_prefix(area_index: int, used_prefixes=frozenset(), module_name: str = "", log=None) -> str:
    """Get the prefix for location IDs: the area index's prefix, or the next one not in used_prefixes.

    The one allocator (#646): A-Z, AA-ZZ, then AAA-ZZZ (core/generators/location_prefixes).
    When every prefix is in use it raises ValueError; there is no random fallback,
    which could repeat a prefix and gave IDs the location schema rejects.
    """
    for candidate_index in range(area_index, PREFIX_COUNT):
        prefix = location_prefix(candidate_index)
        if prefix not in used_prefixes:
            if log:
                log(f"Assigned unique location prefix '{prefix}' for area {area_index}")
            return prefix
    raise ValueError(f"every location prefix from index {area_index} is in use ({module_name or 'module'})")


def _strip_response_fence(content: str) -> str:
    """Remove one complete Markdown fence without accepting surrounding prose."""
    stripped = content.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) < 3 or lines[-1].strip() != "```":
        raise ValueError("incomplete fenced response")
    return "\n".join(lines[1:-1]).strip()


def _parse_generated_field_value(
    content: Any,
    field_path: str,
    schema_info: Dict[str, Any],
) -> Any:
    """Decode and validate one T031 dynamic field against its actual schema."""
    if not isinstance(content, str):
        raise ValueError(f"{field_path} response content must be a string")
    content = _strip_response_fence(content)
    expected_type = schema_info.get("type")

    if expected_type == "string":
        if content.startswith('"'):
            value = json.loads(content)
        else:
            try:
                decoded = json.loads(content)
            except json.JSONDecodeError:
                decoded = content
            # JSON null is the typed absent value: the schema refuses it below
            # and the retry asks again (keyword program GEN-12). Any other
            # unquoted reply is the string as written.
            value = None if decoded is None else content
    else:
        try:
            value = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{field_path} must be valid JSON for schema type {expected_type}"
            ) from exc

    if field_path == "mainPlot.plotStages" and isinstance(value, list):
        for stage in value:
            if isinstance(stage, dict):
                stage.pop("completedScenes", None)  # author-only, never from T031
                stage.pop("publicLead", None)
                stage.pop("parts", None)
                stage.pop("doneWhen", None)
                stage.pop("tells", None)
    try:
        jsonschema.validate(value, schema_info)
    except jsonschema.ValidationError as exc:
        raise ValueError(
            f"{field_path} did not match its {expected_type} schema: {exc.message}"
        ) from exc

    if isinstance(value, str):
        value = value.strip()
        if not value:
            raise ValueError(f"{field_path} must be a useful non-empty string")
    elif isinstance(value, dict) and not value:
        raise ValueError(f"{field_path} must be a useful non-empty object")
    elif isinstance(value, list) and not value and field_path != "moduleConflicts":
        raise ValueError(f"{field_path} must be a useful non-empty array")
    if field_path in _GENERATION_NAME_FIELDS:
        # D-KW-3: a NAME field never carries a status word; the retry asks again.
        refusal = status_word_refusal(value)
        if refusal:
            raise ValueError(f"{field_path}: {refusal}")
    return value

# Region fields a NEW module must carry (keyword program GEN-3/4). The schema
# lists them as optional so module data written before them stays valid;
# generation requires them here, and generate_field's retry heals a reply that
# leaves one out. The model authors them; code never guesses them from names.
_GENERATION_REQUIRED_FIELDS = {
    "worldMap": ("areaType", "climate", "terrain"),
}

# Fields that are a character's NAME (keyword program GEN-6). The builder places
# the antagonist as an NPC under this exact name; the free-text antagonist
# field stays the description.
_GENERATION_NAME_FIELDS = frozenset({"mainPlot.antagonistName"})


def _generation_field_schema(field_path: str, schema_info: Dict[str, Any]) -> Dict[str, Any]:
    """Return one T031 field schema with the generation-only required fields."""
    required = _GENERATION_REQUIRED_FIELDS.get(field_path)
    if not required:
        return schema_info
    schema = copy.deepcopy(schema_info)
    items = schema["items"]
    present = list(items.get("required", []))
    items["required"] = present + [name for name in required if name not in present]
    return schema

@dataclass
class ModulePromptGuide:
    """Detailed prompts and examples for each module field"""
    
    moduleName: str = """
    Module name should be evocative and memorable.
    Examples:
    - "Echoes of the Elemental Forge"
    - "Shadows Over Thorndale"
    - "The Last Light of Aethermoor"
    
    Format: Title case, 3-6 words typically
    Style: Fantasy-themed, hints at main conflict or theme
    """
    
    moduleDescription: str = """
    Module description should be a 1-2 sentence elevator pitch that:
    - Introduces the main conflict
    - Hints at the stakes
    - Sets the tone
    
    Example: "A group of adventurers must uncover the secrets of an ancient dwarven 
    artifact to prevent catastrophic elemental chaos."
    
    Length: 15-30 words
    Style: Active voice, present tense
    """
    
    
    moduleConflicts: str = """
    Generate 1-3 conflicts that directly affect this module's gameplay.
    Each conflict must be:
    - LOCAL or REGIONAL in scope (not world-spanning)
    - Relevant to the module's plot and NPCs
    - Something that creates gameplay opportunities
    
    Each conflict needs:
    - conflictName: Short, descriptive name
    - description: What the conflict is about
    - scope: "local" or "regional" 
    - impact: How this affects party gameplay
    
    Example:
    {
        "conflictName": "Merchant Guild Rivalry",
        "description": "Two merchant guilds compete for control of trade routes",
        "scope": "regional",
        "impact": "Creates opportunities for party to choose sides or mediate"
    }
    
    Focus on conflicts that enhance the module's themes and story.
    """
    
    
    mainPlot_mainObjective: str = """
    The ultimate goal of the module in one sentence.
    Should be:
    - Clear and specific
    - Achievable but challenging
    - Stakes should be evident
    
    Example: "Prevent the Ember Enclave from misusing the Elemental Forge"
    Format: Verb + specific goal
    """
    
    mainPlot_antagonist: str = """
    The main villain or opposing force.
    Format: Name + title/organization
    
    Examples:
    - "Rurik Emberstone, leader of the Ember Enclave"
    - "The Whispering Shadow, an ancient lich"
    - "The Crimson Hand cult"
    
    Should tie directly to the main objective
    """

    mainPlot_antagonistName: str = """
    The proper name of the villain named in mainPlot.antagonist, alone, exactly
    as the character would be listed as an NPC: no title clause, organization or
    description.

    Examples:
    - "Rurik Emberstone"
    - "The Whispering Shadow"

    A state such as wounded or corrupted belongs in a description, never in a name.
    """
    
    mainPlot_plotStages: str = """
    3-7 major module stages/acts.
    Each needs:
    - stageName: Clear identifier ("Act 1: The Awakening")
    - stageDescription: 2-3 sentences of what happens
    - requiredLevel: Appropriate character level (1-20)
    - keyNPCs: 2-4 important NPCs for this stage
    - majorEvents: 2-3 critical events/revelations
    
    Example:
    {
        "stageName": "Investigating Ember Hollow",
        "stageDescription": "Players arrive in Ember Hollow and learn about 
        the recent disturbances. They discover evidence of dark forces 
        manipulating elemental energies.",
        "requiredLevel": 1,
        "keyNPCs": ["Maera Thistledown", "Garrick Ironbelly"],
        "majorEvents": ["Meeting with village elder", "First elemental manifestation"]
    }
    
    Stages should:
    - Build in complexity
    - Have clear transitions
    - Escalate stakes
    """
    
    factions: str = """
    2-5 organizations players will interact with.
    Each needs:
    - factionName: Clear, memorable name
    - factionDescription: 2-3 sentences about goals/methods
    - alignment: Standard 9-point alignment
    - goals: 2-3 specific objectives (list)
    - keyMembers: 2-4 named NPCs (list)
    
    Include:
    - At least one potential ally
    - At least one opponent
    - Neutral parties for complexity
    
    Example:
    {
        "factionName": "Order of the Silver Flame",
        "factionDescription": "A paladin order dedicated to destroying evil. They seek to purge corruption wherever it takes root.",
        "alignment": "lawful good",
        "goals": ["Purge undead", "Protect the innocent", "Maintain order"],
        "keyMembers": ["Sir Aldric", "Lady Serana", "Brother Marcus"]
    }
    """
    
    worldMap: str = """
    Define 2-5 major regions/areas for the module.
    Each needs:
    - regionName: Evocative name
    - regionDescription: 2-3 sentences about the area
    - mapId: Unique identifier based on region initials (e.g., "BH001" for Blackwood Hollow)
    - dangerLevel: "low", "medium", "high", "extreme"
    - recommendedLevel: Character level range (e.g., 1-3)
    - areaType: "dungeon", "town", "wilderness" or "mixed" - the kind of place the region is
    - climate: the region's climate in a few words, matching the region
    - terrain: the region's ground and landscape in a few words, matching the region
    - levels: Sub-areas within the region
    
    Sub-area format:
    {
        "name": "Old Mine Entrance",
        "id": "BH001-A",
        "description": "The abandoned entrance to the mines."
    }
    
    Start with starter area (low danger) and progress to endgame
    IMPORTANT: Generate mapId from region name initials, not hardcoded examples
    """
    
    timelineEvents: str = """
    3-6 events that will occur as the module progresses.
    Each needs:
    - eventName: Clear identifier
    - eventDescription: What happens (2-3 sentences)
    - triggerCondition: What causes this event
    - impact: How it affects the world
    
    Example:
    {
        "eventName": "The Elemental Surge",
        "eventDescription": "Elemental energies across the region spike dramatically. Spontaneous manifestations begin appearing.",
        "triggerCondition": "Players complete the second plot stage",
        "impact": "Random elemental manifestations become common"
    }
    
    These create a living world that responds to player actions
    """

def validate_location_names(area_data):
    """Ensure map file and locations array use consistent names"""
    # Check map rooms vs locations
    for map_room in area_data.get("map", {}).get("rooms", []):
        room_id = map_room["id"]
        matching_location = next((loc for loc in area_data.get("locations", []) 
                                if loc["locationId"] == room_id), None)
        
        # If location exists but names differ, update map name to match location
        if matching_location and map_room["name"] != matching_location["name"]:
            map_room["name"] = matching_location["name"]
            print(f"DEBUG: [Module Generator] Updated map room {room_id} name to match location: {matching_location['name']}")

def standardize_location_ids(module_name):
    """Normalize location ID formats across all files"""
    # Mapping of old to new formats
    id_mappings = {}
    # path_manager = ModulePathManager(module_name)
    
    # Get all location IDs from area files
    for area_file in glob.glob(f"modules/{module_name}/*.json"):
        if not os.path.basename(area_file).startswith("map_") and not os.path.basename(area_file).startswith("plot_"):
            try:
                area_data = json.load(open(area_file, 'r'))
                if "locations" in area_data:
                    for location in area_data["locations"]:
                        old_id = location.get("locationId", "")
                        # Check if it's not using the R## format
                        if not re.match(r'^R\d{2}$', old_id):
                            # Create standardized ID (R01, R02, etc.)
                            new_id = f"R{len(id_mappings) + 1:02d}"
                            id_mappings[old_id] = new_id
            except json.JSONDecodeError:
                pass  # Skip invalid JSON files
    
    # If mappings found, update all references
    if id_mappings:
        for file_path in glob.glob(f"modules/{module_name}/**/*.json", recursive=True):
            update_location_references(file_path, id_mappings)

def _update_completion_ids(record, id_mappings):
    """Rewrite the location ids in a plot entry's typed completion (#1733)."""
    block = record.get("completion") or {}
    visited = block.get("visited") or []
    changed = False
    scenes = record.get("completedScenes")
    for scene in scenes if isinstance(scenes, list) else ():
        room = scene.get("locationId") if isinstance(scene, dict) else None
        if isinstance(room, str) and room in id_mappings:
            scene["locationId"] = id_mappings[room]
            changed = True
    lead = record.get("publicLead")
    ways = lead.get("waypoints") if isinstance(lead, dict) else None
    for way in ways if isinstance(ways, list) else ():
        if not isinstance(way, dict):
            continue
        room = way.get("destinationLocationId")
        if isinstance(room, str) and room in id_mappings:
            way["destinationLocationId"] = id_mappings[room]
            changed = True
        for holder, key in ((way, "publicRoad"), (way.get("after"), "visited"), (way.get("until"), "visited"),
                            (way.get("until"), "revisited")):
            rooms = holder.get(key) if isinstance(holder, dict) else None
            for i, room in enumerate(rooms if isinstance(rooms, list) else ()):
                if isinstance(room, str) and room in id_mappings:
                    rooms[i] = id_mappings[room]
                    changed = True
    for i, loc in enumerate(visited):
        if loc in id_mappings:
            visited[i] = id_mappings[loc]
            changed = True
    for item in block.get("resolved") or []:
        if item.get("locationId") in id_mappings:
            item["locationId"] = id_mappings[item["locationId"]]
            changed = True
    link = record.get("rewardOccupant")
    room = link.get("locationId") if isinstance(link, dict) else None
    if isinstance(room, str) and room in id_mappings:
        link["locationId"] = id_mappings[room]
        changed = True
    return changed


def update_location_references(file_path, id_mappings):
    """Update all location ID references in a file"""
    try:
        with open(file_path, 'r') as file:
            data = json.load(file)
        
        # Check if data is modified
        modified = False
        
        # Process different file types differently
        if "locations" in data:
            # This is an area file
            for location in data["locations"]:
                if location.get("locationId") in id_mappings:
                    location["locationId"] = id_mappings[location["locationId"]]
                    modified = True
                for lead in (location.get("typedFacts") or {}).get("leads") or []:
                    if lead.get("destinationLocationId") in id_mappings:
                        lead["destinationLocationId"] = id_mappings[lead["destinationLocationId"]]
                        modified = True
            
            # Update map data if present
            if "map" in data and "rooms" in data["map"]:
                for room in data["map"]["rooms"]:
                    if room.get("id") in id_mappings:
                        room["id"] = id_mappings[room["id"]]
                        modified = True
        
        # Handle plot files
        if "plotPoints" in data:
            for plot_point in data["plotPoints"]:
                if plot_point.get("location") in id_mappings:
                    plot_point["location"] = id_mappings[plot_point["location"]]
                    modified = True
                modified = _update_completion_ids(plot_point, id_mappings) or modified
                    
                # Update side quests
                if "sideQuests" in plot_point:
                    for side_quest in plot_point["sideQuests"]:
                        modified = _update_completion_ids(side_quest, id_mappings) or modified
                        if "involvedLocations" in side_quest:
                            for i, loc in enumerate(side_quest["involvedLocations"]):
                                if loc in id_mappings:
                                    side_quest["involvedLocations"][i] = id_mappings[loc]
                                    modified = True
        
        # Handle party tracker
        if "worldConditions" in data:
            if data["worldConditions"].get("currentLocationId") in id_mappings:
                data["worldConditions"]["currentLocationId"] = id_mappings[data["worldConditions"]["currentLocationId"]]
                modified = True
        
        # Save if modified
        if modified:
            save_json_safely(file_path, data)
            print(f"DEBUG: [Module Generator] Updated location references in {file_path}")
    
    except (json.JSONDecodeError, IOError):
        pass  # Skip invalid or inaccessible files

def ensure_module_path_manager_usage(module_name):
    """Validate and fix file paths to use ModulePathManager patterns"""
    path_manager = ModulePathManager(module_name)
    file_paths = {
        "area": lambda area_id: path_manager.get_area_path(area_id),
        "map": lambda area_id: path_manager.get_map_path(area_id),
        "plot": lambda area_id: path_manager.get_plot_path(area_id),
        "player": lambda player_name: path_manager.get_character_path(player_name),
        "npc": lambda npc_name: path_manager.get_character_path(npc_name)
    }
    
    modified_files = []
    
    # Process Python files to ensure they use ModulePathManager
    for py_file in glob.glob("*.py"):
        try:
            with open(py_file, 'r') as f:
                content = f.read()
            
            # Check for direct file access patterns
            area_pattern = re.compile(r'(["\'])([A-Z]{2}\d{3})\.json(["\'])')
            map_pattern = re.compile(r'(["\'])map_([A-Z]{2}\d{3})\.json(["\'])')
            plot_pattern = re.compile(r'(["\'])plot_([A-Z]{2}\d{3})\.json(["\'])')
            
            # Skip files that already use ModulePathManager
            if "ModulePathManager" in content and "get_area_path" in content:
                continue
                
            # Look for direct file references without path manager
            if (area_pattern.search(content) or map_pattern.search(content) or 
                plot_pattern.search(content)):
                modified_files.append(py_file)
                print(f"DEBUG: [Module Generator] WARNING: {py_file} should use ModulePathManager for file paths.")
        except IOError:
            pass
    
    return modified_files

def validate_module_structure(module_name):
    """Validate the structure of a module and return any issues"""
    issues = []
    # Ensure module name uses underscores for directory path
    module_name_safe = module_name.replace(" ", "_")
    module_dir = f"modules/{module_name_safe}"
    
    # Check for required directories
    for required_dir in ["npcs", "monsters"]:
        if not os.path.exists(f"{module_dir}/{required_dir}"):
            issues.append(f"Missing required directory: {required_dir}")
    
    # Check area files
    area_files = []
    for file in os.listdir(module_dir):
        if file.endswith(".json") and not file.startswith("map_") and not file.startswith("plot_"):
            if file != f"{module_name.replace(' ', '_')}_module.json" and file != "party_tracker.json":
                area_files.append(file)
    
    if not area_files:
        issues.append("No area files found")
    
    # Check each area file
    for area_file in area_files:
        try:
            with open(f"{module_dir}/{area_file}", "r") as f:
                area_data = json.load(f)
                
            # Check required fields
            for required_field in ["areaId", "areaName", "locations"]:
                if required_field not in area_data:
                    issues.append(f"Area file {area_file} missing required field: {required_field}")
            
            # Check locations
            if "locations" in area_data and not area_data["locations"]:
                issues.append(f"Area file {area_file} has empty locations array")
            
            # Check for corresponding map file
            area_id = area_data.get("areaId", "")
            if area_id and not os.path.exists(f"{module_dir}/map_{area_id}.json"):
                issues.append(f"Missing map file for area: {area_id}")
            
            # Individual plot files no longer used - centralized module_plot.json handles all plots
            # Validation removed for individual plot files
                
        except json.JSONDecodeError:
            issues.append(f"Invalid JSON in area file: {area_file}")
        except FileNotFoundError:
            issues.append(f"Could not open area file: {area_file}")
    
    return issues

def location_declaration_schema(*, include_item_links=False):
    """Build generation-only wire shapes from the published row schemas."""
    from core.validation.module_hazards import SCHEMA

    published = json.loads(SCHEMA.read_bytes())["properties"]
    hazards, puzzles = published["hazards"], published["puzzles"]
    hazards["description"] = (
        "One row per local hazard whose authored check deals damage on failure. "
        "Use an empty array when none qualifies."
    )
    hazard = hazards["items"]["properties"]
    hazard["check"]["properties"]["stats"]["items"]["type"] = "string"
    damage = hazard["failureDamage"]["properties"]["damageType"]
    damage["type"] = ["string", "null"]
    damage["enum"].append(None)
    puzzle = puzzles["items"]
    puzzle.pop("oneOf")
    puzzle["properties"].pop("solvedWhen", None)  # Authored only. Keep the T026 contract unchanged.
    reward = puzzle["properties"].pop("rewardOccupant")
    tier = puzzle["properties"]["xpTier"]
    tier["type"] = ["string", "null"]
    tier["enum"].append(None)
    puzzle["properties"]["rewardSlot"] = {
        "type": ["object", "null"],
        "properties": {
            "kind": {"type": "string", "enum": ["monster", "npc"]},
            "index": {"type": "integer", "minimum": 0},
            "resolution": dict(reward["properties"]["resolution"], type="string"),
        },
        "required": ["kind", "index", "resolution"],
        "additionalProperties": False,
    }
    if include_item_links:
        puzzle["properties"]["rewardItemKey"] = {"type": ["string", "null"]}
    # Match the constraint subset already used by T026. The shared published
    # row validator still enforces these limits on the accepted reply.
    for properties in (hazard, puzzle["properties"]):
        for key in ("id", "locationId", "label"):
            properties[key].pop("minLength", None)
            properties[key].pop("maxLength", None)
    hazard["check"]["properties"]["stats"].pop("uniqueItems")
    for key in ("count", "sides"):
        hazard["failureDamage"]["properties"][key].pop("maximum")
    return {"puzzles": puzzles, "hazards": hazards}


# T026, after the complete room brief and after strict schema conversion.
PLACEMENT_WORDS = (
    "\n\nReport each lootPlacements row from the finished room without changing it. "
    "Set shown to open, given, reward, checked (roll required), hidden (ordinary search reveals it in place) or other. "
    "For hidden items give holderRef (zero-based index in that room's existing features) and answer beforeRemoval: "
    "what does opening, moving or reaching into the hiding place set off before the item is removed? "
    "Use nothing or something. A consequence of removal alone is outside this question. "
    "Use null for inapplicable, unclear or conflicting answers."
)


def add_placement_schema(schema):
    slot = schema["properties"]["lootPlacements"]["items"]
    slot["properties"]["placement"] = {
        "type": "object",
        "properties": {
            "shown": {"type": "string", "enum": ["open", "given", "reward", "checked", "hidden", "other"]},
            "holderRef": {"type": ["integer", "null"], "minimum": 0},
            "beforeRemoval": {"type": ["string", "null"], "enum": ["nothing", "something", None]},
        },
        "required": ["shown", "holderRef", "beforeRemoval"],
        "additionalProperties": False,
    }
    slot["required"].append("placement")


def location_loot_schema():
    """Optional typed loot fields in the T026 envelope only."""
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "module_items_schema.json"
    definitions = json.loads(schema_path.read_bytes())["properties"]["items"]
    properties = definitions["items"]["properties"]
    # #2394 W: module weapons are authored by hand; the creator keeps the three kinds.
    properties["kind"]["enum"] = [kind for kind in properties["kind"]["enum"] if kind != "weapon"]
    for key in ("weaponBase", "magicBonus"):
        properties.pop(key, None)
    definitions["items"].pop("allOf", None)
    properties["name"].pop("minLength", None)
    properties["equipment"]["type"] = ["string", "null"]
    # heal-items1: typed healing dice, or null; the catalog loader enforces the bounds.
    properties["heal"].pop("description", None)
    for key in ("count", "bonus"):
        properties["heal"]["properties"][key].pop("maximum", None)
    properties["heal"]["properties"]["sides"] = {"type": "integer", "minimum": 4}
    definitions["items"]["required"] = sorted(properties)
    placements = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "locationId": {"type": "string"},
                "itemKey": dict(properties["itemKey"]),
                "quantity": {"type": "integer", "minimum": 1},
                "lootTableIndex": {"type": "integer", "minimum": 0},
            },
            "required": ["locationId", "itemKey", "quantity", "lootTableIndex"],
            "additionalProperties": False,
        },
    }
    return {"itemDefinitions": definitions, "lootPlacements": placements}


def _declaration_warning(area_id, diagnostic, *, dropped=True):
    suffix = "; entry left out" if dropped else ""
    warning(f"MODULE_DECLARATION: {area_id}: {diagnostic}{suffix}",
            category="module_creation")


def _capture_puzzle_reward(slot, location):
    fields = {"monster": "monsters", "npc": "npcs"}
    if (not isinstance(slot, dict) or set(slot) != {"kind", "index", "resolution"}
            or not isinstance(slot["kind"], str) or type(slot["index"]) is not int):
        return None
    field = fields.get(slot["kind"])
    if field is None:
        return None
    roster = location.get(field) or []
    index = slot["index"]
    if not 0 <= index < len(roster):
        return None
    entry = roster[index]
    if (not isinstance(entry, dict) or not isinstance(entry.get("name"), str)
            or not entry["name"].strip() or roster.count(entry) != 1):
        return None
    return {"field": field, "entry": copy.deepcopy(entry), "resolution": slot["resolution"]}


def _fallback_puzzle_reward(packet, row, area_id, reason):
    from core.validation.module_hazards import validate_entries

    tier = packet.get("fallbackXpTier")
    puzzle_id = row.get("id")
    if tier is not None:
        independent = dict(row, xpTier=tier)
        independent.pop("rewardOccupant", None)
        valid, _ = validate_entries([independent], "puzzles", {row.get("locationId")})
        if valid:
            _declaration_warning(area_id, f"{puzzle_id!r}: {reason}; kept independent xpTier",
                                 dropped=False)
            return independent
    _declaration_warning(area_id, f"{puzzle_id!r}: {reason}")
    return None


_LOCATION_TEXT_FIELDS = ("description", "dmInstructions")


def _location_text(location):
    return {key: location.get(key) for key in _LOCATION_TEXT_FIELDS}


def remember_reward_claims(keys, reply):
    """Record even a discarded T026 puzzle before narrowing the answer."""
    rows = reply.get("puzzles", [])
    if not isinstance(rows, list):
        keys.add(None)
        return
    for row in rows:
        if not isinstance(row, dict):
            keys.add(None)
        elif row.get("rewardItemKey") is not None:
            key = row["rewardItemKey"]
            keys.add(key if isinstance(key, str) and key.strip() else None)


def capture_location_declarations(area_id, locations, declarations, replaced=(), *, allow_placement=False,
                                  earlier_rewards=()):
    """Validate the T026 sidecar against the accepted stubs and roster slots."""
    from core.validation.module_hazards import validate_entries

    indexed = {loc["locationId"]: (index, loc) for index, loc in enumerate(locations)}
    exclusions = None
    if allow_placement:
        try:
            exclusions = _find_exclusions(declarations, declarations.get("lootPlacements", []), indexed)
        except (KeyError, TypeError, AttributeError):
            pass  # A malformed claim cannot invalidate the ordinary batch.
    captured = []
    if allow_placement or earlier_rewards:
        keys = set(earlier_rewards)
        remember_reward_claims(keys, declarations)
        if keys:
            # This packet must survive even when no room or unit survives.
            captured.append(dict(kind="findClaims", keys=None if None in keys else sorted(keys)))
    for kind in ("hazards", "puzzles"):
        rows = declarations.get(kind, [])
        if not isinstance(rows, list):
            _declaration_warning(area_id, f"{kind} must be an array")
            continue
        ids = Counter(row["id"] for row in rows
                      if isinstance(row, dict) and isinstance(row.get("id"), str))
        for index, original in enumerate(rows):
            defect = f"{kind}[{index}]"
            if (not isinstance(original, dict)
                    or not isinstance(original.get("id"), str)):
                _declaration_warning(area_id, f"{defect}: invalid row")
                continue
            if ids[original["id"]] > 1:
                _declaration_warning(area_id, f"{defect}: duplicate id {original['id']!r}")
                continue
            if any(not isinstance(original.get(key), str) or not original[key].isascii()
                   for key in ("id", "locationId", "label")):
                _declaration_warning(area_id, f"{defect}: id, locationId and label must be ASCII text")
                continue
            row = dict(original)
            item_key = row.pop("rewardItemKey", None) if kind == "puzzles" else None
            row = copy.deepcopy(row)
            location_id = row.get("locationId")
            if not isinstance(location_id, str) or location_id not in indexed:
                _declaration_warning(area_id, f"{defect}: unknown batch location")
                continue
            if location_id in replaced:
                _declaration_warning(area_id, f"{defect}: location content was repaired")
                continue
            loc_index, location = indexed[location_id]
            packet = {"kind": kind, "row": row, "locationIndex": loc_index,
                      "authoredText": _location_text(location)}
            if item_key is not None:
                from core.validation.module_items import valid_item_key

                if valid_item_key(item_key):
                    packet["rewardItemKey"] = item_key
                else:
                    # Keep only a tentative identifier until the accepted catalog and
                    # the puzzle's own placement are known. Never amend the row.
                    candidate = (item_key.lower().replace("-", "_")
                                 if isinstance(item_key, str) and item_key.isascii() else None)
                    if valid_item_key(candidate) and row.get("rewardSlot") is None:
                        packet["rewardItemCandidate"] = candidate
                    else:
                        # A slot can fall back to independent XP. Remember its
                        # competing claim without making it an award candidate.
                        if valid_item_key(candidate):
                            packet["rewardItemClaim"] = candidate
                        packet["invalidRewardItemKey"] = True
                        _puzzle_item_advisory(area_id, row["id"], "invalid item key")
            advisory = None
            if kind == "hazards":
                pool = row.get("failureDamage")
                if isinstance(pool, dict) and pool.get("damageType") is None:
                    pool.pop("damageType", None)
            else:
                slot = row.pop("rewardSlot", None)
                tier = row.pop("xpTier", None)
                if "rewardOccupant" in row or (tier is None and slot is None):
                    _declaration_warning(area_id, f"{defect}: missing or invalid generation reward form")
                    continue
                if slot is not None:
                    reward = _capture_puzzle_reward(slot, location)
                    if reward is not None:
                        candidate = dict(row, rewardOccupant={"id": "slot", "resolution": reward["resolution"]})
                        linked, _ = validate_entries([candidate], kind, indexed, generation=True)
                        if linked:
                            packet["reward"] = reward
                            if tier is not None:
                                independent, _ = validate_entries([dict(row, xpTier=tier)], kind, indexed,
                                                                  generation=True)
                                # Pricing and canonical identity are available only
                                # after the roster and its sheets have been written.
                                packet["fallbackXpTier"] = tier if independent else None
                            captured.append(packet)
                            continue
                    if tier is None:
                        _declaration_warning(area_id, f"{defect}: invalid reward slot")
                        continue
                    advisory = f"{defect}: invalid reward slot; kept independent xpTier"
                row["xpTier"] = tier
            valid, diagnostics = validate_entries([row], kind, indexed, generation=True)
            if valid:
                if advisory:
                    _declaration_warning(area_id, advisory, dropped=False)
                captured.append(packet)
            else:
                _declaration_warning(area_id, f"{defect}: {diagnostics[0]}")
    try:
        batch = _capture_typed_loot(indexed, declarations, replaced, allow_placement, exclusions)
        if batch is not None:
            batch = _without_core_rules_items(area_id, batch)
        if batch is not None:
            captured.append(batch)
    except Exception as exc:
        _reject_typed_loot(area_id, exc, "typed_loot_capture_failed")
    return captured


def _loot_advisory(scope, code, reference):
    _declaration_warning(scope, f"typed loot {code}: {reference}")


def _reject_typed_loot(area_id, exc, default):
    issue = exc.args if type(exc) is ValueError and len(exc.args) == 2 else (default, type(exc).__name__)
    _loot_advisory(area_id, *issue)


def _loot_slot(location, slot):
    table = location.get("lootTable")
    return (isinstance(table, list) and type(slot) is int and 0 <= slot < len(table)
            and isinstance(table[slot], str) and bool(table[slot].strip()))


def _find_exclusions(declarations, placements, indexed):
    """Read original T026 rows, even those the ordinary decoder will discard."""
    sites, claimed = set(), set()
    for kind in ("puzzles", "hazards"):
        rows = declarations.get(kind, [])
        if not isinstance(rows, list):
            return None
        for row in rows:
            site = row["locationId"]
            if site not in indexed:
                return None
            sites.add(site)
            key = row.get("rewardItemKey")
            if key is not None:
                units = [slot for slot in placements if slot["itemKey"] == key]
                if len(units) != 1 or units[0]["locationId"] != site or units[0]["quantity"] != 1:
                    return None
                claimed.add(key)
    return sites, claimed


def _exclude_items(slots, claimed):
    # Removing private evidence is monotonic across rounds. Never remove stock.
    for slot in slots:
        if "discovery" in slot and (claimed is None or slot["row"]["itemKey"] in claimed):
            slot.pop("discovery", None)


def _stock_slots(sidecar):
    if not isinstance(sidecar, dict):
        return []
    return [p for packets in sidecar.values() if isinstance(packets, list)
            for batch in packets if isinstance(batch, dict) and batch.get("kind") == "typedLoot"
            and isinstance(batch.get("placements"), list) for p in batch["placements"] if isinstance(p, dict)]


class FindBindings:
    """Keep the actual T134 bindings even if a repair replaces the entire answer."""

    def __init__(self):
        self.keys = set()
        self.pending = set()
        self.bound = {}
        self.uncertain = False

    def start_round(self):
        # A subsequent newThing cannot account for a discarded alias.
        if self.pending:
            self.uncertain = True
        self.pending.clear()

    def bind(self, raw, key):
        self.pending.discard(raw)
        if not key or self.bound.setdefault(raw, key) != key:
            self.uncertain = True
        self.keys.update((raw, key))

    def apply(self, sidecar):
        _exclude_items(_stock_slots(sidecar), None if self.uncertain or self.pending else self.keys)


def exclude_deed_claims(sidecar, answers, bindings=None):
    """Before T134 filtering, withdraw only private evidence, never stock."""
    slots = _stock_slots(sidecar)
    if not any("discovery" in p for p in slots):
        return
    if bindings is not None:
        bindings.start_round()
    claimed, referenced = set(), set()
    try:
        counts = Counter(p["row"]["itemKey"] for p in slots)
        sites = {p["row"]["itemKey"]: p["row"]["locationId"] for p in slots}
        for answer in answers:
            if answer is None:
                continue
            for quest in answer["quests"]:
                for deed in quest["deeds"]:
                    for field in ("needs", "handedOver", "found"):
                        keys = deed.get(field, [])
                        if not isinstance(keys, list):
                            raise ValueError
                        # Needing an item elsewhere or finding it here is a goal,
                        # not evidence of a second way to obtain it.
                        referenced.update(keys)
                        if field == "handedOver":
                            claimed.update(keys)
                        elif field == "found":
                            claimed.update(key for key in keys if sites.get(key) != deed.get("locationId"))
                    if deed.get("newThing") is not None:
                        key = deed["newThing"]["itemKey"]
                        if not isinstance(key, str) or not key.strip():
                            raise ValueError
                        if bindings is not None:
                            if key in bindings.pending:
                                raise ValueError  # Two definitions cannot establish a unique alias.
                            bindings.pending.add(key)
                        # A new thing can resolve to existing stock at this very site.
                        counts.setdefault(key, 1)
                        claimed.add(key)
        if any(counts[key] != 1 for key in referenced | claimed):
            claimed = None
    except (KeyError, TypeError, AttributeError, ValueError):
        claimed = None
    if bindings is not None and claimed is not None:
        bindings.keys.update(claimed)
    _exclude_items(slots, claimed)


def _room_has_check(room):
    facts = room.get("typedFacts", {})
    return (room.get("dcChecks") != [] or room.get("traps", []) != []
            or bool(facts.get("locks"))
            or any(row.get("check") is not None for k in ("readables", "leads") for row in facts.get(k, [])))


def _ordinary_hiding_place(record, room):
    if not isinstance(record, dict) or set(record) != {"shown", "holderRef", "beforeRemoval"}:
        return False
    index, features = record["holderRef"], room.get("features")
    if (record["shown"] != "hidden" or record["beforeRemoval"] != "nothing"
            or _room_has_check(room) or not isinstance(features, list)
            or type(index) is not int or not 0 <= index < len(features)):
        return False
    holder = features[index]
    return isinstance(holder, dict) and all(isinstance(holder.get(k), str) and holder[k].strip()
                                            for k in ("name", "description"))


def _capture_typed_loot(indexed, declarations, replaced, allow_placement, exclusions):
    from core.generators.location_generator import _location_stub_ids
    from core.validation.module_items import flat_item_definition, loot_row_issue, valid_item_key

    definitions = declarations.get("itemDefinitions", [])
    placements = declarations.get("lootPlacements", [])
    if not isinstance(definitions, list) or not all(map(flat_item_definition, definitions)):
        raise ValueError("invalid_item_definition", "itemDefinitions")
    if not isinstance(placements, list):
        raise ValueError("invalid_placement_list", "lootPlacements")
    if not definitions and not placements:
        return None
    definition_keys = [row.get("itemKey") for row in definitions]
    if not all(map(valid_item_key, definition_keys)):
        raise ValueError("invalid_item_definition", "itemDefinitions")
    defined = set(definition_keys)
    if len(defined) != len(definition_keys):
        raise ValueError("duplicate_item_key", "itemDefinitions")
    packets, slots, room_keys = [], set(), {}
    holders = Counter()
    for original in placements:
        # Optional evidence is never part of the ordinary stock decoder.
        row = dict(original) if isinstance(original, dict) else {}
        evidence = row.pop("placement", None) if allow_placement else None
        if set(row) != {"locationId", "itemKey", "quantity", "lootTableIndex"}:
            raise ValueError("invalid_placement", "lootPlacements")
        try:
            loc_id, = _location_stub_ids([row])
        except ValueError as exc:
            raise ValueError("invalid_location_id", "lootPlacements") from exc
        if loc_id not in indexed or loc_id in replaced:
            raise ValueError("stale_location", loc_id)
        index, location = indexed[loc_id]
        slot = row["lootTableIndex"]
        if not _loot_slot(location, slot):
            raise ValueError("invalid_fallback_slot", loc_id)
        item = {"itemKey": row["itemKey"], "quantity": row["quantity"]}
        counts = room_keys.setdefault(loc_id, Counter())
        issue = loot_row_issue(item, defined, counts)
        if issue or counts[item["itemKey"]]:
            raise ValueError(issue or "duplicate_loot_key", loc_id)
        if (loc_id, slot) in slots:
            raise ValueError("duplicate_fallback_slot", loc_id)
        slots.add((loc_id, slot))
        counts[item["itemKey"]] += 1
        packet = {"row": row, "locationIndex": index,
                  "fallback": location["lootTable"][slot], "authoredText": _location_text(location)}
        if isinstance(evidence, dict) and type(evidence.get("holderRef")) is int:
            holders[loc_id, evidence["holderRef"]] += 1
        if exclusions and loc_id not in exclusions[0] and item["itemKey"] not in exclusions[1]:
            try:
                if _ordinary_hiding_place(evidence, location):
                    packet["discovery"] = dict(record=dict(evidence), features=copy.deepcopy(location["features"]),
                                               itemKey=item["itemKey"])
            except (KeyError, TypeError, AttributeError):
                pass
        packets.append(packet)
    for packet in packets:
        source = packet.get("discovery")
        if source and holders[packet["row"]["locationId"], source["record"]["holderRef"]] != 1:
            del packet["discovery"]
    return {"kind": "typedLoot", "definitions": [dict(row) for row in definitions], "placements": packets}


def _without_core_rules_items(area_id, batch):
    """#2394: a typed find whose name is a core-rules catalog item's name is not made a
    module item. The catalog's own name comparison decides (acquisition.find_entry: the
    typed name field, exact, then one case-insensitive match); no other words are read.
    Its definition and placement are left out, so its lootTable entry stays as prose,
    with one advisory per item. The rest of the batch is kept."""
    from core.nql.acquisition import find_entry

    core = {}
    for row in batch["definitions"]:
        catalog_entry, _ = find_entry(row.get("name"))
        if catalog_entry is not None:
            core[row["itemKey"]] = catalog_entry.get("id")
    if not core:
        return batch
    for key in sorted(core):
        _declaration_warning(area_id, "typed loot core_rules_item: %s is %s, kept in lootTable" % (key, core[key]),
                             dropped=False)
    definitions = [row for row in batch["definitions"] if row["itemKey"] not in core]
    placements = [packet for packet in batch["placements"] if packet["row"]["itemKey"] not in core]
    if not definitions and not placements:
        return None
    return dict(batch, definitions=definitions, placements=placements)


def _contains_whitespace_delimited_text(original, final):
    if not isinstance(original, str) or not isinstance(final, str):
        return False
    original = original.strip()
    if not original:
        return False
    start = final.find(original)
    while start != -1:
        end = start + len(original)
        if (start == 0 or final[start - 1].isspace()) and (end == len(final) or final[end].isspace()):
            return True
        start = final.find(original, start + 1)
    return False


def _location_text_survives(authored, final):
    return isinstance(authored, dict) and all(
        _contains_whitespace_delimited_text(authored.get(key), final.get(key))
        for key in _LOCATION_TEXT_FIELDS
    )


def _loot_slot_survives(packet, location):
    slot = packet["row"].get("lootTableIndex")
    authored = packet.get("authoredText")
    return (_loot_slot(location, slot) and location["lootTable"][slot] == packet["fallback"]
            and isinstance(authored, dict) and all(
                isinstance(authored.get(key), str) and (
                    authored[key] == location.get(key)
                    or _contains_whitespace_delimited_text(authored[key], location.get(key))
                ) for key in _LOCATION_TEXT_FIELDS
            ))


def _location_declaration_rows(sidecar, areas):
    """Yield only packets that still address the same accepted location."""
    if not isinstance(sidecar, dict):
        _declaration_warning("checkpoint", "invalid declaration sidecar")
        return
    for area_id, packets in sidecar.items():
        if not isinstance(packets, list):
            _declaration_warning(area_id, "invalid declaration packet list")
            continue
        locations = areas.get(area_id) or []
        for packet in packets:
            if isinstance(packet, dict) and packet.get("kind") == "findClaims":
                yield area_id, packet
                continue
            if isinstance(packet, dict) and packet.get("kind") == "typedLoot":
                try:
                    if any(not _loot_room_matches(row, locations, row["row"]["locationId"])
                           for row in packet["placements"]):
                        raise ValueError("stale_fallback", area_id)
                except Exception as exc:
                    _reject_typed_loot(area_id, exc, "typed_loot_capture_failed")
                else:
                    yield area_id, packet
                continue
            row = packet.get("row") if isinstance(packet, dict) else None
            index = packet.get("locationIndex") if isinstance(packet, dict) else None
            if (not isinstance(row, dict) or packet.get("kind") not in ("hazards", "puzzles")
                    or type(index) is not int or not 0 <= index < len(locations)
                    or locations[index]["locationId"] != row.get("locationId")):
                _declaration_warning(area_id, "declaration has no surviving location")
                continue
            location = locations[index]
            if "authoredText" not in packet:
                # Older fill checkpoints still have the original accepted room.
                packet = dict(packet, authoredText=_location_text(location))
            reward = packet.get("reward")
            if reward is not None and _declaration_roster_entry(reward, location) is None:
                independent = _fallback_puzzle_reward(packet, row, area_id, "reward occurrence changed")
                if independent is None:
                    continue
                packet = dict(packet, row=independent)
                packet.pop("reward")
                packet.pop("fallbackXpTier", None)
            yield area_id, packet


def _declaration_roster_entry(reward, location):
    if not isinstance(reward, dict) or reward.get("field") not in ("monsters", "npcs"):
        return None
    matches = [entry for entry in location.get(reward["field"]) or []
               if entry == reward.get("entry")]
    return matches[0] if len(matches) == 1 else None


def retain_location_declarations(sidecar, areas):
    """Recheck area and roster identities after restoration or NPC repair."""
    by_area = {area["areaId"]: area["locations"] for area in areas}
    result = {}
    for area_id, packet in _location_declaration_rows(sidecar, by_area):
        result.setdefault(area_id, []).append(packet)
    return result


# The most that one puzzle pays in an area below this level (#2577). The engine pays a size the same at every level:
# a "milestone" is 1100 XP, and a new hero who has 900 is level 3.
SMALL_AREA_BELOW = 5
SMALL_AREA_PUZZLE = "major"


def _sized_puzzle(row, level):
    """The row of a puzzle, not larger than an area of this level allows. One that is paid as its foe has no size."""
    from core.nql.event_xp import PUZZLE_CR

    if type(level) is int and level >= SMALL_AREA_BELOW or PUZZLE_CR.get(row.get("xpTier"), 0) <= PUZZLE_CR[SMALL_AREA_PUZZLE]:
        return row
    return dict(row, xpTier=SMALL_AREA_PUZZLE)


def publish_location_declarations(path, module, declaration, sidecar, normalization, *, write_declaration=False,
                                  resolve_candidates=True):
    """Resolve generated rows against the final version of the authored world."""
    from core.validation.module_hazards import validate_entries, validate_puzzle_rewards
    from utils.roster_conversion import Game, seeds

    if not sidecar or not any(p["kind"] != "findClaims" for packets in sidecar.values() for p in packets):
        return
    # A casting variant must recompute the suffixes from its own final beings.
    for kind in ("puzzles", "hazards", "puzzleRewardItems"):
        declaration.pop(kind, None)
    if normalization is None:
        _declaration_warning(module, "publication location remap unavailable")
        return
    path = Path(path)
    try:
        final = _creator_roster(path)
    except (OSError, ValueError, TypeError, KeyError):
        _declaration_warning(module, "publication roster unavailable")
        return
    final_ids = {location["locationId"] for locations in final.values() for location in locations}
    levels = _creator_levels(path)
    subjects = {}
    masters = {}
    if any("reward" in packet for packets in sidecar.values() for packet in packets):
        try:
            game = Game(path, [module], paths={module: path}, tracker={}, declarations={module: declaration})
            subjects = {seed.id: seed for seed in seeds(game, [])}
            masters = game.masters[module]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            _declaration_warning(module, "publication occupant roster unavailable")
    rows = {"puzzles": [], "hazards": []}
    dual_rewards = {}
    item_links = []
    for area_id, packets in sidecar.items():
        for packet in packets:
            if packet["kind"] not in rows:
                continue
            row = dict(packet["row"])
            final_area, loc_id = area_id, row["locationId"]
            for remap in normalization:
                final_area = remap.get(final_area, final_area)
                loc_id = remap.get(loc_id, loc_id)
            locations = final.get(final_area) or []
            index = packet["locationIndex"]
            if index >= len(locations) or locations[index]["locationId"] != loc_id:
                _declaration_warning(area_id, f"{row['id']!r}: publication location did not resolve")
                continue
            # Later stages can add guidance. Only the original T026 fields
            # matter here, and both must survive whole in the published room.
            if not _location_text_survives(packet.get("authoredText"), locations[index]):
                _declaration_warning(area_id, f"{row['id']!r}: location content was repaired")
                continue
            row["locationId"] = loc_id
            reward = packet.get("reward")
            if reward is not None:
                master = masters.get(loc_id)
                entry = _declaration_roster_entry(reward, master[1]) if master else None
                seeds_at_slot = [seed for seed in subjects.values()
                                 if seed.loc == loc_id and seed.entry is entry]
                if len(seeds_at_slot) != 1:
                    row = _fallback_puzzle_reward(packet, row, area_id, "publication reward did not resolve")
                    if row is None:
                        continue
                else:
                    row["rewardOccupant"] = {
                        "id": seeds_at_slot[0].id.rsplit("/", 1)[1], "resolution": reward["resolution"],
                    }
                    if "fallbackXpTier" in packet:
                        dual_rewards[row["id"]] = packet
            rows[packet["kind"]].append(row)
            for field in ("rewardItemKey", "rewardItemCandidate", "rewardItemClaim"):
                if field in packet and (field == "rewardItemKey" or resolve_candidates):
                    item_links.append((area_id, loc_id, row["id"], packet[field], field))
                    break
    for kind, entries in rows.items():
        entries, diagnostics = validate_entries(entries, kind, final_ids)
        for diagnostic in diagnostics:
            _declaration_warning(module, diagnostic)
        if kind == "puzzles":
            eligible, reward_diagnostics = validate_puzzle_rewards(path, module, entries, subjects)
            for diagnostic in reward_diagnostics:
                _declaration_warning(module, diagnostic, dropped=False)
            eligible_ids = {row["id"] for row in eligible}
            reconciled = []
            for row in entries:
                packet = dual_rewards.get(row["id"]) if "rewardOccupant" in row else None
                if row["id"] in eligible_ids:
                    if packet is not None:
                        _declaration_warning(module, f"{row['id']!r}: both reward forms supplied; kept linked reward",
                                             dropped=False)
                    reconciled.append(row)
                elif packet is not None:
                    independent = _fallback_puzzle_reward(packet, row, module, "linked reward is ineligible")
                    if independent is not None:
                        reconciled.append(independent)
            entries = [_sized_puzzle(row, levels.get(row["locationId"])) for row in reconciled]
        if entries:
            declaration[kind] = list(entries)
    return _publish_typed_loot(path, module, sidecar, normalization, declaration, item_links, write_declaration)


def _puzzle_item_advisory(area_id, puzzle_id, reason):
    _declaration_warning(area_id, f"puzzle item link for {puzzle_id!r}: {reason}", dropped=False)


def _select_puzzle_item_links(declaration, requests, has_item):
    from core.validation.module_items import valid_item_key

    local = {(row["id"], row["locationId"]) for row in declaration.get("puzzles", [])
             if "rewardOccupant" not in row}
    # Reserve exact requests before the old collision check. A tentative link
    # must be the only surviving claim, even when another room lacks stock.
    claims = Counter(key for _, place, pid, key, _ in requests
                     if (pid, place) in local and valid_item_key(key))
    eligible = []
    for area_id, location, puzzle_id, key, field in requests:
        if field == "rewardItemClaim":
            continue  # Counted above only if the puzzle ended up independent.
        if (puzzle_id, location) not in local:
            _puzzle_item_advisory(area_id, puzzle_id, "local standalone puzzle did not survive")
        elif field == "rewardItemCandidate" and claims[key] != 1:
            _puzzle_item_advisory(area_id, puzzle_id, "multiple puzzles name this reward")
        elif not valid_item_key(key) or not has_item(area_id, location, puzzle_id, key):
            _puzzle_item_advisory(area_id, puzzle_id, "no single typed reward in the puzzle room from this batch")
        else:
            eligible.append((area_id, puzzle_id, key))
    counts = Counter(key for _, _, key in eligible)
    links = {}
    for area_id, puzzle_id, key in eligible:
        if counts[key] > 1:
            _puzzle_item_advisory(area_id, puzzle_id, "multiple puzzles name this reward")
        else:
            links[puzzle_id] = key
    return links


def _puzzle_item_links(module, declaration, requests, has_item):
    if not requests:
        return {}
    try:
        return _select_puzzle_item_links(declaration, requests, has_item)
    except Exception as exc:
        _declaration_warning(module, f"puzzle item links left out: {type(exc).__name__}", dropped=False)
        return {}


def _loot_room_matches(packet, rooms, loc_id):
    from core.generators.location_generator import _location_stub_ids

    try:
        _location_stub_ids([{"locationId": loc_id}])
    except ValueError:
        return False
    index = packet["locationIndex"]
    return (0 <= index < len(rooms) and rooms[index].get("locationId") == loc_id
            and _loot_slot_survives(packet, rooms[index]))


def _typed_loot_changes(master, data, area_id, placements, normalization):
    live = master.with_name(master.name[:-len("_BU.json")] + ".json")
    changes = {master: copy.deepcopy(data)}
    try:
        changes[live] = json.loads(live.read_bytes())
    except FileNotFoundError:
        pass
    grouped = {}
    for packet in placements:
        row = packet["row"]
        loc_id = row["locationId"]
        for remap in normalization:
            loc_id = remap.get(loc_id, loc_id)
        for document in changes.values():
            if (document["areaId"] != area_id
                    or not _loot_room_matches(packet, document["locations"], loc_id)):
                raise ValueError("stale_fallback", loc_id)
            room = document["locations"][packet["locationIndex"]]
            if room.get("lootItems"):
                raise ValueError("existing_typed_loot", loc_id)
        grouped.setdefault(packet["locationIndex"], []).append(row)
    used, typed_rooms = set(), {}
    for index, rows in grouped.items():
        slots = {row["lootTableIndex"] for row in rows}
        items = [{"itemKey": row["itemKey"], "quantity": row["quantity"]} for row in rows]
        used.update(item["itemKey"] for item in items)
        typed_rooms[data["locations"][index]["locationId"]] = items
        for document in changes.values():
            room = document["locations"][index]
            room["lootItems"] = items
            # The model's index selects the prose line, even if it names the wrong one.
            # Checking that the text describes the item would require interpreting prose.
            room["lootTable"] = [entry for slot, entry in enumerate(room["lootTable"]) if slot not in slots]
    return changes, used, typed_rooms


def _write_typed_loot(changes, directory, declaration_path):
    """Apply the optional slice in a private build candidate, or restore its bytes."""
    from tempfile import TemporaryDirectory

    from utils.transient_filesystem import ReadOnlySaveStop

    with TemporaryDirectory(dir=directory, prefix=".typed-loot-") as folder:
        staging = Path(folder)
        staged = []
        for index, (target, document) in enumerate(changes.items()):
            before, after = staging / f"{index}.old", staging / f"{index}.new"
            try:
                original = target.read_bytes()
            except FileNotFoundError:
                before = None
            else:
                before.write_bytes(original)
            with after.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(document, stream, indent=2, ensure_ascii=target != declaration_path)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            staged.append((target, before, after))
        applied = []
        try:
            for target, before, after in staged:
                os.replace(after, target)
                applied.append((target, before))
        except Exception:
            for target, before in reversed(applied):
                try:
                    if before is None:
                        target.unlink()
                    else:
                        os.replace(before, target)
                except Exception as exc:
                    # An unavailable filesystem cannot safely promote this candidate.
                    raise ReadOnlySaveStop(target) from exc
            raise


def _publish_typed_loot(path, module, sidecar, normalization, declaration, requests, write_declaration):
    from core.validation.module_items import PACK_FILE
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        pack_path = path / PACK_FILE
        if not write_declaration or pack_path.exists():
            # Revalidation can change only the in-memory declaration. The caller
            # owns its verdict and any subsequent declaration write.
            if requests and pack_path.is_file():
                _retain_committed_puzzle_item_links(path, module, declaration, requests)
            return False
        return _stage_typed_loot(path, module, sidecar, normalization, declaration, requests, pack_path)
    except ReadOnlySaveStop:
        # A failed filesystem rollback must prevent promotion of a partial candidate.
        raise
    except OSError as exc:
        _loot_advisory(module, "typed_loot_write_failed", type(exc).__name__)
    except Exception as exc:
        _loot_advisory(module, "invalid_typed_loot_data", type(exc).__name__)


def _retain_committed_puzzle_item_links(path, module, declaration, requests):
    from core.validation.module_hazards import DECLARATION

    base = json.loads((path / DECLARATION).read_bytes())
    base_links = base.get("puzzleRewardItems", {})
    current = {row["id"]: row for row in declaration.get("puzzles", [])}
    committed = {(row["id"], row["locationId"], base_links[row["id"]])
                 for row in base.get("puzzles", [])
                 if row["id"] in base_links and current.get(row["id"]) == row}
    links = _puzzle_item_links(module, declaration, requests,
                               lambda _, location, puzzle_id, key: (puzzle_id, location, key) in committed)
    if links:
        declaration["puzzleRewardItems"] = links


def item_pack(module):
    """The empty list of things of a created module."""
    from hashlib import sha256

    namespace = "creator_" + sha256(module.casefold().encode("utf-8")).hexdigest()[:24]
    return {"format": "neq-module-items", "version": 1, "namespace": namespace, "items": []}


def _stage_typed_loot(path, module, sidecar, normalization, declaration, requests, pack_path):
    from core.nql import item_catalog
    from core.validation.module_hazards import DECLARATION
    from core.validation.module_items import accepted_items, item_keys, pack_namespaces

    batches = [(area_id, packet) for area_id, packets in sidecar.items()
               for packet in packets if packet["kind"] == "typedLoot"]
    if not batches:
        _puzzle_item_links(module, declaration, requests, lambda *_: False)
        return False
    pack = item_pack(module)
    namespace = pack["namespace"]
    if namespace in pack_namespaces(Path("modules"), except_directory=path):
        for area_id, _ in batches:
            _loot_advisory(area_id, "namespace_collision", namespace)
        _puzzle_item_links(module, declaration, requests, lambda *_: False)
        return False
    masters = {}
    for master in sorted((path / "areas").glob("*_BU.json")):
        data = json.loads(master.read_bytes())
        masters[data["areaId"]] = (master, data)
    accepted = []
    for area_id, batch in batches:
        try:
            final_area = area_id
            for remap in normalization:
                final_area = remap.get(final_area, final_area)
            if final_area not in masters:
                raise ValueError("unknown_final_location", final_area)
            definitions = batch["definitions"]
            for row in definitions:
                # heal-items1: dice out of bounds, or on an item that is not a
                # consumable, are left out (the item stays, without healing).
                if row.get("heal") is not None and (
                        row.get("consumable") is not True or row.get("kind") != "consumable"
                        or item_catalog.heal_dice(row["heal"]) is None):
                    _loot_advisory(area_id, "invalid_heal", row.get("itemKey"))
                    row["heal"] = None
            _, issues = accepted_items(dict(pack, items=definitions), pack_path)
            if issues:
                raise ValueError(*issues[0])
            files, used, rooms = {}, set(), {}
            if batch["placements"]:
                master, data = masters[final_area]
                files, used, rooms = _typed_loot_changes(master, data, final_area, batch["placements"], normalization)
            accepted.append((area_id, definitions, files, used, rooms))
        except Exception as exc:
            _reject_typed_loot(area_id, exc, "invalid_typed_loot_data")

    file_counts = Counter(file for _, _, files, _, _ in accepted for file in files)
    overlap = {area_id for area_id, _, files, _, _ in accepted if any(file_counts[file] > 1 for file in files)}
    key_counts = item_keys(row for area_id, definitions, _, _, _ in accepted if area_id not in overlap
                           for row in definitions)
    changes, typed_rooms = {}, {}
    for area_id, definitions, files, used, rooms in accepted:
        if area_id in overlap:
            _loot_advisory(area_id, "duplicate_loot_area", area_id)
            continue
        duplicate = next((row["itemKey"] for row in definitions if key_counts[row["itemKey"]] > 1), None)
        if duplicate is not None:
            _loot_advisory(area_id, "duplicate_item_key", duplicate)
        else:
            changes.update(files)
            pack["items"].extend(row for row in definitions if row["itemKey"] in used)
            typed_rooms.update(((area_id, location), items) for location, items in rooms.items())

    def local_reward(area_id, location, _puzzle_id, key):
        rows = [row for row in typed_rooms.get((area_id, location), []) if row["itemKey"] == key]
        return len(rows) == 1 and type(rows[0]["quantity"]) is int and rows[0]["quantity"] == 1

    links = _puzzle_item_links(module, declaration, requests, local_reward)
    if not changes:
        return False
    declaration_path = path / DECLARATION
    changes[pack_path] = pack
    changes[declaration_path] = dict(declaration, puzzleRewardItems=links) if links else declaration
    _write_typed_loot(changes, path, declaration_path)
    if links:
        declaration["puzzleRewardItems"] = links
    return True


def _distinct_appearances(folder, identity_decisions, normalization):
    """Bind validated T104 namesakes to individual master slots after ID changes."""
    final = None
    for decision in identity_decisions:
        if decision["classification"] != "distinct_people_same_label":
            continue
        if final is None:
            final = _creator_roster(folder)
        for row in decision["occurrences"]:
            area, place = row["areaId"], row["locationId"]
            for remap in normalization or ():
                area, place = remap.get(area, area), remap.get(place, place)
            rooms = final.get(area, ())
            index = row["locationIndex"]
            if not 0 <= index < len(rooms) or rooms[index]["locationId"] != place:
                continue
            names = [(npc.get("name") or "").strip() for npc in rooms[index].get("npcs") or ()]
            if names.count(row["name"]) == 1:
                yield place, row["name"]


def unlinked_appearances(folder, module, identity_decisions=(), normalization=()):
    """Report only the occurrences neither joined nor known to be distinct."""
    from utils import roster_conversion

    game = roster_conversion.Game(folder, [module], paths={module: folder}, tracker={})
    distinct = set(_distinct_appearances(folder, identity_decisions, normalization))
    for name, places, loose in roster_conversion.undeclared_repeats(game, module):
        unknown = [place for place in loose if (place, name) not in distinct]
        if unknown:
            yield dict(code="unlinkedNpcName", name=name, locations=places, unlinked=unknown)


def puzzle_losses(folder, location_declarations, normalization):
    """Only compare retained T026 records to the final declaration. Room text
    cannot establish that a second puzzle or a separate bypass was intended."""
    from utils.roster_conversion import DECLARATION

    path = folder / DECLARATION
    if not location_declarations or normalization is None or not path.is_file():
        return
    final = json.loads(path.read_bytes())
    puzzles = {(row["id"], row["locationId"]): row for row in final.get("puzzles", [])}
    links = final.get("puzzleRewardItems", {})
    for packets in location_declarations.values():
        for packet in packets:
            if packet["kind"] != "puzzles":
                continue
            row = packet["row"]
            key, place = row["id"], row["locationId"]
            for remap in normalization:
                place = remap.get(place, place)
            published = puzzles.get((key, place))
            if published is None:
                yield dict(code="lostPuzzle", puzzleId=key, locationId=place)
                continue
            if packet.get("reward") and not published.get("rewardOccupant"):
                yield dict(code="lostPuzzleOccupant", puzzleId=key, locationId=place)
            requested = packet.get("rewardItemKey", packet.get("rewardItemCandidate"))
            if packet.get("invalidRewardItemKey") or (requested is not None and requested != links.get(key)):
                yield dict(code="lostPuzzleItem", puzzleId=key, locationId=place)


def _declared_search_stock(adv, catalog, units):
    """Only credit a complete, unambiguous list of ordinary single finds."""
    rows = adv.declaration.get("searchFinds")
    if (not isinstance(rows, list) or not rows or adv.declaration.get("format") != "neq-module-declaration"
            or type(adv.declaration.get("version")) is not int or adv.declaration["version"] != 1):
        return set()
    # The search reader rejects the whole list if a row is invalid.
    # Validate against its schema when installed alongside this detector.
    from core.validation.module_hazards import _validators

    try:
        validator, _ = _validators("searchFinds")
    except KeyError:
        # Earlier releases have no search extension. Recognize only the
        # minimal preview form, never infer access from checked rows.
        if any(not isinstance(row, dict)
               or set(row) - {"locationId", "catalogId", "taken", "concealment"}
               or row.get("concealment") != {} for row in rows):
            return set()
    else:
        if not validator.is_valid(dict(format=adv.declaration.get("format"),
                                       version=adv.declaration.get("version"), searchFinds=rows)):
            return set()
    local, places, keys = set(), set(), set()
    for row in rows:
        if (not isinstance(row.get("locationId"), str) or not isinstance(row.get("catalogId"), str)
                or type(row.get("taken", False)) is not bool):
            return set()
        if row["concealment"]:
            continue
        place = row.get("locationId")
        key = catalog.get(row.get("catalogId"))
        if not key or place in places or key in keys or (place, key) not in units:
            return set()
        local.add((place, key))
        places.add(place)
        keys.add(key)
    return local


def _search_candidates(folder, sidecar, normalization, rooms, pack, needed, catalog):
    """Rebind stock to its original room and holding feature after the default maker finishes."""
    definitions = {item["itemKey"]: item for item in pack["items"]}
    stock = Counter(row["itemKey"] for area in rooms.values() for room in area
                    for row in room.get("lootItems", []))
    batches = [(area, batch) for area, packets in sidecar.items() for batch in packets
               if batch["kind"] == "typedLoot"]
    claims = Counter(p["row"]["itemKey"] for _, batch in batches for p in batch["placements"])
    for area, batch in batches:
        # As in the trial, do not grant new access from a batch with a lost puzzle or reward.
        if any(puzzle_losses(folder, {area: sidecar[area]}, normalization)):
            continue
        for packet in batch["placements"]:
            source = packet.get("discovery")
            if not source:
                continue
            row = packet["row"]
            key, place, final_area = row["itemKey"], row["locationId"], area
            for remap in normalization:
                final_area = remap.get(final_area, final_area)
                place = remap.get(place, place)
            if (key != source.get("itemKey") or (place, key) not in needed or key not in catalog or claims[key] != 1 or stock[key] != 1
                    or definitions[key] not in batch["definitions"]
                    or type(row["quantity"]) is not int or row["quantity"] != 1):
                continue
            index = packet["locationIndex"]
            locations = rooms.get(final_area, [])
            if type(index) is not int or not 0 <= index < len(locations):
                continue
            room = locations[index]
            if (room["locationId"] != place or room["features"] != source["features"]
                    or not _ordinary_hiding_place(source["record"], room)
                    or _location_text(room) != packet["authoredText"] or not room["dmInstructions"].strip()
                    or {"itemKey": key, "quantity": 1} not in room["lootItems"]):
                continue
            yield dict(locationId=place, catalogId=catalog[key]["id"], concealment={}, taken=False)


def _unique_find_namespace(folder, namespace):
    """The ordinary stock preflight skips unreadable packs. Finds require certainty."""
    from core.nql import item_catalog
    from core.validation.module_items import PACK_FILE

    # Atomic publication uses modules/<private directory>/<final name>.
    root = folder.parent
    if root.name != "modules":
        root = root.parent if root.parent.name == "modules" else Path("modules").absolute()
    for neighbor in root.iterdir():
        if neighbor == folder:
            continue
        path = neighbor / PACK_FILE
        try:
            path.stat()
        except (FileNotFoundError, NotADirectoryError):
            if path.is_symlink():
                return False
            continue
        try:
            pack = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return False
        result = item_catalog._module_entries(pack, str(path), None)
        if result[0] != "ok" or result[1] == namespace:
            return False
    return True


def publish_search_finds(folder, module, sidecar, normalization):
    """Only on the final private candidate. Never in the quest preview or a repair."""
    if not sidecar or normalization is None or not any(
            "discovery" in p for packets in sidecar.values() for batch in packets
            if batch["kind"] == "typedLoot" for p in batch["placements"]):
        return
    from core.generators.quest_writer import Adventure
    from core.managers import search_here
    from core.nql import item_catalog
    from core.validation import module_items
    from utils import quest_parts
    from utils.build_inputs import build_story_first
    from utils.roster_conversion import DECLARATION

    # Do not revive placement evidence in a resumed story-first workspace.
    if build_story_first():
        return
    folder = folder.absolute()
    path = folder / DECLARATION
    doc = json.loads(path.read_bytes())
    if "searchFinds" in doc or doc.get("module") != module or module != folder.name:
        return
    # A final deed can also come from a pre-existing plot or a resumed build.
    goals = {}
    parts = quest_parts.declared(Adventure(folder).plot)
    for group in parts.values():
        for part in group.values():
            for key in quest_parts.ways(part).get("found", ()):
                goals.setdefault(key, set()).add(part.get("locationId"))
    needed = {(place, key) for place, key, uses in _stock_without_discovery(folder)
              if "handedOver" not in uses and (key not in goals or goals[key] == {place})}
    pack_path = folder / module_items.PACK_FILE
    pack = json.loads(pack_path.read_bytes())
    valid, issues = module_items.accepted_items(pack, pack_path)
    if issues or not needed or not _unique_find_namespace(folder, pack["namespace"]):
        return
    entries = item_catalog._module_entries(pack, str(pack_path), None)[2]
    rewards = set(doc.get("puzzleRewardItems", {}).values())
    catalog = {row["itemKey"]: row for row in entries if row["itemKey"] in valid}
    # Reward claims are module-wide, including other areas with no stock.
    # Resolve the same identifier variant as the reward writer, never a name.
    for packets in sidecar.values():
        for packet in packets:
            if packet["kind"] != "findClaims":
                continue
            if not packet.get("keys"):
                return
            for raw in packet["keys"]:
                key = raw if module_items.valid_item_key(raw) else raw.lower().replace("-", "_")
                if not raw.isascii() or key not in catalog:
                    return
                rewards.update((raw, key))
    available = {key: entry for key, entry in catalog.items() if key not in rewards}
    rooms = _creator_roster(folder)
    rows = list(_search_candidates(folder, sidecar, normalization, rooms, pack, needed, available))
    blocked = {record["locationId"] for kind in ("puzzles", "hazards") for record in doc.get(kind, [])}
    blocked.update(check["locationId"] for group in parts.values()
                   for part in group.values() for check in quest_parts.ways(part).get("checks", []))
    counts = Counter(row["locationId"] for row in rows)
    rows = [row for row in rows if counts[row["locationId"]] == 1 and row["locationId"] not in blocked]
    if not rows:
        return

    # The installed catalog cannot see a private candidate. Feed the reader
    # its accepted pack and reject any divergent played copy, including new checks.
    masters = {room["locationId"]: room for area in rooms.values() for room in area}

    def resolve(room):
        raw = room["lootItems"]
        keys = module_items.item_keys(raw)
        if room != masters[room["locationId"]] or any(module_items.loot_row_issue(v, valid, keys) for v in raw):
            return [], False
        return [dict(catalogId=catalog[v["itemKey"]]["id"], name=catalog[v["itemKey"]]["name"],
                     authored=v["quantity"]) for v in raw], True

    candidate = dict(doc, searchFinds=rows)
    expected = {row["locationId"]: row["catalogId"] for row in rows}
    found = search_here.read_declared_finds(folder, candidate, resolve)
    if {place: row["catalogId"] for place, row in found.items()} == expected:
        _write_typed_loot({path: candidate}, folder, path)


# The optional T026 follow-up sees only final, numbered rooms. Its response
# cannot edit the room writer's output, the catalog, routes or difficulty.
_DOOR_SYSTEM = (
    "Identify the two faces of each physical door from the supplied options only. "
    "Choose the opposite face in both directions or none when uncertain. Adjacency or equal DCs alone do not identify a door. "
    "For each offered method check both rooms, including dcChecks. Give the check reference when a row governs that method, otherwise none. "
    "Choose the plain ability only for an ordinary check. A named skill, including Dexterity (Sleight of Hand), is skill even if its ability and DC match. "
    "Use conditional for another requirement or cost, and unclear for doubt. Do not change the room or supply DCs."
)
_DOOR_STATS = {"force": "check:strength", "pick": "check:dexterity"}


def _door_packet(rooms, hidden, items):
    fields = ("locationId", "name", "connectivity", "description", "accessibility",
              "dmInstructions", "features", "dcChecks")
    labels = {}
    for item in items:
        for literal in (item["name"], "Key: " + item["name"]):
            labels.setdefault(literal, []).append(item["itemKey"])
    rows, refs, faces, roads = [], {}, {}, {}
    for i, room in enumerate(rooms):
        loc = room["locationId"]
        roads[loc] = room["connectivity"]
        row = {k: room[k] for k in fields if k in room}
        row["doors"] = [dict(doorIndex=j, **door) for j, door in enumerate(room.get("doors", []))]
        rows.append(row)
        checks = room.get("dcChecks")
        for j in range(len(checks) if isinstance(checks, list) else 0):
            refs[f"R{i}_{j}"] = dict(locationId=loc, dcCheckIndex=j)
        for door in row["doors"]:
            if (door.get("type") not in ("regular", "heavy") or door.get("locked") is not True
                    or door.get("trapped") is not False or door.get("trap") != "" or not door["name"].strip()):
                continue
            keys = [None] if door["keyname"] == "" else labels.get(door["keyname"], [])
            methods = [m for m, field in (("force", "breakDC"), ("pick", "lockDC"))
                       if type(door[field]) is int and door[field] > 0]
            if len(keys) == 1 and methods:
                faces[f"F{len(faces)+1}"] = dict(locationId=loc, doorIndex=door["doorIndex"],
                                                itemKey=keys[0], methods=methods)
    secret = {(h["from"], h["to"]) for h in hidden}
    options = {}
    for ref, face in faces.items():
        x = face["locationId"]
        opposites = []
        for other, candidate in faces.items():
            y = candidate["locationId"]
            if (x != y and face["itemKey"] == candidate["itemKey"]
                    and roads[x].count(y) == roads[y].count(x) == 1
                    and (x, y) not in secret and (y, x) not in secret):
                opposites.append(other)
        if opposites:
            options[ref] = dict(face, opposites=opposites)
    catalog = [{k: item[k] for k in ("itemKey", "name", "description")} for item in items]
    return dict(rooms=rows, hiddenWays=hidden, catalog=catalog, checkRefs=refs, options=options)


def _door_schema(packet):
    def obj(fields):
        return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)

    def enum(*choices):
        return dict(type="string", enum=list(choices))

    options = packet["options"]
    if not options:
        return obj({"result": enum("noEligibleFaces")})
    fields = {}
    for ref, face in options.items():
        sites = {options[f]["locationId"] for f in [ref, *face["opposites"]]}
        refs = [key for key, check in packet["checkRefs"].items() if check["locationId"] in sites]
        choices = dict(opposite=enum("none", *face["opposites"]))
        for method in face["methods"]:
            choices[method] = obj(dict(checkRef=enum("none", *refs),
                                       choice=enum(_DOOR_STATS[method], "skill", "conditional", "unclear")))
        fields[ref] = obj(choices)
    return obj(fields)


def _ask_door_faces(packet, schema):
    from model_config import resolve_callsite_config
    from utils.build_inputs import build_provider
    from utils.capture.live_provider_call import BuildProviderScope, get_live_provider_scope
    from utils.openai_usage_tracker import provisional_module_request

    provider = build_provider()
    if provider != "openai":
        return None
    # Publication is serial. Do not attempt a claim at the build ceiling:
    # even a refused claim there stops publication.
    scope = get_live_provider_scope()
    if isinstance(scope, BuildProviderScope) and scope.provider_generations >= scope.bound:
        return None
    messages = [dict(role="system", content=_DOOR_SYSTEM),
                dict(role="user", content=json.dumps(packet, ensure_ascii=True, separators=(",", ":")))]
    form = dict(type="json_schema", name="door_pairs", schema=schema, strict=True)
    with provisional_module_request():
        response = capture_and_fanout(
            "T026", api_client.create_completion, messages=messages, response_format=form,
            _request_provider=provider, _single_attempt=True, require_terminal=True, temperature=None,
            **resolve_callsite_config("T026", provider))
    if len(response.choices) != 1:
        return None
    choice = response.choices[0]
    if (getattr(choice, "finish_reason", None) != "stop" or getattr(choice.message, "refusal", None)
            or getattr(response, "incomplete_reason", None)):
        return None

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate door answer key")
        return result

    return json.loads(choice.message.content, object_pairs_hook=unique)


def _door_inventory(folder):
    """Only the game's two direct area roots, including legacy duplicates."""
    from core.managers import check_doors
    from utils.completed_scenes import _direct
    from utils.module_path_manager import ModulePathManager

    # The private candidate has not been renamed into modules/<name> yet.
    paths = ModulePathManager(folder.name)
    paths.module_dir = str(folder)
    areas = _direct(folder, "areas")
    masters, playable = {}, {}
    for parent in (areas, folder):
        if not check_doors._present(parent):
            continue
        for path in sorted(parent.iterdir()):
            if path.suffix.lower() != ".json":
                continue
            doc = check_doors._read(_direct(parent, path.name))
            # Root metadata includes a module_context location dictionary.
            # Only a room list can supply endpoints to either game reader.
            if parent == folder and (not isinstance(doc, dict) or not isinstance(doc.get("locations"), list)):
                continue
            area = doc["areaId"]
            rows = doc["locations"]
            if not isinstance(area, str) or not area or not isinstance(rows, list):
                raise ValueError("invalid area identity")
            master = path.name.endswith("_BU.json")
            if path.name != area + ("_BU.json" if master else ".json"):
                raise ValueError("area filename disagreement")
            if master and parent == folder and path.name.startswith(("module_", "map_", "party_")):
                raise ValueError("not a door master")
            files = masters if master else playable
            alternate = folder if parent == areas else areas
            if area in files or check_doors._present(_direct(alternate, path.name)):
                raise ValueError("duplicate area file")
            if not master and Path(paths.get_area_path(area)) != path:
                raise ValueError("area resolution disagreement")
            files[area] = rows

    def index(files):
        locations = {}
        for area, rows in files.items():
            for room in rows:
                loc = room["locationId"]
                if not isinstance(loc, str) or not loc or loc in locations:
                    raise ValueError("ambiguous area endpoint")
                locations[loc] = (area, room)
        return locations

    return masters, index(masters), index(playable)


def _door_copy_blocks(folder, area, rows):
    """Re-resolve both copies by area and location ID against the frozen packet."""
    def signature(room):
        # Preserve JSON types (true is not 1), field presence and slot order.
        fields = ("doors", "dcChecks", "connectivity", "traps", "typedFacts")
        return json.dumps({k: room[k] for k in fields if k in room}, sort_keys=True)

    try:
        _, masters, played = _door_inventory(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {r["locationId"]: ("roomCopyMismatch",) for r in rows}

    blocked = {}
    for room in rows:
        loc = room["locationId"]
        copies = [index.get(loc) for index in (masters, played)]
        if any(copy is None or copy[0] != area or signature(copy[1]) != signature(room) for copy in copies):
            reasons = ["roomCopyMismatch"]
            if room.get("dcChecks") != [] or any(copy and copy[1].get("dcChecks") != [] for copy in copies):
                reasons.append("endpointDcChecks")
            blocked[loc] = tuple(reasons)
    return blocked


def _door_blocks(packet, mismatches):
    # A room check has no typed link to its door. Only an explicitly empty
    # list rules out a governing skill, even when both votes say "none".
    blocked = {r["locationId"]: ("endpointDcChecks",) for r in packet["rooms"] if r.get("dcChecks") != []}
    blocked.update(mismatches)
    return blocked


def _door_reasons(blocked, sites):
    reasons = sorted({reason for loc in sites for reason in blocked.get(loc, ())})
    return reasons[0] if len(reasons) == 1 else tuple(reasons)


def _door_call_needed(packet, issues, mismatches=()):
    # Keep every option in a mixed area: the full vote detects competing locks.
    options = packet["options"]
    blocked = _door_blocks(packet, mismatches)
    needed = False
    for face in options.values():
        loc = face["locationId"]
        others = [options[other]["locationId"] for other in face["opposites"]]
        if loc not in blocked and any(other not in blocked for other in others):
            needed = True
            continue
        sites = [loc] if loc in blocked else others
        issues[loc, face["doorIndex"]] = _door_reasons(blocked, sites)
    return needed


def _door_candidates(packet, schema, answer, area_index, catalog, issues, mismatches=()):
    """Check the whole vote before dropping any method or counting usable edges."""
    options = packet["options"]
    if not options or not jsonschema.Draft7Validator(schema).is_valid(answer):
        return []
    # The engine remembers one state per road. Even a vote that later fails
    # method checks claims its road. An unassigned lock has no typed road.
    hidden_sites = {loc for way in packet["hiddenWays"] for loc in (way["from"], way["to"])}
    unassigned = {(room["locationId"], door["doorIndex"])
                  for room in packet["rooms"] for door in room["doors"]
                  if door["locked"] is True and not (
                      door["type"] in ("secret", "hidden") and room["locationId"] in hidden_sites)}
    edges = Counter()
    votes = []
    for ref, face in options.items():
        other = answer[ref]["opposite"]
        if other == "none":
            continue
        if answer[other]["opposite"] != ref:
            return []
        unassigned.discard((face["locationId"], face["doorIndex"]))
        if ref > other:
            continue
        edge = frozenset((face["locationId"], options[other]["locationId"]))
        edges[edge] += 1
        votes.append((ref, other, edge))

    uncertain = {loc for loc, _ in unassigned}
    blocked = _door_blocks(packet, mismatches)
    positions = {room["locationId"]: i for i, room in enumerate(packet["rooms"])}
    candidates = []
    for ref, other, edge in votes:
        faces = []
        for side in (ref, other):
            current = options[side]
            vote = answer[side]
            slot = current["locationId"], current["doorIndex"]
            if edge & blocked.keys():
                issues[slot] = _door_reasons(blocked, edge)
                continue
            if edges[edge] != 1 or edge & uncertain:
                issues[slot] = "unresolvedLock"
                continue
            methods = []
            for method in current["methods"]:
                rec = vote[method]
                stat = rec["choice"]
                if stat != _DOOR_STATS[method]:
                    issues[slot] = stat
                    break
                # Other possible opposites may still have offered check references.
                if rec["checkRef"] != "none":
                    issues[slot] = "unverifiedCheck"
                    break
                methods.append(dict(id=method, stat=stat))
            if len(methods) == len(current["methods"]):
                faces.append(dict(locationId=current["locationId"], doorIndex=current["doorIndex"],
                                  to=options[vote["opposite"]]["locationId"], methods=methods))
        if len(faces) != 2:
            continue
        faces.sort(key=lambda f: f["locationId"])
        suffix = "_".join(f"{positions[f['locationId']]}.{f['doorIndex']}" for f in faces)
        pair = dict(id=f"d{area_index}_{suffix}", generation=1, faces=faces)
        key = options[ref]["itemKey"]
        if key is not None:
            pair["keyCatalogIds"] = [catalog[key]]
        candidates.append(pair)
    return candidates


def publish_door_pairs(folder, module, issues):
    """Both makers, after normalization. Never replace an existing door ledger."""
    from core.nql import item_catalog
    from core.validation.module_items import PACK_FILE
    from utils.quest_leads import _secret_door

    folder = folder.absolute()
    path = folder / "module_declaration.json"
    if not path.is_file() or folder.name != module or module.replace(" ", "_") != module:
        return
    doc = json.loads(path.read_bytes())
    if "doorPairs" in doc or doc.get("module") != module:
        return
    try:
        roster, rooms, _ = _door_inventory(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return  # uncovered_doors reports an unreadable or ambiguous inventory.
    hidden = doc.get("hiddenWays", [])
    if not isinstance(hidden, list) or any(
            not isinstance(edge.get(end), str) for edge in hidden for end in ("from", "to")):
        return
    # Match the atlas fallback without asserting that an undeclared edge is public.
    uncertain = {loc for loc, (_, room) in rooms.items()
                 if "hiddenWays" not in doc and _secret_door({"location_data": room})}
    items, catalog = [], {}
    pack_path = folder / PACK_FILE
    if pack_path.exists():
        pack = json.loads(pack_path.read_bytes())
        result = item_catalog._module_entries(pack, str(pack_path), None)
        if result[0] != "ok" or not _unique_find_namespace(folder, pack["namespace"]):
            return
        items = pack["items"]
        catalog = {item["itemKey"]: item["id"] for item in result[2]}
        if len(catalog) != len(items):
            return
    answers = []
    for number, (area, rows) in enumerate(roster.items()):
        try:
            packet = _door_packet(rows, hidden, items)
            if not packet["options"]:
                continue
            mismatches = _door_copy_blocks(folder, area, rows)
            if not _door_call_needed(packet, issues, mismatches):
                continue
            schema = _door_schema(packet)
            answer = _ask_door_faces(packet, schema)
            answers.append((number, area, packet, schema, answer, mismatches))
        except Exception:
            continue

    # Recheck after the last provider call, including the earliest area.
    accepted = []
    for number, area, packet, schema, answer, mismatches in answers:
        try:
            rows = roster[area]
            # A later read can veto another site, never clear an earlier disagreement.
            mismatches.update(_door_copy_blocks(folder, area, rows))
            proposals = _door_candidates(packet, schema, answer, number, catalog, issues, mismatches)
        except Exception:
            continue
        for pair in proposals:
            if any(face["locationId"] in uncertain for face in pair["faces"]):
                continue
            try:
                slots, invalid = _door_coverage(folder, rooms, dict(doc, doorPairs=[pair]))
                if invalid or len(slots) != 2:
                    continue
                accepted.append(pair)
            except (KeyError, TypeError, ValueError, IndexError, OSError):
                continue
    if accepted:
        candidate = dict(doc, doorPairs=accepted)
        slots, invalid = _door_coverage(folder, rooms, candidate)
        if not invalid and len(slots) == 2 * len(accepted):
            _write_typed_loot({path: candidate}, folder, path)


def _door_coverage(folder, rooms, doc):
    """Only count a usable declaration. The game rejects the whole list on a bad pair."""
    from core.managers.check_doors import _face
    from core.validation.module_hazards import _validators

    if not doc.get("doorPairs"):
        return set(), None
    if not _validators("doorPairs")[0].is_valid({k: doc.get(k) for k in ("format", "version", "doorPairs")}):
        return set(), "invalidDeclaration"
    hidden = {(r["from"], r["to"]) for r in doc.get("hiddenWays", [])}
    ids, edges, slots, covered = set(), set(), set(), set()
    catalog = None
    for pair in doc["doorPairs"]:
        a, b = pair["faces"]
        x, y = a["locationId"], b["locationId"]
        if (x == y or a["to"] != y or b["to"] != x or pair["id"] in ids
                or x not in rooms or y not in rooms or rooms[x][0] != rooms[y][0]):
            return set(), "invalidPair"
        ids.add(pair["id"])
        keys = pair.get("keyCatalogIds", [])
        if keys:
            from core.nql import item_catalog
            from core.validation.module_items import PACK_FILE

            if catalog is None:
                path = folder / PACK_FILE
                if not path.is_file():
                    return set(), "unknownKey"
                pack = json.loads(path.read_bytes())
                result = item_catalog._module_entries(pack, str(path), None)
                if result[0] != "ok" or not _unique_find_namespace(folder, pack["namespace"]):
                    return set(), "unknownKey"
                catalog = {r["id"] for r in result[2]}
            if not set(keys) <= catalog:
                return set(), "unknownKey"
        shown = True
        current = set()
        for face in (a, b):
            loc, index = face["locationId"], face["doorIndex"]
            edge = (loc, face["to"])
            if edge in hidden or edge in edges or (loc, index) in slots:
                return set(), "hiddenOrRepeatedFace"
            edges.add(edge)
            slots.add((loc, index))
            current.add((loc, index))
            room = rooms[loc][1]
            try:
                _face(face, room)
            except (KeyError, IndexError, TypeError, ValueError):
                return set(), "invalidFace"
            door = room["doors"][index]
            if not door.get("name", "").strip() or (not keys and door.get("keyname") != ""):
                shown = False
        if shown:
            covered.update(current)
    return covered, None


def uncovered_doors(folder):
    """Report final authored slots only. No inference from names, prose or adjacency."""
    try:
        _, rooms, playable = _door_inventory(folder.absolute())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        yield dict(code="roomCopyMismatch")
        return
    path = folder / "module_declaration.json"
    doc = json.loads(path.read_bytes()) if path.exists() else {}
    covered, invalid = _door_coverage(folder, rooms, doc)
    for loc, (area, room) in {**playable, **rooms}.items():
        for index, door in enumerate(room.get("doors", [])):
            if (door.get("type") not in ("regular", "heavy") or door.get("locked") is not True
                    or door.get("trapped") is not False or (loc, index) in covered):
                continue
            reasons = []
            if loc not in rooms or loc not in playable or rooms[loc][0] != playable[loc][0]:
                reasons.append("roomCopyMismatch")
            if invalid:
                reasons.append(invalid)
            if not door.get("name", "").strip():
                reasons.append("missingLabel")
            if door.get("keyname") != "":
                reasons.append("namedAlternative")
            if not any(type(dc) is int and dc > 0 for dc in (door.get("lockDC"), door.get("breakDC"))):
                reasons.append("noPositiveDC")
            yield dict(code="uncoveredDoor", areaId=area, locationId=loc, doorIndex=index,
                       reasons=reasons or ["noUsablePair"])


def item_discovery(folder):
    """The advisory remains independent of optional placement evidence."""
    for place, key, uses in _stock_without_discovery(folder):
        yield dict(code="missingItemDiscovery", locationId=place, itemKey=key,
                   uses=sorted(uses), access="unverified")


def _stock_without_discovery(folder):
    """Yield use without typed local discovery evidence. Not proof of a dead end.

    A lock can have other solutions. No access conditions are inferred from
    prose. A handover is an outgoing item, not a gift to the party.
    """
    from collections import defaultdict
    from core.generators.quest_writer import Adventure
    from core.nql import item_catalog
    from core.validation import module_items
    from core.validation.module_hazards import validate_entries
    from utils import quest_parts

    path = folder / module_items.PACK_FILE
    if not path.is_file():
        return
    adv = Adventure(folder)
    valid, _ = module_items.accepted_items(adv.pack, path)
    if not valid:
        return
    counts = Counter(adv.items.values())
    labels = {name: key for key, name in adv.items.items() if key in valid and counts[name] == 1}
    # Story-first serializes a key as a tagged literal. Compare the complete
    # field in either writer's format, excluding collisions between formats.
    lock_names = defaultdict(set)
    for key, name in adv.items.items():
        lock_names[name].add(key)
        lock_names["Key: " + name].add(key)
    uses, stock, local, units = defaultdict(set), set(), set(), set()
    entries = item_catalog._module_entries(adv.pack, str(path), None)[2]
    catalog = {row["id"]: row["itemKey"] for row in entries if row["itemKey"] in valid}
    for door in adv.declaration.get("doorPairs") or []:
        for cid in door.get("keyCatalogIds") or []:
            if cid in catalog:
                uses[catalog[cid]].add("doorKey")
    for place, room in adv.rooms.items():
        rows = room.get("lootItems") or []
        keys = module_items.item_keys(rows)
        for row in rows:
            if not module_items.loot_row_issue(row, valid, keys):
                stock.add((place, row["itemKey"]))
                if row["quantity"] == 1:
                    units.add((place, row["itemKey"]))
        locks = [door for door in room.get("doors") or [] if door.get("locked") is True]
        locks.extend((room.get("typedFacts") or {}).get("locks") or [])
        for lock in locks:
            match = lock_names.get(lock.get("keyname"))
            if match and len(match) == 1:
                uses[next(iter(match))].add("lockName")
        # T134 writes a named feature where it puts a new thing.
        for feature in room.get("features") or []:
            if isinstance(feature, dict) and feature.get("name") in labels:
                local.add((place, labels[feature["name"]]))

    for parts in quest_parts.declared(adv.plot).values():
        for part in parts.values():
            ways = quest_parts.ways(part)
            for check in ways.get("checks", ()):
                for key in quest_parts.things(check):
                    uses[key].add("check")
            for gift in ways.get("handedOver", ()):
                uses[gift["itemKey"]].add("handedOver")
            # The goal of obtaining a thing does not itself place it in view.
            # Preserve a co-located check as a possible alternative.
            for key in ways.get("found", ()):
                uses[key].add("found")
                local.update((check["locationId"], key) for check in ways.get("checks", ())
                             if key not in quest_parts.things(check))

    if adv.declaration.get("module", folder.name) == folder.name:
        local.update(_declared_search_stock(adv, catalog, units))

    rewards = adv.declaration.get("puzzleRewardItems") or {}
    if rewards:
        puzzles, _ = validate_entries(adv.declaration.get("puzzles") or [], "puzzles", adv.rooms)
        for row in puzzles:
            if "rewardOccupant" not in row:
                local.add((row["locationId"], rewards.get(row["id"])))
    for place, key in sorted(stock - local):
        if uses.get(key):
            yield place, key, uses[key]


def trap_hazards(folder, areas):
    """Report possible gaps after repairs, id changes and declaration fallback.

    The room has no hazard id. Count possible rows only. Neither a shared
    DC nor a count authorizes damage or identifies a particular trap.
    """
    from core.validation.module_hazards import read_hazards

    # Master and starting copy each need coverage. Never count a trap twice
    # merely because the same room appears in both files.
    required = Counter()
    for area in areas:
        for room in area.get("locations", ()):
            if room.get("traps"):
                required |= Counter((room["locationId"], trap["triggerDC"]) for trap in room["traps"])
    if not required:
        return
    hazards, _ = read_hazards(folder)
    available = Counter((row["locationId"], row["check"]["dc"]) for row in hazards)
    for (place, dc), count in sorted((required - available).items()):
        yield dict(code="missingTrapHazard", locationId=place, triggerDC=dc, missing=count)


def _creator_roster(path):
    """Index authored masters only, after checking the IDs cannot collapse."""
    roster = {}
    places = set()
    for file in sorted((Path(path) / "areas").glob("*_BU.json")):
        area = json.loads(file.read_bytes())
        area_id = area["areaId"]
        if not isinstance(area_id, str) or not area_id or area_id in roster:
            raise ValueError("invalid or duplicate area ID")
        roster[area_id] = area["locations"]
        for location in area["locations"]:
            location_id = location["locationId"]
            if not isinstance(location_id, str) or not location_id or location_id in places:
                raise ValueError("invalid or duplicate location ID")
            places.add(location_id)
    return roster


def unreachable_appearances(path, declaration, rooms, reached):
    """A suppressed local copy can still arrive under the home id that quest_parts.met credits.
    moveOccupant accepts any declared destination, not just the next stop of an escort."""
    from types import SimpleNamespace
    from utils import roster_conversion as roster

    if not declaration.get("beings"):
        return set()
    module = Path(path).name
    game = SimpleNamespace(modules=[module], paths={module: path}, declarations={module: declaration},
                           masters={module: {place: (None, room) for place, room in rooms.items()}})
    _, elsewhere, _ = roster.declared_beings(game, module, [])
    homes = roster.declared_homes(declaration["beings"], module)
    available = {seed.id for seed in roster.seeds(game, []) if seed.kind == "person" and seed.loc in reached}
    return {(place, slot) for place, room in rooms.items()
            for field, index, slot in roster.occupant_slots(room)
            if field == "npcs" and (place, room[field][index]["name"].strip()) in elsewhere
            and homes.get((place, slot)) not in available}


def _creator_levels(path):
    """{place: the recommended level of its area}, for a path that _creator_roster has read."""
    areas = [json.loads(file.read_bytes()) for file in sorted((Path(path) / "areas").glob("*_BU.json"))]
    return {location["locationId"]: area.get("recommendedLevel") for area in areas for location in area["locations"]}


def _project_creator_plot(plot):
    """Keep authored story evidence and typed links, including side quests."""
    def field_subset(value, keys):
        return {key: value[key] for key in keys if key in value
                and (type(value[key]) in {str, int}
                     or isinstance(value[key], list) and all(isinstance(s, str) for s in value[key]))}

    def entry(value):
        result = field_subset(value, (
            "id", "title", "description", "location", "nextPoints", "prerequisites", "involvedLocations",
        ))
        completion = value.get("completion")
        if isinstance(completion, dict):
            result["completion"] = field_subset(completion, ("version", "visited", "impact"))
            if "resolved" in completion:
                result["completion"]["resolved"] = [
                    field_subset(row, ("locationId", "occupant")) for row in completion["resolved"]
                ]
        return result

    result = field_subset(plot, ("plotTitle", "mainObjective"))
    result["plotPoints"] = []
    for point in plot["plotPoints"]:
        projected = entry(point)
        if "sideQuests" in point:
            projected["sideQuests"] = [entry(quest) for quest in point["sideQuests"]]
        result["plotPoints"].append(projected)
    return result


def _creator_answer(response, supplied_ids):
    """Strict parsing local to this optional answer."""
    choice = response.choices[0]
    content = choice.message.content
    if str(choice.finish_reason).lower() in {"refused", "safety", "content_filter", "blocked"}:
        return (), "refused"
    if str(choice.finish_reason).lower() != "stop":
        return (), "non_success_finish"
    if not isinstance(content, str) or not content.strip():
        return (), "empty"
    if len(content.encode("utf-8")) > 4096:
        return (), "answer_too_large"
    if content.lstrip().startswith("```"):
        return (), "fenced_answer"

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise KeyError(key)
            result[key] = value
        return result

    try:
        value = json.loads(content, object_pairs_hook=unique_keys)
    except KeyError:
        return (), "duplicate_key"
    except (ValueError, RecursionError):
        return (), "invalid_json"
    if not isinstance(value, dict) or set(value) != {"inServiceHomeIds"}:
        return (), "invalid_shape"
    ids = value["inServiceHomeIds"]
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        return (), "invalid_shape"
    if len(ids) != len(set(ids)):
        return (), "duplicate_id"
    if any(item not in supplied_ids for item in ids):
        return (), "unbound_id"
    return tuple(ids), "selected" if ids else "no_selection"


def _creator_sheet_stems(name):
    """Potential filename and existing internal-name matches of a placed person."""
    from updates.update_character_info import (
        find_character_file_fuzzy, normalize_character_name, numbered_sheet_base,
    )
    from utils.module_path_manager import character_sheet_path

    names = [name]
    base = numbered_sheet_base(name)
    if base:
        names.append(base)
    possible = {normalize_character_name(value) for value in names}
    for value in names:
        # An unreadable or ambiguous listing can't prove exclusivity.
        strict = find_character_file_fuzzy(value, strict_path=True)
        if strict:
            possible.add(Path(strict).stem)
    resolved = find_character_file_fuzzy(name) or normalize_character_name(name)
    stem = Path(character_sheet_path(resolved)).stem
    return stem, possible | {stem}


def declaration_mark_diagnostics(path):
    """Report-only declaration checks, shared with the creator's seed binding."""
    from utils import roster_conversion as roster

    declaration_path = Path(path) / roster.DECLARATION
    if not declaration_path.is_file():
        return []
    try:
        data = roster.load(declaration_path)
        if not isinstance(data, dict) or not isinstance(data.get("beings"), list):
            return []
        if not any(isinstance(row, dict) and "recruitable" in row for row in data["beings"]):
            return []
        module = Path(path).name
        game = roster.Game(path, [module], paths={module: path}, tracker={})
        posts = {}
        roster.seeds(game, [], posts=posts)
        blocks = roster.declaration_recruitment_blocks(data, module)
        issues = []
        for index, being in enumerate(data["beings"]):
            if not isinstance(being, dict) or "recruitable" not in being:
                continue
            name, home = being.get("name"), being.get("home")
            if type(being["recruitable"]) is not bool:
                issues.append(f"Beings entry {index}: recruitable must be a boolean.")
            elif being["recruitable"] is False:
                names = being.get("names")
                if isinstance(names, dict) and isinstance(home, str):
                    name = names.get(home, name)
                oid = f"occ:{module}/{home}/{roster.slug(name)}" if isinstance(name, str) else ""
                if not oid or oid not in blocks or posts.get(oid) != f"loc:{module}/{home}":
                    issues.append(f"Beings entry {index}: recruitable false has no safe occupant binding.")
        return issues
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        return [f"Could not check recruitment declarations ({type(exc).__name__})."]


def _check_creator_variant(game, module, being, expected_id, received_stem, other_stems,
                           base_blocks, base_posts, proposed):
    """Require agreement between the exact-ID, new-sheet and #2165 readers."""
    from utils import roster_conversion as roster

    overlay = dict(proposed, beings=proposed["beings"] + [being])
    game.declarations[module] = overlay
    posts = {}
    seeds = {seed.id: seed for seed in roster.seeds(game, [], posts=posts)}
    home, name = being["home"], being["name"]
    seed = seeds.get(expected_id)
    if seed is None or seed.kind != "person" or seed.name != name or seed.loc != home:
        return None, "seed_binding"
    if posts != {**base_posts, expected_id: f"loc:{module}/{home}"} or expected_id in base_posts:
        return None, "seed_binding"
    blocked = roster.declaration_recruitment_blocks(overlay, module)
    row = blocked.get(expected_id)
    additions = set(blocked) - set(base_blocks)
    if (additions != {expected_id} or not row or received_stem not in row["stems"]
            or row["stems"] & other_stems
            or any(blocked.get(key) != value for key, value in base_blocks.items())
            or any(row["stems"] & value["stems"] for value in base_blocks.values())):
        return None, "sheet_binding"
    return overlay, None


class CreatorCasting:
    """One private candidate's optional decision, binding and output accounting."""

    def __init__(self):
        self.status = "not_attempted"
        self.omitted = Counter()
        self.positions = {}
        self.selected = ()
        self.applied = []
        self.base_written = False

    def choose(self, path, binding, identity_decisions):
        from core.generators.module_declaration import creator_casting_check
        from core.ai.module_creation_contract import ModuleCreationCancelledError
        from core.combat.invocation import InvocationSupersededError
        from utils.capture.live_provider_call import LiveProviderSuperseded, LiveProviderUnavailable
        from utils.provider_errors import BuildCeilingReached, BuildConnectionStopped
        from utils.transient_filesystem import ReadOnlySaveStop

        try:
            self._choose(path, binding, identity_decisions, creator_casting_check)
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                BuildConnectionStopped, BuildCeilingReached, ModuleCreationCancelledError):
            raise
        except LiveProviderUnavailable as exc:
            error_class = exc.envelope.get("error_class")
            finish = str(exc.envelope.get("finish_reason", "")).lower()
            if error_class in {"deadline", "advisory_reserve", "authority_unavailable"}:
                self.status = error_class
            elif finish in {"safety", "content_filter", "refused", "blocked"}:
                self.status = "refused"
            elif exc.envelope.get("disposition") == "empty":
                self.status = "empty"
            elif exc.envelope.get("http_status") in {400, 401, 402, 403, 429}:
                self.status = "provider_refused"
            else:
                self.status = "provider_unavailable"
        except Exception as exc:
            self.status = "casting_check_failed"
            debug(f"Creator casting check skipped ({type(exc).__name__})", category="module_creation")

    def _choose(self, path, binding, identity_decisions, fetch):
        from utils.roster_conversion import slug

        path = Path(path)
        areas = _creator_roster(path)
        context_file = path / "module_context.json"
        context = json.loads(context_file.read_bytes()) if context_file.is_file() else {}
        grouped = {
            slug(row["name"]) for group in identity_decisions for row in group["occurrences"]
        }
        for npc in (context.get("npcs") or {}).values():
            name = slug(npc["name"])
            if any(alias.strip() != npc["name"].strip() for alias in npc.get("aliases") or []):
                grouped.add(name)  # Includes T088's merged entries.
        counts = Counter(
            slug(row["name"]) for locations in areas.values() for loc in locations
            for row in loc.get("npcs") or [] if isinstance(row.get("name"), str) and row["name"].strip()
        )
        people = []
        for area_id, locations in areas.items():
            for location_index, loc in enumerate(locations):
                rows = loc.get("npcs") or []
                for index, npc in enumerate(rows):
                    name = npc.get("name")
                    if not isinstance(name, str) or not name.strip() or counts[slug(name)] != 1 or slug(name) in grouped:
                        continue
                    key = f"person-{len(people) + 1}"
                    self.positions[key] = area_id, loc["locationId"], location_index, index, rows
                    people.append({
                        "id": key,
                        "person": {key: npc[key] for key in ("name", "description", "attitude")
                                   if isinstance(npc.get(key), str)},
                        "scene": {key: loc[key] for key in ("name", "description", "dmInstructions")
                                  if isinstance(loc.get(key), str)},
                    })
                    hooks = loc.get("plotHooks")
                    if isinstance(hooks, list) and all(isinstance(hook, str) for hook in hooks):
                        people[-1]["scene"]["plotHooks"] = hooks
        if not people:
            self.status = "no_eligible_people"
            return
        plot = _project_creator_plot(json.loads((path / "module_plot.json").read_bytes()))
        answer, reason = fetch({"people": people, "plot": plot}, binding)
        if reason:
            self.status = reason
        else:
            self.selected, self.status = _creator_answer(answer, self.positions)

    def _variant(self, path, module, base, normalization):
        from utils import quest_parts, quest_record, roster_conversion as roster

        final = _creator_roster(path)
        by_location = {loc["locationId"]: loc for locations in final.values() for loc in locations}
        plot = json.loads((Path(path) / "module_plot.json").read_bytes())
        endings = [block for _, block in quest_record._typed_blocks(plot, module)]
        endings += [quest_parts.ways(part) for own in quest_parts.declared(plot).values() for part in own.values()]
        referenced = {
            f"occ:{module}/{row['locationId']}/{row['occupant']}"
            for block in endings for row in block.get("resolved") or []
        }
        game = roster.Game(path, [module], paths={module: path}, tracker={}, declarations={module: base})
        if set(game.masters[module]) != set(by_location):
            raise ValueError("candidate master roster differs from the seed reader")
        posts = {}
        seeds = roster.seeds(game, [], posts=posts)
        blocks = roster.declaration_recruitment_blocks(base, module)
        names = {
            row["name"].strip() for loc in by_location.values() for row in loc.get("npcs") or []
            if isinstance(row.get("name"), str) and row["name"].strip()
        }
        declared_names = set()
        for being in base["beings"]:
            declared_names.add(being["name"])
            declared_names.update(being.get("aliases") or [])
            declared_names.update((being.get("names") or {}).values())
        declared_keys = {roster.slug(name) for name in declared_names}
        sheet_evidence = {}
        for name in sorted(names | declared_names):
            try:
                sheet_evidence[name] = _creator_sheet_stems(name)
            except (OSError, ValueError):
                sheet_evidence[name] = None
        variant, marked = base, []
        for key in self.selected:
            area_id, loc_id, loc_index, npc_index, original = self.positions[key]
            for id_map in normalization:
                area_id, loc_id = id_map.get(area_id, area_id), id_map.get(loc_id, loc_id)
            locations = final.get(area_id, [])
            if (loc_index >= len(locations) or locations[loc_index]["locationId"] != loc_id
                    or (locations[loc_index].get("npcs") or []) != original):
                self.omitted["unbound_location"] += 1
                continue
            name = original[npc_index]["name"].strip()
            name_key = roster.slug(name)
            oid = f"occ:{module}/{loc_id}/{name_key}"
            if oid in referenced:
                self.omitted["quest_completion"] += 1
                continue
            if (sum(1 for loc in by_location.values() for row in loc.get("npcs") or []
                    if isinstance(row.get("name"), str) and roster.slug(row["name"]) == roster.slug(name)) != 1
                    or any(being["home"] == loc_id and (being.get("names") or {}).get(loc_id, being["name"]) == name
                           for being in base["beings"])):
                self.omitted["not_singleton"] += 1
                continue
            # The singleton is outside the base beings. Every base claim
            # belongs to an existing person, even when its spelling is identical.
            if name_key in declared_keys:
                self.omitted["shared_sheet"] += 1
                continue
            if any(value is None for value in sheet_evidence.values()):
                self.omitted["sheet_unproven"] += 1
                continue
            stem, possible = sheet_evidence[name]
            other_stems = set().union(*(row[1] for other, row in sheet_evidence.items() if other != name))
            if possible & other_stems:
                self.omitted["shared_sheet"] += 1
                continue
            being = {"name": name, "home": loc_id, "appearances": [loc_id], "recruitable": False}
            accepted, reason = _check_creator_variant(game, module, being, oid, stem, other_stems,
                                                      blocks, posts, variant)
            if reason:
                self.omitted[reason] += 1
                continue
            variant = accepted
            blocks = roster.declaration_recruitment_blocks(variant, module)
            posts[oid] = f"loc:{module}/{loc_id}"
            marked.append(being)
        return variant, marked

    def emit(self, path, module, normalization, *, revalidate_boss=None, revalidate_locations=None):
        """Prove a draft while the already written base remains active."""
        from tempfile import NamedTemporaryFile

        from core.ai.module_creation_contract import ModuleCreationCancelledError
        from core.combat.invocation import InvocationSupersededError
        from core.generators.module_declaration import creator_engine_call, declaration_world
        from core.nql import apply
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.roster_conversion import DECLARATION
        from utils.transient_filesystem import ReadOnlySaveStop

        self.base_written = True
        if not self.selected:
            return None
        if normalization is None:
            self._fallback("normalization_unproven")
            return None
        temporary = None
        reason = "variant_failed"
        try:
            base = json.loads((Path(path) / DECLARATION).read_bytes())
            variant, marked = self._variant(path, module, base, normalization)
            if not marked:
                self.status = "omitted"
                return None
            if revalidate_boss is not None:
                revalidate_boss(variant)
            if revalidate_locations is not None:
                revalidate_locations(variant)
            reply = creator_engine_call({"world": declaration_world(path, module, overlay=variant)})
            if not isinstance(reply, dict) or reply.get("ok") is not True:
                reason = "engine_refused" if isinstance(reply, dict) and reply.get("ok") is False else "engine_unknown"
                self._fallback(reason)
                return None
            reason = "variant_write_failed"
            with NamedTemporaryFile(dir=path, prefix=".creator-declaration-", suffix=".tmp",
                                    mode="w", encoding="utf-8", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(variant, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            if json.loads(temporary.read_bytes()) != variant:
                raise ValueError("Creator declaration readback differs")
            os.replace(temporary, Path(path) / DECLARATION)
            self.applied = marked
            self.status = "accepted"
            return {"loaded": "declared", "reason": None}
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                ModuleCreationCancelledError):
            raise
        except apply.EngineUnavailable:
            self._fallback("engine_unknown")
        except Exception as exc:
            self._fallback(reason)
            debug(f"Creator declarations kept the base ({type(exc).__name__})", category="module_creation")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return None

    def _fallback(self, reason):
        self.status = reason
        remaining = len(self.selected) - sum(self.omitted.values())
        if remaining:
            self.omitted[reason] += remaining

    def published_details(self, directory):
        from utils.roster_conversion import DECLARATION

        count = 0
        if not self.base_written:
            self._fallback("base_declaration_unavailable")
        elif self.applied:
            try:
                data = json.loads((Path(directory) / DECLARATION).read_bytes())
                rows = data["beings"]
                if all(rows.count(being) == 1 for being in self.applied):
                    count = len(self.applied)
            except (OSError, ValueError, TypeError, KeyError):
                pass
            if not count:
                return {"status": "published_count_unavailable", "omitted": dict(self.omitted)}
        return {"status": self.status, "marked": count, "omitted": dict(self.omitted)}


class ModuleGenerator:
    def __init__(self):
        self.prompt_guide = ModulePromptGuide()
        self.schema = self.load_schema()
    
    def load_schema(self) -> Dict[str, Any]:
        """Load the module schema for validation"""
        with open("schemas/module_schema.json", "r") as f:
            return json.load(f)
    
    def generate_file_references(self, module_name: str) -> Dict:
        """Generate proper file paths using ModulePathManager patterns"""
        path_manager = ModulePathManager(module_name)
        return {
            "area_pattern": lambda area_id: path_manager.get_area_path(area_id),
            "map_pattern": lambda area_id: path_manager.get_map_path(area_id),
            "plot_pattern": lambda area_id: path_manager.get_plot_path(area_id),
            "player_pattern": lambda player_name: path_manager.get_character_path(player_name),
            "npc_pattern": lambda npc_name: path_manager.get_character_path(npc_name)
        }
    
    def generate_field(
        self,
        field_path: str,
        schema_info: Dict[str, Any],
        context: Dict[str, Any],
        story_context_header: str = "",
    ) -> Any:
        """Generate content for a specific field"""
        import time
        field_name = field_path.split(".")[-1]
        guide_attr = field_name
        
        # Handle nested fields
        if "." in field_path:
            parent = field_path.split(".")[0]
            guide_attr = f"{parent}_{field_name}"
        
        guide_text = getattr(self.prompt_guide, guide_attr, "")
        
        prompt = f"""Generate content for the '{field_path}' field of a 5e module.

Field Schema:
{json.dumps(schema_info, indent=2)}

Detailed Guidelines:
{guide_text}

Context from already generated fields:
{json.dumps(context.to_dict() if hasattr(context, 'to_dict') else context, indent=2)}

Return ONLY the value for this field in the correct format (not wrapped in a JSON object).
If the field expects a string, return just the string.
If the field expects an array, return just the array.
If the field expects an object, return just the object.
Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols.
"""
        if story_context_header:
            prompt = story_context_header.rstrip() + "\n\n" + prompt
        
        print(f"DEBUG: [ModuleGenerator] Making API call for {field_path}...")
        print(f"DEBUG: [ModuleGenerator] Prompt length: {len(prompt)} characters")
        print(f"INFO: Calling OpenAI API for {field_path}... This may take 10-30 seconds.")
        start_time = time.time()
        try:
            # #2018: the provider this build started on (live outside a build)
            from utils.build_inputs import build_provider
            MODEL_PROVIDER = build_provider()
            if MODEL_PROVIDER in ("openai", "claude"):
                main_cfg = config.DM_MAIN_GPT52_NONE
            elif MODEL_PROVIDER == "gemini":
                main_cfg = config.DM_MAIN_GEMINI_PRO_LOW
            elif MODEL_PROVIDER == "lmstudio":
                main_cfg = config.DM_MAIN_LMSTUDIO
            else:  # legacy
                main_cfg = config.DM_MAIN_LEGACY

            last_error = None
            for attempt in range(T031_ATTEMPTS):
                retry_prompt = prompt
                if last_error is not None:
                    retry_prompt += (
                        "\nPREVIOUS RESPONSE ERROR: "
                        f"{last_error}\nReturn the field again in the exact schema type."
                    )
                response = capture_and_fanout("T031", api_client.create_completion,
                    _request_provider=MODEL_PROVIDER,
                    messages=[
                        {"role": "system", "content": "You are an expert 5e module designer. Return only the requested data in the exact format needed."},
                        {"role": "user", "content": retry_prompt}
                    ],
                    model=main_cfg["model"],
                    temperature=0.7,
                    response_format=None,
                    **{k: v for k, v in main_cfg.items() if k != "model"})
                try:
                    value = _parse_generated_field_value(
                        response.choices[0].message.content,
                        field_path,
                        schema_info,
                    )
                    elapsed = time.time() - start_time
                    print(f"DEBUG: [ModuleGenerator] API call completed successfully in {elapsed:.1f} seconds")
                    return value
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
                    print(
                        f"WARNING: [ModuleGenerator] T031 {field_path} failed "
                        f"validation (attempt {attempt + 1}/2): {exc}"
                    )
            raise ValueError(
                f"T031 {field_path} failed validation after 2 attempts: {last_error}"
            )
        except api_client.ProviderCallError:
            raise
        except Exception as e:
            print(f"ERROR: [ModuleGenerator] API call failed: {e}")
            import traceback
            print(f"ERROR: [ModuleGenerator] Traceback: {traceback.format_exc()}")
            raise
    
    def generate_module(
        self,
        initial_concept: str,
        custom_values: Dict[str, Any] = None,
        context=None,
        story_context_header: str = "",
    ) -> Dict[str, Any]:
        """Generate a complete module from an initial concept"""
        print(f"DEBUG: [ModuleGenerator] Starting generate_module")
        print(f"DEBUG: [ModuleGenerator] Initial concept: {initial_concept[:100]}...")
        module_data = custom_values or {}
        
        # Add context validation if provided
        if context:
            module_data["moduleName"] = context.module_name
            print(f"DEBUG: [ModuleGenerator] Using module name: {context.module_name}")
        
        # Generate fields in order of dependencies
        field_order = list(MODULE_FIELD_ORDER)
        
        # Build context with initial concept
        context = {"initialConcept": initial_concept}
        
        total_fields = len(field_order)
        for idx, field_path in enumerate(field_order, 1):
            # Skip if already provided in custom_values
            if self.get_nested_value(module_data, field_path) is not None:
                continue
            
            # Get schema info for this field
            schema_info = _generation_field_schema(
                field_path, self.get_field_schema(field_path)
            )
            
            # Progress feedback
            print(f"MODULE_GENERATION_PROGRESS: Generating field {idx}/{total_fields}: {field_path}")
            
            # Generate the field
            if story_context_header:
                value = self.generate_field(
                    field_path,
                    schema_info,
                    context,
                    story_context_header=story_context_header,
                )
            else:
                value = self.generate_field(field_path, schema_info, context)
            
            # Set the value in module_data
            self.set_nested_value(module_data, field_path, value)
            
            # Update context with the new field
            self.set_nested_value(context, field_path, value)
            
            print(f"DEBUG: [Module Generator] Generated: {field_path} (field {idx}/{total_fields} complete)")
        
        # Get module name for file operations
        module_name = module_data.get("moduleName", "")
        if module_name:
            # Post-generation cleanup and validation
            print("DEBUG: [Module Generator] Performing post-generation validation and cleanup...")
            # Standardize location IDs (DISABLED - using prefix system instead)
            # standardize_location_ids(module_name)
            
            # Validate module structure (skip for custom output directories)
            try:
                issues = validate_module_structure(module_name)
                if issues:
                    print("DEBUG: [Module Generator] Validation issues found:")
                    for issue in issues:
                        print(f"DEBUG: [Module Generator] - {issue}")
                    
                    # Create validation report
                    module_dir = f"modules/{module_name}"
                    save_json_safely(f"{module_dir}/validation_report.json", {"issues": issues})
                    print(f"DEBUG: [Module Generator] Validation report saved to {module_dir}/validation_report.json")
                else:
                    print("DEBUG: [Module Generator] Module validation passed!")
            except FileNotFoundError:
                print("DEBUG: [Module Generator] Skipping validation (custom output directory)")
            except Exception as e:
                print(f"DEBUG: [Module Generator] Validation skipped due to error: {e}")
            else:
                print("DEBUG: [Module Generator] No validation issues found.")
        
        return module_data
    
    def get_field_schema(self, field_path: str) -> Dict[str, Any]:
        """Get schema information for a specific field"""
        parts = field_path.split(".")
        current = self.schema

        for part in parts:
            if not isinstance(current, dict):
                return {}
            properties = current.get("properties", {})
            if part in properties:
                current = properties[part]
                continue
            if current.get("type") == "array" and isinstance(current.get("items"), dict):
                current = current["items"]
                properties = current.get("properties", {})
                if part in properties:
                    current = properties[part]
                    continue
            return {}

        return current
    
    def get_nested_value(self, data: Dict[str, Any], path: str) -> Any:
        """Get a value from nested dictionary using dot notation"""
        parts = path.split(".")
        current = data
        
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None
        
        return current
    
    def set_nested_value(self, data: Dict[str, Any], path: str, value: Any):
        """Set a value in nested dictionary using dot notation"""
        parts = path.split(".")
        current = data
        
        for i, part in enumerate(parts[:-1]):
            if part not in current:
                current[part] = {}
            current = current[part]
        
        current[parts[-1]] = value
    
    def validate_module(self, module_data: Dict[str, Any]) -> List[str]:
        """Validate module data against schema"""
        errors = []
        
        try:
            jsonschema.validate(module_data, self.schema)
        except jsonschema.ValidationError as e:
            errors.append(f"Validation error: {e.message}")
        except jsonschema.SchemaError as e:
            errors.append(f"Schema error: {e.message}")
        
        return errors
    
    def generate_all_areas(self, module_data: Dict[str, Any], module_name: str) -> Dict[str, Any]:
        """Generate all area files from world_map data"""
        print("DEBUG: [Module Generator] Generating all module areas...")
        
        # Create module directory if it doesn't exist
        module_dir = f"modules/{module_name.replace(' ', '_')}"
        os.makedirs(module_dir, exist_ok=True)
        os.makedirs(f"{module_dir}/npcs", exist_ok=True)
        os.makedirs(f"{module_dir}/monsters", exist_ok=True)
        
        # Import area generator
        from core.generators.area_generator import AreaGenerator, AreaConfig
        from utils.module_context import ModuleContext
        
        # Initialize area generator and context
        area_gen = AreaGenerator()
        context = ModuleContext()
        context.module_name = module_name
        context.module_id = module_name.replace(' ', '_')
        
        # Create list to track generated areas
        generated_areas = []
        
        # Extract world map data
        world_map = module_data.get("worldMap", [])
        
        # Generate each area
        for index, region in enumerate(world_map):
            area_id = region.get("mapId")
            area_name = region.get("regionName")
            area_type = region["areaType"]
            danger_level = region.get("dangerLevel", "medium")
            recommended_level = region.get("recommendedLevel", 1)
            
            # Get unique prefix for this area's locations
            location_prefix = get_location_prefix(index)
            
            # Add area to context
            context.add_area(area_id, area_name, area_type)
            
            # Create area configuration
            config = AreaConfig(
                area_type=area_type,
                size="medium",  # Default to medium size
                complexity="moderate",
                danger_level=danger_level,
                recommended_level=recommended_level,
                num_locations=random.randint(5, 7),  # Explicitly set to 5-7 locations
                climate=region["climate"],
                terrain=region["terrain"],
            )
            
            # Generate area data (issue #128: generate_area requires the location
            # prefix as its 5th arg -- it was omitted here, which would TypeError)
            area_data = area_gen.generate_area(area_name, area_id, context.to_dict(), config, location_prefix)
            
            # Add locations to context
            for location in area_data.get("locations", []):
                loc_id = location.get("locationId")
                loc_name = location.get("name")
                context.add_location(loc_id, loc_name, area_id)
            
            # Save area files in module directory
            print(f"DEBUG: [Module Generator] About to save area {area_id} with locations: {[loc.get('locationId') for loc in area_data.get('locations', [])]}")
            area_gen.save_area(area_data, module_name=module_name)
            
            # DEBUG: Verify what was actually saved
            saved_file_path = f"{module_dir}/areas/{area_id}.json"
            try:
                with open(saved_file_path, 'r') as f:
                    saved_data = json.load(f)
                    saved_locs = [loc.get('locationId') for loc in saved_data.get('locations', [])]
                    print(f"DEBUG: [Module Generator] Verified saved file has locations: {saved_locs}")
            except Exception as e:
                print(f"DEBUG: [Module Generator] Could not verify saved file: {e}")
            generated_areas.append(area_id)
            
            print(f"DEBUG: [Module Generator] Generated area: {area_name} ({area_id}) with location prefix '{location_prefix}' and {len(area_data.get('locations', []))} locations")
        
        # Validate no duplicate location IDs across all areas
        all_location_ids = {}
        duplicate_ids = []
        
        for area_id in generated_areas:
            try:
                with open(f"{module_dir}/areas/{area_id}.json", 'r') as f:
                    area_data = json.load(f)
                    for location in area_data.get("locations", []):
                        loc_id = location.get("locationId")
                        if loc_id in all_location_ids:
                            duplicate_ids.append(f"{loc_id} (in {area_id} and {all_location_ids[loc_id]})")
                        else:
                            all_location_ids[loc_id] = area_id
            except Exception as e:
                raise ValueError(
                    f"Could not validate generated area {area_id}: {e}"
                ) from e
        
        if duplicate_ids:
            # A duplicate makes every bare location reference ambiguous. Do
            # not return a seemingly successful generated module for the
            # stitcher/runtime to guess at later.
            raise ValueError(
                "Duplicate location IDs found across generated areas: "
                + ", ".join(duplicate_ids)
            )
        else:
            print(f"DEBUG: [Module Generator] Validation passed: All {len(all_location_ids)} location IDs are unique across the module")
        
        # Save context file
        context.save(f"{module_dir}/module_context.json")
        
        # Return list of generated areas
        return generated_areas
    
    def update_area_with_prefix(self, area_data: Dict[str, Any], prefix: str) -> Dict[str, Any]:
        """Update all location IDs in area data to use the specified prefix"""
        import re
        
        # Build mapping of old IDs to new IDs
        id_mapping = {}
        
        # First pass: build the mapping for all location IDs
        if "locations" in area_data:
            for location in area_data["locations"]:
                if "locationId" in location:
                    old_id = location["locationId"]
                    # Extract the numeric part from IDs like A01, B02, etc.
                    match = re.match(r'^[A-Z]+(\d+)$', old_id)
                    if match:
                        num = match.group(1)
                        new_id = prefix + num.zfill(2)  # Ensure 2 digits
                        id_mapping[old_id] = new_id
        
        # Second pass: update all location IDs and references
        if "locations" in area_data:
            for location in area_data["locations"]:
                # Update the location ID itself
                if "locationId" in location and location["locationId"] in id_mapping:
                    location["locationId"] = id_mapping[location["locationId"]]
                
                # Update connectivity references
                if "connectivity" in location:
                    location["connectivity"] = [
                        id_mapping.get(conn, conn) for conn in location["connectivity"]
                    ]

                # Update areaConnectivityId references at LOCATION level
                if "areaConnectivityId" in location:
                    location["areaConnectivityId"] = [
                        id_mapping.get(conn_id, conn_id) for conn_id in location["areaConnectivityId"]
                    ]

        # Update map room IDs if they match location IDs
        if "map" in area_data and "rooms" in area_data["map"]:
            for room in area_data["map"]["rooms"]:
                if "id" in room and room["id"] in id_mapping:
                    old_id = room["id"]
                    new_id = id_mapping[old_id]
                    room["id"] = new_id
                    
                    # Update room name if it contains the ID
                    if "name" in room and old_id in room["name"]:
                        room["name"] = room["name"].replace(old_id, new_id)
                
                # Update connections
                if "connections" in room:
                    room["connections"] = [
                        id_mapping.get(conn, conn) for conn in room["connections"]
                    ]
        
        # Update layout grid
        if "map" in area_data and "layout" in area_data["map"]:
            for i, row in enumerate(area_data["map"]["layout"]):
                for j, cell in enumerate(row):
                    if cell in id_mapping:
                        area_data["map"]["layout"][i][j] = id_mapping[cell]

        return area_data
    
        

    def generate_unified_plot_file(self, module_data: Dict[str, Any], areas: List[str], module_name: str):
        """Generate unified module plot file"""
        print("DEBUG: [Module Generator] Generating unified module plot file...")
        
        module_dir = f"modules/{module_name.replace(' ', '_')}"
        
        # Get plot stages to determine progression
        plot_stages = module_data.get("mainPlot", {}).get("plotStages", [])
        if not plot_stages:
            print("DEBUG: [Module Generator] Warning: No plot stages found in module data")
            return
        
        # Sort areas by recommended level
        area_files = {}
        for area_id in areas:
            try:
                with open(f"{module_dir}/{area_id}.json", 'r') as f:
                    area_files[area_id] = json.load(f)
            except (IOError, json.JSONDecodeError):
                print(f"DEBUG: [Module Generator] Warning: Could not load area file {area_id}")
        
        sorted_areas = sorted([(area_id, area_files[area_id].get("recommendedLevel", 1)) 
                              for area_id in areas if area_id in area_files],
                             key=lambda x: x[1])
        sorted_area_ids = [a[0] for a in sorted_areas]
        
        # Create unified plot structure
        module_plot = {
            "plotTitle": module_data.get("moduleName", "Unknown Module"),
            "mainObjective": module_data.get("mainPlot", {}).get("mainObjective", ""),
            "plotPoints": []
        }
        
        # Generate plot points
        side_quest_counter = 1
        for i, stage in enumerate(plot_stages):
            # Assign to appropriate area based on progression
            target_area_index = min(i, len(sorted_area_ids) - 1)
            area_id = sorted_area_ids[target_area_index]
            
            # Create plot point
            plot_point = {
                "id": f"PP{i+1:03d}",
                "title": stage.get("stageName", f"Plot Point {i+1}"),
                "description": stage.get("stageDescription", ""),
                "location": area_id,  # Use area ID, not specific room
                "nextPoints": [f"PP{i+2:03d}"] if i < len(plot_stages) - 1 else [],
                "status": "not started",
                "plotImpact": "",
                "sideQuests": []
            }
            
            # Generate side quests based on key NPCs and events
            key_npcs = stage.get("keyNPCs", [])
            major_events = stage.get("majorEvents", [])
            
            # Create 1-2 side quests per plot point
            for j in range(min(2, max(1, len(key_npcs)))):
                side_quest = {
                    "id": f"SQ{side_quest_counter:03d}",
                    "title": f"Side Quest: {key_npcs[j] if j < len(key_npcs) else 'Additional Investigation'}",
                    "description": f"A quest involving {key_npcs[j] if j < len(key_npcs) else 'local concerns'} that may provide useful information or resources.",
                    "involvedLocations": [area_id],
                    "status": "not started",
                    "plotImpact": "Completing this quest provides advantages in the main plot."
                }
                plot_point["sideQuests"].append(side_quest)
                side_quest_counter += 1
            
            if "completedScenes" in stage:
                plot_point["completedScenes"] = stage["completedScenes"]
            if "publicLead" in stage:
                plot_point["publicLead"] = stage["publicLead"]
            module_plot["plotPoints"].append(plot_point)

        from utils.completed_scenes import clean_scenes
        clean_scenes(module_plot, [room.get("locationId") for area in area_files.values()
                                   for room in area.get("locations", []) if isinstance(room, dict)])
        from utils.quest_leads import clean_leads
        clean_leads(module_plot, [room for area in area_files.values() for room in area.get("locations", [])])
        
        # Save unified plot file
        save_json_safely(f"{module_dir}/module_plot.json", module_plot)
        print(f"DEBUG: [Module Generator] Generated unified module plot file with {len(module_plot['plotPoints'])} plot points")
    
    def save_module(self, module_data: Dict[str, Any], filename: str = None):
        """Save module data to file"""
        # Create module_name for directory creation
        module_name = module_data['moduleName']
        module_dir = f"modules/{module_name.replace(' ', '_')}"
        
        # Create module directory
        os.makedirs(module_dir, exist_ok=True)
        
        # Note: *_module.json files are not used in current architecture
        # Module data is now stored in individual component files and world registry
        
        # Generate all areas
        areas = self.generate_all_areas(module_data, module_name)
        
        # Generate unified plot file
        self.generate_unified_plot_file(module_data, areas, module_name)
        
        # Create party tracker file
        # party_tracker = {
        #     "module": module_name,
        #     "partyMembers": [],
        #     "partyNPCs": [],
        #     "worldConditions": {
        #         "currentAreaId": areas[0] if areas else "",
        #         "currentLocationId": "R01",  # Default to first room
        #         "time": {
        #             "day": 1,
        #             "hour": 8,
        #             "minute": 0,
        #             "timeOfDay": "morning"
        #         },
        #         "weather": "clear",
        #         "events": []
        #     },
        #     "notes": ""
        # }
        # 
        # save_json_safely(party_tracker, f"{module_dir}/party_tracker.json")
        
        # Run module debugger for validation
        from module_debugger import ModuleDebugger
        print("DEBUG: [Module Generator] Validating complete module structure...")
        debugger = ModuleDebugger()
        debugger.module_path = module_dir
        debugger.load_schemas()
        debugger.load_module_files()
        debugger.validate_schema_compliance()
        debugger.validate_references()
        debugger.validate_party_tracker()
        debugger.check_structural_issues()
        debugger.simulate_script_loading()
        
        # Generate validation report
        report = debugger.generate_report()
        
        # Save validation report
        validation_data = {
            "timestamp": datetime.now().isoformat(),
            "errors": debugger.errors,
            "warnings": debugger.warnings
        }
        save_json_safely(f"{module_dir}/validation_report.json", validation_data)
        
        print(f"DEBUG: [Module Generator] Validation complete - {len(debugger.errors)} errors, {len(debugger.warnings)} warnings")
        print(f"DEBUG: [Module Generator] Validation report saved to {module_dir}/validation_report.json")

        # Create a module summary markdown file
        with open(f"{module_dir}/MODULE_SUMMARY.md", "w") as f:
            f.write(f"# {module_name}\n\n")
            f.write(f"{module_data.get('moduleDescription', '')}\n\n")
            f.write("## Areas\n\n")
            for area_id in areas:
                f.write(f"- {area_id}\n")
            f.write("\n## Main Objective\n\n")
            f.write(f"{module_data.get('mainPlot', {}).get('mainObjective', '')}\n\n")
            f.write("## Antagonist\n\n")
            f.write(f"{module_data.get('mainPlot', {}).get('antagonist', '')}\n\n")
        
        return areas
