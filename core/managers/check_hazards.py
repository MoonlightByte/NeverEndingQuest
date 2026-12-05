"""Typed, local check stakes from the module declaration sidecar."""

import json
from pathlib import Path

from core.effects.model import DAMAGE_TYPES
from core.nql import attacks, checks
from utils.encoding_utils import safe_json_load
from utils.module_path_manager import ModulePathManager

HEADER = "CHECK HAZARDS (current location):"
DM_RULE = "Use the matching hazardId on rollCheck when the attempt triggers that hazard."
REVIEW_RULE = "Reject a rollCheck that omits the matching hazardId for the actual listed hazard being attempted."


def _token(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _valid_row(row):
    if not isinstance(row, dict) or row.keys() != {"id", "locationId", "label", "check", "failureDamage"}:
        return False
    if not all(_token(row[key]) for key in ("id", "locationId", "label")):
        return False
    check = row["check"]
    if not isinstance(check, dict) or check.keys() != {"stats", "dc"}:
        return False
    stats, dc = check["stats"], check["dc"]
    if not (isinstance(stats, list) and stats and type(dc) is int and dc > 0
            and all(checks.stat_id(stat) not in (None, "initiative") for stat in stats)
            and len(set(stats)) == len(stats)):
        return False
    pool = row["failureDamage"]
    return (
        isinstance(pool, dict)
        and {"count", "sides"} <= pool.keys() <= {"count", "sides", "damageType"}
        and type(pool["count"]) is int and 1 <= pool["count"] <= attacks.MAX_DICE
        and type(pool["sides"]) is int and 2 <= pool["sides"] <= attacks.MAX_SIDES
        and ("damageType" not in pool
             or isinstance(pool["damageType"], str) and pool["damageType"] in DAMAGE_TYPES)
    )


def place_of(party):
    if not isinstance(party, dict):
        return None
    world = party.get("worldConditions")
    location = world.get("currentLocationId") if isinstance(world, dict) else None
    module = party.get("module")
    if (_token(module) and module not in (".", "..") and "/" not in module
            and "\\" not in module and _token(location)):
        return module, location
    return None


def local_hazards(place):
    if not place:
        return ()
    module, location = place
    directory = ModulePathManager(module.replace(" ", "_")).module_dir
    try:
        with (Path(directory) / "module_declaration.json").open(encoding="utf-8") as file:
            declaration = json.load(file)
    except (OSError, ValueError):
        return ()
    if (not isinstance(declaration, dict) or declaration.get("format") != "neq-module-declaration"
            or type(declaration.get("version")) is not int or declaration["version"] != 1):
        return ()
    rows = declaration.get("hazards", [])
    if (not isinstance(rows, list) or not all(_valid_row(row) for row in rows)
            or len({row["id"] for row in rows}) != len(rows)):
        return ()
    return tuple(row for row in rows if row["locationId"] == location)


def matching_checks(parameters, hazards):
    """Match only the typed roll geometry. A match alone never authorizes damage."""
    stat, dc = checks.stat_id(parameters.get("stat")), parameters.get("dc")
    if stat in (None, "initiative") or type(dc) is not int:
        return ()
    return tuple(row for row in hazards if stat in row["check"]["stats"] and dc == row["check"]["dc"])


def resolve(parameters, place):
    hazard_id = parameters.get("hazardId")
    if not _token(hazard_id):
        return None
    return next((row for row in matching_checks(parameters, local_hazards(place))
                 if row["id"] == hazard_id), None)


def projection(place, *, review=False):
    rows = [{"hazardId": row["id"], "label": row["label"],
             "stats": row["check"]["stats"], "dc": row["check"]["dc"]}
            for row in local_hazards(place)]
    rule = REVIEW_RULE if review else DM_RULE
    if not rows:
        return None
    return {"role": "system", "content": "\n".join(
        (HEADER, rule, json.dumps(rows, ensure_ascii=True, separators=(",", ":"))))}


def with_dm_location(messages, party):
    """Put the rule next to the host's authoritative location block."""
    place = place_of(party)
    if not place:
        return messages
    header = "Current Location:\n"
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if not isinstance(content, str) or not content.startswith(header):
            continue
        try:
            location = json.loads(content[len(header):])
        except ValueError:
            return messages
        if not isinstance(location, dict) or location.get("locationId") != place[1]:
            return messages
        block = projection(place)
        return [*messages[:index + 1], block, *messages[index + 1:]] if block else messages
    return messages


def with_live_dm_location(messages):
    try:
        party = safe_json_load("party_tracker.json", quiet=True)
    except (OSError, ValueError):
        return messages
    return with_dm_location(messages, party)
