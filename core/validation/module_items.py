"""Optional module item and loot reference checks shared with the creator."""

import json
from collections import Counter
from pathlib import Path
from unicodedata import category

from core.nql import item_catalog

PACK_FILE = "module_items.json"
_ITEM_FIELDS = frozenset(("itemKey", "name", "description", "kind", "magical", "consumable", "equipment"))
# #2394 W: a hand-authored module weapon adds its base and bonus (the creator
# does not write weapons: flat_item_definition stays the creator's check).
_WEAPON_FIELDS = _ITEM_FIELDS | {"weaponBase", "magicBonus"}
# Firelight's item catalog name bound is measured in decoded UTF-8 bytes.
_TYPE_NAME_MAX = 4096
# acquire.nql writes the quantity as a signed 64-bit integer literal.
_MAX_TAKE_QUANTITY = (1 << 63) - 1


def valid_item_key(value):
    return isinstance(value, str) and item_catalog._KEY.fullmatch(value) is not None


def item_keys(rows):
    return Counter(row["itemKey"] for row in rows if isinstance(row, dict)
                   and isinstance(row.get("itemKey"), str))


def pack_namespaces(root, *, except_directory):
    """Inspect published neighbors, including conflicting claims the catalog refuses."""
    excluded = except_directory.resolve()
    namespaces = set()
    for file in sorted(root.glob(f"*/{PACK_FILE}")):
        if file.parent.resolve() == excluded:
            continue
        try:
            document = json.loads(file.read_bytes())
        except (OSError, ValueError):
            continue
        if (isinstance(document, dict) and document.get("format") == "neq-module-items"
                and document.get("version") == 1 and isinstance(document.get("items"), list)
                and isinstance(document.get("namespace"), str)):
            namespaces.add(document["namespace"])
    return namespaces


def flat_item_definition(row):
    """Only known scalar fields can enter the creator checkpoint, and heal
    (heal-items1): null or three integers, bounded by the catalog loader."""
    if not isinstance(row, dict) or not row.keys() <= _ITEM_FIELDS | {"heal"}:
        return False
    heal = row.get("heal")
    return ((heal is None or isinstance(heal, dict) and all(type(value) is int for value in heal.values()))
            and all(value is None or type(value) in (str, bool) for key, value in row.items() if key != "heal"))


def flat_weapon_definition(row):
    """A module weapon: the flat fields plus weaponBase (text) and magicBonus
    (two integers, attack and damage)."""
    if not isinstance(row, dict) or row.get("kind") != "weapon" or not row.keys() <= _WEAPON_FIELDS:
        return False
    bonus = row.get("magicBonus")
    return (all(value is None or type(value) in (str, bool) for key, value in row.items() if key != "magicBonus")
            and isinstance(bonus, dict) and all(type(value) is int for value in bonus.values()))


def _engine_text(value, limit):
    if not isinstance(value, str):
        return False
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        return False
    return size <= limit and all(category(char) != "Cc" for char in value)


def accepted_items(document, path):
    """Apply creator-side text checks and the unchanged catalog contract per item."""
    from core.nql.genesis import TYPE_DESCRIPTION_MAX

    if not isinstance(document, dict) or not isinstance(document.get("items"), list):
        return set(), (("invalid_pack", PACK_FILE),)
    header = dict(document, items=[])
    wrapper = item_catalog._module_entries(header, str(path), None)
    if wrapper[0] != "ok":
        return set(), (("invalid_pack", wrapper[1]),)
    keys = set()
    diagnostics = []
    counts = item_keys(document["items"])
    for index, row in enumerate(document["items"]):
        key = row.get("itemKey") if isinstance(row, dict) else None
        if not valid_item_key(key) or not (flat_item_definition(row) or flat_weapon_definition(row)):
            diagnostics.append(("invalid_item_definition", f"items[{index}]"))
        elif counts[key] > 1:
            diagnostics.append(("duplicate_item_key", repr(key)))
        elif (not _engine_text(row.get("name"), _TYPE_NAME_MAX)
                or not _engine_text(row.get("description", ""), TYPE_DESCRIPTION_MAX)):
            diagnostics.append(("invalid_item_text", repr(key)))
        else:
            accepted = item_catalog._module_entries(dict(header, items=[row]), str(path), None)[2]
            if accepted:
                keys.add(key)
                if item_catalog._module_item(accepted[0], warn=False)["kind"] != accepted[0]["kind"]:
                    # A weapon whose base is not a plain SRD weapon: listed as a plain item.
                    diagnostics.append(("unknown_weapon_base", repr(key)))
            else:
                diagnostics.append(("invalid_item_definition", repr(key)))
    return keys, tuple(diagnostics)


def loot_row_issue(row, keys, counts):
    if not isinstance(row, dict) or set(row) != {"itemKey", "quantity"}:
        return "invalid_loot_row"
    key = row["itemKey"]
    if not valid_item_key(key):
        return "invalid_loot_row"
    if counts[key] > 1:
        return "duplicate_loot_key"
    if key not in keys:
        return "unknown_item_key"
    if type(row["quantity"]) is not int or not 1 <= row["quantity"] <= _MAX_TAKE_QUANTITY:
        return "invalid_quantity"
    return None


def module_item_advisories(directory):
    """An optional pack or area read cannot interrupt module validation."""
    try:
        return _module_item_advisories(directory)
    except Exception as exc:
        return (("module_item_check_failed", type(exc).__name__),)


def _module_item_advisories(directory):
    path = directory / PACK_FILE
    diagnostics = []
    keys = set()
    try:
        document = json.loads(path.read_bytes())
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        diagnostics.append(("invalid_pack", str(path.name)))
    else:
        keys, problems = accepted_items(document, path)
        diagnostics.extend(problems)
        if keys and document["namespace"] in pack_namespaces(directory.parent, except_directory=directory):
            diagnostics.append(("namespace_collision", document["namespace"]))
            keys.clear()

    areas = sorted((directory / "areas").glob("*.json"))
    areas.extend(file for file in sorted(directory.glob("*.json"))
                 if file.name not in {area.name for area in areas})
    for file in areas:
        try:
            area = json.loads(file.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(area, dict) or not isinstance(area.get("locations"), list):
            continue
        for location in area["locations"]:
            if not isinstance(location, dict) or "lootItems" not in location:
                continue
            rows = location["lootItems"]
            label = f"{file.name}/{location.get('locationId')}"
            if not isinstance(rows, list):
                diagnostics.append(("invalid_loot_list", label))
                continue
            counts = item_keys(rows)
            for index, row in enumerate(rows):
                issue = loot_row_issue(row, keys, counts)
                if issue:
                    diagnostics.append((issue, f"{label}/lootItems[{index}]"))
    return tuple(diagnostics)
