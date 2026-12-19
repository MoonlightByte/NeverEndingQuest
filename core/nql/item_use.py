"""Typed healing consumables: the engine spends, rolls and caps the heal (#1331)."""
from copy import deepcopy
import uuid

from core.nql import apply, checks, genesis, item_catalog


def catalog_link(row):
    """D1 (owner, 2026-12-18): the catalog id of a carried row that has none, or None.

    A key lookup on a typed sheet field, not prose matching: the row's
    structured item_name, normalised the way the catalog keys its own names
    (strip, casefold; startup_rows._base_entries), must equal the canonical
    name of exactly one catalog entry, and that entry must have a typed use.
    Descriptions, narration and player text are never read."""
    if not isinstance(row, dict) or row.get("catalog_id"):
        return None
    name = str(row.get("item_name") or "").strip().casefold()
    if not name:
        return None
    found = [e for e in item_catalog.entries().values()
             if str(e.get("name", "")).strip().casefold() == name]
    if len(found) != 1:
        return None
    use = found[0].get("use")
    return found[0].get("id") if isinstance(use, dict) and use.get("activation") == "bonus_action" else None


def write_link(row):
    """Write the D1 link onto the sheet row, so the next use is by id. True when written."""
    link = catalog_link(row)
    if link is None:
        return False
    row["catalog_id"] = link
    return True


def reference(row):
    """The stored-id reference of a row with a typed use: nqlId first, else its catalog id or D1 link."""
    if row.get("nql_id"):
        return {"nqlId": row["nql_id"]}
    return {"catalog_id": row.get("catalog_id") or catalog_link(row)}


def resolve_row(sheet, reference):
    """Resolve exactly one equipment row by its stored id, never its name.

    A catalog_id reference no row carries resolves to the one untyped row
    linked to that id by its structured item_name (catalog_link, D1)."""
    if not isinstance(reference, dict) or len(reference) != 1:
        return None
    if set(reference) == {"nqlId"}:
        field, value = "nql_id", reference["nqlId"]
    elif set(reference) == {"catalog_id"}:
        field, value = "catalog_id", reference["catalog_id"]
    else:
        return None
    if not isinstance(value, str) or not value:
        return None
    rows = [(i, r) for i, r in enumerate((sheet or {}).get("equipment") or [])
            if isinstance(r, dict) and r.get(field) == value]
    if not rows and field == "catalog_id":
        rows = [(i, r) for i, r in enumerate((sheet or {}).get("equipment") or [])
                if isinstance(r, dict) and catalog_link(r) == value]
    return only_held(rows)


def only_held(rows):
    """spent-item2: the one (index, row) of ``rows``, or None. Several rows
    resolve to the one held row when every other is spent (held(), the same
    typed rule the views use): an old save can hold a spent row beside a
    bought one of the same item."""
    if len(rows) > 1:
        rows = [(i, r) for i, r in rows if held(r)]
    return rows[0] if len(rows) == 1 else None


def authored_use(row):
    """The typed use the item's catalog entry gives (SRD pack or a module's
    authored heal), or None."""
    entry = item_catalog.entry(row.get("catalog_id") or catalog_link(row)) or {}
    use = entry.get("use")
    return use if isinstance(use, dict) and use.get("activation") == "bonus_action" else None


# heal-items3: a row's own typed weapon or armour fields (char_schema equipment).
ARMS_FIELDS = ("damage", "attack_bonus", "weapon_type", "ac_base", "ac_bonus", "armor_category")
ARMS_KINDS = ("weapon", "armor", "ammunition")


def arms_data(row, sheet=None):
    """heal-items3: which typed weapon or armour data the row carries, or None.

    Typed data only, whatever the row's item_type says: the row's own
    ARMS_FIELDS; its catalog entry's kind (by catalog_id, or the exact
    canonical name key the D1 link uses) in ARMS_KINDS; or, with the sheet,
    an attacksAndSpellcasting entry whose name key equals the row's
    item_name key (the attack the sheet links to that item)."""
    if not isinstance(row, dict):
        return None
    for field in ARMS_FIELDS:
        if row.get(field) is not None:
            return field
    key = str(row.get("item_name") or "").strip().casefold()
    entry = item_catalog.entry(row.get("catalog_id"))
    found = [entry] if entry else [e for e in item_catalog.entries().values()
                                   if key and str(e.get("name", "")).strip().casefold() == key]
    for e in found:
        if e.get("kind") in ARMS_KINDS:
            return "catalog kind %s" % e["kind"]
    for attack in (sheet or {}).get("attacksAndSpellcasting") or []:
        if isinstance(attack, dict) and key and str(attack.get("name") or "").strip().casefold() == key:
            return "attack entry"
    return None


def typed_consumable(row, sheet=None):
    """heal-items2: the sheet row is typed as a consumable (item_type
    "consumable" or consumable true, char_schema's own typed fields), and
    (heal-items3) carries no typed weapon or armour data."""
    return (isinstance(row, dict) and (row.get("item_type") == "consumable" or row.get("consumable") is True)
            and arms_data(row, sheet) is None)


def use_data(row):
    """The row's typed use: its catalog entry's first; else the dice a
    storyteller set on this row (heal-items1 trial, row "heal", bounded by
    item_catalog.heal_dice). Set dice never override authored ones, and are
    read only on a typed consumable with some left (heal-items2)."""
    use = authored_use(row)
    if use is not None:
        return use
    if not typed_consumable(row) or type(row.get("quantity")) is not int or row["quantity"] <= 0:
        return None
    dice = item_catalog.heal_dice(row.get("heal"))
    return item_catalog.heal_use(dice, "storyteller") if dice else None


def heal_text(row):
    """heal-items2: the row's typed healing dice as "NdM+K" (catalog, module or
    storyteller-set), for the sheet views the storyteller and reviewer read; or None."""
    use = use_data(row) if isinstance(row, dict) else None
    if use is None:
        return None
    heal = use["heal"]
    return "%dd%d+%d" % (heal["count"], heal["sides"], heal["bonus"])


def dice_source(row):
    """"catalog", "module" or "storyteller": where the row's dice come from, or None."""
    use = use_data(row)
    if use is None:
        return None
    if use.get("source") in ("module", "storyteller"):
        return use["source"]
    return "catalog"


def held(row):
    """spent-item1: the sheet still holds this equipment row. A row the engine
    spent to quantity 0 stays on the sheet (combat and useItem keep it, and the
    next equipment change clears it, #1197), but it is no longer carried, so the
    player's panels and the storyteller's sheet lists leave it out. A charged
    row at 0 is a destroyed unit with its own tag (H2b-3) and is still listed."""
    if not isinstance(row, dict):
        return True
    quantity = row.get("quantity")
    return not (type(quantity) is int and quantity <= 0 and not isinstance(row.get("charges"), dict))


def available(sheet):
    result = []
    for row in (sheet or {}).get("equipment") or []:
        if (isinstance(row, dict) and type(row.get("quantity")) is int
                and row["quantity"] > 0 and use_data(row)):
            ref = reference(row)
            if resolve_row(sheet, ref):
                result.append({"item": ref, "name": row.get("item_name"), "use": use_data(row)})
    return result


def heal(owner, target, reference, *, seed=None):
    """Return engine HP, quantity and roll receipt; never mutate the input sheets."""
    found = resolve_row(owner, reference)
    if found is None:
        raise ValueError("potion item id does not resolve to one owned row")
    return heal_row(owner, target, found[0], seed=seed)


def heal_row(owner, target, index, *, seed=None):
    """``heal`` for the owner's row at ``index`` (a row the caller already
    resolved by typed identity; a row with no stored id is reached this way)."""
    row = (owner.get("equipment") or [])[index]
    use = use_data(row)
    if use is None:
        raise ValueError("item has no typed bonus-action use")
    count = use["heal"]["count"]
    sides = use["heal"]["sides"]
    bonus = use["heal"]["bonus"]
    if any(type(value) is not int for value in (count, sides, bonus)):
        raise ValueError("healing count, sides and bonus must be typed integers")
    sheets = [deepcopy(owner)] if owner["name"] == target["name"] else [deepcopy(owner), deepcopy(target)]
    cid, tid = genesis.character_id(owner), genesis.character_id(target)
    iid = row.get("nql_id") or "item:consumable"
    q = genesis._q
    seed = seed or checks.fresh_seed()
    source = 'rules { transfer unequips; wear any; }\nclock "second" at 0;\nlocation "loc:combat" named "Combat";\n'
    for sheet in sheets:
        source += (f'character {q(genesis.character_id(sheet))} named {q(sheet["name"])} at "loc:combat" {{ '
                   f'resource "hp" = {sheet["hitPoints"]} min 0 max {sheet["maxHitPoints"]}; }}\n')
    source += (f'item {q(iid)} named {q(row["item_name"])} {{ owner {q(cid)}; custody character {q(cid)}; '
               f'quantity {row["quantity"]}; }}\n')
    source += 'equipment "nql-equipment-v1" { slot "hand" capacity 2; }\n'
    if cid != tid:
        source += f'relation character {q(tid)} "party-member" character {q(cid)} = 1;\n'
    source += f'''battle "nql-battle-v1" {{
 health "hp"; defense "defense"; initiative "initiative";
 party {q(cid)} relation "party-member" strength 1;
 roll sides 20 miss 1 critical 20 multiply 2;
 grid "feet" square 5; clock "second" round 6;
 seed {int(seed[0])} {int(seed[1])}; zero protected stable_down opposition dead;
 action "ability:consumable-heal";
}}
ability "ability:consumable-heal" named "Consumable healing" {{
 parameter "actor" character; parameter "target" character;
 action actor param "actor" phase exploration;
 roll heal param "target" resource "hp" dice {count} sides {sides} bonus from param "target" {{ constant {bonus}; }};
}}
'''
    response = apply.call({"world": source, "world_name": "consumable-heal.nql",
        "actions": f'consume {q(iid)} from {q(cid)} by 1;\n'
                   f'invoke "ability:consumable-heal" {{ "actor" = character {q(cid)}; "target" = character {q(tid)}; roll 0 engine; }};',
        "actor": {"kind": "character", "id": cid}, "request": "consumable:" + uuid.uuid4().hex,
        "status": [tid], "items_at": [{"kind": "character", "id": cid}]})
    if not response.get("ok"):
        raise ValueError("potion engine refused: %s" % (response.get("diagnostics") or response.get("fault") or response.get("error")))
    hp = next(s["resources"]["hp"]["current"] for s in response["status"] if s["character"]["id"] == tid)
    items = next(v["items"] for v in response["items_at"] if v["at"]["id"] == cid)
    quantity = next((i["quantity"] for i in items if i["id"] == iid), 0)
    rolls = [e["resource_roll"] for e in response["receipt"]["events"] if "resource_roll" in e]
    return {"hitPoints": hp, "quantity": quantity, "rolls": rolls}
