# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
"""An authored search is a request, never an item selection or a grant."""
import json
import os
from dataclasses import dataclass

from core.managers import checks_state, item_acquisition
from core.nql import item_catalog
from utils.capture.live_provider_call import game_epoch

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
    from core.managers.check_doors import _read
    from utils.completed_scenes import _direct, _folder

    if not isinstance(module, str) or not module:
        return {}
    try:
        folder = _folder(".", module.replace(" ", "_"))
        doc = _read(_direct(folder, "module_declaration.json"))
        return read_declared_finds(folder, doc, lambda source: item_catalog.loot_resolution(source, module))
    except item_acquisition._stops():
        raise
    except Exception:  # An optional declaration or any dependency was unreadable.
        return {}


def read_declared_finds(folder, doc, resolve):
    """Shared with the maker before the candidate has an installed catalog."""
    from core.managers.check_doors import _rooms, _played_rooms
    from core.validation.module_hazards import _validators

    if not doc.get("searchFinds") or doc.get("module", folder.name) != folder.name:
        return {}
    validator, _ = _validators("searchFinds")
    if not validator.is_valid({k: doc[k] for k in ("format", "version", "searchFinds")}):
        return {}
    rooms = _rooms(folder)
    by_place, used, played = {}, set(), {}
    for row in doc["searchFinds"]:
        place, cid = row["locationId"], row["catalogId"]
        if row.get("taken", False) is not False:
            return {}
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
            listing, complete = resolve(source)
            match, = [e for e in listing if e["catalogId"] == cid]
            if not complete or match["authored"] != 1 or not match["name"].isprintable():
                return {}
        used.add(cid)
        by_place[place] = dict(row, name=match["name"])
    return by_place


# Even a refused Load cancels drafts. Only an applied Load or a fresh
# campaign replaces the world in which a reveal has already been shown.
_world = 0


def _session():
    return os.path.abspath(checks_state.CHECKS_STATE_PATH), _world


@dataclass(frozen=True)
class Search:
    module: str
    place: str
    actor: str
    row: dict
    session: tuple
    draft_epoch: int

    @property
    def key(self):
        return self.session, self.module, self.place, self.row["catalogId"]

    @property
    def identity(self):
        return dict(module=self.module, locationId=self.place, catalogId=self.row["catalogId"])


@dataclass(frozen=True)
class Taking:
    """A reminder only. Acquisition stays on the ordinary action path."""
    name: str


# Only facts already shown can wait for another write. Never queue a telling.
_unwritten = {}


def acknowledgments_due():
    return bool(_unwritten)


def discard_acknowledgments():
    global _world
    _world += 1
    _unwritten.clear()


def retry_acknowledgments():
    for key, identity in list(_unwritten.items()):
        try:
            if key[0] != _session() or checks_state.record_reveal(identity):
                _unwritten.pop(key, None)
        except Exception:
            pass  # Keep the shown fact for this session, even on a read-only ledger.


def turn(party):
    """Choose the search or pickup reminder for this place's outstanding stock."""
    try:
        world = party["worldConditions"]
        if world.get("activeCombatEncounter"):
            return None
        here, actor = world["currentLocationId"], party["partyMembers"][0]
        row = declared(party["module"]).get(here)
        if not row or not isinstance(party["partyMembers"], list):
            return None
        state = checks_state.search_state()
        if state is None or state["pending"] or "pendingRest" in state:
            return None
        from core.managers.current_location import current_location_data

        if (not all(isinstance(s, str) and s.strip() for s in (here, actor))
                or not current_location_data(party, consumer="search") or _taken(party, row["catalogId"])):
            return None
        offer = Search(party["module"], here, actor, row, _session(), game_epoch())
        if offer.identity in state.get("searchReveals", []) or offer.key in _unwritten:
            return Taking(row["name"])
        return offer
    except item_acquisition._stops():
        raise
    except Exception:
        return None


@dataclass(frozen=True)
class Result:
    offer: Search
    candidate: str
    player: str

    @property
    def name(self):
        return self.offer.row["name"]

    def messages(self, review):
        line = ("SEARCH RESULTS: the party finds " + self.name + ". It lies where it was found until someone takes it.\n"
                "Tell this find as a scene: where it lies. Do not give what is written in it. "
                "Nobody picks it up in this reply. Return no actions.")
        prefix = ("The Dungeon Master Note for this follow-up carried the settled search result below. "
                  "The search has already been made. " if review else "Dungeon Master Note: ")
        return [{"role": "assistant", "content": self.candidate},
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


def _held(party, cid):
    held = item_acquisition.held_things(party)
    if held is None:
        raise ValueError("unreadable holders")
    return any(cid in items for items in held.values())


def _taken(party, cid):
    return (_held(party, cid)
            or any(key == cid and qty > 0 for (key, _), qty in item_acquisition.taken_things().items()))


def current(context, party):
    """A late reply cannot carry the old offer into a new place or timeline."""
    from utils.encoding_utils import safe_json_load

    expected = context.offer if isinstance(context, Result) else context
    try:
        return expected == turn(party) and expected == turn(safe_json_load("party_tracker.json"))
    except item_acquisition._stops():
        raise
    except Exception:
        return False


def begin(party, search, candidate, player):
    """Nothing is durable until the player sees the result."""
    if not isinstance(search, Search) or not current(search, party) or json.loads(candidate)["actions"] != [ACTION]:
        return False
    return Result(search, candidate, player)


def acknowledge(result, *, shown=True):
    if not shown or not isinstance(result, Result):
        return
    offer = result.offer
    _unwritten[offer.key] = offer.identity
    retry_acknowledgments()
