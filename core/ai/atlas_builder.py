#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""
Atlas Builder - Assembles all area files into a complete world atlas for AI navigation
Production version that uses area files (not map files) for complete connectivity
"""

import copy
import os
from typing import Optional, Dict, Any, Tuple
from pathlib import Path

from utils.path_encounter_analyzer import build_active_module_snapshot, _id_list, _read_json_object


ATLAS_CAUTION = "This atlas identifies places; it does not authorize movement or reveal facts to the player."


def _module_reference_facts(entry) -> str:
    """\" [Level a-b]; starting location: name [id] in area [id]\" from the registry entry, or \"\"."""
    if not isinstance(entry, dict):
        return ""
    out = ""
    level = entry.get("levelRange")
    if isinstance(level, dict) and (level.get("min") is not None or level.get("max") is not None):
        out += f" [Level {level.get('min', '?')}-{level.get('max', '?')}]"
    start = entry.get("startingLocation")
    if isinstance(start, dict) and start.get("locationId") and start.get("areaId"):
        out += (f"; starting location: {start.get('locationName', 'Unknown Location')} [{start['locationId']}]"
                f" in {start.get('areaName', 'Unknown Area')} [{start['areaId']}]")
    return out


def _known_journey_facts(registry, current_module: str, module: str) -> str:
    """\"; known journey: ...\" for the join between the current module and
    this one (C12: the way the party already crossed, utils/module_joins.py),
    or \"\"."""
    from utils import module_joins
    from core.nql.travel import floor_minutes
    joins = registry.get("joins")
    pair = {current_module.replace(" ", "_"), module.replace(" ", "_")}
    for join in joins if isinstance(joins, list) else []:
        if module_joins.valid(join) and set(module_joins.modules_of(join)) == pair:
            ends = {join[k]["module"].replace(" ", "_"): join[k]["location"] for k in ("gateway", "entry")}
            return (f"; known journey: from {ends[current_module.replace(' ', '_')]} here to "
                    f"{ends[module.replace(' ', '_')]} there, {join['minutes']} min at normal pace "
                    f"(at least {floor_minutes(join['minutes'])} min at a fast pace)")
    return ""


def format_installed_module_references(current_module: str, modules_root: str = "modules") -> str:
    """Share foreign identities with T067 and T065 without pooling route graphs (#307 A2)."""
    lines = [
        "=== INSTALLED MODULE REFERENCES ===",
        "Advisory identities only, not routes, travel permission, or player knowledge.",
        "The current-module atlas is not the whole world. Missing references are not proof of global absence.",
        "Any proposed destination still requires live target lookup and travel preflight.",
    ]
    try:
        registry = _read_json_object(Path(modules_root) / "world_registry.json")
        modules = registry.get("modules")
        if not isinstance(modules, dict):
            raise ValueError("registry modules must be an object")
    except (OSError, ValueError) as exc:
        lines.append(f"Registry references unavailable ({type(exc).__name__}); no absence conclusion is supported.")
        lines.append(_bestiary_keys_line(current_module, modules_root))
        return "\n".join(lines)
    from core.generators.module_stitcher import ModuleStitcher
    for module in sorted(modules):
        if module.replace(" ", "_") == current_module.replace(" ", "_"):
            continue
        # #720: a module that is not joined (a bare registry stub) is not
        # offered; the player was already told it could not be joined.
        if not ModuleStitcher.is_joined_registry_module(registry, module):
            continue
        # C3: the level range and the recorded starting location are told here
        # once (the DM Note used to carry them); registry facts only, no lookup.
        facts = _module_reference_facts(modules.get(module))
        facts += _known_journey_facts(registry, current_module, module)
        try:
            snapshot = build_active_module_snapshot(module, modules_root)
        except (OSError, ValueError, TypeError) as exc:
            lines.append(f"Module: {module}{facts}; SOURCE READ unavailable ({type(exc).__name__}); target lookup still required.")
            continue
        lines.append(f"Module: {snapshot['module_name']}{facts}")
        for kind, records in (
            ("LIVE SOURCE LABELS", snapshot["source_records"]),
            ("PRISTINE REFERENCE ONLY, NOT LIVE", snapshot["reference_records"]),
        ):
            for source in records:
                area = source.get("area")
                if not isinstance(area, dict):
                    continue
                lines.append(f"  {kind}: area {area.get('areaId', '')} ({area.get('areaName', '')})")
                locations = area.get("locations")
                for location in locations if isinstance(locations, list) else []:
                    if isinstance(location, dict):
                        lines.append(f"    {location.get('locationId', '')} ({location.get('name', '')})")
        for issue in snapshot["validation_errors"]:
            lines.append(f"  SOURCE DIAGNOSTIC: {issue['code']}: {issue['message']}")
        for issue in snapshot["read_errors"]:
            lines.append(f"  SOURCE READ: {issue['kind']}: {issue['source_file']}")
    lines.append(_bestiary_keys_line(current_module, modules_root))
    return "\n".join(lines)


def _bestiary_keys_line(current_module=None, modules_root: str = "modules") -> str:
    """The monster keys a createEncounter may name in monsterKeys
    (#293/typed-monster-key): the compendium's and the current module's own
    monster files (#1997). Play writes only minted files (never listed) and
    compendium keys (already listed), so the line changes only when the
    module's own sheets are built, and stays the same from turn to turn."""
    from core.combat.monster_keys import bestiary_keys

    return "bestiaryKeys: " + ", ".join(bestiary_keys(current_module, modules_root))

def extract_location_info(location: Dict[str, Any], roster: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Extract key information from a location. Who is there comes from the
    engine's view (P4-f); the authored lists are read only when the view is
    unavailable."""
    if roster is not None:
        npc_names = list(roster.get("people") or [])
        has_monsters = bool(roster.get("hostile"))
    else:
        npcs = location.get("npcs", [])
        npcs = npcs if isinstance(npcs, list) else []
        npc_names = [npc["name"] for npc in npcs if isinstance(npc, dict) and isinstance(npc.get("name"), str)]
        has_monsters = bool(location.get("monsters"))
    return {
        "id": location.get("locationId"),
        "name": location.get("name", "Unknown"),
        "type": location.get("type", "unknown"),
        "connectivity": _id_list(location.get("connectivity")),
        "areaConnectivity": _id_list(location.get("areaConnectivity")),
        "areaConnectivityId": _id_list(location.get("areaConnectivityId")),
        "npcs": npc_names,
        "dangerLevel": location.get("dangerLevel", "unknown"),
        "hasTraps": bool(location.get("traps")),
        "hasMonsters": has_monsters,
        "hasTreasure": bool(location.get("treasures")) or bool(location.get("lootTable"))
    }

def build_atlas_for_module(
    module_name: str, modules_root: str = "modules", *, snapshot=None, module_roster=None,
) -> Dict[str, Any]:
    """Render the same detached source records used by travel preflight (#303)."""
    # P4-f: one engine view for the whole module; None while unavailable. A
    # caller that already holds the roster (the C4 cache key) passes it in.
    if module_roster is None:
        try:
            from core.nql import occupants as _occupants
            module_roster = _occupants.module_roster(module_name)
        except Exception:
            module_roster = None
    if snapshot is None:
        snapshot = build_active_module_snapshot(module_name, modules_root)
    if snapshot["module_name"] != module_name.replace(" ", "_"):
        raise ValueError("atlas snapshot belongs to a different module")
    
    atlas = {
        "atlas_version": "2.0",
        "module": snapshot["module_name"],
        "validation_errors": list(snapshot["validation_errors"]),
        "read_errors": snapshot.get("read_errors", []),
        "reference_records": snapshot.get("reference_records", []),
        "areas": {},
        "inter_area_connections": [],
        "statistics": {
            "total_areas": 0,
            "total_locations": 0,
            "total_npcs": 0,
            "total_connections": 0
        }
    }
    
    # First pass: Load all areas and their locations
    for source in snapshot["source_records"]:
        area_data = source.get("area")
        if not area_data:
            continue
        
        area_id = area_data.get("areaId")
        if not isinstance(area_id, str) or not area_id or area_id in atlas["areas"]:
            continue
            
        # Extract area information
        desc = area_data.get("areaDescription", "")
        
        area_entry = {
            "name": area_data.get("areaName", "Unknown Area"),
            "type": area_data.get("areaType", "unknown"),
            "description": desc,
            "dangerLevel": area_data.get("dangerLevel", "unknown"),
            "recommendedLevel": area_data.get("recommendedLevel", 0),
            "locations": {}
        }
        
        # Extract all locations in this area
        locations = area_data.get("locations", [])
        for location in locations if isinstance(locations, list) else []:
            if not isinstance(location, dict):
                continue
            loc_id = location.get("locationId")
            if isinstance(loc_id, str) and loc_id and loc_id not in area_entry["locations"]:
                npcs = location.get("npcs", [])
                if not isinstance(npcs, list) or any(
                    not isinstance(npc, dict) or not isinstance(npc.get("name"), str)
                    for npc in npcs
                ):
                    atlas["validation_errors"].append({
                        "code": "invalid_npc_labels",
                        "message": f"Area {area_id} location {loc_id} has malformed NPC labels; usable location identities remain listed.",
                    })
                loc_info = extract_location_info(
                    location, module_roster.get(loc_id) if module_roster is not None else None
                )
                area_entry["locations"][loc_id] = loc_info
                
                # Track inter-area connections
                for i, area_conn in enumerate(loc_info.get("areaConnectivity", [])):
                    target_id = loc_info["areaConnectivityId"][i] if i < len(loc_info["areaConnectivityId"]) else "?"
                    atlas["inter_area_connections"].append({
                        "from_area": area_id,
                        "from_location": loc_id,
                        "from_name": loc_info["name"],
                        "to_area": "?",  # We'll resolve this in second pass
                        "to_location": target_id,
                        "to_name": area_conn
                    })
                
                # Update statistics
                atlas["statistics"]["total_npcs"] += len(loc_info.get("npcs", []))
        
        atlas["areas"][area_id] = area_entry
        atlas["statistics"]["total_areas"] += 1
        atlas["statistics"]["total_locations"] += len(area_entry["locations"])
    
    # Second pass: Resolve which area each connection goes to
    for connection in atlas["inter_area_connections"]:
        target_loc_id = connection["to_location"]
        # Search all areas for this location ID
        for area_id, area_data in atlas["areas"].items():
            if target_loc_id in area_data["locations"]:
                connection["to_area"] = area_id
                break
    
    # Third pass: Check for bidirectional connections
    for i, conn in enumerate(atlas["inter_area_connections"]):
        # Look for reverse connection
        reverse_found = False
        for other_conn in atlas["inter_area_connections"]:
            if (other_conn["from_location"] == conn["to_location"] and 
                other_conn["to_location"] == conn["from_location"]):
                reverse_found = True
                break
        conn["bidirectional"] = reverse_found
    
    # Count total connections
    for area_data in atlas["areas"].values():
        for location in area_data["locations"].values():
            atlas["statistics"]["total_connections"] += len(location.get("connectivity", []))
    
    return atlas


# C4: the atlas is built once per (module, engine revision, area-file stamps)
# and reused across the rebuild, the attempt and the review request. The
# engine revision is represented by the module roster the engine returns at
# the live_state revision (occupants caches it per document stamp) and is
# compared by value; the area files by (name, mtime_ns, size). A build that
# saw a read error, or ran without the engine roster, is never cached.
_ATLAS_CACHE: Dict[Tuple[str, str], Tuple[Any, Any, Dict[str, Any]]] = {}
_ATLAS_BUILD_COUNTS = {"built": 0, "reused": 0}


def _area_file_stamps(module_name: str, modules_root: str):
    """((dir, name, mtime_ns, size), ...) over every JSON file the snapshot
    may read (areas/ and the module root), or None when a stat fails."""
    module_dir = Path(modules_root) / module_name.replace(" ", "_")
    stamps = []
    for directory in (module_dir / "areas", module_dir):
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
                for entry in entries:
                    if not entry.name.endswith(".json") or not entry.is_file():
                        continue
                    st = entry.stat()
                    stamps.append((directory.name, entry.name, st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return tuple(stamps)


def atlas_cache_stamps(module_name: str, modules_root: str = "modules"):
    """The area-file stamps a caller takes BEFORE reading its own snapshot,
    so the cache entry built from that snapshot is never newer than its
    content (a file changed after the read misses on the next call)."""
    return _area_file_stamps(str(module_name or "").replace(" ", "_"), modules_root)


def cached_atlas_for_module(module_name: str, modules_root: str = "modules", *,
                            snapshot=None, stamps=None, busy_raises=None) -> Dict[str, Any]:
    """The atlas dict for the module, built once per (module, engine
    revision, area-file stamps). Same value as build_atlas_for_module.

    A caller holding a busy-checked travel snapshot (the attempt and the
    review request, #303) passes it with the stamps it took before reading
    it: a miss then renders that snapshot (the same records as travel
    preflight, no second read) and caches it only when the stamps were taken
    before the read. Without a snapshot the function reads once itself.
    S8 R7: ``busy_raises`` bounds the engine read (module_roster) and raises
    that class when the transition fence stays busy."""
    module = str(module_name or "").replace(" ", "_")
    key = (os.path.abspath(modules_root), module)
    if snapshot is None:
        stamps = _area_file_stamps(module, modules_root)
    try:
        from core.nql import occupants as _occupants
        roster = _occupants.module_roster(module, busy_raises=busy_raises)
    except Exception as exc:
        if busy_raises is not None and isinstance(exc, busy_raises):
            raise
        roster = None
    hit = _ATLAS_CACHE.get(key)
    if (hit is not None and stamps is not None and roster is not None
            and hit[0] == stamps and hit[1] == roster):
        _ATLAS_BUILD_COUNTS["reused"] += 1
        return copy.deepcopy(hit[2])
    atlas = build_atlas_for_module(module, modules_root, snapshot=snapshot, module_roster=roster)
    _ATLAS_BUILD_COUNTS["built"] += 1
    if stamps is not None and roster is not None and not atlas.get("read_errors"):
        _ATLAS_CACHE[key] = (stamps, copy.deepcopy(roster), copy.deepcopy(atlas))
    try:
        from utils.enhanced_logger import debug
        debug("ATLAS: built for %s (built=%d reused=%d)" % (
            module, _ATLAS_BUILD_COUNTS["built"], _ATLAS_BUILD_COUNTS["reused"]),
            category="module_management")
    except Exception:
        pass
    return atlas


def atlas_build_counts() -> Dict[str, int]:
    """Process-wide {built, reused} counts, for the capture metadata."""
    return dict(_ATLAS_BUILD_COUNTS)


def build_atlas_text(module_name: str, current_location_id: Optional[str] = None,
                     modules_root: str = "modules") -> str:
    """The atlas block as sent to the DM, from the cached atlas."""
    return format_atlas_for_conversation(
        cached_atlas_for_module(module_name, modules_root), current_location_id)


def format_atlas_location_lines(loc_id: str, loc_data: Dict[str, Any]) -> list[str]:
    """The location row and its outgoing inter-area links in the atlas."""
    loc_line = f"    {loc_id}: {loc_data['name']} ({loc_data['type']})"
    if loc_data.get("connectivity"):
        loc_line += f" -> [{', '.join(loc_data['connectivity'])}]"

    # #1359: traps, monsters and treasure at other places are DM-only records
    # (the destination projection excludes them); the engine owns halts,
    # Current Location owns who is here.
    if loc_data.get("npcs"):
        loc_line += f" <NPCs: {', '.join(loc_data['npcs'])}>"

    lines = [loc_line]
    for index, connection in enumerate(loc_data.get("areaConnectivity") or []):
        targets = loc_data["areaConnectivityId"]
        target_id = targets[index] if index < len(targets) else "?"
        lines.append(f"      +--> To {connection} ({target_id})")
    return lines


def format_current_place_atlas_lines(snapshot, area_id, location_id):
    """Advisory topology for a valid place in this attempt's snapshot."""
    if not isinstance(area_id, str) or not area_id or not isinstance(location_id, str) or not location_id:
        return []
    node = snapshot.get("nodes", {}).get(location_id)
    if (not isinstance(node, dict) or node.get("area_id") != area_id
            or node.get("location_id") != location_id or location_id in snapshot.get("invalid_location_ids", ())):
        return []
    location = node.get("location_data")
    if not isinstance(location, dict) or location.get("locationId") != location_id:
        return []
    # The canonical scene record supplies occupants. This row only supplies exits.
    return format_atlas_location_lines(location_id, extract_location_info(location, {}))


def format_atlas_for_conversation(atlas: Dict[str, Any], current_location_id: Optional[str] = None) -> str:
    # #1359: no line carries a per-place trap, hostile or treasure marker, so
    # the text no longer depends on current_location_id (kept for callers).
    """Format atlas into a complete world map for conversation context"""
    lines = []
    lines.append("=== COMPLETE MODULE WORLD ATLAS ===")
    lines.append(f"Module: {atlas['module']}")
    lines.append(f"Areas: {atlas['statistics']['total_areas']}, Locations: {atlas['statistics']['total_locations']}, NPCs: {atlas['statistics']['total_npcs']}")
    lines.append("")
    
    # Build complete location connectivity graph
    lines.append("WORLD MAP STRUCTURE:")
    lines.append("")
    
    for area_id, area_data in atlas.get("areas", {}).items():
        lines.append(f"AREA {area_id}: {area_data['name']} ({area_data['type']})")
        lines.append(f"  Danger Level: {area_data.get('dangerLevel', 'unknown')}, Recommended Level: {area_data.get('recommendedLevel', '?')}")
        
        if area_data.get("locations"):
            lines.append("  Locations:")
            for loc_id, loc_data in area_data["locations"].items():
                lines.extend(format_atlas_location_lines(loc_id, loc_data))

        lines.append("")  # Blank line between areas
    
    # Add inter-area connection summary
    if atlas.get("inter_area_connections"):
        lines.append("INTER-AREA CONNECTIONS:")
        # Group connections to show bidirectionality
        shown_connections = set()
        for conn in atlas["inter_area_connections"]:
            # Create a connection key to avoid showing duplicates
            conn_key = tuple(sorted([f"{conn['from_area']}:{conn['from_location']}", 
                                    f"{conn['to_area']}:{conn['to_location']}"]))
            if conn_key in shown_connections:
                continue
            shown_connections.add(conn_key)
            
            if conn["to_area"] != "?":
                if conn.get("bidirectional"):
                    # Bidirectional connection
                    lines.append(f"  {conn['from_area']}:{conn['from_location']} ({conn['from_name']}) <--> {conn['to_area']}:{conn['to_location']} ({conn['to_name']}) [BIDIRECTIONAL]")
                else:
                    # One-way connection
                    lines.append(f"  {conn['from_area']}:{conn['from_location']} ({conn['from_name']}) --> {conn['to_area']}:{conn['to_location']} ({conn['to_name']}) [ONE-WAY]")
            else:
                lines.append(f"  {conn['from_area']}:{conn['from_location']} ({conn['from_name']}) --> ??? ({conn['to_name']}) [BROKEN]")
        lines.append("")
    
    # Add navigation summary
    lines.append("NAVIGATION SUMMARY:")
    lines.append(f"  Total Connections: {atlas['statistics']['total_connections']}")
    lines.append(f"  Inter-Area Transitions: {len(atlas.get('inter_area_connections', []))}")
    lines.append(ATLAS_CAUTION)
    if atlas.get("reference_records"):
        lines.append("PRISTINE REFERENCE LABELS ONLY (not live destinations or route permission):")
        for source in atlas["reference_records"]:
            area = source["area"]
            lines.append(f"  AREA {area['areaId']}: {area.get('areaName', '')}")
            for location in area["locations"]:
                if isinstance(location, dict):
                    lines.append(f"    {location.get('locationId', '')}: {location.get('name', '')}")
    if atlas.get("validation_errors") or atlas.get("read_errors"):
        lines.append("SOURCE DIAGNOSTICS (do not interpret unreadable content as absence):")
        for issue in atlas.get("validation_errors", []):
            lines.append(f"  {issue['code']}: {issue['message']}")
        for issue in atlas.get("read_errors", []):
            lines.append(f"  {issue['kind']}: {issue['source_file']}")
    
    return "\n".join(lines)
