# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Give an item from one party character to another, or to a person who is here (the transferItem action).

The engine decides the move (core/nql/transfer.py); this module owns the
files: it resolves both sheets, holds both character leases, projects armor
class on the rewritten sheets, writes both with backup and rollback, and
reports a one-line result. A refusal writes nothing.

Somebody of this place has no sheet (#2577). The engine makes the same move to
them, with every rule of a give; the thing leaves the giver's sheet, and only
that one is written. A quest's thing that left the party here counts as handed
over (core/nql/things.py).
"""
import os
import shutil
from contextlib import ExitStack
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.nql import armor_class
from core.nql import storage as nql_storage
from core.nql import transfer as nql_transfer
from utils.encoding_utils import safe_json_load
from utils.enhanced_logger import debug, info, warning
from utils.file_operations import safe_write_json


def _resolve(character_name: str) -> Optional[str]:
    """The sheet path for a display or file name, or None when no sheet exists."""
    from updates.update_character_info import (
        detect_character_role,
        fuzzy_match_character_name,
        get_character_path,
    )

    if not isinstance(character_name, str) or not character_name.strip():
        return None
    name = character_name.strip()
    path = get_character_path(name, detect_character_role(name))
    if os.path.exists(path):
        return path
    party = safe_json_load("party_tracker.json") or {}
    matched = fuzzy_match_character_name(name, party)
    if matched:
        path = get_character_path(matched, detect_character_role(matched))
        if os.path.exists(path):
            return path
    return None


def _backup(path: str) -> Optional[str]:
    if not os.path.exists(path):
        return None
    backup = f"{path}.transfer_backup_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
    shutil.copy2(path, backup)
    return backup


def _restore(path: str, backup: Optional[str]) -> None:
    if backup and os.path.exists(backup):
        shutil.copy2(backup, path)


def _discard(backup: Optional[str]) -> None:
    if backup and os.path.exists(backup):
        try:
            os.remove(backup)
        except OSError:
            pass


def _restore_for_stop(pairs) -> None:
    """#1253: the restore before a stop is re-raised. A restore that fails keeps
    its backup and never hides the stop (a read-only target cannot be restored)."""
    for path, backup in pairs:
        try:
            _restore(path, backup)
        except OSError as error:
            warning(f"TRANSFER: {path} could not be restored before the stop ({error}); its backup is kept at {backup}",
                    category="storage_operations")
            continue
        _discard(backup)


def _projected(sheet: Dict[str, Any]) -> Dict[str, Any]:
    projection = armor_class.project(sheet)
    if projection.applied:
        return projection.sheet
    warning(f"TRANSFER: armor class projection not applied for {sheet.get('name')}: {projection.reason}",
            category="storage_operations")
    return sheet


def _person(name: Any, party_tracker: Optional[Dict[str, Any]], gone: bool = False) -> Optional[Dict[str, Any]]:
    """The record of the person at the party's place whom this names, by the id or by the recorded name, never by a
    part of it; or None. ``gone``: also one who has just left (occupants.present_people)."""
    from core.managers.campaign_manager import default_visible_waits
    from core.nql.occupants import is_present_person, present_people

    if not isinstance(name, str) or not name.strip():
        return None
    party = party_tracker or safe_json_load("party_tracker.json") or {}
    with default_visible_waits("who_is_here"):
        people = present_people(party, gone=gone)
    named = [person for person in people if str(person.get("name") or "").strip().casefold() == name.strip().casefold()]
    named = named or [person for person in people if is_present_person(name, [person])]
    return named[0] if named else None


def person_here(name: Any, party_tracker: Optional[Dict[str, Any]] = None, *, gone: bool = False) -> Optional[str]:
    """The recorded name of the person at the party's place whom this names, or None (see _person)."""
    person = _person(name, party_tracker, gone)
    return str(person.get("name") or name).strip() if person else None


def joins_after(name: Any, later: List[Any], party_tracker: Dict[str, Any]) -> Optional[str]:
    """Why a give to this person must wait for the join that the same reply has after it, or None. Who joins gets a
    new sheet, and a thing given before that is not on it. Somebody who has a sheet already keeps the thing."""
    joins = [action.get("parameters") for action in later
             if isinstance(action, dict) and action.get("action") == "updatePartyNPCs"]
    joins = [p for p in joins if isinstance(p, dict) and p.get("operation") == "add"]
    if not joins or _resolve(name) is not None:
        return None
    person = _person(name, party_tracker)
    if person is None:
        return None
    for join in joins:
        npc = join.get("npc") if isinstance(join.get("npc"), dict) else {}
        if join.get("occupantId") == person.get("id") or _person(npc.get("name"), party_tracker) == person:
            called = str(person.get("name") or name).strip()
            return f"{called} joins the party later in this reply, so the updatePartyNPCs add must come before the transferItem"
    return None


def _sheet_paths(from_character: str, to_character: str, party_tracker: Optional[Dict[str, Any]] = None, *,
                 gone: bool = False):
    """(giver_path, receiver_path, None), or (None, None, reason) with the reasons a give has always returned.
    A person of this place without a sheet has the path None."""
    giver_path = _resolve(from_character)
    receiver_path = _resolve(to_character)
    if giver_path is None:
        return None, None, f"no character sheet for giver {from_character!r}"
    if receiver_path is None:
        if person_here(to_character, party_tracker, gone=gone):
            return giver_path, None, None
        return None, None, f"no character sheet for receiver {to_character!r}"
    if os.path.normcase(os.path.realpath(giver_path)) == os.path.normcase(os.path.realpath(receiver_path)):
        return None, None, "giver and receiver are the same character"
    return giver_path, receiver_path, None


def _location(party_tracker: Optional[Dict[str, Any]]) -> str:
    party = party_tracker or safe_json_load("party_tracker.json") or {}
    return str((party.get("worldConditions") or {}).get("currentLocationId") or "party")


def transfer_check(from_character: str, to_character: str, item_name: str, quantity: Any,
                   party_tracker: Optional[Dict[str, Any]] = None, *, sheets: bool = True,
                   refusal: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """#360: the reason this give would be refused, or None, read before the DM's reply is shown.

    The same checks execute_transfer makes, in the same order and with the same reasons; the
    engine's give runs on copies of both sheets (transfer.transact) and nothing is written.
    With ``sheets`` False only the sheet-free checks run (an earlier action of the same reply
    may change a sheet). A corrupt sheet or an unavailable engine raises; the caller decides.
    #2394 D: an engine refusal with a typed cause fills ``refusal`` (when given) with its code
    and the giver's sheet name."""
    giver_path, receiver_path, reason = _sheet_paths(from_character, to_character, party_tracker)
    if reason or not sheets:
        return reason
    if quantity in (None, ""):
        quantity = 1
    giver = safe_json_load(giver_path)
    receiver = safe_json_load(receiver_path) if receiver_path else {"name": to_character.strip()}
    if not giver or not receiver:
        return "could not load both character sheets"
    outcome = nql_transfer.transact(giver, receiver, item_name, quantity, location=_location(party_tracker),
                                    reserved=nql_storage.held_ids_on_disk())
    if not outcome.ok and outcome.code and refusal is not None:
        refusal.update(code=outcome.code, character=giver.get("name"))
    return None if outcome.ok else outcome.reason


def execute_transfer(from_character: str, to_character: str, item_name: str, quantity: Any,
                     party_tracker: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Run one give. Returns {"success": bool, "message": str} or {"success": False, "error": str}."""
    from core.managers.item_acquisition import _stops
    from updates.update_character_info import (
        _get_character_update_lock, read_sheet_waiting, wait_for_sheet_lease,
    )

    giver_path, receiver_path, reason = _sheet_paths(from_character, to_character, party_tracker, gone=True)
    if reason:
        return {"success": False, "error": reason}
    if quantity in (None, ""):
        quantity = 1

    location = _location(party_tracker)

    # Every lease, always in path order, so two concurrent gives cannot deadlock.
    names = {giver_path: from_character, **({receiver_path: to_character} if receiver_path else {})}
    with ExitStack() as locks:
        for path in sorted(names):
            locks.enter_context(_get_character_update_lock(os.path.basename(path)[:-5]))
        # #1253: a busy sheet or read waits (with a status line), in the same order; it never refuses.
        with ExitStack() as leases:
            for path in sorted(names):
                leases.enter_context(wait_for_sheet_lease(path, names[path]))
            giver = read_sheet_waiting(giver_path, from_character)
            receiver = read_sheet_waiting(receiver_path, to_character) if receiver_path else {
                "name": person_here(to_character, party_tracker, gone=True) or to_character.strip()}
            if not giver or not receiver:
                return {"success": False, "error": "could not load both character sheets"}

            outcome = nql_transfer.transact(giver, receiver, item_name, quantity, location=location,
                                            reserved=nql_storage.held_ids_on_disk())
            for gap in outcome.gaps:
                debug(f"TRANSFER: genesis gap: {gap}", category="storage_operations")
            if not outcome.ok:
                # #2394 D: the typed cause and the giver's sheet name, for the player line.
                typed = {"code": outcome.code, "character": giver.get("name")} if outcome.code else {}
                return {"success": False, "error": outcome.reason, **typed}

            giver_out = _projected(outcome.giver)
            receiver_out = _projected(outcome.receiver) if receiver_path else receiver
            giver_backup = _backup(giver_path)
            receiver_backup = _backup(receiver_path) if receiver_path else None
            try:
                if not safe_write_json(giver_path, giver_out):
                    raise RuntimeError("failed to write the giver's sheet")
                if receiver_path and not safe_write_json(receiver_path, receiver_out):
                    raise RuntimeError("failed to write the receiver's sheet")
            except _stops():
                # #1253: a read-only save stop or a supersession ends the turn (#654).
                _restore_for_stop(((giver_path, giver_backup), (receiver_path, receiver_backup)))
                raise
            except Exception as error:
                _restore(giver_path, giver_backup)
                _restore(receiver_path, receiver_backup)
                _discard(giver_backup)
                _discard(receiver_backup)
                return {"success": False, "error": f"{error}; both sheets restored"}
            _discard(giver_backup)
            _discard(receiver_backup)

    unit = outcome.item_name
    message = f"{giver.get('name')} gave {outcome.quantity} {unit} to {receiver.get('name')}"
    if outcome.unequipped:
        message += f" ({unit} was unequipped for the handoff)"
    if giver_out.get("armorClass") != giver.get("armorClass") or receiver_out.get("armorClass") != receiver.get("armorClass"):
        message += f". Armor class now: {giver.get('name')} {giver_out.get('armorClass')}"
        if receiver_path:
            message += f", {receiver.get('name')} {receiver_out.get('armorClass')}"
    info(f"SUCCESS: {message}", category="storage_operations")
    return {"success": True, "message": message}
