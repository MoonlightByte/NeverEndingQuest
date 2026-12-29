# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
"""An authored search is a request, never an item selection or a grant."""
import json
from dataclasses import dataclass
from uuid import uuid4

from core.managers import checks_state, item_acquisition
from core.nql import item_catalog

DEFAULT_TAKEN = False
ACTION = {"action": "searchHere", "parameters": {}}
INSTRUCTION = (
    "Only when the player's own words say they search this place this turn, "
    'emit {"action":"searchHere","parameters":{}} alone, with no ID, roll or time. '
    "Tell that search as a scene; companions may help or keep watch. Do not say what the search finds. "
    "The engine reports what turns up. If the player reads, studies or examines a thing the party already sees, "
    "do not emit searchHere: tell what it says or shows in full, as on any other turn."
)
REVIEW_INSTRUCTION = (
    INSTRUCTION + " Never ask for searchHere; it is the storyteller's answer to the player's own search only. "
    "What a thing the party already sees says or shows is not a find and is never withheld."
)


def declared(module):
    """All or nothing. One unique stock unit at one place. No item or DC guessed from text."""
    from core.managers.check_doors import _rooms, _read, _played_rooms
    from core.validation.module_hazards import _validators
    from utils.completed_scenes import _direct, _folder

    if not isinstance(module, str) or not module:
        return {}
    try:
        folder = _folder(".", module.replace(" ", "_"))
        doc = _read(_direct(folder, "module_declaration.json"))
        if not doc.get("searchFinds") or doc.get("module", folder.name) != folder.name:
            return {}
        validator, _ = _validators("searchFinds")
        if not validator.is_valid({k: doc[k] for k in ("format", "version", "searchFinds")}):
            return {}
        rooms = _rooms(folder)
        by_place, used, played = {}, set(), {}
        for row in doc["searchFinds"]:
            place, cid = row["locationId"], row["catalogId"]
            if row["concealment"]:
                continue  # Leave authored checks and their consequences to the ordinary game.
            if place in by_place or cid in used:
                return {}
            master, room = rooms[place]
            if master not in played:
                _, area, by_id = _played_rooms(folder, master)
                played[master] = by_id if area is not None else None
            sources = [room]
            if played[master] is not None:
                sources.append(played[master][place])
            for source in sources:
                listing, complete = item_catalog.loot_resolution(source, module)
                match, = [e for e in listing if e["catalogId"] == cid]
                if not complete or match["authored"] != 1 or not match["name"].isprintable():
                    return {}
            used.add(cid)
            by_place[place] = dict(row, name=match["name"], taken=row.get("taken", DEFAULT_TAKEN))
        return by_place
    except item_acquisition._stops():
        raise
    except Exception:  # An optional declaration or any dependency was unreadable.
        return {}


def _identity(module, row):
    return {"module": module, "locationId": row["locationId"], "catalogId": row["catalogId"]}


@dataclass(frozen=True)
class Search:
    module: str
    place: str
    actor: str
    row: dict
    retry: str = ""


@dataclass(frozen=True)
class Taking:
    """A reminder only. Acquisition stays on the ordinary action path."""
    name: str


def turn(party, *, delivering=False):
    """Choose the search or pickup reminder for this place's outstanding stock."""
    try:
        world = party["worldConditions"]
        if world.get("activeCombatEncounter"):
            return None
        stock = declared(party["module"])
        here, actor = world["currentLocationId"], party["partyMembers"][0]
        row = stock.get(here)
        if not row or checks_state.pending_checks() or checks_state.pending_rest():
            return None
        from core.managers.current_location import current_location_data

        if not isinstance(party.get("partyMembers"), list) or not current_location_data(party, consumer="search"):
            return None
        if all(isinstance(s, str) and s.strip() for s in (here, actor)):
            if delivering:
                return Search(party["module"], here, actor, row)
            state = checks_state.load_checks_state()
            identity = _identity(party["module"], row)
            reveals = state.get("searchReveals", [])
            if state.get("searchDelivery") or not isinstance(reveals, list):
                return None
            if identity in reveals:
                if not row["taken"] and not _taken(party, row["catalogId"]):
                    return Taking(row["name"])
                return None
            retry = next((key for key, target in state.get("searchRetells", {}).items()
                          if target == identity), "")
            if retry:
                if not row["taken"] or not _receipt(retry, row) or not _held(party, row["catalogId"]):
                    return None
            elif _taken(party, row["catalogId"]):
                return None
            return Search(party["module"], here, actor, row, retry)
    except item_acquisition._stops():
        raise
    except Exception:
        pass
    return None


@dataclass(frozen=True)
class Result:
    record: dict
    name: str

    def messages(self, review):
        if not self.record["row"]["taken"]:
            line = ("SEARCH RESULTS: the party finds " + self.name + ". It lies where it was found until someone takes it.\n"
                    "Tell this find as a scene: where it lies. Do not give what is written in it. "
                    "Nobody picks it up in this reply. Return no actions.")
        else:
            line = ("SEARCH RESULTS: the party finds " + self.name + " and takes it. It is now in the party's packs.\n"
                    "Tell this find as a scene: where it lay and who lifts it. Do not give what is written in it. "
                    "Return no actions.")
        prefix = ("The Dungeon Master Note for this follow-up carried the settled search result below. "
                  "The search has already been made. " if review else "Dungeon Master Note: ")
        return [{"role": "assistant", "content": self.record["candidate"]},
                {"role": "system" if review else "user", "content": prefix + line}]


def packet(messages, search, *, pair=None):
    if isinstance(search, (Search, Taking, Result)):
        from utils.prompt_blocks import with_search_action
        messages = with_search_action(messages)
    if isinstance(search, Search):
        return [*messages, {"role": "system", "content": INSTRUCTION if pair is None else REVIEW_INSTRUCTION}]
    if isinstance(search, Taking):
        line = (f"Engine note: The party has already found {search.name} here and it lies within reach. "
                "That discovery is settled. If the player takes it now, record the pickup in the ordinary way "
                "with no search and no check. Anything this place says happens when it is taken still happens.")
        return [*messages, {"role": "system", "content": line}]
    if isinstance(search, Result):
        at = len(messages) if pair is None else pair
        return messages[:at] + search.messages(pair is not None) + messages[at:]
    return messages


def narration_only(candidate):
    """Remove any proposed side effects before normalization or travel review."""
    try:
        data = json.loads(candidate)
    except (ValueError, TypeError):
        return candidate  # ordinary structural repair
    if isinstance(data, dict) and data.get("actions"):
        return json.dumps(dict(data, actions=[]))
    return candidate


def _receipt(request, row):
    return any(r.get("request") == request and r.get("catalogId") == row["catalogId"]
               and r["source"].get("locationId") == row["locationId"]
               for r in item_acquisition._campaign_receipts())


def _held(party, cid):
    held = item_acquisition.held_things(party)
    if held is None:
        raise ValueError("unreadable holders")
    return any(cid in items for items in held.values())


def _taken(party, cid):
    return (_held(party, cid)
            or any(key == cid and qty > 0 for (key, _), qty in item_acquisition.taken_things().items()))


def begin(party, search, candidate, player):
    """Called only on the accepted, solitary empty-parameter action under the turn fence."""
    if not isinstance(search, Search) or turn(party) != search or json.loads(candidate)["actions"] != [ACTION]:
        return False
    row = search.row
    record = dict(module=search.module, place=search.place, actor=search.actor, candidate=candidate,
                  player=player, request=search.retry or "search-" + uuid4().hex, row=row)
    if not checks_state.change_search(None, record):
        return False
    return deliver(party, record)


def deliver(party, record):
    """The only replayable step uses the exact same acquisition receipt after Load."""
    current = turn(party, delivering=True)
    if (not current or (current.module, current.place, current.actor) !=
            (record.get("module"), record.get("place"), record.get("actor"))
            or checks_state.load_checks_state().get("searchDelivery") != record):
        return False
    row = record["row"]
    if row != current.row:
        return False
    cid = row["catalogId"]
    if _taken(party, cid):
        if not _receipt(record["request"], row):
            checks_state.change_search(record, None)
            return False
    elif row["taken"]:
        booked = item_acquisition.execute_acquisition(
            current.actor, None, 1, catalog_id=cid, request_id=record["request"], party_tracker=party)
        if not booked.get("success"):
            checks_state.change_search(record, None)
            return False
    return Result(record, row["name"])


def pending():
    try:
        record = checks_state.load_checks_state().get("searchDelivery")
        return record if isinstance(record, dict) else None
    except item_acquisition._stops():
        raise
    except Exception:
        return None


def recover(party, record):
    """Only an engine-staged search, never a model action in history."""
    try:
        if not isinstance(record["request"], str) or not isinstance(record["player"], str):
            return None
        if json.loads(record["candidate"])["actions"] != [ACTION]:
            return None
        from core.managers.check_damage import boundary
        from utils.encoding_utils import safe_json_load

        with boundary():
            if turn(safe_json_load("party_tracker.json")) != turn(party):
                return None
            return deliver(party, record)
    except item_acquisition._stops():
        raise
    except Exception:
        return None


class Discovery(dict):
    """Name and count only. Never stored on the character."""
    discovery = True


def inventory(sheet):
    """During discovery show the new unit by name, without the item's private description."""
    receipts = sheet.get("acquisitions")
    if not isinstance(receipts, list) or not receipts:
        return sheet
    record = pending()
    if not record or not isinstance(record.get("row"), dict) or not isinstance(record.get("module"), str):
        return sheet
    if (not isinstance(record.get("place"), str)
            or declared(record["module"]).get(record["place"]) != record["row"]):
        return sheet
    cid = record["row"].get("catalogId")
    if not cid or not any(isinstance(r, dict) and r.get("request") == record.get("request")
                          and r.get("catalogId") == cid for r in receipts):
        return sheet
    return dict(sheet, equipment=[
        Discovery(item_name=item["item_name"], quantity=1) if isinstance(item, dict)
        and item.get("catalog_id") == cid and item.get("item_name") else item
        for item in sheet.get("equipment") or []])


def acknowledge(result, *, shown=True):
    if not isinstance(result, Result):
        return
    record = result.record
    identity = _identity(record["module"], record["row"])
    # G can simply search again. F already paid out, so the next search
    # must reuse the original acquisition receipt and never grant a copy.
    checks_state.change_search(record, None, revealed=identity if shown else None,
                               retell=identity if not shown and record["row"]["taken"] else None)
