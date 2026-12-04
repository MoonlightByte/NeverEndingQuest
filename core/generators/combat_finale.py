# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""Generation-only positional proof for a creator's combat finale."""

from copy import deepcopy

from utils.roster_conversion import occupant_slots
from utils.xp import person_hint_cr

LEGACY_ROSTERS = ("npcs", "step47")
STORY_FIRST_ROSTERS = ("npcs", "monsters")
ROSTER_FIELDS = ("monsters", "npcs")


def capture_choice(area_id, location, selection, allowed_rosters):
    """Remember the exact authored roster and the allocator's selected suffix."""
    if (not isinstance(selection, dict) or set(selection) - {"roster", "index", "targetCR"}
            or not isinstance(area_id, str) or not area_id or not isinstance(location, dict)
            or not isinstance(location.get("locationId"), str) or not location["locationId"]):
        return None
    roster, index = selection.get("roster"), selection.get("index")
    if roster not in allowed_rosters or type(index) is not int:
        return None
    snapshot = {field: location.get(field, []) for field in ROSTER_FIELDS}
    if any(not isinstance(rows, list) for rows in snapshot.values()):
        return None
    suffix = None
    if roster == "step47":
        if index != -1:
            return None
    else:
        suffix = next((tail for field, pos, tail in occupant_slots(snapshot)
                       if field == roster and pos == index), None)
        if suffix is None:
            return None

    return {
        "areaId": area_id, "locationId": location["locationId"],
        "roster": roster, "index": index, "suffix": suffix,
        "targetCR": None if roster == "monsters" else person_hint_cr(selection.get("targetCR")),
        "snapshot": deepcopy(snapshot),
    }


def surviving_choice(choice, area_id, location, allowed_rosters):
    """Validate optional stage metadata against its exact current roster."""
    if not isinstance(choice, dict):
        return None
    selection = {key: choice.get(key) for key in ("roster", "index", "targetCR")}
    current = capture_choice(area_id, location, selection, allowed_rosters)
    return current if current == choice else None
