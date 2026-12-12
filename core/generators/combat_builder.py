# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

import json
import random
import sys
import os
import time
import uuid

# Add the project root to the Python path so we can import from utils, core, etc.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# #1681/#1682/#1717: a data root (NEQ_DATA_DIR) goes first, so its config.py is the
# one imported; this child is spawned with the install folder on its path.
from utils.data_root import apply_data_root_path
apply_data_root_path()

import subprocess
from termcolor import colored
import logging
import shutil
from core.effects.model import without_stat_block_grant_proof
from utils.module_path_manager import ModulePathManager
from utils.enhanced_logger import debug, info, warning, error, set_script_name
from utils.file_operations import safe_write_json
from utils.child_process import STOPPED_EXIT, ChildStopped, run_fenced, stop_file_set
from utils.provider_gateway import child_argv, take_from_argv

# Set script name for logging
set_script_name("combat_builder")

logging.basicConfig(filename='modules/logs/combat_builder.log', level=logging.DEBUG)

def format_type_name(name):
    from updates.update_character_info import normalize_character_name
    return normalize_character_name(name)


def _normalize_compendium_key(value):
    """Normalize a name/key for compendium lookup.

    Lowercases, drops anything that is not alphanumeric, and collapses
    runs of whitespace/punctuation into single underscores. This lets
    'Garrick the Innkeeper', 'garrick_the_innkeeper', and
    'garrick the innkeeper' all match the same compendium key.
    """
    if not value:
        return ""
    out = []
    prev_sep = False
    for ch in str(value).lower():
        if ch.isalnum():
            out.append(ch)
            prev_sep = False
        else:
            if not prev_sep and out:
                out.append("_")
            prev_sep = True
    # Trim trailing underscore if present.
    while out and out[-1] == "_":
        out.pop()
    return "".join(out)


def _lookup_npc_in_compendium(requested_name,
                              compendium_path="data/bestiary/npc_compendium.json"):
    """Look the requested NPC up in the central compendium.

    Returns the compendium entry dict on match, or None on miss /
    missing file / malformed file. Never raises -- callers fall through
    to AI generation when this returns None.

    Match strategy: an entry matches when its 'name' has the same
    character-file key as the requested name (format_type_name, the key
    every other path files the sheet under), so a pinned name is filed
    where the rest of the game looks for it. The compendium key is an
    image-asset id and is not compared (#445).
    """
    try:
        with open(compendium_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        # Missing or corrupt compendium must NEVER block production.
        # Log and let the caller proceed with the existing AI path.
        warning(
            f"COMPENDIUM_LOOKUP: skipped (path={compendium_path!r}, "
            f"reason={type(exc).__name__}: {exc})",
            category="combat_builder",
        )
        return None
    except Exception as exc:  # defensive: never raise out of this helper
        warning(
            f"COMPENDIUM_LOOKUP: unexpected error "
            f"({type(exc).__name__}: {exc})",
            category="combat_builder",
        )
        return None

    npcs = data.get("npcs") if isinstance(data, dict) else None
    if not isinstance(npcs, dict):
        return None

    if not isinstance(requested_name, str) or not requested_name.strip():
        return None
    needle = format_type_name(requested_name)
    if not needle:
        return None

    for entry in npcs.values():
        if not isinstance(entry, dict):
            continue
        entry_name = entry.get("name")
        if (isinstance(entry_name, str) and entry_name.strip()
                and format_type_name(entry_name) == needle):
            return entry
    return None

def load_json(file_name):
    try:
        with open(file_name, 'r', encoding='utf-8') as file:
            data = json.load(file)
        logging.debug(f"Successfully loaded JSON from {file_name}")
        return data
    except FileNotFoundError:
        logging.error(f"Error: File {file_name} not found.")
        print(colored(f"Error: File {file_name} not found.", "red"))
        return None
    except json.JSONDecodeError:
        logging.error(f"Error: Invalid JSON in {file_name}.")
        print(colored(f"Error: Invalid JSON in {file_name}.", "red"))
        return None

def backup_player_file(player_file):
    backup_file = f"{player_file}.bak"
    try:
        shutil.copy2(player_file, backup_file)
        logging.debug(f"Backed up player file to {backup_file}")
    except Exception as e:
        logging.error(f"Failed to backup player file: {str(e)}")

def save_json(file_name, data):
    """Atomically save JSON to file via safe_write_json.

    Routes through utils.file_operations.safe_write_json so a crash
    mid-write cannot corrupt the target file. Preserves the legacy
    (file_name, data) call order used by existing callers.
    """
    if safe_write_json(file_name, data):
        return True
    print(colored(f"Error saving to {file_name}: atomic write failed", "red"))
    return False

def get_current_area_id():
    with open("party_tracker.json", "r", encoding="utf-8") as file:
        party_tracker = json.load(file)
    return party_tracker["worldConditions"]["currentAreaId"]

def get_current_location():
    party_tracker = load_json("party_tracker.json")
    if not party_tracker:
        print(colored("Error: Failed to load party tracker.", "red"))
        return None
    return party_tracker.get("worldConditions", {}).get("currentLocationId")

def get_next_encounter_number(location):
    """Get the next available encounter number by scanning existing encounter files"""
    import glob
    
    # Look for all encounter files matching this location's pattern
    encounter_pattern = f"modules/encounters/encounter_{location}-E*.json"
    existing_files = glob.glob(encounter_pattern)
    
    if not existing_files:
        debug(f"No existing encounters found for location {location}", category="encounter_creation")
        return 1
    
    # Extract the numbers from existing encounter files
    numbers = []
    for file_path in existing_files:
        # Extract the number from filenames like "encounter_NC01-E1.json"
        try:
            filename = os.path.basename(file_path)
            # Split by '-E' and then by '.json' to get the number
            number_part = filename.split(f"{location}-E")[1].split(".json")[0]
            numbers.append(int(number_part))
        except (IndexError, ValueError) as e:
            warning(f"Could not parse encounter number from {file_path}: {e}", category="encounter_creation")
            continue
    
    if numbers:
        next_number = max(numbers) + 1
        info(f"Found {len(numbers)} existing encounters for {location}, next number: {next_number}", category="encounter_creation")
        return next_number
    else:
        return 1

def _get_party_level():
    """Compute the average party level from party_tracker.json + character
    files. Falls back to level 1 on any failure (file lock, missing files,
    parse errors). This mirrors the legacy fallback in monster_builder.main()
    but resolves the level in the parent process so we can forward it
    explicitly on the subprocess command line via --party-level. That way
    a transient read failure in the child does NOT silently degrade a
    level-8 party to a level-1 encounter (bugs CH-C1, CH-M3).
    """
    try:
        from utils.encoding_utils import safe_json_load
        party_tracker = safe_json_load("party_tracker.json")
        if not party_tracker or not party_tracker.get("partyMembers"):
            return 1
        path_manager = ModulePathManager(party_tracker.get("module", "").replace(" ", "_") or None)
        levels = []
        for character_name in party_tracker["partyMembers"]:
            character_data = safe_json_load(path_manager.get_character_path(character_name))
            if character_data:
                levels.append(character_data.get("level", 1))
        if levels:
            return round(sum(levels) / len(levels))
        # CH-C1: party_tracker had members but NONE of their character files
        # loaded -- a read failure, not a genuinely level-1 party. Make it
        # loud so a level-8 party silently getting CR 1/8 monsters is visible.
        error(
            "CH-C1: party_tracker lists members but no character files loaded; "
            "falling back to party_level=1 (encounter difficulty will be wrong). "
            f"members={party_tracker.get('partyMembers')}",
            category="combat_builder",
        )
        return 1
    except Exception as e:
        # CH-C1: a genuine read/parse failure (file lock, malformed JSON) must
        # not silently degrade the encounter to level 1. Surface it loudly.
        error(
            f"CH-C1: failed to compute party level ({e}); falling back to "
            "party_level=1 -- encounter difficulty may be wrong.",
            exception=e,
            category="combat_builder",
        )
        return 1


def _dexterity_modifier(data):
    try:
        return (int((data.get("abilities") or {})["dexterity"]) - 10) // 2
    except (AttributeError, KeyError, TypeError, ValueError):
        return 0


def _roll_initiative(data, sheet_backed, mode=None):
    """IN: one combatant's initiative.

    A character sheet (the player, an NPC or companion) is rolled by the rules
    engine: the sheet's initiative total (Dexterity, Alert, effect modifiers)
    and the roll mode its conditions impose. A monster stat block, or a sheet
    the engine cannot answer for, is d20 + its modifier (fail forward, the
    fight never waits for the engine). ``mode`` "disadvantage" is passed for
    a sleeper whose sheet states no condition that imposes it (#1900).
    """
    if not sheet_backed:
        return random.randint(1, 20) + _dexterity_modifier(data)
    reason = "engine returned no total"
    try:
        from core.nql import checks
        started = time.monotonic()
        result = checks.resolve(data, "initiative", mode=mode)
        elapsed_ms = (time.monotonic() - started) * 1000
        if result.ok and type(result.total) is int:
            info(
                "IN: engine initiative: %s [%.0f ms]" % (checks.describe(result), elapsed_ms),
                category="combat_builder",
            )
            return result.total
        reason = result.reason or reason
    except Exception as exc:  # engine wrapper faults never stop a fight
        reason = str(exc)
    bonus = data.get("initiative")
    if type(bonus) is not int:
        bonus = _dexterity_modifier(data)
    warning(
        "IN: %s initiative rolled without the engine (%s)" % (data.get("name"), reason),
        category="combat_builder",
    )
    roll = random.randint(1, 20)
    if mode == "disadvantage":
        roll = min(roll, random.randint(1, 20))
    return roll + bonus


# #1529: the parent's stop file (beside --result-file); None when run alone.
_STOP_FILE = None
# S8 class 4: the file beside --result-file where this build leaves its fence
# wait line for the parent to show; None when run alone.
WAIT_LINE_NAME = "fence-wait.txt"
_WAIT_LINE_FILE = None


def _leave_wait_line(line):
    """Leave the wait line for the parent (replaced whole, never partial)."""
    if not _WAIT_LINE_FILE:
        return
    try:
        with open(_WAIT_LINE_FILE + ".tmp", "w", encoding="utf-8") as handle:
            print(line, end="", file=handle)
        os.replace(_WAIT_LINE_FILE + ".tmp", _WAIT_LINE_FILE)
    except OSError:
        pass


def _fight_build_waits():
    """S8 class 4: the build's engine reads wait visibly; the parent shows
    the line (fight_build) from the wait line file."""
    from core.managers.campaign_manager import visible_waits

    return visible_waits("fight_build", show=_leave_wait_line if _WAIT_LINE_FILE else None)


def stop_requested():
    """Whether the parent asked this build to stop (stop file, or its result
    directory already removed)."""
    return stop_file_set(_STOP_FILE)


def _raise_if_stopped():
    if stop_requested():
        raise ChildStopped("encounter build stopped by the game")


def load_or_create_monster(monster_key, monster_type):
    """The stat block named by monster_key (#293/typed-monster-key); when it
    does not exist yet, one is generated from monster_type (the typed
    record's name, or the DM's name for a new creature) and saved under
    that key."""
    print(f"[COMBAT_BUILDER] Monster load/create: '{monster_type}' -> key '{monster_key}'")
    # Get current module from party tracker for consistent path resolution
    try:
        from utils.encoding_utils import safe_json_load
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    monster_file = path_manager.get_monster_path(monster_key)
    monster_data = load_json(monster_file) if os.path.exists(monster_file) else None
    if not monster_data:
        print(f"[COMBAT_BUILDER] Monster file not found, creating: {monster_file}")
        warning(f"MONSTER_LOADING: Monster loading ({monster_type}) - attempting creation", category="combat_builder")
        # Get the path to monster_builder.py relative to the current file
        current_dir = os.path.dirname(os.path.abspath(__file__))
        monster_builder_path = os.path.join(current_dir, "monster_builder.py")
        # Resolve party level here and pass it explicitly so the child
        # process is not vulnerable to a transient party_tracker.json read
        # failure silently falling back to level 1 (bug CH-M3).
        party_level = _get_party_level()
        from utils.encoding_utils import utf8_child_env
        _raise_if_stopped()
        # #1529: the grandchild is waited on like this process is: a stop ends
        # the wait inside the parent's grace (2 s here, 5 s there), and the
        # grandchild checks the same stop file before it saves.
        argv = [sys.executable, monster_builder_path, monster_type,
                "--party-level", str(party_level), "--key", monster_key]
        if _STOP_FILE:
            argv += ["--stop-file", _STOP_FILE]
        returncode, stdout, stderr = run_fenced(
            child_argv(argv), stop_check=_raise_if_stopped, grace=2.0, env=utf8_child_env())
        result = subprocess.CompletedProcess(argv, returncode, stdout, stderr)
        _raise_if_stopped()
        if result.returncode == 0:
            print(f"[COMBAT_BUILDER] Monster creation successful: {monster_type}")
            info(f"SUCCESS: Monster builder ({monster_type}) - PASS", category="combat_builder")
            if os.path.exists(monster_file):
                monster_data = load_json(monster_file)
                if not monster_data:
                    print(colored(f"Error: Failed to load newly created monster data for {monster_type}", "red"))
                    return None
            else:
                print(colored(f"Error: Monster file {monster_file} was not created", "red"))
                return None
        else:
            # Non-zero return code from monster_builder subprocess
            # MUST surface to the caller -- previously this returned
            # None, which generate_encounter() then returned silently,
            # leaving callers with no indication that the build failed
            # (CH-C1). Raise RuntimeError so the failure propagates.
            print(f"[COMBAT_BUILDER] Monster creation failed: {monster_type}")
            print(f"[COMBAT_BUILDER] Error output: {result.stderr}")
            error(f"FAILURE: Monster builder ({monster_type}) - FAIL", category="combat_builder")
            raise RuntimeError(
                f"monster_builder subprocess failed for "
                f"'{monster_type}' (exit code {result.returncode}): "
                f"{result.stderr}"
            )
    else:
        print(f"[COMBAT_BUILDER] Monster loaded from file: {monster_type}")
    return monster_data

def load_or_create_npc(npc_name):
    from updates.update_character_info import name_refusal
    from utils.status_words import status_word_refusal
    refusal = name_refusal(npc_name, status_words=False)
    if refusal:
        # #949: no sheet for a name that cannot name a character.
        warning(f"COMBAT_BUILDER: NPC not created: {refusal}", category="combat_builder")
        return None
    formatted_npc_name = format_type_name(npc_name)
    print(f"[COMBAT_BUILDER] NPC name normalization: '{npc_name}' -> '{formatted_npc_name}'")
    # Get current module from party tracker for consistent path resolution
    try:
        from utils.encoding_utils import safe_json_load
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    # Use the formatted/normalized name for file path
    npc_file = path_manager.get_character_path(formatted_npc_name)
    # A sheet that does not exist yet is the normal first use, not an error.
    npc_data = load_json(npc_file) if os.path.exists(npc_file) else None
    
    # Not under the normalized stem: the one sheet whose own name is this
    # name, else none. A near name is never matched to another NPC's sheet
    # (or to a backup); it is a new NPC, created below as for any new name
    # (#855, family 2 Part B).
    if not npc_data:
        from updates.update_character_info import find_character_file_fuzzy
        matched = find_character_file_fuzzy(npc_name)
        if matched:
            npc_file = path_manager.get_character_path(matched)
            npc_data = load_json(npc_file) if os.path.exists(npc_file) else None

    # CH-H2 (T5-4): consult the central NPC compendium BEFORE falling
    # through to AI generation. The compendium carries identity-only
    # records (canonical name + description); it does NOT contain stat
    # blocks (HP, AC, abilities, actions). To prevent NAME DRIFT without
    # losing the AI-generated stat block, on a compendium hit we PIN
    # the canonical name and then defer stat generation to npc_builder
    # by passing the canonical name into the subprocess. Future calls
    # for the same canonical name will resolve via the module-local
    # character file (named after the canonical form) and skip both
    # compendium lookup and AI generation entirely.
    if not npc_data:
        compendium_entry = _lookup_npc_in_compendium(npc_name)
        if compendium_entry is not None:
            canonical_name = compendium_entry.get("name") or npc_name
            print(f"[COMBAT_BUILDER] Compendium hit for '{npc_name}' "
                  f"-> canonical name '{canonical_name}' "
                  f"(stats deferred to npc_builder)")
            info(
                f"COMPENDIUM_HIT: NPC '{npc_name}' pinned to canonical "
                f"name '{canonical_name}'; stat block will be generated "
                f"by npc_builder",
                category="combat_builder",
            )
            # Re-resolve the target file path using the canonical name
            # so the subprocess output lands at the canonical location.
            # Subsequent calls for any surface form that maps to this
            # canonical name will find the file on disk.
            formatted_npc_name = format_type_name(canonical_name)
            npc_file = path_manager.get_character_path(formatted_npc_name)
            # Use the canonical name as the npc_name fed to npc_builder.
            # The subprocess prompt asks the AI to "create an NPC named
            # '<name>'", so the canonical name flows into the generated
            # JSON and the resulting filename.
            npc_name = canonical_name

    if not npc_data:
        # #1119: a sheet that exists still loads under any name; a new one is
        # never made for a name carrying a status word.
        refusal = status_word_refusal(npc_name)
        if refusal:
            warning(f"COMBAT_BUILDER: NPC not created: {refusal}", category="combat_builder")
            return None
        print(f"[COMBAT_BUILDER] NPC file not found, creating: {npc_file}")
        warning(f"NPC_LOADING: NPC loading ({npc_name}) - attempting creation", category="combat_builder")
        # Resolve party level here and pass it explicitly so npc_builder
        # does not silently fall back to "level 1-3" guidance for a
        # high-level party (bug CH-C1).
        party_level = _get_party_level()
        # The builder gets the NPC's name, not its file stem, and reports the
        # file it loaded or saved, which may be under another stem (#884).
        built = None
        _raise_if_stopped()
        try:
            from core.generators.npc_builder import build_npc_file_with_path, load_schema
            set_script_name("combat_builder")  # importing npc_builder renames the log prefix
            schema = load_schema("schemas/char_schema.json")
            if schema:
                built = build_npc_file_with_path(
                    npc_name, schema, npc_level=party_level, path_manager=path_manager,
                    stop_check=stop_requested,
                )
        except Exception as e:
            set_script_name("combat_builder")
            error(f"FAILURE: NPC builder ({npc_name}) raised", exception=e, category="combat_builder")
            built = None
        if built:
            npc_data, npc_file = built
            print(f"[COMBAT_BUILDER] NPC creation successful: {npc_name}")
            info(f"SUCCESS: NPC builder ({npc_name}) - PASS", category="combat_builder")
        else:
            print(f"[COMBAT_BUILDER] NPC creation failed: {npc_name}")
            error(f"FAILURE: NPC builder ({npc_name}) - FAIL", category="combat_builder")
            return None
    else:
        print(f"[COMBAT_BUILDER] NPC loaded from file: {npc_name}")
    return npc_data, npc_file

def player_sheet_path(path_manager, party_tracker, player):
    """The sheet path of createEncounter's player (#1258): the party member
    whose engine id (genesis.character_id, the id Party stats shows the DM)
    is the given string, an exact compare of a code-built id (D-KW-12); a
    name, or an id no single member carries, keeps the path its text names."""
    from core.nql import genesis
    from utils.encoding_utils import safe_json_load

    found = []
    for name in (party_tracker or {}).get("partyMembers") or []:
        path = path_manager.get_character_path(str(name))
        try:
            sheet = safe_json_load(path) if os.path.exists(path) else None
        except (OSError, ValueError):
            sheet = None  # an unreadable sheet is no member's match
        if isinstance(sheet, dict) and genesis.character_id(sheet) == player:
            found.append(path)
    if len(found) == 1:
        return found[0]
    return path_manager.get_character_path(player)

_UNREAD = object()


def _occupant_read(location_id):
    """The build's one read of the occupants document (#1902): the engine
    response (None when the engine or the document is unavailable). main()
    reads once and passes it to the recorded-death check and the build. A
    pure reader; a failed read returns _UNREAD and the build reads as before."""
    try:
        from core.nql import occupants

        tracker = load_json("party_tracker.json") or {}
        place = occupants.place_id(tracker.get("module") or "", location_id)
        with _fight_build_waits():
            return occupants.request(view=(place,), create=False)
    except Exception as exc:  # fail forward: the build reads for itself
        warning(f"MONSTER_KEY: occupants at {location_id} unavailable ({exc})", category="combat_builder")
        return _UNREAD


def _place_occupants(location_id, response=_UNREAD):
    """The engine occupants at the fight's place, by ID: the typed records a
    declared occupantIds slot names. A pure reader (the DM turn makes the
    document). Empty when the engine or the document is unavailable, and the
    slot then takes a listed or a new key (never a stop). ``response`` is the
    build's one occupants read when main() made it (#1902)."""
    try:
        from core.nql import occupants

        tracker = load_json("party_tracker.json") or {}
        place = occupants.place_id(tracker.get("module") or "", location_id)
        if response is _UNREAD:
            with _fight_build_waits():
                response = occupants.request(view=(place,), create=False)
        if not response or not response.get("ok"):
            return {}
        found = {
            occupant["id"]: dict(occupant)
            for occupant in (response.get("live_state") or {}).get("occupants") or []
            if isinstance(occupant, dict) and occupant.get("location") == place
            and isinstance(occupant.get("id"), str)
        }
        # #1837: a creature the area data marks a person ("person": true on
        # its authored entry, by id) falls unconscious at 0 like any person.
        # Set on this host view only; the engine document never holds it.
        for occupant in found.values():
            if occupant.get("kind") == "creatures" and occupants.authored_person(
                    tracker.get("module") or "", location_id, occupant["id"]):
                occupant["person"] = True
        return found
    except Exception as exc:  # fail forward: the fight still starts
        warning(f"MONSTER_KEY: occupants at {location_id} unavailable ({exc})", category="combat_builder")
        return {}


ROSTER_ADDED = "rosterAddedObserver"


def _proposed_side(encounter_data, participant_key):
    """The ``side`` the DM's scene proposal gives this participant key, or None."""
    scene = encounter_data.get("scene") if isinstance(encounter_data, dict) else None
    for item in (scene or {}).get("participants") or []:
        if isinstance(item, dict) and item.get("participantKey") == participant_key:
            return item.get("side")
    return None


def _listed_npc_occupant(place_occupants, npc_file, npc_name, taken, declared=None):
    """The occupant id of the person a listed NPC is (#1415 follow-up; ruling
    on #1403): among the person occupants at the fight's place, the one the
    DM declared for this NPC's own slot (``occupantIds["npc:N"]``), else the
    one whose id ends in the loaded sheet's file stem, else the one whose
    name or alias slugs to the sheet's name. Exactly one match, or None; a
    gone occupant (count 0) or an id already taken in this encounter is
    never used. Typed ids, code-owned identifiers and names only, never a
    near name."""
    from core.nql.occupants import _person_matches
    from utils.roster_conversion import slug

    people = [
        o for o in place_occupants.values()
        if o.get("kind") == "person" and o.get("count") != 0 and o.get("id") not in taken
    ]
    if declared and any(o.get("id") == declared for o in people):
        return declared
    stem = os.path.splitext(os.path.basename(str(npc_file)))[0]
    by_stem = [o for o in people if str(o.get("id")).rsplit("/", 1)[-1] == stem]
    if len(by_stem) == 1:
        return by_stem[0]["id"]
    if by_stem:
        return None
    want = slug(npc_name)
    by_name = [o for o in people if _person_matches(o, want)]
    return by_name[0]["id"] if len(by_name) == 1 else None


def _load_npc_sheet(npc_name, path_manager):
    """(sheet, path) for a name, load only (#1425): the exact stem, else the
    one sheet whose own name is this name. Never the compendium, never
    npc_builder, so no model call. None when there is no such sheet."""
    from updates.update_character_info import find_character_file_fuzzy

    npc_file = path_manager.get_character_path(format_type_name(npc_name))
    if not os.path.exists(npc_file):
        matched = find_character_file_fuzzy(npc_name)
        if not matched:
            return None
        npc_file = path_manager.get_character_path(matched)
        if not os.path.exists(npc_file):
            return None
    npc_data = load_json(npc_file)
    return (npc_data, npc_file) if isinstance(npc_data, dict) and npc_data.get("name") else None


def down_companion_marks(party_tracker):
    """#2147: the folded names and occupant ids of the roster companions whose
    sheet is down (combat_state.sheet_is_down: status not alive, or 0 HP or
    less), for the pre-write scene gate. Load only (_load_npc_sheet), no model
    call; a companion with no sheet counts as standing."""
    from core.combat.scene import _folded
    from core.managers.combat_state import sheet_is_down

    tracker = party_tracker if isinstance(party_tracker, dict) else {}
    entries = [
        entry for entry in tracker.get("partyNPCs") or []
        if isinstance(entry, dict) and _folded(entry.get("name"))
    ]
    if not entries:
        return frozenset()
    path_manager = ModulePathManager(str(tracker.get("module") or "").replace(" ", "_") or None)
    marks = set()
    for entry in entries:
        loaded = _load_npc_sheet(entry["name"], path_manager)
        if loaded and sheet_is_down(loaded[0]):
            marks.add(_folded(entry["name"]))
            if isinstance(entry.get("occupantId"), str) and entry["occupantId"]:
                marks.add(entry["occupantId"])
    return frozenset(marks)


def _sheet_dead(npc_data):
    """A sheet that records death: status dead, or 0 HP with no unconscious
    status and no stable or unconscious condition entry. Typed fields only."""
    status = str(npc_data.get("status") or "alive").strip().lower()
    if status == "dead":
        return True
    hit_points = npc_data.get("hitPoints")
    if not isinstance(hit_points, (int, float)) or hit_points > 0 or status == "unconscious":
        return False
    conditions = npc_data.get("condition_affected") or []
    held = {str(c).strip().lower() for c in conditions if isinstance(c, str)}
    return not held & {"stable", "unconscious"}


def _roster_candidates(place_occupants, party_tracker):
    """The named single persons present by record (#1425): person occupants
    at the fight's place with count 1, then the party's companions. Groups
    are never candidates. One entry per occupant id."""
    out, ids = [], set()
    for occupant_id, occupant in place_occupants.items():
        if occupant.get("kind") != "person" or occupant.get("count", 1) != 1 or occupant.get("range"):
            continue
        if isinstance(occupant.get("name"), str) and occupant["name"].strip():
            out.append({"name": occupant["name"], "occupantId": occupant_id,
                        "attitude": occupant.get("attitude"), "atPlace": True})
            ids.add(occupant_id)
    for entry in (party_tracker or {}).get("partyNPCs") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        occupant_id = entry.get("occupantId")
        if occupant_id in ids:
            continue
        out.append({"name": entry["name"], "occupantId": occupant_id, "attitude": None, "atPlace": False})
        if occupant_id:
            ids.add(occupant_id)
    return out


PENDING_SOURCE = "occupant"


def _pending_observer(candidate, present_names):
    """#1447: the observer creature for a person present at the fight's place
    whose sheet does not exist yet, from the occupant record alone: name,
    occupantId and side, with ``statsPending`` and no hit points, armor class
    or initiative (none are invented). The first intent that targets it
    builds the sheet (combat_orchestrator._ensure_targeted_sheets). None for
    a companion (a party member always has a sheet) or a name already in
    the fight."""
    if not candidate.get("atPlace") or not candidate.get("occupantId"):
        return None
    if candidate["name"] in present_names:
        return None
    return {
        "name": candidate["name"],
        "type": "npc",
        "npcType": format_type_name(candidate["name"]),
        "status": "alive",
        "conditions": [],
        "actions": {"actionType": "", "target": ""},
        "faction": "hostile" if candidate["attitude"] == "hostile" else "party",
        "occupantId": candidate["occupantId"],
        "statsPending": True,
    }


def _proposed_participant(encounter_data, participant_key):
    """The DM's scene proposal row for this participant key, or None."""
    scene = encounter_data.get("scene") if isinstance(encounter_data, dict) else None
    for item in (scene or {}).get("participants") or []:
        if isinstance(item, dict) and item.get("participantKey") == participant_key:
            return item
    return None


def _listed_pending_observer(encounter_data, npc_index, npc_name, place_occupants, encounter,
                             scene_sources, path_manager):
    """#1469: a listed npc the DM proposes as an observer (not initiative
    eligible) who has no sheet and is a present person at the place becomes
    the #1447 pending row under its own ``npc:N`` key: no T035 at the
    opening; the first intent that targets it builds the sheet. None keeps
    today's build (an active npc, a sheet, or no occupant to build from)."""
    own_slot = f"npc:{npc_index}"
    proposed = _proposed_participant(encounter_data, own_slot) or {}
    if proposed.get("participation") != "observer" or proposed.get("initiativeEligible") is not False:
        return None
    if _load_npc_sheet(npc_name, path_manager):
        return None
    declared_ids = encounter_data.get("occupantIds") or {}
    taken = {v for k, v in declared_ids.items() if isinstance(v, str) and k != own_slot}
    taken |= {c["occupantId"] for c in encounter["creatures"] if c.get("occupantId")}
    expected_file = path_manager.get_character_path(format_type_name(npc_name))
    occupant_id = _listed_npc_occupant(
        place_occupants, expected_file, npc_name, taken,
        declared=declared_ids.get(own_slot) if isinstance(declared_ids.get(own_slot), str) else None,
    )
    occupant = place_occupants.get(occupant_id) if occupant_id else None
    if not occupant:
        return None
    candidate = {"name": occupant.get("name") or npc_name, "occupantId": occupant_id,
                 "attitude": occupant.get("attitude"), "atPlace": True}
    pending = _pending_observer(candidate, {s["displayName"] for s in scene_sources})
    if pending is None:
        return None
    side = proposed.get("side")
    if side in ("hostile", "party"):
        pending["faction"] = side
    info(f"ROSTER: listed observer {candidate['name']} has no sheet; pending until targeted",
         category="combat_builder")
    return {
        "participantKey": own_slot,
        "creature": pending,
        "sourceKind": PENDING_SOURCE,
        "sourceRef": occupant_id,
        "displayName": candidate["name"],
    }


def _roster_observers(encounter, scene_sources, place_occupants, party_tracker,
                      encounter_data, path_manager):
    """Add each present named person the DM left out of the fight as an
    observer creature (#1425). Returns the added scene sources; they are
    kept out of the reconciled snapshot, since the DM proposed no key for
    them. The model still decides who fights."""
    present_ids = {v for v in (encounter_data.get("occupantIds") or {}).values() if isinstance(v, str)}
    present_ids |= {c.get("occupantId") for c in encounter["creatures"] if c.get("occupantId")}
    present_paths = {os.path.realpath(s["sourceRef"]) for s in scene_sources}
    present_names = {s["displayName"] for s in scene_sources}
    added = []
    for candidate in _roster_candidates(place_occupants, party_tracker):
        if candidate["occupantId"] and candidate["occupantId"] in present_ids:
            continue
        loaded = _load_npc_sheet(candidate["name"], path_manager)
        if not loaded:
            pending = _pending_observer(candidate, present_names)
            if pending is None:
                warning(f"ROSTER: no sheet for {candidate['occupantId'] or candidate['name']}, not added",
                        category="combat_builder")
                continue
            present_ids.add(candidate["occupantId"])
            present_names.add(candidate["name"])
            encounter["creatures"].append(pending)
            added.append(
                {
                    "participantKey": f"roster:{len(added)}",
                    "creature": pending,
                    "sourceKind": PENDING_SOURCE,
                    "sourceRef": candidate["occupantId"],
                    "displayName": candidate["name"],
                }
            )
            continue
        npc_data, npc_file = loaded
        if os.path.realpath(npc_file) in present_paths or npc_data["name"] in present_names:
            continue
        if _sheet_dead(npc_data):
            continue
        npc = {
            "name": npc_data["name"],
            "type": "npc",
            "npcType": format_type_name(npc_data["name"]),
            "initiative": _roll_initiative(npc_data, sheet_backed=True),
            "status": npc_data.get("status", "alive"),
            "conditions": npc_data.get("condition_affected", []),
            "actions": {"actionType": "", "target": ""},
            "currentHitPoints": npc_data.get("hitPoints", 10),
            "maxHitPoints": npc_data.get("maxHitPoints", 10),
            "armorClass": npc_data.get("armorClass", 10),
            "faction": "hostile" if candidate["attitude"] == "hostile" else "party",
        }
        if candidate["occupantId"]:
            npc["occupantId"] = candidate["occupantId"]
            present_ids.add(candidate["occupantId"])
        present_paths.add(os.path.realpath(npc_file))
        present_names.add(npc_data["name"])
        encounter["creatures"].append(npc)
        added.append(
            {
                "participantKey": f"roster:{len(added)}",
                "creature": npc,
                "sourceKind": "character",
                "sourceRef": str(npc_file),
                "displayName": npc_data["name"],
            }
        )
    return added


def generate_encounter(encounter_data, occupant_response=_UNREAD):
    from core.combat import boss_budget

    print(f"[COMBAT_BUILDER] Starting encounter generation with data: player={encounter_data.get('player')}, npcs={encounter_data.get('npcs', [])}, monsters={encounter_data.get('monsters', [])}")
    location = get_current_location()
    if not location:
        return None
    
    encounter_number = get_next_encounter_number(location)
    encounter_id = f"{location}-E{encounter_number}"
    
    encounter = {
        "encounterId": encounter_id,
        "creatures": []
    }
    scene_sources = []

    if "encounterSummary" in encounter_data:
        encounter["encounterSummary"] = encounter_data["encounterSummary"]
    copy_opening_action(encounter_data, encounter)

    # Add player
    # Get current module from party tracker for consistent path resolution
    party_tracker = None
    try:
        from utils.encoding_utils import safe_json_load
        party_tracker = safe_json_load("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
        path_manager = ModulePathManager(current_module)
    except:
        path_manager = ModulePathManager()  # Fallback to reading from file
    # #1551: the npc slots that are roster companions, by value.
    from core.combat.scene import companion_participant_keys
    companion_keys = companion_participant_keys(encounter_data, party_tracker)
    player_file = player_sheet_path(path_manager, party_tracker, encounter_data['player'])
    logging.debug(f"Attempting to load player data from {player_file}")
    
    backup_player_file(player_file)
    player_data = load_json(player_file)
    
    if not player_data:
        logging.error(f"Failed to load player data from {player_file}")
        print(colored(f"Error: Failed to load player data from {player_file}", "red"))
        # Attempt to load from backup
        backup_file = f"{player_file}.bak"
        player_data = load_json(backup_file)
        if player_data:
            logging.info(f"Loaded player data from backup file {backup_file}")
            print(colored(f"Loaded player data from backup file {backup_file}", "yellow"))
        else:
            return None

    public_player_data = without_stat_block_grant_proof(player_data)
    logging.debug(f"Loaded player data: {json.dumps(public_player_data, indent=2)}")

    player = {
        "name": player_data["name"],
        "type": "player",
        "initiative": _roll_initiative(player_data, sheet_backed=True),
        "status": player_data.get("status", "alive"),
        "conditions": player_data.get("condition_affected", []),
        "actions": {"actionType": "", "target": ""},
        "currentHitPoints": player_data["hitPoints"],
        "maxHitPoints": player_data["maxHitPoints"],
        "armorClass": player_data["armorClass"]
    }
    encounter["creatures"].append(player)
    scene_sources.append(
        {
            "participantKey": "player:0",
            "creature": player,
            "sourceKind": "character",
            "sourceRef": str(player_file),
            "displayName": player_data["name"],
            "sheet": player_data,
        }
    )

    # Add monsters. Each one's stat block is chosen by a typed key, never by
    # the name the DM wrote (#293/typed-monster-key, D-KW-12, D-TMK-1).
    from core.combat.monster_keys import bestiary, monster_key
    place_occupants = _place_occupants(location, occupant_response)
    module = path_manager.module_name
    markers, seeds, marker_source, person_price = boss_budget.load_budget_terms(module, location, place_occupants)
    listed = bestiary(path_manager.module_name)  # #1997: the module's own monster files too
    used_names = set()
    new_keys = {}
    for monster_index, monster_type in enumerate(encounter_data["monsters"]):
        slot = f"monster:{monster_index}"
        key, key_source, stock_name = monster_key(slot, encounter_data, place_occupants, listed)
        if key_source == "new" and isinstance(monster_type, str):
            # Slots the DM wrote with the same string in this one declaration
            # are one new kind of creature: one key, one generated stat block
            # (D-TMK-3: exact equality within one createEncounter, never a
            # lookup of stored data).
            key = new_keys.setdefault(monster_type, key)
        print(f"[COMBAT_BUILDER] Loading/creating monster: {monster_type} -> key {key} ({key_source})")
        info(f"MONSTER_KEY: {encounter_id} {slot} -> {key} ({key_source})", category="combat_builder")
        monster_data = load_or_create_monster(key, stock_name or monster_type)
        if not monster_data:
            return None

        # Copies are counted by the stat block's own name, so two keys whose
        # blocks share a name still give two names (the resolver keys by name).
        base_name = monster_data['name']
        monster_name, copy = base_name, 1
        while monster_name in used_names:
            copy += 1
            monster_name = f"{base_name}_{copy}"
        used_names.add(monster_name)

        monster = {
            "name": monster_name,
            "type": "enemy",
            "monsterType": key,
            "initiative": None if markers else _roll_initiative(monster_data, sheet_backed=False),
            "status": "alive",
            "conditions": [],
            "actions": {"actionType": "", "target": ""},
            "currentHitPoints": monster_data["hitPoints"],
            "maxHitPoints": monster_data["hitPoints"],
            # Typed combat reloads represented mechanics immediately before
            # accepting a provider result. Keep the encounter-instance AC
            # beside HP so that reload uses the same authoritative value as
            # intent resolution instead of the resolver's legacy default.
            "armorClass": monster_data.get("armorClass", 10),
        }
        # The engine's occupant this monster belongs to, when the DM declared
        # the fight by ID from the location's occupants list (P4-d). A missing
        # or unknown ID is settled by the host before combat starts.
        declared_id = (encounter_data.get("occupantIds") or {}).get(f"monster:{monster_index}")
        if isinstance(declared_id, str) and declared_id.startswith("occ:"):
            monster["occupantId"] = declared_id
            # #1837: a declared occupant the area marks a person falls
            # unconscious at 0 (combat_state.falls_unconscious).
            if (place_occupants.get(declared_id) or {}).get("person") is True:
                monster["person"] = True
        encounter["creatures"].append(monster)
        scene_sources.append(
            {
                "participantKey": f"monster:{monster_index}",
                "creature": monster,
                "sourceKind": "monster",
                "sourceRef": str(path_manager.get_monster_path(key)),
                "displayName": monster_data["name"],
                "sheet": monster_data,
            }
        )

    # Add NPCs
    npc_counts = {}
    npc_sheets = []
    for npc_index, npc_name in enumerate(encounter_data.get("npcs", [])):
        formatted_npc_type = format_type_name(npc_name)
        pending_source = _listed_pending_observer(
            encounter_data, npc_index, npc_name, place_occupants, encounter, scene_sources, path_manager
        )
        if pending_source:
            encounter["creatures"].append(pending_source["creature"])
            scene_sources.append(pending_source)
            continue
        loaded_npc = load_or_create_npc(npc_name)
        if not loaded_npc:
            return None
        npc_data, canonical_npc_file = loaded_npc

        npc_counts[formatted_npc_type] = npc_counts.get(formatted_npc_type, 0) + 1
        
        if npc_counts[formatted_npc_type] > 1:
            npc_full_name = f"{npc_data['name']}_{npc_counts[formatted_npc_type]}"
        else:
            npc_full_name = npc_data['name']

        npc = {
            "name": npc_full_name,
            "type": "npc",
            "npcType": formatted_npc_type,
            "initiative": None if markers else _roll_initiative(npc_data, sheet_backed=True),
            "status": npc_data.get("status", "alive"),
            "conditions": npc_data.get("condition_affected", []),
            "actions": {"actionType": "", "target": ""},
            "currentHitPoints": npc_data.get("hitPoints", 10),
            "maxHitPoints": npc_data.get("maxHitPoints", 10),
            "armorClass": npc_data.get("armorClass", 10)
        }
        declared_ids = encounter_data.get("occupantIds") or {}
        own_slot = f"npc:{npc_index}"
        taken = {v for k, v in declared_ids.items() if isinstance(v, str) and k != own_slot}
        taken |= {c["occupantId"] for c in encounter["creatures"] if c.get("occupantId")}
        occupant_id = _listed_npc_occupant(
            place_occupants, canonical_npc_file, npc_data["name"], taken,
            declared=declared_ids.get(own_slot) if isinstance(declared_ids.get(own_slot), str) else None,
        )
        if occupant_id:
            npc["occupantId"] = occupant_id
        # #1449: the DM's typed side for this slot sets the fight's faction.
        # #1551: a fighting npc must state one unless it is a roster companion
        # (reconcile_scene_manifest refuses it otherwise); a companion with no
        # side fights beside the party.
        side = _proposed_side(encounter_data, f"npc:{npc_index}")
        if side in ("hostile", "party"):
            npc["faction"] = side
        elif f"npc:{npc_index}" in companion_keys:
            npc["faction"] = "party"
        # Add the NPC to the encounter's creatures array
        encounter["creatures"].append(npc)
        npc_sheets.append((npc, npc_data))
        scene_sources.append(
            {
                "participantKey": f"npc:{npc_index}",
                "creature": npc,
                "sourceKind": "character",
                "sourceRef": str(canonical_npc_file),
                "displayName": npc_data["name"],
                "sheet": npc_data,
            }
        )

    award_basis = None
    if markers:
        from core.combat.scene import validate_scene_proposal_shape

        validate_scene_proposal_shape(encounter_data, companion_keys)
        decision, bindings = boss_budget.decide(
            encounter_data, scene_sources, companion_keys, markers, place_occupants, seeds, person_price=person_price,
        )
        if decision and decision["removedSlots"]:
            encounter_data, scene_sources = boss_budget.project(
                encounter_data, scene_sources, decision["removedSlots"], bindings,
            )
            encounter["creatures"] = [source["creature"] for source in scene_sources]
        for source in scene_sources:
            if "sheet" in source and source["creature"]["initiative"] is None:
                source["creature"]["initiative"] = _roll_initiative(
                    source["sheet"], sheet_backed=source["sourceKind"] == "character",
                )
        if decision:
            award_basis = decision.pop("personAwardBasis", None)
            boss_ids = decision.pop("bossOccupantIds")
            boss_budget.log_record(
                "BOSS_BUDGET",
                module=module, locationId=location, encounterId=encounter_id,
                bossOccupantIds=boss_ids, markerSource=marker_source, **decision,
            )

    roster_sources = _roster_observers(
        encounter, scene_sources, place_occupants, party_tracker, encounter_data, path_manager
    )

    # Every genuinely new encounter is typed-agentic. Persisted provenance,
    # never a hidden runtime selector, keeps old encounters on their existing
    # compatibility route.
    from core.combat.scene import reconcile_scene_manifest
    from core.managers.combat_state import ensure_combatant_ids, ensure_combat_state

    ensure_combatant_ids(encounter)
    canonical_snapshot = [
        {
            "participantKey": item["participantKey"],
            "combatantId": item["creature"]["combatantId"],
            "sourceKind": item["sourceKind"],
            "sourceRef": item["sourceRef"],
            "displayName": item["displayName"],
        }
        for item in scene_sources
    ]
    reconciled = reconcile_scene_manifest(encounter_data, canonical_snapshot, companion_keys)
    encounter["sceneFacts"] = reconciled["sceneFacts"]
    for item in roster_sources:
        row = {
            "combatantId": item["creature"]["combatantId"],
            "sourceKind": item["sourceKind"],
            "sourceRef": item["sourceRef"],
            "displayName": item["displayName"],
            "participation": "observer",
            "initiativeEligible": False,
            "persistence": "canonical_character",
            "provenance": ROSTER_ADDED,
        }
        if item["creature"].get("occupantId"):
            row["occupantId"] = item["creature"]["occupantId"]
        encounter["sceneFacts"]["participants"].append(row)
        reconciled["controllers"][item["creature"]["combatantId"]] = {
            "controller": "actor_agent",
            "revision": 0,
            "cause": ROSTER_ADDED,
            "scope": "encounter",
            "expiresAtRevision": None,
            "consentEventId": None,
        }
    # #1894 D-1894-5: the build's party-side sheets, for (B) the seat below
    # and (A) the held check in main(); this process only, never saved.
    party_sheets = [(player, player_data)] + [(row, sheet) for row, sheet in npc_sheets]
    _PARTY_SHEETS[:] = party_sheets
    _seat_sleepers(encounter, reconciled["sceneFacts"]["participants"], npc_sheets, place_occupants,
                   party_sheets=party_sheets)
    _apply_surprise(encounter, reconciled["sceneFacts"]["participants"])
    ensure_combat_state(
        encounter,
        new_encounter=True,
        pipeline_mode="agentic",
    )
    encounter["combatState"]["controllers"] = reconciled["controllers"]
    if award_basis is not None:
        boss, xp = award_basis
        encounter["combatState"]["bossPersonAwardXp"] = {
            "combatantId": boss["combatantId"], "occupantId": boss["occupantId"], "xp": xp,
        }
    tracker_snapshot = load_json("party_tracker.json") or {}
    expected_active = (
        tracker_snapshot.get("worldConditions", {}).get("activeCombatEncounter") or None
    )
    encounter["combatState"]["activation"] = {
        "activationId": "combat-activation:%s:%s"
        % (encounter["encounterId"], uuid.uuid4().hex),
        "encounterId": encounter["encounterId"],
        "expectedTrackerEncounterId": expected_active,
        "status": "preparing",
        "historyMarkerEncounterId": None,
        "trackerActivated": False,
    }

    return encounter

SURPRISE_EFFECT_NAME = "Surprised"


_PARTY_SHEETS = []
PARTY_HELD_CONDITIONS = ("incapacitated", "paralyzed", "petrified", "stunned")


def _seat_sleepers(encounter, participants, npc_sheets, place_occupants, party_sheets=()):
    """#1900: a hostile npc asleep (unconscious above 0 HP), active, eligible
    and a present person occupant is seated alive and asleep with the typed
    marker ``sleeperWake``; the wake goes on its sheet after activation
    (combat_manager). Its initiative has Disadvantage (SRD Surprise): the
    engine gives it from a stated unconscious, and it is passed when only the
    status says so. Fail open: a fault seats the rows as before."""
    from core.combat import sleeper

    try:
        found = sleeper.sleeper_rows(encounter, participants, npc_sheets, place_occupants)
        # #1894 D-1894-5 (B): a party-side sleep stated with no effect behind it.
        found += sleeper.party_sleeper_rows(encounter, participants, party_sheets)
        initiatives = [
            None if sleeper.states_unconscious(sheet) else _roll_initiative(sheet, True, mode="disadvantage")
            for _row, sheet in found
        ]
    except Exception as exc:
        warning("COMBAT_BUILDER: sleeper seating skipped (%s)" % exc, category="encounter_setup")
        return
    for (row, _sheet), initiative in zip(found, initiatives):
        sleeper.seat_sleeper(row)
        if initiative is not None:
            row["initiative"] = initiative


def _apply_surprise(encounter, participants):
    """Give each surprised monster a one-round incapacitating effect (#834).

    5e surprise: a creature that had not noticed the threat when the fight
    began cannot act on its first turn. The existing incapacitated-turn skip
    consumes that round 1 turn, and the effect expires at the end of round 1
    (its ID is not round-stamped, so the first end-of-round tick removes it).
    """
    from core.combat.resolver import _apply_encounter_effect_operation

    surprised = {
        item["combatantId"]
        for item in participants
        if item.get("surprised") and item.get("initiativeEligible")
    }
    for creature in encounter.get("creatures", []):
        combatant_id = creature.get("combatantId")
        if combatant_id not in surprised:
            continue
        if isinstance(creature.get("sleeperWake"), dict):
            # #1900: a sleeper's round 1 is its sheet's wake effect; a second
            # row copy would outlast the wake (C4 ends only the sheet's).
            continue
        _apply_encounter_effect_operation(
            creature,
            {
                "op": "add",
                "effect": {
                    "effectId": f"surprise-{combatant_id}",
                    "name": SURPRISE_EFFECT_NAME,
                    "description": "Caught unaware: cannot move, act or react in round 1.",
                    "incapacitates": True,
                    "roundsRemaining": 1,
                    "durationKind": "rounds",
                    "tickTrigger": "end_of_round",
                },
            },
        )
        creature["effectIncapacitated"] = True


def surprise_opening_rules(encounter, characters=None):
    """Name the creatures that open the fight surprised (#837).

    The engine already skips their round 1 turn; without this the opening
    narration has them shouting challenges and moving before anyone acts.
    """
    from core.managers.combat_state import combatant_presentation_name

    from core.combat import sleeper

    asleep = sleeper.opening_names(encounter, characters)
    asleep_ids = {creature.get("combatantId") for creature in asleep}
    names = [
        combatant_presentation_name(
            encounter, creature.get("combatantId"), creature.get("name")
        )
        for creature in encounter.get("creatures", [])
        if creature.get("combatantId") not in asleep_ids
        and any(
            isinstance(effect, dict) and effect.get("name") == SURPRISE_EFFECT_NAME
            for effect in creature.get("activeEffects") or []
        )
    ]
    sleepers = [
        combatant_presentation_name(encounter, creature.get("combatantId"), creature.get("name"))
        for creature in asleep
    ]
    lines = []
    if names:
        lines.append(
            "Surprise: " + ", ".join(names) + " did not notice the party until "
            "this moment and lose their round 1 turn. Narrate them caught off "
            "guard (startled, turning, scrambling for a weapon); before the party "
            "acts they make no attack, no move and no challenge or speech."
        )
    if sleepers:
        # #1900: a DM-note element for the opening narration only.
        lines.append(
            "Asleep: " + ", ".join(sleepers) + ". Asleep when the fight "
            "began, they stay asleep until struck or until round 1 ends, and "
            "make no move and no sound before then."
        )
    return " ".join(lines)


# #882: the longest declared opening action kept on the encounter.
OPENING_ACTION_LIMIT = 300


def copy_opening_action(encounter_data, encounter):
    """#882: keep the player's own declared first action on the encounter, to
    offer it at their first combat turn. The text is passed through, never
    read; anything but a non-empty string is dropped. #1334: one the DM marks
    as from an earlier turn (openingActionSource) is dropped too, so a restored
    or stale declaration is never offered; an absent source keeps it."""
    opening_action = encounter_data.get("openingAction")
    if encounter_data.get("openingActionSource") == "earlier_turn":
        if opening_action is not None:
            logging.debug("openingAction dropped: openingActionSource is earlier_turn")
        return
    if isinstance(opening_action, str) and opening_action.strip():
        encounter["openingAction"] = opening_action.strip()[:OPENING_ACTION_LIMIT]
        encounter["openingActionOffered"] = False
    elif opening_action is not None:
        logging.debug("openingAction dropped: not a non-empty string")


def opening_action_rules(encounter):
    """The opening note for a declared first action (#882), or ""."""
    text = encounter.get("openingAction")
    if not isinstance(text, str) or not text.strip():
        return ""
    text = text.strip()
    if not text.endswith((".", "!", "?")):
        text += "."
    return (
        "The player has declared their first action: " + text + " "
        "It is resolved on the player's turn: do not narrate it resolved and "
        "do not ask the player what they do."
    )



RESULT_VERSION = 1


def down_hostile_rows(encounter):
    """The hostile rows that make a built fight already over, else None (#1891).

    A fight whose own end rule (``all_hostiles_resolved``: every hostile in
    the victory set is dead, defeated or unconscious, or at 0 HP) holds when
    it is built has no one to fight; the loop would end it before anyone
    acts. Typed row values only. Never decided from turn eligibility: a
    surprised hostile cannot act in round 1, yet that is a fight.
    """
    from core.managers.combat_state import all_hostiles_resolved, normalize_status, victory_hostiles

    if not all_hostiles_resolved(encounter):
        return None
    return [
        {
            "name": creature.get("name"),
            "occupantId": creature.get("occupantId"),
            "currentHitPoints": creature.get("currentHitPoints"),
            "status": normalize_status(creature.get("status")),
        }
        for creature in victory_hostiles(encounter)
    ]


def outside_victory_rows(encounter):
    """The rows outside the fight's initiative when no one in it is against the
    party, else None (#1899).

    A typed fight is won when every hostile in its victory set (hostile rows
    with ``initiativeEligible`` true) is resolved; with no such hostile it can
    never be won (``all_hostiles_resolved`` is false on an empty set). One row
    per creature outside the initiative (observer, hidden, unaware, departed),
    from typed values; [] when everyone is in it (only the party fights).
    Legacy encounters are never refused here.
    """
    from core.managers.combat_state import combat_provenance, initiative_eligible_ids, victory_hostiles

    if combat_provenance(encounter) != "typed" or victory_hostiles(encounter):
        return None
    eligible = initiative_eligible_ids(encounter)
    facts = {
        item.get("combatantId"): item
        for item in (encounter.get("sceneFacts") or {}).get("participants") or []
        if isinstance(item, dict)
    }
    rows = []
    for creature in encounter.get("creatures") or []:
        if not isinstance(creature, dict) or creature.get("combatantId") in eligible:
            continue
        fact = facts.get(creature.get("combatantId")) or {}
        rows.append({
            "name": creature.get("name"),
            "occupantId": creature.get("occupantId"),
            "participation": fact.get("participation"),
            "initiativeEligible": fact.get("initiativeEligible") is True,
            "requested": fact.get("provenance") != ROSTER_ADDED,
        })
    return rows


def nobody_can_act_rows(encounter):
    """The rows of a built fight where nobody could act, when no combat effect
    holds anyone, else None (#1894 K-a).

    Every living, targetable row in the initiative-eligible set states an
    incapacitating condition and none is effect-held: at build, effects come
    only from #1907's timed wake and surprise, so an effect-held row means the
    clock will free someone, which is a fight. One row per such creature:
    {"combatantId", "name", "condition"}.
    """
    from core.managers.combat_state import (
        initiative_eligible_ids, is_combatant_targetable, stated_incapacitation)

    eligible = initiative_eligible_ids(encounter)
    rows = []
    for creature in encounter.get("creatures") or []:
        if not isinstance(creature, dict) or creature.get("combatantId") not in eligible:
            continue
        if not is_combatant_targetable(creature):
            continue
        if creature.get("effectIncapacitated") is True:
            return None
        condition = stated_incapacitation(creature)
        if condition is None:
            return None
        rows.append({"combatantId": creature.get("combatantId"), "name": creature.get("name"),
                     "condition": condition})
    return rows or None


def _died(occupant):
    """A person record whose tally holds a died entry (#1902)."""
    return any(isinstance(e, dict) and e.get("outcome") == "died" for e in occupant.get("tally") or [])


def _monster_person_claims(encounter_data, module, place_occupants, person_ids):
    """Yield (slot, value, by_id) where a monster slot may name a person.

    A declared person id binds the slot. For a proposed label, only a creature
    id or listed key selected on that slot takes precedence. An unselected
    template never decides the identity of the label.
    """
    from core.combat.monster_keys import bestiary, monster_key

    monsters = encounter_data.get("monsters") or []
    if not monsters:
        return
    listed = bestiary(module)
    declarations = encounter_data.get("occupantIds")
    for index, label in enumerate(monsters):
        slot = "monster:%d" % index
        declared = declarations.get(slot) if isinstance(declarations, dict) else None
        if isinstance(declared, str) and declared in person_ids:
            yield slot, declared, True
            continue
        if not isinstance(label, str) or not label.strip():
            continue
        _, source, _ = monster_key(slot, encounter_data, place_occupants, listed)
        if source == "new":
            yield slot, label, label in person_ids


def _recorded_dead_monster_rows(encounter_data, people, module, place, place_occupants):
    from core.nql import occupants
    from utils.roster_conversion import slug

    by_id = {person["id"]: person for person in people}
    dead_ids = {person["id"] for person in people if person.get("count") == 0 and _died(person)}
    if not dead_ids:
        return []
    prefix = "occ:%s/" % module
    rows = []
    for slot, value, by_identity in _monster_person_claims(encounter_data, module, place_occupants, by_id):
        if by_identity:
            people_named = [by_id[value]]
        else:
            name = slug(value)
            same = [person for person in people if occupants._person_matches(person, name)]
            people_named = [person for person in same if person.get("location") == place]
            if not people_named:
                people_named = [person for person in same if person["id"].startswith(prefix)]
        if len(people_named) != 1:
            continue
        person = people_named[0]
        if person["id"] in dead_ids:
            rows.append({"slot": slot, "name": person.get("name"), "occupantId": person["id"],
                         "location": person.get("location"), "record": occupants._tally_text(person)})
    return rows


def recorded_dead_rows(encounter_data, response, location_id):
    """The listed people a createEncounter names who are recorded dead (#1902):
    a death stands, so such a fight is refused before anything is built.
    Read from the build's one occupants read (``response``: the whole
    document), by typed ids and the builder's own sheet-stem rule, never a
    near name. Per npc slot, in order:
    - a declared occupantIds id that names a person record in this module
      decides alone: refused when it has none left and a died entry, never
      refused by death otherwise (presence is the other gates' business);
    - else, unless the builder's own living match at the place finds someone
      (a living person is never refused), the loaded sheet's stem: refused
      when a person with that id tail is recorded died at the fight's place
      and none with it is alive there, or when none with it is alive in the
      module and one is recorded died elsewhere.
    Monster slots use a person id or an unambiguous engine name for a label
    that has no selected creature (#2022). An engine id can identify a visitor.
    Roster observers are not checked. None when the document is unread; []
    when no one listed is recorded dead."""
    from core.nql import occupants

    if response is _UNREAD or not response or not response.get("ok"):
        return None
    tracker = load_json("party_tracker.json") or {}
    # Occupant ids are minted with underscores; normalize as every other reader does.
    module = (tracker.get("module") or "").replace(" ", "_")
    place = occupants.place_id(module, location_id)
    all_people = [o for o in (response.get("live_state") or {}).get("occupants") or []
                  if isinstance(o, dict) and o.get("kind") == "person" and isinstance(o.get("id"), str)]
    people = [o for o in all_people if o["id"].startswith("occ:%s/" % module)]
    place_occupants = _place_occupants(location_id, response)
    path_manager = ModulePathManager(module.replace(" ", "_") or None)
    declared_ids = encounter_data.get("occupantIds") or {}
    rows = []
    for index, name in enumerate(encounter_data.get("npcs") or []):
        if not isinstance(name, str):
            continue
        slot = "npc:%d" % index
        declared = declared_ids.get(slot) if isinstance(declared_ids, dict) else None
        named = next((o for o in people if o["id"] == declared), None) if declared else None
        if named is not None:
            # The DM's typed id decides alone, both ways.
            if not (named.get("count") == 0 and _died(named)):
                continue
            dead = named
        else:
            loaded = _load_npc_sheet(name, path_manager)
            npc_file = loaded[1] if loaded else path_manager.get_character_path(format_type_name(name))
            if _listed_npc_occupant(place_occupants, npc_file, name, set(), declared=declared):
                continue
            if not loaded:
                continue
            stem = os.path.splitext(os.path.basename(str(loaded[1])))[0]
            same = [o for o in people if occupants.id_stem(o) == stem]
            alive = [o for o in same if o.get("count") != 0]
            died = [o for o in same if o.get("count") == 0 and _died(o)]
            here = [o for o in died if o.get("location") == place]
            if here and not any(o.get("location") == place for o in alive):
                dead = here[0]
            elif died and not alive:
                dead = died[0]
            else:
                continue
        rows.append({"slot": slot, "name": name, "occupantId": dead["id"], "location": dead.get("location"),
                     "record": occupants._tally_text(dead)})
    return rows + _recorded_dead_monster_rows(encounter_data, all_people, module, place, place_occupants)


# #1953: the tally outcomes of members who left the scene alive and can be
# brought back by returnOccupant (never defeated or died).
RETURNABLE_GROUP_OUTCOMES = ("fled", "departed", "surrendered")


def recorded_resolved_rows(encounter_data, response, location_id):
    """#1953: the monster slots a createEncounter binds by a declared
    occupantIds id to a creature group at the fight's place with none left
    (count 0), whatever its tally. Such a fight's outcome is booked to
    another group of the same kind, or to none, so it is refused before
    anything is built. Read from the build's one occupants read, by typed
    ids only. One row per group, in slot order: name, occupantId, record
    (the tally text, as on its rosterRecord line), location, returnable (an
    entry fled, departed or surrendered) and returns (those entries:
    outcome and count) and slots (how many monster slots it binds). None
    when the document is unread; [] when no slot names such a group."""
    from core.nql import occupants

    if response is _UNREAD or not response or not response.get("ok"):
        return None
    tracker = load_json("party_tracker.json") or {}
    module = (tracker.get("module") or "").replace(" ", "_")
    place = occupants.place_id(module, location_id)
    groups = {o["id"]: o for o in (response.get("live_state") or {}).get("occupants") or []
              if isinstance(o, dict) and o.get("kind") == "creatures" and isinstance(o.get("id"), str)
              and o.get("location") == place and o.get("count") == 0}
    declared_ids = encounter_data.get("occupantIds") or {}
    if not isinstance(declared_ids, dict):
        return []
    rows, seen = [], {}
    for index, _monster in enumerate(encounter_data.get("monsters") or []):
        declared = declared_ids.get("monster:%d" % index)
        group = groups.get(declared) if isinstance(declared, str) else None
        if group is None:
            continue
        if declared in seen:
            seen[declared]["slots"] += 1
            continue
        returns = [{"outcome": e.get("outcome"), "count": e.get("count")} for e in group.get("tally") or []
                   if isinstance(e, dict) and e.get("outcome") in RETURNABLE_GROUP_OUTCOMES
                   and isinstance(e.get("count"), int) and e.get("count") > 0]
        row = {"name": group.get("name") or declared, "occupantId": declared, "location": place,
               "record": occupants._tally_text(group) or "none left", "returnable": bool(returns),
               "returns": returns, "slots": 1}
        seen[declared] = row
        rows.append(row)
    return rows


def auto_return_entries(rows):
    """#1953 (D-1953-3): the returns code makes before this fight, or None.
    Only when every row is unambiguous: its group's tally holds exactly one
    entry fled, departed or surrendered, and the slots bound to its id are at
    most that entry's count. Each entry returns that many, not the whole
    entry. Any other row (two such outcomes, more slots than the count, or a
    beaten-only group) gives None: the fight is refused as before and
    nothing is returned."""
    entries = []
    for row in rows or []:
        returns = row.get("returns") or []
        slots = row.get("slots")
        if len(returns) != 1 or not isinstance(slots, int) or slots < 1 or slots > returns[0]["count"]:
            return None
        entries.append({"occupantId": row["occupantId"], "outcome": returns[0]["outcome"], "count": slots})
    return entries or None


def _declared_person_slots(encounter_data, response):
    """(path_manager, tracker, module, [(slot, name, record)]) for the npc
    slots whose declared occupantIds id names a person record of this module:
    an occupant of kind "person" with count not 0, as _listed_npc_occupant
    counts persons (a creature the area data marks a person is not one). Read
    from the build's one occupants read; None when the document is unread."""
    if response is _UNREAD or not response or not response.get("ok"):
        return None
    tracker = load_json("party_tracker.json") or {}
    module = (tracker.get("module") or "").replace(" ", "_")
    records = {o["id"]: o for o in (response.get("live_state") or {}).get("occupants") or []
               if isinstance(o, dict) and o.get("kind") == "person" and o.get("count") != 0
               and isinstance(o.get("id"), str) and o["id"].startswith("occ:%s/" % module)}
    declared_ids = encounter_data.get("occupantIds") or {}
    slots = []
    for index, name in enumerate(encounter_data.get("npcs") or []):
        slot = "npc:%d" % index
        declared = declared_ids.get(slot) if isinstance(declared_ids, dict) else None
        if isinstance(name, str) and isinstance(declared, str) and declared in records:
            slots.append((slot, name, records[declared]))
    return ModulePathManager(module or None), tracker, module, slots


def misbound_rows(encounter_data, response):
    """#1937: the npc slots whose declared occupantIds id names a person record
    this slot is not, so such a fight is refused before anything is built.
    A slot with a sheet (loaded as the builder loads it, load only) is that
    person when the id's last segment is the sheet's file stem (#1450), or
    when npcs[N] names a roster companion whose partyNPCs occupantId is that
    id; a slot with no sheet when the record's own name or an alias slugs
    exactly to npcs[N]. Typed ids, stems and exact slugs only, never a near
    name. Each row is {"slot", "name", "occupantId", "recordName"}; None
    when the document is unread, [] when every declared person fits."""
    from core.combat.scene import _folded
    from core.nql import occupants
    from utils.roster_conversion import slug

    read = _declared_person_slots(encounter_data, response)
    if read is None:
        return None
    path_manager, tracker, _module, slots = read
    roster = [e for e in tracker.get("partyNPCs") or [] if isinstance(e, dict)]
    rows = []
    for slot, name, record in slots:
        loaded = _load_npc_sheet(name, path_manager)
        if loaded:
            stem = os.path.splitext(os.path.basename(str(loaded[1])))[0]
            fits = occupants.id_stem(record) == stem or any(
                _folded(e.get("name")) == _folded(name) and e.get("occupantId") == record["id"] for e in roster)
        else:
            fits = occupants._person_matches(record, slug(name))
        if not fits:
            rows.append({"slot": slot, "name": name, "occupantId": record["id"],
                         "recordName": record.get("name")})
    return rows


def named_elsewhere_rows(encounter_data, response, location_id):
    """#1936: the npc slots whose declared occupantIds id names a living
    person recorded at another place than the fight's, so such a fight is
    refused before anything is built (seated, they would fight here while
    their record stays there); then (D-1936-3) the slots with no declared id
    whose name is that of exactly one such person elsewhere and of none here
    (_name_only_elsewhere_rows). A roster companion's slot is not checked: a
    companion is with the party. Each row is {"slot", "name", "occupantId",
    "location", "declared"}; None when the document is unread, [] when none."""
    from core.combat.scene import companion_participant_keys
    from core.nql import occupants

    read = _declared_person_slots(encounter_data, response)
    if read is None:
        return None
    _path_manager, tracker, module, slots = read
    place = occupants.place_id(module, location_id)
    companions = companion_participant_keys(encounter_data, tracker)
    rows = [{"slot": slot, "name": name, "occupantId": record["id"], "location": record.get("location"),
             "declared": True}
            for slot, name, record in slots
            if slot not in companions and record.get("location") != place]
    return rows + _name_only_elsewhere_rows(encounter_data, response, location_id, _path_manager, module, place,
                                            companions)


def _name_only_elsewhere_rows(encounter_data, response, location_id, path_manager, module, place, companions):
    """#1936 D-1936-3 (owner, 2026-11-12): an npc slot with no declared
    occupantIds id is refused when no living person record of that exact name
    is at the fight's place and exactly one is elsewhere in this module; none
    or two or more builds as today. The exact tie only refuses: it never binds,
    seats or moves anyone. Exact name = slug equality with the record's name
    or an alias (occupants._person_matches, the engine's own equality). Living
    = kind "person" and count not 0 (a creature, even one the area data marks
    a person, is never one). Not checked: a roster companion's slot (a
    companion is with the party; added to the owner's words because a
    companion's own record can stay unjoined elsewhere), and a slot the
    builder's own living match binds at the place (#1902's guard). A slot whose
    declared id names a person record of this module is left to the declared
    pass; a declared id that names none (made up or stale) is checked by name,
    as #1902's recorded_dead_rows reads it. Rows as named_elsewhere_rows' with
    "declared": False and the record's own id."""
    from core.nql import occupants
    from utils.roster_conversion import slug

    prefix = "loc:%s/" % module
    people = [o for o in (response.get("live_state") or {}).get("occupants") or []
              if isinstance(o, dict) and isinstance(o.get("id"), str) and o.get("kind") == "person"
              and o.get("count") != 0 and str(o.get("location") or "").startswith(prefix)]
    # Every person record of this module, any count: a declared id names one of these or none (as #1902 reads it).
    person_ids = {o["id"] for o in (response.get("live_state") or {}).get("occupants") or []
                  if isinstance(o, dict) and o.get("kind") == "person" and isinstance(o.get("id"), str)
                  and o["id"].startswith("occ:%s/" % module)}
    place_occupants = _place_occupants(location_id, response)
    declared_ids = encounter_data.get("occupantIds") or {}
    rows = []
    for index, name in enumerate(encounter_data.get("npcs") or []):
        slot = "npc:%d" % index
        if not isinstance(name, str) or not name.strip() or slot in companions:
            continue
        declared = declared_ids.get(slot) if isinstance(declared_ids, dict) else None
        if declared in person_ids:
            continue  # a declared person record decides (the declared pass, #1937, #1902, the binder)
        # A declared id that names no person record (made up, stale, or another kind) does not hide the name.
        same = [o for o in people if occupants._person_matches(o, slug(name))]
        if any(o.get("location") == place for o in same):
            continue  # a living person of that name is here
        elsewhere = [o for o in same if o.get("location") != place]
        loaded = _load_npc_sheet(name, path_manager)
        # The builder's expected sheet path when no sheet loads, as its own caller passes it.
        expected_file = loaded[1] if loaded else path_manager.get_character_path(format_type_name(name))
        if _listed_npc_occupant(place_occupants, expected_file, name, set()):
            continue  # the builder binds someone here
        if len(elsewhere) != 1:
            continue  # none or two or more elsewhere: not an exact tie
        rows.append({"slot": slot, "name": name, "occupantId": elsewhere[0]["id"],
                     "location": elsewhere[0].get("location"), "declared": False})
    return rows


def player_on_monster_slot(encounter_data, response, location_id):
    """#2026: a monster slot resolves to a character in the tracker roster."""
    from core.combat.scene import _folded
    from core.nql.genesis import character_id
    from utils.encoding_utils import safe_json_load
    from utils.travel_map import party_members

    tracker = load_json("party_tracker.json") or {}
    members = dict(party_members(tracker))
    if not members or not encounter_data.get("monsters"):
        return False
    module = tracker.get("module")
    paths = ModulePathManager(module)
    place_occupants = _place_occupants(location_id, response)
    for _, value, by_identity in _monster_person_claims(encounter_data, module, place_occupants, members):
        if by_identity:
            return True
        matches = [(ident, name) for ident, name in members.items() if _folded(name) == _folded(value)]
        if len(matches) != 1:
            continue
        ident, name = matches[0]
        path = paths.get_character_path(name)
        sheet = safe_json_load(path) or safe_json_load(path + ".bak")
        if isinstance(sheet, dict) and character_id(sheet) == ident:
            return True
    return False


def person_monster_rows(encounter_data, response, location_id):
    """#2010 (D-2010-1): the monster slots a createEncounter fills with a living
    person recorded in this module, so such a fight is refused before anything
    is built (seated, the person would fight as a monster copy beside their own
    record, or a fight bound by id would be booked to a person's record).
    People are occupants of kind "person" with count not 0 whose id is in this
    module, and the companions: the records the roster's partyNPCs occupantIds
    name, from any module, counted as here (a creature group is never one).
    #2151: a single person the area data marks ("person": true, authored
    quantity exactly 1) is counted too, by the "key" route only (a compendium
    key included: the mark names one individual), when no one with that stem
    is here and their record is at another place of this module (row mark
    "creature": True):
    a person recorded at one place is never created again at another. Per
    monster slot, the first route that matches gives its row: "id",
    occupantIds[monster:N] is a person's id (always refused); "key",
    monsterKeys[monster:N] is not a compendium key and is a person's id stem
    (a module-own or minted key; of two people with that stem, the one here),
    else a single marked person's elsewhere; "name", when the slot has no
    occupantIds entry (with or without a key), monsters[N] is not a compendium monster
    (its slug is no compendium key and no compendium name's slug) and is the
    exact name of a person here, or of none here and exactly one elsewhere
    (D-1936-3's tie, the engine's own equality). A compendium monster is a
    kind of creature and never identifies a person. #2027: a companion whose
    party row has no occupantId and whose record is in another adventure (the
    one live person that row's stored name binds, bound by no other row) is
    found by "id" when occupantIds[monster:N] is that record's id, else by
    "name" when no route above matched, the slot has no occupantIds entry,
    monsters[N] is not a compendium monster and names exactly one such
    companion. The row of a party companion (such a one, or a record a roster
    occupantId names) carries "partyCompanion": True. Each row is {"slot",
    "name", "route", "key", "occupantId", "recordName", "location", "here"};
    None when the document is unread, [] when no slot names a person."""
    from core.combat.monster_keys import _compendium
    from core.nql import occupants
    from utils.roster_conversion import slug

    if response is _UNREAD or not response or not response.get("ok"):
        return None
    tracker = load_json("party_tracker.json") or {}
    module = (tracker.get("module") or "").replace(" ", "_")
    place = occupants.place_id(module, location_id)
    # A companion is their roster row's occupantId, whatever module they
    # joined in and whatever the join left on the record; they travel with
    # the party, so they count as here.
    companions = {n.get("occupantId") for n in tracker.get("partyNPCs") or []
                  if isinstance(n, dict) and isinstance(n.get("occupantId"), str)}
    people = [o for o in (response.get("live_state") or {}).get("occupants") or []
              if isinstance(o, dict) and o.get("kind") == "person" and isinstance(o.get("id"), str)
              and ((o.get("count") != 0 and o["id"].startswith("occ:%s/" % module)) or o["id"] in companions)]

    def is_here(o):
        return o.get("location") == place or o["id"] in companions

    roster = [entry for entry in tracker.get("partyNPCs") or [] if isinstance(entry, dict)]
    live = [o for o in (response.get("live_state") or {}).get("occupants") or []
            if isinstance(o, dict) and o.get("count") != 0 and isinstance(o.get("id"), str)]
    legacy = {}
    legacy_roster_names = {}
    for entry in roster:
        if entry.get("occupantId") or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            continue
        matches = [o for o in live if occupants._person_matches(o, slug(entry["name"]))]
        if len(matches) != 1:
            continue
        person = matches[0]
        bindings = [r for r in roster if r.get("occupantId") == person["id"] or
                    (isinstance(r.get("name"), str) and occupants._person_matches(person, slug(r["name"])))]
        if len(bindings) == 1 and person.get("name") and person not in people:
            legacy[person["id"]] = person
            legacy_roster_names[person["id"]] = entry["name"].strip().casefold()

    by_id = {o["id"]: o for o in people}
    by_stem = {}
    for o in people:
        by_stem.setdefault(occupants.id_stem(o), []).append(o)
    # #2151: single persons the area data marks, recorded in this module.
    single_by_stem = {}
    for o in (response.get("live_state") or {}).get("occupants") or []:
        if (isinstance(o, dict) and o.get("kind") == "creatures" and isinstance(o.get("id"), str)
                and o["id"].startswith("occ:%s/" % module) and o["id"] not in companions
                and o.get("count", 1) in (0, 1) and _authored_single_person(module, o["id"])):
            single_by_stem.setdefault(occupants.id_stem(o), []).append(o)
    compendium = _compendium()
    generic = set(compendium) | {slug(name) for name in compendium.values()}
    declared_ids = encounter_data.get("occupantIds") or {}
    declared_ids = declared_ids if isinstance(declared_ids, dict) else {}
    keys = encounter_data.get("monsterKeys") or {}
    keys = keys if isinstance(keys, dict) else {}
    rows = []
    for index, name in enumerate(encounter_data.get("monsters") or []):
        slot = "monster:%d" % index
        declared, key = declared_ids.get(slot), keys.get(slot)
        record, route = None, None
        if isinstance(declared, str) and declared in by_id:
            record, route = by_id[declared], "id"
        elif isinstance(key, str) and key not in compendium and key in by_stem:
            # Two people can share a stem at different places: the one here first.
            record, route = next((o for o in by_stem[key] if is_here(o)), by_stem[key][0]), "key"
        elif (isinstance(key, str) and key in single_by_stem
              and not any(o.get("location") == place for o in single_by_stem[key])):
            # The area data's own mark names one individual, so a compendium
            # key of that stem names them too; one here is the person the
            # fight binds, so only when none is here.
            record, route = single_by_stem[key][0], "key"
        elif declared is None and isinstance(name, str) and name.strip() and slug(name) not in generic:
            same = [o for o in people if occupants._person_matches(o, slug(name))]
            here = [o for o in same if is_here(o)]
            if here:
                record, route = here[0], "name"
            elif len(same) == 1:
                record, route = same[0], "name"
        legacy_match = record is None and isinstance(declared, str) and declared in legacy
        if legacy_match:
            record, route = legacy[declared], "id"
        legacy_name = (record is None and declared is None and isinstance(name, str) and name.strip()
                       and slug(name) not in generic)
        if legacy_name:
            # #2027: the companion of a party row with no id, recorded in another
            # adventure. The slot's name only picks among those typed records, as
            # the name route does for a roster companion with an id; the routes
            # above go first, and anything but exactly one match changes nothing.
            named = [o for o in legacy.values() if occupants._person_matches(o, slug(name))]
            legacy_name = len(named) == 1
            if legacy_name:
                record, route = named[0], "name"
        if record is None:
            continue
        row = {"slot": slot, "name": name, "route": route, "key": key if route == "key" else None,
               "occupantId": record["id"], "recordName": record.get("name"),
               "location": record.get("location"), "here": is_here(record)}
        # #2027: a roster companion with an id is a party companion too, so the
        # correction is the companion one; their row's own name finds their seat.
        roster_name = legacy_roster_names.get(record["id"]) if legacy_match or legacy_name else next(
            (entry["name"].strip().casefold() for entry in roster
             if entry.get("occupantId") == record["id"] and isinstance(entry.get("name"), str)), None)
        if roster_name is not None:
            row["partyCompanion"] = True
            row["here"] = True
            npc_slots = [f"npc:{i}" for i, npc in enumerate(encounter_data.get("npcs") or [])
                         if isinstance(npc, str) and npc.strip().casefold() == roster_name
                         and declared_ids.get(f"npc:{i}", record["id"]) == record["id"]]
            scene = encounter_data.get("scene")
            proposals = scene.get("participants") if isinstance(scene, dict) else None
            if len(npc_slots) == 1 and isinstance(proposals, list):
                seats = [seat for seat in proposals if isinstance(seat, dict)
                         and seat.get("participantKey") == npc_slots[0]]
                if len(seats) == 1 and seats[0].get("playerOrderedStayOut") is True:
                    row["playerOrderedStayOut"] = True
        if record.get("kind") == "creatures":
            row["creature"] = True
        rows.append(row)
    return rows


def _authored_single_person(module, occupant_id):
    """#2151: whether the area data at the occupant id's own place marks its
    entry a person ("person": true) authored exactly once (quantity min 1,
    max 1). Found by the id, never by a name."""
    from core.nql import occupants

    parts = occupant_id.split("/")
    if len(parts) != 3:
        return False
    location = occupants._authored(".").get(module, {}).get(parts[1])
    entry = occupants._authored_entry(location, occupant_id)
    quantity = entry.get("quantity") if isinstance(entry, dict) else None
    return (isinstance(entry, dict) and entry.get("person") is True and isinstance(quantity, dict)
            and quantity.get("min") == 1 and quantity.get("max") == 1)


def party_held_rows(encounter, sheets, allowed=()):
    """#1894 D-1894-5 (A): the party-side rows held by a stated stunned,
    paralyzed, incapacitated or petrified with no effect behind it, other than
    the names in ``allowed`` (the DM's second request in the same turn). One
    row per such creature: {"combatantId", "name", "condition"}; [] when none."""
    from core.combat.sleeper import party_side
    from core.effects.lifecycle import combat_effect_states
    from core.managers.combat_state import (
        initiative_eligible_ids, is_combatant_targetable, stated_incapacitation)

    by_id = {row.get("combatantId"): sheet for row, sheet in sheets or [] if isinstance(row, dict)}
    eligible = initiative_eligible_ids(encounter)
    rows = []
    for creature in encounter.get("creatures") or []:
        if not party_side(creature) or creature.get("combatantId") not in eligible:
            continue
        if not is_combatant_targetable(creature) or creature.get("effectIncapacitated") is True:
            continue
        condition = stated_incapacitation(creature)
        if condition not in PARTY_HELD_CONDITIONS or creature.get("name") in allowed:
            continue
        sheet = by_id.get(creature.get("combatantId"))
        effects = (sheet or {}).get("temporaryEffects") if isinstance(sheet, dict) else None
        if condition in combat_effect_states(effects or []):
            continue
        rows.append({"combatantId": creature.get("combatantId"), "name": creature.get("name"),
                     "condition": condition})
    return rows


def _write_result(result_file, status, encounter_id=None, encounter_file=None, down_hostiles=None,
                  outside_rows=None, recorded_dead=None, stated_incapacitated=None, party_held=None,
                  misbound=None, named_elsewhere=None, recorded_resolved=None, auto_return=None,
                  person_monster=None):
    """Hand the caller a typed result; printed lines are for people only (#812)."""
    if not result_file:
        return True
    result = {"version": RESULT_VERSION, "status": status}
    if encounter_id is not None:
        result["encounterId"] = encounter_id
        result["encounterFile"] = encounter_file
    if down_hostiles is not None:
        result["downHostiles"] = down_hostiles
    if outside_rows is not None:
        result["outsideRows"] = outside_rows
    if recorded_dead is not None:
        result["recordedDead"] = recorded_dead
    if stated_incapacitated is not None:
        result["statedIncapacitated"] = stated_incapacitated
    if party_held is not None:
        result["partyHeld"] = party_held
    if misbound is not None:
        result["misboundRows"] = misbound
    if named_elsewhere is not None:
        result["namedElsewhere"] = named_elsewhere
    if recorded_resolved is not None:
        result["recordedResolved"] = recorded_resolved
    if auto_return is not None:
        result["autoReturn"] = auto_return
    if person_monster is not None:
        result["personMonsterRows"] = person_monster
    if save_json(result_file, result):
        return True
    logging.error(f"Failed to write the builder result to {result_file}")
    return False


def main(argv=None):
    """#2036: _main with this process's spend sink cleared on the way out,
    however it ends (an in-process caller keeps no sink)."""
    try:
        return _main(argv)
    finally:
        from utils.session_spend import set_child_sink

        set_child_sink(None)


def _main(argv=None):
    """Build one encounter from the JSON on stdin.

    Exits 0 only when the encounter is saved, else 1. With --result-file the
    outcome is also written there as {"version", "status", "encounterId",
    "encounterFile"}; status is saved, invalid_input, generation_failed,
    save_failed (#812), no_hostile_can_act with its "downHostiles" (#1891),
    no_hostile_in_fight with its "outsideRows" (#1899), recorded_dead with
    its "recordedDead" (#1902), nobody_can_act with its
    "statedIncapacitated" (#1894), party_member_held with its "partyHeld"
    (#1894), id_not_this_slot with its "misboundRows" (#1937) or
    named_elsewhere with its "namedElsewhere" (#1936),
    person_on_monster_slot with its "personMonsterRows" (#2010); or auto_return
    (#1953, D-1953-3) with its "autoReturn" and "recordedResolved": nothing
    built, the caller returns those members and runs the build once more
    with --auto-returned, which never asks for a return again.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Build a combat encounter from JSON on stdin.")
    parser.add_argument("--result-file", default=None)
    # #1894 D-1894-5 (A): the party members the DM was told about earlier in
    # this same turn (a JSON list of names), held this time. Never saved.
    parser.add_argument("--held-allowed", default=None)
    # #1953 (D-1953-3): the second run after the caller's returns; a group
    # still recorded gone is refused as before (one rebuild only).
    parser.add_argument("--auto-returned", action="store_true")
    parsed = parser.parse_args(sys.argv[1:] if argv is None else argv)
    result_file = parsed.result_file
    try:
        held_allowed = [n for n in json.loads(parsed.held_allowed) if isinstance(n, str)] if parsed.held_allowed else []
    except (TypeError, ValueError):
        held_allowed = []
    global _STOP_FILE, _WAIT_LINE_FILE
    _STOP_FILE = os.path.join(os.path.dirname(os.path.abspath(result_file)), "stop") if result_file else None
    _WAIT_LINE_FILE = (os.path.join(os.path.dirname(os.path.abspath(result_file)), WAIT_LINE_NAME)
                       if result_file else None)
    if result_file:
        # #2036: this process's (and the NPC builder's) provider attempts are
        # written to the result directory the game reads before removing it.
        from utils.session_spend import set_child_sink

        set_child_sink(os.path.dirname(os.path.abspath(result_file)))
    logging.debug("Starting combat encounter creation")
    
    # Read input from stdin
    storyteller_input = sys.stdin.read()

    try:
        # Parse the JSON input
        input_data = json.loads(storyteller_input)

        # Extract the encounter data directly from the input; an absent or
        # null npcs/monsters list reads as empty (#1487).
        from core.combat.scene import with_empty_rosters

        encounter_data = with_empty_rosters(input_data["parameters"])

        if "player" not in encounter_data or "monsters" not in encounter_data:
            print(colored("Error: Invalid encounter data format. 'player' and 'monsters' are required.", "red"))
            _write_result(result_file, "invalid_input")
            return 1

        # NPCs are optional, so we don't check for their presence

    except json.JSONDecodeError:
        print(colored("Error: Invalid JSON format in storyteller input.", "red"))
        _write_result(result_file, "invalid_input")
        return 1
    except KeyError as e:
        print(colored(f"Error: Missing key in JSON structure: {e}", "red"))
        _write_result(result_file, "invalid_input")
        return 1

    # #1902: a fight that names someone recorded dead is refused before
    # anything is built. One occupants read serves this check and the build.
    # Fail open: a failed check builds as before.
    location = get_current_location()
    occupant_response = _occupant_read(location) if location else _UNREAD
    try:
        dead = recorded_dead_rows(encounter_data, occupant_response, location)
    except Exception as exc:
        warning("COMBAT_BUILDER: recorded-death check skipped (%s)" % exc, category="encounter_setup")
        dead = None
    if dead:
        print("[COMBAT_BUILDER] Refused: this fight names someone recorded dead; nothing built")
        _write_result(result_file, "recorded_dead", recorded_dead=dead)
        return 1
    # #1953: a monster slot bound by id to a creature group with none left
    # here. Before anything is built, from the same read. Fail open.
    try:
        resolved = recorded_resolved_rows(encounter_data, occupant_response, location)
    except Exception as exc:
        warning("COMBAT_BUILDER: recorded-group check skipped (%s)" % exc, category="encounter_setup")
        resolved = None
    # D-1953-3: when every such group left alive by one outcome, with no more
    # slots than its count, the caller brings them back after the checks
    # below pass; otherwise the fight is refused as before.
    auto = None if parsed.auto_returned or not resolved else auto_return_entries(resolved)
    if resolved and not auto:
        left = any(row.get("returnable") for row in resolved)
        print("[COMBAT_BUILDER] Refused: this fight names a group with none left here; nothing built")
        _write_result(result_file, "recorded_left" if left else "recorded_beaten", recorded_resolved=resolved)
        return 1
    # #1937: a declared occupant id on the slot of someone it does not name.
    # Before anything is built, from the same read. Fail open.
    try:
        misbound = misbound_rows(encounter_data, occupant_response)
    except Exception as exc:
        warning("COMBAT_BUILDER: occupant-id slot check skipped (%s)" % exc, category="encounter_setup")
        misbound = None
    if misbound:
        print("[COMBAT_BUILDER] Refused: an occupant id is on another person's slot; nothing built")
        _write_result(result_file, "id_not_this_slot", misbound=misbound)
        return 1
    # #1936: a declared living person recorded at another place. Fail open.
    try:
        elsewhere = named_elsewhere_rows(encounter_data, occupant_response, location)
    except Exception as exc:
        warning("COMBAT_BUILDER: named-elsewhere check skipped (%s)" % exc, category="encounter_setup")
        elsewhere = None
    if elsewhere:
        print("[COMBAT_BUILDER] Refused: this fight names someone recorded at another place; nothing built")
        _write_result(result_file, "named_elsewhere", named_elsewhere=elsewhere)
        return 1
    # #2010/#2026: a monster slot that names a living person recorded in
    # this module or a party member. Before anything is built or returned.
    # Fail open.
    try:
        player_slot = player_on_monster_slot(encounter_data, occupant_response, location)
    except Exception as exc:
        warning("COMBAT_BUILDER: person-on-monster-slot check skipped (%s)" % exc, category="encounter_setup")
        player_slot = False
    try:
        person_slots = None if player_slot else person_monster_rows(encounter_data, occupant_response, location)
    except Exception as exc:
        warning("COMBAT_BUILDER: person-on-monster-slot check skipped (%s)" % exc, category="encounter_setup")
        person_slots = None
    if player_slot or person_slots:
        print("[COMBAT_BUILDER] Refused: a monster slot names a person recorded in this module; nothing built")
        # The generic refusal skips the suggestion to put the player in npcs.
        _write_result(result_file, "person_on_monster_slot", person_monster=person_slots)
        return 1
    if auto:
        # D-1953-3: the caller returns them, then runs this build again.
        print("[COMBAT_BUILDER] Not built yet: a group recorded gone comes back first")
        _write_result(result_file, "auto_return", recorded_resolved=resolved, auto_return=auto)
        return 1

    encounter = generate_encounter(encounter_data, occupant_response)
    
    if encounter:
        # #1891: a fight with no hostile who can fight is refused before the
        # encounter is saved. Fail open: a failed check builds as before.
        try:
            down = down_hostile_rows(encounter)
        except Exception as exc:
            warning("COMBAT_BUILDER: no-hostile check skipped (%s)" % exc, category="encounter_setup")
            down = None
        if down:
            print("[COMBAT_BUILDER] Refused: no hostile in this fight can fight; no encounter saved")
            _write_result(result_file, "no_hostile_can_act", down_hostiles=down)
            return 1
        # #1899: a fight with no one against the party can never be won.
        # Fail open: a failed check builds as before.
        try:
            outside = outside_victory_rows(encounter)
        except Exception as exc:
            warning("COMBAT_BUILDER: victory-set check skipped (%s)" % exc, category="encounter_setup")
            outside = None
        if outside is not None:
            print("[COMBAT_BUILDER] Refused: no one in this fight is against the party; no encounter saved")
            _write_result(result_file, "no_hostile_in_fight", outside_rows=outside)
            return 1
        # #1894 K-a: a fight where nobody could act and no effect's clock will
        # free anyone is refused. Fail open: a failed check builds as before.
        try:
            stated = nobody_can_act_rows(encounter)
        except Exception as exc:
            warning("COMBAT_BUILDER: nobody-can-act check skipped (%s)" % exc, category="encounter_setup")
            stated = None
        if stated:
            print("[COMBAT_BUILDER] Refused: nobody in this fight could act; no encounter saved")
            _write_result(result_file, "nobody_can_act", stated_incapacitated=stated)
            return 1
        # #1894 D-1894-5 (A): a party member held by a stated condition no
        # effect will end is refused once per turn. Fail open.
        try:
            held = party_held_rows(encounter, _PARTY_SHEETS, allowed=held_allowed)
        except Exception as exc:
            warning("COMBAT_BUILDER: party-held check skipped (%s)" % exc, category="encounter_setup")
            held = []
        if held:
            print("[COMBAT_BUILDER] Refused: a party member is held by a stated condition; no encounter saved")
            _write_result(result_file, "party_member_held", party_held=held)
            return 1
        # #1894 (A), as ruled after the audit: each member the DM confirmed is
        # seated held (the untimed "Held" effect after activation). Fail open:
        # a fault leaves them unseated, and a stated name alone never holds a
        # party member in a fight.
        if held_allowed:
            try:
                from core.combat import sleeper
                rows_by_id = {c.get("combatantId"): c for c in encounter.get("creatures") or [] if isinstance(c, dict)}
                for item in party_held_rows(encounter, _PARTY_SHEETS):
                    if item.get("name") in held_allowed and item.get("combatantId") in rows_by_id:
                        sleeper.seat_held(rows_by_id[item["combatantId"]])
            except Exception as exc:
                warning("COMBAT_BUILDER: confirmed-hold seating skipped (%s)" % exc, category="encounter_setup")
        print(f"[COMBAT_BUILDER] Encounter generated successfully: {encounter['encounterId']}")
        print(f"[COMBAT_BUILDER] Total creatures in encounter: {len(encounter['creatures'])}")
        # Ensure centralized encounters directory exists
        os.makedirs("modules/encounters", exist_ok=True)
        encounter_file = f"modules/encounters/encounter_{encounter['encounterId']}.json"
        logging.debug(f"Saving encounter data: {json.dumps(encounter, indent=2)}")
        _raise_if_stopped()
        if save_json(encounter_file, encounter):
            logging.info(f"Encounter successfully built and saved to {encounter_file}")
            print(colored(f"Encounter successfully built and saved to {encounter_file}", "green"))
            
            print(
                "[COMBAT_BUILDER] Encounter is durably prepared; "
                "activation waits for the full combat history marker"
            )
            if _write_result(result_file, "saved", encounter["encounterId"], encounter_file):
                return 0
            return 1
        else:
            logging.error(f"Failed to save encounter to {encounter_file}")
            print(colored(f"Error: Failed to save encounter to {encounter_file}", "red"))
            _write_result(result_file, "save_failed")
            return 1
    else:
        print(f"[COMBAT_BUILDER] Encounter generation failed")
        logging.error("Failed to generate encounter due to previous errors.")
        print(colored("Error: Failed to generate encounter due to previous errors.", "red"))
        _write_result(result_file, "generation_failed")
        return 1

if __name__ == "__main__":
    try:
        take_from_argv(sys.argv)  # #1682
        sys.exit(main())
    except ChildStopped:
        # #1529: stopped before a write; nothing more is written.
        sys.exit(STOPPED_EXIT)
