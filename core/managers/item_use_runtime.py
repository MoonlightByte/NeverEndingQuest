# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""A healing item used outside combat (the useItem action, potion1).

The storyteller decides and narrates; the engine rolls and applies. Before the
draft is reviewed, ``score`` rolls the item's catalog dice through the engine
(core/nql/item_use.heal, a seeded world that also spends one) and applies the
rolled total to a copy of the drinker's hit point pool through the engine pool
path (core/nql/resources.apply_deltas: capped at the effective maximum, a
character at 0 wakes). The result goes back to the storyteller, who narrates
that number, and rides on the action as ``engineResult``. At commit,
``apply_use`` repeats the same seeded roll on the stored sheets and writes the
spend and the hit points, each sheet atomically, with a receipt (``itemUses``)
that answers a retried request without a second spend.

Identity is typed: the owner and drinker are exact sheet names (checked
before review), the item is the owner's row whose item_name equals itemName
(the expendCharges and transferItem convention), and the row's use comes from
its catalog id or its D1 catalog link (item_use.catalog_link).

heal-items1: the dice come from the SRD catalog, from a module's authored
``heal`` (both typed data), or, for an item with neither, from the dice the
storyteller sets on the action (``heal``, "NdM" or "NdM+K" within
item_catalog's HEAL_* bounds). Set dice are written onto the row and are the
item's dice from then on; they never override authored dice.
"""
import copy
import os
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from core.nql import acquisition, checks, item_catalog, item_use
from utils.encoding_utils import safe_json_load
from utils.enhanced_logger import info, warning

# Refusal codes; the reason text goes to the storyteller, never to the player.
OWNER_DOWN = "owner_down"
NO_ROW = "no_row"
NONE_LEFT = "none_left"
NO_USE = "no_use"
NO_SHEET = "no_sheet"
NOT_CONSUMABLE = "not_consumable"


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _resolve(name: Any) -> Optional[str]:
    from core.managers.item_acquisition import _resolve as resolve
    return resolve(name) if isinstance(name, str) else None


def _refuse(code: str, reason: str) -> Dict[str, Any]:
    return {"ok": False, "code": code, "reason": reason}


def valid_seed(seed: Any) -> Optional[Tuple[int, int]]:
    if (isinstance(seed, (list, tuple)) and len(seed) == 2
            and all(type(w) is int and 0 <= w < 2 ** 63 for w in seed)):
        return int(seed[0]), int(seed[1])
    return None


def dice_bounds() -> str:
    """The storyteller dice bounds, as the refusal states them."""
    return "NdM or NdM+K, N %d to %d, M one of %s, K %d to %d" % (
        item_catalog.HEAL_COUNT[0], item_catalog.HEAL_COUNT[1],
        ", ".join(str(m) for m in item_catalog.HEAL_SIDES), item_catalog.HEAL_BONUS[0], item_catalog.HEAL_BONUS[1])


def score_sheets(owner: Dict[str, Any], target: Dict[str, Any], item_name: Any,
                 seed: Optional[Tuple[int, int]] = None, heal: Any = None) -> Dict[str, Any]:
    """Roll and apply on copies. {"ok": True, "result", "owner", "target"} or a refusal.

    ``result`` is the engineResult the action carries; ``owner`` and
    ``target`` are the sheets as they would be written. ``target`` is
    ``owner`` when one character drinks their own item."""
    from core.effects.effective import effective_sheet
    from core.nql import resources as nql_resources
    from core.nql import stats as nql_stats
    from updates.update_character_info import _copy_engine_pools

    same = _norm(owner.get("name")) == _norm(target.get("name"))
    owner_hp = owner.get("hitPoints")
    if type(owner_hp) is not int or owner_hp <= 0:
        # House rule (no death saves): a character at 0 is unconscious and cannot act.
        return _refuse(OWNER_DOWN, "%s is at 0 hit points, unconscious, and cannot use an item; an ally can "
                       "give it to them" % owner.get("name"))
    wanted = _norm(item_name)
    rows = [(i, r) for i, r in enumerate(owner.get("equipment") or [])
            if isinstance(r, dict) and wanted and _norm(r.get("item_name")) == wanted]
    # spent-item2: a spent row of the same name (hidden from the views) does not count.
    stock_entry = None
    found = item_use.only_held(rows)
    if found is None:
        # Old purchases could leave multiple equivalent stacks. Spend one
        # by its own id only when every held unit is interchangeable.
        held = [(i, r) for i, r in rows if item_use.held(r)]
        if held and isinstance(held[0][1].get("catalog_id"), str):
            entry = item_catalog.entry(held[0][1]["catalog_id"])
            if (entry and item_use.authored_use(held[0][1])
                    and all(r.get("nql_id") and acquisition.matches_consumable(r, entry) for _, r in held)):
                found = held[0]
                stock_entry = entry
    if found is None:
        return _refuse(NO_ROW, "%s has %s item named %r" % (
            owner.get("name"), "no" if not rows else "more than one", item_name))
    index = found[0]
    row = owner["equipment"][index]
    if type(row.get("quantity")) is not int or row["quantity"] <= 0:
        return _refuse(NONE_LEFT, "%s has no %s left" % (owner.get("name"), row.get("item_name")))
    use = item_use.use_data(row)
    set_dice = None
    if use is None:
        # heal-items1 (trial): no authored dice and none set before; the
        # storyteller's typed dice parameter, bounded, or a refusal.
        arms = item_use.arms_data(row, owner)
        if arms is not None:
            # heal-items3: typed weapon or armour data wins over item_type.
            return _refuse(NOT_CONSUMABLE, "%s is a weapon or armour on %s's sheet (%s), so it cannot be "
                           "used up to restore hit points" % (row.get("item_name"), owner.get("name"), arms))
        if not item_use.typed_consumable(row, owner):
            # heal-items2: only a row the sheet types as a consumable takes set dice.
            return _refuse(NOT_CONSUMABLE, "%s is not a consumable on %s's sheet (item_type %s), so it "
                           "cannot be used up to restore hit points" % (row.get("item_name"), owner.get("name"),
                                                                       row.get("item_type")))
        set_dice = item_catalog.parse_dice(heal)
        if set_dice is None:
            if heal is None:
                return _refuse(NO_USE, "%s has no heal dice shown and the useItem set none" % row.get("item_name"))
            return _refuse(NO_USE, "the heal dice %r are not %s" % (heal, dice_bounds()))
        use = item_catalog.heal_use(set_dice, "storyteller")
    ref = item_use.reference(row)
    if ref != {"catalog_id": None}:
        found = item_use.resolve_row(owner, ref)
        if found is None or found[0] != index:
            return _refuse(NO_ROW, "%s's %s cannot be told apart from another row" % (owner.get("name"),
                                                                                        row.get("item_name")))
    seed = seed or checks.fresh_seed()
    roll_owner = copy.deepcopy(owner)
    if set_dice is not None:
        roll_owner["equipment"][index]["heal"] = dict(set_dice)
    roll_target = roll_owner if same else copy.deepcopy(target)
    if type(roll_target.get("hitPoints")) is not int or roll_target["hitPoints"] <= 0:
        # The roll world cannot declare a character at 0 (E_BATTLE creation
        # health). Only the dice and the spend are taken from this world; the
        # hit points are applied below by the engine pool path from the real
        # sheet, which wakes a character at 0.
        roll_target["hitPoints"] = 1
    rolled = item_use.heal_row(roll_owner, roll_target, index, seed=seed)
    total = sum(int(r.get("requested")) for r in rolled["rolls"] if type(r.get("requested")) is int)
    if total <= 0:
        return _refuse(NO_USE, "the engine returned no healing roll for %s" % row.get("item_name"))

    new_owner = copy.deepcopy(owner)
    item_use.write_link(new_owner["equipment"][index])
    if set_dice is not None:
        # The item's dice from now on (the same item heals the same way).
        new_owner["equipment"][index]["heal"] = dict(set_dice)
    if rolled["quantity"] <= 0:
        # heal-items2: a spent row keeps no set dice; a restock is judged fresh.
        new_owner["equipment"][index].pop("heal", None)
    new_owner["equipment"][index]["quantity"] = rolled["quantity"]
    base = new_owner if same else copy.deepcopy(target)
    effective_max = effective_sheet(base).get("maxHitPoints")
    outcome = nql_resources.apply_deltas(base, {"hpDelta": total},
                                         max_hp=effective_max if type(effective_max) is int else None)
    if not outcome.ok:
        return _refuse(NO_USE, "the engine refused the healing: %s" % outcome.reason)
    before = base["hitPoints"]
    _copy_engine_pools(outcome.sheet, base)
    nql_stats.carry_states(outcome.sheet, base)
    result = {
        "item": row.get("item_name"),
        "regained": base["hitPoints"] - before,
        "rolled": total,
        "dice": "%dd%d+%d" % (use["heal"]["count"], use["heal"]["sides"], use["heal"]["bonus"]),
        "diceSource": item_use.dice_source(roll_owner["equipment"][index]),
        "hitPointsBefore": before,
        "hitPointsAfter": base["hitPoints"],
        "maxHitPoints": effective_max if type(effective_max) is int else base.get("maxHitPoints"),
        "left": acquisition.stock_total(new_owner, new_owner["equipment"][index], stock_entry),
        "seed": [int(seed[0]), int(seed[1])],
    }
    return {"ok": True, "result": result, "owner": new_owner, "target": base, "same": same}


def score(owner_name: Any, target_name: Any, item_name: Any,
          seed: Optional[Tuple[int, int]] = None, heal: Any = None) -> Dict[str, Any]:
    """``score_sheets`` on the stored sheets; nothing is written."""
    owner_path, target_path = _resolve(owner_name), _resolve(target_name)
    if owner_path is None or target_path is None:
        return _refuse(NO_SHEET, "no character sheet for %r" % (owner_name if owner_path is None else target_name))
    owner = safe_json_load(owner_path)
    target = owner if owner_path == target_path else safe_json_load(target_path)
    if not isinstance(owner, dict) or not isinstance(target, dict):
        return _refuse(NO_SHEET, "the character sheet could not be read")
    return score_sheets(owner, target, item_name, seed, heal)


def message(owner: Any, target: Any, item: Any, result: Dict[str, Any]) -> str:
    """The engine's account of one use, for the storyteller's note."""
    who = target if _norm(owner) == _norm(target) else "%s, given it by %s," % (target, owner)
    return ("%s used one %s: rolled %s = %d, regained %d hit points (now %d of %d); %s has %d left."
            % (who, item, result["dice"], result["rolled"], result["regained"], result["hitPointsAfter"],
               result["maxHitPoints"], owner, result["left"]))


def _write(path: str, sheet: Dict[str, Any]) -> Optional[str]:
    from core.managers.item_charges import _write_sheet
    return _write_sheet(path, sheet)


def apply_use(owner_name: Any, target_name: Any, item_name: Any, engine_result: Any = None,
              request_id: Optional[str] = None, heal: Any = None) -> Dict[str, Any]:
    """Commit one use: the scored seed again on the stored sheets, then the
    writes. {"success": True, "message", "result"} or {"success": False, "error"}."""
    from core.managers.item_acquisition import receipt_for
    from updates.update_character_info import (
        _get_character_update_lock, read_sheet_waiting, wait_for_sheet_lease,
    )

    owner_path, target_path = _resolve(owner_name), _resolve(target_name)
    if owner_path is None or target_path is None:
        return {"success": False, "error": "no character sheet for %r" % (
            owner_name if owner_path is None else target_name)}
    request = request_id or "useItem:%s" % datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
    seed = valid_seed((engine_result or {}).get("seed")) if isinstance(engine_result, dict) else None
    same = owner_path == target_path

    # The row that was scored: the storyteller may have called it by another name. Unscored, the number alone tells.
    scored_item = engine_result.get("item") if isinstance(engine_result, dict) else None

    def repeats(receipt):  # the drinker's sheet keeps the receipt of a gift too, so it says whose the item was
        return ((scored_item is None or _norm(receipt.get("item")) == _norm(scored_item))
                and _resolve(receipt.get("owner")) == owner_path and _resolve(receipt.get("target")) == target_path)

    with _get_character_update_lock(os.path.basename(owner_path)[:-5]):
        with wait_for_sheet_lease(owner_path, owner_name):
            owner = read_sheet_waiting(owner_path, owner_name)
            if not owner:
                return {"success": False, "error": "could not load the character sheet"}
            done, request = receipt_for(owner.get("itemUses"), request, repeats)
            if done is None:
                target = owner if same else safe_json_load(target_path)
                if not isinstance(target, dict):
                    return {"success": False, "error": "could not load the character sheet"}
                scored = score_sheets(owner, target, item_name, seed, heal)
                if not scored["ok"]:
                    return {"success": False, "error": scored["reason"]}
                result = scored["result"]
                if isinstance(engine_result, dict) and any(
                        engine_result.get(k) != result[k] for k in ("regained", "hitPointsAfter", "left")):
                    warning("ITEM USE: the stored sheets changed after scoring; the engine's new result stands "
                            "(%r -> %r)" % (engine_result, result), category="character_updates")
                text = message(owner.get("name"), target.get("name"), result["item"], result)
                done = {"request": request, "owner": owner.get("name"), "target": target.get("name"), "item": result["item"],
                        "result": copy.deepcopy(result), "message": text}
                written = scored["target"] if same else scored["owner"]
                written["itemUses"] = [r for r in written.get("itemUses") or [] if isinstance(r, dict)] + [done]
                error_text = _write(owner_path, written)
                if error_text:
                    return {"success": False, "error": error_text}
    if not same:
        # The drinker's hit points: the rolled total through the engine pool
        # path on the sheet read under its own lock (the spend is already
        # written with its receipt, so a retry applies only what is missing).
        with _get_character_update_lock(os.path.basename(target_path)[:-5]):
            with wait_for_sheet_lease(target_path, target_name):
                target = read_sheet_waiting(target_path, target_name)
                if not target:
                    return {"success": False, "error": "could not load the character sheet"}
                if done not in (target.get("itemUses") or []):  # two may give the same friend one, with one number
                    pending_target = _heal_only(target, done["result"]["rolled"])
                    if pending_target is None:
                        return {"success": False, "error": "the engine refused the healing"}
                    pending_target["itemUses"] = [r for r in target.get("itemUses") or []
                                                  if isinstance(r, dict)] + [dict(done)]
                    error_text = _write(target_path, pending_target)
                    if error_text:
                        return {"success": False, "error": error_text}
    info("ITEM USE: %s" % done["message"], category="character_updates")
    return {"success": True, "message": done["message"], "result": done["result"]}


def _heal_only(sheet: Dict[str, Any], total: int) -> Optional[Dict[str, Any]]:
    from core.effects.effective import effective_sheet
    from core.nql import resources as nql_resources
    from core.nql import stats as nql_stats
    from updates.update_character_info import _copy_engine_pools

    base = copy.deepcopy(sheet)
    effective_max = effective_sheet(base).get("maxHitPoints")
    outcome = nql_resources.apply_deltas(base, {"hpDelta": total},
                                         max_hp=effective_max if type(effective_max) is int else None)
    if not outcome.ok:
        return None
    _copy_engine_pools(outcome.sheet, base)
    nql_stats.carry_states(outcome.sheet, base)
    return base
