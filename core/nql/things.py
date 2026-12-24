# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Where an adventure's things are (#2577), kept by the rules engine.

live_state.json holds places, people and quests, but no things. So each adventure whose quests ask for things has a
book beside it, in modules/things_state.json: the checkpoint that the engine returns, with its state. Every thing of
module_items.json that is somewhere is an item of the engine, by its catalog id, and its custody says where:

- a character: that member has it, or the party's own chests (OWN_CHESTS);
- a place: it lies there, where the author put it;
- the container "left:" of a place: it left the party there, given away, used up or laid down;
- none, or the container "before:" of a place: the party had it, and where it is now is open. A deed that was done by
  leaving it there has been taken back, or nobody can say where it went.

The game tells the engine what the sheets show, by typed ids only, at the start of each turn (keep), and the engine
moves the things. Nothing here ever stops a turn, a save or a load: a book that is missing, damaged, of another version
or refused is built anew from what it still tells, or else from the sheets, the chests and the take receipts."""
from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from core.nql import apply
from utils.enhanced_logger import info, warning
from utils.file_operations import safe_read_json, safe_write_json

PATH = os.path.join("modules", "things_state.json")
FORMAT, VERSION = "neq-things", 1
ELSEWHERE = "elsewhere"  # the party is in another adventure
OWN_CHESTS = "own:chests"
MOST_STEPS = 200  # then the book is built anew from its own state: it is replayed at every call
_MOST_LINES = 100  # the engine takes 128 operations in one request
_CALL_SECONDS = 10

HAS, CHEST, AWAY, LIES, LEFT, UNKNOWN = "has", "chest", "away", "lies", "left", "unknown"
Where = Dict[str, Set[Tuple[str, str]]]  # {catalog id: {(one of these, the holder or the place)}}


class _Refused(Exception):
    """The engine does not take this book, this source or these moves."""


_BROKEN = (_Refused, KeyError, TypeError, ValueError, AttributeError, IndexError)


def _q(value) -> str:
    return json.dumps(str(value))


def _place(module, room) -> str:
    return "loc:%s/%s" % (module, room)


def _left(module, room) -> str:
    return "left:%s/%s" % (module, room)


def _call(**document) -> Dict[str, Any]:
    response = apply.call({**document, "include_state": True}, timeout=_CALL_SECONDS, on_timeout="raise")
    if not response.get("ok"):
        fault = response.get("fault") or (response.get("diagnostics") or [None])[0] or response.get("error")
        raise _Refused("%s: %s" % (response.get("phase"), fault))
    return response["checkpoint"]


# What the game knows without a book -----------------------------------------

def _typed(module) -> Set[str]:
    """The catalog ids of the adventure's own things."""
    from core.nql import item_catalog

    return set(item_catalog._module_pack()["by_module"].get(module, {}).values())


def _rooms(module, root) -> Dict[str, Dict[str, Any]]:
    """{place id: the place as its author wrote it}; an unreadable adventure has none, and its things lie nowhere."""
    from utils import roster_conversion

    try:
        game = roster_conversion.Game(root, [module], tracker={})
        return {ident: room for ident, (_, room) in (game.masters[module] or game.played[module]).items()}
    except (OSError, *_BROKEN) as error:
        warning("THINGS: the places of %s could not be read (%s)" % (module, error), category="plot_updates")
        return {}


def _first(module, typed, rooms, held) -> List[Tuple[str, int, str, str]]:
    """The first book: [(catalog id, quantity, one of HAS, LIES or UNKNOWN, where)]. A thing that an open part wanted
    handed over and that has just left the packs still counts as with the party (`questHeld` of older games): the moves
    that follow say where it was left."""
    from core.managers import checks_state
    from core.managers.item_acquisition import taken_things
    from core.nql import item_catalog

    rows = [(thing, count, HAS, holder) for holder, things in held.items() for thing, count in things.items()]
    with_us, taken = {row[0] for row in rows}, taken_things()
    member = next((holder for holder in held if holder != OWN_CHESTS), None)
    just = set(checks_state.load_checks_state().get("questHeld") or []) - with_us if member else set()
    rows += [(thing, 1, HAS, member) for thing in sorted(just)]
    rows += [(thing, 1, UNKNOWN, "") for thing in sorted({thing for thing, _ in taken} - with_us - just)]
    for ident, room in rooms.items():
        rows += [(row["catalogId"], row["authored"] - taken[row["catalogId"], ident], LIES, ident)
                 for row in item_catalog.resolve_loot(room, module) if row["authored"] > taken[row["catalogId"], ident]]
    return [row for row in rows if row[0] in typed]


# The book -------------------------------------------------------------------

def _built(module, rows, rooms, holders, here) -> Dict[str, Any]:
    """A new book with these things, everybody standing where the party is."""
    count, stock = Counter(), Counter()
    for thing, quantity, kind, where in rows:
        stock[thing, kind, where] += quantity
    places = {*rooms, *(where for _, kind, where in stock if kind in (LIES, LEFT)), here, ELSEWHERE}
    holders = {*holders, *(where for _, kind, where in stock if kind == HAS)}
    lines = ["rules { transfer unequips; wear any; }"]
    lines += ["location %s named %s;" % (_q(_place(module, room)), _q(room)) for room in sorted(places)]
    lines += ["character %s named %s at %s { }" % (_q(who), _q(who), _q(_place(module, here))) for who in sorted(holders)]
    lines += ['item %s named "Left here" { container true; custody location %s; }'
              % (_q(_left(module, room)), _q(_place(module, room))) for room in sorted(places)]
    for (thing, kind, where), quantity in sorted(stock.items()):
        count[thing] += 1
        custody = {HAS: "custody character %s; " % _q(where), LIES: "custody location %s; " % _q(_place(module, where)),
                   LEFT: "custody item %s; " % _q(_left(module, where)), UNKNOWN: ""}[kind]
        lines.append("item %s named %s { %squantity %d; }"
                     % (_q("%s#%d" % (thing, count[thing])), _q(thing), custody, quantity))
    return _call(world="\n".join(lines), world_name="things.nql")


def _stacks(book) -> List[Dict[str, Any]]:
    """The things of a book, each stack with its id, catalog id, quantity, kind (HAS, LIES, LEFT, UNKNOWN) and where."""
    out = []
    for item in book["State"]["items"]:
        if item.get("container") or item.get("quantity", 1) < 1:
            continue
        custody = item.get("custody") or {"kind": UNKNOWN, "id": ""}
        kind = {"character": HAS, "location": LIES, "item": LEFT, UNKNOWN: UNKNOWN}[custody["kind"]]
        if kind == LEFT and not custody["id"].startswith("left:"):
            kind, custody = UNKNOWN, {"id": ""}
        out.append(dict(id=item["id"], thing=item["id"].rpartition("#")[0], quantity=item.get("quantity", 1), kind=kind,
                        where=custody["id"].rpartition("/")[2] if kind in (LIES, LEFT) else custody["id"]))
    return out


class _Moves:
    """The engine's actions that bring a book to what the sheets show now."""

    def __init__(self, module, book, here):
        self.module, self.here, self.stacks, self.lines = module, here, _stacks(book), []
        self.at = {row["id"]: row["location"].rpartition("/")[2] for row in book["State"]["characters"]}
        self.numbers, self.ids = Counter(), {item["id"] for item in book["State"]["items"]}
        for item in book["State"]["items"]:
            thing, _, number = item["id"].rpartition("#")
            if number.isdigit():
                self.numbers[thing] = max(self.numbers[thing], int(number))
        if _place(module, here) not in {row["id"] for row in book["State"]["locations"]}:
            raise _Refused("it does not have the place %s" % here)

    def _of(self, *what) -> List[Dict[str, Any]]:
        return [row for row in self.stacks if (row["thing"], row["kind"], row["where"]) == what]

    def _new(self, thing) -> str:
        self.numbers[thing] += 1
        return "%s#%d" % (thing, self.numbers[thing])

    def _walk(self, who, room) -> None:
        if who not in self.at:
            self.lines.append("create character %s named %s at %s { };" % (_q(who), _q(who), _q(_place(self.module, room))))
        elif self.at[who] != room:
            self.lines.append("move %s to %s;" % (_q(who), _q(_place(self.module, room))))
        self.at[who] = room

    def _ref(self, kind, where) -> str:
        return {HAS: "character " + _q(where), LIES: "location " + _q(_place(self.module, where)),
                LEFT: "item " + _q(_left(self.module, where))}[kind]

    def _carry(self, stack, quantity, kind, where, hand) -> None:
        """So many of a stack go to another place or person; `hand` is who does it, on the spot."""
        ident = stack["id"]
        if quantity < stack["quantity"]:
            ident = self._new(stack["thing"])
            self.lines.append("split %s quantity %d into %s by %s;" % (_q(stack["id"]), quantity, _q(ident), _q(hand)))
        self.lines.append("place %s from %s to %s by %s;"
                          % (_q(ident), self._ref(stack["kind"], stack["where"]), self._ref(kind, where), _q(hand)))
        stack["quantity"] -= quantity
        self.stacks.append(dict(stack, id=ident, quantity=quantity, kind=kind, where=where))

    def to(self, held, taken) -> List[str]:
        """What the sheets show: {holder: {catalog id: quantity}}, and the things with a take receipt."""
        had = {row["thing"] for row in self.stacks if row["kind"] != LIES}
        for thing in sorted(taken - had - {thing for things in held.values() for thing in things}):
            self.lines.append("create item %s named %s { quantity 1; };" % (_q(self._new(thing)), _q(thing)))
        for thing in sorted({row["thing"] for row in self.stacks if row["kind"] == HAS and row["where"] in held}
                            | {thing for things in held.values() for thing in things}):
            over = {who: sum(row["quantity"] for row in self._of(thing, HAS, who)) - things.get(thing, 0)
                    for who, things in held.items()}
            for who in sorted(over):
                if over[who] < 0:
                    self._get(thing, who, over)
            for who in sorted(over):
                self._give_up(thing, who, over[who])
        return self.lines

    def _get(self, thing, who, over) -> None:
        """From another member; else from where it lies or was left, here first; else from one who went away; else it is
        new to the book."""
        def order(row):
            return ([LIES, LEFT].index(row["kind"]) + 2 * (row["where"] != self.here) if row["kind"] != HAS
                    else -1 if row["where"] in over else 9)

        for row in sorted((row for row in self.stacks if row["thing"] == thing and row["kind"] != UNKNOWN), key=order):
            there, other = row["where"], row["kind"] == HAS
            count = min(row["quantity"], -over[who], max(over.get(there, 0), 0) if other and there in over else row["quantity"])
            if count < 1:
                continue
            self._walk(who, self.here if other else there)
            if other:
                self._walk(there, self.here)
                if there in over:
                    over[there] -= count
            self._carry(row, count, HAS, who, who)
            self._walk(who, self.here)
            over[who] += count
        if over[who] < 0:
            self.lines.append("create item %s named %s { custody character %s; quantity %d; };"
                              % (_q(self._new(thing)), _q(thing), _q(who), -over[who]))
            over[who] = 0

    def take_back(self, thing, room) -> List[str]:
        """What was left at this place of a thing goes into the container "before:" there."""
        who, before = min(self.at), "before:%s/%s" % (self.module, room)
        for row in self._of(thing, LEFT, room):
            self._walk(who, room)
            if before not in self.ids:
                self.ids.add(before)
                self.lines.append('create item %s named "Left here before" { container true; custody location %s; };'
                                  % (_q(before), _q(_place(self.module, room))))
            self.lines.append("place %s from %s to item %s by %s;" % (_q(row["id"]), self._ref(LEFT, room), _q(before), _q(who)))
        return self.lines

    def _give_up(self, thing, who, count) -> None:
        for row in self._of(thing, HAS, who):
            part = min(count, row["quantity"])
            if part > 0:
                self._walk(who, self.here)
                self._carry(row, part, LEFT, self.here, who)
                count -= part


def _moved(book, lines) -> Dict[str, Any]:
    """The book after these actions: the same object, without a call, when there are none."""
    who = min(row["id"] for row in book["State"]["characters"])
    for start in range(0, len(lines), _MOST_LINES):
        book = _call(checkpoint=book, actor={"kind": "character", "id": who}, request="things:%d" % (book["Head"] + 1),
                     actions="\n".join(lines[start:start + _MOST_LINES]))
    return book


def _settled(module, book, held, party, root) -> Optional[Dict[str, Any]]:
    """The book, brought up to the sheets; None when the engine takes none at all. EngineUnavailable goes through."""
    from core.managers.item_acquisition import taken_things

    typed, here = _typed(module), _here(module, party)
    if not typed or not held:
        return book
    mine = {who: {thing: count for thing, count in things.items() if thing in typed} for who, things in held.items()}
    taken = {thing for thing, _ in taken_things()} & typed

    def again():
        rows = [(row["thing"], row["quantity"], row["kind"], row["where"]) for row in _stacks(book)]
        places = {row["id"].rpartition("/")[2] for row in book["State"]["locations"]}
        return _built(module, rows, places, {row["id"] for row in book["State"]["characters"]}, here)

    def first():
        rooms = _rooms(module, root)
        return _built(module, _first(module, typed, rooms, mine), rooms, mine, here)

    steps = [first]
    if book is not None:
        steps = [again, first] if _full(book) else [lambda: book, again, first]
    for step in steps:
        try:
            now = step()
            return _moved(now, _Moves(module, now, here).to(mine, taken))
        except _BROKEN as error:
            warning("THINGS: the book of %s is built anew (%s)" % (module, str(error)[:300]), category="plot_updates")
    return None


def _full(book) -> bool:
    history = book.get("History") if isinstance(book, dict) else None
    return isinstance(history, list) and len(history) >= MOST_STEPS


def _here(module, party) -> str:
    if str(party.get("module") or "").replace(" ", "_") != module:
        return ELSEWHERE
    return str((party.get("worldConditions") or {}).get("currentLocationId") or ELSEWHERE)


def _books(root) -> Dict[str, Any]:
    path = os.path.join(root, PATH)
    if not os.path.exists(path):
        return {}
    data = safe_read_json(path, quiet=True)
    if (isinstance(data, dict) and (data.get("format"), data.get("version")) == (FORMAT, VERSION)
            and isinstance(data.get("books"), dict)):
        return dict(data["books"])
    warning("THINGS: %s is not a book that this game can read; it is built anew" % PATH, category="plot_updates")
    return {}


def _write(root, books, new) -> bool:
    data = dict(format=FORMAT, version=VERSION, books={**books, **new})
    if not safe_write_json(os.path.join(root, PATH), data, create_backup=False):
        warning("THINGS: %s could not be written; the next turn tries again" % PATH, category="plot_updates")
        return False
    info("THINGS: the engine's book is up to date (%s)"
         % ", ".join("%s: step %s" % (name, new[name].get("Head")) for name in sorted(new)), category="plot_updates")
    return True


def _party(root) -> Dict[str, Any]:
    party = safe_read_json(os.path.join(root, "party_tracker.json"), quiet=True)
    return party if isinstance(party, dict) else {}


def _stops():
    from core.managers.item_acquisition import _stops as stops

    return stops()


# For the game ---------------------------------------------------------------

def keep(module, asked, *, root=".") -> None:
    """Bring every book up to what the sheets show, before the game looks for deeds that are done. ``asked``: a quest
    of this adventure asks for a thing, so it needs a book."""
    from core.managers import checks_state
    from core.managers.item_acquisition import held_things

    try:
        books = _books(root)
        if not books and not asked:
            return
        party = _party(root)
        held = held_things(party)
        if not held:
            return  # a sheet cannot be read now: what was known stays known
        new = {name: _settled(name, books.get(name), held, party, root) for name in {*books, *([module] if asked else [])}}
        new = {name: book for name, book in new.items() if book is not None and book is not books.get(name)}
        if new and not _write(root, books, new):
            return
        if module in {**books, **new}:
            checks_state.drop_quest_held()
    except _stops():
        raise
    except Exception as error:  # fail forward: the next turn looks again
        warning("THINGS: the book is not up to date this turn (%s)" % error, category="plot_updates")


def taken_back(module, left, *, root=".") -> None:
    """The storyteller took a deed back for which these things were left at these places, [(catalog id, place)]: only
    what is left there from now on counts for it."""
    try:
        books = _books(root)
        book = books.get(module)
        if book is None:
            return
        for thing, room in left:
            book = _moved(book, _Moves(module, book, room).take_back(thing, room))
        if book is not books[module]:
            _write(root, books, {module: book})
    except _stops():
        raise
    except Exception as error:  # fail forward: the deed may be told as done once more
        warning("THINGS: what was left for a deed taken back is still on record (%s)" % error, category="plot_updates")


def where(module, *, root=".") -> Where:
    """Where the adventure's things are now, by the book, brought up to the sheets without writing it. When the engine
    takes no book, what a first one would say."""
    from core.managers.item_acquisition import held_things

    held, book = None, None
    try:
        party = _party(root)
        held, book = held_things(party), _books(root).get(module)
        try:
            if held:
                book = _settled(module, book, held, party, root)
        except apply.EngineUnavailable as error:
            warning("THINGS: engine unavailable (%s); what was known stays known" % error, category="plot_updates")
        if book is not None:
            return _told([(row["thing"], row["kind"], row["where"]) for row in _stacks(book)], held)
        if held:
            rows = _first(module, _typed(module), _rooms(module, root), held)
            return _told([(thing, kind, at) for thing, _, kind, at in rows], held)
    except _stops():
        raise
    except Exception as error:  # fail forward: nothing is told of things this time
        warning("THINGS: where the things of %s are is not known this turn (%s)" % (module, error), category="plot_updates")
    return {}


def _told(rows, held) -> Where:
    out: Where = defaultdict(set)
    for thing, kind, at in rows:
        if kind == HAS:
            kind = CHEST if at == OWN_CHESTS else HAS if held is None or at in held else AWAY
        out[thing].add((kind, at))
    return dict(out)
