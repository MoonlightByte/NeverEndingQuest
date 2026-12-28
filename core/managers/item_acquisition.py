# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""A party character acquires an item from the SRD catalog (the acquireItem action).

One engine request pays the price (the host makes change) and creates the item
from its catalog type; the sheet is rewritten from the engine's views, or
nothing changes. A receipt on the sheet (``acquisitions``) answers a retried
request id as already applied: a world rebuilt from the sheets has no history
(kit acquire_gate.py), so the host guards its own retries.
"""
import copy
import json
import os
import shutil
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core.managers import refusal_lines
from core.nql import acquisition, apply, armor_class, genesis, item_catalog, stats
from utils.encoding_utils import safe_json_load
from utils.enhanced_logger import debug, info, warning
from utils.file_operations import safe_write_json

# P3a: the refusal texts' fixed route for an item that is not listed.
LOOT_ROUTE = "with updateCharacterInfo, or for standard gear with acquireItem by itemName (price 0 for found gear)"


def _present(value: Any) -> bool:
    """A catalogId or itemName is given only as a non-empty string (P3a)."""
    return isinstance(value, str) and value != ""


def _stops():
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop
    return (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop)


def _waiting(message: str):
    """The dispatch wait: a no-argument callable on the turn's live-provider scope."""
    def wait() -> None:
        from utils.capture.live_provider_call import _interruptible_wait, get_live_provider_scope
        _interruptible_wait(0.25, get_live_provider_scope(), message)
    return wait


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _held_member_paths(party_tracker: Dict[str, Any], *, wait=None) -> List[str]:
    """The sheet path of each party member and partyNPC, through #1254's one
    member-to-sheet resolver, normalized for comparison and without repeats."""
    from core.ai.action_handler import _party_sheet_path

    party = party_tracker if isinstance(party_tracker, dict) else {}
    names = [m for m in party.get("partyMembers") or []]
    names += [n.get("name") for n in party.get("partyNPCs") or [] if isinstance(n, dict)]
    paths: List[str] = []
    for name in names:
        if not isinstance(name, str) or not name.strip():
            continue
        key = _path_key(_party_sheet_path(party.get("module"), name, wait=wait))
        if key not in paths:
            paths.append(key)
    return paths


def _holder_sheet(path: str, wait) -> Any:
    """A holder's sheet read-only, for the loot count. With ``wait`` (the
    commit) a busy read waits and a corrupt or missing sheet counts as 0; without
    it (the views) any unreadable sheet counts as 0 with one WARN per stamp."""
    from utils.transient_filesystem import (
        ReadOnlySaveStop, is_transient_filesystem_error, read_bytes_preserving_errors,
        retry_transient_filesystem,
    )

    while True:
        try:
            raw = retry_transient_filesystem(lambda: read_bytes_preserving_errors(path))
            return json.loads(raw.decode("utf-8"))
        except ReadOnlySaveStop:
            raise
        except FileNotFoundError:
            return None
        except OSError as error:
            if wait is None or not is_transient_filesystem_error(error):
                stamp = item_catalog._stamp(path)
                item_catalog._loot_warn((path, stamp, "holder"),
                                        f"{path} could not be read for the loot count ({error}); counted as 0")
                return None
        except (ValueError, RecursionError) as error:
            stamp = item_catalog._stamp(path)
            item_catalog._loot_warn((path, stamp, "holder"),
                                    f"{path} could not be read for the loot count ({error}); counted as 0")
            return None
        wait()


def _campaign_receipts(*, target=None, wait=None):
    """Typed location receipts on the campaign's root sheets, including departed holders."""
    from updates.update_character_info import _sheet_candidates

    target_key = _path_key(target[0]) if target else None
    for path in _sheet_candidates(wait):
        # Match the root sheet naming rule, including the legacy characters/.json.
        stem = os.path.basename(path)[:-len(".json")]
        if "." in stem or stem.endswith("_BU"):
            continue
        key = _path_key(path)
        sheet = target[1] if key == target_key else _holder_sheet(key, wait)
        receipts = sheet.get("acquisitions") if isinstance(sheet, dict) else None
        for receipt in receipts if isinstance(receipts, list) else []:
            if isinstance(receipt, dict) and isinstance(receipt.get("source"), dict):
                yield receipt


def _loot_remaining(listing: List[Dict[str, Any]], location_id: str, *, target=None, wait=None) -> List[Dict[str, Any]]:
    """Authored stock minus every campaign sheet's receipts from this location.
    The original taker's receipt survives transfers and roster changes."""
    if not listing:
        return []
    taken = dict.fromkeys((entry["catalogId"] for entry in listing), 0)
    for receipt in _campaign_receipts(target=target, wait=wait):
        catalog_id, quantity = receipt.get("catalogId"), receipt.get("quantity")
        if (receipt["source"].get("locationId") == location_id and isinstance(catalog_id, str)
                and catalog_id in taken and type(quantity) is int and quantity > 0):
            taken[catalog_id] += quantity
    return [dict(e, remaining=max(0, e["authored"] - taken[e["catalogId"]])) for e in listing]


def location_receipt_ids(location_id: Any, *, wait=None) -> set:
    """#2394 R1: the catalogIds with a typed take receipt from ``location_id``
    (quantity at least 1) on any campaign sheet, the receipts _loot_remaining
    counts. An unreadable sheet adds none."""
    taken = set()
    for receipt in _campaign_receipts(wait=wait):
        catalog_id, quantity = receipt.get("catalogId"), receipt.get("quantity")
        if (receipt["source"].get("locationId") == location_id and isinstance(catalog_id, str)
                and type(quantity) is int and quantity > 0):
            taken.add(catalog_id)
    return taken


def taken_things(*, wait=None) -> Counter:
    """#2577: {(catalogId, locationId): quantity} of every typed take receipt."""
    taken: Counter = Counter()
    for receipt in _campaign_receipts(wait=wait):
        if isinstance(receipt.get("catalogId"), str):
            quantity = receipt.get("quantity")
            taken[receipt["catalogId"], receipt["source"].get("locationId")] += quantity if type(quantity) is int else 0
    return taken


def held_things(party_tracker: Dict[str, Any], *, wait=None) -> Optional[Dict[str, Dict[str, int]]]:
    """#2577: {holder: {catalog id: quantity}} of the typed rows that are the party's: each
    member and companion by their engine id, and its own chests (core/nql/things.py). None
    when one of these files cannot be read now, as a thing in it would seem gone."""
    from core.nql import things

    sheets = [_holder_sheet(path, wait) for path in _held_member_paths(party_tracker, wait=wait)]
    stored = _holder_sheet("player_storage.json", wait) if os.path.isfile("player_storage.json") else {}
    if not all(isinstance(sheet, dict) for sheet in [*sheets, stored]):
        return None
    chests = stored.get("playerStorage")
    chests = [chest.get("contents") for chest in chests if isinstance(chest, dict)] if isinstance(chests, list) else []
    held: Dict[str, Dict[str, int]] = {}
    for holder, lists in [*((genesis.character_id(sheet), (sheet.get("equipment"), sheet.get("ammunition"))) for sheet in sheets),
                          (things.OWN_CHESTS, chests)]:
        own = held.setdefault(holder, {})
        for row in (row for rows in lists if isinstance(rows, list) for row in rows if isinstance(row, dict)):
            quantity = row.get("quantity", 1)
            if isinstance(row.get("catalog_id"), str) and quantity != 0:
                own[row["catalog_id"]] = own.get(row["catalog_id"], 0) + (quantity if type(quantity) is int and quantity > 0 else 1)
    return held


def _turn_location_id(party: Dict[str, Any]) -> str:
    return str((party.get("worldConditions") or {}).get("currentLocationId") or "party")


def loot_view(location: Any, module: Any, party_tracker: Dict[str, Any], *, wait=None) -> List[Dict[str, Any]]:
    """[{catalogId, name, remaining}] for a location's lootItems, as the DM and
    the validator see them; [] when nothing resolves. Stops propagate."""
    return loot_view_status(location, module, party_tracker, wait=wait)[0]


def loot_view_status(location: Any, module: Any, party_tracker: Dict[str, Any], *,
                     wait=None) -> Tuple[List[Dict[str, Any]], bool]:
    """#2394: (loot_view's rows, complete); ``complete`` as
    item_catalog.loot_resolution gives it, and False when the view fails."""
    try:
        listing, complete = item_catalog.loot_resolution(location, module, wait=wait)
        if not listing:
            return [], complete
        party = party_tracker if isinstance(party_tracker, dict) else {}
        return [{"catalogId": e["catalogId"], "name": e["name"], "remaining": e["remaining"]}
                for e in _loot_remaining(listing, _turn_location_id(party))], complete
    except _stops():
        raise
    except Exception as error:  # noqa: BLE001 - loot never stops a turn
        location_id = location.get("locationId") if isinstance(location, dict) else None
        item_catalog._loot_warn((location_id, "view"), f"location {location_id}: loot view failed ({error})")
        return [], False


def listing_text(listing: List[Dict[str, Any]]) -> str:
    """``<catalogId> (<name>)`` entries, or ``(<name>, remaining <n>)`` from the commit's count."""
    return "; ".join(f"{e['catalogId']} ({e['name']}, remaining {e['remaining']})" if "remaining" in e
                     else f"{e['catalogId']} ({e['name']})" for e in listing)


def dispatch_refusal(error: str, listing: List[Dict[str, Any]]) -> str:
    """The dispatch text for a refused catalogId take (section 3.3)."""
    head = (f"Acquire Error: {error}. Nothing changed: no item was added. Later actions from this response have "
            "not executed. Do not repeat earlier completed actions. ")
    if not listing:
        return head + f"No loot is listed here: record the item {LOOT_ROUTE}."
    return head + (f"Loot listed here: {listing_text(listing)}. If the item is listed, use one listed catalogId "
                   "exactly as listed, with quantity no more than remaining (Current Location shows its remaining), "
                   "price 0 or none, for a current party member; being listed is not being seen; when remaining is 0 "
                   f"the party already took it: narrate that it is gone. An item that is not listed is recorded {LOOT_ROUTE}.")


def precheck_refusal(text: str, listing: List[Dict[str, Any]]) -> str:
    """The pre-check text for a refused catalogId take (section 3.3)."""
    head = (f"The previous structured response was rejected before anything was shown: {text}. Keep the outcome "
            "your narration describes and ")
    if not listing:
        return head + f"record the item {LOOT_ROUTE}: no loot is listed here. Return the complete corrected JSON."
    return head + ("correct only that action. If the item is listed, use one listed catalogId exactly as listed, no "
                   "itemName, price 0 or none, a current party member as characterName; a listed item may already be "
                   "gone (Current Location shows its remaining), and being listed is not being seen. Loot listed here: "
                   f"{listing_text(listing)}. An item that is not listed is recorded {LOOT_ROUTE}. Return the complete "
                   "corrected JSON.")


def _resolve(character_name: str) -> Optional[str]:
    from core.managers.item_transfer import _resolve as resolve
    return resolve(character_name)


def _backup(path: str) -> Optional[str]:
    backup = f"{path}.acquire.bak"
    try:
        shutil.copy2(path, backup)
        return backup
    except OSError:
        return None


def _restore(path: str, backup: Optional[str]) -> None:
    if backup and os.path.exists(backup):
        try:
            shutil.copy2(backup, path)
        except OSError:
            pass


def _discard(backup: Optional[str]) -> None:
    if backup and os.path.exists(backup):
        try:
            os.remove(backup)
        except OSError:
            pass


def _projected(sheet: Dict[str, Any]) -> Dict[str, Any]:
    projection = armor_class.project(sheet)
    if projection.applied:
        return projection.sheet
    warning(f"ACQUIRE: armor class projection not applied for {sheet.get('name')}: {projection.reason}",
            category="storage_operations")
    return sheet


def _refresh_attack_rows(sheet: Dict[str, Any], response: Dict[str, Any]) -> None:
    """Item C: the sheet's engine attack rows from the weapon purchase's own views (built after the purchase
    executes, so they hold the new weapon). Never fatal: without the views the rows stay as they are."""
    from core.nql import startup_rows
    try:
        if not isinstance(response.get("attack_options"), list):
            reason = "the engine returned no attack_options view"
        else:
            rows, _ = startup_rows.rows_from_response(response)
            trial = dict(sheet)
            startup_rows.refresh_merge(trial, rows)
            sheet["attacksAndSpellcasting"] = trial["attacksAndSpellcasting"]
            return
    except Exception as error:
        reason = f"{type(error).__name__}: {error}"
    warning(f"ACQUIRE: {sheet.get('name')} attack rows not refreshed ({reason})", category="storage_operations")


def _ammunition_row(sheet: Dict[str, Any], entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rows = [r for r in sheet.get("ammunition") or [] if isinstance(r, dict)]
    for row in rows:
        if str(row.get("name", "")).casefold() == entry["name"].casefold():
            return row
    # #552: the one row already holding this catalog ammunition under an older
    # name takes the purchase; two such rows, or none, keep today's new row.
    held = [r for r in rows if (item_catalog.ammunition_entry(r) or {}).get("id") == entry["id"]]
    return held[0] if len(held) == 1 else None


def _stack_row(sheet: Dict[str, Any], entry: Dict[str, Any], rule: Any) -> Optional[Dict[str, Any]]:
    """Top up one compatible catalog stack, preferring held stock over a spent row."""
    if rule is not None or entry.get("kind") in ("weapon", "armor"):
        return None
    rows = [r for r in sheet.get("equipment") or []
            if isinstance(r, dict) and r.get("catalog_id") == entry["id"]
            and isinstance(r.get("nql_id"), str) and not r.get("equipped") and "charges" not in r]
    if entry.get("kind") == "consumable":
        compatible = [r for r in rows if acquisition.matches_consumable(r, entry)]
        # Several old purchases can already be separate. Add to one
        # compatible live id instead of creating yet another one.
        return next((r for r in compatible if r["quantity"]), compatible[0] if compatible else None)
    elif entry.get("magical"):
        return None
    return rows[0] if len(rows) == 1 else None


def _loot_check(item_name: Any, catalog_id: str, quantity: Any, price: Any, party: Any, wait) -> Dict[str, Any]:
    """The sheet-free checks of a catalogId take: the structural check, then the
    listing check. Every result carries ``listing``, from one location read."""
    from core.managers.current_location import current_location_data

    party = party if isinstance(party, dict) else {}
    pack = item_catalog._module_pack(wait=wait)
    try:
        record = current_location_data(party, consumer="acquire_loot", wait=wait)
    except _stops():
        raise
    except Exception as error:  # noqa: BLE001 - an unreadable area lists no loot
        item_catalog._loot_warn((_turn_location_id(party), "area"),
                                f"location {_turn_location_id(party)}: the area could not be read ({error})")
        record = None
    if record is not None:
        record = item_catalog.bridged_location(record, party.get("module"), wait=wait)
    listing, complete = (item_catalog.loot_resolution(record, party.get("module"), wait=wait)
                         if record is not None else ([], False))
    cid = json.dumps(catalog_id)
    if _present(item_name):
        return {"error": "give either itemName or catalogId, not both", "listing": listing}
    # The entry comes from the pack loaded above with the caller's wait, never a second load on the global wait.
    found = pack["entries"].get(catalog_id)
    if found is None:
        standard = _standard_take(catalog_id, quantity, price, listing) if complete else None
        if standard is not None:
            return dict(standard, listing=listing)
        return {"error": f"{cid} is not a module item here", "code": refusal_lines.UNRESOLVED, "listing": listing}
    if acquisition.stated_cost(price) not in ((None, ""), (0, "")):
        return {"error": "a listed item is taken at price 0 or with no price", "listing": listing}
    if quantity in (None, ""):
        quantity = 1
    if type(quantity) is not int or quantity < 1:
        return {"error": "quantity must be a whole number of at least 1", "listing": listing}
    if not any(e["catalogId"] == catalog_id for e in listing):
        return {"error": f"{cid} is not listed at the current location", "code": refusal_lines.NOT_LISTED,
                "listing": listing}
    return {"entry": found, "quantity": quantity, "cost": 0, "rule": None, "listing": listing}


def _standard_take(catalog_id: str, quantity: Any, price: Any, listing: List[Dict[str, Any]]
                   ) -> Optional[Dict[str, Any]]:
    """The check of the SRD item a catalogId names where only a listed id
    belongs, as if itemName had named it; ``standard`` marks a take. None keeps
    the refusal: no SRD id, a listed item of that name (its row must be taken,
    or the room would keep it), or no stated price (a catalogId means free, an
    itemName the list price; the storyteller says which)."""
    entry = item_catalog.standard_entry(catalog_id)
    if entry is None or acquisition.stated_cost(price)[0] is None:
        return None
    if any(e["name"].casefold() == entry["name"].casefold() for e in listing):
        return None
    checked = catalog_check(entry["name"], quantity, price, entry.get("kind"))
    return checked if "error" in checked else dict(checked, standard=True)


def catalog_check(item_name: Any, quantity: Any, price: Any = None, kind: Any = None, *,
                  catalog_id: Any = None, party: Any = None, wait=None) -> Dict[str, Any]:
    """The checks of one acquisition that need no sheet and no purse (#878).

    Returns {"entry", "quantity", "cost", "rule"} or {"error": reason}, with
    the reasons execute_acquisition has always returned. The DM's draft is
    checked with it before review and display; the purchase runs it again.
    With a ``catalog_id`` (P3a) the take is checked against the current
    location's lootItems, read from ``party`` with ``wait``, and every result
    carries ``listing``; ``kind`` is ignored. An id that is not listed but
    names a standard item is checked as that item (_standard_take).
    """
    if _present(catalog_id):
        return _loot_check(item_name, catalog_id, quantity, price, party, wait)
    entry, reason = acquisition.find_entry(item_name, kind)
    if entry is None:
        return {"error": reason}
    if quantity in (None, ""):
        quantity = 1
    if type(quantity) is bool or type(quantity) is not int or quantity < 1:
        return {"error": "quantity must be a positive whole number"}
    stated, reason = acquisition.stated_cost(price)
    if reason:
        return {"error": reason}
    if stated is None:
        cost, reason = acquisition.lot_cost(entry, quantity)
        if cost is None:
            return {"error": reason}
    else:
        cost = stated
        per_lot = (entry.get("price") or {}).get("units_per_lot")
        if type(per_lot) is int and per_lot > 1 and quantity % per_lot:
            return {"error": (f"{entry['name']} is sold in lots of {per_lot}: quantity counts single items "
                              f"and must be {per_lot}, {2 * per_lot}, ... (one lot = quantity {per_lot})")}
    # H2b-4: a charged catalog type (an SRD magic item) is one physical unit.
    rule = genesis.pack_charge_rule(entry)
    if rule is not None and quantity != 1:
        return {"error": f"{entry['name']} is one charged item; acquire it one at a time (quantity 1)"}
    return {"entry": entry, "quantity": quantity, "cost": cost, "rule": rule}


def receipt_for(receipts: Any, request: str, same) -> Tuple[Optional[Dict[str, Any]], str]:
    """(the receipt of this very deed or None, the number it goes by). A turn may have several
    replies, and each counts its actions from the first, so two deeds can come with one number.
    The same number for the same thing is a reply sent again; another thing gets its own number."""
    rows = [r for r in receipts or [] if isinstance(r, dict)
            and (r.get("request") == request or str(r.get("request")).startswith(request + "#"))]
    done = next((r for r in rows if same(r)), None)
    return done, done["request"] if done else "%s#%d" % (request, len(rows) + 1) if rows else request


def execute_acquisition(character_name: str, item_name: str, quantity: Any, price: Any = None,
                        request_id: Optional[str] = None,
                        party_tracker: Optional[Dict[str, Any]] = None, kind: Any = None, *,
                        catalog_id: Any = None, remind_puzzle: bool = False) -> Dict[str, Any]:
    """Run one acquisition. Returns {"success": bool, "message": str} or {"success": False, "error": str}.

    With a ``catalog_id`` (P3a) the item is a listed module loot item, taken at
    no cost; every error result then carries ``listing`` for the refusal text."""
    if not _present(catalog_id):
        return _acquire(character_name, item_name, quantity, price, request_id, party_tracker, kind, None, {})
    loot: Dict[str, Any] = {}
    result = _acquire(character_name, item_name, quantity, price, request_id, party_tracker,
                      kind, catalog_id, loot, remind_puzzle=remind_puzzle)
    if not result.get("success"):
        result.setdefault("listing", loot.get("listing") or [])
    else:
        from core.managers import check_doors
        check_doors.remember_openings()
    return result


def _acquire(character_name, item_name, quantity, price, request_id, party_tracker, kind, catalog_id,
             loot, *, remind_puzzle=False) -> Dict[str, Any]:
    from updates.update_character_info import (
        _get_character_update_lock, read_sheet_waiting, wait_for_sheet_lease,
    )

    if catalog_id is not None:
        # P3a: the party read and the sheet-free check come first, so every
        # error, main's "no character sheet" included, has its listing.
        party = party_tracker or safe_json_load("party_tracker.json") or {}
        checked = catalog_check(item_name, quantity, price, kind, catalog_id=catalog_id, party=party,
                                wait=_waiting("Checking the area..."))
        loot["listing"] = checked["listing"]
        if checked.get("standard"):
            # From here on it is the standard item, as if itemName had named it:
            # no room stock, no location on the receipt.
            catalog_id, item_name, kind = None, checked["entry"]["name"], checked["entry"].get("kind")
    path = _resolve(character_name)
    if path is None:
        return {"success": False, "error": f"no character sheet for {character_name!r}"}
    if catalog_id is None:
        checked = catalog_check(item_name, quantity, price, kind)
    if "error" in checked:
        return {"success": False, "error": checked["error"], **refusal_lines.typed(checked)}
    entry, quantity, cost, rule = checked["entry"], checked["quantity"], checked["cost"], checked["rule"]
    count_wait = _waiting("Checking the party's sheets...")
    if catalog_id is not None and _path_key(path) not in _held_member_paths(party, wait=count_wait):
        return {"success": False, "error": f"{json.dumps(character_name)} is not a current party member"}

    # H2b-4: a charged item's purchase world carries the party clock (the
    # engine anchors the new item's recharge at purchase) and, for a type that
    # rolls dice, fresh ``dice seed`` words (the engine draws the item's seed
    # from them). The item's charge state is stored from the engine's view.
    from core.managers.item_charges import _entropy, party_clock, store_view

    if catalog_id is None:
        party = party_tracker or safe_json_load("party_tracker.json") or {}
    location = str((party.get("worldConditions") or {}).get("currentLocationId") or "party")
    clock, clock_error = party_clock(party) if rule is not None else (None, None)
    if rule is not None and clock is None:
        debug(f"ACQUIRE: {entry['name']} bought without the game clock ({clock_error}); its recharge anchors at first use",
              category="storage_operations")
    dice = _entropy() if rule is not None and rule.uses_dice else None

    with _get_character_update_lock(os.path.basename(path)[:-5]):
        # #1253: a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(path, character_name):
            sheet = read_sheet_waiting(path, character_name)
            if not sheet:
                return {"success": False, "error": "could not load the character sheet"}

            # A retried request id: already applied, nothing more to do.
            if request_id:
                receipt, request_id = receipt_for(sheet.get("acquisitions"), request_id, lambda r: (
                    r.get("catalogId"), r.get("quantity")) == (entry["id"], quantity))
                if receipt:
                    return {"success": True, "message": receipt.get("message") or "already applied", "replay": True}

            if catalog_id is not None:
                # The commit's count, inside the target's lock (G9).
                counted = _loot_remaining(loot["listing"], location, target=(path, sheet), wait=count_wait)
                left = next(e["remaining"] for e in counted if e["catalogId"] == entry["id"])
                if quantity > left:
                    loot["listing"] = counted
                    # #2394 D: the typed cause, with the listing's own name for the item.
                    name = next(e["name"] for e in counted if e["catalogId"] == entry["id"])
                    return {"success": False, "error": f"only {left} of {json.dumps(entry['id'])} remain here",
                            "code": refusal_lines.TAKEN if left == 0 else refusal_lines.TOO_FEW, "itemName": name}

            purse = acquisition.balance(sheet)
            delta = acquisition.pay(purse, cost)
            if delta is None:
                return {"success": False, "error": (f"{sheet.get('name')} cannot pay {cost} copper worth for "
                                                    f"{quantity} {entry['name']} (purse: {acquisition.purse_text(purse)})"),
                        "code": refusal_lines.CANNOT_PAY, "character": sheet.get("name")}

            working = copy.deepcopy(sheet)
            held = genesis.held_ids_on_disk()  # nothing is written before the buy below
            genesis.assign_ids(working, reserved=held)
            cid = genesis.character_id(working)
            world = genesis.build_world([working], location, clock_tick=clock, dice_seed=dice,
                                        module_ids=[entry["id"]] if catalog_id is not None else None)
            for gap in world.gaps:
                debug(f"ACQUIRE: genesis gap: {gap}", category="storage_operations")

            ammunition = entry.get("kind") == "ammunition"
            stack = None
            if ammunition:
                row = _ammunition_row(working, entry)
                iid = genesis.ammunition_id(working, row["name"] if row else entry["name"])
                lines = acquisition.coin_lines(cid, delta) + [
                    acquisition.ammunition_lines(cid, iid, entry["name"], quantity, row is not None)]
            else:
                stack = _stack_row(working, entry, rule)
                if stack is not None:
                    iid = stack["nql_id"]
                    lines = acquisition.coin_lines(cid, delta) + [acquisition.add_line(cid, iid, quantity)]
                else:
                    iid = acquisition.next_item_id(working, entry, reserved=held)
                    lines = acquisition.coin_lines(cid, delta) + [acquisition.item_line(cid, iid, entry, quantity)]
            request = request_id or f"acquire:{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}"
            document = {"world": world.source, "world_name": "acquire-genesis.nql",
                        "actions": "\n".join(lines), "actions_name": "acquire.nql",
                        "actor": {"kind": "character", "id": cid}, "request": request,
                        "status": [cid], "items_at": [{"kind": "character", "id": cid}],
                        "item_definitions": [entry["id"]]}
            if rule is not None and not ammunition:
                document["item_charges"] = [iid]
            weapon = entry.get("kind") == "weapon"
            if weapon:
                # Item C: the same call returns the attack views for the engine rows; 0 extra calls.
                document["equipment"] = [cid]
                document["attack_options"] = [cid]
            try:
                response = apply.call(document)
                if weapon and not response.get("ok") and response.get("phase") == "input":
                    # An older engine refuses the views at input: today's document; the rows stay as they are.
                    response = apply.call({k: v for k, v in document.items() if k not in ("equipment", "attack_options")})
            except apply.EngineUnavailable as error:
                return {"success": False, "error": f"rules engine unavailable: {error}"}
            if not response.get("ok"):
                fault = response.get("fault") or {}
                if fault.get("code") == "E_INSUFFICIENT_RESOURCE":
                    reason = f"{sheet.get('name')} cannot pay (balance would go below zero)"
                else:
                    reason = f"engine refused at {response.get('phase')}: {response.get('diagnostics') or fault or response.get('error')}"
                return {"success": False, "error": reason}

            # Write the engine's facts back: coins and totals, then the item.
            status = next((s for s in response.get("status") or []
                           if isinstance(s.get("character"), dict) and s["character"].get("id") == cid), None)
            if status is None:
                return {"success": False, "error": "engine returned no status for the character"}
            resources = status.get("resources") or {}
            if any(c not in resources for c in acquisition.COIN_ORDER):
                return {"success": False, "error": "engine returned no coin balance"}
            working["currency"] = {c: int(resources[c]["current"]) for c in acquisition.COIN_ORDER}
            stats.store(working, status)
            items = {i["id"]: i for v in response.get("items_at") or [] for i in v.get("items") or []}
            created = items.get(iid)
            if created is None:
                return {"success": False, "error": "engine returned no view of the new item"}
            definitions = response.get("item_definitions") or []
            definition = definitions[0] if definitions and isinstance(definitions[0], dict) else None
            if ammunition:
                if row is not None:
                    row["quantity"] = int(created.get("quantity", 0))
                else:
                    # #822: a new row keeps the catalog's typed id; a top-up (found by name) is left as it is.
                    working.setdefault("ammunition", []).append(
                        {"name": entry["name"], "quantity": int(created.get("quantity", quantity)),
                         "description": entry.get("description", ""), "catalog_id": entry["id"]})
                landed = f"{created.get('quantity', quantity)} {entry['name']}" + (
                    f" in the {row['name']} stock" if row is not None and row["name"] != entry["name"]
                    else " in the ammunition stock")
            elif stack is not None:
                stack["quantity"] = int(created.get("quantity", 0))
                total = acquisition.stock_total(working, stack, entry)
                landed = f"{quantity} {entry['name']} (now {total})"
            else:
                row = acquisition.row_from_views(created, definition, entry)
                if rule is not None:
                    view = next((v for v in response.get("item_charges") or []
                                 if isinstance(v, dict) and v.get("item") == iid), None)
                    if view is None or type(view.get("current")) is not int or type(view.get("max")) is not int:
                        return {"success": False, "error": "engine returned no charges view for the new item; nothing was bought"}
                    row["charges"] = {"max": view["max"]}
                    store_view(row["charges"], view, row.get("quantity", 1))
                working.setdefault("equipment", []).append(row)
                if weapon:
                    _refresh_attack_rows(working, response)
                landed = f"{quantity} {entry['name']}"
                if rule is not None:
                    landed += f" ({row['charges']['current']} of {row['charges']['max']} charges)"
            message = (f"{working.get('name')} acquired {landed} ({acquisition.describe_coins(delta)}; "
                       f"purse now {acquisition.purse_text(working['currency'])})")
            receipts = [r for r in working.get("acquisitions") or [] if isinstance(r, dict)]
            receipt = {"request": request, "catalogId": entry["id"], "nqlId": iid, "quantity": quantity,
                       "paid": {k: -v for k, v in delta.items() if v < 0},
                       "change": {k: v for k, v in delta.items() if v > 0}, "message": message}
            if dice is not None:
                receipt["dice"] = list(dice)
            if catalog_id is not None:
                receipt["source"] = {"locationId": location}
                if remind_puzzle:
                    try:
                        from core.nql.puzzle_rewards import acquisition_keys

                        puzzle_keys = acquisition_keys(party, location, entry.get("itemKey"))
                        if puzzle_keys:
                            receipt["source"]["puzzleRewardKeys"] = puzzle_keys
                    except _stops():
                        raise
                    except Exception:  # noqa: BLE001 - the advisory is optional
                        pass
            receipts.append(receipt)
            # #1253: every receipt is kept; the validator sees the whole history.
            working["acquisitions"] = receipts
            out = _projected(working)

            backup = _backup(path)
            try:
                if not safe_write_json(path, out):
                    raise RuntimeError("failed to write the character sheet")
            except _stops():
                # #1253 MI-8: a read-only save stop or a supersession ends the turn (#654).
                _restore(path, backup)
                _discard(backup)
                raise
            except Exception as error:
                _restore(path, backup)
                _discard(backup)
                return {"success": False, "error": f"{error}; sheet restored"}
            _discard(backup)

    if out.get("armorClass") != sheet.get("armorClass"):
        message += f". Armor class now {out.get('armorClass')}"
    info(f"SUCCESS: {message}", category="storage_operations")
    return {"success": True, "message": message, "nql_id": iid, "catalog_id": entry["id"]}
